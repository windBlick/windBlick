"""Draw schematic turbine geometry on a normalized photograph."""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from time import perf_counter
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
    base: Point3D,
    geometry: TurbineGeometry,
    camera: CameraProjection,
    rotor_phase_deg: float = 0,
) -> Iterator[tuple[tuple[PixelPoint, ...], bool]]:
    for polygon in geometry.silhouette_polygons(
        observer_east_m=-base[0],
        observer_north_m=-base[1],
        rotor_phase_deg=rotor_phase_deg,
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


def foreground_for_turbine(
    turbine: TurbinePlacement,
    base: Point3D,
    camera: CameraProjection,
    occlusion: SurfaceOcclusion | None,
) -> tuple[list[tuple[PixelPoint, ...]], SkipReason | None]:
    """Resolve the foreground mask or report why its terrain lookup failed."""
    if occlusion is None:
        return [], None
    try:
        return occlusion.hidden_polygons(
            turbine_base=turbine.base,
            base_local=base,
            geometry=turbine.geometry,
            camera=camera,
        ), None
    except DsmSkipped as exc:
        return [], exc.reason


def remove_foreground(
    alpha: Image.Image,
    hidden: list[tuple[PixelPoint, ...]],
    left: int,
    top: int,
) -> float:
    """Clear hidden pixels of a cropped alpha mask and return their fraction."""
    if not hidden:
        return 0.0
    total = alpha.width * alpha.height - alpha.histogram()[0]
    if not total:
        return 0.0
    draw = ImageDraw.Draw(alpha)
    for polygon in hidden:
        draw.polygon([(round(x) - left, round(y) - top) for x, y in polygon], fill=0)
    removed = alpha.histogram()[0] - (alpha.width * alpha.height - total)
    return removed / total


def _paste_visible_turbine(
    image: Image.Image,
    silhouette: list[list[tuple[int, int]]],
    hidden: list[tuple[PixelPoint, ...]],
    color: str | int,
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
        hidden_fraction = remove_foreground(mask, hidden, left, top)
        if hidden_fraction < 1:
            image.paste(color, (left, top, right, bottom), mask)
    return hidden_fraction


class SchematicScene:
    """Project schematic frames from one viewpoint, sharing foreground queries."""

    def __init__(
        self,
        *,
        local_frame: LocalFrame,
        camera: CameraProjection,
        turbines: Sequence[TurbinePlacement],
        occlusion: SurfaceOcclusion | None,
        raster_size: tuple[int, int],
    ) -> None:
        self._camera = camera
        self._turbines = turbines
        self._occlusion = occlusion
        self._raster_size = raster_size
        width, height = camera.image_size
        self._scale_x = raster_size[0] / width
        self._scale_y = raster_size[1] / height
        self._bases = [local_frame.to_local(turbine.base) for turbine in turbines]
        self._draw_order = sorted(
            range(len(turbines)),
            key=lambda index: math.hypot(*self._bases[index]),
            reverse=True,
        )
        self._foreground: dict[
            int, tuple[list[tuple[PixelPoint, ...]], SkipReason | None]
        ] = {}
        self.foreground_elapsed_s = 0.0

    def _scale_pixel(self, point: PixelPoint) -> PixelPoint:
        x, y = point
        # Match the pixel-centre mapping of the resized photograph.
        return (
            x * self._scale_x + (self._scale_x - 1) / 2,
            y * self._scale_y + (self._scale_y - 1) / 2,
        )

    def _foreground_at(
        self, index: int
    ) -> tuple[list[tuple[PixelPoint, ...]], SkipReason | None]:
        if index not in self._foreground:
            start = perf_counter()
            hidden, skipped = foreground_for_turbine(
                self._turbines[index], self._bases[index], self._camera, self._occlusion
            )
            self.foreground_elapsed_s += perf_counter() - start
            self._foreground[index] = (
                [
                    tuple(self._scale_pixel(point) for point in polygon)
                    for polygon in hidden
                ],
                skipped,
            )
        return self._foreground[index]

    def draw_frame(
        self,
        raster: Image.Image,
        *,
        rotor_phase_deg: float = 0,
        color: str | int = OVERLAY_COLOR_HEX,
    ) -> tuple[TurbineRenderResult, ...]:
        """Composite in place and report results in normalized photo coordinates."""
        if raster.size != self._raster_size:
            raise ValueError("Frame size must match the schematic scene")
        draw = ImageDraw.Draw(raster)
        results: dict[int, TurbineRenderResult] = {}
        for index in self._draw_order:
            base = self._bases[index]
            geometry = self._turbines[index].geometry
            hub_px = self._camera.project(_offset(base, geometry.hub_position))
            silhouette = []
            in_front = False
            for pixels, polygon_in_front in _project_silhouette(
                base, geometry, self._camera, rotor_phase_deg
            ):
                in_front |= polygon_in_front
                if pixels:
                    silhouette.append(
                        [
                            (round(x), round(y))
                            for x, y in map(self._scale_pixel, pixels)
                        ]
                    )
            if not silhouette:
                results[index] = TurbineRenderResult(
                    "outside_frame" if in_front else "behind_camera", hub_px
                )
                continue

            hidden, skipped = self._foreground_at(index)
            if hidden:
                hidden_fraction = _paste_visible_turbine(
                    raster, silhouette, hidden, color
                )
            else:
                for polygon in silhouette:
                    draw.polygon(polygon, fill=color)
                hidden_fraction = (
                    0.0 if self._occlusion is not None and skipped is None else None
                )
            results[index] = TurbineRenderResult(
                "occluded" if hidden_fraction == 1 else "drawn",
                hub_px,
                hidden_fraction,
                skipped,
            )
        return tuple(results[index] for index in range(len(self._turbines)))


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
    scene = SchematicScene(
        local_frame=local_frame,
        camera=camera,
        turbines=turbines,
        occlusion=occlusion,
        raster_size=rendered.size,
    )
    return OverlayResult(rendered, scene.draw_frame(rendered))
