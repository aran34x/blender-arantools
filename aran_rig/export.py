"""Aran Rig: export to FBX (Unreal).

What is exported is set up on the rig (obj.aranrig.export):

    files        one FBX each: a name, the meshes in it, options per mesh
    actions      ticked per action (Action.arantools_export, shared with the
                 older export tools), one FBX per action or all in one
    options      for the whole rig

Two engines write the files:

    ARAN  (write_fbx) builds a temporary export skeleton from the deforming
          bones only (each one under its nearest deforming ancestor), copies
          the meshes onto it, bakes the actions onto it bone by bone and
          hands that to Blender's FBX exporter. Nothing of Auto-Rig Pro is
          needed. The source rig and meshes are never changed.
    ARP   (write_fbx_arp) drives Auto-Rig Pro's own exporter with the same
          files and actions. The default on rigs converted from Auto-Rig Pro,
          because its bone names and hierarchy are what existing Unreal
          skeletons were imported with.
"""

import os

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, IntProperty
from bpy.types import Operator, UIList
from mathutils import Matrix

from . import core
from .arp import action_fcurves
from .icons import icon

ROOT_NAME = "root"
HIPS_NAME = "pelvis"
TMP = "ARX_"


# What the artist sets up lives in props.py (ARANRIG_PG_export*).

from .props import ARANRIG_PG_export, ARANRIG_PG_export_file, ARANRIG_PG_export_mesh  # noqa: F401


# ── helpers ────────────────────────────────────────────────────────────────

def settings(rig):
    return rig.aranrig.export


def rig_actions(rig):
    """Actions of the file that animate pose bones this rig has."""
    names = rig.pose.bones
    out = []
    for act in bpy.data.actions:
        if act.name.startswith(TMP):
            continue
        for fc in action_fcurves(act):
            p = fc.data_path
            if p.startswith('pose.bones["'):
                if p[12:p.find('"]', 12)] in names:
                    out.append(act)
                break
    return sorted(out, key=lambda a: a.name.lower())


def ticked_actions(rig):
    return [a for a in rig_actions(rig) if getattr(a, "arantools_export", False)]


def file_meshes(f):
    return [e for e in f.meshes if e.obj is not None and e.obj.type == 'MESH']


def bound_meshes(context, rig):
    out = []
    for ob in context.view_layer.objects:
        if ob.type == 'MESH' and any(m.type == 'ARMATURE' and m.object == rig
                                     for m in ob.modifiers):
            out.append(ob)
    return out


def out_folder(rig, sub=""):
    s = settings(rig)
    base = bpy.path.abspath(s.folder) if s.folder else ""
    if not base:
        raise core.RigError("Pick an export folder first")
    path = os.path.join(base, sub) if sub else base
    os.makedirs(path, exist_ok=True)
    return path


def export_bones(rig):
    """[(bone name, parent name or None)] of the export skeleton: deforming
    bones, parents first, each under its nearest deforming ancestor. Parts
    with Export off are left out."""
    mods = {m.uid: m for m in rig.aranrig.modules}
    keep = []
    for b in rig.data.bones:
        if not b.use_deform:
            continue
        m = mods.get(b.get("ar_mod", b.get("ar_fit", "")))
        if m is not None and not m.export:
            continue
        keep.append(b)
    names = {b.name for b in keep}
    depth = {}

    def d(b):
        if b.name not in depth:
            depth[b.name] = 0 if b.parent is None else d(b.parent) + 1
        return depth[b.name]
    keep.sort(key=d)
    out = []
    for b in keep:
        p = b.parent
        while p is not None and p.name not in names:
            p = p.parent
        out.append((b.name, p.name if p is not None else None))
    return out


def wants_root(rig, bones=None):
    """Whether a root bone on the floor is added (Unreal's root motion bone)."""
    return bool(settings(rig).root_bone)


