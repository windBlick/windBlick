"""Zero-skew pinhole camera model for a normalized image raster."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

# Keep the perspective divide away from the camera plane.
NEAR_DEPTH_M = 1e-6

type PixelPoint = tuple[float, float]
type PixelSegment = tuple[PixelPoint, PixelPoint]


@dataclass(frozen=True, kw_only=True)
class CameraIntrinsics:
    """Raster size, focal lengths (fx/fy) and principal point (cx/cy), in pixels."""

    width_px: int
    height_px: int
    fx_px: float
    fy_px: float
    cx_px: float
    cy_px: float

    def __post_init__(self) -> None:
        if any(
            type(size) is not int or size < 1
            for size in (self.width_px, self.height_px)
        ):
            raise ValueError("Raster dimensions must be positive integers")
        if not all(math.isfinite(f) and f > 0 for f in (self.fx_px, self.fy_px)):
            raise ValueError("Focal lengths must be positive and finite")
        if not (
            0 <= self.cx_px <= self.width_px - 1
            and 0 <= self.cy_px <= self.height_px - 1
        ):
            raise ValueError("The principal point must lie inside the raster")

    @classmethod
    def from_horizontal_fov(
        cls, *, width_px: int, height_px: int, horizontal_fov_deg: float
    ) -> Self:
        """Use horizontal FOV in degrees for the final raster, with square pixels.

        Raise ValueError for an invalid raster or field of view outside (0, 180).
        """
        if not 0 < horizontal_fov_deg < 180:
            raise ValueError("Horizontal FOV must be between 0 and 180 degrees")
        half_fov = math.radians(horizontal_fov_deg) / 2
        if half_fov == 0:
            raise ValueError("Horizontal FOV is too small to represent in radians")
        focal_px = width_px / (2 * math.tan(half_fov))
        return cls(
            width_px=width_px,
            height_px=height_px,
            fx_px=focal_px,
            fy_px=focal_px,
            cx_px=(width_px - 1) / 2,
            cy_px=(height_px - 1) / 2,
        )

    @classmethod
    def from_physical_focal_length(
        cls,
        *,
        width_px: int,
        height_px: int,
        focal_length_mm: float,
        sensor_width_mm: float,
        sensor_height_mm: float,
    ) -> Self:
        """Use physical focal length and effective sensor extents in millimetres.

        The extents must match the final raster's crop and orientation.
        Raise ValueError for invalid dimensions or focal length.
        """
        if not all(
            math.isfinite(value) and value > 0
            for value in (focal_length_mm, sensor_width_mm, sensor_height_mm)
        ):
            raise ValueError(
                "Physical focal length and sensor extents must be positive"
            )
        return cls(
            width_px=width_px,
            height_px=height_px,
            fx_px=focal_length_mm / sensor_width_mm * width_px,
            fy_px=focal_length_mm / sensor_height_mm * height_px,
            cx_px=(width_px - 1) / 2,
            cy_px=(height_px - 1) / 2,
        )


class CameraProjection:
    """Project camera-relative east/north/up points onto the normalized raster."""

    def __init__(
        self,
        *,
        heading_deg: float,
        pitch_deg: float,
        roll_deg: float,
        intrinsics: CameraIntrinsics,
    ) -> None:
        """Build a fixed camera orientation using degrees.

        Heading is clockwise from true north. Pitch is positive above the horizon.
        Positive roll turns image-right toward image-down around the optical axis.
        Raise ValueError for an angle outside the contract's range.
        """
        if not 0 <= heading_deg < 360:
            raise ValueError("Heading must be in [0, 360) degrees")
        if not -90 < pitch_deg < 90:
            raise ValueError("Pitch must be in (-90, 90) degrees")
        if not -180 <= roll_deg < 180:
            raise ValueError("Roll must be in [-180, 180) degrees")

        heading = math.radians(heading_deg)
        pitch = math.radians(pitch_deg)
        roll = math.radians(roll_deg)
        sin_heading, cos_heading = math.sin(heading), math.cos(heading)
        sin_pitch, cos_pitch = math.sin(pitch), math.cos(pitch)
        sin_roll, cos_roll = math.sin(roll), math.cos(roll)

        self._forward = (
            sin_heading * cos_pitch,
            cos_heading * cos_pitch,
            sin_pitch,
        )
        right_at_zero_roll = (cos_heading, -sin_heading, 0.0)
        down_at_zero_roll = (
            sin_heading * sin_pitch,
            cos_heading * sin_pitch,
            -cos_pitch,
        )
        unrolled_axes = tuple(zip(right_at_zero_roll, down_at_zero_roll, strict=True))
        self._right = tuple(
            cos_roll * right + sin_roll * down for right, down in unrolled_axes
        )
        self._down = tuple(
            -sin_roll * right + cos_roll * down for right, down in unrolled_axes
        )
        self._intrinsics = intrinsics
        self._heading_deg = heading_deg
        self._pitch_deg = pitch_deg
        self._roll_deg = roll_deg

    @property
    def heading_deg(self) -> float:
        """Return the viewing azimuth in degrees clockwise from true north."""
        return self._heading_deg

    @property
    def intrinsics(self) -> CameraIntrinsics:
        """Return the intrinsics of this projection's normalized photo."""
        return self._intrinsics

    def with_heading(self, heading_deg: float) -> "CameraProjection":
        """Build a projection with a different azimuth in [0, 360) degrees."""
        return CameraProjection(
            heading_deg=heading_deg,
            pitch_deg=self._pitch_deg,
            roll_deg=self._roll_deg,
            intrinsics=self._intrinsics,
        )

    def to_camera(
        self, point_enu_m: tuple[float, float, float]
    ) -> tuple[float, float, float]:
        """Rotate an east/north/up point in metres to right/down/forward metres.

        Raise ValueError if the input point contains a non-finite coordinate.
        """
        if not all(math.isfinite(value) for value in point_enu_m):
            raise ValueError("Local point coordinates must be finite")
        return (
            math.sumprod(point_enu_m, self._right),
            math.sumprod(point_enu_m, self._down),
            math.sumprod(point_enu_m, self._forward),
        )

    def project(
        self, point_enu_m: tuple[float, float, float]
    ) -> tuple[float, float] | None:
        """Return subpixel (x, y), or None at or behind the camera plane.

        Pixels outside the raster are returned for clipping by the caller.
        Raise ValueError for a non-finite point or projection.
        """
        right, down, depth = self.to_camera(point_enu_m)
        if depth <= 0:
            return None
        return self._pixel_at_depth(right, down, depth)

    def _pixel_at_depth(
        self, right: float, down: float, depth: float
    ) -> tuple[float, float]:
        intrinsics = self._intrinsics
        x_px = intrinsics.cx_px + intrinsics.fx_px * (right / depth)
        y_px = intrinsics.cy_px + intrinsics.fy_px * (down / depth)
        if not math.isfinite(x_px) or not math.isfinite(y_px):
            raise ValueError("Projected pixel coordinates must be finite")
        return x_px, y_px

    @property
    def image_size(self) -> tuple[int, int]:
        """Return the normalized raster's width and height in pixels."""
        return self._intrinsics.width_px, self._intrinsics.height_px

    def _frustum_margins(self, point: tuple[float, float, float]) -> tuple[float, ...]:
        right, down, depth = point
        intrinsics = self._intrinsics
        width, height = self.image_size
        # Multiply image bounds by depth to clip before perspective division.
        x = intrinsics.fx_px * right + intrinsics.cx_px * depth
        y = intrinsics.fy_px * down + intrinsics.cy_px * depth
        return (
            depth - NEAR_DEPTH_M,
            x,
            (width - 1) * depth - x,
            y,
            (height - 1) * depth - y,
        )

    def _project_clipped_point(self, point: tuple[float, float, float]) -> PixelPoint:
        right, down, depth = point
        width, height = self.image_size
        x, y = self._pixel_at_depth(right, down, max(NEAR_DEPTH_M, depth))
        # Round-off can leave clipped endpoints slightly outside the raster.
        return max(0.0, min(width - 1, x)), max(0.0, min(height - 1, y))

    def clip_and_project_segment(
        self,
        start_camera_m: tuple[float, float, float],
        end_camera_m: tuple[float, float, float],
    ) -> PixelSegment | None:
        """Clip a camera-space segment and return its pixel endpoints, if visible.

        Input axes are right/down/forward in metres. Clip before dividing by
        depth so a segment that crosses the camera plane remains bounded.
        Raise ValueError for non-finite camera-space coordinates.
        """
        if not all(math.isfinite(value) for value in (*start_camera_m, *end_camera_m)):
            raise ValueError("Camera-space segment endpoints must be finite")
        first, last = 0.0, 1.0
        for start_margin, end_margin in zip(
            self._frustum_margins(start_camera_m),
            self._frustum_margins(end_camera_m),
            strict=True,
        ):
            if start_margin < 0 and end_margin < 0:
                return None
            if start_margin < 0:
                first = max(first, start_margin / (start_margin - end_margin))
            elif end_margin < 0:
                last = min(last, start_margin / (start_margin - end_margin))
            if first > last:
                return None

        return (
            self._project_clipped_point(
                _interpolate(start_camera_m, end_camera_m, first)
            ),
            self._project_clipped_point(
                _interpolate(start_camera_m, end_camera_m, last)
            ),
        )

    def clip_and_project_polygon(
        self, vertices_camera_m: Sequence[tuple[float, float, float]]
    ) -> tuple[PixelPoint, ...]:
        """Clip a convex polygon in camera-space metres to normalized image pixels.

        Vertices are in perimeter order, with right/down/forward axes.
        Return an empty tuple for an invisible polygon and raise ValueError
        for a non-finite vertex.
        """
        if not all(
            math.isfinite(value) for vertex in vertices_camera_m for value in vertex
        ):
            raise ValueError("Camera-space polygon vertices must be finite")

        vertices = list(vertices_camera_m)
        # Sutherland-Hodgman clipping against the near plane and four image edges.
        for plane in range(5):
            if len(vertices) < 3:
                return ()
            clipped = []
            previous = vertices[-1]
            previous_margin = self._frustum_margins(previous)[plane]
            for current in vertices:
                margin = self._frustum_margins(current)[plane]
                if (previous_margin >= 0) != (margin >= 0):
                    fraction = previous_margin / (previous_margin - margin)
                    clipped.append(_interpolate(previous, current, fraction))
                if margin >= 0:
                    clipped.append(current)
                previous, previous_margin = current, margin
            vertices = clipped

        return (
            tuple(self._project_clipped_point(vertex) for vertex in vertices)
            if len(vertices) >= 3
            else ()
        )


def _interpolate(
    start: tuple[float, float, float], end: tuple[float, float, float], fraction: float
) -> tuple[float, float, float]:
    right, down, depth = (
        (1 - fraction) * first + fraction * last
        for first, last in zip(start, end, strict=True)
    )
    return right, down, depth
