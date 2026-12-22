"""Auto Skin shared by the mesh panel and the rig's Skin stage."""
from time import perf_counter

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty

from . import core, weights, reserve


METHODS = [
    ('DIFFUSE', "Surface Diffusion", "Follow paths inside the mesh, limit limb reach and smooth along edges"),
    ('FAST', "Fast Capsules", "Inverse distance to bone segments. Fast first pass for separated limbs"),
    ('SURFACE', "Surface Geodesic", "Trace shortest paths along mesh edges from sampled bone seeds"),
    ('VOXEL', "Voxel Geodesic", "Trace shortest paths through a filled voxel grid. Use higher resolution for digits"),
    ('BIHARMONIC', "Biharmonic Smoothing", "Reduce weight curvature using a squared surface Laplacian with distance anchors"),
    ('HEAT', "Blender Bone Heat", "Run Blender Automatic Weights on a temporary mesh and rig"),
    ('ISLAND', "Rigid Islands", "Assign each connected piece to one bone. For armor and mechanical parts"),
    ('TRANSFER', "Garment Transfer", "Project weights from a skinned source and smooth uncertain areas"),
    ('REFINE', "Refine Existing", "Adjust existing weights without recomputing the bind"),
]


class ARANRIG_PG_skin(bpy.types.PropertyGroup):
    target: PointerProperty(name="Rig override", type=bpy.types.Object,
                            poll=lambda self, obj: obj.type == 'ARMATURE',
                            description="Use this rig for the selected meshes. Clear for automatic detection")
    method: EnumProperty(name="Method", items=METHODS, default='DIFFUSE')
    source: PointerProperty(name="Source", type=bpy.types.Object,
                            poll=lambda self, obj: obj.type == 'MESH',
                            description="Weighted body mesh in rest position. Excluded from the targets")
    transfer_distance: FloatProperty(name="Contact Distance", min=0, max=.2, default=.015,
                                     precision=3, description="Fraction of source bounding box diagonal within which transferred weights stay fixed")
    contrast: FloatProperty(name="Contrast", min=.2, max=6, default=1,
                            description="Sharpen or soften all influence blends. One is neutral")
    finger_contrast: FloatProperty(name="Finger Contrast", min=.2, max=8, default=2,
                                   description="Separate competing fingers while preserving the total finger weight and joint bends")
    influences: IntProperty(name="Max Influences", min=1, max=16, default=4,
                            description="Maximum writable influences per vertex, excluding protected groups")
    prune: FloatProperty(name="Remove Below", min=0, max=.25, default=.001, precision=4)
    smooth: IntProperty(name="Smooth Passes", min=0, max=30, default=0)
    falloff: FloatProperty(name="Falloff", min=.5, max=16, default=4)
    radius: FloatProperty(name="Soft Radius", min=0, max=2, default=.12,
                          description="Softening distance as a fraction of median bone length")
    iterations: IntProperty(name="Iterations", min=1, max=100, default=8)
    anchor: FloatProperty(name="Anchor", min=0, max=1, default=.15,
                          description="How strongly to retain the initial distance weights during smoothing")
    resolution: IntProperty(name="Voxel Resolution", min=16, max=128, default=80,
                             description="Cells along the longest mesh axis. Higher settings cost memory and time")
    volume_paths: BoolProperty(name="Prevent Weight Bleed", default=True,
        description="Trace paths through the mesh volume to keep separate body parts from pulling each other")
    selected_verts: BoolProperty(name="Only Selected Vertices",
                                 description="Write only vertices selected in mesh Edit Mode")
    selected_bones: BoolProperty(name="Only Selected Bones",
                                 description="Use selected deform bones and reserve weight for all others")
    fingers_only: BoolProperty(name="Fingers Only",
                               description="Redistribute existing finger influences. Keep hand and body weights untouched")
    locks: BoolProperty(name="Respect Locked Groups", default=True)
    volume: BoolProperty(name="Preserve Volume", description="Use dual quaternion deformation on the Armature modifier")
    mix: FloatProperty(name="Replace Amount", min=0, max=1, default=1, subtype='FACTOR',
                       description="Blend existing weights with the new solution before contrast and pruning")
    advanced: BoolProperty(name="Advanced")
    pose_strength: FloatProperty(name="Pose Refinement", min=0, max=1, default=0,
                                 description="Adjust existing influences using synthetic pose midpoints. Zero disables refinement")
    pose_samples: IntProperty(name="Pose Pairs", min=2, max=64, default=8)


