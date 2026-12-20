"""Ballistic Pass - make the airborne parts of a keyed animation obey gravity.

Stage 1 of the "magic animation button" (after Liu & Popovic 2002, *Synthesis
of complex dynamic character motion from simple animations*): only momentum
is constrained, no joint torques.

  1. Sample the action. Every deform bone is a mass (de Leva 1996 body-segment
     fractions, guessed from the bone name; unknown bones by length), modelled
     as two point masses at mid +- L/(2*sqrt 3) so its own rod inertia (m L^2/12)
     is included. -> centre of mass (COM), angular momentum L, inertia I.
  2. Contacts: a foot bone is planted while it is within Contact Height of its
     lowest point in the range. Frames with no planted foot are FLIGHT.
  3. Each flight [takeoff a .. landing b] (both contact frames kept as keyed):
       - Timing: keep the keyed airtime (the apex becomes g T^2 / 8) or retime
         the flight so the keyed apex height gets its real airtime
         sqrt(8 h / g) (all keys inside are scaled, later keys shifted).
       - COM follows the parabola through the takeoff and landing COM.
       - Spin: in the air L about the COM is constant. The constant chosen is
         the one that lands at the keyed orientation
         (L* = (sum w I^-1)^-1 sum w I^-1 L); the missing / extra spin
         I^-1 (L* - L) is integrated into a body rotation about the COM.
  4. The resulting rigid correction G(t) (rotate about the COM, then move it)
     is written onto the root control and onto the keyed controls OUTSIDE the
     root's hierarchy (ARP: IK feet, IK hands, poles), so the limbs come along.

Written as one key per frame inside each flight (location + rotation). Run by
the one-button Physics Pass (physics_pass.py), after the Ground pass.
"""

import math
import re

import numpy as np

import bpy
from bpy.types import Operator, PropertyGroup
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       PointerProperty, StringProperty)
from mathutils import Matrix, Vector

from .animation import _iter_action_fcurves
from .cycle_tool import _ensure_fcurve
from .physics_corrector import drain, part as _part


# ---------------------------------------------------------------------------
# Mass model
# ---------------------------------------------------------------------------

# Fraction of body mass per segment (one side for limbs). de Leva 1996, male.
_SEGMENT_MASS = {
    'HEAD': 0.0694, 'TRUNK': 0.4346,
    'UPPERARM': 0.0271, 'FOREARM': 0.0162, 'HAND': 0.0061,
    'THIGH': 0.1416, 'SHANK': 0.0433, 'FOOT': 0.0137,
}
# Checked in order (forearm before arm, thigh before leg).
_KEYWORDS = (
    ('FOREARM', ('forearm', 'lowerarm', 'lower_arm', 'elbow')),
    ('HAND', ('hand', 'thumb', 'index', 'middle', 'ring', 'pinky', 'finger',
              'palm')),
    ('UPPERARM', ('upperarm', 'upper_arm', 'arm')),
    ('THIGH', ('thigh', 'upleg', 'upper_leg')),
    ('FOOT', ('foot', 'toe', 'heel')),
    ('SHANK', ('shin', 'calf', 'shank', 'leg', 'knee')),
    ('HEAD', ('head', 'neck', 'jaw')),
    ('TRUNK', ('spine', 'root', 'pelvis', 'hip', 'chest', 'torso', 'breast',
               'shoulder', 'clavicle', 'belly', 'abdomen')),
)
_UNPAIRED = {'HEAD', 'TRUNK'}
_SIDE_RE = re.compile(r'[._\-]([lLrR])(?:\.\d+)?$|(left|right)', re.I)
_OTHER_DENSITY = 0.25   # unknown bones (tail, wings, hair): x body density


def _category(name):
    low = name.lower()
    for cat, words in _KEYWORDS:
        if any(w in low for w in words):
            return cat
    return None


def _side(name):
    m = _SIDE_RE.search(name)
    if not m:
        return 'C'
    s = (m.group(1) or m.group(2) or 'c')[0].upper()
    return s


