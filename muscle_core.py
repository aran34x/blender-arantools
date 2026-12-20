"""Small rigid-body layer for the Physics Pass' Muscle Sim method: the
secondary motion on top of the corrected movement (physics_corrector.py).

XPBD rigid bodies (Mueller, Macklin, Chentanez, Jeschke, Kim 2020, "Detailed
Rigid Body Simulation with Extended Position Based Dynamics"): substeps with
one constraint pass each, so stiff muscles and joints stay stable.

  * Body: a rigid segment (pelvis, thigh, hand ...) with mass and a diagonal
    inertia in its own frame. Frame = the rig bone's frame, origin = COM.
  * Joint: ball joint, the child's anchor glued to the parent's (no give),
    with an optional limit: a hinge (the knee: one axis, a range) or a
    twist / swing range around the keyed pose (no limb spinning round, no
    hand flailing) - only poses a body can make.
  * Muscle: per joint, an angular spring that pulls the child's rotation
    (relative to its parent) to the keyed one - the animator's intention.
    Stiffness from a natural frequency (Hz) and the swinging inertia, a
    damping ratio (toward the keyed relative spin, not to zero, so damping
    doesn't make it lag), and a torque cap (a weak muscle gives in).
  * Secondary: the pelvis and legs are kinematic (they follow the corrected
    motion exactly: planted feet stay pinned); the spine, head, arms and
    hands hang on them and are pulled by their muscles - they lag, overshoot
    and settle (Cascadeur's Secondary Motion is the same idea).

Everything uses mathutils (C math, fast for 3-vectors in Python).
"""

import math

from mathutils import Quaternion, Vector


class Body:
    __slots__ = ('name', 'm', 'inv_m', 'inv_I', 'I', 'x', 'q', 'v', 'w',
                 'xp', 'qp')

    def __init__(self, name, m, I, x, q):
        self.name = name
        self.m = m
        self.inv_m = 1.0 / m
        self.I = Vector(I)
        self.inv_I = Vector((1.0 / I[0], 1.0 / I[1], 1.0 / I[2]))
        self.x = Vector(x)
        self.q = Quaternion(q).normalized()
        self.v = Vector()
        self.w = Vector()
        self.xp = self.x.copy()
        self.qp = self.q.copy()

    # --- inverse inertia in world space applied to a vector
    def iI(self, vec):
        loc = self.q.conjugated() @ vec
        return self.q @ Vector((loc.x * self.inv_I.x, loc.y * self.inv_I.y,
                                loc.z * self.inv_I.z))

    def point(self, r_local):
        return self.x + self.q @ r_local

    def point_prev(self, r_local):
        return self.xp + self.qp @ r_local

    def vel_at(self, r_world):
        return self.v + self.w.cross(r_world)

    def gen_w(self, r, n):
        """Generalised inverse mass at world offset r along unit n."""
        rn = r.cross(n)
        return self.inv_m + rn.dot(self.iI(rn))

    def gen_w_ang(self, n):
        return n.dot(self.iI(n))

    def rotate(self, a):
        """q += 0.5 [a, 0] q (a: world rotation vector, small)."""
        dq = Quaternion((0.0, a.x, a.y, a.z)) @ self.q
        q = self.q
        nq = Quaternion((q.w + 0.5 * dq.w, q.x + 0.5 * dq.x,
                         q.y + 0.5 * dq.y, q.z + 0.5 * dq.z))
        nq.normalize()
        self.q = nq


def rot_error(q_target, q):
    """World rotation vector that takes q to q_target."""
    d = q_target @ q.conjugated()
    if d.w < 0.0:
        d.negate()
    s = math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z)
    if s < 1e-12:
        return Vector()
    ang = 2.0 * math.atan2(s, d.w)
    return Vector((d.x, d.y, d.z)) * (ang / s)


def positional(b1, b2, r1, r2, corr, alpha_t, max_dl=None):
    """Move b1's point (offset r1) by +corr and b2's (r2) by -corr, shared by
    their generalised masses. b2 may be None (the world). Returns dl."""
    c = corr.length
    if c < 1e-12:
        return 0.0
    n = corr / c
    w = b1.gen_w(r1, n) + (b2.gen_w(r2, n) if b2 is not None else 0.0)
    dl = c / (w + alpha_t)
    if max_dl is not None and dl > max_dl:
        dl = max_dl
    p = n * dl
    b1.x += p * b1.inv_m
    b1.rotate(b1.iI(r1.cross(p)))
    if b2 is not None:
        b2.x -= p * b2.inv_m
        b2.rotate(-b2.iI(r2.cross(p)))
    return dl


