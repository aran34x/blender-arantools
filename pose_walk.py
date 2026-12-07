"""Pose to Pose - the motion between a few key poses (procedural in-betweening).

The artist keys the whole character in a few poses, anywhere on the floor
or in the air. The button fills the frames between them:

  1. Key poses (key_frames): the frames where most of the keyed controls
     have a key. Each is read off the rig as body segments
     (muscle_sim.key_reader), so it doesn't matter which controls posed it.
     A pose with both feet clear of the floor (ground_of) is in the air.
  2. Stretches (stretches): JUMP - poses in the air between two on the
     floor; HOLD - the feet stay (a pose change on the spot); WALK - the
     feet stand somewhere else. Walks that pass a pose without stopping or
     turning back are ONE walk on a curved line through those poses
     (_Path), the hips passing each at its time.
  3. The body between the poses (Track): every joint on a curve through
     its key values. The motion runs through a pose at speed, only what
     turns round there stops; the first / last pose, a pose keyed twice and
     Stop at Each Pose are come to rest on. Arms, hands and head trail the
     body between the poses and are on every key pose on its frame
     (Overlap).
  4. plan (WALK): how many steps and how long from the distance and the
     time (human walking keeps step length / step rate constant,
     WALK_RATIO), the turns, which foot first; every step lands under the
     hips' place half a step later; the last two land on the next pose's
     feet. A run (Gait): a time per step boundary with neither foot down,
     the feet landing nearer under the body, hips lower and bouncing, a
     higher swing, bent arms, the torso leaning in. The numbers (step
     length and rate, the hips' up and down, how far and when arms and
     elbows swing, heel strike, a run's step time and time on the foot)
     are measured on motion capture of people walking and running.
     plan_jump (JUMP): as high as the highest pose in the air (higher if
     the others wouldn't be in the air): a dip, the push, a free fall's
     curve, the landing taken up by the legs; the feet go through the
     air poses' places against the hips.
  5. Per frame (generate): the hips on their line (lowered where a leg
     wouldn't reach, up and down with every step), the feet planted or
     swinging (heel rolls up before it leaves as far as the leg asks, a
     walking foot lands on the heel, toes up), legs solved onto them, the upper
     body from the Track with the walk on top: hips swing and drop, the
     spine takes it back, the arm swing running down the arm (upper arm,
     forearm, hand each later). Relax Arms, Natural Motion (steps that
     differ, lean from the hips' acceleration and into a bend, head turning
     first, slow wander) - all zero on a key pose's frame.
     Hips that aren't thrown about (_heavy, Physics on): where a pose
     change asks more acceleration of the hips than a body gives, they set
     off earlier and arrive later; the arms keep their timing.
  6. Physics (on by default): the Physics Pass' maths on those frames
     (muscle_sim.math_steps) - balance over the planted feet, force
     limits, loose parts lagging and settling (Loose Arms: softer arm
     muscles). Then: an arm the poses move fast keeps the generated motion
     (firm: muscles tense for a strike), and where the result ran away
     from the generated motion that is kept (tame).
  7. Keys on every frame, on the controls (muscle_sim.writeback_steps).

One button, the Physics Pass' job runner (the viewport stays live, Esc
cancels). The poses are kept as <name>_before_inbetween (hidden like the
other tools' backups); every press rebuilds from them, Restore Poses brings
them back (the result is kept as <name>_inbetween).

Fix Impossible Timing (on by default): a stretch that can't be done in its
frames (too fast for a walk or a run, a jump with no time to push off or
land) gets the frames it needs (fit_times); the action's keys and the
scene's end frame move along.

Not built: stairs / slopes (one flat floor), poses that aren't on the feet
(sitting, lying, on the hands), hand / finger motion of their own.
"""

import bisect
import math
import random
import time

import bpy
import numpy as np
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       IntProperty, StringProperty)
from bpy.types import Operator, PropertyGroup
from mathutils import Quaternion, Vector

from . import anim_backup as AB
from . import ballistic as B
from . import muscle_core as MC
from . import muscle_sim as MS
from . import physics_corrector as PC
from . import physics_pass as PP
from .animation import _iter_action_fcurves

TAG = "inbetween"

REF_LEG = 0.9          # m: the leg length the numbers below are for
WALK_RATIO = 0.43      # step length (m) / step rate (1/s) of human walking
STEP_MAX = 1.1         # longest step (x leg length)
TS_SLOW = 0.9          # s: the slowest step (more time than that is waited)
TS_SMALL = 0.45        # s: a small step (on the spot, a shuffle)
TS_FAST = 0.28         # s: steps quicker than this are a run
TS_QUICK = 0.17        # s: the quickest single step (a lunge, a shuffle)
V_FAST = 2.0           # m/s: faster than this is a run
V_FIT = 1.5            # m/s: the walk a too fast stretch is retimed to
TS_FIT = 0.36          # s:   ... and its quickest step
LONG = 1.6             # m: further than this the body turns to walk forwards
TURN_STEP = math.radians(50.0)   # most one step turns the body
TURN_WALK = math.radians(90.0)   # the turn the first / last walking steps
#                                  take; the rest is turned on the spot
WIDTH = 0.07           # a walking foot's distance from the body's line (x leg)
TOE_OUT = math.radians(7.0)
HEEL_ROLL = math.radians(60.0)   # most a heel comes up before the foot leaves
HEEL_GATE = 0.25       # ... all of it once the foot is this far (x leg)
#                        behind the hip. The heel comes up as far as the leg
#                        behind needs: to still reach, and just before the
#                        foot leaves to bend the knee towards LIFT_BEND - a
#                        leg length that only gets shorter, so the knee bends
#                        once, into the swing (on a timer it bent, stretched
#                        and bent again)
LIFT_BEND = 0.945      # hip - ankle distance (x leg) a foot leaves the floor
#                        with where the heel can give it (knee about 38 deg)
STEP_UP = (0.035, 0.05)          # m: swing height, + this for a full stride
SOFT = 0.985           # most a walking leg straightens (x its length)
CROUCH = 0.03          # hips lowered while walking (x leg): soft knees, less bob
BACK = (0.02, 0.02)    # a walking foot lands this far back of the hips'
#                        place: m + this share of the step (measured: a
#                        foot leaves about 3 cm further behind the hip than
#                        it lands ahead of it)
WALK_BOB = 0.55        # the hips' up and down while walking, x what stiff
#                        legs would give (step^2 / 8 leg): highest over the
#                        standing foot, lowest between two steps
SWING_LEAD = 0.6       # a swinging foot leaves at this share of the hips' speed
PELVIS_YAW = math.radians(5.0)
PELVIS_ROLL = math.radians(3.0)
CHEST_YAW = math.radians(4.0)
ARM_SWING = math.radians(17.0)   # at a step of 0.8 leg lengths; x (step /
ARM_POW = 2.5                    # that) ^ ARM_POW: long strides swing far more
ELBOW = 0.4            # elbow bend per forward arm swing
ARM_BEND = math.radians(14.0)    # elbow of an arm that hangs
HAND_TURN = math.radians(22.0)   # ... its palm turned back this far
HEEL_STRIKE = math.radians(28.0)  # toes up when a full walking step lands
T_STRIKE = 0.09        # s: ... flat this long after
LEAN = (0.4, math.radians(2.5))  # torso lean: share of what the hips'
#                                  acceleration asks, + this at a brisk walk
HEAD_LEAD = 0.5        # s: the head looks where the body faces this much later
HEAD_TURN = math.radians(35.0)   # ... at most
BANK = 0.6             # torso lean into a bend: share of what it asks
FORE_LAG = 0.8         # the forearm trails the upper arm's swing, the hand
HAND_LAG = 1.0         # the forearm's (x how far behind they are)
# a run (speeds x sqrt(leg length / REF_LEG))
V_RUN = (1.7, 5.5, 4.5)          # m/s: slowest, fastest, what a too fast one
#                                  is retimed to
RUN_CROUCH = 0.02      # hips lowered (x leg)
RUN_BOB = 0.04         # m: up and down, half of it
RUN_UP = 0.30          # the foot comes up this far behind (x leg)
# arm swing of a run: at an easy jog (2.75 m/s), + per m/s faster
RUN_SWING = (math.radians(16.0), math.radians(14.0))
RUN_ELBOW = math.radians(97.0)
RUN_LEAN = math.radians(9.0)
# the most a standing body's hips are thrown about (Physics on): m/s2 along
# the floor (x leg length / REF_LEG), m/s2 up / down, rad/s2 turning
A_HIPS = (5.0, 9.0, 40.0)
# an arm moved this fast (rad/s, shoulder + elbow) is moved on purpose: its
# muscles are tense, Physics doesn't loosen it (none below the first, all
# of it above the second)
FIRM = (math.radians(500.0), math.radians(900.0))

Z = Vector((0.0, 0.0, 1.0))
X = Vector((1.0, 0.0, 0.0))


def _clamp(u, a=0.0, b=1.0):
    return a if u < a else b if u > b else u


def _smooth(u):
    u = _clamp(u)
    return u * u * (3.0 - 2.0 * u)


def _minjerk(u):
    u = _clamp(u)
    return u * u * u * (10.0 - 15.0 * u + 6.0 * u * u)


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _lerp(a, b, t):
    return a + (b - a) * t


def _rz(a):
    return Quaternion(Z, a)


def _fwd(psi):
    return Vector((math.cos(psi), math.sin(psi), 0.0))


def _left(psi):
    return Vector((-math.sin(psi), math.cos(psi), 0.0))


def _knots(pts, w):
    """Smooth steps through (w, value) points."""
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        if w <= b:
            return va + (vb - va) * _smooth((w - a) / (b - a))
    return pts[-1][1]


# foot pitch over a swing (x the heel roll it left with): toes down, level,
# toes up before the landing, flat on it
_PITCH = ((0.0, 1.0), (0.12, 1.12), (0.5, 0.0), (0.82, -0.4), (1.0, 0.0))
_PITCH_RUN = ((0.0, 1.0), (0.3, 1.3), (0.7, 0.2), (0.9, -0.25), (1.0, 0.0))


# ---------------------------------------------------------------------------
# The rig, as the generator needs it
# ---------------------------------------------------------------------------

class Model:
    """Feet, hips and arms of a muscle_sim.Rig. rest: {segment: (COM,
    rotation)} in the rest pose (world)."""

    def __init__(self, rig, rest):
        self.rig = rig
        self.legs = PC.Legs(rig)
        self.side = {}
        fw = Vector()
        for s in ('l', 'r'):
            L = self.legs.sides[s]
            foot = rig.bodies[L['foot']]
            pts = [c.r for c in rig.soles if c.b is foot]   # heel x2, ball x2
            heel, ball = (pts[0] + pts[1]) * 0.5, (pts[2] + pts[3]) * 0.5
            fwd = (ball - heel).normalized()
            xr, qr = rest[f'foot.{s}']
            f = qr @ fwd
            yaw = math.atan2(f.y, f.x)
            f.z = 0.0
            fw += f.normalized()
            jto = L['jto']
            # the foot rolls about the toe joint (the toes stay down)
            piv = jto.rp.copy() if jto is not None else ball.copy()
            floor_r = (xr + qr @ pts[0]).z
            # toe joint -> toe tip, along the floor (rest pose)
            toe = 0.08
            toe_pts = []
            if L['toes'] is not None:
                toes = rig.bodies[L['toes']]
                toe_pts = [c.r for c in rig.soles if c.b is toes]
                xt, qt = rest[f'toes.{s}']
                tips = [xt + qt @ c.r for c in rig.soles if c.b is toes]
                if tips:
                    dv = (tips[0] + tips[-1]) * 0.5 - (xr + qr @ piv)
                    toe = max(math.hypot(dv.x, dv.y), 0.02)
            js = L['js']
            u = (js.rp - L['jt'].rc).normalized()           # hip -> knee
            knee = (u.cross(js.axis).normalized()
                    if js.limit == MC.LIMIT_HINGE else None)
            self.side[s] = dict(
                L=L, fwd=fwd, sole=pts, piv=piv, piv_h=(xr + qr @ piv).z - floor_r,
                ank_h=(xr + qr @ L['jf'].rc).z - floor_r, toe_pts=toe_pts,
                heel=max((piv - heel).dot(fwd), 0.02),   # toe joint -> heel
                toe=toe,
                flat=_rz(-yaw) @ qr,          # flat on the floor, heading +X
                toes_flat=(_rz(-yaw) @ rest[f'toes.{s}'][1]
                           if L['toes'] is not None else None),
                len=L['L1'] + L['L2'], knee=knee)
        jl, jr = self.legs.sides['l']['jt'], self.legs.sides['r']['jt']
        self.lat = jl.rp - jr.rp               # right hip -> left hip (pelvis)
        _x, qr = rest[rig.segs[0].name]
        f0 = (qr @ self.lat).cross(Z)
        self.fsign = 1.0 if f0.dot(fw) >= 0.0 else -1.0
        self.leg = 0.5 * (self.side['l']['len'] + self.side['r']['len'])
        self.sc = self.leg / REF_LEG
        self._sub = {}
        # the pole controls' upper limbs
        self.pole_up = {}
        for s in ('l', 'r'):
            self.pole_up[f'c_leg_pole.{s}'] = f'thigh.{s}'
            self.pole_up[f'c_arms_pole.{s}'] = f'uparm.{s}'
        # an arm that hangs beside the body, from the rest pose: the upper
        # arm's rotation against the chest, the forearm's against the upper
        # arm, the hand's against the forearm
        self.hang = {}
        self.noise = Noise()
        psi_r = self.heading(rest[rig.segs[0].name][1])
        base = 'chest' if 'chest' in rig.index else rig.segs[0].name
        for s, sgn in (('l', 1.0), ('r', -1.0)):
            up, fo, ha = f'uparm.{s}', f'forearm.{s}', f'hand.{s}'
            ju, jf = rig.parent_of.get(up), rig.parent_of.get(fo)
            if ju is None or jf is None:
                continue
            qu = rest[up][1]
            dv = qu @ (jf.rp - ju.rc)               # shoulder -> elbow
            if dv.length < 1e-6:
                continue
            g = (-Z + _left(psi_r) * (0.10 * sgn)
                 + _fwd(psi_r) * 0.04).normalized()
            R = dv.normalized().rotation_difference(g)
            # the forearm in line with the upper arm (a rest pose's elbow
            # is often bent; ARM_BEND is added when it hangs)
            qf = rest[fo][1]
            jh = rig.parent_of.get(ha)
            if jh is not None:
                df = qf @ (jh.rp - jf.rc)           # elbow -> wrist
                if df.length > 1e-6:
                    qf = df.normalized().rotation_difference(
                        dv.normalized()) @ qf
            self.hang[s] = dict(
                base=base, up=rest[base][1].conjugated() @ R @ qu,
                fore=qu.conjugated() @ qf,
                hand=(rest[fo][1].conjugated() @ rest[ha][1]
                      @ Quaternion((-jh.rc).normalized(), sgn * HAND_TURN)
                      if jh is not None and jh.rc.length > 1e-6 else None))

    def heading(self, q):
        """Where a pelvis rotation faces (rad about Z, from +X)."""
        f = (q @ self.lat).cross(Z) * self.fsign
        return math.atan2(f.y, f.x)

    def foot_yaw(self, s, q):
        f = q @ self.side[s]['fwd']
        return math.atan2(f.y, f.x)

    def flat_hold(self, s, pos, yaw, floor):
        """A foot flat on the floor: its toe joint over pos, heading yaw."""
        d = self.side[s]
        return dict(ball=Vector((pos.x, pos.y, floor + d['piv_h'])),
                    q=_rz(yaw) @ d['flat'],
                    tq=(_rz(yaw) @ d['toes_flat']
                        if d['toes_flat'] is not None else None),
                    yaw=yaw)

    def turn(self, row, name, R):
        """Rotate segment `name` and all that hangs on it about its joint."""
        rig = self.rig
        j = rig.parent_of.get(name)
        if j is None:
            return
        sub = self._sub.get(name)
        if sub is None:
            sub = self._sub[name] = [rig.index[b.name] for b in j.sub]
        ip = rig.index[j.p.name]
        P = row[ip][0] + row[ip][1] @ j.rp
        for i in sub:
            x, q = row[i]
            row[i] = [P + R @ (x - P), (R @ q).normalized()]


