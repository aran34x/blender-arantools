"""
Tree Wood Generator — builds the wood mesh from a baked skeleton in
Python (replaces the Tubes + Branch UV geonode modifiers).

Input: a skeleton mesh that tree_branch.bake_skeleton has stamped
(radius, branch_t, branch_base_x/y/z, parent junction, …) plus its root
vertex index.

Per branch (parent first):
  * Path = skeleton vertices of the branch. A child branch's path starts
    at its parent junction vertex (the end of the deleted bridge edge).
  * Optional Catmull-Rom subdivision between skeleton vertices, or
    (Smooth Curve / Resolution) the skeleton as a subdivision curve
    resampled by distance — see _branch_curve. The skeleton mesh itself
    is never changed.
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
  * CONNECT MESHES (default): no projection weld; every tube is closed
    and starts inside its parent, and the tubes are boolean-unioned into
    one mesh — MANIFOLD solver on a few non-touching groups of branches
    (fast), EXACT self-union as the fallback. See "Connect" below.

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
import random
import zlib
from itertools import chain

import bmesh
from functools import lru_cache
import bpy
import numpy as np
from mathutils import Quaternion, Vector
from mathutils import noise as mnoise

from . import tree_branch as _tb


# Must match tree_uv_geonode.py (UVMap1.V = branch_base_y + 1).
PIVOT_Y_OFFSET = 1.0
TRUNK_COLOR = (0.0001, 0.0, 0.0, 1.0)
BRANCH_R = 0.001

WOOD_FLAG = "arantools_generated_wood"   # custom prop on the wood object
SCULPT_UV = "UVMap4"     # sculpt normal-map atlas (first free UV layer)


class GenSettings:
    """Plain settings bag so LODs can override individual values."""
    def __init__(self, props=None, **over):
        p = props
        self.sides = getattr(p, "wood_sides", 8)
        self.subdiv = getattr(p, "wood_subdiv", 1)
        self.curve_smooth = getattr(p, "wood_curve_smooth", 0.0)
        self.resample = getattr(p, "wood_resample", 0.0)
        self.resample_branch = getattr(p, "wood_resample_branch", 0.0)
        self.thickness = getattr(p, "wood_thickness", 1.0)
        self.weld = getattr(p, "wood_weld", True)
        self.flare = getattr(p, "wood_flare", 0.35)
        self.flare_len = getattr(p, "wood_flare_length", 2.0)
        self.uv_scale = getattr(p, "wood_uv_scale", 1.0)
        self.uv_match = getattr(p, "wood_uv_match", True)
        self.weld_segments = getattr(p, "wood_weld_segments", 4)
        self.spread_top = getattr(p, "wood_spread_top", 0.5)
        self.spread_bottom = getattr(p, "wood_spread_bottom", 0.25)
        self.normal_blend = getattr(p, "wood_normal_blend", 0.85)
        self.connect = getattr(p, "wood_connect", True)
        self.weld_smooth = getattr(p, "wood_weld_smooth", 3)
        self.blend = getattr(p, "wood_junction_blend", 0.0)
        self.twig_mat_below = getattr(p, "wood_twig_material_below", 0.0)
        self.uv_mode = getattr(p, "wood_uv_mode", 'RELATIVE')
        self.uv_tile = getattr(p, "wood_uv_tile", 1.0)
        self.uv_around = getattr(p, "wood_uv_around", 1)
        self.uv_off_u = getattr(p, "wood_uv_offset_u", 0.0)
        self.uv_off_v = getattr(p, "wood_uv_offset_v", 0.0)
        self.uv_random = getattr(p, "wood_uv_random", 0.0)
        self.atlas_pad = getattr(p, "wood_atlas_pad", 12)
        self.radius_random = getattr(p, "wood_radius_random", 0.0)
        self.wobble = getattr(p, "wood_wobble", 0.0)
        self.wobble_size = getattr(p, "wood_wobble_size", 2.0)
        self.oval = getattr(p, "wood_oval", 0.0)
        self.oval_random = getattr(p, "wood_oval_random", 0.5)
        self.variety_seed = getattr(p, "wood_variety_seed", 0)
        self.twist = getattr(p, "wood_twist", 0.0)
        self.twist_random = getattr(p, "wood_twist_random", 0.3)
        self.twist_dir = getattr(p, "wood_twist_dir", 'RIGHT')
        self.twist_uv = getattr(p, "wood_twist_uv", True)
        self.twist_noise = getattr(p, "wood_twist_noise", True)
        self.lobes = getattr(p, "wood_lobes", 0)
        self.lobe_depth = getattr(p, "wood_lobe_depth", 0.15)
        self.lobe_sharp = getattr(p, "wood_lobe_sharp", 1.0)
        self.lobe_random = getattr(p, "wood_lobe_random", 0.3)
        self.knob_length = getattr(p, "wood_knob_length", 1.2)
        self.knob_swell = getattr(p, "wood_knob_swell", 1.25)
        self.knob_dome = getattr(p, "wood_knob_dome", -0.15)
        self.knob_random = getattr(p, "wood_knob_random", 0.3)
        self.tw_strands = getattr(p, "wood_twister_strands", 3)
        self.tw_size = getattr(p, "wood_twister_size", 0.6)
        self.tw_spread = getattr(p, "wood_twister_spread", 0.55)
        self.tw_turns = getattr(p, "wood_twister_twist", 90.0)
        self.tw_random = getattr(p, "wood_twister_random", 0.25)
        self.tw_pulse = getattr(p, "wood_twister_pulse", 0.15)
        self.tw_sides = getattr(p, "wood_twister_sides", 6)
        self.knob_stub = getattr(p, "wood_knob_stub", 3.0)
        self.noise = getattr(p, "wood_noise", 0.0)
        self.noise_scale = getattr(p, "wood_noise_scale", 0.5)
        self.noise_detail = getattr(p, "wood_noise_detail", 3)
        self.noise_stretch = getattr(p, "wood_noise_stretch", 2.0)
        self.noise_seed = getattr(p, "wood_noise_seed", 0)
        # Zero of the noise fields (Move Tree shifts it with the tree).
        self.noise_origin = tuple(getattr(p, "noise_origin", (0, 0, 0)))
        self.prune = 0.0          # fraction of trunk radius (LODs)
        for k, v in over.items():
            setattr(self, k, v)
        self.sides = max(3, int(self.sides))
        self.subdiv = max(0, int(self.subdiv))
        self.curve_smooth = max(0.0, float(self.curve_smooth))
        self.resample = max(0.0, float(self.resample))
        self.resample_branch = max(0.0, float(self.resample_branch))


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


BASE_GROW = 0.12     # radius a child may gain per metre from its hidden base
FOOT_DOME = 0.6      # depth of a rooted trunk's rounded foot, in base radii
ROOT_FLARE = 2.5     # roots at the trunk base widen to the trunk over this many trunk radii
FOOT_RINGS = 4       # rings of that dome
SHAPE_FADE = 3.0     # a child's Oval / Lobes / braid fades in over this many
#                      base radii: it leaves its parent ROUND (see generate)


def _section_factor(th, e, nl, ld, sharp):
    """Radius factor of an Oval / Lobes cross-section at the angles `th`
    (numpy array, measured from the shape's own phase) — the same formula
    _assemble() uses for the rings."""
    f = np.ones_like(th)
    if e > 0:
        a_, b_ = 1.0 + e, 1.0 - e
        f = a_ * b_ / np.sqrt((b_ * np.cos(th)) ** 2
                              + (a_ * np.sin(th)) ** 2)
    if nl > 0:
        c = 0.5 + 0.5 * np.cos(nl * th)
        f = f * np.maximum(0.05, 1.0 + ld * (2.0 * c ** sharp - 1.0))
    return f


def _parent_room(sh, k, u_axis, d):
    """How wide the shaped parent is ACROSS a child leaving it along `d`,
    as a factor of its radius, at the parent's ring `k`. The child's
    hidden base ring lies across the parent there, so this (not the
    parent's thinnest side anywhere) is the room it has. None = unknown
    (child runs along the parent)."""
    w = u_axis.cross(d)
    if w.length_squared < 1e-6:
        return None
    N_, T_, tw_ang, ph, e, nl, ld, sharp, sf = sh
    k = min(k, len(N_) - 1)
    n_ = N_[k]
    th0 = math.atan2(w.dot(T_[k].cross(n_)), w.dot(n_)) - ph - tw_ang[k]
    # Both sides, and a little around them (the ring is a disc, not a
    # line; lobes are narrow).
    th = th0 + np.array([-0.5, -0.25, 0.0, 0.25, 0.5,
                         math.pi - 0.5, math.pi - 0.25, math.pi,
                         math.pi + 0.25, math.pi + 0.5])
    f = float(_section_factor(th, e, nl, ld, sharp).min())
    return 1.0 + (f - 1.0) * sf[k]


def _dist_to_segment(p, a, b):
    ab = b - a
    L2 = ab.length_squared
    if L2 < 1e-12:
        return (p - a).length
    t = max(0.0, min(1.0, (p - a).dot(ab) / L2))
    return (p - (a + ab * t)).length


# ============================================================================
# Fast mesh array access
# ============================================================================
#
# Blender keeps mesh data in attributes ("position", ".corner_vert",
# ".corner_edge", ".edge_verts", "material_index"). foreach_get / _set on
# those is a plain memory copy; the classic accessors (vertices.co,
# loops.vertex_index, polygons.material_index, edges.vertices) go through
# a per-element path that is 100× slower (5 ms vs 0.01 ms on 100k
# corners). Each helper falls back to the classic accessor.

def _attr(mesh, name, domain):
    a = mesh.attributes.get(name)
    return a if a is not None and a.domain == domain else None


def _get_positions(mesh):
    """(n, 3) float32."""
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    a = _attr(mesh, "position", 'POINT')
    if a is not None and len(a.data) == len(mesh.vertices):
        a.data.foreach_get("vector", co)
    else:
        mesh.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def _set_positions(mesh, co):
    co = np.ascontiguousarray(co, dtype=np.float32).ravel()
    a = _attr(mesh, "position", 'POINT')
    if a is not None and len(a.data) * 3 == len(co):
        a.data.foreach_set("vector", co)
    else:
        mesh.vertices.foreach_set("co", co)


def _corner_ints(mesh, name, legacy):
    out = np.empty(len(mesh.loops), dtype=np.int32)
    a = _attr(mesh, name, 'CORNER')
    if a is not None and len(a.data) == len(out):
        a.data.foreach_get("value", out)
    else:
        mesh.loops.foreach_get(legacy, out)
    return out


def _corner_verts(mesh):
    return _corner_ints(mesh, ".corner_vert", "vertex_index")


def _corner_edges(mesh):
    return _corner_ints(mesh, ".corner_edge", "edge_index")


def _set_corner_verts(mesh, lv):
    lv = np.ascontiguousarray(lv, dtype=np.int32)
    a = _attr(mesh, ".corner_vert", 'CORNER')
    if a is not None and len(a.data) == len(lv):
        a.data.foreach_set("value", lv)
    else:
        mesh.loops.foreach_set("vertex_index", lv)


def _loop_totals(mesh):
    """Corners per face (the faces' corners are stored back to back)."""
    n_f = len(mesh.polygons)
    ls = np.empty(n_f + 1, dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", ls[:n_f])
    ls[n_f] = len(mesh.loops)
    return np.diff(ls)


def _set_material_indices(mesh, idx):
    idx = np.ascontiguousarray(idx, dtype=np.int32)
    a = mesh.attributes.get("material_index")
    if a is not None and (a.domain != 'FACE' or a.data_type != 'INT'):
        a = None
    elif a is None:
        a = mesh.attributes.new("material_index", 'INT', 'FACE')
    if a is not None and len(a.data) == len(idx):
        a.data.foreach_set("value", idx)
    else:
        mesh.polygons.foreach_set("material_index", idx)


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


KNOB_ATTR = "arantools_knob"     # EDGE bool on the skeleton
# Per-knob overrides (EDGE float on the skeleton, set on the Skeleton tab
# with the knob edge selected): × the Knob Shape values. 0 = not set = 1.
KNOB_SIZE_ATTR = "arantools_knob_radius_m"   # metres, 0 = automatic
KNOB_STUB_ATTR = "arantools_knob_length_m"   # metres, 0 = automatic
TWISTER_ATTR = "arantools_twister"   # EDGE bool: branch = braided strands


def _apply_knobs(branches, knob_edges, knob_vals=None):
    """A branch with a knob edge ends at that edge (its far vertex) in a
    knob; the rest of the branch and everything growing from it is cut.
    Sets b["knob"] (index of the vertex the knob radius is read from) and
    b["cut"] on branches that are gone. Ids / order stay unchanged."""
    dropped = set()
    for b in branches:
        if b["parent_id"] >= 0 and branches[b["parent_id"]].get("cut") \
                or b["entry_vert_idx"] in dropped:
            b["cut"] = True
            dropped.update(b["vert_indices"])
            continue
        if not knob_edges:
            continue
        vi = b["vert_indices"]
        chain = ([b["entry_vert_idx"]] if b["entry_vert_idx"] >= 0 else []) + vi
        for k in range(len(chain) - 1):
            if frozenset((chain[k], chain[k + 1])) in knob_edges:
                keep = k + 2 - (1 if b["entry_vert_idx"] >= 0 else 0)
                keep = max(1, keep)
                dropped.update(vi[keep:])
                b["vert_indices"] = vi[:keep]
                b["knob"] = chain[k] if k > 0 or b["entry_vert_idx"] < 0 \
                    else vi[0]
                b["knob_abs"] = (knob_vals or {}).get(
                    frozenset((chain[k], chain[k + 1])), (0.0, 0.0))
                # Marked on the branch's first edge: the branch IS the
                # knob (a stub), not a branch: no twigs / leaves on it, no
                # twig material.
                b["is_knob"] = k == 0 and b["parent_id"] >= 0
                break
    return branches


def _edge_flags(mesh, attr_name=None, legacy=None):
    """Bool per edge: an EDGE BOOLEAN attribute and / or a classic edge
    flag (use_seam, use_edge_sharp)."""
    n_e = len(mesh.edges)
    out = np.zeros(n_e, dtype=bool)
    if attr_name is not None:
        a = mesh.attributes.get(attr_name)
        if a is not None and a.domain == 'EDGE' \
                and a.data_type == 'BOOLEAN' and len(a.data) == n_e:
            a.data.foreach_get("value", out)
    if legacy is not None:
        tmp = np.zeros(n_e, dtype=bool)
        mesh.edges.foreach_get(legacy, tmp)
        out |= tmp
    return out


def _edge_floats(mesh, attr_name):
    """An EDGE FLOAT attribute as an array, or None."""
    a = mesh.attributes.get(attr_name)
    if a is None or a.domain != 'EDGE' or a.data_type != 'FLOAT' \
            or len(a.data) != len(mesh.edges):
        return None
    out = np.empty(len(mesh.edges), dtype=np.float32)
    a.data.foreach_get("value", out)
    return out


def read_skeleton(skel_obj, root_index):
    mesh = skel_obj.data
    branches = _tb.build_branches(mesh, root_index)
    co = [Vector(c) for c in _get_positions(mesh).tolist()]
    ev = _edge_verts(mesh)

    def pairs(mask):
        return {frozenset(e) for e in ev[mask].tolist()}

    # A knob edge = KNOB_ATTR or a seam (Mark Knob sets both: seams draw
    # red in Edit Mode; the skeleton has no faces, so they mean nothing else).
    knobs = pairs(_edge_flags(mesh, KNOB_ATTR, "use_seam"))
    # Per-knob sizes (EDGE floats, metres; 0 = automatic).
    knob_vals = {}
    size, stub = (_edge_floats(mesh, KNOB_SIZE_ATTR),
                  _edge_floats(mesh, KNOB_STUB_ATTR))
    if size is not None or stub is not None:
        n_e = len(ev)
        size = np.zeros(n_e) if size is None else size
        stub = np.zeros(n_e) if stub is None else stub
        for i in np.nonzero((size > 0) | (stub > 0))[0].tolist():
            a, b_ = float(size[i]), float(stub[i])
            knob_vals[frozenset(ev[i].tolist())] = (max(a, 0.0),
                                                     max(b_, 0.0))
    # Twister edges: the attribute or "sharp" (drawn cyan in Edit Mode).
    twisters = pairs(_edge_flags(mesh, TWISTER_ATTR, "use_edge_sharp")
                     | _edge_flags(mesh, "sharp_edge"))
    roots = _tb.root_branch_ids(branches, co, root_index)
    _apply_knobs(branches, knobs, knob_vals)
    if twisters:
        for b in branches:
            ch = ([b["entry_vert_idx"]] if b["entry_vert_idx"] >= 0
                  else []) + b["vert_indices"]
            if any(frozenset((ch[k], ch[k + 1])) in twisters
                   for k in range(len(ch) - 1)):
                b["twister"] = True
    return {
        "branches": branches,
        "root_ids": roots,
        "co": co,
        "radius": _read_point_attr(mesh, "radius", 0.0),
        "t": _read_point_attr(mesh, "branch_t", 0.0),
        # Twist x per vertex (Skeleton tab, selected vertices).
        "twm": _tb.read_vertex_muls(mesh, _tb.TWIST_MUL_ATTR),
        "bx": _read_point_attr(mesh, "branch_base_x", 0.0),
        "by": _read_point_attr(mesh, "branch_base_y", 0.0),
        "bz": _read_point_attr(mesh, "branch_base_z", 0.0),
    }


# ============================================================================
# Generator
# ============================================================================

def _twist_profile(b, sk):
    """(branch_t, Twist x) of the branch's skeleton vertices, or None when
    they are all x1 (the plain constant twist)."""
    twm = sk.get("twm")
    if twm is None:
        return None
    vi = b["vert_indices"]
    m = [twm[i] for i in vi]
    if all(abs(v - 1.0) < 1e-6 for v in m):
        return None
    t = [sk["t"][i] for i in vi]
    order = sorted(range(len(vi)), key=lambda k: t[k])
    return ([t[k] for k in order], [m[k] for k in order])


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


# Smooth Curve / Resolution ---------------------------------------------
# The skeleton polyline is read as the control cage of a SUBDIVISION curve
# (uniform cubic B-spline = what Subdivision Surface makes of an edge
# chain): corners are rounded off and the curve no longer passes through
# the inner vertices; the two ends stay put. Smooth Curve blends from the
# old curve (through the vertices) to that one; above 1 the cage itself
# is smoothed first, once per extra unit. Resolution then puts the rings
# at even distances along the result. Only the wood reads this; the
# skeleton mesh is untouched.

MAX_RESAMPLED_RINGS = 2000       # per branch, whatever Resolution says


def _curve_basis(s, kind):
    """(len(s), 4) weights of the 4 control points around a segment."""
    s2, s3 = s * s, s * s * s
    if kind == 'BSPLINE':
        w = ((1 - s) ** 3, 3 * s3 - 6 * s2 + 4,
             -3 * s3 + 3 * s2 + 3 * s + 1, s3)
        return np.stack(w, axis=1) / 6.0
    if kind == 'CATMULL':
        w = (-s + 2 * s2 - s3, 2 - 5 * s2 + 3 * s3,
             s + 4 * s2 - 3 * s3, -s2 + s3)
        return np.stack(w, axis=1) * 0.5
    z = np.zeros_like(s)
    return np.stack((z, 1 - s, s, z), axis=1)


_WEIGHTS = {}        # (K, smooth, catmull) → sample weights, few entries


def _curve_weights(K, w, catmull):
    """K samples per segment: their parameters, the position weights
    (old curve → subdivision curve by w), the same for a child's straight
    first segment, and the radius weights."""
    key = (K, w, catmull)
    out = _WEIGHTS.get(key)
    if out is None:
        if len(_WEIGHTS) > 64:
            _WEIGHTS.clear()
        s = np.arange(K, dtype=np.float64) / K
        lin = _curve_basis(s, 'LINEAR')
        base = _curve_basis(s, 'CATMULL') if catmull else lin
        bs = _curve_basis(s, 'BSPLINE')
        out = _WEIGHTS[key] = (s, (1.0 - w) * base + w * bs,
                               (1.0 - w) * lin + w * bs,
                               (1.0 - w) * lin + w * bs)
    return out


def _limit_points(P, w):
    """Where the subdivision curve passes for each control point (ends
    fixed), blended in by w."""
    out = P.copy()
    if len(P) > 2:
        out[1:-1] += (w / 3.0) * ((P[:-2] + P[2:]) * 0.5 - P[1:-1])
    return out


def _branch_curve(b, sk, cfg, sco):
    """_branch_path with Smooth Curve / Resolution. Returns (path, length
    of the last skeleton edge along the curve). `sco` (skeleton vertex →
    where the wood's axis passes) is read for the parent junction and
    filled for this branch's vertices, so children start ON the rounded
    parent (branches come parent first)."""
    rad, tt = sk["radius"], sk["t"]
    vi = b["vert_indices"]
    th = cfg.thickness
    P = [sco[i] for i in vi]
    R = [rad[i] * th for i in vi]
    Tt = [tt[i] for i in vi]
    child = b["entry_vert_idx"] >= 0
    if child:
        P.insert(0, sco[b["entry_vert_idx"]])
        R.insert(0, R[0])
        Tt.insert(0, 0.0)
    n = len(P)
    if n < 2:
        return [(P[k].copy(), R[k], Tt[k]) for k in range(n)], 0.0
    P = np.array([p[:] for p in P], dtype=np.float64)
    R = np.array(R, dtype=np.float64)
    Tt = np.array(Tt, dtype=np.float64)
    w = min(1.0, cfg.curve_smooth)
    extra = cfg.curve_smooth - 1.0
    for _ in range(16):                 # > 1: smooth the cage itself
        if extra <= 0.0:
            break
        P = _limit_points(P, min(1.0, extra))
        extra -= 1.0
    lim = _limit_points(P, w)
    off = 1 if child else 0
    for k, i in enumerate(vi):
        sco[i] = Vector(lim[k + off])

    # Trunk Resolution for the trunk, Branch Resolution for the rest.
    res = cfg.resample if b["depth"] == 0 else cfg.resample_branch
    seg = np.linalg.norm(P[1:] - P[:-1], axis=1)
    if res > 0.0:
        K = int(min(32, max(4, math.ceil(2.0 * float(seg.max()) / res))))
    else:
        K = cfg.subdiv + 1
    s, W, W0, Wr = _curve_weights(K, w, cfg.subdiv > 0)
    Pp = np.concatenate((2 * P[:1] - P[1:2], P, 2 * P[-1:] - P[-2:-1]))
    Rp = np.concatenate((2 * R[:1] - R[1:2], R, 2 * R[-1:] - R[-2:-1]))
    idx = np.arange(n - 1)[:, None] + np.arange(4)[None, :]
    pos = np.einsum('kj,ijd->ikd', W, Pp[idx])
    if child and w < 1.0:
        # (the old curve keeps a child's first segment straight)
        pos[0] = W0 @ Pp[:4]
    r = np.einsum('kj,ij->ik', Wr, Rp[idx])
    t = Tt[:-1, None] + (Tt[1:] - Tt[:-1])[:, None] * s[None, :]
    pos = np.concatenate((pos.reshape(-1, 3), P[-1:]))
    r = np.maximum(np.concatenate((r.ravel(), R[-1:])), 0.0)
    t = np.concatenate((t.ravel(), Tt[-1:]))
    d = np.linalg.norm(pos[1:] - pos[:-1], axis=1)
    cum = np.concatenate(([0.0], np.cumsum(d)))
    L = float(cum[-1])
    last = L - float(cum[(n - 2) * K])
    if res > 0.0 and L > 1e-9:
        m = int(min(MAX_RESAMPLED_RINGS, max(math.ceil(L / res - 1e-6),
                                             2 if n > 2 else 1)))
        at = np.linspace(0.0, L, m + 1)
        pos = np.stack([np.interp(at, cum, pos[:, a]) for a in range(3)],
                       axis=1)
        r = np.interp(at, cum, r)
        t = np.interp(at, cum, t)
        r[-1] = R[-1]
    return ([(Vector(p), rr, tt_) for p, rr, tt_
             in zip(pos.tolist(), r.tolist(), t.tolist())], last)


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


def root_branch_ids(sk, root_index):
    """Ids of the skeleton branches that are ROOTS (never hold twigs or
    leaves), and everything growing from one. A root: starts below the
    trunk base, mostly lies below it, ends at / below it (it leaves the
    trunk a little above the ground and runs down into it), or leaves
    the trunk's very first vertex without rising (flat on the ground)."""
    if "root_ids" in sk:
        return sk["root_ids"]
    return _tb.root_branch_ids(sk["branches"], sk["co"], root_index)


def skeleton_segments(skel_obj, root_index, thickness=1.0, roots=True):
    """[(branch_id, depth, a, b, radius_a, radius_b)] for every edge of
    every branch (incl. the bridge edge from the parent junction). Used
    by the leaves planner to grow twigs off the nearest branch.
    roots=False leaves out the roots (`root_branch_ids`)."""
    sk = read_skeleton(skel_obj, root_index)
    co, rad = sk["co"], sk["radius"]
    out = []
    skip = () if roots else root_branch_ids(sk, root_index)
    for b in sk["branches"]:
        if b.get("cut") or b.get("is_knob") or b["id"] in skip:
            continue
        idx = list(b["vert_indices"])
        if b["entry_vert_idx"] >= 0:
            idx.insert(0, b["entry_vert_idx"])
        for i in range(len(idx) - 1):
            out.append((b["id"], b["depth"], co[idx[i]], co[idx[i + 1]],
                        rad[idx[i]] * thickness, rad[idx[i + 1]] * thickness))
    return out


# ============================================================================
# Bark noise (trunk + branches, not twigs)
# ============================================================================

def _noise_fn(cfg):
    """f(pos, tangent) → radius multiplier, or None when Noise is 0.
    One 3D noise field for the whole tree (seams at junctions match),
    stretched along each branch by Stretch so the bumps run like bark."""
    amt = float(getattr(cfg, "noise", 0.0))
    if amt <= 0.0:
        return None
    scale = max(1e-4, float(cfg.noise_scale))
    octaves = max(1, int(cfg.noise_detail))
    k_along = 1.0 / max(1e-3, float(cfg.noise_stretch)) - 1.0
    rnd = random.Random(int(cfg.noise_seed))
    seed_off = Vector((rnd.uniform(-500, 500), rnd.uniform(-500, 500),
                       rnd.uniform(-500, 500)))
    norm = sum(0.5 ** o for o in range(octaves))
    _n = mnoise.noise
    org = Vector(getattr(cfg, "noise_origin", (0, 0, 0)))

    def f(pos, tan):
        pos = pos - org
        q = pos + tan * (tan.dot(pos) * k_along)
        q = q / scale + seed_off
        v, amp = 0.0, 1.0
        for _o in range(octaves):
            v += amp * _n(q)
            q = q * 2.0
            amp *= 0.5
        # ×1.6: the octave sum then spans about ±1 (Noise = peak bump).
        return max(0.2, 1.0 + amt * 1.6 * v / norm)
    return f


_WOBBLE_X = Vector((9.321, -1.531, -7.951))
_WOBBLE_Z = Vector((6.327, 0.1671, -2.672))


def _wobble_fn(cfg, trunk_r):
    """f(pos) → offset: a smooth 3D noise field that bends whole
    branches (gnarl), Wobble × trunk radius strong. None when off."""
    amt = float(getattr(cfg, "wobble", 0.0))
    if amt <= 0.0:
        return None
    size = max(1e-3, float(cfg.wobble_size))
    rnd = random.Random(int(cfg.variety_seed) * 7 + 3)
    off = Vector((rnd.uniform(-500, 500), rnd.uniform(-500, 500),
                  rnd.uniform(-500, 500)))
    k = amt * trunk_r * 1.6
    org = Vector(getattr(cfg, "noise_origin", (0, 0, 0)))

    _n = mnoise.noise

    def vec(q):
        # (Not mnoise.noise_vector: its result depends on mathutils'
        # noise seed, which Blender sets from the clock at start-up, so
        # every Blender session bent the branches a different way.)
        return Vector((_n(q + _WOBBLE_X), _n(q), _n(q + _WOBBLE_Z)))

    def f(p):
        q = (p - org) / size + off
        v = vec(q) + vec(q * 2.0) * 0.5
        return v * (k / 1.5)
    return f


def _braid_radius(theta, strands, spread, pulse, s):
    """Polar radius (× branch radius) of the union of strand circles at
    angle theta. strands: [(angle, size, phase)]; each strand sits at
    `spread` from the axis, breathing in / out by `pulse` along the branch
    (s = distance in branch radii) so the braid looks woven."""
    best = 0.0
    for a, size, ph in strands:
        d = spread * (1.0 + pulse * math.sin(s * 0.8 + ph))
        dlt = theta - a
        sd = d * math.sin(dlt)
        if abs(sd) >= size:
            continue
        x = d * math.cos(dlt) + math.sqrt(size * size - sd * sd)
        if x > best:
            best = x
    return max(best, 0.15)


def _ring_gap(P, R, j, grow):
    """Inner-side room between the rings at path points j and j+1, as a
    share of the segment: a ring stands on the bisector of its two
    segments, so it leans by half the turn angle and eats r·tan(θ/2) of
    the segment on the inner side."""
    d = P[j + 1] - P[j]
    L = d.length
    if L < 1e-9:
        return -1.0
    eat = 0.0
    for k in (j, j + 1):
        if 0 < k < len(P) - 1:
            a, b = P[k] - P[k - 1], P[k + 1] - P[k]
            if a.length_squared > 1e-18 and b.length_squared > 1e-18:
                th = min(a.angle(b), 3.0)
                eat += R[k] * grow * math.tan(th * 0.5)
    return (L - eat) / L


def _nearest_on_path(pts, p):
    """Nearest point to `p` on the polyline `pts` ((n, 3) array)."""
    q = np.array(p[:])
    if len(pts) < 2:
        return Vector(pts[0]) if len(pts) else p.copy()
    a, d = pts[:-1], pts[1:] - pts[:-1]
    l2 = np.maximum(np.einsum('ij,ij->i', d, d), 1e-18)
    t = np.clip(np.einsum('ij,ij->i', q - a, d) / l2, 0.0, 1.0)
    c = a + d * t[:, None]
    return Vector(c[int(np.argmin(np.sum((c - q) ** 2, axis=1)))])


def _round_trunk(path, grow):
    """Round locally in arc length. Iterative ring removal and relaxation
    can erase a whole S bend when one more ring crosses the gap threshold."""
    xyz = np.asarray([p[:] for p, r, t in path])
    s = np.r_[0., np.cumsum(np.linalg.norm(np.diff(xyz, axis=0), axis=1))]
    if s[-1] < 1e-8:
        return path
    # Mirror the path through each endpoint to keep the base and tip fixed.
    x = np.vstack((2 * xyz[0] - xyz[:0:-1], xyz, 2 * xyz[-1] - xyz[-2::-1]))
    d = np.r_[-s[:0:-1], s, 2 * s[-1] - s[-2::-1]]
    ds = np.gradient(d)
    width = np.maximum(1e-8, np.array([r for p, r, t in path]) * grow * 0.85)
    out = xyz.copy()
    for i in range(1, len(path) - 1):
        a, b = np.searchsorted(d, s[i] + np.array([-5., 5.]) * width[i])
        weights = ds[a:b] * np.exp(-0.5 * ((d[a:b] - s[i]) / width[i]) ** 2)
        total = weights.sum()
        if total > 0:
            out[i] = weights @ x[a:b] / total
    return [(Vector(q), r, t) for q, (_, r, t) in zip(out, path)]


def _fit_trunk_rings(centers, offsets):
    """Keep 20% of each segment open between its two tilted rings.
    Only shorten spokes pointing into the bend, after shape and noise."""
    delta = np.diff(centers, axis=0)
    length = np.linalg.norm(delta, axis=1)
    axis = delta / np.maximum(length[:, None], 1e-12)
    left = np.einsum('ijk,ik->ij', offsets[:-1], axis)
    right = -np.einsum('ijk,ik->ij', offsets[1:], axis)
    reach = np.maximum(left.max(axis=1), 0.) + np.maximum(right.max(axis=1), 0.)
    ratio = np.minimum(1., 0.8 * length / np.maximum(reach, 1e-12))
    scale = np.ones(offsets.shape[:2])
    for part, projection in ((scale[:-1], left), (scale[1:], right)):
        limit = np.maximum(projection.max(axis=1), 0.) * ratio
        np.minimum(part, np.where(projection > 0., limit[:, None] /
                                  np.maximum(projection, 1e-12), 1.), out=part)
    # A tight U-turn can also bring non-adjacent rings together. Carry
    # the inside clearance along the transported spokes on either side,
    # fading back to full radius with distance, independent of resolution.
    radius = np.linalg.norm(offsets, axis=2).max(axis=1)
    step = 0.18 * length / np.maximum(np.maximum(radius[:-1], radius[1:]), 1e-12)
    for i, delta in enumerate(step):
        scale[i + 1] = np.minimum(scale[i + 1], scale[i] + delta)
    for i in range(len(step) - 1, -1, -1):
        scale[i] = np.minimum(scale[i], scale[i + 1] + step[i])
    offsets *= scale[:, :, None]


def _relax_bends(path, lo, grow=1.0, thin=True, iters=60):
    # Store immutable coordinates only. The caller may reshape the returned
    # vectors while welding or applying a branch profile.
    key = tuple((p[:], r, t) for p, r, t in path)
    return [(Vector(p), r, t) for p, r, t in
            _cached_bends(key, lo, grow, thin, iters)]


@lru_cache(maxsize=128)
def _cached_bends(key, lo, grow, thin, iters):
    path = [(Vector(p), r, t) for p, r, t in key]
    return tuple((p[:], r, t) for p, r, t in
                 _solve_bends(path, lo, grow, thin, iters))


def _solve_bends(path, lo, grow, thin, iters):
    """Make every pair of neighbouring rings clear each other on the
    inside of bends: points of crowded segments (close points, so the
    tube can't turn that fast at that radius) are dropped where that
    keeps the shape, then the path is relaxed (each such point moved
    towards its neighbours' midpoint) until the bend radius fits the
    tube. Points before `lo` and the last one never move."""
    if lo == 1:  # trunk has no parent junction to lock
        return _round_trunk(path, grow)
    P = [p[0].copy() for p in path]
    R = [p[1] for p in path]
    T_ = [p[2] for p in path]
    n = len(P)
    if thin:
        # Rings closer than a quarter radius on a bend add nothing but
        # folds: drop them (not the fixed ones).
        keep = list(range(min(lo, n)))
        for i in range(lo, n - 1):
            last = keep[-1]
            if (P[i] - P[last]).length < 0.25 * max(R[i], R[last]) * grow:
                a, b = P[i] - P[last], P[i + 1] - P[i]
                if a.length_squared > 1e-18 and b.length_squared > 1e-18 \
                        and a.angle(b) > 0.05:
                    continue
            keep.append(i)
        keep.append(n - 1)
        P = [P[i] for i in keep]
        R = [R[i] for i in keep]
        T_ = [T_[i] for i in keep]
        n = len(P)
    P, ok = _relax_iter(P, R, lo, grow, iters, 0.2)
    if not ok and n - lo > 4:
        P = _relax_coarse(P, R, lo, grow, iters)
    return [(P[i], R[i], T_[i]) for i in range(n)]


def _relax_iter(P, R, lo, grow, iters, thr):
    """The relaxation itself: points of segments with less than `thr`
    inner-side room move towards their neighbours' midpoint. Returns
    (points, every segment fits)."""
    n = len(P)
    for _ in range(iters):
        bad = set()
        # A bend consumes the same space on both adjacent segments.
        # Compute it once, sharing the edge vectors across both tests.
        edges = [b - a for a, b in zip(P, P[1:])]
        prev = 0.0
        for j, a in enumerate(edges):
            length = a.length
            take = 0.0
            if j + 2 < n and a.length_squared > 1e-18:
                b = edges[j + 1]
                if b.length_squared > 1e-18:
                    take = R[j + 1] * grow * math.tan(min(a.angle(b), 3.0) * 0.5)
            gap = (length - (prev + take)) / length if length >= 1e-9 else -1.
            prev = take
            if gap < thr:
                for k in (j - 1, j, j + 1, j + 2):
                    if lo <= k < n - 1:
                        bad.add(k)
        if not bad:
            return P, True
        newP = list(P)
        for k in bad:
            newP[k] = P[k].lerp((P[k - 1] + P[k + 1]) * 0.5, 0.5)
        if all(newP[k][:] == P[k][:] for k in bad):
            return P, False
        P = newP
    return P, False


def _relax_coarse(P, R, lo, grow, iters):
    """Dense rings on a tight bend (a twisted Oval / Lobes or a braid is
    densified to hundreds of rings; high Smoothness): the point-by-point
    relaxation crawls — it rounds a corner over k points in ~k² passes —
    and ran out of passes with the rings still crossing: a fold, which
    the union turned into a flat broken patch on the bark. So: relax a
    COARSE copy of the path (points ~3/4 radius apart, which converges
    in a few passes), put every point back on that rounded path at its
    own place along the length, and polish."""
    n = len(P)
    cum = [0.0]
    for i in range(1, n):
        cum.append(cum[-1] + (P[i] - P[i - 1]).length)
    first = max(lo - 1, 0)
    keep = list(range(first + 1))
    for i in range(first + 1, n - 1):
        h = 0.75 * max(R[i], R[keep[-1]]) * grow
        if cum[i] - cum[keep[-1]] >= h and cum[-1] - cum[i] >= 0.5 * h:
            keep.append(i)
    keep.append(n - 1)
    if len(keep) - first < 3:
        return P
    cP, _ok = _relax_iter([P[i] for i in keep], [R[i] for i in keep],
                          min(lo, len(keep) - 1), grow, max(iters, 400),
                          0.3)
    out = list(P)
    m = len(keep)
    for c in range(first, m - 1):
        i0, i1 = keep[c], keep[c + 1]
        span = cum[i1] - cum[i0]
        if span < 1e-12:
            continue
        p0 = cP[c - 1] if c > 0 else cP[c] * 2 - cP[c + 1]
        p3 = cP[c + 2] if c + 2 < m else cP[c + 1] * 2 - cP[c]
        for i in range(max(i0 + 1, lo), i1):
            out[i] = _catmull(p0, cP[c], cP[c + 1], p3,
                              (cum[i] - cum[i0]) / span)
        if i0 >= lo:
            out[i0] = cP[c]
    return _relax_iter(out, R, lo, grow, iters, 0.2)[0]


def _knob_tail(path, r_k, seg, cfg, rng, abs_r=0.0, abs_len=0.0):
    """Replace the end of a knob branch: the marked edge is shortened to
    Stub Length × radius, the branch keeps at least the knob radius (no
    taper to a point), then a collar swelling to Swell × radius over
    Knob Length × radius ends in the cut rim. Knob Random varies size
    and lengths per knob."""
    jit = max(0.1, 1.0 + cfg.knob_random * (rng.random() * 2 - 1))
    jit2 = max(0.1, 1.0 + cfg.knob_random * (rng.random() * 2 - 1))
    if abs_r > 0:
        # The artist's own radius (Skeleton tab) = the widest part of the
        # knob, so the collar swells to exactly that. No random.
        r_k, jit = abs_r / max(0.3, cfg.knob_swell), 1.0
    r_k = max(r_k, 1e-5) * jit
    cum = _cum_len(path)
    L = cum[-1]
    stub = (abs_len if abs_len > 0 else
            max(1e-4, getattr(cfg, "knob_stub", 3.0) * r_k * jit2))
    if seg > stub and L > 1e-6:
        s_cut = max(L * 0.05, L - seg + stub)
        end = _resample_at(path, cum, s_cut)
        path = [p for p, c in zip(path, cum) if c < s_cut - 1e-6] + [end]
        cum = _cum_len(path)
        L = cum[-1]
    # (the first point keeps its radius: a child's hidden base ring)
    path = path[:1] + [(p, max(r, r_k), t) for p, r, t in path[1:]]
    kl = min(0.6 * L, max(1e-4, cfg.knob_length * r_k * jit))
    s0 = L - kl
    head = [p for p, c in zip(path, cum) if c < s0 - 1e-6] or [path[0]]
    sw = max(0.3, cfg.knob_swell)
    r0 = _resample_at(path, cum, s0)[1] if s0 > 1e-6 else path[0][1]
    tail = []
    for f, r in ((0.0, r0), (0.45, r0 + (r_k * sw - r0) * 0.6),
                 (0.8, r_k * sw), (1.0, r_k * sw * 0.92)):
        s = s0 + kl * f
        if s <= 1e-6 and head:
            continue
        p, _r, t = _resample_at(path, cum, s)
        tail.append((p, r, t))
    return head + tail


# ============================================================================
# Sculpt atlas (UVMap4): one non-overlapping island per skeleton branch
# ============================================================================
#
# The sculpt normal map lives on UVMap4 (the first free TexCoord after the
# encoding). Every skeleton branch gets one island: U around (in metres,
# so the texel density is even and tapering keeps its shape), V along the
# branch, normalised to the skeleton length. Island sizes and positions
# come from the SKELETON only (not sides / smoothness / pruning), so every
# LOD of the tree maps onto the same normal map. Twigs and the hidden child
# base caps go to ATLAS_DUMP, a corner kept flat after the bake.

ATLAS_DUMP = (0.002, 0.002)
ATLAS_PAD = 0.006            # gap between islands (0..1 UV space)
ATLAS_START = 0.012          # islands keep clear of the dump corner


class _Island:
    """One skeleton branch in the atlas. Metres; v runs 0..L along the
    branch. Tall branches are cut into `n` chunks side by side (a tall
    trunk would otherwise set the atlas scale). A face belongs to the
    chunk its lower ring is in and may run `ov` past the chunk's top."""
    __slots__ = ("R", "L", "n", "cl", "ov", "lo", "hi", "place")

    def rect(self, c):
        return (2 * math.pi * self.R,
                (self.lo if c == 0 else 0.0) + self.cl
                + (self.ov if self.n > 1 else 0.0)
                + (self.hi if c == self.n - 1 else 0.0))

    def chunk(self, v):
        return min(self.n - 1, max(0, int(v / self.cl + 1e-6)))

    def local(self, c, v):
        return (self.lo if c == 0 else 0.0) + v - c * self.cl


def _atlas_islands(sk, cfg):
    """{branch id: _Island}, from the skeleton only (stable across LODs)."""
    co, rad = sk["co"], sk["radius"]
    grow = ((1.0 + max(0.0, cfg.flare))
            * (1.0 + max(0.0, getattr(cfg, "noise", 0.0)))
            * (1.0 + max(0.0, getattr(cfg, "radius_random", 0.0)))
            * (1.0 + max(0.0, getattr(cfg, "oval", 0.0)))
            * (1.0 + (max(0.0, getattr(cfg, "lobe_depth", 0.0))
                      * (1.0 + getattr(cfg, "lobe_random", 0.0))
                      if getattr(cfg, "lobes", 0) > 0 else 0.0)))
    out = {}
    for b in sk["branches"]:
        if b.get("cut"):
            continue
        idx = list(b["vert_indices"])
        if b["entry_vert_idx"] >= 0:
            idx.insert(0, b["entry_vert_idx"])
        segs = [(co[idx[i + 1]] - co[idx[i]]).length
                for i in range(len(idx) - 1)]
        isl = _Island()
        isl.R = max(1e-5, max(rad[i] for i in b["vert_indices"])
                    * cfg.thickness * grow)
        isl.L = max(1e-5, sum(segs))
        isl.ov = 1.1 * max(segs, default=0.0)
        isl.lo = 2.2 * isl.R if b["entry_vert_idx"] < 0 else 0.0
        tip_r = rad[b["vert_indices"][-1]]
        isl.hi = 2.2 * isl.R if (tip_r > 1e-5 / max(cfg.thickness, 1e-6)
                                 or "knob" in b) else 0.0
        if b.get("twister"):
            isl.R *= max(1.0, (cfg.tw_spread + cfg.tw_size)
                         * (1.0 + cfg.tw_random)) * (1.0 + cfg.tw_pulse)
        if "knob" in b:
            isl.R = max(isl.R, rad[b["knob"]] * cfg.thickness * grow
                        * (1 + cfg.knob_random) * max(1.0, cfg.knob_swell))
            if b.get("knob_abs", (0.0, 0.0))[0] > 0:
                isl.R = max(isl.R, b["knob_abs"][0] * grow)
        isl.n, isl.cl = 1, isl.L
        out[b["id"]] = isl
    return out


_ATLAS_MEMO = {}       # islands' sizes → (scale, {id: (n, cl, place)})


def _atlas_layout(sk, cfg):
    """Islands placed in the unit square → ({id: _Island}, scale). Tries
    a few chunk heights (cutting tall branches) and keeps the layout with
    the most texels per metre. The last layouts are remembered: a rebuild
    that leaves the skeleton's sizes alone (sides, smoothness, twigs,
    leaves, UV settings) doesn't pack again."""
    pad = max(1, int(getattr(cfg, "atlas_pad", 12))) / 2048.0
    out = _atlas_islands(sk, cfg)
    if not out:
        return out, 1.0
    key = (pad, tuple((i, isl.R, isl.L, isl.ov, isl.lo, isl.hi)
                      for i, isl in out.items()))
    hit = _ATLAS_MEMO.get(key)
    if hit is not None:
        for i, isl in out.items():
            isl.n, isl.cl, isl.place = hit[1][i]
        return out, hit[0]
    area = sum(2 * math.pi * i.R * i.L for i in out.values())

    def cut(f):
        h_max = math.sqrt(area) * f if f else None
        for isl in out.values():
            n = 1
            if h_max and isl.L > h_max:
                n = min(16, int(math.ceil(isl.L / h_max)))
            isl.n, isl.cl = n, isl.L / n

    best = None
    for f in (None, 1.0, 0.7, 0.5, 0.35, 0.25):
        cut(f)
        scale = _atlas_pack(out, pad, place=False)
        if best is None or scale > best[0] * 1.02:
            best = (scale, f)
    cut(best[1])
    scale = _atlas_pack(out, pad)
    if len(_ATLAS_MEMO) >= 4:
        _ATLAS_MEMO.pop(next(iter(_ATLAS_MEMO)))
    _ATLAS_MEMO[key] = (scale, {i: (isl.n, isl.cl, list(isl.place))
                                for i, isl in out.items()})
    return out, scale


def _atlas_pack(islands, pad=ATLAS_PAD, place=True):
    """Shelf-pack every island chunk into the unit square. Sets
    island.place = [(cx, y0) per chunk] (unless place=False: only the
    scale is wanted); returns the metres → UV scale."""
    rects = {(i, c): isl.rect(c) for i, isl in islands.items()
             for c in range(isl.n)}
    if not rects:
        return 1.0
    order = sorted(rects, key=lambda k: (-rects[k][1], k))
    area = sum(w * h for w, h in rects.values())
    widest = max(w for w, h in rects.values())
    room = 1.0 - ATLAS_START - pad
    wh = [rects[k] for k in order]

    def height(W, gap):
        """Total height of the shelves (same walk as shelf(), which also
        keeps the positions — only needed for the winner)."""
        x = y = shelf_h = 0.0
        for w, h in wh:
            if x > 0 and x + w > W:
                y += shelf_h + gap
                x = shelf_h = 0.0
            x += w + gap
            if h > shelf_h:
                shelf_h = h
        return y + shelf_h

    def shelf(W, gap):
        x = y = shelf_h = 0.0
        pos = {}
        for k in order:
            w, h = rects[k]
            if x > 0 and x + w > W:
                y += shelf_h + gap
                x = shelf_h = 0.0
            pos[k] = (x, y)
            x += w + gap
            shelf_h = max(shelf_h, h)
        return pos, y + shelf_h

    best = None
    for f in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.75,
              2.0, 2.5, 3.0):
        W = max(widest, math.sqrt(area) * f)
        gap = used = 0.0
        for _it in range(3):      # the gap is a fraction of the final size
            used = gap
            scale = room / max(W, height(W, gap))
            gap = pad / scale
        if best is None or scale > best[0]:
            best = (scale, W, used)
    scale = best[0]
    if not place:
        return scale
    pos, _H = shelf(best[1], best[2])
    for i, isl in islands.items():
        isl.place = []
        for c in range(isl.n):
            x, y = pos[(i, c)]
            w, _h = rects[(i, c)]
            isl.place.append((ATLAS_START + (x + w * 0.5) * scale,
                              ATLAS_START + y * scale))
    return scale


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
    pruned = {b["id"] for b in branches if b.get("cut")}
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
    A = _Acc()

    # Smooth Curve / Resolution: the wood's axis is a rounded, resampled
    # copy of the skeleton (`_branch_curve`); `co` becomes where that axis
    # passes for each vertex, so junctions sit on the rounded parent.
    resampled = cfg.resample > 0.0 or cfg.resample_branch > 0.0
    curved = cfg.curve_smooth > 0.0 or resampled
    if curved:
        co = list(co)

    # Roots (and anything growing off them) are part of the trunk for the
    # wind: trunk pivot, trunk colour, so they never sway like branches.
    rootset = set(sk.get("root_ids") or ())
    for rb in branches:
        if rb["parent_id"] in rootset:
            rootset.add(rb["id"])
    tv0 = branches[0]["vert_indices"][0]
    for rb in branches:
        if rb["parent_id"] < 0 and rb["id"] not in rootset:
            tv0 = rb["vert_indices"][0]
            break
    trunk_pivot = (sk["bx"][tv0], sk["by"][tv0], sk["bz"][tv0])

    items = []
    for b in branches:
        if b["id"] in pruned:
            continue
        seg_last = None
        if curved:
            path, seg_last = _branch_curve(b, sk, cfg, co)
        else:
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
        par_r = 0.0
        if has_parent:
            j = b["entry_vert_idx"]
            pb, pk = owner.get(j, (None, None))
            pr = rad[j] * cfg.thickness
            par_r = pr if pb is not None else 0.0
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
        is_root = b["id"] in rootset
        items.append({"id": b["id"], "depth": b["depth"], "path": path,
                      "parent": (pb["id"] if has_parent and pb is not None
                                 else -1),
                      "has_parent": has_parent, "cyls": cyls, "pdir": pdir,
                      "par_r": par_r, "parent_id": b["parent_id"],
                      "at_base": bool(has_parent and pb is not None
                                      and pk == 0),
                      "twister": bool(b.get("twister")),
                      "knob_r": (rad[b["knob"]] * cfg.thickness
                                 if "knob" in b else None),
                      "knob_abs": b.get("knob_abs", (0.0, 0.0)),
                      "knob_seg": (0.0 if "knob" not in b
                                   else seg_last if seg_last is not None
                                   and b["knob"] != b["vert_indices"][-1]
                                   else (co[b["vert_indices"][-1]]
                                         - co[b["knob"]]).length),
                      "twm": _twist_profile(b, sk),
                      "pivot": (trunk_pivot if is_root else
                                (sk["bx"][v0], sk["by"][v0], sk["bz"][v0]))})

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
                      "parent": tw["parent_id"],
                      "parent_id": tw["parent_id"],
                      "has_parent": True, "cyls": cyls,
                      "pdir": (bb - a).normalized() if L > 1e-9 else None,
                      "pivot": (q.x, q.y, q.z), "par_r": tw["parent_r"],
                      "sides": min(cfg.sides, 4), "flare": False})
        next_id += 1

    n_sk_br = len(branches)
    a_isl, a_scale = _atlas_layout(sk, cfg)
    noise_f = _noise_fn(cfg)
    wobble_f = _wobble_fn(cfg, trunk_r)
    ovals = {}         # id → oval amount (the child clamp needs the parent's)
    rmuls = {}         # id → radius multiplier (same)
    base_parents = {it["parent_id"] for it in items if it.get("at_base")}
    relaxed = set()    # ids whose path _relax_bends moved (junctions follow)
    shapes = {}        # id → the branch's Oval / Lobes section along its path

    ranges = []        # per branch: (id, first vert, end vert, sides)
    uv_track = {}      # id → (path points, bark V) for Matched Bark UV
    for it in items:
        path, has_parent, cyls = it["path"], it["has_parent"], it["cyls"]
        S = it.get("sides", cfg.sides)
        is_twig = it["id"] >= n_sk_br
        rng = _LazyRandom(int(cfg.variety_seed) * 100003 + it["id"] * 31 + 7)
        r_mul, e_ov, ph_ov = 1.0, 0.0, 0.0
        if not is_twig:
            if cfg.radius_random > 0:
                r_mul = max(0.05, 1.0 + cfg.radius_random
                            * (rng.random() * 2 - 1))
            if cfg.oval > 0:
                e_ov = cfg.oval * (1.0 + cfg.oval_random
                                   * (rng.random() * 2 - 1))
                # Sliders are uncapped; 0.95 keeps the flat side > 0.
                e_ov = min(0.95, max(0.0, e_ov))
                ph_ov = rng.random() * math.pi
        # Twist: the cross-section shape (oval, lobes), the noise and
        # optionally the bark UVs turn along the branch.
        tw_rate, n_lobes, lobe_d = 0.0, 0, 0.0
        if not is_twig:
            if cfg.twist != 0.0:
                sgn = 1.0
                if cfg.twist_dir == 'LEFT':
                    sgn = -1.0
                elif cfg.twist_dir == 'RANDOM':
                    sgn = 1.0 if rng.random() < 0.5 else -1.0
                tw_rate = (math.radians(cfg.twist) * sgn
                           * (1.0 + cfg.twist_random * (rng.random() * 2 - 1)))
            if cfg.lobes > 0 and cfg.lobe_depth > 0:
                n_lobes = int(cfg.lobes)
                lobe_d = cfg.lobe_depth * (1.0 + cfg.lobe_random
                                           * (rng.random() * 2 - 1))
        # Twister: the section is the union of `Strands` circles around
        # the axis, turning with Braid Twist → a braid that stays one mesh.
        strands = None
        if it.get("twister") and not is_twig:
            n_s = max(2, int(cfg.tw_strands))
            S = max(S, n_s * max(2, int(cfg.tw_sides)))
            tw_rate += math.radians(cfg.tw_turns) * (
                1.0 + cfg.tw_random * (rng.random() * 2 - 1))
            strands = [(2 * math.pi * j / n_s,
                        cfg.tw_size * (1.0 + cfg.tw_random
                                       * (rng.random() * 2 - 1)),
                        rng.random() * 2 * math.pi) for j in range(n_s)]
        ovals[it["id"]] = min(0.9, e_ov + max(0.0, lobe_d)
                              + (0.5 if strands else 0.0))
        rmuls[it["id"]] = r_mul
        if r_mul != 1.0:
            path = [(p, r * r_mul, t) for p, r, t in path]
        if wobble_f is not None:
            # Same field for parent and child: the junction point moves
            # with its parent's axis. Twigs fade it out towards their tip
            # (it sits on a leaf clump).
            m_ = len(path) - 1
            path = [(p + wobble_f(p) * ((1.0 - j / max(m_, 1)) if is_twig
                                        else 1.0), r, t)
                    for j, (p, r, t) in enumerate(path)]

        # The parent's path was moved off its skeleton by _relax_bends
        # (a tight bend is rounded; the tube can cut the corner by more
        # than its radius): the junction follows it. Left at the skeleton
        # vertex the child started OUTSIDE its parent there, and its
        # capped base showed as a flat patch on the bark.
        # The same goes for a parent on a rounded / resampled curve: its
        # rings cut the corners of the curve, and twigs were planned on
        # the raw skeleton.
        if has_parent and (it.get("parent_id") in relaxed or (
                curved and (is_twig or resampled))):
            par = uv_track.get(it["parent_id"])
            if par is not None:
                if par[2] is None:
                    par[2] = np.array([p[:] for p in par[0]])
                q = _nearest_on_path(par[2], path[0][0])
                if (q - path[0][0]).length > 0.05 * max(
                        it.get("par_r", 0.0), 1e-6):
                    path[0] = (q, path[0][1], path[0][2])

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

        # Shape fade: a child leaves its parent ROUND and takes its own
        # Oval / Lobes / braid over SHAPE_FADE base radii. A shaped base
        # had to be shrunk until even its widest side fitted inside the
        # parent's thinnest — with Oval that was a third of the radius,
        # regrown at BASE_GROW: pinched branch bases, and roots too thin
        # to close the trunk's base (a step and a hole under the trunk).
        own = (1.0 + e_ov) * (1.0 + max(0.0, lobe_d))
        fade_len = 0.0
        # (A trunk with roots at its first vertex fades the same way at
        # its base: the roots meet a round foot, not an oval's thin side.)
        if ((has_parent or it["id"] in base_parents)
                and (own > 1.0 or strands is not None)):
            fade_len = min(SHAPE_FADE * r_base, cum[-1] * 0.5)

        def shape_fade(c):
            return _smooth(c / fade_len) if c < fade_len else 1.0

        # Connect: the base ring sits on the parent's axis and must stay
        # INSIDE the parent (a polygon: its flat sides are closer than its
        # radius), or its rim pokes out of the bark on both sides and the
        # union leaves a ridge / notch there. Only the hidden ring shrinks.
        if has_parent and cfg.connect and it.get("par_r", 0.0) > 1e-6:
            r_in = 0.85 * math.cos(math.pi / cfg.sides) * it["par_r"]
            # The parent's own Radius Random / Oval change its bark.
            pid = it.get("parent_id")
            r_in *= rmuls.get(pid, 1.0)
            if it.get("at_base"):
                # Roots at the trunk's first vertex: there is no bark to
                # stay inside (they start in the capped base and together
                # close it), so the trunk's shape doesn't shrink them.
                room = 1.0
            else:
                room = None
                psh = shapes.get(pid)
                if psh is not None and len(path) >= 2:
                    # The parent's real width across this child, at the
                    # ring it leaves from (not its thinnest side anywhere:
                    # a branch leaving an oval trunk's narrow side has the
                    # whole wide side as room).
                    k_par = uv_track[pid]
                    if k_par[2] is None:
                        k_par[2] = np.array([p[:] for p in k_par[0]])
                    p0 = np.array(path[0][0][:])
                    k = int(np.argmin(np.sum((k_par[2] - p0) ** 2, axis=1)))
                    u_ax = psh[1][min(k, len(psh[1]) - 1)]
                    d_ = path[1][0] - path[0][0]
                    if d_.length_squared > 1e-12:
                        room = _parent_room(psh, k, u_ax, d_.normalized())
                if room is None:
                    room = 1.0 - ovals.get(pid, 0.0)
            r_in *= room
            if path[0][1] > r_in:
                path[0] = (path[0][0], r_in, path[0][2])
            # ...and a thick child (Branch Start near 1, Flare) may only
            # GROW GENTLY out of that hidden ring: BASE_GROW per metre of
            # path. Jumping back to the full (flared) radius at the next
            # ring made a short steep cone whose heel poked through the
            # parent's bark right at the junction — a stepped ledge /
            # collar, worst on shallow branches as thick as their parent.
            # Its own shape counts as far as it has faded in by then.
            for j in range(1, len(path) - 1):
                lim = ((r_in + BASE_GROW * cum[j])
                       / (1.0 + (own - 1.0) * shape_fade(cum[j])))
                if path[j][1] <= lim:
                    break          # free from here on
                path[j] = (path[j][0], lim, path[j][2])
            if it.get("at_base"):
                # ROOT FLARE: roots at the trunk's first vertex widen
                # towards the trunk's own radius next to it, so together
                # they cover the trunk's foot (thinner roots left its rim
                # standing out as a collar). The hidden ring keeps its
                # clamp: at full radius the rims of all the roots crossed
                # each other and the trunk — a crinkled seam.
                r_t = it["par_r"] * rmuls.get(pid, 1.0)
                fl = min(ROOT_FLARE * r_t, cum[-1] * 0.5)
                if fl > 1e-9:
                    path = [path[0]] + [
                        (p, max(r, r_t * (1.0 - _smooth(c / fl)))
                         if c < fl else r, t)
                        for (p, r, t), c in zip(path[1:], cum[1:])]

        # A trunk with roots at its first vertex ends in a DOME below it,
        # not a flat cap: the roots are thinner than the trunk (Branch
        # Start, the hidden-ring clamp), so the cap's rim overhung them —
        # a hard collar ring all round where the trunk meets the roots.
        if (not has_parent and it["id"] in base_parents and len(path) >= 2
                and path[0][1] > 1e-6):
            p0, r0, t0 = path[0]
            d0 = path[1][0] - p0
            if d0.length_squared > 1e-12:
                d0.normalize()
                depth = FOOT_DOME * r0
                foot = []
                for k in range(FOOT_RINGS, 0, -1):
                    a_ = 0.5 * math.pi * k / (FOOT_RINGS + 0.5)
                    foot.append((p0 - d0 * (depth * math.sin(a_)),
                                 r0 * math.cos(a_), t0))
                path = foot + path
                cum = _cum_len(path)

        # ── Knob: the branch ends in a short swollen stub with a cut end
        knob = it.get("knob_r") is not None and not is_twig
        if knob and len(path) >= 2:
            path = _knob_tail(path, it["knob_r"] * r_mul, it["knob_seg"],
                              cfg, rng, *it.get("knob_abs", (0.0, 0.0)))
            cum = _cum_len(path)

        # Twister: enough rings to show the braid (≈16 per strand turn,
        # and no further apart than half the branch radius).
        # Twisted oval / lobes too: a ring may turn the shape at most 1/8
        # of its symmetry period, or long segments shear the faces into
        # folds (a 10 m segment at 20°/m turned 5 lobes by 200°).
        period = None
        if strands is not None:
            period = 2 * math.pi / len(strands)
        elif n_lobes:
            period = 2 * math.pi / n_lobes
        elif e_ov > 0:
            period = math.pi
        twisting = period is not None and abs(tw_rate) > 1e-6
        if (strands is not None or twisting) and len(path) >= 2:
            step = 0.5 * r_base if strands is not None else float("inf")
            if twisting:
                step = min(step, period / 8.0 / abs(tw_rate))
            total = sum((path[j][0] - path[j - 1][0]).length
                        for j in range(1, len(path)))
            step = max(step, 1e-3, total / 800.0)    # ≤ ~800 rings
            dense = [path[0]]
            for j in range(1, len(path)):
                seg_l = (path[j][0] - path[j - 1][0]).length
                m_ = int(seg_l / step)
                for q in range(1, m_ + 1):
                    f_ = q / (m_ + 1)
                    pa, pb = path[j - 1], path[j]
                    dense.append((pa[0].lerp(pb[0], f_),
                                  pa[1] + (pb[1] - pa[1]) * f_,
                                  pa[2] + (pb[2] - pa[2]) * f_))
                dense.append(path[j])
            path = dense
            cum = _cum_len(path)

        # Rings must not cross on the inside of a bend (the tube folds into
        # itself where the bend is tighter than the radius).
        if not is_twig and len(path) >= 3:
            before = path
            path = _relax_bends(path, 2 if has_parent else 1,
                                (1.0 + e_ov) * (1.0 + max(0.0, lobe_d))
                                * (1.0 + (cfg.noise if cfg.noise > 0
                                          else 0.0)),
                                thin=strands is None and not twisting)
            if len(path) != len(before) or any(
                    (a[0] - b[0]).length_squared > (0.05 * a[1]) ** 2
                    for a, b in zip(before, path)):
                relaxed.add(it["id"])
            cum = _cum_len(path)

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

        # ── Branch record ─────────────────────────────────────────────
        # Only the path-level work happens per branch in Python. The ring
        # vertices, normals, faces and UVs of ALL branches are built in
        # one go by _assemble() (numpy), from the rows recorded here.
        bx, by, bz = it["pivot"]
        bid = it["id"]
        tip_point = path[-1][1] < 1e-5
        ring_count = n - 1 if tip_point else n
        nf = None if is_twig else noise_f
        if knob:
            tip_point = False
            ring_count = n
        shaped = e_ov > 0 or n_lobes > 0 or strands is not None
        tw_cum = _cum_len(path)
        twm = it.get("twm")
        if twm is None or not tw_rate:
            tw_ang = [tw_rate * c for c in tw_cum]
        else:
            # Twist x per skeleton vertex: the turning speed follows it
            # along the branch (by branch_t, which every ring carries).
            m_ = np.interp([p[2] for p in path], twm[0], twm[1])
            seg = np.diff(np.asarray(tw_cum)) * 0.5 * (m_[1:] + m_[:-1])
            tw_ang = (tw_rate * np.concatenate(([0.0], np.cumsum(seg)))
                      ).tolist()

        # Bark UVs: Around tiles around; along per branch circumference
        # (× Along) or per Tile Length metres; offsets + random shift.
        around = max(1, int(cfg.uv_around))
        if cfg.uv_mode == 'ABSOLUTE':
            per_m = 1.0 / max(cfg.uv_tile, 1e-6)
        else:
            per_m = around / (2 * math.pi * r_base * max(cfg.uv_scale, 1e-6))
        ou, ov = cfg.uv_off_u, cfg.uv_off_v
        s0 = 0.0
        par = uv_track.get(it.get("parent", -1))
        if cfg.uv_match and has_parent and par is not None:
            # Continue from Parent: V starts at the parent's V at the
            # junction (the grain runs on) and the U seam is turned to
            # the underside of the branch, where it's least seen.
            if par[2] is None:
                par[2] = np.array([p[:] for p in par[0]])
            p0 = np.array(path[0][0][:])
            ov = par[1][int(np.argmin(np.sum((par[2] - p0) ** 2, axis=1)))]
            down = Vector((0.0, 0.0, -1.0))
            d = down - T[0] * down.dot(T[0])
            if d.length_squared > 1e-4:
                s0 = math.atan2(d.dot(T[0].cross(N[0])),
                                d.dot(N[0])) / (2 * math.pi)
        elif cfg.uv_random > 0:
            rr = random.Random(bid * 7919 + 13)
            ou += rr.random() * cfg.uv_random
            ov += rr.random() * cfg.uv_random
        vcoord = [c * per_m + ov for c in cum]
        uv_track[bid] = [P, vcoord, None]    # (array made when a child asks)
        u_tw = ([a / (2 * math.pi) * around for a in tw_ang]
                if tw_rate and cfg.twist_uv else None)

        # Sculpt atlas island (see _atlas_islands): metres → UV.
        isl = None if is_twig else a_isl.get(bid)
        if isl is None:
            a_v = [0.0] * len(cum)
        else:
            a_v = [isl.L * (c_ / cum[-1] if cum[-1] > 1e-9 else 0.0)
                   for c_ in cum]

        nR = ring_count
        row0 = len(A.r)
        A.pos.extend(P[:nR])
        A.T.extend(T[:nR])
        A.N.extend(N[:nR])
        A.r.extend([p[1] for p in path[:nR]])
        A.t.extend([p[2] for p in path[:nR]])
        A.tw.extend(tw_ang[:nR])
        if fade_len > 0:
            sf = [shape_fade(c) for c in tw_cum]
        else:
            sf = None
        A.sf.extend(sf[:nR] if sf else [1.0] * nR)
        if (e_ov > 0 or n_lobes > 0) and strands is None:
            shapes[bid] = (N, T, tw_ang, ph_ov, e_ov, n_lobes, lobe_d,
                           max(0.1, cfg.lobe_sharp),
                           sf if sf else [1.0] * n)
        A.vc.extend(vcoord[:nR])
        A.av.extend(a_v[:nR])
        A.sh.extend([ou - u for u in u_tw[:nR]] if u_tw else [ou] * nR)
        v_first = A.n_v
        f0, l0 = A.n_f, A.n_l
        n_quads = (nR - 1) * S
        A.n_v += nR * S
        A.n_f += n_quads
        A.n_l += n_quads * 4
        if n_quads:
            A.lt_size.append(4)
            A.lt_count.append(n_quads)
        last_row = row0 + nR - 1

        def disk(c, cy, r):
            """Sculpt-atlas circle (cap): centre x, centre y, radius (UV)."""
            r = min(r, isl.R) * 0.9
            cx, y0 = isl.place[c]
            return (cx, y0 + cy * a_scale, r * a_scale)

        if tip_point:
            A.tips.append((last_row, A.n_v, A.n_l, S, vcoord[-1], a_v[-1]))
            A.extra.append((A.n_v, path[-1][0], 0.0, path[-1][2], T[-1]))
            A.n_v += 1
            A.n_f += S
            A.n_l += 3 * S
            A.lt_size.append(3)
            A.lt_count.append(S)
        elif knob:
            A.knobs.append({
                "row": last_row, "S": S, "v": A.n_v, "l": A.n_l,
                "pos": path[nR - 1][0], "r": path[nR - 1][1],
                "t": path[nR - 1][2], "T": T[nR - 1], "isl": isl,
                "vc": vcoord[nR - 1], "av": a_v[nR - 1], "s0": s0,
                "around": around,
                "sh": ou - (u_tw[nR - 1] if u_tw else 0.0)})
            A.n_v += S + 1
            A.n_f += 2 * S
            A.n_l += 7 * S
            A.lt_size.extend((4, 3))
            A.lt_count.extend((S, S))
        else:
            # End cap.
            if isl is not None and isl.hi > 0:
                c = isl.n - 1
                dk = disk(c, isl.local(c, isl.L)
                          + (isl.ov if isl.n > 1 else 0.0) + 1.1 * isl.R,
                          path[nR - 1][1])
            else:
                dk = None
            A.caps.append((last_row, False, A.n_l, S, dk))
            A.n_f += 1
            A.n_l += S
            A.lt_size.append(S)
            A.lt_count.append(1)
        if not has_parent or cfg.connect:
            # Trunk base; with Connect also child bases (closed tubes are
            # needed for the union — the cap ends up inside the parent).
            dk = None
            if not has_parent and isl is not None and isl.lo > 0:
                dk = disk(0, 1.1 * isl.R, path[0][1])
            A.caps.append((row0, True, A.n_l, S, dk))
            A.n_f += 1
            A.n_l += S
            A.lt_size.append(S)
            A.lt_count.append(1)
        if strands is not None:
            A.strands.append((row0, nR, strands, tw_cum[:nR],
                              max(r_base, 1e-6)))
        if welding and wl > 0:
            A.welds.append({"v": v_first, "n": nR, "S": S, "cyls": cyls,
                            "path": path, "cum": cum, "d": T[0],
                            "pdir": it.get("pdir"), "wl": wl})
        A.b_n.append(nR)
        A.b_S.append(S)
        A.b_row.append(row0)
        A.b_v.append(v_first)
        A.b_nv.append(A.n_v - v_first)
        A.b_l.append(l0)
        A.b_nf.append(A.n_f - f0)
        A.b_id.append(bid)
        A.b_depth.append(it["depth"])
        A.b_bx.append(bx)
        A.b_by.append(by)
        A.b_bz.append(bz)
        A.b_eov.append(e_ov)
        A.b_ph.append(ph_ov)
        A.b_nl.append(n_lobes)
        A.b_ld.append(lobe_d)
        A.b_inner.append(has_parent)
        A.b_bump.append(nf is not None)
        A.b_twn.append(bool(nf is not None and tw_rate and cfg.twist_noise))
        A.b_fix.append((nf is not None or shaped) and nR > 1)
        A.b_s0.append(s0)
        if isl is None:
            A.b_isl.append(False)
            A.b_cl.append(1.0)
            A.b_lo.append(0.0)
            A.b_ncl.append(1)
            A.b_p0.append(0)
        else:
            A.b_isl.append(True)
            A.b_cl.append(isl.cl)
            A.b_lo.append(isl.lo)
            A.b_ncl.append(isl.n)
            A.b_p0.append(len(A.place))
            A.place.extend(isl.place)
        ranges.append((bid, v_first, A.n_v, S))

    g = _assemble(A, cfg, a_scale, noise_f)
    g["root_branches"] = np.asarray(sorted(rootset - pruned), dtype=np.int32)
    g.update({
        "n_branches": len(items),
        "n_skeleton_branches": len(branches),   # higher ids are twigs
        "knob_ids": {b["id"] for b in branches if b.get("is_knob")},
        # every branch that ends in a knob (stub or cut tail): the sculpt
        # reprojection leaves them as generated
        "knob_all": {b["id"] for b in branches if "knob" in b},
        "branch_ranges": ranges,
        "connect": cfg.connect,
        "weld_smooth": cfg.weld_smooth,
        "blend": max(0.0, float(cfg.blend)) if cfg.connect else 0.0,
        "twig_mat_below": cfg.twig_mat_below,
        "weld_rings": max(2, int(cfg.weld_segments)),
    })
    return g


class _LazyRandom:
    """random.Random(seed), made only when the first number is asked for
    (seeding costs more than a plain branch's whole record, and most
    branches never ask)."""
    __slots__ = ("seed", "rng")

    def __init__(self, seed):
        self.seed, self.rng = seed, None

    def random(self):
        if self.rng is None:
            self.rng = random.Random(self.seed)
        return self.rng.random()


class _Acc:
    """What generate() records per branch for _assemble(): ring rows
    (one per ring, all branches back to back), per-branch constants and
    the few special pieces (tips, caps, knobs, strands, welds)."""

    def __init__(self):
        # per ring
        self.pos, self.T, self.N = [], [], []
        self.r, self.t, self.tw, self.vc, self.av, self.sh, self.sf = \
            [], [], [], [], [], [], []
        # per branch
        for k in ("n", "S", "row", "v", "nv", "l", "nf", "id", "depth",
                  "bx", "by", "bz", "eov", "ph", "nl", "ld", "inner",
                  "bump", "twn", "fix", "s0", "isl", "cl", "lo", "ncl",
                  "p0"):
            setattr(self, "b_" + k, [])
        self.place = []            # atlas (cx, y0) of every island chunk
        self.lt_size, self.lt_count = [], []     # face sizes, run-length
        self.tips, self.caps, self.knobs = [], [], []
        self.strands, self.welds, self.extra = [], [], []
        self.n_v = self.n_f = self.n_l = 0


def _vec_array(vs):
    """List of Vectors → (n, 3) float64 array."""
    return np.fromiter(chain.from_iterable(vs), dtype=np.float64,
                       count=len(vs) * 3).reshape(-1, 3)


# Bark noise of the last build: [noise settings, {ring → its factors}].
_NOISE_RINGS = [None, {}]


def _assemble(A, cfg, a_scale, noise_f):
    """Rings → vertices, normals, faces, bark UVs and sculpt-atlas UVs for
    every branch at once. Returns the geometry part of generate()'s
    result: numpy arrays, faces as loop_verts + loop_total."""
    n_v, n_l = A.n_v, A.n_l
    n_r = len(A.r)
    V = np.zeros((n_v, 3))
    NRM = np.zeros((n_v, 3))
    p_r = np.zeros(n_v)
    p_t = np.zeros(n_v)
    LV = np.zeros(n_l, dtype=np.int32)
    UV = np.zeros((n_l, 2))
    UV4 = np.empty((n_l, 2))
    UV4[:] = ATLAS_DUMP
    b_n = np.asarray(A.b_n, dtype=np.int64)
    b_nv = np.asarray(A.b_nv, dtype=np.int64)
    b_id = np.asarray(A.b_id, dtype=np.int32)

    def per_vert(x, dtype):
        return np.repeat(np.asarray(x, dtype=dtype), b_nv)

    out = {
        "verts": V, "normals": NRM, "loop_verts": LV, "uv": UV, "uv4": UV4,
        "loop_total": np.repeat(np.asarray(A.lt_size, dtype=np.int32),
                                np.asarray(A.lt_count, dtype=np.int64)),
        "face_branch": np.repeat(b_id, np.asarray(A.b_nf, dtype=np.int64)),
        "point": {"branch_t": p_t, "branch_id": per_vert(A.b_id, np.int32),
                  "branch_depth": per_vert(A.b_depth, np.int32),
                  "branch_base_x": per_vert(A.b_bx, np.float64),
                  "branch_base_y": per_vert(A.b_by, np.float64),
                  "branch_base_z": per_vert(A.b_bz, np.float64),
                  "radius": p_r},
    }
    if not n_r:
        return out

    def per_ring(x, dtype=np.float64):
        return np.repeat(np.asarray(x, dtype=dtype), b_n)

    pos = _vec_array(A.pos)
    Tn = _vec_array(A.T)
    Nn = _vec_array(A.N)
    Bn = np.cross(Tn, Nn)
    rad = np.asarray(A.r)
    rt = np.asarray(A.t)
    tw = np.asarray(A.tw)
    vc = np.asarray(A.vc)
    av = np.asarray(A.av)
    sh = np.asarray(A.sh)
    sfade = np.asarray(A.sf)       # 0 at a child's base → 1: shape fade-in
    ring_S = per_ring(A.b_S, np.int64)
    ring_i = np.arange(n_r) - per_ring(A.b_row, np.int64)
    ring_n = per_ring(A.b_n, np.int64)
    ring_v = per_ring(A.b_v, np.int64) + ring_i * ring_S
    ring_l = per_ring(A.b_l, np.int64) + ring_i * ring_S * 4
    inner = (ring_i == 0) & per_ring(A.b_inner, bool)
    eov = per_ring(A.b_eov)
    nlob = per_ring(A.b_nl)
    ld = per_ring(A.b_ld)
    ph = per_ring(A.b_ph) + tw
    bump = per_ring(A.b_bump, bool) & ~inner
    twn = per_ring(A.b_twn, bool)
    fix = per_ring(A.b_fix, bool)
    s0 = per_ring(A.b_s0)
    has_isl = per_ring(A.b_isl, bool)
    # Sculpt atlas: the chunk a ring is in, and that chunk's place.
    cl = per_ring(A.b_cl)
    chunk = np.clip((av / cl + 1e-6).astype(np.int64), 0,
                    per_ring(A.b_ncl, np.int64) - 1)
    place = (np.asarray(A.place, dtype=np.float64).reshape(-1, 2)
             if A.place else np.zeros((1, 2)))
    pl = place[np.minimum(per_ring(A.b_p0, np.int64) + chunk,
                          len(place) - 1)]
    a_cx, a_y0 = pl[:, 0], pl[:, 1]
    # (v of ring j in the chunk of ring i) = a_base[i] + av[j]
    a_base = np.where(chunk == 0, per_ring(A.b_lo), 0.0) - chunk * cl
    sharp = max(0.1, cfg.lobe_sharp)
    around = max(1, int(cfg.uv_around))
    strand_rows = {}
    for row0, nR, strands, s_cum, r_base in A.strands:
        for j in range(nR):
            strand_rows[row0 + j] = (strands, s_cum[j] / r_base)
    sides = sorted(set(A.b_S))
    groups = []
    noise_key = tuple(getattr(cfg, k, None) for k in (
        "noise", "noise_scale", "noise_detail", "noise_stretch",
        "noise_seed"))
    noise_key += (tuple(getattr(cfg, "noise_origin", (0, 0, 0))),)
    noise_rings = {}
    for S in sides:
        sel = np.nonzero(ring_S == S)[0]
        kk = np.arange(S)
        ang = 2 * math.pi * kk / S
        ca, sa = np.cos(ang), np.sin(ang)
        groups.append((S, sel, kk, ang, ca, sa))
        off = (Nn[sel][:, None, :] * ca[None, :, None]
               + Bn[sel][:, None, :] * sa[None, :, None])
        rr = np.repeat(rad[sel][:, None], S, axis=1)
        e = eov[sel]
        nl = nlob[sel]
        if (e > 0).any() or (nl > 0).any() or strand_rows:
            # Cross-section shape: polar factor f(θ) at fixed vertex
            # angles (oval, lobes, braid), turned by the twist angle.
            th = ang[None, :] - ph[sel][:, None]
            f = np.ones((len(sel), S))
            m = e > 0
            if m.any():
                a_, b_ = 1 + e[m, None], 1 - e[m, None]
                f[m] = a_ * b_ / np.sqrt((b_ * np.cos(th[m])) ** 2
                                         + (a_ * np.sin(th[m])) ** 2)
            m = nl > 0
            if m.any():
                c = 0.5 + 0.5 * np.cos(nl[m, None] * th[m])
                f[m] *= np.maximum(
                    0.05, 1.0 + ld[sel][m, None] * (2.0 * c ** sharp - 1.0))
            if strand_rows:
                for j, row in enumerate(sel.tolist()):
                    sr = strand_rows.get(row)
                    if sr is None:
                        continue
                    th_b = ang - tw[row]
                    best = np.zeros(S)
                    for a_s, size, ph_s in sr[0]:
                        d = cfg.tw_spread * (1.0 + cfg.tw_pulse
                                             * math.sin(sr[1] * 0.8 + ph_s))
                        dlt = th_b - a_s
                        sd = d * np.sin(dlt)
                        ok = np.abs(sd) < size
                        x = d * np.cos(dlt) + np.sqrt(
                            np.maximum(size * size - sd * sd, 0.0))
                        best = np.maximum(best, np.where(ok, x, 0.0))
                    f[j] *= np.maximum(best, 0.15)
            # A child leaves its parent round and takes its shape over
            # SHAPE_FADE radii (0 on the hidden base ring: stays inside).
            f = 1.0 + (f - 1.0) * sfade[sel][:, None]
            f[inner[sel]] = 1.0
            rr = rr * f
        bsel = np.nonzero(bump[sel])[0]
        if len(bsel) and noise_f is not None:
            # Bark noise: mathutils noise has no array form, so this is
            # the one per-vertex Python loop left (only with Noise on).
            # A ring that is exactly where it was in the last build (a
            # twig / UV / seed slider, the branches a moved vertex doesn't
            # touch) takes its values from that build (_NOISE_RINGS).
            so_arr = off[bsel] * rr[bsel][:, :, None]
            so_all = None
            old = _NOISE_RINGS[1] if _NOISE_RINGS[0] == noise_key else {}
            fac = []
            for i_, j in enumerate(sel[bsel].tolist()):
                p_, t_ = A.pos[j], A.T[j]
                turn = tw[j] if twn[j] and tw[j] is not None else None
                rk = (so_arr[i_].tobytes(), p_[:], t_[:], turn)
                row = old.get(rk)
                if row is None:
                    if so_all is None:
                        so_all = so_arr.tolist()
                    so_ring = so_all[i_]
                    if turn is not None:
                        q_ = Quaternion(t_, -turn)
                        row = [noise_f(p_ + q_ @ Vector(s_), t_)
                               for s_ in so_ring]
                    else:
                        row = [noise_f(p_ + Vector(s_), t_)
                               for s_ in so_ring]
                noise_rings[rk] = row
                fac.append(row)
            rr[bsel] *= np.asarray(fac)
        idx = ring_v[sel][:, None] + kk[None, :]
        offsets = off * rr[:, :, None]
        if A.b_id[0] == 0 and A.b_S[0] == S and A.b_n[0] > 1:
            count = A.b_n[0]
            _fit_trunk_rings(pos[:count], offsets[:count])
        V[idx] = pos[sel][:, None, :] + offsets
        NRM[idx] = off
        p_r[idx] = rad[sel][:, None]
        p_t[idx] = rt[sel][:, None]

    if noise_f is not None:
        _NOISE_RINGS[:] = [noise_key, noise_rings]

    for vi, p_, r_, t_, n_ in A.extra:           # tip points
        V[vi] = p_
        NRM[vi] = n_
        p_r[vi] = r_
        p_t[vi] = t_

    for w in A.welds:
        _weld_legacy(w, V, NRM, cfg)

    # Noise / shaped sections: the radial normals would shade the bumps
    # flat — use the bumpy surface's own normals (ring neighbours' cross
    # product).
    if fix.any():
        for S, sel, kk, ang, ca, sa in groups:
            rows = sel[fix[sel]]
            if not len(rows):
                continue
            prev = np.where(ring_i[rows] > 0, rows - 1, rows)
            nxt = np.where(ring_i[rows] < ring_n[rows] - 1, rows + 1, rows)
            idx = ring_v[rows][:, None] + kk[None, :]
            Vc = V[idx]
            ar = np.roll(Vc, -1, axis=1) - np.roll(Vc, 1, axis=1)
            al = (V[ring_v[nxt][:, None] + kk[None, :]]
                  - V[ring_v[prev][:, None] + kk[None, :]])
            nn = np.cross(ar, al)
            l2 = np.einsum('ijk,ijk->ij', nn, nn)
            ok = l2 >= 1e-16
            nn = nn / np.sqrt(np.maximum(l2, 1e-32))[:, :, None]
            old = NRM[idx]
            flip = np.einsum('ijk,ijk->ij', nn, old) < 0
            nn[flip] = -nn[flip]
            NRM[idx] = np.where(ok[:, :, None], nn, old)

    def ring_u(rows, S, kk):
        """Bark U of the two corners of every side: (u0, u1), n × S."""
        a_ = (kk[None, :] / S - s0[rows][:, None]) % 1.0
        b_ = ((kk[None, :] + 1) / S - s0[rows][:, None]) % 1.0
        b_ = np.where(b_ <= a_ + 1e-9, b_ + 1.0, b_)
        s_ = sh[rows][:, None]
        return a_ * around + s_, b_ * around + s_

    def atlas_u(rows, of, S, kk):
        """Atlas U at corners k and k+1 of ring `of`, in the chunk of
        ring `rows`."""
        w = (2 * math.pi * a_scale) * rad[of][:, None]
        cx = a_cx[rows][:, None]
        return (cx + (kk[None, :] / S - 0.5) * w,
                cx + ((kk[None, :] + 1) / S - 0.5) * w)

    def atlas_v(rows, a_val):
        return a_y0[rows] + (a_base[rows] + a_val) * a_scale

    tips = A.tips
    t_S = np.asarray([t[3] for t in tips], dtype=np.int64)
    caps = A.caps
    c_S = np.asarray([c[3] for c in caps], dtype=np.int64)
    for S, sel, kk, ang, ca, sa in groups:
        k2 = (kk + 1) % S
        # ── Quads between neighbouring rings ──────────────────────────
        rows = sel[ring_i[sel] < ring_n[sel] - 1]
        if len(rows):
            nx = rows + 1
            va, vb = ring_v[rows][:, None], ring_v[nx][:, None]
            li = (ring_l[rows][:, None, None] + (kk * 4)[None, :, None]
                  + np.arange(4)[None, None, :])
            LV[li] = np.stack((va + kk, va + k2, vb + k2, vb + kk), axis=2)
            u0, u1 = ring_u(rows, S, kk)
            u2, u3 = ring_u(nx, S, kk)
            v0 = np.broadcast_to(vc[rows][:, None], u0.shape)
            v1 = np.broadcast_to(vc[nx][:, None], u0.shape)
            UV[li] = np.stack((np.stack((u0, v0), axis=2),
                               np.stack((u1, v0), axis=2),
                               np.stack((u3, v1), axis=2),
                               np.stack((u2, v1), axis=2)), axis=2)
            m = has_isl[rows]
            if m.any():
                r_, n_ = rows[m], nx[m]
                x0, x1 = atlas_u(r_, r_, S, kk)
                x2, x3 = atlas_u(r_, n_, S, kk)
                y0 = np.broadcast_to(atlas_v(r_, av[r_])[:, None], x0.shape)
                y1 = np.broadcast_to(atlas_v(r_, av[n_])[:, None], x0.shape)
                UV4[li[m]] = np.stack((np.stack((x0, y0), axis=2),
                                       np.stack((x1, y0), axis=2),
                                       np.stack((x3, y1), axis=2),
                                       np.stack((x2, y1), axis=2)), axis=2)
        # ── Tips: a fan to the tip point ──────────────────────────────
        ts = np.nonzero(t_S == S)[0]
        if len(ts):
            rows = np.asarray([tips[i][0] for i in ts], dtype=np.int64)
            tv = np.asarray([tips[i][1] for i in ts], dtype=np.int64)
            tl = np.asarray([tips[i][2] for i in ts], dtype=np.int64)
            v_end = np.asarray([tips[i][4] for i in ts])
            a_end = np.asarray([tips[i][5] for i in ts])
            va = ring_v[rows][:, None]
            li = (tl[:, None, None] + (kk * 3)[None, :, None]
                  + np.arange(3)[None, None, :])
            LV[li] = np.stack((va + kk, va + k2,
                               np.broadcast_to(tv[:, None], (len(ts), S))),
                              axis=2)
            u0, u1 = ring_u(rows, S, kk)
            v0 = np.broadcast_to(vc[rows][:, None], u0.shape)
            v1 = np.broadcast_to(v_end[:, None], u0.shape)
            UV[li] = np.stack((np.stack((u0, v0), axis=2),
                               np.stack((u1, v0), axis=2),
                               np.stack(((u0 + u1) * 0.5, v1), axis=2)),
                              axis=2)
            m = has_isl[rows]
            if m.any():
                r_ = rows[m]
                x0, x1 = atlas_u(r_, r_, S, kk)
                y0 = np.broadcast_to(atlas_v(r_, av[r_])[:, None], x0.shape)
                xm = np.broadcast_to(a_cx[r_][:, None], x0.shape)
                ym = np.broadcast_to(atlas_v(r_, a_end[m])[:, None],
                                     x0.shape)
                UV4[li[m]] = np.stack((np.stack((x0, y0), axis=2),
                                       np.stack((x1, y0), axis=2),
                                       np.stack((xm, ym), axis=2)), axis=2)
        # ── Caps (S-gons): branch ends and bases ──────────────────────
        cs = np.nonzero(c_S == S)[0]
        if len(cs):
            rows = np.asarray([caps[i][0] for i in cs], dtype=np.int64)
            rev = np.asarray([caps[i][1] for i in cs], dtype=bool)
            cl_ = np.asarray([caps[i][2] for i in cs], dtype=np.int64)
            order = np.where(rev[:, None], kk[::-1][None, :], kk[None, :])
            li = cl_[:, None] + kk[None, :]
            LV[li] = ring_v[rows][:, None] + order
            UV[li] = np.stack((0.5 + 0.5 * ca[order], 0.5 + 0.5 * sa[order]),
                              axis=2)
            dk = [(j, caps[i][4]) for j, i in enumerate(cs.tolist())
                  if caps[i][4] is not None]
            if dk:
                rows_d = np.asarray([j for j, _d in dk], dtype=np.int64)
                d_ = np.asarray([d for _j, d in dk])
                o_ = order[rows_d]
                UV4[li[rows_d]] = np.stack(
                    (d_[:, 0, None] + d_[:, 2, None] * ca[o_],
                     d_[:, 1, None] + d_[:, 2, None] * sa[o_]), axis=2)

    for kn in A.knobs:
        _knob_end(kn, V, NRM, p_r, p_t, LV, UV, UV4, ring_v, cfg, a_scale)
    return out


def _knob_end(kn, V, NRM, p_r, p_t, LV, UV, UV4, ring_v, cfg, a_scale):
    """Cut end of a knob branch: a rim ring (normals along the branch, so
    the cut shades flat), then a fan to a centre pushed in (Cut Depth < 0)
    or out."""
    S, isl = kn["S"], kn["isl"]
    v_last = int(ring_v[kn["row"]])
    last = [v_last + k for k in range(S)]
    pos = np.asarray(kn["pos"][:], dtype=np.float64)
    Tn = np.asarray(kn["T"][:], dtype=np.float64)
    r_e, t_e, vc = kn["r"], kn["t"], kn["vc"]
    s0, around, sh = kn["s0"], kn["around"], kn["sh"]

    def bpair(k):
        a_ = (k / S - s0) % 1.0
        b_ = ((k + 1) / S - s0) % 1.0
        if b_ <= a_ + 1e-9:
            b_ += 1.0
        return a_ * around + sh, b_ * around + sh

    def a_pt(c, u, v):
        cx, y0 = isl.place[c]
        return (cx + u * a_scale, y0 + v * a_scale)

    def a_ring(k, c):
        return a_pt(c, (k / S - 0.5) * 2 * math.pi * r_e,
                    isl.local(c, kn["av"]))

    def a_disk(c, cy, r):
        r = min(r, isl.R) * 0.9
        return [a_pt(c, r * math.cos(2 * math.pi * k / S),
                     cy + r * math.sin(2 * math.pi * k / S))
                for k in range(S + 1)]

    rim = [kn["v"] + k for k in range(S)]
    for k in range(S):
        V[rim[k]] = pos + (V[last[k]] - pos) * 0.88
        NRM[rim[k]] = Tn
        p_r[rim[k]] = r_e
        p_t[rim[k]] = t_e
    dump = (ATLAS_DUMP,) * (S + 1)
    c4 = isl.n - 1 if isl is not None else 0
    cy = (isl.local(c4, isl.L) + (isl.ov if isl.n > 1 else 0.0)
          + 1.1 * isl.R) if isl is not None else 0.0
    rim_uv4 = a_disk(c4, cy, r_e) if isl is not None else dump
    l = kn["l"]
    for k in range(S):
        k2 = (k + 1) % S
        LV[l:l + 4] = (last[k], last[k2], rim[k2], rim[k])
        u0, u1 = bpair(k)
        UV[l:l + 4] = ((u0, vc), (u1, vc), (u1, vc + 0.05), (u0, vc + 0.05))
        UV4[l:l + 4] = (a_ring(k, c4) if isl is not None else ATLAS_DUMP,
                        a_ring(k + 1, c4) if isl is not None else ATLAS_DUMP,
                        rim_uv4[k + 1], rim_uv4[k])
        l += 4
    r_e *= 0.88
    ctr = kn["v"] + S
    V[ctr] = pos + Tn * (cfg.knob_dome * r_e)
    NRM[ctr] = Tn
    p_r[ctr] = r_e
    p_t[ctr] = t_e
    disk = a_disk(c4, cy, r_e) if isl is not None else dump
    mid = a_pt(c4, 0.0, cy) if isl is not None else ATLAS_DUMP
    for k in range(S):
        k2 = (k + 1) % S
        LV[l:l + 3] = (rim[k], rim[k2], ctr)
        ang0, ang1 = 2 * math.pi * k / S, 2 * math.pi * (k + 1) / S
        UV[l:l + 3] = ((0.5 + 0.5 * math.cos(ang0),
                        0.5 + 0.5 * math.sin(ang0)),
                       (0.5 + 0.5 * math.cos(ang1),
                        0.5 + 0.5 * math.sin(ang1)), (0.5, 0.5))
        UV4[l:l + 3] = (disk[k], disk[k + 1], mid)
        l += 3


def _weld_legacy(w, V, NRM, cfg):
    """Weld (SpeedTree style), only with Connect Meshes off.

    Ring 0 is projected onto the parent bark (all-or-nothing, so it can't
    come out jagged). Every ring inside the weld region is spread along
    the parent (top / bottom) and pulled towards the bark by (1 - f)²,
    f = distance / Weld Distance → a concave fillet. Normals start as the
    parent's surface normal and blend back to the branch's own normal
    over the region."""
    v0, n_r, S = w["v"], w["n"], w["S"]
    cyls, path, cum, d, wl = w["cyls"], w["path"], w["cum"], w["d"], w["wl"]
    sink = 0.03 * cyls[0][3]
    first_seg = max((path[1][0] - path[0][0]).length, 1e-6)
    up = None
    if w["pdir"] is not None:
        up = w["pdir"] - d * w["pdir"].dot(d)
        up = up.normalized() if up.length_squared > 1e-8 else None

    def hit(o):
        best = None
        for a_, u_, L_, r_, lp_ in cyls:
            s_ = _ray_cylinder_far(o, d, a_, u_, L_, r_, lp_)
            if s_ is not None and (best is None or s_ > best[0]):
                best = (s_, a_, u_)
        return best

    for i in range(n_r):
        f = cum[i] / wl if wl > 0 else 1.0
        if f >= 1.0:
            break
        ring_center = path[i][0]
        pull = (1.0 - f) ** 2
        blend = cfg.normal_blend * (1.0 - _smooth(f))
        ring = range(v0 + i * S, v0 + (i + 1) * S)
        new_pos = []
        for vi in ring:
            o = Vector(V[vi])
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
            V[vi] = np_[0]
            if np_[1] is not None:
                NRM[vi] = Vector(NRM[vi]).lerp(np_[1], blend).normalized()


def _np_verts(g):
    """Generator vertices as an (n, 3) float array (built once per g)."""
    return g["verts"]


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
    co = _np_verts(g)
    if not len(co):
        mesh.update()
        return
    # Straight into the mesh arrays (from_pydata walks Python tuples).
    lt = g["loop_total"]
    n_l = len(g["loop_verts"])
    mesh.vertices.add(len(co))
    mesh.loops.add(n_l)
    mesh.polygons.add(len(lt))
    ls = np.zeros(len(lt), dtype=np.int32)
    np.cumsum(lt[:-1], out=ls[1:])
    mesh.polygons.foreach_set("loop_start", ls)
    _set_positions(mesh, co)
    _set_corner_verts(mesh, g["loop_verts"])
    mesh.update(calc_edges=True)
    # Skeleton-part signature: the sculpt bake compares it to tell when
    # the wood changed under a baked normal map (twig changes don't count).
    n_sk = g.get("n_skeleton_branches",
                 len(g["face_branch"]) and int(g["face_branch"].max()) + 1)
    wkey = _union_key(g, n_sk)
    mesh["arantools_wood_sig"] = str(wkey)

    pt = g["point"]
    for name, typ in (("branch_t", 'FLOAT'), ("branch_id", 'INT'),
                      ("branch_depth", 'INT'), ("branch_base_x", 'FLOAT'),
                      ("branch_base_y", 'FLOAT'), ("branch_base_z", 'FLOAT'),
                      ("radius", 'FLOAT')):
        a = mesh.attributes.new(name, typ, 'POINT')
        # (the attribute's own dtype: foreach_set is a plain copy then)
        a.data.foreach_set("value", pt[name].astype(
            np.float32 if typ == 'FLOAT' else np.int32, copy=False))

    max_z = float(co[:, 2].max())
    loop_v = g["loop_verts"]

    def per_loop(name):
        return np.asarray(pt[name], dtype=np.float64)[loop_v]

    uv0 = g["uv"].astype(np.float32).ravel()
    uv1 = np.empty((n_l, 2), dtype=np.float32)
    uv1[:, 0] = per_loop("branch_base_x")
    uv1[:, 1] = per_loop("branch_base_y") + PIVOT_Y_OFFSET
    uv2 = np.empty((n_l, 2), dtype=np.float32)
    uv2[:, 0] = per_loop("branch_base_z")
    uv2[:, 1] = max_z
    uv3 = np.empty((n_l, 2), dtype=np.float32)
    uv3[:] = (0.0, 1.0)
    col = np.zeros((n_l, 4), dtype=np.float32)
    col[:, 0] = BRANCH_R
    col[:, 3] = per_loop("branch_t")
    col[np.asarray(pt["branch_depth"])[loop_v] == 0] = TRUNK_COLOR
    rb = g.get("root_branches")
    if rb is not None and len(rb):
        col[np.isin(np.asarray(pt["branch_id"])[loop_v], rb)] = TRUNK_COLOR
    uv4 = g["uv4"].astype(np.float32).ravel()
    # Creation order = TexCoord index in Unreal. UVMap4 = sculpt atlas.
    for name, data in (("UVMap", uv0), ("UVMap1", uv1.ravel()),
                       ("UVMap2", uv2.ravel()), ("UVMap3", uv3.ravel()),
                       (SCULPT_UV, uv4)):
        layer = mesh.uv_layers.new(name=name)
        layer.uv.foreach_set("vector", data)
    mesh.uv_layers.active_index = 0
    ca = mesh.color_attributes.new("Attribute", 'FLOAT_COLOR', 'CORNER')
    ca.data.foreach_set("color", col.ravel())
    mesh.shade_smooth()
    connect = g.get("connect") and len(mesh.polygons) > 0
    if connect:
        # Face copies for the validator (a welded seam vertex is shared by
        # two branches, so POINT branch_id / base_z are ambiguous there).
        fb = g["face_branch"]
        # (every face has at least one vertex of its own branch: its first)
        ls = np.zeros(len(fb), dtype=np.int64)
        np.cumsum(g["loop_total"][:-1], out=ls[1:])
        a = mesh.attributes.new("branch_id_face", 'INT', 'FACE')
        a.data.foreach_set("value", fb)
        a = mesh.attributes.new("branch_base_z_face", 'FLOAT', 'FACE')
        a.data.foreach_set("value", pt["branch_base_z"][loop_v[ls]]
                           .astype(np.float32))
        # Twigs stay out of the boolean union (they only poke into their
        # branch) and are joined back unchanged: that keeps the union
        # result cacheable while leaf settings change.
        a = mesh.attributes.new(TWIG_ATTR, 'BOOLEAN', 'FACE')
        a.data.foreach_set("value", fb >= n_sk)
        a = mesh.attributes.new("weld_n", 'FLOAT_VECTOR', 'POINT')
        a.data.foreach_set("vector",
                           g["normals"].astype(np.float32).ravel())
        joined = connect_mesh(mesh, wkey, g)
        if joined:
            _finish_connected(mesh, g.get("weld_smooth", 3),
                              g.get("weld_rings", 3), _branch_radii(g),
                              g.get("blend", 0.0))
            _restamp_encoding(mesh, g, max_z)
        for name in (TWIG_ATTR, OPERAND_ATTR, ISLAND_ATTR):
            ta = mesh.attributes.get(name)
            if ta is not None:
                mesh.attributes.remove(ta)
        if joined:
            assign_material_indices(mesh, g)
            mesh.update()
            return
        for name in ("branch_id_face", "branch_base_z_face", "weld_n"):
            ta = mesh.attributes.get(name)
            if ta is not None:
                mesh.attributes.remove(ta)
    if len(g["normals"]) == len(mesh.vertices):
        # Radial tube normals + weld blending (see generate()).
        # (.tolist(): Blender reads a list of lists ~7× faster than a
        # 2-D numpy array here)
        mesh.normals_split_custom_set_from_vertices(g["normals"].tolist())
    assign_material_indices(mesh, g)
    mesh.update()


def _restamp_encoding(mesh, g, max_z):
    """After the union: write the per-branch constants of the encoding
    again from each face's branch id. The boolean interpolates corner data
    at the vertices it creates, which leaves float noise (pivot 6.65 vs
    6.6501) inside a branch — the validator wants ONE value per branch.
    Also sets UVMap2.V = max_z (a cached union carries the max Z of the
    build it came from). Color alpha (branch_t) stays interpolated."""
    fa = mesh.attributes.get("branch_id")
    n_f, n_l = len(mesh.polygons), len(mesh.loops)
    if fa is None or fa.domain != 'FACE' or not n_f:
        return
    pt = g["point"]
    n_b = max(r[0] for r in g["branch_ranges"]) + 1
    const = np.zeros((n_b, 4), dtype=np.float64)   # bx, by, bz, depth
    for bid, v0, v1, _sides in g["branch_ranges"]:
        if v1 > v0:
            const[bid] = (pt["branch_base_x"][v0], pt["branch_base_y"][v0],
                          pt["branch_base_z"][v0], pt["branch_depth"][v0])
    fb = np.empty(n_f, dtype=np.int32)
    fa.data.foreach_get("value", fb)
    lt = _loop_totals(mesh)
    c = const[np.repeat(np.clip(fb, 0, n_b - 1), lt)]   # per corner
    for name, u, v in (("UVMap1", c[:, 0], c[:, 1] + PIVOT_Y_OFFSET),
                       ("UVMap2", c[:, 2], max_z), ("UVMap3", 0.0, 1.0)):
        layer = mesh.uv_layers.get(name)
        if layer is None:
            continue
        d = np.empty((n_l, 2), dtype=np.float32)
        d[:, 0] = u
        d[:, 1] = v
        layer.uv.foreach_set("vector", d.ravel())
    ca = mesh.color_attributes.get("Attribute")
    if ca is not None and ca.domain == 'CORNER':
        col = np.empty(n_l * 4, dtype=np.float32)
        ca.data.foreach_get("color", col)
        col = col.reshape(-1, 4)
        col[:, 0] = BRANCH_R
        col[:, 1:3] = 0.0
        col[:, 3] = np.clip(col[:, 3], 0.0, 1.0)
        col[c[:, 3] == 0] = TRUNK_COLOR
        rb = g.get("root_branches")
        if rb is not None and len(rb):
            col[np.isin(np.repeat(fb, lt), rb)] = TRUNK_COLOR
        ca.data.foreach_set("color", col.ravel())
    za = mesh.attributes.get("branch_base_z_face")
    if za is not None and za.domain == 'FACE':
        za.data.foreach_set(
            "value", const[np.clip(fb, 0, n_b - 1), 2].astype(np.float32))


def assign_material_indices(mesh, g):
    """Material slot 0 = trunk / branches, 1 = twigs: the leaf twigs and
    skeleton branches thinner at their base than twig_mat_below × the
    trunk radius."""
    nf = len(mesh.polygons)
    if nf == 0:
        return
    pt = g["point"]
    n_sk = g.get("n_skeleton_branches", 1 << 30)
    frac = g.get("twig_mat_below", 0.0)
    n_ids = int(pt["branch_id"].max()) + 1 if len(pt["branch_id"]) else 0
    small = np.zeros(n_ids + 1, dtype=bool)   # per branch id (+ overflow)
    if frac > 0 and n_ids:
        rmax = np.full(n_ids, -1.0)
        np.maximum.at(rmax, pt["branch_id"], pt["radius"])
        small[:n_ids] = (rmax >= 0) & (rmax < frac * rmax.max())
        for b in g.get("knob_ids", ()):        # knobs stay bark
            if 0 <= b < n_ids:
                small[b] = False
    fa = mesh.attributes.get("branch_id_face")
    if fa is None or fa.domain != 'FACE':
        fa = mesh.attributes.get("branch_id")
    if fa is not None and fa.domain == 'FACE':
        fb = np.empty(nf, dtype=np.int32)
        fa.data.foreach_get("value", fb)
    else:
        pa = mesh.attributes.get("branch_id")
        if pa is None or pa.domain != 'POINT':
            return
        pb = np.empty(len(mesh.vertices), dtype=np.int32)
        pa.data.foreach_get("value", pb)
        ls = np.empty(nf, dtype=np.int32)
        mesh.polygons.foreach_get("loop_start", ls)
        fb = pb[_corner_verts(mesh)[ls]]
    twig = fb >= n_sk
    _set_material_indices(mesh, twig | small[np.clip(fb, 0, n_ids)])
    # FACE bool: the leaf twigs (the Twigs / Trunk visibility view uses it).
    tw = mesh.attributes.get(IS_TWIG_ATTR)
    if tw is not None and (tw.domain != 'FACE' or tw.data_type != 'BOOLEAN'):
        mesh.attributes.remove(tw)
        tw = None
    if tw is None:
        tw = mesh.attributes.new(IS_TWIG_ATTR, 'BOOLEAN', 'FACE')
    tw.data.foreach_set("value", twig)


# ============================================================================
# Connect: boolean-union all branches into one connected mesh
# ============================================================================
#
# FAST path — MANIFOLD solver. It can't union a mesh with ITSELF, but it
# unions separate operands very quickly (300 branches: ~0.5 s, EXACT's
# self-union: ~17 s). Every operand has to be free of self-overlaps, so the
# branches are sorted into a few groups in which no two tubes touch
# (_operand_groups: graph colouring over bounding boxes); each group is one
# operand (several loose closed tubes). Parent and child always land in
# different groups, so every junction is cut.
#
# FALLBACK — EXACT with Self Intersection on the whole mesh (slow), used
# when the fast result doesn't come out connected (e.g. a tube that isn't
# closed).

UNION_GROUP = "AranTools_WoodConnect3"   # 3: stores the island index
FAST_GROUP = "AranTools_WoodConnectFast2"
TWIG_ATTR = "_arantools_twig"           # FACE bool, removed after
IS_TWIG_ATTR = "is_twig"                # FACE bool, kept (visibility view)
OPERAND_ATTR = "_arantools_operand"     # FACE int, removed after
ISLAND_ATTR = "_arantools_island"       # POINT int: loose part, removed after
SOLVERS = ('MANIFOLD', 'EXACT')         # tried in this order
last_solver = None                      # solver of the last union (tests)


def _group_io(name):
    ng = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    ng.interface.new_socket("Geometry", in_out='INPUT',
                            socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT',
                            socket_type='NodeSocketGeometry')
    return ng, ng.nodes.new('NodeGroupInput'), ng.nodes.new('NodeGroupOutput')


def _store_islands(ng, geo_out):
    """Append "store the island index of every vertex" to a group and
    return the new geometry output. Counting loose parts and finding the
    boolean's slivers needs it; Blender's Mesh Island node does in a
    couple of ms what took numpy ~25 ms per build."""
    isl = ng.nodes.new('GeometryNodeInputMeshIsland')
    st = ng.nodes.new('GeometryNodeStoreNamedAttribute')
    st.data_type = 'INT'
    st.domain = 'POINT'
    st.inputs['Name'].default_value = ISLAND_ATTR
    ng.links.new(geo_out, st.inputs['Geometry'])
    ng.links.new(isl.outputs['Island Index'], st.inputs['Value'])
    return st.outputs['Geometry']


def _islands(mesh):
    """Loose-part label per vertex: what the node group stored, else
    worked out here. Removes the stored attribute."""
    a = mesh.attributes.get(ISLAND_ATTR)
    n_v = len(mesh.vertices)
    if a is not None and a.domain == 'POINT' and a.data_type == 'INT' \
            and len(a.data) == n_v:
        lab = np.empty(n_v, dtype=np.int32)
        a.data.foreach_get("value", lab)
        mesh.attributes.remove(a)
        return lab.astype(np.int64)
    if a is not None:
        mesh.attributes.remove(a)
    return _components(n_v, _edge_verts(mesh))


def _union_group(solver):
    name = f"{UNION_GROUP}_{solver}"
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        return ng
    ng, gi, go = _group_io(name)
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
    ng.links.new(_store_islands(ng, join.outputs[0]), go.inputs[0])
    return ng


def _fast_union_group(n_ops):
    """MANIFOLD union of n_ops operands: operand i = the faces whose
    OPERAND_ATTR is i. Twig faces (TWIG_ATTR) pass through untouched."""
    name = f"{FAST_GROUP}_{n_ops}"
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        return ng
    ng, gi, go = _group_io(name)
    tw = ng.nodes.new('GeometryNodeInputNamedAttribute')
    tw.data_type = 'BOOLEAN'
    tw.inputs['Name'].default_value = TWIG_ATTR
    sep = ng.nodes.new('GeometryNodeSeparateGeometry')
    sep.domain = 'FACE'
    ng.links.new(gi.outputs[0], sep.inputs['Geometry'])
    ng.links.new(tw.outputs['Attribute'], sep.inputs['Selection'])
    op = ng.nodes.new('GeometryNodeInputNamedAttribute')
    op.data_type = 'INT'
    op.inputs['Name'].default_value = OPERAND_ATTR
    bo = ng.nodes.new('GeometryNodeMeshBoolean')
    bo.operation = 'UNION'
    bo.solver = 'MANIFOLD'
    for i in range(n_ops):
        cmp = ng.nodes.new('FunctionNodeCompare')
        cmp.data_type = 'INT'
        cmp.operation = 'EQUAL'
        ins = [s for s in cmp.inputs if s.enabled]
        ng.links.new(op.outputs['Attribute'], ins[0])
        ins[1].default_value = i
        part = ng.nodes.new('GeometryNodeSeparateGeometry')
        part.domain = 'FACE'
        ng.links.new(sep.outputs['Inverted'], part.inputs['Geometry'])
        ng.links.new(cmp.outputs[0], part.inputs['Selection'])
        ng.links.new(part.outputs['Selection'], bo.inputs['Mesh 2'])
    join = ng.nodes.new('GeometryNodeJoinGeometry')
    ng.links.new(bo.outputs[0], join.inputs[0])
    ng.links.new(sep.outputs['Selection'], join.inputs[0])
    ng.links.new(_store_islands(ng, join.outputs[0]), go.inputs[0])
    return ng


def _operand_groups(g):
    """Sort the skeleton branches into groups whose tubes don't touch each
    other (greedy graph colouring). Returns (per-face group index — -1 on
    twig faces —, number of groups) or None.

    The overlap test is conservative: every tube is cut into bands (two
    neighbouring rings); two branches "touch" when any two of their band
    bounding boxes overlap. Tubes that are merely close share no group,
    which only costs an extra operand."""
    ranges = g.get("branch_ranges")
    n_sk = g.get("n_skeleton_branches", 0)
    if not ranges or n_sk <= 0:
        return None
    co = _np_verts(g)
    pad = 1e-4 * max(1e-6, float((co.max(0) - co.min(0)).max()))
    ids, lows, highs = [], [], []
    for bid, v0, v1, sides in ranges:
        if bid >= n_sk or v1 - v0 < sides:
            continue
        P = co[v0:v1]
        nr = (v1 - v0) // sides          # a collapsed tip is 1 extra vert
        R = P[:nr * sides].reshape(nr, sides, 3)
        lo, hi = R.min(1), R.max(1)
        if v1 - v0 > nr * sides:
            lo = np.vstack((lo, P[nr * sides:].min(0)))
            hi = np.vstack((hi, P[nr * sides:].max(0)))
        if len(lo) > 1:
            lo = np.minimum(lo[:-1], lo[1:])
            hi = np.maximum(hi[:-1], hi[1:])
        ids.append(bid)
        lows.append(lo - pad)
        highs.append(hi + pad)
    n = len(ids)
    if n < 2:
        return None
    blo = np.array([lo.min(0) for lo in lows])
    bhi = np.array([hi.max(0) for hi in highs])
    near = np.all((blo[:, None, :] <= bhi[None, :, :])
                  & (blo[None, :, :] <= bhi[:, None, :]), axis=2)
    adj = [[] for _ in range(n)]
    ia, ib = np.nonzero(np.triu(near, 1))
    # Bands of a inside b's box against bands of b inside a's box, for
    # every near pair at once (a Python loop over the pairs was half of
    # this function): the bands of all branches sit back to back in LO /
    # HI, a pair's candidates are picked by index arithmetic.
    cnt = np.array([len(lo) for lo in lows], dtype=np.int64)
    first = np.zeros(n, dtype=np.int64)
    np.cumsum(cnt[:-1], out=first[1:])
    LO, HI = np.concatenate(lows), np.concatenate(highs)

    def inside(a, b):
        """(pair index, band index) of a's bands that reach b's box."""
        pair = np.repeat(np.arange(len(a)), cnt[a])
        band = (np.arange(len(pair)) - np.repeat(
            np.cumsum(cnt[a]) - cnt[a], cnt[a]) + first[a][pair])
        ob = b[pair]
        ok = np.all((LO[band] <= bhi[ob]) & (HI[band] >= blo[ob]), axis=1)
        return pair[ok], band[ok]

    pa, ba = inside(ia, ib)
    pb, bb = inside(ib, ia)
    # Cross product of the two band lists, per pair.
    nb = np.bincount(pb, minlength=len(ia))
    if len(pa) and len(pb):
        b0 = np.cumsum(nb) - nb              # first b-band row of a pair
        rep_ = nb[pa]                        # every a-band × its pair's b's
        ra = np.repeat(np.arange(len(pa)), rep_)
        rb = (np.arange(len(ra)) - np.repeat(np.cumsum(rep_) - rep_, rep_)
              + b0[pa][ra])
        A_, B_ = ba[ra], bb[rb]
        hit = np.all((LO[A_] <= HI[B_]) & (LO[B_] <= HI[A_]), axis=1)
        touching = np.zeros(len(ia), dtype=bool)
        touching[pa[ra[hit]]] = True
        for a, b in zip(ia[touching].tolist(), ib[touching].tolist()):
            adj[a].append(b)
            adj[b].append(a)
    colour = [-1] * n
    n_groups = 0
    for a in sorted(range(n), key=lambda i: -len(adj[i])):
        used = {colour[b] for b in adj[a]}
        c = 0
        while c in used:
            c += 1
        colour[a] = c
        n_groups = max(n_groups, c + 1)
    of_branch = np.full(max(max(ids) + 1, n_sk), -1, dtype=np.int32)
    of_branch[ids] = colour
    fb = np.asarray(g["face_branch"], dtype=np.int64)
    out = np.full(len(fb), -1, dtype=np.int32)
    sk = fb < len(of_branch)
    out[sk] = of_branch[fb[sk]]
    out[fb >= n_sk] = -1
    return out, n_groups


# Union cache: the skeleton's union result (twigs left out) keyed by a hash
# of everything that goes into it. Changing only leaf settings (twigs, the
# tree's max Z) reuses it: the twigs are joined to the cached union instead
# of running the boolean again.
_UNION_CACHE = {}          # key → name of a mesh datablock (no users)
_UNION_CACHE_MAX = 3
CACHE_GROUP = "AranTools_WoodConnectCached3"   # drops cached twigs, islands


def _union_key(g, n_sk):
    """Hash of the skeleton part of g (twig verts / faces come last)."""
    pt = g["point"]
    ids = np.asarray(pt["branch_id"])
    tw = np.nonzero(ids >= n_sk)[0]
    nv = int(tw[0]) if len(tw) else len(ids)
    fb = np.asarray(g["face_branch"])
    tw = np.nonzero(fb >= n_sk)[0]
    nf = int(tw[0]) if len(tw) else len(fb)
    lt = g["loop_total"][:nf]
    nl = int(lt.sum())
    # float32 = what the mesh stores. Two running checksums make a stable
    # 64-bit key (hash() of bytes is salted per session, and this key is
    # also kept in the .blend as mesh["arantools_wood_sig"] for the
    # sculpt's stale check).
    c1, c2 = 0, 1
    for a in ((_np_verts(g)[:nv].astype(np.float32),
               g["loop_verts"][:nl], lt,
               g["uv"][:nl].astype(np.float32),
               g["uv4"][:nl].astype(np.float32),
               g["normals"][:nv].astype(np.float32), fb[:nf])
              + tuple(np.asarray(pt[k][:nv], dtype=np.float32)
                      for k in sorted(pt))):
        b = np.ascontiguousarray(a).data
        c1 = zlib.crc32(b, c1)
        c2 = zlib.adler32(b, c2)
    b = repr(SOLVERS).encode()
    return (zlib.crc32(b, c1) << 32) | zlib.adler32(b, c2)


def _cached_union(key):
    name = _UNION_CACHE.get(key)
    me = bpy.data.meshes.get(name) if name else None
    if me is None:
        _UNION_CACHE.pop(key, None)
    return me


def _store_union(key, new):
    """Keep a copy of the union result. Its twig faces stay in (still
    flagged TWIG_ATTR): the cache node group drops them when it is used,
    which costs nothing next to deleting them here with bmesh."""
    me = new.copy()
    me.name = "_arantools_union_cache"
    _UNION_CACHE[key] = me.name
    while len(_UNION_CACHE) > _UNION_CACHE_MAX:
        old = _UNION_CACHE.pop(next(iter(_UNION_CACHE)))
        om = bpy.data.meshes.get(old)
        if om is not None and om.users == 0:
            bpy.data.meshes.remove(om)


def _cache_group(cache_obj):
    ng = bpy.data.node_groups.get(CACHE_GROUP)
    if ng is None:
        ng, gi, go = _group_io(CACHE_GROUP)
        na = ng.nodes.new('GeometryNodeInputNamedAttribute')
        na.data_type = 'BOOLEAN'
        na.inputs['Name'].default_value = TWIG_ATTR
        sep = ng.nodes.new('GeometryNodeSeparateGeometry')
        sep.domain = 'FACE'
        oi = ng.nodes.new('GeometryNodeObjectInfo')
        oi.name = "cache"
        oi.transform_space = 'ORIGINAL'
        # The cached union still holds the twigs of the build it came
        # from: keep only its skeleton part.
        csep = ng.nodes.new('GeometryNodeSeparateGeometry')
        csep.domain = 'FACE'
        join = ng.nodes.new('GeometryNodeJoinGeometry')
        ng.links.new(gi.outputs[0], sep.inputs['Geometry'])
        ng.links.new(na.outputs['Attribute'], sep.inputs['Selection'])
        ng.links.new(oi.outputs['Geometry'], csep.inputs['Geometry'])
        ng.links.new(na.outputs['Attribute'], csep.inputs['Selection'])
        ng.links.new(csep.outputs['Inverted'], join.inputs[0])
        ng.links.new(sep.outputs['Selection'], join.inputs[0])
        ng.links.new(_store_islands(ng, join.outputs[0]), go.inputs[0])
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
        ev = tmp.evaluated_get(dg)
        # A plain copy of the evaluated mesh. (Asking for
        # preserve_all_data_layers + depsgraph evaluates the modifier a
        # SECOND time: the boolean ran twice per build.) Only if that copy
        # lost a layer — it never did in tests — pay for the second run.
        new = bpy.data.meshes.new_from_object(ev)
        if (len(new.uv_layers) < len(mesh.uv_layers)
                or len(new.color_attributes) < len(mesh.color_attributes)
                or any(mesh.attributes.get(k) is not None
                       and new.attributes.get(k) is None
                       for k in ("branch_id_face", "branch_t", "weld_n"))):
            bpy.data.meshes.remove(new)
            new = bpy.data.meshes.new_from_object(
                ev, preserve_all_data_layers=True, depsgraph=dg)
        return new
    finally:
        bpy.data.objects.remove(tmp)


# attribute data_type → (foreach property, values per element, dtype)
_ATTR_IO = {
    'FLOAT': ("value", 1, np.float32), 'INT': ("value", 1, np.int32),
    'BOOLEAN': ("value", 1, bool), 'INT8': ("value", 1, np.int8),
    'FLOAT_VECTOR': ("vector", 3, np.float32),
    'FLOAT2': ("vector", 2, np.float32),
    'FLOAT_COLOR': ("color", 4, np.float32),
    'INT32_2D': ("value", 2, np.int32), 'INT16_2D': ("value", 2, np.int16),
    'QUATERNION': ("value", 4, np.float32),
}


def _copy_attr(src, dst):
    prop, width, dtype = _ATTR_IO[src.data_type]
    buf = np.empty(len(src.data) * width, dtype=dtype)
    src.data.foreach_get(prop, buf)
    dst.data.foreach_set(prop, buf)


def _copy_geometry(mesh, new):
    """new's geometry and attributes into mesh, array by array. Raises on
    anything it doesn't know how to copy (the caller falls back)."""
    for a in new.attributes:
        if a.data_type not in _ATTR_IO and not a.name.startswith("."):
            raise TypeError(a.data_type)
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
    mesh.vertices.add(len(new.vertices))
    mesh.edges.add(len(new.edges))
    mesh.loops.add(len(new.loops))
    mesh.polygons.add(len(new.polygons))
    ls = np.empty(len(new.polygons), dtype=np.int32)
    new.polygons.foreach_get("loop_start", ls)
    mesh.polygons.foreach_set("loop_start", ls)
    for name in ("position", ".edge_verts", ".corner_vert", ".corner_edge"):
        src, dst = new.attributes.get(name), mesh.attributes.get(name)
        if src is None or dst is None or len(src.data) != len(dst.data):
            raise RuntimeError("no " + name)
        _copy_attr(src, dst)
    # UV maps first, in their order (= TexCoord index in Unreal).
    order = [uv.name for uv in new.uv_layers]
    order += [a.name for a in new.attributes if a.name not in order]
    colors = {c.name for c in new.color_attributes}
    for name in order:
        src = new.attributes.get(name)
        if src is None or name.startswith(".") or name == "position":
            continue
        if name in colors:
            mesh.color_attributes.new(name, src.data_type, src.domain)
            dst = mesh.attributes.get(name)
        else:
            dst = mesh.attributes.new(name, src.data_type, src.domain)
        if dst is None or dst.data_type != src.data_type \
                or dst.domain != src.domain \
                or len(dst.data) != len(src.data):
            raise RuntimeError("attribute " + name)
        _copy_attr(src, dst)
    if len(mesh.uv_layers) != len(new.uv_layers):
        raise RuntimeError("uv layers")
    if len(new.uv_layers):
        mesh.uv_layers.active_index = max(0, new.uv_layers.active_index)
    for key in ("active_color_name", "render_color_name"):
        v = getattr(new.color_attributes, key, "")
        if v:
            setattr(mesh.color_attributes, key, v)
    mesh.update()


def _replace_geometry(mesh, new):
    """Copy new's geometry + attributes into mesh (same datablock, so the
    wood object and its materials stay), then drop new. Plain array
    copies; a bmesh round trip (3× slower) is the fallback."""
    try:
        _copy_geometry(mesh, new)
    except Exception as e:
        print("arantools wood: array copy skipped (%s), using bmesh" % e)
        bm = bmesh.new()
        bm.from_mesh(new)
        bm.to_mesh(mesh)
        bm.free()
    bpy.data.meshes.remove(new)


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
    _replace_geometry(mesh, new)


def connect_mesh(mesh, key=None, g=None):
    """Boolean-union the branch tubes into one connected mesh (every tube
    merged into its parent where they overlap). Face-corner data (all UVs,
    the color) and point attributes are carried over by the boolean.

    MANIFOLD first: the branches go in as a few separate operands (see
    _operand_groups; needs the generator output g). EXACT with Self
    Intersection on the whole mesh is the slow fallback.
    Returns True when the number of loose parts went down.
    key: _union_key() of the skeleton part; a cached union with the same
    key is reused (only the twigs are joined)."""
    global last_solver
    cached = _cached_union(key) if key is not None else None
    if cached is not None:
        _join_cached(mesh, cached)
        last_solver = 'CACHED'
        return True
    n_before = len(mesh.polygons)
    # Every branch / twig goes in as one closed tube of its own.
    parts_before = (len(g["branch_ranges"])
                    if g is not None and g.get("branch_ranges")
                    else _count_parts(mesh))
    for solver in SOLVERS:
        if solver == 'MANIFOLD':
            ops = _operand_groups(g) if g is not None else None
            if ops is None or len(ops[0]) != n_before:
                continue
            a = mesh.attributes.new(OPERAND_ATTR, 'INT', 'FACE')
            a.data.foreach_set("value", ops[0])
            n_ops = ops[1]
            try:
                new = _eval_with_group(
                    mesh, lambda: _fast_union_group(n_ops))
            except (TypeError, RuntimeError):
                continue          # no MANIFOLD solver in this Blender
        else:
            new = _eval_with_group(mesh, lambda: _union_group(solver))
        ia = new.attributes.get(ISLAND_ATTR)
        if ia is not None and len(ia.data) == len(new.vertices):
            lab = np.empty(len(new.vertices), dtype=np.int32)
            ia.data.foreach_get("value", lab)
        else:
            lab = _components(len(new.vertices), _edge_verts(new))
        ok = (len(new.polygons) > n_before * 0.3
              and _n_parts(lab) < parts_before)
        if ok and key is not None:
            _store_union(key, new)
        if ok:
            _replace_geometry(mesh, new)
            last_solver = solver
            return True
        bpy.data.meshes.remove(new)
    last_solver = None
    return False


def _edge_verts(mesh):
    ev = np.empty(len(mesh.edges) * 2, dtype=np.int32)
    a = _attr(mesh, ".edge_verts", 'EDGE')
    if a is not None and len(a.data) * 2 == len(ev):
        a.data.foreach_get("value", ev)
    else:
        mesh.edges.foreach_get("vertices", ev)
    return ev.reshape(-1, 2)


def _components(n_v, ev):
    """Connected-component label per vertex (the smallest vertex index of
    its component). Label propagation with pointer jumping; the "smallest
    label among my neighbours" step is one reduceat over the edge ends
    sorted by vertex (np.minimum.at was 5× slower)."""
    lab = np.arange(n_v, dtype=np.int64)
    if not len(ev):
        return lab
    ends = np.concatenate((ev[:, 0], ev[:, 1])).astype(np.int64)
    other = np.concatenate((ev[:, 1], ev[:, 0])).astype(np.int64)
    order = np.argsort(ends, kind='stable')
    ends, other = ends[order], other[order]
    starts = np.flatnonzero(np.r_[True, ends[1:] != ends[:-1]])
    uniq = ends[starts]
    while True:
        new = lab.copy()
        new[uniq] = np.minimum(lab[uniq],
                               np.minimum.reduceat(lab[other], starts))
        while True:
            jumped = new[new]
            if np.array_equal(jumped, new):
                break
            new = jumped
        if np.array_equal(new, lab):
            return lab
        lab = new


def _n_parts(lab):
    return len(np.unique(lab))


def _count_parts(mesh):
    return _n_parts(_components(len(mesh.vertices), _edge_verts(mesh)))


def _drop_slivers(mesh):
    """Boolean slivers: delete loose pieces that are tiny next to the tree
    (twigs are loose on purpose and stay)."""
    lab = _islands(mesh)
    labels, counts = np.unique(lab, return_counts=True)
    if len(labels) < 2:
        return
    small = labels[counts < max(12, counts.max() * 0.01)]
    if not len(small):
        return
    junk = np.isin(lab, small)
    ta = mesh.attributes.get(TWIG_ATTR)
    if ta is not None and junk.any():
        tw = np.empty(len(mesh.polygons), dtype=bool)
        ta.data.foreach_get("value", tw)
        lt = _loop_totals(mesh)
        lv = _corner_verts(mesh)
        twig_labels = np.unique(lab[lv[np.repeat(tw, lt)]])
        junk &= ~np.isin(lab, twig_labels)
    if not junk.any():
        return
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.verts[i] for i in np.nonzero(junk)[0]],
                     context='VERTS')
    bm.to_mesh(mesh)
    bm.free()


