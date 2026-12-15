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

import atexit

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import Operator, PropertyGroup
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix, Quaternion, Vector

from . import kimodo_setup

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
            # feet: no direction match. Kimodo's rest foot is flat on the
            # ground like ARP's, but the ankle->toe line slopes differently
            # (matching it tilted the foot toe-up on high-ankle rigs)
            (f"{S}Foot", [f"c_foot_fk.{s}"], f"{S}ToeBase", [f"c_toes_fk.{s}"], False, False),
            (f"{S}ToeBase", [f"c_toes_fk.{s}"], f"{S}ToeEnd", [], False, False),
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

_DRIVE_ITEMS = []  # keep the strings alive (Blender enum callback rule)


# what the exit handler needs, cached while Blender is alive
_exit_cfg = {"keep": True, "proc": None}


def _keep_loaded_changed(self, context):
    _exit_cfg["keep"] = bool(self.keep_loaded)


def _drive_items():
    items = []
    for d, free, total in kimodo_setup.list_drives():
        label = d.rstrip("\\/") or d
        warn = "  - not enough" if free < kimodo_setup.NEED_FREE_GB else ""
        items.append((d, f"{label}   {free:.0f} GB free{warn}",
                      f"{label}: {free:.0f} GB free of {total:.0f} GB"))
    if not items:
        items = [("", "No drive found", "")]
    _DRIVE_ITEMS[:] = items
    return _DRIVE_ITEMS


class ARANTOOLS_PG_KimodoPrefs(PropertyGroup):
    """Machine settings, kept in the add-on preferences."""
    python_exe: StringProperty(
        name="Kimodo Python", subtype='FILE_PATH',
        description="Only if you installed Kimodo yourself: the python.exe of that "
                    "environment. Empty = the one Install Kimodo made")
    server_url: StringProperty(
        name="Server", default="http://127.0.0.1:9560",
        description="Address of the Kimodo server (kimodo_server.py)")
    model: StringProperty(
        name="Model", default="kimodo-soma-rp",
        description="Kimodo model name. SOMA models only (they export BVH): "
                    "kimodo-soma-rp (best, 700 h of mocap) or kimodo-soma-seed")
    keep_loaded: BoolProperty(
        name="Keep Kimodo Loaded", default=True, update=_keep_loaded_changed,
        description="Leave Kimodo running when Blender closes, so the next Blender "
                    "connects to it at once instead of loading again for 5-10 min. "
                    "It holds memory until you press Stop, restart the PC, or it "
                    "has been unused for the hours below")
    idle_hours: FloatProperty(
        name="Unload After (hours unused)", default=4.0, min=0.0, max=72.0,
        description="Kimodo quits by itself after this many hours without a Generate, "
                    "to free the memory. 0 = never")
    install_drive: EnumProperty(
        name="Install On", items=lambda self, ctx: _drive_items(),
        description="The drive Kimodo is installed on (about 30 GB). It makes its "
                    "own folder there: AranTools\\Kimodo")
    text_encoder: EnumProperty(
        name="Text Encoder", default='AUTO',
        items=(('AUTO', "Auto", "Graphics card if it has 17 GB of memory or more, "
                                "otherwise the processor (checked by Install Kimodo)"),
               ('GPU', "Graphics Card", "Fastest, needs ~17 GB of graphics memory"),
               ('CPU', "Processor", "Runs the Llama 3 text encoder on the processor: "
                                    "graphics memory use drops under 3 GB, a bit slower")),
        description="Where the Llama 3 text encoder runs (TEXT_ENCODER_DEVICE)")


class ARANTOOLS_PG_KimodoTake(PropertyGroup):
    use_keys: BoolProperty()
    label: StringProperty()
    prompt: StringProperty()
    path: StringProperty(subtype='FILE_PATH')


_live = {"rig": "", "t": 0.0}


def _spread_reapply():
    """Debounced: the spread sliders stopped moving, put the take on again."""
    wait = 0.3 - (time.time() - _live["t"])
    if wait > 0:
        return wait
    if _state["job"] is not None:
        return 0.5
    try:
        rig = bpy.data.objects.get(_live["rig"])
        wm = bpy.context.window_manager
        win = wm.windows[0] if wm and len(wm.windows) else None
        for scene in ([win.scene] if win else list(bpy.data.scenes)):
            st = scene.arantools_kimodo
            if rig is None or not (0 <= st.active_take < len(st.takes)):
                continue
            if win is not None:
                with bpy.context.temp_override(window=win, scene=scene):
                    ok, msg = apply_take(bpy.context, st.active_take, rig)
            else:
                ok, msg = apply_take(bpy.context, st.active_take, rig)
            _state["status"] = msg if not ok else "Spread updated"
            break
    except Exception as exc:
        _state["status"] = f"Spread update failed: {exc}"
    _redraw()
    return None


def _spread_changed(self, context):
    _live["rig"] = self.id_data.name if self.id_data else ""
    _live["t"] = time.time()
    if not bpy.app.timers.is_registered(_spread_reapply):
        bpy.app.timers.register(_spread_reapply, first_interval=0.3)


def apply_show(ob, show):
    """AI: only the take (the artist's action muted, kept as it is);
    MINE: the artist's keys win where they key; MIX: their keys added on top."""
    ad = ob.animation_data if ob is not None else None
    if ad is None:
        return
    ad.action_influence = 0.0 if show == 'AI' else 1.0
    ad.action_blend_type = 'COMBINE' if show == 'MIX' else 'REPLACE'


def _show_changed(self, context):
    apply_show(self.id_data, self.show)


class ARANTOOLS_PG_KimodoFit(PropertyGroup):
    """Per character (stored on the rig): how the motion is fitted to it."""
    arm_spread: FloatProperty(
        name="Arm Spread", subtype='ANGLE', default=0.0,
        min=math.radians(-30), max=math.radians(45), step=100, update=_spread_changed,
        description="Turn the arms outward (or inward when negative), for wide "
                    "characters whose arms go into the body. Updates the motion live. "
                    "Saved on this rig")
    leg_spread: FloatProperty(
        name="Leg Spread", subtype='ANGLE', default=0.0,
        min=math.radians(-20), max=math.radians(30), step=100, update=_spread_changed,
        description="Turn the legs outward (or inward when negative). The feet "
                    "stay flat. Updates the motion live. Saved on this rig")


    show: EnumProperty(
        name="Show",
        items=(('AI', "AI Take", "Only the chosen take. Your own keys are kept, just "
                                 "not shown"),
               ('MINE', "My Keys", "Your own keys (the take plays only where you have "
                                   "no keys)"),
               ('MIX', "Take + My Keys", "Your keys added on top of the take, as "
                                          "tweaks")),
        default='AI', update=_show_changed,
        description="What plays on the rig: the AI take, your own keys, or both")