def out_names(rig, bones):
    """{bone: name in the file}. With a floor root added, the rig's own bone
    called root (the hips) is written as pelvis, the way Unreal names it."""
    names = {n: n for n, _ in bones}
    if wants_root(rig) and ROOT_NAME in names:
        new = HIPS_NAME
        k = 1
        while new in names:
            k += 1
            new = f"{HIPS_NAME}_{k}"
        names[ROOT_NAME] = new
    return names


def root_source(rig):
    """The control the root bone follows."""
    for n in ("c_traj", "c_pos"):
        if n in rig.pose.bones:
            return n
    return ""


class _Keep:
    """Remembers selection, active object, mode, frame, action and unit scale,
    and puts them back."""

    def __init__(self, context, rig):
        self.c = context
        self.rig = rig
        vl = context.view_layer
        self.sel = [o for o in vl.objects if o.select_get()]
        self.active = vl.objects.active
        self.mode = rig.mode
        self.frame = context.scene.frame_current
        self.unit = context.scene.unit_settings.scale_length
        ad = rig.animation_data
        self.action = ad.action if ad else None
        self.slot = getattr(ad, "action_slot", None) if ad else None
        self.pose_position = rig.data.pose_position

    def object_mode(self):
        c = self.c
        if c.view_layer.objects.active is not None and c.view_layer.objects.active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

    def restore(self):
        c = self.c
        self.object_mode()
        c.scene.unit_settings.scale_length = self.unit
        self.rig.data.pose_position = self.pose_position
        ad = self.rig.animation_data
        if ad is not None and ad.action != self.action:
            ad.action = self.action
            if self.slot is not None and self.action is not None:
                try:
                    ad.action_slot = self.slot
                except (TypeError, RuntimeError):
                    pass
        c.scene.frame_set(self.frame)
        for o in c.view_layer.objects:
            o.select_set(False)
        for o in self.sel:
            try:
                o.select_set(True)
            except (RuntimeError, ReferenceError):
                pass
        if self.active is not None:
            c.view_layer.objects.active = self.active
            if self.active == self.rig and self.mode != 'OBJECT':
                try:
                    bpy.ops.object.mode_set(mode=self.mode)
                except RuntimeError:
                    pass


def set_action(rig, act):
    if rig.animation_data is None:
        rig.animation_data_create()
    rig.animation_data.action = act
    slots = getattr(act, "slots", None) if act is not None else None
    if slots and getattr(rig.animation_data, "action_slot", None) is None:
        try:
            rig.animation_data.action_slot = slots[0]
        except (TypeError, RuntimeError):
            pass


def action_range(act):
    a, b = act.frame_range
    return int(round(a)), int(round(b))


# ── the Aran engine ────────────────────────────────────────────────────────

def _build_skeleton(context, rig, bones, scale, root, names):
    """The temporary export armature. Returns (object, names in the file
    parents-first, the rig's bone for each (None = the added root), parent
    index per bone)."""
    arm = bpy.data.armatures.new(TMP + "skeleton")
    ob = bpy.data.objects.new(TMP + "skeleton", arm)
    context.scene.collection.objects.link(ob)
    ob.matrix_world = rig.matrix_world
    for o in context.view_layer.objects:
        o.select_set(False)
    ob.select_set(True)
    context.view_layer.objects.active = ob
    bpy.ops.object.mode_set(mode='EDIT')
    eb = arm.edit_bones
    src = rig.data.bones
    order, source, parents = [], [], []
    if root:
        b = eb.new(ROOT_NAME)
        b.head = (0, 0, 0)
        b.tail = (0, 0.1 * scale * max(rig.aranrig.size, 0.1), 0)
        b.roll = 0.0
        order.append(ROOT_NAME)
        source.append(None)
        parents.append(-1)
    for name, par in bones:
        s = src[name]
        m = s.matrix_local
        b = eb.new(names[name])
        head = m.translation * scale
        b.head = head
        b.tail = head + m.col[1].xyz.normalized() * (s.length * scale)
        b.align_roll(m.col[2].xyz)
        b.use_deform = True
        pname = names[par] if par is not None else (ROOT_NAME if root else None)
        if pname is not None:
            b.parent = eb[pname]
            b.use_connect = False
        order.append(names[name])
        source.append(name)
        parents.append(order.index(pname) if pname is not None else -1)
    bpy.ops.object.mode_set(mode='OBJECT')
    for pb in ob.pose.bones:
        pb.rotation_mode = 'QUATERNION'
    return ob, order, source, parents


