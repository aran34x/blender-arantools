"""Prompt to Animation: NVIDIA Kimodo text-to-motion on an Auto-Rig Pro rig.

Type a prompt, press Generate, and the motion lands on the character's
Auto-Rig Pro controls as a new action.

How it works
------------
Kimodo (https://github.com/nv-tlabs/kimodo) needs PyTorch and an NVIDIA
GPU, which Blender's Python can't host. So it runs in its own Python, as
the small HTTP server in ``kimodo_backend/kimodo_server.py`` (loads the
model once, answers ``POST /generate`` with BVH text on the SOMA 77-joint
skeleton, T-pose rest). Blender only talks to it over localhost.

1. Generate sends the prompt from a background thread (the UI stays live,
   Esc cancels) and receives one BVH per sample.
2. Each BVH is imported with Blender's BVH importer (cm -> m, Y up).
3. The imported skeleton is turned to face the same way as the rig
   (shoulder line), scaled by the leg-length ratio, and moved so its hips
   sit on ``c_root_master.x``.
4. Retarget, world space: every mapped ARP control copies the world
   rotation of an empty that rides on its SOMA bone. The empty's rest
   rotation is the control's rest rotation, swung so the control points
   where the SOMA bone points in the T-pose. So an A-pose rig still gets
   a T-pose when Kimodo's skeleton is in T-pose, and every later rotation
   is passed on as a world-space delta. ``c_root_master.x`` also copies
   the hips location.
5. Visual bake: each frame the controls' evaluated pose is converted to
   local (basis) values and written as F-Curves into a new action
   (fake user), with arms and legs switched to FK. Then the helpers and,
   unless kept, the imported skeleton are deleted.

The bone map is ``_BONE_MAP``: a source joint, the ARP controls to try
(first one found wins), and the joints that give the bone's direction for
the rest-pose swing.
"""

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import bpy
from bpy.props import (BoolProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import Operator, PropertyGroup
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix, Quaternion, Vector

_SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "kimodo_backend", "kimodo_server.py")
_NS_PROC = "arantools_kimodo_server_proc"
_HELPER_TAG = "arantools_kimodo_helper"
_CNS_ROT = "KM_rot"
_CNS_LOC = "KM_loc"

# Shared between the worker threads and the UI (never touched by threads
# except through plain Python values).
_state = {
    "health": None,       # last /health answer (dict) or None
    "health_err": "",
    "checking": False,
    "job": None,          # running generation: dict
    "status": "",
}


# ============================================================================
# Bone map: SOMA 77 (Kimodo) -> Auto-Rig Pro controls
# ============================================================================
# (source joint, target candidates, source "next" joint, target "next"
#  candidates, swing to match rest direction, is root)

def _build_bone_map():
    m = [
        ("Hips", ["c_root_master.x"], None, [], False, True),
        ("Spine1", ["c_spine_01.x"], None, [], False, False),
        ("Spine2", ["c_spine_02.x"], None, [], False, False),
        ("Chest", ["c_spine_03.x"], None, [], False, False),
        ("Neck1", ["c_subneck_1.x", "c_neck_01.x"], None, [], False, False),
        ("Neck2", ["c_neck.x"], None, [], False, False),
        ("Head", ["c_head.x"], None, [], False, False),
    ]
    for S, s in (("Left", "l"), ("Right", "r")):
        m += [
            (f"{S}Shoulder", [f"c_shoulder.{s}"], f"{S}Arm", [f"c_arm_fk.{s}"], True, False),
            (f"{S}Arm", [f"c_arm_fk.{s}"], f"{S}ForeArm", [f"c_forearm_fk.{s}"], True, False),
            (f"{S}ForeArm", [f"c_forearm_fk.{s}"], f"{S}Hand", [f"c_hand_fk.{s}"], True, False),
            (f"{S}Hand", [f"c_hand_fk.{s}"], f"{S}HandMiddle2", [f"c_middle1.{s}"], True, False),
            (f"{S}HandThumb1", [f"c_thumb1.{s}"], f"{S}HandThumb2", [f"c_thumb2.{s}"], True, False),
            (f"{S}HandThumb2", [f"c_thumb2.{s}"], f"{S}HandThumb3", [f"c_thumb3.{s}"], True, False),
            (f"{S}HandThumb3", [f"c_thumb3.{s}"], f"{S}HandThumbEnd", [], True, False),
        ]
        for F in ("Index", "Middle", "Ring", "Pinky"):
            f = F.lower()
            m += [
                (f"{S}Hand{F}1", [f"c_{f}1_base.{s}"], f"{S}Hand{F}2", [f"c_{f}1.{s}"], True, False),
                (f"{S}Hand{F}2", [f"c_{f}1.{s}"], f"{S}Hand{F}3", [f"c_{f}2.{s}"], True, False),
                (f"{S}Hand{F}3", [f"c_{f}2.{s}"], f"{S}Hand{F}4", [f"c_{f}3.{s}"], True, False),
                (f"{S}Hand{F}4", [f"c_{f}3.{s}"], f"{S}Hand{F}End", [], True, False),
            ]
        m += [
            (f"{S}Leg", [f"c_thigh_fk.{s}"], f"{S}Shin", [f"c_leg_fk.{s}"], True, False),
            (f"{S}Shin", [f"c_leg_fk.{s}"], f"{S}Foot", [f"c_foot_fk.{s}"], True, False),
            (f"{S}Foot", [f"c_foot_fk.{s}"], f"{S}ToeBase", [f"c_toes_fk.{s}"], True, False),
            (f"{S}ToeBase", [f"c_toes_fk.{s}"], f"{S}ToeEnd", [], True, False),
        ]
    return m