def angular(b1, b2, dphi, alpha_t, max_dl=None):
    """Rotate b1 by +dphi and b2 by -dphi (world rotation vector), shared by
    their inertias. b2 may be None. Returns dl."""
    th = dphi.length
    if th < 1e-12:
        return 0.0
    n = dphi / th
    w = b1.gen_w_ang(n) + (b2.gen_w_ang(n) if b2 is not None else 0.0)
    dl = th / (w + alpha_t)
    if max_dl is not None and dl > max_dl:
        dl = max_dl
    p = n * dl
    b1.rotate(b1.iI(p))
    if b2 is not None:
        b2.rotate(-b2.iI(p))
    return dl


def impulse(b, r, p):
    b.v += p * b.inv_m
    b.w += b.iI(r.cross(p))


def _turn(bodies, phi, pivot):
    """Turn bodies rigidly about pivot by the rotation vector phi."""
    ang = phi.length
    if ang < 1e-12:
        return
    R = Quaternion(phi / ang, ang)
    for b in bodies:
        b.x = pivot + R @ (b.x - pivot)
        b.q = (R @ b.q).normalized()


def _spin(bodies, dw, pivot):
    """Add a rigid spin dw about pivot to bodies' velocities."""
    for b in bodies:
        b.w += dw
        b.v += dw.cross(b.x - pivot)


LIMIT_NONE, LIMIT_HINGE, LIMIT_TWIST = 0, 1, 2
LIMIT_STOP = 0.5    # share of a joint's spin (off the keyed spin) a range end
                    # takes per substep, once LIMIT_GIVE past it
# Soft range ends (tissue, not a wall): past a range end the joint is pulled
# back at LIMIT_K (1/s) and never more than LIMIT_GIVE (rad) past it; the
# stop damping grows with how far past it is. A hard wall + an on / off stop
# made the loose parts chaotic (a hair's difference: a whole other motion).
LIMIT_K = 80.0
LIMIT_GIVE = 0.2


def _soft(o, s0):
    """Share of an overshoot o (rad) taken back this substep."""
    if o <= 0.0:
        return 0.0
    return max(s0, 1.0 - LIMIT_GIVE / o)


def _about(q, a):
    """Angle (rad, -pi..pi) of q's twist about unit axis a."""
    s = q.x * a.x + q.y * a.y + q.z * a.z
    w = q.w
    if w < 0.0:
        s, w = -s, -w
    return 2.0 * math.atan2(s, w)


def hinge_angle(j, qp, qc):
    """A hinge joint's angle (rad) from its rest, for parent / child
    rotations qp / qc."""
    return _about((qp.conjugated() @ qc) @ j.r0.conjugated(), j.axis)


def limit_rotation(j, qp, qc, s0=1.0):
    """(the child rotation the joint limit turns qc to this substep - None:
    qc is in range, how far past a range end qc was (rad)). A hinge's
    sideways bend goes at once; past a range end only the _soft share
    (s0 = the base share per substep; 1 = a hard wall)."""
    R = qp.conjugated() @ qc
    if j.limit == LIMIT_HINGE:
        D = R @ j.r0.conjugated()
        a = _about(D, j.axis)
        c = min(max(a, j.lo), j.hi)
        o = abs(a - c)
        a -= (a - c) * _soft(o, s0)
        return qp @ Quaternion(j.axis, a) @ j.r0, o
    if j.limit == LIMIT_TWIST:
        T = j.target
        E = T.conjugated() @ R
        tau = _about(E, j.axis)
        c = min(max(tau, j.lo), j.hi)
        sw = E @ Quaternion(j.axis, tau).conjugated()
        if sw.w < 0.0:
            sw.negate()
        ang = 2.0 * math.acos(min(1.0, sw.w))
        ot = abs(tau - c)
        oc = max(ang - j.cone, 0.0)
        if ot <= 0.0 and oc <= 0.0:
            return None, 0.0
        if oc > 0.0:                         # swung too far off the target
            sw = Quaternion().slerp(sw, (ang - oc * _soft(oc, s0)) / ang)
        tau -= (tau - c) * _soft(ot, s0)
        return qp @ T @ sw @ Quaternion(j.axis, tau), max(ot, oc)
    return None, 0.0