def _selected(context):
    return [o for o in context.selected_objects if o.type == 'MESH']


def _add_meshes(a, objects):
    seen = {item.obj for item in a.skin_meshes}
    for obj in objects:
        if not obj or obj.type != 'MESH' or obj.get('ar_reserve_bone') or obj in seen:
            continue
        seen.add(obj)
        item = next((entry for entry in a.skin_meshes if not entry.obj), None)
        if item is None:
            item = a.skin_meshes.add()
        item.obj = obj
        item.enabled = True
    a.skin_initialized = True


def initialize_meshes(context, rig):
    from .export import bound_meshes
    a = rig.aranrig
    if a.skin_initialized:
        return
    selected = _selected(context)
    objects = selected or bound_meshes(context, rig) or (
        [a.projection_mesh] if a.projection_mesh else [e.obj for e in a.projection_meshes])
    _add_meshes(a, (ob for ob in objects if ob and ob.name in context.view_layer.objects))
    if not a.skin_meshes:
        a.skin_meshes.add()


def _meshes(context):
    rig = core.rig_of(context)
    if not rig or rig.aranrig.stage != 'SKIN':
        return _selected(context)
    s = context.scene.aranrig_skin
    source = s.source if rig.aranrig.stage == 'SKIN' and s.method == 'TRANSFER' else None
    return list(dict.fromkeys(item.obj for item in rig.aranrig.skin_meshes
                              if item.enabled and item.obj and item.obj.type == 'MESH' and not item.obj.get('ar_reserve_bone')
                              and item.obj != source and item.obj.name in context.view_layer.objects))


