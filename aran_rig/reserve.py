"""Per-bone rest-space volumes blended into the base skinning solution."""
from heapq import heappop, heappush

import bpy
import bmesh
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from . import core, weights


def regions(rig):
    return {o['ar_reserve_bone']: o for o in rig.children
            if o.type == 'MESH' and o.get('ar_reserve_bone')}


def _find(rig, name):
    return regions(rig).get(name)


def hide_regions(rig):
    for cage in regions(rig).values():
        cage.hide_select = True
        cage.hide_viewport = True


def _display(context, cage):
    cage.hide_viewport = False
    cage.hide_select = False
    cage.display_type = 'WIRE'
    cage.show_in_front = True
    context.view_layer.update()
    if cage.name in context.view_layer.objects:
        cage.hide_set(not cage.get('ar_region_visible', True))


def enter(context, rig):
    a = rig.aranrig
    settings = context.scene.aranrig_skin
    if not settings.method:
        settings.property_unset("method")
    active = rig.data.bones.active
    if active:
        control = rig.pose.bones.get(active.name)
        name = _suggest(rig, control)
        if name:
            a.reserve_bone = name
        if core.role_of(rig, active) == 'CTRL':
            a['_reserve_control'] = active.name
    for cage in regions(rig).values():
        _display(context, cage)


def _suggest(rig, pb):
    if not pb:
        return ''
    bones = core.skin_bones(rig)
    if pb.bone in bones:
        return pb.name
    # Match the generated control to its deform segment, including IK/FK ends.
    base = pb.name.removeprefix('c_')
    names = {base, base.replace('_fk', ''), base.replace('_ik', '')}
    for b in bones:
        if b.name in names or b.name.replace('_stretch', '') in names:
            return b.name
    matches = [b for b in bones if (b.head_local-pb.bone.head_local).length < 1e-5
               and (b.tail_local-pb.bone.tail_local).length < 1e-5]
    return matches[0].name if len(matches) == 1 else ''


def _create(context, rig, bone):
    from . import shapes
    source = rig.pose.bones.get(rig.aranrig.get('_reserve_control', ''))
    transform = bone.matrix_local
    size = Vector((.9, 1.1, .9)) * bone.length
    center = Vector((0, .5 * bone.length, 0))
    corners = None
    # The Regions view selects deform bones directly. Prefer a fitted control
    # on the same segment even if no control was active on entry.
    if not source or _suggest(rig, source) != bone.name:
        source = next((pb for pb in rig.pose.bones
                       if core.role_of(rig, pb.bone) == 'CTRL'
                       and shapes.shape_id_of(pb.custom_shape) in {'cube', 'body_box', 'trapezius'}
                       and (pb.bone.head_local-bone.head_local).length < 1e-5
                       and (pb.bone.tail_local-bone.tail_local).length < 1e-5), None)
    kind = shapes.shape_id_of(source.custom_shape) if source else ''
    if kind == 'trapezius':
        local = rig.matrix_world.inverted_safe() @ shapes.shape_matrix(rig, source, rest=True)
        to_bone = transform.inverted_safe() @ local
        corners = [to_bone @ v.co for v in source.custom_shape.data.vertices]
    elif kind in {'cube', 'body_box'}:
        local = rig.matrix_world.inverted_safe() @ shapes.shape_matrix(rig, source, rest=True)
        loc, rotation, scale = local.decompose()
        transform = rotation.to_matrix().to_4x4()
        transform.translation = loc
        size = Vector(tuple(abs(n) for n in scale))
        center = Vector((0, scale.y/2 if kind == 'cube' else 0, 0))
    mesh = bpy.data.meshes.new("Reserve " + bone.name)
    bm = bmesh.new()
    try:
        bmesh.ops.create_cube(bm, size=1.)
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=15, use_grid_fill=True)
        for v in bm.verts:
            x, y, z = v.co
            if corners:
                # Interpolate between corresponding points on both angled caps.
                a, b, c, d = [corners[i].lerp(corners[i+4], y+.5) for i in range(4)]
                v.co = a.lerp(b, x+.5).lerp(d.lerp(c, x+.5), z+.5)
            else:
                v.co = Vector((size.x*x, size.y*y, size.z*z)) + center
        bm.to_mesh(mesh)
    finally:
        bm.free()
    cage = bpy.data.objects.new(mesh.name, mesh)
    context.scene.collection.objects.link(cage)
    cage.parent = rig
    cage.matrix_basis = transform
    cage.hide_render = True
    cage.show_wire = True
    cage['ar_reserve_bone'] = bone.name
    cage.aranrig_shape_rig = rig
    return cage


