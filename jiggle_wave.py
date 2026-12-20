"""Looped procedural bakes for pose bones, limited to the scene frame range.

* Jiggle Bake - spring/secondary-motion physics on chosen "jiggle bones". Every
  run restarts from the ORIGINAL animation (a backup of the bones' rotation
  curves is kept in the action), so runs never accumulate. The simulation is
  pre-rolled until it is periodic, so the baked result loops seamlessly.
(The old Wave Bake was replaced by the Serpentine tool, serpentine.py.)

It writes per-frame rotation keys to the bones' rotation channels. Use
"Restore Original" to go back, "Keep Result" to drop the backup and accept.
"""

import json
import math

import bpy
from bpy.types import Operator, PropertyGroup, UIList
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)
from mathutils import Euler, Matrix, Quaternion, Vector

from .animation import _iter_action_fcurves

_BACKUP_KEYS = {'JIGGLE': "arantools_jiggle_backup",
                'WAVE': "arantools_wave_backup"}


# ---------------------------------------------------------------------------
# Rotation / fcurve helpers
# ---------------------------------------------------------------------------

def _rot_prop(pb):
    if pb.rotation_mode == 'QUATERNION':
        return 'rotation_quaternion', 4
    if pb.rotation_mode == 'AXIS_ANGLE':
        return 'rotation_axis_angle', 4
    return 'rotation_euler', 3


def _dp(pb, prop):
    return f'pose.bones["{pb.name}"].{prop}'


def _find_fc(action, data_path, index):
    for fc in _iter_action_fcurves(action):
        if fc.data_path == data_path and fc.array_index == index:
            return fc
    return None


def _remove_fc(action, fc):
    try:
        action.fcurves.remove(fc)
        return
    except (AttributeError, RuntimeError, TypeError):
        pass
    for layer in getattr(action, 'layers', []):
        for strip in getattr(layer, 'strips', []):
            for cbag in getattr(strip, 'channelbags', []):
                try:
                    cbag.fcurves.remove(fc)
                    return
                except (RuntimeError, TypeError, ReferenceError):
                    continue


def _clear_keys(fc):
    try:
        fc.keyframe_points.clear()
    except AttributeError:
        while len(fc.keyframe_points):
            fc.keyframe_points.remove(fc.keyframe_points[-1], fast=True)


def _bone_depth(pb):
    d = 0
    p = pb.parent
    while p is not None:
        d += 1
        p = p.parent
    return d


def _quat_from_vals(mode, vals):
    if mode == 'QUATERNION':
        q = Quaternion(vals)
        if q.magnitude < 1e-9:
            return Quaternion()
        return q.normalized()
    if mode == 'AXIS_ANGLE':
        axis = Vector(vals[1:4])
        if axis.length < 1e-9:
            return Quaternion()
        return Quaternion(axis.normalized(), vals[0])
    return Euler(vals, mode).to_quaternion()


def _vals_from_quat(mode, q, prev):
    if mode == 'QUATERNION':
        v = list(q)
        if prev is not None and sum(a * b for a, b in zip(v, prev)) < 0.0:
            v = [-x for x in v]
        return tuple(v)
    if mode == 'AXIS_ANGLE':
        axis, ang = q.to_axis_angle()
        return (ang, axis.x, axis.y, axis.z)
    e = q.to_euler(mode, Euler(prev, mode)) if prev is not None else q.to_euler(mode)
    return (e.x, e.y, e.z)


def _write_rot_samples(obj, pb, samples):
    """samples: list of (frame, values tuple) written as per-frame keys."""
    prop, ncomp = _rot_prop(pb)
    action = obj.animation_data.action
    dp = _dp(pb, prop)
    for i in range(ncomp):
        fc = _find_fc(action, dp, i)
        if fc is None:
            pb.keyframe_insert(prop, index=i, frame=samples[0][0], group=pb.name)
            fc = _find_fc(action, dp, i)
        if fc is None:
            continue
        _clear_keys(fc)
        for f, vals in samples:
            kp = fc.keyframe_points.insert(f, vals[i], options={'FAST'})
            kp.interpolation = 'BEZIER'
            kp.handle_left_type = 'AUTO_CLAMPED'
            kp.handle_right_type = 'AUTO_CLAMPED'
        fc.update()


