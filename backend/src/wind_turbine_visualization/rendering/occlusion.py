"""Project a DOM1 foreground occlusion mask onto the schematic turbine plane."""

import math
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from itertools import pairwise

from wind_turbine_visualization.camera.projection import CameraProjection, PixelPoint
from wind_turbine_visualization.geo.coordinates import ProjectedPosition
from wind_turbine_visualization.geo.dsm import (
    SURFACE_TILE_SIZE_M,
    DsmLookup,
    SurfaceTile,
)
from wind_turbine_visualization.rendering.turbine_geometry import (
    Point3D,
    TurbineGeometry,
)

# Spacing in the turbine plane, independent of photo resolution and camera roll.
_PROFILE_SPACING_M = 1.0
# Keep the cells at the target out of the foreground, including self-returns.
_TARGET_MARGIN_M = 1.5


def _ray_cells(
    origin: ProjectedPosition,
    east_m: float,
    north_m: float,
    entry: float,
    end: float,
    *,
    spacing_m: int = 1,
) -> Iterator[tuple[int, int, float, float]]:
    """Yield the grid indices and ray intervals for cells with positive intersection."""
    origin_east, origin_north = origin.easting_m, origin.northing_m
    east = math.floor((origin_east + entry * east_m) / spacing_m)
    north = math.floor((origin_north + entry * north_m) / spacing_m)
    step_east = 1 if east_m > 0 else -1
    step_north = 1 if north_m > 0 else -1
    boundary_east = (east + (step_east > 0)) * spacing_m
    boundary_north = (north + (step_north > 0)) * spacing_m
    inverse_east = 1 / east_m if east_m else 0
    inverse_north = 1 / north_m if north_m else 0
    next_east = (boundary_east - origin_east) * inverse_east if east_m else math.inf
    next_north = (
        (boundary_north - origin_north) * inverse_north if north_m else math.inf
    )
    stride_east = spacing_m * step_east
    stride_north = spacing_m * step_north

    while entry < end:
        exit_at = min(next_east, next_north, end)
        if exit_at > entry:
            yield east, north, entry, exit_at
        # Use absolute grid boundaries so tile and metre traversals agree at corners.
        if next_east <= exit_at:
            east += step_east
            boundary_east += stride_east
            next_east = (boundary_east - origin_east) * inverse_east
        if next_north <= exit_at:
            north += step_north
            boundary_north += stride_north
            next_north = (boundary_north - origin_north) * inverse_north
        entry = max(entry, exit_at)


def _horizon_height(
    cell_height: Callable[[int, int], float],
    origin: ProjectedPosition,
    ray: tuple[float, float, float, float],
    *,
    lowest_up_m: float,
    highest_up_m: float,
) -> float:
    """Find the greatest apparent surface height on the target plane, in local up."""
    horizon = lowest_up_m
    for east, north, entry, exit_at in _ray_cells(origin, *ray):
        height_m = cell_height(east, north) - origin.elevation_m
        # Each cell is constant-height. Use the end of its ray interval with
        # the greatest elevation angle, even when the surface is below eye level.
        if height_m > 0:
            apparent_up_m = height_m / entry if entry else math.inf
        else:
            apparent_up_m = height_m / exit_at
        horizon = max(horizon, apparent_up_m)
    return min(horizon, highest_up_m)