def mass_model(ob):
    """[(bone_name, mass)] over the deform bones (total ~1)."""
    bones = [b for b in ob.data.bones if b.use_deform and b.length > 1e-6]
    groups = {}
    other = []
    for b in bones:
        cat = _category(b.name)
        if cat is None:
            other.append(b)
            continue
        key = (cat, 'C' if cat in _UNPAIRED else _side(b.name))
        groups.setdefault(key, []).append(b)
    out = []
    known_m = known_len = 0.0
    for (cat, _side_), bs in groups.items():
        total_len = sum(b.length for b in bs)
        m = _SEGMENT_MASS[cat]
        known_m += m
        known_len += total_len
        for b in bs:
            out.append((b.name, m * b.length / total_len))
    density = (known_m / known_len) if known_len > 0 else 1.0
    if known_len > 0:
        density *= _OTHER_DENSITY
    for b in other:
        out.append((b.name, density * b.length))
    return out


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------

def _scene_range(scene):
    if scene.use_preview_range:
        return scene.frame_preview_start, scene.frame_preview_end
    return scene.frame_start, scene.frame_end


def _names(text):
    return [n.strip() for n in text.split(',') if n.strip()]


class _Samples:
    pass


def _sample(context, ob, frames, mass, contact_names, driven, extra=()):
    return drain(_sample_steps(context, ob, frames, mass, contact_names,
                               driven, extra))



def _sample_steps(context, ob, frames, mass, contact_names, driven, extra=(),
                  also=None):
    """Evaluate every frame (a step generator, one step per frame).
    World-space mass points (F, 2B, 3), contact bone heads (F, C, 3); for
    driven bones per frame: pose matrix, its base (pose matrix with the
    basis removed), euler and quaternion channel values.
    `extra` bones: heads and tails (F, E, 2, 3) in s.extra. also(i): called
    on every frame once it is read (another reader sharing the frames)."""
    scene = context.scene
    keep = scene.frame_current
    pose = ob.pose
    F = len(frames)
    nb = len(mass)
    heads = np.zeros((F, nb, 3))
    tails = np.zeros((F, nb, 3))
    contacts = np.zeros((F, len(contact_names), 3))
    ext = np.zeros((F, len(extra), 2, 3))
    drv = {n: [] for n in driven}
    pbs = [pose.bones[n] for n, _m in mass]
    cbs = [pose.bones[n] for n in contact_names]
    ebs = [pose.bones[n] for n in extra]
    for i, f in enumerate(frames):
        scene.frame_set(f)
        for j, pb in enumerate(pbs):
            heads[i, j] = pb.head
            tails[i, j] = pb.tail
        for j, pb in enumerate(cbs):
            contacts[i, j] = pb.head
        for j, pb in enumerate(ebs):
            ext[i, j, 0] = pb.head
            ext[i, j, 1] = pb.tail
        for n in driven:
            pb = pose.bones[n]
            pm = pb.matrix.copy()
            base = pm @ pb.matrix_basis.inverted_safe()
            drv[n].append((pm, base, pb.rotation_euler.copy(),
                           pb.rotation_quaternion.copy()))
        if also is not None:
            also(i)
        yield ("Reading the keys", (i + 1) / F)
    scene.frame_set(keep)

    mw = np.array(ob.matrix_world)
    R, t = mw[:3, :3], mw[:3, 3]

    def world(p):
        return p @ R.T + t

    heads, tails, contacts = world(heads), world(tails), world(contacts)
    ext = world(ext)
    m = np.array([mm for _n, mm in mass])
    axis = tails - heads
    mid = (heads + tails) * 0.5
    off = axis / (2.0 * math.sqrt(3.0))
    s = _Samples()
    s.frames = list(frames)
    s.points = np.concatenate([mid - off, mid + off], axis=1)     # (F, 2B, 3)
    s.m = np.concatenate([m, m]) * 0.5
    s.M = s.m.sum()
    s.com = np.einsum('p,fpk->fk', s.m, s.points) / s.M
    s.contacts = contacts
    s.extra = ext
    s.drv = drv
    return s


