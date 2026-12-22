"""Read-only Skin overlay. Cache geometry separately from slider-dependent colors."""

import bpy
import numpy as np
from bpy.app.handlers import persistent
from . import core, reserve, weights

_handle = None
_key = None
_data = []
_batches = []
_widths = None
_message = ''
_tracked = set()
_revision = 0


def _sample(rig, ob, settings, owner, boxes):
    from . import skin
    bones, protected = skin._writable(rig, ob, settings)
    writable = {b.name for b in bones}
    if owner not in writable:
        return None
    ids = np.arange(len(ob.data.vertices))
    if settings.selected_verts:
        selected = np.empty(len(ids), bool)
        ob.data.vertices.foreach_get("select", selected)
        ids = ids[selected]
    rows, depth = reserve._volume(boxes[owner])(ob, ids)
    ids = ids[rows]
    if not len(ids):
        return None
    # Only inspect competing masks and vertex groups where the active box hits.
    masks = [(owner, np.arange(len(ids)), depth)]
    for name, cage in boxes.items():
        if name != owner and name in writable:
            rows, depth = reserve._volume(cage)(ob, ids)
            if len(rows):
                masks.append((name, rows, depth))
    budget = np.ones(len(ids), dtype=np.float32)
    if protected or settings.fingers_only or settings.method == 'REFINE':
        allowed = {g.index for g in ob.vertex_groups if g.name in writable}
        held = {g.index for g in ob.vertex_groups if g.name in protected}
        for i, index in enumerate(ids):
            groups = ob.data.vertices[int(index)].groups
            available = sum(g.weight for g in groups if g.group in allowed)
            if settings.fingers_only:
                budget[i] = available
            elif settings.method == 'REFINE' and not available:
                budget[i] = 0
            else:
                budget[i] = max(0, 1-sum(g.weight for g in groups if g.group in held))
    mesh = ob.data
    mesh.calc_loop_triangles()
    triangles = weights._read(mesh.loop_triangles, 'vertices', 3, np.int32)
    lookup = np.full(len(mesh.vertices), -1, np.int32)
    lookup[ids] = np.arange(len(ids))
    triangles = triangles[(lookup[triangles] >= 0).any(axis=1)]
    if not len(triangles):
        return None
    verts, indices = np.unique(triangles.ravel(), return_inverse=True)
    pos = weights._read(mesh.vertices, 'co', 3, np.float32)[verts]
    return ob, pos, indices.reshape(-1, 3).astype(np.int32), lookup[verts], budget, masks


def _claim(budget, masks, widths):
    samples = [(name, rows, depth, widths[name]) for name, rows, depth in masks]
    _, hits = reserve.contributions(samples, budget)
    return hits[0][2]


def _colors(values):
    ramp = ((.02,.08,1), (0,.85,1), (.05,1,.08), (1,.85,0), (1,.025,.01))
    t = np.clip(values, 0, 1)
    colors = np.empty((len(t), 4), np.float32)
    for i, channel in enumerate(zip(*ramp)):
        colors[:, i] = np.interp(t, (0,.25,.5,.75,1), channel)
    colors[:, 3] = np.minimum(.88, t*24)
    return colors


def _active(context):
    rig = core.rig_of(context)
    if rig:
        a = rig.aranrig
        if a.stage == 'SKIN' and a.preview_claim and a.reserve_bone and context.mode in {'OBJECT', 'POSE'}:
            return rig
    return None


def status(rig, cage):
    if not cage.aranrig_region_enabled:
        return "Region disabled"
    if _key and _key[:2] == (rig.session_uid, rig.aranrig.reserve_bone):
        return _message or "Blue = low   ·   Red = full weight"
    return "Preparing preview…"


@persistent
def _dirty(scene, depsgraph):
    global _revision
    if _tracked and any(u.id.original.session_uid in _tracked and u.is_updated_geometry
                        for u in depsgraph.updates):
        _revision += 1


@persistent
def _clear(_unused=None):
    global _key, _widths, _message
    _key = _widths = None
    _message = ''
    _data.clear()
    _batches.clear()
    _tracked.clear()


def _redraw(context):
    if context.screen:
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def feather_changed(cage, context):
    if _data and context:
        _redraw(context)


