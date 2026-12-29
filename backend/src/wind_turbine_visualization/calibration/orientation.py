"""Estimate camera orientation from matched photo pixels and 3D points.

Camera position and intrinsics are fixed. Only heading, pitch and, with two
well-separated points, roll are solved.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from scipy.optimize import least_squares

from wind_turbine_visualization.camera.projection import (
    CameraIntrinsics,
    CameraProjection,
    PixelPoint,
)

# Below this angle between two sightlines, roll is too weakly constrained.
MIN_ROLL_SEPARATION_DEG = 10.0
# A point almost straight above or below the camera says little about heading.
MIN_HORIZONTAL_DISTANCE_M = 2.0
_PITCH_LIMIT_DEG = 89.0
_ROLL_LIMIT_DEG = 179.0
# The photo is upright, so a much larger roll only hides swapped points.
MAX_ROLL_CORRECTION_DEG = 45.0
_HEADING_STARTS_DEG = tuple(range(0, 360, 30))


class DegenerateReferencePoints(ValueError):
    """The points cannot constrain the camera orientation."""


@dataclass(frozen=True, kw_only=True)
class Correspondence:
    """One image pixel and the same feature as an east/north/up offset in metres."""

    point_enu_m: tuple[float, float, float]
    pixel: PixelPoint


@dataclass(frozen=True, kw_only=True)
class CalibrationResult:
    """Fitted angles in degrees and the remaining error of each point in pixels.

    projected_px is None for a point that ends up behind the camera, and its
    error is then infinite.
    """

    heading_deg: float
    pitch_deg: float
    roll_deg: float
    roll_solved: bool
    projected_px: tuple[PixelPoint | None, ...]
    errors_px: tuple[float, ...]

    @property
    def rms_error_px(self) -> float:
        """Return the root mean square of the per-point pixel errors."""
        return math.sqrt(sum(e * e for e in self.errors_px) / len(self.errors_px))


def _unit(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.hypot(*vector)
    return vector[0] / length, vector[1] / length, vector[2] / length


def _pixel_ray(
    pixel: PixelPoint, intrinsics: CameraIntrinsics
) -> tuple[float, float, float]:
    """Return the unit right/down/forward direction through a pixel."""
    x_px, y_px = pixel
    return _unit(
        (
            (x_px - intrinsics.cx_px) / intrinsics.fx_px,
            (y_px - intrinsics.cy_px) / intrinsics.fy_px,
            1.0,
        )
    )


def _angle_deg(
    first: tuple[float, float, float], second: tuple[float, float, float]
) -> float:
    cosine = math.sumprod(first, second)
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def _wrap_heading(heading_deg: float) -> float:
    wrapped = heading_deg % 360
    # A tiny negative input rounds to exactly 360.
    return 0.0 if wrapped >= 360 else wrapped


def calibrate_orientation(
    correspondences: Sequence[Correspondence],
    intrinsics: CameraIntrinsics,
    *,
    heading_deg: float | None = None,
    pitch_deg: float | None = None,
    roll_deg: float | None = None,
) -> CalibrationResult:
    """Fit the camera orientation to the points with non-linear least squares.

    The optional angles are starting values from EXIF or the user. Heading and
    pitch are always solved. Roll is solved when two sightlines are far enough
    apart, within MAX_ROLL_CORRECTION_DEG of the starting value or of 0.
    Otherwise it keeps the starting value, or 0 if that is unknown.

    Raises:
        DegenerateReferencePoints: there are no points, or one is too close to
            the vertical through the camera.
    """
    if not correspondences:
        raise DegenerateReferencePoints("Provide at least one reference point.")
    if any(
        math.hypot(*item.point_enu_m[:2]) < MIN_HORIZONTAL_DISTANCE_M
        for item in correspondences
    ):
        raise DegenerateReferencePoints(
            f"Reference points must be at least {MIN_HORIZONTAL_DISTANCE_M:.0f} "
            "metres away from the camera."
        )

    rays = [_pixel_ray(item.pixel, intrinsics) for item in correspondences]
    directions = [_unit(item.point_enu_m) for item in correspondences]
    # Require separation in both views, so duplicated clicks cannot fix roll.
    roll_solved = any(
        min(_angle_deg(rays[i], rays[j]), _angle_deg(directions[i], directions[j]))
        >= MIN_ROLL_SEPARATION_DEG
        for i in range(len(rays))
        for j in range(i + 1, len(rays))
    )
    start_roll = min(_ROLL_LIMIT_DEG, max(-_ROLL_LIMIT_DEG, roll_deg or 0.0))
    start_pitch = min(_PITCH_LIMIT_DEG, max(-_PITCH_LIMIT_DEG, pitch_deg or 0.0))

    def projection(angles: Sequence[float]) -> CameraProjection:
        return CameraProjection(
            heading_deg=_wrap_heading(float(angles[0])),
            pitch_deg=float(angles[1]),
            roll_deg=float(angles[2]) if roll_solved else start_roll,
            intrinsics=intrinsics,
        )

    def residuals(angles: Sequence[float]) -> list[float]:
        # Differences of unit directions stay finite for points behind the
        # camera. Scaling by the focal length makes them roughly pixels.
        camera = projection(angles)
        return [
            intrinsics.fx_px * (predicted - observed)
            for direction, ray in zip(directions, rays, strict=True)
            for predicted, observed in zip(
                camera.to_camera(direction), ray, strict=True
            )
        ]

    free = 3 if roll_solved else 2
    min_roll = max(-_ROLL_LIMIT_DEG, start_roll - MAX_ROLL_CORRECTION_DEG)
    max_roll = min(_ROLL_LIMIT_DEG, start_roll + MAX_ROLL_CORRECTION_DEG)
    lower = [-math.inf, -_PITCH_LIMIT_DEG, min_roll][:free]
    upper = [math.inf, _PITCH_LIMIT_DEG, max_roll][:free]
    # Several starts avoid a local minimum when the heading is unknown or wrong.
    headings = (
        *(() if heading_deg is None else (heading_deg,)),
        *_HEADING_STARTS_DEG,
    )
    fits = (
        least_squares(
            residuals,
            [heading, start_pitch, start_roll][:free],
            bounds=(lower, upper),
        )
        for heading in headings
    )
    best = min(fits, key=lambda fit: fit.cost)

    camera = projection(best.x)
    projected = tuple(camera.project(item.point_enu_m) for item in correspondences)
    errors = tuple(
        math.inf if pixel is None else math.dist(pixel, item.pixel)
        for pixel, item in zip(projected, correspondences, strict=True)
    )
    return CalibrationResult(
        heading_deg=_wrap_heading(float(best.x[0])),
        pitch_deg=float(best.x[1]),
        roll_deg=float(best.x[2]) if roll_solved else start_roll,
        roll_solved=roll_solved,
        projected_px=projected,
        errors_px=errors,
    )