def _copy_mesh(context, rig, skel, entry, scale, names):
    """A copy of a mesh, in world space at export size, deformed by the
    export skeleton."""
    src = entry.obj
    ob = src.copy()
    ob.data = src.data.copy()
    ob.name = TMP + src.name
    ob.animation_data_clear()
    context.scene.collection.objects.link(ob)
    if not entry.shape_keys and ob.data.shape_keys is not None:
        ob.shape_key_clear()
    if not entry.apply_modifiers:
        for m in list(ob.modifiers):
            if m.type != 'ARMATURE':
                ob.modifiers.remove(m)
    has_arm = False
    for m in ob.modifiers:
        if m.type == 'ARMATURE' and m.object == rig:
            m.object = skel
            has_arm = True
    if not has_arm:
        m = ob.modifiers.new("Armature", 'ARMATURE')
        m.object = skel
    for old, new in names.items():
        if old != new and old in ob.vertex_groups:
            ob.vertex_groups[old].name = new
    rm = rig.matrix_world
    world = rm @ Matrix.Scale(scale, 4) @ rm.inverted() @ src.matrix_world
    ob.parent = None
    ob.data.transform(world, shape_keys=True)
    ob.matrix_world = Matrix.Identity(4)
    if world.determinant() < 0:
        ob.data.flip_normals()
    return ob, src.name


def _sample(context, rig, source, root, scale, frames):
    """Armature-space matrices of the source bones, [frame][bone] 4x4."""
    pbs = rig.pose.bones
    order = source
    src = [None if n is None else pbs[n] for n in source]
    rs = pbs.get(root_source(rig)) if root else None
    rs_rest_inv = np.array(rs.bone.matrix_local.inverted()) if rs is not None else None
    out = np.empty((len(frames), len(order), 4, 4), dtype=np.float64)
    sc = context.scene
    for i, f in enumerate(frames):
        sc.frame_set(f)
        for j, pb in enumerate(src):
            if pb is not None:
                out[i, j] = np.array(pb.matrix)
            elif rs is not None:           # root: how far the floor control moved from rest
                out[i, j] = np.array(rs.matrix) @ rs_rest_inv
            else:
                out[i, j] = np.identity(4)
    out[:, :, :3, 3] *= scale
    return out


def _bake(skel, order, parents, world, frames, name):
    """An action on the export skeleton that reproduces the sampled matrices."""
    rest = np.array([np.array(skel.data.bones[n].matrix_local) for n in order])
    rest_inv = np.linalg.inv(rest)
    world_inv = np.linalg.inv(world)
    act = bpy.data.actions.new(TMP + name)
    slot = None
    bag = None
    if hasattr(act, "layers"):
        layer = act.layers.new("Layer")
        strip = layer.strips.new(type='KEYFRAME')
        slot = act.slots.new(id_type='OBJECT', name=skel.name)
        bag = strip.channelbag(slot, ensure=True)
    fcs = bag.fcurves if bag is not None else act.fcurves
    n = len(frames)
    times = np.asarray(frames, dtype=np.float64)
    lin = np.full(n, 1, dtype=np.int32)      # LINEAR

    def curve(path, index, values):
        fc = fcs.new(path, index=index)
        fc.keyframe_points.add(n)
        co = np.empty(n * 2, dtype=np.float64)
        co[0::2] = times
        co[1::2] = values
        fc.keyframe_points.foreach_set('co', co)
        fc.keyframe_points.foreach_set('interpolation', lin)
        fc.update()

    for j, bone in enumerate(order):
        p = parents[j]
        if p < 0:
            basis = rest_inv[j] @ world[:, j]
        else:
            basis = rest_inv[j] @ rest[p] @ world_inv[:, p] @ world[:, j]
        loc = np.empty((n, 3))
        quat = np.empty((n, 4))
        scl = np.empty((n, 3))
        prev = None
        for i in range(n):
            l, q, s = Matrix(basis[i].tolist()).decompose()
            if prev is not None and prev.dot(q) < 0.0:
                q.negate()                 # keep the quaternion on one side: no flips
            prev = q
            loc[i], quat[i], scl[i] = l, q, s
        base = f'pose.bones["{bone}"].'
        for k in range(3):
            curve(base + "location", k, loc[:, k])
        for k in range(4):
            curve(base + "rotation_quaternion", k, quat[:, k])
        if np.abs(scl - 1.0).max() > 1e-5:
            for k in range(3):
                curve(base + "scale", k, scl[:, k])
    return act, slot


