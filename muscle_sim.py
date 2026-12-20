"""Muscle Sim - the Physics Pass method that makes keyed animation move like
a real body (Cascadeur's AutoPhysics idea: keep the pose, correct the mass).

  1. Body (Rig): one rigid body per ARP segment (pelvis, spine, neck, head,
     clavicles, arms, hands, thighs, shins, feet, toes) with de Leva 1996
     masses; sole points (heels, balls, toe tips) from the rest pose.
  2. Keys (sample): every frame, each body's keyed place / rotation.
  3. Correct (physics_corrector.py): planted feet pinned, the centre of mass
     moved onto a path the floor and gravity can really produce (jumps on a
     parabola, landings and take-offs within Max Force - the knees give),
     the legs re-solved onto their pins.
  4. Secondary (secondary): the spine, head, arms and hands hang on the
     corrected hips with muscles pulling to their keyed rotations (Stiffness,
     Wobble, per body part) - they lag, overshoot and settle.
  5. Write back (writeback): the result is put onto the rig's controls -
     root, spine, neck, head, clavicles, FK arms / legs, IK hands / feet and
     their poles - with a key every frame.
"""

import math

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import muscle_core as MC

BODY_KG = 70.0

# name, ref bone(s), start (bone, end), end (bone, end), parent, group, mass
# fraction (de Leva 1996), radius / length (inertia)
_SPEC = [
    ('pelvis', ['root.x'], (['root.x'], 'tail'), (['root.x'], 'head'),
     None, 'spine', 0.142, 0.8),
    ('spine1', ['spine_01.x'], (['spine_01.x'], 'head'), (['spine_01.x'], 'tail'),
     'pelvis', 'spine', 0.1355, 0.6),
    ('chest', ['spine_02.x'], (['spine_02.x'], 'head'), (['spine_02.x'], 'tail'),
     'spine1', 'spine', 0.1396, 0.7),
    ('neck', ['neck.x'], (['neck.x'], 'head'), (['neck.x'], 'tail'),
     'chest', 'head', 0.0094, 0.5),
    ('head', ['head.x'], (['head.x'], 'head'), (['head.x'], 'tail'),
     'neck', 'head', 0.06, 0.45),
]
for _s in ('l', 'r'):
    _SPEC += [
        (f'clav.{_s}', [f'shoulder.{_s}'], ([f'shoulder.{_s}'], 'head'),
         ([f'shoulder.{_s}'], 'tail'), 'chest', 'arms', 0.01, 0.25),
        (f'uparm.{_s}', [f'arm_stretch.{_s}'], ([f'shoulder.{_s}'], 'tail'),
         ([f'arm_stretch.{_s}'], 'tail'), f'clav.{_s}', 'arms', 0.0271, 0.18),
        (f'forearm.{_s}', [f'forearm_stretch.{_s}'],
         ([f'forearm_stretch.{_s}'], 'head'),
         ([f'forearm_twist.{_s}', f'forearm_stretch.{_s}'], 'tail'),
         f'uparm.{_s}', 'arms', 0.0162, 0.15),
        (f'hand.{_s}', [f'hand.{_s}'], ([f'hand.{_s}'], 'head'),
         ([f'hand.{_s}'], 'tail'), f'forearm.{_s}', 'hands', 0.0061, 0.4),
        (f'thigh.{_s}', [f'thigh_stretch.{_s}'],
         ([f'thigh_twist.{_s}', f'thigh_stretch.{_s}'], 'head'),
         ([f'thigh_stretch.{_s}'], 'tail'), 'pelvis', 'legs', 0.1416, 0.2),
        (f'shin.{_s}', [f'leg_stretch.{_s}'], ([f'leg_stretch.{_s}'], 'head'),
         ([f'leg_twist.{_s}', f'leg_stretch.{_s}'], 'tail'),
         f'thigh.{_s}', 'legs', 0.0433, 0.15),
        (f'foot.{_s}', [f'foot.{_s}'], ([f'foot.{_s}'], 'head'),
         ([f'foot.{_s}'], 'tail'), f'shin.{_s}', 'feet', 0.011, 0.35),
        (f'toes.{_s}', [f'toes_01.{_s}'], ([f'toes_01.{_s}'], 'head'),
         ([f'toes_01.{_s}'], 'tail'), f'foot.{_s}', 'feet', 0.0027, 0.3),
    ]
    # fingers: base (metacarpal) + 3 joints, the thumb 3 joints. Optional:
    # a rig without them just has none
    for _f in ('index', 'middle', 'ring', 'pinky'):
        _b = f'c_{_f}1_base.{_s}'
        _p = f'{_f}1.{_s}'
        _SPEC += [
            (f'{_f}0.{_s}', [_b], ([_b], 'head'), ([_b], 'tail'),
             f'hand.{_s}', 'fingers', 0.0005, 0.3),
            (f'{_f}1.{_s}', [_p], ([_p], 'head'), ([_p], 'tail'),
             f'{_f}0.{_s}', 'fingers', 0.0003, 0.3),
        ]
        for _n, _m in ((2, 0.0002), (3, 0.00012)):
            _c = f'c_{_f}{_n}.{_s}'
            _SPEC.append((f'{_f}{_n}.{_s}', [_c], ([_c], 'head'), ([_c], 'tail'),
                          f'{_f}{_n - 1}.{_s}', 'fingers', _m, 0.3))
    for _n, _r, _m in ((1, f'thumb1.{_s}', 0.0005), (2, f'c_thumb2.{_s}', 0.0003),
                       (3, f'c_thumb3.{_s}', 0.00015)):
        _SPEC.append((f'thumb{_n}.{_s}', [_r], ([_r], 'head'), ([_r], 'tail'),
                      f'hand.{_s}' if _n == 1 else f'thumb{_n - 1}.{_s}',
                      'fingers', _m, 0.3))

GROUPS = ('spine', 'head', 'arms', 'hands', 'fingers', 'legs', 'feet')

# the control that poses each finger segment (FK, rotation)
FINGER_CTRL = {}
for _s in ('l', 'r'):
    for _f in ('index', 'middle', 'ring', 'pinky'):
        FINGER_CTRL[f'{_f}0.{_s}'] = (f'c_{_f}1_base.{_s}', 0)
        for _n in (1, 2, 3):
            FINGER_CTRL[f'{_f}{_n}.{_s}'] = (f'c_{_f}{_n}.{_s}', _n)
    for _n in (1, 2, 3):
        FINGER_CTRL[f'thumb{_n}.{_s}'] = (f'c_thumb{_n}.{_s}', _n)


def _first(ob, names):
    for n in names:
        if n in ob.pose.bones:
            return n
    return None


class Seg:
    pass


def resolve(ob):
    """The ARP segments this rig has (missing optional ones are dropped,
    their children re-parented). Returns [Seg] parent-first, or an error."""
    segs, by = [], {}
    for name, refs, st, en, parent, group, frac, rad in _SPEC:
        ref = _first(ob, refs)
        sb = _first(ob, st[0])
        eb = _first(ob, en[0])
        if not (ref and sb and eb):
            if name in ('pelvis',):
                return None, f"No '{refs[0]}' bone: Muscle Sim needs an Auto-Rig Pro biped."
            continue
        while parent is not None and parent not in by:
            parent = next((s[4] for s in _SPEC if s[0] == parent), None)
        s = Seg()
        s.name, s.ref, s.start, s.end = name, ref, (sb, st[1]), (eb, en[1])
        s.parent, s.group, s.frac, s.rad = parent, group, frac, rad
        segs.append(s)
        by[name] = s
    for need in ('thigh.l', 'shin.l', 'foot.l', 'thigh.r', 'shin.r', 'foot.r'):
        if need not in by:
            return None, "Muscle Sim needs both legs (thigh, leg, foot bones)."
    return segs, None


def _pt(ob, pb_or_bone, end):
    v = pb_or_bone.head if end == 'head' else pb_or_bone.tail
    return ob.matrix_world @ v


def _rest_pt(ob, bone, end):
    v = bone.head_local if end == 'head' else bone.tail_local
    return ob.matrix_world @ v


def sample(context, ob, segs, frames):
    return PC.drain(sample_steps(context, ob, segs, frames, pole_bones(ob)))


class Keys(list):
    """sample_steps' rows; .extra = {bone: [world head per frame]}."""
    extra = {}


def pole_bones(ob):
    return [n for s in 'lr' for n in (f'c_leg_pole.{s}', f'c_arms_pole.{s}')
            if n in ob.pose.bones]


def key_reader(ob, segs, extra=()):
    """(Keys collected so far, read()): read() adds the pose the rig is in
    now as the next row: per segment (COM, rotation, start point, ref head),
    world. `extra` bones: their world heads go to .extra (the write-back's
    pole targets)."""
    rw = ob.matrix_world.to_quaternion()
    mw = ob.matrix_world
    out = Keys()
    out.extra = {n: [] for n in extra}
    pbs = ob.pose.bones

    def read(*_a):
        row = []
        for s in segs:
            a = _pt(ob, pbs[s.start[0]], s.start[1])
            b = _pt(ob, pbs[s.end[0]], s.end[1])
            q = (rw @ pbs[s.ref].matrix.to_quaternion()).normalized()
            row.append(((a + b) * 0.5, q, a, mw @ pbs[s.ref].head))
        out.append(row)
        for n, hs in out.extra.items():
            hs.append(mw @ pbs[n].head)
    return out, read


def sample_steps(context, ob, segs, frames, extra=()):
    """Per frame, per segment: (COM, rotation, ...) of the keyed pose (see
    key_reader). A step generator, one step per frame."""
    scene = context.scene
    keep = scene.frame_current
    out, read = key_reader(ob, segs, extra)
    for f in frames:
        scene.frame_set(f)
        read()
        yield ("Reading the keys", len(out) / len(frames))
    scene.frame_set(keep)
    return out


