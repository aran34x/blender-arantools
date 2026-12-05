"""Ground Pass - physics checks for the PLANTED part of a keyed animation, and
a hip-shift fix. Stage 2 of the physics pass (Ballistic Pass is stage 1).

While a foot is down the ground may push with any force F, but only if:
  * PUSH  - it pushes, never pulls: F_z >= 0, i.e. the centre of mass (COM)
            can't fall faster than gravity. (Min Push keeps a little margin.)
  * BALANCE - F acts from inside the area under the planted feet. The point it
            must act from is the zero-moment point (ZMP):
              h = COM height above the ground,  f = a + g z  (per unit mass)
              zmp_x = c_x - (h f_x + dL_y/m) / f_z
              zmp_y = c_y - (h f_y - dL_x/m) / f_z
            It has to lie in the convex hull of the planted feet (their contact
            control + foot / toe deform bones, grown by Foot Size).
  * GRIP  - |F_horizontal| <= friction * F_z, or the feet slide.

Fix (hips only, the planted feet stay where they are): a world offset o(t) on
the root control, solved by least squares
  - vertical  eps(t):  f_z + eps'' >= Min Push   (adds anticipation: a drop
                        keyed too fast starts earlier instead)
  - horizontal d(t):   zmp + d - (h / f_z) d''  inside the feet (cart-table
                        model), active-set iterations
  - in the air o'' = 0, so a jump made ballistic stays ballistic
  - small offsets and smooth offsets preferred.
Grip is reported, not fixed (that needs retiming).
"""

import math

import numpy as np

import bpy


from mathutils import Matrix, Vector

from . import ballistic as B


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _smooth(x, sigma):
    """Gaussian smoothing along axis 0 (sigma in frames), edges held."""
    if sigma <= 0 or len(x) < 3:
        return x
    r = max(1, int(math.ceil(3 * sigma)))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    pad = np.pad(x, [(r, r)] + [(0, 0)] * (x.ndim - 1), mode='edge')
    n = len(x)
    out = np.zeros(x.shape)
    for i, w in enumerate(k):
        out += w * pad[i:i + n]
    return out


def _d2_matrix(N, dt):
    """Second derivative operator (N x N); end rows copy their neighbour."""
    D = np.zeros((N, N))
    for i in range(1, N - 1):
        D[i, i - 1] = D[i, i + 1] = 1.0
        D[i, i] = -2.0
    if N >= 3:
        D[0] = D[1]
        D[-1] = D[-2]
    return D / (dt * dt)


def _smooth_matrix(N, sigma):
    """The matrix form of _smooth (N x N)."""
    if sigma <= 0 or N < 3:
        return np.eye(N)
    r = max(1, int(math.ceil(3 * sigma)))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    S = np.zeros((N, N))
    for i in range(N):
        for t, w in enumerate(k):
            S[i, min(max(i + t - r, 0), N - 1)] += w
    return S


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _hull(pts):
    """2D convex hull, counter-clockwise (monotone chain)."""
    pts = sorted(set((round(float(x), 6), round(float(y), 6)) for x, y in pts))
    if len(pts) <= 2:
        return [np.array(p) for p in pts]
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return [np.array(p) for p in lower[:-1] + upper[:-1]]


def _nearest(p, hull):
    """(distance outside the hull, nearest hull point). 0 / p when inside."""
    n = len(hull)
    if n == 0:
        return 0.0, p.copy()
    if n == 1:
        return float(np.linalg.norm(p - hull[0])), hull[0]
    if n >= 3 and all(_cross(hull[i], hull[(i + 1) % n], p) >= 0
                      for i in range(n)):
        return 0.0, p.copy()
    best = (math.inf, None)
    for i in range(n if n >= 3 else 1):
        a, b = hull[i], hull[(i + 1) % n]
        ab = b - a
        t = np.clip(np.dot(p - a, ab) / max(np.dot(ab, ab), 1e-12), 0.0, 1.0)
        q = a + t * ab
        d = float(np.linalg.norm(p - q))
        if d < best[0]:
            best = (d, q)
    return best


def footprint_bones(ob, contacts):
    """{contact bone: [bones whose head/tail outline that foot]} and the
    flat list. A foot = its contact control + the FOOT deform bones (foot,
    toes) on the same side."""
    feet = [b.name for b in ob.data.bones
            if b.use_deform and B._category(b.name) == 'FOOT']
    fmap = {}
    for c in contacts:
        side = B._side(c)
        fmap[c] = [c] + [n for n in feet if B._side(n) == side]
    names = sorted(set(n for v in fmap.values() for n in v))
    return fmap, names


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

class GroundState:
    pass


