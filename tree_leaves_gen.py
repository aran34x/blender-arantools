"""
Leaf generator — started as a Python port of the artist's BS_LeafGenerator
geonode (BS_TreeTemplate.blend), driven by a guide volume. Vectorised with
numpy (a few thousand cards build in a few hundredths of a second).

The guide volume (e.g. `Cube` + "⛰ Subdivide") says WHERE the leaves go.
It is shown as a wireframe; this module fills it in steps:

 0. FIT TO TREE (Fit to Tree Size, on by default) — every length below
    (clump / card size and depth, twig radius and wiggle) is read as
    "for a REF_SIZE-metre tree" and scaled by the tree's bounding box
    (skeleton + volume, largest side) / REF_SIZE; the densities are
    divided by that factor² so a big tree gets the SAME number of leaves
    as a small one (bigger cards, not more of them → speed stays put).
 1. GROUPS (old "clumps") — points scattered on the volume surface
    (Clump Density per m²), each aligned to the surface normal, scaled by
    Clump Scale × random(Size Min, Size Max), moved along the normal by
    random(Depth Min, Depth Max), rotated within ±Rotation Random. Every
    style uses them as the twig targets; only the Clumps style draws them.
 2. LEAVES, by Leaf Style:
      CLUMPS  — the old "blob": each group is a hemisphere (unit UV sphere
                cut at Z = Hemisphere); cards (Card Density per 10 m² of
                hemisphere) sit on it, 1–3 crossed quads each. Clump
                Noise pushes the hemisphere in / out radially with 3D
                noise (Noise Size = features per clump radius), so the
                clumps get lumpy.
      SINGLE  — one flat card per leaf, straight on the volume surface
                (Card Density per 10 m² of volume), facing out (Face Up
                tilts them toward the sky). Fill Inside moves that share
                of the cards to random points INSIDE the (closed) volume
                (BVH nearest-face test), shaded by the soft normal.
      CROSSED — like Single, but 2–3 crossed quads per leaf.
      SPRAYS  — a fan of Cards per Spray leaves radiating from one point
                on the volume, lifted by Spray Lift (like the leaves at
                the end of a twig).
    Cards are Aspect wide × 1 tall, × Card Scale × random(Scale Min, Max),
    moved along the normal by random(Depth Min, Depth Max), rotated within
    ±Rotation Random.
 3. NORMALS — every card corner gets a custom normal mixing the quad's own
    normal with a "soft" normal (Smooth Normals): the clump's sphere
    normal for Clumps. The other styles place the cards on the RAW volume
    and take the soft normal from Normals From: CLUMPS = the sphere of the
    nearest group (the groups act as invisible normal spheres), SURFACE =
    the volume's own smooth normal → the foliage shades as soft masses.
 3b. GUIDES (Direction Guides, optional) — curves the artist draws (a
    Curve, a hair Curves object or an edge mesh). Every card's growth
    direction (its local Y; a spray's axis) turns toward the guides'
    direction, interpolated between the nearest guide segments (inverse
    distance², 8 nearest) like a hair-interpolation, by Strength, fading
    out past Reach (0 = everywhere). Grow From Base pivots a card at its
    base so it reads as growing along the guide.
 METHOD "Twigs First" (leaf_method TWIGS): the twigs (step 4) are grown
    FIRST, then Leaves per Twig cards are placed along each twig from
    Start to its tip, spiralling round it (golden angle), Angle off the
    twig, blade lying in the twig/side plane facing up-ish (Face Up), at
    their base; then the guides steer them. Style still picks the quad
    layout (Clumps = Single). Their soft normal is the twig's clump sphere.
 3c. DIRECTION mix — each card's growth axis turns toward a weighted sum
    of: Branch (tangent of the nearest skeleton segment; Twigs First: its
    own twig's tangent), Up (+Z), Toward Point (to the target object;
    negative = away) and Curves (the guides, × their Reach fade). Total
    strength = min(1, Σ|w|).
 4. TWIGS (the Twigs switch) — one twig per group, from the nearest
    skeleton point whose radius is inside the Attach range (fraction of
    the trunk radius) to the group CENTRE. Tapered with the old radius
    curve, wiggled with a bell-shaped random offset. Handed to
    tree_wood_gen as extra branches (real wood with the normal encoding).

Groups and cards have separate seeds so either can be re-rolled alone.

Debug (leaf_debug) writes an intermediate step into a separate overlay
object (<Tree>_LeafDebug, wire, in front, never rendered) while the leaves
stay final: CLUMP_POINTS (a diamond at every group centre), CLUMPS (the hemispheres), CARD_POINTS (clumps for
the Clumps style + a diamond at every card), CARDS_FLAT (cards, plain normals),
NORMALS (cards + a tick along every custom normal).

Everything is in the TREE's local space; the leaves object is parented to
the tree (origin = tree origin, which the Leaves UV geonode's RELATIVE
sampling needs).
"""

import math

import numpy as np

LEAVES_OF_KEY = "arantools_leaves_of"     # on the generated leaves object
VOLUME_OF_KEY = "arantools_volume_of"     # on the guide volume
MAX_CLUMPS = 2000
MAX_CARDS = 40000          # leaves (a crossed card / spray counts once)
MAX_QUADS = 120000
REF_SIZE = 10.0            # Fit to Tree: the settings are for a 10 m tree

# Old geonode radius curve along a connector twig (Float Curve node).
_TWIG_TAPER = ((0.0, 1.0), (0.218, 0.562), (0.555, 0.437),
               (0.845, 0.262), (1.0, 0.0))
_TWIG_SEGMENTS = 8

STYLES = ('CLUMPS', 'SINGLE', 'CROSSED', 'SPRAYS')


class LeafSettings:
    _MAP = {
        "style": ("leaf_style", 'SINGLE'),
        "fit": ("leaf_fit_tree", True),
        "clump_seed": ("leaf_clump_seed", 89),
        "clump_density": ("leaf_clump_density", 0.4),
        "clump_scale": ("leaf_clump_scale", 1.2),
        "hemisphere": ("leaf_hemisphere_cut", 0.636),
        "clump_size_min": ("leaf_clump_size_min", 0.871),
        "clump_size_max": ("leaf_clump_size_max", 1.0),
        "clump_depth_min": ("leaf_clump_depth_min", -1.5),
        "clump_depth_max": ("leaf_clump_depth_max", 0.1),
        "clump_rot": ("leaf_clump_rot_random", 0.486),
        "card_seed": ("leaf_card_seed", 89),
        "card_density": ("leaf_card_density", 30.0),
        "card_scale": ("leaf_card_scale", 0.9),
        "card_scale_top": ("leaf_card_scale_top", 1.0),
        "card_scale_min": ("leaf_card_scale_min", 1.012),
        "card_scale_max": ("leaf_card_scale_max", 1.0),
        "card_depth_min": ("leaf_card_depth_min", -0.4),
        "card_depth_max": ("leaf_card_depth_max", 0.1),
        "card_rot": ("leaf_card_rot_random", 0.673),
        "aspect": ("leaf_card_aspect", 1.0),
        "face_up": ("leaf_face_up", 0.0),
        "quads": ("leaf_quads_per_card", 3),
        "spread": ("leaf_card_spread", 1.0),
        "spray_cards": ("leaf_spray_cards", 5),
        "spray_lift": ("leaf_spray_lift", 0.3),
        "smooth": ("leaf_smooth_normals", 0.973),
        "normal_src": ("leaf_normal_source", 'CLUMPS'),
        "connect": ("leaf_connect", True),
        "twig_radius": ("leaf_twig_radius", 0.05),
        "twig_wiggle": ("leaf_twig_wiggle", 0.5),
        "attach_min": ("leaf_attach_min", 0.15),
        "attach_max": ("leaf_attach_max", 0.8),
        "twig_spread": ("leaf_twig_spread", 0.6),
        "debug": ("leaf_debug", 'FINAL'),
        "guide_strength": ("leaf_guide_strength", 1.0),
        "guide_reach": ("leaf_guide_reach", 0.0),
        "from_base": ("leaf_card_from_base", False),
        "fill": ("leaf_fill_inside", 0.0),
        "noise": ("leaf_clump_noise", 0.0),
        "noise_scale": ("leaf_clump_noise_scale", 1.5),
        "method": ("leaf_method", 'TWIGS'),
        "twig_seed": ("leaf_twig_seed", 7),
        "twig_amount": ("leaf_twig_amount", 1.0),
        "dir_branch": ("leaf_dir_branch", 0.0),
        "dir_up": ("leaf_dir_up", 0.0),
        "dir_point": ("leaf_dir_point", 0.0),
        "twig_leaves": ("leaf_twig_leaves", 12),
        "twig_start": ("leaf_twig_start", 0.35),
        "twig_angle": ("leaf_twig_leaf_angle", 0.7),
        "twig_r_rand": ("leaf_twig_radius_random", 0.0),
        "twig_tip": ("leaf_twig_tip", 0.0),
        "twig_segments": ("leaf_twig_segments", 8),
        "twig_length": ("leaf_twig_length", 1.0),
        "twig_len_rand": ("leaf_twig_length_random", 0.0),
        "twig_arc": ("leaf_twig_arc", 0.0),
        "twig_droop": ("leaf_twig_droop", 0.0),
        "twig_droop_top": ("leaf_twig_droop_top", 0.0),
        "twig_out": ("leaf_twig_out", 0.0),
        "twig_waves": ("leaf_twig_waves", 1),
        "twig_dir_branch": ("leaf_twig_dir_branch", 0.0),
        "twig_dir_up": ("leaf_twig_dir_up", 0.0),
        "twig_dir_up_top": ("leaf_twig_dir_up_top", 0.0),
        "twig_dir_point": ("leaf_twig_dir_point", 0.0),
        "twig_dir_curves": ("leaf_twig_dir_curves", 0.0),
        "twig_levels": ("leaf_twig_levels", 1),
        "twig_split": ("leaf_twig_split", 2),
        "twig_branch_from": ("leaf_twig_branch_from", 0.5),
        "on_branches": ("leaf_on_branches", False),
        "spread_mode": ("leaf_spread", 'TWIGS'),
        "virt_count": ("leaf_virtual_count", 3),
        "virt_length": ("leaf_virtual_length", 0.5),
        "virt_angle": ("leaf_virtual_angle", 0.8),
        "spread_radius": ("leaf_spread_radius", 0.3),
        "normal_noise": ("leaf_normal_noise", 0.0),
        "normal_crown": ("leaf_normal_crown", 0.0),
        "normal_noise_scale": ("leaf_normal_noise_scale", 1.0),
        "normal_spheres": ("leaf_normal_spheres", 12),
        "normal_seed": ("leaf_normal_seed", 3),
        "sphere_blend": ("leaf_sphere_blend", 0.5),
    }

    def __init__(self, props, **over):
        self.target = None        # Toward Point target (tree space)
        self.branch_paths = None  # Leaves on Branches: [[(Vector, r)]]
        self.z_range = None       # (lowest, highest Z) of the tree: By Height
        for attr, (prop, default) in self._MAP.items():
            setattr(self, attr, getattr(props, prop, default))
        for k, v in over.items():
            setattr(self, k, v)