@dataclass(frozen=True)
class SurfaceOcclusion:
    """Build foreground masks using the same optical centre as the renderer."""

    origin: ProjectedPosition
    lookup: DsmLookup
    min_distance_m: float

    def hidden_polygons(
        self,
        *,
        turbine_base: ProjectedPosition,
        base_local: Point3D,
        geometry: TurbineGeometry,
        camera: CameraProjection,
    ) -> list[tuple[PixelPoint, ...]]:
        """Return clipped foreground strips in normalized image coordinates.

        For each horizontal position on the vertical turbine plane, trace a
        ray across the intervening raster cells. The maximum elevation angle
        defines one cutoff for all heights on that ray. Join the cutoffs with
        strips and project them using the same intrinsics and pose as the rotor.
        Raise DsmSkipped if a traversed cell or the request budget is unavailable.
        """
        delta_east = turbine_base.easting_m - self.origin.easting_m
        delta_north = turbine_base.northing_m - self.origin.northing_m
        distance_m = math.hypot(delta_east, delta_north)
        half_width_m = geometry.rotor_radius_meters + _PROFILE_SPACING_M
        if not distance_m or math.hypot(distance_m, half_width_m) <= (
            self.min_distance_m + _TARGET_MARGIN_M
        ):
            return []

        grid_right = delta_north / distance_m, -delta_east / distance_m
        local_distance_m = math.hypot(base_local[0], base_local[1])
        local_right = (
            base_local[1] / local_distance_m,
            -base_local[0] / local_distance_m,
        )
        grid_endpoints = (
            (self.origin.easting_m, self.origin.northing_m),
            (
                turbine_base.easting_m - half_width_m * grid_right[0],
                turbine_base.northing_m - half_width_m * grid_right[1],
            ),
            (
                turbine_base.easting_m + half_width_m * grid_right[0],
                turbine_base.northing_m + half_width_m * grid_right[1],
            ),
        )
        eastings, northings = zip(*grid_endpoints, strict=True)
        bounds = (
            math.floor(min(eastings)),
            math.floor(min(northings)),
            math.floor(max(eastings)) + 1,
            math.floor(max(northings)) + 1,
        )
        lowest_up_m = base_local[2] + min(0, geometry.blade_tip_clearance_meters) - 1
        highest_up_m = base_local[2] + geometry.total_height_meters + 1
        segment_count = math.ceil(2 * half_width_m / _PROFILE_SPACING_M)
        offsets = [
            half_width_m * (2 * index / segment_count - 1)
            for index in range(segment_count + 1)
        ]
        rays = []
        for across_m in offsets:
            east_m = delta_east + across_m * grid_right[0]
            north_m = delta_north + across_m * grid_right[1]
            length_m = math.hypot(east_m, north_m)
            rays.append(
                (
                    east_m,
                    north_m,
                    self.min_distance_m / length_m,
                    1 - _TARGET_MARGIN_M / length_m,
                )
            )

        if self.lookup.needs_tiles(bounds):
            tiles: set[SurfaceTile] = set()
            for ray in rays:
                self.lookup.check_deadline()
                tiles.update(
                    (east, north)
                    for east, north, _, _ in _ray_cells(
                        self.origin, *ray, spacing_m=SURFACE_TILE_SIZE_M
                    )
                )
            self.lookup.prepare_tiles(tiles)
            coverage = nullcontext(self.lookup)
        else:
            coverage = self.lookup.window(bounds)

        profile: list[tuple[float, float]] = []
        with coverage as grid:
            cell_height = grid.cell_height
            for across_m, ray in zip(offsets, rays, strict=True):
                self.lookup.check_deadline()
                height_m = _horizon_height(
                    cell_height,
                    self.origin,
                    ray,
                    lowest_up_m=lowest_up_m,
                    highest_up_m=highest_up_m,
                )
                profile.append((across_m, height_m))

        def camera_point(across_m: float, up_m: float) -> Point3D:
            return camera.to_camera(
                (
                    base_local[0] + across_m * local_right[0],
                    base_local[1] + across_m * local_right[1],
                    up_m,
                )
            )

        strips = []
        for (left_m, left_up_m), (right_m, right_up_m) in pairwise(profile):
            if left_up_m == right_up_m == lowest_up_m:
                continue
            pixels = camera.clip_and_project_polygon(
                (
                    camera_point(left_m, lowest_up_m),
                    camera_point(right_m, lowest_up_m),
                    camera_point(right_m, right_up_m),
                    camera_point(left_m, left_up_m),
                )
            )
            if pixels:
                strips.append(pixels)
        self.lookup.check_deadline()
        return strips