_BONE_MAP = _build_bone_map()
_FK_SWITCH_BONES = ("c_hand_ik.l", "c_hand_ik.r", "c_foot_ik.l", "c_foot_ik.r")


def is_arp_rig(ob):
    return (ob is not None and ob.type == 'ARMATURE'
            and ob.data.bones.get("c_root_master.x") is not None)


# ============================================================================
# Settings
# ============================================================================

class ARANTOOLS_PG_KimodoPrefs(PropertyGroup):
    """Machine settings, kept in the add-on preferences."""
    python_exe: StringProperty(
        name="Kimodo Python", subtype='FILE_PATH',
        description="python.exe of the environment where Kimodo is installed "
                    "(e.g. C:/Users/you/miniconda3/envs/kimodo/python.exe). "
                    "Used by Start Server")
    server_url: StringProperty(
        name="Server", default="http://127.0.0.1:9560",
        description="Address of the Kimodo server (kimodo_server.py)")
    model: StringProperty(
        name="Model", default="kimodo-soma-rp",
        description="Kimodo model name. SOMA models only (they export BVH): "
                    "kimodo-soma-rp (best, 700 h of mocap) or kimodo-soma-seed")
    text_encoder_cpu: BoolProperty(
        name="Text Encoder on CPU", default=False,
        description="Run the Llama-3 text encoder on the CPU (TEXT_ENCODER_DEVICE=cpu). "
                    "Needed on GPUs with less than ~17 GB of VRAM: drops VRAM use "
                    "to under 3 GB, slightly slower")


class ARANTOOLS_PG_Kimodo(PropertyGroup):
    prompt: StringProperty(
        name="Prompt", default="A person walks forward and waves with the right hand.",
        description="What the character should do. Several sentences (split on '.') "
                    "play one after another")
    duration: StringProperty(
        name="Seconds", default="5",
        description="Length in seconds. One number for all sentences, or one per "
                    "sentence separated by spaces (e.g. '3 4 2')")
    num_samples: IntProperty(
        name="Variations", default=1, min=1, max=8,
        description="How many different takes to generate. Each one becomes its own "
                    "action; the first is put on the rig")
    seed: IntProperty(
        name="Seed", default=-1, min=-1,
        description="Same seed + same prompt = same motion. -1 = random every time")
    diffusion_steps: IntProperty(
        name="Steps", default=100, min=10, max=1000,
        description="Denoising steps. Fewer is faster, more is cleaner")
    postprocess: BoolProperty(
        name="Fix Foot Skate", default=True,
        description="Kimodo's post-processing that reduces foot sliding")
    target: PointerProperty(
        name="Rig", type=bpy.types.Object,
        poll=lambda self, ob: ob.type == 'ARMATURE',
        description="The Auto-Rig Pro armature that gets the motion. Empty = the "
                    "active armature")
    in_place: BoolProperty(
        name="In Place", default=False,
        description="Keep the hips over the same spot (no travel on X/Y)")
    fit_timeline: BoolProperty(
        name="Fit Timeline", default=True,
        description="Set the scene frame range to the new animation")
    keep_source: BoolProperty(
        name="Keep Kimodo Skeleton", default=False,
        description="Keep the imported SOMA skeleton (hidden) to compare with the rig")


