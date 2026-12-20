"""Test capture timestamp sources and solar lighting without network access."""

import pytest
from PIL import ExifTags, Image

from wind_turbine_visualization.geo.coordinates import ProjectedPosition
from wind_turbine_visualization.image.camera_exif import read_camera_exif
from wind_turbine_visualization.rendering.lighting import resolve_lighting

POSITION = ProjectedPosition.from_wgs84(
    longitude_deg=7.6, latitude_deg=52, elevation_m=85
)


@pytest.mark.parametrize("offset", ["+02:00", None, "+99:99"])
def test_exif_lighting_requires_a_valid_utc_offset(offset: str | None) -> None:
    exif = Image.Exif()
    tags = {ExifTags.Base.DateTimeOriginal: "2026:06:21 12:00:00"}
    if offset is not None:
        tags[ExifTags.Base.OffsetTimeOriginal] = offset
    exif[ExifTags.IFD.Exif] = tags
    decoded = Image.Exif()
    decoded.load(exif.tobytes())
    metadata = read_camera_exif(decoded, size=(100, 100), orientation=1)
    light = resolve_lighting(POSITION, None, metadata.original_timestamp)
    if offset == "+02:00":
        assert light["source"] == "exif"
        assert light["mode"] == "sun_and_sky"
        assert light == {
            **resolve_lighting(POSITION, "2026-06-21T10:00:00Z", None),
            "source": "exif",
        }
    else:
        assert light["mode"] == "diffuse_sky"
        assert light["sun_elevation_deg"] is None


def test_request_timestamp_takes_precedence_over_daytime_exif() -> None:
    lighting = resolve_lighting(
        POSITION, "2026-06-21T00:00:00Z", ("2026:06:21 12:00:00", "+02:00")
    )
    assert lighting["source"] == "request"
    assert lighting["mode"] == "diffuse_sky"
    assert lighting["sun_elevation_deg"] < 0
