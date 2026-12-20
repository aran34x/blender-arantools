"""
AranTools — Feather "Fix Overlaps"
==================================
Mesh-based relaxation of the generated feather cards so feathers stop going through each other
(especially toward the tips) and out of collision meshes, while staying as close as possible to
the generated shape. The guide (vertices, attributes, parameters) is never touched: the result is
written to a shape key on the generated mesh, which `feather_cards` keeps across regeneration.

Two methods:

Layer (experimental, exact and repeatable): every generated point may only slide along its own card's
normal (in / out of the coat), never sideways, so cards keep their outline and just bend over or
under each other. Each pass collects the places where a feather is on the wrong side of a
neighbour (or too close) and finds the smallest set of slides that fixes them all — roots resist,
tips give way, the slide is spread along the card so it bends smoothly — then checks again, until
nothing crosses. No momentum, no shape springs, no randomness.

Simulate (default) — position based, per iteration:
  1. Optional momentum ("wiggle") from the previous step.
  2. Shape retention: every vertex is pulled back toward its rest position; strength fades from
     root (stiff) to tip (free) — and the base can be pinned outright.
  3. Displacement smoothing along card edges, so feathers bend as a whole instead of crumpling.
  4. Edge-length constraints (cards don't stretch).
  5. Feather-vs-feather contacts: every vertex near another card is pushed to the side of that card
     where it belongs, keeping a minimum gap. "Where it belongs" comes from one stacking order of
     all feathers, read once from where they overlap near their ROOTS (so tips that went through a
     neighbour are pushed back) — a single order, so no stack of feathers can ask for "A over B
     over C over A", which can never be satisfied and makes the cards fight forever.
  6. Collision meshes (a collection): vertices are pushed out along the surface normal.
  7. Pins and max-offset clamp.
Contacts are found with a vectorised uniform-grid broad phase and solved with vectorised
point-triangle tests — no per-vertex Python loops — and the work is split into time-boxed chunks
so Blender stays responsive while it runs.
"""

import time

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, PropertyGroup
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import feather_cards as fc


# Live run state per guide object name (read by the panel for the progress bar)
_RUNS = {}


def _tag_redraw_all():
    wm = bpy.context.window_manager
    for win in wm.windows if wm else []:
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES'}:
                area.tag_redraw()


# ============================================================================
# Settings
# ============================================================================

class ARANTOOLS_PG_FixOverlaps(PropertyGroup):
    method: EnumProperty(
        name="Method",
        items=(
            ('WIGGLE', "Simulate", "Physics-like relaxation with shape springs; set Wiggle to 0 for no momentum"),
            ('LAYER', "Layer", "Experimental. Exact and repeatable: points only slide in / out along their own "
                               "card, by the least needed so the cards stack instead of crossing"),
        ),
        default='WIGGLE',
    )
    layer_seed: IntProperty(
        name="Tie Seed", default=0, min=0,
        description="Which feather goes on top is whichever already is over most of the area where the two "
                    "overlap. Only an exact tie (e.g. a feather and its mirror copy on the centre line) is a "
                    "coin flip — change the seed to flip those",
    )
    layer_value: IntProperty(
        name="Layer", default=1, min=0, soft_max=50,
        description="Layer to give the picked feathers: higher goes on top. 0 = Auto (whichever is already "
                    "on top over most of the overlap). Two feathers on the same layer: a coin flip (Tie Seed)",
    )
    show_layers: BoolProperty(
        name="Show Layers", default=True,
        description="Show each feather's layer number in Feather Select",
    )
    order_top_first: BoolProperty(
        name="First Click on Top", default=False,
        description="Layer by Clicks: the first feather clicked goes on top (off: the first one goes at the bottom)",
    )
    layer_passes: IntProperty(
        name="Passes", default=24, min=1, max=200,
        description="Check / fix rounds (stops as soon as nothing crosses)",
    )
    # ── Shape retention ──
    pin_base: BoolProperty(
        name="Pin Base", default=False,
        description="Feather bases don't move at all. Off by default: neighbours whose bases already cross "
                    "can then be separated too (Root Stiffness still keeps the bases within millimetres)",
    )
    pin_length: FloatProperty(
        name="Pinned Length", default=0.15, min=0.0, max=1.0, subtype='FACTOR',
        description="Fraction of each feather, from the root, that stays pinned",
    )
    root_stiffness: FloatProperty(
        name="Root Stiffness", default=0.35, min=0.0, max=1.0, subtype='FACTOR',
        description="How strongly points near the root are pulled back to the original shape each step",
    )
    tip_stiffness: FloatProperty(
        name="Tip Stiffness", default=0.02, min=0.0, max=1.0, subtype='FACTOR',
        description="How strongly points at the tip are pulled back to the original shape each step",
    )
    stiffness_falloff: FloatProperty(
        name="Falloff", default=1.5, min=0.1, max=8.0,
        description="Root -> tip stiffness curve (higher = stiffness drops off sooner, freer tips)",
    )
    smoothing: FloatProperty(
        name="Bend Smoothing", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        description="Spread each correction along the card so feathers bend smoothly instead of denting",
    )
    edge_stiffness: FloatProperty(
        name="Edge Stiffness", default=0.8, min=0.0, max=1.0, subtype='FACTOR',
        description="How strictly card edges keep their length (prevents stretching)",
    )
    edge_iterations: IntProperty(
        name="Edge Passes", default=2, min=0, max=10,
        description="Edge-length passes per iteration (more = stiffer cards, slower)",
    )
    max_offset_rel: FloatProperty(
        name="Max Offset", default=0.6, min=0.0, soft_max=2.0,
        description="No point moves further than this from its original position, in feather lengths "
                    "(0 = unlimited)",
    )

    # ── Feather contacts ──
    gap_rel: FloatProperty(
        name="Gap", default=0.01, min=0.0, soft_max=0.1, precision=3,
        description="Minimum distance kept between feathers, in feather lengths",
    )
    search_rel: FloatProperty(
        name="Search Distance", default=0.1, min=0.001, soft_max=1.0, precision=3,
        description="How far to look for nearby feathers each step, in feather lengths. Cards that cross "
                    "each other are always found exactly, however deep — this only covers near-misses "
                    "(larger = slower)",
    )
    collision_strength: FloatProperty(
        name="Push Strength", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Fraction of each overlap resolved per iteration (lower = softer, more iterations needed)",
    )

    # ── Collision meshes ──
    use_collision: BoolProperty(
        name="Collision", default=True,
        description="Push feather tips out of the collision meshes: the chosen collection, or the Rig tab's "
                    "Body / the Surface mesh when no collection is set. Bases may stay inside",
    )
    collision_collection: PointerProperty(
        name="Collision Collection", type=bpy.types.Collection,
        description="Meshes the feather tips must stay outside of (normals pointing outward). "
                    "Empty = the Rig tab's Body, else the Surface / Projection mesh",
    )
    collision_start: FloatProperty(
        name="Collide From", default=0.25, min=0.0, max=1.0, subtype='FACTOR',
        description="How far along each feather (0 = base, 1 = tip) collision starts; it fades in over the "
                    "next quarter. Bases are expected to sit in the body",
    )
    collision_gap_rel: FloatProperty(
        name="Collision Gap", default=0.005, min=0.0, soft_max=0.1, precision=3,
        description="Minimum distance kept from collision meshes, in feather lengths",
    )

    # ── Solver ──
    iterations: IntProperty(
        name="Iterations", default=120, min=1, soft_max=2000,
        description="Simulation steps",
    )
    momentum: FloatProperty(
        name="Wiggle", default=0.3, min=0.0, max=0.95, subtype='FACTOR',
        description="Carry-over of movement between steps (physics-like wiggle; 0 = pure relaxation)",
    )
    tolerance_rel: FloatProperty(
        name="Stop When Settled", default=0.0002, min=0.0, soft_max=0.01, precision=5,
        description="Stop early once nothing overlaps and no point moves more than this per step, "
                    "in feather lengths (0 = never)",
    )
    cleanup_passes: IntProperty(
        name="Cleanup Passes", default=80, min=0, max=500,
        description="Extra passes at the end that keep pushing until no two cards intersect "
                    "(stops early as soon as none do)",
    )
    full_scan_every: IntProperty(
        name="Contact Scan Every", default=5, min=1, max=50,
        description=(
            "Search for new contacts every N iterations (the slow part); in between, known contacts are "
            "solved at full speed. Higher = faster, but fast-moving tips may slip through"
        ),
    )
    time_budget_ms: IntProperty(
        name="Time Slice (ms)", default=40, min=5, max=500,
        description="Work per UI tick. Lower keeps Blender smoother, higher finishes sooner",
    )
    live_every: IntProperty(
        name="Live Update Every", default=1, min=1, max=100,
        description="Show the result in the viewport every N iterations",
    )
    start_from_current: BoolProperty(
        name="Continue From Current Result", default=False,
        description="Start from the existing Fix Overlaps shape key instead of the original shape",
    )
    shape_key_name: StringProperty(
        name="Shape Key", default="Fix Overlaps",
        description="Shape key on the generated mesh that receives the result",
    )
    show_settings: BoolProperty(name="Settings", default=False)


def get_settings(guide_obj):
    return guide_obj.arantools_fix_overlaps


# ============================================================================
# Simulation
# ============================================================================

def _card_layout(guide_obj, out_obj):
    """Per-vertex card id, per-polygon card id and per-vertex root->tip t, for the generated mesh."""
    obj_cache = fc._RUNTIME_CACHE.get(guide_obj.name)
    if obj_cache is None or obj_cache.get("vert_t") is None or obj_cache.get("chain_ranges") is None:
        fc.regenerate_feather_object(guide_obj)
        obj_cache = fc._RUNTIME_CACHE.get(guide_obj.name)
    ranges = list(obj_cache.get("chain_ranges") or []) + list(obj_cache.get("mirror_ranges") or [])
    n_v = len(out_obj.data.vertices)
    n_p = len(out_obj.data.polygons)
    vert_card = np.full(n_v, -1, dtype=np.int32)
    poly_card = np.full(n_p, -1, dtype=np.int32)
    for card_id, (_, v0, v1, p0, p1, _, _) in enumerate(ranges):
        vert_card[v0:min(v1, n_v)] = card_id
        poly_card[p0:min(p1, n_p)] = card_id
    vert_t = obj_cache["vert_t"]
    if len(vert_t) != n_v or (vert_card < 0).any():
        raise RuntimeError("Generated mesh is out of date — regenerate the feathers and try again.")
    card_chain = np.array([rng[0] for rng in ranges], dtype=np.int64)
    return vert_card, poly_card, np.asarray(vert_t, dtype=np.float64), len(ranges), obj_cache.get("gen_id"), card_chain


def _hidden_points(guide_obj, out_obj, vert_card, card_chain):
    """Generated points that must not move: hidden on the generated mesh, or belonging to a feather
    whose guide spline is hidden (isolated / H in Feather Mode). They still block other feathers."""
    hidden = np.zeros(len(vert_card), dtype=bool)
    out_hide = np.zeros(len(out_obj.data.vertices), dtype=bool)
    out_obj.data.vertices.foreach_get("hide", out_hide)
    hidden |= out_hide

    if guide_obj.mode == 'EDIT':
        import bmesh
        bm = bmesh.from_edit_mesh(guide_obj.data)
        g_hide = np.array([v.hide for v in bm.verts], dtype=bool)
    else:
        g_hide = np.zeros(len(guide_obj.data.vertices), dtype=bool)
        guide_obj.data.vertices.foreach_get("hide", g_hide)
    if g_hide.any():
        chains = fc._get_guide_chains_fast(guide_obj)
        chain_hidden = np.array([bool(g_hide[list(vc)].any()) if vc else False for vc, _ in chains], dtype=bool)
        card_hidden = chain_hidden[np.clip(card_chain, 0, len(chain_hidden) - 1)]
        hidden |= card_hidden[vert_card]
    return hidden