def _sole_points(ob, segs):
    """Floor points in the rest pose (rest floor = lowest foot / toe point):
    heel (2), ball (2) on the foot, tip (2) on the toes. World, rest."""
    bones = ob.data.bones
    pts = {}
    by = {s.name: s for s in segs}
    for side in ('l', 'r'):
        f = by.get(f'foot.{side}')
        t = by.get(f'toes.{side}')
        if f is None:
            continue
        fb = bones[f.ref]
        ankle = _rest_pt(ob, fb, 'head')
        ball = _rest_pt(ob, fb, 'tail')
        tip = _rest_pt(ob, bones[t.ref], 'tail') if t else ball
        fwd = tip - ankle
        fwd.z = 0.0
        L = fwd.length or 0.2
        fwd /= L
        lat = Vector((-fwd.y, fwd.x, 0.0))
        w = 0.22 * L
        pts[f.name] = [ankle - fwd * (0.2 * L) + lat * (0.6 * w * k)
                       for k in (-1, 1)]
        pts[f.name] += [ball + lat * (w * k) for k in (-1, 1)]
        if t is not None:
            pts[t.name] = [tip - fwd * (0.05 * L) + lat * (0.6 * w * k)
                           for k in (-1, 1)]
    floor = min(p.z for ps in pts.values() for p in ps)
    for ps in pts.values():
        for p in ps:
            p.z = floor
    return pts


def _rest_frame(ob, s):
    """COM and rotation of a segment in the rest pose (world)."""
    bones = ob.data.bones
    a = _rest_pt(ob, bones[s.start[0]], s.start[1])
    b = _rest_pt(ob, bones[s.end[0]], s.end[1])
    q = (ob.matrix_world.to_quaternion()
         @ bones[s.ref].matrix_local.to_quaternion()).normalized()
    return (a + b) * 0.5, q


class Rig:
    """The ragdoll built for one armature: bodies, joints, sole contacts."""

    def __init__(self, ob, segs, key0):
        self.segs = segs
        self.index = {s.name: i for i, s in enumerate(segs)}
        unit = 1.0
        self.bodies = []
        for i, s in enumerate(segs):
            com, q = key0[i][0], key0[i][1]
            ra, _rq = _rest_frame(ob, s)
            bones = ob.data.bones
            pa = _rest_pt(ob, bones[s.start[0]], s.start[1])
            pb_ = _rest_pt(ob, bones[s.end[0]], s.end[1])
            L = max((pb_ - pa).length * unit, 0.03)
            m = BODY_KG * s.frac
            r = s.rad * L
            Iax = 0.5 * m * r * r
            Ip = m * (3 * r * r + L * L) / 12.0
            b = MC.Body(s.name, m, (Ip, Iax, Ip), com, q)
            self.bodies.append(b)
        # joints: the child's start point, in both frames (keyed first frame)
        self.joints = []
        for i, s in enumerate(segs):
            if s.parent is None:
                continue
            pi = self.index[s.parent]
            pj = key0[i][2]
            bp, bc = self.bodies[pi], self.bodies[i]
            rp = bp.q.conjugated() @ (pj - bp.x)
            rc = bc.q.conjugated() @ (pj - bc.x)
            self.joints.append(MC.Joint(bp, bc, rp, rc, 0.0, s.group))
        self.parent_of = {j.c.name: j for j in self.joints}
        # swinging inertia of each joint: its subtree about the joint point
        kids = {}
        for s in segs:
            kids.setdefault(s.parent, []).append(s.name)
        for j in self.joints:
            pj = j.c.x + j.c.q @ j.rc
            sub = set()
            stack = [j.c.name]
            while stack:
                n = stack.pop()
                sub.add(n)
                stack += kids.get(n, [])

            j.sub = [self.bodies[self.index[n]] for n in self.index if n in sub]
            j.rest = [self.bodies[self.index[n]] for n in self.index
                      if n not in sub]
            j.update_inertia()
            # stiffness from the inertia the muscle really swings (both sides)
            j.I_eff = j.I_sub * j.I_rest / (j.I_sub + j.I_rest)
            if j.group in ('legs', 'feet'):
                # a standing leg carries the body: as strong as the weight
                # above it needs, not just enough to swing the leg
                j.I_eff = max(j.I_sub, j.I_rest)
        # joint limits: what the secondary motion may not do to a body
        bones = ob.data.bones

        def rest_dir(s):
            return (_rest_pt(ob, bones[s.end[0]], s.end[1])
                    - _rest_pt(ob, bones[s.start[0]], s.start[1])).normalized()
        for j in self.joints:
            kind = j.c.name.rsplit('.', 1)[0]
            sp, sc = segs[self.index[j.p.name]], segs[self.index[j.c.name]]
            _x, qp_r = _rest_frame(ob, sp)
            _x, qc_r = _rest_frame(ob, sc)
            if kind == 'shin' and j.p.name.startswith('thigh.'):
                # the knee: the leg IK's hinge (bend plane of the rest pose,
                # which Auto-Rig Pro's IK keeps)
                ax = rest_dir(sp).cross(rest_dir(sc))
                if ax.length > 1e-3:
                    j.limit = MC.LIMIT_HINGE
                    j.axis = qp_r.conjugated() @ ax.normalized()
                    j.r0 = qp_r.conjugated() @ qc_r
                    j.rest_bend = math.asin(min(1.0, ax.length))
            elif kind in LEASH:
                # spin about its own bone and swing, around the keyed pose
                j.limit = MC.LIMIT_TWIST
                j.axis = qc_r.conjugated() @ rest_dir(sc)
                tw, j.cone = LEASH[kind]
                j.lo, j.hi = -tw, tw
        # sole contacts (rest pose -> body frames)
        self.contacts = []
        for name, pts in _sole_points(ob, segs).items():
            s = segs[self.index[name]]
            com_r, q_r = _rest_frame(ob, s)
            b = self.bodies[self.index[name]]
            for p in pts:
                self.contacts.append(MC.Contact(b, q_r.conjugated() @ (p - com_r)))
        self.soles = list(self.contacts)
        self.mass = sum(b.m for b in self.bodies)
        # where each ref bone's head sits in its body (keyed first frame)
        self.head_off = {s.name: key0[i][1].conjugated() @ (key0[i][3] - key0[i][0])
                         for i, s in enumerate(segs)}


# the parts the secondary motion moves (the pelvis follows the corrector;
# legs and feet only while their foot is off the floor, see FREE_BLEND)
WOBBLY = ('spine', 'head', 'arms', 'hands', 'fingers', 'legs', 'feet')
LEGGED = ('legs', 'feet')
# how much of the Wobble each part gets
_WOBBLE = dict(spine=0.5, head=1.0, arms=1.0, hands=1.0, fingers=1.0,
               legs=0.6, feet=1.0)
FREE_BLEND = 3     # frames from a plant until a leg swings freely
# passive joint damping (1/s): tissue friction, there however slack the
# muscles are (Stiffness near 0: an undamped limp arm whipped like a chain of
# pendulums, its hand turning 160 deg in a frame). Fingers more: a tiny limp
# chain on a whipping hand is chaotic. At 6 a landing turned a 1e-9 nudge into
# a 9 cm different flop (the arms too): tissue damps more than that
PASSIVE_DAMP = 12.0
_PASSIVE = dict(fingers=25.0)
# joint limits of the secondary motion (a body's range: the keys always stay
# allowed). Knee: a hinge, bent from 5 deg past straight to 150 deg (further
# only where the keys go further). The rest: how far a part may spin about
# its bone / swing away from where the keys put it (deg) - no leg or arm
# spinning round, no hand or finger flailing at high Wobble
KNEE_RANGE = (math.radians(-5.0), math.radians(150.0))
_LEASH_DEG = dict(thigh=(25, 60), foot=(15, 40), toes=(5, 30),
                  clav=(15, 15), uparm=(30, 90), forearm=(30, 90),
                  hand=(30, 60), spine1=(15, 25), chest=(15, 25),
                  neck=(30, 45), head=(30, 45))
for _f in ('index', 'middle', 'ring', 'pinky'):
    # the metacarpal (0) hardly moves in the palm (the rig even couples
    # ring and pinky ones); the finger joints swing
    _LEASH_DEG[f'{_f}0'] = (5, 10)
    for _n in range(1, 4):
        _LEASH_DEG[f'{_f}{_n}'] = (20, 50)
for _n in (1, 2, 3):
    _LEASH_DEG[f'thumb{_n}'] = (20, 50)
LEASH = {k: (math.radians(t), math.radians(c)) for k, (t, c) in _LEASH_DEG.items()}


def _slerp(a, b, t):
    if a.dot(b) < 0:
        b = -b
    return a.slerp(b, t)


_DLL = None          # native/physics_sim.dll's sim_frame; False: not loadable
USE_NATIVE = True    # False: always the Python simulation (reference)


def _native():
    """The C simulation (same algorithm as MC.Secondary.step, ~50x faster),
    or None: then the Python one runs."""
    global _DLL
    if not USE_NATIVE:
        return None
    if _DLL is None:
        import ctypes
        import os
        path = os.path.join(os.path.dirname(__file__), "native",
                            "physics_sim.dll")
        try:
            # load a copy: a loaded DLL is locked on Windows, and the addon's
            # own file must stay replaceable (rebuild, update) while Blender
            # runs. One copy per build; older copies are dropped if free.
            import glob
            import shutil
            import tempfile
            st = os.stat(path)
            tmp = tempfile.gettempdir()
            copy = os.path.join(tmp, f"arantools_physics_sim_{st.st_mtime_ns}_"
                                     f"{st.st_size}.dll")
            for old in glob.glob(os.path.join(tmp, "arantools_physics_sim_*.dll")):
                if old != copy:
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            if not os.path.exists(copy):
                shutil.copyfile(path, copy)
            f = ctypes.CDLL(copy).sim_frame
            I, D, P = ctypes.c_int, ctypes.c_double, ctypes.c_void_p
            f.argtypes = [I, I, I, D, D, D, I] + [P] * 39 + [D, D]
            f.restype = None
            _DLL = f
        except (OSError, AttributeError):
            _DLL = False
    return _DLL or None


