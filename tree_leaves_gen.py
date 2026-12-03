"""
Leaf generator — a Python port of the artist's BS_LeafGenerator geonode
(BS_TreeTemplate.blend), driven by a guide volume.

The guide volume (e.g. `Cube` + "⛰ Subdivide") says WHERE the leaves go.
It is hidden; this module fills it in steps that mirror the old geonode:

 1. CLUMP TEMPLATE — a UV sphere (32 × 16, radius 1) with every vertex
    below Z = Hemisphere deleted (0 = half dome, 0.64 = small cap,
    -1 = full sphere).
 2. CLUMPS — points scattered on the volume surface (Clump Density per
    m²). Each clump is the template aligned to the surface normal, scaled
    by Clump Scale × random(Size Min, Size Max), moved along the normal by
    random(Depth Min, Depth Max) and rotated by a random euler within
    ±Rotation Random (radians, local space).
 3. CARDS — points scattered on the clump surfaces (Card Density per
    10 m², the old /10). A card is 1–3 crossed 1 × 1 quads (Quads per
    Card): the 2nd turned Spread × 90° about X, the 3rd Spread × 90°
    about Y. Each card is aligned to the clump surface, scaled by Card
    Scale × random(Scale Min, Scale Max), moved along the normal by
    random(Depth Min, Depth Max), rotated within ±Rotation Random.
 4. NORMALS — every card vertex gets a custom normal mixing the quad's
    own normal with its clump's sphere normal (Smooth Normals; old
    SmoothFullBushNormals) → each clump shades as one soft hemisphere.
 5. TWIGS (Connect to Branches) — one twig per clump, from the nearest
    skeleton point whose radius is inside the Attach range (fraction of
    the trunk radius) to the clump CENTRE. Tapered with the old radius
    curve, wiggled with a bell-shaped random offset. Handed to
    tree_wood_gen as extra branches (real wood with the normal encoding).

Clumps and cards have separate seeds so either can be re-rolled alone.

Debug (leaf_debug) writes an intermediate step into the leaves object
instead of the cards: CLUMP_POINTS (surface point + normal tick + line to
the offset clump centre), CLUMPS (the hemispheres), CARD_POINTS (clumps +
card sample ticks), CARDS_FLAT (cards, plain normals), NORMALS (cards +
a tick along every custom normal).

Everything is in the TREE's local space; the leaves object is parented to
the tree (origin = tree origin, which the Leaves UV geonode's RELATIVE
sampling needs).
"""

import math
import random
from bisect import bisect_left

from mathutils import Euler, Matrix, Vector
from mathutils.geometry import intersect_point_line

LEAVES_OF_KEY = "arantools_leaves_of"     # on the generated leaves object
VOLUME_OF_KEY = "arantools_volume_of"     # on the guide volume
MAX_CLUMPS = 2000
MAX_CARDS = 60000

# Old geonode radius curve along a connector twig (Float Curve node).
_TWIG_TAPER = ((0.0, 1.0), (0.218, 0.562), (0.555, 0.437),
               (0.845, 0.262), (1.0, 0.0))
_TWIG_SEGMENTS = 8


class LeafSettings:
    _MAP = {
        "clump_seed": ("leaf_clump_seed", 89),
        "clump_density": ("leaf_clump_density", 0.031),
        "clump_scale": ("leaf_clump_scale", 2.414),
        "hemisphere": ("leaf_hemisphere_cut", 0.636),
        "clump_size_min": ("leaf_clump_size_min", 0.871),
        "clump_size_max": ("leaf_clump_size_max", 1.0),
        "clump_depth_min": ("leaf_clump_depth_min", -3.511),
        "clump_depth_max": ("leaf_clump_depth_max", 0.19),
        "clump_rot": ("leaf_clump_rot_random", 0.486),
        "card_seed": ("leaf_card_seed", 89),
        "card_density": ("leaf_card_density", 5.812),
        "card_scale": ("leaf_card_scale", 2.556),
        "card_scale_min": ("leaf_card_scale_min", 1.012),
        "card_scale_max": ("leaf_card_scale_max", 1.0),
        "card_depth_min": ("leaf_card_depth_min", -1.134),
        "card_depth_max": ("leaf_card_depth_max", 0.154),
        "card_rot": ("leaf_card_rot_random", 0.673),
        "quads": ("leaf_quads_per_card", 3),
        "spread": ("leaf_card_spread", 1.0),
        "smooth": ("leaf_smooth_normals", 0.973),
        "connect": ("leaf_connect", True),
        "twig_radius": ("leaf_twig_radius", 0.05),
        "twig_wiggle": ("leaf_twig_wiggle", 0.5),
        "attach_min": ("leaf_attach_min", 0.15),
        "attach_max": ("leaf_attach_max", 0.8),
        "debug": ("leaf_debug", 'FINAL'),
    }

    def __init__(self, props, **over):
        for attr, (prop, default) in self._MAP.items():
            setattr(self, attr, getattr(props, prop, default))
        for k, v in over.items():
            setattr(self, k, v)