class ARANTOOLS_PG_Kimodo(PropertyGroup):
    takes: CollectionProperty(type=ARANTOOLS_PG_KimodoTake)
    active_take: IntProperty(default=-1)
    prompt: StringProperty(
        name="Prompt", default="A person walks forward and waves with the right hand.",
        description="What the character should do. Several sentences (split on '.') "
                    "play one after another; the timeline length is shared by them")
    duration: StringProperty(
        name="Seconds", default="5",
        description="How long the first line lasts, in seconds")
    num_samples: IntProperty(
        name="Variations", default=1, min=1, max=8,
        description="How many different takes to generate. They are kept in the "
                    "panel's Takes list: click one to put it on the rig")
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
        description="Make the scene's frame range long enough for the new motion")
    keep_source: BoolProperty(
        name="Keep Kimodo Skeleton", default=False,
        description="Keep the imported SOMA skeleton (hidden) to compare with the rig")
    show_advanced: BoolProperty(name="More", default=False)
    use_keys: BoolProperty(
        name="Use My Keys", default=False,
        description="Kimodo hits the poses you keyed (on the frames you keyed them) "
                    "and fills in the motion between them. Your finger keys are "
                    "kept on the take")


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
        _state["health_err"] = f"stopped with an error (code {proc.returncode}), see the server log"
        return None
    return 2.0


def python_exe(p):
    """The Kimodo Python to use: the one set by hand, else the installed one."""
    if p is not None and p.python_exe:
        exe = bpy.path.abspath(p.python_exe)
        if os.path.isfile(exe):
            return exe
    ready = kimodo_setup.read_ready()
    if ready and os.path.isfile(ready.get("python", "")):
        return ready["python"]
    return ""


def encoder_on_cpu(p):
    if p.text_encoder != 'AUTO':
        return p.text_encoder == 'CPU'
    ready = kimodo_setup.read_ready() or {}
    if "text_encoder_cpu" in ready:
        return bool(ready["text_encoder_cpu"])
    return False


def server_running():
    proc = bpy.app.driver_namespace.get(_NS_PROC)
    return proc is not None and proc.poll() is None