def _collision_geometry(settings, out_obj, depsgraph, guide_obj=None):
    """Triangles of every collision mesh, in the generated mesh's local space, at REST (the feathers
    are solved at rest): the collision collection, or the body when no collection is set.

    Returns `(verts (V, 3), tris (T, 3))` or None.
    """
    if not settings.use_collision:
        return None
    coll = settings.collision_collection
    if coll is not None:
        objs = list(coll.all_objects)
    else:
        body = _body_object(guide_obj) if guide_obj is not None else None
        objs = [body] if body is not None else []
    to_local = out_obj.matrix_world.inverted_safe()
    verts, tris = [], []
    for obj in objs:
        if obj.type != 'MESH' or obj == out_obj:
            continue
        fprops = getattr(obj, "arantools_feather", None)
        if fprops is not None and (fprops.is_feather_guide or fprops.is_feather_output):
            continue
        # A rigged mesh is taken undeformed (its rest pose, like the feathers); others as evaluated
        posed = any(m.type == 'ARMATURE' and m.show_viewport for m in obj.modifiers)
        obj_eval = None if posed else obj.evaluated_get(depsgraph)
        mesh = obj.data if posed else obj_eval.to_mesh()
        try:
            mesh.calc_loop_triangles()
            xf = to_local @ obj.matrix_world
            ofs = len(verts)
            verts.extend((xf @ v.co)[:] for v in mesh.vertices)
            tris.extend((ofs + a, ofs + b, ofs + c) for a, b, c in (lt.vertices for lt in mesh.loop_triangles))
        finally:
            if obj_eval is not None:
                obj_eval.to_mesh_clear()
    if not tris:
        return None
    return np.asarray(verts, dtype=np.float64), np.asarray(tris, dtype=np.int64)


def _scatter_add(idx, vals, n):
    """`np.add.at(out, idx, vals)` for (k, 3) vectors, via bincount (many times faster)."""
    return np.stack([np.bincount(idx, weights=vals[:, k], minlength=n) for k in range(3)], axis=1)


def _projects_inside(p, a, b, c, tol=0.02):
    """Whether each point's projection onto its triangle's plane lands inside the triangle."""
    e1, e2, q = b - a, c - a, p - a
    nrm = np.cross(e1, e2)
    ln = np.maximum(np.linalg.norm(nrm, axis=1), 1e-14)
    q = q - nrm * (np.einsum('ij,ij->i', q, nrm) / (ln * ln))[:, None]
    d00, d01, d11 = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    d20, d21 = (q * e1).sum(1), (q * e2).sum(1)
    den = d00 * d11 - d01 * d01
    ok = np.abs(den) > 1e-24
    den = np.where(ok, den, 1.0)
    bv = (d11 * d20 - d01 * d21) / den
    bw = (d00 * d21 - d01 * d20) / den
    return ok & (bv >= -tol) & (bw >= -tol) & (1.0 - bv - bw >= -tol)


def _body_object(guide_obj):
    """The body the feathers grow from: the Rig tab's Body, else the Surface / Projection mesh."""
    rs = getattr(guide_obj, "arantools_feather_rig", None)
    for obj in (getattr(rs, "body", None), guide_obj.arantools_feather.surface_object):
        if obj is not None and obj.type == 'MESH' and len(obj.data.polygons):
            return obj
    return None


def _card_up_sign(guide_obj, out_obj, cards, card_normal, rest, t, pair_a, pair_b):
    """±1 per card: the sign that turns the card's average normal OUTWARD, away from the body.

    Neighbouring cards are first oriented to agree with each other (through the most parallel
    neighbours first, so a fan of tilted wing feathers stays one consistent stack). Only neighbours
    facing the same way are linked: cards facing opposite ways (e.g. upright crest feathers back to
    back on the mirror line) are two sides, not one stack. Then each group of
    connected cards takes the side its cards vote for: the body's rest surface under each feather's
    base (cards lying flat on the body vote strongest — on a wing's arm tube the surface normal
    points every which way), or the feathers' Up attribute when there's no body (Rig tab Body or
    Surface mesh). `pair_a` / `pair_b`: neighbouring cards. `rest` / `t` per generated vertex."""
    n_c = len(cards)
    nu = card_normal / np.maximum(np.linalg.norm(card_normal, axis=1), 1e-14)[:, None]
    vote = _card_up_sign_from_attr(guide_obj, out_obj, cards, card_normal) * 0.02
    body = _body_object(guide_obj)
    if body is not None:
        me = body.data
        co = np.empty(len(me.vertices) * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)   # undeformed: rest pose
        xf = np.array(out_obj.matrix_world.inverted_safe() @ body.matrix_world)
        verts = co.reshape(-1, 3) @ xf[:3, :3].T + xf[:3, 3]
        bvh = BVHTree.FromPolygons(verts.tolist(), [p.vertices[:] for p in me.polygons])
        for i, ((_, v0, v1, *_), _m) in enumerate(cards):
            tt = t[v0:v1]
            acc = np.zeros(3)
            for p in rest[v0:v1][tt <= tt.min() + 0.35]:
                hit = bvh.find_nearest(p)
                if hit[1] is not None:
                    acc += np.array(hit[1][:])
            ln = np.linalg.norm(acc)
            if ln > 1e-12:
                dot = float(nu[i] @ acc) / ln
                vote[i] += dot * abs(dot)   # flat on the body: strong; standing off it: ~nothing

    # Orient neighbours consistently: maximum spanning forest on n_a . n_b (Prim)
    import heapq
    adj = [dict() for _ in range(n_c)]
    for a, b in zip(np.asarray(pair_a).tolist(), np.asarray(pair_b).tolist()):
        d = float(nu[a] @ nu[b])
        if a != b and d > 0.2:
            adj[a][b] = d
            adj[b][a] = d
    rel = np.zeros(n_c)        # orientation relative to the component's root
    comp = np.full(n_c, -1)
    for root in np.argsort(-np.abs(vote)).tolist():
        if comp[root] >= 0:
            continue
        comp[root] = root
        rel[root] = 1.0
        heap = [(-d, root, b) for b, d in adj[root].items()]
        heapq.heapify(heap)
        while heap:
            _w, a, b = heapq.heappop(heap)
            if comp[b] >= 0:
                continue
            comp[b] = root
            rel[b] = rel[a]
            for c, d in adj[b].items():
                if comp[c] < 0:
                    heapq.heappush(heap, (-d, b, c))
    flip = {}
    for c in range(n_c):
        flip[comp[c]] = flip.get(comp[c], 0.0) + rel[c] * vote[c]
    return np.array([rel[c] * (1.0 if flip[comp[c]] >= 0.0 else -1.0) for c in range(n_c)])


def _card_up_sign_from_attr(guide_obj, out_obj, cards, card_normal):
    """±1 per card: the sign that turns the card's average normal toward the feather's Up attribute.
    Cards without an Up stay +1."""
    sign = np.ones(len(cards))
    me = guide_obj.data
    if guide_obj.mode == 'EDIT':
        import bmesh
        bm = bmesh.from_edit_mesh(me)
        layer = bm.edges.layers.float_vector.get("feather_up")
        if layer is None:
            return sign
        up = np.array([e[layer][:] for e in bm.edges], dtype=np.float64).reshape(-1, 3)
    else:
        attr = me.attributes.get("feather_up")
        if attr is None or attr.domain != 'EDGE':
            return sign
        up = np.empty(len(me.edges) * 3, dtype=np.float64)
        attr.data.foreach_get("vector", up)
        up = up.reshape(-1, 3)
    chains = fc._get_guide_chains_fast(guide_obj)
    fprops = guide_obj.arantools_feather
    to_world = np.array(guide_obj.matrix_world.to_3x3())
    refl = np.array(fc._get_mirror_reflection_matrix(fprops).to_3x3()) if fprops.use_mirror else None
    to_out = np.array(out_obj.matrix_world.inverted_safe().to_3x3())
    for i, ((c_idx, *_), mirrored) in enumerate(cards):
        if not 0 <= c_idx < len(chains):
            continue
        e_chain = [ei for ei in chains[c_idx][1] if ei < len(up)]
        if not e_chain:
            continue
        u = to_world @ up[e_chain].mean(axis=0)
        if mirrored and refl is not None:
            u = refl @ u
        if float(card_normal[i] @ (to_out @ u)) < 0.0:
            sign[i] = -1.0
    return sign


def _stack_neighbours(x, tri_v, tri_card, vert_card, vert_dir, max_dist, state=None):
    """For every point: the triangle of the nearest OTHER card straight above and straight below it
    (rays along `vert_dir`, both ways, up to `max_dist`). Generator (yields now and then); returns
    `(points, triangles)`. Only the cards right next to a point in the stack matter for the order,
    and this finds exactly those, far faster than a wide neighbourhood search."""
    tree = BVHTree.FromPolygons(x.tolist(), tri_v.tolist())
    eps = max_dist * 1e-4
    pv, pt = [], []
    n = len(x)
    for i in range(n):
        own = vert_card[i]
        p = Vector(x[i].tolist())
        d0 = Vector(vert_dir[i].tolist())
        if d0.length_squared < 1e-20:
            continue
        for sgn in (1.0, -1.0):
            d = d0 * sgn
            origin, left = p + d * eps, max_dist
            for _hop in range(4):   # step past the point's own card where it curls into the ray
                loc, _nrm, idx, dist = tree.ray_cast(origin, d, left)
                if idx is None:
                    break
                if tri_card[idx] != own:
                    pv.append(i)
                    pt.append(idx)
                    break
                left -= dist + eps
                origin = loc + d * eps
                if left <= 0.0:
                    break
        if i % 2000 == 1999:
            if state is not None:
                state["progress"] = 0.05 * (i + 1) / n
            yield
    return np.array(pv, dtype=np.int64), np.array(pt, dtype=np.int64)