SIGNATURE_PROPS = tuple(p for p, _d in LeafSettings._MAP.values())
# Settings that only change the cards (not the groups / twigs → not the
# wood). Used by the watcher to skip the wood when only these moved.
CARD_ONLY_PROPS = (
    "leaf_style", "leaf_card_seed", "leaf_card_density", "leaf_card_scale",
    "leaf_card_scale_top",
    "leaf_card_scale_min", "leaf_card_scale_max", "leaf_card_depth_min",
    "leaf_card_depth_max", "leaf_card_rot_random", "leaf_card_aspect",
    "leaf_face_up", "leaf_quads_per_card", "leaf_card_spread",
    "leaf_spray_cards", "leaf_spray_lift", "leaf_smooth_normals",
    "leaf_normal_source", "leaf_guide_strength", "leaf_guide_reach",
    "leaf_card_from_base", "leaf_fill_inside", "leaf_clump_noise",
    "leaf_clump_noise_scale", "leaf_method", "leaf_twig_leaves",
    "leaf_twig_start", "leaf_twig_leaf_angle", "leaf_dir_branch",
    "leaf_dir_up", "leaf_dir_point",
    "leaf_hemisphere_cut", "leaf_debug", "leaf_on_branches",
    "leaf_branch_levels", "leaf_spread", "leaf_virtual_count",
    "leaf_virtual_length", "leaf_virtual_angle", "leaf_spread_radius",
    "leaf_normal_noise", "leaf_normal_noise_scale", "leaf_normal_crown",
    "leaf_normal_spheres", "leaf_normal_seed", "leaf_sphere_blend")


# ============================================================================
# Vector helpers (numpy, row vectors)
# ============================================================================

def _norm(v):
    ln = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(ln, 1e-12)


def _frames(n):
    """(N,3,3) rotations whose Z column = n (like Distribute Points on
    Faces): columns x, y, z."""
    z = _norm(n)
    a = np.zeros_like(z)
    side = np.abs(z[:, 2]) < 0.9
    a[side, 2] = 1.0
    a[~side, 0] = 1.0
    x = _norm(a - z * np.sum(a * z, axis=1, keepdims=True))
    y = np.cross(z, x)
    return np.stack((x, y, z), axis=2)


def _rot_x(a):
    c, s = np.cos(a), np.sin(a)
    o, z = np.ones_like(a), np.zeros_like(a)
    return np.stack((np.stack((o, z, z), -1), np.stack((z, c, -s), -1),
                     np.stack((z, s, c), -1)), -2)


def _rot_y(a):
    c, s = np.cos(a), np.sin(a)
    o, z = np.ones_like(a), np.zeros_like(a)
    return np.stack((np.stack((c, z, s), -1), np.stack((z, o, z), -1),
                     np.stack((-s, z, c), -1)), -2)


def _rot_z(a):
    c, s = np.cos(a), np.sin(a)
    o, z = np.ones_like(a), np.zeros_like(a)
    return np.stack((np.stack((c, -s, z), -1), np.stack((s, c, z), -1),
                     np.stack((z, z, o), -1)), -2)


def _rand_euler(rng, n, amount):
    """(N,3,3) random XYZ euler rotations within ±amount (Rz·Ry·Rx, like
    mathutils Euler.to_matrix)."""
    e = rng.uniform(-amount, amount, (n, 3)) if amount > 0 else \
        np.zeros((n, 3))
    return _rot_z(e[:, 2]) @ _rot_y(e[:, 1]) @ _rot_x(e[:, 0])


def _uniform(rng, n, lo, hi):
    return rng.uniform(min(lo, hi), max(lo, hi), n) if hi != lo else \
        np.full(n, float(lo))


def _bary(rng, n):
    r1, r2 = rng.random(n), rng.random(n)
    flip = r1 + r2 > 1
    r1[flip], r2[flip] = 1 - r1[flip], 1 - r2[flip]
    return r1, r2


def _sample_tris(rng, n, a, b, c, area):
    """n area-weighted random points on triangles (a, b, c: (T,3)).
    Returns (triangle index, r1, r2, point)."""
    cum = np.cumsum(area)
    k = np.minimum(np.searchsorted(cum, rng.random(n) * cum[-1]),
                   len(area) - 1)
    r1, r2 = _bary(rng, n)
    p = a[k] + (b[k] - a[k]) * r1[:, None] + (c[k] - a[k]) * r2[:, None]
    return k, r1, r2, p


def _mat4(m):
    return np.array([[m[i][j] for j in range(4)] for i in range(4)])


# ============================================================================
# Inputs
# ============================================================================

def _volume_tris(tree, volume, depsgraph):
    """The evaluated volume in tree space: dict of (T,3) arrays a, b, c
    (corners), na, nb, nc (smooth vertex normals), fn (face normal) and
    area (T,)."""
    ev = volume.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        me.calc_loop_triangles()
        nv, nt = len(me.vertices), len(me.loop_triangles)
        if nt == 0:
            return None
        co = np.empty(nv * 3)
        me.vertices.foreach_get("co", co)
        vn = np.empty(nv * 3)
        me.vertex_normals.foreach_get("vector", vn)
        tri = np.empty(nt * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tri)
    finally:
        ev.to_mesh_clear()
    m = _mat4(tree.matrix_world.inverted() @ volume.matrix_world)
    co = co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
    nmat = np.linalg.inv(m[:3, :3]).T
    vn = _norm(vn.reshape(-1, 3) @ nmat.T)
    tri = tri.reshape(-1, 3)
    a, b, c = co[tri[:, 0]], co[tri[:, 1]], co[tri[:, 2]]
    cr = np.cross(b - a, c - a)
    area = np.linalg.norm(cr, axis=1) * 0.5
    ok = area > 1e-12
    return {"tri": tri[ok], "a": a[ok], "b": b[ok], "c": c[ok],
            "fn": _norm(cr[ok]),
            "na": vn[tri[ok, 0]], "nb": vn[tri[ok, 1]], "nc": vn[tri[ok, 2]],
            "area": area[ok], "co": co}


_TEMPLATE_CACHE = {}


def hemisphere_template(cut, segments=32, rings=16):
    """Unit UV sphere with every vertex below Z = cut deleted (faces using
    a deleted vertex go too). Returns (verts (V,3) array, faces list)."""
    key = (round(cut, 6), segments, rings)
    hit = _TEMPLATE_CACHE.get(key)
    if hit is not None:
        return hit
    verts = [(0.0, 0.0, 1.0)]
    for r in range(1, rings):
        phi = math.pi * r / rings
        z, s = math.cos(phi), math.sin(phi)
        for k in range(segments):
            th = 2 * math.pi * k / segments
            verts.append((s * math.cos(th), s * math.sin(th), z))
    verts.append((0.0, 0.0, -1.0))
    bottom = len(verts) - 1
    faces = []
    for k in range(segments):
        faces.append((0, 1 + k, 1 + (k + 1) % segments))
    for r in range(rings - 2):
        a0, b0 = 1 + r * segments, 1 + (r + 1) * segments
        for k in range(segments):
            k2 = (k + 1) % segments
            faces.append((a0 + k, b0 + k, b0 + k2, a0 + k2))
    last = 1 + (rings - 2) * segments
    for k in range(segments):
        faces.append((last + k, bottom, last + (k + 1) % segments))
    keep = [v[2] >= cut - 1e-6 for v in verts]
    remap, out_v = {}, []
    for i, v in enumerate(verts):
        if keep[i]:
            remap[i] = len(out_v)
            out_v.append(v)
    out_f = [tuple(remap[i] for i in f) for f in faces
             if all(keep[i] for i in f)]
    res = (np.array(out_v, dtype=float).reshape(-1, 3), out_f)
    _TEMPLATE_CACHE[key] = res
    return res


def _clump_noise(pl, ci, amount, freq):
    """Radial noise factor (1 ± amount) at unit-hemisphere points pl
    (N,3) of clumps ci (N,): lumpy clumps."""
    if amount <= 0:
        return np.ones(len(pl))
    from mathutils import Vector, noise
    off = (ci[:, None] * np.array((7.31, 3.17, 5.53))) % 97.0
    q = pl * freq + off
    v = np.fromiter((noise.noise(Vector(x)) for x in q), float, len(q))
    return 1.0 + amount * v


