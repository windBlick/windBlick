"""Sample metre-grid terrain heights from the public NRW DGM1 WCS."""

import math
from http.client import HTTPException
from io import BytesIO
from time import monotonic
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image

DGM_DATASET = "nrw_dgm1"
DGM_WCS_URL = "https://www.wcs.nrw.de/geobasis/wcs_nw_dgm"
# The nw_dgm coverage envelope and one-metre grid advertised by DescribeCoverage.
_COVERAGE_BOUNDS = (278_000, 5_560_000, 536_000, 5_828_000)
_POINT_TIMEOUT_S = 3.0
_REQUEST_BUDGET_S = 30.0
_MAX_TIFF_BYTES = 64 * 1024
_MODEL_PIXEL_SCALE_TAG = 33550
_MODEL_TIEPOINT_TAG = 33922
_GDAL_NODATA_TAG = 42113


class DgmNoData(ValueError):
    """The requested EPSG:25832 position has no DGM1 terrain data."""


class DgmUnavailable(RuntimeError):
    """The remote terrain service did not return usable coverage."""


class DgmElevationLookup:
    """Use one request's deadline and share terrain samples in the same cell."""

    def __init__(self) -> None:
        self._deadline = monotonic() + _REQUEST_BUDGET_S
        self._cells: dict[tuple[int, int], float] = {}

    def elevation_at(self, easting_m: float, northing_m: float) -> float:
        """Return the containing grid cell's DHHN2016 height in metres NHN.

        Inputs use EPSG:25832 east/north metres. Raise DgmNoData for missing
        coverage and DgmUnavailable on a service, raster or timeout failure.
        """
        west, south, east, north = _COVERAGE_BOUNDS
        if not (west <= easting_m < east and south <= northing_m < north):
            raise DgmNoData("Position is outside the NRW DGM1 coverage envelope.")

        cell = math.floor(easting_m), math.floor(northing_m)
        if cell not in self._cells:
            timeout_s = min(_POINT_TIMEOUT_S, self._deadline - monotonic())
            if timeout_s <= 0:
                raise DgmUnavailable("The terrain lookup deadline was exceeded.")
            self._cells[cell] = _fetch_cell(*cell, timeout_s=timeout_s)
        return self._cells[cell]


def _fetch_cell(easting_m: int, northing_m: int, *, timeout_s: float) -> float:
    query = urlencode(
        [
            ("service", "WCS"),
            ("version", "2.0.1"),
            ("request", "GetCoverage"),
            ("coverageId", "nw_dgm"),
            ("format", "image/tiff"),
            ("subset", f"x({easting_m},{easting_m + 1})"),
            ("subset", f"y({northing_m},{northing_m + 1})"),
        ]
    )
    try:
        with urlopen(f"{DGM_WCS_URL}?{query}", timeout=timeout_s) as response:
            if response.headers.get_content_type() != "image/tiff":
                raise ValueError("Expected a GeoTIFF response.")
            payload = response.read(_MAX_TIFF_BYTES + 1)
            if len(payload) > _MAX_TIFF_BYTES:
                raise ValueError("The terrain raster exceeds the byte limit.")
        with Image.open(BytesIO(payload), formats=["TIFF"]) as raster:
            tie_point = (0, 0, 0, easting_m, northing_m + 1, 0)
            if (
                raster.mode != "F"
                or raster.size != (1, 1)
                or raster.tag_v2.get(_MODEL_PIXEL_SCALE_TAG) != (1.0, 1.0, 0.0)
                or raster.tag_v2.get(_MODEL_TIEPOINT_TAG) != tie_point
            ):
                raise ValueError(
                    "Expected one native DGM1 cell at the requested point."
                )
            no_data = float(raster.tag_v2.get(_GDAL_NODATA_TAG, "-9999"))
            elevation_m = float(raster.getpixel((0, 0)))
    except (
        OSError,
        HTTPException,
        ValueError,
        TypeError,
        Image.DecompressionBombError,
    ) as exc:
        raise DgmUnavailable("Could not read the NRW DGM1 terrain cell.") from exc

    if not math.isfinite(elevation_m) or elevation_m == no_data:
        raise DgmNoData("The NRW DGM1 terrain cell has no elevation.")
    return elevation_m