def _branch_radii(g):
    """Base radius per branch id (array), for the weld fillet's size."""
    ranges = g.get("branch_ranges")
    if not ranges:
        return None
    pt = g["point"]
    out = np.zeros(max(r[0] for r in ranges) + 1, dtype=np.float64)
    if len(pt["radius"]):
        np.maximum.at(out, pt["branch_id"], pt["radius"])
    return out


SMOOTH_REACH = 0.6    # fillet reach per weld ring, in branch radii
SMOOTH_MAX_MOVE = 0.3  # a vertex moves at most this × branch radius


BLEND_REACH = 2.0     # Junction Blend 1 = fillet reaches this many radii
BLEND_MAX_MOVE = 0.9  # ...and fills the crease by at most this × radius
BLEND_PASSES = 14     # fill passes at Blend 1 (more with a larger Blend)


def _blend_junctions(co, ev, elen, rs, nd, vn, blend):
    """JUNCTION BLEND ("blobby" fillet, topology untouched): the crease
    where branches meet is FILLED like a smooth union of the tubes. Each
    pass moves a vertex near a seam towards its neighbours' average, but
    along its normal only OUTWARDS — a concave crease rises, the round
    tubes beside it can't shrink — plus a little sideways so the quads
    stay even. The filled crease makes its neighbours concave in turn, so
    the fillet spreads over the reach. Only vertex positions change.
    Returns the per-vertex weight (0 outside the blend)."""
    reach = BLEND_REACH * blend
    wb = np.clip(1.0 - nd / reach, 0.0, 1.0)
    wb = wb * wb * (3.0 - 2.0 * wb)
    region = wb > 0.0
    if not region.any():
        return wb
    n_v = len(co)
    keep = region[ev[:, 0]] | region[ev[:, 1]]
    e0, e1 = ev[keep, 0], ev[keep, 1]
    ew = 1.0 / (elen[keep] + 0.05 * np.minimum(rs[e0], rs[e1]))
    wsum = (np.bincount(e0, ew, minlength=n_v)
            + np.bincount(e1, ew, minlength=n_v))
    move = np.nonzero(region & (wsum > 0))[0]
    if not len(move):
        return wb
    inv = 1.0 / wsum[move][:, None]
    w = wb[move][:, None]
    n = vn[move]
    co0 = co[move].copy()
    limit = (BLEND_MAX_MOVE * blend * rs[move] * wb[move])[:, None]
    for _ in range(int(round(BLEND_PASSES * max(1.0, blend)))):
        s = np.empty((len(move), 3))
        for ax in range(3):
            s[:, ax] = (np.bincount(e0, ew * co[e1, ax], minlength=n_v)
                        + np.bincount(e1, ew * co[e0, ax],
                                      minlength=n_v))[move]
        d = s * inv - co[move]
        dn = np.einsum('ij,ij->i', d, n)[:, None]
        step = n * np.maximum(dn, 0.0) + (d - n * dn) * 0.3
        d = co[move] + step * w - co0
        dl = np.linalg.norm(d, axis=1)[:, None]
        co[move] = co0 + d * np.minimum(1.0, limit / np.maximum(dl, 1e-12))
    return wb