def _activate(context, obj):
    if context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for other in context.selected_objects:
        other.select_set(False)
    obj.hide_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def _surface_depth(mesh, xyz, enclosed, tree, width, lo, hi):
    """Start at actual cuts and walk only the exterior mesh, up to maximum feather."""
    depth = np.full(len(xyz), np.inf)
    depth[enclosed] = 0
    edges = weights._read(mesh.edges, 'vertices', 2, np.int32)
    sides = enclosed[edges]
    cuts = edges[sides[:, 0] != sides[:, 1]]
    if not len(cuts):
        return depth
    queue = []
    for a, b in cuts:
        if enclosed[a]:
            a, b = b, a
        start = Vector(xyz[a])
        delta = Vector(xyz[b]) - start
        # First intersection measured from the exterior vertex.
        hit = tree.ray_cast(start, delta.normalized(), delta.length)[3] if delta.length else None
        dist = delta.length if hit is None else hit
        if dist < width and dist < depth[a]:
            depth[a] = dist
            heappush(queue, (dist, int(a)))
    if not queue:
        return depth
    # Limit the graph to vertices near the cage. A path shorter than width
    # cannot leave this expanded bound.
    near = ((xyz >= lo-width) & (xyz <= hi+width)).all(axis=1)
    near[cuts.ravel()] = True
    outer = edges[~sides.any(axis=1) & near[edges].all(axis=1)]
    lengths = np.linalg.norm(xyz[outer[:,0]] - xyz[outer[:,1]], axis=1)
    graph = {}
    for (a,b), length in zip(outer.tolist(), lengths.tolist()):
        graph.setdefault(a, []).append((b, length))
        graph.setdefault(b, []).append((a, length))
    while queue:
        dist, index = heappop(queue)
        if dist > depth[index]:
            continue
        for other, length in graph.get(index, ()):
            candidate = dist + length
            if candidate < width and candidate < depth[other]:
                depth[other] = candidate
                heappush(queue, (candidate, other))
    return depth / width


def _volume(cage):
    if cage.modifiers:
        raise core.RigError("Apply box modifiers before previewing")
    bm = bmesh.new()
    try:
        bm.from_mesh(cage.data)
        if not bm.faces or any(not e.is_manifold for e in bm.edges):
            raise core.RigError("The box must be closed. Repair holes or non-manifold edges")
        bm.normal_update()
        tree = BVHTree.FromBMesh(bm)
        coords = np.array([v.co[:] for v in bm.verts])
    finally:
        bm.free()
    lo, hi = coords.min(0), coords.max(0)
    eps = float(np.linalg.norm(hi-lo)) * 1e-6
    if np.min(hi-lo) <= eps or abs(cage.matrix_world.determinant()) < 1e-15:
        raise core.RigError("The box has no thickness")
    # Count crossings from each point to infinity. Majority vote handles
    # grazing edges and works with concavities and flipped normals.
    rays = [Vector(d).normalized() for d in ((1,.173,.317),(-.273,1,.41),(.31,-.27,1))]

    def inside(point):
        hits = 0
        for direction in rays:
            pos = Vector(point)
            odd = False
            for step in range(256):
                hit, _, _, distance = tree.ray_cast(pos, direction)
                if hit is None:
                    break
                if not step and distance <= eps:
                    return True
                odd = not odd
                pos = hit + direction * eps
            else:
                raise core.RigError("Ambiguous box surface. Check for overlapping faces")
            hits += odd
        return hits >= 2

    half_width = float(np.min(hi-lo)) * .5

    def coverage(ob, ids):
        mat = np.array(cage.matrix_world.inverted() @ ob.matrix_world)
        vertices = weights._read(ob.data.vertices, 'co', 3, np.float32)
        # Always classify the whole mesh. Selection boundaries are not cuts.
        xyz = vertices @ mat[:3, :3].T + mat[:3, 3]
        candidates = np.flatnonzero(((xyz >= lo-eps) & (xyz <= hi+eps)).all(axis=1))
        enclosed = np.zeros(len(xyz), bool)
        for i in candidates:
            enclosed[i] = inside(xyz[i])
        if not enclosed.any():
            return np.empty(0, np.intp), np.empty(0, np.float32)
        depth = _surface_depth(ob.data, xyz, enclosed, tree, half_width, lo, hi)[ids]
        rows = np.flatnonzero(np.isfinite(depth))
        return rows, depth[rows].astype(np.float32)
    return coverage