def _eval_rot_vals(action, pb, f):
    prop, ncomp = _rot_prop(pb)
    vals = list(getattr(pb, prop))
    dp = _dp(pb, prop)
    for i in range(ncomp):
        fc = _find_fc(action, dp, i)
        if fc is not None:
            vals[i] = fc.evaluate(f)
    return tuple(vals)


# ---------------------------------------------------------------------------
# Backup / restore (what makes every run start from the original animation)
# ---------------------------------------------------------------------------

def _backup_bones(obj, kind, bone_names):
    action = obj.animation_data.action
    key = _BACKUP_KEYS[kind]
    data = json.loads(action.get(key, "{}"))
    for name in bone_names:
        if name in data:
            continue
        pb = obj.pose.bones[name]
        prop, ncomp = _rot_prop(pb)
        entry = {"prop": prop, "static": list(getattr(pb, prop)), "curves": []}
        for i in range(ncomp):
            fc = _find_fc(action, _dp(pb, prop), i)
            if fc is None:
                continue
            keys = [[k.co[0], k.co[1], k.handle_left[0], k.handle_left[1],
                     k.handle_right[0], k.handle_right[1], k.interpolation,
                     k.handle_left_type, k.handle_right_type]
                    for k in fc.keyframe_points]
            entry["curves"].append({"i": i, "k": keys})
        data[name] = entry
    action[key] = json.dumps(data)


def _restore_bones(obj, kind, bone_names=None):
    """Put the backed-up rotation animation back. Returns bones restored."""
    action = obj.animation_data.action if obj.animation_data else None
    if action is None:
        return 0
    key = _BACKUP_KEYS[kind]
    if key not in action:
        return 0
    data = json.loads(action[key])
    count = 0
    for name, entry in data.items():
        if bone_names is not None and name not in bone_names:
            continue
        pb = obj.pose.bones.get(name)
        if pb is None:
            continue
        prop = entry["prop"]
        ncomp = 3 if prop == 'rotation_euler' else 4
        saved = {c["i"]: c["k"] for c in entry["curves"]}
        for i in range(ncomp):
            fc = _find_fc(action, _dp(pb, prop), i)
            if i not in saved:
                if fc is not None:
                    _remove_fc(action, fc)
                continue
            if fc is None:
                pb.keyframe_insert(prop, index=i, frame=saved[i][0][0],
                                   group=pb.name)
                fc = _find_fc(action, _dp(pb, prop), i)
            _clear_keys(fc)
            fc.keyframe_points.add(len(saved[i]))
            for kp, k in zip(fc.keyframe_points, saved[i]):
                kp.co = (k[0], k[1])
                kp.interpolation = k[6]
                kp.handle_left_type = k[7]
                kp.handle_right_type = k[8]
                kp.handle_left = (k[2], k[3])
                kp.handle_right = (k[4], k[5])
            fc.update()
        setattr(pb, prop, entry["static"])
        count += 1
    return count


def _commit_backup(obj, kind):
    action = obj.animation_data.action if obj.animation_data else None
    key = _BACKUP_KEYS[kind]
    if action is not None and key in action:
        del action[key]


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------

class ARANTOOLS_JiggleBone(PropertyGroup):
    name: StringProperty(name="Bone")