def _finish_connected(mesh, smooth_iters=3, rings=3, branch_radius=None,
                      blend=0.0):
    """After the union:
      * tiny loose boolean slivers are dropped;
      * branch_id moves to the FACE domain;
      * WELD FILLET: the seam (edges whose two faces belong to different
        branches) and the surface around it are smoothed with TAUBIN
        smoothing (a shrink step λ then an inflate step μ per pass) so the
        crease rounds off WITHOUT the tubes shrinking.
        The fillet is sized by the THINNER branch at the seam: it reaches
        `rings` × SMOOTH_REACH of that branch's radius along the surface
        (edge-path distance, so a thin twig on the trunk only touches the
        bark right around it — counting edge rings dented the trunk, whose
        edges are far longer), neighbours are weighted by 1 / edge length
        and no vertex moves further than SMOOTH_MAX_MOVE × that radius;
      * custom normals: the carried 'weld_n', blending to the smoothed
        surface's own (both branches) normal inside the fillet → no light
        seam.
    All numpy on the mesh arrays (a bmesh walk took ~1 s on 300 branches).
    branch_radius: array of base radius per branch id (_branch_radii)."""
    old = mesh.attributes.get("branch_id")
    if old is not None:
        mesh.attributes.remove(old)
    fa = mesh.attributes.get("branch_id_face")
    if fa is not None:
        fa.name = "branch_id"
    _drop_slivers(mesh)

    n_v = len(mesh.vertices)
    wn = np.zeros(n_v * 3, dtype=np.float32)
    a = mesh.attributes.get("weld_n")
    if a is not None:
        a.data.foreach_get("vector", wn)
        mesh.attributes.remove(a)
    wn = wn.reshape(-1, 3).astype(np.float64)

    weight = np.zeros(n_v, dtype=np.float64)
    wblend = None
    fa = mesh.attributes.get("branch_id")
    n_f = len(mesh.polygons)
    blend = blend if blend > 1e-4 else 0.0
    if (fa is not None and fa.domain == 'FACE' and n_f
            and ((smooth_iters > 0 and rings > 0) or blend)):
        ev = _edge_verts(mesh)
        fb = np.empty(n_f, dtype=np.int32)
        fa.data.foreach_get("value", fb)
        lt = _loop_totals(mesh)
        le = _corner_edges(mesh)
        lv = _corner_verts(mesh)
        lb = np.repeat(fb, lt)                 # branch of each corner
        lo = np.full(len(ev), np.iinfo(np.int32).max, dtype=np.int32)
        hi = np.full(len(ev), -1, dtype=np.int32)
        np.minimum.at(lo, le, lb)
        np.maximum.at(hi, le, lb)
        seam = np.zeros(n_v, dtype=bool)
        seam[ev[(hi >= 0) & (lo != hi)].ravel()] = True
        co = _get_positions(mesh).astype(np.float64)
        elen = np.linalg.norm(co[ev[:, 0]] - co[ev[:, 1]], axis=1)
        # Radius of the thinnest branch each vertex belongs to.
        rs = np.full(n_v, np.inf)
        if branch_radius is not None and len(branch_radius):
            np.minimum.at(rs, lv, branch_radius[
                np.clip(lb, 0, len(branch_radius) - 1)])
        bad = ~np.isfinite(rs) | (rs <= 1e-9)
        if bad.any():
            # No radius known: fall back to the local edge length.
            el = np.full(n_v, np.inf)
            np.minimum.at(el, ev[:, 0], elen)
            np.minimum.at(el, ev[:, 1], elen)
            rs[bad] = np.where(np.isfinite(el[bad]), el[bad], 1.0)
        # Surface distance from the seam in units of the seam's branch
        # radius (a few Bellman-Ford sweeps; the seam's radius travels
        # with the distance).
        reach = (rings * SMOOTH_REACH if smooth_iters > 0 and rings > 0
                 else 0.0)
        reach_all = max(reach, BLEND_REACH * blend)
        nd = np.full(n_v, np.inf)
        nd[seam] = 0.0
        for _ in range(int(rings) + 6 if not blend else 96):
            changed = False
            for u, v in ((ev[:, 0], ev[:, 1]), (ev[:, 1], ev[:, 0])):
                cand = nd[u] + elen / rs[u]
                idx = np.nonzero((cand < nd[v]) & (cand < reach_all))[0]
                if not len(idx):
                    continue
                idx = idx[np.argsort(-cand[idx], kind='stable')]
                nd[v[idx]] = cand[idx]         # smallest is written last
                rs[v[idx]] = rs[u[idx]]
                changed = True
            if not changed:
                break
        moved = False
        if blend:
            vn0 = np.empty(n_v * 3, dtype=np.float32)
            mesh.vertex_normals.foreach_get("vector", vn0)
            wblend = _blend_junctions(
                co, ev, elen, rs, nd,
                vn0.reshape(-1, 3).astype(np.float64), blend)
            moved = bool((wblend > 0).any())
        weight = (np.clip(1.0 - nd / reach, 0.0, 1.0) if reach > 0
                  else np.zeros(n_v))
        region = weight > 0.0
        if moved and not region.any():
            _set_positions(mesh, co)
            mesh.update()
        if region.any():
            keep = region[ev[:, 0]] | region[ev[:, 1]]
            e0, e1 = ev[keep, 0], ev[keep, 1]
            ew = 1.0 / (elen[keep] + 0.05 * np.minimum(rs[e0], rs[e1]))
            wsum = (np.bincount(e0, ew, minlength=n_v)
                    + np.bincount(e1, ew, minlength=n_v))
            move = region & (wsum > 0)
            w = weight[move][:, None]
            inv = 1.0 / wsum[move][:, None]
            co0 = co[move].copy()
            limit = (SMOOTH_MAX_MOVE * rs[move] * weight[move])[:, None]
            lam, mu = 0.5, -0.53
            for _ in range(int(smooth_iters)):
                for fac in (lam, mu):
                    s = np.empty((n_v, 3))
                    for ax in range(3):
                        s[:, ax] = (
                            np.bincount(e0, ew * co[e1, ax], minlength=n_v)
                            + np.bincount(e1, ew * co[e0, ax],
                                          minlength=n_v))
                    new = co[move] + (s[move] * inv - co[move]) * (fac * w)
                    d = new - co0
                    dl = np.linalg.norm(d, axis=1)[:, None]
                    co[move] = co0 + d * np.minimum(
                        1.0, limit / np.maximum(dl, 1e-12))
            _set_positions(mesh, co)
            mesh.update()
    vn = np.empty(n_v * 3, dtype=np.float32)
    mesh.vertex_normals.foreach_get("vector", vn)
    vn = vn.reshape(-1, 3).astype(np.float64)
    ln = np.linalg.norm(wn, axis=1)
    normals = wn / np.maximum(ln, 1e-12)[:, None]
    # Fillet: the surface's own normal at the seam, fading to weld_n.
    k = np.clip(weight * 2.0, 0.0, 1.0)
    if wblend is not None:
        k = np.maximum(k, np.clip(wblend * 4.0, 0.0, 1.0))
    k[ln < 1e-6] = 1.0
    normals = normals * (1.0 - k)[:, None] + vn * k[:, None]
    nl = np.linalg.norm(normals, axis=1)
    flat = nl < 1e-6
    normals[flat] = vn[flat]
    normals[~flat] /= nl[~flat][:, None]
    mesh.normals_split_custom_set_from_vertices(normals.tolist())