def prefs(context=None):
    context = context or bpy.context
    addon = context.preferences.addons.get(__package__)
    return addon.preferences.kimodo if addon else None


def _target(context):
    st = context.scene.arantools_kimodo
    ob = st.target
    if ob is None and context.active_object and context.active_object.type == 'ARMATURE':
        ob = context.active_object
    return ob


# ============================================================================
# HTTP (worker threads only use plain values)
# ============================================================================

def _opener():
    # Never send localhost traffic through a system proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(url, payload=None, timeout=10.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with _opener().open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            raise RuntimeError(body.get("error") or str(exc))
        except (ValueError, UnicodeDecodeError):
            raise RuntimeError(str(exc))


def _redraw():
    try:
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    except Exception:
        pass


def _check_health_async(url):
    if _state["checking"]:
        return
    _state["checking"] = True

    def work():
        try:
            _state["health"] = _http_json(url.rstrip("/") + "/health", timeout=3.0)
            _state["health_err"] = ""
        except Exception as exc:
            _state["health"] = None
            _state["health_err"] = str(getattr(exc, "reason", exc))
        finally:
            _state["checking"] = False

    threading.Thread(target=work, daemon=True).start()


def _poll_until_ready():
    """Timer after Start Server: check every 2 s until ready, error or gone."""
    p = prefs()
    if p is None:
        return None
    _check_health_async(p.server_url)
    _redraw()
    h = _state["health"]
    proc = bpy.app.driver_namespace.get(_NS_PROC)
    if h and h.get("state") in ("ready", "error"):
        return None
    if proc is not None and proc.poll() is not None:
        _state["health_err"] = f"server exited (code {proc.returncode}), see its console"
        return None
    return 2.0


# ============================================================================
# Retarget
# ============================================================================

def _rest_head(ob, name):
    return ob.matrix_world @ ob.data.bones[name].head_local


def _rest_rot(ob, name):
    return (ob.matrix_world @ ob.data.bones[name].matrix_local).to_quaternion().normalized()


def _first(ob, names):
    for n in names:
        if ob.data.bones.get(n):
            return n
    return None


def _resolve_pairs(src, tgt):
    """[(src_bone, tgt_bone, src_next, tgt_next, align, is_root)] that exist."""
    pairs, used = [], set()
    for s, tc, sn, tnc, align, root in _BONE_MAP:
        if src.data.bones.get(s) is None:
            continue
        t = _first(tgt, tc)
        if t is None or t in used:
            continue
        used.add(t)
        sn = sn if sn and src.data.bones.get(sn) else None
        pairs.append((s, t, sn, _first(tgt, tnc), align, root))
    return pairs


def _lateral(ob, left, right):
    if ob.data.bones.get(left) and ob.data.bones.get(right):
        v = _rest_head(ob, left) - _rest_head(ob, right)
        v.z = 0.0
        if v.length > 1e-6:
            return v.normalized()
    return None


def _leg_len(ob, a, b, c):
    if all(ob.data.bones.get(n) for n in (a, b, c)):
        return ((_rest_head(ob, b) - _rest_head(ob, a)).length
                + (_rest_head(ob, c) - _rest_head(ob, b)).length)
    return None


def _fit_source(src, tgt):
    """Face, scale and place the imported skeleton on the rig (rest pose)."""
    ls = _lateral(src, "LeftArm", "RightArm") or _lateral(src, "LeftLeg", "RightLeg")
    lt = (_lateral(tgt, "c_arm_fk.l", "c_arm_fk.r")
          or _lateral(tgt, "c_thigh_fk.l", "c_thigh_fk.r"))
    rot = Matrix.Identity(4)
    if ls and lt:
        ang = math.atan2(ls.x * lt.y - ls.y * lt.x, ls.dot(lt))
        rot = Matrix.Rotation(ang, 4, 'Z')
    k = 1.0
    s_len = _leg_len(src, "LeftLeg", "LeftShin", "LeftFoot")
    t_len = _leg_len(tgt, "c_thigh_fk.l", "c_leg_fk.l", "c_foot_fk.l")
    if s_len and t_len and s_len > 1e-6:
        k = t_len / s_len
    m = rot @ Matrix.Scale(k, 4) @ src.matrix_world
    hips = m @ src.data.bones["Hips"].head_local
    src.matrix_world = Matrix.Translation(_rest_head(tgt, "c_root_master.x") - hips) @ m
    return k