def feather(depth, width):
    """Full interior with an optional exterior ramp along the surface."""
    if not width:
        return (depth == 0).astype(np.float32)
    t = np.clip(depth / width, 0, 1)
    return 1 - t*t*(3-2*t)


def contributions(masks, budget):
    """Solid interiors take precedence over other boxes' exterior falloff."""
    solid = np.zeros(len(budget), bool)
    for _, rows, depth, _ in masks:
        solid[rows[depth == 0]] = True
    total = np.zeros_like(budget)
    peak = np.zeros_like(budget)
    hits = []
    for key, rows, depth, width in masks:
        alpha = feather(depth, width)
        alpha[solid[rows] & (depth > 0)] = 0
        hits.append((key, rows, alpha))
        total[rows] += alpha
        peak[rows] = np.maximum(peak[rows], alpha)
    shares = np.divide(budget * peak, total, out=np.zeros_like(total), where=total > 0)
    return peak, [(key, rows, shares[rows] * alpha) for key, rows, alpha in hits]


def correct(rig, plans, settings):
    """Combine region masks on the pending solve, before any groups are written."""
    boxes = [(name, cage) for name, cage in sorted(regions(rig).items())
             if cage.aranrig_region_enabled]
    names_used = set().union(*(plan[1] for plan in plans))
    masks = {}
    for name, cage in boxes:
        if name not in names_used:
            continue  # locked, excluded or missing on this rig
        try:
            masks[name] = _volume(cage), cage.aranrig_feather
        except core.RigError as exc:
            raise core.RigError(f"{name}: {exc}") from exc
    changed = 0
    for ob, names, ids, _, w, _ in plans:
        if not masks:
            break
        samples = []
        for j, name in enumerate(names):
            if name in masks:
                coverage, width = masks[name]
                rows, depth = coverage(ob, ids)
                samples.append((j, rows, depth, width))
        peak, hits = contributions(samples, np.ones(len(ids), np.float32))
        active = np.flatnonzero(peak > 0)
        if not len(active):
            continue
        target = ids[active]
        budget = w[target].sum(axis=1)
        w[target] *= 1 - peak[active, None]
        available = np.zeros_like(peak)
        available[active] = budget
        for j, rows, claim in hits:
            w[ids[rows], j] += available[rows] * claim
        # Preserve the selected solver's influence limit and writable budget.
        k = settings.influences
        if k < len(names):
            for start in range(0, len(target), 8192):
                block = slice(start, start+8192)
                chunk = w[target[block]]
                drop = np.argpartition(chunk, -k, axis=1)[:, :-k]
                np.put_along_axis(chunk, drop, 0, axis=1)
                weights._normalize(chunk)
                w[target[block]] = chunk * budget[block, None]
        changed += len(active)
    return changed