def write_fbx(context, rig, path, entries, actions):
    """Aran engine. entries: export-mesh entries (may be empty), actions:
    actions to bake (may be empty). Returns the bone count."""
    s = settings(rig)
    scale = 100.0 if s.units_x100 else 1.0
    bones = export_bones(rig)
    if not bones:
        raise core.RigError("This rig has no deforming bones to export")
    root = wants_root(rig, bones)
    keep = _Keep(context, rig)
    keep.object_mode()
    made_obj, made_act, renamed = [], [], []
    try:
        rig.data.pose_position = 'POSE'
        names = out_names(rig, bones)
        skel, order, source, parents = _build_skeleton(context, rig, bones, scale, root, names)
        made_obj.append(skel)
        for e in entries:
            ob, final = _copy_mesh(context, rig, skel, e, scale, names)
            made_obj.append(ob)
            renamed.append((ob, final))
        if actions:
            skel.animation_data_create()
            ad = skel.animation_data
            for act in actions:
                set_action(rig, act)
                a, b = action_range(act)
                frames = list(range(a, b + 1))
                world = _sample(context, rig, source, root, scale, frames)
                baked, slot = _bake(skel, order, parents, world, frames, act.name)
                made_act.append(baked)
                track = ad.nla_tracks.new()
                track.name = act.name
                strip = track.strips.new(act.name, a, baked)
                strip.name = act.name
                if slot is not None and hasattr(strip, "action_slot"):
                    try:
                        strip.action_slot = slot
                    except (TypeError, RuntimeError):
                        pass
        # Final names: the temporary objects take the real names for the
        # moment of writing (what is there under that name steps aside).
        aside = []
        for ob, final in renamed + [(skel, "Armature")]:
            other = bpy.data.objects.get(final)
            if other is not None and other != ob:
                aside.append((other, final))
                other.name = TMP + "aside_" + final
            ob.name = final
        # Blender's exporter writes the NLA strips of every object in the
        # scene: keep the others' out of the file.
        muted = []
        for o in context.scene.objects:
            if o is skel or o.animation_data is None:
                continue
            for tr in o.animation_data.nla_tracks:
                if not tr.mute:
                    tr.mute = True
                    muted.append(tr)
        try:
            for o in context.view_layer.objects:
                o.select_set(False)
            for ob in made_obj:
                ob.select_set(True)
            context.view_layer.objects.active = skel
            context.scene.unit_settings.scale_length = keep.unit / scale
            bpy.ops.export_scene.fbx(
                filepath=path, use_selection=True, object_types={'ARMATURE', 'MESH'},
                add_leaf_bones=False, use_armature_deform_only=False,
                armature_nodetype='NULL', primary_bone_axis='Y', secondary_bone_axis='X',
                axis_forward='-Z', axis_up='Y', global_scale=1.0, apply_unit_scale=True,
                apply_scale_options='FBX_SCALE_NONE', bake_space_transform=False,
                mesh_smooth_type='FACE', use_mesh_modifiers=True, use_tspace=False,
                use_custom_props=False, bake_anim=bool(actions),
                bake_anim_use_all_bones=True, bake_anim_use_nla_strips=True,
                bake_anim_use_all_actions=False, bake_anim_force_startend_keying=True,
                bake_anim_step=1.0, bake_anim_simplify_factor=0.0, path_mode='AUTO')
        finally:
            for tr in muted:
                tr.mute = False
            for ob in made_obj:
                ob.name = TMP + "done"
            for other, final in aside:
                other.name = final
    finally:
        for ob in made_obj:
            data = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            if data is not None and data.users == 0:
                (bpy.data.armatures if isinstance(data, bpy.types.Armature)
                 else bpy.data.meshes).remove(data)
        for act in made_act:
            bpy.data.actions.remove(act)
        keep.restore()
    return len(bones) + (1 if root else 0)


