"""Test the NRW WCS adapter against small native-format rasters without network I/O."""

from email.message import Message
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image, TiffImagePlugin

from wind_turbine_visualization.geo import dgm


def _geotiff(elevation: float) -> bytes:
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags.tagtype[33550] = tags.tagtype[33922] = 12  # TIFF double
    tags[33550] = (1.0, 1.0, 0.0)
    tags[33922] = (0.0, 0.0, 0.0, 399950.0, 5758217.0, 0.0)
    tags[42113] = "-9999"
    with Image.new("F", (1, 1), elevation) as raster, BytesIO() as buffer:
        raster.save(buffer, format="TIFF", tiffinfo=tags)
        return buffer.getvalue()


def _response(payload: bytes) -> BytesIO:
    response = BytesIO(payload)
    response.headers = Message()
    response.headers["Content-Type"] = "image/tiff"
    return response


def test_samples_containing_cell_and_reuses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def open_coverage(url: str, *, timeout: float) -> BytesIO:
        requests.append(url)
        assert 0 < timeout <= 3
        return _response(_geotiff(66.9375))

    monkeypatch.setattr(dgm, "urlopen", open_coverage)
    lookup = dgm.DgmElevationLookup()
    assert lookup.elevation_at(399950.86, 5758216.94) == 66.9375
    assert lookup.elevation_at(399950.01, 5758216.01) == 66.9375
    (url,) = requests
    destination = urlsplit(url)
    assert (destination.scheme, destination.hostname) == ("https", "www.wcs.nrw.de")
    query = parse_qs(destination.query)
    assert query["coverageId"] == ["nw_dgm"]
    assert query["subset"] == ["x(399950,399951)", "y(5758216,5758217)"]


@pytest.mark.parametrize(
    ("payload", "error"),
    [(_geotiff(-9999), dgm.DgmNoData), (b"invalid raster", dgm.DgmUnavailable)],
)
def test_distinguishes_nodata_from_malformed_raster(
    monkeypatch: pytest.MonkeyPatch, payload: bytes, error: type[Exception]
) -> None:
    monkeypatch.setattr(dgm, "urlopen", lambda *_args, **_kwargs: _response(payload))
    with pytest.raises(error):
        dgm.DgmElevationLookup().elevation_at(399950, 5758216)


def test_outside_envelope_is_rejected_without_a_remote_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dgm, "urlopen", lambda *_: pytest.fail("Unexpected WCS call"))
    with pytest.raises(dgm.DgmNoData):
        dgm.DgmElevationLookup().elevation_at(550000, 5758216)