class ARANRIG_OT_reserve_box(bpy.types.Operator):
    """Manage a skin correction shape. Run Skin to update weights"""
    bl_idname = "aranrig.reserve_box"
    bl_label = "Reserve Skin Region"
    bl_options = {'UNDO'}
    action: bpy.props.EnumProperty(items=[(k, k.title(), '') for k in
        ('CREATE', 'SHOW', 'PICK', 'REMOVE', 'BONES')])
    bone_name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        return bool(rig and rig.aranrig.stage == 'SKIN' and context.mode in {'OBJECT', 'POSE'})

    def invoke(self, context, event):
        if self.action == 'REMOVE':
            return context.window_manager.invoke_confirm(
                self, event, title="Remove this region?", message="Applied skin weights will stay unchanged.")
        return self.execute(context)

    def execute(self, context):
        rig = core.rig_of(context)
        if not rig:
            return {'CANCELLED'}
        a = rig.aranrig
        try:
            if self.action == 'BONES':
                core.set_mode(rig, 'OBJECT' if rig.mode == 'POSE' else 'POSE')
                return {'FINISHED'}
            name = self.bone_name or a.reserve_bone
            cage = _find(rig, name)
            if self.action in {'REMOVE', 'SHOW'} and cage and cage == context.active_object:
                _activate(context, rig)
            if self.action == 'REMOVE' and cage:
                bpy.data.objects.remove(cage, do_unlink=True)
                return {'FINISHED'}
            if self.action == 'SHOW' and cage:
                cage['ar_region_visible'] = not cage.get('ar_region_visible', True)
                _display(context, cage)
                return {'FINISHED'}
            bone = rig.data.bones.get(name)
            if bone not in core.skin_bones(rig):
                raise core.RigError("Pick a deform bone")
            if self.action == 'PICK':
                a.reserve_bone = name
                rig.data.bones.active = bone
                if cage and cage.get('ar_region_visible', True):
                    _activate(context, cage)
                return {'FINISHED'}
            if self.action == 'CREATE':
                if not cage:
                    cage = _create(context, rig, bone)
                cage['ar_region_visible'] = True
                _display(context, cage)
                _activate(context, cage)
                return {'FINISHED'}
            return {'CANCELLED'}
        except (RuntimeError, core.RigError, ValueError, MemoryError) as err:
            self.report({'ERROR'}, str(err) or "Insufficient memory")
            return {'CANCELLED'}


def draw(layout, rig):
    a = rig.aranrig
    boxes = regions(rig)
    box = layout.box()
    header = box.row(align=True)
    header.label(text="Skin Regions", icon='MESH_CUBE')
    header.operator("aranrig.reserve_box", text="Pick Bones", depress=rig.mode == 'POSE').action = 'BONES'
    deform = rig.data.collections.get(core.DEF_COLL)
    box.prop_search(a, "reserve_bone", deform or rig.data, "bones", text="Bone")
    if boxes:
        for name, cage in sorted(boxes.items()):
            row = box.row(align=True)
            row.prop(cage, "aranrig_region_enabled", text="")
            pick = row.operator("aranrig.reserve_box", text=name, icon='MESH_CUBE',
                                depress=name == a.reserve_bone)
            pick.action, pick.bone_name = 'PICK', name
            eye = 'HIDE_OFF' if cage.get('ar_region_visible', True) else 'HIDE_ON'
            toggle = row.operator("aranrig.reserve_box", text="", icon=eye)
            toggle.action, toggle.bone_name = 'SHOW', name
            remove = row.operator("aranrig.reserve_box", text="", icon='X')
            remove.action, remove.bone_name = 'REMOVE', name
    if rig.data.bones.get(a.reserve_bone) not in core.skin_bones(rig):
        box.label(text="Choose a deform bone.", icon='INFO')
        return
    cage = boxes.get(a.reserve_bone)
    if not cage:
        box.operator("aranrig.reserve_box", text="Add Region", icon='ADD').action = 'CREATE'
        return
    box.prop(cage, "aranrig_feather", slider=True)
    box.prop(a, "preview_claim", text="Preview Claim", icon='HIDE_OFF', toggle=True)
    if a.preview_claim:
        from . import claim_preview
        box.label(text=claim_preview.status(rig, cage))