def _set_select(ob, names):
    for pb in ob.pose.bones:
        sel = pb.name in names
        try:
            pb.select = sel
        except AttributeError:
            pb.bone.select = sel


def _assign_action(ob, action):
    if ob.animation_data is None:
        ob.animation_data_create()
    ob.animation_data.action = action
    if action is not None and hasattr(ob.animation_data, "action_slot"):
        slot = action.slots[0] if len(action.slots) else None
        if slot is None:
            try:
                slot = action.slots.new('OBJECT', ob.name)
            except Exception:
                slot = None
        if slot is not None:
            try:
                ob.animation_data.action_slot = slot
            except Exception:
                pass


def _new_fcurve(ob, action, path, index, group):
    ensure = getattr(action, "fcurve_ensure_for_datablock", None)
    if ensure is not None:
        return ensure(ob, path, index=index, group_name=group)
    fc = action.fcurves.find(path, index=index)
    return fc or action.fcurves.new(path, index=index, action_group=group)


def _write_curve(fc, frames, values):
    kp = fc.keyframe_points
    kp.add(len(frames))
    co = [0.0] * (2 * len(frames))
    co[0::2] = frames
    co[1::2] = values
    kp.foreach_set("co", co)
    kp.foreach_set("interpolation", [2] * len(frames))  # LINEAR (dense keys)
    fc.update()


def _bake(context, tgt, pairs, frame_start, frame_end, action_name):
    """Visual-bake the constrained controls into a new action."""
    scene = context.scene
    names = [p[1] for p in pairs]
    roots = {p[1] for p in pairs if p[5]}
    # parents first, so convert_space sees the parent's final pose
    order = [pb for pb in tgt.pose.bones if pb.name in names]
    order.sort(key=lambda pb: len(pb.parent_recursive))
    samples = {pb.name: [] for pb in order}
    prev = {}
    frames = list(range(int(frame_start), int(frame_end) + 1))
    for f in frames:
        scene.frame_set(f)
        for pb in order:
            m = tgt.convert_space(pose_bone=pb, matrix=pb.matrix,
                                  from_space='POSE', to_space='LOCAL')
            loc, q, _sc = m.decompose()
            mode = pb.rotation_mode
            if mode == 'QUATERNION':
                p = prev.get(pb.name)
                if p is not None and p.dot(q) < 0.0:
                    q.negate()
                prev[pb.name] = q.copy()
                rot = tuple(q)
            elif mode == 'AXIS_ANGLE':
                axis, ang = q.to_axis_angle()
                rot = (ang, axis.x, axis.y, axis.z)
            else:
                p = prev.get(pb.name)
                e = q.to_euler(mode, p) if p is not None else q.to_euler(mode)
                prev[pb.name] = e.copy()
                rot = tuple(e)
            samples[pb.name].append((tuple(loc), rot))

    # constraints off before writing (the curves now carry the motion)
    for pb in order:
        for cname in (_CNS_ROT, _CNS_LOC):
            c = pb.constraints.get(cname)
            if c:
                pb.constraints.remove(c)

    action = bpy.data.actions.new(action_name)
    action.use_fake_user = True
    _assign_action(tgt, action)
    for pb in order:
        data = samples[pb.name]
        base = f'pose.bones["{bpy.utils.escape_identifier(pb.name)}"]'
        if pb.name in roots:
            for i in range(3):
                fc = _new_fcurve(tgt, action, base + ".location", i, pb.name)
                _write_curve(fc, frames, [d[0][i] for d in data])
        mode = pb.rotation_mode
        prop = {"QUATERNION": "rotation_quaternion",
                "AXIS_ANGLE": "rotation_axis_angle"}.get(mode, "rotation_euler")
        n = 4 if mode in ("QUATERNION", "AXIS_ANGLE") else 3
        for i in range(n):
            fc = _new_fcurve(tgt, action, f"{base}.{prop}", i, pb.name)
            _write_curve(fc, frames, [d[1][i] for d in data])
    # arms and legs in FK for the whole clip
    for bn in _FK_SWITCH_BONES:
        pb = tgt.pose.bones.get(bn)
        if pb is not None and "ik_fk_switch" in pb.keys():
            path = f'pose.bones["{bn}"]["ik_fk_switch"]'
            fc = _new_fcurve(tgt, action, path, 0, bn)
            _write_curve(fc, [frames[0]], [1.0])
    return action