SIGNATURE_PROPS = tuple(p for p, _d in LeafSettings._MAP.values())


# ============================================================================
# Helpers
# ============================================================================

def _perp(n):
    a = Vector((0, 0, 1)) if abs(n.z) < 0.9 else Vector((1, 0, 0))
    t = a - n * a.dot(n)
    return t.normalized()


def _frame(n):
    """3x3 rotation whose Z = n (like Distribute Points on Faces)."""
    z = n.normalized()
    x = _perp(z)
    y = z.cross(x)
    return Matrix((x, y, z)).transposed()


def _rand_euler(rng, amount):
    return Euler((rng.uniform(-amount, amount), rng.uniform(-amount, amount),
                  rng.uniform(-amount, amount))).to_matrix()


def _area_sampler(tris):
    cum, total = [], 0.0
    for t in tris:
        total += t[-1]
        cum.append(total)
    return cum, total


def _pick(rng, tris, cum, total):
    k = min(bisect_left(cum, rng.uniform(0.0, total)), len(tris) - 1)
    a, b, c = tris[k][0], tris[k][1], tris[k][2]
    r1, r2 = rng.random(), rng.random()
    if r1 + r2 > 1:
        r1, r2 = 1 - r1, 1 - r2
    return k, a + (b - a) * r1 + (c - a) * r2


def _volume_tris(tree, volume, depsgraph):
    ev = volume.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        me.calc_loop_triangles()
        to_tree = tree.matrix_world.inverted() @ volume.matrix_world
        nmat = to_tree.to_3x3().inverted().transposed()
        co = [to_tree @ v.co for v in me.vertices]
        tris = []
        for lt in me.loop_triangles:
            a, b, c = (co[i] for i in lt.vertices)
            area = (b - a).cross(c - a).length * 0.5
            if area > 1e-12:
                tris.append((a, b, c, (nmat @ lt.normal).normalized(), area))
    finally:
        ev.to_mesh_clear()
    return tris


def hemisphere_template(cut, segments=32, rings=16):
    """Unit UV sphere with every vertex below Z = cut deleted (faces using
    a deleted vertex go too). Returns (verts, faces)."""
    verts = [Vector((0, 0, 1))]
    for r in range(1, rings):
        phi = math.pi * r / rings
        z, s = math.cos(phi), math.sin(phi)
        for k in range(segments):
            th = 2 * math.pi * k / segments
            verts.append(Vector((s * math.cos(th), s * math.sin(th), z)))
    verts.append(Vector((0, 0, -1)))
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
    keep = [v.z >= cut - 1e-6 for v in verts]
    remap, out_v = {}, []
    for i, v in enumerate(verts):
        if keep[i]:
            remap[i] = len(out_v)
            out_v.append(v)
    out_f = [tuple(remap[i] for i in f) for f in faces
             if all(keep[i] for i in f)]
    return out_v, out_f


def _taper(t):
    for (x0, y0), (x1, y1) in zip(_TWIG_TAPER, _TWIG_TAPER[1:]):
        if t <= x1:
            f = 0 if x1 == x0 else (t - x0) / (x1 - x0)
            return y0 + (y1 - y0) * f
    return 0.0


# ============================================================================
# Planner
# ============================================================================

