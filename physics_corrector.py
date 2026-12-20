"""Corrector - the core of the Physics Pass' Muscle Sim method.

The keyed pose is kept; what is corrected is where the body's mass goes
(Cascadeur's AutoPhysics: "adjusting the position of the Center of Mass ...
on every frame", https://cascadeur.com/help/category/200; Liu & Popovic 2002,
"Synthesis of complex dynamic character motion from simple animations";
Shin, Kovar & Gleicher 2003, "Physical touch-up of human motions").

  1. contacts(): fulcrum points from the keys. A sole point (heel, ball, toe
     tip) the keys hold on the floor and nearly still is planted; each plant
     gets ONE floor position (the median of its keyed places). Frames with no
     plant anywhere are flight.
  2. solve_com(): the centre of mass path closest to the keyed one where
     in the air it falls exactly with gravity, and on the ground the floor
     only pushes (never pulls), at most Max Force body weights, inside the
     friction cone - and pushes from under the planted feet (balance): the
     point where the push acts, from the COM's path and the spin the keys
     build up or absorb (momentum, balance_point), stays in the support
     area (support). A hard keyed landing turns into a dip in the knees: to
     stop a fall at speed v with force k body weights takes
     v^2 / (2 (k-1) g) of give. Weighted least squares with an active set
     for the limits (numpy). A planted leg's reach bounds it from above
     (zmax, measured by sink_steps, solved again - muscle_sim.correct_steps):
     the path is planned low enough instead of pulled down afterwards.
  3. pose(): the body is moved onto that path (all of it, then again for what
     the legs' change moved); the legs are re-solved with two-bone IK so the
     feet sit exactly on their pins (Kovar, Schreiner & Gleicher 2002,
     "Footskate cleanup"), easing on / off the pin over a few frames. A pin
     still out of reach lowers the hips (eased over frames) instead of
     sliding the foot; a foot in the air just stays short.
"""

import math

import numpy as np
from mathutils import Matrix, Vector

PLANT_SPEED = 1.0     # m/s: a keyed sole moving faster along the floor isn't planted
BLEND = 3             # frames to ease a foot onto / off its pin
HOVER_TOL = 0.01      # m: in hover frames a sole this close to its lowest is down
_HARD = 1e6           # weight of a hard row (positions weigh 1)
_FREE = 1e4           # m/s^2: no limit (hover frames)
STRAIGHT = 0.99       # most a solved leg straightens (x its length)


def drain(gen):
    """Run a step generator (they yield (label, done 0..1)) to its end and
    return its result: the blocking call of a stepped job."""
    try:
        while True:
            next(gen)
    except StopIteration as e:
        return e.value


def part(gen, lo, hi):
    """yield from a step generator, its progress mapped to lo .. hi of the
    caller's; returns its result."""
    try:
        while True:
            label, f = next(gen)
            yield label, lo + (hi - lo) * f
    except StopIteration as e:
        return e.value


# ---------------------------------------------------------------------------
# 1. Contacts
# ---------------------------------------------------------------------------

def _side(name):
    return name.rsplit('.', 1)[-1]


def contacts(rig, keys, floor, tol, fps, loop=False, hover=None):
    """Returns (pins, flight): pins[k][n] = floor point of sole n at frame k
    or None; flight[k] = no sole planted. loop: frames 0..P-1 of a cycle
    (frame P = frame 0), plants may run over the seam. hover: frames held up
    by something else - a foot there plants only when really down (within
    HOVER_TOL of its lowest), not while it is still coming down."""
    soles = rig.soles
    F = len(keys)
    pos = [[keys[k][rig.index[c.b.name]][0] + keys[k][rig.index[c.b.name]][1] @ c.r
            for c in soles] for k in range(F)]
    # a point is down when it is near its own lowest keyed height (a foot
    # keyed hovering a little above the floor still plants; a lifted heel
    # on tiptoe doesn't), and that lowest height is near the floor
    low = [min(pos[k][n].z for k in range(F)) for n in range(len(soles))]
    planted = [[False] * len(soles) for _ in range(F)]
    for k in range(F):
        a = (k - 1) % F if loop else max(k - 1, 0)
        b = (k + 1) % F if loop else min(k + 1, F - 1)
        span = (b - a) % F if loop else (b - a)
        for n in range(len(soles)):
            p = pos[k][n]
            t = min(tol, HOVER_TOL) if hover is not None and hover[k] else tol
            if low[n] > floor + 3.0 * tol or p.z > low[n] + t:
                continue
            d = pos[b][n] - pos[a][n]
            d.z = 0.0
            speed = d.length * fps / max(span, 1)
            planted[k][n] = speed <= PLANT_SPEED

    pins = [[None] * len(soles) for _ in range(F)]
    for n in range(len(soles)):
        on = [planted[k][n] for k in range(F)]
        # a one-frame gap inside a plant is noise
        for k in range(F):
            if not on[k]:
                a = (k - 1) % F if loop else k - 1
                b = (k + 1) % F if loop else k + 1
                if 0 <= a < F and 0 <= b < F and on[a] and on[b]:
                    on[k] = True
        for run in _runs(on, loop):
            xs = sorted(pos[k][n].x for k in run)
            ys = sorted(pos[k][n].y for k in run)
            m = len(run) // 2
            pin = Vector((xs[m], ys[m], floor))
            for k in run:
                pins[k][n] = pin
    flight = [all(p is None for p in pins[k]) for k in range(F)]
    return pins, flight