# ── Auto-Rig Pro's engine, driven with the same setup ──────────────────────

def arp_available():
    try:
        return bpy.ops.arp.arp_export_fbx_panel.get_rna_type() is not None
    except (AttributeError, KeyError):
        return False


def write_fbx_arp(context, rig, path, entries, actions):
    if not arp_available():
        raise core.RigError("Auto-Rig Pro is not installed or not enabled")
    sc = context.scene
    keep = _Keep(context, rig)
    keep.object_mode()
    names = ('arp_ge_sel_only', 'arp_bake_anim', 'arp_export_separate_fbx',
             'arp_bake_only_active')
    old = {n: getattr(sc, n) for n in names if hasattr(sc, n)}

    def put(n, v):
        if hasattr(sc, n):
            setattr(sc, n, v)
    try:
        put('arp_ge_sel_only', True)
        put('arp_bake_anim', bool(actions))
        put('arp_export_separate_fbx', False)
        put('arp_bake_only_active', len(actions) == 1)
        if len(actions) == 1:
            set_action(rig, actions[0])
        for o in context.view_layer.objects:
            o.select_set(False)
        for e in entries:
            e.obj.select_set(True)
        rig.select_set(True)
        context.view_layer.objects.active = rig
        bpy.ops.arp.arp_export_fbx_panel(filepath=path)
    finally:
        for n, v in old.items():
            setattr(sc, n, v)
        keep.restore()
    return 0


def write(context, rig, path, entries, actions):
    if settings(rig).engine == 'ARP':
        return write_fbx_arp(context, rig, path, entries, actions)
    return write_fbx(context, rig, path, entries, actions)


def export_meshes(context, rig, only=None):
    """Write the ticked files (or the file at index only). Returns paths."""
    s = settings(rig)
    done = []
    for i, f in enumerate(s.files):
        if only is not None and i != only:
            continue
        if only is None and not f.enabled:
            continue
        entries = file_meshes(f)
        if not entries or not f.name.strip():
            continue
        path = os.path.join(out_folder(rig, f.subfolder), bpy.path.clean_name(f.name) + ".fbx")
        write(context, rig, path, entries, [])
        done.append(path)
    return done


def export_animations(context, rig, actions=None):
    s = settings(rig)
    actions = ticked_actions(rig) if actions is None else actions
    if not actions:
        return []
    folder = out_folder(rig, s.anim_folder)
    done = []
    if s.anim_one_file:
        path = os.path.join(folder, bpy.path.clean_name(s.anim_prefix + rig.name) + ".fbx")
        write(context, rig, path, [], actions)
        done.append(path)
    else:
        for act in actions:
            path = os.path.join(folder, bpy.path.clean_name(s.anim_prefix + act.name) + ".fbx")
            write(context, rig, path, [], [act])
            done.append(path)
    return done


# ── operators ──────────────────────────────────────────────────────────────

class _ExpOp:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None


def _selected_meshes(context):
    return [o for o in context.selected_objects if o.type == 'MESH']


def _add_meshes(f, obs):
    have = {e.obj for e in f.meshes}
    n = 0
    for ob in obs:
        if ob not in have:
            f.meshes.add().obj = ob
            n += 1
    return n