class ARANTOOLS_Jiggle_Props(PropertyGroup):
    weight: FloatProperty(
        name="Weight",
        description="Mass of the jiggling tip. Heavier = slower, lazier, and "
                    "gravity sags it more",
        default=1.0, min=0.05, soft_max=10.0)
    response: FloatProperty(
        name="Response (frames)",
        description="Spring period at Weight 1 (shorter = stiffer, faster jiggle)",
        default=10.0, min=1.0, soft_max=60.0)
    damping: FloatProperty(
        name="Damping",
        description="1 = no wobble. Lower = more bounce / follow-through",
        default=0.35, min=0.02, soft_max=1.5)
    strength: FloatProperty(
        name="Amount", description="0 = original pose, 1 = full jiggle",
        default=1.0, min=0.0, max=1.0, subtype='FACTOR')
    gravity: FloatProperty(
        name="Gravity",
        description="Downward (-Z world, armature space) acceleration in "
                    "units/s^2. 0 = off",
        default=0.0, soft_min=0.0, soft_max=20.0)
    max_angle: FloatProperty(
        name="Max Angle",
        description="Hard limit (degrees) on how far the tip may swing away from the animated direction. Prevents bones from spinning around",
        default=70.0, min=1.0, max=170.0)
    limit_softness: FloatProperty(
        name="Limit Softness",
        description="How softly the bone meets Max Angle. 0 = hard wall (abrupt stop), "
                    "1 = cushion starts right away and the bone eases into the limit",
        default=0.5, min=0.0, max=1.0, subtype='FACTOR')
    substeps: IntProperty(
        name="Substeps", description="Minimum simulation substeps per frame",
        default=4, min=1, soft_max=16)


class ARANTOOLS_JiggleGroup(PropertyGroup):
    """A named set of jiggle bones that share one set of settings."""
    name: StringProperty(name="Group", default="Group")
    bones: CollectionProperty(type=ARANTOOLS_JiggleBone)
    bone_index: IntProperty(default=0)
    settings: PointerProperty(type=ARANTOOLS_Jiggle_Props)


# ---------------------------------------------------------------------------
# Jiggle simulation
# ---------------------------------------------------------------------------

def _jiggle_sim(H, T, L, omega, zeta, grav, substeps, max_ang=math.radians(70.0),
                softness=0.5):
    """Spring-damper tail point constrained to distance L from the head.
    H, T: per-frame head / animated-tail positions (periodic). Returns the
    simulated tail position per frame; pre-rolled to be periodic.
    softness (0-1): fraction of max_ang used as a cushion zone before the wall."""
    N = len(H) - 1
    softness = max(0.0, min(1.0, softness))
    soft_start = max_ang * (1.0 - softness)
    wall_gain = 6.0 / max(softness, 0.05)
    n_sub = max(substeps, int(math.ceil(omega * 4.0)))
    dt = 1.0 / n_sub
    w2 = omega * omega
    c = 2.0 * zeta * omega

    P = T[0].copy()
    V = Vector((0.0, 0.0, 0.0))

    def cycle(rec):
        nonlocal P, V
        out = [P.copy()] if rec else None
        for k in range(N):
            for s in range(n_sub):
                a, b = s / n_sub, (s + 1) / n_sub
                ha, hb = H[k].lerp(H[k + 1], a), H[k].lerp(H[k + 1], b)
                ta, tb = T[k].lerp(T[k + 1], a), T[k].lerp(T[k + 1], b)
                hv = (hb - ha) / dt
                tv = (tb - ta) / dt
                acc = w2 * (tb - P) + c * (tv - V) + grav
                if soft_start < max_ang:
                    # Progressive "cushion": inside the soft zone a growing
                    # force + damping opposes the outward motion, so the bone
                    # eases into the limit instead of hitting a hard stop.
                    dp = P - ha
                    td0 = ta - ha
                    if dp.length > 1e-9 and td0.length > 1e-9:
                        ang0 = td0.normalized().angle(dp.normalized(), 0.0)
                        if ang0 > soft_start:
                            x = min(1.0, (ang0 - soft_start) / (max_ang - soft_start))
                            away = (dp.normalized() - td0.normalized())
                            if away.length > 1e-9:
                                away.normalize()
                                rv = (V - hv).dot(away)
                                acc = acc - away * (w2 * L * x * wall_gain)
                                if rv > 0.0:
                                    acc = acc - away * (c * rv * x)
                V = V + acc * dt
                P = P + V * dt
                d = P - hb
                ln = d.length
                if ln > 1e-9:
                    n = d / ln
                    P = hb + n * L
                    V = V - n * ((V - hv).dot(n))
                    td = tb - hb
                    if td.length > 1e-9:
                        tn = td.normalized()
                        ang = tn.angle(n, 0.0)
                        if ang > max_ang:
                            q = tn.rotation_difference(n)
                            q = Quaternion().slerp(q, max_ang / ang)
                            n_new = (q @ tn).normalized()
                            away = n_new - tn
                            P = hb + n_new * L
                            if away.length > 1e-9:
                                away.normalize()
                                rv = V - hv
                                out_v = rv.dot(away)
                                if out_v > 0.0:
                                    V = V - away * out_v
            if rec:
                out.append(P.copy())
        return out

    prev = None
    for _ in range(16):
        cycle(False)
        if prev is not None and (P - prev).length < 1e-4 * max(L, 1e-6):
            break
        prev = P.copy()
    out = cycle(True)
    out[N] = out[0].copy()
    return out