class Joint:
    """Ball joint + muscle between parent body p and child body c."""
    __slots__ = ('p', 'c', 'rp', 'rc', 'k', 'zeta', 'omega', 'max_tau',
                 'target', 'target_w', 'I_eff', 'group', 'sub', 'rest',
                 'I_sub', 'I_rest', 'limit', 'axis', 'r0', 'lo', 'hi',
                 'rest_bend', 'cone', 'passive')

    def __init__(self, p, c, rp, rc, I_eff, group):
        self.p, self.c = p, c
        self.rp, self.rc = Vector(rp), Vector(rc)   # anchors, body frames
        self.I_eff = I_eff
        self.group = group
        self.omega = 0.0
        self.k = 0.0
        self.zeta = 0.0
        self.max_tau = 1e30
        self.target = Quaternion()      # child rel. to parent (keyed)
        self.target_w = Vector()        # its spin, parent frame (keyed)
        self.sub = [c]                  # bodies beyond the joint
        self.rest = [p]                 # the others
        self.I_sub = self.I_rest = 1.0  # their inertias about the joint
        # joint limit (a knee can't bend sideways, a hip can't spin the leg
        # round): None, LIMIT_HINGE (child turns only about `axis`, parent
        # frame, by lo..hi rad from its rest rotation r0 - child in parent
        # frame) or LIMIT_TWIST (child's spin about its own `axis` stays
        # within lo..hi of the muscle's target, its swing within cone)
        self.limit = LIMIT_NONE
        self.axis = Vector((0.0, 1.0, 0.0))
        self.r0 = Quaternion()
        self.lo, self.hi = -math.pi, math.pi
        self.rest_bend = 0.0
        self.cone = math.pi             # LIMIT_TWIST: most swing off the target
        self.passive = 0.0              # passive damping (1/s), muscle or not

    def pivot(self):
        return self.p.x + self.p.q @ self.rp

    def update_inertia(self):
        pv = self.pivot()

        def inertia(bs):
            return sum(b.m * (b.x - pv).length_squared
                       + (b.I.x + b.I.y + b.I.z) / 3.0 for b in bs)

        self.I_sub = max(inertia(self.sub), 1e-6)
        self.I_rest = max(inertia(self.rest), 1e-6)

    def set_muscle(self, hz, zeta, max_tau):
        self.omega = 2.0 * math.pi * max(hz, 0.0)
        self.k = self.omega * self.omega * self.I_eff
        self.zeta = zeta
        self.max_tau = max_tau


class Contact:
    """A sole point on a body; floor at height z."""
    __slots__ = ('b', 'r', 'dl', 'n', 'rad')

    def __init__(self, b, r, rad=0.0):
        self.b = b
        self.r = Vector(r)
        self.rad = rad              # a sphere (knee, hand ...) or a point
        self.dl = 0.0
        self.n = Vector((0.0, 0.0, 1.0))


