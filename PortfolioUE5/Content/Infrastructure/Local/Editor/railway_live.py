"""Rebuild the RailwayGlade ballast and exclusion corridors in the editor."""

import builtins
import json
import math
import random
import time
from pathlib import Path

import unreal


DATA_DIR = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir())) / "Infrastructure" / "Local" / "Editor"
MAPS = {
    "/Game/Infrastructure/Local/RailwayGlade.RailwayGlade": "foliage_source_local.json",
    "/Game/Infrastructure/RailwayGlade.RailwayGlade": "foliage_source_public.json",
}
GROUPS = ("Birch woodland", "Shrubs and woodland edge", "Meadow and verge grass",
          "Meadow flowers", "Mossy and lichen rocks")
RAILWAY_CLASSES = ("BP_RailwayTrack_C", "BP_RailwayTrackWithBallast_C")
GLADE_BALLAST_MATERIAL = "/Game/Infrastructure/RailwayGladeAssets/M_TrackBallast"
actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
editor = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
baseline = None
active_map = None
ballast_material = None
last_seen = None
last_built = None
changed_at = 0.0
poll_at = 0.0


def vegetation_components(actor):
    return actor.get_components_by_class(unreal.HierarchicalInstancedStaticMeshComponent)


def record(t):
    return [[t.translation.x, t.translation.y, t.translation.z],
            [t.rotation.x, t.rotation.y, t.rotation.z, t.rotation.w],
            [t.scale3d.x, t.scale3d.y, t.scale3d.z]]


def unpack(data):
    p, q, s = data
    result = unreal.Transform()
    result.translation = unreal.Vector(*p)
    result.rotation = unreal.Quat(*q)
    result.scale3d = unreal.Vector(*s)
    return result


def source_data(scene, world_path):
    source = DATA_DIR / MAPS[world_path]
    if source.exists():
        return json.loads(source.read_text(encoding="utf-8"))
    data = {}
    for label in GROUPS:
        data[label] = {}
        for component in vegetation_components(scene[label]):
            data[label][component.get_name()] = [
                record(component.get_instance_transform(i, True))
                for i in range(component.get_instance_count())
            ]

    # Recover the 32 birches previously removed from the original seeded layout.
    original = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "BuildRailwayGlade.py"
    if original.is_file():
        definitions = original.read_text(encoding="utf-8").split("\nif not assets.does_asset_exist(MAP):")[0]
        environment = {}
        exec(compile(definitions, str(original), "exec"), environment)

        def capture(_label, meshes, layers, _distance, _shadows):
            components = vegetation_components(scene["Birch woodland"])
            for mesh, layer in zip(meshes, layers):
                component = next(c for c in components if c.get_editor_property("static_mesh") == mesh)
                items = data["Birch woodland"][component.get_name()]
                known = {tuple(round(v, 1) for v in item[0]) for item in items}
                items.extend(record(t) for t in layer
                             if tuple(round(v, 1) for v in record(t)[0]) not in known)

        environment["foliage_group"] = capture
        environment["birches"]()
    source.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    return data


def route(actor):
    return actor.get_component_by_class(unreal.SplineComponent)


def fingerprint(spline):
    local = unreal.SplineCoordinateSpace.WORLD
    segments = max(1, spline.get_number_of_spline_points() - (not spline.is_closed_loop()))
    length = spline.get_spline_length()
    points = []
    for i in range(segments * 3 + 1):
        p = spline.get_location_at_distance_along_spline(length * i / (segments * 3), local)
        r = spline.get_right_vector_at_distance_along_spline(length * i / (segments * 3), local)
        points.extend(round(v, 3) for v in (p.x, p.y, p.z, r.x, r.y, r.z))
    return tuple(points)


def sample(spline, step):
    length = spline.get_spline_length()
    count = max(1, math.ceil(length / step))
    for i in range(count + 1):
        distance = length * i / count
        yield distance, spline.get_location_at_distance_along_spline(
            distance, unreal.SplineCoordinateSpace.WORLD)


def ballast_stations(spline):
    length = spline.get_spline_length()
    if length <= 1.0:
        return
    space = unreal.SplineCoordinateSpace.WORLD
    taper_length, taper_rows = 210.0, 7

    def taper(distance, sign, rows):
        end = spline.get_location_at_distance_along_spline(distance, space)
        direction = spline.get_direction_at_distance_along_spline(distance, space)
        side = spline.get_right_vector_at_distance_along_spline(distance, space)
        for i in rows:
            t = i / taper_rows
            extension = sign * t * taper_length
            weight = 1.0 - t * t * (3.0 - 2.0 * t)
            yield distance + extension, end + direction * extension, side, weight

    closed = spline.is_closed_loop()
    if not closed:
        yield from taper(0.0, -1.0, range(taper_rows, 0, -1))
    for distance, center in sample(spline, 65.0):
        side = spline.get_right_vector_at_distance_along_spline(distance, space)
        yield distance, center, side, 1.0
    if not closed:
        yield from taper(length, 1.0, range(1, taper_rows + 1))