def _runs(on, loop):
    """Lists of consecutive True frames (over the seam for a loop)."""
    F = len(on)
    if all(on):
        return [list(range(F))]
    start = 0
    if loop:
        start = next(k for k in range(F) if not on[k])
    runs, cur = [], []
    for i in range(F):
        k = (start + i) % F
        if on[k]:
            cur.append(k)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


# ---------------------------------------------------------------------------
# 2. Centre of mass
# ---------------------------------------------------------------------------

def com_of(rig, row):
    c = Vector()
    for b, (x, *_r) in zip(rig.bodies, row):
        c += x * b.m
    return c / rig.mass


def _stencil(N, coefs, offs, loop):
    """Difference rows: (A, shifts, centres). A c + shifts * travel = the
    difference at each centre frame."""
    rows, shifts, centres = [], [], []
    for t in range(N):
        idx = [t + o for o in offs]
        if not loop and (min(idx) < 0 or max(idx) >= N):
            continue
        r = np.zeros(N)
        s = 0.0
        for cf, i in zip(coefs, idx):
            r[i % N] += cf
            s += cf * (i // N)
        rows.append(r)
        shifts.append(s)
        centres.append(t)
    return np.array(rows), np.array(shifts), centres


def _qp(P, q, A, lo, hi, iters=4000, rho=1.0, tol=1e-7):
    """min 0.5 x'Px + q'x  s.t.  lo <= Ax <= hi (ADMM as in OSQP, Stellato
    et al. 2020). Equality rows (lo == hi) get a stiffer rho.

    Built for long clips with Blender's numpy (no fast BLAS: inverting a
    1200 x 1200 matrix takes seconds): A has a few entries per row
    (difference stencils), so its products go by index; and the slack
    variables (own diagonal cost, in one row only) are eliminated from the
    linear system, which leaves the positions alone (a fifth of the
    variables)."""
    n, m = P.shape[0], A.shape[0]
    if m == 0:
        return np.linalg.solve(P, -q)
    eq = np.abs(hi - lo) < 1e-12
    sigma, alpha = 1e-6, 1.6
    # A by rows: C[row] = columns, V[row] = values (padded with zeros)
    ri, ci = np.nonzero(A)
    cnt = np.bincount(ri, minlength=m)
    kk = max(int(cnt.max()), 1)
    pos = np.arange(len(ri)) - (np.cumsum(cnt) - cnt)[ri]
    C = np.zeros((m, kk), int)
    V = np.zeros((m, kk))
    C[ri, pos] = ci
    V[ri, pos] = A[ri, ci]
    Cf = C.ravel()

    def mul(x):                 # A x
        return (V * x[C]).sum(axis=1)

    def tmul(y):                # A' y
        return np.bincount(Cf, weights=(V * y[:, None]).ravel(), minlength=n)

    # slack variables: K = P + sigma + A' R A is diagonal in them, so they
    # leave the system (Schur complement): what is left is P_cc + A_c' W A_c
    # with the slack rows' weights lowered
    dP = np.diag(P).copy()
    lone = (np.count_nonzero(P, axis=1) - (dP != 0)) == 0
    sl = lone & (np.bincount(ci, minlength=n) == 1) & (dP > 0.0)
    srow = np.zeros(n, int)
    sval = np.zeros(n)
    hit = sl[ci]
    srow[ci[hit]] = ri[hit]
    sval[ci[hit]] = A[ri[hit], ci[hit]]
    js = np.flatnonzero(sl)
    if len(js) and np.bincount(srow[js], minlength=m).max() > 1:
        sl[:] = False           # two slacks in a row: not eliminated
        js = js[:0]
    core = np.flatnonzero(~sl)
    nc = len(core)
    to_core = np.full(n, -1)
    to_core[core] = np.arange(nc)
    Pcc = P[np.ix_(core, core)]
    Pcs = Pcc + sigma * np.eye(nc)
    sr, sa = srow[js], sval[js]
    sd0 = dP[js] + sigma
    Cc = to_core[C]
    Vc = np.where(Cc >= 0, V, 0.0)
    Cc = np.maximum(Cc, 0)
    Ccf = Cc.ravel()

    def factor(rho):
        r = np.where(eq, rho * 1e3, rho)
        d = sd0 + r[sr] * sa * sa
        w = r.copy()
        w[sr] = r[sr] * sd0 / d
        S = Pcs.copy()
        for a_ in range(kk):
            for b_ in range(kk):
                np.add.at(S, (Cc[:, a_], Cc[:, b_]), w * Vc[:, a_] * Vc[:, b_])
        return r, d, np.linalg.inv(S)

    def ksolve(b, r, d, Si):
        """K^-1 b."""
        bs = b[js]
        u = np.zeros(m)
        u[sr] = r[sr] * sa * (bs / d)
        xc = Si @ (b[core] - np.bincount(
            Ccf, weights=(Vc * u[:, None]).ravel(), minlength=nc))
        out = np.empty(n)
        out[core] = xc
        out[js] = (bs - r[sr] * sa * (Vc * xc[Cc]).sum(axis=1)[sr]) / d
        return out

    r, d, Si = factor(rho)
    x = np.empty(n)
    x[core] = np.linalg.solve(Pcc, -q[core])
    x[js] = -q[js] / dP[js]
    z = np.clip(mul(x), lo, hi)
    y = np.zeros(m)
    _it = 0
    for _it in range(iters):
        xt = ksolve(sigma * x - q + tmul(r * z - y), r, d, Si)
        zt = mul(xt)
        x = alpha * xt + (1 - alpha) * x
        zr = alpha * zt + (1 - alpha) * z
        zn = np.clip(zr + y / r, lo, hi)
        y = y + r * (zr - zn)
        dz = np.max(np.abs(zn - z)) if m else 0.0
        z = zn
        if _it % 25 == 0:
            Ax = mul(x)
            rp = np.max(np.abs(Ax - z))
            if dz < tol and rp < tol * 10:
                break
            if _it and _it % 50 == 0:
                # rho balanced between the two residuals (OSQP's adaptive
                # rho): rows of very different size converge slowly else
                Px = np.zeros(n)
                Px[core] = Pcc @ x[core]
                Px[js] = dP[js] * x[js]
                Aty = tmul(y)
                rd = np.max(np.abs(Px + q + Aty))
                rp /= max(np.max(np.abs(Ax)), np.max(np.abs(z)), 1e-12)
                rd /= max(np.max(np.abs(Px)), np.max(np.abs(Aty)),
                          np.max(np.abs(q)), 1e-12)
                k = math.sqrt(rp / max(rd, 1e-12))
                if k > 5.0 or k < 0.2:
                    rho = min(max(rho * k, 1e-6), 1e6)
                    r, d, Si = factor(rho)
    return x


def hull(pts):
    """Convex hull of 2D points, counter-clockwise."""
    pts = sorted(set((round(x, 5), round(y, 5)) for x, y in pts))
    if len(pts) < 3:
        return pts

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and (
                    (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                    - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out
    lo, up = half(pts), half(reversed(pts))
    return lo[:-1] + up[:-1]


SOLE_R = 0.02      # m: a planted sole point carries this far around itself


def support(pins_k, margin=SOLE_R):
    """The support area under one frame's planted sole points: the hull's
    corners (counter-clockwise) and its edges (nx, ny, d): inside is
    n . p <= d. [] and [] with nothing planted."""
    pts = [(p.x + sx * margin, p.y + sy * margin) for p in pins_k
           if p is not None for sx in (-1, 1) for sy in (-1, 1)]
    h = hull(pts)
    edges = []
    for i in range(len(h)):
        a, b = h[i], h[(i + 1) % len(h)]
        ex, ey = b[0] - a[0], b[1] - a[1]
        L = math.hypot(ex, ey)
        if L < 1e-9:
            continue
        nx, ny = ey / L, -ex / L           # counter-clockwise: outside is right
        edges.append((nx, ny, nx * a[0] + ny * a[1]))
    return h, edges


def outside(edges, p):
    """How far p is outside a support area (m; <= 0 inside)."""
    if not edges:
        return float('inf')
    return max(nx * p[0] + ny * p[1] - d for nx, ny, d in edges)


def solve_com(c0, flight, fps, g, k_max, mu, loop_travel=None, smooth=10.0,
              hold=100.0, give=20.0, hover=None, zmax=None, balance=None):
    """c0: keyed COM per frame (N x 3 array; a loop: one cycle, frame N =
    frame 0 + travel). Returns the corrected COM (N x 3) and notes.

    Per axis: min |c - c0|^2 + smooth |jerk|^2 with the accelerations (as
    position second differences) bounded: flight = gravity exactly; ground =
    the floor pushes 0 .. Max Force, horizontally inside the friction cone.
    The ground limits are strong but not absolute (slack weighed `give`):
    where the keys are faster than any body could be, it goes over them
    rather than moving the first / last pose (weighed `hold`) away.

    hover: frames something else holds the body up (thrusters, wires): no
    limits there, the keys are kept (weighed `hold`).

    zmax: per frame the highest the COM may be (None / nan: no bound) - a
    planted leg's reach. Hard, so the path is planned under it (a take-off
    jumps lower) instead of the hips pulled down afterwards (a jerk).

    balance: dict(edges per frame (support()), Hd (N x 3, rate of change of
    the angular momentum about the COM), mass, floor, weight) - on the
    ground the point where the floor's push acts (balance_point) stays
    inside the support area: the body shifts over its feet, and far enough
    to the side of them for the push to give the spin the keys build up or
    absorb (take-offs, landings). x and y are then solved together. Soft
    (weight per m^2 of load-weighted overshoot): a pose keyed far off its
    feet goes over it."""
    N = len(c0)
    loop = loop_travel is not None
    tr = np.zeros(3) if not loop else np.asarray(loop_travel, float)
    dt2 = 1.0 / (fps * fps)
    A2, s2, cen2 = _stencil(N, (1, -2, 1), (-1, 0, 1), loop)
    A3, s3, _c3 = _stencil(N, (-1, 3, -3, 1), (-1, 0, 1, 2), loop)
    hv_f = np.zeros(N, bool) if hover is None else np.asarray(hover, bool)
    fl = np.array([flight[t] and not hv_f[t] for t in cen2], bool)
    hv = np.array([hv_f[t] for t in cen2], bool)
    W = np.ones(N)
    W[hv_f] = hold
    if not loop:
        W[0] = W[-1] = hold
    P0 = np.diag(W) + (smooth * A3.T @ A3 if len(A3) else 0.0)
    gr = np.flatnonzero(~fl & ~hv)      # ground rows get a slack each
    R = len(gr)
    P = np.zeros((N + R, N + R))
    P[:N, :N] = P0
    P[N:, N:] = np.eye(R) * give
    A = np.zeros((len(A2), N + R))
    A[:, :N] = A2
    A[gr, N + np.arange(R)] = -1.0      # A2 c - slack within the limits

    def solve(axis, lo, hi, top=None):
        q = np.zeros(N + R)
        q[:N] = -W * c0[:, axis]
        if len(A3):
            q[:N] += smooth * A3.T @ (s3 * tr[axis])
        off = s2 * tr[axis]          # A2 c + off = second difference
        AA, l, u = A, lo * dt2 - off, hi * dt2 - off
        if top is not None:
            rows = np.flatnonzero(np.isfinite(top))
            if len(rows):
                E = np.zeros((len(rows), N + R))
                E[np.arange(len(rows)), rows] = 1.0
                AA = np.vstack([A, E])
                l = np.concatenate([l, np.full(len(rows), -1e9)])
                u = np.concatenate([u, top[rows]])
        y = _qp(P, q, AA, l, u)
        return y[:N]

    def accel(c, axis):
        return (A2 @ c + s2 * tr[axis]) / dt2

    # vertical: flight falls with g; the floor pushes 0 .. k_max body weights
    lo = np.full(len(A2), -g)
    hi = np.where(fl, -g, (k_max - 1.0) * g)
    lo = np.where(hv, -_FREE, lo)
    hi = np.where(hv, _FREE, hi)
    top = None if zmax is None else np.asarray(zmax, float)
    cz = solve(2, lo, hi, top)
    az = accel(cz, 2)
    push = np.maximum(az + g, 0.0)      # ground force / mass
    # horizontal: nothing in the air, the friction cone (as a box) on the
    # ground
    lim = np.where(fl, 0.0, mu * push / math.sqrt(2.0))
    lim = np.where(hv, _FREE, lim)
    rows_b = []
    if balance is not None and balance['weight'] > 0.0:
        rows_b = [(r, cen2[r]) for r in gr if balance['edges'][cen2[r]]
                  and push[r] > 0.02 * g]
    if rows_b:
        # x and y together: [cx, cy, slack x, slack y, balance slack]
        Rb = len(rows_b)
        nv = 2 * N + 2 * R
        n = nv + Rb
        kap = 1.0 / (g * dt2)        # balance rows are divided by this
        P2 = np.zeros((n, n))
        P2[:N, :N] = P0
        P2[N:2 * N, N:2 * N] = P0
        P2[2 * N:nv, 2 * N:nv] = np.eye(2 * R) * give
        P2[nv:, nv:] = np.eye(Rb) * balance['weight']    # slack in m
        q2 = np.zeros(n)
        offs = []
        for ax in (0, 1):
            q2[ax * N:(ax + 1) * N] = -W * c0[:, ax]
            if len(A3):
                q2[ax * N:(ax + 1) * N] += smooth * A3.T @ (s3 * tr[ax])
            offs.append(s2 * tr[ax])
        M = len(A2)
        ne = sum(len(balance['edges'][t]) for _r, t in rows_b)
        A_ = np.zeros((2 * M + ne, n))
        l_ = np.full(2 * M + ne, -1e9)
        u_ = np.zeros(2 * M + ne)
        for ax in (0, 1):
            A_[ax * M:(ax + 1) * M, ax * N:(ax + 1) * N] = A2
            A_[ax * M + gr, 2 * N + ax * R + np.arange(R)] = -1.0
            l_[ax * M:(ax + 1) * M] = -lim * dt2 - offs[ax]
            u_[ax * M:(ax + 1) * M] = lim * dt2 - offs[ax]
        Hd, mass, floor = balance['Hd'], balance['mass'], balance['floor']
        i = 2 * M
        for ib, (r, t) in enumerate(rows_b):
            lam = push[r] / g                      # share of the body weight
            h = cz[t] - floor
            ex, ey = Hd[t, 1] / (mass * g), -Hd[t, 0] / (mass * g)
            for nx, ny, d in balance['edges'][t]:
                A_[i, :N] = -nx * h * A2[r]
                A_[i, N:2 * N] = -ny * h * A2[r]
                A_[i, t] += nx * lam / kap
                A_[i, N + t] += ny * lam / kap
                A_[i, nv + ib] = -1.0 / kap
                u_[i] = ((lam * d + nx * ex + ny * ey) / kap
                         + h * (nx * offs[0][r] + ny * offs[1][r]))
                i += 1
        y = _qp(P2, q2, A_, l_, u_)
        cx, cy = y[:N], y[N:2 * N]
    else:
        cx = solve(0, -lim, lim)
        cy = solve(1, -lim, lim)
    c = np.column_stack([cx, cy, cz])

    def peak(cc):
        a = accel(cc[:, 2], 2)
        st = a[~fl & ~hv]
        return float((st.max() + g) / g) if len(st) else 0.0
    over = [cen2[r] for r in gr if az[r] > (k_max - 1.0) * g + 0.5 * g
            or az[r] < -1.5 * g]
    return c, dict(force0=peak(c0), force1=peak(c), over=over,
                   moved=float(np.max(np.linalg.norm(c - c0, axis=1))))


# ---------------------------------------------------------------------------
# 2b. Spin and balance
# ---------------------------------------------------------------------------

def _diff(a, fps, shift=None):
    """Central difference per frame of a (F x ...) array (one-sided at the
    ends; a loop - shift given: frame F = frame 0 + shift - wraps)."""
    a = np.asarray(a, float)
    out = np.empty_like(a)
    if shift is not None:
        nxt = np.concatenate([a[1:], a[:1] + shift])
        prv = np.concatenate([a[-1:] - shift, a[:-1]])
        return (nxt - prv) * (0.5 * fps)
    out[1:-1] = (a[2:] - a[:-2]) * (0.5 * fps)
    out[0] = (a[1] - a[0]) * fps
    out[-1] = (a[-1] - a[-2]) * fps
    return out


def _smooth3(a, loop=False, passes=1):
    """(1 2 1) / 4 along the frames."""
    a = np.asarray(a, float)
    for _ in range(passes):
        if loop:
            a = 0.25 * (np.roll(a, 1, 0) + 2.0 * a + np.roll(a, -1, 0))
        else:
            b = a.copy()
            b[1:-1] = 0.25 * (a[:-2] + 2.0 * a[1:-1] + a[2:])
            a = b
    return a


def momentum(rig, rows, fps, travel=None):
    """Per frame: the body's angular momentum about its COM (F x 3, kg m^2 /
    s) and its inertia tensor about it (F x 3 x 3), from the poses' frame to
    frame change. rows[k][i] = (x, q, ...) of body i. travel: a loop's
    (rows = one cycle without its closing frame; frame F = frame 0 +
    travel)."""
    F, Bn = len(rows), len(rig.bodies)
    loop = travel is not None
    m = np.array([b.m for b in rig.bodies])
    Ib = np.array([tuple(b.I) for b in rig.bodies])
    X = np.array([[tuple(r[0]) for r in row] for row in rows])
    R = np.array([[[tuple(v) for v in r[1].to_matrix()] for r in row]
                  for row in rows])
    C = (X * m[None, :, None]).sum(1) / m.sum()
    tv = np.asarray(travel, float) if loop else None
    V = _diff(X, fps, None if tv is None else tv[None, :])
    Vc = _diff(C, fps, tv)
    # turning rate of each body: the rotation from the frame before to the
    # frame after
    W = np.zeros((F, Bn, 3))
    for k in range(F):
        a = (k - 1) % F if loop else max(k - 1, 0)
        b = (k + 1) % F if loop else min(k + 1, F - 1)
        span = 2 if loop else max(b - a, 1)
        for i in range(Bn):
            dq = rows[b][i][1] @ rows[a][i][1].conjugated()
            if dq.w < 0.0:
                dq = -dq
            ax, ang = dq.to_axis_angle()
            W[k, i] = (ax.x * ang, ax.y * ang, ax.z * ang)
        W[k] *= fps / span
    r = X - C[:, None, :]
    Iw = np.einsum('kbij,bj,kblj->kbil', R, Ib, R)          # R diag(I) R^T
    H = (np.cross(r, V - Vc[:, None, :]) * m[None, :, None]).sum(1) \
        + np.einsum('kbij,kbj->ki', Iw, W)
    rr = (r * r).sum(2)
    I = (m[None, :, None, None] * (rr[:, :, None, None] * np.eye(3)
                                   - r[:, :, :, None] * r[:, :, None, :])
         ).sum(1) + Iw.sum(1)
    return H, I


def off_balance(rig, rows, pins, skip, fps, g, floor, travel=None):
    """How far the floor's push acts outside the support area, per frame of
    rows (m, times the share of the body weight pushed: 0 = in balance),
    the push point (F x 2, nan where there is none) and the rate of change
    of the angular momentum (F x 3). skip: frames not judged (flight,
    hover)."""
    loop = travel is not None
    H, _I = momentum(rig, rows, fps, travel)
    Hd = _smooth3(_diff(H, fps, np.zeros(3) if loop else None), loop)
    if not loop:
        Hd[0] = Hd[-1] = 0.0     # the ends: just the standing balance
    c = np.array([tuple(com_of(rig, row)) for row in rows])
    z, push = balance_point(c, Hd, rig.mass, fps, g, floor, travel)
    off = np.zeros(len(rows))
    for k in range(len(rows)):
        _h, edges = support(pins[k])
        if skip[k] or not edges or push[k] < 0.02 * g:
            z[k] = np.nan
            continue
        off[k] = max(outside(edges, z[k]), 0.0) * push[k] / g
    return off, z, Hd


def balance_point(c, Hd, mass, fps, g, floor, travel=None):
    """Where the floor's push acts, per frame (N x 2; the zero moment
    point), and that push per mass (N; m/s^2, 0 = none): from the COM's
    path c and the rate of change of the angular momentum about it, Hd."""
    c = np.asarray(c, float)
    tv = None if travel is None else np.asarray(travel, float)
    if tv is not None:
        acc = (np.concatenate([c[1:], c[:1] + tv]) - 2.0 * c
               + np.concatenate([c[-1:] - tv, c[:-1]])) * fps * fps
    else:
        pad = np.vstack([2 * c[:1] - c[1:2], c, 2 * c[-1:] - c[-2:-1]])
        acc = (pad[2:] - 2 * pad[1:-1] + pad[:-2]) * fps * fps
    push = np.maximum(acc[:, 2] + g, 0.0)
    safe = np.maximum(push, 1e-6)
    h = c[:, 2] - floor
    z = np.empty((len(c), 2))
    z[:, 0] = c[:, 0] - (h * acc[:, 0] + Hd[:, 1] / mass) / safe
    z[:, 1] = c[:, 1] - (h * acc[:, 1] - Hd[:, 0] / mass) / safe
    return z, push


# ---------------------------------------------------------------------------
# 2a. Timing: slow down what the floor can't push that fast
# ---------------------------------------------------------------------------

def retime(c0, flight, fps, g, k_max, max_slow=4.0, hover=None):
    """Time-optimal path parameterisation (Bobrow 1985; TOPP-RA, Pham & Pham
    2018) of the keyed COM path, vertical only: the keyed path is kept, only
    the speed along it changes. x = (ds/dt)^2 per keyed frame, at most 1
    (never faster than keyed), exactly 1 in the air (its timing comes from
    gravity already). On the ground the vertical acceleration
    c'' x + c' s'' stays within -g (the floor can't pull) .. (k_max - 1) g.
    Returns the new time (keyed frames) of every keyed frame. hover frames
    (held up by something else) keep their timing."""
    N = len(c0)
    ds = 1.0 / fps
    z = np.asarray(c0)[:, 2]
    d1 = np.gradient(z, ds)
    d2 = np.zeros(N)
    d2[1:-1] = (z[2:] - 2 * z[1:-1] + z[:-2]) / (ds * ds)
    lo, hi = -g, (k_max - 1.0) * g
    xmin = 1.0 / (max_slow * max_slow)
    keep = [bool(flight[i]) or bool(hover is not None and hover[i])
            for i in range(N)]
    fixed = [keep[i] or (i > 0 and keep[i - 1]) or (i + 1 < N and keep[i + 1])
             for i in range(N)]

    def coef(i):
        # a_i = d2 x_i + d1 (x_{i+1} - x_i) / (2 ds) = al x_i + be x_{i+1}
        be = d1[i] / (2 * ds)
        return d2[i] - be, be

    def x_range(i, a, b):
        """x_i in [0,1] for which some x_{i+1} in [a, b] keeps a_i in
        [lo, hi]."""
        al, be = coef(i)
        bmin, bmax = sorted((be * a, be * b))
        L, H = lo - bmax, hi - bmin           # al * x_i within [L, H]
        if abs(al) < 1e-12:
            return (xmin, 1.0) if L <= 0 <= H else None
        r = sorted((L / al, H / al))
        r = (max(r[0], xmin), min(r[1], 1.0))
        return r if r[0] <= r[1] + 1e-12 else None

    # backward: what can still be brought into the air / the end
    K = [None] * N
    K[N - 1] = (1.0, 1.0) if fixed[N - 1] else (xmin, 1.0)
    for i in range(N - 2, -1, -1):
        r = x_range(i, *K[i + 1]) if not flight[i] else None
        if fixed[i]:
            r = (1.0, 1.0)
        elif r is None:
            r = (1.0, 1.0)      # the keys can't be fixed by timing: keep them
        K[i] = r
    # forward: as fast as allowed
    x = [K[0][1]]
    for i in range(N - 1):
        al, be = coef(i)
        a, b = K[i + 1]
        if not flight[i] and abs(be) > 1e-12:
            r = sorted(((lo - al * x[i]) / be, (hi - al * x[i]) / be))
            a, b = max(a, r[0]), min(b, r[1])
        x.append(b if b >= a else K[i + 1][1])
    dt = [2.0 / (math.sqrt(x[i]) + math.sqrt(x[i + 1])) for i in range(N - 1)]
    # each slowed stretch gets whole frames, so the keys after it stay on
    # whole frames
    i = 0
    while i < N - 1:
        if dt[i] <= 1.0 + 1e-9:
            i += 1
            continue
        j = i
        while j < N - 1 and dt[j] > 1.0 + 1e-9:
            j += 1
        extra = sum(dt[i:j]) - (j - i)
        s = round(extra) / extra
        for n in range(i, j):
            dt[n] = 1.0 + (dt[n] - 1.0) * s
        i = j
    return np.concatenate([[0.0], np.cumsum(dt)])


def frame_map(f0, new_t):
    """The frame map of warp_action as a function (any frame, current time
    -> after the warp)."""
    old = np.arange(len(new_t), dtype=float) + f0
    new = np.asarray(new_t, float) + f0
    end = new[-1] - old[-1]

    def mp(x):
        if x <= old[0]:
            return x
        if x >= old[-1]:
            return x + end
        return float(np.interp(x, old, new))
    return mp


def warp_action(action, f0, new_t):
    """Move every key of action by the frame map keyed frame f0 + i ->
    f0 + new_t[i] (linear between, shifted past the end)."""
    from .animation import _iter_action_fcurves
    old = np.arange(len(new_t), dtype=float) + f0
    end = float(new_t[-1]) - (len(new_t) - 1)
    mp = frame_map(f0, new_t)

    for fc in _iter_action_fcurves(action):
        for kp in fc.keyframe_points:
            x = kp.co.x
            nx = mp(x)
            kp.handle_left.x = nx + (kp.handle_left.x - x) * (
                (nx - mp(x - 1.0)) if x - 1.0 >= old[0] else 1.0)
            kp.handle_right.x = nx + (kp.handle_right.x - x) * (
                (mp(x + 1.0) - nx) if x + 1.0 <= old[-1] else 1.0)
            kp.co.x = nx
        fc.update()
    return end


# ---------------------------------------------------------------------------
# 3. Pose
# ---------------------------------------------------------------------------

def _frame(d, p):
    """Rotation whose Y is d and Z the pole p (both re-orthonormalised)."""
    y = d.normalized()
    z = (p - y * p.dot(y))
    if z.length < 1e-9:
        z = y.orthogonal()
    z.normalize()
    x = y.cross(z)
    return Matrix((x, y, z)).transposed().to_quaternion()


class Legs:
    """What the leg solve needs per side, from the rig's joints."""

    def __init__(self, rig):
        self.sides = {}
        for s in ('l', 'r'):
            names = [f'thigh.{s}', f'shin.{s}', f'foot.{s}']
            jt, js, jf = (rig.parent_of[n] for n in names)
            toes = rig.parent_of.get(f'toes.{s}')
            self.sides[s] = dict(
                pelvis=rig.index[jt.p.name], thigh=rig.index[names[0]],
                shin=rig.index[names[1]], foot=rig.index[names[2]],
                toes=rig.index[f'toes.{s}'] if toes else None,
                jt=jt, js=js, jf=jf, jto=toes,
                L1=(js.rp - jt.rc).length, L2=(jf.rp - js.rc).length)
        self.pole = {}


def _leg_points(L, row):
    xp, qp = row[L['pelvis']][:2]
    xt, qt = row[L['thigh']][:2]
    xs, qs = row[L['shin']][:2]
    H = xp + qp @ L['jt'].rp
    K = xt + qt @ L['js'].rp
    A = xs + qs @ L['jf'].rp
    return H, K, A


def solve_leg(legs, side, key_row, out, foot_x, foot_q):
    """Re-solve one leg in out (list of [x, q]) so the foot body sits at
    (foot_x, foot_q). Knee plane from the keys. Returns how far the ankle
    missed (m)."""
    L = legs.sides[side]
    H0, K0, A0 = _leg_points(L, key_row)
    xp, qp = out[L['pelvis']]
    H = xp + qp @ L['jt'].rp
    A = foot_x + foot_q @ L['jf'].rc
    L1, L2 = L['L1'], L['L2']
    # a keyed leg stretched past its length keeps that stretch (ARP stretch)
    d0 = (A0 - H0).length
    if d0 > (L1 + L2):
        sc = d0 / (L1 + L2)
        L1, L2 = L1 * sc, L2 * sc
    u0 = A0 - H0
    pole0 = (K0 - H0) - u0 * ((K0 - H0).dot(u0) / max(u0.length_squared, 1e-12))
    if pole0.length < 1e-4 * (L1 + L2):
        pole0 = legs.pole.get(side, pole0)
    else:
        legs.pole[side] = pole0
    d = A - H
    dist = d.length
    # never quite straight: a straight IK leg is ill-defined for the rig
    reach = min(max(dist, abs(L1 - L2) + 1e-6), (L1 + L2) * STRAIGHT)
    u = d / dist if dist > 1e-9 else (A0 - H0).normalized()
    a = (L1 * L1 - L2 * L2 + reach * reach) / (2.0 * reach)
    hgt = math.sqrt(max(L1 * L1 - a * a, 0.0))
    p = pole0 - u * pole0.dot(u)
    p = p.normalized() if p.length > 1e-9 else u.orthogonal().normalized()
    K = H + u * a + p * hgt
    A_real = H + u * reach
    # turn thigh / shin from their keyed frames (keeps their twist)
    kt, ks = key_row[L['thigh']][1], key_row[L['shin']][1]
    R1 = _frame(K - H, p) @ _frame(K0 - H0, pole0).conjugated()
    R2 = _frame(A_real - K, p) @ _frame(A0 - K0, pole0).conjugated()
    qt = (R1 @ kt).normalized()
    qs = (R2 @ ks).normalized()
    xt = H - qt @ L['jt'].rc
    xs = K - qs @ L['js'].rc
    out[L['thigh']] = [xt, qt]
    out[L['shin']] = [xs, qs]
    fx = A_real - foot_q @ L['jf'].rc
    out[L['foot']] = [fx, foot_q]
    if L['toes'] is not None:
        qto = key_row[L['toes']][1]
        jto = L['jto']
        out[L['toes']] = [fx + foot_q @ jto.rp - qto @ jto.rc, qto]
    return (A_real - A).length


def foot_offsets(rig, keys, pins, delta, floor, loop=False):
    """Per frame, per side: how far to move the keyed foot. On a plant: onto
    its pins; off it: with the body (delta), eased over BLEND frames, never
    into the floor."""
    soles = rig.soles
    F = len(keys)
    out = []
    for s in ('l', 'r'):
        own = [n for n, c in enumerate(soles) if _side(c.b.name) == s]
        T = []
        for k in range(F):
            ds = []
            for n in own:
                pin = pins[k][n]
                if pin is None:
                    continue
                c = soles[n]
                i = rig.index[c.b.name]
                ds.append(pin - (keys[k][i][0] + keys[k][i][1] @ c.r))
            if not ds:
                T.append(None)
                continue
            # along the floor: the mean pull onto the pins; down: the lowest
            # planted point onto the floor (the mean pushed a tilted foot's
            # tip through it)
            t = sum(ds, Vector()) / len(ds)
            t.z = max(d.z for d in ds)
            T.append(t)
        offs = []
        for k in range(F):
            if T[k] is not None:
                offs.append(T[k])
                continue
            best = None
            for dk in range(1, BLEND + 1):
                for j in (k - dk, k + dk):
                    jj = j % F if loop else j
                    if 0 <= jj < F and T[jj] is not None:
                        best = (dk, T[jj])
                        break
                if best:
                    break
            if best is None:
                offs.append(delta[k].copy())
            else:
                w = 1.0 - best[0] / (BLEND + 1.0)
                w = w * w * (3.0 - 2.0 * w)
                offs.append(delta[k].lerp(best[1], w))
        for k in range(F):
            if T[k] is not None:
                continue
            zmin = min((keys[k][rig.index[soles[n].b.name]][0]
                        + keys[k][rig.index[soles[n].b.name]][1] @ soles[n].r).z
                       for n in own)
            if zmin + offs[k].z < floor:
                offs[k] = offs[k] + Vector((0.0, 0.0, floor - zmin - offs[k].z))
        out.append(offs)
    return {'l': out[0], 'r': out[1]}


def pose(rig, legs, keys, com, offs, iters=8):
    return drain(pose_steps(rig, legs, keys, com, offs, iters))


LOW_EASE = 4      # frames a hip lowering eases in / out over


def _eased(low, loop=False):
    """Per frame lowering, eased in and out over LOW_EASE frames, never less
    than needed: done frame by frame, a lowering that comes and goes in a
    frame or two jerked the body (3 g zigzags at take-offs and landings)."""
    F = len(low)
    R = LOW_EASE
    out = list(low)
    for j, v in enumerate(low):
        if v <= 0.0:
            continue
        for d in range(1, R + 1):
            w = 0.5 * (1.0 + math.cos(math.pi * d / (R + 1)))
            for k in (j - d, j + d):
                kk = k % F if loop else k
                if 0 <= kk < F:
                    out[kk] = max(out[kk], v * w)
    return out


def pose_steps(rig, legs, keys, com, offs, iters=8, loop=False, down=None,
               solve=None):
    """Corrected bodies per frame [(x, q)]: the body on the COM path, the
    legs on their feet. Returns (rows, lowered m, worst ankle miss m); a
    step generator. Where a leg can't reach its foot the body goes lower:
    how much is measured on a first placing, eased over the frames around
    it, and the body placed again on that lowered path (more passes only
    if some frame still sank further). down: {side: per frame, whether
    that foot is planted} - only a planted foot pulls the body down, a foot
    in the air that can't reach stays short (None: every foot). solve:
    {side: per frame, whether that leg is re-solved} - a leg that isn't
    just moves with the body (None: every leg)."""
    F = len(keys)
    pre = [0.0] * F
    PASSES = 3
    for p in range(PASSES):
        rows = []
        worst_miss = 0.0
        sank = []
        for k in range(F):
            target = Vector(com[k]) - Vector((0.0, 0.0, pre[k]))
            out, miss = _place(rig, legs, keys[k], target, offs, k, iters,
                               down, solve)
            worst_miss = max(worst_miss, miss)
            sank.append(max(com[k][2] - com_of(rig, out).z, 0.0))
            rows.append([(x.copy(), q.copy()) for x, q in out])
            yield ("Placing the body", (p * F + k + 1) / (PASSES * F))
        if all(s <= pr + 0.002 for s, pr in zip(sank, pre)):
            break
        pre = _eased([max(s, pr) for s, pr in zip(sank, pre)], loop)
    return rows, max(sank), worst_miss


def sink_steps(rig, legs, keys, com, offs, down, iters=6):
    """How far below com (m, per frame) the body ends up because a planted
    leg can't reach its foot; a step generator."""
    F = len(keys)
    out = []
    for k in range(F):
        body, _miss = _place(rig, legs, keys[k], Vector(com[k]), offs, k,
                             iters, down)
        out.append(max(com[k][2] - com_of(rig, body).z, 0.0))
        yield ("Measuring the legs' reach", (k + 1) / F)
    return out


def _place(rig, legs, row, target, offs, k, iters, down=None, solve=None):
    """One frame: the body on target (its COM), lower if a leg can't reach
    its foot. Returns (bodies, ankle miss)."""
    c0 = com_of(rig, row)
    D = target - c0
    feet = {}
    for s, L in legs.sides.items():
        i = L['foot']
        feet[s] = (row[i][0] + offs[s][k], row[i][1])
    low = 0.0
    for _it in range(iters):
        out = [[x + D, q] for x, q, *_r in row]
        # a foot out of reach: lower the hips, don't slide the foot
        for s, L in legs.sides.items():
            if down is not None and not down[s][k]:
                continue
            xp, qp = out[L['pelvis']]
            H = xp + qp @ L['jt'].rp
            fx, fq = feet[s]
            A = fx + fq @ L['jf'].rc
            H0, _K0, A0 = _leg_points(L, row)
            Lmax = max(L['L1'] + L['L2'], (A0 - H0).length) * STRAIGHT
            d = A - H
            if d.length > Lmax:
                hz = math.hypot(d.x, d.y)
                need = (H.z - A.z) - math.sqrt(max(Lmax * Lmax - hz * hz, 0.0))
                if need > 0:
                    D.z -= need
                    low = max(low, need)
                    for b in out:
                        b[0] = b[0] - Vector((0.0, 0.0, need))
        miss = 0.0
        for s in legs.sides:
            if solve is not None and not solve[s][k]:
                continue
            miss = max(miss, solve_leg(legs, s, row, out, *feet[s]))
        got = com_of(rig, out)
        err = target - got
        if low > 0.0:
            err.z = min(err.z, 0.0)    # stay low enough to reach
        if err.length < 1e-5:
            break
        D += err
    return out, miss
