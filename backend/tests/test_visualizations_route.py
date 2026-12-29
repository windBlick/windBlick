"""Test the visualization API through HTTP and the real line renderer."""

import base64
import json
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import ExifTags, Image, ImageDraw, ImageSequence
from PIL.TiffImagePlugin import IFDRational

from wind_turbine_visualization.api import multipart, visualization
from wind_turbine_visualization.api.routes import visualizations
from wind_turbine_visualization.geo.coordinates import ProjectedPosition
from wind_turbine_visualization.geo.dgm import (
    DgmElevationLookup,
    DgmNoData,
    DgmUnavailable,
)
from wind_turbine_visualization.geo.dsm import DsmLookup, DsmSkipped, SurfaceGrid
from wind_turbine_visualization.image import normalization
from wind_turbine_visualization.rendering import blender

URL = "/api/v0/visualizations"
PNG_TYPE = "image/png"
JPEG_TYPE = "image/jpeg"
RASTER_SIZE = (101, 101)
Parameters = dict[str, Any]


@pytest.fixture(autouse=True)
def mock_terrain(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep HTTP geometry tests deterministic and offline."""
    monkeypatch.setattr(DgmElevationLookup, "elevation_at", lambda *_: 75.0)

    def surface_unavailable(*_):
        raise DsmSkipped("unavailable")

    monkeypatch.setattr(DsmLookup, "window", surface_unavailable)


@pytest.fixture
def parameters() -> Parameters:
    return {
        "api_version": "0.1",
        "camera": {
            "position": {
                "easting_m": 500_000,
                "northing_m": 5_761_000,
                "elevation": {"value_m": 75},
            },
            "orientation": {"heading_deg": 0, "pitch_deg": 0, "roll_deg": 0},
            "intrinsics": {"fx_px": 100, "fy_px": 100, "cx_px": 50, "cy_px": 50},
        },
        "turbines": [
            {
                "id": "test-turbine",
                "position": {
                    "easting_m": 500_000,
                    "northing_m": 5_761_100,
                    "elevation": {
                        "value_m": 75,
                        "datum": "DHHN2016_NHN",
                        "source": "fixture",
                    },
                },
                "hub_height_m": 30,
                "rotor_diameter_m": 20,
                "status": "operating",
                "source": {
                    "dataset": "nrw_renewable_energies_wfs",
                    "feature_type": "erneuerbare_energien_wfs:Windenergieinbetrieb",
                    "feature_id": "Windenergieinbetrieb.fixture",
                    "retrieved_at": "2026-11-19T08:00:00Z",
                    "raw_status": "In Betrieb",
                },
            }
        ],
    }


def _raster(
    size: tuple[int, int] = RASTER_SIZE,
    *,
    fmt: str = "PNG",
    exif: Image.Exif | None = None,
) -> bytes:
    with Image.new("RGB", size, "white") as image, BytesIO() as buffer:
        image.save(buffer, format=fmt, **({"exif": exif} if exif is not None else {}))
        return buffer.getvalue()


def _parts(
    parameters: Parameters | bytes,
    image: bytes | None = None,
    mime_type: str = PNG_TYPE,
) -> list[tuple[str, tuple[str | None, bytes, str]]]:
    return [
        ("image", ("photo", _raster() if image is None else image, mime_type)),
        (
            "parameters",
            (
                None,
                json.dumps(parameters).encode()
                if isinstance(parameters, dict)
                else parameters,
                "application/json",
            ),
        ),
    ]


def _surface_wall(monkeypatch: pytest.MonkeyPatch, *, distance_m: int, height_m: float):
    @contextmanager
    def window(_lookup, bounds):
        west, south, east, north = bounds
        with Image.new("F", (east - west, north - south), 74) as raster:
            row = north - 1 - (5_761_000 + distance_m)
            ImageDraw.Draw(raster).line((0, row, raster.width - 1, row), fill=height_m)
            yield SurfaceGrid(raster, west, north, -9999)

    monkeypatch.setattr(DsmLookup, "window", window)


@pytest.mark.parametrize("roll_deg", [0, 90])
def test_dom1_masks_lower_tower_in_image_coordinates(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    roll_deg: int,
) -> None:
    _surface_wall(monkeypatch, distance_m=50, height_m=85)
    parameters["camera"]["orientation"]["roll_deg"] = roll_deg
    parameters["occlusion"] = {"enabled": False}
    with monkeypatch.context() as disabled:
        disabled.setattr(
            DsmLookup, "window", lambda *_, **__: pytest.fail("Unexpected WCS call")
        )
        baseline = client.post(URL, files=_parts(parameters))
    assert baseline.status_code == 200
    rendered = baseline.json()
    assert "occlusion" not in rendered

    del parameters["occlusion"]
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200
    result = response.json()
    assert result["occlusion"]["dataset"] == "nrw_dom1"
    assert result["occlusion"]["min_distance_m"] == 20
    assert result["turbines"][0]["outcome"] == "drawn"
    mask = result["turbines"][0]["occlusion"]
    assert mask["status"] == "applied"
    assert 0 < mask["hidden_fraction"] < 1
    # At 50 m the 10 m obstacle projects to 20 m height on the turbine plane.
    lower_px, upper_px = ((50, 40), (50, 25)) if roll_deg == 0 else ((40, 50), (25, 50))
    with (
        Image.open(BytesIO(base64.b64decode(rendered["image"]["data"]))) as baseline,
        Image.open(BytesIO(base64.b64decode(result["image"]["data"]))) as masked,
    ):
        assert baseline.getpixel(lower_px) == (37, 99, 235)
        assert masked.getpixel(lower_px) == (255, 255, 255)
        assert masked.getpixel(upper_px) == (37, 99, 235)


def test_schematic_gif_rotates_and_reuses_dom1_mask(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surface_wall(monkeypatch, distance_m=50, height_m=88)
    window = DsmLookup.window
    windows = []

    def count_window(lookup, bounds):
        windows.append(bounds)
        return window(lookup, bounds)

    monkeypatch.setattr(DsmLookup, "window", count_window)
    parameters["animation"] = True
    parameters["camera"]["intrinsics"] = {
        "fx_px": 300,
        "fy_px": 300,
        "cx_px": 150,
        "cy_px": 150,
    }
    image = _raster((301, 301))
    response = client.post(URL, files=_parts(parameters, image))
    assert response.status_code == 200
    result = response.json()
    assert len(windows) == 1
    assert result["image"]["mime_type"] == "image/gif"
    assert result["animation"] == {
        "fps": 24,
        "rotor_rpm": 12,
        "loop_duration_ms": 1670,
        "source_width_px": 301,
        "source_height_px": 301,
    }
    assert result["turbines"][0]["outcome"] == "drawn"
    assert 0 < result["turbines"][0]["occlusion"]["hidden_fraction"] < 1

    # The wall's apparent height near the hub is 26 m, just below the hub.
    # Check that moving blade pixels below it are masked throughout the loop.
    rotor_frames = set()
    durations = []
    with Image.open(BytesIO(base64.b64decode(result["image"]["data"]))) as gif:
        assert gif.format == "GIF"
        assert gif.info["loop"] == 0
        assert gif.n_frames == 40
        for frame in ImageSequence.Iterator(gif):
            durations.append(frame.info["duration"])
            with frame.convert("RGB") as rgb, rgb.crop((116, 22, 185, 71)) as rotor:
                assert rgb.getpixel((150, 65)) == (37, 99, 235)
                assert rgb.getpixel((150, 110)) == (255, 255, 255)
                with rgb.crop((116, 75, 185, 151)) as hidden:
                    assert hidden.getcolors() == [(69 * 76, (255, 255, 255))]
                rotor_frames.add(rotor.tobytes())
    assert sum(durations) == 1670
    assert set(durations) == {40, 50}
    assert len(rotor_frames) > 30

    parameters["occlusion"] = {"enabled": False}
    response = client.post(URL, files=_parts(parameters, image))
    assert response.status_code == 200
    assert len(windows) == 1
    with Image.open(BytesIO(base64.b64decode(response.json()["image"]["data"]))) as gif:
        with gif.convert("RGB") as rgb:
            assert rgb.getpixel((150, 110)) == (37, 99, 235)


def test_schematic_gif_caps_resolution_and_keeps_source_pixel_coordinates(
    client: TestClient, parameters: Parameters
) -> None:
    parameters["animation"] = True
    parameters["occlusion"] = {"enabled": False}
    parameters["camera"]["intrinsics"] = {
        "fx_px": 800,
        "fy_px": 800,
        "cx_px": 799.5,
        "cy_px": 399.5,
    }
    response = client.post(URL, files=_parts(parameters, _raster((1600, 800))))
    assert response.status_code == 200
    result = response.json()
    assert result["animation"]["source_width_px"] == 1600
    assert result["image"]["width_px"] == 1280
    assert result["image"]["height_px"] == 640
    assert result["camera_used"]["intrinsics"]["fx_px"] == 800
    assert result["turbines"][0]["projected_hub_px"] == {
        "x_px": pytest.approx(799.5, abs=1),
        "y_px": pytest.approx(159.5, abs=1),
    }
    with Image.open(BytesIO(base64.b64decode(result["image"]["data"]))) as gif:
        assert gif.size == (1280, 640)
        with gif.convert("RGB") as rgb:
            assert rgb.getpixel((640, 200)) == (37, 99, 235)


@pytest.mark.parametrize(
    ("mode", "animation"), [("blender", True), ("schematic", "true")]
)
def test_animation_requires_schematic_mode_and_json_boolean(
    client: TestClient, parameters: Parameters, mode: str, animation: bool | str
) -> None:
    parameters.update(visualization=mode, animation=animation)
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "/animation"


def test_dom1_near_exclusion_skips_nearby_wall(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surface_wall(monkeypatch, distance_m=15, height_m=85)
    parameters["occlusion"] = {"min_distance_m": 0}
    close = client.post(URL, files=_parts(parameters)).json()
    assert close["turbines"][0]["outcome"] == "occluded"
    assert close["turbines"][0]["occlusion"]["hidden_fraction"] == 1
    assert "NO_TURBINES_DRAWN" not in {warning["code"] for warning in close["warnings"]}
    del parameters["occlusion"]
    far = client.post(URL, files=_parts(parameters)).json()
    assert far["turbines"][0]["outcome"] == "drawn"
    assert far["turbines"][0]["occlusion"]["hidden_fraction"] == 0


def test_blender_mode_uses_the_same_dom1_mask_and_reports_sun(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surface_wall(monkeypatch, distance_m=50, height_m=85)

    def render_layers(session, job):
        assert job["size"] == RASTER_SIZE
        assert job["lighting"]["source"] == "request"
        assert job["turbines"][0]["hub_m"] == 30
        assert job["turbines"][0]["radius_m"] == 10
        with Image.new("RGBA", (7, 36), (214, 218, 223, 255)) as layer:
            layer.save(session / "0.png")
        return [{"outcome": "drawn", "bounds": [47, 15, 54, 51]}]

    monkeypatch.setattr(blender, "_render_layers", render_layers)
    parameters["visualization"] = "blender"
    parameters["image"] = {"captured_at": "2026-06-21T12:00:00+02:00"}
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200
    result = response.json()
    assert result["visualization"] == "blender"
    assert result["lighting"]["mode"] == "sun_and_sky"
    assert result["lighting"]["sun_elevation_deg"] > 50
    assert result["turbines"][0]["style"]["category"] == "model"
    assert 0 < result["turbines"][0]["occlusion"]["hidden_fraction"] < 1
    with Image.open(BytesIO(base64.b64decode(result["image"]["data"]))) as image:
        assert image.getpixel((50, 25)) == (214, 218, 223)
        assert image.getpixel((50, 40)) == (255, 255, 255)


def test_blender_timeout_returns_problem(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timeout(*_args, **_kwargs):
        raise blender.BlenderRenderError("timeout")

    monkeypatch.setattr(blender, "_render_layers", timeout)
    parameters["visualization"] = "blender"
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 503
    assert response.json()["code"] == "BLENDER_TIMEOUT"


def test_visualization_mode_is_validated(
    client: TestClient, parameters: Parameters
) -> None:
    parameters["visualization"] = "animation"
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "/visualization"


def test_dom1_ignores_surface_returns_at_the_turbine(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surface_wall(monkeypatch, distance_m=99, height_m=200)
    parameters["occlusion"] = {"enabled": True}
    result = client.post(URL, files=_parts(parameters)).json()
    assert result["turbines"][0]["outcome"] == "drawn"
    assert result["turbines"][0]["occlusion"]["hidden_fraction"] == 0


def test_dom1_masks_a_turbine_across_a_long_diagonal(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = []

    @contextmanager
    def open_grid(_lookup, bounds):
        requests.append(bounds)
        west, south, east, north = bounds
        with Image.new("F", (east - west, north - south), 74) as raster:
            obstacle_north = 5_763_000
            if south <= obstacle_north < north:
                row = north - 1 - obstacle_north
                ImageDraw.Draw(raster).line((0, row, raster.width - 1, row), fill=105)
            yield SurfaceGrid(raster, west, north, -9999)

    monkeypatch.setattr(DsmLookup, "_open_grid", open_grid)
    parameters["camera"]["orientation"]["heading_deg"] = 45
    parameters["camera"]["intrinsics"].update(fx_px=1_400, fy_px=1_400)
    parameters["turbines"][0].update(
        position={"easting_m": 504_000, "northing_m": 5_765_000},
        hub_height_m=100,
        rotor_diameter_m=100,
    )
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200
    result = response.json()["turbines"][0]
    assert result["outcome"] == "drawn"
    assert result["occlusion"]["status"] == "applied"
    assert 0 < result["occlusion"]["hidden_fraction"] < 1
    assert len(requests) > 1
    assert (
        sum((east - west) * (north - south) for west, south, east, north in requests)
        < 3_000_000
    )


def test_dom1_does_not_query_for_a_turbine_behind_the_camera(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        DsmLookup, "window", lambda *_, **__: pytest.fail("Unexpected WCS call")
    )
    parameters["camera"]["orientation"]["heading_deg"] = 180
    parameters["occlusion"] = {"enabled": True}
    result = client.post(URL, files=_parts(parameters)).json()
    assert result["turbines"][0]["outcome"] == "behind_camera"
    assert "occlusion" not in result["turbines"][0]


def test_dom1_nodata_keeps_unmasked_turbine_and_reports_fallback(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surface_wall(monkeypatch, distance_m=50, height_m=-9999)
    parameters["occlusion"] = {"enabled": False}
    baseline = client.post(URL, files=_parts(parameters)).json()
    del parameters["occlusion"]
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200
    result = response.json()
    assert result["image"]["data"] == baseline["image"]["data"]
    assert result["turbines"][0]["occlusion"] == {
        "status": "skipped",
        "reason": "no_data",
    }
    assert any(w["code"] == "DSM_OCCLUSION_SKIPPED" for w in result["warnings"])


@pytest.mark.parametrize("value", [-1, 501, "10", None, True])
def test_dom1_near_distance_requires_bounded_number(
    client: TestClient, parameters: Parameters, value: object
) -> None:
    parameters["occlusion"] = {"enabled": True, "min_distance_m": value}
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "/occlusion/min_distance_m"


def _jpeg_with_camera_exif(
    *,
    orientation: int = 1,
    heading_deg: int = 17,
    north_reference: str = "T",
    datum: str | None = "WGS-84",
    gps_date: str | None = None,
    equivalent_focal_length: int | None = None,
    digital_zoom_ratio: IFDRational | None = None,
    make: str | None = None,
) -> bytes:
    size = (100, 80)
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    exif[ExifTags.Base.ImageDescription] = "Private fixture metadata"
    if make is not None:
        exif[ExifTags.Base.Make] = make
    gps = {
        ExifTags.GPS.GPSLongitudeRef: "E",
        ExifTags.GPS.GPSLongitude: (IFDRational(9), IFDRational(0), IFDRational(0)),
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (IFDRational(52), IFDRational(0), IFDRational(0)),
        ExifTags.GPS.GPSImgDirectionRef: north_reference,
        ExifTags.GPS.GPSImgDirection: IFDRational(heading_deg),
        ExifTags.GPS.GPSAltitudeRef: b"\0",
        ExifTags.GPS.GPSAltitude: IFDRational(11333, 100),
    }
    if datum is not None:
        gps[ExifTags.GPS.GPSMapDatum] = datum
    if gps_date is not None:
        gps[ExifTags.GPS.GPSDateStamp] = gps_date
    exif[ExifTags.IFD.GPSInfo] = gps
    camera = {
        ExifTags.Base.FocalLength: IFDRational(10),
        ExifTags.Base.ExifImageWidth: size[0],
        ExifTags.Base.ExifImageHeight: size[1],
    }
    if equivalent_focal_length is None:
        camera.update(
            {
                ExifTags.Base.FocalPlaneXResolution: IFDRational(200),
                ExifTags.Base.FocalPlaneYResolution: IFDRational(400),
                ExifTags.Base.FocalPlaneResolutionUnit: 3,
            }
        )
    else:
        camera[ExifTags.Base.FocalLengthIn35mmFilm] = equivalent_focal_length
    if digital_zoom_ratio is not None:
        camera[ExifTags.Base.DigitalZoomRatio] = digital_zoom_ratio
    exif[ExifTags.IFD.Exif] = camera
    return _raster(size, fmt="JPEG", exif=exif)


def _dji_jpeg(*, yaw: str = "-90") -> bytes:
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "DJI"
    exif[ExifTags.Base.Model] = "FC8482"
    xmp = (
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:drone="http://www.dji.com/drone-dji/1.0/">'
        f'<rdf:Description drone:GimbalYawDegree="{yaw}" drone:GpsStatus="Normal" '
        'drone:GimbalPitchDegree="-9.1" drone:GimbalRollDegree="0"/>'
        "</rdf:RDF>"
    ).encode()
    with Image.new("RGB", (101, 100), "white") as image, BytesIO() as buffer:
        image.save(buffer, format="JPEG", exif=exif, xmp=xmp)
        return buffer.getvalue()


def test_upload_renders_png_with_style_and_effective_camera(
    client: TestClient, parameters: Parameters
) -> None:
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200, response.json()
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["api_version"] == "0.1" and data["request_id"]
    assert data["calibration"] == {"applied": False}
    assert (
        data["image"]["mime_type"] == PNG_TYPE and data["image"]["encoding"] == "base64"
    )
    assert (data["image"]["width_px"], data["image"]["height_px"]) == RASTER_SIZE
    with Image.open(
        BytesIO(base64.b64decode(data["image"]["data"], validate=True))
    ) as image:
        assert image.format == "PNG" and image.size == RASTER_SIZE
        assert image.getpixel((50, 20)) == (37, 99, 235)
        assert image.getpixel((0, 0)) == (255, 255, 255)
        assert not image.getexif()
    turbine = data["turbines"][0]
    assert turbine["outcome"] == "drawn"
    assert turbine["projected_hub_px"] == {"x_px": 50, "y_px": 20}
    assert turbine["label"] == "Turbine 1"
    assert turbine["style"] == {"category": "uniform", "color_hex": "#2563EB"}
    assert data["camera_used"]["position"]["elevation"]["datum"] == "DHHN2016_NHN"
    assert data["camera_value_sources"]["/orientation/roll_deg"] == {
        "source": "override",
        "input_paths": ["/camera/orientation/roll_deg"],
    }


@pytest.mark.parametrize("camera_height", [None, 0])
def test_terrain_heights_drive_the_projection(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    camera_height: float | None,
) -> None:
    lookups = []

    def ground_height(lookup: DgmElevationLookup, east: float, north: float) -> float:
        lookups.append((east, north))
        return 70.0 if north == 5_761_000 else 80.0

    monkeypatch.setattr(DgmElevationLookup, "elevation_at", ground_height)
    position = parameters["camera"]["position"]
    turbine_position = parameters["turbines"][0]["position"]
    if camera_height is None:
        position.pop("elevation")
        turbine_position.pop("elevation")
        expected_camera_height = 71.6
        expected_locations = [(500_000, 5_761_000), (500_000, 5_761_100)]
    else:
        position["elevation"]["value_m"] = camera_height
        turbine_position["elevation"]["value_m"] = 999
        expected_camera_height = camera_height
        expected_locations = [(500_000, 5_761_100)]

    response = client.post(
        URL, files=_parts(parameters, _jpeg_with_camera_exif(), JPEG_TYPE)
    )
    assert response.status_code == 200, response.json()
    data = response.json()
    elevation = data["camera_used"]["position"]["elevation"]
    assert elevation["value_m"] == pytest.approx(expected_camera_height)
    assert elevation["datum"] == "DHHN2016_NHN"
    turbine = data["turbines"][0]
    assert turbine["base_elevation"] == {
        "value_m": 80,
        "datum": "DHHN2016_NHN",
        "source": "backend_model",
        "dataset": "nrw_dgm1",
    }
    assert turbine["projected_hub_px"] == pytest.approx(
        {"x_px": 50, "y_px": 50 - (80 + 30 - expected_camera_height)}
    )
    assert lookups == expected_locations
    warnings = {warning["code"]: warning for warning in data["warnings"]}
    source = data["camera_value_sources"]["/position/elevation/value_m"]
    if camera_height is None:
        assert elevation["source"] == "backend_model"
        assert source["dataset"] == "nrw_dgm1"
        assert warnings["CAMERA_HEIGHT_ASSUMED"]["offset_m"] == 1.60
    else:
        assert source["source"] == "override"
        assert "CAMERA_HEIGHT_ASSUMED" not in warnings


@pytest.mark.parametrize(
    ("error", "status", "code", "camera_lookup", "path"),
    [
        (DgmNoData, 422, "TERRAIN_NO_DATA", True, "/camera/position"),
        (
            DgmUnavailable,
            503,
            "TERRAIN_SERVICE_UNAVAILABLE",
            False,
            "/turbines/0/position",
        ),
    ],
)
def test_terrain_lookup_errors_identify_the_position(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    status: int,
    code: str,
    camera_lookup: bool,
    path: str,
) -> None:
    def fail_lookup(*_args: object) -> float:
        raise error("internal diagnostic")

    monkeypatch.setattr(DgmElevationLookup, "elevation_at", fail_lookup)
    if camera_lookup:
        parameters["camera"]["position"].pop("elevation")
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == status, response.json()
    assert response.json()["code"] == code
    assert response.json()["errors"][0]["path"] == path
    assert "internal diagnostic" not in response.text


def test_offscreen_turbines_are_reported_in_request_order(
    client: TestClient, parameters: Parameters
) -> None:
    behind = parameters["turbines"][0]
    behind["position"]["northing_m"] = 5_760_900
    outside = deepcopy(behind)
    outside["id"] = "outside"
    outside["source"]["feature_id"] = "fixture-outside"
    outside["position"].update(easting_m=500_300, northing_m=5_761_100)
    parameters["turbines"].append(outside)
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 200
    data = response.json()
    assert [t["outcome"] for t in data["turbines"]] == [
        "behind_camera",
        "outside_frame",
    ]
    assert "projected_hub_px" not in data["turbines"][0]
    assert data["turbines"][1]["projected_hub_px"]["x_px"] == pytest.approx(350)
    assert {warning["code"] for warning in data["warnings"]} >= {
        "TURBINE_BEHIND_CAMERA",
        "TURBINE_OUTSIDE_FRAME",
        "NO_TURBINES_DRAWN",
    }


@pytest.mark.parametrize(
    "position_override", [{"longitude_deg": 9.001}, {"easting_m": 500_100}, {}]
)
def test_merges_exif_and_partial_camera_overrides(
    client: TestClient, parameters: Parameters, position_override: Parameters
) -> None:
    parameters["camera"] = {
        "position": {"elevation": {"value_m": 75}, **position_override},
        "orientation": {"pitch_deg": 0, "roll_deg": 0},
        "intrinsics": {"focal_length_mm": 6},
    }
    response = client.post(
        URL, files=_parts(parameters, _jpeg_with_camera_exif(), JPEG_TYPE)
    )
    assert response.status_code == 200, response.json()
    data = response.json()
    camera, sources = data["camera_used"], data["camera_value_sources"]
    point = ProjectedPosition.from_wgs84(
        latitude_deg=52,
        longitude_deg=position_override.get("longitude_deg", 9),
        elevation_m=75,
    )
    assert camera["position"]["easting_m"] == pytest.approx(
        position_override.get("easting_m", point.easting_m)
    )
    assert camera["position"]["northing_m"] == pytest.approx(point.northing_m)
    assert camera["orientation"]["heading_deg"] == 17
    assert camera["orientation"]["pitch_deg"] == 0
    assert camera["intrinsics"] == {
        "fx_px": 120,
        "fy_px": 240,
        "cx_px": 49.5,
        "cy_px": 39.5,
    }
    assert sources["/position/easting_m"]["source"] == (
        "override" if "easting_m" in position_override else "derived"
    )
    assert "GPSLatitude" in sources["/position/northing_m"]["exif_tags"]
    assert sources["/orientation/heading_deg"]["source"] == "exif"
    assert sources["/intrinsics/fx_px"]["input_paths"] == [
        "/camera/intrinsics/focal_length_mm"
    ]
    assert "FocalPlaneXResolution" in sources["/intrinsics/fx_px"]["exif_tags"]
    assert "FocalLength" not in sources["/intrinsics/fx_px"]["exif_tags"]
    with Image.open(BytesIO(base64.b64decode(data["image"]["data"]))) as image:
        assert not image.getexif()


@pytest.mark.parametrize("orientation", [5, 6])
def test_rotated_and_reflected_photo_uses_normalized_exif_intrinsics(
    client: TestClient, parameters: Parameters, orientation: int
) -> None:
    parameters["camera"]["intrinsics"] = {}
    parameters["image"] = {"width_px": 80, "height_px": 100}
    image = _jpeg_with_camera_exif(orientation=orientation)
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200, response.json()
    data = response.json()
    assert (data["image"]["width_px"], data["image"]["height_px"]) == (80, 100)
    assert data["camera_used"]["intrinsics"] == {
        "fx_px": 400,
        "fy_px": 200,
        "cx_px": 39.5,
        "cy_px": 49.5,
    }
    assert (
        "Orientation" in data["camera_value_sources"]["/intrinsics/fx_px"]["exif_tags"]
    )
    parameters["image"]["orientation"] = "normalized"
    assert (
        client.post(URL, files=_parts(parameters, image, JPEG_TYPE)).json()["code"]
        == "IMAGE_NOT_NORMALIZED"
    )


def test_dji_gimbal_angles_are_used_per_field(
    client: TestClient, parameters: Parameters
) -> None:
    parameters["assume_turbines_in_frame"] = True
    parameters["camera"].pop("orientation")
    image = _dji_jpeg()
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["camera_used"]["orientation"] == {
        "heading_deg": 270,
        "pitch_deg": -9.1,
        "roll_deg": 0,
        "north_reference": "true",
    }
    assert data["camera_value_sources"]["/orientation/heading_deg"] == {
        "source": "derived",
        "xmp_tags": ["drone-dji:GimbalYawDegree"],
    }
    assert {warning["code"] for warning in data["warnings"]} >= {
        "DJI_HEADING_ESTIMATED"
    }
    assert data["turbines"][0]["outcome"] != "drawn"

    parameters["camera"]["orientation"] = {"heading_deg": 0}
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["camera_used"]["orientation"]["heading_deg"] == 0
    assert data["camera_used"]["orientation"]["pitch_deg"] == -9.1
    assert (
        data["camera_value_sources"]["/orientation/heading_deg"]["source"] == "override"
    )


def test_dji_invalid_yaw_and_missing_elevation_require_overrides(
    client: TestClient, parameters: Parameters
) -> None:
    parameters["camera"].pop("orientation")
    parameters["camera"]["position"].pop("elevation")
    response = client.post(
        URL, files=_parts(parameters, _dji_jpeg(yaw="NaN"), JPEG_TYPE)
    )
    assert response.status_code == 422, response.json()
    assert {error["path"] for error in response.json()["errors"]} == {
        "/camera/orientation/heading_deg",
        "/camera/position/elevation/value_m",
    }


def test_zero_heading_overrides_nonzero_exif_and_null_is_invalid(
    client: TestClient, parameters: Parameters
) -> None:
    parameters["assume_turbines_in_frame"] = True
    parameters["turbines"][0]["position"].update(
        easting_m=500_100, northing_m=5_761_000
    )
    image = _jpeg_with_camera_exif()
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200
    assert response.json()["turbines"][0]["outcome"] != "drawn"
    assert response.json()["camera_used"]["orientation"]["heading_deg"] == 0
    assert (
        response.json()["camera_value_sources"]["/orientation/heading_deg"]["source"]
        == "override"
    )
    parameters["camera"]["orientation"]["heading_deg"] = None
    invalid = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert invalid.status_code == 422
    assert invalid.json()["errors"][0]["path"] == "/camera/orientation/heading_deg"


@pytest.mark.parametrize(("heading", "offset"), [(270, 90), (90, -90), (180, 180)])
def test_heading_test_applies_unique_offset(
    client: TestClient, parameters: Parameters, heading: int, offset: int
) -> None:
    parameters["assume_turbines_in_frame"] = True
    parameters["camera"]["orientation"].pop("heading_deg")
    image = _jpeg_with_camera_exif(heading_deg=heading)

    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["camera_used"]["orientation"]["heading_deg"] == 0
    assert data["turbines"][0]["outcome"] == "drawn"
    assert data["calibration"] == {"applied": False}
    warning = next(
        item
        for item in data["warnings"]
        if item["code"] == "EXIF_HEADING_TEST_ADJUSTED"
    )
    assert warning["original_heading_deg"] == heading
    assert warning["offset_deg"] == offset
    assert data["camera_value_sources"]["/orientation/heading_deg"] == {
        "source": "derived",
        "input_paths": ["/assume_turbines_in_frame"],
        "exif_tags": ["GPSImgDirection", "GPSImgDirectionRef"],
    }


@pytest.mark.parametrize(
    ("enabled", "turbine_offsets", "drawn"),
    [
        (None, [(0, 100)], [False]),
        (False, [(0, 100)], [False]),
        (True, [(100, 0), (0, 100)], [True, False]),
        (True, [(-200, 200)], [False]),
        (True, [(0, 100), (0, -100)], [False, False]),
    ],
    ids=["omitted", "disabled", "original_hit", "no_match", "ambiguous"],
)
def test_heading_test_preserves_original_when_no_unique_adjustment(
    client: TestClient,
    parameters: Parameters,
    enabled: bool | None,
    turbine_offsets: list[tuple[int, int]],
    drawn: list[bool],
) -> None:
    if enabled is not None:
        parameters["assume_turbines_in_frame"] = enabled
    parameters["camera"]["orientation"].pop("heading_deg")
    template = parameters["turbines"][0]
    parameters["turbines"] = []
    for index, (east, north) in enumerate(turbine_offsets):
        turbine = deepcopy(template)
        turbine["id"] = f"turbine-{index}"
        turbine["source"]["feature_id"] = f"Windenergieinbetrieb.fixture-{index}"
        turbine["position"].update(
            easting_m=500_000 + east, northing_m=5_761_000 + north
        )
        parameters["turbines"].append(turbine)

    image = _jpeg_with_camera_exif(heading_deg=90)
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["camera_used"]["orientation"]["heading_deg"] == 90
    assert data["camera_value_sources"]["/orientation/heading_deg"]["source"] == "exif"
    assert [turbine["outcome"] == "drawn" for turbine in data["turbines"]] == drawn
    assert "EXIF_HEADING_TEST_ADJUSTED" not in {
        item["code"] for item in data["warnings"]
    }


@pytest.mark.parametrize("enabled", [None, 1, "true"])
def test_heading_test_requires_json_boolean(
    client: TestClient, parameters: Parameters, enabled: object
) -> None:
    parameters["assume_turbines_in_frame"] = enabled
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "/assume_turbines_in_frame"


@pytest.mark.parametrize("override", [False, True])
def test_magnetic_heading_and_35mm_fov_fallback(
    client: TestClient, parameters: Parameters, override: bool
) -> None:
    image = _jpeg_with_camera_exif(
        north_reference="M",
        gps_date="2026:11:19",
        equivalent_focal_length=50,
        digital_zoom_ratio=IFDRational(121, 100),
    )
    camera = parameters["camera"]
    if override:
        camera["intrinsics"] = {"horizontal_fov_deg": 90}
    else:
        camera["orientation"].pop("heading_deg")
        camera.pop("intrinsics")
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200
    result = response.json()
    used = result["camera_used"]
    sources = result["camera_value_sources"]
    warnings = {warning["code"] for warning in result["warnings"]}
    if override:
        assert used["orientation"]["heading_deg"] == 0
        assert used["intrinsics"]["fx_px"] == pytest.approx(50)
        assert "EXIF_MAGNETIC_HEADING_CORRECTED" not in warnings
        assert "EXIF_APPROXIMATE_FOV" not in warnings
    else:
        assert used["orientation"]["heading_deg"] == pytest.approx(20.96, abs=0.01)
        assert used["intrinsics"]["fx_px"] == pytest.approx(147.99 * 1.21, abs=0.01)
        assert "DigitalZoomRatio" in sources["/intrinsics/fx_px"]["exif_tags"]
        assert sources["/orientation/heading_deg"]["source"] == "derived"
        assert "GPSDateStamp" in sources["/orientation/heading_deg"]["exif_tags"]
        assert "FocalLengthIn35mmFilm" in sources["/intrinsics/fx_px"]["exif_tags"]
        assert {"EXIF_MAGNETIC_HEADING_CORRECTED", "EXIF_APPROXIMATE_FOV"} <= warnings


def test_magnetic_heading_without_model_date_is_unresolved(
    client: TestClient, parameters: Parameters
) -> None:
    image = _jpeg_with_camera_exif(north_reference="M", gps_date="2099:11:19")
    parameters["camera"]["orientation"].pop("heading_deg")
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 422
    assert response.json()["errors"][0]["path"] == "/camera/orientation/heading_deg"


@pytest.mark.parametrize(("zoom", "scale"), [(None, 1), (0, 1), (1, 1), (2, 2)])
def test_35mm_fov_uses_the_normalized_raster_and_digital_zoom(
    client: TestClient, parameters: Parameters, zoom: int | None, scale: int
) -> None:
    image = _jpeg_with_camera_exif(
        orientation=6,
        equivalent_focal_length=50,
        digital_zoom_ratio=IFDRational(zoom) if zoom is not None else None,
    )
    parameters["camera"]["intrinsics"] = {"kind": "horizontal_fov"}
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200
    result = response.json()
    assert result["image"]["width_px"] == 80
    intrinsics = result["camera_used"]["intrinsics"]
    assert intrinsics["fx_px"] == pytest.approx(147.99 * scale, abs=0.01)
    assert intrinsics["fy_px"] == pytest.approx(intrinsics["fx_px"])
    tags = result["camera_value_sources"]["/intrinsics/fx_px"]["exif_tags"]
    assert "Orientation" in tags
    assert ("DigitalZoomRatio" in tags) == (scale > 1)


def test_apple_35mm_equivalent_already_includes_digital_zoom(
    client: TestClient, parameters: Parameters
) -> None:
    image = _jpeg_with_camera_exif(
        orientation=6,
        equivalent_focal_length=50,
        digital_zoom_ratio=IFDRational(2),
        make="Apple",
    )
    parameters["camera"]["intrinsics"] = {"kind": "horizontal_fov"}
    response = client.post(URL, files=_parts(parameters, image, JPEG_TYPE))
    assert response.status_code == 200
    result = response.json()
    intrinsics = result["camera_used"]["intrinsics"]
    assert intrinsics["fx_px"] == pytest.approx(147.99, abs=0.01)
    tags = result["camera_value_sources"]["/intrinsics/fx_px"]["exif_tags"]
    assert "DigitalZoomRatio" not in tags


def test_pixel_limit_accepts_24_megapixel_phone_photos() -> None:
    # iPhone "24 MP" photos are 5712 x 4284, slightly above 24 million pixels.
    photo = normalization.load_normalized_image(
        _raster((5712, 4284), fmt="JPEG"), JPEG_TYPE
    )
    assert (photo.width_px, photo.height_px) == (5712, 4284)


@pytest.mark.parametrize(
    "camera", [None, {}, {"intrinsics": {}, "position": {}, "orientation": {}}]
)
def test_unusable_exif_reports_all_unresolved_fields(
    client: TestClient, parameters: Parameters, camera: Parameters | None
) -> None:
    parameters.pop("camera")
    if camera is not None:
        parameters["camera"] = camera
    response = client.post(
        URL,
        files=_parts(
            parameters,
            _jpeg_with_camera_exif(north_reference="M", datum="ED50"),
            JPEG_TYPE,
        ),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "CAMERA_PARAMETERS_UNRESOLVED"
    assert {item["path"] for item in response.json()["errors"]} == {
        "/camera/position/longitude_deg",
        "/camera/position/latitude_deg",
        "/camera/orientation/heading_deg",
        "/camera/orientation/pitch_deg",
        "/camera/orientation/roll_deg",
    }


def _change(document: Parameters, path: str, value: Any) -> None:
    parents = path.split("/")
    current = document
    for key in parents[:-1]:
        current = current[int(key) if isinstance(current, list) else key]
    current[parents[-1]] = value


@pytest.mark.parametrize(
    ("path", "value", "status", "code"),
    [
        ("api_version", "9.0", 422, "UNSUPPORTED_API_VERSION"),
        ("reference_points", [{}], 422, "VALIDATION_ERROR"),
        ("image", {"width_px": 30}, 422, "IMAGE_DIMENSION_MISMATCH"),
        ("camera/orientation/heading_deg", None, 422, "VALIDATION_ERROR"),
        ("camera/orientation/pitch_deg", "0", 422, "VALIDATION_ERROR"),
        ("camera/orientation/roll_deg", False, 422, "VALIDATION_ERROR"),
        ("camera/position/longitude_deg", 9, 422, "VALIDATION_ERROR"),
        ("camera/position/elevation/datum", "WGS84", 422, "UNSUPPORTED_VERTICAL_DATUM"),
        ("camera/intrinsics/focal_length_mm", 10, 422, "VALIDATION_ERROR"),
        ("camera/intrinsics/cx_px", 101, 422, "VALIDATION_ERROR"),
        ("turbines/0/position/latitude_deg", 52, 422, "VALIDATION_ERROR"),
        ("turbines/0/hub_height_m", 500, 422, "VALIDATION_ERROR"),
        ("turbines/0/rotor_diameter_m", 0, 422, "VALIDATION_ERROR"),
        ("turbines/0/status", "approved", 422, "VALIDATION_ERROR"),
        (
            "turbines/0/source/retrieved_at",
            "2026-11-19T08:00:00+00:99",
            422,
            "VALIDATION_ERROR",
        ),
        (
            "provenance",
            {"/camera/missing": {"source": "fixture"}},
            422,
            "VALIDATION_ERROR",
        ),
    ],
)
def test_rejects_invalid_parameters(
    client: TestClient,
    parameters: Parameters,
    path: str,
    value: Any,
    status: int,
    code: str,
) -> None:
    _change(parameters, path, value)
    response = client.post(URL, files=_parts(parameters))
    assert response.status_code == status and response.json()["code"] == code
    assert response.json()["request_id"]


def test_rejects_duplicate_records_and_too_many_turbines(
    client: TestClient, parameters: Parameters
) -> None:
    record = parameters["turbines"][0]
    parameters["turbines"] = [record] * 101
    limited = client.post(URL, files=_parts(parameters))
    assert (
        limited.status_code == 413
        and limited.json()["code"] == "TURBINE_LIMIT_EXCEEDED"
    )
    duplicate = deepcopy(record)
    duplicate["id"] = "duplicate-feature"
    parameters["turbines"] = [record, duplicate]
    rejected = client.post(URL, files=_parts(parameters))
    assert rejected.status_code == 422
    assert rejected.json()["errors"][0]["path"] == "/turbines/1/source/feature_id"
    duplicate["id"] = record["id"]
    assert (
        client.post(URL, files=_parts(parameters)).json()["errors"][0]["path"]
        == "/turbines/1/id"
    )


@pytest.mark.parametrize(
    "raw", [b"[] trailing", b'{"x":1,"x":2}', b'{"x":NaN}', b"\xff"]
)
def test_rejects_invalid_json(client: TestClient, raw: bytes) -> None:
    response = client.post(URL, files=_parts(raw))
    assert response.status_code == 400 and response.json()["code"] == "INVALID_JSON"
    assert response.json()["part"] == "parameters"


def test_requires_exactly_the_two_documented_parts(
    client: TestClient, parameters: Parameters
) -> None:
    image, params = _parts(parameters)
    for files, code in (
        ([image], "INVALID_MULTIPART"),
        ([params], "INVALID_MULTIPART"),
        ([image, params, params], "DUPLICATE_PART"),
        ([image, image, params], "DUPLICATE_PART"),
        ([image, params, ("extra", image[1])], "INVALID_MULTIPART"),
        (
            [image, ("parameters", ("params.txt", b"{}", "text/plain"))],
            "INVALID_MULTIPART",
        ),
    ):
        response = client.post(URL, files=files)
        assert response.status_code == 400 and response.json()["code"] == code
        assert response.headers["content-type"].startswith("application/problem+json")
    assert client.post(URL).status_code == 400


def test_rejects_truncated_multipart(client: TestClient) -> None:
    response = client.post(
        URL,
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
        content=(
            b'--upload\r\nContent-Disposition: form-data; name="image"\r\n'
            b"Content-Type: image/png\r\n\r\n"
        ),
    )
    assert (
        response.status_code == 400 and response.json()["code"] == "INVALID_MULTIPART"
    )


@pytest.mark.parametrize(
    ("data", "mime", "status", "code"),
    [
        (lambda: b"ignored", "image/gif", 415, "UNSUPPORTED_IMAGE_TYPE"),
        (lambda: b"\x89PNG\r\n\x1a\n", PNG_TYPE, 422, "INVALID_IMAGE"),
        (lambda: _raster(fmt="JPEG"), PNG_TYPE, 415, "UNSUPPORTED_IMAGE_TYPE"),
        (lambda: _raster(fmt="TIFF"), PNG_TYPE, 415, "UNSUPPORTED_IMAGE_TYPE"),
        (
            lambda: _jpeg_with_camera_exif(orientation=9),
            JPEG_TYPE,
            422,
            "INVALID_IMAGE",
        ),
    ],
)
def test_upload_errors(
    client: TestClient,
    parameters: Parameters,
    data: Callable[[], bytes],
    mime: str,
    status: int,
    code: str,
) -> None:
    response = client.post(URL, files=_parts(parameters, data(), mime))
    assert response.status_code == status and response.json()["code"] == code
    assert response.json()["part"] == "image"


def test_upload_rejects_animated_png(
    client: TestClient, parameters: Parameters
) -> None:
    with BytesIO() as buffer:
        first = Image.new("RGB", (3, 2), "red")
        second = Image.new("RGB", (3, 2), "blue")
        first.save(buffer, format="PNG", save_all=True, append_images=[second])
        response = client.post(URL, files=_parts(parameters, buffer.getvalue()))
    assert (
        response.status_code == 415
        and response.json()["code"] == "UNSUPPORTED_IMAGE_TYPE"
    )


@pytest.mark.parametrize("pillow_limit", [False, True])
def test_upload_pixel_limit(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    pillow_limit: bool,
) -> None:
    if pillow_limit:
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 2)
    else:
        monkeypatch.setattr(normalization, "MAX_DECODED_PIXELS", 5)
    response = client.post(URL, files=_parts(parameters, _raster((3, 2))))
    assert (
        response.status_code == 413
        and response.json()["code"] == "PIXEL_LIMIT_EXCEEDED"
    )


def test_upload_and_output_byte_limits(
    client: TestClient, parameters: Parameters, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _raster()
    monkeypatch.setattr(multipart, "MAX_IMAGE_BYTES", len(data))
    assert client.post(URL, files=_parts(parameters, data)).status_code == 200
    rejected = client.post(URL, files=_parts(parameters, data + b"0"))
    assert rejected.status_code == 413 and rejected.json()["code"] == "IMAGE_TOO_LARGE"
    with monkeypatch.context() as scoped:
        scoped.setattr(multipart, "MAX_PARAMETERS_BYTES", 20)
        rejected = client.post(URL, files=_parts(parameters, data))
        assert (
            rejected.status_code == 413
            and rejected.json()["code"] == "PARAMETERS_TOO_LARGE"
        )
    monkeypatch.setattr(visualization, "MAX_OUTPUT_IMAGE_BYTES", 20)
    for animation in (False, True):
        parameters["animation"] = animation
        rejected = client.post(URL, files=_parts(parameters, data))
        assert (
            rejected.status_code == 503
            and rejected.json()["code"] == "OUTPUT_LIMIT_EXCEEDED"
        )


def test_upload_request_limit_counts_stream_without_content_length(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(multipart, "MAX_REQUEST_BYTES", 32)
    response = client.post(
        URL,
        headers={"Content-Type": "multipart/form-data; boundary=upload"},
        content=iter(
            [b"--upload\r\n", b'Content-Disposition: form-data; name="image"\r\n']
        ),
    )
    assert "content-length" not in response.request.headers
    assert (
        response.status_code == 413 and response.json()["code"] == "REQUEST_TOO_LARGE"
    )


def test_render_capacity_is_released(
    client: TestClient, parameters: Parameters
) -> None:
    slots = visualizations.RENDER_SLOTS
    assert slots.acquire(blocking=False) and slots.acquire(blocking=False)
    try:
        response = client.post(URL, files=_parts(parameters))
        assert response.status_code == 503
        assert response.json()["code"] == "RENDER_CAPACITY_EXCEEDED"
    finally:
        slots.release()
        slots.release()
    assert client.post(URL, files=_parts(parameters)).status_code == 200


def _reference_point(
    point_id: str,
    pixel: tuple[float, float],
    east_m: float,
    north_m: float,
    height_reference: str = "ground",
) -> dict[str, Any]:
    """Describe a point by its offset from the fixture camera."""
    return {
        "id": point_id,
        "image_point": {"x_px": pixel[0], "y_px": pixel[1]},
        "map_position": {
            "easting_m": 500_000 + east_m,
            "northing_m": 5_761_000 + north_m,
        },
        "height_reference": height_reference,
    }


def _surface_heights(
    monkeypatch: pytest.MonkeyPatch, height_m: float, *, step_m: float = 0
) -> None:
    @contextmanager
    def window(_lookup, bounds):
        west, south, east, north = bounds
        with Image.new("F", (east - west, north - south), height_m) as raster:
            raster.putpixel((0, 0), height_m - step_m)
            yield SurfaceGrid(raster, west, north, -9999)

    monkeypatch.setattr(DsmLookup, "window", window)


# Seen with heading, pitch and roll 0 and fx 100: 10 m right of 100 m is 10 px,
# and 10 m above the camera is 10 px up.
GROUND_POINT = _reference_point("corner", (60, 50), 10, 100)
ROOF_POINT = _reference_point("roof", (20, 40), -30, 100, "surface")


def _calibration_request(parameters: Parameters, *points: dict[str, Any]) -> Parameters:
    parameters["camera"].pop("orientation")
    parameters["occlusion"] = {"enabled": False}
    parameters["reference_points"] = list(points)
    return parameters


def test_one_reference_point_replaces_missing_orientation(
    client: TestClient, parameters: Parameters
) -> None:
    request = _calibration_request(parameters, GROUND_POINT)
    response = client.post(URL, files=_parts(request))

    assert response.status_code == 200
    result = response.json()
    orientation = result["camera_used"]["orientation"]
    assert orientation["heading_deg"] == pytest.approx(0, abs=1e-3)
    assert orientation["pitch_deg"] == pytest.approx(0, abs=1e-3)
    assert orientation["roll_deg"] == 0
    assert result["camera_value_sources"]["/orientation/heading_deg"] == {
        "source": "derived",
        "input_paths": ["/reference_points"],
    }
    calibration = result["calibration"]
    assert calibration["applied"]
    assert calibration["solved"] == ["heading_deg", "pitch_deg"]
    assert calibration["points"][0]["elevation_m"] == 75
    assert calibration["points"][0]["dataset"] == "nrw_dgm1"
    codes = {warning["code"] for warning in result["warnings"]}
    assert {"CALIBRATION_UNCHECKED", "CALIBRATION_ROLL_ASSUMED"} <= codes


@pytest.mark.parametrize("step_m", [0, 5])
def test_ground_and_surface_points_correct_a_wrong_heading(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    step_m: float,
) -> None:
    _surface_heights(monkeypatch, 85, step_m=step_m)
    request = _calibration_request(parameters, GROUND_POINT, ROOF_POINT)
    request["camera"]["orientation"] = {"heading_deg": 8}
    response = client.post(URL, files=_parts(request))

    assert response.status_code == 200
    result = response.json()
    assert result["camera_used"]["orientation"]["heading_deg"] == pytest.approx(
        0, abs=1e-3
    )
    calibration = result["calibration"]
    assert calibration["solved"] == ["heading_deg", "pitch_deg", "roll_deg"]
    assert calibration["initial_orientation"] == {"heading_deg": 8}
    assert calibration["rms_error_px"] == pytest.approx(0, abs=1e-3)
    assert calibration["points"][1]["elevation_m"] == 85
    assert calibration["points"][1]["dataset"] == "nrw_dom1"
    codes = {warning["code"] for warning in result["warnings"]}
    assert ("CALIBRATION_HEIGHT_UNCERTAIN" in codes) == (step_m > 0)
    assert "CALIBRATION_UNCHECKED" not in codes


@pytest.mark.parametrize(
    ("points", "code", "path"),
    [
        (
            [GROUND_POINT, _reference_point("wrong", (5, 95), -30, 100)],
            "CALIBRATION_INCONSISTENT",
            "/reference_points/0",
        ),
        (
            [_reference_point("outside", (101, 50), 10, 100)],
            "VALIDATION_ERROR",
            "/reference_points/0/image_point",
        ),
        (
            [_reference_point("below", (50, 50), 0, 1)],
            "CALIBRATION_DEGENERATE",
            "/reference_points",
        ),
        (
            [GROUND_POINT, GROUND_POINT],
            "VALIDATION_ERROR",
            "/reference_points/1/id",
        ),
    ],
)
def test_rejects_unusable_reference_points(
    client: TestClient,
    parameters: Parameters,
    points: list[dict[str, Any]],
    code: str,
    path: str,
) -> None:
    request = _calibration_request(parameters, *points)
    response = client.post(URL, files=_parts(request))

    assert response.status_code == 422
    assert response.json()["code"] == code
    assert response.json()["errors"][0]["path"] == path


@pytest.mark.parametrize(
    ("reason", "status", "code"),
    [
        ("no_data", 422, "SURFACE_NO_DATA"),
        ("unavailable", 503, "SURFACE_SERVICE_UNAVAILABLE"),
    ],
)
def test_reports_a_missing_surface_height(
    client: TestClient,
    parameters: Parameters,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    status: int,
    code: str,
) -> None:
    def window(*_):
        raise DsmSkipped(reason)

    monkeypatch.setattr(DsmLookup, "window", window)
    request = _calibration_request(parameters, ROOF_POINT)
    response = client.post(URL, files=_parts(request))

    assert response.status_code == status
    assert response.json()["code"] == code