def _layer_order(card_a, card_b, votes, n_cards, seed=0, layers=None):
    """One stacking order for all cards from pairwise votes (`votes[k]` > 0: card_a[k] lies over
    card_b[k]). Returns a rank per card, higher = on top.

    `layers` (per card, 0 = Auto): when both feathers of a pair have a layer set, the higher layer
    goes on top whatever the geometry says, and the same layer is a coin flip.

    A pair whose votes cancel out exactly (same weight both ways — e.g. a feather and its own mirror
    copy) is the only random decision: a coin flip from `seed` and the pair.

    Votes are summed per pair, then ordered with the greedy feedback-arc-set heuristic (Eades et al.):
    feathers nothing lies over go on top, feathers lying over nothing go to the bottom, and when only
    cycles are left ("A over B over C over A", common where a dense coat is tangled at rest) the
    feather with the most weight on top breaks the cycle. A consistent order is always solvable."""
    out_w = [dict() for _ in range(n_cards)]   # out_w[a][b]: weight of "a over b"
    in_w = [dict() for _ in range(n_cards)]
    if len(votes):
        lo = np.minimum(card_a, card_b).astype(np.int64)
        hi = np.maximum(card_a, card_b).astype(np.int64)
        signed = np.where(card_a == lo, votes, -votes)   # + = lower index on top
        keys, inv = np.unique(lo * n_cards + hi, return_inverse=True)
        tot = np.bincount(inv, weights=signed)
        mag = np.bincount(inv, weights=np.abs(votes))
        big = 1e6 * (float(mag.max()) + 1.0)   # set layers outweigh any geometry
        for key, w, m in zip(keys.tolist(), tot.tolist(), mag.tolist()):
            a, b = divmod(key, n_cards)
            if layers is not None and layers[a] > 0 and layers[b] > 0:
                if layers[a] != layers[b]:
                    w = big if layers[a] > layers[b] else -big
                else:
                    w = big if fc._hash01(a, b, seed, 0x1A7E) < 0.5 else -big   # same layer: coin flip
            elif abs(w) <= 1e-6 * m:
                w = m if fc._hash01(a, b, seed, 0x51ED) < 0.5 else -m   # a perfect tie: coin flip
            if w < 0.0:
                a, b = b, a
            out_w[a][b] = abs(w)
            in_w[b][a] = abs(w)

    alive = set(range(n_cards))
    top, bottom = [], []

    def remove(v):
        alive.discard(v)
        for u in out_w[v]:
            in_w[u].pop(v, None)
        for u in in_w[v]:
            out_w[u].pop(v, None)
        nbrs = list(out_w[v]) + list(in_w[v])
        out_w[v], in_w[v] = {}, {}
        return nbrs

    work = list(range(n_cards))
    while alive:
        while work:
            v = work.pop()
            if v not in alive:
                continue
            if not out_w[v]:
                bottom.append(v)
            elif not in_w[v]:
                top.append(v)
            else:
                continue
            work.extend(remove(v))
        if alive:
            v = max(alive, key=lambda c: sum(out_w[c].values()) - sum(in_w[c].values()))
            top.append(v)
            work.extend(remove(v))
    order = top + bottom[::-1]   # top first
    rank = np.empty(n_cards, dtype=np.int64)
    rank[np.array(order, dtype=np.int64)] = np.arange(n_cards, 0, -1)
    return rank


def _point_triangle_push(p, a, b, c, side, gap, depth, weight, direction=None):
    """Vectorised: for points `p` against triangles (a, b, c), the push that puts each point on
    `side` of its triangle at least `gap` away — zero where the point doesn't project onto the
    triangle, is already fine, or is deeper than `depth` (not a contact). See `_push_along` for
    `direction`."""
    e1 = b - a
    e2 = c - a
    nrm = np.cross(e1, e2)
    ln = np.linalg.norm(nrm, axis=1)
    ok = ln > 1e-14
    nrm[ok] /= ln[ok, None]
    d = p - a
    sd = np.einsum('ij,ij->i', d, nrm)
    q = d - nrm * sd[:, None]
    d00 = np.einsum('ij,ij->i', e1, e1)
    d01 = np.einsum('ij,ij->i', e1, e2)
    d11 = np.einsum('ij,ij->i', e2, e2)
    d20 = np.einsum('ij,ij->i', q, e1)
    d21 = np.einsum('ij,ij->i', q, e2)
    den = d00 * d11 - d01 * d01
    ok &= np.abs(den) > 1e-24
    den[~ok] = 1.0
    bv = (d11 * d20 - d01 * d21) / den
    bw = (d00 * d21 - d01 * d20) / den
    bu = 1.0 - bv - bw
    tol = 0.02  # a little slack so points over triangle seams aren't missed
    inside = ok & (bu >= -tol) & (bv >= -tol) & (bw >= -tol)
    s_sd = side * sd
    hit = inside & (s_sd < gap) & (s_sd > -depth)
    return hit, _push_along(nrm, side * gap - sd, weight, direction)


def _push_along(nrm, need, weight, direction=None):
    """Displacement that changes each point's signed distance along `nrm` by `need` (× weight).

    Straight along the triangle normal by default. With `direction` (unit, per pair) the point moves
    along it instead — the stacking direction, out of / into the coat — by however much that takes:
    on steeply tilted cards the face normal points sideways, and pushing along it shoves the point
    into the next feather over. Falls back to the normal where `direction` is too oblique."""
    if direction is None:
        return nrm * (need * weight)[:, None]
    cos = np.einsum('ij,ij->i', direction, nrm) * np.sign(need)
    use = cos > 0.35
    out = nrm * (need * weight)[:, None]
    out[use] = direction[use] * (np.abs(need[use]) * weight[use] / cos[use])[:, None]
    return out