def plan(tree, volume, segs, trunk_r, cfg, depsgraph):
    """Run every step. Returns a dict with clumps, cards, twigs and the
    debug geometry for cfg.debug."""
    out = {"clumps": [], "cards": [], "twigs": [], "debug": None,
           "n_clumps": 0, "n_cards": 0}
    tris = _volume_tris(tree, volume, depsgraph)
    if not tris:
        return out
    cum, total = _area_sampler(tris)

    # ── 1 + 2: clumps ─────────────────────────────────────────────────
    tv, tf = hemisphere_template(cfg.hemisphere)
    rng = random.Random(cfg.clump_seed)
    n_clumps = min(MAX_CLUMPS, int(round(cfg.clump_density * total)))
    clumps = []
    for _ in range(n_clumps):
        k, p = _pick(rng, tris, cum, total)
        n = tris[k][3]
        R0 = _frame(n)
        s = cfg.clump_scale * rng.uniform(cfg.clump_size_min,
                                          cfg.clump_size_max)
        depth = rng.uniform(cfg.clump_depth_min, cfg.clump_depth_max)
        rot = R0 @ _rand_euler(rng, cfg.clump_rot)
        center = p + n * depth
        clumps.append({"surface": p, "normal": n, "center": center,
                       "rot": rot, "scale": s})
    out["clumps"] = clumps
    out["n_clumps"] = len(clumps)

    # Realized clump triangles (for card sampling) per clump.
    ctris = []
    for ci, c in enumerate(clumps):
        M = c["rot"] * c["scale"]
        wv = [c["center"] + M @ v for v in tv]
        for f in tf:
            for j in range(1, len(f) - 1):
                a, b, d = wv[f[0]], wv[f[j]], wv[f[j + 1]]
                area = (b - a).cross(d - a).length * 0.5
                if area > 1e-12:
                    ctris.append((a, b, d, ci, area))
        c["verts"] = wv

    # ── 3 + 4: cards ──────────────────────────────────────────────────
    cards = []
    if ctris:
        ccum, ctotal = _area_sampler(ctris)
        crng = random.Random(cfg.card_seed * 7919 + 13)
        n_cards = min(MAX_CARDS,
                      int(round(cfg.card_density / 10.0 * ctotal)))
        quad_rots = [Matrix.Identity(3)]
        if cfg.quads > 1:
            quad_rots.append(Euler((math.pi / 2 * cfg.spread, 0, 0))
                             .to_matrix())
        if cfg.quads > 2:
            quad_rots.append(Euler((0, math.pi / 2 * cfg.spread, 0))
                             .to_matrix())
        corners = (Vector((-0.5, -0.5, 0)), Vector((0.5, -0.5, 0)),
                   Vector((0.5, 0.5, 0)), Vector((-0.5, 0.5, 0)))
        for _ in range(n_cards):
            k, p = _pick(crng, ctris, ccum, ctotal)
            ci = ctris[k][3]
            c = clumps[ci]
            n = (p - c["center"])
            n = n.normalized() if n.length_squared > 1e-12 else c["normal"]
            R0 = _frame(n)
            s = cfg.card_scale * crng.uniform(cfg.card_scale_min,
                                              cfg.card_scale_max)
            depth = crng.uniform(cfg.card_depth_min, cfg.card_depth_max)
            R = R0 @ _rand_euler(crng, cfg.card_rot)
            pos = p + n * depth
            quads = []
            for qr in quad_rots:
                M = R @ qr
                vs = [pos + (M @ v) * s for v in corners]
                fn = (M @ Vector((0, 0, 1))).normalized()
                quads.append((vs, fn))
            cards.append({"pos": pos, "sample": p, "normal": n,
                          "clump": ci, "quads": quads, "size": s})
    out["cards"] = cards
    out["n_cards"] = len(cards)

    # ── 5: twigs to the clump centres ─────────────────────────────────
    twigs = []
    if cfg.connect and segs:
        lo, hi = cfg.attach_min * trunk_r, cfg.attach_max * trunk_r
        allowed = [s for s in segs
                   if max(s[4], s[5]) >= lo and min(s[4], s[5]) <= hi]
        trng = random.Random(cfg.clump_seed * 31 + 7)
        for c in clumps:
            target = c["center"]
            best = None
            for bid, depth, a, b, ra, rb in (allowed or segs):
                q, f = intersect_point_line(target, a, b)
                f = max(0.0, min(1.0, f))
                q = a.lerp(b, f)
                d = (target - q).length_squared
                if best is None or d < best[0]:
                    best = (d, bid, depth, q, a, b, ra + (rb - ra) * f)
            _, bid, depth, q, a, b, pr = best
            L = (target - q).length
            if L < 1e-3:
                continue
            r0 = min(cfg.twig_radius, pr * 0.6) if pr > 0 else cfg.twig_radius
            side = Vector((trng.uniform(-1, 1), trng.uniform(-1, 1),
                           trng.uniform(-0.3, 1)))
            path = []
            for i in range(_TWIG_SEGMENTS + 1):
                t = i / _TWIG_SEGMENTS
                bell = math.sin(math.pi * t) * 0.7
                pos = q.lerp(target, t) + side * (bell * cfg.twig_wiggle)
                path.append((pos, r0 * _taper(t), t))
            twigs.append({"parent_id": bid, "depth": depth + 1,
                          "path": path, "radius": r0,
                          "seg_a": a, "seg_b": b, "parent_r": pr})
    out["twigs"] = twigs

    # ── Debug geometry ────────────────────────────────────────────────
    if cfg.debug != 'FINAL':
        out["debug"] = _debug_geometry(cfg.debug, clumps, tf, cards, cfg)
    return out


