"""Exercise the DOM1 WCS adapter offline with a tiny aligned height window."""

from email.message import Message
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image, TiffImagePlugin

from wind_turbine_visualization.geo import dsm

WINDOW = (500_000, 5_761_000, 500_002, 5_761_002)


def _surface_geotiff(crs: int) -> BytesIO:
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags.tagtype[33550] = tags.tagtype[33922] = 12
    tags[33550] = (1.0, 1.0, 0.0)
    tags[33922] = (0.0, 0.0, 0.0, float(WINDOW[0]), float(WINDOW[3]), 0.0)
    tags[34735] = (1, 1, 0, 1, 3072, 0, 1, crs)
    tags[42113] = "-9999"
    response = BytesIO()
    response.headers = Message()
    response.headers["Content-Type"] = "image/tiff"
    with Image.new("F", (2, 2)) as raster:
        raster.putdata([90.0, 91.0, 88.0, -9999.0])
        raster.save(response, format="TIFF", tiffinfo=tags)
    response.seek(0)
    return response


def test_window_uses_native_wcs_grid(monkeypatch: pytest.MonkeyPatch) -> None:
    def open_coverage(url: str, *, timeout: float) -> BytesIO:
        target = urlsplit(url)
        assert target.hostname == "www.wcs.nrw.de"
        query = parse_qs(target.query)
        assert query["coverageId"] == ["nw_dom"]
        assert query["subset"] == ["x(500000,500002)", "y(5761000,5761002)"]
        assert 0 < timeout <= dsm._SOCKET_TIMEOUT_S
        return _surface_geotiff(25832)

    monkeypatch.setattr(dsm, "urlopen", open_coverage)
    with dsm.DsmLookup().window(WINDOW) as grid:
        assert grid.cell_height(500_000, 5_761_000) == 88
        assert grid.cell_height(500_000, 5_761_001) == 90
        with pytest.raises(dsm.DsmSkipped, match="no_data"):
            grid.cell_height(500_001, 5_761_000)


def test_wrong_crs_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dsm, "urlopen", lambda *_, **__: _surface_geotiff(32632))
    with (
        pytest.raises(dsm.DsmSkipped, match="unavailable"),
        dsm.DsmLookup().window(WINDOW),
    ):
        pytest.fail("Raster in a different CRS was accepted")


def test_limit_and_deadline_prevent_download(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        dsm, "urlopen", lambda *_, **__: pytest.fail("Unexpected WCS call")
    )
    lookup = dsm.DsmLookup()
    with (
        pytest.raises(dsm.DsmSkipped, match="work_limit"),
        lookup.window((500_000, 5_761_000, 502_000, 5_763_000)),
    ):
        pytest.fail("Oversized window was accepted")

    monkeypatch.setattr(dsm, "_TIME_BUDGET_S", 0)
    with pytest.raises(dsm.DsmSkipped, match="time_limit"), lookup.window(WINDOW):
        pytest.fail("Expired request fetched a window")