def _native_steps(sim, W, bodies, kin, legs, rows, rel, relw, support, free,
                  warm, travel, P, total, sub, h, S, set_limits):
    """secondary_steps' frame loop in C: returns the simulated rows after the
    first (the bodies are left in their last state, as the Python loop)."""
    import numpy as np
    f8 = lambda a: np.ascontiguousarray(a, dtype=np.float64)  # noqa: E731
    i4 = lambda a: np.ascontiguousarray(a, dtype=np.int32)    # noqa: E731
    B, J, F = len(bodies), len(W.joints), len(rows)
    at = {id(b): i for i, b in enumerate(bodies)}
    m = f8([b.m for b in bodies])
    inv_m = f8([b.inv_m for b in bodies])       # 0 on kinematic bodies
    I = f8([tuple(b.I) for b in bodies])
    inv_I = f8([tuple(b.inv_I) for b in bodies])
    x = f8([tuple(b.x) for b in bodies])
    q = f8([tuple(b.q) for b in bodies])        # (w, x, y, z)
    v = f8([tuple(b.v) for b in bodies])
    w = f8([tuple(b.w) for b in bodies])
    xp, qp = x.copy(), q.copy()
    kinf = i4([b.name in kin for b in bodies])
    jp = i4([at[id(j.p)] for j in W.joints])
    jc = i4([at[id(j.c)] for j in W.joints])
    rp = f8([tuple(j.rp) for j in W.joints])
    rc = f8([tuple(j.rc) for j in W.joints])
    omega = f8([j.omega for j in W.joints])
    zeta = f8([j.zeta for j in W.joints])
    k, max_tau, I_sub = np.zeros(J), np.zeros(J), np.zeros(J)
    sub_len = i4([len(j.sub) for j in W.joints])
    sub_start = i4(np.concatenate(([0], np.cumsum(sub_len)[:-1])) if J else [])
    sub_idx = i4([at[id(b)] for j in W.joints for b in j.sub])
    RX = f8([[tuple(p) for p, _q in r] for r in rows])          # F, B, 3
    RQ = f8([[tuple(o) for _p, o in r] for r in rows])          # F, B, 4
    REL = f8([[tuple(o) for o in r] for r in rel]).reshape(F, J, 4)
    RELW = f8([[tuple(o) for o in r] for r in relw]).reshape(F, J, 3)
    ltype = i4([j.limit for j in W.joints])
    laxis = f8([tuple(j.axis) for j in W.joints])
    lr0 = f8([tuple(j.r0) for j in W.joints])
    lcone = f8([j.cone for j in W.joints])
    pdamp = f8([j.passive for j in W.joints])
    LLO, LHI = np.zeros((F, J)), np.zeros((F, J))
    for kk in range(F):
        set_limits(kk)
        LLO[kk] = [j.lo for j in W.joints]
        LHI[kk] = [j.hi for j in W.joints]
    HOLD = np.zeros((F, B))
    for i, _b, side in legs:
        HOLD[:, i] = 1.0 if free is None else 1.0 - np.asarray(free[side], float)
    SUP = np.ones(F) if support is None else f8(support)
    T = f8(tuple(travel))
    c = lambda a: a.ctypes.data  # noqa: E731
    fixed = [c(a) for a in (m, inv_m, I, inv_I, x, q, v, w, xp, qp, kinf, jp,
                            jc, rp, rc, omega, zeta, k, max_tau, I_sub,
                            sub_start, sub_len, sub_idx)]
    out = []
    for g in range(total):
        yield ("Loose parts", g / total)
        ka = g % P if warm else g
        kc = (g + 1) % P if warm else g + 1
        kx0 = f8(RX[ka] + T * (g // P)) if warm else RX[ka]
        kx1 = f8(RX[kc] + T * ((g + 1) // P)) if warm else RX[kc]
        sim(B, J, sub, h, S.gravity, S.power, W.iters, *fixed,
            c(REL[ka]), c(REL[ka + 1]), c(RELW[ka + 1]),
            c(kx0), c(RQ[ka]), c(kx1), c(RQ[kc]),
            c(HOLD[ka]), c(HOLD[ka + 1]), c(ltype), c(laxis), c(lr0), c(lcone),
            c(LLO[ka]), c(LHI[ka]), c(pdamp), float(SUP[ka]),
            float(SUP[ka + 1]))
        out.append([(Vector(p), Quaternion(o))
                    for p, o in zip(x.tolist(), q.tolist())])
    for b, p, o, vv, ww in zip(bodies, x.tolist(), q.tolist(), v.tolist(),
                               w.tolist()):
        b.x, b.q, b.v, b.w = Vector(p), Quaternion(o), Vector(vv), Vector(ww)
    return out


def secondary(rig, keys, rows, fps, S, warm=0, travel=None, support=None,
              free=None):
    return PC.drain(secondary_steps(rig, keys, rows, fps, S, warm, travel,
                                    support, free))


def secondary_steps(rig, keys, rows, fps, S, warm=0, travel=None,
                    support=None, free=None):
    """A step generator, one step per simulated frame. The spine, head,
    arms, hands and fingers on top of the corrected rows: the pelvis follows
    rows exactly, the rest hang on it and their muscles pull to the keyed
    relative rotations. Returns rows like `rows`.

    free: {side: per frame 0..1} how free that leg is (0: its foot is
    planted or about to be - the leg follows rows exactly; 1: it swings on
    its muscles). None: legs always exact.

    warm > 0: a loop. keys / rows hold one cycle (the last frame = the first
    again plus travel); `warm` cycles run first on wrapped targets and the
    one after them is returned. support: per frame how much of the body
    the floor carries (0 in the air .. 1); the loose parts feel gravity only
    for the rest (muscle tone holds them up, they don't sag)."""
    bodies, joints = rig.bodies, rig.joints
    kin = {s.name for s in rig.segs if s.group not in WOBBLY or s.parent is None}
    legs = [(i, b, b.name.rsplit('.', 1)[-1])
            for i, (s, b) in enumerate(zip(rig.segs, bodies))
            if s.group in LEGGED and s.parent is not None]
    W = MC.Secondary(bodies, joints, kin, gravity=S.gravity)
    dt = 1.0 / fps
    sub = max(4, int(S.substeps))
    h = dt / sub
    F = len(rows)
    P = F - 1
    travel = travel if travel is not None else Vector()

    # muscles
    hz = {g: S.stiffness * getattr(S, f"str_{g}") for g in WOBBLY}
    for j in W.joints:
        j.omega = 2.0 * math.pi * (0.5 + 14.5 * hz[j.group])
        j.zeta = max(0.05, 1.0 - 0.9 * S.wobble * _WOBBLE[j.group])
        j.passive = _PASSIVE.get(j.group, PASSIVE_DAMP)

    # muscle targets: the corrected pose (the keys moved rigidly, the legs
    # as the corrector solved them)
    rel = [[rows[k][rig.index[j.p.name]][1].conjugated()
            @ rows[k][rig.index[j.c.name]][1] for j in W.joints] for k in range(F)]
    relw = []
    for k in range(F):
        k2 = min(k + 1, F - 1)
        k1 = k2 - 1
        relw.append([MC.rot_error(rel[k2][n], rel[k1][n]) * fps
                     for n in range(len(W.joints))])

    # knee range per frame: the body's, widened to what the rows do there
    hinge_phi = {n: [MC.hinge_angle(j, rows[k][rig.index[j.p.name]][1],
                                    rows[k][rig.index[j.c.name]][1])
                     for k in range(F)]
                 for n, j in enumerate(W.joints) if j.limit == MC.LIMIT_HINGE}

    def set_limits(k):
        """Hinge ranges for the step from frame k to k + 1."""
        k1 = min(k + 1, F - 1)
        for n, ph in hinge_phi.items():
            j = W.joints[n]
            j.lo = min(KNEE_RANGE[0] - j.rest_bend, ph[k], ph[k1])
            j.hi = max(KNEE_RANGE[1] - j.rest_bend, ph[k], ph[k1])

    def row_at(g):
        k = g % P if warm else g
        off = travel * (g // P) if warm else Vector()
        return [(x + off, q) for x, q in rows[k]], k

    # start: the corrected pose and its velocities
    r0, _k = row_at(0)
    r1, _k = row_at(1)
    for b, (x, q), (x1, q1) in zip(bodies, r0, r1):
        b.x, b.q = x.copy(), q.copy()
        b.v = (x1 - x) * fps
        b.w = MC.rot_error(q1, q) * fps
    kin_b = [(i, b) for i, b in enumerate(bodies) if b.name in kin]

    out = [[(b.x.copy(), b.q.copy()) for b in bodies]]
    total = (warm + 1) * P if warm else P
    sim = _native()
    try:
        if sim is not None:
            out += yield from _native_steps(
                sim, W, bodies, kin, legs, rows, rel, relw, support, free,
                warm, travel, P, total, sub, h, S, set_limits)
        for g in range(total if sim is None else 0):
            yield ("Loose parts", g / total)
            a, k = row_at(g)
            c, _k = row_at(g + 1)
            set_limits(k)
            for j in W.joints:
                j.update_inertia()
                j.k = j.omega * j.omega * j.I_sub
                j.max_tau = S.power * j.k if S.power < 5.0 else 1e30
            for s in range(1, sub + 1):
                t = s / sub
                for n, j in enumerate(W.joints):
                    j.target = _slerp(rel[k][n], rel[k + 1][n], t)
                    j.target_w = relw[k + 1][n] if k + 1 < F else relw[k][n]
                sp = 1.0 if support is None else (
                    support[k] + (support[k + 1] - support[k]) * t)
                held = {}
                for i, b, side in legs:
                    fr = 0.0 if free is None else (
                        free[side][k] + (free[side][k + 1] - free[side][k]) * t)
                    if fr < 1.0:
                        held[b] = (a[i][0].lerp(c[i][0], t),
                                   _slerp(a[i][1], c[i][1], t), 1.0 - fr)
                W.step(h, {b: (a[i][0].lerp(c[i][0], t),
                               _slerp(a[i][1], c[i][1], t)) for i, b in kin_b},
                       felt=1.0 - min(max(sp, 0.0), 1.0), held=held)
            out.append([(b.x.copy(), b.q.copy()) for b in bodies])
    finally:
        W.release()
    if warm:
        back = travel * warm
        out = [[(x - back, q) for x, q in row] for row in out[warm * P:]]
    return out


def loop_period(action):
    """Frames in one cycle: the most common key span of the curves that
    have a Cycles modifier (None if the action doesn't loop)."""
    from collections import Counter
    from .animation import _iter_action_fcurves
    spans = Counter()
    for fc in _iter_action_fcurves(action):
        kp = fc.keyframe_points
        if len(kp) > 1 and any(m.type == 'CYCLES' for m in fc.modifiers):
            spans[round(kp[-1].co.x - kp[0].co.x, 2)] += 1
    if not spans:
        return None
    p = spans.most_common(1)[0][0]
    return int(round(p)) if p >= 2 else None


def _reduced(rig, row):
    """Pelvis place / rotation and every joint's relative rotation."""
    rels = [row[rig.index[j.p.name]][1].conjugated() @ row[rig.index[j.c.name]][1]
            for j in rig.joints]
    return row[0][0], row[0][1], rels


def _rebuild(rig, x0, q0, rels):
    """Body places / rotations from the pelvis and the joint rotations
    (parent first), every joint closed."""
    x = {rig.segs[0].name: x0}
    q = {rig.segs[0].name: q0}
    for j, rel in zip(rig.joints, rels):
        qp, xp = q[j.p.name], x[j.p.name]
        qc = (qp @ rel).normalized()
        q[j.c.name] = qc
        x[j.c.name] = xp + qp @ j.rp - qc @ j.rc
    return [(x[s.name], q[s.name]) for s in rig.segs]


def _rotvec(v):
    a = v.length
    return Quaternion(v / a, a) if a > 1e-12 else Quaternion()


def close_loop(rig, sim, travel):
    """Spread what's left between the cycle's end and its start evenly over
    the cycle - in joint space (pelvis + joint rotations, the body rebuilt
    from them), so it stays in one piece - so the last frame is the first
    again plus the travel. Returns the mismatch it removed (m, deg)."""
    P = len(sim) - 1
    xs, qs, rs = _reduced(rig, sim[0])
    xe, qe, re_ = _reduced(rig, sim[P])
    dx = xe - travel - xs
    dq = MC.rot_error(qe, qs)
    drel = [MC.rot_error(a, b) for a, b in zip(re_, rs)]
    worst_a = math.degrees(max([dq.length] + [d.length for d in drel]))
    for k in range(P + 1):
        t = k / P
        x0, q0, rels = _reduced(rig, sim[k])
        sim[k] = _rebuild(rig, x0 - dx * t, _rotvec(dq * -t) @ q0,
                          [_rotvec(d * -t) @ r for d, r in zip(drel, rels)])
    return dx.length, worst_a


def treadmill(rig, keys, floor, tol, fps):
    """Average sliding of the keyed soles while they touch the floor: an
    in-place loop's feet slide back under the body like on a treadmill
    (0 when the root really travels)."""
    soles = [c for c in rig.contacts if c.rad == 0.0]
    vs = []
    for k in range(len(keys) - 1):
        for c in soles:
            i = rig.index[c.b.name]
            p0 = keys[k][i][0] + keys[k][i][1] @ c.r
            p1 = keys[k + 1][i][0] + keys[k + 1][i][1] @ c.r
            if max(p0.z, p1.z) <= floor + tol:
                v = (p1 - p0) * fps
                v.z = 0.0
                vs.append(v)
    return sum(vs, Vector()) / len(vs) if vs else Vector()


# ---------------------------------------------------------------------------
# Write back onto the rig's controls
# ---------------------------------------------------------------------------

def _switch(ob, name):
    """ARP ik_fk_switch of a limb control: 0 = IK, 1 = FK (None: absent)."""
    pb = ob.pose.bones.get(name)
    if pb is None or 'ik_fk_switch' not in pb.keys():
        return None
    return float(pb['ik_fk_switch'])


def control_plan(ob, rig, root):
    """[[(control, kind, segment or (seg_a, seg_b, seg_c))]] in levels: every
    control of one level only depends on the levels before it."""
    has = ob.pose.bones.__contains__
    idx = rig.index
    L = [[] for _ in range(11)]

    def add(level, ctrl, kind, seg):
        if has(ctrl) and (seg in idx if isinstance(seg, str)
                          else all(s in idx for s in seg)):
            L[level].append((ctrl, kind, seg))

    add(0, root, 'LOCROT', 'pelvis')
    add(1, 'c_spine_01.x', 'ROT', 'spine1')
    add(2, 'c_spine_02.x', 'ROT', 'chest')
    add(3, 'c_neck.x', 'ROT', 'neck')
    add(4, 'c_head.x', 'ROT', 'head')
    for s in ('l', 'r'):
        add(3, f'c_shoulder.{s}', 'ROT', f'clav.{s}')
        if _switch(ob, f'c_hand_ik.{s}') == 0.0:
            add(4, f'c_hand_ik.{s}', 'LOCROT', f'hand.{s}')
            add(5, f'c_arms_pole.{s}', 'POLE',
                (f'uparm.{s}', f'forearm.{s}', f'hand.{s}'))
        else:
            add(4, f'c_arm_fk.{s}', 'ROT', f'uparm.{s}')
            add(5, f'c_forearm_fk.{s}', 'ROT', f'forearm.{s}')
            add(6, f'c_hand_fk.{s}', 'ROT', f'hand.{s}')
        if _switch(ob, f'c_foot_ik.{s}') == 1.0:
            add(1, f'c_thigh_fk.{s}', 'ROT', f'thigh.{s}')
            add(2, f'c_leg_fk.{s}', 'ROT', f'shin.{s}')
            add(3, f'c_foot_fk.{s}', 'ROT', f'foot.{s}')
            add(4, f'c_toes_fk.{s}', 'ROT', f'toes.{s}')
        else:
            add(1, f'c_foot_ik.{s}', 'LOCROT', f'foot.{s}')
            add(2, f'c_leg_pole.{s}', 'POLE',
                (f'thigh.{s}', f'shin.{s}', f'foot.{s}'))
            add(2, f'c_toes_ik.{s}', 'ROT', f'toes.{s}')
    # fingers: FK rotation, after the hand (base, then joints 1-3)
    for seg, (ctrl, n) in FINGER_CTRL.items():
        add(7 + n, ctrl, 'ROT', seg)
    return [lv for lv in L if lv]


def _apply(ob, pb, W):
    """Move pose bone pb so its final (constrained) matrix becomes W @ it.
    Constraints are taken as a fixed left transform (Child Of ...)."""
    M = pb.matrix.copy()
    Mb = ob.convert_space(pose_bone=pb, matrix=pb.matrix_basis,
                          from_space='LOCAL', to_space='POSE')
    K = M @ Mb.inverted_safe()
    new = K.inverted_safe() @ W @ M
    return ob.convert_space(pose_bone=pb, matrix=new,
                            from_space='POSE', to_space='LOCAL')


def _set_basis(pb, basis, loc, prev_euler):
    l, q, _s = basis.decompose()
    if loc:
        pb.location = l
    mode = pb.rotation_mode
    if mode == 'QUATERNION':
        if q.dot(pb.rotation_quaternion) < 0:
            q.negate()
        pb.rotation_quaternion = q
    elif mode == 'AXIS_ANGLE':
        ax, ang = q.to_axis_angle()
        pb.rotation_axis_angle = (ang, *ax)
    else:
        pb.rotation_euler = q.to_euler(mode, prev_euler or pb.rotation_euler)


_FOLLOW = {}     # (rig, controls) -> followers: the same every press


def _followers(context, ob, rig, plan):
    """{control: [bones that move rigidly with it]} among the controls and
    the bones the write-back reads, tested once (a step generator): each
    control is nudged and whatever moves with exactly its change follows it
    (hierarchy, Child Of ...). IK / stretch bones move otherwise: not
    followers, the next write-back pass corrects them."""
    pbs = ob.pose.bones
    vl = context.view_layer
    ctrls = [c for lv in plan for c, _k, _s in lv]
    kinds = {c: k for lv in plan for c, k, _s in lv}
    watch = list(dict.fromkeys(ctrls + [s.ref for s in rig.segs]))
    key = (ob.as_pointer(), tuple(ctrls), tuple(watch))
    if key in _FOLLOW:
        return _FOLLOW[key]
    vl.update()
    base = {n: pbs[n].matrix.copy() for n in watch}
    out = {}
    axis = Vector((0.3, 0.5, 0.8)).normalized()
    for n_c, c in enumerate(ctrls):
        yield ("Reading the rig", n_c / len(ctrls))
        pb = pbs[c]
        held = (tuple(pb.location), tuple(pb.rotation_quaternion),
                tuple(pb.rotation_euler), tuple(pb.rotation_axis_angle))
        piv = base[c].translation
        Wt = (Matrix.Translation(piv + Vector((0.002, -0.001, 0.003)))
              @ Matrix.Rotation(0.02, 4, axis) @ Matrix.Translation(-piv))
        _set_basis(pb, _apply(ob, pb, Wt), kinds[c] != 'ROT', None)
        vl.update()
        Dc = pb.matrix @ base[c].inverted_safe()
        fol = []
        for x in watch:
            if x == c:
                continue
            old, new = base[x], pbs[x].matrix
            if new == old:
                continue                        # didn't move
            d = (Dc @ old).inverted_safe() @ new  # identity if it follows
            if (d.translation.length < 1e-5
                    and d.to_quaternion().angle < 1e-5
                    and abs(d.to_scale().length - 1.7320508) < 1e-5):
                fol.append(x)
        out[c] = fol
        pb.location, pb.rotation_quaternion = held[0], held[1]
        pb.rotation_euler, pb.rotation_axis_angle = held[2], held[3]
    vl.update()
    _FOLLOW[key] = out
    return out


def writeback(context, ob, action, rig, frames, sim, root, keys, cyclic=False):
    return PC.drain(writeback_steps(context, ob, action, rig, frames, sim,
                                    root, keys, cyclic))


def writeback_steps(context, ob, action, rig, frames, sim, root, keys,
                    cyclic=False):
    """Pose the controls to the simulated bodies every frame and key them.
    Returns (keyed controls, worst position error m, worst angle deg). A step
    generator: a step per control level; the scene sits on the frame being
    keyed, a frame changed in between (the artist scrubbing) is redone."""
    scene = context.scene
    keep = scene.frame_current
    plan = control_plan(ob, rig, root)
    pbs = ob.pose.bones
    mw = ob.matrix_world
    mw_inv = mw.inverted_safe()
    rw = mw.to_quaternion()
    rw_inv = rw.conjugated()
    joint_of = {j.c.name: j for j in rig.joints}
    head_off = rig.head_off
    rows = {c: [] for lv in plan for c, _k, _s in lv}
    plan_pbs = [pbs[c] for c in rows]
    fingers = {c for c, _n in FINGER_CTRL.values()}
    prev = {}
    ik_off = {}

    def sim_pose(k, seg):
        i = rig.index[seg]
        x, q = sim[k][i]
        return x, q

    def sim_pivot(k, seg):
        """World point where seg hangs on its parent (simulated)."""
        j = joint_of[seg]
        xp, qp = sim_pose(k, j.p.name)
        return xp + qp @ j.rp

    def seg_error(k):
        """Worst (position m, angle deg) of the rig off the simulation now."""
        wp = wa = 0.0
        for i, s in enumerate(rig.segs):
            xs, qs = sim[k][i]
            ref = pbs[s.ref]
            q_cur = (rw @ ref.matrix.to_quaternion()).normalized()
            wa = max(wa, math.degrees(MC.rot_error(qs, q_cur).length))
            wp = max(wp, (xs + qs @ head_off[s.name] - mw @ ref.head).length)
        return wp, wa

    # mesh deformation isn't needed while posing: skip it
    muted = []
    for o in bpy.data.objects:
        for m in getattr(o, 'modifiers', []):
            if m.type == 'ARMATURE' and m.object == ob and m.show_viewport:
                m.show_viewport = False
                muted.append(m)
    # warm start: the controls' own curves are muted while posing, so a new
    # frame starts from the last frame's solution (close: usually one pass)
    # instead of the keys. Needs the keyed pole positions from the sampling.
    pole_keys = getattr(keys, 'extra', {})
    warm = _WB_WARM and all(c in pole_keys for lv in plan
                            for c, kind, _s in lv if kind == 'POLE')
    silenced = []
    worst_p = worst_a = 0.0
    try:
        scene.frame_set(frames[0])
        follow = yield from PC.part(_followers(context, ob, rig, plan), 0.0, 0.05)
        if warm:
            from .animation import _iter_action_fcurves
            esc = bpy.utils.escape_identifier
            paths = {f'pose.bones["{esc(c)}"].{p}' for c in rows for p in (
                'location', 'rotation_quaternion', 'rotation_euler',
                'rotation_axis_angle')}
            for fc in _iter_action_fcurves(action):
                if fc.data_path in paths and not fc.mute:
                    fc.mute = True
                    silenced.append(fc)
        I4 = Matrix.Identity(4)
        for k, f in enumerate(frames):
            scene.frame_set(f)
            pole_at = {}
            last = None
            for _rnd in range(_WB_PASSES):
                # one pass over the levels with ONE rig evaluation: what a
                # control's change does to the controls / bones that follow
                # it rigidly is predicted (D: their armature-space change so
                # far); the rest (IK, stretch ...) the next pass corrects
                D = {}
                for lv in plan:
                    for ctrl, kind, seg in lv:
                        pb = pbs[ctrl]
                        Dc = D.get(ctrl, I4)
                        M = Dc @ pb.matrix
                        if kind == 'POLE':
                            # where the pole sat in the upper limb's frame in
                            # the keys, carried by the simulated upper limb
                            # (stable when the limb is straight)
                            a = seg[0]
                            ia = rig.index[a]
                            xk, qk = keys[k][ia][0], keys[k][ia][1]
                            xs_, qs_ = sim_pose(k, a)
                            cur_pole = mw @ M.translation
                            if ctrl not in pole_at:      # keyed pole, 1st pass
                                kp = pole_keys.get(ctrl)
                                src = kp[k] if kp else cur_pole
                                pole_at[ctrl] = xs_ + qs_ @ (
                                    qk.conjugated() @ (src - xk))
                            target = pole_at[ctrl]
                            W = Matrix.Translation(mw_inv @ target - mw_inv @ cur_pole)
                        else:
                            s = rig.segs[rig.index[seg]]
                            xs, qs = sim_pose(k, seg)
                            Mr = D.get(s.ref, I4) @ pbs[s.ref].matrix
                            q_cur = (rw @ Mr.to_quaternion()).normalized()
                            dq = qs @ q_cur.conjugated()
                            R = (rw_inv @ dq @ rw).to_matrix().to_4x4()   # armature space
                            if kind == 'LOCROT' and ctrl != root:
                                # an IK effector: placed absolutely, at its rest
                                # offset from the bone it drives. Moved by the
                                # bone's change instead, a control keyed past
                                # the limb's reach stayed past it: the limb
                                # stayed straight.
                                O = ik_off.get(ctrl)
                                if O is None:
                                    O = ik_off[ctrl] = (
                                        ob.data.bones[s.ref].matrix_local.inverted_safe()
                                        @ ob.data.bones[ctrl].matrix_local)
                                h_arm = mw_inv @ (xs + qs @ head_off[seg])
                                Mref = (Matrix.Translation(h_arm)
                                        @ (rw_inv @ qs).to_matrix().to_4x4())
                                W = (Mref @ O) @ M.inverted_safe()
                            elif kind == 'LOCROT':
                                h_sim = xs + qs @ head_off[seg]
                                h_cur = mw @ Mr.translation
                                W = (Matrix.Translation(mw_inv @ h_sim) @ R
                                     @ Matrix.Translation(-(mw_inv @ h_cur)))
                            else:
                                piv = M.translation
                                W = (Matrix.Translation(piv) @ R
                                     @ Matrix.Translation(-piv))
                        # the rig still holds the pass' start: the same change
                        # seen from there
                        Wl = Dc.inverted_safe() @ W @ Dc if ctrl in D else W
                        _set_basis(pb, _apply(ob, pb, Wl), kind != 'ROT',
                                   prev.get(ctrl))
                        for x in follow.get(ctrl, ()):
                            D[x] = W @ D.get(x, I4)
                context.view_layer.update()
                held = [(pb, tuple(pb.location), tuple(pb.rotation_quaternion),
                         tuple(pb.rotation_euler), tuple(pb.rotation_axis_angle))
                        for pb in plan_pbs]
                yield ("Keying the controls",
                       0.05 + 0.85 * (k + (_rnd + 1) / _WB_PASSES) / len(frames))
                if scene.frame_current != f or any(
                        tuple(pb.location) != l_
                        or tuple(pb.rotation_quaternion) != q_
                        or tuple(pb.rotation_euler) != e_
                        or tuple(pb.rotation_axis_angle) != aa_
                        for pb, l_, q_, e_, aa_ in held):
                    # the artist moved the time (or clicked this frame: the
                    # keys were read again): back to this frame, as far as it
                    # got
                    scene.frame_set(f)
                    for pb, l_, q_, e_, aa_ in held:
                        pb.location, pb.rotation_quaternion = l_, q_
                        pb.rotation_euler, pb.rotation_axis_angle = e_, aa_
                    context.view_layer.update()
                ep, ea = seg_error(k)
                if ep < _WB_TOL_POS and ea < _WB_TOL_DEG:
                    break
                if last is not None and ep > _WB_STALL * last[0] \
                        and ea > _WB_STALL * last[1]:
                    break         # no longer getting closer (out of reach ...)
                last = ep, ea
            # what gets keyed is this pose: the frame's error is the result's
            worst_p, worst_a = max(worst_p, ep), max(worst_a, ea)
            for lv in plan:
                for ctrl, kind, _seg in lv:
                    pb = pbs[ctrl]
                    if pb.rotation_mode == 'QUATERNION':
                        rot, prop = tuple(pb.rotation_quaternion), 'rotation_quaternion'
                    elif pb.rotation_mode == 'AXIS_ANGLE':
                        rot, prop = tuple(pb.rotation_axis_angle), 'rotation_axis_angle'
                    else:
                        rot, prop = tuple(pb.rotation_euler), 'rotation_euler'
                        prev[ctrl] = pb.rotation_euler.copy()
                    rows[ctrl].append((f, tuple(pb.location), rot, prop,
                                       kind != 'ROT'))
        yield from PC.part(_key_rows_steps(ob, action, rows, frames[0],
                                           frames[-1], cyclic), 0.9, 1.0)
    finally:
        for fc in silenced:
            fc.mute = False
        for m in muted:
            m.show_viewport = True
        scene.frame_set(keep)
    return list(rows), worst_p, worst_a


def _key_rows(ob, action, rows, f0, f1, cyclic=False):
    PC.drain(_key_rows_steps(ob, action, rows, f0, f1, cyclic))


def _key_rows_steps(ob, action, rows, f0, f1, cyclic=False):
    """Key every row (a step per control). A loop: the curve gets only the new cycle (keys left
    outside it would change the Cycles period) and a Cycles modifier."""
    from .animation import _iter_action_fcurves
    from .cycle_tool import _bone_path, _ensure_fcurve
    have = {(fc.data_path, fc.array_index): fc
            for fc in _iter_action_fcurves(action)}
    for n_r, (ctrl, rr) in enumerate(rows.items()):
        yield ("Writing the keys", n_r / max(len(rows), 1))
        if not rr:
            continue
        prop = rr[0][3]
        chans = [(prop, n, [(r[0], r[2][n]) for r in rr])
                 for n in range(len(rr[0][2]))]
        if rr[0][4]:
            chans += [('location', n, [(r[0], r[1][n]) for r in rr])
                      for n in range(3)]
        for p, n, keys in chans:
            fc = have.get((_bone_path(ctrl, p), n))
            if fc is None:
                fc = _ensure_fcurve(ob, action, ctrl, p, n)
            kp = fc.keyframe_points
            if cyclic and not any(m.type == 'CYCLES' for m in fc.modifiers):
                fc.modifiers.new('CYCLES')
            co = np.empty(2 * len(kp), dtype=np.float32)
            kp.foreach_get('co', co)
            if cyclic or np.all((co[0::2] >= f0 - 1e-4) & (co[0::2] <= f1 + 1e-4)):
                # no key to keep outside the range: all at once (identical
                # curve to inserting them one by one, ~20x faster)
                N = len(keys)
                kp.clear()
                kp.add(N)
                kp.foreach_set('co', np.asarray(keys, dtype=np.float32).ravel())
                kp.foreach_set('interpolation', np.full(N, 2, np.int32))  # BEZIER
                ht = np.full(N, 4, np.int32)                               # AUTO_CLAMPED
                kp.foreach_set('handle_left_type', ht)
                kp.foreach_set('handle_right_type', ht)
                fc.update()
                continue
            for key in reversed(list(kp)):
                if cyclic or f0 - 1e-4 <= key.co.x <= f1 + 1e-4:
                    kp.remove(key, fast=True)
            if cyclic and not any(m.type == 'CYCLES' for m in fc.modifiers):
                fc.modifiers.new('CYCLES')
            for fr, v in keys:
                pt = kp.insert(fr, v, options={'FAST'})
                pt.interpolation = 'BEZIER'
                pt.handle_left_type = pt.handle_right_type = 'AUTO_CLAMPED'
            fc.update()


def floor_of(rig, keys):
    """Floor height: where the keyed soles are lowest (5th percentile, so a
    sloppy key dipping through the floor doesn't sink it)."""
    soles = [c for c in rig.contacts if c.rad == 0.0]
    mins = sorted(min((keys[k][rig.index[c.b.name]][0]
                       + keys[k][rig.index[c.b.name]][1] @ c.r).z for c in soles)
                  for k in range(len(keys)))
    return mins[int(0.05 * (len(mins) - 1))]


def deviation(rig, keys, sim):
    """Largest turn (deg) of each body part away from keys (or corrected
    rows), relative to its parent: how much the muscles changed it."""
    dev = {}
    for k in range(len(keys)):
        for j in rig.joints:
            pi, ci = rig.index[j.p.name], rig.index[j.c.name]
            rk = keys[k][pi][1].conjugated() @ keys[k][ci][1]
            rs = sim[k][pi][1].conjugated() @ sim[k][ci][1]
            d = math.degrees(MC.rot_error(rk, rs).length)
            dev[j.group] = max(dev.get(j.group, 0.0), d)
    return dev


# ---------------------------------------------------------------------------
# Settings and the run behind the Physics Pass' Muscle Sim method
# ---------------------------------------------------------------------------

from bpy.props import BoolProperty, FloatProperty, IntProperty  # noqa: E402
from bpy.types import PropertyGroup  # noqa: E402

import numpy as np  # noqa: E402

from . import anim_backup as AB  # noqa: E402
from . import ballistic as B  # noqa: E402
from . import physics_corrector as PC  # noqa: E402

_WARM = 2          # loops: cycles run before the one that is kept
_WB_PASSES = 4     # most write-back passes per frame (constraints aren't linear)
_WB_TOL_POS = 0.001   # m: a frame whose bones are this close to the simulation
_WB_TOL_DEG = 0.25    # deg   ... and turned this close needs no more passes
_WB_WARM = True       # a frame's posing starts from the last frame's solution
_WB_STALL = 0.7       # a pass that leaves both errors above this share of the
                      # last pass' is the last (more won't get closer)


def _part(name, default, what):
    return FloatProperty(
        name=name, default=default, min=0.0, max=1.0, subtype='FACTOR',
        description=f"Muscle strength of the {what}, times Stiffness: high "
                    f"follows the keys tightly, low lags and swings")


class ARANTOOLS_PG_Muscle(PropertyGroup):
    """Muscle Sim settings. Gravity, Grip, Jumps and Start From Original are
the Physics Pass' own (ballistic.settings). Each animation keeps its own
(action.arantools_muscle)."""
    max_force: FloatProperty(
        name="Max Force", default=4.0, min=1.2, max=12.0,
        description="Strongest push the floor gives, in body weights - "
                    "landings and take-offs. A keyed landing that stops "
                    "harder than this gives in the knees (the hips dip "
                    "lower); lower values give softer, deeper landings")
    stiffness: FloatProperty(
        name="Stiffness", default=1.0, min=0.0, max=2.0, subtype='FACTOR',
        description="How tightly the spine, head, arms, hands and fingers "
                    "follow the keys (times each part's muscle strength). "
                    "Low: loose, heavy, lagging; high: close to the keys")
    balance: FloatProperty(
        name="Balance", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
        description="How firmly the body is kept in balance: the floor's "
                    "push has to act under the planted feet, so the body "
                    "shifts over them (and leans into take-offs, landings "
                    "and turns). 0: off, the keyed balance is kept")
    wobble: FloatProperty(
        name="Wobble", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        description="How much the loose parts overshoot and settle after a "
                    "move or a landing (less damping)")
    str_spine: _part("Spine", 0.5, "spine")
    str_head: _part("Head", 0.45, "neck and head")
    str_arms: _part("Arms", 0.35, "shoulders and arms")
    str_hands: _part("Hands", 0.25, "wrists")
    str_fingers: _part("Fingers", 0.3, "fingers")
    str_legs: _part("Legs", 0.6, "legs while the foot is off the floor (a "
                    "planted leg stays exact)")
    str_feet: _part("Feet", 0.5, "ankles and toes while the foot is off the "
                    "floor")
    power: FloatProperty(
        name="Muscle Power", default=1.5, min=0.1, max=5.0,
        description="Strongest torque a muscle gives (in its stiffness x 1 "
                    "rad). Low: a big keyed move is more than the muscle can "
                    "do, it gives in. 5 = no limit")
    contact_tol: FloatProperty(
        name="Contact Tolerance", default=0.05, min=0.0, max=0.5, unit='LENGTH',
        description="A keyed sole point this close to the floor (and nearly "
                    "still) is planted: pinned where it stands")
    substeps: IntProperty(
        name="Substeps", default=16, min=4, max=128,
        description="Simulation steps per frame for the loose parts. More is "
                    "steadier and slower")
    show_parts: BoolProperty(name="Muscle Strength", default=False)


def muscle_settings(context, ob=None):
    """The active armature's animation's own Muscle Sim settings (the
    scene's when there is no animation)."""
    ob = ob if ob is not None else context.active_object
    ad = getattr(ob, "animation_data", None)
    a = ad.action if ad else None
    if a is not None and hasattr(a, "arantools_muscle"):
        return a.arantools_muscle
    return context.scene.arantools_muscle


class Settings:
    """What the run reads: the Muscle Sim settings plus the Physics Pass'
    Gravity and Grip (the animation's own)."""
    def __init__(self, context, ob=None):
        self._m = muscle_settings(context, ob)
        b = B.settings(context, ob)
        self.gravity = b.gravity
        self.friction = b.friction

    def __getattr__(self, name):
        return getattr(self._m, name)


class ARANTOOLS_PG_HoverRange(PropertyGroup):
    """Frames of an animation where something else holds the body up
(thrusters, wires, a jetpack): kept on the action, in its own frames."""
    start: IntProperty(
        name="Start", description="First frame held up (the body follows the "
                                  "keys: no gravity, no floor limits, timing "
                                  "kept)")
    end: IntProperty(
        name="End", description="Last frame held up")


def hover_ranges(action):
    """[[start, end]] (floats, in the action's frames)."""
    return [[float(min(r.start, r.end)), float(max(r.start, r.end))]
            for r in getattr(action, "arantools_hover", ())]


def hover_mask(ranges, frames):
    return [any(a - 1e-6 <= f <= b + 1e-6 for a, b in ranges) for f in frames]


def _set_hover(action, ranges):
    coll = action.arantools_hover
    coll.clear()
    for a, b in ranges:
        r = coll.add()
        r.start, r.end = int(round(a)), int(round(b))


# Frames moved by the Physics Pass (jump timing, slow-downs): the map from the
# original's frames to the action's, kept on the action, so hover ranges
# edited on a result can go back to the original (Start From Original,
# Restore Original).

def timemap(action, tag):
    d = action.get(AB._k(tag)['timemap'])
    if d is None:
        return None
    return np.array(d['x'], float), np.array(d['y'], float)


def _store_timemap(action, tag, tm):
    if tm is not None:
        action[AB._k(tag)['timemap']] = {'x': [float(v) for v in tm[0]],
                                         'y': [float(v) for v in tm[1]]}


def tm_apply(tm, x):
    if tm is None:
        return x
    xs, ys = tm
    if x <= xs[0]:
        return x + (ys[0] - xs[0])
    if x >= xs[-1]:
        return x + (ys[-1] - xs[-1])
    return float(np.interp(x, xs, ys))


def tm_then(tm, f0, f1, mp):
    """tm followed by the frame map mp (tm None: identity over f0..f1)."""
    if tm is None:
        xs = np.arange(float(f0), float(f1) + 0.5, 0.5)
        tm = (xs, xs.copy())
    return tm[0], np.array([mp(y) for y in tm[1]])


def hover_to_backup(action, tag):
    """The action's hover ranges, taken back to the original's frames, onto
    its backup (so a rebuild / Restore keeps ranges edited on a result)."""
    b = AB.backup_of(action, tag)
    if b is None or not hasattr(action, "arantools_hover"):
        return
    tm = timemap(action, tag)
    inv = None if tm is None else (tm[1], tm[0])
    _set_hover(b, [[tm_apply(inv, a), tm_apply(inv, e)]
                   for a, e in hover_ranges(action)])

# rounds of planning the COM under the planted legs' reach (correct_steps),
# and the sink (m) worth another round
REACH_ROUNDS = 3
REACH_TOL = 0.003
# weight of the balance (per m^2 the push point is outside the support area,
# times Balance^2; a keyed position weighs 1 per m^2)
BALANCE_W = 20.0
OFF_BALANCE = 0.03     # m (load-weighted) outside the feet that is reported


def correct(rig, keys, floor, fps, S, loop=False, hover=None):
    return PC.drain(correct_steps(rig, keys, floor, fps, S, loop, hover))


def correct_steps(rig, keys, floor, fps, S, loop=False, hover=None):
    """Corrector on sampled keys. keys: the frames (a loop: one cycle, its
    last frame = the first + travel). hover: per frame, held up by something
    else (no gravity, no limits, fully supported). Returns (rows, notes); a
    step generator."""
    F = len(keys)
    N = F - 1 if loop else F
    ks = keys[:N]
    hv = [False] * N if hover is None else list(hover[:N])
    yield ("Finding the feet", 0.0)
    pins, flight = PC.contacts(rig, ks, floor, S.contact_tol, fps, loop, hv)
    flight = [fl and not h for fl, h in zip(flight, hv)]
    c0 = np.array([tuple(PC.com_of(rig, row)) for row in ks])
    travel = None
    if loop:
        travel = np.array(tuple(PC.com_of(rig, keys[N]) - PC.com_of(rig, keys[0])))
    yield ("Balancing the body", 0.1)
    legs = PC.Legs(rig)
    down = {}
    for side in ('l', 'r'):
        own = [n for n, c in enumerate(rig.soles)
               if c.b.name.rsplit('.', 1)[-1] == side]
        down[side] = [any(pins[k][n] is not None for n in own)
                      for k in range(N)]
    # the COM path under the planted legs' reach: solved, measured how far a
    # leg would pull the body down, solved again under that (a few rounds:
    # bending the legs moves the COM too)
    zmax = np.full(N, np.inf)
    # balance: the floor pushes from under the planted feet, with the spin
    # the keys build up or absorb there
    bal = None
    areas = [PC.support(pins[k]) for k in range(N)]
    if getattr(S, "balance", 0.0) > 0.0:
        H, _I = PC.momentum(rig, ks, fps, travel)
        Hd = PC._smooth3(PC._diff(H, fps, np.zeros(3) if loop else None), loop)
        bal = dict(edges=[e for _h, e in areas], Hd=Hd, mass=rig.mass,
                   floor=floor, weight=BALANCE_W * S.balance ** 2)
    for rnd in range(REACH_ROUNDS + 1):
        com, info = PC.solve_com(c0, flight, fps, S.gravity, S.max_force,
                                 S.friction, travel, hover=hv,
                                 zmax=zmax if rnd else None, balance=bal)
        delta = [Vector(com[k]) - Vector(c0[k]) for k in range(N)]
        offs = PC.foot_offsets(rig, ks, pins, delta, floor, loop)
        if rnd == REACH_ROUNDS:
            break
        sank = yield from PC.part(
            PC.sink_steps(rig, legs, ks, com, offs, down),
            0.1 + 0.2 * rnd / REACH_ROUNDS, 0.1 + 0.2 * (rnd + 1) / REACH_ROUNDS)
        if max(sank) < REACH_TOL:
            break
        for k, d in enumerate(sank):
            if d >= REACH_TOL:
                zmax[k] = min(zmax[k], com[k][2] - d - 0.5 * REACH_TOL)
    rows, low, miss = yield from PC.part(
        PC.pose_steps(rig, legs, ks, com, offs, loop=loop, down=down),
        0.3, 1.0)
    # how much of the body the floor carries, per frame (0 in the air)
    z = com[:, 2]
    if loop:
        zz = np.concatenate([[z[-1] - travel[2]], z, [z[0] + travel[2]]])
    else:
        zz = np.concatenate([[2 * z[0] - z[1]], z, [2 * z[-1] - z[-2]]])
    az = (zz[2:] - 2 * zz[1:-1] + zz[:-2]) * fps * fps
    support = [1.0 if hv[k] else 0.0 if flight[k] else
               float(min(max((az[k] + S.gravity) / S.gravity, 0.0), 1.0))
               for k in range(N)]
    # how free each leg is: 0 on a plant and FREE_BLEND frames around it
    # (it lands and takes off exactly as solved), up to 1 in the air
    free = {}
    for side in ('l', 'r'):
        own = [n for n, c in enumerate(rig.soles)
               if c.b.name.rsplit('.', 1)[-1] == side]
        down = [k for k in range(N) if any(pins[k][n] is not None for n in own)]
        fr = []
        for k in range(N):
            d = min((min(abs(k - j), N - abs(k - j)) if loop else abs(k - j)
                     for j in down), default=10 ** 6)
            u = min(max((d - 1) / FREE_BLEND, 0.0), 1.0)
            fr.append(u * u * (3.0 - 2.0 * u))
        free[side] = fr
    if loop:
        tv = Vector(tuple(travel))
        rows.append([(x + tv, q) for x, q in rows[0]])
        support.append(support[0])
        for side in free:
            free[side].append(free[side][0])
    # how far the keyed feet slid on their plants
    slide = 0.0
    plants = 0
    for n, c in enumerate(rig.soles):
        i = rig.index[c.b.name]
        last = None
        for k in range(N):
            pin = pins[k][n]
            if pin is None:
                last = None
                continue
            if pin is not last:
                plants += 1
                last = pin
            p = keys[k][i][0] + keys[k][i][1] @ c.r
            slide = max(slide, (Vector((p.x, p.y, 0)) - Vector((pin.x, pin.y, 0))).length)
    info.update(low=low, miss=miss, slide=slide, plants=plants,
                air=sum(flight), held=sum(hv), support=support)
    info.update(pins=pins, flight=flight, hover=hv, travel=travel)
    info['free'] = free
    return rows, info


class Frozen:
    """Settings read once: plain values (the action they live on may be gone
    by the time they are used - the preview works on a throwaway copy)."""
    def __init__(self, S):
        self.gravity, self.friction = S.gravity, S.friction
        for p in S._m.bl_rna.properties:
            if p.identifier != "rna_type":
                setattr(self, p.identifier, getattr(S._m, p.identifier))


def check(ob, bst, op):
    """The rig's segments, or None after reporting why it can't run."""
    segs, err = resolve(ob)
    if err:
        op.report({'ERROR'}, err)
        return None
    if bst.root_bone not in ob.pose.bones:
        op.report({'ERROR'}, f"No '{bst.root_bone}' - set Root Control in "
                             "Advanced.")
        return None
    return segs


def run(context, ob, op, tag):
    """The Physics Pass with Method = Muscle Sim, start to end (blocking).
    Returns the report lines, or None after reporting an error."""
    return PC.drain(run_steps(context, ob, op, tag))


def read_steps(context, ob, op, tag, action, segs):
    """Part 1 of the pass, the only one that reads the scene: real jump
    timing and slow-downs (they retime `action`, the one on the armature),
    then the keys of every frame. Returns Q, what the solve needs (plain
    data: nothing of it points into the file), or None after reporting an
    error. A step generator."""
    scene = context.scene
    bst = B.settings(context, ob)
    S = Frozen(Settings(context, ob))
    # hover ranges in this action's frames; every retime below moves them
    # and the original -> action frame map along
    hover = hover_ranges(action)
    tm = timemap(action, tag)
    g0, g1 = B._scene_range(scene)
    lines = []
    period = loop_period(action)
    cyclic = period is not None
    early = None
    if bst.do_air and not cyclic:
        # real jump timing first: the airtime the keyed height needs, so the
        # keyed intention and gravity agree before the body is corrected
        P = B._prepare(context, ob, op)
        if P is not None:
            P['timing'] = 'KEEP_HEIGHT'
            P['hover'] = hover
            # its first read of the keys reads ours too (kept if it changes
            # nothing)
            early, P['also'] = key_reader(ob, segs, pole_bones(ob))
            early_frames = list(P['frames'])
            notes = yield from PC.part(B.run_air_steps(context, ob, P), 0.0, 0.6)
            lines += [n for n in notes if n.startswith(("Jump f", "Retimed"))]
            for mp in P['maps']:
                tm = tm_then(tm, g0, g1, mp)
            if P.get('changed'):
                early = None

    f0, f1 = B._scene_range(scene)
    if cyclic:
        # one cycle from the range start, as the Cycles curves repeat it
        f1 = f0 + period
    frames = list(range(f0, f1 + 1))
    if len(frames) < 3:
        op.report({'ERROR'}, "The frame range is too short.")
        return None
    if early is not None and early_frames == frames and len(early) == len(frames):
        keys = early
    else:
        keys = yield from PC.part(sample_steps(context, ob, segs, frames,
                                               pole_bones(ob)), 0.6, 0.8)
    rig = Rig(ob, segs, keys[0])
    floor = floor_of(rig, keys)
    fps = scene.render.fps / scene.render.fps_base
    if bst.do_air and not cyclic:
        # crouches, take-offs and landings keyed faster than the floor can
        # push: slowed down (the keyed path is kept, the clip gets longer)
        hm = hover_mask(hover, frames)
        _p, flight = PC.contacts(rig, keys, floor, S.contact_tol, fps, hover=hm)
        c0 = np.array([tuple(PC.com_of(rig, row)) for row in keys])
        new_t = PC.retime(c0, flight, fps, S.gravity, S.max_force, hover=hm)
        grow = int(round(new_t[-1] - (len(frames) - 1)))
        if grow:
            PC.warp_action(action, frames[0], new_t)
            mp = PC.frame_map(frames[0], new_t)
            hover = [[mp(a), mp(b)] for a, b in hover]
            tm = tm_then(tm, g0, g1, mp)
            if scene.frame_end >= frames[-1]:
                scene.frame_end += grow
            f0, f1 = B._scene_range(scene)
            frames = list(range(f0, f1 + 1))
            keys = yield from PC.part(sample_steps(context, ob, segs, frames,
                                      pole_bones(ob)), 0.8, 1.0)
            lines.append(f"Slowed what the floor couldn't push that fast: "
                         f"the clip is {grow:+d} frames")
    _set_hover(action, hover)
    _store_timemap(action, tag, tm)
    return dict(frames=frames, keys=keys, rig=rig, floor=floor, fps=fps,
                hover=hover, held=hover_mask(hover, frames), cyclic=cyclic,
                period=period, lines=lines, S=S, root=bst.root_bone,
                grow=(g1 - g0, frames[-1] - frames[0]))


def rebalance_steps(rig, sim, info, floor, fps, S, loop=False):
    """The balance again after the loose parts moved (they shift the body's
    mass and spin): the COM path solved once more on the simulated poses
    and the whole body moved onto it, the feet staying on their pins. sim:
    as correct_steps returns rows (a loop: with its closing frame). A step
    generator; returns the new rows."""
    F = len(sim)
    N = F - 1 if loop else F
    pins, flight, hv = info['pins'], info['flight'], info['hover']
    travel = info['travel'] if loop else None
    ks = sim[:N]
    c0 = np.array([tuple(PC.com_of(rig, row)) for row in ks])
    H, _I = PC.momentum(rig, ks, fps, travel)
    Hd = PC._smooth3(PC._diff(H, fps, np.zeros(3) if loop else None), loop)
    bal = dict(edges=[PC.support(pins[k])[1] for k in range(N)], Hd=Hd,
               mass=rig.mass, floor=floor,
               weight=BALANCE_W * S.balance ** 2)
    yield ("Balancing the body", 0.0)
    com, _i = PC.solve_com(c0, flight, fps, S.gravity, S.max_force,
                           S.friction, travel, hover=hv, balance=bal)
    delta = [Vector(com[k]) - Vector(c0[k]) for k in range(N)]
    offs = PC.foot_offsets(rig, ks, pins, delta, floor, loop)
    legs = PC.Legs(rig)
    down = {}
    for side in ('l', 'r'):
        own = [n for n, c in enumerate(rig.soles)
               if c.b.name.rsplit('.', 1)[-1] == side]
        down[side] = [any(pins[k][n] is not None for n in own)
                      for k in range(N)]
    # a leg swinging free just moves with the body: only the legs on or
    # near a plant are solved again (a nearly straight free leg's knee
    # could come out on the other side)
    near = {side: [down[side][k] or (offs[side][k] - delta[k]).length > 1e-6
                   for k in range(N)] for side in offs}
    if loop:
        # the closing frame: frame 0 again, a cycle on
        com = np.vstack([com, com[:1] + np.asarray(travel, float)])
        for side in offs:
            offs[side] = offs[side] + [offs[side][0]]
            down[side] = down[side] + [down[side][0]]
            near[side] = near[side] + [near[side][0]]
    rows, _low, _miss = yield from PC.part(
        PC.pose_steps(rig, legs, sim, com, offs, down=down, solve=near),
        0.1, 1.0)
    return rows


def math_steps(Q):
    """Part 2 of the pass, pure maths on Q (read_steps): the body corrected
    (COM path, feet pinned, legs re-solved), then the loose parts' secondary
    motion. Adds to Q: rows (corrected), sim (the result: per frame, per
    segment (COM, rotation), world), info, and the overlay's world data
    (com / com0: the result's and the keys' centre of mass per frame, pins:
    the sole points planted per frame, flight). A step generator."""
    rig, keys, frames, S = Q['rig'], Q['keys'], Q['frames'], Q['S']
    floor, fps, held, lines = Q['floor'], Q['fps'], Q['held'], Q['lines']
    F = len(frames)
    zero = Vector((0.0, 0.0, 0.0))
    shift = [zero] * F
    if Q['cyclic']:
        # an in-place loop: its planted feet slide back like on a treadmill.
        # Work on that moving floor (feet still, the body travels), then
        # shift back
        vt = treadmill(rig, keys, floor, S.contact_tol, fps)
        shift = [vt * (-k / fps) for k in range(F)]
        keys_w = [[(x + d, q, a + d, hd + d) for x, q, a, hd in row]
                  for row, d in zip(keys, shift)]
        rows, info = yield from PC.part(
            correct_steps(rig, keys_w, floor, fps, S, loop=True, hover=held),
            0.0, 0.2)
        travel = keys_w[-1][0][0] - keys_w[0][0][0]
        sim = yield from PC.part(
            secondary_steps(rig, keys_w, rows, fps, S, warm=_WARM,
                            travel=travel, support=info['support'],
                            free=info['free']), 0.2, 0.85)
        if S.balance > 0.0:
            sim = yield from PC.part(
                rebalance_steps(rig, sim, info, floor, fps, S, loop=True),
                0.85, 1.0)
        mx, ma = close_loop(rig, sim, travel)
        sim = [[(x - d, q) for x, q in row] for row, d in zip(sim, shift)]
        if vt.length > 0.05:
            lines.append(f"In-place loop: feet pinned on a floor moving "
                         f"{vt.length:.1f} m/s")
    else:
        rows, info = yield from PC.part(
            correct_steps(rig, keys, floor, fps, S, hover=held), 0.0, 0.2)
        sim = yield from PC.part(
            secondary_steps(rig, keys, rows, fps, S, support=info['support'],
                            free=info['free']), 0.2, 0.85)
        if S.balance > 0.0:
            sim = yield from PC.part(
                rebalance_steps(rig, sim, info, floor, fps, S), 0.85, 1.0)
    hover = Q['hover']
    shown = [(max(a, frames[0]), min(b, frames[-1])) for a, b in hover]
    shown = [(a, b) for a, b in shown if a <= b]
    if shown:
        txt = ", ".join(f"{int(round(a))}-{int(round(b))}" for a, b in shown)
        lines.append(f"Hover frames {txt}: held up (no gravity, timing kept)")
    lines.append(f"Feet: {info['plants']} plants pinned (the keys slid up to "
                 f"{info['slide'] * 100:.0f} cm)")
    lines.append(f"Body moved up to {info['moved'] * 100:.0f} cm; strongest "
                 f"push {info['force0']:.1f} -> {info['force1']:.1f} body "
                 f"weights")
    if info['over']:
        spans, cur = [], [info['over'][0]]
        for k in info['over'][1:]:
            if k > cur[-1] + 2:
                spans.append(cur)
                cur = []
            cur.append(k)
        spans.append(cur)
        txt = ", ".join(f"{frames[s[0]]}-{frames[s[-1]]}" for s in spans)
        lines.append(f"Frames {txt} still need more than Max Force: keyed "
                     f"faster than a body can move there")
    if info['low'] > 0.005:
        lines.append(f"Hips lowered up to {info['low'] * 100:.0f} cm so the "
                     f"feet reach their pins")
    if info['miss'] > 0.01:
        lines.append(f"A foot is up to {info['miss'] * 100:.0f} cm off its pin "
                     f"(the leg can't reach)")
    if Q['cyclic']:
        lines.append(f"Loop of {Q['period']} frames, seamless ({_WARM} "
                     f"warm-up cycles, {mx * 100:.1f} cm / {ma:.0f} deg "
                     f"blended)")
    # the overlay's data, in the world (a loop was solved on its treadmill)
    n = len(info['pins'])
    at = [min(k, n - 1) if not Q['cyclic'] else k % n for k in range(F)]
    pins = [[None if p is None else p - shift[k] for p in info['pins'][at[k]]]
            for k in range(F)]
    flight = [bool(info['flight'][at[k]]) for k in range(F)]
    com = [PC.com_of(rig, row) for row in sim]
    # the balance of the result: where the floor's push acts
    skip = [flight[k] or held[k] for k in range(F)]
    if Q['cyclic']:
        tv = np.array(tuple(com[-1] - com[0]))
        off, zmp, _hd = PC.off_balance(rig, sim[:-1], pins, skip, fps,
                                       S.gravity, floor, tv)
        off, zmp = np.append(off, off[0]), np.vstack([zmp, zmp[:1] + tv[:2]])
    else:
        off, zmp, _hd = PC.off_balance(rig, sim, pins, skip, fps, S.gravity,
                                       floor)
    bad = [frames[k] for k in range(F) if off[k] > OFF_BALANCE]
    if bad:
        lines.append(f"Off balance on {len(bad)} frames (the push would be "
                     f"up to {off.max() * 100:.0f} cm outside the feet)")
    Q.update(rows=rows, sim=sim, info=info, com=com,
             com0=[PC.com_of(rig, row) for row in keys], pins=pins,
             flight=flight, off=off, zmp=zmp, bad=bad)
    return Q


def run_steps(context, ob, op, tag):
    """The Physics Pass with Method = Muscle Sim, as a step generator (yields
    (what, done 0..1); the panel's button runs it a slice at a time so the
    viewport stays live). Returns the report lines, or None after reporting
    an error."""
    import time
    t0 = time.time()
    segs = check(ob, B.settings(context, ob), op)
    if segs is None:
        return None
    yield ("Starting", 0.0)
    hover_to_backup(AB.action_of(ob), tag)
    action = AB.prepare(context, ob, tag, B.settings(context, ob).from_original)
    Q = yield from PC.part(read_steps(context, ob, op, tag, action, segs),
                           0.0, 0.25)
    if Q is None:
        return None
    yield from PC.part(math_steps(Q), 0.25, 0.5)
    frames, rig, sim, lines = Q['frames'], Q['rig'], Q['sim'], Q['lines']
    t1 = time.time()
    ctrls, ep, ea = yield from PC.part(
        writeback_steps(context, ob, action, rig, frames, sim, Q['root'],
                        Q['keys'], Q['cyclic']), 0.5, 1.0)
    lines.append(f"Solved {len(frames)} frames in {t1 - t0:.1f} s, "
                 f"{Q['info']['air']} in the air")
    lines.append(loose_line(rig, Q['rows'], sim))
    lines.append(f"Keyed onto {len(ctrls)} controls "
                 f"(within {ep * 100:.1f} cm / {ea:.0f} deg)")
    return lines


def loose_line(rig, rows, sim):
    """What the muscles changed on the corrected pose."""
    dev = deviation(rig, rows, sim)
    return "Loose parts moved (deg): " + ", ".join(
        f"{g} {dev[g]:.0f}" for g in WOBBLY if g in dev)


def draw_main(col, context):
    """The Muscle Sim settings in the Physics Pass' main box."""
    st = muscle_settings(context)
    col.prop(st, "max_force")
    col.prop(st, "balance", slider=True)
    col.separator()
    col.prop(st, "stiffness", slider=True)
    col.prop(st, "wobble", slider=True)


def draw_parts(layout, context):
    st = muscle_settings(context)
    parts = layout.box()
    parts.prop(st, "show_parts", icon='TRIA_DOWN' if st.show_parts
               else 'TRIA_RIGHT', emboss=False)
    if st.show_parts:
        c = parts.column(align=True)
        for g in WOBBLY:
            c.prop(st, f"str_{g}", slider=True)


def draw_advanced(col, context):
    st = muscle_settings(context)
    col.prop(st, "power")
    col.separator()
    col.prop(st, "contact_tol")
    col.prop(st, "substeps")


classes = [ARANTOOLS_PG_Muscle, ARANTOOLS_PG_HoverRange]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_muscle = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_Muscle)
    bpy.types.Action.arantools_hover = bpy.props.CollectionProperty(
        type=ARANTOOLS_PG_HoverRange)
    bpy.types.Action.arantools_muscle = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_Muscle)
    if "arantools_muscle" not in AB.CARRY:
        AB.CARRY.append("arantools_muscle")


def unregister():
    if hasattr(bpy.types.Action, "arantools_muscle"):
        del bpy.types.Action.arantools_muscle
    if hasattr(bpy.types.Action, "arantools_hover"):
        del bpy.types.Action.arantools_hover
    if hasattr(bpy.types.Scene, "arantools_muscle"):
        del bpy.types.Scene.arantools_muscle
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