def _grid_candidates(x, tri_v, tri_card, points, point_card, r, tri_pos=None, keep=3, chunk=6000):
    """Vectorised broad phase (uniform grid, cell = r): (point, triangle) pairs within ~r, other
    feathers only, trimmed to the `keep` nearest triangles per (point, feather). Generator yielding
    progress fractions; the pairs are the StopIteration value.

    `tri_pos` (V, 3) gives triangle vertex positions when they differ from `x` (collision meshes);
    `tri_card` = None means no same-feather filtering.
    """
    tp = x if tri_pos is None else tri_pos
    a, b, c = tp[tri_v[:, 0]], tp[tri_v[:, 1]], tp[tri_v[:, 2]]
    tmin = np.minimum(np.minimum(a, b), c) - r
    tmax = np.maximum(np.maximum(a, b), c) + r
    cent = (a + b + c) / 3.0
    cell = max(r, 1e-6)
    origin = np.minimum(tmin.min(axis=0), x[points].min(axis=0)) if len(points) else tmin.min(axis=0)
    lo = np.floor((tmin - origin) / cell).astype(np.int64)
    span = np.floor((tmax - origin) / cell).astype(np.int64) - lo + 1
    count = span.prod(axis=1)
    tri_rep = np.repeat(np.arange(len(tri_v)), count)
    local = np.arange(len(tri_rep)) - np.repeat(np.cumsum(count) - count, count)
    sx, sy = span[tri_rep, 0], span[tri_rep, 1]
    big = np.int64(1 << 20)
    keys = ((lo[tri_rep, 0] + local % sx) * big + (lo[tri_rep, 1] + (local // sx) % sy)) * big \
        + (lo[tri_rep, 2] + local // (sx * sy))
    order = np.argsort(keys, kind='stable')
    keys, tri_rep = keys[order], tri_rep[order]
    yield 0.2

    pv_all, pt_all = [], []
    for start in range(0, len(points), chunk):
        pts = points[start:start + chunk]
        cidx = np.floor((x[pts] - origin) / cell).astype(np.int64)
        pkey = (cidx[:, 0] * big + cidx[:, 1]) * big + cidx[:, 2]
        lo_i = np.searchsorted(keys, pkey, side='left')
        hi_i = np.searchsorted(keys, pkey, side='right')
        n_each = hi_i - lo_i
        pv = np.repeat(pts, n_each)
        offs = np.arange(n_each.sum()) - np.repeat(np.cumsum(n_each) - n_each, n_each)
        pt = tri_rep[np.repeat(lo_i, n_each) + offs]
        if tri_card is not None:
            other = tri_card[pt] != point_card[pv]
            pv, pt = pv[other], pt[other]
        # The point must be inside the triangle's r-expanded bounding box
        pp = x[pv]
        inb = np.all((pp >= tmin[pt]) & (pp <= tmax[pt]), axis=1)
        pv, pt = pv[inb], pt[inb]
        if len(pv) and keep:
            dist = np.linalg.norm(x[pv] - cent[pt], axis=1)
            if tri_card is not None:
                gkeys = pv * (int(tri_card.max()) + 1) + tri_card[pt]
            else:
                gkeys = pv
            o = np.lexsort((dist, gkeys))
            ks = gkeys[o]
            first = np.r_[0, np.nonzero(ks[1:] != ks[:-1])[0] + 1]
            rank = np.arange(len(ks)) - np.repeat(first, np.diff(np.r_[first, len(ks)]))
            sel = o[rank < keep]
            pv, pt = pv[sel], pt[sel]
        pv_all.append(pv)
        pt_all.append(pt)
        yield 0.2 + 0.8 * min(1.0, (start + chunk) / max(1, len(points)))
    if not pv_all:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(pv_all), np.concatenate(pt_all)


def _write_result(out_obj, key_name, x):
    """Write positions `x` (n, 3) into the result shape key (creating Basis + key if needed)."""
    mesh = out_obj.data
    if mesh.shape_keys is None:
        out_obj.shape_key_add(name="Basis", from_mix=False)
    kb = mesh.shape_keys.key_blocks.get(key_name)
    if kb is None:
        kb = out_obj.shape_key_add(name=key_name, from_mix=False)
        kb.value = 1.0
    kb.data.foreach_set("co", x.astype(np.float32).ravel())
    out_obj.active_shape_key_index = list(mesh.shape_keys.key_blocks).index(kb)
    mesh.update()


def simulate(guide_obj, state):
    """Generator: runs Fix Overlaps on `guide_obj`'s generated mesh, yielding between small chunks.

    `state` (dict) is updated with progress / stats and checked for "stop".
    """
    s = get_settings(guide_obj)
    out_obj = guide_obj.arantools_feather.output_object
    if out_obj is None or out_obj.data is None or len(out_obj.data.vertices) == 0:
        raise RuntimeError("This Feather Object has no generated feathers yet.")
    mesh = out_obj.data
    key_name = s.shape_key_name.strip() or "Fix Overlaps"
    state.update(phase="Preparing", progress=0.0, iteration=0, contacts=0, moved=0.0)
    yield

    vert_card, poly_card, vert_t, n_cards, gen_id, card_chain = _card_layout(guide_obj, out_obj)
    state["gen_id"] = gen_id
    n = len(mesh.vertices)

    # Rest = generated shape (the basis); never the current shape-key mix
    rest = np.empty(n * 3, dtype=np.float64)
    if mesh.shape_keys is not None:
        mesh.shape_keys.reference_key.data.foreach_get("co", rest)
    else:
        mesh.vertices.foreach_get("co", rest)
    rest = rest.reshape(n, 3)
    x = rest.copy()
    if s.start_from_current and mesh.shape_keys is not None and mesh.shape_keys.key_blocks.get(key_name):
        cur = np.empty(n * 3, dtype=np.float64)
        mesh.shape_keys.key_blocks[key_name].data.foreach_get("co", cur)
        x = cur.reshape(n, 3)

    mesh.calc_loop_triangles()
    n_tris = len(mesh.loop_triangles)
    tri_v = np.empty(n_tris * 3, dtype=np.int64)
    mesh.loop_triangles.foreach_get("vertices", tri_v)
    tri_v = tri_v.reshape(-1, 3)
    tri_poly = np.empty(n_tris, dtype=np.int64)
    mesh.loop_triangles.foreach_get("polygon_index", tri_poly)
    tri_card = poly_card[tri_poly]

    edges = np.empty(len(mesh.edges) * 2, dtype=np.int64)
    mesh.edges.foreach_get("vertices", edges)
    edges = edges.reshape(-1, 2)
    e0, e1 = edges[:, 0], edges[:, 1]
    rest_len = np.linalg.norm(rest[e1] - rest[e0], axis=1)
    degree = np.maximum(np.bincount(edges.ravel(), minlength=n), 1).astype(np.float64)[:, None]

    # 0 = base (where the arrows start): pins and stiffness start at the attached end
    obj_cache = fc._RUNTIME_CACHE.get(guide_obj.name) or {}
    cards = [(r, False) for r in obj_cache.get("chain_ranges") or []] + \
        [(r, True) for r in obj_cache.get("mirror_ranges") or []]
    mw = np.array(out_obj.matrix_world)
    vert_t = fc.base_oriented_t(guide_obj, rest @ mw[:3, :3].T + mw[:3, 3], vert_t, cards)
    t = np.clip(vert_t, 0.0, 1.0)
    pinned = (t < s.pin_length) if s.pin_base else np.zeros(n, dtype=bool)
    # Only the chosen feathers are simulated (the picks in Feather Select, else the visible ones);
    # the rest stay put but still act as obstacles
    only = state.get("only_chains")
    if only:
        hidden = ~np.isin(card_chain[vert_card], np.array(sorted(only), dtype=np.int64))
    else:
        hidden = _hidden_points(guide_obj, out_obj, vert_card, card_chain)
    if hidden.all():
        hidden[:] = False   # everything hidden: do them all
    pinned |= hidden
    # Feathers pinned in the Layering block never move (they still block the others)
    chain_pin = read_chain_int(guide_obj, PIN_ATTR) > 0
    if chain_pin.any():
        pinned |= chain_pin[np.clip(card_chain, 0, len(chain_pin) - 1)][vert_card]
    state["simulated_points"] = int((~pinned).sum())
    stiff = (s.tip_stiffness + (s.root_stiffness - s.tip_stiffness) * (1.0 - t) ** s.stiffness_falloff)[:, None]
    # Mobility: how much a point gives way in a contact (pinned = 0, root stiff, tip free).
    # A contact is split between the two feathers by mobility, so free tips move and the
    # feather they went into barely does.
    mobility = np.where(pinned, 0.0, 0.05 + 0.95 * t)
    tri_mobility = mobility[tri_v].mean(axis=1)
    query_verts = np.nonzero(~pinned)[0]

    depsgraph = bpy.context.evaluated_depsgraph_get()
    static = _collision_geometry(s, out_obj, depsgraph, guide_obj)
    # Collision fades in along each feather: bases may sit in the body, tips are pushed out
    col_w = np.clip((t - s.collision_start) / 0.25, 0.0, 1.0)
    col_w = col_w * col_w * (3.0 - 2.0 * col_w)
    col_w[pinned] = 0.0
    col_verts = np.nonzero(col_w > 0.0)[0]
    col_tree = BVHTree.FromPolygons(static[0].tolist(), static[1].tolist()) if static is not None else None
    if col_tree is not None:
        lo_b, hi_b = static[0].min(axis=0), static[0].max(axis=0)
    yield

    # All distances are relative to the typical feather length, so defaults work at any scale
    lengths = []
    for (_c, v0, v1, *_), _m in cards:
        tt, pp = t[v0:v1], rest[v0:v1]
        if v1 - v0 >= 2:
            lengths.append(float(np.linalg.norm(pp[tt >= tt.max() - 0.05].mean(0) - pp[tt <= tt.min() + 0.05].mean(0))))
    feather_len = float(np.median(lengths)) if lengths else 1.0
    feather_len = max(feather_len, 1e-6)
    state["feather_length"] = feather_len
    gap = s.gap_rel * feather_len
    r = max(s.search_rel * feather_len, gap * 1.5)
    cgap = s.collision_gap_rel * feather_len
    max_offset = s.max_offset_rel * feather_len
    tolerance = s.tolerance_rel * feather_len
    # A point only counts as touching a card when it's within this of the card's surface. Points
    # further "behind" a card are beside it (an upright card's plane passes far through its
    # neighbours) or properly through it — those are the crossing resolver's job, which only acts
    # on triangles that really intersect.
    contact_depth = 3.0 * gap
    col_depth = 0.3 * feather_len   # how deep inside a collision mesh a tip is still pushed out
    # Largest push per point per step: big single pushes shove cards through their other neighbours
    step_max = 0.05 * feather_len
    tri_list = tri_v.tolist()

    def apply_push(x_, idx, vec):
        """Average the pushes per point, cap each point's step, apply in place."""
        push = _scatter_add(idx, vec, n)
        cnt = np.bincount(idx, minlength=n)
        m = cnt > 0
        step = push[m] / cnt[m, None]
        ln = np.linalg.norm(step, axis=1)
        big = ln > step_max
        step[big] *= (step_max / ln[big])[:, None]
        x_[m] += step

    # Facing of each card (its average normal; flipped outward once the neighbours are known)
    tri_n = np.cross(rest[tri_v[:, 1]] - rest[tri_v[:, 0]], rest[tri_v[:, 2]] - rest[tri_v[:, 0]])
    card_normal = np.stack([np.bincount(tri_card, weights=tri_n[:, k], minlength=n_cards) for k in range(3)], axis=1)
    # Card area each vertex stands for (a third of its triangles)
    tri_area = 0.5 * np.linalg.norm(tri_n, axis=1)
    vert_area = np.bincount(tri_v.ravel(), weights=np.repeat(tri_area / 3.0, 3), minlength=n)

    # ── Stacking order of all feathers: which card is right above / below each point ──
    state["phase"] = "Reading feather layering"
    vert_dir = _scatter_add(tri_v.ravel(), np.repeat(tri_n, 3, axis=0), n)
    vert_dir /= np.maximum(np.linalg.norm(vert_dir, axis=1), 1e-14)[:, None]
    gather = _stack_neighbours(rest, tri_v, tri_card, vert_card, vert_dir, 0.5 * feather_len, state)
    while True:
        try:
            next(gather)
        except StopIteration as done:
            pv, pt = done.value
            break
        yield
        if state.get("stop"):
            return
    near = np.unique(vert_card[pv].astype(np.int64) * n_cards + tri_card[pt]) if len(pv) else np.zeros(0, np.int64)
    card_up = _card_up_sign(guide_obj, out_obj, cards, card_normal, rest, t, near // n_cards, near % n_cards)
    card_out = card_normal / np.maximum(np.linalg.norm(card_normal, axis=1), 1e-14)[:, None] * card_up[:, None]
    tri_nu = tri_n / np.maximum(np.linalg.norm(tri_n, axis=1), 1e-14)[:, None]

    def pair_up(ca, cb):
        """The one "up" a feather pair shares (unit, per pair): the mean of their outward facings.
        "A on top of B" and "B under A" then mean the same thing — even for two cards facing opposite
        ways (e.g. back to back on the centre line), where each card's own "out" would ask for both
        to be beyond the other. Opposed pairs take the lower-numbered card's outward side."""
        u = card_out[ca] + card_out[cb]
        ln = np.linalg.norm(u, axis=1)
        opposed = ln < 0.5
        u[opposed] = card_out[np.minimum(ca, cb)[opposed]]
        ln[opposed] = 1.0
        return u / np.maximum(ln, 1e-14)[:, None]

    def tri_up_sign(ca, pt_):
        """+1 where the triangle's own normal points along the pair's shared up, else -1."""
        return np.where(np.einsum('ij,ij->i', tri_nu[pt_], pair_up(ca, tri_card[pt_])) >= 0.0, 1.0, -1.0)

    votes = np.zeros(0)
    vote_a = vote_b = np.zeros(0, dtype=np.int64)
    if len(pv):
        a, b, c = rest[tri_v[pt, 0]], rest[tri_v[pt, 1]], rest[tri_v[pt, 2]]
        nrm = np.cross(b - a, c - a)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1), 1e-14)[:, None]
        sd = np.einsum('ij,ij->i', rest[pv] - a, nrm)
        # Only points lying over / under the other card count: on a curved body a neighbour's plane,
        # extended sideways, passes above points beside it and would invert the layering
        decisive = (np.abs(sd) > max(gap * 0.05, 1e-7)) & _projects_inside(rest[pv], a, b, c)
        pv, pt, sd = pv[decisive], pt[decisive], sd[decisive]
        vote_a, vote_b = vert_card[pv], tri_card[pt]
        # +1 = this point's card lies over the other card (on its outward side). Each point votes with
        # the card area it stands for, so whichever card is already on top over MOST of the overlap
        # stays on top; a tip that went through is outvoted by the rest of the card.
        votes = np.where(sd >= 0.0, 1.0, -1.0) * tri_up_sign(vote_a, pt) * vert_area[pv]
    chain_layer = read_layers(guide_obj)
    card_layer = chain_layer[np.clip(card_chain, 0, max(0, len(chain_layer) - 1))] if len(chain_layer) else None
    rank = _layer_order(vote_a, vote_b, votes, n_cards, s.layer_seed, card_layer)

    def side_of(pv_, pt_, x_=None):
        """Side (+1 / -1, along the triangle's own normal) each point belongs on: up the pair's shared
        "up" when the point's feather is higher in the stacking order, down when lower."""
        ca = vert_card[pv_]
        return np.where(rank[ca] > rank[tri_card[pt_]], 1.0, -1.0) * tri_up_sign(ca, pt_)

    def stack_dir(pv_, pt_):
        """Unit direction each point should move to get to its side of its candidate triangle."""
        ca, cb = vert_card[pv_], tri_card[pt_]
        return pair_up(ca, cb) * np.where(rank[ca] > rank[cb], 1.0, -1.0)[:, None]

    def collision_push(x_):
        """Collision meshes: for every tip-ward point inside (or closer than the collision gap to) the
        nearest collision surface, the push straight out of it (scaled by how far along the feather it
        is — bases may stay inside). Returns `(points, pushes)`."""
        if col_tree is None or not len(col_verts):
            return np.zeros(0, np.int64), np.zeros((0, 3))
        reach = col_depth + cgap
        cand = col_verts[np.all((x_[col_verts] >= lo_b - reach) & (x_[col_verts] <= hi_b + reach), axis=1)]
        idx, vec = [], []
        for i in cand.tolist():
            p_ = x_[i]
            loc, nrm, _fi, _dist = col_tree.find_nearest(Vector(p_.tolist()), reach)
            if loc is None:
                continue
            nv_ = np.array(nrm[:])
            d_ = float((p_ - np.array(loc[:])) @ nv_)
            if d_ < cgap and d_ > -col_depth:
                idx.append(i)
                vec.append(nv_ * ((cgap - d_) * col_w[i]))
        if not idx:
            return np.zeros(0, np.int64), np.zeros((0, 3))
        return np.array(idx, dtype=np.int64), np.array(vec)

    def solve_contacts(x_, pv_, pt_, side_, w_, spv_, spt_, full_strength=False):
        """Apply contact corrections in place: feather vs feather (averaged per point), then
        collision meshes last so they always win. Returns the number of contacts found."""
        contacts_ = 0
        if len(pv_):
            weight = np.ones(len(pv_)) if full_strength else w_
            hit, p = _point_triangle_push(
                x_[pv_], x_[tri_v[pt_, 0]], x_[tri_v[pt_, 1]], x_[tri_v[pt_, 2]], side_, gap, contact_depth,
                weight, stack_dir(pv_, pt_))
            if hit.any():
                apply_push(x_, pv_[hit], p[hit])
                contacts_ += int(hit.sum())
        cidx, cvec = collision_push(x_)
        if len(cidx):
            x_[cidx] += cvec
            contacts_ += len(cidx)
        return contacts_

    def report_left(x_):
        """Final count for the panel: crossings that could be fixed, and those between two feathers
        that both don't move (pinned / hidden / not picked) — nothing to do about those."""
        pairs = crossing_pairs(x_)
        stuck = (tri_mobility[pairs[:, 0]] == 0.0) & (tri_mobility[pairs[:, 1]] == 0.0) if len(pairs) else \
            np.zeros(0, dtype=bool)
        state["intersections"] = int((~stuck).sum())
        state["stuck_pairs"] = int(stuck.sum())

    def crossing_pairs(x_):
        """Every pair of triangles from different cards that intersect (exact BVH overlap)."""
        tree = BVHTree.FromPolygons(x_.tolist(), tri_list)
        pairs = np.array(tree.overlap(tree), dtype=np.int64).reshape(-1, 2)
        return pairs[tri_card[pairs[:, 0]] != tri_card[pairs[:, 1]]] if len(pairs) else pairs

    def resolve_crossings(x_, pairs=None):
        """Push each crossing triangle's wrong-side corners to its side of the other triangle (plus
        the gap), split between the two cards by mobility. Catches crossings where no vertex of
        either card is inside the other — common with low-poly cards. Returns the number of crossings."""
        if pairs is None:
            pairs = crossing_pairs(x_)
        if not len(pairs):
            return 0
        ta = np.concatenate([pairs[:, 0], pairs[:, 1]])   # each crossing, from both sides
        tb = np.concatenate([pairs[:, 1], pairs[:, 0]])
        pv_ = tri_v[ta].ravel()
        pt_ = np.repeat(tb, 3)
        side_ = side_of(pv_, pt_, x_)
        a_, b_, c_ = (x_[tri_v[pt_, j]] for j in range(3))
        nrm = np.cross(b_ - a_, c_ - a_)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1), 1e-14)[:, None]
        sd_ = np.einsum('ij,ij->i', x_[pv_] - a_, nrm)
        wrong = side_ * sd_ < gap
        # A crossing that needs a PINNED corner to move can't be undone by the free corners: leave
        # it (it's reported) instead of pushing the rest of the feather further every iteration
        stuck = (wrong & pinned[pv_]).reshape(-1, 3).any(axis=1)
        wrong &= ~np.repeat(stuck, 3)
        if wrong.any():
            mv = mobility[pv_]
            w_ = mv / np.maximum(mv + tri_mobility[pt_], 1e-9)
            p_ = _push_along(nrm, side_ * gap - sd_, w_, stack_dir(pv_, pt_))
            apply_push(x_, pv_[wrong], p_[wrong])
        return len(pairs)

    def _layer_solve():
        """Layer method (see module doc): slide points along their own card normal, minimal and exact."""
        nonlocal x
        # Outward direction per point: its card's rest normal there, flipped to the card's outward side
        vn = _scatter_add(tri_v.ravel(), np.repeat(tri_n, 3, axis=0), n)
        ln = np.linalg.norm(vn, axis=1)
        vn = vn / np.maximum(ln, 1e-14)[:, None] * card_up[vert_card][:, None]
        mob = mobility
        free = mob > 0.0
        h_tot = np.zeros(n)
        best_x, best_n = None, None
        layer_step = 0.12 * feather_len   # a pass that makes things worse is undone, so steps can be big
        acc_con = {}
        x0 = x.copy()
        passes = max(1, s.layer_passes)
        all_pts = np.arange(n)

        def tri_frame(pv_, pt_, x_):
            a_, b_, c_ = (x_[tri_v[pt_, j]] for j in range(3))
            e1_, e2_ = b_ - a_, c_ - a_
            nrm_ = np.cross(e1_, e2_)
            nrm_ /= np.maximum(np.linalg.norm(nrm_, axis=1), 1e-14)[:, None]
            d_ = x_[pv_] - a_
            sd_ = np.einsum('ij,ij->i', d_, nrm_)
            q_ = d_ - nrm_ * sd_[:, None]
            d00, d01, d11 = (e1_ * e1_).sum(1), (e1_ * e2_).sum(1), (e2_ * e2_).sum(1)
            d20, d21 = (q_ * e1_).sum(1), (q_ * e2_).sum(1)
            den = d00 * d11 - d01 * d01
            ok_ = np.abs(den) > 1e-24
            den = np.where(ok_, den, 1.0)
            bv = (d11 * d20 - d01 * d21) / den
            bw = (d00 * d21 - d01 * d20) / den
            bary = np.stack([1.0 - bv - bw, bv, bw], axis=1)
            inside_ = ok_ & (bary >= -0.02).all(axis=1)
            return nrm_, sd_, bary, inside_

        for it in range(passes):
            if state.get("stop"):
                break
            state.update(phase="Layering", iteration=it + 1)

            # 1. Every point over / under a neighbour within the search distance: the ones on the wrong
            #    side or too close need fixing, the rest must stay right while the others are fixed
            g = _grid_candidates(x, tri_v, tri_card, all_pts, vert_card, r)
            while True:
                try:
                    state["progress"] = 0.05 + 0.95 * (it + 0.5 * next(g)) / passes
                    yield
                except StopIteration as done:
                    pv_, pt_ = done.value
                    break
            keep = (mob[pv_] + tri_mobility[pt_]) > 0.0
            pv_, pt_ = pv_[keep], pt_[keep]
            nrm_, sd_, bary, inside_ = tri_frame(pv_, pt_, x)
            side_ = side_of(pv_, pt_)
            near = inside_ & (side_ * sd_ < r) & (side_ * sd_ > -contact_depth)
            # ...and every corner of triangles that actually cross (however deep)
            pairs = crossing_pairs(x)
            n_cross = len(pairs)
            if best_n is None or n_cross < best_n:
                best_x, best_n = x.copy(), n_cross
            # ...and every spot where an edge of one card pierces another: exactly where they cross
            pa_l, pb_l, wb_l, ct_l, nrm_l, bary_l, side_l = [], [], [], [], [], [], []
            if n_cross:
                ta = np.concatenate([pairs[:, 0], pairs[:, 1]])   # this triangle's edges...
                tb = np.concatenate([pairs[:, 1], pairs[:, 0]])   # ...through this one
                a_, b_, c_ = (x[tri_v[tb, j]] for j in range(3))
                nB = np.cross(b_ - a_, c_ - a_)
                nB /= np.maximum(np.linalg.norm(nB, axis=1), 1e-14)[:, None]
                sdA = np.einsum('kjd,kd->kj', x[tri_v[ta]] - a_[:, None, :], nB)
                for i0, i1 in ((0, 1), (1, 2), (2, 0)):
                    s0, s1 = sdA[:, i0], sdA[:, i1]
                    hit = s0 * s1 < 0.0
                    if not hit.any():
                        continue
                    u = s0[hit] / (s0[hit] - s1[hit])
                    v0, v1 = tri_v[ta[hit], i0], tri_v[ta[hit], i1]
                    tbh = tb[hit]
                    P = x[v0] + (x[v1] - x[v0]) * u[:, None]
                    # barycentric of P in the pierced triangle
                    A_, B_, C_ = (x[tri_v[tbh, j]] for j in range(3))
                    e1_, e2_, q_ = B_ - A_, C_ - A_, P - A_
                    d00, d01, d11 = (e1_ * e1_).sum(1), (e1_ * e2_).sum(1), (e2_ * e2_).sum(1)
                    d20, d21 = (q_ * e1_).sum(1), (q_ * e2_).sum(1)
                    den = d00 * d11 - d01 * d01
                    okb = np.abs(den) > 1e-24
                    den = np.where(okb, den, 1.0)
                    bv = (d11 * d20 - d01 * d21) / den
                    bw = (d00 * d21 - d01 * d20) / den
                    bb = np.stack([1.0 - bv - bw, bv, bw], axis=1)
                    ins = okb & (bb >= -1e-6).all(axis=1)
                    if not ins.any():
                        continue
                    pa_l.append(v0[ins]); pb_l.append(v1[ins]); wb_l.append(u[ins]); ct_l.append(tbh[ins])
                    nrm_l.append(nB[hit][ins]); bary_l.append(bb[ins]); side_l.append(side_of(v0[ins], tbh[ins]))
            if pa_l:
                c_pa, c_pb, c_wb, ct = (np.concatenate(v) for v in (pa_l, pb_l, wb_l, ct_l))
                c_nrm, c_bary, c_side = np.concatenate(nrm_l), np.concatenate(bary_l), np.concatenate(side_l)
            else:
                c_pa = c_pb = ct = np.zeros(0, np.int64)
                c_wb = c_side = np.zeros(0)
                c_nrm = np.zeros((0, 3))
                c_bary = np.zeros((0, 3))
            # A constraint's point is a blend of two vertices (pa, pb by wb): a vertex itself, or the
            # spot on an edge that pierces the other card (distance 0 there)
            ip = np.concatenate([pv_[near], c_pa])
            ip2 = np.concatenate([pv_[near], c_pb])
            wb = np.concatenate([np.zeros(int(near.sum())), c_wb])
            it_ = np.concatenate([pt_[near], ct])
            nT = np.concatenate([nrm_[near], c_nrm])
            sdk = np.concatenate([sd_[near], np.zeros(len(c_pa))])
            bk = np.concatenate([bary[near], c_bary])
            sk = np.concatenate([side_[near], c_side])
            # How far apart each must end up: the gap where a feather is on the wrong side of its
            # neighbour or crosses it; where it is already the right way round, only "no closer than
            # now" — tightly stacked feathers are left as they are instead of being pushed apart (which
            # adds up through a stack: 30 wing feathers x the gap)
            sep = sk * sdk
            right_way = np.concatenate([sep[:int(near.sum())] >= 0.0, np.zeros(len(c_pa), dtype=bool)])
            target = np.where(right_way, np.minimum(gap, sep), gap)
            state["contacts"] = int((target - sep > 1e-9).sum())
            state["intersections"] = n_cross
            if not state["contacts"] and not n_cross:
                state["settled"] = True
                break

            # 2. Linear constraints on the total slides h (per point, along vn, from the start shape):
            #    side * (sd + sum_p w_p dh_p (vn_p . n) - sum_j bary_j dh_j (vn_j . n)) >= gap,
            #    linearised here (dh = h_new - h)
            corners = tri_v[it_]
            pts = np.stack([ip, ip2], axis=1)
            wpt = np.stack([1.0 - wb, wb], axis=1)
            coef_p = sk[:, None] * wpt * np.einsum('kjd,kd->kj', vn[pts], nT)
            coef_t = -sk[:, None] * bk * np.einsum('kjd,kd->kj', vn[corners], nT)
            need = target - sep + (coef_p * h_tot[pts]).sum(1) + (coef_t * h_tot[corners]).sum(1)
            # Only where sliding along the cards actually separates them: for a card standing
            # across its neighbour, a slide along its normal barely changes the distance and the
            # "fix" would be a huge jump
            ok_ = ((coef_p ** 2).sum(1) + (coef_t ** 2).sum(1)) > 0.09
            # Every constraint found so far is kept (newest wins per point / triangle pair), and the
            # slides are solved from the start shape each pass — so nothing piles up pass after pass
            keys = (pts[ok_, 0] * n + pts[ok_, 1]) * len(tri_v) + it_[ok_]
            for name, val in (("pts", pts[ok_]), ("corners", corners[ok_]), ("coef_p", coef_p[ok_]),
                              ("coef_t", coef_t[ok_]), ("need", need[ok_]), ("key", keys)):
                acc_con[name] = np.concatenate([acc_con[name], val]) if name in acc_con else val
            _u, last = np.unique(acc_con["key"][::-1], return_index=True)
            keep_i = len(acc_con["key"]) - 1 - last
            for name in list(acc_con):
                acc_con[name] = acc_con[name][keep_i]
            pts_c, corners_c = acc_con["pts"], acc_con["corners"]
            cp_c, ctc, need_c = acc_con["coef_p"], acc_con["coef_t"], acc_con["need"]
            m_p, m_t = mob[pts_c], mob[corners_c]
            denom = (cp_c ** 2 * m_p).sum(1) + (ctc ** 2 * m_t).sum(1)
            live = denom > 1e-9
            denom = np.where(live, denom, 1.0)
            flat_pts, flat_corners = pts_c.ravel(), corners_c.ravel()

            # 3. Smallest slides that satisfy them (Jacobi projections, continuing from the last pass —
            #    every constraint is remembered, so this can't drift), spread along each card so it
            #    bends smoothly; the last rounds are pure projection so the constraints hold
            h_new = h_tot.copy()
            inner, smooth_rounds = 120, 60
            for k in range(inner):
                cur = (cp_c * h_new[pts_c]).sum(1) + (ctc * h_new[corners_c]).sum(1)
                viol = np.where(live, need_c - cur, 0.0)
                # Done as soon as everything holds (after the smoothing rounds, or right away when
                # nothing needs fixing)
                if (k == 0 or k >= smooth_rounds) and viol.max(initial=0.0) < 0.02 * gap:
                    break
                lam = np.maximum(viol, 0.0) / denom
                act = (lam > 0.0).astype(np.float64)
                # each point moves by the average of the corrections it is actually part of right now
                cnt = np.maximum(np.bincount(flat_pts, weights=np.repeat(act, 2), minlength=n)
                                 + np.bincount(flat_corners, weights=np.repeat(act, 3), minlength=n), 1.0)
                acc = np.bincount(flat_pts, weights=(m_p * cp_c * lam[:, None]).ravel(), minlength=n)
                acc += np.bincount(flat_corners, weights=(m_t * ctc * lam[:, None]).ravel(), minlength=n)
                h_new += acc / cnt
                if s.smoothing > 0.0 and k < smooth_rounds:
                    # spread only this pass's correction along the card (smoothing the total would
                    # keep reshaping the cards every pass, even with nothing left to fix)
                    dh = h_new - h_tot
                    nb = (np.bincount(e0, weights=dh[e1], minlength=n) + np.bincount(e1, weights=dh[e0], minlength=n))
                    nb /= degree[:, 0]
                    h_new = h_tot + np.where(free, dh + (nb - dh) * (0.5 * s.smoothing), 0.0)
                if k % 40 == 39:
                    yield

            # Collision meshes win: slide back out of them
            cidx, cvec = collision_push(x0 + h_new[:, None] * vn)
            if len(cidx):
                # the push, as a slide along the point's own normal (enough of it to clear the surface)
                nrm_c = cvec / np.maximum(np.linalg.norm(cvec, axis=1), 1e-14)[:, None]
                cos_c = np.einsum('ij,ij->i', vn[cidx], nrm_c)
                ok_c = np.abs(cos_c) > 0.2
                h_new[cidx[ok_c]] += np.linalg.norm(cvec[ok_c], axis=1) / cos_c[ok_c]

            # Limit how far it moves from the last pass (re-checked next pass) and from the start
            h_new = h_tot + np.clip(h_new - h_tot, -layer_step, layer_step)
            if max_offset > 0.0:
                h_new = np.clip(h_new, -max_offset, max_offset)
            h_new[~free] = 0.0

            # Keep a pass only if it doesn't leave more crossings than before (else try half of it);
            # when even that is worse, there's nothing more this method can do: stop where it is
            step = h_new - h_tot
            accepted = False
            for frac in (1.0, 0.5, 0.25):
                h_try = h_tot + step * frac
                x_try = x0 + h_try[:, None] * vn
                if len(crossing_pairs(x_try)) <= n_cross:
                    accepted = True
                    break
            if not accepted:
                state["settled"] = True
                break
            state["moved"] = float(np.abs(h_try - h_tot).max()) if n else 0.0
            h_tot, x = h_try, x_try
            if (it + 1) % s.live_every == 0:
                _write_result(out_obj, key_name, x)
            yield

        left = len(crossing_pairs(x))
        if best_n is not None and best_n < left:
            x, left = best_x, best_n
        report_left(x)
        _write_result(out_obj, key_name, x)
        state.update(phase="Done", progress=1.0)

    def full_scan(x_):
        """Broad phase over every free point (numpy grid), as a generator returning candidate pairs."""
        g = _grid_candidates(x_, tri_v, tri_card, query_verts, vert_card, r)
        while True:
            try:
                yield 0.8 * next(g)
            except StopIteration as done:
                pv_, pt_ = done.value
                break
        spv_, spt_ = np.zeros(0, np.int64), np.zeros(0, np.int64)   # collision: see collision_push
        side_ = side_of(pv_, pt_, x_)
        mv = mobility[pv_]
        w_ = mv / np.maximum(mv + tri_mobility[pt_], 1e-9) * s.collision_strength
        return pv_, pt_, side_, w_, spv_, spt_

    def run_scan(x_, base_progress, span):
        g = full_scan(x_)
        while True:
            try:
                frac = next(g)
            except StopIteration as done:
                return done.value
            state["progress"] = base_progress + span * frac
            yield

    if s.method == 'LAYER':
        yield from _layer_solve()
        return

    # ── Iterate (Simulate / wiggle) ──
    vel = np.zeros_like(x)
    cand = None
    settled_streak = 0
    iters = max(1, s.iterations)
    for it in range(iters):
        if state.get("stop"):
            break
        state.update(phase="Simulating", iteration=it + 1)
        x_prev = x.copy()

        # 1. Momentum
        if s.momentum > 0.0:
            x += vel * s.momentum

        # 2. Shape retention (root stiff -> tip free)
        x += (rest - x) * stiff

        # 3. Bend smoothing of the displacement field along card edges
        if s.smoothing > 0.0:
            disp = x - rest
            avg = _scatter_add(e0, disp[e1], n) + _scatter_add(e1, disp[e0], n)
            avg /= degree
            x = rest + disp + (avg - disp) * s.smoothing

        # 4. Edge lengths
        for _ in range(s.edge_iterations):
            d = x[e1] - x[e0]
            length = np.linalg.norm(d, axis=1)
            length[length < 1e-12] = 1e-12
            corr = d * (((length - rest_len) / length) * 0.5 * s.edge_stiffness)[:, None]
            delta = _scatter_add(e0, corr, n) - _scatter_add(e1, corr, n)
            x += delta / degree

        # 5. Contacts: BVH broad phase on scan iterations, vectorised narrow phase every step
        scanned = cand is None or it % s.full_scan_every == 0
        if scanned:
            cand = yield from run_scan(x, 0.05 + 0.95 * it / iters, 0.95 / iters)
        contacts = solve_contacts(x, *cand)
        crossings = resolve_crossings(x)
        contacts += crossings
        state["intersections"] = crossings

        # 6. Pins and clamp
        x[pinned] = rest[pinned]
        if max_offset > 0.0:
            disp = x - rest
            dl = np.linalg.norm(disp, axis=1)
            over = dl > max_offset
            x[over] = rest[over] + disp[over] * (max_offset / dl[over])[:, None]

        vel = x - x_prev
        moved = float(np.abs(vel).max()) if n else 0.0
        state.update(contacts=contacts, moved=moved, progress=0.05 + 0.95 * (it + 1) / iters)

        if (it + 1) % s.live_every == 0:
            _write_result(out_obj, key_name, x)

        # Only fresh scans can prove nothing overlaps any more
        if tolerance > 0.0 and scanned:
            if contacts == 0 and moved < tolerance:
                settled_streak += 1
                if settled_streak >= 2:
                    state["settled"] = True
                    break
            else:
                settled_streak = 0
        yield

    # ── Cleanup: resolve whatever is left at full strength (no shape pull-back) ──
    best_x, best_n = None, None
    if s.cleanup_passes > 0 and not state.get("stop"):
        state["phase"] = "Cleaning up"
        cand = yield from run_scan(x, 0.97, 0.02)
        for k in range(s.cleanup_passes):
            if k and k % 10 == 0:
                cand = yield from run_scan(x, 0.97, 0.02)
            pairs = crossing_pairs(x)
            # Pushes in a tight stack can make things worse for a while: keep the cleanest state
            if best_n is None or len(pairs) < best_n:
                best_x, best_n = x.copy(), len(pairs)
            found = solve_contacts(x, *cand) + resolve_crossings(x, pairs)
            x[pinned] = rest[pinned]
            if max_offset > 0.0:
                disp = x - rest
                dl = np.linalg.norm(disp, axis=1)
                over = dl > max_offset
                x[over] = rest[over] + disp[over] * (max_offset / dl[over])[:, None]
            if not found:
                break
            if k % 4 == 3:
                yield
        state["contacts"] = int(solve_contacts(x.copy(), *cand))
    left = len(crossing_pairs(x))
    if best_n is not None and best_n < left:
        x, left = best_x, best_n
    report_left(x)

    _write_result(out_obj, key_name, x)
    state.update(phase="Done", progress=1.0)


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_feather_fix_overlaps(Operator):
    bl_idname = "arantools.feather_fix_overlaps"
    bl_label = "Fix Overlaps"
    bl_description = (
        "Wiggle the generated feathers apart so they stop going through each other and through "
        "collision meshes, keeping the original shape as much as possible. Only visible feathers move; "
        "hidden ones stay put as obstacles. Result goes to a shape key; the guide is not changed. "
        "Runs in the background — Blender stays usable"
    )
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        return guide_obj is not None and guide_obj.name not in _RUNS

    def execute(self, context):
        # Blocking run (scripts / background); the panel uses invoke -> modal
        guide_obj = fc.get_feather_guide_from_context(context)
        state = {"started": time.monotonic(), "only_chains": _feather_select_targets(context, guide_obj),
                 "guide": guide_obj.name}
        try:
            for _ in simulate(guide_obj, state):
                pass
        except RuntimeError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, _summary(state))
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.window is None or bpy.app.background:
            return self.execute(context)
        guide_obj = fc.get_feather_guide_from_context(context)
        self._guide_name = guide_obj.name
        self._state = {"started": time.monotonic(), "only_chains": _feather_select_targets(context, guide_obj),
                       "guide": guide_obj.name}
        _RUNS[self._guide_name] = self._state
        self._gen = simulate(guide_obj, self._state)
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.01, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _end(self, context):
        context.window_manager.event_timer_remove(self._timer)
        _RUNS.pop(self._guide_name, None)
        if context.workspace is not None:
            context.workspace.status_text_set(None)
        _tag_redraw_all()

    def modal(self, context, event):
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}  # everything else keeps working while it runs

        guide_obj = bpy.data.objects.get(self._guide_name)
        cache = fc._RUNTIME_CACHE.get(self._guide_name)
        if guide_obj is None or (
            "gen_id" in self._state and cache is not None and cache.get("gen_id") != self._state["gen_id"]
        ):
            self._end(context)
            self.report({'WARNING'}, "Fix Overlaps stopped: the feathers were regenerated meanwhile.")
            return {'CANCELLED'}

        budget = get_settings(guide_obj).time_budget_ms / 1000.0
        t0 = time.monotonic()
        try:
            while time.monotonic() - t0 < budget:
                next(self._gen)
        except StopIteration:
            self._end(context)
            self.report({'INFO'}, _summary(self._state))
            return {'FINISHED'}
        except RuntimeError as exc:
            self._end(context)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        st = self._state
        if context.workspace is not None:
            context.workspace.status_text_set(
                f"Fix Overlaps: {st.get('progress', 0.0) * 100:.0f}%   {st.get('phase', '')}   "
                f"iteration {st.get('iteration', 0)}   contacts {st.get('contacts', 0)}"
            )
        _tag_redraw_all()
        return {'PASS_THROUGH'}


