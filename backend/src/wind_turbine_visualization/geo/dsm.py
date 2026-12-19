"""Read bounded, native-resolution NRW DOM1 raster windows via WCS 2.0.1."""

import math
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from io import BytesIO
from time import monotonic
from typing import Literal
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image

DSM_DATASET = "nrw_dom1"
DSM_WCS_URL = "https://www.wcs.nrw.de/geobasis/wcs_nw_dom"
DEFAULT_MIN_DISTANCE_M = 20.0
MAX_MIN_DISTANCE_M = 500.0
_COVERAGE_BOUNDS = (278_000, 5_560_000, 536_000, 5_828_000)
_WINDOW_CELL_LIMIT = 2_000_000
_REQUEST_CELL_LIMIT = 6_000_000
_TIME_BUDGET_S = 30.0
_SOCKET_TIMEOUT_S = 10.0

type SurfaceBounds = tuple[int, int, int, int]
type SkipReason = Literal["no_data", "work_limit", "time_limit", "unavailable"]


class DsmSkipped(RuntimeError):
    """DOM1 could not evaluate a turbine within the available data or budget."""

    def __init__(self, reason: SkipReason) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class SurfaceGrid:
    """A 1 m EPSG:25832 window with cell values in metres NHN (DHHN2016)."""

    raster: Image.Image
    west: int
    north: int
    nodata: float

    def cell_height(self, east: int, north: int) -> float:
        """Read the cell with this southwest corner, or raise DsmSkipped."""
        column, row = east - self.west, self.north - 1 - north
        if not (0 <= column < self.raster.width and 0 <= row < self.raster.height):
            raise DsmSkipped("no_data")
        value = self.raster.getpixel((column, row))
        if not math.isfinite(value) or value == self.nodata:
            raise DsmSkipped("no_data")
        return value


class DsmLookup:
    """Share time and raster-download limits across one visualization request."""

    def __init__(self) -> None:
        self._start = monotonic()
        self._requested_cells = 0

    @property
    def elapsed_s(self) -> float:
        """Return elapsed seconds since this request's DOM1 work started."""
        return monotonic() - self._start

    def check_deadline(self) -> float:
        """Return the remaining seconds, or raise DsmSkipped if exhausted."""
        remaining_s = _TIME_BUDGET_S - self.elapsed_s
        if remaining_s <= 0:
            raise DsmSkipped("time_limit")
        return remaining_s

    @contextmanager
    def window(self, bounds: SurfaceBounds) -> Iterator[SurfaceGrid]:
        """Read a bounded EPSG:25832 window (west, south, east, north; metres)."""
        west, south, east, north = bounds
        min_east, min_north, max_east, max_north = _COVERAGE_BOUNDS
        if not (
            min_east <= west < east <= max_east
            and min_north <= south < north <= max_north
        ):
            raise DsmSkipped("no_data")
        size = (east - west, north - south)
        cells = size[0] * size[1]
        if (
            cells > _WINDOW_CELL_LIMIT
            or self._requested_cells + cells > _REQUEST_CELL_LIMIT
        ):
            raise DsmSkipped("work_limit")
        self.check_deadline()
        self._requested_cells += cells

        with ExitStack() as resources:
            try:
                payload = self._fetch(bounds, 4 * cells + 64 * 1024)
                raster = resources.enter_context(
                    Image.open(BytesIO(payload), formats=["TIFF"])
                )
                keys = raster.tag_v2.get(34735, ())  # GeoKeyDirectoryTag
                has_crs = any(
                    keys[index : index + 4] == (3072, 0, 1, 25832)
                    for index in range(4, len(keys), 4)
                )
                if (
                    raster.mode != "F"
                    or raster.size != size
                    or raster.tag_v2.get(33550) != (1.0, 1.0, 0.0)  # pixel scale
                    or raster.tag_v2.get(33922)
                    != (0, 0, 0, west, north, 0)  # tie point
                    or not has_crs
                ):
                    raise ValueError("Expected an aligned EPSG:25832 DOM1 GeoTIFF.")
                nodata = float(raster.tag_v2.get(42113, "-9999"))  # GDAL_NODATA
                raster.load()
            except TimeoutError as exc:
                raise DsmSkipped("time_limit") from exc
            except (
                OSError,
                HTTPException,
                TypeError,
                ValueError,
                Image.DecompressionBombError,
            ) as exc:
                raise DsmSkipped("unavailable") from exc
            self.check_deadline()
            yield SurfaceGrid(raster, west, north, nodata)

    def _fetch(self, bounds: SurfaceBounds, byte_limit: int) -> bytearray:
        west, south, east, north = bounds
        query = urlencode(
            [
                ("service", "WCS"),
                ("version", "2.0.1"),
                ("request", "GetCoverage"),
                ("coverageId", "nw_dom"),
                ("format", "image/tiff"),
                ("subset", f"x({west},{east})"),
                ("subset", f"y({south},{north})"),
            ]
        )
        timeout_s = min(_SOCKET_TIMEOUT_S, self.check_deadline())
        with urlopen(f"{DSM_WCS_URL}?{query}", timeout=timeout_s) as response:
            if response.headers.get_content_type() != "image/tiff":
                raise ValueError("Expected a GeoTIFF response.")
            payload = bytearray()
            while True:
                self.check_deadline()
                chunk = response.read1(min(256 * 1024, byte_limit - len(payload) + 1))
                if not chunk:
                    return payload
                payload.extend(chunk)
                if len(payload) > byte_limit:
                    raise ValueError("The surface raster exceeds the byte limit.")
