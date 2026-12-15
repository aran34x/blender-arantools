"""
Tree Wood Generator — builds the wood mesh from a baked skeleton in
Python (replaces the Tubes + Branch UV geonode modifiers).

Input: a skeleton mesh that tree_branch.bake_skeleton has stamped
(radius, branch_t, branch_base_x/y/z, parent junction, …) plus its root
vertex index.

Per branch (parent first):
  * Path = skeleton vertices of the branch. A child branch's path starts
    at its parent junction vertex (the end of the deleted bridge edge).
  * Optional Catmull-Rom subdivision between skeleton vertices.
  * WELD (child branches): the path is trimmed to where it leaves the
    parent tube, and every vertex of the base ring is slid along the
    child's direction onto the parent's bark (ray vs parent cylinder),
    then pushed in a hair so there's no crack. The base sits exactly on
    the parent surface: no poke-through, no gap, no collar.
  * FLARE: rings near the base widen (1 + flare·(1-d/len)²) so the joint
    reads as grown.
  * Rings use parallel-transport frames (no twisting). Tips collapse to a
    point when the radius reaches 0, else get a cap. The trunk base is
    capped; child bases are open (they sit on the parent).

Every branch is its own mesh island, which the encoding needs (one
UVMap2.U value per branch).

Encoding written (matches tree_uv_geonode.py exactly):
  POINT  : branch_t, branch_id, branch_depth, branch_base_x/y/z, radius
           (the Leaves UV geonode samples branch_t / branch_base_*).
  CORNER : UVMap   bark UVs (U around, V along; created first → TexCoord 0)
           UVMap1  (branch_base_x, branch_base_y + PIVOT_Y_OFFSET)
           UVMap2  (branch_base_z, tree_max_z)
           UVMap3  (0, 1)
           Attribute (FLOAT_COLOR): trunk (0.0001,0,0,1),
                                    branch (0.001,0,0,branch_t)
"""

import math
import bmesh
import bpy
from mathutils import Vector

from . import tree_branch as _tb


# Must match tree_uv_geonode.py (UVMap1.V = branch_base_y + 1).
PIVOT_Y_OFFSET = 1.0
TRUNK_COLOR = (0.0001, 0.0, 0.0, 1.0)
BRANCH_R = 0.001

WOOD_FLAG = "arantools_generated_wood"   # custom prop on the wood object


class GenSettings:
    """Plain settings bag so LODs can override individual values."""
    def __init__(self, props=None, **over):
        p = props
        self.sides = getattr(p, "wood_sides", 8)
        self.subdiv = getattr(p, "wood_subdiv", 1)
        self.thickness = getattr(p, "wood_thickness", 1.0)
        self.weld = getattr(p, "wood_weld", True)
        self.flare = getattr(p, "wood_flare", 0.35)
        self.flare_len = getattr(p, "wood_flare_length", 2.0)
        self.uv_scale = getattr(p, "wood_uv_scale", 1.0)
        self.weld_segments = getattr(p, "wood_weld_segments", 4)
        self.spread_top = getattr(p, "wood_spread_top", 0.5)
        self.spread_bottom = getattr(p, "wood_spread_bottom", 0.25)
        self.normal_blend = getattr(p, "wood_normal_blend", 0.85)
        self.connect = getattr(p, "wood_connect", True)
        self.weld_smooth = getattr(p, "wood_weld_smooth", 3)
        self.twig_mat_below = getattr(p, "wood_twig_material_below", 0.0)
        self.prune = 0.0          # fraction of trunk radius (LODs)
        for k, v in over.items():
            setattr(self, k, v)
        self.sides = max(3, int(self.sides))
        self.subdiv = max(0, int(self.subdiv))


# ============================================================================
# Small geometry helpers
# ============================================================================

def _catmull(p0, p1, p2, p3, s):
    s2, s3 = s * s, s * s * s
    return 0.5 * ((2 * p1) + (-p0 + p2) * s
                  + (2 * p0 - 5 * p1 + 4 * p2 - p3) * s2
                  + (-p0 + 3 * p1 - 3 * p2 + p3) * s3)


def _perp(t):
    a = Vector((0, 0, 1)) if abs(t.z) < 0.9 else Vector((1, 0, 0))
    n = a - t * a.dot(t)
    return n.normalized()


def _ray_cylinder_far(o, d, a, u, length, r, lo_pad=None):
    """Line o + s·d vs the finite cylinder (axis a + w·u, w∈[0,len],
    radius r). Returns the LARGER root s (the surface facing the child),
    or None. The axial range is padded (by r, or lo_pad below the start)
    so junctions at a segment end still hit."""
    w = o - a
    dp = d - u * d.dot(u)
    wp = w - u * w.dot(u)
    A = dp.dot(dp)
    if A < 1e-12:
        return None
    B = 2 * dp.dot(wp)
    C = wp.dot(wp) - r * r
    disc = B * B - 4 * A * C
    if disc < 0:
        return None
    s = (-B + math.sqrt(disc)) / (2 * A)
    axial = (o + d * s - a).dot(u)
    if axial < -(r if lo_pad is None else lo_pad) or axial > length + r:
        return None
    return s


def _surface_normal(p, a, u):
    """Outward normal of the cylinder with axis a + w·u at point p."""
    v = p - a
    v = v - u * v.dot(u)
    return v.normalized() if v.length_squared > 1e-12 else None