class Noise:
    """Slow, smooth wander that repeats for a seed: per channel three sines
    with their own rates and phases, about -1 .. 1."""

    def __init__(self):
        self.ch = {}

    def __call__(self, seed, name, t):
        c = self.ch.get((seed, name))
        if c is None:
            r = random.Random(f"{seed}:{name}")
            c = self.ch[(seed, name)] = [
                (r.uniform(0.7, 1.3) * f, r.uniform(0.0, 2.0 * math.pi), a)
                for f, a in ((0.13, 0.5), (0.29, 0.33), (0.67, 0.17))]
        return sum(a * math.sin(2.0 * math.pi * f * t + ph) for f, ph, a in c)


class Pose:
    pass


def key_pose(M, row, frame, t, poles):
    """A key pose as the generator uses it. poles: {pole control: world
    position}."""
    rig = M.rig
    P = Pose()
    P.frame, P.t = frame, t
    x0, q0, rels = MS._reduced(rig, row)
    P.psi = M.heading(q0)
    P.p = Vector((x0.x, x0.y, 0.0))
    P.h = x0.z
    P.qloc = _rz(-P.psi) @ q0
    P.rels = rels
    P.foot, P.reach, P.home = {}, {}, {}
    f, l = _fwd(P.psi), _left(P.psi)
    for s in ('l', 'r'):
        d = M.side[s]
        L = d['L']
        x, q = row[L['foot']][0], row[L['foot']][1]
        h = dict(ball=x + q @ d['piv'], q=q,
                 tq=row[L['toes']][1] if L['toes'] is not None else None,
                 yaw=M.foot_yaw(s, q))
        P.foot[s] = h
        H, _K, A = PC._leg_points(L, row)
        P.reach[s] = (A - H).length / d['len']
        rel = h['ball'] - P.p
        P.home[s] = (rel.dot(f), rel.dot(l), _wrap(h['yaw'] - P.psi))
    P.lead = (P.foot['l']['ball'] - P.foot['r']['ball']).dot(f)
    # how high the lower foot's sole is, toes included: a foot on its
    # toes stands (mark_air)
    P.low = min(min([(row[M.side[s]['L']['foot']][0]
                      + row[M.side[s]['L']['foot']][1] @ c).z
                     for c in M.side[s]['sole']]
                    + [(row[M.side[s]['L']['toes']][0]
                        + row[M.side[s]['L']['toes']][1] @ c).z
                       for c in M.side[s]['toe_pts']])
                for s in ('l', 'r'))
    P.air = False
    P.pole = {}
    for name, pos in poles.items():
        up = M.pole_up.get(name)
        if up in rig.index:
            xu, qu = row[rig.index[up]][0], row[rig.index[up]][1]
            P.pole[name] = qu.conjugated() @ (pos - xu)
    return P


def ground_of(rig, keys):
    """Floor height from a few key poses: the height most of them have
    their lowest sole on (one pose with a toe sunk into the floor doesn't
    lower it, poses in the air don't raise it)."""
    soles = [c for c in rig.contacts if c.rad == 0.0]
    lows = [min((keys[k][rig.index[c.b.name]][0]
                 + keys[k][rig.index[c.b.name]][1] @ c.r).z for c in soles)
            for k in range(len(keys))]
    return max(lows, key=lambda v: (sum(abs(w - v) < 0.03 for w in lows), -v))


def mark_air(M, poses, floor):
    """Which key poses are in the air: both feet clear of the floor."""
    for P in poses:
        P.air = P.low - floor > 0.05 * M.sc
        if P.air:
            continue
        # how far the legs may stretch while walking from this pose: as far
        # as standing at its hip height takes (a pose caught mid-stride has
        # its legs apart, not bent: the walk from it isn't a crouch)
        q0 = _rz(P.psi) @ P.qloc
        x0 = Vector((P.p.x, P.p.y, P.h))
        for s in ('l', 'r'):
            d = M.side[s]
            Hz = (x0 + q0 @ d['L']['jt'].rp).z
            P.reach[s] = max(P.reach[s], min(1.0, (Hz - floor - d['ank_h'])
                                              / d['len']))


# ---------------------------------------------------------------------------
# The body between the key poses
# ---------------------------------------------------------------------------

def _rv(q):
    """A rotation as a rotation vector (the short way round)."""
    w, v = q.w, np.array((q.x, q.y, q.z))
    if w < 0.0:
        w, v = -w, -v
    s = float(np.linalg.norm(v))
    return v * (2.0 * math.atan2(s, w) / s) if s > 1e-12 else np.zeros(3)


def _qv(r):
    return MS._rotvec(Vector((float(r[0]), float(r[1]), float(r[2]))))


def _slope(dp, dn, tp, tn):
    """Speed through a key pose from the change before it (dp in tp s) and
    after it (dn in tn s): none where the motion turns round, else between
    the two, held to what doesn't overshoot."""
    a, b = dp / tp, dn / tn
    if float(a @ b) <= 0.0:
        return np.zeros(len(dn))
    m = (a * tn + b * tp) / (tp + tn)
    lm = float(np.linalg.norm(m))
    lim = 2.5 * min(float(np.linalg.norm(a)), float(np.linalg.norm(b)))
    return m * (lim / lm) if lm > lim else m


def _same(M, A, B):
    """Two key poses that are one pose held."""
    sc = M.sc
    worst = max([MC.rot_error(a, b).length for a, b in zip(A.rels, B.rels)]
                + [MC.rot_error(A.qloc, B.qloc).length], default=0.0)
    return (worst < math.radians(3.0) and (B.p - A.p).length < 0.02 * sc
            and abs(B.h - A.h) < 0.02 * sc
            and abs(_wrap(B.psi - A.psi)) < math.radians(2.0))


# overlap: how much later (s) a part follows the pose change than the hips
_LAG = {'hand': 0.09, 'forearm': 0.06, 'uparm': 0.03, 'clav': 0.015,
        'head': 0.04, 'neck': 0.02, 'chest': 0.01}
_FINGERS = ('index', 'middle', 'ring', 'pinky', 'thumb')


class Body:
    pass


class Track:
    """The key poses as one motion: every joint (and the hips' place,
    height, heading ...) on a curve through its key values. A pose the
    motion stops on (the first, the last, a pose held, Stop at Each Pose) is
    eased into and out of; any other is moved through at speed, except by
    the parts that turn round there. Arms, hands and head follow a moment
    later than the hips (overlap)."""

    def __init__(self, M, poses, st):
        rig = M.rig
        N = len(poses)
        self.t = [P.t for P in poses]
        self.dt = [b - a for a, b in zip(self.t, self.t[1:])]
        same = [_same(M, a, b) for a, b in zip(poses, poses[1:])]
        self.stops = [i in (0, N - 1) or st.flow == 'STOP'
                      or same[i - 1] or same[i] for i in range(N)]
        # the hips' place and heading: steps and jumps start and end at
        # rest, so they only run through a pose between two pose changes
        # on the spot
        self.walls = [True] * N
        kinds = [None] * (N - 1)
        for kind, i0, i1 in stretches(M, poses, st):
            for i in range(i0, i1):
                kinds[i] = kind
        for i in range(1, N - 1):
            self.walls[i] = (self.stops[i] or kinds[i - 1] != 'HOLD'
                             or kinds[i] != 'HOLD')
        psi = [poses[0].psi]
        for a, b in zip(poses, poses[1:]):
            psi.append(psi[-1] + _wrap(b.psi - a.psi))
        lin = {'p': [np.array((P.p.x, P.p.y)) for P in poses],
               'psi': [np.array((v,)) for v in psi],
               'h': [np.array((P.h,)) for P in poses],
               'lead': [np.array((P.lead,)) for P in poses]}
        for s in ('l', 'r'):
            lin['reach' + s] = [np.array((P.reach[s],)) for P in poses]
            lin['home' + s] = [np.array(P.home[s]) for P in poses]
        self.poles = list(poses[0].pole)
        for n in self.poles:
            lin['pole ' + n] = [np.array(P.pole[n]) for P in poses]
        self.lin = {}
        for k, v in lin.items():
            d = [b - a for a, b in zip(v, v[1:])]
            self.lin[k] = (v, d, self._slopes(
                d, self.walls if k in ('p', 'psi') else self.stops))
        rots = [[P.qloc for P in poses]] + [[P.rels[j] for P in poses]
                                            for j in range(len(rig.joints))]
        self.rot = []
        for qs in rots:
            d = [_rv(a.conjugated() @ b) for a, b in zip(qs, qs[1:])]
            self.rot.append((qs, d, self._slopes(d)))
        self.lag = []
        for j in rig.joints:
            b = j.c.name.split('.')[0]
            self.lag.append(0.11 if b.startswith(_FINGERS) else _LAG.get(b, 0.0))
        self.overlap = st.overlap
        self.fix = None         # (_heavy: what the hips are moved by)

    def _slopes(self, d, stops=None):
        stops = self.stops if stops is None else stops
        z = np.zeros(len(d[0]))
        return [z if stops[i]
                else _slope(d[i - 1], d[i], self.dt[i - 1], self.dt[i])
                for i in range(len(d) + 1)]

    def _seg(self, tt):
        t = self.t
        i = min(max(bisect.bisect_right(t, tt) - 1, 0), len(t) - 2)
        return i, _clamp((tt - t[i]) / self.dt[i]), self.dt[i]

    @staticmethod
    def _h(u, d, m0, m1, dt):
        u2 = u * u
        u3 = u2 * u
        return (d * (3.0 * u2 - 2.0 * u3)
                + (m0 * (u3 - 2.0 * u2 + u) + m1 * (u3 - u2)) * dt)

    def _linv(self, k, tt):
        v, d, m = self.lin[k]
        i, u, dt = self._seg(tt)
        return v[i] + self._h(u, d[i], m[i], m[i + 1], dt)

    def _rotv(self, c, tt):
        qs, d, m = self.rot[c]
        i, u, dt = self._seg(tt)
        return qs[i] @ _qv(self._h(u, d[i], m[i], m[i + 1], dt))

    def at(self, tt):
        """The body at time tt (s from the first key pose)."""
        B = Body()
        g = self._linv
        p = g('p', tt)
        B.p = Vector((float(p[0]), float(p[1]), 0.0))
        B.psi = float(g('psi', tt)[0])
        B.h = float(g('h', tt)[0])
        B.lead = float(g('lead', tt)[0])
        B.reach = {s: float(g('reach' + s, tt)[0]) for s in ('l', 'r')}
        B.home = {s: tuple(float(x) for x in g('home' + s, tt))
                  for s in ('l', 'r')}
        B.pole = {n: Vector(g('pole ' + n, tt)) for n in self.poles}
        B.qloc = self._rotv(0, tt)
        # overlap: the outer parts trail between the poses and are on every
        # key pose on its frame
        _i, u, dt = self._seg(tt)
        k = self.overlap * math.sin(math.pi * u) ** 2
        B.rels = [self._rotv(j + 1, tt - k * min(lag, 0.25 * dt) if lag else tt)
                  for j, lag in enumerate(self.lag)]
        return B