def analyze(s, P, st, height, fmap, extra_names, contacts,
            offset=None):
    """Per-frame ground forces, ZMP and violations. `offset` (F, 3): a world
    offset already planned for the COM (to evaluate a candidate fix)."""
    F = len(s.frames)
    dt, g = P['dt'], P['g']
    com = s.com if offset is None else s.com + offset
    z = s.contacts[:, :, 2]
    planted = z <= z.min(axis=0) + P['tol']             # (F, C)
    ground = planted.any(axis=1)

    acc = np.zeros_like(com)
    acc[1:-1] = (com[2:] - 2 * com[1:-1] + com[:-2]) / (dt * dt)
    acc[0], acc[-1] = acc[1], acc[-2]
    acc = _smooth(acc, st.accel_smoothing)
    f = acc.copy()
    f[:, 2] += g

    Ls, _Is = B._angular(s, 0, F - 1, dt)
    Ld = _smooth(np.gradient(np.array(Ls), dt, axis=0), st.accel_smoothing) / s.M

    zg = float(s.extra[..., 2].min()) if s.extra.size else float(z.min())
    h = com[:, 2] - zg
    fz = np.maximum(f[:, 2], 0.05 * g)
    zmp = np.stack([com[:, 0] - (h * f[:, 0] + Ld[:, 1]) / fz,
                    com[:, 1] - (h * f[:, 1] - Ld[:, 0]) / fz], axis=1)

    margin = st.foot_size * height
    idx = {n: k for k, n in enumerate(extra_names)}
    hulls = [None] * F
    out_d = np.zeros(F)
    nearest = zmp.copy()
    for i in range(F):
        if not ground[i]:
            continue
        pts = []
        for j, c in enumerate(contacts):
            if planted[i, j]:
                for n in fmap[c]:
                    pts += list(s.extra[i, idx[n], :, :2])
        hull = _hull(pts)
        hulls[i] = hull
        d, q = _nearest(zmp[i], hull)
        out_d[i] = max(0.0, d - margin)
        nearest[i] = q if d > 0 else zmp[i]

    min_push = st.min_push * g
    gs = GroundState()
    gs.ground, gs.planted = ground, planted
    gs.f, gs.h, gs.zg, gs.zmp = f, h, zg, zmp
    gs.margin, gs.hulls, gs.nearest = margin, hulls, nearest
    # Not checked (nor fixed): the first / last two frames (no neighbour for the
    # acceleration) and the frames next to a takeoff / landing - there the
    # ground gives an impact, which one sample per frame can't resolve.
    checked = ground.copy()
    checked[:2] = False
    checked[-2:] = False
    for i in range(1, F):
        if ground[i] != ground[i - 1]:
            checked[max(0, i - 2):min(F, i + 2)] = False
    gs.pull = checked & (f[:, 2] < min_push)
    gs.push_shortfall = np.where(gs.pull, min_push - f[:, 2], 0.0)
    # Balance only matters while the feet carry real load: with the ground
    # barely pushing, the ZMP divides by ~0 and means nothing.
    gs.loaded = checked & (f[:, 2] >= _LOADED * g)
    gs.off_balance = gs.loaded & (out_d > 1e-6)
    gs.out_d = np.where(gs.off_balance, out_d, 0.0)
    fh = np.linalg.norm(f[:, :2], axis=1)
    need_mu = fh / np.maximum(f[:, 2], 1e-6 * g)
    gs.slip = checked & ~gs.pull & (need_mu > st.friction)
    gs.need_mu = np.where(gs.slip, need_mu, 0.0)
    return gs


def describe(gs, s, P):
    """Three short report lines: balance, push, grip."""
    def worst(mask, vals):
        i = int(np.argmax(np.where(mask, vals, -np.inf)))
        return s.frames[i], vals[i]
    u, g = P['unit'], P['g']
    out = []
    n = int(gs.off_balance.sum())
    if n:
        f, v = worst(gs.off_balance, gs.out_d)
        out.append(f"Balance: {n} fr off the feet (worst {v * u * 100:.0f} cm, f{f})")
    else:
        out.append("Balance: ok")
    n = int(gs.pull.sum())
    if n:
        f, v = worst(gs.pull, gs.push_shortfall)
        out.append(f"Push: {n} fr fall faster than gravity (worst {v / g:.2f} g, f{f})")
    else:
        out.append("Push: ok")
    n = int(gs.slip.sum())
    if n:
        f, v = worst(gs.slip, gs.need_mu)
        out.append(f"Grip: {n} fr would slip (needs {v:.2f}, f{f}) - not fixed")
    else:
        out.append("Grip: ok")
    return out



# ---------------------------------------------------------------------------
# Solver
# ---------------------------------------------------------------------------

_W_AIR = 50.0      # in the air: no added acceleration (keeps ballistic arcs)
_W_KEEP = 0.1      # frames already fine: keep what they have
_REG_V = 5.0       # vertical: prefer small offsets (m/s^2 per m)
_REG_H = 0.05      # horizontal: prefer small offsets
_SMOOTH_H = 0.5    # horizontal: prefer smooth offsets (per frame^2)
_ITERS = 20
_LOADED = 0.3      # balance is checked where the ground pushes >= 0.3 g


