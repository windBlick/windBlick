"""Resolve approximate daylight in the camera's true-north local frame."""

import re
from datetime import UTC, datetime
from typing import Literal, TypedDict

from astral import Observer
from astral.sun import azimuth, elevation

from wind_turbine_visualization.geo.coordinates import ProjectedPosition


class Lighting(TypedDict):
    """Solar direction in degrees and the origin of its capture time."""

    mode: Literal["sun_and_sky", "diffuse_sky"]
    source: Literal["request", "exif", "unspecified"]
    sun_azimuth_deg: float | None
    sun_elevation_deg: float | None


def resolve_lighting(
    position: ProjectedPosition,
    captured_at: str | None,
    exif_timestamp: tuple[str, str] | None,
) -> Lighting:
    """Use a time with an explicit UTC offset to estimate the solar direction."""
    timestamp = None
    source: Literal["request", "exif", "unspecified"] = "unspecified"
    if captured_at is not None:
        timestamp = datetime.fromisoformat(captured_at.upper())
        source = "request"
    elif exif_timestamp is not None:
        original_time, offset = exif_timestamp
        if re.fullmatch(r"[+-](?:0[0-9]|1[0-9]|2[0-3]):[0-5][0-9]", offset):
            try:
                timestamp = datetime.strptime(
                    original_time + offset, "%Y:%m:%d %H:%M:%S%z"
                )
            except ValueError:
                pass
            else:
                source = "exif"
    try:
        timestamp = (
            timestamp.astimezone(UTC)
            if timestamp is not None and timestamp.tzinfo is not None
            else None
        )
    except OverflowError:
        timestamp = None
    if timestamp is None:
        return Lighting(
            mode="diffuse_sky",
            source="unspecified",
            sun_azimuth_deg=None,
            sun_elevation_deg=None,
        )

    longitude, latitude = position.to_wgs84()
    observer = Observer(latitude=latitude, longitude=longitude)
    solar_elevation = elevation(observer, timestamp, with_refraction=False)
    return Lighting(
        mode="sun_and_sky" if solar_elevation > 0 else "diffuse_sky",
        source=source,
        sun_azimuth_deg=azimuth(observer, timestamp),
        sun_elevation_deg=solar_elevation,
    )
