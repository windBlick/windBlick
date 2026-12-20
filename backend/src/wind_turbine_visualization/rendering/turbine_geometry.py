"""Simplified parametric wind turbine geometry.

Pure domain logic: no FastAPI, no image libraries, no projection. The model
describes a schematic turbine in a local frame so later steps (camera
projection, overlay rendering) can consume it independently.

Local turbine frame: the origin is the tower base on the ground, +x points
east, +y north, and +z up, all in meters. Heights are measured above the
tower base, not above a vertical datum; the base elevation belongs to the
turbine position in the API contract.

The schematic silhouette uses a tapered tower and three blade profiles
in a common vertical plane. Widths are proportional to the rotor diameter.
"""

import math
from dataclasses import dataclass

from wind_turbine_visualization.rendering.errors import InvalidTurbineGeometry

Point3D = tuple[float, float, float]
Segment3D = tuple[Point3D, Point3D]
type Polygon3D = tuple[Point3D, ...]

BLADE_COUNT = 3
BLADE_SPACING_DEGREES = 360.0 / BLADE_COUNT
_BLADE_DIRECTIONS = tuple(
    (math.sin(angle), math.cos(angle))
    for angle in (
        math.radians(index * BLADE_SPACING_DEGREES) for index in range(BLADE_COUNT)
    )
)


@dataclass(frozen=True)
class TurbineGeometry:
    """Dimensions that define a schematic turbine.

    Attributes:
        hub_height_meters: Height of the hub centre above the tower base.
        rotor_diameter_meters: Diameter of the rotor circle, not its radius
            and not the total turbine height.

    Raises:
        InvalidTurbineGeometry: If a dimension is outside (0, 500) meters.
    """

    hub_height_meters: float
    rotor_diameter_meters: float

    def __post_init__(self) -> None:
        for field, value in (
            ("hub_height_meters", self.hub_height_meters),
            ("rotor_diameter_meters", self.rotor_diameter_meters),
        ):
            if not 0 < value < 500:
                raise InvalidTurbineGeometry(field, value)

    @property
    def rotor_radius_meters(self) -> float:
        """Blade length from hub centre to blade tip, in meters."""
        return self.rotor_diameter_meters / 2

    @property
    def total_height_meters(self) -> float:
        """Height of the highest blade tip above the tower base, in meters."""
        return self.hub_height_meters + self.rotor_radius_meters

    @property
    def blade_tip_clearance_meters(self) -> float:
        """Lowest possible blade-tip height above the tower base, in meters.

        Negative means the rotor circle would reach below the base, which
        usually points to a source-data error. It is reported, not rejected,
        because the contract defines no plausibility rules yet.
        """
        return self.hub_height_meters - self.rotor_radius_meters

    @property
    def hub_position(self) -> Point3D:
        """Hub centre in the local turbine frame, in meters."""
        return (0.0, 0.0, self.hub_height_meters)

    def tower_segment(self) -> Segment3D:
        """Return the tower as a vertical segment from base to hub."""
        return ((0.0, 0.0, 0.0), self.hub_position)

    def blade_segments(
        self, rotor_facing_azimuth_degrees: float = 0.0
    ) -> tuple[Segment3D, ...]:
        """Return the blades as segments from the hub centre to each tip.

        The first blade points straight up; the others follow at 120 degree
        steps within the rotor plane.

        Args:
            rotor_facing_azimuth_degrees: Compass direction the rotor plane
                faces (its normal), in degrees clockwise from north, in
                [0, 360). The default is north, with blades in the x-z plane.

        Returns:
            One ``(hub, tip)`` segment per blade, in local-frame meters.

        Raises:
            ValueError: If the facing azimuth is outside [0, 360).
        """
        if not 0 <= rotor_facing_azimuth_degrees < 360:
            raise ValueError("rotor_facing_azimuth_degrees must be in [0, 360)")
        azimuth_radians = math.radians(rotor_facing_azimuth_degrees)
        # Horizontal in-plane direction: the rotor normal turned 90 degrees.
        in_plane_east = math.cos(azimuth_radians)
        in_plane_north = -math.sin(azimuth_radians)
        hub_x, hub_y, hub_z = self.hub_position

        segments = []
        for horizontal, vertical in _BLADE_DIRECTIONS:
            horizontal_offset = self.rotor_radius_meters * horizontal
            vertical_offset = self.rotor_radius_meters * vertical
            tip = (
                hub_x + horizontal_offset * in_plane_east,
                hub_y + horizontal_offset * in_plane_north,
                hub_z + vertical_offset,
            )
            segments.append((self.hub_position, tip))
        return tuple(segments)

    def silhouette_polygons(
        self,
        *,
        observer_east_m: float,
        observer_north_m: float,
        rotor_phase_deg: float = 0,
    ) -> tuple[Polygon3D, ...]:
        """Return tower and blade polygons in turbine-local east/north/up metres.

        The vertical plane faces the observer horizontally. Observer offsets
        are measured from the turbine base. If the horizontal positions
        coincide, use an east-west plane. The rotor phase is in degrees
        clockwise when viewed from the front, from the pose with one blade
        pointing straight up.
        """
        distance_m = math.hypot(observer_east_m, observer_north_m)
        if distance_m:
            plane_east = observer_north_m / distance_m
            plane_north = -observer_east_m / distance_m
        else:
            plane_east, plane_north = 1.0, 0.0

        diameter_m = self.rotor_diameter_meters
        hub_height_m = self.hub_height_meters

        # shortcut: nominal widths until model-specific dimensions are available.
        base_half_width_m = 0.0275 * diameter_m
        top_half_width_m = 0.0125 * diameter_m
        root_half_width_m = 0.009 * diameter_m
        blade_half_width_m = 0.0175 * diameter_m
        blade_shoulder_m = 0.25 * self.rotor_radius_meters

        profiles = [
            (
                (-base_half_width_m, 0.0),
                (base_half_width_m, 0.0),
                (top_half_width_m, hub_height_m),
                (-top_half_width_m, hub_height_m),
            )
        ]
        blade_profile = (
            (0.0, -root_half_width_m),
            (blade_shoulder_m, -blade_half_width_m),
            (self.rotor_radius_meters, 0.0),
            (blade_shoulder_m, blade_half_width_m),
            (0.0, root_half_width_m),
        )
        phase = -math.radians(rotor_phase_deg % BLADE_SPACING_DEGREES)
        sin_phase, cos_phase = math.sin(phase), math.cos(phase)
        for sin_blade, cos_blade in _BLADE_DIRECTIONS:
            horizontal = sin_blade * cos_phase + cos_blade * sin_phase
            vertical = cos_blade * cos_phase - sin_blade * sin_phase
            profiles.append(
                tuple(
                    (
                        along * horizontal + across * vertical,
                        hub_height_m + along * vertical - across * horizontal,
                    )
                    for along, across in blade_profile
                )
            )
        return tuple(
            tuple((x * plane_east, x * plane_north, height) for x, height in profile)
            for profile in profiles
        )