class ARANRIG_OT_export_file_add(_ExpOp, Operator):
    """Add a file to export. Selected meshes go into it; with nothing selected, every mesh bound to the rig"""
    bl_idname = "aranrig.export_file_add"
    bl_label = "Add File"

    per_mesh: BoolProperty(
        name="One File per Mesh", default=False, options={'SKIP_SAVE'},
        description="Make one file for each mesh in place of one file with all of them")

    def execute(self, context):
        rig = core.rig_of(context)
        s = settings(rig)
        obs = _selected_meshes(context) or bound_meshes(context, rig)
        groups = [[o] for o in obs] if (self.per_mesh and obs) else [obs]
        for g in groups:
            f = s.files.add()
            f.name = g[0].name if (self.per_mesh and g) else rig.name
            _add_meshes(f, g)
        s.active_file = len(s.files) - 1
        return {'FINISHED'}


class ARANRIG_OT_export_file_remove(_ExpOp, Operator):
    """Remove this file from the list. Nothing on disk is deleted"""
    bl_idname = "aranrig.export_file_remove"
    bl_label = "Remove File"

    def execute(self, context):
        s = settings(core.rig_of(context))
        if 0 <= s.active_file < len(s.files):
            s.files.remove(s.active_file)
            s.active_file = max(0, min(s.active_file, len(s.files) - 1))
        return {'FINISHED'}


class ARANRIG_OT_export_mesh_add(_ExpOp, Operator):
    """Put the selected meshes into this file"""
    bl_idname = "aranrig.export_mesh_add"
    bl_label = "Add Selected Meshes"

    def execute(self, context):
        s = settings(core.rig_of(context))
        if not (0 <= s.active_file < len(s.files)):
            return {'CANCELLED'}
        n = _add_meshes(s.files[s.active_file], _selected_meshes(context))
        if not n:
            self.report({'WARNING'}, "Select meshes that are not in this file yet")
            return {'CANCELLED'}
        return {'FINISHED'}


class ARANRIG_OT_export_mesh_remove(_ExpOp, Operator):
    """Take this mesh out of the file"""
    bl_idname = "aranrig.export_mesh_remove"
    bl_label = "Remove Mesh"

    index: IntProperty()

    def execute(self, context):
        s = settings(core.rig_of(context))
        if 0 <= s.active_file < len(s.files):
            f = s.files[s.active_file]
            if 0 <= self.index < len(f.meshes):
                f.meshes.remove(self.index)
        return {'FINISHED'}


class ARANRIG_OT_export_take_over(_ExpOp, Operator):
    """Copy the files, folder and names from the older Batch Export list of this scene"""
    bl_idname = "aranrig.export_take_over"
    bl_label = "Take Over the Old Export List"

    @classmethod
    def poll(cls, context):
        old = getattr(context.scene, "arantools_arp_export", None)
        return core.rig_of(context) is not None and old is not None and \
            (len(old.batch_files) or old.export_folder)

    def execute(self, context):
        rig = core.rig_of(context)
        s = settings(rig)
        old = context.scene.arantools_arp_export
        if old.export_folder and not s.folder:
            s.folder = old.export_folder
        have = {f.name for f in s.files}
        n = 0
        for bf in old.batch_files:
            if bf.name in have:
                continue
            f = s.files.add()
            f.name = bf.name
            f.enabled = bf.enabled
            _add_meshes(f, [e.obj for e in bf.meshes if e.obj is not None])
            n += 1
        if old.anim_prefix_str and not s.anim_prefix:
            s.anim_prefix = old.anim_prefix_str
        self.report({'INFO'}, f"Took over {n} file" + ("s" if n != 1 else ""))
        return {'FINISHED'}


class ARANRIG_OT_export_tick(_ExpOp, Operator):
    """Tick or untick every action of this rig"""
    bl_idname = "aranrig.export_tick"
    bl_label = "Tick Actions"

    state: BoolProperty(default=True)

    def execute(self, context):
        for a in rig_actions(core.rig_of(context)):
            a.arantools_export = self.state
        return {'FINISHED'}


