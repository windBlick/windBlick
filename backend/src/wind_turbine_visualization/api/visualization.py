"""Prepare a rendering request and serialize the result for the API."""

from base64 import b64encode
from contextlib import ExitStack
from io import BytesIO

from pyproj.exceptions import ProjError

from wind_turbine_visualization.api.calibration import (
    OrientationCalibration,
    calibration_warnings,
)
from wind_turbine_visualization.api.camera_resolution import (
    CAMERA_HEIGHT_ABOVE_GROUND_M,
    resolve_camera,
)
from wind_turbine_visualization.api.multipart import VisualizationUpload
from wind_turbine_visualization.api.parameters import (
    VERSION,
    VERTICAL_DATUM,
    VisualizationParameters,
    parse_parameters,
)
from wind_turbine_visualization.api.problems import (
    VisualizationProblem,
    invalid_parameter,
)
from wind_turbine_visualization.camera.projection import CameraProjection
from wind_turbine_visualization.geo.coordinates import LocalFrame, ProjectedPosition
from wind_turbine_visualization.geo.dgm import (
    DGM_DATASET,
    DgmElevationLookup,
    DgmNoData,
    DgmUnavailable,
)
from wind_turbine_visualization.geo.dsm import DSM_DATASET, DsmLookup
from wind_turbine_visualization.image import (
    InvalidImage,
    PixelLimitExceeded,
    UnsupportedImageType,
    load_normalized_image,
)
from wind_turbine_visualization.image.normalization import NormalizedImage
from wind_turbine_visualization.rendering.animation import (
    FRAMES_PER_SECOND,
    LOOP_DURATION_MS,
    ROTOR_RPM,
    render_turbine_animation,
)
from wind_turbine_visualization.rendering.blender import (
    BlenderRenderError,
    render_blender_overlay,
)
from wind_turbine_visualization.rendering.lighting import resolve_lighting
from wind_turbine_visualization.rendering.occlusion import SurfaceOcclusion
from wind_turbine_visualization.rendering.overlay import (
    OVERLAY_COLOR_HEX,
    TurbinePlacement,
    render_turbine_overlay,
    turbines_intersect_image,
)
from wind_turbine_visualization.rendering.turbine_geometry import TurbineGeometry

MAX_OUTPUT_IMAGE_BYTES = 40 * 1024 * 1024
HEADING_PATH = "/orientation/heading_deg"
HEADING_TEST_INPUT = "/assume_turbines_in_frame"
OCCLUSION_SKIP_MESSAGES = {
    "no_data": "Surface elevations are missing along its sightlines.",
    "unavailable": "The NRW surface model could not be loaded.",
    "time_limit": "The surface lookup or processing timed out.",
    "work_limit": "The surface window exceeded the processing limits.",
}
BLENDER_PROBLEMS = {
    "unavailable": (503, "BLENDER_UNAVAILABLE", "The Blender renderer is unavailable."),
    "timeout": (
        503,
        "BLENDER_TIMEOUT",
        "The Blender render exceeded 30 seconds. Try fewer turbines.",
    ),
    "work_limit": (
        422,
        "BLENDER_WORK_LIMIT",
        "The render crops are too large. Try a smaller photo or fewer turbines.",
    ),
}


class _ImageBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_OUTPUT_IMAGE_BYTES:
            raise VisualizationProblem(
                503,
                "OUTPUT_LIMIT_EXCEEDED",
                "The output image is too large. Try a smaller photo.",
            )
        return super().write(data)


def _load_image(upload: VisualizationUpload) -> NormalizedImage:
    try:
        return load_normalized_image(upload.image, upload.mime_type)
    except UnsupportedImageType as exc:
        raise VisualizationProblem(415, exc.code, str(exc), part="image") from exc
    except PixelLimitExceeded as exc:
        raise VisualizationProblem(413, exc.code, str(exc), part="image") from exc
    except InvalidImage as exc:
        raise VisualizationProblem(422, exc.code, str(exc), part="image") from exc


def _check_image(parameters: VisualizationParameters, image: NormalizedImage) -> None:
    if parameters.image.orientation == "normalized" and image.original_orientation != 1:
        raise invalid_parameter(
            "/image/orientation",
            "The original EXIF orientation requires image normalization.",
            code="IMAGE_NOT_NORMALIZED",
        )
    for field in ("width_px", "height_px"):
        claimed = getattr(parameters.image, field)
        if claimed is not None and claimed != getattr(image, field):
            raise invalid_parameter(
                f"/image/{field}",
                "The asserted dimension does not match the normalized image.",
                code="IMAGE_DIMENSION_MISMATCH",
            )