def _feather_select_targets(context, guide_obj):
    """In Feather Select: the picked feathers (all when none are picked). Otherwise None (= visible)."""
    if fc.is_in_feather_mode(guide_obj) and fc.get_feather_level(context) == 'FEATHER':
        picks = fc.get_picked_chains(guide_obj)
        return set(picks) if picks else set(range(len(fc._get_guide_chains_fast(guide_obj))))
    return None


_LAST_RESULT = {}  # guide name -> crossing triangle pairs left after the last run


def _summary(state):
    elapsed = time.monotonic() - state.get("started", time.monotonic())
    if "guide" in state and "intersections" in state:
        _LAST_RESULT[state["guide"]] = (int(state["intersections"]), int(state.get("stuck_pairs", 0)))
    how = "stopped" if state.get("stop") else ("settled" if state.get("settled") else "finished")
    stuck = state.get("stuck_pairs", 0)
    return (
        f"Fix Overlaps {how} after {state.get('iteration', 0)} iterations: "
        f"{state.get('intersections', 0)} crossing triangle pairs left"
        + (f", plus {stuck} between feathers that don't move (pinned / not picked)" if stuck else "")
        + f" ({elapsed:.1f}s)."
    )


class ARANTOOLS_OT_feather_fix_overlaps_stop(Operator):
    bl_idname = "arantools.feather_fix_overlaps_stop"
    bl_label = "Stop Fix Overlaps"
    bl_description = "Stop the running simulation and keep the result so far"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        run = _RUNS.get(guide_obj.name) if guide_obj else None
        if run is not None:
            run["stop"] = True
        return {'FINISHED'}


