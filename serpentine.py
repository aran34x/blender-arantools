"""Serpentine: a looping wave that travels along a bone chain, head to tail.

The chain is stored on the rig (Set Chain: select the bones, the head last
so it is active). Hips and root can be part of it. The bones are ordered by
their rest position along the body, and each one's place on the chain
(0 = head, 1 = tail) drives the travelling delay.

Build reads the chain's original animation (if it moves) into settings:
loop length, how much each bone swings on each axis, and how late it follows
the head. Up-down (pitch), side-to-side and twist are measured in armature
terms per bone (pitch = about the body's side axis, side-to-side = the other
bend, twist = along the bone), so any controller orientation works. The
settings reproduce the original; change them to make new versions:

- chain bones get fresh keys in the hand-keyed style of the bird's cycles:
  A/B/A per channel at the wave's peaks, auto-clamped handles, Cycles;
- every other moving curve (wings, feet, ...) and the chain bones' location
  (hip bob) is retimed to the new loop length from the original, with its
  loop fixed (Cycles added, whole number of repeats, seam closed). A chain
  bone's location follows its wave's timing.

Settings live on each animation (action.arantools_serp) and are carried by
the hidden backup (anim_backup, tag "serp"): every build starts from the
original, so the sliders rebuild live. New Version copies the animation to
<name>_vNN_<frames> with its settings, so versions stay editable.
"""

import json
import math
import re
import traceback

import bpy
from bpy.types import Operator, PropertyGroup
from bpy.props import BoolProperty, FloatProperty, IntProperty, StringProperty
from mathutils import Quaternion, Vector

from . import anim_backup as AB
from . import cycle_tool as CT
from . import mirror_anim
from .animation import _assign_action, _find_action_fcurve, _iter_action_fcurves

TAG = "serp"
_CHAIN_KEY = "arantools_serp_chain"      # rig: bone names, head -> tail
_U_KEY = "arantools_serp_u"              # rig: place on the chain, 0..1
_THR = math.radians(0.5)                 # below this a bone "doesn't move"
_N_SAMPLES = 48
_AXIS_NAMES = ("Up-Down", "Side-to-Side", "Twist")

_busy = [False]


# ============================================================================
# Chain
# ============================================================================

def chain(ob):
    """[(bone name, u)] head -> tail, bones that still exist."""
    if ob is None:
        return []
    names = list(ob.get(_CHAIN_KEY, []) or [])
    us = list(ob.get(_U_KEY, []) or [])
    n = len(names)
    out = []
    for i, name in enumerate(names):
        if name in ob.pose.bones:
            u = us[i] if i < len(us) else (i / (n - 1) if n > 1 else 0.0)
            out.append((name, float(u)))
    return out


def set_chain(ob, names, head):
    """Order `names` from `head` along the body (rest positions projected on
    the head -> farthest bone line) and store them on the rig."""
    bones = ob.data.bones
    p0 = bones[head].head_local
    far = max(names, key=lambda n: (bones[n].head_local - p0).length)
    axis = bones[far].head_local - p0
    length = axis.length
    if length < 1e-6:
        order = [head] + [n for n in names if n != head]
        us = [i / max(1, len(order) - 1) for i in range(len(order))]
    else:
        axis /= length
        proj = {n: (bones[n].head_local - p0).dot(axis) / length for n in names}
        proj[head] = 0.0
        order = sorted(names, key=lambda n: (proj[n], n != head))
        lo, hi = min(proj.values()), max(proj.values())
        us = [(proj[n] - lo) / (hi - lo) if hi > lo else 0.0 for n in order]
    ob[_CHAIN_KEY] = order
    ob[_U_KEY] = us
    return order


# ============================================================================
# Small helpers
# ============================================================================

def _wrapf(x):
    """Loop fraction into [-0.5, 0.5)."""
    return x - math.floor(x + 0.5)


def _moving(fc):
    kp = fc.keyframe_points
    if len(kp) < 2:
        return False
    ys = [k.co.y for k in kp]
    return max(ys) - min(ys) > 1e-5


def _has_cycles(fc):
    return any(m.type == 'CYCLES' for m in fc.modifiers)


def _rot_vals(pb, q, prev):
    prop = CT._rot_prop(pb)
    if prop == 'rotation_euler':
        e = q.to_euler(pb.rotation_mode, prev) if prev is not None else \
            q.to_euler(pb.rotation_mode)
        return list(e), e
    if prop == 'rotation_quaternion':
        if prev is not None and prev.dot(q) < 0:
            q = -q
        return list(q), q
    ax, ang = q.to_axis_angle()
    return [ang, *ax], None