def _test_exif_heading(
    camera: CameraProjection, local_frame: LocalFrame, turbines: list[TurbinePlacement]
) -> tuple[CameraProjection, int | None]:
    if turbines_intersect_image(
        local_frame=local_frame, camera=camera, turbines=turbines
    ):
        return camera, None

    # shortcut: remove right-angle guessing once reference-point calibration ships.
    match = camera
    applied_offset = None
    for offset in (90, -90, 180):
        heading = (camera.heading_deg + offset % 360) % 360
        candidate = camera.with_heading(heading)
        if turbines_intersect_image(
            local_frame=local_frame, camera=candidate, turbines=turbines
        ):
            if applied_offset is not None:
                return camera, None
            match, applied_offset = candidate, offset
    return match, applied_offset


def _ground_elevation(
    terrain: DgmElevationLookup,
    easting_m: float,
    northing_m: float,
    *,
    path: str,
    no_data_hint: str,
) -> float:
    try:
        return terrain.elevation_at(easting_m, northing_m)
    except DgmNoData as exc:
        raise invalid_parameter(
            path,
            f"NRW DGM1 has no terrain height at this position. {no_data_hint}",
            code="TERRAIN_NO_DATA",
        ) from exc
    except DgmUnavailable as exc:
        code = "TERRAIN_SERVICE_UNAVAILABLE"
        message = "NRW DGM1 terrain heights could not be loaded. Try again shortly."
        raise VisualizationProblem(
            503,
            code,
            message,
            errors=[{"path": path, "code": code, "message": message}],
        ) from exc