def solve(s, P, st, height, fmap, extra_names, contacts, fix_push, fix_balance):
    """World offsets (F, 3) for the COM / hips."""
    F = len(s.frames)
    dt, g = P['dt'], P['g']
    D_raw = _d2_matrix(F, dt)
    # The checks smooth accelerations; solve with the same smoothing, or a
    # sharp one-frame fix is blurred away when the result is measured.
    D = _smooth_matrix(F, st.accel_smoothing) @ D_raw
    off = np.zeros((F, 3))
    gs0 = analyze(s, P, st, height, fmap, extra_names, contacts)
    ground = gs0.ground
    air = ~ground

    if fix_push:
        fz0 = gs0.f[:, 2]
        floor = (st.min_push + 0.02) * g
        eps = np.zeros(F)
        for _ in range(_ITERS):
            fz = fz0 + D @ eps
            rows, rhs = [], []
            for i in range(F):
                if ground[i]:
                    if fz[i] < st.min_push * g and 0 < i < F - 1:
                        rows.append(D[i])
                        rhs.append(floor - fz0[i])
                    else:
                        rows.append(_W_KEEP * D[i])
                        rhs.append(_W_KEEP * (fz[i] - fz0[i]))
                else:
                    rows.append(_W_AIR * D_raw[i])
                    rhs.append(0.0)
            M = np.vstack([np.array(rows), _REG_V * np.eye(F)])
            r = np.concatenate([np.array(rhs), np.zeros(F)])
            eps = np.linalg.lstsq(M, r, rcond=None)[0]
        off[:, 2] = eps

    if fix_balance:
        gs = analyze(s, P, st, height, fmap, extra_names, contacts, off)
        fz = np.maximum(gs.f[:, 2], 0.5 * g)
        k = gs.h / fz
        A = np.eye(F) - k[:, None] * D
        base = gs.zmp
        D2 = D_raw * dt * dt
        d = np.zeros((F, 2))
        inset = 0.8 * gs.margin
        for _ in range(_ITERS):
            z = base + A @ d
            rows, rhs = [], []
            for i in range(F):
                if gs.loaded[i] and gs.hulls[i]:
                    dist, q = _nearest(z[i], gs.hulls[i])
                    if dist > gs.margin:
                        # onto the grown hull, a little inside its edge
                        tgt = q + (z[i] - q) * (inset / dist)
                        rows.append(A[i])
                        rhs.append(tgt - base[i])
                    else:
                        rows.append(_W_KEEP * A[i])
                        rhs.append(_W_KEEP * (z[i] - base[i]))
                elif air[i]:
                    rows.append(_W_AIR * D2[i])
                    rhs.append(np.zeros(2))
            rows += list(_REG_H * np.eye(F)) + list(_SMOOTH_H * D2)
            rhs += [np.zeros(2)] * (2 * F)
            d = np.linalg.lstsq(np.array(rows), np.array(rhs), rcond=None)[0]
        off[:, :2] = d
    return off




# ---------------------------------------------------------------------------
# Run (called by the Physics Pass)
# ---------------------------------------------------------------------------

_PASSES = 3


def _key_root(ob, P, st, s, off, thr):
    """Key the root location over each run of changed frames (+2 padding)."""
    changed = np.linalg.norm(off, axis=1) > thr
    F = len(s.frames)
    runs, i = [], 0
    while i < F:
        if changed[i]:
            j = i
            while j + 1 < F and changed[j + 1]:
                j += 1
            runs.append((max(0, i - 2), min(F - 1, j + 2)))
            i = j + 1
        else:
            i += 1
    merged = []
    for a, b in runs:
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    pb = ob.pose.bones[st.root_bone]
    for a, b in merged:
        Gs = [Matrix.Translation(Vector(off[i])) for i in range(a, b + 1)]
        rows = B._rows_for(ob, pb, s.drv[st.root_bone], a, b, s.frames, Gs)
        rows = [(f, loc, (), None) for f, loc, _r, _p in rows]
        B._write_bone(ob, P['action'], st.root_bone, rows,
                      s.frames[a], s.frames[b])


def check(context, ob, P):
    """Sample + analyze the current animation. (state, samples, setup)."""
    st = P['st']
    fmap, extra = footprint_bones(ob, P['contacts'])
    height = B._character_height(ob)
    s = B._sample(context, ob, P['frames'], P['mass'], P['contacts'],
                  [st.root_bone], extra)
    gs = analyze(s, P, st, height, fmap, extra, P['contacts'])
    return gs, s, (fmap, extra, height)


def run_ground(context, ob, P):
    """Shift the hips for balance / push. Moving the hips moves the body's
    mass only partly (the planted legs stay), so solve -> key -> re-measure
    the real rig a few times. Returns the largest hip move (BU)."""
    st = P['st']
    gs, s, (fmap, extra, height) = check(context, ob, P)
    if not gs.ground.any() or not (st.do_balance or st.do_push):
        return 0.0
    thr = 1e-4 * height
    total = np.zeros((len(s.frames), 3))
    for _pass in range(_PASSES):
        off = st.strength * solve(s, P, st, height, fmap, extra, P['contacts'],
                                  st.do_push, st.do_balance)
        if not (np.linalg.norm(off, axis=1) > thr).any():
            break
        total += off
        _key_root(ob, P, st, s, off, thr)
        s = B._sample(context, ob, P['frames'], P['mass'], P['contacts'],
                      [st.root_bone], extra)
    return float(np.linalg.norm(total, axis=1).max())