def _sample_rot(action, pb, t):
    prop = CT._rot_prop(pb)
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    vals = list(CT._DEFAULTS[prop])[:n]
    for i in range(n):
        fc = _find_action_fcurve(action, CT._bone_path(pb.name, prop), i)
        if fc is not None and len(fc.keyframe_points):
            vals[i] = fc.evaluate(t)
    return CT._to_quat(pb, vals)


def _mean_quat(qs):
    ref = qs[0]
    acc = Vector((0.0, 0.0, 0.0, 0.0))
    for q in qs:
        v = Vector(q)
        if v.dot(Vector(ref)) < 0:
            v = -v
        acc += v
    return Quaternion(acc).normalized()


def _rotvec(q):
    """Rotation vector (axis * angle, angle in [-pi, pi])."""
    if q.w < 0:
        q = -q
    ax, ang = q.to_axis_angle()
    return Vector(ax) * ang


def _forward(ob, names):
    """Body forward in armature space: tail -> head, flattened."""
    b = ob.data.bones
    f = b[names[0]].head_local - b[names[-1]].head_local
    f.z = 0.0
    return f.normalized() if f.length > 1e-6 else Vector((0.0, -1.0, 0.0))


def _bone_axes(pb, base, side):
    """Up-down / side-to-side / twist axes of a chain bone, in the space its
    own rotation works in (pre-multiplied onto the base rotation)."""
    F = (pb.matrix @ pb.matrix_basis.inverted_safe()).to_3x3().normalized()
    d = (F @ (base.to_matrix() @ Vector((0.0, 1.0, 0.0)))).normalized()
    s = side - d * side.dot(d)
    if s.length < 1e-4:                       # bone points sideways
        s = d.orthogonal()
    s.normalize()
    y = s.cross(d).normalized()
    inv = F.inverted_safe()
    return [(inv @ v).normalized() for v in (s, y, d)]