def card_normals(card, clumps, smooth):
    """Per corner custom normals of one card: mix(quad normal, clump
    sphere normal at the corner, smooth)."""
    c = clumps[card["clump"]]
    res = []
    for vs, fn in card["quads"]:
        for v in vs:
            sn = v - c["center"]
            sn = sn.normalized() if sn.length_squared > 1e-12 else fn
            res.append(fn.lerp(sn, smooth).normalized())
    return res


def _debug_geometry(mode, clumps, tf, cards, cfg):
    verts, edges, faces = [], [], []

    def line(a, b):
        i = len(verts)
        verts.extend((a, b))
        edges.append((i, i + 1))

    def add_clumps():
        for c in clumps:
            base = len(verts)
            verts.extend(c["verts"])
            faces.extend(tuple(base + i for i in f) for f in tf)

    if mode == 'CLUMP_POINTS':
        for c in clumps:
            tick = max(0.3, c["scale"] * 0.3)
            line(c["surface"], c["surface"] + c["normal"] * tick)
            line(c["surface"], c["center"])
    elif mode == 'CLUMPS':
        add_clumps()
    elif mode == 'CARD_POINTS':
        add_clumps()
        for cd in cards:
            line(cd["sample"], cd["sample"] + cd["normal"] * 0.4 * cd["size"])
    elif mode in ('CARDS_FLAT', 'NORMALS'):
        for cd in cards:
            for vs, _fn in cd["quads"]:
                i = len(verts)
                verts.extend(vs)
                faces.append((i, i + 1, i + 2, i + 3))
        if mode == 'NORMALS':
            for cd in cards:
                ns = card_normals(cd, clumps, cfg.smooth)
                k = 0
                for vs, _fn in cd["quads"]:
                    for v in vs:
                        line(v, v + ns[k] * 0.3 * cd["size"])
                        k += 1
    return verts, edges, faces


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


def write_leaves(mesh, result, cfg):
    """FINAL: cards (UVMap 0..1 per quad, card_id per face, Leaf=True,
    custom normals). Debug modes: the step's geometry."""
    _clear(mesh)
    if result["debug"] is not None:
        v, e, f = result["debug"]
        if v:
            mesh.from_pydata([tuple(x) for x in v], e, f)
        mesh.update()
        return
    cards = result["cards"]
    if not cards:
        mesh.update()
        return
    verts, faces, card_id = [], [], []
    for ci, cd in enumerate(cards):
        for vs, _fn in cd["quads"]:
            i = len(verts)
            verts.extend(tuple(x) for x in vs)
            faces.append((i, i + 1, i + 2, i + 3))
            card_id.append(ci)
    mesh.from_pydata(verts, [], faces)
    layer = mesh.uv_layers.new(name="UVMap")
    layer.uv.foreach_set("vector", [0, 0, 1, 0, 1, 1, 0, 1] * len(faces))
    a = mesh.attributes.new("card_id", 'INT', 'FACE')
    a.data.foreach_set("value", card_id)
    a = mesh.attributes.new("Leaf", 'BOOLEAN', 'POINT')
    a.data.foreach_set("value", [True] * len(verts))
    normals = []
    for cd in cards:
        normals += card_normals(cd, result["clumps"], cfg.smooth)
    mesh.normals_split_custom_set(normals)
    mesh.update()