class ARANRIG_OT_export_run(_ExpOp, Operator):
    """Write FBX files"""
    bl_idname = "aranrig.export_run"
    bl_label = "Export"

    what: EnumProperty(items=[
        ('MESHES', "Meshes", "Write every ticked file"),
        ('FILE', "This File", "Write the selected file only"),
        ('ANIMS', "Animations", "Write the ticked actions"),
        ('ACTIVE', "Current Action", "Write the action the rig is playing now"),
        ('ALL', "Everything", "Write every ticked file and every ticked action")])

    @classmethod
    def description(cls, context, properties):
        return {'MESHES': "Write every ticked file", 'FILE': "Write the selected file only",
                'ANIMS': "Write the ticked actions",
                'ACTIVE': "Write the action the rig is playing now",
                'ALL': "Write every ticked file and every ticked action"}[properties.what]

    def execute(self, context):
        rig = core.rig_of(context)
        s = settings(rig)
        done = []
        try:
            if self.what in {'MESHES', 'ALL'}:
                done += export_meshes(context, rig)
            if self.what == 'FILE':
                done += export_meshes(context, rig, only=s.active_file)
            if self.what in {'ANIMS', 'ALL'}:
                done += export_animations(context, rig)
            if self.what == 'ACTIVE':
                ad = rig.animation_data
                if ad is None or ad.action is None:
                    raise core.RigError("The rig has no action right now")
                done += export_animations(context, rig, [ad.action])
        except core.RigError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        except RuntimeError as e:
            self.report({'ERROR'}, f"Export failed: {e}")
            return {'CANCELLED'}
        if not done:
            self.report({'WARNING'}, "Nothing to export: add a file with meshes or tick actions")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Wrote {len(done)} file" + ("s" if len(done) != 1 else "")
                    + " to " + os.path.dirname(done[-1]))
        return {'FINISHED'}


# ── panel ──────────────────────────────────────────────────────────────────