def render_visualization(
    upload: VisualizationUpload, request_id: str
) -> dict[str, object]:
    """Validate the upload and return a rendered PNG with diagnostics."""
    parameters = parse_parameters(upload.parameters)
    image = _load_image(upload)
    with image.image, ExitStack() as resources:
        _check_image(parameters, image)
        terrain = DgmElevationLookup()
        calibration = (
            OrientationCalibration(parameters.reference_points, image, terrain)
            if parameters.reference_points
            else None
        )
        camera = resolve_camera(
            parameters.camera,
            image,
            ground_elevation_at=lambda east, north: _ground_elevation(
                terrain,
                east,
                north,
                path="/camera/position",
                no_data_hint="Supply an explicit camera elevation in DHHN2016 NHN.",
            ),
            solve_orientation=None if calibration is None else calibration.solve,
        )
        try:
            local_frame = LocalFrame(camera.position)
        except (ProjError, ValueError) as exc:
            raise invalid_parameter(
                "/camera/position",
                "Camera position cannot define a local frame in EPSG:25832.",
            ) from exc
        placements = [
            TurbinePlacement(
                base=ProjectedPosition(
                    easting_m=turbine.position.easting_m,
                    northing_m=turbine.position.northing_m,
                    elevation_m=_ground_elevation(
                        terrain,
                        turbine.position.easting_m,
                        turbine.position.northing_m,
                        path=f"/turbines/{index}/position",
                        no_data_hint="Select a turbine within the NRW DGM1 coverage.",
                    ),
                ),
                geometry=TurbineGeometry(
                    hub_height_meters=turbine.hub_height_m,
                    rotor_diameter_meters=turbine.rotor_diameter_m,
                ),
            )
            for index, turbine in enumerate(parameters.turbines)
        ]
        projection = camera.projection
        heading_source = camera.sources[HEADING_PATH]
        heading_offset = None
        if (
            parameters.assume_turbines_in_frame
            and "GPSImgDirection" in heading_source.get("exif_tags", [])
        ):
            projection, heading_offset = _test_exif_heading(
                projection, local_frame, placements
            )
        occlusion = None
        if parameters.occlusion.enabled:
            surface_lookup = DsmLookup()
            resources.callback(surface_lookup.close)
            occlusion = SurfaceOcclusion(
                origin=camera.position,
                lookup=surface_lookup,
                min_distance_m=parameters.occlusion.min_distance_m,
            )
        lighting = None
        blender_render_ms = None
        animation = None
        buffer = resources.enter_context(_ImageBuffer())
        if parameters.visualization == "blender":
            lighting = resolve_lighting(
                camera.position,
                parameters.image.captured_at,
                image.camera_exif.original_timestamp,
            )
            try:
                overlay, blender_render_ms = render_blender_overlay(
                    image.image,
                    local_frame=local_frame,
                    camera=projection,
                    turbines=placements,
                    occlusion=occlusion,
                    lighting=lighting,
                )
            except BlenderRenderError as exc:
                raise VisualizationProblem(*BLENDER_PROBLEMS[exc.code]) from exc
        elif parameters.animation:
            animation = render_turbine_animation(
                image.image,
                buffer,
                local_frame=local_frame,
                camera=projection,
                turbines=placements,
                occlusion=occlusion,
            )
        else:
            overlay = render_turbine_overlay(
                image.image,
                local_frame=local_frame,
                camera=projection,
                turbines=placements,
                occlusion=occlusion,
            )
        occlusion_summary = None
        if occlusion is not None:
            elapsed_s = (
                animation.foreground_elapsed_s
                if animation is not None
                else occlusion.lookup.elapsed_s
            )
            occlusion_summary = {
                "dataset": DSM_DATASET,
                "min_distance_m": occlusion.min_distance_m,
                "elapsed_ms": round(1000 * elapsed_s),
            }
        if animation is not None:
            render_results = animation.turbines
            width, height = animation.size
            mime_type = "image/gif"
        else:
            render_results = overlay.turbines
            width, height = overlay.image.size
            mime_type = "image/png"
            with overlay.image:
                overlay.image.save(buffer, format="PNG")
        encoded = b64encode(buffer.getbuffer()).decode("ascii")

    warnings = [
        {
            "code": "PINHOLE_APPROXIMATION",
            "message": "The projection assumes a distortion-free pinhole camera.",
        },
        {
            "code": "SCHEMATIC_ROTOR_ORIENTATION",
            "message": "The rotor faces the camera in an illustrative pose.",
        },
    ]
    if lighting is not None:
        warnings.append(
            {
                "code": "BLENDER_LIGHTING_ESTIMATED",
                "message": "Model proportions and lighting are approximate.",
            }
        )
        if lighting["source"] == "unspecified":
            warnings.append(
                {
                    "code": "CAPTURE_TIME_UNAVAILABLE",
                    "message": "Capture time unresolved. Using diffuse sky light.",
                }
            )
    if occlusion_summary is not None:
        warnings.append(
            {
                "code": "DSM_OCCLUSION_ESTIMATED",
                "message": "Estimated occlusion uses NRW DOM1 and the camera pose.",
            }
        )
    if parameters.camera.position.elevation.value_m is None:
        warnings.append(
            {
                "code": "CAMERA_HEIGHT_ASSUMED",
                "message": f"Camera height assumes {CAMERA_HEIGHT_ABOVE_GROUND_M:.2f} "
                "metres above NRW DGM1 terrain.",
                "offset_m": CAMERA_HEIGHT_ABOVE_GROUND_M,
            }
        )
    if heading_source.get("xmp_tags"):
        warnings.append(
            {
                "code": "DJI_HEADING_ESTIMATED",
                "message": "DJI gimbal yaw is used as a true-north estimate.",
            }
        )
    if "GPSDateStamp" in heading_source.get("exif_tags", []):
        warnings.append(
            {
                "code": "EXIF_MAGNETIC_HEADING_CORRECTED",
                "message": "Declination corrected. Compass errors may remain.",
            }
        )
    if "FocalLengthIn35mmFilm" in camera.sources["/intrinsics/fx_px"].get(
        "exif_tags", []
    ):
        warnings.append(
            {
                "code": "EXIF_APPROXIMATE_FOV",
                "message": "Field of view was estimated from the 35 mm equivalent.",
            }
        )
    roll_tags = camera.sources["/orientation/roll_deg"].get("exif_tags", [])
    if "AccelerationVector" in roll_tags and "Orientation" not in roll_tags:
        warnings.append(
            {
                "code": "EXIF_ROLL_INFERRED_FROM_GRAVITY",
                "message": "Roll was inferred from the phone's gravity vector "
                "because the photo's orientation tag is unusable. Check that "
                "vertical objects look upright.",
            }
        )
    if calibration is not None:
        warnings.extend(calibration_warnings(calibration))
    camera_used = camera.used
    camera_sources = camera.sources
    if heading_offset is not None:
        camera_used = {
            **camera_used,
            "orientation": {
                **camera_used["orientation"],
                "heading_deg": projection.heading_deg,
            },
        }
        camera_sources = {
            **camera_sources,
            HEADING_PATH: {
                **heading_source,
                "source": "derived",
                "input_paths": [HEADING_TEST_INPUT],
            },
        }
        warnings.append(
            {
                "code": "EXIF_HEADING_TEST_ADJUSTED",
                "message": "The test mode rotated the EXIF heading to fit the frame.",
                "path": HEADING_TEST_INPUT,
                "original_heading_deg": camera.projection.heading_deg,
                "offset_deg": heading_offset,
            }
        )
    outcome_warnings = {
        "outside_frame": (
            "TURBINE_OUTSIDE_FRAME",
            "Turbine geometry is outside the photo.",
        ),
        "behind_camera": (
            "TURBINE_BEHIND_CAMERA",
            "Turbine geometry is behind the camera.",
        ),
        "occluded": (
            "TURBINE_OCCLUDED",
            "NRW DOM1 masks the entire in-frame silhouette of this turbine.",
        ),
    }
    turbines = []
    style = (
        {"color_hex": "#D7DADD", "category": "model"}
        if parameters.visualization == "blender"
        else {"color_hex": OVERLAY_COLOR_HEX, "category": "uniform"}
    )
    for index, (turbine, placement, result) in enumerate(
        zip(parameters.turbines, placements, render_results, strict=True)
    ):
        description = {
            "id": turbine.id,
            "label": turbine.name or f"Turbine {index + 1}",
            "status": turbine.status,
            "source": turbine.source.model_dump(exclude_none=True),
            "outcome": result.outcome,
            "base_elevation": {
                "value_m": placement.base.elevation_m,
                "datum": VERTICAL_DATUM,
                "source": "backend_model",
                "dataset": DGM_DATASET,
            },
            "style": style,
        }
        if result.projected_hub_px is not None:
            x, y = result.projected_hub_px
            description["projected_hub_px"] = {"x_px": x, "y_px": y}
        if result.hidden_fraction is not None:
            description["occlusion"] = {
                "status": "applied",
                "hidden_fraction": result.hidden_fraction,
            }
        if result.occlusion_skipped is not None:
            description["occlusion"] = {
                "status": "skipped",
                "reason": result.occlusion_skipped,
            }
            warnings.append(
                {
                    "code": "DSM_OCCLUSION_SKIPPED",
                    "message": "The turbine was rendered without occlusion. "
                    + OCCLUSION_SKIP_MESSAGES[result.occlusion_skipped],
                    "path": f"/turbines/{index}",
                    "turbine_id": turbine.id,
                }
            )
        turbines.append(description)
        if result.outcome in outcome_warnings:
            code, message = outcome_warnings[result.outcome]
            warnings.append(
                {
                    "code": code,
                    "message": message,
                    "path": f"/turbines/{index}",
                    "turbine_id": turbine.id,
                }
            )
    if all(
        result.outcome in {"outside_frame", "behind_camera"}
        for result in render_results
    ):
        warnings.append(
            {
                "code": "NO_TURBINES_DRAWN",
                "message": "No selected turbines intersect the photo.",
            }
        )

    response = {
        "api_version": VERSION,
        "request_id": request_id,
        "visualization": parameters.visualization,
        "image": {
            "mime_type": mime_type,
            "encoding": "base64",
            "data": encoded,
            "width_px": width,
            "height_px": height,
        },
        "camera_used": camera_used,
        "camera_value_sources": camera_sources,
        "turbines": turbines,
        "warnings": warnings,
        "calibration": {"applied": False}
        if calibration is None
        else calibration.summary,
    }
    if occlusion_summary is not None:
        response["occlusion"] = occlusion_summary
    if animation is not None:
        response["animation"] = {
            "fps": FRAMES_PER_SECOND,
            "rotor_rpm": ROTOR_RPM,
            "loop_duration_ms": LOOP_DURATION_MS,
            "source_width_px": image.width_px,
            "source_height_px": image.height_px,
        }
    if lighting is not None:
        response["lighting"] = lighting
        response["blender_render_ms"] = blender_render_ms
    return response