class _Path:
    """A smooth line through points on the floor (a centripetal Catmull-Rom
    spline), by its length."""

    def __init__(self, pts):
        P = [np.array((p.x, p.y), float) for p in pts]
        P = [2.0 * P[0] - P[1]] + P + [2.0 * P[-1] - P[-2]]
        u = np.linspace(0.0, 1.0, 49)[:-1, None]
        u2, u3 = u * u, u * u * u
        xs, marks = [], [0]
        for i in range(1, len(P) - 2):
            p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
            d1, d2, d3 = (max(float(np.linalg.norm(b - a)), 1e-9) ** 0.5
                          for a, b in ((p0, p1), (p1, p2), (p2, p3)))
            m1 = ((p1 - p0) / d1 - (p2 - p0) / (d1 + d2) + (p2 - p1) / d2) * d2
            m2 = ((p2 - p1) / d2 - (p3 - p1) / (d2 + d3) + (p3 - p2) / d3) * d2
            xs.append((2.0 * u3 - 3.0 * u2 + 1.0) * p1 + (u3 - 2.0 * u2 + u) * m1
                      + (3.0 * u2 - 2.0 * u3) * p2 + (u3 - u2) * m2)
            marks.append(marks[-1] + 48)
        xs.append(P[-2][None, :])
        self.xy = np.vstack(xs)
        seg = np.linalg.norm(np.diff(self.xy, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        self.L = float(self.s[-1])
        self.marks = [float(self.s[k]) for k in marks]     # the points
        tan = np.gradient(self.xy, axis=0)
        self.ang = np.unwrap(np.arctan2(tan[:, 1], tan[:, 0]))

    def at(self, s):
        if self.L < 1e-9:
            return Vector((float(self.xy[0][0]), float(self.xy[0][1]), 0.0))
        return Vector((float(np.interp(s, self.s, self.xy[:, 0])),
                       float(np.interp(s, self.s, self.xy[:, 1])), 0.0))

    def dir(self, s):
        """Where the line heads at s (rad, unwrapped along it)."""
        return float(np.interp(s, self.s, self.ang))


def _pchip(xs, ys, ends=(0.0, 0.0)):
    """A monotone curve through the knots; ends: its slope at both ends
    (held to what keeps it monotone)."""
    n = len(xs)
    h = [xs[k + 1] - xs[k] for k in range(n - 1)]
    dl = [(ys[k + 1] - ys[k]) / h[k] for k in range(n - 1)]
    d = [0.0] * n
    for k in range(1, n - 1):
        if dl[k - 1] * dl[k] > 0.0:
            w1, w2 = 2.0 * h[k] + h[k - 1], h[k] + 2.0 * h[k - 1]
            d[k] = (w1 + w2) / (w1 / dl[k - 1] + w2 / dl[k])
    d[0] = min(ends[0], 3.0 * dl[0]) if dl[0] > 0.0 else 0.0
    d[-1] = min(ends[1], 3.0 * dl[-1]) if dl[-1] > 0.0 else 0.0

    def f(x):
        x = _clamp(x, xs[0], xs[-1])
        k = min(bisect.bisect_right(xs, x) - 1, n - 2)
        u = (x - xs[k]) / h[k]
        u2 = u * u
        u3 = u2 * u
        return ((2.0 * u3 - 3.0 * u2 + 1.0) * ys[k]
                + (u3 - 2.0 * u2 + u) * h[k] * d[k]
                + (3.0 * u2 - 2.0 * u3) * ys[k + 1]
                + (u3 - u2) * h[k] * d[k + 1])
    return f


# ---------------------------------------------------------------------------
# Plan: what happens between the key poses
# ---------------------------------------------------------------------------

class Seg:
    pass


def _moved(M, A, B):
    """The feet that stand somewhere else in B than in A."""
    sc = M.sc
    return [s for s in ('l', 'r')
            if (B.foot[s]['ball'] - A.foot[s]['ball']).length > 0.05 * sc
            or abs(_wrap(B.foot[s]['yaw'] - A.foot[s]['yaw'])) > math.radians(6.0)]


def stretches(M, poses, st):
    """The key poses in stretches: [(kind, first pose, last pose)] by index.
    JUMP: poses in the air between two on the floor. HOLD: the feet stay.
    WALK: steps - and walks that pass a pose without stopping or turning
    back (Move Through Poses) are one walk on a line through those poses."""
    N = len(poses)
    air = [P.air and 0 < i < N - 1      # (a clip starts and ends on the floor)
           for i, P in enumerate(poses)]
    out = []
    i = 0
    while i < N - 1:
        if air[i + 1]:
            j = i + 1
            while air[j]:
                j += 1
            out.append(['JUMP', i, j])
            i = j
            continue
        kind = 'WALK' if _moved(M, poses[i], poses[i + 1]) else 'HOLD'
        prev = out[-1] if out else None
        if (kind == 'WALK' and prev is not None and prev[0] == 'WALK'
                and st.flow == 'THROUGH'):
            a, b, c = poses[i - 1].p, poses[i].p, poses[i + 1].p
            d1, d2 = b - a, c - b
            if (min(d1.length, d2.length) > 0.8 * M.sc
                    and d1.angle(d2) < math.radians(100.0)):
                prev[2] = i + 1
                i += 1
                continue
        out.append([kind, i, i + 1])
        i += 1
    return [tuple(o) for o in out]


def plan(M, trk, poses, i0, i1, st, floor):
    """The stretch from key pose i0 to i1 (the poses between are walked
    through): a blend on the spot, or steps - a walk or a run."""
    A, B = poses[i0], poses[i1]
    via = poses[i0 + 1:i1]
    sg = Seg()
    sg.A, sg.B, sg.i0, sg.i1, sg.trk = A, B, i0, i1, trk
    sg.T = T = B.t - A.t
    sg.steps = {'l': [], 'r': []}
    sg.note = sg.fit = None
    sg.n = 0
    sg.gait = 'WALK'
    sg.run = lambda u: 0.0
    sc, leg = M.sc, M.leg
    rt = math.sqrt(sc)
    path = _Path([P.p for P in poses[i0:i1 + 1]])
    sg.dist = dist = path.L
    sg.dpsi = dpsi = _wrap(B.psi - A.psi)
    moved = ['l', 'r'] if via else _moved(M, A, B)
    if not moved:
        sg.kind = 'HOLD'
        sg.still = _same(M, A, B) and T > 0.5
        return sg

    sg.kind = 'WALK'
    sg.long = far = dist > LONG * sc
    travels = dist > 0.05 * sc
    d0 = path.dir(0.0) if travels else 0.0
    bend = path.dir(path.L) - d0 if travels else 0.0
    if far:
        tin = _wrap(d0 - A.psi)
        tout = _wrap(B.psi - (A.psi + tin + bend))
        n_a = max(0, math.ceil((abs(tin) - TURN_WALK) / TURN_STEP))
        n_b = max(0, math.ceil((abs(tout) - TURN_WALK) / TURN_STEP))
        n_min = 2
    else:
        tin, tout = 0.0, dpsi
        n_a = n_b = 0
        n_min = max(len(moved), math.ceil(abs(dpsi) / TURN_STEP - 0.2))
    sg.turn = abs(tin) + abs(tout) + abs(bend)
    n_fix = n_a + n_b

    def count(full):
        """Walking steps for `full` full-length ones: getting up to speed
        and stopping (two steps each, at half speed) cost two more."""
        return full + 2.0 if full >= 2.0 else 2.0 * full

    n_min = max(n_min, math.ceil(count(dist / (STEP_MAX * leg)) - 1e-6), 1)
    n_t = max(n_min, int(round(count(dist / (0.7 * sc)))))
    k_walk = WALK_RATIO * sc * st.stride

    def timing(n_t):
        n = n_fix + n_t
        cap = (TS_SMALL + (TS_SLOW - TS_SMALL)
               * _clamp(dist / n / (0.45 * sc))) * rt
        Ts = min(T / n, cap)
        return n, Ts, n_t * Ts

    for _ in range(6):
        n, Ts, Tt = timing(n_t)
        # step length = k_walk x step rate (how people walk at any speed)
        new = max(n_min, int(round(count(dist * Ts / k_walk))))
        if new == n_t:
            break
        n_t = new
    n, Ts, Tt = timing(n_t)
    ramp = 2.0

    def line(n, Ts):
        """The hips along the way: up to speed over the first `ramp`
        walking steps, down over the last; on the spot while the body
        turns more than a walking step can take."""
        Tw = n * Ts
        ua, ub = n_a * Ts, Tw - n_b * Ts
        r = min(ramp * Ts, 0.5 * (ub - ua))
        vc = 1.0 / max(ub - ua - r, 1e-9)
        return Tw, ua, ub, r, vc

    Tw, ua, ub, r, vc = line(n, Ts)
    v = dist * vc if travels else 0.0        # the speed between the ramps
    # too fast: for a walk; a step or two on the spot (a lunge) may be
    # as quick as a leg is
    fast = (Ts < TS_FAST * rt or v > V_FAST * rt) if far else Ts < TS_QUICK * rt
    # a run: asked for and there's the way for it, or too fast for a walk
    v_all = dist / max(T - n_fix * TS_SMALL * rt, 1e-3)
    if far and ((st.gait == 'RUN' and v_all > V_RUN[0] * rt)
                or (st.gait == 'AUTO' and fast)):
        ramp = 3.0
        ts = _clamp(0.57 - 0.055 * v_all * 1.1 / rt, 0.27, 0.44) * rt
        n_r = max(6, int(round((T - n_fix * ts) / ts)))
        ts = min(T / (n_fix + n_r), 0.46 * rt)
        l_ = line(n_fix + n_r, ts)
        v_r = dist * l_[4]
        if v_r > V_RUN[0] * rt and dist / n_r > 0.5 * sc:
            sg.gait = 'RUN'
            n_t, n, Ts, v = n_r, n_fix + n_r, ts, v_r
            Tw, ua, ub, r, vc = l_
            fast = v > V_RUN[1] * rt or Ts < 0.24 * rt
        else:
            ramp = 2.0
    sg.n, sg.Ts, sg.Tw = n, Ts, Tw
    sg.u0 = u0 = (T - Tw) if st.wait == 'BEFORE' else 0.0
    running = sg.gait == 'RUN'
    ds = _clamp(0.4 - 0.14 * v / rt, 0.12, 0.35) if travels else 0.25
    a = 0.5 * ds * Ts
    # run: how much of a step time a foot is down (the rest is flight)
    c_run = _clamp(0.92 - 0.12 * v / rt, 0.42, 0.8)
    # per step boundary: half the time both feet are down (< 0: neither is)
    rn_k = [(_clamp(min(k - 1, n - 1 - k) / 1.5) if running else 0.0)
            for k in range(n + 1)]
    a_k = [a if k in (0, n) else _lerp(a * (0.5 if running else 1.0),
                                       -0.5 * (1.0 - c_run) * Ts, rn_k[k])
           for k in range(n + 1)]
    sg.run = lambda u: float(np.interp(u / Ts, range(n + 1), rn_k))
    sg.roll_t = 0.5 * Ts
    # the hips over the standing foot: what a body this high needs at this
    # step time to stay in balance (an inverted pendulum's sway)
    sg.sway_k = 1.0 - 1.0 / math.cosh(
        0.5 * Ts * math.sqrt(9.81 / max(A.h - floor, 0.3)))

    def prog0(u):
        u = _clamp(u, ua, ub) - ua
        span = ub - ua
        if u < r:
            return vc * (0.5 * u - r / (2.0 * math.pi) * math.sin(math.pi * u / r))
        if u > span - r:
            w = span - u
            return 1.0 - vc * (0.5 * w - r / (2.0 * math.pi)
                               * math.sin(math.pi * w / r))
        return vc * (u - 0.5 * r)

    warp = None
    if via and travels:
        # the hips pass every pose between at its own time
        us, ws = [ua], [ua]
        gap = 0.02 * (ub - ua)
        for k, P in enumerate(via):
            tgt_ = path.marks[k + 1] / path.L
            lo_, hi_ = ua, ub
            for _ in range(40):
                mid = 0.5 * (lo_ + hi_)
                if prog0(mid) < tgt_:
                    lo_ = mid
                else:
                    hi_ = mid
            wk_ = 0.5 * (lo_ + hi_)
            uk_ = _clamp(P.t - A.t - u0, us[-1] + gap,
                         ub - gap * (len(via) - k))
            if wk_ > ws[-1] + 1e-6 and wk_ < ub - 1e-6:
                us.append(uk_)
                ws.append(wk_)
        us.append(ub)
        ws.append(ub)
        if len(us) > 2:
            warp = _pchip(us, ws, ends=(1.0, 1.0))
            # (the speed where it is quickest)
            xs_ = np.linspace(ua, ub, 80)
            wv = np.array([warp(x_) for x_ in xs_])
            v *= max(1.0, float(np.max(np.diff(wv) / np.diff(xs_))))
            fast = (v > (V_RUN[1] if running else V_FAST) * rt) or fast
    sg.v = v
    if fast:
        # (speed, step time, the seconds a brisk walk / an easy run takes)
        if running:
            sg.note = (v, Ts, T * max(v / (V_RUN[2] * rt), 0.28 * rt / Ts))
        elif far:
            sg.note = (v, Ts, T * max(v / (V_FIT * rt), TS_FIT * rt / Ts))
        else:
            sg.note = (v, Ts, T * 1.2 * TS_QUICK * rt / Ts)

    def along(u):
        u = _clamp(u, ua, ub)
        return path.L * prog0(warp(u) if warp is not None else u)

    def hips(u):
        return path.at(along(u))

    if far:
        k = min(2, max(1, n_t // 2))
        w_in = (n_a + (k if abs(tin) > math.radians(5.0) else 0)) * Ts
        w_out = (n_b + (k if abs(tout) > math.radians(5.0) else 0)) * Ts
        w_in, w_out = max(w_in, Ts), max(w_out, Ts)
        if w_in + w_out > Tw:
            w_in, w_out = (w_in * Tw / (w_in + w_out),
                           w_out * Tw / (w_in + w_out))

        def psi(u):
            return (A.psi + tin * _smooth(u / w_in)
                    + (path.dir(along(u)) - d0)
                    + tout * _smooth((u - (Tw - w_out)) / w_out))
    else:
        def psi(u):
            return A.psi + dpsi * _smooth(u / Tw)
    sg.pos, sg.psi = hips, psi

    # which foot first: the one on the side it goes / turns to, else the
    # one behind
    first = None
    if len(moved) == 1 and n == 1:
        first = moved[0]
    else:
        if travels:
            dirv = _fwd(d0)
            side = dirv.dot(_left(A.psi))
            if far:
                if abs(tin) > math.radians(20.0):
                    first = 'l' if tin > 0.0 else 'r'
            elif abs(side) > 0.5:
                first = 'l' if side > 0.0 else 'r'
            if first is None:
                bl = A.foot['l']['ball'].dot(dirv)
                br = A.foot['r']['ball'].dot(dirv)
                if abs(bl - br) > 0.02 * sc:
                    first = 'l' if bl < br else 'r'
        if first is None and sg.turn > math.radians(5.0):
            first = 'l' if (tin if far else dpsi) > 0.0 else 'r'
        if first is None:
            first = moved[0] if len(moved) == 1 else 'l'
    other = {'l': 'r', 'r': 'l'}
    narrow = _clamp(dist / n_t / (0.35 * sc)) if travels else 0.0
    cur = {s: A.foot[s] for s in ('l', 'r')}
    last = {'l': u0, 'r': u0}          # when each foot was last put down
    sg.feet = [first if i % 2 == 0 else other[first] for i in range(n)]

    # no two steps are the same: length, width, toe-out, height and timing
    # wander a little (not the steps onto the next pose's feet)
    rnd = random.Random(1000003 * int(st.seed) + 7919 * getattr(A, 'idx', 0))
    order = []
    for i in range(n):
        s = sg.feet[i]
        gs = [_clamp(rnd.gauss(0.0, 1.0), -2.0, 2.0) * st.natural
              for _ in range(5)]
        rn = 0.5 * (rn_k[i] + rn_k[i + 1])
        if i >= n - 2:
            tgt = B.foot[s]
        else:
            # under the hips half a step after it lands
            um = (i + 1.5) * Ts
            vl = (hips(um + 0.01) - hips(um - 0.01)).length / 0.02
            wk = narrow * (0.5 if i == 0 else 1.0)
            sign = 1.0 if s == 'l' else -1.0
            hb = trk.at(A.t + u0 + um).home
            hm = hb[s]
            # (how far ahead of the hips the feet stand in the poses: what
            # both have, not one foot ahead of the other - a pose caught
            # mid-stride doesn't make every step of the walk a split)
            mid = 0.5 * (hb['l'][0] + hb['r'][0])
            # (a runner's foot lands nearer under the body than it leaves)
            back = _lerp(BACK[0] * sc + BACK[1] * vl * Ts,
                         -0.10 * vl * c_run * Ts, rn)
            fo = (_lerp(hm[0], mid, wk) - back * wk
                  + 0.03 * vl * Ts * gs[0] * wk)
            la = (_lerp(hm[1], sign * WIDTH * leg * (1.0 - 0.5 * rn), wk)
                  + 0.008 * sc * gs[1] * wk)
            dy = (_lerp(hm[2], sign * TOE_OUT, wk)
                  + math.radians(1.5) * gs[2] * wk)
            ps = psi(um)
            pos = hips(um) + _fwd(ps) * fo + _left(ps) * la
            tgt = M.flat_hold(s, pos, ps + dy, floor)
        d = tgt['ball'] - cur[s]['ball']
        d.z = 0.0
        amp = _clamp(d.length / (1.3 * leg))
        ahead = 0.0
        if d.length > 1e-6:
            ff = cur[s]['q'] @ M.side[s]['fwd']
            ff.z = 0.0
            ahead = max(0.0, d.normalized().dot(ff.normalized()))
        lift, land = u0 + i * Ts + a_k[i], u0 + (i + 1) * Ts - a_k[i + 1]
        if 0 < i < n - 1:
            lift += 0.02 * Ts * gs[4]
            land += 0.02 * Ts * gs[4]
        # it leaves with part of the hips' speed (a foot pulled along), as
        # far as that doesn't carry it past where it lands
        ul = lift - u0
        v0 = (hips(ul + 0.01) - hips(ul - 0.01)) * (SWING_LEAD / 0.02)
        reach = v0.length * (land - lift)
        if reach > 1.5 * d.length:
            v0 *= 1.5 * d.length / reach
        up = _lerp((STEP_UP[0] + STEP_UP[1] * amp) * sc, RUN_UP * leg, rn)
        sg.steps[s].append(dict(
            side=s, lift=lift, land=land, a=cur[s], b=tgt,
            v0=v0 * (land - lift), since=last[s], roll=0.0, run=rn,
            roll_max=HEEL_ROLL * amp * ahead, bend=amp * ahead,
            strike=(HEEL_STRIKE * amp * ahead * (1.0 - rn)
                    * (1.0 if i < n - 2 else 0.5)),
            up=up * st.step_height * (1.0 + 0.08 * gs[3])))
        order.append(sg.steps[s][-1])
        cur[s] = tgt
        last[s] = land
    sg.order = order
    # how each foot leaves the floor (generate does it again, with the hips
    # as far down as they end up)
    for w_ in order:
        _lift_off(M, sg, w_, st, 0.0)
    return sg


def _hip_height(M, P, s, h, roll):
    """How high the hips of pose P stand over its foot s (as placed in h)
    with the leg straight and the heel rolled up by `roll`."""
    d = M.side[s]
    L = d['L']
    f = _stance(d, h, roll)
    ank = f['x'] + f['q'] @ L['jf'].rc
    off = (_rz(P.psi) @ P.qloc) @ L['jt'].rp
    dh = math.hypot(P.p.x + off.x - ank.x, P.p.y + off.y - ank.y)
    r = SOFT * d['len']
    return ank.z + math.sqrt(max(r * r - dh * dh, (0.6 * r) ** 2)) - off.z


def plan_jump(M, trk, poses, i0, i1, st, floor):
    """A jump: key pose i0 on the floor, the poses in the air, i1 on the
    floor again. It goes as high as the highest pose in the air (higher
    when the others wouldn't be in the air otherwise): a dip, the push, the
    flight (a free fall's curve), the landing taken up by the legs."""
    G = 9.81
    A, B = poses[i0], poses[i1]
    air = poses[i0 + 1:i1]
    sg = Seg()
    sg.A, sg.B, sg.i0, sg.i1, sg.trk = A, B, i0, i1, trk
    sg.kind = 'JUMP'
    sg.T = T = B.t - A.t
    sg.steps = {'l': [], 'r': []}
    sg.note = sg.fit = None
    sg.n = 0
    sg.still = False
    sg.gait = 'JUMP'
    sg.run = lambda u: 0.0
    sg.dist = (B.p - A.p).length
    sg.dpsi = _wrap(B.psi - A.psi)
    leg = M.leg
    z_to = min(_hip_height(M, A, s, A.foot[s], math.radians(38.0))
               for s in ('l', 'r')) - 0.004
    z_ld = min(_hip_height(M, B, s, B.foot[s], 0.0) for s in ('l', 'r')) - 0.004
    J = max(air, key=lambda P: P.h)
    tJ = J.t - A.t
    # in the air for every pose in the air
    rise = max(J.h - z_to, 0.04 * leg)
    for P in air:
        dt_ = abs(P.t - J.t) + 0.04
        rise = max(rise, 0.5 * G * dt_ * dt_)
    h_ap = z_to + rise
    v_to = math.sqrt(2.0 * G * rise)
    t_up = v_to / G
    t_dn = math.sqrt(2.0 * (h_ap - z_ld) / G)
    v_ld = G * t_dn
    # the dip and the push
    z_cr = min(A.h, z_to - _clamp(0.35 * rise + 0.12 * leg,
                                  0.12 * leg, 0.4 * leg))
    t_push = 2.0 * (z_to - z_cr) / v_to
    dip = A.h - z_cr > 0.01
    # the landing: taken up, then up into the pose
    z_low = min(B.h, z_ld - _clamp(0.3 * (h_ap - z_ld) + 0.08 * leg,
                                   0.08 * leg, 0.35 * leg))
    t_ab = 2.0 * (z_ld - z_low) / v_ld
    rec = B.h - z_low > 0.01
    need_a = t_up + t_push + (0.25 if dip else 0.0)
    need_b = t_dn + t_ab + (0.3 if rec else 0.0)
    if tJ < need_a - 1e-6 or T - tJ < need_b - 1e-6:
        # {interval (its first pose): the seconds it needs}
        sg.fit = {}
        if tJ < need_a - 1e-6:
            sg.fit[i0] = poses[i0 + 1].t - A.t + need_a - tJ
        if T - tJ < need_b - 1e-6:
            sg.fit[i1 - 1] = B.t - poses[i1 - 1].t + need_b - (T - tJ)
    t_to, t_ld = tJ - t_up, tJ + t_dn
    t_p0 = t_to - t_push
    t_d0 = max(0.0, t_p0 - (min(0.5, max(0.25, t_p0)) if dip else 0.0))
    t_a1 = t_ld + t_ab
    t_r1 = min(T, t_a1 + (max(0.3, min(0.6, T - t_a1)) if rec else 0.0))
    sg.t_to, sg.t_ld, sg.rise, sg.roll_t = t_to, t_ld, rise, max(t_push, 1e-3)
    # along the floor: speeds up over the push, steady in the air, slows
    # down over the landing
    vxy = 1.0 / max(0.5 * t_push + (t_ld - t_to) + 0.5 * t_ab, 1e-6)
    D = B.p - A.p

    def hips(t):
        """(place on the floor, height, in the air)"""
        if t <= t_d0:
            z = A.h
        elif t <= t_p0:
            z = _lerp(A.h, z_cr, _minjerk((t - t_d0) / max(t_p0 - t_d0, 1e-6)))
        elif t <= t_to:
            z = z_cr + 0.5 * (v_to / t_push) * (t - t_p0) ** 2
        elif t <= t_ld:
            z = z_to + v_to * (t - t_to) - 0.5 * G * (t - t_to) ** 2
        elif t <= t_a1:
            w = t - t_ld
            z = z_ld - v_ld * w + 0.5 * (v_ld / t_ab) * w * w
        else:
            z = _lerp(z_low, B.h, _minjerk((t - t_a1) / max(t_r1 - t_a1, 1e-6)))
        if t <= t_p0:
            s_ = 0.0
        elif t <= t_to:
            s_ = 0.5 * vxy * (t - t_p0) ** 2 / t_push
        elif t <= t_ld:
            s_ = vxy * (0.5 * t_push + t - t_to)
        elif t <= t_a1:
            w = t_a1 - t
            s_ = 1.0 - 0.5 * vxy * w * w / t_ab
        else:
            s_ = 1.0
        return A.p + D * s_, z, t_to < t < t_ld

    sg.hips = hips
    for s in ('l', 'r'):
        sg.steps[s].append(dict(
            side=s, lift=t_to, land=t_ld, a=A.foot[s], b=B.foot[s],
            since=t_p0, roll=0.0, roll_max=HEEL_ROLL, bend=0.0, up=0.0,
            run=0.0, st=st, jump=[(P.t - A.t, P) for P in air]))
    return sg


def fit_times(M, poses, st, floor, fps):
    """The key poses' frames with every stretch that can't be done in its
    frames (too fast for a walk or a run, a jump with no time to push off or
    land) given the frames it needs: later poses move later. The poses'
    frames / times are set to that."""
    for _ in range(8):
        trk = Track(M, poses, st)
        spans = [b.frame - a.frame for a, b in zip(poses, poses[1:])]
        new = list(spans)
        for kind, i0, i1 in stretches(M, poses, st):
            if kind == 'JUMP':
                sg = plan_jump(M, trk, poses, i0, i1, st, floor)
                for i, sec in (sg.fit or {}).items():
                    new[i] = max(new[i] + 1, int(math.ceil(sec * fps)))
                continue
            sg = plan(M, trk, poses, i0, i1, st, floor)
            if sg.note is None:
                continue
            k = max(sg.note[2] / sg.T, 1.06)
            for i in range(i0, i1):
                new[i] = max(new[i] + 1, int(math.ceil(new[i] * k)))
        if new == spans:
            break
        f = poses[0].frame
        for P, sp in zip(poses[1:], new):
            f += sp
            P.frame, P.t = f, (f - poses[0].frame) / fps
    return [P.frame for P in poses]


def _stance(d, h, pitch):
    """A standing foot: heel up (pitch > 0, about the toe joint) or toes up
    (< 0, on the heel: the toe joint comes off the floor)."""
    q = h['q']
    ball = h['ball']
    tq = h['tq']
    if pitch:
        f = q @ d['fwd']
        lat = Z.cross(Vector((f.x, f.y, 0.0)))
        if lat.length > 1e-6:
            R = Quaternion(lat.normalized(), pitch)
            q = R @ q
            if pitch < 0.0:
                ball = ball + Z * (d['heel'] * math.sin(-pitch))
                if tq is not None:
                    tq = R @ tq
    return dict(x=ball - q @ d['piv'], q=q, tq=tq, ball=ball, swing=0.0)


def _strike(w_, t):
    """Toes up (rad, <= 0) of a foot that landed with step w_: flat a moment
    after."""
    k = w_.get('strike', 0.0) if w_ is not None else 0.0
    if not k:
        return 0.0
    return -k * (1.0 - _smooth((t - w_['land']) / T_STRIKE))


def foot_at(M, sg, s, t):
    """A foot at time t of a stretch: body place / rotation, toes rotation,
    its toe joint and how far it is in a swing (0..1..0)."""
    d = M.side[s]
    sw = sg.steps[s]
    if not sw:
        e = _smooth(t / sg.T)
        fa, fb = sg.A.foot[s], sg.B.foot[s]
        h = dict(ball=fa['ball'].lerp(fb['ball'], e),
                 q=MS._slerp(fa['q'], fb['q'], e),
                 tq=(MS._slerp(fa['tq'], fb['tq'], e)
                     if fa['tq'] is not None else None))
        return _stance(d, h, 0.0)
    prev = None
    for w_ in sw:
        if t < w_['lift']:
            # standing on it; the heel comes up before it leaves, as far as
            # the leg asks (_frame1 does it, it needs the hips: 'pre'). Not
            # before it was put down: a key pose's foot is flat on its frame
            hs = _strike(prev, t)
            h = _stance(d, w_['a'], hs)
            if t > w_['since'] and w_['roll_max'] > 0.0 and not hs:
                h['pre'] = w_
            return h
        prev = w_
        if t <= w_['land']:
            if 'jump' in w_:
                return dict(fly=w_)     # (_fly_foot: it needs the hips)
            w = (t - w_['lift']) / max(w_['land'] - w_['lift'], 1e-9)
            m = _minjerk(w)
            ha, hb = w_['a'], w_['b']
            # along the floor: leaves with speed v0, lands still (Hermite)
            w2, w3 = w * w, w * w * w
            ball = (ha['ball'] * (2.0 * w3 - 3.0 * w2 + 1.0)
                    + w_['v0'] * (w3 - 2.0 * w2 + w)
                    + hb['ball'] * (3.0 * w2 - 2.0 * w3))
            ball.z = _lerp(ha['ball'].z, hb['ball'].z, m)
            lift = math.sin(math.pi * w ** 0.8)
            ball.z += w_['up'] * lift
            q = MS._slerp(ha['q'], hb['q'], m)
            tq = (MS._slerp(ha['tq'], hb['tq'], m)
                  if ha['tq'] is not None else None)
            pitch = _lerp(_knots(_PITCH, w), _knots(_PITCH_RUN, w), w_['run'])
            # (toes up before the landing by the step, not by the lift)
            pitch *= w_['roll'] if pitch > 0.0 else 0.6 * w_['roll_max']
            if pitch < 0.0:
                # toes up: only as far as the heel stays off the floor
                pitch = max(pitch, -math.asin(_clamp(
                    0.8 * w_['up'] * lift / d['heel'])))
            # it lands on the heel, toes up (the toe joint still off the
            # floor by what that takes)
            hs = w_.get('strike', 0.0) * _smooth((w - 0.55) / 0.35)
            if hs:
                pitch = min(pitch, 0.0) * (1.0 - _smooth((w - 0.55) / 0.35)) - hs \
                    if pitch <= 0.0 else pitch - hs
                ball.z += d['heel'] * math.sin(hs)
            if pitch:
                f = q @ d['fwd']
                lat = Z.cross(Vector((f.x, f.y, 0.0)))
                if lat.length > 1e-6:
                    lat.normalize()
                    q = Quaternion(lat, pitch) @ q
                    if tq is not None:
                        # the toes come along; nose down only as far as
                        # their tip stays off the floor
                        tp = pitch * _smooth(w / 0.3)
                        if tp > 0.0:
                            tp = min(tp, math.asin(_clamp(
                                0.8 * w_['up'] * lift / d['toe'])))
                        tq = Quaternion(lat, tp) @ tq
            return dict(x=ball - q @ d['piv'], q=q, tq=tq, ball=ball,
                        swing=math.sin(math.pi * w))
    return _stance(d, sw[-1]['b'], _strike(sw[-1], t))


def _foot(M, sg, s, t, x, q, psi):
    """foot_at, with a foot in the air of a jump placed against the hips
    (at x, rotation q, heading psi)."""
    f = foot_at(M, sg, s, t)
    w_ = f.get('fly')
    return f if w_ is None else _fly_foot(M, sg, s, w_, t, x, q, psi)


def _fly_foot(M, sg, s, w_, t, x, q, psi):
    """A jump's foot in the air: against the hips it goes from how it left
    the floor through the poses in the air to how it lands."""
    d = M.side[s]
    L = d['L']
    kn = w_.get('knots')
    if kn is None:
        st0 = w_['st']
        # how it leaves: the frame just before, heel up as far as the leg
        # asked
        F = _frame1(M, sg, w_['lift'] - 1e-4, sg.A.t + w_['lift'] - 1e-4, st0)
        f0 = F['ft'][s]
        inv = _rz(-F['psi'])
        kn = [(w_['lift'], inv @ (f0['ball'] - F['x']), inv @ f0['q'],
               inv @ f0['tq'] if f0['tq'] is not None else None)]
        for tk, P in w_['jump']:
            inv = _rz(-P.psi)
            h = P.foot[s]
            kn.append((tk, inv @ (h['ball'] - Vector((P.p.x, P.p.y, P.h))),
                       inv @ h['q'],
                       inv @ h['tq'] if h['tq'] is not None else None))
        p1, z1, _f = sg.hips(w_['land'])
        psi1 = sg.trk.at(sg.A.t + w_['land']).psi
        inv = _rz(-psi1)
        h = w_['b']
        kn.append((w_['land'], inv @ (h['ball'] - Vector((p1.x, p1.y, z1))),
                   inv @ h['q'],
                   inv @ h['tq'] if h['tq'] is not None else None))
        # speeds through the poses in the air (none at take-off / landing:
        # the foot leaves and arrives with the hips' speed)
        dd = [np.array(b[1] - a[1]) for a, b in zip(kn, kn[1:])]
        dt = [b[0] - a[0] for a, b in zip(kn, kn[1:])]
        z3 = np.zeros(3)
        m = [z3] + [_slope(dd[i - 1], dd[i], dt[i - 1], dt[i])
                    for i in range(1, len(dd))] + [z3]
        w_['knots'], w_['kd'], w_['km'] = kn, dd, m
    dd, m = w_['kd'], w_['km']
    i = 0
    while i < len(kn) - 2 and t > kn[i + 1][0]:
        i += 1
    span = kn[i + 1][0] - kn[i][0]
    w = _clamp((t - kn[i][0]) / max(span, 1e-9))
    rel = Vector(np.array(kn[i][1]) + Track._h(w, dd[i], m[i], m[i + 1], span))
    e = _smooth(w)
    R = _rz(psi)
    fq = R @ MS._slerp(kn[i][2], kn[i + 1][2], e)
    tq = (R @ MS._slerp(kn[i][3], kn[i + 1][3], e)
          if kn[i][3] is not None else None)
    ball = x + R @ rel
    # never further than the leg reaches
    fx = ball - fq @ d['piv']
    H = x + q @ L['jt'].rp
    dv = fx + fq @ L['jf'].rc - H
    lim = SOFT * d['len']
    if dv.length > lim:
        sh = dv * (lim / dv.length - 1.0)
        fx, ball = fx + sh, ball + sh
    return dict(x=fx, q=fq, tq=tq, ball=ball, swing=1.0)


def _heel_up(d, L, h, H, tgt, most):
    """The heel roll (rad, up to most) that brings a standing foot's ankle
    within tgt of the hip joint H."""
    def dist(p):
        f = _stance(d, h, p)
        return (f['x'] + f['q'] @ L['jf'].rc - H).length

    if dist(0.0) <= tgt:
        return 0.0
    if dist(most) >= tgt:
        return most
    a, b = 0.0, most
    for _ in range(14):
        m = 0.5 * (a + b)
        if dist(m) > tgt:
            a = m
        else:
            b = m
    return 0.5 * (a + b)


def _heel_most(M, s, w_, H):
    """Most heel roll a standing foot may take with the hip joint at H:
    none under the body, all of the step's once the body has walked past."""
    if 'jump' in w_:
        return w_['roll_max']       # (pushing off: as far as the legs ask)
    d = M.side[s]
    ff = w_['a']['q'] @ d['fwd']
    ff.z = 0.0
    back = (H - w_['a']['ball']).dot(ff.normalized())
    return w_['roll_max'] * _smooth(back / (HEEL_GATE * M.leg))


def _feet(M, F, low):
    """A frame's feet with the hips where they end up (lowered by low): the
    heel of the foot behind comes up as far as its leg asks."""
    sg, t = F['sg'], F['t']
    out = {}
    for s in ('l', 'r'):
        f = _foot(M, sg, s, t, F['x'] - Z * low, F['q'], F['psi'])
        w_ = f.pop('pre', None)
        if w_ is not None:
            d = M.side[s]
            L = d['L']
            H = F['x'] - Z * low + F['q'] @ L['jt'].rp
            most = _heel_most(M, s, w_, H)
            if most > 0.0:
                lim = F['lim'][s]
                tau = 1.0 - (w_['lift'] - t) / sg.roll_t
                tgt = _lerp(lim, min(lim, w_.get('r_lift', lim)), _smooth(tau))
                pitch = _heel_up(d, L, w_['a'], H, tgt, most)
                if pitch:
                    f = _stance(d, w_['a'], pitch)
        out[s] = f
    return out


def _lift_off(M, sg, w_, st, low):
    """Set how a step's foot leaves the floor (the hips lowered by low
    then): the leg length it has bent to and the heel roll that gives it."""
    s = w_['side']
    d = M.side[s]
    L = d['L']
    t = w_['lift'] - 1e-6
    F = _frame1(M, sg, t, sg.A.t + t, st)
    H = F['x'] - Z * low + F['q'] @ L['jt'].rp
    most = _heel_most(M, s, w_, H)
    lim = F['lim'][s]
    if most <= 0.0:
        w_['r_lift'], w_['roll'] = lim, 0.0
        return
    f = _stance(d, w_['a'], most)
    least = (f['x'] + f['q'] @ L['jf'].rc - H).length
    w_['r_lift'] = min(lim, max(LIFT_BEND * w_['bend'] * d['len']
                                + (1.0 - w_['bend']) * lim, least + 1e-4))
    w_['roll'] = _heel_up(d, L, w_['a'], H, w_['r_lift'], most)


def _relax(sg, t, lag=0.0):
    """0 .. 1: how far the arms hang at time t of a stretch. They drop when
    the walk starts and come back for the next pose over its last second
    (a part that lags starts later and still arrives on the pose)."""
    if sg.kind != 'WALK':
        return 0.0
    T = sg.T
    k = _clamp((T - sg.u0 - 0.8) / 1.2)
    if k <= 0.0:
        return 0.0
    a = T - min(1.0, 0.4 * T) + lag
    return (k * _smooth((t - sg.u0 - 0.05 - lag) / min(0.8, 0.35 * T))
            * (1.0 - _smooth((t - a) / max(T - a, 1e-6))))


def sway_at(sg, t):
    """-1 .. 1: how far the hips are over the left (+) / right (-) foot: a
    sine per step, over the foot that stands; eased at the walk's ends."""
    w = (t - sg.u0) / sg.Ts
    i = int(math.floor(w))
    if i < 0 or i >= sg.n:
        return 0.0
    w -= i
    s = math.sin(math.pi * w)
    if (i == 0 and w < 0.5) or (i == sg.n - 1 and w > 0.5):
        s *= s
    return s if sg.feet[i] == 'r' else -s


# ---------------------------------------------------------------------------
# Generate: every frame
# ---------------------------------------------------------------------------

def _ease_low(low, R):
    """Per frame lowering eased in and out over R frames, never less than
    needed."""
    F = len(low)
    out = list(low)
    for j, v in enumerate(low):
        if v <= 0.0:
            continue
        for dd in range(1, R + 1):
            w = 0.5 * (1.0 + math.cos(math.pi * dd / (R + 1)))
            for k in (j - dd, j + dd):
                if 0 <= k < F:
                    out[k] = max(out[k], v * w)
    return out


def _frame1(M, sg, t, tt, st):
    """A frame's hips and feet (before the hips are lowered to the legs'
    reach)."""
    Bd = sg.trk.at(tt)
    stand = side = rn = u = 0.0
    fly = False
    if sg.kind == 'WALK':
        side = sg.sway_k * sway_at(sg, t)
        u = _clamp(t - sg.u0, 0.0, sg.Tw)
        p = sg.pos(u)
        psi = sg.psi(u)
        env = _clamp(min(u, sg.Tw - u) / sg.Ts)
        rn = sg.run(u)
        if t < sg.u0 and sg.u0 > 0.5:
            stand = math.sin(math.pi * t / sg.u0)
        elif t > sg.u0 + sg.Tw and sg.T - sg.u0 - sg.Tw > 0.5:
            stand = math.sin(math.pi * (t - sg.u0 - sg.Tw)
                             / (sg.T - sg.u0 - sg.Tw))
        # soft knees; a run sits lower and bounces: highest between the
        # steps (in the air), lowest over the foot
        step = (sg.pos(u + 0.01) - sg.pos(u - 0.01)).length / 0.02 * sg.Ts
        bob = 0.5 * WALK_BOB * step * step / (8.0 * M.leg) * env * (1.0 - rn)
        z = (Bd.h - M.leg * (CROUCH * env * (1.0 - rn) + RUN_CROUCH * rn)
             + (RUN_BOB * M.sc * rn - bob)
             * math.cos(2.0 * math.pi * u / sg.Ts))
    elif sg.kind == 'JUMP':
        p, z, fly = sg.hips(t)
        psi = Bd.psi
        env = 0.0
    else:
        p, psi, z = Bd.p, Bd.psi, Bd.h
        env = 0.0
        if sg.still:
            stand = math.sin(math.pi * t / sg.T)
    z_raw, psi_raw, p_raw = z, psi, p
    if sg.trk.fix is not None:
        dp, dz, dpsi = sg.trk.fix(tt)
        p, z, psi = p + dp, z + dz, psi + dpsi
    stand *= st.idle
    # small wander: none on a key pose's frame, less while a pose changes
    edge = _smooth(min(t, sg.T - t) / 0.5)
    life = st.natural * edge * (1.0 if sg.kind == 'WALK' or sg.still else 0.5)
    N = M.noise
    fwd, left = _fwd(psi), _left(psi)
    x = Vector((p.x, p.y, z))
    q0 = (_rz(psi) @ Bd.qloc).normalized()
    ft = {s: _foot(M, sg, s, t, x, q0, psi) for s in ('l', 'r')}
    sep = ft['l']['ball'] - ft['r']['ball']
    lead = _clamp((sep.dot(fwd) - Bd.lead * (1.0 - env)) / (0.8 * M.leg),
                  -1.3, 1.3)
    sway = st.hips * side * 0.5 * sep.dot(left) * (1.0 - 0.5 * rn)
    sway += stand * 0.006 * M.sc * math.sin(2.0 * math.pi * tt / 7.3)
    sway += life * 0.004 * M.sc * N(st.seed, 'hips', tt)
    yaw_sw = (-PELVIS_YAW * st.hips * lead
              + life * math.radians(0.6) * N(st.seed, 'hips yaw', tt))
    roll = -PELVIS_ROLL * st.hips * (ft['l']['swing'] - ft['r']['swing'])
    if fly:
        sway = yaw_sw = roll = 0.0
    x += left * sway
    swing = _rz(psi + yaw_sw) @ Quaternion(X, roll) @ _rz(-psi)
    q = (swing @ q0).normalized()
    # how far the hips have to come down for the legs to reach
    low = 0.0
    lims = {}
    for s in ('l', 'r'):
        d = M.side[s]
        L = d['L']
        ratio = Bd.reach[s]
        r0 = _lerp(ratio, min(ratio, SOFT), env)
        lims[s] = lim = r0 * d['len']
        H = x + q @ L['jt'].rp
        pre = ft[s].pop('pre', None)
        if pre is not None:
            # the foot the body has walked past: its heel comes up as far
            # as the leg needs to still reach (_feet: with the final hips)
            most = _heel_most(M, s, pre, H)
            pitch = _heel_up(d, L, pre['a'], H, lim, most) if most > 0.0 else 0.0
            if pitch:
                ft[s] = _stance(d, pre['a'], pitch)
        Ak = ft[s]['x'] + ft[s]['q'] @ L['jf'].rc
        if (Ak - H).length > lim + 1e-5:
            dh = math.hypot(Ak.x - H.x, Ak.y - H.y)
            dv = H.z - Ak.z
            need = dv - math.sqrt(lim * lim - dh * dh) if dh < lim else dv
            # a foot in the air doesn't pull the hips down: it is pulled in
            need *= 1.0 - _clamp(2.0 * ft[s]['swing'])
            low = max(low, min(need, 0.35 * M.leg))
    look = 0.0
    if sg.kind == 'WALK':
        look = edge * _clamp(_wrap(sg.psi(u + HEAD_LEAD) - psi),
                             -HEAD_TURN, HEAD_TURN)
    return dict(sg=sg, B=Bd, p=p, raw=(p_raw.x, p_raw.y, z_raw, psi_raw), x=x, q=q, q0=q0, psi=psi, ft=ft, lead=lead,
                env=env, swing=swing, low=low, tt=tt, stand=stand, t=t,
                life=life, edge=edge, look=look, lean=0.0, bank=0.0,
                lim=lims, run=rn, fly=fly, lead_up=lead, lead_fo=lead,
                lead_ha=lead)


def _heavy(M, F1, fps):
    """Hips that aren't thrown about: where a pose change on the spot (or a
    step or two) asks more of the hips than A_HIPS, they set off earlier
    and arrive later, the rest of the body keeps its timing on them (a
    lunge's weight shift starts before the strike and ends after it).
    Returns the function of time giving what the hips are moved by (place,
    height, heading), or None."""
    n = len(F1)
    free = np.array([F['sg'].kind == 'HOLD'
                     or (F['sg'].kind == 'WALK' and not F['sg'].long)
                     for F in F1])
    free[0] = free[-1] = False
    raw = np.array([F['raw'] for F in F1], float)
    raw[:, 3] = np.unwrap(raw[:, 3])
    x = raw.copy()
    f2 = fps * fps
    inner = free[1:-1]
    for _ in range(400):
        lap = x[2:] - 2.0 * x[1:-1] + x[:-2]
        viol = ((np.hypot(lap[:, 0], lap[:, 1]) * f2 > A_HIPS[0] * M.sc)
                | (np.abs(lap[:, 2]) * f2 > A_HIPS[1])
                | (np.abs(lap[:, 3]) * f2 > A_HIPS[2])) & inner
        if not viol.any():
            break
        m = viol.copy()
        m[1:] |= viol[:-1]
        m[:-1] |= viol[1:]
        m &= inner
        x[1:-1][m] += 0.25 * lap[m]
    d = x - raw
    if float(np.abs(d).max()) < 1e-5:
        return None

    def fix(tt):
        j = _clamp(tt * fps, 0.0, n - 1.0)
        j0 = min(int(j), n - 2)
        v = d[j0] + (d[j0 + 1] - d[j0]) * (j - j0)
        return Vector((v[0], v[1], 0.0)), float(v[2]), float(v[3])
    return fix


def tame(M, rows, sim, fps):
    """Where the physics result ran away from the generated motion (the
    hips or a leg far off: it was asked more than a body can do) the
    generated motion is kept. Returns (sim, [(first, last)] frame indices
    left out)."""
    idx = [0] + [M.side[s]['L'][k] for s in ('l', 'r')
                 for k in ('thigh', 'shin', 'foot')]
    n = len(sim)
    bad = [max((sim[k][i][0] - rows[k][i][0]).length for i in idx)
           > 0.6 * M.leg for k in range(n)]
    if not any(bad):
        return sim, []
    R = max(2, int(round(0.25 * fps)))
    w = [0.0] * n
    for j, b in enumerate(bad):
        if b:
            for k in range(max(0, j - 2 * R), min(n, j + 2 * R + 1)):
                w[k] = max(w[k], _clamp(2.0 - abs(k - j) / R))
    out, spans = [], []
    for k in range(n):
        if w[k] <= 0.0:
            out.append(sim[k])
            continue
        if not spans or spans[-1][1] < k - 1:
            spans.append([k, k])
        spans[-1][1] = k
        e = _smooth(w[k])
        out.append([(a[0].lerp(b[0], e), MS._slerp(a[1], b[1], e))
                    for a, b in zip(sim[k], rows[k])])
    return out, [tuple(sp) for sp in spans]


def firm(M, rows, sim, fps):
    """Muscles tense for a fast move: where the generated motion swings an
    arm fast (a strike, a throw) that arm keeps the generated motion - loose
    it would trail behind with a limp wrist. Slow and relaxed motion keeps
    what Physics made of it. Returns (sim, frames changed)."""
    rig = M.rig
    n = len(sim)
    if n < 3:
        return sim, 0
    red = [MS._reduced(rig, [(r[0], r[1]) for r in row])[2] for row in rows]
    R = max(1, int(round(0.12 * fps)))
    ws = {}
    for s_ in ('l', 'r'):
        js = [i for i, j in enumerate(rig.joints)
              if j.c.name.endswith('.' + s_)
              and j.c.name.split('.')[0] in ('uparm', 'forearm')]
        arm = [i for i, j in enumerate(rig.joints)
               if j.c.name.endswith('.' + s_) and (
                   j.c.name.split('.')[0] in ('clav', 'uparm', 'forearm', 'hand')
                   or j.c.name.startswith(_FINGERS))]
        if not js:
            continue
        om = [sum(MC.rot_error(red[k + 1][i], red[k][i]).length for i in js)
              * fps for k in range(n - 1)]
        om.append(om[-1])
        w0 = [_smooth((o - FIRM[0]) / (FIRM[1] - FIRM[0])) for o in om]
        # tense a moment before and after
        w = [max(w0[max(0, k - R):k + R + 1]) for k in range(n)]
        for _ in range(R):
            w = [0.25 * a + 0.5 * b + 0.25 * c for a, b, c in zip(
                [w[0]] + w[:-1], w, w[1:] + [w[-1]])]
        if max(w) > 1e-3:
            ws[s_] = (arm, w)
    if not ws:
        return sim, 0
    out, count = [], 0
    for k in range(n):
        todo = [(arm, w[k]) for arm, w in ws.values() if w[k] > 1e-3]
        if not todo:
            out.append(sim[k])
            continue
        count += 1
        x0, q0, rels = MS._reduced(rig, sim[k])
        rels = list(rels)
        for arm, wk in todo:
            for i in arm:
                rels[i] = MS._slerp(rels[i], red[k][i], wk)
        new = MS._rebuild(rig, x0, q0, rels)
        row = list(sim[k])
        for arm, _w in todo:            # (only the arm's own segments)
            for i in arm:
                c = rig.index[rig.joints[i].c.name]
                row[c] = tuple(new[c])
        out.append(row)
    return out, count


def _frame2(M, F, low, st):
    """The whole body of a frame: [[x, q]] per segment."""
    rig = M.rig
    sg, psi, Bd = F['sg'], F['psi'], F['B']
    ft = _feet(M, F, low)
    x = F['x'] - Z * low
    row = [list(r) for r in MS._rebuild(rig, x, F['q'], Bd.rels)]
    left = _left(psi)
    # the spine takes the hips' swing back, the chest turns against them,
    # the head keeps looking where the body goes
    spine = [n for n in ('spine1', 'chest') if n in rig.parent_of]
    back = F['swing'].conjugated()
    for n in spine:
        M.turn(row, n, Quaternion().slerp(back, 1.0 / len(spine)))
    cy = CHEST_YAW * st.hips * F['lead']
    if 'chest' in rig.parent_of and cy:
        M.turn(row, 'chest', _rz(cy))
        M.turn(row, 'neck' if 'neck' in rig.parent_of else 'head', _rz(-cy))
    if F['stand'] and 'chest' in rig.parent_of:
        # breathing
        M.turn(row, 'chest', Quaternion(left, -math.radians(0.7) * F['stand']
                                        * math.sin(2.0 * math.pi * F['tt'] / 3.8)))
    N, sd, life, tt = M.noise, st.seed, F['life'], F['tt']
    fwd = _fwd(psi)
    head = 'neck' if 'neck' in rig.parent_of else 'head'
    # the torso leans into the hips' speeding up / slowing down and a
    # little into the walk; the head stays level
    if F['lean']:
        for n in spine:
            M.turn(row, n, Quaternion(left, F['lean'] / len(spine)))
        M.turn(row, head, Quaternion(left, -0.5 * F['lean']))
    if F['bank']:
        for n in spine:
            M.turn(row, n, Quaternion(fwd, F['bank'] / len(spine)))
    # the head turns first: it looks where the body is about to face
    if F['look']:
        for n, k in ((('neck', 0.4), ('head', 0.6)) if head == 'neck'
                     else (('head', 1.0),)):
            if n in rig.parent_of:
                M.turn(row, n, _rz(k * F['look']))
    if life:
        # never quite still: torso and head wander a little
        for n in spine:
            M.turn(row, n, Quaternion(left, life * math.radians(0.5)
                                      * N(sd, n + ' pitch', tt))
                   @ Quaternion(fwd, life * math.radians(0.5)
                                * N(sd, n + ' roll', tt)))
        if 'head' in rig.parent_of:
            M.turn(row, 'head', _rz(life * math.radians(2.0)
                                    * N(sd, 'head yaw', tt))
                   @ Quaternion(left, life * math.radians(1.2)
                                * N(sd, 'head pitch', tt)))
    # arms: against the legs, as far as they hang down
    for s, sgn in (('l', 1.0), ('r', -1.0)):
        up, fo = f'uparm.{s}', f'forearm.{s}'
        ju, jf = rig.parent_of.get(up), rig.parent_of.get(fo)
        if ju is None or jf is None:
            continue
        hg = M.hang.get(s)
        if hg is not None and st.relax > 0.0:
            # walking: the arms drop and hang (the forearm and the hand a
            # moment after the upper arm), then come up into the next pose
            lag = 0.07 if (s == 'r') == (sd % 2 == 0) else 0.0
            for name, key, par, extra in (
                    (up, 'up', hg['base'], 0.0), (fo, 'fore', up, 0.08),
                    (f'hand.{s}', 'hand', fo, 0.12)):
                w = st.relax * _relax(sg, F['t'], lag + extra)
                if w < 1e-4 or hg[key] is None or name not in rig.parent_of:
                    continue
                tgt = row[rig.index[par]][1] @ hg[key]
                if key == 'fore':
                    tgt = Quaternion(left, -_lerp(ARM_BEND, RUN_ELBOW,
                                                  F['run'])) @ tgt
                R = tgt @ row[rig.index[name]][1].conjugated()
                if R.w < 0.0:
                    R.negate()
                M.turn(row, name, Quaternion().slerp(R, w))
        if life:
            M.turn(row, up, Quaternion(left, life * math.radians(1.5)
                                       * N(sd, up + ' swing', tt))
                   @ Quaternion(fwd, life * math.radians(1.0)
                                * N(sd, up + ' side', tt)))
            M.turn(row, fo, Quaternion(left, life * math.radians(1.5)
                                       * N(sd, fo, tt)))
        if not st.arms:
            continue
        iu = rig.index[up]
        sh = row[rig.index[ju.p.name]][0] + row[rig.index[ju.p.name]][1] @ ju.rp
        el = row[iu][0] + row[iu][1] @ jf.rp
        dv = el - sh
        if dv.length < 1e-6:
            continue
        hang = _smooth((-dv.normalized().z - 0.3) / 0.6)
        rn = F['run']
        # walking: by the stride (long ones swing far more); running: by
        # the speed
        a_run = _clamp(RUN_SWING[0] + RUN_SWING[1]
                       * (getattr(sg, 'v', 0.0) / math.sqrt(M.sc) - 2.75),
                       math.radians(12.0), math.radians(40.0))

        def swing_of(v):
            wk = math.copysign(min(abs(v) / 0.96, 1.4) ** ARM_POW, v)
            return st.arms * hang * sgn * _lerp(ARM_SWING * wk,
                                                a_run * _clamp(v, -1.0, 1.0), rn)
        # (the swing as the upper arm, the forearm and the hand get it)
        ang, af, ah = (swing_of(F[k])
                       for k in ('lead_up', 'lead_fo', 'lead_ha'))
        if ang < 0.0:
            # forwards the shoulder gives less, the elbow does the rest
            ang *= _lerp(0.7, 1.0, rn)
        if max(abs(ang), abs(af), abs(ah)) < 1e-6 and not F['env']:
            continue
        M.turn(row, up, Quaternion(left, ang))
        # the forearm trails the swing (never past straight), the hand
        # trails the forearm
        bend = (-ELBOW * max(0.0, -af) * (1.0 - 0.5 * rn)
                - math.radians(6.0) * hang * F['env'] * st.arms
                + _clamp(FORE_LAG * (af - ang), -0.3,
                         math.radians(8.0) * hang * F['env']))
        M.turn(row, fo, Quaternion(left, bend))
        if f'hand.{s}' in rig.parent_of:
            M.turn(row, f'hand.{s}', Quaternion(left, _clamp(
                HAND_LAG * (ah - af), -0.35, 0.35)))
    # legs onto the feet; the knee points between the hips and the foot
    for s in ('l', 'r'):
        d = M.side[s]
        L = d['L']
        f = ft[s]
        dy = _wrap(_wrap(M.foot_yaw(s, f['q']) - psi) - Bd.home[s][2])
        if abs(dy) > 1e-4:
            M.turn(row, f'thigh.{s}', _rz(0.5 * dy))
        ref = [tuple(r) for r in row]
        if d['knee'] is not None:
            M.legs.pole[s] = ref[L['thigh']][1] @ d['knee']
        PC.solve_leg(M.legs, s, ref, row, f['x'], f['q'])
        if L['toes'] is not None and f['tq'] is not None:
            fx, fq = row[L['foot']]
            jto = L['jto']
            row[L['toes']] = [fx + fq @ jto.rp - f['tq'] @ jto.rc, f['tq']]
    return row


def generate(M, poses, frames, fps, st, floor):
    """The frames between the key poses. Returns (rows: per frame, per
    segment (COM, rotation, COM, ref head) like muscle_sim's keys; poles:
    {pole control: [world position per frame]}; report lines; stretches)."""
    rig = M.rig
    trk = Track(M, poses, st)
    segs = [(plan_jump if kind == 'JUMP' else plan)(M, trk, poses, i0, i1,
                                                    st, floor)
            for kind, i0, i1 in stretches(M, poses, st)]
    f0 = frames[0]
    ends = [sg.B.frame for sg in segs]
    F1 = []
    i = 0
    for f in frames:
        while i < len(segs) - 1 and f >= ends[i]:
            i += 1
        tt = (f - f0) / fps
        F1.append((segs[i], tt))
    F1 = [_frame1(M, sg, tt - sg.A.t, tt, st) for sg, tt in F1]
    n = len(F1)
    if st.physics and n > 4:
        trk.fix = _heavy(M, F1, fps)
        if trk.fix is not None:
            for sg in segs:
                for w_ in sg.steps['l'] + sg.steps['r']:
                    w_.pop('knots', None)
            F1 = [_frame1(M, F['sg'], F['t'], F['tt'], st) for F in F1]
    if n > 4:
        rt = math.sqrt(M.sc)
        # the torso leans into the hips' speeding up / slowing down, a
        # little into the walk, more into a run, and into a bend of the way
        pos = np.array([(F['p'].x, F['p'].y) for F in F1])
        vel = np.gradient(pos, axis=0) * fps
        k = np.hanning(2 * int(round(0.2 * fps)) + 3)
        k /= k.sum()
        pad = len(k) // 2
        vel = np.stack([np.convolve(np.pad(vel[:, i], pad, mode='edge'), k,
                                    mode='valid') for i in (0, 1)], axis=1)
        acc = np.gradient(vel, axis=0) * fps
        for j, F in enumerate(F1):
            if F['fly']:
                continue
            f_, l_ = _fwd(F['psi']), _left(F['psi'])
            a_ = acc[j][0] * f_.x + acc[j][1] * f_.y
            v_ = vel[j][0] * f_.x + vel[j][1] * f_.y
            al = acc[j][0] * l_.x + acc[j][1] * l_.y
            F['lean'] = (st.natural * F['edge'] * (
                LEAN[0] * math.atan(a_ / 9.81)
                + LEAN[1] * _clamp(v_ / (1.4 * rt), -1.0, 1.0))
                + RUN_LEAN * F['run'])
            F['bank'] = -BANK * F['edge'] * math.atan(al / 9.81)
        # the arm swing runs down the arm: upper arm, forearm, hand each
        # a moment later (not on a key pose's frame)
        idx = np.arange(n)
        lead = np.array([F['lead'] for F in F1])
        for key, lag in (('lead_up', 0.03), ('lead_fo', 0.07),
                         ('lead_ha', 0.11)):
            arr = np.interp(idx - lag * st.overlap * fps, idx, lead)
            for F, v in zip(F1, arr):
                F[key] = _lerp(F['lead'], float(v), F['edge'])
    need = [F['low'] for F in F1]
    lows = _ease_low(need, max(2, int(round(0.2 * fps))))
    # rounded off, never above what a standing leg needs
    for _ in range(2):
        lows = [max(n_, 0.25 * a + 0.5 * b + 0.25 * c) for n_, a, b, c in zip(
            need, [lows[0]] + lows[:-1], lows, lows[1:] + [lows[-1]])]
    lows = [0.0 if F['fly'] else lo for F, lo in zip(F1, lows)]
    # how each foot leaves the floor, with the hips where they are then
    for sg in segs:
        for w_ in getattr(sg, 'order', ()):
            j = _clamp((sg.A.t + w_['lift']) * fps, 0.0, len(lows) - 1.0)
            j0 = min(int(j), len(lows) - 2) if len(lows) > 1 else 0
            lo = (_lerp(lows[j0], lows[j0 + 1], j - j0) if len(lows) > 1
                  else lows[0])
            _lift_off(M, sg, w_, st, lo)
    rows = []
    poles = {n_: [] for n_ in poses[0].pole}
    for F, low in zip(F1, lows):
        row = _frame2(M, F, low, st)
        rows.append([(x, q, x, x + q @ rig.head_off[s.name])
                     for (x, q), s in zip(row, rig.segs)])
        for n_ in poles:
            xu, qu = row[rig.index[M.pole_up[n_]]]
            poles[n_].append(xu + qu @ F['B'].pole[n_])
    lines = []
    for sg in segs:
        span = f"{sg.A.frame}-{sg.B.frame}"
        if sg.kind == 'HOLD':
            lines.append(f"{span}: " + ("held (breathing)" if sg.still
                                        else "pose change on the spot"))
            continue
        if sg.kind == 'JUMP':
            lines.append(f"{span}: jump, {sg.rise:.2f} m up, "
                         f"{(sg.t_ld - sg.t_to) * fps:.0f} frames in the air")
            continue
        txt = (f"{span}: " + ("run, " if sg.gait == 'RUN' else "")
               + f"{sg.n} step{'s' if sg.n != 1 else ''}")
        if sg.i1 - sg.i0 > 1:
            txt += f" through {sg.i1 - sg.i0 - 1} pose" + (
                "s" if sg.i1 - sg.i0 > 2 else "")
        if sg.dist > 0.05 * M.sc:
            txt += f", {sg.dist:.1f} m at {sg.v:.1f} m/s"
        if sg.turn > math.radians(5.0):
            txt += f", turning {math.degrees(sg.turn):.0f} deg"
        spare = int(round((sg.T - sg.Tw) * fps))
        if spare > 1:
            txt += (f", waits {spare} frames "
                    + ("first" if st.wait == 'BEFORE' else "after"))
        lines.append(txt)
        if sg.note:
            v, ts, need_ = sg.note
            lines.append(f"{span}: too fast for a "
                         + ("run" if sg.gait == 'RUN' else "walk")
                         + f" ({v:.1f} m/s, a step every {ts:.2f} s) - about "
                         f"{need_ * fps:.0f} frames would make it one")
    return rows, poles, lines, segs


# ---------------------------------------------------------------------------
# The key poses of an action
# ---------------------------------------------------------------------------

def key_frames(action, f0, f1):
    """(frames with a key pose, frames with only a few keys). A key pose:
    at least half as many pose curves keyed as on the best keyed frame."""
    count = {}
    for fc in _iter_action_fcurves(action):
        if not fc.data_path.startswith('pose.bones['):
            continue
        n = len(fc.keyframe_points)
        if not n:
            continue
        buf = np.empty(n * 2, np.float32)
        fc.keyframe_points.foreach_get('co', buf)
        for f in set(np.rint(buf[0::2]).astype(int).tolist()):
            count[f] = count.get(f, 0) + 1
    if not count:
        return [], []
    top = max(count.values())
    poses = sorted(f for f, c in count.items() if c >= 0.5 * top)
    stray = sorted(f for f in count if f not in set(poses))
    inside = [f for f in poses if f0 <= f <= f1]
    if len(inside) >= 2:
        poses = inside
    return poses, [f for f in stray if poses and poses[0] < f < poses[-1]]


def _source(ob):
    """The action the poses are read from: the kept poses, or the action
    itself (first press, or the poses themselves edited after Restore)."""
    action = AB.action_of(ob)
    b = AB.backup_of(action, TAG)
    if b is None or AB.edit_state(action, TAG) == 'OWN':
        return action
    return b


def settings(scene):
    return getattr(scene, "arantools_pose_walk", None)


def run_steps(context, ob, op):
    """The tool, as a step generator (physics_pass runs it a slice at a
    time). Returns the report lines, or None after reporting an error."""
    t0 = time.time()
    scene = context.scene
    bst = B.settings(context, ob)
    segs = MS.check(ob, bst, op)
    if segs is None:
        return None
    st = settings(scene)
    kf, stray = key_frames(_source(ob), *B._scene_range(scene))
    if len(kf) < 2:
        op.report({'ERROR'}, "Key the whole character on at least two frames "
                             "(the poses to walk between).")
        return None
    if (kf[-1] - kf[0]) / (len(kf) - 1) < 4:
        op.report({'ERROR'}, f"{len(kf)} keyed frames between {kf[0]} and "
                             f"{kf[-1]}: this looks like finished animation. "
                             "Pose to Pose needs a few key poses.")
        return None
    yield ("Starting", 0.0)
    action = AB.prepare(context, ob, TAG, True)
    bst = B.settings(context, ob)           # the action may be a new copy
    root = bst.root_bone
    fps = scene.render.fps / scene.render.fps_base
    keys = yield from PC.part(
        MS.sample_steps(context, ob, segs, kf, MS.pole_bones(ob)), 0.0, 0.04)
    rig = MS.Rig(ob, segs, keys[0])
    rest = {s.name: MS._rest_frame(ob, s) for s in segs}
    floor = ground_of(rig, keys)
    M = Model(rig, rest)
    poses = [key_pose(M, keys[i], f, (f - kf[0]) / fps,
                      {n: v[i] for n, v in keys.extra.items()})
             for i, f in enumerate(kf)]
    mark_air(M, poses, floor)
    for i, P in enumerate(poses):
        P.idx = i
    fixed = []
    if st.fit_time:
        nf = fit_times(M, poses, st, floor, fps)
        if nf != kf:
            # the action's keys move along (controls this tool doesn't key
            # keep their poses on the poses' new frames)
            PC.warp_action(action, kf[0], np.interp(
                np.arange(kf[0], kf[-1] + 1), kf, nf) - kf[0])
            grow = nf[-1] - kf[-1]
            if scene.frame_end >= kf[-1]:
                scene.frame_end += grow
            if scene.use_preview_range and scene.frame_preview_end >= kf[-1]:
                scene.frame_preview_end += grow
            for i in range(len(kf) - 1):
                a, b = kf[i + 1] - kf[i], nf[i + 1] - nf[i]
                if a != b:
                    fixed.append(f"{kf[i]}-{kf[i + 1]} couldn't be done in "
                                 f"its frames: given {b - a} more (now "
                                 f"{nf[i]}-{nf[i + 1]})")
            for P, f in zip(poses, nf):
                P.frame, P.t = f, (f - nf[0]) / fps
            kf = nf
    frames = list(range(kf[0], kf[-1] + 1))
    yield ("Planning the steps", 0.05)
    rows, poles, lines, _segs = generate(M, poses, frames, fps, st, floor)
    lines[:0] = fixed
    K = MS.Keys(rows)
    K.extra = poles
    lines.insert(0, f"{len(kf)} key poses on frames "
                    + ", ".join(str(f) for f in kf))
    if stray:
        lines.append("Keys on " + ", ".join(str(f) for f in stray[:8])
                     + (" ..." if len(stray) > 8 else "")
                     + " are not poses (only a few controls keyed): ignored")
    if st.physics:
        S = MS.Frozen(MS.Settings(context, ob))
        # generated feet stand exactly still: a tight tolerance is enough
        S.contact_tol = min(S.contact_tol, 0.02)
        # Loose Arms: softer muscles from the shoulders down
        for part, k in (('arms', 0.6), ('hands', 0.4)):
            setattr(S, 'str_' + part,
                    getattr(S, 'str_' + part) * (1.0 - k * st.loose))
        Q = dict(frames=frames, keys=K, rig=rig, floor=floor, fps=fps,
                 hover=[], held=[False] * len(frames), cyclic=False,
                 period=None, lines=[], S=S, root=root, grow=(0, 0))
        yield from PC.part(MS.math_steps(Q), 0.06, 0.5)
        sim, left = tame(M, K, Q['sim'], fps)
        if left:
            lines.append("Physics left out on frames " + ", ".join(
                f"{frames[a]}-{frames[b]}" for a, b in left)
                + ": faster than a body can move (kept as generated)")
        else:
            lines += [ln for ln in Q['lines']
                      if ln.startswith(("Off balance", "Frames", "A foot"))]
            sim, tense = firm(M, K, sim, fps)
            lines.append(MS.loose_line(rig, Q['rows'], sim))
            if tense:
                lines.append(f"Arms kept tense on {tense} frames (moved fast "
                             "on purpose)")
    else:
        sim = [[(r[0], r[1]) for r in row] for row in K]
    ctrls, ep, ea = yield from PC.part(
        MS.writeback_steps(context, ob, action, rig, frames, sim, root, K,
                           False), 0.5, 1.0)
    lines.append(f"{len(frames)} frames keyed onto {len(ctrls)} controls "
                 f"(within {ep * 100:.1f} cm / {ea:.0f} deg) in "
                 f"{time.time() - t0:.1f} s")
    return lines


# ---------------------------------------------------------------------------
# Settings, operators, panel
# ---------------------------------------------------------------------------

class ARANTOOLS_PG_PoseWalk(PropertyGroup):
    """Pose to Pose settings (the scene's)."""
    stride: FloatProperty(
        name="Step Length", default=1.0, min=0.6, max=1.5, subtype='FACTOR',
        description="Longer steps (fewer of them) or shorter, quicker ones "
                    "for the same way in the same time. 1 = how people walk")
    step_height: FloatProperty(
        name="Step Height", default=1.0, min=0.0, max=3.0, subtype='FACTOR',
        description="How high the feet lift")
    hips: FloatProperty(
        name="Hip Motion", default=1.0, min=0.0, max=2.0, subtype='FACTOR',
        description="How much the hips swing, drop and shift over the "
                    "standing foot (the chest turns against them)")
    arms: FloatProperty(
        name="Arm Swing", default=1.0, min=0.0, max=2.0, subtype='FACTOR',
        description="How far the arms swing against the legs. Only as far "
                    "as they hang down: arms held out or up stay as posed")
    idle: FloatProperty(
        name="Idle Motion", default=1.0, min=0.0, max=3.0, subtype='FACTOR',
        description="Breathing and a slow weight shift where a pose is held "
                    "(the same pose keyed twice) or the character waits")
    relax: FloatProperty(
        name="Relax Arms", default=1.0, min=0.0, max=1.0,
        description="While walking the arms drop and swing beside the body, "
                    "whatever the poses hold them like, and come up into the "
                    "next pose over the walk's last second. 0: the arms "
                    "blend straight from one pose to the next")
    natural: FloatProperty(
        name="Natural Motion", default=1.0, min=0.0, max=2.0,
        description="What keeps it from looking machine made: no two steps "
                    "the same (length, width, height, timing), the torso "
                    "leaning into speeding up and stopping, head and arms "
                    "wandering a little. Fades out on your key poses' "
                    "frames; a pose held still only breathes and sways")
    seed: IntProperty(
        name="Seed", default=0, min=0,
        description="Another number, another take of the same walk")
    flow: EnumProperty(
        name="Flow",
        description="What happens on a pose between two others",
        items=[('THROUGH', "Move Through Poses",
                "The motion runs through a pose at speed (only what turns "
                "round there stops), and poses along a way are walked "
                "through on one curved line. The first and the last pose "
                "and a pose keyed twice (held) are still stopped on"),
               ('STOP', "Stop at Each Pose",
                "Every pose is come to rest on")],
        default='THROUGH')
    gait: EnumProperty(
        name="Gait",
        items=[('WALK', "Walk", "Always walk (Fix Impossible Timing gives a "
                                "too fast stretch more frames)"),
               ('AUTO', "Walk or Run", "Run where the frames between two "
                                       "poses are too few for a walk"),
               ('RUN', "Run", "Run wherever the way is long enough and "
                              "the frames make it fast enough")],
        default='WALK')
    overlap: FloatProperty(
        name="Overlap", default=1.0, min=0.0, max=2.0,
        description="Between the poses arms, hands and head trail the body, "
                    "the hand after the forearm after the upper arm; on "
                    "your key poses' frames they are where you put them. "
                    "0: everything moves at once")
    loose: FloatProperty(
        name="Loose Arms", default=0.6, min=0.0, max=1.0,
        description="Softer arm muscles in Physics: the arms lag, swing "
                    "out and settle more. 0: the Physics Pass settings as "
                    "they are")
    wait: EnumProperty(
        name="Spare Time",
        description="When there are more frames than the walk needs",
        items=[('AFTER', "Wait After", "Walk right away, stand at the next "
                                       "pose for the rest of the frames"),
               ('BEFORE', "Wait First", "Stand, then walk so the character "
                                        "arrives on the pose's frame")],
        default='AFTER')
    fit_time: BoolProperty(
        name="Fix Impossible Timing", default=True,
        description="Where the poses are too far apart for the frames "
                    "between them (it would have to run), give that stretch "
                    "the frames a brisk walk needs: the later poses move "
                    "later and the clip gets longer. Off: your frames are "
                    "kept and the report says where it is too fast")
    physics: BoolProperty(
        name="Physics", default=True,
        description="Run the Physics Pass' body on the walk: balance over "
                    "the planted feet (the weight shift), force limits, "
                    "loose parts lagging and settling. Uses this "
                    "animation's Physics Pass settings. Off: the plain "
                    "generated walk (faster)")
    report: StringProperty()


class ARANTOOLS_OT_PoseWalk(PP.JobRunner, Operator):
    """Fill the frames between key poses: key the whole character in a few
poses anywhere on the floor (or in the air, for a jump), this makes the
motion between them - pose changes, steps, turns, walks along a curved
way, runs, jumps. Runs in the background (Esc cancels). The poses are kept
(<name>_before_inbetween); Restore Poses brings them back"""
    bl_idname = "arantools.pose_walk"
    bl_label = "Pose to Pose"
    bl_options = {'REGISTER', 'UNDO'}

    tag = TAG
    what = "Pose to Pose"

    def _job(self, context, ob):
        action = AB.action_of(ob)
        if AB.is_backup(action, TAG):
            self.report({'ERROR'}, f"'{action.name}' holds the kept poses. "
                                   "Make the animation itself active.")
            return None
        return run_steps(PP._Ctx(context, ob), ob, self)

    def _done(self, ob, lines):
        st = settings(bpy.context.scene)
        st.report = "\n".join(lines)
        AB.mark_written(AB.action_of(ob), TAG)
        for ln in lines:
            print("[Pose to Pose]", ln)
        self.report({'INFO'}, "Pose to Pose done - the report is in the panel.")


class ARANTOOLS_OT_PoseWalkRestore(Operator):
    """Bring back the key poses as they were before Pose to Pose (to change
a pose and press again). The walk is kept as <name>_inbetween (hidden with
the backups)"""
    bl_idname = "arantools.pose_walk_restore"
    bl_label = "Restore Poses"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not PP.running() and ob is not None and ob.type == 'ARMATURE'
                and AB.backup_of(AB.action_of(ob), TAG) is not None)

    def execute(self, context):
        ob = context.active_object
        name = AB.restore(context, ob, TAG)
        AB.mark_written(AB.action_of(ob), TAG, original=True)
        settings(context.scene).report = ""
        self.report({'INFO'}, f"The poses of '{name}' are back. The walk is "
                              f"'{name}_inbetween'.")
        return {'FINISHED'}


def draw_inline(layout, context):
    ob = context.active_object
    col = layout.column(align=True)
    if ob is None or ob.type != 'ARMATURE':
        col.label(text="Select an armature with a few keyed poses.", icon='INFO')
        return
    action = AB.action_of(ob)
    if action is None:
        col.label(text="The armature has no animation.", icon='INFO')
        return
    st = settings(context.scene)
    busy = PP.running()
    has = AB.backup_of(action, TAG) is not None
    col.label(text="Key the whole character in a few poses,", icon='INFO')
    col.label(text="on the floor or in the air. This moves between them.")
    body = layout.column()
    body.enabled = not busy
    box = body.box()
    c = box.column(align=True)
    c.prop(st, "stride", slider=True)
    c.prop(st, "step_height", slider=True)
    c.prop(st, "hips", slider=True)
    c.prop(st, "arms", slider=True)
    c.prop(st, "idle", slider=True)
    c.prop(st, "relax", slider=True)
    row = c.row(align=True)
    row.prop(st, "natural", slider=True)
    row.prop(st, "seed", text="")
    c.prop(st, "overlap", slider=True)
    c.prop(st, "loose", slider=True)
    c.separator()
    c.prop(st, "flow", text="")
    c.prop(st, "gait", text="")
    c.prop(st, "wait", text="")
    c.prop(st, "fit_time")
    c.prop(st, "physics")
    if st.physics:
        c.label(text="Stiffness, Wobble ...: the Physics Pass settings")
    if busy:
        box = layout.box()
        c = box.column(align=True)
        c.progress(factor=PP._JOB.get('done', 0.0), type='BAR',
                   text=f"{PP._JOB.get('label', '')} "
                        f"{PP._JOB.get('done', 0.0) * 100:.0f}%")
        row = c.row(align=True)
        row.scale_y = 1.3
        row.operator(PP.ARANTOOLS_OT_PhysicsCancel.bl_idname, icon='CANCEL',
                     text="Cancel (Esc)")
    else:
        row = layout.row(align=True)
        row.scale_y = 1.5
        row.operator(ARANTOOLS_OT_PoseWalk.bl_idname, icon='MOD_DASH',
                     text="Fill Again From the Poses" if has
                     else "Fill Between the Poses")
    layout.operator(ARANTOOLS_OT_PoseWalkRestore.bl_idname, icon='RECOVER_LAST')
    if st.report and not busy:
        box = layout.box()
        c = box.column(align=True)
        for ln in st.report.split("\n"):
            c.label(text=ln)


classes = [ARANTOOLS_PG_PoseWalk, ARANTOOLS_OT_PoseWalk,
           ARANTOOLS_OT_PoseWalkRestore]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_pose_walk = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_PoseWalk)


def unregister():
    if hasattr(bpy.types.Scene, "arantools_pose_walk"):
        del bpy.types.Scene.arantools_pose_walk
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