class ARANRIG_UL_export_files(UIList):
    def draw_item(self, context, layout, data, item, icon_, active_data, active_prop, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.prop(item, "name", text="", emboss=False)
        sub = row.row()
        sub.alignment = 'RIGHT'
        sub.active = False
        n = len(file_meshes(item))
        sub.label(text=f"{n} mesh" + ("es" if n != 1 else ""))


class ARANRIG_UL_export_actions(UIList):
    def draw_item(self, context, layout, data, item, icon_, active_data, active_prop, index):
        row = layout.row(align=True)
        row.prop(item, "arantools_export", text="")
        row.label(text=item.name, icon='ACTION')
        a, b = action_range(item)
        sub = row.row()
        sub.alignment = 'RIGHT'
        sub.active = False
        sub.label(text=f"{b - a + 1} fr")

    def filter_items(self, context, data, prop):
        rig = core.rig_of(context)
        mine = {a.name for a in rig_actions(rig)} if rig is not None else set()
        acts = getattr(data, prop)
        flags = [self.bitflag_filter_item if a.name in mine else 0 for a in acts]
        return flags, []


def _head(layout, text, name, fallback):
    iv = icon(name)
    if iv:
        layout.label(text=text, icon_value=iv)
    else:
        layout.label(text=text, icon=fallback)


def draw(layout, context, rig):
    s = settings(rig)
    has_actions = hasattr(bpy.types.Action, "arantools_export")

    box = layout.box()
    _head(box, "Export", 'stage_export', 'EXPORT')
    box.prop(s, "folder", text="")
    if rig.aranrig.source == 'ARP':
        row = box.row(align=True)
        row.prop(s, "engine", expand=True)
        if s.engine == 'ARAN':
            note = box.column(align=True)
            note.active = False
            note.label(text="New skeleton: deforming bones only.")
            note.label(text="Not the one Auto-Rig Pro exported.")
    head = box.row()
    head.prop(s, "show_options", emboss=False,
              icon='TRIA_DOWN' if s.show_options else 'TRIA_RIGHT')
    if s.show_options:
        col = box.column(align=True)
        sub = col.column(align=True)
        sub.active = s.engine == 'ARAN' or rig.aranrig.source != 'ARP'
        sub.prop(s, "units_x100")
        sub.prop(s, "root_bone")
        col.prop(s, "anim_folder")
        col.prop(s, "anim_prefix")
        col.prop(s, "anim_one_file")
        col.operator("aranrig.export_take_over", icon='IMPORT')

    box = layout.box()
    _head(box, "Mesh Files", 'bind', 'MESH_DATA')
    row = box.row()
    row.template_list("ARANRIG_UL_export_files", "", s, "files", s, "active_file",
                      rows=max(2, min(len(s.files), 6)))
    col = row.column(align=True)
    col.operator("aranrig.export_file_add", text="", icon='ADD').per_mesh = False
    col.operator("aranrig.export_file_remove", text="", icon='REMOVE')
    if not len(s.files):
        hint = box.column(align=True)
        hint.active = False
        hint.label(text="Select meshes and press +.")
        box.operator("aranrig.export_file_add", text="One File per Selected Mesh",
                     icon='ADD').per_mesh = True
    elif 0 <= s.active_file < len(s.files):
        f = s.files[s.active_file]
        sub = box.column(align=True)
        sub.prop(f, "subfolder")
        for i, e in enumerate(f.meshes):
            r = sub.row(align=True)
            if e.obj is None:
                r.alert = True
                r.label(text="(deleted mesh)", icon='ERROR')
            else:
                r.label(text=e.obj.name, icon='OUTLINER_OB_MESH')
                r.prop(e, "shape_keys", text="", icon='SHAPEKEY_DATA')
                r.prop(e, "apply_modifiers", text="", icon='MODIFIER')
            r.operator("aranrig.export_mesh_remove", text="", icon='X').index = i
        row = box.row(align=True)
        row.operator("aranrig.export_mesh_add", text="Add Selected", icon='ADD')
        row.operator("aranrig.export_run", text="This File", icon='EXPORT').what = 'FILE'

    box = layout.box()
    _head(box, "Animations", 'stage_animate', 'ACTION')
    if has_actions:
        box.template_list("ARANRIG_UL_export_actions", "", bpy.data, "actions",
                          context.window_manager, "aranrig_export_action", rows=5)
        row = box.row(align=True)
        row.operator("aranrig.export_tick", text="All").state = True
        row.operator("aranrig.export_tick", text="None").state = False
        row.operator("aranrig.export_run", text="Current", icon='EXPORT').what = 'ACTIVE'

    row = layout.row(align=True)
    row.scale_y = 1.6
    row.operator("aranrig.export_run", text="Meshes").what = 'MESHES'
    row.operator("aranrig.export_run", text="Animations").what = 'ANIMS'
    op = row.operator("aranrig.export_run", text="Everything", icon='EXPORT')
    op.what = 'ALL'
    n = len(export_bones(rig)) if (s.engine == 'ARAN' or rig.aranrig.source != 'ARP') else 0
    if n:
        info = layout.row()
        info.active = False
        info.label(text=f"{n + (1 if wants_root(rig) else 0)} bones will export.", icon='BONE_DATA')


classes = (ARANRIG_OT_export_file_add, ARANRIG_OT_export_file_remove,
           ARANRIG_OT_export_mesh_add, ARANRIG_OT_export_mesh_remove,
           ARANRIG_OT_export_take_over, ARANRIG_OT_export_tick, ARANRIG_OT_export_run,
           ARANRIG_UL_export_files, ARANRIG_UL_export_actions)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.aranrig_export_action = IntProperty()
    if not hasattr(bpy.types.Action, "arantools_export"):
        bpy.types.Action.arantools_export = BoolProperty(
            name="Export", default=True,
            description="Write this action when exporting animations")


def unregister():
    if hasattr(bpy.types.WindowManager, "aranrig_export_action"):
        del bpy.types.WindowManager.aranrig_export_action
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
