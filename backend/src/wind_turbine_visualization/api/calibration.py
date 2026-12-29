"""Resolve reference-point heights and fit the camera orientation for a request."""

import math

from wind_turbine_visualization.api.camera_resolution import SolvedOrientation
from wind_turbine_visualization.api.parameters import ReferencePoint
from wind_turbine_visualization.api.problems import (
    VisualizationProblem,
    invalid_parameter,
)
from wind_turbine_visualization.calibration.orientation import (
    CalibrationResult,
    Correspondence,
    DegenerateReferencePoints,
    calibrate_orientation,
)
from wind_turbine_visualization.camera.projection import CameraIntrinsics
from wind_turbine_visualization.geo.coordinates import LocalFrame, ProjectedPosition
from wind_turbine_visualization.geo.dgm import (
    DGM_DATASET,
    DgmElevationLookup,
    DgmNoData,
    DgmUnavailable,
)
from wind_turbine_visualization.geo.dsm import DSM_DATASET, DsmLookup, DsmSkipped
from wind_turbine_visualization.image.normalization import NormalizedImage

# Residuals above this angle mean the points contradict each other or the camera.
MAX_RMS_ERROR_DEG = 1.5
# Closer points turn a few metres of GPS error into several degrees.
NEAR_POINT_DISTANCE_M = 100.0
# A larger height step around a surface point indicates a roof edge or vegetation.
UNCERTAIN_SURFACE_STEP_M = 2.0
# A larger change from the supplied or EXIF heading deserves a second look.
LARGE_HEADING_CHANGE_DEG = 45.0


class OrientationCalibration:
    """Fit one request's reference points and keep the diagnostics.

    Pass solve to the camera resolution, then read summary.
    """

    def __init__(
        self,
        points: list[ReferencePoint],
        image: NormalizedImage,
        terrain: DgmElevationLookup,
    ) -> None:
        for index, point in enumerate(points):
            pixel = point.image_point
            if pixel.x_px > image.width_px - 1 or pixel.y_px > image.height_px - 1:
                raise invalid_parameter(
                    f"/reference_points/{index}/image_point",
                    "The point must be inside the normalized image.",
                )
        self._points = points
        self._terrain = terrain
        self.summary: dict[str, object] = {"applied": False}
        self.near_ids: list[str] = []
        self.uncertain_height_ids: list[str] = []
        self.roll_assumed = False
        self.heading_change_deg: float | None = None

    def _ground_height(self, index: int, point: ReferencePoint) -> float:
        position = point.map_position
        path = f"/reference_points/{index}/map_position"
        try:
            return self._terrain.elevation_at(position.easting_m, position.northing_m)
        except DgmNoData as exc:
            raise invalid_parameter(
                path,
                "NRW DGM1 has no terrain height at this point.",
                code="TERRAIN_NO_DATA",
            ) from exc
        except DgmUnavailable as exc:
            raise VisualizationProblem(
                503,
                "TERRAIN_SERVICE_UNAVAILABLE",
                "NRW DGM1 terrain heights could not be loaded. Try again shortly.",
            ) from exc

    def _surface_height(
        self, index: int, point: ReferencePoint, surface: DsmLookup
    ) -> float:
        east = math.floor(point.map_position.easting_m)
        north = math.floor(point.map_position.northing_m)
        try:
            with surface.window((east - 1, north - 1, east + 2, north + 2)) as grid:
                height = grid.cell_height(east, north)
                neighbours = [
                    grid.cell_height(east + column, north + row)
                    for column in (-1, 0, 1)
                    for row in (-1, 0, 1)
                ]
        except DsmSkipped as exc:
            if exc.reason == "no_data":
                raise invalid_parameter(
                    f"/reference_points/{index}/map_position",
                    "NRW DOM1 has no surface height at this point.",
                    code="SURFACE_NO_DATA",
                ) from exc
            raise VisualizationProblem(
                503,
                "SURFACE_SERVICE_UNAVAILABLE",
                "NRW DOM1 surface heights could not be loaded. Try again shortly.",
            ) from exc
        if max(neighbours) - min(neighbours) > UNCERTAIN_SURFACE_STEP_M:
            self.uncertain_height_ids.append(point.id)
        return height

    def _heights(self) -> list[float]:
        surface = DsmLookup()
        try:
            return [
                self._ground_height(index, point)
                if point.height_reference == "ground"
                else self._surface_height(index, point, surface)
                for index, point in enumerate(self._points)
            ]
        finally:
            surface.close()

    def solve(
        self,
        camera: ProjectedPosition,
        intrinsics: CameraIntrinsics,
        initial: dict[str, float],
    ) -> SolvedOrientation:
        """Fit the orientation at this camera position and fill the summary."""
        local_frame = LocalFrame(camera)
        heights = self._heights()
        correspondences = [
            Correspondence(
                point_enu_m=local_frame.to_local(
                    ProjectedPosition(
                        easting_m=point.map_position.easting_m,
                        northing_m=point.map_position.northing_m,
                        elevation_m=height,
                    )
                ),
                pixel=(point.image_point.x_px, point.image_point.y_px),
            )
            for point, height in zip(self._points, heights, strict=True)
        ]
        try:
            result = calibrate_orientation(correspondences, intrinsics, **initial)
        except DegenerateReferencePoints as exc:
            raise invalid_parameter(
                "/reference_points", str(exc), code="CALIBRATION_DEGENERATE"
            ) from exc
        self._reject_inconsistent(result, intrinsics)

        distances = [math.hypot(*item.point_enu_m[:2]) for item in correspondences]
        self.near_ids = [
            point.id
            for point, distance in zip(self._points, distances, strict=True)
            if distance < NEAR_POINT_DISTANCE_M
        ]
        self.roll_assumed = not result.roll_solved and "roll_deg" not in initial
        if "heading_deg" in initial:
            difference = result.heading_deg - initial["heading_deg"]
            self.heading_change_deg = (difference + 180) % 360 - 180
        solved = ("heading_deg", "pitch_deg") + (
            ("roll_deg",) if result.roll_solved else ()
        )
        self.summary = {
            "applied": True,
            "solved": list(solved),
            "initial_orientation": initial,
            "rms_error_px": result.rms_error_px,
            "points": [
                {
                    "id": point.id,
                    "height_reference": point.height_reference,
                    "elevation_m": height,
                    "dataset": DGM_DATASET
                    if point.height_reference == "ground"
                    else DSM_DATASET,
                    "distance_m": distance,
                    "projected_px": {"x_px": pixel[0], "y_px": pixel[1]},
                    "error_px": error,
                }
                for point, height, distance, pixel, error in zip(
                    self._points,
                    heights,
                    distances,
                    result.projected_px,
                    result.errors_px,
                    strict=True,
                )
            ],
        }
        return SolvedOrientation(
            {
                "heading_deg": result.heading_deg,
                "pitch_deg": result.pitch_deg,
                "roll_deg": result.roll_deg,
            },
            solved,
        )

    def _reject_inconsistent(
        self, result: CalibrationResult, intrinsics: CameraIntrinsics
    ) -> None:
        limit_px = intrinsics.fx_px * math.tan(math.radians(MAX_RMS_ERROR_DEG))
        if result.rms_error_px <= limit_px:
            return
        raise VisualizationProblem(
            422,
            "CALIBRATION_INCONSISTENT",
            "The reference points do not fit one camera orientation.",
            errors=[
                {
                    "path": f"/reference_points/{index}",
                    "code": "CALIBRATION_INCONSISTENT",
                    "message": "This point is behind the camera."
                    if math.isinf(error)
                    else f"Remaining error: {error:.0f} px.",
                }
                for index, error in enumerate(result.errors_px)
            ],
        )