def _sample_inside(rng, n, vol):
    """n random points inside the volume (closed mesh): rejection sampling
    in its box, inside = behind the nearest face. Returns (points,
    nearest-face normals)."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    co = vol["co"]
    bvh = BVHTree.FromPolygons([tuple(v) for v in co], vol["tri"].tolist())
    lo, hi = co.min(0), co.max(0)
    pts, nrm = [], []
    tries = 0
    while len(pts) < n and tries < n * 40:
        batch = rng.uniform(lo, hi, (max(64, (n - len(pts)) * 3), 3))
        for p in batch:
            tries += 1
            v = Vector(p)
            loc, nor, _i, _d = bvh.find_nearest(v)
            if loc is not None and (v - loc).dot(nor) < 0:
                pts.append(p)
                nrm.append(tuple(nor))
                if len(pts) >= n:
                    break
    return (np.array(pts, dtype=float).reshape(-1, 3),
            _norm(np.array(nrm, dtype=float).reshape(-1, 3)))


def _template_tris(tv, tf):
    tris = [(f[0], f[j], f[j + 1]) for f in tf for j in range(1, len(f) - 1)]
    if not tris:
        return None
    t = np.array(tris)
    a, b, c = tv[t[:, 0]], tv[t[:, 1]], tv[t[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) * 0.5
    ok = area > 1e-12
    return a[ok], b[ok], c[ok], area[ok]


def _taper(t):
    for (x0, y0), (x1, y1) in zip(_TWIG_TAPER, _TWIG_TAPER[1:]):
        if t <= x1:
            f = 0 if x1 == x0 else (t - x0) / (x1 - x0)
            return y0 + (y1 - y0) * f
    return 0.0


def guide_segments(tree, guides, depsgraph):
    """Segments of the guide curves in tree space: (midpoints (S,3),
    unit directions (S,3)) or None. Direction = the curve's own order."""
    if guides is None:
        return None
    ev = guides.evaluated_get(depsgraph)
    m = _mat4(tree.matrix_world.inverted() @ guides.matrix_world)
    a = b = None
    if guides.type == 'CURVES':
        cv = ev.data
        n = len(cv.points)
        if n < 2:
            return None
        co = np.empty(n * 3)
        cv.attributes["position"].data.foreach_get("vector", co)
        co = co.reshape(-1, 3)
        off = np.empty(len(cv.curves) + 1, dtype=np.int64)
        cv.curve_offset_data.foreach_get("value", off)
        idx = np.arange(n - 1)
        last = np.zeros(n, dtype=bool)
        last[off[1:] - 1] = True
        idx = idx[~last[:-1]]
        a, b = co[idx], co[idx + 1]
    else:
        try:
            me = ev.to_mesh()
        except RuntimeError:
            return None
        if me is None:          # e.g. a guide curve with nothing drawn yet
            return None
        try:
            nv, ne = len(me.vertices), len(me.edges)
            if ne == 0:
                return None
            co = np.empty(nv * 3)
            me.vertices.foreach_get("co", co)
            ed = np.empty(ne * 2, dtype=np.int64)
            me.edges.foreach_get("vertices", ed)
        finally:
            ev.to_mesh_clear()
        co, ed = co.reshape(-1, 3), ed.reshape(-1, 2)
        a, b = co[ed[:, 0]], co[ed[:, 1]]
    a = a @ m[:3, :3].T + m[:3, 3]
    b = b @ m[:3, :3].T + m[:3, 3]
    d = b - a
    ok = np.linalg.norm(d, axis=1) > 1e-9
    if not ok.any():
        return None
    return (a[ok] + b[ok]) * 0.5, _norm(d[ok])


def _guide_dirs(pts, guides, reach, k=8):
    """Interpolated guide direction at pts (N,3) + weight (N,) 0..1."""
    mid, dirs = guides
    k = min(k, len(mid))
    g = np.empty((len(pts), 3))
    w = np.ones(len(pts))
    for c0 in range(0, len(pts), 1024):
        P = pts[c0:c0 + 1024]
        d2 = np.sum((P[:, None, :] - mid[None]) ** 2, axis=2)
        nn = np.argpartition(d2, k - 1, axis=1)[:, :k] if k < len(mid) \
            else np.broadcast_to(np.arange(len(mid)), (len(P), len(mid)))
        dk = np.take_along_axis(d2, nn, axis=1)
        wk = 1.0 / np.maximum(dk, 1e-10)
        g[c0:c0 + 1024] = _norm(np.einsum('pk,pki->pi', wk, dirs[nn]))
        if reach > 0:
            w[c0:c0 + 1024] = np.clip(
                1.0 - np.sqrt(dk.min(axis=1)) / reach, 0.0, 1.0)
    return g, w


def _steer(R, g, w, axis):
    """Turn each frame's `axis` column (1 = Y, 2 = Z) toward g by w,
    keeping a right-handed orthonormal frame."""
    w = w[:, None]
    if axis == 1:
        z = R[:, :, 2]
        y = R[:, :, 1] * (1 - w) + g * w
        y = y - z * np.sum(y * z, axis=1, keepdims=True)
        bad = np.linalg.norm(y, axis=1) < 1e-6
        y[bad] = R[bad, :, 1]
        y = _norm(y)
        x = np.cross(y, z)
    else:
        z = _norm(R[:, :, 2] * (1 - w) + g * w)
        y = R[:, :, 1] - z * np.sum(R[:, :, 1] * z, axis=1, keepdims=True)
        bad = np.linalg.norm(y, axis=1) < 1e-6
        y[bad] = _frames(z[bad])[:, :, 1]
        y = _norm(y)
        x = np.cross(y, z)
    return np.stack((x, y, z), axis=2)


def tree_z_range(vol, segs):
    """(lowest, highest Z) of the volume + skeleton, tree space: what the
    "at Top" settings (twig Droop / Up, leaf Size) measure height in."""
    zs = [vol["co"][:, 2]] if vol is not None and len(vol["co"]) else []
    if segs:
        zs.append(np.array([s[2][2] for s in segs] + [s[3][2] for s in segs],
                           dtype=float))
    if not zs:
        return None
    z = np.concatenate(zs)
    return float(z.min()), float(z.max())


def _height(cfg, pos):
    """0 at the bottom of the tree → 1 at its top, per position (N,)."""
    zr = getattr(cfg, "z_range", None)
    if zr is None or zr[1] - zr[0] < 1e-9:
        return np.zeros(len(pos))
    return np.clip((np.asarray(pos)[:, 2] - zr[0]) / (zr[1] - zr[0]),
                   0.0, 1.0)


def tree_size(vol, segs):
    """Largest side of the bounding box of the volume + skeleton (tree
    space)."""
    pts = [vol["co"]] if vol is not None else []
    if segs:
        pts.append(np.array([tuple(s[2]) for s in segs]
                            + [tuple(s[3]) for s in segs], dtype=float))
    if not pts:
        return REF_SIZE
    p = np.concatenate(pts)
    return float(max(np.max(p.max(0) - p.min(0)), 1e-3))


# ============================================================================
# Planner
# ============================================================================

def _quad_corners(aspect, base=False):
    w = 0.5 * aspect
    y0, y1 = (0.0, 1.0) if base else (-0.5, 0.5)
    return np.array(((-w, y0, 0), (w, y0, 0), (w, y1, 0), (-w, y1, 0)),
                    dtype=float)


def _build_cards(pos, R, s, quad_rots, corners):
    """Quads for cards at pos (N,3), rotation R (N,3,3), size s (N).
    quad_rots: (Q,3,3). Returns verts (N,Q,4,3), face normals (N,Q,3)."""
    qc = np.einsum('qij,kj->qki', quad_rots, corners)          # (Q,4,3)
    v = pos[:, None, None, :] + s[:, None, None, None] * \
        np.einsum('nij,qkj->nqki', R, qc)
    fn = np.einsum('nij,qj->nqi', R, quad_rots[:, :, 2])
    return v, fn


def plan(tree, volume, segs, trunk_r, cfg, depsgraph, guides=None,
         normals_obj=None, twigs_from=None):
    """Run every step. Returns a dict with clumps, cards, twigs and the
    debug geometry for cfg.debug. guides: the Direction Guides object.
    twigs_from: the twigs of an earlier plan (its "twig_paths") to use
    instead of growing them again — for a change that only touches the
    cards, where the twigs can't have moved."""
    out = {"clumps": None, "cards": None, "twigs": [], "debug": None,
           "n_clumps": 0, "n_cards": 0, "unit": 1.0, "size": 0.0}
    vol = _volume_tris(tree, volume, depsgraph)
    if vol is None:
        return out
    size = tree_size(vol, segs)
    unit = size / REF_SIZE if cfg.fit else 1.0
    out["unit"], out["size"] = unit, size
    cfg.z_range = tree_z_range(vol, segs)
    vtotal = float(vol["area"].sum())

    # ── 1: groups (clumps) ────────────────────────────────────────────
    rng = np.random.default_rng(int(cfg.clump_seed) & 0x7fffffff)
    n_cl = int(min(MAX_CLUMPS, round(cfg.clump_density / unit ** 2
                                     * vtotal)))
    if n_cl > 0:
        k, _r1, _r2, p = _sample_tris(rng, n_cl, vol["a"], vol["b"],
                                      vol["c"], vol["area"])
        n = vol["fn"][k]
        s = cfg.clump_scale * unit * _uniform(rng, n_cl, cfg.clump_size_min,
                                              cfg.clump_size_max)
        depth = _uniform(rng, n_cl, cfg.clump_depth_min,
                         cfg.clump_depth_max) * unit
        rot = _frames(n) @ _rand_euler(rng, n_cl, cfg.clump_rot)
        clumps = {"surface": p, "normal": n, "center": p + n * depth[:, None],
                  "rot": rot, "scale": s, "tri": k}
    else:
        clumps = {"surface": np.zeros((0, 3)), "normal": np.zeros((0, 3)),
                  "center": np.zeros((0, 3)), "rot": np.zeros((0, 3, 3)),
                  "scale": np.zeros(0)}
    out["clumps"] = clumps
    out["n_clumps"] = n_cl

    # ── 2 + 3: cards ──────────────────────────────────────────────────
    # ── 4: twigs to the group centres (before the cards: Twigs First
    # puts the leaves on them) ────────────────────────────────────────
    gsegs = None
    if guides is not None:
        try:
            gsegs = guide_segments(tree, guides, depsgraph)
        except Exception as e:      # a broken guide must never stop a build
            print("arantools leaves: guides skipped:", e)
    twigs = []
    if twigs_from is not None:
        twigs = twigs_from
    elif (cfg.connect or cfg.method == 'TWIGS') and segs and n_cl:
        trng = np.random.default_rng((int(cfg.twig_seed) * 31 + 7)
                                     & 0x7fffffff)
        ends = clumps["center"]
        end_tri = clumps["tri"]
        amt = max(0.0, min(1.0, cfg.twig_amount))
        if amt < 1.0:
            pick = trng.random(len(ends)) < amt
            ends, end_tri = ends[pick], end_tri[pick]
        if len(ends):
            isl = None
            if int(getattr(cfg, "twig_levels", 1)) > 1:
                try:
                    isl = _volume_islands(vol)[end_tri]
                except Exception as e:   # islands are only a refinement
                    print("arantools leaves: volume islands skipped:", e)
            twigs = _plan_twigs(cfg, unit, segs, trunk_r, ends, trng,
                                gsegs, isl)
    out["twigs"] = twigs if cfg.connect else []
    out["twig_paths"] = twigs

    out["n_guides"] = 0 if gsegs is None else len(gsegs[0])
    nvol = None
    if cfg.normal_src == 'MESH' and normals_obj is not None:
        try:
            nvol = _volume_tris(tree, normals_obj, depsgraph)
        except Exception as e:     # a broken normals mesh never stops a build
            print("arantools leaves: normals mesh skipped:", e)
    out["cards"] = _plan_cards(cfg, unit, vol, vtotal, clumps, gsegs, twigs,
                               segs, nvol)
    out["n_cards"] = out["cards"]["n"]

    # ── Debug geometry ────────────────────────────────────────────────
    if cfg.debug != 'FINAL':
        out["debug"] = _debug_geometry(cfg, out)
    return out