def bake_jiggle(context, obj, entries):
    """entries: list of (bone_name, settings). Each bone is simulated with its
    own group's settings; all bones are processed parent-first so groups still
    influence each other correctly."""
    scene = context.scene
    # Every frame of the range is its own pose; the loop wraps right after
    # frame_end, so f1 (= frame_end + 1) is the start pose again (no hold).
    f0, f1 = scene.frame_start, scene.frame_end + 1
    N = f1 - f0
    if N < 2:
        raise ValueError("Frame range is too short.")
    settings = {n: s for n, s in entries if n in obj.pose.bones}
    bones = [obj.pose.bones[n] for n in settings]
    bones.sort(key=_bone_depth)
    if not bones:
        raise ValueError("No valid jiggle bones.")

    bnames = [b.name for b in bones]
    _backup_bones(obj, 'JIGGLE', bnames)
    _restore_bones(obj, 'JIGGLE', set(bnames))

    fps = max(1.0, scene.render.fps / scene.render.fps_base)

    # ONE sweep through the timeline: record the original armature-space pose
    # matrices of every jiggle bone and its parent. Everything after this is
    # pure matrix math (no more depsgraph evaluations), which is what makes
    # the bake fast.
    need = {}
    for pb in bones:
        need[pb.name] = pb
        if pb.parent is not None:
            need[pb.parent.name] = pb.parent
    orig = {n: [] for n in need}
    saved_frame = scene.frame_current
    try:
        for f in range(f0, f1):
            scene.frame_set(f)
            for n, pb in need.items():
                orig[n].append(pb.matrix.copy())
    finally:
        scene.frame_set(saved_frame)
    for n in orig:                     # the wrap frame = the start pose
        orig[n].append(orig[n][0].copy())

    new_m = {}   # name -> per-frame simulated armature-space matrices
    inv_cache = {}

    def parent_new(pb, k):
        par = pb.parent
        if par is None:
            return None
        lst = new_m.get(par.name)
        return lst[k] if lst is not None else orig[par.name][k]

    for pb in bones:
        p = settings[pb.name]
        ts = max(0.05, getattr(scene, "arantools_time_scale", 1.0))
        g = Vector((0.0, 0.0, -p.gravity * ts * ts / (fps * fps)))
        omega = 2.0 * math.pi / (max(1.0, p.response) * math.sqrt(max(0.01, p.weight)))
        omega *= ts
        L = pb.bone.length
        par = pb.parent
        H, T, M3, MT = [], [], [], []
        for k in range(N + 1):
            if par is not None:
                # Target pose = (simulated) parent pose * original relative pose.
                rel = orig[par.name][k].inverted_safe() @ orig[pb.name][k]
                M = parent_new(pb, k) @ rel
            else:
                M = orig[pb.name][k]
            m3 = M.to_3x3()
            head = M.translation.copy()
            H.append(head)
            T.append(head + m3 @ Vector((0.0, L, 0.0)))
            M3.append(m3)
        L_eff = (T[0] - H[0]).length or L
        sim = _jiggle_sim(H, T, L_eff, omega, p.damping, g, p.substeps,
                          math.radians(p.max_angle), p.limit_softness)

        if par is not None:
            rest_rel_inv = (par.bone.matrix_local.inverted_safe()
                            @ pb.bone.matrix_local).inverted_safe()
        else:
            rest_rel_inv = pb.bone.matrix_local.inverted_safe()

        mats, samples, prev = [], [], None
        mode = pb.rotation_mode
        for k, f in enumerate(range(f0, f1 + 1)):
            cur = T[k] - H[k]
            tgt = sim[k] - H[k]
            m3 = M3[k]
            if cur.length > 1e-9 and tgt.length > 1e-9:
                cur_n = cur.normalized()
                new_dir = cur_n.lerp(tgt.normalized(), p.strength)
                if new_dir.length < 1e-9:
                    new_dir = cur_n
                new_dir.normalize()
                m3 = cur_n.rotation_difference(new_dir).to_matrix() @ m3
            M = Matrix.Translation(H[k]) @ m3.to_4x4()
            mats.append(M)
            pm = parent_new(pb, k)
            basis = rest_rel_inv @ (pm.inverted_safe() @ M if pm is not None else M)
            q = basis.to_3x3().normalized().to_quaternion()
            vals = _vals_from_quat(mode, q, prev)
            prev = vals
            samples.append((f, vals))
        new_m[pb.name] = mats
        _write_rot_samples(obj, pb, samples)
    scene.frame_set(scene.frame_current)
    return len(bones)

# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

def _pose_poll(context):
    ob = context.active_object
    return (context.mode == 'POSE' and ob is not None and ob.type == 'ARMATURE'
            and ob.animation_data is not None and ob.animation_data.action is not None)


def _groups(ob):
    return ob.arantools_jiggle_groups


def _active_group(ob):
    gs = ob.arantools_jiggle_groups
    if 0 <= ob.arantools_jiggle_group_index < len(gs):
        return gs[ob.arantools_jiggle_group_index]
    return None


def _all_group_entries(ob, only_group=None):
    entries = []
    for gi, grp in enumerate(ob.arantools_jiggle_groups):
        # RNA wrappers are recreated on each access, so `is` never matches;
        # compare by index instead.
        if only_group is not None and gi != ob.arantools_jiggle_group_index:
            continue
        for b in grp.bones:
            entries.append((b.name, grp.settings))
    return entries


class ARANTOOLS_UL_JiggleGroups(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "name", text="", emboss=False, icon='GROUP_BONE')
        row.label(text=str(len(item.bones)))


class ARANTOOLS_UL_JiggleBones(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        layout.label(text=item.name, icon='BONE_DATA')


class _GroupOp:
    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == 'ARMATURE'


class ARANTOOLS_OT_JiggleAddGroup(_GroupOp, Operator):
    """Create a new jiggle group (with its own settings)"""
    bl_idname = "arantools.jiggle_add_group"
    bl_label = "Add Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        grp = ob.arantools_jiggle_groups.add()
        grp.name = f"Group {len(ob.arantools_jiggle_groups)}"
        ob.arantools_jiggle_group_index = len(ob.arantools_jiggle_groups) - 1
        return {'FINISHED'}


class ARANTOOLS_OT_JiggleRemoveGroup(_GroupOp, Operator):
    """Delete the active jiggle group (animation already baked is kept)"""
    bl_idname = "arantools.jiggle_remove_group"
    bl_label = "Remove Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        i = ob.arantools_jiggle_group_index
        if 0 <= i < len(ob.arantools_jiggle_groups):
            ob.arantools_jiggle_groups.remove(i)
            ob.arantools_jiggle_group_index = max(0, i - 1)
        return {'FINISHED'}


class ARANTOOLS_OT_JiggleAddBones(_GroupOp, Operator):
    """Add the selected pose bones to the active group (a bone can only be in one group)"""
    bl_idname = "arantools.jiggle_add_bones"
    bl_label = "Add Selected"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        grp = _active_group(ob)
        if grp is None:
            self.report({'WARNING'}, "Create a group first.")
            return {'CANCELLED'}
        sel = [pb.name for pb in (context.selected_pose_bones or [])]
        # Move bones out of any other group.
        for oi, other in enumerate(ob.arantools_jiggle_groups):
            if oi == ob.arantools_jiggle_group_index:
                continue
            for i in reversed(range(len(other.bones))):
                if other.bones[i].name in sel:
                    other.bones.remove(i)
        have = {b.name for b in grp.bones}
        n = 0
        for name in sel:
            if name not in have:
                grp.bones.add().name = name
                n += 1
        self.report({'INFO'}, f"Added {n} bone(s) to '{grp.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_JiggleRemoveBones(_GroupOp, Operator):
    """Remove the selected pose bones from the active group"""
    bl_idname = "arantools.jiggle_remove_bones"
    bl_label = "Remove Selected"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        grp = _active_group(context.active_object)
        if grp is None:
            return {'CANCELLED'}
        sel = {pb.name for pb in (context.selected_pose_bones or [])}
        removed = 0
        for i in reversed(range(len(grp.bones))):
            if grp.bones[i].name in sel:
                grp.bones.remove(i)
                removed += 1
        if not removed and 0 <= grp.bone_index < len(grp.bones):
            # Nothing selected in the viewport: remove the highlighted list entry.
            grp.bones.remove(grp.bone_index)
            grp.bone_index = max(0, grp.bone_index - 1)
        return {'FINISHED'}


class ARANTOOLS_OT_JiggleSelectBones(_GroupOp, Operator):
    """Select the bones of the active group"""
    bl_idname = "arantools.jiggle_select_bones"
    bl_label = "Select Group Bones"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        grp = _active_group(ob)
        if grp is None:
            return {'CANCELLED'}
        names = {b.name for b in grp.bones}
        for pb in ob.pose.bones:
            _set_selected(pb, pb.name in names)
        return {'FINISHED'}


class ARANTOOLS_OT_JiggleBake(Operator):
    """Simulate jiggle on the group bones over the scene frame range and bake it
as a seamless loop. Always restarts from the original animation (no accumulation)"""
    bl_idname = "arantools.jiggle_bake"
    bl_label = "Bake Jiggle"
    bl_options = {'REGISTER', 'UNDO'}

    only_active: BoolProperty(
        name="Active Group Only",
        description="Bake just the active group instead of all groups",
        default=False)

    @classmethod
    def poll(cls, context):
        return _pose_poll(context)

    def execute(self, context):
        ob = context.active_object
        grp = _active_group(ob) if self.only_active else None
        entries = _all_group_entries(ob, grp)
        if not entries:
            self.report({'WARNING'}, "No jiggle bones - add bones to a group first.")
            return {'CANCELLED'}
        try:
            n = bake_jiggle(context, ob, entries)
        except ValueError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        self.report({'INFO'}, f"Jiggle baked on {n} bone(s), frames "
                              f"{context.scene.frame_start}-{context.scene.frame_end}.")
        return {'FINISHED'}

class ARANTOOLS_OT_RotBakeRestore(Operator):
    """Restore the original rotation animation from before the bake"""
    bl_idname = "arantools.rot_bake_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('JIGGLE', "Jiggle", ""), ('WAVE', "Wave", "")])

    @classmethod
    def poll(cls, context):
        return _pose_poll(context)

    def execute(self, context):
        ob = context.active_object
        if self.kind == 'JIGGLE':
            names = {n for n, _s in _all_group_entries(ob)}
        else:
            names = {pb.name for pb in (context.selected_pose_bones or [])}
        n = _restore_bones(ob, self.kind, names or None)
        if not n:
            self.report({'WARNING'}, "Nothing to restore for these bones.")
            return {'CANCELLED'}
        context.scene.frame_set(context.scene.frame_current)
        self.report({'INFO'}, f"Restored {n} bone(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_RotBakeCommit(Operator):
    """Accept the baked result: delete the stored original so it can't be
restored (use before hand-editing the baked keys)"""
    bl_idname = "arantools.rot_bake_commit"
    bl_label = "Keep Result"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('JIGGLE', "Jiggle", ""), ('WAVE', "Wave", "")])

    @classmethod
    def poll(cls, context):
        return _pose_poll(context)

    def execute(self, context):
        _commit_backup(context.active_object, self.kind)
        self.report({'INFO'}, "Backup removed; result kept.")
        return {'FINISHED'}


classes = [
    ARANTOOLS_JiggleBone,
    ARANTOOLS_Jiggle_Props,
    ARANTOOLS_JiggleGroup,
    ARANTOOLS_UL_JiggleGroups,
    ARANTOOLS_UL_JiggleBones,
    ARANTOOLS_OT_JiggleAddGroup,
    ARANTOOLS_OT_JiggleRemoveGroup,
    ARANTOOLS_OT_JiggleAddBones,
    ARANTOOLS_OT_JiggleRemoveBones,
    ARANTOOLS_OT_JiggleSelectBones,
    ARANTOOLS_OT_JiggleBake,
    ARANTOOLS_OT_RotBakeRestore,
    ARANTOOLS_OT_RotBakeCommit,
]


# ---------------------------------------------------------------------------
# Auto rebake: when the checkbox is on, any change of the settings re-bakes
# the keys (polled, so dragging a slider re-bakes a few times per second).
# ---------------------------------------------------------------------------

_auto_state = {'wave': None, 'jiggle': None, 'msg': ""}


def _props_sig(pg):
    out = []
    for prop in pg.bl_rna.properties:
        ident = prop.identifier
        if ident == 'rna_type':
            continue
        try:
            v = getattr(pg, ident)
        except AttributeError:
            continue
        if hasattr(v, 'bl_rna') and not isinstance(v, str):
            continue
        try:
            v = tuple(v)
        except TypeError:
            pass
        out.append(v)
    return tuple(out)


def _selected_pbs(context, ob):
    """Selected pose bones, working across Blender versions."""
    sel = context.selected_pose_bones
    if sel:
        return [pb for pb in sel if pb.id_data == ob]
    out = []
    for pb in ob.pose.bones:
        s = getattr(pb, 'select', None)
        if s is None:
            s = getattr(pb.bone, 'select', False)
        if s:
            out.append(pb)
    return out


def _set_selected(pb, state):
    if hasattr(pb, 'select'):
        pb.select = state
    elif hasattr(pb.bone, 'select'):
        pb.bone.select = state


_auto_busy = [False]


def _auto_target(ctx):
    ob = ctx.active_object
    if (ob is None or ob.type != 'ARMATURE' or ob.mode != 'POSE'
            or ob.animation_data is None or ob.animation_data.action is None):
        return None
    return ob


def _auto_jiggle(self, context):
    """Update callback of every jiggle setting / time scale: rebake right away."""
    if _auto_busy[0]:
        return
    if not context.scene.arantools_jiggle_auto:
        return
    ob = _auto_target(context)
    if ob is None:
        _auto_state['msg'] = "Auto Rebake: need an armature in Pose Mode with an action"
        return
    entries = _all_group_entries(ob)
    if not entries:
        _auto_state['msg'] = "Auto Rebake: add bones to a jiggle group"
        return
    _auto_busy[0] = True
    try:
        n = bake_jiggle(context, ob, entries)
        _auto_state['msg'] = f"Auto-rebaked jiggle on {n} bone(s)"
    except ValueError as e:
        _auto_state['msg'] = f"Auto Rebake: {e}"
    except Exception as e:
        import traceback
        traceback.print_exc()
        _auto_state['msg'] = f"Auto Rebake error: {e}"
    finally:
        _auto_busy[0] = False


def _hook_updates():
    """Attach the auto-rebake update callback to every property of the wave
    and jiggle settings (must run before the classes are registered)."""
    for cls, cb in ((ARANTOOLS_Jiggle_Props, _auto_jiggle),):
        for key, deferred in getattr(cls, '__annotations__', {}).items():
            kw = getattr(deferred, 'keywords', None)
            if kw is not None:
                kw['update'] = cb

def register():
    _hook_updates()
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_jiggle_auto = BoolProperty(
        name="Auto Rebake",
        description="Re-bake the jiggle automatically every time a setting, group "
                    "or time scale changes (always restarts from the original animation)",
        default=False, update=_auto_jiggle)
    bpy.types.Object.arantools_jiggle_groups = CollectionProperty(type=ARANTOOLS_JiggleGroup)
    bpy.types.Object.arantools_jiggle_group_index = IntProperty(default=0)


def unregister():
    for attr, owner in (('arantools_jiggle_auto', bpy.types.Scene),
                        ('arantools_jiggle_groups', bpy.types.Object),
                        ('arantools_jiggle_group_index', bpy.types.Object)):
        if hasattr(owner, attr):
            delattr(owner, attr)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
