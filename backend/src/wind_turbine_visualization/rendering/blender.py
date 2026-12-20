"""Run the headless Blender renderer and composite its cropped PNG layers."""

import json
import math
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal

from PIL import Image

from wind_turbine_visualization.camera.projection import CameraProjection
from wind_turbine_visualization.geo.coordinates import LocalFrame
from wind_turbine_visualization.rendering.lighting import Lighting
from wind_turbine_visualization.rendering.occlusion import SurfaceOcclusion
from wind_turbine_visualization.rendering.overlay import (
    OverlayResult,
    TurbinePlacement,
    TurbineRenderResult,
    foreground_for_turbine,
    remove_foreground,
)

_RENDER_TIME_S = 30
_RENDER_PIXEL_LIMIT = 40_000_000


class BlenderRenderError(RuntimeError):
    """The Blender subprocess could not produce a usable result."""

    def __init__(self, code: Literal["unavailable", "timeout", "work_limit"]) -> None:
        super().__init__(code)
        self.code = code


def _render_layers(session: Path, job: dict[str, object]) -> list[dict[str, object]]:
    executable = shutil.which(os.environ.get("WINDBLICK_BLENDER", "blender"))
    asset = os.environ.get("WINDBLICK_TURBINE_MODEL")
    if executable is None or asset is None or not Path(asset).is_file():
        raise BlenderRenderError("unavailable")
    (session / "job.json").write_text(
        json.dumps(job, allow_nan=False), encoding="utf-8"
    )
    try:
        subprocess.run(
            [
                executable,
                "--background",
                "--factory-startup",
                "--disable-autoexec",
                "--threads",
                str(min(4, os.process_cpu_count() or 1)),
                "--python-exit-code",
                "1",
                "--python",
                str(Path(__file__).with_name("blender_scene.py")),
                "--",
                str(Path(asset).resolve()),
                str(session),
            ],
            check=True,
            timeout=_RENDER_TIME_S,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "BLENDER_USER_RESOURCES": str(session / "blender-user")},
        )
        manifest = json.loads((session / "layers.json").read_bytes())
    except subprocess.TimeoutExpired as exc:
        raise BlenderRenderError("timeout") from exc
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise BlenderRenderError("unavailable") from exc
    if manifest == {"work_limit": True}:
        raise BlenderRenderError("work_limit")
    if not isinstance(manifest, list):
        raise BlenderRenderError("unavailable")
    return manifest


def _composite_layer(
    composite: Image.Image,
    session: Path,
    index: int,
    bounds: object,
    hidden: list[tuple[tuple[float, float], ...]],
) -> float | None:
    if (
        not isinstance(bounds, list)
        or len(bounds) != 4
        or any(type(coordinate) is not int for coordinate in bounds)
    ):
        raise BlenderRenderError("unavailable")
    left, top, right, bottom = bounds
    if not (
        0 <= left < right <= composite.width and 0 <= top < bottom <= composite.height
    ):
        raise BlenderRenderError("unavailable")
    try:
        with Image.open(session / f"{index}.png", formats=["PNG"]) as layer:
            if layer.mode != "RGBA" or layer.size != (right - left, bottom - top):
                raise BlenderRenderError("unavailable")
            with layer.getchannel("A") as alpha:
                if alpha.getbbox() is None:
                    return None
                fraction = remove_foreground(alpha, hidden, left, top)
                if fraction < 1:
                    layer.putalpha(alpha)
                    composite.alpha_composite(layer, (left, top))
                return fraction
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise BlenderRenderError("unavailable") from exc


def render_blender_overlay(
    photo: Image.Image,
    *,
    local_frame: LocalFrame,
    camera: CameraProjection,
    turbines: Sequence[TurbinePlacement],
    lighting: Lighting,
    occlusion: SurfaceOcclusion | None = None,
) -> tuple[OverlayResult, int]:
    """Render and mask 3D layers using the same normalized camera and DOM1 data."""
    if photo.size != camera.image_size:
        raise ValueError("Photo size must match the camera intrinsics")
    bases = [local_frame.to_local(turbine.base) for turbine in turbines]
    intrinsics = camera.intrinsics
    job = {
        "size": photo.size,
        "intrinsics": [
            intrinsics.fx_px,
            intrinsics.fy_px,
            intrinsics.cx_px,
            intrinsics.cy_px,
        ],
        "camera_axes": [
            camera.to_camera(axis) for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))
        ],
        "lighting": lighting,
        "pixel_limit": _RENDER_PIXEL_LIMIT,
        "turbines": [
            {
                "base": base,
                "hub_m": turbine.geometry.hub_height_meters,
                "radius_m": turbine.geometry.rotor_radius_meters,
            }
            for base, turbine in zip(bases, turbines, strict=True)
        ],
    }
    results: dict[int, TurbineRenderResult] = {}
    draw_order = sorted(
        range(len(turbines)), key=lambda index: math.hypot(*bases[index]), reverse=True
    )
    with (
        TemporaryDirectory(prefix="windblick-blender-") as temporary,
        photo.convert("RGBA") as composite,
    ):
        composite.info.clear()
        session = Path(temporary)
        start = perf_counter()
        layers = _render_layers(session, job)
        render_ms = round(1000 * (perf_counter() - start))
        if len(layers) != len(turbines):
            raise BlenderRenderError("unavailable")
        for index in draw_order:
            turbine, base, layer = turbines[index], bases[index], layers[index]
            if not isinstance(layer, dict):
                raise BlenderRenderError("unavailable")
            outcome = layer.get("outcome")
            hub = camera.project(
                (base[0], base[1], base[2] + turbine.geometry.hub_height_meters)
            )
            if outcome in ("outside_frame", "behind_camera"):
                results[index] = TurbineRenderResult(outcome, hub)
                continue
            if outcome != "drawn":
                raise BlenderRenderError("unavailable")
            hidden, skipped = foreground_for_turbine(turbine, base, camera, occlusion)
            fraction = _composite_layer(
                composite, session, index, layer.get("bounds"), hidden
            )
            if fraction is None:
                results[index] = TurbineRenderResult("outside_frame", hub)
                continue
            results[index] = TurbineRenderResult(
                "occluded" if fraction == 1 else "drawn",
                hub,
                fraction if occlusion is not None and skipped is None else None,
                skipped,
            )
        rendered = (
            composite.copy()
            if photo.has_transparency_data
            else composite.convert("RGB")
        )
    return OverlayResult(
        rendered, tuple(results[index] for index in range(len(turbines)))
    ), render_ms