def _twig_spheres(cfg, unit, ends, tips, clumps):
    """Helper sphere of every leaf holder (Twigs First): the size of the
    clump nearest its end (Sphere Size × random Size Min..Max), its
    surface through the end, the centre that far back along the clump's
    volume normal (the twig direction when there are no clumps). A bigger
    sphere = flatter, more uniform shading over the twig's leaves."""
    cc = clumps["center"] if clumps is not None else np.zeros((0, 3))
    if len(cc):
        from mathutils.kdtree import KDTree
        kd = KDTree(len(cc))
        for i, p in enumerate(cc):
            kd.insert(p, i)
        kd.balance()
        near = np.array([kd.find(p)[1] for p in ends], dtype=np.int64)
        rad = clumps["scale"][near]
        out = clumps["normal"][near]
    else:
        rad = np.full(len(ends), float(cfg.clump_scale) * unit)
        out = tips
    out = _norm(np.where(np.linalg.norm(out, axis=1, keepdims=True) > 1e-9,
                         out, tips))
    return ends - out * rad[:, None], rad


def _place_on_twigs(cfg, unit, crng, twigs, clumps=None):
    """Twigs First: leaf positions / frames along the twig paths.
    Returns (pos, R, sample, dir, soft_center, tangent, spheres) or
    None; soft_center = each leaf's holder sphere centre, spheres =
    (centres, radii) per holder."""
    per = max(1, int(cfg.twig_leaves))
    if not twigs:
        return None
    paths = np.array([[tuple(p) for p, _r, _t in tw["path"]]
                      for tw in twigs], dtype=float)          # (T,S,3)
    nt, ns = paths.shape[0], paths.shape[1]
    start = np.clip(np.array([tw.get("start", cfg.twig_start)
                              for tw in twigs], dtype=float), 0.0, 0.99
                    )[:, None]
    j = np.arange(per)
    t = start + (1 - start) * (j[None, :] + 0.5 +
                               crng.uniform(-0.35, 0.35, (nt, per))) / per
    t = np.clip(t, 0.0, 1.0).ravel()
    ti = np.repeat(np.arange(nt), per)
    u = t * (ns - 1)
    i0 = np.minimum(np.floor(u).astype(np.int64), ns - 2)
    f = (u - i0)[:, None]
    a, b = paths[ti, i0], paths[ti, i0 + 1]
    pos = a + (b - a) * f
    T = _norm(b - a)
    F = _frames(T)                                 # x, y ⟂ the twig
    phi = (np.tile(j, nt) * 2.39996 + np.repeat(crng.uniform(0, 6.283, nt),
                                                per)
           + crng.uniform(-0.3, 0.3, len(t)))
    D = F[:, :, 0] * np.cos(phi)[:, None] + F[:, :, 1] * np.sin(phi)[:, None]
    ang = float(cfg.twig_angle)
    Y = _norm(T * math.cos(ang) + D * math.sin(ang))
    up = np.array((0, 0, 1.0))
    Z = np.cross(T, D)
    Z[Z[:, 2] < 0] *= -1                            # blade faces up-ish
    if cfg.face_up > 0:
        Z = Z * (1 - cfg.face_up) + up * cfg.face_up
    Z = Z - Y * np.sum(Z * Y, axis=1, keepdims=True)
    bad = np.linalg.norm(Z, axis=1) < 1e-6
    Z[bad] = _frames(Y[bad])[:, :, 0]
    Z = _norm(Z)
    R = np.stack((np.cross(Y, Z), Y, Z), axis=2)
    if cfg.card_rot > 0:
        R = R @ _rot_y(crng.uniform(-cfg.card_rot * 0.5, cfg.card_rot * 0.5,
                                    len(t)))
    ends = paths[:, -1, :]
    sc, sr = _twig_spheres(cfg, unit, ends, _norm(paths[:, -1] - paths[:, -2]),
                           clumps)
    return pos, R, pos.copy(), Z, sc[ti], T, (sc, sr)


def _branch_dirs(pts, segs):
    """Tangent (parent → child order) of the nearest skeleton segment."""
    A = np.array([tuple(s[2]) for s in segs], dtype=float)
    B = np.array([tuple(s[3]) for s in segs], dtype=float)
    AB = B - A
    L2 = np.maximum(np.sum(AB * AB, axis=1), 1e-18)
    out = np.empty((len(pts), 3))
    for c0 in range(0, len(pts), 512):
        P = pts[c0:c0 + 512]
        f = np.clip(np.einsum('psk,sk->ps', P[:, None, :] - A[None], AB)
                    / L2, 0.0, 1.0)
        d = np.sum((P[:, None, :] - (A[None] + AB[None] * f[..., None]))
                   ** 2, axis=2)
        out[c0:c0 + 512] = AB[np.argmin(d, axis=1)]
    return _norm(out)


def _direction_mix(cfg, unit, pos, gsegs, segs, twig_t):
    """Weighted direction (N,3) and strength (N,) from the Direction
    section, or None when nothing is on."""
    acc = np.zeros((len(pos), 3))
    tot = np.zeros(len(pos))
    if cfg.dir_branch != 0:
        if twig_t is not None:
            d = twig_t
        elif segs:
            d = _branch_dirs(pos, segs)
        else:
            d = None
        if d is not None:
            acc += d * cfg.dir_branch
            tot += abs(cfg.dir_branch)
    up_top = getattr(cfg, "dir_up_top", 0.0)
    if up_top != 0:
        # Up at Top: the Up weight changes with the height in the tree.
        w_up = cfg.dir_up + up_top * _height(cfg, pos)
        acc[:, 2] += w_up
        tot += np.abs(w_up)
    elif cfg.dir_up != 0:
        acc[:, 2] += cfg.dir_up
        tot += abs(cfg.dir_up)
    if cfg.dir_point != 0 and cfg.target is not None:
        d = _norm(np.asarray(cfg.target, dtype=float)[None] - pos)
        acc += d * cfg.dir_point
        tot += abs(cfg.dir_point)
    if gsegs is not None and cfg.guide_strength > 0:
        g, w = _guide_dirs(pos, gsegs, cfg.guide_reach * unit)
        acc += g * (cfg.guide_strength * w)[:, None]
        tot += cfg.guide_strength * w
    if not tot.any():
        return None
    return _norm(acc), np.minimum(1.0, tot)