class ARANRIG_UL_skin_meshes(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.prop(item, "obj", text="")
        if item.obj and item.obj.name not in context.view_layer.objects:
            row.label(text="", icon='ERROR')


class ARANRIG_OT_skin_meshes(bpy.types.Operator):
    """Edit the rig's skinning list without changing mesh objects or their weights"""
    bl_idname = "aranrig.skin_meshes"
    bl_label = "Edit Skin Meshes"
    bl_options = {'UNDO'}

    action: EnumProperty(items=[('ADD', "Add Mesh", "Add an empty mesh picker"),
                                ('REMOVE', "Remove", "Remove the highlighted row from this list"),
                                ('SELECTED', "Add Selected", "Add selected meshes"),
                                ('BOUND', "Add Bound", "Add meshes bound to this rig")])

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        return bool(rig and rig.aranrig.stage == 'SKIN')

    def execute(self, context):
        from .export import bound_meshes
        rig = core.rig_of(context)
        a = rig.aranrig
        if self.action == 'REMOVE':
            if a.skin_index >= len(a.skin_meshes):
                return {'CANCELLED'}
            a.skin_meshes.remove(a.skin_index)
            a.skin_index = max(0, min(a.skin_index, len(a.skin_meshes)-1))
        else:
            if self.action == 'ADD':
                a.skin_meshes.add()
            else:
                objects = _selected(context) if self.action == 'SELECTED' else bound_meshes(context, rig)
                _add_meshes(a, objects)
            a.skin_index = max(0, len(a.skin_meshes)-1)
        a.skin_initialized = True
        return {'FINISHED'}


def target(context, meshes, settings):
    active = context.active_object
    if active and active.get('ar_reserve_bone'):
        return core.rig_of(context)
    if active and active.type == 'ARMATURE':
        return active
    if settings.target:
        return settings.target
    rigs = {o for o in context.selected_objects if o.type == 'ARMATURE'}
    if not rigs:
        rigs = {m.object for ob in meshes for m in ob.modifiers if m.type == 'ARMATURE' and m.object}
    if not rigs:
        rigs = {o.parent for o in meshes if o.parent and o.parent.type == 'ARMATURE'}
    if not rigs and settings.method == 'TRANSFER' and settings.source:
        rigs = {m.object for m in settings.source.modifiers if m.type == 'ARMATURE' and m.object}
    if not rigs:
        rigs = {o for o in context.view_layer.objects if core.is_rig(o)}
    return next(iter(rigs)) if len(rigs) == 1 else None


def _read_weights(ob, names, protected=()):
    index = {name: j for j, name in enumerate(names)}
    mapping = [index.get(g.name, -2 if g.name in protected else -1) for g in ob.vertex_groups]
    current = np.zeros((len(ob.data.vertices), len(names)), np.float32)
    reserved = np.zeros(len(current), np.float32)
    for v in ob.data.vertices:
        for g in v.groups:
            if g.group >= len(mapping):
                continue
            j = mapping[g.group]
            if j >= 0:
                current[v.index, j] = g.weight
            elif j == -2:
                reserved[v.index] += g.weight
    return current, reserved


def _heat(context, obj, rig, names):
    """Keep user parenting, modifier stack, bone flags and animation untouched."""
    layer = context.view_layer
    active, selected = layer.objects.active, list(context.selected_objects)
    mesh, arm = obj.data.copy(), rig.data.copy()
    proxy = bpy.data.objects.new("Skin solve", mesh)
    skeleton = bpy.data.objects.new("Skin bones", arm)
    try:
        for ob in (proxy, skeleton):
            context.scene.collection.objects.link(ob)
        proxy.matrix_world = obj.matrix_world
        skeleton.matrix_world = rig.matrix_world
        arm.pose_position = 'REST'
        proxy.vertex_groups.clear()
        for bone in arm.bones:
            bone.use_deform = bone.name in names
        for ob in selected:
            ob.select_set(False)
        proxy.select_set(True)
        skeleton.select_set(True)
        layer.objects.active = skeleton
        layer.update()
        if 'FINISHED' not in bpy.ops.object.parent_set(type='ARMATURE_AUTO'):
            raise core.RigError("Bone heat failed. Try Surface Diffusion")
        result, _ = _read_weights(proxy, names)
        if not result.any():
            raise core.RigError("Bone heat found no weights. Try Surface Diffusion")
        return result
    finally:
        bpy.data.objects.remove(proxy, do_unlink=True)
        bpy.data.objects.remove(skeleton, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        bpy.data.armatures.remove(arm)
        for ob in selected:
            ob.select_set(True)
        layer.objects.active = active


def _writable(rig, ob, s):
    bones = core.skin_bones(rig)
    all_names = {b.name for b in bones}
    if s.fingers_only:
        bones = [b for b in bones if weights.digit(b.name)]
    if s.selected_bones:
        bones = [b for b in bones if getattr(rig.pose.bones[b.name], 'select', getattr(b, 'select', False))]
    if s.locks:
        locked = {g.name for g in ob.vertex_groups if g.lock_weight}
        bones = [b for b in bones if b.name not in locked]
    return bones, all_names.difference(b.name for b in bones)


def _plan(context, ob, rig, s):
    if not ob.is_editable or not ob.data.is_editable or ob.data.users > 1:
        raise core.RigError(f"{ob.name} needs an editable single-user mesh")
    if not len(ob.data.vertices):
        raise core.RigError(f"{ob.name} has no vertices")
    drivers = {m.object for m in ob.modifiers if m.type == 'ARMATURE' and m.object}
    if drivers and rig not in drivers:
        raise core.RigError(f"{ob.name} is bound to another armature. Check the rig target")
    bones, protected = _writable(rig, ob, s)
    if not bones:
        raise core.RigError("No writable deform bones. Check bone selection and locks")
    names = [b.name for b in bones]
    n = len(ob.data.vertices)
    if n * len(names) > 48_000_000:
        raise core.RigError(f"{ob.name} exceeds the dense solver limit. Restrict the deform bones")
    old, reserved = _read_weights(ob, names, protected)
    mask = np.ones(n, dtype=bool)
    if s.selected_verts:
        ob.data.vertices.foreach_get("select", mask)
    if s.fingers_only:
        mask &= old.sum(axis=1) > 0
    if not mask.any():
        return None
    x, segments = weights.geometry(ob, rig, bones)
    initial = None
    if s.method == 'HEAT':
        initial = _heat(context, ob, rig, names)
    elif s.method == 'TRANSFER':
        source_weights, _ = _read_weights(s.source, names)
        initial = weights.transfer(s.source, source_weights, ob.data, x, s)
    elif s.method == 'REFINE':
        initial = old
        mask &= old.sum(axis=1) > 0
        if not mask.any():
            raise core.RigError(f"No weights to refine on {ob.name}")
    w = weights.solve(ob.data, x, segments, s, initial, bones)
    if s.method in {'DIFFUSE', 'FAST', 'BIHARMONIC', 'SURFACE', 'VOXEL'}:
        weights.distribute_twist(w, x, segments, bones)
    missing = (w.sum(axis=1) <= 0) & mask
    if missing.any():
        nearest = weights._distances(x[missing], segments).argmin(axis=1)
        w[missing, nearest] = 1
    if s.mix < 1 and s.method not in {'REFINE', 'ISLAND'}:
        previous = old.copy()
        weights._normalize(previous)
        use = previous.sum(axis=1) > 0
        w[use] = s.mix * w[use] + (1-s.mix) * previous[use]
    weights.finish(w, names, s)
    if s.pose_strength and s.method != 'ISLAND':
        weights.pose_refine(w, x, bones, segments, s)
        if s.prune:
            w[w < np.minimum(w.max(axis=1, keepdims=True), s.prune)] = 0
            weights._normalize(w)
    budget = old.sum(axis=1) if s.fingers_only else np.clip(1 - reserved, 0, 1)
    w *= budget[:, None]
    return (ob, names, np.flatnonzero(mask), old, w, int(missing.sum()))


def _write(ob, names, ids, data, previous):
    # Calling VertexGroup.remove on all vertices for every bone is expensive.
    # Only erase weights which actually disappear and keep unchanged rows.
    current = np.ascontiguousarray(data[ids].T)
    before = np.ascontiguousarray(previous[ids].T)
    for j, name in enumerate(names):
        group = ob.vertex_groups.get(name)
        column = current[j]
        rows = np.flatnonzero((column > 0) & (column != before[j]))
        if group:
            removed = ids[(column == 0) & (before[j] > 0)]
            if len(removed):
                group.remove(removed.tolist())
        if not len(rows):
            continue
        if group is None:
            group = ob.vertex_groups.new(name=name)
        add = group.add
        if np.all(column[rows] == 1):
            add(ids[rows].tolist(), 1, 'REPLACE')
            continue
        for i, value in zip(ids[rows].tolist(), column[rows].tolist()):
            add([i], value, 'REPLACE')
    ob.data.update()


def _apply(plans, rig, s):
    backups = []
    try:
        for ob, names, ids, old, w, _ in plans:
            mod = next((m for m in ob.modifiers if m.type == 'ARMATURE' and m.object == rig), None)
            active_index = ob.vertex_groups.active_index
            backups.append((ob, names, ids, old, w, set(ob.vertex_groups.keys()), mod,
                            (mod.use_deform_preserve_volume, mod.use_vertex_groups) if mod else None,
                            active_index, ob.parent, ob.matrix_world.copy()))
            _write(ob, names, ids, w, old)
            if s.method != 'REFINE' and not s.fingers_only:
                if not mod:
                    mod = ob.modifiers.new("Aran Rig", 'ARMATURE')
                    mod.object = rig
                mod.use_vertex_groups = True
                mod.use_deform_preserve_volume = s.volume
                if not ob.parent:
                    ob.parent = rig
                    ob.matrix_parent_inverse = rig.matrix_world.inverted_safe()
            ob.vertex_groups.active_index = active_index
    except Exception:
        for ob, names, ids, old, w, groups, mod, flags, active, parent, matrix in reversed(backups):
            _write(ob, names, ids, old, w)
            for group in list(ob.vertex_groups):
                if group.name not in groups:
                    ob.vertex_groups.remove(group)
            ob.vertex_groups.active_index = active
            if mod:
                mod.use_deform_preserve_volume, mod.use_vertex_groups = flags
            else:
                for modifier in list(ob.modifiers):
                    if modifier.type == 'ARMATURE' and modifier.object == rig:
                        ob.modifiers.remove(modifier)
            if ob.parent != parent:
                ob.parent = parent
                ob.matrix_world = matrix
        raise


class ARANRIG_OT_auto_skin(bpy.types.Operator):
    """Compute rest-space weights on selected meshes. Undo restores the previous bind"""
    bl_idname = "aranrig.auto_skin"
    bl_label = "Auto Skin"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        if rig and context.active_object.get('ar_reserve_bone') and context.mode != 'OBJECT':
            return False
        if context.mode == 'POSE':
            return bool(rig and rig.aranrig.stage == 'SKIN' and _meshes(context))
        return context.mode in {'OBJECT', 'EDIT_MESH', 'WEIGHT_PAINT'} and bool(_meshes(context))

    def execute(self, context):
        s = context.scene.aranrig_skin
        meshes = _meshes(context)
        if not s.method:
            self.report({'WARNING'}, "Choose an Auto Skin method")
            return {'CANCELLED'}
        if s.method == 'TRANSFER':
            if not s.source:
                self.report({'ERROR'}, "Pick the weighted source mesh")
                return {'CANCELLED'}
            meshes = [ob for ob in meshes if ob != s.source]
            if not meshes:
                self.report({'ERROR'}, "Select the garment to receive weights")
                return {'CANCELLED'}
        rig = target(context, meshes, s)
        if not rig or rig.name not in context.view_layer.objects or rig.mode == 'EDIT':
            self.report({'ERROR'}, "Choose an armature outside Edit Mode")
            return {'CANCELLED'}
        active = context.active_object
        mode = active.mode
        start = perf_counter()
        try:
            if mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            plans = [p for ob in meshes if (p := _plan(context, ob, rig, s))]
            if not plans:
                raise core.RigError("No matching finger weights" if s.fingers_only else "No selected vertices")
            corrected = reserve.correct(rig, plans, s)
            _apply(plans, rig, s)
        except (RuntimeError, core.RigError, MemoryError) as err:
            self.report({'ERROR'}, str(err) or "Insufficient solver memory")
            return {'CANCELLED'}
        finally:
            if mode != 'OBJECT':
                context.view_layer.objects.active = active
                bpy.ops.object.mode_set(mode=mode)
        elapsed = perf_counter() - start
        count = sum(len(plan[2]) for plan in plans)
        missing = sum(plan[-1] for plan in plans)
        note = f" · {missing} vertices used nearest bone" if missing else ""
        if corrected:
            note += f" · {corrected:,} region vertices"
        self.report({'WARNING'} if missing else {'INFO'}, f"Auto Skin · {count:,} vertices · {elapsed:.3f} s{note}")
        return {'FINISHED'}


def draw_meshes(layout, rig, meshes):
    a = rig.aranrig
    targets = layout.box()
    targets.label(text=f"Meshes   ·   {len(meshes)} selected", icon='MESH_DATA')
    row = targets.row()
    row.template_list("ARANRIG_UL_skin_meshes", "", a, "skin_meshes", a, "skin_index",
                      rows=min(5, max(2, len(a.skin_meshes))))
    buttons = row.column(align=True)
    buttons.operator("aranrig.skin_meshes", text="", icon='ADD').action = 'ADD'
    remove = buttons.row(align=True)
    remove.enabled = bool(a.skin_meshes)
    remove.operator("aranrig.skin_meshes", text="", icon='REMOVE').action = 'REMOVE'
    row = targets.row(align=True)
    row.operator("aranrig.skin_meshes", text="Add Selected").action = 'SELECTED'
    row.operator("aranrig.skin_meshes", text="Add Bound").action = 'BOUND'


def draw(layout, context):
    s = context.scene.aranrig_skin
    meshes = _meshes(context)
    rig = target(context, meshes, s)
    draw_meshes(layout, rig, meshes)
    box = layout.box()
    box.label(text="Auto Skin", icon='MOD_VERTEX_WEIGHT')
    box.prop(s, "method", text="")
    if s.method == 'TRANSFER':
        box.prop(s, "source")
    col = box.column(align=True)
    col.use_property_split = False
    col.use_property_decorate = False
    if s.method != 'ISLAND':
        col.prop(s, "contrast")
        col.prop(s, "finger_contrast")
        col.prop(s, "influences")
        col.prop(s, "smooth")
    if s.method == 'DIFFUSE' and not s.fingers_only:
        if weights.native():
            col.prop(s, "volume_paths")
        else:
            col.label(text="Volume protection unavailable", icon='INFO')
    if s.method == 'VOXEL':
        col.prop(s, "resolution")
    if s.method == 'TRANSFER':
        col.prop(s, "transfer_distance")
    if s.method in {'DIFFUSE', 'BIHARMONIC', 'TRANSFER'}:
        col.prop(s, "iterations")
    col = box.column(align=True)
    col.prop(s, "selected_verts")
    col.prop(s, "selected_bones")
    col.prop(s, "fingers_only")
    col.prop(s, "locks")
    if s.method != 'REFINE' and not s.fingers_only:
        col.prop(s, "volume")
    row = box.row()
    row.alignment = 'LEFT'
    row.prop(s, "advanced", emboss=False, icon='TRIA_DOWN' if s.advanced else 'TRIA_RIGHT')
    if s.advanced:
        opts = box.column(align=True)
        opts.use_property_split = False
        opts.use_property_decorate = False
        if s.method not in {'HEAT', 'REFINE', 'TRANSFER'}:
            opts.prop(s, "falloff")
            opts.prop(s, "radius")
        if s.method in {'DIFFUSE', 'BIHARMONIC'}:
            opts.prop(s, "anchor")
        if s.method == 'DIFFUSE' and s.volume_paths and weights.native() and not s.fingers_only:
            opts.prop(s, "resolution")
        if s.method != 'ISLAND':
            opts.prop(s, "prune")
            if s.method != 'REFINE':
                opts.prop(s, "mix")
            opts.prop(s, "pose_strength", slider=True)
            if s.pose_strength:
                opts.prop(s, "pose_samples")
    reserve.draw(layout, rig)
    row = layout.row()
    row.scale_y = 1.45
    row.enabled = bool(rig and meshes and (s.method != 'TRANSFER' or s.source))
    row.operator("aranrig.auto_skin", text="Skin Selected Meshes",
                 icon='MOD_ARMATURE')


def register():
    from . import claim_preview
    bpy.types.Object.aranrig_feather = FloatProperty(
        name="Feather", subtype='FACTOR', min=0, max=1, default=.2,
        update=claim_preview.feather_changed,
        description="Blend outward along connected mesh edges from the cut. Enclosed vertices keep full weight")
    bpy.types.Object.aranrig_region_enabled = BoolProperty(
        name="Use Region", default=True, description="Include this shape in the final skin correction")
    bpy.utils.register_class(reserve.ARANRIG_OT_reserve_box)
    bpy.utils.register_class(ARANRIG_PG_skin)
    bpy.utils.register_class(ARANRIG_UL_skin_meshes)
    bpy.utils.register_class(ARANRIG_OT_skin_meshes)
    bpy.utils.register_class(ARANRIG_OT_auto_skin)
    bpy.types.Scene.aranrig_skin = PointerProperty(type=ARANRIG_PG_skin)
    claim_preview.start()


def unregister():
    from . import claim_preview
    claim_preview.stop()
    bpy.utils.unregister_class(reserve.ARANRIG_OT_reserve_box)
    del bpy.types.Object.aranrig_region_enabled
    del bpy.types.Object.aranrig_feather
    del bpy.types.Scene.aranrig_skin
    bpy.utils.unregister_class(ARANRIG_OT_auto_skin)
    bpy.utils.unregister_class(ARANRIG_OT_skin_meshes)
    bpy.utils.unregister_class(ARANRIG_UL_skin_meshes)
    bpy.utils.unregister_class(ARANRIG_PG_skin)