def _smooth(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def _dist_to_segment(p, a, b):
    ab = b - a
    L2 = ab.length_squared
    if L2 < 1e-12:
        return (p - a).length
    t = max(0.0, min(1.0, (p - a).dot(ab) / L2))
    return (p - (a + ab * t)).length


# ============================================================================
# Skeleton reading
# ============================================================================

def _read_point_attr(mesh, name, default=0.0):
    a = mesh.attributes.get(name)
    n = len(mesh.vertices)
    if a is None or a.domain != 'POINT':
        return [default] * n
    out = [default] * n
    a.data.foreach_get("value", out)
    return out


def read_skeleton(skel_obj, root_index):
    mesh = skel_obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    branches = _tb._build_branches(bm, bm.verts[root_index])
    co = [v.co.copy() for v in bm.verts]
    bm.free()
    return {
        "branches": branches,
        "co": co,
        "radius": _read_point_attr(mesh, "radius", 0.0),
        "t": _read_point_attr(mesh, "branch_t", 0.0),
        "bx": _read_point_attr(mesh, "branch_base_x", 0.0),
        "by": _read_point_attr(mesh, "branch_base_y", 0.0),
        "bz": _read_point_attr(mesh, "branch_base_z", 0.0),
    }


# ============================================================================
# Generator
# ============================================================================

def _branch_path(b, sk, cfg):
    """Return [(pos, radius, t)] along the branch, child paths starting
    at the parent junction, with Catmull-Rom subdivision."""
    co, rad, tt = sk["co"], sk["radius"], sk["t"]
    th = cfg.thickness
    pts = [(co[i].copy(), rad[i] * th, tt[i]) for i in b["vert_indices"]]
    if b["entry_vert_idx"] >= 0:
        j = b["entry_vert_idx"]
        pts.insert(0, (co[j].copy(), pts[0][1], 0.0))
    if cfg.subdiv <= 0 or len(pts) < 2:
        return pts
    out = []
    P = [p[0] for p in pts]
    n = len(P)
    for i in range(n - 1):
        out.append(pts[i])
        p0 = P[i - 1] if i > 0 else P[i] * 2 - P[i + 1]
        p3 = P[i + 2] if i + 2 < n else P[i + 1] * 2 - P[i]
        straight = (i == 0 and b["entry_vert_idx"] >= 0)
        for k in range(1, cfg.subdiv + 1):
            s = k / (cfg.subdiv + 1)
            pos = (P[i].lerp(P[i + 1], s) if straight
                   else _catmull(p0, P[i], P[i + 1], p3, s))
            r = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * s
            t = pts[i][2] + (pts[i + 1][2] - pts[i][2]) * s
            out.append((pos, r, t))
    out.append(pts[-1])
    return out


def _resample_at(path, cum, s):
    """Point on the path at arc length s."""
    for i in range(len(path) - 1):
        if cum[i + 1] >= s:
            seg = cum[i + 1] - cum[i]
            f = 0.0 if seg < 1e-12 else (s - cum[i]) / seg
            a, b = path[i], path[i + 1]
            return (a[0].lerp(b[0], f), a[1] + (b[1] - a[1]) * f,
                    a[2] + (b[2] - a[2]) * f)
    return path[-1]


def _cum_len(path):
    cum = [0.0]
    for i in range(1, len(path)):
        cum.append(cum[-1] + (path[i][0] - path[i - 1][0]).length)
    return cum


def skeleton_segments(skel_obj, root_index, thickness=1.0):
    """[(branch_id, depth, a, b, radius_a, radius_b)] for every edge of
    every branch (incl. the bridge edge from the parent junction). Used
    by the leaves planner to grow twigs off the nearest branch."""
    sk = read_skeleton(skel_obj, root_index)
    co, rad = sk["co"], sk["radius"]
    out = []
    for b in sk["branches"]:
        idx = list(b["vert_indices"])
        if b["entry_vert_idx"] >= 0:
            idx.insert(0, b["entry_vert_idx"])
        for i in range(len(idx) - 1):
            out.append((b["id"], b["depth"], co[idx[i]], co[idx[i + 1]],
                        rad[idx[i]] * thickness, rad[idx[i + 1]] * thickness))
    return out


def generate(skel_obj, root_index, cfg, twigs=None):
    """Build the wood geometry. Returns a dict of plain lists ready for
    write_mesh(): verts, faces, point attrs and per-corner data.

    twigs: optional extra branches from the leaves planner, dicts with
    parent_id, depth, q (start on the parent axis), mid, anchor (tip),
    radius, seg_a / seg_b / parent_r (parent cylinder for the weld)."""
    sk = read_skeleton(skel_obj, root_index)
    branches = sk["branches"]
    co, rad = sk["co"], sk["radius"]
    trunk_r = max(1e-6, rad[branches[0]["vert_indices"][0]] * cfg.thickness)

    # Pruning (LODs): a branch thinner than prune·trunk at its start goes,
    # and so do all its descendants.
    pruned = set()
    for b in branches:
        if b["parent_id"] in pruned:
            pruned.add(b["id"])
            continue
        if b["parent_id"] >= 0 and cfg.prune > 0:
            r0 = rad[b["vert_indices"][0]] * cfg.thickness
            if r0 < cfg.prune * trunk_r:
                pruned.add(b["id"])

    # Each skeleton vertex → (branch, position in branch) for parent axes.
    owner = {}
    for b in branches:
        for k, vi in enumerate(b["vert_indices"]):
            owner[vi] = (b, k)

    S = cfg.sides
    verts, faces = [], []
    p_t, p_id, p_depth, p_bx, p_by, p_bz, p_rad = [], [], [], [], [], [], []
    p_nrm = []
    f_uv, f_kind = [], []          # per face: list of (u,v) per corner, kind

    items = []
    for b in branches:
        if b["id"] in pruned:
            continue
        path = _branch_path(b, sk, cfg)
        if len(path) < 2:
            continue
        has_parent = b["entry_vert_idx"] >= 0

        # ── Parent cylinders around the junction ──────────────────────
        # (a, u, length, radius, lo_pad): the parent's segments at the
        # junction. A junction at the parent's FIRST vertex (roots at the
        # trunk base) has no bark around it: no weld projection there —
        # the branch starts inside the parent's capped base and Connect's
        # union cuts it in.
        cyls = []
        pdir = None
        if has_parent:
            j = b["entry_vert_idx"]
            pb, pk = owner.get(j, (None, None))
            pr = rad[j] * cfg.thickness
            if pb is not None and pr > 1e-6 and pk > 0:
                chain = pb["vert_indices"]
                for nk in (pk - 1, pk + 1):
                    if 0 <= nk < len(chain):
                        a = co[j]
                        bpos = co[chain[nk]]
                        L = (bpos - a).length
                        if L > 1e-9:
                            cyls.append((a, (bpos - a) / L, L, pr,
                                         0.6 * pr if pk == 0 else pr))
                if pk + 1 < len(chain):
                    pdir = (co[chain[pk + 1]] - co[j]).normalized()
                elif pk > 0:
                    pdir = (co[j] - co[chain[pk - 1]]).normalized()
        v0 = b["vert_indices"][0]
        items.append({"id": b["id"], "depth": b["depth"], "path": path,
                      "has_parent": has_parent, "cyls": cyls, "pdir": pdir,
                      "pivot": (sk["bx"][v0], sk["by"][v0], sk["bz"][v0])})

    # ── Twigs from the leaves planner ─────────────────────────────────
    next_id = len(branches)
    for tw in (twigs or ()):
        if tw["parent_id"] in pruned:
            continue
        if cfg.prune > 0 and tw["radius"] < cfg.prune * trunk_r:
            continue
        r = tw["radius"]
        if "path" in tw:
            path = [(p.copy(), pr_, pt) for p, pr_, pt in tw["path"]]
        else:
            path = [(tw["q"].copy(), r, 0.0),
                    (tw["mid"].copy(), r * 0.6, 0.5),
                    (tw["anchor"].copy(), 0.0, 1.0)]
        a, bb = tw["seg_a"], tw["seg_b"]
        L = (bb - a).length
        cyls = ([(a, (bb - a) / L, L, tw["parent_r"], tw["parent_r"])]
                if L > 1e-9 else [])
        q = path[0][0]
        # Twigs are cheap: few sides, no flare rings.
        items.append({"id": next_id, "depth": tw["depth"], "path": path,
                      "has_parent": True, "cyls": cyls,
                      "pdir": (bb - a).normalized() if L > 1e-9 else None,
                      "pivot": (q.x, q.y, q.z),
                      "sides": min(cfg.sides, 4), "flare": False})
        next_id += 1

    for it in items:
        path, has_parent, cyls = it["path"], it["has_parent"], it["cyls"]
        S = it.get("sides", cfg.sides)

        # ── Weld: start the tube where the path leaves the parent ─────
        cum = _cum_len(path)
        # With Connect the branch keeps starting at the junction point,
        # inside its parent; the union cuts it in cleanly (a trimmed,
        # capped base would poke out of the curved bark).
        if has_parent and cfg.weld and cyls and not cfg.connect:
            def inside(p):
                return any(_dist_to_segment(p, a, a + u * L) < r
                           for a, u, L, r, _lp in cyls)
            s_exit = None
            steps = max(8, len(path) * 4)
            for k in range(1, steps + 1):
                s = cum[-1] * k / steps
                if not inside(_resample_at(path, cum, s)[0]):
                    lo, hi = cum[-1] * (k - 1) / steps, s
                    for _ in range(20):
                        mid = (lo + hi) * 0.5
                        if inside(_resample_at(path, cum, mid)[0]):
                            lo = mid
                        else:
                            hi = mid
                    s_exit = hi
                    break
            if s_exit is not None and s_exit < cum[-1] * 0.95:
                start = _resample_at(path, cum, s_exit)
                # Keep the radius the branch has at its junction.
                start = (start[0], path[0][1], 0.0)
                path = [start] + [p for p, c in zip(path, cum)
                                  if c > s_exit + 1e-6]
                cum = _cum_len(path)

        # ── Weld region: Weld Segments rings over Weld Distance ───────
        r_base = max(path[0][1], 1e-6)
        welding = (has_parent and cfg.weld and bool(cyls)
                   and not cfg.connect)
        wl = 0.0
        if has_parent and cfg.flare_len > 0:
            wl = min(cfg.flare_len * r_base, cum[-1] * 0.5)
        if wl > 0 and (welding or (it.get("flare", True) and cfg.flare > 0)):
            segs_n = max(1, int(cfg.weld_segments)) if welding else 3
            extra = [wl * k / segs_n for k in range(1, segs_n + 1)]
            have = [c for c in cum]
            new = [(_resample_at(path, cum, s), s) for s in extra
                   if 1e-6 < s < cum[-1]
                   and all(abs(s - h) > wl * 0.05 for h in have)]
            merged = list(zip(path, cum)) + new
            merged.sort(key=lambda x: x[1])
            path = [m[0] for m in merged]
            cum = [m[1] for m in merged]
            if it.get("flare", True) and cfg.flare > 0:
                path = [(p, r * (1 + cfg.flare * (1 - c / wl) ** 2)
                         if c < wl else r, t)
                        for (p, r, t), c in zip(path, cum)]

        # ── Frames (parallel transport) ───────────────────────────────
        P = [p[0] for p in path]
        n = len(P)
        T = []
        for i in range(n):
            if i == 0:
                d = P[1] - P[0]
            elif i == n - 1:
                d = P[i] - P[i - 1]
            else:
                d = ((P[i] - P[i - 1]).normalized()
                     + (P[i + 1] - P[i]).normalized())
                if d.length_squared < 1e-12:
                    d = P[i + 1] - P[i]
            T.append(d.normalized() if d.length_squared > 1e-12
                     else Vector((0, 0, 1)))
        N = [_perp(T[0])]
        for i in range(1, n):
            q = T[i - 1].rotation_difference(T[i])
            nn = q @ N[-1]
            nn = (nn - T[i] * nn.dot(T[i]))
            N.append(nn.normalized() if nn.length_squared > 1e-12
                     else _perp(T[i]))

        # ── Branch constants ──────────────────────────────────────────
        bx, by, bz = it["pivot"]
        depth = it["depth"]
        bid = it["id"]

        def add_vert(pos, r, t, nrm):
            verts.append(pos)
            p_nrm.append(nrm)
            p_t.append(t)
            p_id.append(bid)
            p_depth.append(depth)
            p_bx.append(bx)
            p_by.append(by)
            p_bz.append(bz)
            p_rad.append(r)
            return len(verts) - 1

        tip_point = path[-1][1] < 1e-5
        ring_count = n - 1 if tip_point else n
        rings = []
        for i in range(ring_count):
            pos, r, t = path[i]
            Bv = T[i].cross(N[i])
            ring = []
            for k in range(S):
                ang = 2 * math.pi * k / S
                off = N[i] * math.cos(ang) + Bv * math.sin(ang)
                ring.append(add_vert(pos + off * r, r, t, off.copy()))
            rings.append(ring)

        # ── Weld (SpeedTree style) ────────────────────────────────────
        # Ring 0 is projected onto the parent bark (all-or-nothing, so it
        # can't come out jagged). Every ring inside the weld region is
        # spread along the parent (top / bottom) and pulled towards the
        # bark by (1 - f)², f = distance / Weld Distance → a concave
        # fillet. Normals start as the parent's surface normal and blend
        # back to the branch's own normal over the region.
        if welding and wl > 0:
            d = T[0]
            sink = 0.03 * cyls[0][3]
            first_seg = max((path[1][0] - path[0][0]).length, 1e-6)
            up = None
            if it.get("pdir") is not None:
                up = it["pdir"] - d * it["pdir"].dot(d)
                up = up.normalized() if up.length_squared > 1e-8 else None

            def hit(o):
                best = None
                for a_, u_, L_, r_, lp_ in cyls:
                    s_ = _ray_cylinder_far(o, d, a_, u_, L_, r_, lp_)
                    if s_ is not None and (best is None or s_ > best[0]):
                        best = (s_, a_, u_)
                return best

            for i, ring in enumerate(rings):
                f = cum[i] / wl if wl > 0 else 1.0
                if f >= 1.0:
                    break
                ring_center = path[i][0]
                pull = (1.0 - f) ** 2
                blend = cfg.normal_blend * (1.0 - _smooth(f))
                new_pos = []
                for vi in ring:
                    o = verts[vi]
                    if up is not None:
                        off = o - ring_center
                        along = off.dot(up)
                        k_ = cfg.spread_top if along > 0 else cfg.spread_bottom
                        o = o + up * (along * k_ * (1.0 - f))
                    h = hit(o)
                    if h is None or not (-6 * cyls[0][3] < h[0] < first_seg + cum[i]):
                        new_pos.append(None)
                        continue
                    target = o + d * (h[0] - sink)
                    sn = _surface_normal(target, h[1], h[2])
                    new_pos.append((o.lerp(target, pull), sn))
                if i == 0 and any(x is None for x in new_pos):
                    break          # base ring must land completely
                for vi, np_ in zip(ring, new_pos):
                    if np_ is None:
                        continue
                    verts[vi] = np_[0]
                    if np_[1] is not None:
                        p_nrm[vi] = p_nrm[vi].lerp(np_[1], blend).normalized()

        # ── Faces + bark UVs ──────────────────────────────────────────
        circ = 2 * math.pi * r_base * max(cfg.uv_scale, 1e-6)
        vcoord = [c / circ for c in cum]
        for i in range(len(rings) - 1):
            ra, rb = rings[i], rings[i + 1]
            for k in range(S):
                k2 = (k + 1) % S
                faces.append((ra[k], ra[k2], rb[k2], rb[k]))
                u0, u1 = k / S, (k + 1) / S
                f_uv.append(((u0, vcoord[i]), (u1, vcoord[i]),
                             (u1, vcoord[i + 1]), (u0, vcoord[i + 1])))
                f_kind.append(bid)
        last = rings[-1]
        if tip_point:
            tip = add_vert(path[-1][0], 0.0, path[-1][2], T[-1].copy())
            i = len(rings) - 1
            for k in range(S):
                k2 = (k + 1) % S
                faces.append((last[k], last[k2], tip))
                f_uv.append(((k / S, vcoord[i]), ((k + 1) / S, vcoord[i]),
                             ((k + 0.5) / S, vcoord[-1])))
                f_kind.append(bid)
        else:
            faces.append(tuple(last))
            f_uv.append(tuple((0.5 + 0.5 * math.cos(2 * math.pi * k / S),
                               0.5 + 0.5 * math.sin(2 * math.pi * k / S))
                              for k in range(S)))
            f_kind.append(bid)
        if not has_parent or cfg.connect:
            # Trunk base; with Connect also child bases (closed tubes are
            # needed for the union — the cap ends up inside the parent).
            first = rings[0]
            faces.append(tuple(reversed(first)))
            f_uv.append(tuple((0.5 + 0.5 * math.cos(2 * math.pi * k / S),
                               0.5 + 0.5 * math.sin(2 * math.pi * k / S))
                              for k in reversed(range(S))))
            f_kind.append(bid)

    return {
        "verts": verts, "faces": faces, "uv": f_uv, "normals": p_nrm,
        "point": {"branch_t": p_t, "branch_id": p_id,
                  "branch_depth": p_depth, "branch_base_x": p_bx,
                  "branch_base_y": p_by, "branch_base_z": p_bz,
                  "radius": p_rad},
        "n_branches": len(items),
        "n_skeleton_branches": len(branches),   # higher ids are twigs
        "face_branch": f_kind,
        "connect": cfg.connect,
        "weld_smooth": cfg.weld_smooth,
        "twig_mat_below": cfg.twig_mat_below,
        "weld_rings": max(2, int(cfg.weld_segments)),
    }


def write_mesh(mesh, g):
    """Replace mesh geometry with generator output g. Materials on the
    mesh are kept."""
    mesh.clear_geometry()
    for name in list(mesh.attributes.keys()):
        a = mesh.attributes.get(name)
        if a is not None and not name.startswith((".", "position",
                                                   "sharp_face")):
            try:
                mesh.attributes.remove(a)
            except RuntimeError:
                pass
    for uv in list(mesh.uv_layers):
        mesh.uv_layers.remove(uv)
    if not g["verts"]:
        mesh.update()
        return
    mesh.from_pydata([tuple(v) for v in g["verts"]], [], g["faces"])

    pt = g["point"]
    for name, typ in (("branch_t", 'FLOAT'), ("branch_id", 'INT'),
                      ("branch_depth", 'INT'), ("branch_base_x", 'FLOAT'),
                      ("branch_base_y", 'FLOAT'), ("branch_base_z", 'FLOAT'),
                      ("radius", 'FLOAT')):
        a = mesh.attributes.new(name, typ, 'POINT')
        a.data.foreach_set("value", pt[name])

    max_z = max(v.z for v in g["verts"])
    loop_v = [0] * len(mesh.loops)
    mesh.loops.foreach_get("vertex_index", loop_v)
    t, depth = pt["branch_t"], pt["branch_depth"]
    bx, by, bz = pt["branch_base_x"], pt["branch_base_y"], pt["branch_base_z"]

    uv0 = [c for face in g["uv"] for corner in face for c in corner]
    uv1, uv2, uv3, col = [], [], [], []
    for vi in loop_v:
        uv1 += (bx[vi], by[vi] + PIVOT_Y_OFFSET)
        uv2 += (bz[vi], max_z)
        uv3 += (0.0, 1.0)
        if depth[vi] == 0:
            col += TRUNK_COLOR
        else:
            col += (BRANCH_R, 0.0, 0.0, t[vi])
    # Creation order = TexCoord index in Unreal.
    for name, data in (("UVMap", uv0), ("UVMap1", uv1),
                       ("UVMap2", uv2), ("UVMap3", uv3)):
        layer = mesh.uv_layers.new(name=name)
        layer.uv.foreach_set("vector", data)
    mesh.uv_layers.active_index = 0
    ca = mesh.color_attributes.new("Attribute", 'FLOAT_COLOR', 'CORNER')
    ca.data.foreach_set("color", col)
    mesh.shade_smooth()
    connect = g.get("connect") and len(mesh.polygons) > 0
    if connect:
        # Face copies for the validator (a welded seam vertex is shared by
        # two branches, so POINT branch_id / base_z are ambiguous there).
        fb = g["face_branch"]
        base_z_of = {}
        for vi, b in enumerate(pt["branch_id"]):
            base_z_of.setdefault(b, pt["branch_base_z"][vi])
        a = mesh.attributes.new("branch_id_face", 'INT', 'FACE')
        a.data.foreach_set("value", fb)
        a = mesh.attributes.new("branch_base_z_face", 'FLOAT', 'FACE')
        a.data.foreach_set("value", [base_z_of.get(b, 0.0) for b in fb])
        # Twigs stay out of the boolean union (they only poke into their
        # branch): the EXACT self-union gets very slow with every extra
        # piece (48 twigs: ~20 s), so they're joined back unchanged.
        n_sk = g.get("n_skeleton_branches", len(fb) and max(fb) + 1)
        a = mesh.attributes.new(TWIG_ATTR, 'BOOLEAN', 'FACE')
        a.data.foreach_set("value", [b >= n_sk for b in fb])
        a = mesh.attributes.new("weld_n", 'FLOAT_VECTOR', 'POINT')
        a.data.foreach_set("vector",
                           [c for n in g["normals"] for c in n])
        joined = connect_mesh(mesh, _union_key(g, n_sk))
        if joined:
            _finish_connected(mesh, g.get("weld_smooth", 3),
                              g.get("weld_rings", 3))
            # A cached union carries the max Z of the build it came from.
            uv2 = mesh.uv_layers.get("UVMap2")
            if uv2 is not None:
                d = [0.0] * (len(mesh.loops) * 2)
                uv2.uv.foreach_get("vector", d)
                d[1::2] = [max_z] * len(mesh.loops)
                uv2.uv.foreach_set("vector", d)
        ta = mesh.attributes.get(TWIG_ATTR)
        if ta is not None:
            mesh.attributes.remove(ta)
        if joined:
            assign_material_indices(mesh, g)
            mesh.update()
            return
    if g.get("normals") and len(g["normals"]) == len(mesh.vertices):
        # Radial tube normals + weld blending (see generate()).
        mesh.normals_split_custom_set_from_vertices(
            [tuple(n) for n in g["normals"]])
    assign_material_indices(mesh, g)
    mesh.update()


def assign_material_indices(mesh, g):
    """Material slot 0 = trunk / branches, 1 = twigs: the leaf twigs and
    skeleton branches thinner at their base than twig_mat_below × the
    trunk radius."""
    nf = len(mesh.polygons)
    if nf == 0:
        return
    pt = g["point"]
    n_sk = g.get("n_skeleton_branches", 1 << 30)
    small = set()
    frac = g.get("twig_mat_below", 0.0)
    if frac > 0 and pt["radius"]:
        rmax = {}
        for b, r in zip(pt["branch_id"], pt["radius"]):
            if r > rmax.get(b, -1.0):
                rmax[b] = r
        trunk = max(rmax.values())
        small = {b for b, r in rmax.items() if r < frac * trunk}
    fa = mesh.attributes.get("branch_id_face")
    if fa is None or fa.domain != 'FACE':
        fa = mesh.attributes.get("branch_id")
    if fa is not None and fa.domain == 'FACE':
        fb = [0] * nf
        fa.data.foreach_get("value", fb)
    else:
        pa = mesh.attributes.get("branch_id")
        if pa is None or pa.domain != 'POINT':
            return
        pb = [0] * len(mesh.vertices)
        pa.data.foreach_get("value", pb)
        ls = [0] * nf
        mesh.polygons.foreach_get("loop_start", ls)
        lv = [0] * len(mesh.loops)
        mesh.loops.foreach_get("vertex_index", lv)
        fb = [pb[lv[i]] for i in ls]
    mesh.polygons.foreach_set(
        "material_index", [1 if (b >= n_sk or b in small) else 0 for b in fb])


# ============================================================================
# Connect: boolean-union all branches into one connected mesh
# ============================================================================

UNION_GROUP = "AranTools_WoodConnect2"   # 2: twigs bypass the union
TWIG_ATTR = "_arantools_twig"           # FACE bool, removed after


def _union_group(solver):
    name = f"{UNION_GROUP}_{solver}"
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    ng.interface.new_socket("Geometry", in_out='INPUT',
                            socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT',
                            socket_type='NodeSocketGeometry')
    gi = ng.nodes.new('NodeGroupInput')
    go = ng.nodes.new('NodeGroupOutput')
    na = ng.nodes.new('GeometryNodeInputNamedAttribute')
    na.data_type = 'BOOLEAN'
    na.inputs['Name'].default_value = TWIG_ATTR
    sep = ng.nodes.new('GeometryNodeSeparateGeometry')
    sep.domain = 'FACE'
    bo = ng.nodes.new('GeometryNodeMeshBoolean')
    bo.operation = 'UNION'
    bo.solver = solver
    if 'Self Intersection' in bo.inputs:
        bo.inputs['Self Intersection'].default_value = True
    if 'Hole Tolerant' in bo.inputs:
        bo.inputs['Hole Tolerant'].default_value = True
    join = ng.nodes.new('GeometryNodeJoinGeometry')
    ng.links.new(gi.outputs[0], sep.inputs['Geometry'])
    ng.links.new(na.outputs['Attribute'], sep.inputs['Selection'])
    ng.links.new(sep.outputs['Inverted'], bo.inputs['Mesh 2'])
    ng.links.new(bo.outputs[0], join.inputs[0])
    ng.links.new(sep.outputs['Selection'], join.inputs[0])
    ng.links.new(join.outputs[0], go.inputs[0])
    return ng


# Union cache: the skeleton's union result (twigs left out) keyed by a hash
# of everything that goes into it. Changing only leaf settings (twigs, the
# tree's max Z) reuses it: the twigs are joined to the cached union instead
# of running the slow EXACT boolean again.
_UNION_CACHE = {}          # key → name of a mesh datablock (no users)
_UNION_CACHE_MAX = 3
CACHE_GROUP = "AranTools_WoodConnectCached"


def _union_key(g, n_sk):
    """Hash of the skeleton part of g (twig verts / faces come last)."""
    ids = g["point"]["branch_id"]
    nv = next((i for i, b in enumerate(ids) if b >= n_sk), len(ids))
    fb = g["face_branch"]
    nf = next((i for i, b in enumerate(fb) if b >= n_sk), len(fb))
    pt = g["point"]
    h = (tuple(tuple(v) for v in g["verts"][:nv]),
         tuple(tuple(f) for f in g["faces"][:nf]),
         tuple(tuple(tuple(c) for c in f) for f in g["uv"][:nf]),
         tuple(tuple(pt[k][:nv]) for k in sorted(pt)),
         tuple(tuple(n) for n in g["normals"][:nv]), tuple(fb[:nf]))
    return hash(h)


def _cached_union(key):
    name = _UNION_CACHE.get(key)
    me = bpy.data.meshes.get(name) if name else None
    if me is None:
        _UNION_CACHE.pop(key, None)
    return me


def _store_union(key, new):
    """Keep a copy of the union result minus the twig faces."""
    me = new.copy()
    me.name = "_arantools_union_cache"
    bm = bmesh.new()
    bm.from_mesh(me)
    lay = bm.faces.layers.bool.get(TWIG_ATTR)
    if lay is not None:
        bmesh.ops.delete(bm, geom=[f for f in bm.faces if f[lay]],
                         context='FACES')
    bm.to_mesh(me)
    bm.free()
    _UNION_CACHE[key] = me.name
    while len(_UNION_CACHE) > _UNION_CACHE_MAX:
        old = _UNION_CACHE.pop(next(iter(_UNION_CACHE)))
        om = bpy.data.meshes.get(old)
        if om is not None and om.users == 0:
            bpy.data.meshes.remove(om)


def _cache_group(cache_obj):
    ng = bpy.data.node_groups.get(CACHE_GROUP)
    if ng is None:
        ng = bpy.data.node_groups.new(CACHE_GROUP, 'GeometryNodeTree')
        ng.interface.new_socket("Geometry", in_out='INPUT',
                                socket_type='NodeSocketGeometry')
        ng.interface.new_socket("Geometry", in_out='OUTPUT',
                                socket_type='NodeSocketGeometry')
        gi = ng.nodes.new('NodeGroupInput')
        go = ng.nodes.new('NodeGroupOutput')
        na = ng.nodes.new('GeometryNodeInputNamedAttribute')
        na.data_type = 'BOOLEAN'
        na.inputs['Name'].default_value = TWIG_ATTR
        sep = ng.nodes.new('GeometryNodeSeparateGeometry')
        sep.domain = 'FACE'
        oi = ng.nodes.new('GeometryNodeObjectInfo')
        oi.name = "cache"
        oi.transform_space = 'ORIGINAL'
        join = ng.nodes.new('GeometryNodeJoinGeometry')
        ng.links.new(gi.outputs[0], sep.inputs['Geometry'])
        ng.links.new(na.outputs['Attribute'], sep.inputs['Selection'])
        ng.links.new(oi.outputs['Geometry'], join.inputs[0])
        ng.links.new(sep.outputs['Selection'], join.inputs[0])
        ng.links.new(join.outputs[0], go.inputs[0])
    ng.nodes["cache"].inputs['Object'].default_value = cache_obj
    return ng


def _eval_with_group(mesh, group_fn):
    """Evaluate a temp object (mesh + one geonode modifier) → new mesh."""
    tmp = bpy.data.objects.new("_arantools_connect_tmp", mesh)
    bpy.context.scene.collection.objects.link(tmp)
    try:
        mod = tmp.modifiers.new("connect", 'NODES')
        mod.node_group = group_fn()
        dg = bpy.context.evaluated_depsgraph_get()
        dg.update()
        return bpy.data.meshes.new_from_object(
            tmp.evaluated_get(dg), preserve_all_data_layers=True,
            depsgraph=dg)
    finally:
        bpy.data.objects.remove(tmp)


def _join_cached(mesh, cached):
    cobj = bpy.data.objects.new("_arantools_union_cache_obj", cached)
    bpy.context.scene.collection.objects.link(cobj)
    try:
        new = _eval_with_group(mesh, lambda: _cache_group(cobj))
    finally:
        ng = bpy.data.node_groups.get(CACHE_GROUP)
        if ng is not None:
            ng.nodes["cache"].inputs['Object'].default_value = None
        bpy.data.objects.remove(cobj)
    bm = bmesh.new()
    bm.from_mesh(new)
    bm.to_mesh(mesh)
    bm.free()
    bpy.data.meshes.remove(new)


def connect_mesh(mesh, key=None):
    """Boolean-union the mesh with itself (every branch tube merged into
    its parent where they overlap). Face-corner data (all UVs, the color)
    and point attributes are carried over by the boolean. EXACT solver
    with Self Intersection (MANIFOLD can't union a mesh with itself).
    Returns True when the branch count of loose parts went down.
    key: _union_key() of the skeleton part; a cached union with the same
    key is reused (only the twigs are joined)."""
    cached = _cached_union(key) if key is not None else None
    if cached is not None:
        _join_cached(mesh, cached)
        return True
    n_before = len(mesh.polygons)
    parts_before = _count_parts(mesh)
    for solver in ('EXACT',):
        tmp = bpy.data.objects.new("_arantools_connect_tmp", mesh)
        bpy.context.scene.collection.objects.link(tmp)
        try:
            mod = tmp.modifiers.new("connect", 'NODES')
            mod.node_group = _union_group(solver)
            dg = bpy.context.evaluated_depsgraph_get()
            dg.update()
            new = bpy.data.meshes.new_from_object(
                tmp.evaluated_get(dg), preserve_all_data_layers=True,
                depsgraph=dg)
        finally:
            bpy.data.objects.remove(tmp)
        ok = (len(new.polygons) > n_before * 0.3
              and _count_parts(new) < parts_before)
        if ok and key is not None:
            _store_union(key, new)
        if ok:
            bm = bmesh.new()
            bm.from_mesh(new)
            bm.to_mesh(mesh)
            bm.free()
        bpy.data.meshes.remove(new)
        if ok:
            return True
    return False


def _count_parts(mesh):
    parent = list(range(len(mesh.vertices)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    ev = [0] * (len(mesh.edges) * 2)
    mesh.edges.foreach_get("vertices", ev)
    for i in range(0, len(ev), 2):
        a, b = find(ev[i]), find(ev[i + 1])
        if a != b:
            parent[a] = b
    return len({find(i) for i in range(len(parent))})


def _finish_connected(mesh, smooth_iters=3, rings=3):
    """After the union:
      * branch_id moves to the FACE domain;
      * WELD FILLET: vertices on the seam (edges whose two faces belong to
        different branches) and `rings` edge-rings around them are
        smoothed with TAUBIN smoothing (a shrink step λ then an inflate
        step μ per pass) so the crease rounds off WITHOUT the tubes
        shrinking. The strength fades with ring distance from the seam;
      * custom normals: the carried 'weld_n' everywhere, except in the
        smoothed region where the smoothed surface's own (area-averaged,
        both branches) normal is used → no light seam."""
    n_v = len(mesh.vertices)
    wn = [0.0] * (n_v * 3)
    a = mesh.attributes.get("weld_n")
    if a is not None:
        a.data.foreach_get("vector", wn)
        mesh.attributes.remove(a)
    old = mesh.attributes.get("branch_id")
    if old is not None:
        mesh.attributes.remove(old)
    fa = mesh.attributes.get("branch_id_face")
    if fa is not None:
        fa.name = "branch_id"

    weight = {}
    bm = bmesh.new()
    bm.from_mesh(mesh)
    orig = bm.verts.layers.int.new("_orig_index")
    for v in bm.verts:
        v[orig] = v.index
    # Boolean slivers: drop loose pieces that are tiny next to the tree.
    seen, islands = set(), []
    for v in bm.verts:
        if v in seen:
            continue
        stack, isl = [v], []
        seen.add(v)
        while stack:
            cur = stack.pop()
            isl.append(cur)
            for e in cur.link_edges:
                o = e.other_vert(cur)
                if o not in seen:
                    seen.add(o)
                    stack.append(o)
        islands.append(isl)
    twig_lay = bm.faces.layers.bool.get(TWIG_ATTR)

    def _is_twig(isl):
        if twig_lay is None:
            return False
        return any(f[twig_lay] for f in isl[0].link_faces)
    if len(islands) > 1:
        biggest = max(len(i) for i in islands)
        junk = [v for isl in islands
                if len(isl) < max(12, biggest * 0.01)
                and not _is_twig(isl) for v in isl]
        if junk:
            bmesh.ops.delete(bm, geom=junk, context='VERTS')
    bm.verts.index_update()
    bm.verts.ensure_lookup_table()
    lay = bm.faces.layers.int.get("branch_id")
    if lay is not None and smooth_iters > 0:
        seam = set()
        for e in bm.edges:
            if len({f[lay] for f in e.link_faces}) > 1:
                seam.update(e.verts)
        for v in seam:
            weight[v] = 1.0
        frontier = set(seam)
        for k in range(1, rings + 1):
            nxt = set()
            for v in frontier:
                for e in v.link_edges:
                    o = e.other_vert(v)
                    if o not in weight:
                        nxt.add(o)
            w = 1.0 - k / (rings + 1)
            for v in nxt:
                weight[v] = w
            frontier = nxt
        region = list(weight)
        nbrs = {v: [e.other_vert(v) for e in v.link_edges] for v in region}
        lam, mu = 0.5, -0.53
        for _ in range(int(smooth_iters)):
            for fac in (lam, mu):
                new = {}
                for v in region:
                    ns = nbrs[v]
                    if not ns:
                        continue
                    avg = sum((o.co for o in ns), Vector()) / len(ns)
                    new[v] = v.co + (avg - v.co) * (fac * weight[v])
                for v, co_ in new.items():
                    v.co = co_
        bm.normal_update()
    normals = []
    for v in bm.verts:
        if v in weight:
            normals.append(tuple(v.normal))
        else:
            oi = v[orig]                    # wn uses the pre-cleanup order
            n = Vector(wn[oi * 3: oi * 3 + 3])
            normals.append(tuple(n.normalized()) if n.length_squared > 1e-12
                           else tuple(v.normal))
    bm.verts.layers.int.remove(orig)
    bm.to_mesh(mesh)
    bm.free()
    mesh.normals_split_custom_set_from_vertices(normals)