def start_server(p):
    """Start kimodo_server.py hidden, output in server_log.txt. Returns an
    error message or ''."""
    if server_running():
        return ""
    exe = python_exe(p)
    if not exe:
        return "Kimodo isn't installed yet: press Install Kimodo"
    port = p.server_url.rsplit(":", 1)[-1].strip("/")
    env = dict(os.environ)
    if encoder_on_cpu(p):
        env["TEXT_ENCODER_DEVICE"] = "cpu"
    env["PYTHONUNBUFFERED"] = "1"
    if not p.python_exe:  # our install: its models and token are on the chosen drive
        env.update(kimodo_setup.hf_env())
    args = [exe, _SERVER_SCRIPT, "--model", p.model or "kimodo-soma-rp",
            "--idle-hours", f"{p.idle_hours:g}"]
    if port.isdigit():
        args += ["--port", port]
    kw = {}
    if sys.platform == "win32":
        # own process group, out of Blender's job, so it can outlive Blender
        kw["creationflags"] = (subprocess.CREATE_NO_WINDOW
                               | subprocess.CREATE_NEW_PROCESS_GROUP
                               | 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    else:
        kw["start_new_session"] = True
    try:
        os.makedirs(kimodo_setup.install_dir(), exist_ok=True)
        log = open(kimodo_setup.server_log_path(), "w", encoding="utf-8")
        try:
            proc = subprocess.Popen(args, env=env, stdout=log, stderr=subprocess.STDOUT, **kw)
        except OSError:
            if sys.platform != "win32":
                raise
            kw["creationflags"] &= ~0x01000000  # job doesn't allow breakaway
            proc = subprocess.Popen(args, env=env, stdout=log, stderr=subprocess.STDOUT, **kw)
    except OSError as exc:
        return f"Could not start the Kimodo server: {exc}"
    bpy.app.driver_namespace[_NS_PROC] = proc
    _exit_cfg["proc"] = proc
    _exit_cfg["keep"] = bool(p.keep_loaded)
    _state["health"] = None
    _state["health_err"] = "starting..."
    if not bpy.app.timers.is_registered(_poll_until_ready):
        bpy.app.timers.register(_poll_until_ready, first_interval=2.0)
    return ""


@atexit.register
def _stop_server_at_exit():
    # Blender closing: stop Kimodo only if it shouldn't stay loaded. No bpy
    # here: at this point Blender has freed its data, touching it crashes
    try:
        if _exit_cfg["keep"]:
            return
        proc = _exit_cfg["proc"]
        if proc is not None and proc.poll() is None:
            proc.terminate()
    except Exception:
        pass


def _server_up():
    h = _state["health"]
    return bool(h and h.get("state") in ("ready", "loading"))


def _startup_check():
    """Blender just started: is a Kimodo from a previous session still up?"""
    p = prefs()
    if p is not None:
        _exit_cfg["keep"] = bool(p.keep_loaded)
        _exit_cfg["proc"] = bpy.app.driver_namespace.get(_NS_PROC)
    if p is not None and python_exe(p):
        _check_health_async(p.server_url)
        bpy.app.timers.register(lambda: (_redraw(), None)[1], first_interval=3.0)
    return None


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
    """Replace the keys of `fc` inside [first, last frame] with the new
    ones; keys outside that range are kept (writing into the artist's
    own action)."""
    kp = fc.keyframe_points
    lo, hi = frames[0] - 0.5, frames[-1] + 0.5
    for k in reversed(list(kp)):
        if lo <= k.co.x <= hi:
            kp.remove(k, fast=True)
    start = len(kp)
    kp.add(len(frames))
    for k, f, v in zip(list(kp)[start:], frames, values):
        k.co = (f, v)
        k.interpolation = 'LINEAR'  # dense keys
    fc.update()


# ============================================================================
# Kimodo layer: the generated motion lives in a hidden action (name starts
# with '.', so Blender leaves it out of the action lists) on an NLA track
# under the artist's own action. Their keys and IK/FK settings stay theirs.
# ============================================================================

LAYER_TRACK = "Kimodo"
SERVER_FEATURES = ("keyframes",)  # what this add-on needs from kimodo_server.py


def layer_name(tgt, action=None):
    base = action.name if action is not None else tgt.name
    return (".KM_" + base)[:63]


def _new_layer_action(tgt, own):
    """A fresh hidden action for the motion under `own` (the old one goes)."""
    name = layer_name(tgt, own)
    old = bpy.data.actions.get(name)
    if old is not None:
        bpy.data.actions.remove(old)
    act = bpy.data.actions.new(name)
    act.use_fake_user = True
    return act


def set_layer(tgt, act):
    """Put `act` on the rig's Kimodo NLA track (one strip), or clear it."""
    ad = tgt.animation_data or tgt.animation_data_create()
    tr = ad.nla_tracks.get(LAYER_TRACK)
    if tr is None:
        if act is None:
            return
        tr = ad.nla_tracks.new()
        tr.name = LAYER_TRACK
    for strip in list(tr.strips):
        tr.strips.remove(strip)
    tr.mute = act is None
    if act is None:
        return
    strip = tr.strips.new(act.name, int(act.frame_range[0]), act)
    if hasattr(strip, "action_slot") and len(act.slots):
        try:
            strip.action_slot = act.slots[0]
        except Exception:
            pass
    strip.blend_type = 'REPLACE'
    strip.extrapolation = 'HOLD'


def _watch_layers():
    """The artist switched actions: show the Kimodo layer made for that
    action (or none)."""
    try:
        for ob in bpy.data.objects:
            ad = ob.animation_data if ob.type == 'ARMATURE' else None
            tr = ad.nla_tracks.get(LAYER_TRACK) if ad is not None else None
            if tr is None:
                continue
            want = bpy.data.actions.get(layer_name(ob, ad.action))
            cur = tr.strips[0].action if len(tr.strips) else None
            if want is not cur:
                set_layer(ob, want)
                fit = getattr(ob, "arantools_kimodo_fit", None)
                if want is None and fit is not None and fit.show == 'AI':
                    fit.show = 'MINE'  # no take for this action: show its keys
    except Exception:
        pass
    return 0.5


def _spread_setup(tgt, names):
    """Arm / Leg Spread of this rig: {control: angle} for the limbs to
    swing outward, and the feet that keep their world rotation (flat)."""
    fit = getattr(tgt, "arantools_kimodo_fit", None)
    spread, keep = {}, set()
    if fit is None:
        return spread, keep
    for side in ("l", "r"):
        for bn, ang in ((f"c_arm_fk.{side}", fit.arm_spread),
                        (f"c_thigh_fk.{side}", fit.leg_spread)):
            b = tgt.data.bones.get(bn)
            if b is None or bn not in names or abs(ang) < 1e-6:
                continue
            # ARP: left side is +X, the character faces -Y. Rotating about
            # +Y moves a hanging limb toward -X, so the left side turns by -ang
            spread[bn] = -ang if b.head_local.x > 0 else ang
        if abs(fit.leg_spread) > 1e-6:
            keep.add(f"c_foot_fk.{side}")
    return spread, keep


def _local_with_spread(tgt, pb, spread, keep_world, moved):
    """pb's LOCAL matrix at this frame, with the spread rotations added.
    `moved` collects, parents first, the rigid transform each bone got."""
    mat = pb.matrix.copy()
    par = pb.parent
    pg = None   # transform the parent chain got
    if par is not None:
        for a in [par] + list(par.parent_recursive):
            if a.name in moved:
                pg = moved[a.name]
                break
    g = pg
    if pb.name in spread:
        r = Matrix.Rotation(spread[pb.name], 4, 'Y')
        if par is not None:  # "outward" in the parent's current frame
            d = (par.matrix.to_quaternion()
                 @ par.bone.matrix_local.to_quaternion().inverted()).to_matrix().to_4x4()
            r = d @ r @ d.inverted()
        h = mat.translation
        own = Matrix.Translation(h) @ r @ Matrix.Translation(-h)
        g = own if pg is None else own @ pg
    elif pb.name in keep_world:
        g = Matrix.Identity(4) if pg is not None else None
    if g is not None:
        moved[pb.name] = g
    world = (g if (g is not None and pb.name not in keep_world) else Matrix.Identity(4)) @ mat
    if pg is None:
        return tgt.convert_space(pose_bone=pb, matrix=world,
                                 from_space='POSE', to_space='LOCAL')
    pw = pg @ par.matrix
    rel = par.bone.matrix_local.inverted() @ pb.bone.matrix_local
    return (pw @ rel).inverted() @ world


def _bake(context, tgt, pairs, frame_start, frame_end, action_name, into=None):
    """Visual-bake the constrained controls into a new action."""
    scene = context.scene
    names = [p[1] for p in pairs]
    roots = {p[1] for p in pairs if p[5]}
    # parents first, so convert_space sees the parent's final pose
    order = [pb for pb in tgt.pose.bones if pb.name in names]
    order.sort(key=lambda pb: len(pb.parent_recursive))
    samples = {pb.name: [] for pb in order}
    prev = {}
    spread, keep_world = _spread_setup(tgt, names)
    frames = list(range(int(frame_start), int(frame_end) + 1))
    for f in frames:
        scene.frame_set(f)
        moved = {}  # bone -> extra rigid transform from Arm / Leg Spread
        for pb in order:
            m = _local_with_spread(tgt, pb, spread, keep_world, moved)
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

    if into is not None:  # the hidden Kimodo layer action
        action, slot = into
        tgt.animation_data.action = action
        if slot is not None and hasattr(tgt.animation_data, "action_slot"):
            try:
                tgt.animation_data.action_slot = slot
            except Exception:
                pass
        if hasattr(tgt.animation_data, "action_slot") and tgt.animation_data.action_slot is None:
            _assign_action(tgt, action)
    else:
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


def retarget_bvh(context, filepath, tgt, action_name, in_place=False, keep_source=False,
                 into_current=True):
    """Import one Kimodo (SOMA) BVH and bake it onto the ARP rig `tgt`.
    Returns (action, info string)."""
    if not is_arp_rig(tgt):
        raise RuntimeError("The rig must be an Auto-Rig Pro armature (no c_root_master.x)")
    if not hasattr(bpy.ops.import_anim, "bvh"):
        raise RuntimeError("Blender's BVH importer is off: enable it in "
                           "Preferences > Add-ons (Import-Export: BVH)")
    scene = context.scene
    view_layer = context.view_layer
    prev_mode = context.mode
    if prev_mode != 'OBJECT':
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
    switch_vals = {}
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
        old_slot = getattr(ad, "action_slot", None)
        if old is not None:
            old.use_fake_user = True
        _assign_action(tgt, None)
        layer_act = _new_layer_action(tgt, old) if into_current else None
        into = (layer_act, None) if layer_act is not None else None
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
                switch_vals[bn] = pb["ik_fk_switch"]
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

        action = _bake(context, tgt, pairs, f0, f1, action_name, into=into)
        if layer_act is not None:
            # the artist's own action back on top, untouched; the motion
            # plays under it from the hidden Kimodo layer
            ad.action = old
            if old is not None and old_slot is not None and hasattr(ad, "action_slot"):
                try:
                    ad.action_slot = old_slot
                except Exception:
                    pass
            set_layer(tgt, layer_act)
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
        for bn, v in switch_vals.items():  # the artist's IK/FK as it was
            pb = tgt.pose.bones.get(bn)
            if pb is not None:
                pb["ik_fk_switch"] = v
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
        back = {"POSE": 'POSE', "EDIT_ARMATURE": 'EDIT'}.get(prev_mode)
        if back and view_layer.objects.active is not None:
            try:
                bpy.ops.object.mode_set(mode=back)
            except RuntimeError:
                pass


# ============================================================================
# Use My Keys: the artist's key poses -> Kimodo full-body constraints
# ============================================================================

SOMA_TPOSE = os.path.join(os.path.dirname(__file__), "kimodo_backend", "soma_tpose.bvh")
# ARP bones that show the limb whatever the IK/FK switch says
_RESULT_BONES = {"c_arm_fk": "arm", "c_forearm_fk": "forearm", "c_hand_fk": "hand",
                 "c_thigh_fk": "thigh", "c_leg_fk": "leg", "c_foot_fk": "foot",
                 "c_toes_fk": "toes_01"}
_FINGER_PREFIXES = ("c_thumb", "c_index", "c_middle", "c_ring", "c_pinky")


def _shown_bone(tgt, ctrl, root=False):
    if root:
        return "root.x" if tgt.data.bones.get("root.x") else ctrl
    base, _, side = ctrl.rpartition(".")
    r = _RESULT_BONES.get(base)
    if r and tgt.data.bones.get(f"{r}.{side}"):
        return f"{r}.{side}"
    return ctrl


def _action_fcurves(action):
    """(owner collection, fcurve) pairs, slotted (5.x) or legacy actions."""
    out = []
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for cb in getattr(strip, "channelbags", []):
                out += [(cb.fcurves, fc) for fc in cb.fcurves]
    if not out and hasattr(action, "fcurves"):
        try:
            out = [(action.fcurves, fc) for fc in action.fcurves]
        except Exception:
            pass
    return out


def _bone_of(path):
    if path.startswith('pose.bones["'):
        return path[12:path.find('"]', 12)]
    return None


def key_frames(action, scene):
    """Frames (in the scene range) where the action has pose keys."""
    frames = set()
    if action is None:
        return []
    for _owner, fc in _action_fcurves(action):
        if _bone_of(fc.data_path) is None:
            continue
        for k in fc.keyframe_points:
            f = int(round(k.co.x))
            if scene.frame_start <= f <= scene.frame_end:
                frames.add(f)
    return sorted(frames)


def capture_key_poses(context, tgt, model_fps=30.0, total_frames=None):
    """Pose of the rig (the artist's own action only) on each keyed frame, as
    SOMA joint positions in Kimodo's space: [{"frame", "joints"}]."""
    scene = context.scene
    view_layer = context.view_layer
    ad = tgt.animation_data
    own = ad.action if ad is not None else None
    frames = key_frames(own, scene)
    if not frames:
        raise RuntimeError("No keys to use: key some poses in "
                           f"{own.name if own else 'an action'} inside the frame range")
    if not os.path.isfile(SOMA_TPOSE):
        raise RuntimeError(f"Missing {SOMA_TPOSE}")
    if context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    prev_active = view_layer.objects.active
    prev_sel = list(context.selected_objects)
    frame_now = scene.frame_current
    saved = (ad.action_influence, ad.action_blend_type)
    tr = ad.nla_tracks.get(LAYER_TRACK)
    tr_mute = tr.mute if tr is not None else None

    before = set(bpy.data.objects)
    bpy.ops.import_anim.bvh(
        filepath=SOMA_TPOSE, target='ARMATURE', global_scale=0.01,
        frame_start=scene.frame_start, use_fps_scale=False,
        update_scene_fps=False, update_scene_duration=False,
        use_cyclic=False, rotate_mode='NATIVE', axis_forward='-Z', axis_up='Y')
    new = [o for o in bpy.data.objects if o not in before and o.type == 'ARMATURE']
    if not new:
        raise RuntimeError("Could not load the SOMA skeleton")
    src = new[0]
    src_action = src.animation_data.action if src.animation_data else None
    if src.animation_data:
        src.animation_data.action = None  # rest pose, the constraints drive it
    helpers = []
    out = []
    try:
        _fit_source(src, tgt)
        pairs = _resolve_pairs(src, tgt)
        src.data.pose_position = 'REST'
        tgt.data.pose_position = 'REST'
        view_layer.update()
        made = []
        for s, t, sn, tn, align, root in pairs:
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
            e = bpy.data.objects.new(f"KMi_{s}", None)
            e[_HELPER_TAG] = True
            scene.collection.objects.link(e)
            e.parent = tgt
            e.parent_type = 'BONE'
            e.parent_bone = _shown_bone(tgt, t, root)
            helpers.append(e)
            made.append((e, s, root, Matrix.LocRotScale(
                _rest_head(src, s), swing @ _rest_rot(src, s), Vector((1, 1, 1)))))
        view_layer.update()
        for e, _s, _r, mw in made:
            e.matrix_world = mw
        tgt.data.pose_position = 'POSE'
        src.data.pose_position = 'POSE'
        for e, s, root, _mw in made:
            pb = src.pose.bones[s]
            c = pb.constraints.new('COPY_ROTATION')
            c.target = e
            c.owner_space = c.target_space = 'WORLD'
            if root:
                c = pb.constraints.new('COPY_LOCATION')
                c.target = e
                c.owner_space = c.target_space = 'WORLD'

        # only the artist's own keys
        ad.action_influence = 1.0
        ad.action_blend_type = 'REPLACE'
        if tr is not None:
            tr.mute = True
        fps = scene.render.fps / (scene.render.fps_base or 1.0)
        for f in frames:
            scene.frame_set(f)
            view_layer.update()
            k = int(round((f - scene.frame_start) * model_fps / fps))
            if total_frames:
                k = min(k, total_frames - 1)
            joints = {}
            for pb in src.pose.bones:
                h = pb.head  # armature space = Kimodo's space, Z up in Blender
                joints[pb.name] = [round(h.x, 5), round(h.z, 5), round(-h.y, 5)]
            out.append({"frame": k, "joints": joints})
    finally:
        for e in helpers:
            bpy.data.objects.remove(e, do_unlink=True)
        arm = src.data
        bpy.data.objects.remove(src, do_unlink=True)
        if arm.users == 0:
            bpy.data.armatures.remove(arm)
        if src_action is not None and src_action.users == 0:
            bpy.data.actions.remove(src_action)
        ad.action_influence, ad.action_blend_type = saved
        if tr is not None:
            tr.mute = tr_mute
        tgt.data.pose_position = 'POSE'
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
            pass
        scene.frame_set(frame_now)
    return out


def copy_finger_keys(tgt, own, layer):
    """The artist's finger animation onto the take (Kimodo has no fingers)."""
    if own is None or layer is None:
        return 0
    n = 0
    ad = tgt.animation_data
    old_slot = getattr(ad, "action_slot", None)
    _assign_action(tgt, layer)  # 5.x makes F-Curves only for the assigned action
    have = {(fc.data_path, fc.array_index): (owner, fc) for owner, fc in _action_fcurves(layer)}
    for _owner, fc in _action_fcurves(own):
        bone = _bone_of(fc.data_path)
        if not bone or not bone.startswith(_FINGER_PREFIXES):
            continue
        old = have.get((fc.data_path, fc.array_index))
        if old is not None:
            old[0].remove(old[1])
        new = _new_fcurve(tgt, layer, fc.data_path, fc.array_index, bone)
        kp = new.keyframe_points
        kp.add(len(fc.keyframe_points))
        for a, b in zip(fc.keyframe_points, kp):
            b.co = a.co
            b.interpolation = a.interpolation
            b.handle_left_type, b.handle_right_type = a.handle_left_type, a.handle_right_type
            b.handle_left, b.handle_right = a.handle_left, a.handle_right
        new.update()
        n += 1
    ad.action = own
    if old_slot is not None and hasattr(ad, "action_slot"):
        try:
            ad.action_slot = old_slot
        except Exception:
            pass
    return n


def _action_name(prompt, i, n):
    words = "".join(ch if ch.isalnum() or ch == " " else " " for ch in prompt).split()
    base = "KM_" + "_".join(w.capitalize() for w in words[:5]) if words else "KM_Motion"
    return f"{base}_{i + 1:02d}" if n > 1 else base


# ============================================================================
# Operators
# ============================================================================

def _clean_line(text):
    # Kimodo splits the prompt on '.', so a line is exactly one sentence
    t = text.strip().rstrip(".").replace(".", ",").strip()
    return t + "." if t else ""


def timeline_seconds(scene):
    """Length of the scene's frame range in real seconds."""
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    frames = scene.frame_end - scene.frame_start + 1
    return max(0.5, frames / fps), frames, fps


def prompt_lines(st):
    """Each sentence of the prompt is one part of the motion."""
    return [t for t in (_clean_line(l) for l in st.prompt.split(".")) if t]


def prompt_and_duration(st, scene=None):
    """The lines as Kimodo's prompt ('A. B. C.') and durations: the
    timeline's length in seconds, shared evenly by the lines."""
    scene = scene or bpy.context.scene
    lines = prompt_lines(st)
    if not lines:
        return "", ""
    total = timeline_seconds(scene)[0]
    each = total / len(lines)
    return " ".join(lines), " ".join(f"{each:.3f}" for _t in lines)


class ARANTOOLS_OT_KimodoGenerate(Operator):
    """Send the prompt to Kimodo and put the motion on the Auto-Rig Pro rig, on a hidden layer under your own keys. Runs in the background (Esc cancels)"""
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
        prompt, duration = prompt_and_duration(st, context.scene)
        if not prompt:
            self.report({'ERROR'}, "Type a prompt first")
            return {'CANCELLED'}
        payload = {
            "prompt": prompt,
            "duration": duration,
            "num_samples": st.num_samples,
            "seed": st.seed if st.seed >= 0 else None,
            "diffusion_steps": st.diffusion_steps,
            "postprocess": st.postprocess,
        }
        base = p.server_url.rstrip("/")
        h = _state["health"]
        ready = bool(h and h.get("state") == "ready")
        if not ready:
            try:  # maybe it was started by hand and is up already
                h = _http_json(base + "/health", timeout=2.0)
                _state["health"] = h
                ready = h.get("state") == "ready"
            except Exception:
                h = None
        if h is not None and not set(SERVER_FEATURES) <= set(h.get("features") or []):
            # an older Kimodo is still running (kept loaded): restart it with
            # the add-on's current server, by itself
            try:
                _http_json(base + "/shutdown", {}, timeout=3.0)
            except Exception:
                pass
            for _i in range(40):  # up to ~8 s for it to quit
                time.sleep(0.2)
                try:
                    _http_json(base + "/health", timeout=0.5)
                except Exception:
                    if not server_running():
                        break
            h, ready = None, False
            _state["health"] = None
        if st.use_keys:
            mfps = float((h or {}).get("fps") or 30.0)
            total = sum(max(2, int(float(d) * mfps)) for d in duration.split())
            try:
                payload["keyframes"] = capture_key_poses(context, _target(context),
                                                         mfps, total)
            except Exception as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
        if not ready and h is None:
            err = start_server(p)  # seamless: start it now, the worker waits
            if err:
                self.report({'ERROR'}, err)
                _state["status"] = err
                return {'CANCELLED'}
        job = {"done": False, "result": None, "error": "", "cancel": False,
               "t0": time.monotonic(), "target": _target(context).name,
               "use_keys": bool(st.use_keys),
               "phase": "Generating" if ready else "Loading Kimodo, 5-10 min once per Blender session",
               "progress": ("encoding", 0.0) if ready else ("loading", 0.0)}
        _state["job"] = job
        _state["status"] = job["phase"] + "..."

        def work():
            try:
                if not ready:
                    deadline = time.monotonic() + 30 * 60
                    while True:
                        if job["cancel"]:
                            return
                        try:
                            hh = _http_json(base + "/health", timeout=3.0)
                        except Exception:
                            hh = None
                        if hh:
                            job["progress"] = (hh.get("phase") or "loading", hh.get("progress", 0.0))
                        if hh and hh.get("state") == "ready":
                            _state["health"] = hh
                            break
                        if hh and hh.get("state") == "error":
                            raise RuntimeError("Kimodo couldn't start: " + hh.get("error", ""))
                        if time.monotonic() > deadline:
                            raise RuntimeError("Kimodo took too long to start, see the server log")
                        time.sleep(2.0)
                job["phase"] = "Generating"
                job["t0"] = time.monotonic()
                job["progress"] = ("encoding", 0.0)

                def poll():  # the POST blocks; ask /health how far it is
                    while not job["done"] and not job["cancel"]:
                        try:
                            hh = _http_json(base + "/health", timeout=2.0)
                            if hh.get("phase"):
                                job["progress"] = (hh["phase"], hh.get("progress", 0.0))
                        except Exception:
                            pass
                        time.sleep(0.7)

                threading.Thread(target=poll, daemon=True).start()
                job["result"] = _http_json(base + "/generate", payload, timeout=1800.0)
                job["progress"] = ("retarget", 0.98)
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
            job["cancel"] = True
            self._finish(context)
            _state["status"] = "Cancelled (the server may still finish this one)"
            self.report({'WARNING'}, "Kimodo generation cancelled")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        if not job["done"]:
            _state["status"] = f"{job['phase']}... {time.monotonic() - job['t0']:.0f} s"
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


def _fit_timeline(context, action, on, f1=None):
    """Make the timeline long enough for the new motion (never shorter)."""
    if on and action is not None:
        end = int(f1 if f1 is not None else action.frame_range[1])
        if context.scene.frame_end < end:
            context.scene.frame_end = end
        context.scene.frame_set(context.scene.frame_start)


MAX_TAKES = 12


def takes_folder():
    for base in (kimodo_setup.chosen_root(), tempfile.gettempdir()):
        if not base:
            continue
        folder = os.path.join(base, "takes") if base != tempfile.gettempdir() \
            else os.path.join(base, "arantools_kimodo")
        try:
            os.makedirs(folder, exist_ok=True)
            return folder
        except OSError:
            continue
    return tempfile.gettempdir()


def apply_take(context, index, tgt=None):
    """Put take `index` on the rig: on its hidden Kimodo layer, under the
    artist's current action (left untouched). Returns (ok, message)."""
    st = context.scene.arantools_kimodo
    tgt = tgt or _target(context)
    if not (0 <= index < len(st.takes)):
        return False, "no such take"
    take = st.takes[index]
    if not is_arp_rig(tgt):
        return False, "pick the Auto-Rig Pro rig first"
    if not os.path.isfile(bpy.path.abspath(take.path)):
        return False, f"{take.label}: its file is gone ({take.path})"
    name = _action_name(take.prompt or "Kimodo", 0, 1)
    try:
        act, info = retarget_bvh(context, bpy.path.abspath(take.path), tgt, name,
                                 in_place=st.in_place, keep_source=st.keep_source,
                                 into_current=True)
    except Exception as exc:
        return False, str(exc)
    if take.use_keys:
        copy_finger_keys(tgt, tgt.animation_data.action, act)
    st.active_take = index
    fit = tgt.arantools_kimodo_fit
    if fit.show != 'AI':
        fit.show = 'AI'
    else:
        apply_show(tgt, 'AI')
    _fit_timeline(context, act, st.fit_timeline)
    return True, f"{take.label} is on {tgt.name}. {info}"


def apply_result(context, job):
    """Main thread: save the returned BVHs as takes, put the first on the rig.
    Returns (ok, message)."""
    st = context.scene.arantools_kimodo
    tgt = bpy.data.objects.get(job["target"])
    res = job["result"]
    bvhs = res.get("bvh") or []
    if tgt is None or not bvhs:
        return False, "no rig or no motion returned"
    folder = takes_folder()
    prompt = prompt_and_duration(st, context.scene)[0] or "Kimodo"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    words = _action_name(prompt, 0, 1)[3:] or "Motion"
    first = len(st.takes)
    for i, text in enumerate(bvhs):
        path = os.path.join(folder, f"{stamp}_{words}_{i + 1}.bvh")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        t = st.takes.add()
        t.use_keys = bool(job.get("use_keys"))
        t.path = path
        t.prompt = prompt
        t.label = f"{(prompt[:40] + '...') if len(prompt) > 40 else prompt}" + \
            (f"  ({i + 1}/{len(bvhs)})" if len(bvhs) > 1 else "")
    # newest on top, at most MAX_TAKES kept
    for k in range(len(bvhs)):
        st.takes.move(first + k, k)
    while len(st.takes) > MAX_TAKES:
        st.takes.remove(len(st.takes) - 1)
    ok, msg = apply_take(context, 0, tgt)
    if not ok:
        return False, msg
    extra = (f" {len(bvhs)} takes in the Takes list: click one to see it."
             if len(bvhs) > 1 else "")
    return True, f"Done in {res.get('seconds', 0):.0f} s.{extra}"


class ARANTOOLS_OT_KimodoUseTake(Operator):
    """Put this take on the rig (on the Kimodo layer under your own keys)"""
    bl_idname = "arantools.kimodo_use_take"
    bl_label = "Use Take"
    bl_options = {'REGISTER', 'UNDO'}
    index: IntProperty()

    @classmethod
    def poll(cls, context):
        return _state["job"] is None

    def execute(self, context):
        ok, msg = apply_take(context, self.index)
        _state["status"] = msg
        self.report({'INFO'} if ok else {'ERROR'}, msg)
        return {'FINISHED'} if ok else {'CANCELLED'}


class ARANTOOLS_OT_KimodoTakeRemove(Operator):
    """Forget this take (deletes its file)"""
    bl_idname = "arantools.kimodo_take_remove"
    bl_label = "Remove Take"
    index: IntProperty()

    def execute(self, context):
        st = context.scene.arantools_kimodo
        if 0 <= self.index < len(st.takes):
            try:
                os.remove(bpy.path.abspath(st.takes[self.index].path))
            except OSError:
                pass
            st.takes.remove(self.index)
            if st.active_take == self.index:
                st.active_take = -1
            elif st.active_take > self.index:
                st.active_take -= 1
        return {'FINISHED'}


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
        _fit_timeline(context, act, st.fit_timeline)
        _state["status"] = f"Retargeted onto {tgt.name}. {info}"
        self.report({'INFO'}, _state["status"])
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoStartServer(Operator):
    """Start Kimodo in the background now, so the first Generate doesn't wait for it (Generate also starts it by itself)"""
    bl_idname = "arantools.kimodo_start_server"
    bl_label = "Start Kimodo"

    def execute(self, context):
        err = start_server(prefs(context))
        if err:
            self.report({'ERROR'}, err)
            return {'CANCELLED'}
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoInstall(Operator):
    """Download and install everything Kimodo needs, in its own folder (nothing system-wide). Steps already done are skipped, so press it again to resume or repair"""
    bl_idname = "arantools.kimodo_install"
    bl_label = "Install Kimodo"

    def execute(self, context):
        p = prefs(context)
        token = context.window_manager.arantools_kimodo_token.strip()
        drive = ""
        if p is not None and kimodo_setup.list_drives():
            try:
                drive = p.install_drive
            except Exception:
                drive = ""
            free = {d: f for d, f, _t in kimodo_setup.list_drives()}
            if drive in free and free[drive] < 10.0 and not kimodo_setup.read_ready():
                self.report({'ERROR'}, f"{drive} is almost full: pick another drive")
                return {'CANCELLED'}
        if not kimodo_setup.start(token=token, model=p.model if p else "kimodo-soma-rp",
                                  drive=drive):
            return {'CANCELLED'}
        context.window_manager.arantools_kimodo_token = ""  # saved by the installer, not in the file
        if not bpy.app.timers.is_registered(_install_tick):
            bpy.app.timers.register(_install_tick, first_interval=0.5)
        return {'FINISHED'}


class ARANTOOLS_OT_KimodoInstallCancel(Operator):
    """Stop the install (it continues where it stopped next time)"""
    bl_idname = "arantools.kimodo_install_cancel"
    bl_label = "Stop"

    def execute(self, context):
        kimodo_setup.cancel()
        return {'FINISHED'}


def _install_tick():
    _redraw()
    return 0.5 if kimodo_setup.state["running"] else None


class ARANTOOLS_OT_KimodoStopServer(Operator):
    """Stop the Kimodo server started from here (frees the GPU memory)"""
    bl_idname = "arantools.kimodo_stop_server"
    bl_label = "Stop Server"

    @classmethod
    def poll(cls, context):
        return server_running() or _server_up()

    def execute(self, context):
        try:  # also stops one left running by an earlier Blender
            _http_json(prefs(context).server_url.rstrip("/") + "/shutdown", {}, timeout=3.0)
        except Exception:
            pass
        proc = bpy.app.driver_namespace.get(_NS_PROC)
        if proc is not None and proc.poll() is None:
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
    col.prop(p, "text_encoder")
    col.prop(p, "keep_loaded")
    col.prop(p, "idle_hours")


def _progress(layout, factor, text):
    if hasattr(layout, "progress"):  # Blender 4.0+
        layout.progress(factor=factor, type='BAR', text=text)
    else:
        layout.label(text=f"{text} ({factor * 100:.0f}%)")


def _wrap(layout, text, width=48, icon='NONE'):
    """Labels can't wrap: split a sentence over a few lines."""
    words, line, first = text.split(), "", True
    col = layout.column(align=True)
    for w in words:
        if len(line) + len(w) + 1 > width:
            col.label(text=line, icon=icon if first else 'BLANK1')
            line, first = w, False
        else:
            line = (line + " " + w).strip()
    if line:
        col.label(text=line, icon=icon if first else 'BLANK1')


def _draw_hf_steps(layout, context, need):
    # Done (a token is saved and nothing says it's wrong): don't show it.
    if need not in ('token', 'access') and kimodo_setup.saved_token():
        return
    box = layout.box()
    box.label(text="Hugging Face (free, one time)", icon='USER')
    _wrap(box, "Kimodo reads your prompt with Meta's Llama 3, which is free but "
               "asks you to accept its license with your own account.")
    col = box.column(align=True)
    col.operator("wm.url_open", text="1. Make a free account (or log in)",
                 icon='URL').url = kimodo_setup.URL_HF_JOIN
    col.operator("wm.url_open", text="2. Open Llama 3, fill the form, press Agree",
                 icon='URL').url = kimodo_setup.URL_LLAMA
    col.operator("wm.url_open", text="3. Create a token (Read), copy it",
                 icon='URL').url = kimodo_setup.URL_TOKEN
    box.prop(context.window_manager, "arantools_kimodo_token", text="4. Paste it")
    if need == 'access':
        _wrap(box, "Step 2 is waiting for Meta's approval email (minutes to a few "
                   "hours). Then press Install Kimodo again.", icon='TIME')


def _draw_install(layout, context):
    """Shown until Kimodo is installed."""
    ist = kimodo_setup.state
    box = layout.box()
    box.label(text="Kimodo isn't installed yet", icon='IMPORT')
    if ist["running"]:
        step = next((lbl for sid, lbl, _w in kimodo_setup.STEPS if sid == ist["step"]), "")
        _progress(box, ist["fraction"], step or "Working...")
        if ist["detail"]:
            box.label(text=ist["detail"][:70])
        row = box.row()
        row.operator(ARANTOOLS_OT_KimodoInstallCancel.bl_idname, icon='CANCEL')
        _wrap(box, "You can keep working in Blender. The big downloads can take "
                   "from 20 minutes to a few hours.", icon='INFO')
        _draw_hf_steps(layout, context, ist["need"])
        return
    if not os.path.isfile(kimodo_setup.env_python()):
        _wrap(box, "One button downloads and sets up everything (about 30 GB). "
                   "Pick the drive: it makes its own AranTools\\Kimodo folder there. "
                   "Blender and your files aren't touched.")
    p = prefs(context)
    # the drive is only asked before anything is installed
    if p is not None and sys.platform == "win32" and not os.path.isfile(kimodo_setup.env_python()):
        box.prop(p, "install_drive")
    if ist["error"]:
        _wrap(box, ist["error"], icon='ERROR')
    elif ist["need"] == 'gpu':
        _wrap(box, ist["detail"], icon='ERROR')
    elif ist["need"] in ('token', 'access'):
        _wrap(box, ist["detail"], icon='INFO')
    row = box.row()
    row.scale_y = 1.6
    row.operator(ARANTOOLS_OT_KimodoInstall.bl_idname, icon='IMPORT',
                 text="Continue Install" if ist["done"] else "Install Kimodo")
    if os.path.isfile(kimodo_setup.log_path()):
        box.operator("wm.path_open", text="Open Install Log",
                     icon='TEXT').filepath = kimodo_setup.log_path()
    _draw_hf_steps(layout, context, ist["need"])


def _server_line(layout, p):
    h = _state["health"]
    row = layout.row(align=True)
    job = _state["job"]
    if h is not None and h.get("state") == "ready":
        dev = " (no GPU, slow)" if h.get("device") == "cpu" else ""
        row.label(text="Kimodo: ready" + dev, icon='CHECKMARK')
    elif h is not None and h.get("state") == "loading":
        row.label(text="Kimodo: loading (5-10 min after opening Blender)", icon='TIME')
    elif h is not None:
        row.label(text="Kimodo error: " + h.get("error", "")[:60], icon='ERROR')
    elif server_running() or (job and job.get("phase", "").startswith("Starting")):
        row.label(text="Kimodo: loading (5-10 min after opening Blender)", icon='TIME')
    else:
        row.label(text="Kimodo: off (Generate starts it)", icon='RADIOBUT_OFF')
    if server_running() or _server_up():
        row.operator(ARANTOOLS_OT_KimodoStopServer.bl_idname, text="", icon='PAUSE')
    else:
        row.operator(ARANTOOLS_OT_KimodoStartServer.bl_idname, text="", icon='PLAY')
    row.operator(ARANTOOLS_OT_KimodoCheckServer.bl_idname, text="", icon='FILE_REFRESH')


def draw_inline(layout, context):
    st = context.scene.arantools_kimodo
    p = prefs(context)
    if p is None:
        layout.label(text="Add-on preferences missing", icon='ERROR')
        return
    if not python_exe(p):
        _draw_install(layout, context)
        return

    _server_line(layout, p)
    col = layout.column(align=True)
    col.prop(st, "target")
    tgt = _target(context)
    if tgt is None:
        col.label(text="Pick the Auto-Rig Pro armature", icon='INFO')
    elif not is_arp_rig(tgt):
        col.label(text=f"{tgt.name} is not an Auto-Rig Pro rig", icon='ERROR')
    else:
        # per character: fit the motion to its body (saved on the rig)
        fit = tgt.arantools_kimodo_fit
        row = col.row(align=True)
        row.prop(fit, "arm_spread")
        row.prop(fit, "leg_spread")

    layout.prop(st, "prompt", text="")
    n = len(prompt_lines(st))
    secs, frames, fps = timeline_seconds(context.scene)
    if n == 0:
        layout.label(text="No prompt written yet", icon='INFO')
    elif n == 1:
        layout.label(text=f"Length: {secs:.1f} s ({frames} frames at {fps:g} fps, "
                          "from the timeline)", icon='TIME')
    else:
        layout.label(text=f"{n} sentences, {secs / n:.1f} s each ({secs:.1f} s from the "
                          "timeline)", icon='TIME')
    row = layout.row(align=True)
    row.prop(st, "num_samples")
    row = layout.row(align=True)
    row.prop(st, "seed")
    row.prop(st, "diffusion_steps")
    row = layout.row(align=True)
    sub = row.row(align=True)
    h = _state["health"]
    sub.active = not (h and h.get("state") == "ready" and not h.get("foot_fix", True))
    sub.prop(st, "postprocess", toggle=True)
    row.prop(st, "in_place", toggle=True)
    row = layout.row()
    row.prop(st, "use_keys", toggle=True, icon='KEYINGSET')
    if st.use_keys and is_arp_rig(tgt):
        ad = tgt.animation_data
        n = len(key_frames(ad.action if ad else None, context.scene))
        row.label(text=f"{n} keyed frames" if n else "no keys yet")

    job = _state["job"]
    if job is not None:
        phase, frac = job.get("progress") or ("", 0.0)
        label = {
            "loading": "Loading Kimodo (once per Blender session)",
            "encoding": "Reading the prompt",
            "diffusing": "Making the motion",
            "exporting": "Sending it to Blender",
            "retarget": "Putting it on the character",
        }.get(phase, "Working")
        _progress(layout, float(frac), f"{label}  {frac * 100:.0f}%")
    row = layout.row(align=True)
    row.scale_y = 1.5
    busy = _state["job"] is not None
    row.operator(ARANTOOLS_OT_KimodoGenerate.bl_idname, icon='PLAY',
                 text="Working... (Esc cancels)" if busy else "Generate Motion")
    if _state["status"]:
        _wrap(layout, _state["status"], icon='INFO')

    if len(st.takes):
        box = layout.box()
        box.label(text="Takes (click one to see it on the rig)", icon='ACTION')
        rig = _target(context)
        if is_arp_rig(rig):
            box.row(align=True).prop(rig.arantools_kimodo_fit, "show", expand=True)
        col = box.column(align=True)
        for i, take in enumerate(st.takes):
            row = col.row(align=True)
            on = i == st.active_take
            row.operator(ARANTOOLS_OT_KimodoUseTake.bl_idname, text=take.label,
                         icon='RADIOBUT_ON' if on else 'RADIOBUT_OFF',
                         depress=on).index = i
            row.operator(ARANTOOLS_OT_KimodoTakeRemove.bl_idname, text="",
                         icon='X').index = i

    adv = layout.column()
    adv.prop(st, "show_advanced", icon='TRIA_DOWN' if st.show_advanced else 'TRIA_RIGHT',
             emboss=False)
    if st.show_advanced:
        box = adv.box()
        box.operator(ARANTOOLS_OT_KimodoRetargetFile.bl_idname, icon='IMPORT',
                     text="Retarget a Kimodo BVH...")
        box.prop(st, "keep_source")
        box.prop(p, "keep_loaded")
        sub = box.row()
        sub.active = p.keep_loaded
        sub.prop(p, "idle_hours")
        box.prop(p, "text_encoder")
        box.label(text="Installed in " + kimodo_setup.install_dir(), icon='FILE_FOLDER')
        box.prop(p, "python_exe", text="Python")
        box.prop(p, "server_url")
        row = box.row(align=True)
        row.operator(ARANTOOLS_OT_KimodoInstall.bl_idname, text="Repair Install",
                     icon='TOOL_SETTINGS')
        if os.path.isfile(kimodo_setup.server_log_path()):
            row.operator("wm.path_open", text="Server Log",
                         icon='TEXT').filepath = kimodo_setup.server_log_path()


classes = [
    ARANTOOLS_PG_KimodoPrefs,
    ARANTOOLS_PG_KimodoTake,
    ARANTOOLS_PG_KimodoFit,
    ARANTOOLS_PG_Kimodo,
    ARANTOOLS_OT_KimodoUseTake,
    ARANTOOLS_OT_KimodoTakeRemove,
    ARANTOOLS_OT_KimodoGenerate,
    ARANTOOLS_OT_KimodoRetargetFile,
    ARANTOOLS_OT_KimodoStartServer,
    ARANTOOLS_OT_KimodoStopServer,
    ARANTOOLS_OT_KimodoCheckServer,
    ARANTOOLS_OT_KimodoInstall,
    ARANTOOLS_OT_KimodoInstallCancel,
]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_kimodo = PointerProperty(type=ARANTOOLS_PG_Kimodo)
    bpy.types.Object.arantools_kimodo_fit = PointerProperty(type=ARANTOOLS_PG_KimodoFit)
    bpy.app.timers.register(_startup_check, first_interval=2.0)
    if not bpy.app.timers.is_registered(_watch_layers):
        bpy.app.timers.register(_watch_layers, first_interval=1.0, persistent=True)
    # not saved in the .blend: the installer writes it to Hugging Face's own token file
    bpy.types.WindowManager.arantools_kimodo_token = StringProperty(
        name="Hugging Face Token", subtype='PASSWORD', options={'SKIP_SAVE'},
        description="Your Hugging Face read token (starts with hf_). Saved where "
                    "Hugging Face keeps it on this computer, not in the .blend")


def unregister():
    atexit.unregister(_stop_server_at_exit)
    if bpy.app.timers.is_registered(_watch_layers):
        bpy.app.timers.unregister(_watch_layers)
    for attr, owner in (("arantools_kimodo", bpy.types.Scene),
                        ("arantools_kimodo_fit", bpy.types.Object),
                        ("arantools_kimodo_token", bpy.types.WindowManager)):
        if hasattr(owner, attr):
            delattr(owner, attr)
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