class ARANTOOLS_OT_feather_fix_overlaps_clear(Operator):
    bl_idname = "arantools.feather_fix_overlaps_clear"
    bl_label = "Remove Fix Overlaps"
    bl_description = "Delete the Fix Overlaps shape key (the feathers go back to the generated shape)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        out_obj = guide_obj.arantools_feather.output_object if guide_obj else None
        sk = out_obj.data.shape_keys if out_obj is not None else None
        kb = sk.key_blocks.get(get_settings(guide_obj).shape_key_name) if sk is not None else None
        if kb is None:
            return {'CANCELLED'}
        out_obj.shape_key_remove(kb)
        if len(out_obj.data.shape_keys.key_blocks) == 1:  # only Basis left
            out_obj.shape_key_clear()
        return {'FINISHED'}


# ============================================================================
# Per-feather layers
# ============================================================================

LAYER_ATTR = "feather_layer"   # EDGE INT on the guide: 0 = Auto, higher = on top
PIN_ATTR = "feather_fo_pin"    # EDGE INT on the guide: 1 = left out of Fix Overlaps (still an obstacle)
_ORDER = {}                    # guide name -> chains clicked so far in Layer by Clicks


def read_chain_int(guide_obj, name):
    """Per-feather (chain index) value of an EDGE INT guide attribute, 0 when missing. Read-only."""
    chains = fc._get_guide_chains_fast(guide_obj)
    if not chains:
        return np.zeros(0, dtype=np.int64)
    me = guide_obj.data
    first = [ec[0] if ec else -1 for _vc, ec in chains]
    if guide_obj.mode == 'EDIT':
        import bmesh
        bm = bmesh.from_edit_mesh(me)
        lyr = bm.edges.layers.int.get(name)
        if lyr is None:
            return np.zeros(len(chains), dtype=np.int64)
        bm.edges.ensure_lookup_table()
        return np.array([bm.edges[e][lyr] if 0 <= e < len(bm.edges) else 0 for e in first], dtype=np.int64)
    attr = me.attributes.get(name)
    if attr is None or attr.domain != 'EDGE':
        return np.zeros(len(chains), dtype=np.int64)
    vals = np.empty(len(me.edges), dtype=np.int32)
    attr.data.foreach_get("value", vals)
    return np.array([int(vals[e]) if 0 <= e < len(vals) else 0 for e in first], dtype=np.int64)