def calibration_warnings(
    calibration: OrientationCalibration,
) -> list[dict[str, object]]:
    """Qualify a calibrated result with the limits of its reference points."""
    warnings: list[dict[str, object]] = []
    point_count = len(calibration.summary["points"])
    if point_count == 1:
        warnings.append(
            {
                "code": "CALIBRATION_UNCHECKED",
                "message": "One point always fits exactly. Add more to check it.",
            }
        )
    if calibration.roll_assumed:
        warnings.append(
            {
                "code": "CALIBRATION_ROLL_ASSUMED",
                "message": "Roll is unknown and assumed level. Add a second point "
                "far from the first one.",
            }
        )
    if calibration.near_ids:
        warnings.append(
            {
                "code": "CALIBRATION_POINT_NEAR",
                "message": f"Points closer than {NEAR_POINT_DISTANCE_M:.0f} m are "
                "sensitive to camera position errors: "
                + ", ".join(calibration.near_ids),
            }
        )
    if calibration.uncertain_height_ids:
        warnings.append(
            {
                "code": "CALIBRATION_HEIGHT_UNCERTAIN",
                "message": "The surface height changes sharply around these points: "
                + ", ".join(calibration.uncertain_height_ids),
            }
        )
    change = calibration.heading_change_deg
    if change is not None and abs(change) > LARGE_HEADING_CHANGE_DEG:
        warnings.append(
            {
                "code": "CALIBRATION_LARGE_HEADING_CHANGE",
                "message": f"Calibration turned the heading by {change:.0f} degrees. "
                "Check the reference points.",
            }
        )
    return warnings
