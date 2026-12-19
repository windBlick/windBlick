"""Project a DOM1 foreground occlusion mask onto the schematic turbine plane."""

import math
from dataclasses import dataclass
from itertools import pairwise

from wind_turbine_visualization.camera.projection import CameraProjection, PixelPoint
from wind_turbine_visualization.geo.coordinates import ProjectedPosition
from wind_turbine_visualization.geo.dsm import DsmLookup, SurfaceGrid
from wind_turbine_visualization.rendering.turbine_geometry import (
    Point3D,
    TurbineGeometry,
)

# Spacing in the turbine plane, independent of photo resolution and camera roll.
_PROFILE_SPACING_M = 1.0
# Keep the cells at the target out of the foreground, including self-returns.
_TARGET_MARGIN_M = 1.5


def _grid_steps(
    origin: float, delta: float, entry: float
) -> tuple[int, int, float, float]:
    cell = math.floor(origin + entry * delta)
    if delta == 0:
        return cell, 0, math.inf, math.inf
    step = 1 if delta > 0 else -1
    boundary = cell + (step > 0)
    return cell, step, (boundary - origin) / delta, 1 / abs(delta)


def _horizon_height(
    grid: SurfaceGrid,
    origin: ProjectedPosition,
    east_m: float,
    north_m: float,
    *,
    min_distance_m: float,
    lowest_up_m: float,
    highest_up_m: float,
) -> float:
    """Find the greatest apparent surface height on the target plane, in local up."""
    ray_length_m = math.hypot(east_m, north_m)
    if ray_length_m <= min_distance_m + _TARGET_MARGIN_M:
        return lowest_up_m
    entry = min_distance_m / ray_length_m
    end = 1 - _TARGET_MARGIN_M / ray_length_m

    east, step_east, next_east, stride_east = _grid_steps(
        origin.easting_m, east_m, entry
    )
    north, step_north, next_north, stride_north = _grid_steps(
        origin.northing_m, north_m, entry
    )
    horizon = lowest_up_m
    while entry < end:
        exit_at = min(next_east, next_north, end)
        if exit_at > entry:
            height_m = grid.cell_height(east, north) - origin.elevation_m
            # Each cell is constant-height. Use the end of its ray interval with
            # the greatest elevation angle, even when the surface is below eye level.
            if height_m > 0:
                apparent_up_m = height_m / entry if entry else math.inf
            else:
                apparent_up_m = height_m / exit_at
            horizon = max(horizon, apparent_up_m)
        if next_east <= exit_at:
            east += step_east
            next_east += stride_east
        if next_north <= exit_at:
            north += step_north
            next_north += stride_north
        entry = max(entry, exit_at)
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
        profile: list[tuple[float, float]] = []
        with self.lookup.window(bounds) as grid:
            for index in range(segment_count + 1):
                self.lookup.check_deadline()
                across_m = half_width_m * (2 * index / segment_count - 1)
                height_m = _horizon_height(
                    grid,
                    self.origin,
                    delta_east + across_m * grid_right[0],
                    delta_north + across_m * grid_right[1],
                    min_distance_m=self.min_distance_m,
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