def write_chain_int(guide_obj, name, values):
    """Set an EDGE INT guide attribute per feather: `values` = {chain index: value}."""
    chains = fc._get_guide_chains_fast(guide_obj)
    me = guide_obj.data
    if guide_obj.mode == 'EDIT':
        import bmesh
        bm = bmesh.from_edit_mesh(me)
        lyr = bm.edges.layers.int.get(name) or bm.edges.layers.int.new(name)
        bm.edges.ensure_lookup_table()
        for ci, v in values.items():
            if 0 <= ci < len(chains):
                for ei in chains[ci][1]:
                    bm.edges[ei][lyr] = int(v)
        bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)
    else:
        attr = me.attributes.get(name) or me.attributes.new(name, 'INT', 'EDGE')
        for ci, v in values.items():
            if 0 <= ci < len(chains):
                for ei in chains[ci][1]:
                    attr.data[ei].value = int(v)


def read_layers(guide_obj):
    """Layer per feather (chain index), 0 = Auto. Read-only, safe in draw."""
    return read_chain_int(guide_obj, LAYER_ATTR)


def _write_layers(guide_obj, values):
    """Set the layer of feathers: `values` = {chain index: layer}."""
    write_chain_int(guide_obj, LAYER_ATTR, values)


def _layer_targets(context, guide_obj):
    """Feathers the layer buttons act on: the picks in Feather Select, else the selected feathers."""
    if fc.is_in_feather_mode(guide_obj) and fc.get_feather_level(context) == 'FEATHER':
        return fc.get_picked_chains(guide_obj)
    if guide_obj.mode == 'EDIT':
        return fc._get_selected_chain_indices(guide_obj)
    return []


class ARANTOOLS_OT_feather_set_layer(Operator):
    bl_idname = "arantools.feather_set_layer"
    bl_label = "Set Feather Layer"
    bl_description = ("Give the picked feathers a layer: higher goes on top in Fix Overlaps. "
                      "0 = Auto (whichever is already on top over most of the overlap)")
    bl_options = {'REGISTER', 'UNDO'}

    value: IntProperty(name="Layer", default=1, soft_min=0,
                       description="Layer to set (or, Relative, to add; the result never goes below 0 = Auto)")
    relative: BoolProperty(name="Relative", default=False, description="Add to each feather's layer")

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        targets = _layer_targets(context, guide_obj) if guide_obj else []
        if not targets:
            self.report({'WARNING'}, "Pick (or select) feathers first.")
            return {'CANCELLED'}
        cur = read_layers(guide_obj)
        _write_layers(guide_obj, {c: max(0, (int(cur[c]) if c < len(cur) else 0) + self.value) if self.relative
                                  else self.value for c in targets})
        fc._tag_view3d_redraw(None, context)
        return {'FINISHED'}


class ARANTOOLS_OT_feather_clear_layers(Operator):
    bl_idname = "arantools.feather_clear_layers"
    bl_label = "All Layers to Auto"
    bl_description = "Set every feather of this Feather Object back to Auto (layer 0)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        if guide_obj is None:
            return {'CANCELLED'}
        _write_layers(guide_obj, {c: 0 for c in range(len(fc._get_guide_chains_fast(guide_obj)))})
        fc._tag_view3d_redraw(None, context)
        return {'FINISHED'}


class ARANTOOLS_OT_feather_fo_pin(Operator):
    bl_idname = "arantools.feather_fo_pin"
    bl_label = "Pin Feathers"
    bl_description = ("Pinned feathers are left out of Fix Overlaps: they never move, and the others "
                      "make room around them")
    bl_options = {'REGISTER', 'UNDO'}

    pin: BoolProperty(name="Pin", default=True)

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        targets = _layer_targets(context, guide_obj) if guide_obj else []
        if not targets:
            self.report({'WARNING'}, "Pick (or select) feathers first.")
            return {'CANCELLED'}
        write_chain_int(guide_obj, PIN_ATTR, {c: int(self.pin) for c in targets})
        fc._tag_view3d_redraw(None, context)
        return {'FINISHED'}


class ARANTOOLS_OT_feather_fo_pick_pinned(Operator):
    bl_idname = "arantools.feather_fo_pick_pinned"
    bl_label = "Pick Pinned Feathers"
    bl_description = "Pick the feathers pinned out of Fix Overlaps (Feather Select)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        return guide_obj is not None and fc.is_in_feather_mode(guide_obj) and fc.get_feather_level(context) == 'FEATHER'

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        pins = read_chain_int(guide_obj, PIN_ATTR)
        fc._set_picked(guide_obj, [int(c) for c in np.nonzero(pins > 0)[0]], context)
        return {'FINISHED'}


def _order_click(context, guide_obj, c_idx):
    """Layer by Clicks: the clicked feather goes next in the order; all clicked so far are renumbered."""
    clicked = _ORDER.setdefault(guide_obj.name, [])
    if c_idx in clicked:
        clicked.remove(c_idx)
    clicked.append(c_idx)
    seq = list(reversed(clicked)) if get_settings(guide_obj).order_top_first else clicked
    _write_layers(guide_obj, {c: i + 1 for i, c in enumerate(seq)})


class ARANTOOLS_OT_feather_layer_by_clicks(Operator):
    bl_idname = "arantools.feather_layer_by_clicks"
    bl_label = "Layer by Clicks"
    bl_description = ("Click feathers one after the other in Feather Select: each one is layered after the "
                      "previous (layers 1, 2, 3...). Click Done when finished")
    bl_options = {'REGISTER', 'UNDO'}

    stop: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        return guide_obj is not None and (
            guide_obj.name in _ORDER
            or (fc.is_in_feather_mode(guide_obj) and fc.get_feather_level(context) == 'FEATHER'))

    def execute(self, context):
        guide_obj = fc.get_feather_guide_from_context(context)
        if self.stop or guide_obj.name in _ORDER:
            _ORDER.pop(guide_obj.name, None)
            fc.CLICK_HOOKS.pop(guide_obj.name, None)
        else:
            _ORDER[guide_obj.name] = []
            fc.CLICK_HOOKS[guide_obj.name] = _order_click
        fc._tag_view3d_redraw(None, context)
        return {'FINISHED'}


_LABELS_KEY = "arantools_feather_layer_labels"