class Secondary:
    """Overlap and settle on top of a corrected motion. Bodies named in kin
    are kinematic: moved onto the given pose every substep, nothing pushes
    them back. Every other body hangs on its parent by its joint and its
    muscle pulls it to the keyed relative rotation."""

    def __init__(self, bodies, joints, kin, gravity=9.81):
        self.bodies = bodies
        self.kin = [b for b in bodies if b.name in kin]
        self.dyn = [b for b in bodies if b.name not in kin]
        self.joints = [j for j in joints if j.c.name not in kin]
        self.g = gravity
        self.iters = 2
        self._saved = [(b, b.inv_m, b.inv_I.copy()) for b in self.kin]
        for b in self.kin:
            b.inv_m = 0.0
            b.inv_I = Vector()

    def release(self):
        for b, m, I in self._saved:
            b.inv_m, b.inv_I = m, I

    def step(self, h, kin_pose, felt=1.0, held=None):
        """kin_pose: {body: (x, q)} where the kinematic bodies are at the end
        of this substep. held: {dynamic body: (x, q, a)}: pulled that share
        a (1 = all the way) onto (x, q) after the constraints - a leg on a
        planted foot (1) follows the corrector exactly, one in the air (0)
        swings on its muscles. felt: share of gravity the loose parts feel - 0
        while the floor carries the body (muscle tone holds the limbs up, no
        sagging), 1 in the air (everything falls together)."""
        g = Vector((0.0, 0.0, -self.g * felt))
        for b in self.dyn:
            b.xp = b.x.copy()
            b.qp = b.q.copy()
            b.v += g * h
            b.x += b.v * h
            wl = b.q.conjugated() @ b.w
            Iw = Vector((b.I.x * wl.x, b.I.y * wl.y, b.I.z * wl.z))
            tau = -wl.cross(Iw)
            wl += Vector((tau.x * b.inv_I.x, tau.y * b.inv_I.y,
                          tau.z * b.inv_I.z)) * h
            b.w = b.q @ wl
            b.rotate(b.w * h)
        for b in self.kin:
            x0, q0 = b.x, b.q
            b.x, b.q = kin_pose[b]
            b.v = (b.x - x0) / h
            dq = b.q @ q0.conjugated()
            wv = Vector((dq.x, dq.y, dq.z)) * (2.0 / h)
            b.w = wv if dq.w >= 0.0 else -wv

        h2 = h * h
        # muscles: the part beyond the joint turns about it; the side toward
        # the pelvis is carried by the kinematic body, it doesn't give
        for j in self.joints:
            if j.k <= 0.0:
                continue
            err = rot_error(j.p.q @ j.target, j.c.q)
            th = err.length
            if th < 1e-9:
                continue
            dl = th / (1.0 / j.I_sub + 1.0 / (j.k * h2))
            dl = min(dl, j.max_tau * h2)
            _turn(j.sub, err * (dl / (th * j.I_sub)), j.pivot())
        # joints: the parts stay attached
        for _it in range(self.iters):
            for j in self.joints:
                rpw = j.p.q @ j.rp
                rcw = j.c.q @ j.rc
                corr = (j.p.x + rpw) - (j.c.x + rcw)
                positional(j.c, j.p, rcw, rpw, corr, 0.0)
        # joint limits (parent first): a knee bends one way, a leg or an arm
        # doesn't spin round - the part beyond the joint turns back into range
        limited = False
        stopped = {}                    # joint: how hard its range end stops it
        s0 = 1.0 - math.exp(-LIMIT_K * h)
        for j in self.joints:
            if j.limit:
                qn, over = limit_rotation(j, j.p.q, j.c.q, s0)
                if qn is not None:
                    err = rot_error(qn, j.c.q)
                    if err.length > 1e-9:
                        _turn(j.sub, err, j.pivot())
                        limited = True
                if over > 0.0:
                    stopped[j] = min(over / LIMIT_GIVE, 1.0)
        # ... and attached again (the attachment has the last word)
        for _it in range(self.iters if limited else 0):
            for j in self.joints:
                rpw = j.p.q @ j.rp
                rcw = j.c.q @ j.rc
                corr = (j.p.x + rpw) - (j.c.x + rcw)
                positional(j.c, j.p, rcw, rpw, corr, 0.0)

        if held:
            for b, (x, q, a) in held.items():
                if a >= 1.0:
                    b.x, b.q = x.copy(), q.copy()
                elif a > 0.0:
                    b.x = b.x.lerp(x, a)
                    qq = q if q.dot(b.q) >= 0.0 else -q
                    b.q = b.q.slerp(qq, a)

        for b in self.dyn:
            b.v = (b.x - b.xp) / h
            dq = b.q @ b.qp.conjugated()
            wv = Vector((dq.x, dq.y, dq.z)) * (2.0 / h)
            b.w = wv if dq.w >= 0.0 else -wv

        # muscle damping toward the keyed relative spin; at least the joint's
        # passive damping (tissue: there even when the muscle is slack - an
        # undamped limp arm whips like a chain of pendulums)
        for j in self.joints:
            if (j.zeta <= 0.0 or j.omega <= 0.0) and j.passive <= 0.0 \
                    and j not in stopped:
                continue
            rel = j.c.w - j.p.w - (j.p.q @ j.target_w)
            e = rel.length
            if e < 1e-9:
                continue
            f = min(2.0 * j.zeta * j.omega * h, 1.0)
            dl = min(f * e * j.I_sub, j.max_tau * h)
            dl = max(dl, min(j.passive * h, 1.0) * e * j.I_sub)
            if j in stopped:
                # past a range end: the ligaments stop it there (no sliding
                # round the end of the range, a hand whirling at its limit),
                # the harder the further past
                dl = max(dl, LIMIT_STOP * stopped[j] * e * j.I_sub)
            _spin(j.sub, rel * (-dl / (e * j.I_sub)), j.pivot())
