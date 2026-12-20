"""Read bounded, native-resolution NRW DOM1 raster windows via WCS 2.0.1."""

import math
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import cached_property
from http.client import HTTPException
from io import BytesIO
from itertools import groupby
from time import monotonic
from typing import Literal
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image

DSM_DATASET = "nrw_dom1"
DSM_WCS_URL = "https://www.wcs.nrw.de/geobasis/wcs_nw_dom"
DEFAULT_MIN_DISTANCE_M = 20.0
MAX_MIN_DISTANCE_M = 500.0
SURFACE_TILE_SIZE_M = 256
_COVERAGE_BOUNDS = (278_000, 5_560_000, 536_000, 5_828_000)
_DIRECT_WINDOW_CELL_LIMIT = 1_000_000
_WINDOW_CELL_LIMIT = 2_000_000
_REQUEST_CELL_LIMIT = 6_000_000
_TIME_BUDGET_S = 30.0
_SOCKET_TIMEOUT_S = 10.0
_PARALLEL_WINDOWS = 4

type SurfaceBounds = tuple[int, int, int, int]
type SurfaceTile = tuple[int, int]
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

    @cached_property
    def _pixel_at(self) -> Callable[[tuple[int, int]], float]:
        # Reuse Pillow's decoded pixel access across the metre-by-metre traversal.
        pixels = self.raster.load()
        assert pixels is not None
        return pixels.__getitem__

    def cell_height(self, east: int, north: int) -> float:
        """Read the cell with this southwest corner, or raise DsmSkipped."""
        column, row = east - self.west, self.north - 1 - north
        if not (0 <= column < self.raster.width and 0 <= row < self.raster.height):
            raise DsmSkipped("no_data")
        value = self._pixel_at((column, row))
        if not math.isfinite(value) or value == self.nodata:
            raise DsmSkipped("no_data")
        return value


def _tile_runs(tiles: set[SurfaceTile]) -> Iterator[tuple[SurfaceTile, ...]]:
    """Group contiguous eastings in each tile row into bounded WCS windows."""
    tiles_per_window = _WINDOW_CELL_LIMIT // SURFACE_TILE_SIZE_M**2
    ordered_tiles = sorted(tiles, key=lambda tile: (tile[1], tile[0]))
    for _, row in groupby(ordered_tiles, key=lambda tile: tile[1]):
        run: list[SurfaceTile] = []
        for tile in row:
            if run and (tile[0] != run[-1][0] + 1 or len(run) == tiles_per_window):
                yield tuple(run)
                run = []
            run.append(tile)
        yield tuple(run)


def _run_bounds(run: tuple[SurfaceTile, ...]) -> SurfaceBounds:
    first, row = run[0]
    last, _ = run[-1]
    west, south, east, north = _COVERAGE_BOUNDS
    size = SURFACE_TILE_SIZE_M
    return (
        max(west, first * size),
        max(south, row * size),
        min(east, (last + 1) * size),
        min(north, (row + 1) * size),
    )


def _coverage_cells(bounds: SurfaceBounds) -> int:
    west, south, east, north = bounds
    min_east, min_north, max_east, max_north = _COVERAGE_BOUNDS
    if not (
        min_east <= west < east <= max_east and min_north <= south < north <= max_north
    ):
        raise DsmSkipped("no_data")
    return (east - west) * (north - south)


def _window_cells(bounds: SurfaceBounds) -> int:
    cells = _coverage_cells(bounds)
    if cells > _WINDOW_CELL_LIMIT:
        raise DsmSkipped("work_limit")
    return cells


class DsmLookup:
    """Share DOM1 tiles and resource limits across one visualization request."""

    def __init__(self) -> None:
        self._start: float | None = None
        self._requested_cells = 0
        self._tiles: dict[SurfaceTile, SurfaceGrid | SkipReason] = {}
        self._tile_resources = ExitStack()

    def close(self) -> None:
        """Release the raster windows held for this request."""
        self._tiles.clear()
        self._tile_resources.close()

    @property
    def elapsed_s(self) -> float:
        """Return elapsed seconds since this request's DOM1 work started."""
        return monotonic() - self._start if self._start is not None else 0.0

    def check_deadline(self) -> float:
        """Return the remaining seconds, or raise DsmSkipped if exhausted."""
        if self._start is None:
            self._start = monotonic()
        remaining_s = _TIME_BUDGET_S - self.elapsed_s
        if remaining_s <= 0:
            raise DsmSkipped("time_limit")
        return remaining_s

    @staticmethod
    def needs_tiles(bounds: SurfaceBounds) -> bool:
        """Use a single window for compact coverage and reject invalid bounds."""
        return _coverage_cells(bounds) > _DIRECT_WINDOW_CELL_LIMIT

    @contextmanager
    def window(self, bounds: SurfaceBounds) -> Iterator[SurfaceGrid]:
        """Read a bounded EPSG:25832 window (west, south, east, north; metres)."""
        self._reserve(_window_cells(bounds))
        with self._open_grid(bounds) as grid:
            yield grid

    def prepare_tiles(self, tiles: set[SurfaceTile]) -> None:
        """Load the shared 1 m coverage for the given EPSG:25832 tile indices.

        Raise DsmSkipped for incomplete coverage or exhausted limits. Cache
        successful windows and service errors for the rest of the request.
        """
        for tile in tiles:
            result = self._tiles.get(tile)
            if isinstance(result, str):
                raise DsmSkipped(result)
        runs = list(_tile_runs(tiles - self._tiles.keys()))
        if not runs:
            return
        bounds = [_run_bounds(run) for run in runs]
        self._reserve(sum(_window_cells(window) for window in bounds))
        failure = None
        with ThreadPoolExecutor(max_workers=_PARALLEL_WINDOWS) as pool:
            for run, result in zip(
                runs, pool.map(self._load_tile_run, bounds), strict=True
            ):
                if isinstance(result, SurfaceGrid):
                    self._tile_resources.callback(result.raster.close)
                else:
                    failure = result
                self._tiles.update(dict.fromkeys(run, result))
        if failure is not None:
            raise DsmSkipped(failure)

    def cell_height(self, east: int, north: int) -> float:
        """Read a prepared tile at this 1 m cell's southwest grid corner."""
        tile = east // SURFACE_TILE_SIZE_M, north // SURFACE_TILE_SIZE_M
        grid = self._tiles.get(tile)
        if grid is None or isinstance(grid, str):
            raise DsmSkipped(grid or "no_data")
        return grid.cell_height(east, north)

    def _reserve(self, cells: int) -> None:
        if self._requested_cells + cells > _REQUEST_CELL_LIMIT:
            raise DsmSkipped("work_limit")
        self.check_deadline()
        self._requested_cells += cells

    def _load_tile_run(self, bounds: SurfaceBounds) -> SurfaceGrid | SkipReason:
        try:
            with self._open_grid(bounds) as grid:
                return SurfaceGrid(
                    grid.raster.copy(), grid.west, grid.north, grid.nodata
                )
        except DsmSkipped as exc:
            return exc.reason

    @contextmanager
    def _open_grid(self, bounds: SurfaceBounds) -> Iterator[SurfaceGrid]:
        west, south, east, north = bounds
        size = (east - west, north - south)
        with ExitStack() as resources:
            try:
                payload = self._fetch(bounds, 4 * size[0] * size[1] + 64 * 1024)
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