def _tick():
    from . import skin
    global _key, _message, _widths
    ctx = bpy.context
    try:
        rig = _active(ctx)
        boxes = {n: c for n, c in reserve.regions(rig).items()
                 if c.aranrig_region_enabled} if rig else {}
        if not rig or rig.aranrig.reserve_bone not in boxes:
            if _key:
                _clear()
                _redraw(ctx)
            return .2
        owner = rig.aranrig.reserve_bone
        s = ctx.scene.aranrig_skin
        meshes = skin._meshes(ctx)
        selected = tuple(b.name for b in rig.pose.bones if b.select) if s.selected_bones else ()
        def transform(ob):
            return ob.session_uid, ob.data.session_uid, tuple(map(tuple, ob.matrix_world))
        key = (rig.session_uid, owner, _revision, s.method, s.selected_verts, s.selected_bones,
               selected, s.fingers_only, s.locks,
               tuple((n, transform(c)) for n, c in boxes.items()),
               tuple((transform(o), tuple(g.index for g in o.vertex_groups if g.lock_weight))
                     for o in meshes))
        if key != _key:
            _clear()
            _key = key
            _tracked.update(x.session_uid for o in meshes for x in (o, o.data))
            _tracked.update(c.data.session_uid for c in boxes.values())
            for ob in meshes:
                result = _sample(rig, ob, s, owner, boxes)
                if result:
                    _data.append(result)
            if not _data:
                _message = "No eligible vertices inside this region"
            _redraw(ctx)
        if _data and _widths != tuple(c.aranrig_feather for c in boxes.values()):
            _redraw(ctx)
    except (RuntimeError, ValueError, ReferenceError, MemoryError, core.RigError) as exc:
        _data.clear()
        _batches.clear()
        _message = str(exc) or "Preview unavailable"
        _redraw(ctx)
    return .15


def _draw():
    import gpu
    from gpu_extras.batch import batch_for_shader
    from mathutils import Matrix
    global _widths
    ctx = bpy.context
    if not _data or not ctx.space_data.overlay.show_overlays:
        return
    rig = _active(ctx)
    if not rig or _key[:2] != (rig.session_uid, rig.aranrig.reserve_bone):
        return
    widths = {n: c.aranrig_feather for n, c in reserve.regions(rig).items()
              if c.aranrig_region_enabled}
    if tuple(widths) != tuple(n for n, _ in _key[-2]):
        return
    shader = gpu.shader.from_builtin('SMOOTH_COLOR')
    if _widths != tuple(widths.values()):
        _batches.clear()
        for ob, pos, faces, lookup, budget, masks in _data:
            values = _claim(budget, masks, widths)
            colors = _colors(np.append(values, 0)[lookup])
            batch = batch_for_shader(shader, 'TRIS', {"pos": pos, "color": colors}, indices=faces)
            _batches.append((ob, batch))
        _widths = tuple(widths.values())
    state = gpu.state
    blend, test, mask = state.blend_get(), state.depth_test_get(), state.depth_mask_get()
    bias = Matrix.Identity(4)
    bias[2][3] = -4e-6
    gpu.matrix.push_projection()
    try:
        gpu.matrix.load_projection_matrix(bias @ gpu.matrix.get_projection_matrix())
        state.blend_set('ALPHA')
        state.depth_mask_set(False)
        state.depth_test_set('LESS_EQUAL')
        for ob, batch in _batches:
            if ob and ob.visible_get(viewport=ctx.space_data):
                with gpu.matrix.push_pop():
                    gpu.matrix.multiply_matrix(ob.matrix_world)
                    shader.bind()
                    batch.draw(shader)
    finally:
        gpu.matrix.pop_projection()
        state.blend_set(blend)
        state.depth_test_set(test)
        state.depth_mask_set(mask)


def start():
    global _handle
    if not bpy.app.background and _handle is None:
        _handle = bpy.types.SpaceView3D.draw_handler_add(_draw, (), 'WINDOW', 'POST_VIEW')
        bpy.app.handlers.depsgraph_update_post.append(_dirty)
        bpy.app.handlers.load_pre.append(_clear)
        bpy.app.handlers.undo_pre.append(_clear)
        bpy.app.handlers.redo_pre.append(_clear)
        bpy.app.timers.register(_tick, first_interval=.2, persistent=True)


def stop():
    global _handle
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
    if _dirty in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_dirty)
    for handlers in (bpy.app.handlers.load_pre, bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre):
        if _clear in handlers:
            handlers.remove(_clear)
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    _clear()