def retarget_bvh(context, filepath, tgt, action_name, in_place=False, keep_source=False):
    """Import one Kimodo (SOMA) BVH and bake it onto the ARP rig `tgt`.
    Returns (action, info string)."""
    if not is_arp_rig(tgt):
        raise RuntimeError("The rig must be an Auto-Rig Pro armature (no c_root_master.x)")
    if not hasattr(bpy.ops.import_anim, "bvh"):
        raise RuntimeError("Blender's BVH importer is off: enable it in "
                           "Preferences > Add-ons (Import-Export: BVH)")
    scene = context.scene
    view_layer = context.view_layer
    if context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    prev_active = view_layer.objects.active
    prev_sel = [o for o in context.selected_objects]
    frame_now = scene.frame_current

    before = set(bpy.data.objects)
    bpy.ops.import_anim.bvh(
        filepath=filepath, target='ARMATURE', global_scale=0.01,
        frame_start=scene.frame_start, use_fps_scale=True,
        update_scene_fps=False, update_scene_duration=False,
        use_cyclic=False, rotate_mode='NATIVE', axis_forward='-Z', axis_up='Y')
    new = [o for o in bpy.data.objects if o not in before and o.type == 'ARMATURE']
    if not new:
        raise RuntimeError("BVH import made no armature")
    src = new[0]
    src.name = "KM_" + action_name
    src_action = src.animation_data.action if src.animation_data else None
    if src_action is None or src.data.bones.get("Hips") is None:
        raise RuntimeError("This BVH is not a Kimodo SOMA skeleton (no Hips / no motion)")
    f0, f1 = (int(round(v)) for v in src_action.frame_range)

    helpers = []
    helper_of = {}   # target control -> helper empty
    nla_muted = []
    try:
        k = _fit_source(src, tgt)
        pairs = _resolve_pairs(src, tgt)
        if not any(p[5] for p in pairs):
            raise RuntimeError("Could not map the hips to c_root_master.x")

        # --- rest-pose setup --------------------------------------------
        src.data.pose_position = 'REST'
        view_layer.update()
        coll = scene.collection
        for s, t, sn, tn, align, root in pairs:
            t_rot = _rest_rot(tgt, t)
            swing = Quaternion()
            if align and sn:
                ds = _rest_head(src, sn) - _rest_head(src, s)
                if tn:
                    dt = _rest_head(tgt, tn) - _rest_head(tgt, t)
                else:
                    b = tgt.data.bones[t]
                    dt = tgt.matrix_world.to_3x3() @ (b.tail_local - b.head_local)
                if ds.length > 1e-6 and dt.length > 1e-6:
                    swing = ds.normalized().rotation_difference(dt.normalized())
            e = bpy.data.objects.new(f"KM_{t}", None)
            e[_HELPER_TAG] = True
            e.empty_display_size = 0.02
            coll.objects.link(e)
            e.parent = src
            e.parent_type = 'BONE'
            e.parent_bone = s
            helpers.append(e)
            loc = _rest_head(tgt, t) if root else _rest_head(src, s)
            helper_of[t] = (e, Matrix.LocRotScale(
                loc, swing.inverted() @ t_rot, Vector((1, 1, 1))))
        view_layer.update()
        for e, mw in helper_of.values():
            e.matrix_world = mw
        src.data.pose_position = 'POSE'

        # --- clean rig state ----------------------------------------------
        ad = tgt.animation_data or tgt.animation_data_create()
        old = ad.action
        if old is not None:
            old.use_fake_user = True
        _assign_action(tgt, None)
        for tr in ad.nla_tracks:
            if not tr.mute:
                tr.mute = True
                nla_muted.append(tr)
        for pb in tgt.pose.bones:
            pb.location = (0, 0, 0)
            pb.rotation_quaternion = (1, 0, 0, 0)
            pb.rotation_euler = (0, 0, 0)
            pb.scale = (1, 1, 1)
        for bn in _FK_SWITCH_BONES:
            pb = tgt.pose.bones.get(bn)
            if pb is not None and "ik_fk_switch" in pb.keys():
                pb["ik_fk_switch"] = 1.0

        # --- constraints ----------------------------------------------------
        for s, t, sn, tn, align, root in pairs:
            pb = tgt.pose.bones[t]
            e = helper_of[t][0]
            c = pb.constraints.new('COPY_ROTATION')
            c.name = _CNS_ROT
            c.target = e
            c.owner_space = c.target_space = 'WORLD'
            if root:
                c = pb.constraints.new('COPY_LOCATION')
                c.name = _CNS_LOC
                c.target = e
                c.owner_space = c.target_space = 'WORLD'
                if in_place:
                    c.use_x = c.use_y = False
                    c.use_offset = False

        action = _bake(context, tgt, pairs, f0, f1, action_name)
        info = (f"{len(pairs)} controls, frames {f0}-{f1}, scale {k:.3f}")
        return action, info
    finally:
        # never leave our constraints or helpers behind
        for pb in tgt.pose.bones:
            for cname in (_CNS_ROT, _CNS_LOC):
                c = pb.constraints.get(cname)
                if c:
                    pb.constraints.remove(c)
        for e in helpers:
            bpy.data.objects.remove(e, do_unlink=True)
        for tr in nla_muted:
            tr.mute = False
        if keep_source:
            src.hide_set(True)
            src.hide_render = True
        else:
            arm = src.data
            bpy.data.objects.remove(src, do_unlink=True)
            if arm.users == 0:
                bpy.data.armatures.remove(arm)
            if src_action is not None and src_action.users == 0:
                bpy.data.actions.remove(src_action)
        for o in context.selected_objects:
            o.select_set(False)
        for o in prev_sel:
            try:
                o.select_set(True)
            except (ReferenceError, RuntimeError):
                pass
        try:
            view_layer.objects.active = prev_active
        except (ReferenceError, RuntimeError):
            view_layer.objects.active = tgt
        scene.frame_set(frame_now)


