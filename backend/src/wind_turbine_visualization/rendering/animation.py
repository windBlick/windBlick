"""Encode a repeating, observer-facing schematic rotor animation."""

from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from itertools import pairwise
from typing import BinaryIO

from PIL import Image, ImageColor

from wind_turbine_visualization.camera.projection import CameraProjection
from wind_turbine_visualization.geo.coordinates import LocalFrame
from wind_turbine_visualization.rendering.occlusion import SurfaceOcclusion
from wind_turbine_visualization.rendering.overlay import (
    OVERLAY_COLOR_HEX,
    SchematicScene,
    TurbinePlacement,
    TurbineRenderResult,
)
from wind_turbine_visualization.rendering.turbine_geometry import BLADE_SPACING_DEGREES

FRAMES_PER_SECOND = 24
ROTOR_RPM = 12
MAX_ANIMATION_EDGE_PX = 1280
_PALETTE_TURBINE_INDEX = 255
_LOOP_SECONDS = (60 / ROTOR_RPM) * BLADE_SPACING_DEGREES / 360
_FRAME_COUNT = round(_LOOP_SECONDS * FRAMES_PER_SECOND)
# GIF stores centiseconds. Round timestamps first to bound cumulative drift.
_FRAME_TIMESTAMPS_CS = tuple(
    round(100 * _LOOP_SECONDS * frame / _FRAME_COUNT)
    for frame in range(_FRAME_COUNT + 1)
)
_FRAME_DURATIONS_MS = tuple(
    10 * (end - start) for start, end in pairwise(_FRAME_TIMESTAMPS_CS)
)
LOOP_DURATION_MS = sum(_FRAME_DURATIONS_MS)
_OUTCOME_ORDER = {"behind_camera": 0, "outside_frame": 1, "occluded": 2, "drawn": 3}


@dataclass(frozen=True)
class AnimationResult:
    """GIF raster size and per-turbine diagnostics from the best visible frame."""

    size: tuple[int, int]
    turbines: tuple[TurbineRenderResult, ...]
    foreground_elapsed_s: float


def _gif_background(photo: Image.Image) -> Image.Image:
    # Quantize once so stationary pixels use the same colours in every frame.
    with photo.convert("RGBA" if photo.has_transparency_data else "RGB") as source:
        source.thumbnail((MAX_ANIMATION_EDGE_PX, MAX_ANIMATION_EDGE_PX))
        with Image.new("RGB", source.size, "white") as opaque:
            if source.mode == "RGBA":
                with source.getchannel("A") as alpha:
                    opaque.paste(source, mask=alpha)
            else:
                opaque.paste(source)
            indexed = opaque.quantize(colors=_PALETTE_TURBINE_INDEX)
    palette = bytearray(indexed.getpalette() or [])
    palette.extend(bytes(768 - len(palette)))
    palette[-3:] = bytes(ImageColor.getrgb(OVERLAY_COLOR_HEX))
    indexed.putpalette(palette)
    return indexed


def render_turbine_animation(
    photo: Image.Image,
    output: BinaryIO,
    *,
    local_frame: LocalFrame,
    camera: CameraProjection,
    turbines: Sequence[TurbinePlacement],
    occlusion: SurfaceOcclusion | None,
) -> AnimationResult:
    """Write a looped GIF and report visibility across the full rotor cycle.

    The GIF uses an opaque indexed palette with a fixed turbine colour.
    Projection diagnostics remain in normalized photo coordinates.
    """
    if photo.size != camera.image_size:
        raise ValueError("Photo size must match the camera intrinsics")
    with _gif_background(photo) as background:
        scene = SchematicScene(
            local_frame=local_frame,
            camera=camera,
            turbines=turbines,
            occlusion=occlusion,
            raster_size=background.size,
        )
        best_results: dict[int, TurbineRenderResult] = {}

        def frames() -> Iterator[Image.Image]:
            for frame in range(_FRAME_COUNT):
                with background.copy() as raster:
                    results = scene.draw_frame(
                        raster,
                        rotor_phase_deg=frame * BLADE_SPACING_DEGREES / _FRAME_COUNT,
                        color=_PALETTE_TURBINE_INDEX,
                    )
                    for index, result in enumerate(results):
                        best = best_results.get(index)
                        if best is None or (
                            _OUTCOME_ORDER[result.outcome]
                            > _OUTCOME_ORDER[best.outcome]
                        ):
                            best_results[index] = result
                    yield raster

        with closing(frames()) as sequence:
            first = next(sequence)
            first.save(
                output,
                format="GIF",
                save_all=True,
                append_images=sequence,
                duration=_FRAME_DURATIONS_MS,
                disposal=1,
                loop=0,
                optimize=False,
            )
        return AnimationResult(
            background.size,
            tuple(best_results[index] for index in range(len(turbines))),
            scene.foreground_elapsed_s,
        )