def _draw_layer_labels():
    """Layer number on every feather (and mirror copy) in Feather Select."""
    import blf
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    context = bpy.context
    try:
        guide_obj = fc.get_feather_guide_from_context(context)
    except Exception:
        return
    if guide_obj is None:
        return
    if not fc.is_in_feather_mode(guide_obj):
        # Left Feather Select: Layer by Clicks ends with it
        if _ORDER.pop(guide_obj.name, None) is not None:
            fc.CLICK_HOOKS.pop(guide_obj.name, None)
        return
    if fc.get_feather_level(context) != 'FEATHER':
        return
    ordering = guide_obj.name in _ORDER
    if not (get_settings(guide_obj).show_layers or ordering):
        return
    layers = read_layers(guide_obj)
    pins = read_chain_int(guide_obj, PIN_ATTR)
    if not ordering and not (layers > 0).any() and not (pins > 0).any():
        return
    out_obj = guide_obj.arantools_feather.output_object
    cache = fc._RUNTIME_CACHE.get(guide_obj.name)
    if out_obj is None or not cache:
        return
    co = fc.displayed_card_coords(out_obj)
    mw = np.array(out_obj.matrix_world)
    region, rv3d = context.region, context.region_data
    if region is None or rv3d is None:
        return
    size = int(13 * context.preferences.system.ui_scale)
    blf.size(0, size)
    blf.enable(0, blf.SHADOW)
    blf.shadow(0, 3, 0.0, 0.0, 0.0, 0.9)
    for rng in list(cache.get("chain_ranges") or []) + list(cache.get("mirror_ranges") or []):
        c_idx, v0, v1 = rng[0], rng[1], rng[2]
        if v1 > len(co) or c_idx >= len(layers):
            continue
        val = int(layers[c_idx])
        pinned_f = c_idx < len(pins) and pins[c_idx] > 0
        if val <= 0 and not ordering and not pinned_f:
            continue
        p = co[v0:v1].mean(axis=0) @ mw[:3, :3].T + mw[:3, 3]
        xy = location_3d_to_region_2d(region, rv3d, Vector(p.tolist()))
        if xy is None:
            continue
        text = (str(val) if val > 0 else ("" if pinned_f and not ordering else "A")) + (" P" if pinned_f else "")
        w, h = blf.dimensions(0, text)
        if pinned_f:
            blf.color(0, 1.0, 0.55, 0.55, 1.0)   # pinned: light red
        else:
            blf.color(0, 1.0, 1.0, 1.0, 1.0 if val > 0 else 0.45)
        blf.position(0, xy.x - w * 0.5, xy.y - h * 0.5, 0)
        blf.draw(0, text)
    blf.disable(0, blf.SHADOW)


def _install_layer_labels():
    old = bpy.app.driver_namespace.pop(_LABELS_KEY, None)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass
    bpy.app.driver_namespace[_LABELS_KEY] = bpy.types.SpaceView3D.draw_handler_add(
        _draw_layer_labels, (), 'WINDOW', 'POST_PIXEL')


def _uninstall_layer_labels():
    old = bpy.app.driver_namespace.pop(_LABELS_KEY, None)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass


def _draw_collision_ui(layout, s, guide_obj):
    coll = layout.column(align=True)
    coll.prop(s, "use_collision")
    sub = coll.column(align=True)
    sub.enabled = s.use_collision
    sub.prop(s, "collision_collection", text="")
    if s.collision_collection is None:
        body = _body_object(guide_obj)
        hint = sub.row()
        hint.enabled = False
        hint.label(text=f"Using {body.name}" if body else "No collection and no Body / Surface mesh",
                   icon='MESH_DATA' if body else 'INFO')
    sub.prop(s, "collision_start", slider=True)
    sub.prop(s, "collision_gap_rel", text="Collision Gap (× length)")


def draw_layers_ui(layout, context, guide_obj):
    """Layering controls: layer for the picked feathers, Layer by Clicks, labels."""
    s = get_settings(guide_obj)
    col = layout.column(align=True)
    col.label(text="Layering", icon='SORTSIZE')
    if guide_obj.name in _ORDER:
        n = len(_ORDER[guide_obj.name])
        info = col.row()
        info.alert = True
        info.label(text=f"Click feathers {'top → bottom' if s.order_top_first else 'bottom → top'}  ({n} so far)")
        col.operator("arantools.feather_layer_by_clicks", text="Done", icon='CHECKMARK').stop = True
        col.prop(s, "order_top_first")
        return
    targets = _layer_targets(context, guide_obj)
    layers = read_layers(guide_obj)
    vals = sorted({int(layers[c]) for c in targets if c < len(layers)})
    note = col.row()
    note.enabled = False
    if not targets:
        note.label(text="Pick feathers to set their layer")
    elif len(vals) == 1:
        note.label(text=f"{len(targets)} picked: layer {vals[0] if vals[0] else 'Auto'}")
    else:
        note.label(text=f"{len(targets)} picked: layers {vals[0]}–{vals[-1]}")
    row = col.row(align=True)
    row.enabled = bool(targets)
    row.prop(s, "layer_value", text="Layer")
    row.operator("arantools.feather_set_layer", text="Set").value = s.layer_value
    op = row.operator("arantools.feather_set_layer", text="", icon='TRIA_UP')
    op.value, op.relative = 1, True
    op = row.operator("arantools.feather_set_layer", text="", icon='TRIA_DOWN')
    op.value, op.relative = -1, True
    row.operator("arantools.feather_set_layer", text="Auto").value = 0
    pins = read_chain_int(guide_obj, PIN_ATTR)
    n_pins = int((pins > 0).sum())
    row = col.row(align=True)
    row.enabled = bool(targets)
    row.operator("arantools.feather_fo_pin", text="Pin", icon='PINNED').pin = True
    row.operator("arantools.feather_fo_pin", text="Unpin", icon='UNPINNED').pin = False
    sub = row.row(align=True)
    sub.enabled = n_pins > 0
    sub.operator("arantools.feather_fo_pick_pinned", text=f"Pick Pinned ({n_pins})")
    row = col.row(align=True)
    row.operator("arantools.feather_layer_by_clicks", text="Layer by Clicks", icon='RESTRICT_SELECT_OFF')
    row.prop(s, "show_layers", text="", icon='HIDE_OFF' if s.show_layers else 'HIDE_ON')
    row.operator("arantools.feather_clear_layers", text="", icon='LOOP_BACK')


# ============================================================================
# Panel section
# ============================================================================

def draw_fix_overlaps_ui(layout, context, guide_obj):
    s = get_settings(guide_obj)
    out_obj = guide_obj.arantools_feather.output_object
    box = layout.box()
    col = box.column(align=True)
    col.label(text="Fix Overlaps", icon='PHYSICS')
    only = _feather_select_targets(context, guide_obj)
    note = col.row()
    note.enabled = False
    if only is not None:
        picked = fc.get_picked_chains(guide_obj)
        note.label(text=f"Runs on the {len(picked)} picked feathers" if picked else "Runs on all feathers (none picked)")
    else:
        note.label(text="Runs on the visible feathers (all when none are)")
    last = _LAST_RESULT.get(guide_obj.name)
    if last is not None and guide_obj.name not in _RUNS:
        left, stuck = last
        res = col.row()
        res.alert = left > 0
        res.label(text="Last run: no crossing cards" if left == 0 else f"Last run: {left} crossing triangle pairs left",
                  icon='CHECKMARK' if left == 0 else 'ERROR')
        if stuck:
            st_row = col.row()
            st_row.enabled = False
            st_row.label(text=f"+ {stuck} between feathers that don't move (pinned / not picked)", icon='PINNED')

    run = _RUNS.get(guide_obj.name)
    if run is not None:
        col.progress(
            factor=run.get("progress", 0.0), type='BAR',
            text=f"{run.get('phase', '')}  {run.get('progress', 0.0) * 100:.0f}%",
        )
        stat = col.row(align=True)
        stat.enabled = False
        total = s.layer_passes if s.method == 'LAYER' else s.iterations
        stat.label(text=f"{'Pass' if s.method == 'LAYER' else 'Iteration'} {run.get('iteration', 0)} / {total}"
                        f"   •   {run.get('contacts', 0)} contacts")
        if "simulated_points" in run:
            stat2 = col.row(align=True)
            stat2.enabled = False
            stat2.label(text=f"{run['simulated_points']} visible points simulated")
        col.separator(factor=0.3)
        col.operator("arantools.feather_fix_overlaps_stop", text="Stop (keep result)", icon='CANCEL')
        return

    col.row(align=True).prop(s, "method", expand=True)
    row = col.row(align=True)
    row.scale_y = 1.3
    row.operator("arantools.feather_fix_overlaps", text="Fix Overlaps", icon='PLAY')
    sk = out_obj.data.shape_keys if out_obj is not None and out_obj.data is not None else None
    kb = sk.key_blocks.get(s.shape_key_name) if sk is not None else None
    if kb is not None:
        row.operator("arantools.feather_fix_overlaps_clear", text="", icon='TRASH')
        col.prop(kb, "value", text="Result Blend", slider=True)

    col.separator(factor=0.4)
    draw_layers_ui(box, context, guide_obj)
    col = box.column(align=True)
    col.separator(factor=0.4)
    col.prop(s, "show_settings", icon='TRIA_DOWN' if s.show_settings else 'TRIA_RIGHT', emboss=False)
    if not s.show_settings:
        return

    layer = s.method == 'LAYER'
    shape = box.column(align=True)
    shape.label(text="Keep Shape")
    shape.prop(s, "pin_base")
    sub = shape.row(align=True)
    sub.enabled = s.pin_base
    sub.prop(s, "pin_length", slider=True)
    if layer:
        shape.prop(s, "smoothing", slider=True)
        shape.prop(s, "max_offset_rel", text="Max Offset (× length)")
        cont = box.column(align=True)
        cont.label(text="Feather Contacts")
        cont.prop(s, "gap_rel", text="Gap (× length)")
        cont.prop(s, "search_rel", text="Search (× length)")
        cont.prop(s, "layer_seed")
        _draw_collision_ui(box, s, guide_obj)
        solver = box.column(align=True)
        solver.label(text="Solver")
        solver.prop(s, "layer_passes")
        solver.prop(s, "time_budget_ms")
        solver.prop(s, "live_every")
        solver.prop(s, "start_from_current")
        solver.prop(s, "shape_key_name")
        return
    shape.prop(s, "root_stiffness", slider=True)
    shape.prop(s, "tip_stiffness", slider=True)
    shape.prop(s, "stiffness_falloff")
    shape.prop(s, "smoothing", slider=True)
    shape.prop(s, "edge_stiffness", slider=True)
    shape.prop(s, "edge_iterations")
    shape.prop(s, "max_offset_rel", text="Max Offset (× length)")

    cont = box.column(align=True)
    cont.label(text="Feather Contacts")
    cont.prop(s, "gap_rel", text="Gap (× length)")
    cont.prop(s, "search_rel", text="Search (× length)")
    cont.prop(s, "collision_strength", slider=True)
    cont.prop(s, "layer_seed")

    _draw_collision_ui(box, s, guide_obj)

    solver = box.column(align=True)
    solver.label(text="Solver")
    solver.prop(s, "iterations")
    solver.prop(s, "momentum", slider=True)
    solver.prop(s, "tolerance_rel", text="Settled (× length)")
    solver.prop(s, "full_scan_every")
    solver.prop(s, "cleanup_passes")
    solver.prop(s, "time_budget_ms")
    solver.prop(s, "live_every")
    solver.prop(s, "start_from_current")
    solver.prop(s, "shape_key_name")


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_FixOverlaps,
    ARANTOOLS_OT_feather_fix_overlaps,
    ARANTOOLS_OT_feather_fix_overlaps_stop,
    ARANTOOLS_OT_feather_fix_overlaps_clear,
    ARANTOOLS_OT_feather_set_layer,
    ARANTOOLS_OT_feather_clear_layers,
    ARANTOOLS_OT_feather_layer_by_clicks,
    ARANTOOLS_OT_feather_fo_pin,
    ARANTOOLS_OT_feather_fo_pick_pinned,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.arantools_fix_overlaps = PointerProperty(type=ARANTOOLS_PG_FixOverlaps)
    if not bpy.app.background:
        _install_layer_labels()


def unregister():
    _RUNS.clear()
    for name in list(_ORDER):
        fc.CLICK_HOOKS.pop(name, None)
    _ORDER.clear()
    _uninstall_layer_labels()
    if hasattr(bpy.types.Object, "arantools_fix_overlaps"):
        del bpy.types.Object.arantools_fix_overlaps
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