def _action_name(prompt, i, n):
    words = "".join(ch if ch.isalnum() or ch == " " else " " for ch in prompt).split()
    base = "KM_" + "_".join(w.capitalize() for w in words[:5]) if words else "KM_Motion"
    return f"{base}_{i + 1:02d}" if n > 1 else base


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_KimodoGenerate(Operator):
    """Send the prompt to the Kimodo server and put the motion on the Auto-Rig Pro rig as a new action. Runs in the background (Esc cancels)"""
    bl_idname = "arantools.kimodo_generate"
    bl_label = "Generate Motion"
    bl_options = {'REGISTER', 'UNDO'}

    _timer = None

    @classmethod
    def poll(cls, context):
        return _state["job"] is None and is_arp_rig(_target(context))

    def invoke(self, context, event):
        st = context.scene.arantools_kimodo
        p = prefs(context)
        if not st.prompt.strip():
            self.report({'ERROR'}, "Type a prompt first")
            return {'CANCELLED'}
        payload = {
            "prompt": st.prompt.strip(),
            "duration": st.duration.strip() or "5",
            "num_samples": st.num_samples,
            "seed": st.seed if st.seed >= 0 else None,
            "diffusion_steps": st.diffusion_steps,
            "postprocess": st.postprocess,
        }
        job = {"done": False, "result": None, "error": "", "cancel": False,
               "t0": time.monotonic(), "target": _target(context).name}
        _state["job"] = job
        _state["status"] = "Generating..."
        url = p.server_url.rstrip("/") + "/generate"

        def work():
            try:
                job["result"] = _http_json(url, payload, timeout=1800.0)
            except Exception as exc:
                reason = getattr(exc, "reason", None)
                job["error"] = (f"Kimodo server not reachable at {p.server_url} ({reason})"
                                if reason is not None else str(exc))
            finally:
                job["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self._timer = context.window_manager.event_timer_add(0.25, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        job = _state["job"]
        if event.type == 'ESC' and event.value == 'PRESS':
            self._finish(context)
            _state["status"] = "Cancelled (the server may still finish this one)"
            self.report({'WARNING'}, "Kimodo generation cancelled")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        if not job["done"]:
            _state["status"] = f"Generating... {time.monotonic() - job['t0']:.0f} s"
            _redraw()
            return {'PASS_THROUGH'}
        self._finish(context)
        if job["error"] or not (job["result"] or {}).get("ok"):
            msg = job["error"] or (job["result"] or {}).get("error", "unknown error")
            _state["status"] = "Failed: " + msg
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        ok, msg = apply_result(context, job)
        _state["status"] = ("" if ok else "Failed: ") + msg
        self.report({'INFO'} if ok else {'ERROR'}, msg)
        return {'FINISHED'} if ok else {'CANCELLED'}

    def _finish(self, context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        _state["job"] = None
        _redraw()


def _fit_timeline(context, action, on):
    if on and action is not None:
        f0, f1 = action.frame_range
        context.scene.frame_start = int(f0)
        context.scene.frame_end = int(f1)
        context.scene.frame_set(int(f0))


def apply_result(context, job):
    """Main thread: write the returned BVHs and retarget each onto the rig.
    Returns (ok, message)."""
    st = context.scene.arantools_kimodo
    tgt = bpy.data.objects.get(job["target"])
    res = job["result"]
    bvhs = res.get("bvh") or []
    if tgt is None or not bvhs:
        return False, "no rig or no motion returned"
    folder = os.path.join(tempfile.gettempdir(), "arantools_kimodo")
    os.makedirs(folder, exist_ok=True)
    first, info = None, ""
    try:
        for i, text in enumerate(bvhs):
            name = _action_name(st.prompt, i, len(bvhs))
            path = os.path.join(folder, f"{name}_{int(time.time())}.bvh")
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            act, info = retarget_bvh(context, path, tgt, name,
                                     in_place=st.in_place, keep_source=st.keep_source)
            first = first or act
    except Exception as exc:
        return False, str(exc)
    _assign_action(tgt, first)
    _fit_timeline(context, first, st.fit_timeline)
    msg = (f"Done in {res.get('seconds', 0):.0f} s: {first.name}"
           + (f" (+{len(bvhs) - 1} more)" if len(bvhs) > 1 else "") + f". {info}")
    return True, msg


class ARANTOOLS_OT_KimodoRetargetFile(Operator, ImportHelper):
    """Put a BVH made by Kimodo (CLI with --bvh, or the Kimodo demo's export) on the Auto-Rig Pro rig, the same way Generate does"""
    bl_idname = "arantools.kimodo_retarget_file"
    bl_label = "Retarget Kimodo BVH"
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".bvh"
    filter_glob: StringProperty(default="*.bvh", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return is_arp_rig(_target(context))

    def execute(self, context):
        st = context.scene.arantools_kimodo
        tgt = _target(context)
        name = "KM_" + os.path.splitext(os.path.basename(self.filepath))[0]
        try:
            act, info = retarget_bvh(context, self.filepath, tgt, name,
                                     in_place=st.in_place, keep_source=st.keep_source)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _assign_action(tgt, act)
        _fit_timeline(context, act, st.fit_timeline)
        _state["status"] = f"Retargeted {act.name}. {info}"
        self.report({'INFO'}, _state["status"])
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoStartServer(Operator):
    """Start the Kimodo server with the Kimodo Python set below, in its own console window (the first start downloads the models and takes a while)"""
    bl_idname = "arantools.kimodo_start_server"
    bl_label = "Start Server"

    def execute(self, context):
        p = prefs(context)
        exe = bpy.path.abspath(p.python_exe) if p.python_exe else ""
        if not exe or not os.path.isfile(exe):
            self.report({'ERROR'}, "Set Kimodo Python to the python.exe of your Kimodo environment")
            return {'CANCELLED'}
        proc = bpy.app.driver_namespace.get(_NS_PROC)
        if proc is not None and proc.poll() is None:
            self.report({'INFO'}, "The Kimodo server is already running")
            return {'FINISHED'}
        port = p.server_url.rsplit(":", 1)[-1].strip("/")
        env = dict(os.environ)
        if p.text_encoder_cpu:
            env["TEXT_ENCODER_DEVICE"] = "cpu"
        args = [exe, _SERVER_SCRIPT, "--model", p.model or "kimodo-soma-rp"]
        if port.isdigit():
            args += ["--port", port]
        kw = {}
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        try:
            proc = subprocess.Popen(args, env=env, **kw)
        except OSError as exc:
            self.report({'ERROR'}, f"Could not start the server: {exc}")
            return {'CANCELLED'}
        bpy.app.driver_namespace[_NS_PROC] = proc
        _state["health"] = None
        _state["health_err"] = "starting..."
        bpy.app.timers.register(_poll_until_ready, first_interval=2.0)
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoStopServer(Operator):
    """Stop the Kimodo server started from here (frees the GPU memory)"""
    bl_idname = "arantools.kimodo_stop_server"
    bl_label = "Stop Server"

    @classmethod
    def poll(cls, context):
        proc = bpy.app.driver_namespace.get(_NS_PROC)
        return proc is not None and proc.poll() is None

    def execute(self, context):
        proc = bpy.app.driver_namespace.get(_NS_PROC)
        proc.terminate()
        bpy.app.driver_namespace.pop(_NS_PROC, None)
        _state["health"] = None
        _state["health_err"] = "stopped"
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoCheckServer(Operator):
    """Ask the Kimodo server whether it is up and its model loaded"""
    bl_idname = "arantools.kimodo_check_server"
    bl_label = "Check Server"

    def execute(self, context):
        _check_health_async(prefs(context).server_url)
        bpy.app.timers.register(lambda: (_redraw(), None)[1], first_interval=3.5)
        return {'FINISHED'}


# ============================================================================
# UI
# ============================================================================

def draw_prefs(layout, p):
    col = layout.column()
    col.label(text="Prompt to Animation (NVIDIA Kimodo)", icon='ARMATURE_DATA')
    col.prop(p, "python_exe")
    col.prop(p, "server_url")
    col.prop(p, "model")
    col.prop(p, "text_encoder_cpu")


def _server_line(layout):
    h = _state["health"]
    row = layout.row(align=True)
    if h is None:
        err = _state["health_err"]
        row.label(text="Server: offline" + (f" ({err})" if err else ""), icon='CANCEL')
    elif h.get("state") == "ready":
        dev = " (CPU! slow)" if h.get("device") == "cpu" else ""
        row.label(text=f"Server: ready, {h.get('model', '')}{dev}", icon='CHECKMARK')
    elif h.get("state") == "loading":
        row.label(text="Server: loading the model...", icon='TIME')
    else:
        row.label(text="Server error: " + h.get("error", ""), icon='ERROR')
    row.operator(ARANTOOLS_OT_KimodoCheckServer.bl_idname, text="", icon='FILE_REFRESH')


def draw_inline(layout, context):
    st = context.scene.arantools_kimodo
    p = prefs(context)

    box = layout.box()
    _server_line(box)
    if p is not None:
        col = box.column(align=True)
        col.prop(p, "python_exe", text="Python")
        col.prop(p, "server_url")
        row = box.row(align=True)
        row.prop(p, "text_encoder_cpu", text="Encoder on CPU")
        row = box.row(align=True)
        row.operator(ARANTOOLS_OT_KimodoStartServer.bl_idname, icon='PLAY')
        row.operator(ARANTOOLS_OT_KimodoStopServer.bl_idname, icon='PAUSE', text="Stop")

    col = layout.column(align=True)
    col.prop(st, "target")
    tgt = _target(context)
    if tgt is None:
        col.label(text="Pick the Auto-Rig Pro armature", icon='INFO')
    elif not is_arp_rig(tgt):
        col.label(text=f"{tgt.name} is not an Auto-Rig Pro rig", icon='ERROR')

    layout.prop(st, "prompt", text="")
    row = layout.row(align=True)
    row.prop(st, "duration")
    row.prop(st, "num_samples")
    row = layout.row(align=True)
    row.prop(st, "seed")
    row.prop(st, "diffusion_steps")
    row = layout.row(align=True)
    row.prop(st, "postprocess", toggle=True)
    row.prop(st, "in_place", toggle=True)
    row = layout.row(align=True)
    row.prop(st, "fit_timeline", toggle=True)
    row.prop(st, "keep_source", toggle=True, text="Keep Skeleton")

    row = layout.row(align=True)
    row.scale_y = 1.5
    busy = _state["job"] is not None
    row.operator(ARANTOOLS_OT_KimodoGenerate.bl_idname, icon='PLAY',
                 text="Generating... (Esc cancels)" if busy else "Generate Motion")
    layout.operator(ARANTOOLS_OT_KimodoRetargetFile.bl_idname, icon='IMPORT',
                    text="Retarget a Kimodo BVH...")
    if _state["status"]:
        layout.label(text=_state["status"], icon='INFO')


classes = [
    ARANTOOLS_PG_KimodoPrefs,
    ARANTOOLS_PG_Kimodo,
    ARANTOOLS_OT_KimodoGenerate,
    ARANTOOLS_OT_KimodoRetargetFile,
    ARANTOOLS_OT_KimodoStartServer,
    ARANTOOLS_OT_KimodoStopServer,
    ARANTOOLS_OT_KimodoCheckServer,
]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_kimodo = PointerProperty(type=ARANTOOLS_PG_Kimodo)


def unregister():
    if hasattr(bpy.types.Scene, "arantools_kimodo"):
        del bpy.types.Scene.arantools_kimodo
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
