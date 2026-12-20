"""Render the pinned wind turbine asset in Blender's bundled Python."""

import json
import math
import sys
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

_NEAR_M = 0.01
_CROP_MARGIN_PX = 12
_MAX_TIP_BAND_LENGTH_M = 6.0
_TIP_ATTRIBUTE = "tip_band_fraction"


def _blade_material() -> bpy.types.Material:
    material = bpy.data.materials.new("Red-white-red blade tips")
    material.use_nodes = True
    tree = material.node_tree
    distance = tree.nodes.new("ShaderNodeAttribute")
    distance.attribute_name = _TIP_ATTRIBUTE
    ramp = tree.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements.new(1 / 3)
    ramp.color_ramp.elements.new(2 / 3)
    red, white = (0.53, 0.012, 0.016, 1), (0.72, 0.74, 0.75, 1)
    for stop, color in zip(
        ramp.color_ramp.elements, (red, white, red, white), strict=True
    ):
        stop.color = color
    tree.links.new(distance.outputs["Fac"], ramp.inputs["Fac"])
    shader = tree.nodes.get("Principled BSDF")
    tree.links.new(ramp.outputs["Color"], shader.inputs["Base Color"])
    shader.inputs["Roughness"].default_value = 0.65
    return material


def _replace_textures(objects: dict[str, bpy.types.Object]) -> None:
    colors = {
        "concrete_l2": (0.23, 0.23, 0.23, 1),
        "grey_l2": (0.34, 0.36, 0.37, 1),
        "paint_l2": (0.70, 0.72, 0.73, 1),
        "steel_l2": (0.31, 0.34, 0.35, 1),
    }
    materials = {
        mat
        for obj in objects.values()
        if obj.type == "MESH"
        for mat in obj.data.materials
    }
    for material in materials:
        color = colors.get(material.name.partition(".")[0])
        if color is None:
            continue
        tree = material.node_tree
        for node in list(tree.nodes):
            if node.type == "TEX_IMAGE":
                tree.nodes.remove(node)
        shader = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")
        shader.inputs["Base Color"].default_value = color
        shader.inputs["Roughness"].default_value = 0.65


def _place_turbine(
    asset: str,
    position: list[float],
    hub_m: float,
    radius_m: float,
    blade_material: bpy.types.Material,
) -> dict[str, bpy.types.Object]:
    existing = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=asset)
    bpy.context.view_layer.update()
    parts = {
        obj.name.partition(".")[0]: obj for obj in set(bpy.data.objects) - existing
    }
    _replace_textures(parts)
    root, tower, nacelle, rotor = (
        parts[name] for name in ("wind-turbine", "body_paint", "nacelle", "rotor")
    )
    hub = rotor.matrix_world.translation.copy()
    tower_heights = [
        (tower.matrix_world @ vertex.co).z for vertex in tower.data.vertices
    ]
    bottom_z, top_z = min(tower_heights), max(tower_heights)
    blades = [parts[f"blade_{number}_paint"] for number in range(1, 4)]
    blade_offsets = [
        [blade.matrix_world @ vertex.co - hub for vertex in blade.data.vertices]
        for blade in blades
    ]
    asset_radius_m = max(
        math.hypot(vertex.x, vertex.z)
        for offsets in blade_offsets
        for vertex in offsets
    )
    rotor_scale = radius_m / asset_radius_m
    # A generic tapered tower has no surveyed diameter. Blend the two available
    # size scales so tower width is less sensitive to tall or compact towers.
    width_scale = math.sqrt(hub_m / (hub.z - bottom_z) * rotor_scale)
    # Fit the shaft to the rescaled nacelle joint and keep its height positive
    # even for input dimensions with unusually low blade-tip clearance.
    shaft_top_m = max(hub_m - (hub.z - top_z) * rotor_scale, hub_m / 2)
    height_scale = shaft_top_m / (top_z - bottom_z)

    marking_length_m = min(3 * _MAX_TIP_BAND_LENGTH_M, radius_m / 2)
    for blade, offsets in zip(blades, blade_offsets, strict=True):
        tip = max(offsets, key=lambda offset: math.hypot(offset.x, offset.z))
        direction = Vector((tip.x, 0, tip.z)).normalized()
        band = blade.data.attributes.new(_TIP_ATTRIBUTE, "FLOAT", "POINT")
        for offset, attribute in zip(offsets, band.data, strict=True):
            tip_distance_m = max(0, radius_m - offset.dot(direction) * rotor_scale)
            attribute.value = tip_distance_m / marking_length_m
        blade.data.materials.clear()
        blade.data.materials.append(blade_material)
        for face in blade.data.polygons:
            face.material_index = 0
    east, north, up = position
    # The asset's rotor faces south. Apply the yaw to its world matrix because
    # glTF imports can use quaternion rotation.
    yaw = math.atan2(-east, north)
    placement = Matrix.Translation(Vector(position)) @ Matrix.Rotation(yaw, 4, "Z")
    nacelle_world = nacelle.matrix_world.copy()
    # Keep the rotor assembly's uniform scaling separate from the tower so
    # the nacelle, spinner and blades retain their relative proportions.
    nacelle.parent = None
    root.matrix_world = (
        placement
        @ Matrix.Diagonal((width_scale, width_scale, height_scale, 1))
        @ Matrix.Translation(Vector((0, 0, -bottom_z)))
        @ root.matrix_world
    )
    nacelle.matrix_world = (
        placement
        @ Matrix.Translation(Vector((0, 0, hub_m)))
        @ Matrix.Scale(rotor_scale, 4)
        @ Matrix.Translation(Vector((0, 0, -hub.z)))
        @ nacelle_world
    )
    bpy.context.view_layer.update()
    assert math.isclose(rotor.matrix_world.translation.z - up, hub_m, abs_tol=0.001)
    return parts