def corridor(spline, padding=1000.0):
    grid = {}
    points = [p for _, p in sample(spline, 190.0)]
    for a, b in zip(points, points[1:]):
        dx, dy = b.x - a.x, b.y - a.y
        segment = (a.x, a.y, dx, dy, 1 / max(1e-8, dx * dx + dy * dy))
        for x in range(math.floor((min(a.x, b.x) - padding) / 800),
                       math.floor((max(a.x, b.x) + padding) / 800) + 1):
            for y in range(math.floor((min(a.y, b.y) - padding) / 800),
                           math.floor((max(a.y, b.y) + padding) / 800) + 1):
                grid.setdefault((x, y), []).append(segment)
    return grid


def inside(x, y, width, grid):
    squared = width * width
    for ax, ay, dx, dy, inverse in grid.get((math.floor(x / 800), math.floor(y / 800)), ()):
        px, py = x - ax, y - ay
        f = max(0.0, min(1.0, (px * dx + py * dy) * inverse))
        if (px - f * dx) ** 2 + (py - f * dy) ** 2 < squared:
            return True
    return False


def terrain_contact(world, point, terrain, ignored):
    hit = unreal.SystemLibrary.line_trace_single(
        world, point + unreal.Vector(0, 0, 5000), point - unreal.Vector(0, 0, 5000),
        unreal.TraceTypeQuery.ECC_VISIBILITY, True, ignored, unreal.DrawDebugTrace.NONE, True,
    )
    if hit:
        contact = hit.to_dict()
        if contact["hit_actor"] == terrain:
            return contact["impact_point"]
    return None


def pole_shrubs(world, poles, track_cells, terrain, ignored, components):
    rng = random.Random(247)
    buckets = {component.get_name(): [] for component in components}
    for distance, position in sample(poles, 1180.0):
        right = poles.get_right_vector_at_distance_along_spline(distance, unreal.SplineCoordinateSpace.WORLD)
        side = rng.choice((-1, 1))
        for offset in (rng.uniform(95, 155) * side, rng.uniform(165, 260) * -side):
            point = position + right * offset
            component = rng.choice(components)
            mesh = component.get_editor_property("static_mesh")
            bounds = mesh.get_bounding_box()
            scale = rng.uniform(0.55, 0.93)
            footprint = 0.5 * math.hypot(bounds.max.x - bounds.min.x, bounds.max.y - bounds.min.y) * scale
            if inside(point.x, point.y, 275 + footprint, track_cells):
                continue
            ground = terrain_contact(world, point, terrain, ignored)
            if ground is not None:
                buckets[component.get_name()].append(unreal.Transform(
                    location=ground - unreal.Vector(0, 0, 3),
                    rotation=unreal.Rotator(yaw=rng.uniform(0, 360)),
                    scale=unreal.Vector(scale, scale, scale),
                ))
    return buckets


def rebuild_plants(world, scene, tracks, poles, terrain, ignored):
    track_cells = {}
    for track in tracks:
        for cell, segments in corridor(track).items():
            track_cells.setdefault(cell, []).extend(segments)
    pole_cells = {}
    shrubs = vegetation_components(scene["Shrubs and woodland edge"])
    additions = {}
    for line in poles:
        for cell, segments in corridor(line).items():
            pole_cells.setdefault(cell, []).extend(segments)
        if shrubs:
            for name, transforms in pole_shrubs(world, line, track_cells, terrain, ignored, shrubs).items():
                additions.setdefault(name, []).extend(transforms)
    restored = {}
    for label in GROUPS:
        for comp in vegetation_components(scene[label]):
            box = comp.get_editor_property("static_mesh").get_bounding_box()
            radius = math.hypot(box.max.x - box.min.x, box.max.y - box.min.y) * 0.5
            active = []
            for item in baseline[label][comp.get_name()]:
                (x, y, _), _rotation, (scale, _, _) = item
                width = min(780.0, radius * scale)
                if inside(x, y, 275 + width, track_cells):
                    continue
                if label == "Birch woodland" and inside(x, y, 155 + width, pole_cells):
                    continue
                active.append(unpack(item))
            if label == "Shrubs and woodland edge":
                active.extend(additions.get(comp.get_name(), ()))
            comp.modify()
            comp.clear_instances()
            if active:
                comp.add_instances(active, False, True, False)
            restored[label] = restored.get(label, 0) + len(active)
    restored["pole_shrubs"] = sum(len(items) for items in additions.values())
    return restored