def _character_height(ob):
    zs = []
    for b in ob.data.bones:
        if b.use_deform:
            zs += [b.head_local.z, b.tail_local.z]
    h = (max(zs) - min(zs)) if zs else 0.0
    h *= abs(ob.matrix_world.to_scale().z)
    return h if h > 1e-6 else 1.0


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def _contact_mask(s, tol):
    """(F,) True where any contact bone is planted."""
    if s.contacts.shape[1] == 0:
        return np.ones(len(s.frames), bool)
    z = s.contacts[:, :, 2]
    lowest = z.min(axis=0)
    return (z <= lowest + tol).any(axis=1)


def _flights(planted):
    """[(a, b)] sample indices of takeoff / landing (contact frames) around
    every airborne run that has both. Also the count of runs that touch the
    range ends (no takeoff or landing to anchor to)."""
    out, edge = [], 0
    n = len(planted)
    i = 0
    while i < n:
        if planted[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not planted[j + 1]:
            j += 1
        if i == 0 or j == n - 1:
            edge += 1
        elif j - i + 1 >= 2:
            out.append((i - 1, j + 1))
        i = j + 1
    return out, edge


def _apex(s, a, b):
    """Keyed COM height above the takeoff-landing chord (max), in BU."""
    za, zb = s.com[a, 2], s.com[b, 2]
    h = 0.0
    for i in range(a + 1, b):
        u = (i - a) / (b - a)
        h = max(h, s.com[i, 2] - (za + (zb - za) * u))
    return h


def _angular(s, a, b, dt):
    """Angular momentum L_i and inertia I_i about the COM, i in a..b."""
    F = len(s.frames)
    Ls, Is = [], []
    for i in range(a, b + 1):
        i0, i1 = max(i - 1, 0), min(i + 1, F - 1)
        h = (i1 - i0) * dt
        v = (s.points[i1] - s.points[i0]) / h
        vc = (s.com[i1] - s.com[i0]) / h
        r = s.points[i] - s.com[i]
        L = np.einsum('p,pk->k', s.m, np.cross(r, v - vc))
        rr = np.einsum('p,p->', s.m, (r * r).sum(1))
        I = rr * np.eye(3) - np.einsum('p,pi,pj->ij', s.m, r, r)
        Ls.append(L)
        Is.append(I)
    return Ls, Is


def _spin_correction(s, a, b, dt, strength):
    """Rotation vectors theta_i (i in a..b) about the COM that make the angular
    momentum constant while landing at the keyed orientation (theta_a =
    theta_b = 0)."""
    Ls, Is = _angular(s, a, b, dt)
    n = len(Ls)
    w = np.ones(n)
    w[0] = w[-1] = 0.5
    Iinv = [np.linalg.pinv(I) for I in Is]
    A = sum(wi * Ii for wi, Ii in zip(w, Iinv))
    B = sum(wi * Ii @ L for wi, Ii, L in zip(w, Iinv, Ls))
    Lstar = np.linalg.pinv(A) @ B
    omega = [strength * (Ii @ (Lstar - L)) for Ii, L in zip(Iinv, Ls)]
    theta = [np.zeros(3)]
    for k in range(1, n):
        theta.append(theta[-1] + 0.5 * (omega[k - 1] + omega[k]) * dt)
    theta[-1] = np.zeros(3)   # exact by construction; clear rounding
    return theta


def _com_targets(s, a, b, dt, g, strength):
    """COM corrections (i in a..b) onto the parabola through COM(a), COM(b)."""
    ca, cb = s.com[a], s.com[b]
    T = (b - a) * dt
    out = []
    for i in range(a, b + 1):
        t = (i - a) * dt
        u = t / T
        tgt = ca + (cb - ca) * u
        tgt[2] += 0.5 * g * t * (T - t)
        out.append(strength * (tgt - s.com[i]))
    return out


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _driven_bones(context, ob, action, root):
    return drain(_driven_bones_steps(context, ob, action, root))


def _driven_bones_steps(context, ob, action, root):
    """A step generator (a step per tested control). Root + the keyed controls that do NOT already follow it (ARP: IK feet,
    IK hands, leg poles) - they get the rigid correction too.

    Following is tested, not read from the hierarchy: ARP links controls with
    Child Of constraints and the head-lock bone (c_head.x under
    head_scale_fix.x under c_traj) follows the neck by constraints. So the
    root (plus every control accepted so far) is nudged, and a candidate that
    moves along is a follower - moving it as well would move it twice."""
    pose = ob.pose
    rb = pose.bones[root]
    ancestors = set(p.name for p in rb.parent_recursive)
    keyed = set()
    pat = re.compile(r'pose\.bones\["([^"]+)"\]\.(location|rotation_\w+)')
    for fc in _iter_action_fcurves(action):
        m = pat.match(fc.data_path)
        if m:
            keyed.add(m.group(1))
    cand = sorted((pose.bones[n] for n in keyed
                   if n in pose.bones and n != root and n not in ancestors),
                  key=lambda pb: (len(pb.parent_recursive), pb.name))
    vl = context.view_layer
    vl.update()
    nudge = ob.matrix_world.to_3x3().inverted_safe() @ \
        Vector((0.0, 0.0, 0.25 * _character_height(ob)))
    step = nudge.length

    def local_delta(pb):
        base = (pb.matrix @ pb.matrix_basis.inverted_safe()).to_3x3()
        return base.inverted_safe() @ nudge

    def moved_by(names):
        """How far every candidate moves when names are nudged together."""
        deltas = [(pose.bones[n], local_delta(pose.bones[n])) for n in names]
        before = {pb.name: pb.head.copy() for pb in cand}
        for q, d in deltas:
            q.location += d
        vl.update()
        moved = {pb.name: (pb.head - before[pb.name]).length for pb in cand}
        for q, d in deltas:
            q.location -= d
        vl.update()
        return moved

    # all at once (two rig evaluations, not two per control): with the root
    # alone, what moves follows it; then the root and every other control
    # together - one that moves more than its own nudge follows another
    yield ("Finding the controls", 0.0)
    m1 = moved_by([root])
    rest = [pb.name for pb in cand if m1[pb.name] < 0.5 * step]
    yield ("Finding the controls", 0.5)
    m2 = moved_by([root] + rest)
    return [root] + [n for n in rest if m2[n] < 1.5 * step]


def _write_bone(ob, action, name, rows, f_a, f_b):
    """rows: [(frame, loc, rot_values, rot_prop)]. Replaces the keys strictly
    between takeoff and landing, keys every frame a..b."""
    prop_rot = rows[0][3]
    channels = [('location', k, [(f, loc[k]) for f, loc, _r, _p in rows])
                for k in range(3)]
    if prop_rot:
        nrot = len(rows[0][2])
        channels += [(prop_rot, k, [(f, r[k]) for f, _l, r, _p in rows])
                     for k in range(nrot)]
    for prop, idx, keys in channels:
        fc = _ensure_fcurve(ob, action, name, prop, idx)
        kp = fc.keyframe_points
        for k in reversed(list(kp)):
            if f_a < k.co.x < f_b:
                kp.remove(k, fast=True)
        for f, v in keys:
            p = kp.insert(f, v, options={'FAST'})
            p.interpolation = 'BEZIER'
            p.handle_left_type = p.handle_right_type = 'AUTO_CLAMPED'
        fc.update()


def _rows_for(ob, pb, samples, a, b, frames, Gs):
    mw = ob.matrix_world
    mw_inv = mw.inverted_safe()
    mode = pb.rotation_mode
    rows = []
    prev_q = None
    for k, i in enumerate(range(a, b + 1)):
        pm, base, eul, quat = samples[i]
        new = base.inverted_safe() @ (mw_inv @ Gs[k] @ mw @ pm)
        loc, q, _sc = new.decompose()
        if mode == 'QUATERNION':
            ref = prev_q if prev_q is not None else quat
            if q.dot(ref) < 0:
                q.negate()
            prev_q = q
            rot, prop = tuple(q), 'rotation_quaternion'
        elif mode == 'AXIS_ANGLE':
            rot, prop = (), None
        else:
            rot, prop = tuple(q.to_euler(mode, eul)), 'rotation_euler'
        rows.append((frames[i], tuple(loc), rot, prop))
    return rows


def _retime(action, f_a, f_b, new_len):
    """Scale every key between takeoff and landing to the new airtime, shift
    everything after the landing."""
    old = f_b - f_a
    s = new_len / old
    d = new_len - old

    def mx(x):
        if x <= f_a:
            return x
        if x < f_b:
            return f_a + (x - f_a) * s
        return x + d

    for fc in _iter_action_fcurves(action):
        for kp in fc.keyframe_points:
            x = kp.co.x
            if x <= f_a:
                continue
            if x < f_b:
                kp.co.x = mx(x)
                kp.handle_left.x = f_a + (kp.handle_left.x - f_a) * s
                kp.handle_right.x = f_a + (kp.handle_right.x - f_a) * s
            else:
                kp.co.x += d
                kp.handle_left.x += d
                kp.handle_right.x += d
        fc.update()
    return mx


# ---------------------------------------------------------------------------
# Settings (shared by the whole Physics Pass, drawn in the panel)
# ---------------------------------------------------------------------------

class ARANTOOLS_PG_Ballistic(PropertyGroup):
    method: EnumProperty(
        name="Method",
        items=[('MUSCLE', "Muscle Sim",
                "The keyed animation played by a body with muscles: masses, "
                "muscles pulling to the keys (Stiffness, Wobble, per body "
                "part), feet on the floor, gravity. Loose parts lag and "
                "wobble, landings load the legs, jumps fly on their own "
                "momentum. Every part of the body changes. Auto-Rig Pro "
                "bipeds", 'FORCE_HARMONIC', 0),
               ('QUICK', "Quick",
                "Only the hips are corrected: balance point over the feet, "
                "no falling faster than gravity, jumps on a gravity arc with "
                "constant spin. The limbs keep their keys", 'PHYSICS', 1)],
        default='MUSCLE')
    root_bone: StringProperty(
        name="Root Control", default="c_root_master.x",
        description="Control that moves the whole body (ARP: c_root_master.x). "
                    "The corrections are keyed on it")
    contact_bones: StringProperty(
        name="Contact Bones", default="c_foot_ik.l, c_foot_ik.r, c_toes.l, c_toes.r",
        description="Comma-separated bones that touch the ground. A bone is "
                    "planted while it is near its lowest point in the range; "
                    "frames with none planted are in the air. Missing names "
                    "are ignored")
    contact_height: FloatProperty(
        name="Contact Height", default=0.03, min=0.0, soft_max=0.2,
        subtype='FACTOR',
        description="How far above its lowest point a contact bone still "
                    "counts as planted (fraction of the character's height)")
    gravity: FloatProperty(
        name="Gravity", default=9.81, min=0.0, soft_max=30.0, unit='ACCELERATION',
        description="m/s^2, for Keep Timing / Keep Height and the Muscle "
                    "Sim body. Lower = moon jump, higher = snappier. Scene "
                    "unit scale is respected")
    strength: FloatProperty(
        name="Strength", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Blend between the keyed (0) and physical (1) motion")
    from_original: BoolProperty(
        name="Start From Original", default=True,
        description="Every press rebuilds from the animation as it was before "
                    "the first Physics Pass (<name>_before_physics), so "
                    "settings can be tweaked and pressed again. Off: apply on "
                    "top of the current keys (keeps edits made after a pass)")

    # In the air
    do_air: BoolProperty(
        name="Jumps", default=True,
        description="Airborne frames: the centre of mass follows a gravity "
                    "parabola")
    timing: EnumProperty(
        name="Timing",
        items=[('KEEP_BOTH', "Keep Both",
                "Keep the keyed airtime AND height: the gravity is fitted to "
                "them (the report gives it), only the shape of the arc and the "
                "spin are made physical. Safe for stylised game jumps"),
               ('KEEP_TIMING', "Keep Timing",
                "Keep the keyed airtime; the jump height follows from Gravity"),
               ('KEEP_HEIGHT', "Keep Height",
                "Keep the keyed jump height; the airtime is retimed to match "
                "Gravity (keys after the landing shift, the scene end moves)")],
        default='KEEP_HEIGHT')
    fix_spin: BoolProperty(
        name="Spin", default=True,
        description="Constant angular momentum in the air (a body can't start "
                    "or stop spinning mid-air), still landing at the keyed "
                    "orientation")

    # On the ground
    do_balance: BoolProperty(
        name="Balance", default=True,
        description="Shift the hips so the balance point stays over the "
                    "planted feet")
    do_push: BoolProperty(
        name="Push", default=True,
        description="Raise / lower the hips so the body never falls faster "
                    "than gravity while a foot is down (fast drops start "
                    "earlier)")
    foot_size: FloatProperty(
        name="Foot Size", default=0.03, min=0.0, soft_max=0.15, subtype='FACTOR',
        description="How far around the foot bones the sole reaches (fraction "
                    "of the character's height). The balance point may sit "
                    "anywhere over this area")
    min_push: FloatProperty(
        name="Min Push", default=0.05, min=0.0, max=1.0, subtype='FACTOR',
        description="Least the ground must push, as a fraction of body weight. "
                    "0 = the body may free-fall with a foot down")
    friction: FloatProperty(
        name="Grip", default=0.8, min=0.0, soft_max=2.0,
        description="Friction coefficient between feet and ground (0.8 = shoe "
                    "on dry ground, 0.1 = ice). Muscle Sim: the feet really slide "
                    "above it. Quick: the report warns that they would slip "
                    "(not fixed)")
    accel_smoothing: FloatProperty(
        name="Smoothing", default=1.0, min=0.0, soft_max=4.0,
        description="Frames of smoothing on accelerations, so a single sharp "
                    "key doesn't count as a problem")

    show_helpers: BoolProperty(
        name="Show COM & Balance Point", default=False,
        description="Key two empties: the centre of mass and the balance point "
                    "on the ground. Turn on their motion paths to see them")
    show_advanced: BoolProperty(name="Advanced", default=False)
    report: StringProperty(
        name="Last Report", default="",
        description="What the last Physics Pass found and changed")


def settings(context, ob=None):
    """The Physics Pass settings: the active armature's animation keeps its
    own (each animation is tuned on its own); the scene's when there is
    no animation."""
    ob = ob if ob is not None else context.active_object
    ad = getattr(ob, "animation_data", None)
    a = ad.action if ad else None
    if a is not None and hasattr(a, "arantools_ballistic"):
        return a.arantools_ballistic
    return context.scene.arantools_ballistic


def _prepare(context, ob, op):
    st = settings(context, ob)
    action = ob.animation_data.action if ob.animation_data else None
    if action is None:
        op.report({'ERROR'}, "The armature has no action.")
        return None
    if st.root_bone not in ob.pose.bones:
        op.report({'ERROR'}, f"Root control '{st.root_bone}' not found.")
        return None
    ctrls = [n for n in _names(st.contact_bones) if n in ob.pose.bones]
    if not ctrls:
        op.report({'ERROR'}, "None of the Contact Bones exist on this rig.")
        return None
    # Contacts are read from the real (deform) feet on the controls' sides:
    # an IK target can sit on the floor while the leg can't reach it yet.
    sides = {_side(n) for n in ctrls}
    contacts = [b.name for b in ob.data.bones
                if b.use_deform and _category(b.name) == 'FOOT'
                and _side(b.name) in sides] or ctrls
    mass = mass_model(ob)
    if not mass:
        op.report({'ERROR'}, "The armature has no deform bones (mass model).")
        return None
    scene = context.scene
    fps = scene.render.fps / scene.render.fps_base
    unit = scene.unit_settings.scale_length or 1.0
    f0, f1 = _scene_range(scene)
    return dict(st=st, action=action, contacts=contacts, mass=mass,
                dt=1.0 / fps, fps=fps, g=st.gravity / unit,
                frames=list(range(f0, f1 + 1)),
                tol=st.contact_height * _character_height(ob), unit=unit)


def _describe(s, flights, P):
    lines = []
    for a, b in flights:
        T = (b - a) * P['dt']
        h = _apex(s, a, b)
        line = f"Jump f{s.frames[a]}-{s.frames[b]}: {b - a} fr"
        if h > 1e-6 and P['g'] > 0:
            T_real = math.sqrt(8.0 * h / P['g'])
            ratio = T / T_real
            feel = ("floaty" if ratio > 1.1 else
                    "too fast" if ratio < 0.9 else "ok")
            g_fit = 8.0 * h / (T * T)
            line += (f", {h * P['unit']:.2f} m high: {feel} for Gravity "
                     f"(real airtime {T_real * P['fps']:.0f} fr), "
                     f"implies g {g_fit * P['unit']:.1f}")
        else:
            line += ", no rise"
        lines.append(line)
    return lines


def run_air(context, ob, P):
    return drain(run_air_steps(context, ob, P))


def _hovered(flights, s, hover):
    """Flights that overlap no hover range (frames something else holds the
    body up: no gravity arc there, no retiming), and how many were left."""
    keep = [(a, b) for a, b in flights
            if not any(s.frames[a] <= e and s.frames[b] >= h for h, e in hover)]
    return keep, len(flights) - len(keep)


def run_air_steps(context, ob, P):
    """Jumps: COM on a parabola + constant spin, written on the root and the
    controls that don't follow it. Returns report lines (a step generator).

    P['hover']: [[start, end]] frames held up by something else: flights
    touching them are left as keyed. Every retime moves those ranges along;
    the frame maps are appended to P['maps'] (functions, in order).
    P['also'] goes to the first sampling (see _sample_steps); P['changed'] is
    set once the action is changed."""
    st = P['st']
    action = P['action']
    scene = context.scene
    timing = P.get('timing') or st.timing
    hover = P.setdefault('hover', [])
    maps = P.setdefault('maps', [])
    s = yield from _part(_sample_steps(context, ob, P['frames'], P['mass'],
                                       P['contacts'], [], also=P.get('also')),
                         0.0, 0.35)
    flights, edge = _flights(_contact_mask(s, P['tol']))
    flights, held = _hovered(flights, s, hover)
    if held:
        P['held'] = held
    if not flights:
        return [("Jumps: none outside the hover frames." if held else
                 "Jumps: none found (no frames with every contact lifted).")]
    P['changed'] = True          # retimed and / or arcs written below
    notes = _describe(s, flights, P)

    if timing == 'KEEP_HEIGHT' and P['g'] > 0:
        shift = 0
        for a, b in reversed(flights):
            h = _apex(s, a, b)
            if h <= 1e-6:
                continue
            new_len = max(2, round(math.sqrt(8.0 * h / P['g']) * P['fps']))
            if new_len != b - a:
                mx = _retime(action, s.frames[a], s.frames[b], new_len)
                maps.append(mx)
                for r in hover:
                    r[0], r[1] = mx(r[0]), mx(r[1])
                shift += new_len - (b - a)
        if shift:
            if scene.frame_end >= s.frames[flights[-1][1]]:
                scene.frame_end += shift
            f0, f1 = _scene_range(scene)
            P['frames'] = list(range(f0, f1 + 1))
            notes.append(f"Retimed: the clip is {shift:+d} frames.")

    driven = yield from _part(
        _driven_bones_steps(context, ob, action, st.root_bone), 0.35, 0.4)
    s = yield from _part(_sample_steps(context, ob, P['frames'], P['mass'],
                                       P['contacts'], driven), 0.4, 0.8)
    flights, edge = _flights(_contact_mask(s, P['tol']))
    flights, _held = _hovered(flights, s, hover)

    # How much of the body's correction each IK foot / hand takes: none while
    # it is near its lowest point (on the floor: it leaves and lands on the
    # keyed frames, no pop), all of it once lifted Limb Clearance above.
    # Carried rigidly they popped off / onto the floor; blended by time they
    # followed the keyed hang instead of the new arc.
    mw = ob.matrix_world
    clear = max(1e-6, _LIMB_CLEARANCE * _character_height(ob))
    limb_w = {}
    for name in driven:
        z = np.array([(mw @ pm).translation.z for pm, *_r in s.drv[name]])
        u = np.clip((z - z.min()) / clear, 0.0, 1.0)
        limb_w[name] = u * u * (3.0 - 2.0 * u)

    worst_spin = 0.0
    for n_fl, (a, b) in enumerate(flights):
        yield ("Jump arcs", 0.8 + 0.2 * n_fl / len(flights))
        g = P['g']
        if timing == 'KEEP_BOTH':
            h = _apex(s, a, b)
            T = (b - a) * P['dt']
            if h > 1e-6:
                g = 8.0 * h / (T * T)
        dcs = _com_targets(s, a, b, P['dt'], g, st.strength)
        if st.fix_spin:
            thetas = _spin_correction(s, a, b, P['dt'], st.strength)
        else:
            thetas = [np.zeros(3)] * (b - a + 1)
        for k in range(b - a + 1):
            worst_spin = max(worst_spin, float(np.linalg.norm(thetas[k])))
        for name in driven:
            pb = ob.pose.bones[name]
            G_list = []
            for k, i in enumerate(range(a, b + 1)):
                w = 1.0 if name == st.root_bone else limb_w[name][i]
                G_list.append(_rigid(Vector(s.com[i]), Vector(dcs[k]),
                                     thetas[k], w))
            rows = _rows_for(ob, pb, s.drv[name], a, b, s.frames, G_list)
            _write_bone(ob, action, name, rows, s.frames[a], s.frames[b])

    scene.frame_set(scene.frame_current)
    if st.fix_spin:
        notes.append(f"Spin corrected up to {math.degrees(worst_spin):.0f} deg.")
    if edge:
        notes.append(f"{edge} airborne part(s) at the range ends skipped.")
    print("[Physics] moved with the body in the air:", ", ".join(driven))
    return notes


_LIMB_CLEARANCE = 0.1  # x character height: an IK foot / hand this far up moves with the body


def _rigid(c, d, theta, w):
    """Rotate by w*theta about the COM c, then move by w*d (world 4x4)."""
    ang = float(np.linalg.norm(theta)) * w
    R = (Matrix.Rotation(ang, 4, Vector(theta / np.linalg.norm(theta)))
         if ang > 1e-9 else Matrix.Identity(4))
    return Matrix.Translation(c + d * w) @ R @ Matrix.Translation(-c)


def _key_empty(context, name, frames, pts, display, ob=None):
    """An empty keyed on `pts` (world) every frame - for motion paths."""
    ob = ob or context.active_object
    emp = bpy.data.objects.get(name)
    if emp is None:
        emp = bpy.data.objects.new(name, None)
        emp.empty_display_type = display
        emp.empty_display_size = 0.05
        coll = ob.users_collection[0] if ob.users_collection else \
            context.scene.collection
        coll.objects.link(emp)
    if emp.animation_data:
        emp.animation_data_clear()
    for f, c in zip(frames, pts):
        emp.location = c
        emp.keyframe_insert('location', frame=f)


classes = [ARANTOOLS_PG_Ballistic]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_ballistic = PointerProperty(
        type=ARANTOOLS_PG_Ballistic)
    bpy.types.Action.arantools_ballistic = PointerProperty(
        type=ARANTOOLS_PG_Ballistic)
    from .anim_backup import CARRY
    if "arantools_ballistic" not in CARRY:
        CARRY.append("arantools_ballistic")


def unregister():
    if hasattr(bpy.types.Action, 'arantools_ballistic'):
        del bpy.types.Action.arantools_ballistic
    if hasattr(bpy.types.Scene, 'arantools_ballistic'):
        del bpy.types.Scene.arantools_ballistic
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
