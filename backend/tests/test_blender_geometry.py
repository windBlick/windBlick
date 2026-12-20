"""Verify the fitted tower and rotor against the pinned GLB in Blender."""

import math
import os
import shutil
import subprocess
import sys
from pathlib import Path


def test_blender_scales_tower_and_rotor_independently(tmp_path: Path) -> None:
    import pytest

    blender = shutil.which(os.environ.get("WINDBLICK_BLENDER", "blender"))
    asset = os.environ.get("WINDBLICK_TURBINE_MODEL")
    if blender is None or asset is None or not Path(asset).is_file():
        pytest.skip("Set WINDBLICK_BLENDER and WINDBLICK_TURBINE_MODEL for mesh checks")
    scene = (
        Path(__file__).resolve().parents[1]
        / "src/wind_turbine_visualization/rendering/blender_scene.py"
    )
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--disable-autoexec",
            "--threads",
            "2",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            str(scene),
            str(Path(asset).resolve()),
        ],
        env={**os.environ, "BLENDER_USER_RESOURCES": str(tmp_path)},
        check=True,
        timeout=30,
    )


def _check_mesh(scene: str, asset: str) -> None:
    import bpy

    sys.path.insert(0, str(Path(scene).parent))
    from blender_scene import _blade_material, _place_turbine

    bpy.ops.wm.read_factory_settings(use_empty=True)
    paint = _blade_material()
    base = [0.0, 100.0, 15.0]
    widths = {}
    for height, radius in ((40.0, 10.5), (80.0, 10.5), (91.0, 58.5), (165.0, 71.0)):
        parts = _place_turbine(asset, base, height, radius, paint)
        hub = parts["rotor"].matrix_world.translation
        assert math.isclose(hub.z - base[2], height, abs_tol=0.001)
        tower = parts["body_paint"]
        tower_vertices = [
            tower.matrix_world @ vertex.co for vertex in tower.data.vertices
        ]
        assert math.isclose(
            min(point.z for point in tower_vertices), base[2], abs_tol=0.001
        )
        nacelle = parts["nacelle_grey"]
        nacelle_vertices = [
            nacelle.matrix_world @ vertex.co for vertex in nacelle.data.vertices
        ]
        assert max(point.z for point in tower_vertices) >= min(
            point.z for point in nacelle_vertices
        )
        widths[height] = (
            max(point.x for point in tower_vertices)
            - min(point.x for point in tower_vertices),
            max(point.x for point in nacelle_vertices)
            - min(point.x for point in nacelle_vertices),
        )
        for number in range(1, 4):
            blade = parts[f"blade_{number}_paint"]
            points = [
                blade.matrix_world @ vertex.co - hub for vertex in blade.data.vertices
            ]
            assert math.isclose(
                max(math.hypot(point.x, point.z) for point in points),
                radius,
                abs_tol=0.005,
            )
        for item in parts.values():
            bpy.data.objects.remove(item, do_unlink=True)

    # Doubling the hub height with the same rotor leaves the nacelle width
    # intact and increases the tower diameter by sqrt(2), rather than 2.
    assert math.isclose(widths[80.0][1], widths[40.0][1], abs_tol=0.001)
    assert math.isclose(widths[80.0][0], math.sqrt(2) * widths[40.0][0], abs_tol=0.001)
    print("Verified three rotor tips, shaft base and nacelle joint for four size pairs")


if __name__ == "__main__":
    _check_mesh(*sys.argv[sys.argv.index("--") + 1 :])