def _detect_loop(context, action, bones):
    """(start, length) of the loop the action's keys were made for."""
    sc = context.scene
    spans, firsts = [], []
    for fc in _iter_action_fcurves(action):
        if not _moving(fc):
            continue
        kp = fc.keyframe_points
        firsts.append(int(round(kp[0].co.x)))
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if m and m.group(1) in bones:
            spans.append(kp[-1].co.x - kp[0].co.x)
    if not spans:
        f0, L = CT.loop_range(sc)
        return f0, max(L, 4)
    spans.sort()
    L = max(4, int(round(spans[len(spans) // 2])))
    if sc.frame_end - sc.frame_start + 1 == L:
        return sc.frame_start, L
    counts = {}
    for f in firsts:
        counts[f] = counts.get(f, 0) + 1
    start = min(counts, key=lambda f: (-counts[f], f))
    return start, L


# ============================================================================
# Read
# ============================================================================

def read_profile(context, ob, src):
    """Measure the chain in `src` (the original animation). Returns the
    profile (json-able) and the settings that reproduce it."""
    ch = chain(ob)
    names = [n for n, _u in ch]
    us = dict(ch)
    if src is not None:
        start, L = _detect_loop(context, src, set(names))
    else:
        start, L = CT.loop_range(context.scene)
        L = max(L, 4)
    sc = context.scene
    keep = sc.frame_current
    sc.frame_set(int(start))
    fwd = _forward(ob, names)
    side = fwd.cross(Vector((0.0, 0.0, 1.0))).normalized()
    B = {}
    for name in names:
        pb = ob.pose.bones[name]
        if src is not None:
            qs = [_sample_rot(src, pb, start + L * k / _N_SAMPLES)
                  for k in range(_N_SAMPLES)]
        else:
            qs = [CT._to_quat(pb, list(getattr(pb, CT._rot_prop(pb))))]
        base = _mean_quat(qs)
        axes = _bone_axes(pb, base, side)
        comps = [[], [], []]
        for q in qs:
            rv = _rotvec(q @ base.inverted())
            for a in range(3):
                comps[a].append(rv.dot(axes[a]))
        amp, ph = [], []
        n = len(qs)
        for a in range(3):
            C = sum(c * math.cos(2 * math.pi * k / n) for k, c in enumerate(comps[a])) * 2 / n
            S = sum(c * math.sin(2 * math.pi * k / n) for k, c in enumerate(comps[a])) * 2 / n
            amp.append(math.hypot(C, S) if n > 1 else 0.0)
            ph.append((math.atan2(S, C) / (2 * math.pi)) % 1.0)
        B[name] = {'base': list(base), 'axes': [list(v) for v in axes],
                   'amp': amp, 'ph': ph, 'u': us[name]}
    sc.frame_set(keep)

    # The chain's main wave: the axis that moves most; each bone's delay
    # behind the first moving bone, unwrapped along the chain.
    tot = [sum(b['amp'][a] for b in B.values()) for a in range(3)]
    prim = max(range(3), key=lambda a: tot[a])
    moving = [n for n in names if B[n]['amp'][prim] > _THR]
    delta = {}
    if moving:
        phi_ref = B[moving[0]]['ph'][prim]
        delta[moving[0]] = 0.0
        for prev, n in zip(moving, moving[1:]):
            delta[n] = delta[prev] + _wrapf(B[n]['ph'][prim] - B[prev]['ph'][prim])
    else:
        phi_ref = 0.0
    if len(moving) >= 2:
        mu = sum(us[n] for n in moving) / len(moving)
        md = sum(delta[n] for n in moving) / len(moving)
        var = sum((us[n] - mu) ** 2 for n in moving)
        slope = (sum((us[n] - mu) * (delta[n] - md) for n in moving) / var
                 if var > 1e-9 else 0.0)
    else:
        slope = 0.0
    for n in names:
        if n not in delta:
            if moving:
                near = min(moving, key=lambda m: abs(us[m] - us[n]))
                delta[n] = delta[near] + slope * (us[n] - us[near])
            else:
                delta[n] = 0.0
        B[n]['delta'] = delta[n]

    read_any = bool(moving)
    phase_read, amp_set = [], []
    for a in range(3):
        M = max(b['amp'][a] for b in B.values()) if B else 0.0
        if M > _THR:
            for n in names:
                B[n].setdefault('w', [1.0, 1.0, 1.0])[a] = B[n]['amp'][a] / M
            sx = sy = 0.0
            shifts = {}
            for n in names:
                b = B[n]
                if b['amp'][a] > _THR:
                    s = _wrapf(b['ph'][a] - phi_ref - b['delta'])
                    shifts[n] = s
                    sx += b['amp'][a] * math.cos(2 * math.pi * s)
                    sy += b['amp'][a] * math.sin(2 * math.pi * s)
            mean = math.atan2(sy, sx) / (2 * math.pi)
            for n in names:
                B[n].setdefault('r', [0.0, 0.0, 0.0])[a] = \
                    _wrapf(shifts[n] - mean) if n in shifts else 0.0
            phase_read.append(mean * 2 * math.pi)
            amp_set.append(M)
        else:
            # an axis the original doesn't use takes the main wave's shares
            Mp = max((B[m]['amp'][prim] for m in names), default=0.0)
            for n in names:
                w = B[n]['amp'][prim] / Mp if Mp > _THR else 1.0
                B[n].setdefault('w', [1.0, 1.0, 1.0])[a] = w
                B[n].setdefault('r', [0.0, 0.0, 0.0])[a] = 0.0
            phase_read.append(0.0 if a == prim else math.pi / 2)
            amp_set.append(0.0 if read_any or a else math.radians(15.0))
    prof = {'chain': names, 'start': start, 'L': L, 'prim': prim,
            'phi_ref': phi_ref, 'waves_read': slope,
            'phase_read': phase_read, 'read': read_any, 'bones': B}
    defaults = {'loop': L, 'waves': slope if read_any else 1.0,
                'up_down': amp_set[0], 'side': amp_set[1], 'twist': amp_set[2],
                'up_down_timing': phase_read[0], 'side_timing': phase_read[1],
                'twist_timing': phase_read[2], 'tail_scale': 1.0, 'shape': 1.0,
                'offset': 0.0, 'reverse': False}
    return prof, defaults


# ============================================================================
# Build
# ============================================================================

def _retime_into(src, dst, start, Lr, Ln, shift):
    """dst = src retimed from an Lr loop to an Ln loop (around `start`),
    slid by `shift` frames. A curve that loops (Cycles, or keys spanning a
    whole number of repeats) is fitted to Ln exactly, gets Cycles and a
    closed seam. Returns True when its loop had to be fixed."""
    kp = src.keyframe_points
    first, last = kp[0].co.x, kp[-1].co.x
    per = last - first
    s = Ln / Lr
    sc = s
    looped = False
    if per > 1e-6:
        reps = max(1, round(Lr / per))
        near = abs(per * reps - Lr) <= 0.1 * Lr
        if _has_cycles(src) or near:
            looped = True
            sc = (Ln / reps) / per
    f0 = start + (first - start) * s + shift

    def X(x):
        return f0 + (x - first) * sc

    dk = dst.keyframe_points
    for k in reversed(list(dk)):
        dk.remove(k, fast=True)
    dk.add(len(kp))
    for d, k in zip(dk, kp):
        d.co = (X(k.co.x), k.co.y)
        d.interpolation = k.interpolation
        d.easing = k.easing
        d.handle_left_type = k.handle_left_type
        d.handle_right_type = k.handle_right_type
        d.handle_left = (X(k.handle_left.x), k.handle_left.y)
        d.handle_right = (X(k.handle_right.x), k.handle_right.y)
        d.type = k.type
    dst.extrapolation = src.extrapolation
    fixed = False
    if looped:
        if abs(per * round(Lr / per) - Lr) > 0.01 or not _has_cycles(src):
            fixed = True
        dv = dk[0].co.y - dk[-1].co.y
        if abs(dv) > 1e-6:
            e = dk[-1]
            e.co.y += dv
            e.handle_left.y += dv
            e.handle_right.y += dv
            fixed = True
        if not _has_cycles(dst):
            dst.modifiers.new('CYCLES')
    dst.update()
    return fixed


def _key_bone(ob, action, name, b, st, prof, start, Ln):
    pb = ob.pose.bones[name]
    base = Quaternion(b['base'])
    axes = [Vector(v) for v in b['axes']]
    sgn = -1.0 if st.reverse else 1.0
    delta = b['delta'] + (st.waves - prof['waves_read']) * b['u']
    amps = (st.up_down, st.side, st.twist)
    timing = (st.up_down_timing, st.side_timing, st.twist_timing)
    k = 1.0 + (st.tail_scale - 1.0) * b['u']
    comps = []
    for a in range(3):
        w = 1.0 + (b['w'][a] - 1.0) * st.shape
        A = amps[a] * w * k
        if abs(A) < 1e-7:
            continue
        frac = prof['phi_ref'] + sgn * delta + timing[a] / (2 * math.pi) + b['r'][a]
        comps.append((axes[a], A, start + Ln * frac + st.offset))
    times = [tp + j * Ln / 2 for _ax, _A, tp in comps for j in (0, 1)] or [start]
    times = CT._loop_times([start + ((t - start) % Ln) for t in times], Ln)
    chans, prev = {}, None
    for t in times:
        rv = Vector((0.0, 0.0, 0.0))
        for ax, A, tp in comps:
            rv += ax * (A * math.cos(2 * math.pi * (t - tp) / Ln))
        q = (Quaternion(rv.normalized(), rv.length) @ base) if rv.length > 1e-9 else base.copy()
        vals, prev = _rot_vals(pb, q, prev)
        for ci, v in enumerate(vals):
            chans.setdefault(ci, []).append((t, v, 'BEZIER'))
    prop = CT._rot_prop(pb)
    for ci, keys in chans.items():
        fc = CT._ensure_fcurve(ob, action, name, prop, ci)
        if fc is not None:
            CT._write_keys(fc, keys)
    return delta


def _restore_bone_rot(ob, action, backup, name):
    pb = ob.pose.bones.get(name)
    if pb is None:
        return
    prop = CT._rot_prop(pb)
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    for i in range(n):
        path = CT._bone_path(name, prop)
        s = _find_action_fcurve(backup, path, i) if backup else None
        d = _find_action_fcurve(action, path, i)
        if d is None:
            continue
        if s is None:
            CT._write_keys(d, [(0.0, CT._DEFAULTS[prop][i], 'CONSTANT')])
            continue
        mirror_anim._copy_curve(s, d, False)
        for m in list(d.modifiers):
            d.modifiers.remove(m)
        if _has_cycles(s):
            d.modifiers.new('CYCLES')
        d.update()


def build(context, ob, action, st):
    """Write the serpentine onto `action` (in place) from the original."""
    prof = json.loads(st.profile)
    backup = AB.backup_of(action, TAG)
    start, Lr, Ln = prof['start'], prof['L'], max(4, st.loop)
    B = prof['bones']
    chain_names = prof['chain']
    sgn = -1.0 if st.reverse else 1.0

    # Chain rotations: fresh A/B/A keys.
    new_delta = {}
    for name in chain_names:
        if name in ob.pose.bones:
            new_delta[name] = _key_bone(ob, action, name, B[name], st, prof, start, Ln)

    # Bones generated by an earlier build that left the chain: original back.
    prev_gen = json.loads(st.generated) if st.generated else []
    for name in prev_gen:
        if name not in chain_names:
            _restore_bone_rot(ob, action, backup, name)
    st.generated = json.dumps(chain_names)

    # Everything else that moves: retimed from the original. A chain bone's
    # location follows its rotation wave's timing.
    retimed = fixed = 0
    if backup is not None:
        prim = prof['prim']
        timing = (st.up_down_timing, st.side_timing, st.twist_timing)
        d_ph = (timing[prim] - prof['phase_read'][prim]) / (2 * math.pi)
        rot_props = {'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle'}
        for src in list(_iter_action_fcurves(backup)):
            if not _moving(src):
                continue
            m = mirror_anim._PATH_RE.match(src.data_path)
            bone = m.group(1) if m else None
            prop = m.group(2) if m else None
            if bone in new_delta and prop in rot_props:
                continue
            shift = 0.0
            if bone in new_delta:
                shift = Ln * (sgn * new_delta[bone] - B[bone]['delta'] + d_ph) + st.offset
            dst = _find_action_fcurve(action, src.data_path, src.array_index)
            if dst is None and bone:
                dst = CT._ensure_fcurve(ob, action, bone, prop, src.array_index)
            if dst is None:
                continue
            fixed += _retime_into(src, dst, start, Lr, Ln, shift)
            retimed += 1

    sc = context.scene
    sc.frame_start, sc.frame_end = int(start), int(start + Ln - 1)
    context.view_layer.update()
    AB.mark_written(action, TAG)
    fps = sc.render.fps / max(sc.render.fps_base, 1e-6)
    lines = [f"Loop {Ln} frames ({Ln / fps:.2f} s), {len(new_delta)} chain bones keyed"]
    if retimed:
        lines.append(f"{retimed} other curves retimed with it")
    if fixed:
        lines.append(f"Original's loop fixed on {fixed} curve(s) (length / Cycles / seam)")
    st.report = "\n".join(lines)
    return lines


def _apply_defaults(st, prof, defaults):
    _busy[0] = True
    try:
        st.profile = json.dumps(prof)
        for k, v in defaults.items():
            setattr(st, k, v)
    finally:
        _busy[0] = False


def read_into(context, ob, action):
    st = action.arantools_serp
    src = AB.backup_of(action, TAG) or action
    has_keys = any(True for _ in _iter_action_fcurves(src))
    prof, defaults = read_profile(context, ob, src if has_keys else None)
    _apply_defaults(st, prof, defaults)
    if not st.family:
        st.family = action.name
    return prof


def _live(self, context):
    if _busy[0] or not self.built or not self.live:
        return
    action = self.id_data
    ob = context.active_object
    if ob is None or ob.type != 'ARMATURE' or AB.action_of(ob) != action:
        return
    if not self.profile:
        return
    _busy[0] = True
    try:
        build(context, ob, action, self)
    except Exception as e:                        # never break the slider
        traceback.print_exc()
        self.report = f"Build error: {e}"
    finally:
        _busy[0] = False


# ============================================================================
# Settings
# ============================================================================

class ARANTOOLS_PG_Serpentine(PropertyGroup):
    loop: IntProperty(
        name="Loop Length", default=48, min=4, soft_max=240, update=_live,
        description="Frames per loop (speed). The rest of the body (wings, "
                    "feet, bob) is retimed with it so everything stays in sync")
    waves: FloatProperty(
        name="Waves Along Chain", default=1.0, min=0.0, soft_max=4.0, step=5,
        update=_live,
        description="How many waves you see along the chain at once: how late "
                    "the tail follows the head. 0.5 = a C bend, 1 = an S")
    reverse: BoolProperty(
        name="Tail Leads", default=False, update=_live,
        description="The wave travels tail -> head instead of head -> tail")
    up_down: FloatProperty(
        name="Up-Down", default=math.radians(15.0), min=0.0,
        soft_max=math.radians(60.0), subtype='ANGLE', update=_live,
        description="Swing of the strongest bone about the body's side axis "
                    "(pitch). The other bones keep their share from the original")
    up_down_timing: FloatProperty(
        name="Timing", default=0.0, subtype='ANGLE', update=_live,
        description="Shift of the up-down wave in the loop (360 = one loop)")
    side: FloatProperty(
        name="Side-to-Side", default=0.0, min=0.0,
        soft_max=math.radians(60.0), subtype='ANGLE', update=_live,
        description="Swing of the strongest bone sideways (snake slither)")
    side_timing: FloatProperty(
        name="Timing", default=math.pi / 2, subtype='ANGLE', update=_live,
        description="Side-to-side wave vs the up-down one (90 = a quarter loop "
                    "later: the chain draws circles / a corkscrew)")
    twist: FloatProperty(
        name="Twist", default=0.0, min=0.0, soft_max=math.radians(45.0),
        subtype='ANGLE', update=_live,
        description="Roll of each bone about its own length")
    twist_timing: FloatProperty(
        name="Timing", default=math.pi / 2, subtype='ANGLE', update=_live,
        description="Twist wave vs the up-down one (360 = one loop)")
    tail_scale: FloatProperty(
        name="Tail Amplitude", default=1.0, min=0.0, soft_max=3.0, update=_live,
        description="Amplitude multiplier at the tail end (1 at the head): "
                    "<1 calms the tail, >1 makes it whip")
    shape: FloatProperty(
        name="Original Shape", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
        update=_live,
        description="1 = every bone swings its share of the original. 0 = all "
                    "bones swing the same (bones that barely moved join in)")
    offset: FloatProperty(
        name="Chain Offset", default=0.0, soft_min=-60.0, soft_max=60.0,
        update=_live,
        description="Slide the whole chain wave in time (frames) against the "
                    "rest of the body (wings, feet)")
    live: BoolProperty(
        name="Live", default=True,
        description="Rebuild the keys as soon as a setting changes")
    built: BoolProperty(default=False)
    family: StringProperty(default="")
    profile: StringProperty(default="")
    generated: StringProperty(default="")
    report: StringProperty(default="")


def settings(ob):
    a = AB.action_of(ob)
    return a.arantools_serp if a is not None else None


# ============================================================================
# Operators
# ============================================================================

def _rig(context):
    ob = context.active_object
    return ob if ob is not None and ob.type == 'ARMATURE' else None


class ARANTOOLS_OT_SerpSetChain(Operator):
    """Store the selected bones as the wave chain. The ACTIVE bone (the last one
you clicked) is the head; the others are ordered along the body to the tail.
Include the hips / root if they should ride the wave"""
    bl_idname = "arantools.serp_set_chain"
    bl_label = "Set Chain"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        ob = _rig(context)
        sel = [pb.name for pb in (context.selected_pose_bones or []) if pb.id_data == ob]
        act = context.active_pose_bone
        if len(sel) < 2 or act is None or act.name not in sel:
            self.report({'ERROR'}, "Select at least 2 bones, the head last (active).")
            return {'CANCELLED'}
        order = set_chain(ob, sel, act.name)
        self.report({'INFO'}, f"Chain: {order[0]} -> {order[-1]} ({len(order)} bones).")
        return {'FINISHED'}


class ARANTOOLS_OT_SerpFlipChain(Operator):
    """Swap head and tail of the stored chain"""
    bl_idname = "arantools.serp_flip_chain"
    bl_label = "Flip Head / Tail"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(chain(_rig(context))) >= 2

    def execute(self, context):
        ob = _rig(context)
        ch = chain(ob)[::-1]
        ob[_CHAIN_KEY] = [n for n, _u in ch]
        ob[_U_KEY] = [1.0 - u for _n, u in ch]
        return {'FINISHED'}


class ARANTOOLS_OT_SerpSelectChain(Operator):
    """Select the chain's bones (the head active)"""
    bl_idname = "arantools.serp_select_chain"
    bl_label = "Select Chain"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'POSE' and len(chain(_rig(context))) >= 1

    def execute(self, context):
        ob = _rig(context)
        names = [n for n, _u in chain(ob)]
        CT._select_bones(ob, set(names))
        ob.data.bones.active = ob.data.bones[names[0]]
        return {'FINISHED'}


def _check_action(op, ob):
    action = AB.action_of(ob)
    if action is None:
        if ob.animation_data is None:
            ob.animation_data_create()
        action = bpy.data.actions.new(ob.name + "_Serpentine")
        action.use_fake_user = True
        _assign_action(ob, action)
    if AB.is_backup(action, TAG):
        op.report({'ERROR'}, f"'{action.name}' is the Serpentine backup. "
                             "Make the animation itself active.")
        return None
    return action


class ARANTOOLS_OT_SerpBuild(Operator):
    """Key the travelling wave on the chain. The first press reads the chain's
original animation into the settings (so the result matches it) and keeps
the original hidden (<name>_before_serp); after that the settings rebuild
live from the original"""
    bl_idname = "arantools.serp_build"
    bl_label = "Build Serpentine"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(chain(_rig(context))) >= 2

    def execute(self, context):
        ob = _rig(context)
        action = _check_action(self, ob)
        if action is None:
            return {'CANCELLED'}
        st = action.arantools_serp
        if AB.backup_of(action, TAG) is None:
            AB.make_backup(context, action, TAG)
        names = [n for n, _u in chain(ob)]
        msg = ""
        prof = json.loads(st.profile) if st.profile else None
        if prof is None or prof.get('chain') != names:
            if prof is not None:
                msg = "Chain changed: read the original again. "
            prof = read_into(context, ob, action)
            if prof['read']:
                msg += "Read from the animation."
        _busy[0] = True
        try:
            build(context, ob, action, st)
            st.built = True
        finally:
            _busy[0] = False
        self.report({'INFO'}, (msg + " " + st.report.split("\n")[0]).strip())
        return {'FINISHED'}


class ARANTOOLS_OT_SerpReset(Operator):
    """Read the original animation again: every setting goes back to the values
that reproduce it"""
    bl_idname = "arantools.serp_reset"
    bl_label = "Reset to Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        st = settings(ob) if ob else None
        return st is not None and bool(st.profile) and len(chain(ob)) >= 2

    def execute(self, context):
        ob = _rig(context)
        action = AB.action_of(ob)
        st = action.arantools_serp
        read_into(context, ob, action)
        _busy[0] = True
        try:
            build(context, ob, action, st)
            st.built = True
        finally:
            _busy[0] = False
        return {'FINISHED'}


_VER_RE = re.compile(r"^(.*?)(?:_v(\d+))?(?:_\d+)?$")


def family_of(action):
    st = action.arantools_serp
    return st.family or action.name


def versions(action):
    fam = family_of(action)
    out = []
    for a in bpy.data.actions:
        if AB.is_backup(a, TAG) or a.get(f"arantools_{TAG}_is_version"):
            continue
        if a.arantools_serp.built and family_of(a) == fam:
            out.append(a)
    return sorted(out, key=lambda a: a.name)


class ARANTOOLS_OT_SerpNewVersion(Operator):
    """Copy this serpentine to a new animation <name>_vNN_<frames> with its
settings, and switch to it. Every version stays editable"""
    bl_idname = "arantools.serp_new_version"
    bl_label = "New Version"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        st = settings(_rig(context))
        return st is not None and st.built

    def execute(self, context):
        ob = _rig(context)
        action = AB.action_of(ob)
        st = action.arantools_serp
        fam = family_of(action)
        stem = _VER_RE.match(fam).group(1) or fam
        used = [int(m.group(2)) for a in bpy.data.actions
                if (m := _VER_RE.match(a.name)) and m.group(1) == stem and m.group(2)]
        n = max([1] + used) + 1
        new = action.copy()
        new.name = f"{stem}_v{n:02d}_{st.loop}"
        new.use_fake_user = True
        new.arantools_serp.family = fam
        _assign_action(ob, new)
        self.report({'INFO'}, f"New version '{new.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_SerpUseVersion(Operator):
    """Switch the rig to this version (and the frame range to its loop)"""
    bl_idname = "arantools.serp_use_version"
    bl_label = "Use Version"
    bl_options = {'REGISTER', 'UNDO'}

    name: StringProperty()

    def execute(self, context):
        ob = _rig(context)
        a = bpy.data.actions.get(self.name)
        if ob is None or a is None:
            return {'CANCELLED'}
        _assign_action(ob, a)
        st = a.arantools_serp
        if st.profile:
            start = json.loads(st.profile)['start']
            context.scene.frame_start = int(start)
            context.scene.frame_end = int(start + st.loop - 1)
        return {'FINISHED'}


class ARANTOOLS_OT_SerpRestore(Operator):
    """Put back the animation as it was before the first Build. The serpentine
is kept as <name>_serp (hidden with the backups) to compare"""
    bl_idname = "arantools.serp_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and AB.backup_of(AB.action_of(ob), TAG) is not None

    def execute(self, context):
        ob = _rig(context)
        _busy[0] = True
        try:
            name = AB.restore(context, ob, TAG)
            st = AB.action_of(ob).arantools_serp
            st.built = False
            st.report = ""
            st.generated = ""
        finally:
            _busy[0] = False
        self.report({'INFO'}, f"Restored '{name}'. The serpentine is '{name}_{TAG}'.")
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def draw_inline(layout, context):
    ob = _rig(context)
    if ob is None:
        layout.label(text="Select an armature.", icon='INFO')
        return
    ch = chain(ob)
    box = layout.box()
    col = box.column(align=True)
    if len(ch) < 2:
        col.label(text="Pose Mode: select the chain, head last.", icon='INFO')
        col.operator(ARANTOOLS_OT_SerpSetChain.bl_idname, icon='LINKED')
    else:
        col.label(text=f"Chain: {len(ch)} bones, head -> tail", icon='LINKED')
        for n, _u in ch:
            col.label(text="    " + n)
        r = col.row(align=True)
        r.operator(ARANTOOLS_OT_SerpSetChain.bl_idname, text="Set", icon='LINKED')
        r.operator(ARANTOOLS_OT_SerpSelectChain.bl_idname, text="Select",
                   icon='RESTRICT_SELECT_OFF')
        r.operator(ARANTOOLS_OT_SerpFlipChain.bl_idname, text="", icon='ARROW_LEFTRIGHT')

    action = AB.action_of(ob)
    if action is not None and AB.is_backup(action, TAG):
        layout.label(text="This is the Serpentine backup.", icon='ERROR')
        return
    st = action.arantools_serp if action is not None else None
    if st is not None and st.built:
        names = [n for n, _u in ch]
        prof = json.loads(st.profile) if st.profile else {}
        if prof.get('chain') != names:
            layout.label(text="Chain changed: Build reads the original again",
                         icon='ERROR')
        sc = context.scene
        fps = sc.render.fps / max(sc.render.fps_base, 1e-6)
        c = layout.column(align=True)
        r = c.row(align=True)
        r.prop(st, "loop")
        r.label(text=f"{st.loop / fps:.2f} s")
        c.prop(st, "waves")
        c.prop(st, "reverse", toggle=True, icon='ARROW_LEFTRIGHT')
        c.separator()
        for amp, tim in (("up_down", "up_down_timing"), ("side", "side_timing"),
                         ("twist", "twist_timing")):
            r = c.row(align=True)
            r.prop(st, amp)
            sub = r.row(align=True)
            sub.active = getattr(st, amp) > 1e-6
            sub.prop(st, tim)
        c.separator()
        c.prop(st, "tail_scale")
        c.prop(st, "shape", slider=True)
        c.prop(st, "offset")
        c.prop(st, "live", toggle=True, icon='FILE_REFRESH')

    r = layout.row(align=True)
    r.scale_y = 1.5
    r.operator(ARANTOOLS_OT_SerpBuild.bl_idname, icon='MOD_WAVE',
               text="Rebuild" if st is not None and st.built else "Build Serpentine")
    r = layout.row(align=True)
    r.operator(ARANTOOLS_OT_SerpNewVersion.bl_idname, icon='DUPLICATE')
    r.operator(ARANTOOLS_OT_SerpReset.bl_idname, text="", icon='FILE_REFRESH')
    layout.operator(ARANTOOLS_OT_SerpRestore.bl_idname, icon='RECOVER_LAST')

    if st is not None and st.built:
        vs = versions(action)
        if len(vs) > 1:
            vb = layout.box().column(align=True)
            vb.label(text="Versions", icon='ACTION')
            for a in vs:
                o = vb.operator(ARANTOOLS_OT_SerpUseVersion.bl_idname, text=a.name,
                                depress=(a == action),
                                icon='PLAY' if a == action else 'BLANK1')
                o.name = a.name
        if st.report:
            rc = layout.box().column(align=True)
            for ln in st.report.split("\n"):
                rc.label(text=ln)


classes = [
    ARANTOOLS_PG_Serpentine,
    ARANTOOLS_OT_SerpSetChain,
    ARANTOOLS_OT_SerpFlipChain,
    ARANTOOLS_OT_SerpSelectChain,
    ARANTOOLS_OT_SerpBuild,
    ARANTOOLS_OT_SerpReset,
    ARANTOOLS_OT_SerpNewVersion,
    ARANTOOLS_OT_SerpUseVersion,
    ARANTOOLS_OT_SerpRestore,
]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Action.arantools_serp = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_Serpentine)
    if "arantools_serp" not in AB.CARRY:
        AB.CARRY.append("arantools_serp")


def unregister():
    if "arantools_serp" in AB.CARRY:
        AB.CARRY.remove("arantools_serp")
    if hasattr(bpy.types.Action, "arantools_serp"):
        del bpy.types.Action.arantools_serp
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