def rebuild_ballast(world, actor, track, terrain, ignored, material):
    component = actor.get_component_by_class(unreal.DynamicMeshComponent)
    mesh = component.get_dynamic_mesh()
    actor_transform = actor.get_actor_transform()
    shoulders = ((-264, 0), (-228, 0.27), (-148, 1), (0, 1), (148, 1), (228, 0.27), (264, 0))
    vertices, uv, colors, triangles = [], [], [], []
    for row, (distance, center, side, taper) in enumerate(ballast_stations(track)):
        for i, (offset, elevation) in enumerate(shoulders):
            elevation *= taper
            p = center + side * (offset * (0.72 + 0.28 * taper))
            floor = p.z - 43
            if elevation < 1:
                ground = terrain_contact(world, p, terrain, ignored)
                if ground is not None:
                    floor = ground.z
            p.z = (p.z + 4.8) * elevation + (floor - 11.0) * (1 - elevation)
            vertices.append(unreal.MathLibrary.inverse_transform_location(actor_transform, p))
            uv.append(unreal.Vector2D(distance / 140, offset / 140))
            colors.append(unreal.LinearColor(min(1.0, elevation * 1.65), 0, 0, 1))
            if row and i:
                d = len(vertices) - 1
                a = d - len(shoulders) - 1
                triangles.extend((unreal.IntVector(a, a + 1, d), unreal.IntVector(a, d, d - 1)))
    buffers = unreal.GeometryScriptSimpleMeshBuffers()
    for name, value in (("vertices", vertices), ("normals", [unreal.Vector(0, 0, 1)] * len(vertices)),
                        ("uv0", uv), ("vertex_colors", colors), ("triangles", triangles)):
        buffers.set_editor_property(name, value)
    component.modify()
    mesh.reset()
    if triangles:
        unreal.GeometryScript_MeshEdits.append_buffers_to_mesh(mesh, buffers)
    if material:
        component.set_material(0, material)


def tick(_delta):
    global baseline, active_map, ballast_material, last_seen, last_built, changed_at, poll_at
    now = time.monotonic()
    if now < poll_at:
        return
    poll_at = now + 0.22
    world = editor.get_editor_world()
    if levels.is_in_play_in_editor() or not world or world.get_path_name() not in MAPS:
        last_seen = last_built = None
        return
    world_path = world.get_path_name()
    if world_path != active_map:
        active_map = world_path
        baseline = last_seen = last_built = None
        ballast_material = unreal.load_asset(GLADE_BALLAST_MATERIAL)
    level_actors = actors.get_all_level_actors()
    scene = {actor.get_actor_label(): actor for actor in level_actors}
    if "Shaped woodland terrain" not in scene:
        return
    terrain = scene["Shaped woodland terrain"]
    ignored = [actor for actor in level_actors if actor != terrain]
    track_actors = sorted((actor for actor in level_actors if actor.get_class().get_name() in RAILWAY_CLASSES),
                          key=lambda actor: actor.get_path_name())
    tracks = [route(actor) for actor in track_actors]
    line_actors = sorted((actor for actor in level_actors if actor.get_class().get_name() == "BP_UtilityLine_C"),
                         key=lambda actor: actor.get_path_name())
    lines = [route(actor) for actor in line_actors]
    track_states = {
        actor.get_path_name(): (bool(actor.get_editor_property("GenerateBallast")), fingerprint(track))
        for actor, track in zip(track_actors, tracks)
    }
    plants_ready = all(
        label in scene and all(component.get_editor_property("static_mesh")
                               for component in vegetation_components(scene[label]))
        for label in GROUPS
    )
    current = (track_states, tuple(fingerprint(line) for line in lines), plants_ready)
    if current != last_seen:
        last_seen, changed_at = current, now
        return
    if now - changed_at < 0.28:
        return
    try:
        previous_states = last_built[0] if last_built else {}
        for actor, track in zip(track_actors, tracks):
            path = actor.get_path_name()
            enabled, _ = track_states[path]
            component = actor.get_component_by_class(unreal.DynamicMeshComponent)
            if enabled and (track_states[path] != previous_states.get(path) or
                            (ballast_material and component.get_material(0) != ballast_material)):
                rebuild_ballast(world, actor, track, terrain, ignored, ballast_material)
        if plants_ready and current != last_built:
            if baseline is None:
                baseline = source_data(scene, world_path)
            counts = rebuild_plants(world, scene, tracks, lines, terrain, ignored)
            print(f"RAILWAY_LIVE_REBUILT {counts}")
    except Exception as error:
        unreal.log_error(f"RAILWAY_LIVE_ERROR {error}")
    last_built = current


previous = getattr(builtins, "_railway_live_tick", None)
if previous is not None:
    unreal.unregister_slate_post_tick_callback(previous)
builtins._railway_live_tick = unreal.register_slate_post_tick_callback(tick)