def _lighting(scene: bpy.types.Scene, lighting: dict) -> None:
    world = bpy.data.worlds.new("Diffuse sky")
    scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.8, 0.86, 1, 1)
    background.inputs["Strength"].default_value = 0.6
    if lighting["mode"] == "sun_and_sky":
        background.inputs["Strength"].default_value = 0.32
        azimuth = math.radians(lighting["sun_azimuth_deg"])
        elevation = math.radians(lighting["sun_elevation_deg"])
        to_sun = Vector(
            (
                math.sin(azimuth) * math.cos(elevation),
                math.cos(azimuth) * math.cos(elevation),
                math.sin(elevation),
            )
        )
        sun_data = bpy.data.lights.new("Estimated sun", "SUN")
        sun_data.energy = 1.8
        sun = bpy.data.objects.new("Estimated sun", sun_data)
        scene.collection.objects.link(sun)
        sun.rotation_euler = (-to_sun).to_track_quat("-Z", "Y").to_euler()
    elif lighting["sun_elevation_deg"] is not None:
        background.inputs["Strength"].default_value = 0.14


def _set_crop(
    scene: bpy.types.Scene, intrinsics: list[float], bounds: tuple[int, int, int, int]
) -> None:
    fx, fy, cx, cy = intrinsics
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    pixel_aspect = fx / fy
    render = scene.render
    render.resolution_x = width
    render.resolution_y = height
    render.pixel_aspect_x = max(1.0, 1 / pixel_aspect)
    render.pixel_aspect_y = max(1.0, pixel_aspect)
    data = scene.camera.data
    data.lens = fx * data.sensor_width / width
    data.shift_x = ((width - 1) / 2 - (cx - left)) / width
    data.shift_y = ((cy - top) - (height - 1) / 2) * pixel_aspect / width


def _mesh_window(
    scene: bpy.types.Scene, objects: dict[str, bpy.types.Object], size: list[int]
) -> dict:
    width, height = size
    camera = scene.camera
    projected = [
        world_to_camera_view(scene, camera, obj.matrix_world @ vertex.co)
        for obj in objects.values()
        if obj.type == "MESH"
        for vertex in obj.data.vertices
    ]
    front = [point for point in projected if point.z > _NEAR_M]
    if not front:
        return {"outcome": "behind_camera"}
    if len(front) != len(projected):
        # A polygon can cross the near plane, so its surviving vertices cannot
        # bound the image. Let Blender clip this case against the full frame.
        return {"outcome": "drawn", "bounds": (0, 0, width, height)}
    xs = [point.x * width - 0.5 for point in front]
    ys = [(1 - point.y) * height - 0.5 for point in front]
    if max(xs) < 0 or min(xs) >= width or max(ys) < 0 or min(ys) >= height:
        return {"outcome": "outside_frame"}
    return {
        "outcome": "drawn",
        "bounds": (
            max(0, math.floor(min(xs)) - _CROP_MARGIN_PX),
            max(0, math.floor(min(ys)) - _CROP_MARGIN_PX),
            min(width, math.ceil(max(xs)) + _CROP_MARGIN_PX + 1),
            min(height, math.ceil(max(ys)) + _CROP_MARGIN_PX + 1),
        ),
    }


def main() -> None:
    """Render requested turbines into transparent native-resolution crops."""
    asset, work_path = sys.argv[sys.argv.index("--") + 1 :]
    work = Path(work_path)
    spec = json.loads((work / "job.json").read_bytes())
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    data = bpy.data.cameras.new("Photo camera")
    camera = bpy.data.objects.new("Photo camera", data)
    scene.collection.objects.link(camera)
    # Backend axes are right, down and forward. Blender uses right, up and back.
    camera.matrix_world = Matrix(
        [(x, -y, -z) for x, y, z in spec["camera_axes"]]
    ).to_4x4()
    scene.camera = camera
    data.sensor_fit = "HORIZONTAL"
    data.clip_start = _NEAR_M
    data.clip_end = 500_000
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 8
    scene.cycles.use_denoising = True
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.05
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    _lighting(scene, spec["lighting"])
    paint = _blade_material()

    layers = []
    used_pixels = 0
    for index, turbine in enumerate(spec["turbines"]):
        parts = _place_turbine(
            asset, turbine["base"], turbine["hub_m"], turbine["radius_m"], paint
        )
        _set_crop(scene, spec["intrinsics"], (0, 0, *spec["size"]))
        bpy.context.view_layer.update()
        layer = _mesh_window(scene, parts, spec["size"])
        if layer["outcome"] == "drawn":
            left, top, right, bottom = layer["bounds"]
            used_pixels += (right - left) * (bottom - top)
            if used_pixels > spec["pixel_limit"]:
                (work / "layers.json").write_text(
                    '{"work_limit": true}', encoding="utf-8"
                )
                return
            _set_crop(scene, spec["intrinsics"], layer["bounds"])
            scene.render.filepath = str(work / f"{index}.png")
            bpy.ops.render.render(write_still=True)
        for obj in parts.values():
            bpy.data.objects.remove(obj, do_unlink=True)
        layers.append(layer)
    (work / "layers.json").write_text(json.dumps(layers), encoding="utf-8")


if __name__ == "__main__":
    main()