def _plan_cards(cfg, unit, vol, vtotal, clumps, gsegs=None, twigs=None,
                segs=None, nvol=None):
    crng = np.random.default_rng((int(cfg.card_seed) * 7919 + 13)
                                 & 0x7fffffff)
    style = cfg.style if cfg.style in STYLES else 'CLUMPS'
    empty = {"n": 0, "spheres": None, "verts": np.zeros((0, 1, 4, 3)),
             "normals": np.zeros((0, 1, 4, 3)), "sample": np.zeros((0, 3)),
             "dir": np.zeros((0, 3)), "size": np.zeros(0)}
    dens = cfg.card_density / 10.0 / unit ** 2
    twig_mode = cfg.method == 'TWIGS'
    twig_t = None
    twig_spheres = None
    if twig_mode:
        holders = [tw for tw in (twigs or ()) if tw.get("leaf", True)]
        if cfg.on_branches and cfg.branch_paths:
            holders = holders + _branch_holders(cfg, unit, holders)
        mode = cfg.spread_mode
        if mode in ('VIRTUAL', 'FAN') and holders:
            vrng = np.random.default_rng((int(cfg.card_seed) * 613 + 29)
                                         & 0x7fffffff)
            virt = _virtual_twigs(cfg, vrng, holders, fan=mode == 'FAN')
            holders = virt if mode == 'FAN' else holders + virt
        placed = _place_on_twigs(cfg, unit, crng, holders, clumps)
        if placed is None:
            return empty
        pos, R, sample, nrm, soft_center, twig_t, twig_spheres = placed
        if cfg.spread_mode == 'SCATTER' and cfg.spread_radius > 0:
            srng = np.random.default_rng((int(cfg.card_seed) * 331 + 3)
                                         & 0x7fffffff)
            d = _norm(srng.normal(size=pos.shape))
            d *= (srng.random(len(pos)) ** (1 / 3) * cfg.spread_radius
                  * unit)[:, None]
            pos = pos + d
            sample = sample + d
        n = len(pos)
        if n > MAX_CARDS:
            pos, R, sample, nrm, soft_center, twig_t = (
                pos[:MAX_CARDS], R[:MAX_CARDS], sample[:MAX_CARDS],
                nrm[:MAX_CARDS], soft_center[:MAX_CARDS], twig_t[:MAX_CARDS])
            n = MAX_CARDS
        soft_n = nrm
        s = cfg.card_scale * unit * _uniform(crng, n, cfg.card_scale_min,
                                             cfg.card_scale_max)
        if style == 'CLUMPS':
            style = 'SINGLE'
    elif style == 'CLUMPS':
        tv, tf = hemisphere_template(cfg.hemisphere)
        tt = _template_tris(tv, tf)
        nc = len(clumps["scale"])
        if tt is None or nc == 0:
            return empty
        ta, tb, tc, tarea = tt
        weights = clumps["scale"] ** 2 * tarea.sum()
        n = int(min(MAX_CARDS, round(dens * weights.sum())))
        if n <= 0:
            return empty
        ci = np.minimum(np.searchsorted(np.cumsum(weights),
                                        crng.random(n) * weights.sum()),
                        nc - 1)
        _k, _r1, _r2, pl = _sample_tris(crng, n, ta, tb, tc, tarea)
        rot = clumps["rot"][ci]
        nrm = _norm(np.einsum('nij,nj->ni', rot, pl))
        bump = _clump_noise(pl, ci, cfg.noise, cfg.noise_scale)
        sample = clumps["center"][ci] + clumps["scale"][ci, None] * \
            np.einsum('nij,nj->ni', rot, pl * bump[:, None])
        soft_center = clumps["center"][ci]
    else:
        n = int(min(MAX_CARDS, round(dens * vtotal)))
        if n <= 0:
            return empty
        n_in = int(round(n * max(0.0, min(1.0, cfg.fill))))
        n_sf = n - n_in
        k, r1, r2, sample = _sample_tris(crng, n_sf, vol["a"], vol["b"],
                                         vol["c"], vol["area"])
        r0 = 1.0 - r1 - r2
        nrm = _norm(vol["na"][k] * r0[:, None] + vol["nb"][k] * r1[:, None]
                    + vol["nc"][k] * r2[:, None])
        inside = np.zeros(n_sf, dtype=bool)
        if n_in:
            ip, inr = _sample_inside(crng, n_in, vol)
            sample = np.concatenate((sample, ip))
            nrm = np.concatenate((nrm, inr))
            inside = np.concatenate((inside, np.ones(len(ip), dtype=bool)))
            n = len(sample)
            if n == 0:
                return empty
        soft_center = None
        cc = clumps["center"]
        if cfg.normal_src == 'CLUMPS' and len(cc):
            # Nearest group sphere: its normal is blended in below.
            near = np.empty(n, dtype=np.int64)
            for c0 in range(0, n, 2048):
                d = np.sum((sample[c0:c0 + 2048, None, :] - cc[None]) ** 2,
                           axis=2)
                near[c0:c0 + 2048] = np.argmin(d, axis=1)
            soft_center = cc[near]
    if not twig_mode:
        soft_n = nrm
        face = nrm
        if cfg.face_up > 0:
            face = _norm(nrm * (1 - cfg.face_up)
                         + np.array((0, 0, 1.0)) * cfg.face_up)
        s = cfg.card_scale * unit * _uniform(crng, n, cfg.card_scale_min,
                                             cfg.card_scale_max)
        depth = _uniform(crng, n, cfg.card_depth_min,
                         cfg.card_depth_max) * unit
        if style != 'CLUMPS':
            depth[inside] = 0.0       # already inside: no extra push
        pos = sample + nrm * depth[:, None]
        R = _frames(face) @ _rand_euler(crng, n, cfg.card_rot)
    top = float(getattr(cfg, "card_scale_top", 1.0))
    if top != 1.0:
        # Size at Top: leaves shrink (or grow) toward the top of the tree.
        s = s * np.maximum(0.0, 1.0 + (top - 1.0) * _height(cfg, pos))
    mix = _direction_mix(cfg, unit, pos, gsegs, segs, twig_t)
    if mix is not None:
        R = _steer(R, mix[0], mix[1], 2 if style == 'SPRAYS' else 1)

    aspect = max(0.05, cfg.aspect)
    if style == 'SPRAYS':
        k_sp = max(1, int(cfg.spray_cards))
        theta = (2 * math.pi * np.arange(k_sp) / k_sp)
        lift = cfg.spray_lift * math.pi / 2       # Y axis toward +Z
        quad_rots = _rot_z(theta) @ _rot_x(np.full(k_sp, lift))
        corners = _quad_corners(aspect, base=True)
    else:
        q = 1 if style == 'SINGLE' else max(1, min(3, int(cfg.quads)))
        if style == 'CROSSED':
            q = max(2, q)
        rots = [np.eye(3)]
        if q > 1:
            rots.append(_rot_x(np.array([math.pi / 2 * cfg.spread]))[0])
        if q > 2:
            rots.append(_rot_y(np.array([math.pi / 2 * cfg.spread]))[0])
        quad_rots = np.array(rots)
        corners = _quad_corners(aspect,
                                base=bool(cfg.from_base) or twig_mode)
    nq = len(quad_rots)
    if n * nq > MAX_QUADS:
        keep = max(1, MAX_QUADS // nq)
        pos, R, s, sample, nrm, soft_n = (pos[:keep], R[:keep], s[:keep],
                                          sample[:keep], nrm[:keep],
                                          soft_n[:keep])
        if soft_center is not None:
            soft_center = soft_center[:keep]
        n = keep
    verts, fn = _build_cards(pos, R, s, quad_rots, corners)
    # Custom normals: mix(quad normal, soft normal, Smooth Normals).
    fnc = np.broadcast_to(fn[:, :, None, :], verts.shape)
    src = cfg.normal_src
    if style == 'CLUMPS' and not twig_mode:
        src = 'CLUMPS'                  # the blob's own hemispheres
    sn = None
    spheres = None              # helper spheres (centres, radii), debug
    if src == 'SURFACE' or (src == 'MESH' and nvol is not None):
        sn = _surface_normals(nvol if src == 'MESH' else vol,
                              verts.reshape(-1, 3)).reshape(verts.shape)
    elif src == 'TWIG':
        if twig_mode and twig_t is not None:
            base, axis = pos, twig_t
        else:
            base, axis = _nearest_axis(pos, segs, twigs)
        if base is not None:
            d = verts - base[:, None, None, :]
            if axis is not None:
                ax = axis[:, None, None, :]
                d = d - ax * np.sum(d * ax, axis=-1, keepdims=True)
            sn = _norm(d)
    elif src == 'RANDOM' and vol is not None:
        nrng = np.random.default_rng((int(cfg.normal_seed) * 104729 + 5)
                                     & 0x7fffffff)
        cen, _nn = _sample_inside(nrng, max(1, int(cfg.normal_spheres)),
                                  vol)
        if len(cen):
            spheres = _point_spheres(cen, unit)
            sn = _blob_normals(verts, pos, spheres, cfg.sphere_blend)
    elif src == 'CENTER' and vol is not None:
        c = (vol["co"].min(0) + vol["co"].max(0)) * 0.5
        sn = _norm(verts - c)
        spheres = (c[None], np.array(
            [0.5 * float(np.min(vol["co"].max(0) - vol["co"].min(0)))]))
    if sn is None:
        if soft_center is not None:
            if not twig_mode and len(clumps["center"]):
                spheres = (clumps["center"], clumps["scale"])
            elif twig_spheres is not None:
                spheres = twig_spheres
            else:
                spheres = _point_spheres(np.unique(soft_center, axis=0),
                                         unit)
            if style == 'CLUMPS' and not twig_mode:
                # Cards sit ON their own hemisphere: its own normal.
                sn = _norm(verts - soft_center[:, None, None, :])
            else:
                sn = _blob_normals(verts, pos, spheres, cfg.sphere_blend)
        else:
            sn = np.broadcast_to(soft_n[:, None, None, :], verts.shape)
    if cfg.normal_noise > 0:
        sn = _norm(sn + _noise_vec(verts, cfg.normal_noise_scale * unit,
                                   int(cfg.normal_seed))
                   * float(cfg.normal_noise))
    t = float(cfg.smooth)
    normals = _norm(fnc * (1 - t) + sn * t)
    # Crown Centre: blended into the FINAL normal, whatever the source.
    cw = max(0.0, min(1.0, float(getattr(cfg, "normal_crown", 0.0))))
    if cw > 0 and vol is not None and len(vol["co"]):
        c = (vol["co"].min(0) + vol["co"].max(0)) * 0.5
        normals = _norm(normals * (1 - cw) + _norm(verts - c) * cw)
    return {"n": n, "verts": verts, "normals": normals, "flat": fn,
            "sample": sample, "dir": nrm, "size": s, "spheres": spheres}


def _blob_normals(verts, pos, spheres, blend, k_near=8):
    """Normals of the SMOOTH UNION of the helper spheres (as if they were
    remeshed into one soft blob), not of the nearest sphere: the nearest
    sphere jumps from one centre to the next between two spheres, which
    flipped neighbouring leaves. f(x) = smooth-min_i(|x - c_i| - r_i) with
    softness k = Blend × median radius; its gradient is the softmin-
    weighted mix of the directions away from each centre. Only the
    k_near spheres nearest each card count (the rest weigh ~0).
    verts (n, q, 4, 3), pos (n, 3) → (n, q, 4, 3)."""
    cen = np.asarray(spheres[0], dtype=float).reshape(-1, 3)
    rad = np.asarray(spheres[1], dtype=float).ravel()
    if len(cen) == 0:
        return _norm(verts)
    if len(cen) == 1:
        return _norm(verts - cen[0])
    k = max(1e-6, float(blend) * float(np.median(rad)))
    m = min(k_near, len(cen))
    from mathutils.kdtree import KDTree
    kd = KDTree(len(cen))
    for i, p in enumerate(cen):
        kd.insert(p, i)
    kd.balance()
    idx = np.array([[j for _c, j, _d in kd.find_n(p, m)] for p in pos],
                   dtype=np.int64)                          # (n, m)
    sh = verts.shape
    v = verts.reshape(sh[0], -1, 3)                         # (n, V, 3)
    d = v[:, :, None, :] - cen[idx][:, None, :, :]          # (n, V, m, 3)
    dist = np.linalg.norm(d, axis=-1)                       # (n, V, m)
    sd = dist - rad[idx][:, None, :]
    w = np.exp(-(sd - sd.min(axis=2, keepdims=True)) / k)
    g = np.sum(w[..., None] * d / np.maximum(dist, 1e-9)[..., None], axis=2)
    return _norm(g).reshape(sh)


def _point_spheres(cen, unit):
    """Display spheres for bare centre points: radius = half the distance
    to the nearest other centre (each leaf's normal points away from its
    nearest centre, so these show the regions), at least 0.05 × unit."""
    cen = np.asarray(cen, dtype=float).reshape(-1, 3)
    rmin = 0.05 * unit
    if len(cen) < 2:
        return cen, np.full(len(cen), max(rmin, 0.5 * unit))
    from mathutils.kdtree import KDTree
    kd = KDTree(len(cen))
    for i, p in enumerate(cen):
        kd.insert(p, i)
    kd.balance()
    r = np.array([kd.find_n(p, 2)[1][2] for p in cen]) * 0.5
    return cen, np.maximum(r, rmin)


def _surface_normals(meshd, pts):
    """Smooth normal of the nearest point on a mesh (_volume_tris dict),
    per point (N,3)."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    if meshd is None or not len(pts):
        return _norm(pts)
    bvh = meshd.get("_bvh")
    if bvh is None:
        bvh = BVHTree.FromPolygons([tuple(v) for v in meshd["co"]],
                                   meshd["tri"].tolist())
        meshd["_bvh"] = bvh
    idx = np.zeros(len(pts), dtype=np.int64)
    loc = np.array(pts, dtype=float)
    for i, p in enumerate(pts):
        l_, _n, k, _d = bvh.find_nearest(Vector(p))
        if k is not None:
            idx[i] = k
            loc[i] = l_
    a, b, c = meshd["a"][idx], meshd["b"][idx], meshd["c"][idx]
    v0, v1, v2 = b - a, c - a, loc - a
    d00 = np.sum(v0 * v0, 1)
    d01 = np.sum(v0 * v1, 1)
    d11 = np.sum(v1 * v1, 1)
    d20 = np.sum(v2 * v0, 1)
    d21 = np.sum(v2 * v1, 1)
    den = np.maximum(d00 * d11 - d01 * d01, 1e-18)
    w1 = (d11 * d20 - d01 * d21) / den
    w2 = (d00 * d21 - d01 * d20) / den
    w0 = 1.0 - w1 - w2
    return _norm(meshd["na"][idx] * w0[:, None] + meshd["nb"][idx]
                 * w1[:, None] + meshd["nc"][idx] * w2[:, None])


def _nearest_axis(pts, segs, twigs):
    """Nearest point on the skeleton / twig axes and the axis direction
    there, per point. (None, None) without any."""
    A, B = [], []
    for sg in segs or ():
        A.append(tuple(sg[2]))
        B.append(tuple(sg[3]))
    for tw in twigs or ():
        ps = [tuple(p) for p, _r, _t in tw["path"]]
        A.extend(ps[:-1])
        B.extend(ps[1:])
    if not A:
        return None, None
    A = np.array(A, dtype=float)
    B = np.array(B, dtype=float)
    AB = B - A
    L2 = np.maximum(np.sum(AB * AB, axis=1), 1e-18)
    base = np.empty((len(pts), 3))
    axis = np.empty((len(pts), 3))
    for c0 in range(0, len(pts), 256):
        P = pts[c0:c0 + 256]
        f = np.clip(np.einsum('psk,sk->ps', P[:, None, :] - A[None], AB)
                    / L2, 0.0, 1.0)
        Q = A[None] + AB[None] * f[..., None]
        i = np.argmin(np.sum((P[:, None, :] - Q) ** 2, axis=2), axis=1)
        base[c0:c0 + 256] = Q[np.arange(len(P)), i]
        axis[c0:c0 + 256] = AB[i]
    return base, _norm(axis)


def _noise_vec(pts, scale, seed):
    """Smooth pseudo-noise vector field (sums of sines), deterministic."""
    rng = np.random.default_rng((seed * 7907 + 11) & 0x7fffffff)
    p = pts / max(scale, 1e-6)
    out = np.zeros(pts.shape)
    for _o in range(3):
        W = rng.normal(size=(3, 3))
        ph = rng.uniform(0, 2 * math.pi, 3)
        out += np.sin(p @ W + ph)
    return out / 3.0


def _virtual_twigs(cfg, rng, holders, fan=False):
    """Invisible twigs for the leaves only (never in the wood). VIRTUAL:
    Count per holder, from random points along it (Start → tip); FAN: all
    from its tip, spread in a cone. Each leaves its holder at up to Angle,
    Length × the holder's length."""
    from mathutils import Vector
    ns = len(holders[0]["path"])
    per = max(1, int(cfg.virt_count))
    ang = float(cfg.virt_angle)
    out = []
    for tw in holders:
        P = np.array([tuple(p) for p, _r, _t in tw["path"]], dtype=float)
        seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
        L = float(seg.sum())
        if L < 1e-6:
            continue
        r_tip = float(tw["path"][-1][1])
        r_mid = float(tw["path"][len(P) // 2][1])
        for _j in range(per):
            u = 1.0 if fan else rng.uniform(
                max(0.0, min(0.95, tw.get("start", cfg.twig_start))), 1.0)
            x = u * (ns - 1)
            i0 = min(int(x), ns - 2)
            f = x - i0
            q = P[i0] + (P[i0 + 1] - P[i0]) * f
            t = _norm((P[i0 + 1] - P[i0])[None])[0]
            side = _norm(np.cross(t, rng.normal(size=3))[None])[0]
            a = rng.uniform(0.3, 1.0) * ang
            d = t * math.cos(a) + side * math.sin(a)
            ln = L * max(0.02, cfg.virt_length) * rng.uniform(0.7, 1.0)
            r0 = max(r_tip, r_mid * 0.5)
            path = [(Vector(tuple(q + d * ln * k / (ns - 1))),
                     r0 * (1 - k / (ns - 1)), k / (ns - 1))
                    for k in range(ns)]
            out.append({"path": path, "leaf": True, "start": 0.0,
                        "virtual": True})
    return out


def _branch_holders(cfg, unit, twigs):
    """Leaves on Branches: the outermost skeleton branches as extra
    leaf holders shaped like twigs (same point count), long ones split
    into twig-sized pieces."""
    from mathutils import Vector
    ns = (len(twigs[0]["path"]) if twigs
          else max(2, int(cfg.twig_segments)) + 1)
    if twigs:
        lens = [sum((twigs[i]["path"][k + 1][0] - twigs[i]["path"][k][0])
                    .length for k in range(ns - 1))
                for i in range(len(twigs))]
        piece = max(1e-3, float(np.mean(lens)))
    else:
        piece = 1.5 * unit
    out = []
    for bp in cfg.branch_paths:
        P = np.array([tuple(p) for p, _r in bp], dtype=float)
        Rr = np.array([r for _p, r in bp], dtype=float)
        if len(P) < 2:
            continue
        seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
        cum = np.concatenate(([0.0], np.cumsum(seg)))
        L = cum[-1]
        if L < 1e-6:
            continue
        k = max(1, int(round(L / piece)))
        for j in range(k):
            s0, s1 = L * j / k, L * (j + 1) / k
            ss = np.linspace(s0, s1, ns)
            pts = np.stack([np.interp(ss, cum, P[:, d]) for d in range(3)],
                           axis=1)
            rr = np.interp(ss, cum, Rr)
            out.append({"path": [(Vector(tuple(pts[i])), float(rr[i]),
                                  i / (ns - 1)) for i in range(ns)],
                        "leaf": True, "start": 0.0, "branch": True})
    return out


def _vec(p):
    from mathutils import Vector
    return p.copy() if isinstance(p, Vector) else Vector(tuple(p))


class _TwigDir:
    """The twig Direction weights, shaped like the leaf ones for
    _direction_mix (Branch = the parent branch's tangent)."""

    def __init__(self, cfg):
        self.dir_branch = cfg.twig_dir_branch
        self.dir_up = cfg.twig_dir_up
        self.dir_up_top = getattr(cfg, "twig_dir_up_top", 0.0)
        self.z_range = getattr(cfg, "z_range", None)
        self.dir_point = cfg.twig_dir_point
        self.guide_strength = cfg.twig_dir_curves
        self.guide_reach = cfg.guide_reach
        self.target = cfg.target

    def active(self, gsegs):
        return bool(self.dir_branch or self.dir_up or self.dir_up_top
                    or (self.dir_point and self.target is not None)
                    or (gsegs is not None and self.guide_strength > 0))


def _volume_islands(vol):
    """Island id of every volume triangle (T,). An island = the pieces of
    the volume that are connected or whose bounding boxes overlap (a
    canopy made of intersecting blobs is ONE island; a blob on the other
    side of the tree is another)."""
    tri = vol["tri"]
    lab = np.arange(len(vol["co"]))
    for _ in range(64):                       # min-label + pointer jumping
        new = lab.copy()
        np.minimum.at(new, tri.ravel(), np.repeat(lab[tri].min(axis=1), 3))
        new = new[new]
        if np.array_equal(new, lab):
            break
        lab = new
    comp = np.unique(lab[tri[:, 0]], return_inverse=True)[1]
    nc = int(comp.max()) + 1
    if nc < 2 or nc > 1500:
        return comp
    pts = np.stack((vol["a"], vol["b"], vol["c"]), axis=1)      # (T,3,3)
    lo = np.full((nc, 3), np.inf)
    hi = np.full((nc, 3), -np.inf)
    np.minimum.at(lo, comp, pts.min(axis=1))
    np.maximum.at(hi, comp, pts.max(axis=1))
    pad = 0.01 * float(np.linalg.norm(hi.max(axis=0) - lo.min(axis=0)))
    touch = np.all((lo[:, None] <= hi[None] + pad)
                   & (lo[None] <= hi[:, None] + pad), axis=2)
    isl = np.arange(nc)
    for _ in range(nc):
        new = np.where(touch, isl[None, :], nc).min(axis=1)
        new = new[new]
        if np.array_equal(new, isl):
            break
        isl = new
    return isl[comp]


def _plan_twigs(cfg, unit, segs, trunk_r, centers, trng, gsegs=None,
                islands=None):
    """Twigs from the branches to `centers`. Levels > 1: a twig forks on
    its way (`_fork_twigs`); only the last level carries leaves
    (tw["leaf"]). islands: the volume island of every centre."""
    lo, hi = cfg.attach_min * trunk_r, cfg.attach_max * trunk_r
    allowed = [s for s in segs
               if max(s[4], s[5]) >= lo and min(s[4], s[5]) <= hi] or segs
    levels = max(1, min(4, int(getattr(cfg, "twig_levels", 1))))
    if levels <= 1 or len(centers) < 2:
        twigs = _grow_twigs(cfg, unit, allowed, centers, trng, gsegs)
        for tw in twigs:
            tw["leaf"] = True
        return twigs
    return _fork_twigs(cfg, unit, allowed, np.asarray(centers, dtype=float),
                       trng, gsegs, levels, islands)


def _group_points(pts, m, trng):
    """Split pts (N,3) into about m compact groups (a few k-means steps).
    Returns the group index of every point."""
    n = len(pts)
    if m <= 1 or n <= 1:
        return np.zeros(n, dtype=np.int64)
    c = pts[trng.choice(n, min(m, n), replace=False)]
    grp = np.zeros(n, dtype=np.int64)
    for _ in range(5):
        grp = np.argmin(np.sum((pts[:, None, :] - c[None]) ** 2, axis=2),
                        axis=1)
        cnt = np.bincount(grp, minlength=len(c))
        sums = np.zeros_like(c)
        np.add.at(sums, grp, pts)
        ok = cnt > 0
        c = np.where(ok[:, None], sums / np.maximum(cnt, 1)[:, None], c)
    return grp


def _fork_twigs(cfg, unit, allowed, centers, trng, gsegs, levels, islands):
    """Forking twigs. Every target first gets the branch a plain (Levels
    1) twig would leave from. Targets on the same branch AND the same
    volume island are then grouped (`Split` per fork): ONE stem leaves
    that branch toward the group and stops part of the way (`Fork At`),
    where it splits into the twigs that go on to the targets. With 3
    levels the stem splits into stems first. A stem never serves two
    islands or two branches, so nothing reaches across the tree. A group
    of one target is a plain twig."""
    n = len(centers)
    split = max(2, int(getattr(cfg, "twig_split", 3)))
    fork = max(0.05, min(0.95, float(getattr(cfg, "twig_branch_from",
                                             0.5))))
    isl = (np.zeros(n, dtype=np.int64) if islands is None
           else np.asarray(islands, dtype=np.int64))
    seg_bid = np.array([s[0] for s in allowed], dtype=np.int64)
    home = seg_bid[_nearest_seg(allowed, centers)[0]]
    key = np.unique(np.stack((home, isl), axis=1), axis=0,
                    return_inverse=True)[1].reshape(-1)
    jobs = [(np.nonzero(key == b)[0], int(home[key == b][0]))
            for b in range(int(key.max()) + 1)]
    src = allowed
    pinned = False          # False: jobs name a branch id; True: a stem tip
    twigs = []
    for lv in range(levels, 0, -1):
        leaf_i, leaf_s = [], []
        cents, stem_s, members = [], [], []
        for idx, where in jobs:
            m = int(math.ceil(len(idx) / float(split ** (lv - 1)))) \
                if lv > 1 else 0
            if len(idx) < 2 or m < 1 or (pinned and m < 2):
                leaf_i.append(idx)
                leaf_s.append(np.full(len(idx), where, dtype=np.int64))
                continue
            grp = _group_points(centers[idx], m, trng)
            for g in np.unique(grp):
                sub = idx[grp == g]
                if len(sub) < 2:
                    leaf_i.append(sub)
                    leaf_s.append(np.full(1, where, dtype=np.int64))
                else:
                    cents.append(centers[sub].mean(axis=0))
                    stem_s.append(where)
                    members.append(sub)
        if leaf_i:
            li = np.concatenate(leaf_i)
            ls = np.concatenate(leaf_s)
            got = _grow_twigs(cfg, unit, src, centers[li], trng, gsegs,
                              **({"pin": ls} if pinned else
                                 {"only": (seg_bid, ls)}))
            for tw in got:
                tw["leaf"] = True
                tw["ci"] = int(li[tw["ci"]])
            twigs.extend(got)
        if not cents:
            break
        ss = np.array(stem_s, dtype=np.int64)
        frac = np.clip(fork * trng.uniform(0.85, 1.15, len(cents)),
                       0.05, 0.95)
        gain = np.maximum(1.25, np.array([len(mb) for mb in members],
                                         dtype=float) ** 0.4)
        stems = _grow_twigs(cfg, unit, src, np.array(cents), trng, gsegs,
                            stem=(frac, gain),
                            **({"pin": ss} if pinned else
                               {"only": (seg_bid, ss)}))
        jobs, tips = [], []
        for tw in stems:
            tw["leaf"] = False
            mb = members[tw["ci"]]
            tw["ci"] = -1
            (p0, r0, _t0), (p1, r1, _t1) = tw["path"][-2], tw["path"][-1]
            jobs.append((mb, len(tips)))
            tips.append((tw["parent_id"], tw["depth"], p0, p1, r0, r1))
        twigs.extend(stems)
        src, pinned = tips, True
    return twigs


def _attach_bias(cfg, centers):
    """The part of the twig Direction that is known before a twig has a
    start (Up, Toward Point), per target: (direction, strength) or None.
    With Up the twigs then start BELOW their targets, with Up negative
    above them (hanging twigs)."""
    acc = np.zeros((len(centers), 3))
    acc[:, 2] += cfg.twig_dir_up
    if cfg.twig_dir_point and cfg.target is not None:
        acc += _norm(np.asarray(cfg.target, dtype=float)[None]
                     - centers) * cfg.twig_dir_point
    w = np.sqrt(np.sum(acc * acc, axis=1))
    if not len(centers) or not (w > 1e-9).any():
        return None
    return acc / np.maximum(w, 1e-12)[:, None], np.minimum(1.0, w)


def _nearest_seg(allowed, centers, only=None, bias=None):
    """Nearest point on the segments for every centre: (segment index,
    0-1 along it). only = (key per segment, key per centre): a centre
    only sees the segments with its key. bias = (direction (N,3),
    strength (N,)): prefer a start from which the way to the centre runs
    along that direction (a start against it counts as up to 3x as
    far)."""
    A = np.array([tuple(s[2]) for s in allowed], dtype=float)
    AB = np.array([tuple(s[3]) for s in allowed], dtype=float) - A
    L2 = np.maximum(np.sum(AB * AB, axis=1), 1e-18)
    best_i = np.empty(len(centers), dtype=np.int64)
    best_f = np.empty(len(centers))
    for c0 in range(0, len(centers), 256):
        P = centers[c0:c0 + 256]
        f = np.clip(np.einsum('psk,sk->ps', P[:, None, :] - A[None], AB)
                    / L2, 0.0, 1.0)
        Q = A[None] + AB[None] * f[..., None]
        d = np.sum((P[:, None, :] - Q) ** 2, axis=2)
        if bias is not None:
            g, w = bias[0][c0:c0 + 256], bias[1][c0:c0 + 256]
            dn = np.sqrt(d)
            cos = np.einsum('psk,pk->ps', P[:, None, :] - Q, g) \
                / np.maximum(dn, 1e-12)
            d = (dn * (1.0 + w[:, None] * (1.0 - cos))) ** 2
        if only is not None:
            d = np.where(only[0][None, :] == only[1][c0:c0 + 256, None],
                         d, np.inf)
        i = np.argmin(d, axis=1)
        best_i[c0:c0 + 256] = i
        best_f[c0:c0 + 256] = f[np.arange(len(P)), i]
    return best_i, best_f


def _slide_back(allowed, A, B, best_i, best_f, reach, frac):
    """Move each attach point back down its branch, toward the base, by
    a random share (`frac`) of what the branch has below it, at most
    `reach` (m), staying on the allowed segments of that branch. The nearest
    point alone sent most twigs to the same few spots: where the allowed
    (thick enough) part of a branch ends, or a segment's end vertex."""
    seg_len = np.sqrt(np.sum((B - A) ** 2, axis=1))
    m = len(allowed)
    # Runs = consecutive segments of one branch that touch end to start.
    new_run = np.ones(m, dtype=bool)
    if m > 1:
        same = np.array([allowed[i][0] == allowed[i - 1][0]
                         for i in range(1, m)])
        touch = np.sum((A[1:] - B[:-1]) ** 2, axis=1) <= 1e-12
        new_run[1:] = ~(same & touch)
    G = np.concatenate(([0.0], np.cumsum(seg_len)[:-1]))
    run_id = np.cumsum(new_run) - 1
    run_start = G[new_run][run_id]
    here = G[best_i] + best_f * seg_len[best_i]
    # Never more than the branch has left below: clamping at its start
    # would only pile the twigs up there instead.
    pos = here - np.minimum(reach, (here - run_start[best_i]) * frac)
    pos = np.maximum(pos, run_start[best_i])
    j = np.searchsorted(G, pos, side='right') - 1
    j = np.clip(j, 0, m - 1)
    # Stay in the same run (zero-length segments can make j step back).
    j = np.maximum(j, np.searchsorted(G, run_start[best_i], side='left'))
    j = np.minimum(j, best_i)
    f = np.clip((pos - G[j]) / np.maximum(seg_len[j], 1e-12), 0.0, 1.0)
    return j.astype(np.int64), f


def _grow_twigs(cfg, unit, allowed, centers, trng, gsegs=None, r_scale=1.0,
                only=None, pin=None, stem=None):
    """One twig per centre, from the nearest point of the `allowed`
    segments. only: see _nearest_seg. pin: the segment index of every
    centre — the twig starts exactly at that segment's END (the tip of a
    forking stem). stem = (fraction, radius gain) per centre: a forking
    stem — it stops that fraction of the way and keeps most of its
    thickness for the twigs that continue from its tip."""
    A = np.array([tuple(s[2]) for s in allowed], dtype=float)
    B = np.array([tuple(s[3]) for s in allowed], dtype=float)
    RA = np.array([s[4] for s in allowed], dtype=float)
    RB = np.array([s[5] for s in allowed], dtype=float)
    AB = B - A
    L2 = np.maximum(np.sum(AB * AB, axis=1), 1e-18)
    if pin is not None:
        best_i = np.asarray(pin, dtype=np.int64)
        best_f = np.ones(len(centers))
    else:
        best_i, best_f = _nearest_seg(allowed, centers, only,
                                      _attach_bias(cfg, centers))
    side = np.stack((trng.uniform(-1, 1, len(centers)),
                     trng.uniform(-1, 1, len(centers)),
                     trng.uniform(-0.3, 1, len(centers))), axis=1)
    from mathutils import Vector
    n = len(centers)
    # Drawn after `side` so the old settings keep the old twigs.
    r_mul = 1.0 - cfg.twig_r_rand * trng.random(n)
    # A twig always reaches its target. (Length / Length Random used to
    # stop it short; the sliders are gone, the draw stays so the other
    # random values keep their order.)
    trng.random(n)
    len_mul = np.ones(n)
    spread = max(0.0, float(getattr(cfg, "twig_spread", 0.0)))
    if spread > 0.0 and n and pin is None:
        # Drawn only with Spread on, so Spread 0 keeps the old twigs.
        u = trng.random(n)
        q0 = A[best_i] + AB[best_i] * best_f[:, None]
        reach = np.sqrt(np.sum((centers - q0) ** 2, axis=1)) * 1.5 * spread
        best_i, best_f = _slide_back(allowed, A, B, best_i, best_f, reach,
                                     np.minimum(1.0, spread) * u)
    twigs = []
    twig_r = cfg.twig_radius * unit * r_scale
    wiggle = cfg.twig_wiggle * unit * min(1.0, r_scale)
    nseg = max(2, int(cfg.twig_segments))
    waves = max(1, int(cfg.twig_waves))
    tip = max(0.0, min(1.0, cfg.twig_tip))
    up = np.array((0.0, 0.0, 1.0))
    # Backbones (n, nseg+1, 3): straight to the (shortened) target, or
    # grown step by step and steered by the twig Direction mix.
    q_all = A[best_i] + AB[best_i] * best_f[:, None]
    d_all = (centers - q_all) * (np.maximum(0.02, len_mul) if stem is None
                                 else stem[0])[:, None]
    tt = np.linspace(0.0, 1.0, nseg + 1)
    back = q_all[:, None, :] + d_all[:, None, :] * tt[None, :, None]
    dcfg = _TwigDir(cfg)
    if dcfg.active(gsegs):
        # The Direction never moves a twig's END (its target): it bends
        # the way there. The twig leaves its branch along the mix and
        # curves back onto the target (a cubic Bezier).
        L_all = np.linalg.norm(d_all, axis=1)[:, None]
        end = q_all + d_all
        to_end = _norm(d_all)
        par_t = _norm(AB[best_i])
        par_t[np.sum(par_t * d_all, axis=1) < 0] *= -1   # outward
        t0 = t1 = to_end
        mix = _direction_mix(dcfg, unit, q_all, gsegs, None, par_t)
        if mix is not None:
            g, w = mix
            t0 = _norm(to_end * (1 - w[:, None]) + g * w[:, None])
        mix = _direction_mix(dcfg, unit, q_all + d_all * 0.5, gsegs, None,
                             par_t)
        if mix is not None:
            g, w = mix[0], mix[1] * 0.5
            t1 = _norm(to_end * (1 - w[:, None]) + g * w[:, None])
        p1 = q_all + t0 * L_all * 0.4
        p2 = end - t1 * L_all * 0.3
        u = tt[None, :, None]
        back = ((1 - u) ** 3 * q_all[:, None] + 3 * (1 - u) ** 2 * u
                * p1[:, None] + 3 * (1 - u) * u ** 2 * p2[:, None]
                + u ** 3 * end[:, None])
    # Every twig's path at once (a numpy 3-vector sum per path point in a
    # Python loop was most of the twig planning). Same arithmetic, in the
    # same order, as the loop it replaces.
    pr_all = RA[best_i] + (RB[best_i] - RA[best_i]) * best_f
    L_all = np.sqrt(np.sum(d_all * d_all, axis=1))
    # Sideways away from the parent branch (for Out).
    ax = AB[best_i] / np.sqrt(L2[best_i])[:, None]
    rad = d_all - ax * np.sum(d_all * ax, axis=1)[:, None]
    rn = np.sqrt(np.sum(rad * rad, axis=1))
    rad = np.where((rn > 1e-9)[:, None],
                   rad / np.maximum(rn, 1e-300)[:, None], 0.0)
    r0_all = twig_r * r_mul
    if stem is not None:
        r0_all = r0_all * stem[1]
    # A twig that continues from a stem's tip is nearly as thick as it.
    r0_all = np.where(pr_all > 0, np.minimum(
        r0_all, pr_all * (0.6 if pin is None else 0.85)), r0_all)
    ts = [i / nseg for i in range(nseg + 1)]
    w_side = np.array([math.sin(math.pi * waves * t) * 0.7 * wiggle
                       for t in ts])
    w_up = np.array([cfg.twig_arc * 0.5 * math.sin(math.pi * t)
                     - cfg.twig_droop * t * t for t in ts])
    t_a = np.array(ts)
    w_out = (L_all[:, None] * cfg.twig_out * 6.75 * t_a[None, :]
             * np.array([(1 - t) ** 2 for t in ts])[None, :])
    if stem is not None or pin is not None:
        # Forking twigs are short pieces: the wiggle (an absolute size)
        # would turn them into loops, so it is tied to their length.
        side = side * np.minimum(1.0, 0.2 * L_all / max(
            1e-9, 0.7 * wiggle))[:, None]
    w_up = w_up[None, :]
    droop_top = float(getattr(cfg, "twig_droop_top", 0.0))
    if droop_top != 0.0:
        # Droop at Top: added to Droop by the height of the twig's start.
        w_up = w_up - (droop_top * _height(cfg, q_all))[:, None] \
            * (t_a * t_a)[None, :]
    pts = (back + side[:, None, :] * w_side[None, :, None]
           + up[None, None, :] * (L_all[:, None] * w_up)[:, :, None]
           + rad[:, None, :] * w_out[:, :, None])
    radii = r0_all[:, None] * np.array(
        [_taper(t) * (1 - tip) + tip if stem is None else 1.0 - 0.25 * t
         for t in ts])[None, :]
    keep = (np.nonzero(L_all >= 1e-3 * unit)[0].tolist() if stem is None
            else list(range(n)))
    pts_l, radii_l = pts.tolist(), radii.tolist()
    si_l, pr_l, r0_l = best_i.tolist(), pr_all.tolist(), r0_all.tolist()
    for ci in keep:
        seg = allowed[si_l[ci]]
        twigs.append({"parent_id": seg[0], "depth": seg[1] + 1,
                      "path": [(Vector(p), r, t) for p, r, t
                               in zip(pts_l[ci], radii_l[ci], ts)],
                      "radius": r0_l[ci], "seg_a": _vec(seg[2]),
                      "seg_b": _vec(seg[3]), "parent_r": pr_l[ci],
                      "ci": ci})
    return twigs


# ============================================================================
# Debug views
# ============================================================================

def _debug_geometry(cfg, res):
    """(verts (V,3) array, edges (E,2) array, quads / faces list)."""
    cl, cd = res["clumps"], res["cards"]
    vparts, eparts, faces = [], [], []
    count = [0]

    def lines(a, b):
        if not len(a):
            return
        i0 = count[0]
        m = len(a)
        v = np.empty((m * 2, 3))
        v[0::2], v[1::2] = a, b
        vparts.append(v)
        eparts.append(i0 + np.arange(m * 2).reshape(-1, 2))
        count[0] += m * 2

    def quads(v):
        i0 = count[0]
        v = v.reshape(-1, 3)
        vparts.append(v)
        faces.extend((i0 + np.arange(len(v)).reshape(-1, 4)).tolist())
        count[0] += len(v)

    oct_v = np.array(((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
                      (0, 0, 1), (0, 0, -1)), dtype=float)
    oct_f = np.array(((0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4),
                      (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5)))

    def markers(pts, size):
        """A small solid diamond at every point."""
        if not len(pts):
            return
        i0 = count[0]
        m = len(pts)
        size = np.broadcast_to(np.asarray(size, dtype=float), (m,))
        vparts.append((pts[:, None, :] + oct_v[None] * size[:, None, None])
                      .reshape(-1, 3))
        faces.extend((i0 + (np.arange(m)[:, None, None] * 6 + oct_f[None]))
                     .reshape(-1, 3).tolist())
        count[0] += m * 6

    def add_clumps():
        tv, tf = hemisphere_template(cfg.hemisphere)
        for c in range(len(cl["scale"])):
            i0 = count[0]
            bump = _clump_noise(tv, np.full(len(tv), c), cfg.noise,
                                cfg.noise_scale)
            vparts.append(cl["center"][c] + cl["scale"][c] *
                          ((tv * bump[:, None]) @ cl["rot"][c].T))
            faces.extend(tuple(i0 + i for i in f) for f in tf)
            count[0] += len(tv)

    mode = cfg.debug
    if mode == 'CLUMP_POINTS':
        markers(cl["center"], np.maximum(0.08 * res["unit"],
                                         cl["scale"] * 0.08))
    elif mode == 'CLUMPS':
        add_clumps()
    elif mode == 'CARD_POINTS':
        if cfg.style == 'CLUMPS' and cfg.method != 'TWIGS':
            add_clumps()
        markers(cd["sample"], np.maximum(0.03 * res["unit"],
                                         cd["size"] * 0.06))
    elif mode == 'SPHERES':
        sp = (cd or {}).get("spheres")
        if sp is not None and len(sp[0]):
            tv, tf = hemisphere_template(-1.01, segments=16, rings=8)
            for c, r in zip(sp[0], sp[1]):
                i0 = count[0]
                vparts.append(c + tv * float(r))
                faces.extend(tuple(i0 + i for i in f) for f in tf)
                count[0] += len(tv)
    elif mode in ('CARDS_FLAT', 'NORMALS'):
        quads(cd["verts"])
        if mode == 'NORMALS':
            v = cd["verts"].reshape(-1, 3)
            nn = cd["normals"].reshape(-1, 3)
            sz = np.repeat(cd["size"], cd["verts"].shape[1] * 4)
            lines(v, v + nn * (0.3 * sz)[:, None])
    v = np.concatenate(vparts) if vparts else np.zeros((0, 3))
    e = np.concatenate(eparts) if eparts else np.zeros((0, 2), dtype=int)
    return v, e, faces


# ============================================================================
# Writing
# ============================================================================

def _clear(mesh):
    mesh.clear_geometry()
    for name in list(mesh.attributes.keys()):
        a = mesh.attributes.get(name)
        if a is not None and not name.startswith((".", "position")):
            try:
                mesh.attributes.remove(a)
            except RuntimeError:
                pass
    for uv in list(mesh.uv_layers):
        mesh.uv_layers.remove(uv)


def write_debug(mesh, result):
    """The debug step's geometry (overlay object, shown as wire on top of
    the real leaves)."""
    _clear(mesh)
    if result is not None and result["debug"] is not None:
        v, e, f = result["debug"]
        if len(v):
            mesh.from_pydata(v.tolist(), e.tolist(), f)
    mesh.update()


def write_leaves(mesh, result, cfg):
    """The cards (UVMap 0..1 per quad, card_id per face, Leaf=True,
    custom normals). Debug views go to write_debug's overlay instead."""
    _clear(mesh)
    cards = result["cards"]
    if cards is None or cards["n"] == 0:
        mesh.update()
        return
    V = cards["verts"]
    n, q = V.shape[0], V.shape[1]
    nf = n * q
    nv = nf * 4
    mesh.vertices.add(nv)
    mesh.vertices.foreach_set("co", V.reshape(-1).astype(np.float32))
    mesh.loops.add(nv)
    mesh.loops.foreach_set("vertex_index", np.arange(nv, dtype=np.int32))
    mesh.polygons.add(nf)
    mesh.polygons.foreach_set("loop_start",
                              np.arange(0, nv, 4, dtype=np.int32))
    mesh.polygons.foreach_set("loop_total", np.full(nf, 4, dtype=np.int32))
    mesh.update(calc_edges=True)
    layer = mesh.uv_layers.new(name="UVMap")
    layer.uv.foreach_set("vector", np.tile(
        np.array((0, 0, 1, 0, 1, 1, 0, 1), dtype=np.float32), nf))
    a = mesh.attributes.new("card_id", 'INT', 'FACE')
    a.data.foreach_set("value", np.repeat(np.arange(n, dtype=np.int32), q))
    a = mesh.attributes.new("Leaf", 'BOOLEAN', 'POINT')
    a.data.foreach_set("value", np.ones(nv, dtype=bool))
    # (.tolist(): far faster for Blender to read than a 2-D numpy array)
    mesh.normals_split_custom_set(cards["normals"].reshape(-1, 3).tolist())
    mesh.update()
