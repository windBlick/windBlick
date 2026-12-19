"""Draw schematic turbine geometry on a normalized photograph."""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageDraw

from wind_turbine_visualization.camera.projection import CameraProjection, PixelPoint
from wind_turbine_visualization.geo.coordinates import LocalFrame, ProjectedPosition
from wind_turbine_visualization.geo.dsm import DsmSkipped, SkipReason
from wind_turbine_visualization.rendering.occlusion import SurfaceOcclusion
from wind_turbine_visualization.rendering.turbine_geometry import (
    Point3D,
    TurbineGeometry,
)

OVERLAY_COLOR_HEX = "#2563EB"


@dataclass(frozen=True, kw_only=True)
class TurbinePlacement:
    """Schematic geometry and the surveyed or supplied position of its tower base."""

    base: ProjectedPosition
    geometry: TurbineGeometry


@dataclass(frozen=True)
class TurbineRenderResult:
    """Draw outcome and projected hub in subpixel raster coordinates, if available."""

    outcome: Literal["drawn", "outside_frame", "behind_camera", "occluded"]
    projected_hub_px: tuple[float, float] | None
    hidden_fraction: float | None = None
    occlusion_skipped: SkipReason | None = None


@dataclass(frozen=True)
class OverlayResult:
    """Composite image and per-turbine results in the original input order."""

    image: Image.Image
    turbines: tuple[TurbineRenderResult, ...]


def _offset(base: Point3D, point: Point3D) -> Point3D:
    base_east, base_north, base_up = base
    east, north, up = point
    return base_east + east, base_north + north, base_up + up


def _project_silhouette(
    base: Point3D, geometry: TurbineGeometry, camera: CameraProjection
) -> Iterator[tuple[tuple[PixelPoint, ...], bool]]:
    for polygon in geometry.silhouette_polygons(
        observer_east_m=-base[0], observer_north_m=-base[1]
    ):
        vertices = tuple(camera.to_camera(_offset(base, point)) for point in polygon)
        yield (
            camera.clip_and_project_polygon(vertices),
            any(depth > 0 for _, _, depth in vertices),
        )


def turbines_intersect_image(
    *,
    local_frame: LocalFrame,
    camera: CameraProjection,
    turbines: Sequence[TurbinePlacement],
) -> bool:
    """Check whether any turbine silhouette intersects the normalized raster."""
    return any(
        pixels
        for turbine in turbines
        for pixels, _ in _project_silhouette(
            local_frame.to_local(turbine.base), turbine.geometry, camera
        )
    )


def _paste_visible_turbine(
    image: Image.Image,
    silhouette: list[list[tuple[int, int]]],
    hidden: list[tuple[PixelPoint, ...]],
) -> float:
    # Allocate a mask only for the clipped silhouette's bounding rectangle.
    x_values, y_values = zip(
        *(point for polygon in silhouette for point in polygon), strict=True
    )
    left, top = min(x_values), min(y_values)
    right, bottom = max(x_values) + 1, max(y_values) + 1
    with Image.new("L", (right - left, bottom - top)) as mask:
        draw = ImageDraw.Draw(mask)
        for polygon in silhouette:
            draw.polygon([(x - left, y - top) for x, y in polygon], fill=255)
        total = mask.histogram()[255]
        for polygon in hidden:
            draw.polygon(
                [(round(x) - left, round(y) - top) for x, y in polygon], fill=0
            )
        visible = mask.histogram()[255]
        if visible:
            image.paste(OVERLAY_COLOR_HEX, (left, top, right, bottom), mask)
    return (total - visible) / total


def render_turbine_overlay(
    photo: Image.Image,
    *,
    local_frame: LocalFrame,
    camera: CameraProjection,
    turbines: Sequence[TurbinePlacement],
    occlusion: SurfaceOcclusion | None = None,
) -> OverlayResult:
    """Draw towers and three-blade rotors on a normalized image copy.

    Use the optical-centre frame and intrinsics for this exact raster. Apply
    a vertical rotor plane facing the optical centre and draw farther bases
    first, preserving input order for ties. An optional DOM1 mask clips only
    each turbine's own pixels. The result omits source image metadata.
    Raise ValueError if the raster size does not match the intrinsics.
    """
    if photo.size != camera.image_size:
        raise ValueError("Photo size must match the camera intrinsics")

    rendered = photo.convert("RGBA" if photo.has_transparency_data else "RGB")
    rendered.info.clear()
    draw = ImageDraw.Draw(rendered)
    bases = [local_frame.to_local(turbine.base) for turbine in turbines]
    draw_order = sorted(
        range(len(turbines)), key=lambda index: math.hypot(*bases[index]), reverse=True
    )
    results: dict[int, TurbineRenderResult] = {}

    for index in draw_order:
        base = bases[index]
        geometry = turbines[index].geometry
        hub_px = camera.project(_offset(base, geometry.hub_position))
        silhouette = []
        in_front = False
        for pixels, polygon_in_front in _project_silhouette(base, geometry, camera):
            in_front |= polygon_in_front
            if pixels:
                silhouette.append([(round(x), round(y)) for x, y in pixels])
        if not silhouette:
            results[index] = TurbineRenderResult(
                "outside_frame" if in_front else "behind_camera", hub_px
            )
            continue

        hidden = []
        skipped = None
        if occlusion is not None:
            try:
                hidden = occlusion.hidden_polygons(
                    turbine_base=turbines[index].base,
                    base_local=base,
                    geometry=geometry,
                    camera=camera,
                )
            except DsmSkipped as exc:
                skipped = exc.reason

        if hidden:
            hidden_fraction = _paste_visible_turbine(rendered, silhouette, hidden)
        else:
            for polygon in silhouette:
                draw.polygon(polygon, fill=OVERLAY_COLOR_HEX)
            hidden_fraction = 0.0 if occlusion is not None and skipped is None else None
        results[index] = TurbineRenderResult(
            "occluded" if hidden_fraction == 1 else "drawn",
            hub_px,
            hidden_fraction,
            skipped,
        )

    return OverlayResult(
        rendered, tuple(results[index] for index in range(len(turbines)))
    )
