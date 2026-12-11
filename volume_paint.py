"""Volume Paint — paint values or colors onto a texture using 3D volume objects
(cubes, spheres, or any closed mesh) with a smooth falloff slider.

Workflow
--------
1. Pick a **Target Mesh** (defaults to active mesh), **Texture**, and **UV Map**.
2. Add volume objects (like Cubes) via **+ From Selection** or **+ Add**.
3. Set each volume's **Value** (0..1 mask) or **Color** (RGBA) and adjust the
   global **Smoothness** slider (0 = hard boundary, >0 = smooth volumetric falloff).
4. Click **Bake Volume Paint** to write directly into the target texture (with
   automatic UV island margin dilation).
"""

import heapq
import math
import bpy
import gpu
from gpu_extras.batch import batch_for_shader
import numpy as np
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, PropertyGroup
from mathutils import Vector
from mathutils.bvhtree import BVHTree


# Cached UV-rasterized 3D positions & barycentrics for the target mesh so
# tweaking cubes / smoothness / values skips triangle rasterization completely.
_POS_CACHE = {}  # {key: (covered, cov_ys, cov_xs, pts, cov_tri_v, cov_bary, verts_w)}


# ============================================================================
# Property Groups
# ============================================================================

def _poll_mesh(self, obj):
    return obj is not None and obj.type == 'MESH'


class ARANTOOLS_PG_VolumePaintItem(PropertyGroup):
    enabled: BoolProperty(
        name="Enabled",
        description="Include this volume object when painting",
        default=True,
    )
    obj: PointerProperty(
        name="Volume Object",
        type=bpy.types.Object,
        poll=_poll_mesh,
        description="Mesh object (cube, sphere, or any closed mesh) treated as a 3D volume",
    )
    value: FloatProperty(
        name="Value",
        description="Grayscale mask value painted by this volume (0 = black, 1 = white)",
        default=1.0,
        min=0.0,
        max=1.0,
        subtype='FACTOR',
    )
    color: FloatVectorProperty(
        name="Color",
        description="RGBA color painted by this volume",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(1.0, 1.0, 1.0, 1.0),
    )


class ARANTOOLS_PG_VolumePaintPatch(PropertyGroup):
    enabled: BoolProperty(
        name="Enabled",
        description="Paint this artificial UV patch into empty UV space",
        default=True,
    )
    name: StringProperty(
        name="Name",
        description="Label for this artificial UV patch",
        default="UV Patch",
    )
    expanded: BoolProperty(name="Expanded", default=True)
    u_min: FloatProperty(name="U Min", default=0.28, min=0.0, max=1.0, subtype='FACTOR')
    u_max: FloatProperty(name="U Max", default=0.61, min=0.0, max=1.0, subtype='FACTOR')
    v_min: FloatProperty(name="V Min", default=0.25, min=0.0, max=1.0, subtype='FACTOR')
    v_max: FloatProperty(name="V Max", default=0.29, min=0.0, max=1.0, subtype='FACTOR')
    fill_mode: EnumProperty(
        name="Fill",
        items=[
            ('SOLID', "Solid", "Fill the patch with a solid color"),
            ('GRADIENT', "Gradient", "Directional gradient with Color Start, Color End, Direction, Position, and Smoothness"),
            ('RADIAL', "Radial", "Radial gradient from center (Start) to edge (End)"),
        ],
        default='GRADIENT',
    )
    color: FloatVectorProperty(
        name="Color Start",
        description="Start / solid RGBA color painted in this UV patch",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.0, 0.0, 0.15, 1.0),
    )
    color_b: FloatVectorProperty(
        name="Color End",
        description="End RGBA color for Gradient / Radial mode",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.0, 0.0, 1.0, 1.0),
    )
    grad_angle: FloatProperty(
        name="Direction",
        description="Gradient direction in degrees (0=Right, 90=Up, 180=Left, 270=Down)",
        default=90.0,
        min=0.0,
        max=360.0,
        step=500,
    )
    grad_position: FloatProperty(
        name="Position",
        description="Center position of the gradient transition (0..1)",
        default=0.5,
        min=0.0,
        max=1.0,
        subtype='FACTOR',
    )
    grad_smoothness: FloatProperty(
        name="Smoothness",
        description="Width of the gradient transition (0 = sharp split, 1 = full smooth blend)",
        default=1.0,
        min=0.0,
        max=1.0,
        subtype='FACTOR',
    )
    feather: FloatProperty(
        name="Feather",
        description="Soft edge falloff inside the patch border (in UV units)",
        default=0.0,
        min=0.0,
        max=0.25,
        subtype='FACTOR',
    )
    empty_only: BoolProperty(
        name="Empty UV Only",
        description="Only paint on pixels not covered by the Target Mesh's UV islands",
        default=True,
    )


class ARANTOOLS_PG_VolumePaintSettings(PropertyGroup):
    target_mesh: PointerProperty(
        name="Target Mesh",
        type=bpy.types.Object,
        poll=_poll_mesh,
        description="Mesh whose surface is painted onto the texture (empty = active mesh)",
    )
    material_name: StringProperty(
        name="Material",
        description="Optional: limit painting to faces with this material (blank = all materials)",
        default="",
    )
    image: PointerProperty(
        name="Texture",
        type=bpy.types.Image,
        description="Target texture image to paint into",
    )
    uv_map: StringProperty(
        name="UV Map",
        description="UV map on the target mesh to paint onto",
        default="",
    )
    paint_mode: EnumProperty(
        name="Mode",
        items=[
            ('MASK', "Mask (0..1)", "Paint grayscale float values (0..1) per volume"),
            ('COLOR', "Color (RGBA)", "Paint full RGBA colors per volume"),
        ],
        default='MASK',
    )
    smoothness: FloatProperty(
        name="Smoothness",
        description="Width of the smooth falloff across each volume's boundary (in meters; 0 = sharp cut)",
        default=0.08,
        min=0.0,
        soft_max=0.5,
        max=10.0,
    )
    surface_aware: BoolProperty(
        name="Surface Aware",
        description="Smooth along the actual mesh surface (geodesic distance) instead of jumping through 3D air",
        default=True,
    )
    respect_uv_seams: BoolProperty(
        name="Respect UV Seams",
        description="Stop surface smoothing at UV seams so separate UV islands (e.g. Body vs Wings) never cross-bleed",
        default=True,
    )
    clear_image: BoolProperty(
        name="Clear Before Paint",
        description="Fill the texture with the Base value/color before applying volumes. "
                    "Turn off to layer volumes on top of existing texture pixels",
        default=True,
    )
    base_value: FloatProperty(
        name="Base Value",
        description="Background mask value outside all volumes (when Clear is on)",
        default=0.0,
        min=0.0,
        max=1.0,
        subtype='FACTOR',
    )
    base_color: FloatVectorProperty(
        name="Base Color",
        description="Background color outside all volumes (when Clear is on)",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.0, 0.0, 0.0, 1.0),
    )
    margin: IntProperty(
        name="UV Margin",
        description="Pixels to dilate around UV islands to prevent mipmap seams",
        default=4,
        min=0,
        max=32,
    )
    volumes: CollectionProperty(type=ARANTOOLS_PG_VolumePaintItem)
    patches: CollectionProperty(type=ARANTOOLS_PG_VolumePaintPatch)


# ============================================================================
# Geometry & Volume SDF Math
# ============================================================================

def _resolve_target_mesh(context, props):
    if props.target_mesh is not None and props.target_mesh.type == 'MESH':
        return props.target_mesh
    obj = context.active_object
    if obj is not None and obj.type == 'MESH':
        return obj
    return None


def _rasterize_world_positions(context, target_obj, uv_map_name, width, height, material_name=""):
    """Rasterize world-space 3D positions (and vertex barycentrics) onto covered
    UV texels, with caching so repeated bakes while tweaking volumes are instant."""
    dg = context.evaluated_depsgraph_get()
    ev = target_obj.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        uv_layer = (
            me.uv_layers.get(uv_map_name)
            if uv_map_name and uv_map_name in me.uv_layers
            else me.uv_layers.active
        )
        if uv_layer is None:
            raise RuntimeError(f"Mesh '{target_obj.name}' has no UV map.")

        n_verts = len(me.vertices)
        n_loops = len(me.loops)
        mw_tuple = tuple(round(x, 5) for row in target_obj.matrix_world for x in row)
        cache_key = (
            target_obj.name,
            target_obj.data.name,
            uv_layer.name,
            material_name,
            width,
            height,
            n_verts,
            n_loops,
            mw_tuple,
        )
        hit = _POS_CACHE.get(cache_key)
        if hit is not None:
            return hit

        me.calc_loop_triangles()
        n_tris = len(me.loop_triangles)
        if n_tris == 0:
            raise RuntimeError(f"Mesh '{target_obj.name}' has no faces.")

        co = np.empty(n_verts * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        mw = np.array(target_obj.matrix_world, dtype=np.float64)
        verts_w = (co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]).astype(np.float32)

        lu = np.empty(n_loops * 2, dtype=np.float32)
        uv_layer.data.foreach_get("uv", lu)
        lu = lu.reshape(-1, 2)

        tv = np.empty(n_tris * 3, dtype=np.int32)
        tl = np.empty(n_tris * 3, dtype=np.int32)
        me.loop_triangles.foreach_get("vertices", tv)
        me.loop_triangles.foreach_get("loops", tl)
        tv = tv.reshape(-1, 3)
        tl = tl.reshape(-1, 3)

        if material_name:
            keep_mats = {
                idx for idx, m in enumerate(me.materials)
                if m is not None and m.name == material_name
            }
            if keep_mats:
                t_mat = np.empty(n_tris, dtype=np.int32)
                me.loop_triangles.foreach_get("material_index", t_mat)
                mask_tris = np.isin(t_mat, list(keep_mats))
                tv = tv[mask_tris]
                tl = tl[mask_tris]

        pos_grid = np.zeros((height, width, 3), dtype=np.float32)
        tri_grid = np.full((height, width), -1, dtype=np.int32)
        bary_grid = np.zeros((height, width, 2), dtype=np.float32)
        covered = np.zeros((height, width), dtype=bool)

        p_uv = lu[tl]  # (T, 3, 2)
        u0 = p_uv[:, 0, 0] * width
        v0 = p_uv[:, 0, 1] * height
        u1 = p_uv[:, 1, 0] * width
        v1 = p_uv[:, 1, 1] * height
        u2 = p_uv[:, 2, 0] * width
        v2 = p_uv[:, 2, 1] * height

        x_min = np.maximum(0, np.floor(np.minimum(u0, np.minimum(u1, u2))).astype(np.int32))
        x_max = np.minimum(width - 1, np.ceil(np.maximum(u0, np.maximum(u1, u2))).astype(np.int32))
        y_min = np.maximum(0, np.floor(np.minimum(v0, np.minimum(v1, v2))).astype(np.int32))
        y_max = np.minimum(height - 1, np.ceil(np.maximum(v0, np.maximum(v1, v2))).astype(np.int32))

        p3_0 = verts_w[tv[:, 0]]
        p3_1 = verts_w[tv[:, 1]]
        p3_2 = verts_w[tv[:, 2]]

        den = (v1 - v2) * (u0 - u2) + (u2 - u1) * (v0 - v2)

        for ti in range(len(tv)):
            d = float(den[ti])
            if abs(d) < 1e-8:
                continue
            x0, x1 = int(x_min[ti]), int(x_max[ti])
            y0, y1 = int(y_min[ti]), int(y_max[ti])
            if x0 > x1 or y0 > y1:
                continue

            xs = (np.arange(x0, x1 + 1, dtype=np.float32) + 0.5)[None, :]
            ys = (np.arange(y0, y1 + 1, dtype=np.float32) + 0.5)[:, None]

            inv_d = 1.0 / d
            w0 = ((v1[ti] - v2[ti]) * (xs - u2[ti]) + (u2[ti] - u1[ti]) * (ys - v2[ti])) * inv_d
            w1 = ((v2[ti] - v0[ti]) * (xs - u2[ti]) + (u0[ti] - u2[ti]) * (ys - v2[ti])) * inv_d
            w2 = 1.0 - w0 - w1

            inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not inside.any():
                continue

            w0_in = w0[inside]
            w1_in = w1[inside]
            w2_in = w2[inside]

            sub_pos = pos_grid[y0:y1 + 1, x0:x1 + 1]
            sub_cov = covered[y0:y1 + 1, x0:x1 + 1]
            sub_tri = tri_grid[y0:y1 + 1, x0:x1 + 1]
            sub_bar = bary_grid[y0:y1 + 1, x0:x1 + 1]

            sub_pos[inside] = (
                w0_in[:, None] * p3_0[ti]
                + w1_in[:, None] * p3_1[ti]
                + w2_in[:, None] * p3_2[ti]
            )
            sub_cov[inside] = True
            sub_tri[inside] = ti
            sub_bar[inside, 0] = w0_in
            sub_bar[inside, 1] = w1_in

        cov_ys, cov_xs = np.nonzero(covered)
        pts = pos_grid[cov_ys, cov_xs]
        cov_tri_v = tv[tri_grid[cov_ys, cov_xs]]  # (N, 3) vertex indices
        cov_bary = bary_grid[cov_ys, cov_xs]      # (N, 2) -> (w0, w1), w2 = 1 - w0 - w1

        # Build surface adjacency graphs (all edges & non-UV-seam edges) for fast geodesic smoothing
        adj_all = [[] for _ in range(n_verts)]
        adj_no_seam = [[] for _ in range(n_verts)]
        edge_uv_pairs = {}  # (v_lo, v_hi) -> set of rounded ((u_lo, v_lo), (u_hi, v_hi))
        for ti in range(len(tv)):
            v0, v1, v2 = int(tv[ti, 0]), int(tv[ti, 1]), int(tv[ti, 2])
            l0, l1, l2 = int(tl[ti, 0]), int(tl[ti, 1]), int(tl[ti, 2])
            for va, vb, la, lb in ((v0, v1, l0, l1), (v1, v2, l1, l2), (v2, v0, l2, l0)):
                if va < vb:
                    ekey = (va, vb)
                    uv_pair = (
                        (round(float(lu[la, 0]), 4), round(float(lu[la, 1]), 4)),
                        (round(float(lu[lb, 0]), 4), round(float(lu[lb, 1]), 4)),
                    )
                else:
                    ekey = (vb, va)
                    uv_pair = (
                        (round(float(lu[lb, 0]), 4), round(float(lu[lb, 1]), 4)),
                        (round(float(lu[la, 0]), 4), round(float(lu[la, 1]), 4)),
                    )
                s_uv = edge_uv_pairs.get(ekey)
                if s_uv is None:
                    edge_uv_pairs[ekey] = {uv_pair}
                else:
                    s_uv.add(uv_pair)

        for (va, vb), uv_set in edge_uv_pairs.items():
            d = float(np.linalg.norm(verts_w[vb] - verts_w[va]))
            if d < 1e-8:
                continue
            adj_all[va].append((vb, d))
            adj_all[vb].append((va, d))
            if len(uv_set) == 1:
                adj_no_seam[va].append((vb, d))
                adj_no_seam[vb].append((va, d))

        result = (covered, cov_ys, cov_xs, pts, cov_tri_v, cov_bary, verts_w, adj_all, adj_no_seam)
        _POS_CACHE.clear()
        _POS_CACHE[cache_key] = result
        return result
    finally:
        ev.to_mesh_clear()


def _try_extract_box_params(vol_obj):
    """If `vol_obj` is an axis-aligned local box (e.g. a Cube, scaled/rotated/moved),
    return (center_world, rot_matrix_3x3, half_extents_world) for exact vectorized SDF.
    Otherwise return None."""
    me = vol_obj.data
    if len(vol_obj.modifiers) > 0:
        return None
    if len(me.vertices) != 8 or len(me.polygons) != 6:
        return None

    co = np.empty(24, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    co = co.reshape(8, 3)
    bmin = co.min(axis=0)
    bmax = co.max(axis=0)
    span = bmax - bmin
    if (span < 1e-8).any():
        return None

    # Verify every vertex lies on one of the 8 corners of [bmin, bmax]
    tol = span.max() * 1e-4
    on_min = np.abs(co - bmin) <= tol
    on_max = np.abs(co - bmax) <= tol
    if not (on_min | on_max).all():
        return None

    loc, rot_q, scale = vol_obj.matrix_world.decompose()
    R = np.array(rot_q.to_matrix(), dtype=np.float32)  # columns are world axes
    c_loc = (bmin + bmax) * 0.5
    h_loc = (bmax - bmin) * 0.5
    c_world = np.array(vol_obj.matrix_world @ Vector(c_loc), dtype=np.float32)
    h_world = (np.abs(np.array(scale, dtype=np.float32)) * h_loc.astype(np.float32))
    return c_world, R, h_world


def _try_extract_sphere_params(vol_obj):
    """If `vol_obj` is a sphere/icosphere in local space (all vertices on a common
    radius), return (center_world, rot_matrix_3x3, radii_world) for fast SDF."""
    me = vol_obj.data
    if len(vol_obj.modifiers) > 0 or len(me.vertices) < 12:
        return None
    co = np.empty(len(me.vertices) * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    c_loc = (co.min(axis=0) + co.max(axis=0)) * 0.5
    d = np.linalg.norm(co - c_loc, axis=1)
    r_mean = float(d.mean())
    if r_mean < 1e-6:
        return None
    if float(np.abs(d - r_mean).max()) > r_mean * 1e-3:
        return None
    loc, rot_q, scale = vol_obj.matrix_world.decompose()
    R = np.array(rot_q.to_matrix(), dtype=np.float32)
    c_world = np.array(vol_obj.matrix_world @ Vector(c_loc), dtype=np.float32)
    radii = np.maximum(np.abs(np.array(scale, dtype=np.float32)) * r_mean, 1e-6)
    return c_world, R, radii


def _eval_volume_sdf(context, vol_obj, pts, pad, cov_tri_v=None, cov_bary=None, verts_w=None):
    """Return signed distance (in world meters, <0 inside, >0 outside) for `pts` (N, 3)."""
    box = _try_extract_box_params(vol_obj)
    if box is not None:
        c_world, R, h_world = box
        # Fast world AABB pre-filter: skip pixels far outside this cube!
        # Max world half-extent of rotated box: |R| @ h_world
        aabb_h = np.abs(R) @ h_world + pad + 1e-4
        in_aabb = (
            (pts[:, 0] >= c_world[0] - aabb_h[0]) & (pts[:, 0] <= c_world[0] + aabb_h[0])
            & (pts[:, 1] >= c_world[1] - aabb_h[1]) & (pts[:, 1] <= c_world[1] + aabb_h[1])
            & (pts[:, 2] >= c_world[2] - aabb_h[2]) & (pts[:, 2] <= c_world[2] + aabb_h[2])
        )
        sdf = np.full(len(pts), pad + 1.0, dtype=np.float32)
        if not in_aabb.any():
            return sdf
        sub_pts = pts[in_aabb]
        p_local = (sub_pts - c_world) @ R
        q = np.abs(p_local) - h_world
        outside_dist = np.linalg.norm(np.maximum(q, 0.0), axis=1)
        inside_dist = np.minimum(np.maximum(q[:, 0], np.maximum(q[:, 1], q[:, 2])), 0.0)
        sdf[in_aabb] = outside_dist + inside_dist
        return sdf

    sph = _try_extract_sphere_params(vol_obj)
    if sph is not None:
        c_world, R, radii = sph
        aabb_h = np.abs(R) @ radii + pad + 1e-4
        in_aabb = (
            (pts[:, 0] >= c_world[0] - aabb_h[0]) & (pts[:, 0] <= c_world[0] + aabb_h[0])
            & (pts[:, 1] >= c_world[1] - aabb_h[1]) & (pts[:, 1] <= c_world[1] + aabb_h[1])
            & (pts[:, 2] >= c_world[2] - aabb_h[2]) & (pts[:, 2] <= c_world[2] + aabb_h[2])
        )
        sdf = np.full(len(pts), pad + 1.0, dtype=np.float32)
        if not in_aabb.any():
            return sdf
        p_local = (pts[in_aabb] - c_world) @ R
        k0 = np.linalg.norm(p_local / radii, axis=1)
        k1 = np.linalg.norm(p_local / (radii * radii), axis=1)
        sdf[in_aabb] = np.where(k1 > 1e-8, k0 * (k0 - 1.0) / np.maximum(k1, 1e-8), -float(radii.min()))
        return sdf

    # Arbitrary closed mesh volume: evaluate exact BVH SDF on the target mesh's
    # vertices (~100x fewer queries than per-pixel) and barycentric-interpolate!
    dg = context.evaluated_depsgraph_get()
    ev = vol_obj.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        n_v = len(me.vertices)
        me.calc_loop_triangles()
        n_t = len(me.loop_triangles)
        if n_v == 0 or n_t == 0:
            return np.full(len(pts), 1e6, dtype=np.float32)

        co = np.empty(n_v * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        mw = np.array(vol_obj.matrix_world, dtype=np.float64)
        verts = (co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3])
        tv = np.empty(n_t * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tv)
        tv = tv.reshape(-1, 3)

        bvh = BVHTree.FromPolygons(verts.tolist(), tv.tolist())
        ray_dir = Vector((1.0, 0.13729, 0.29317)).normalized()
        eps_step = ray_dir * 1e-4

        eval_pts = verts_w if (verts_w is not None and cov_tri_v is not None and cov_bary is not None) else pts
        bmin = verts.min(axis=0) - pad - 0.1
        bmax = verts.max(axis=0) + pad + 0.1
        in_aabb = (
            (eval_pts[:, 0] >= bmin[0]) & (eval_pts[:, 0] <= bmax[0])
            & (eval_pts[:, 1] >= bmin[1]) & (eval_pts[:, 1] <= bmax[1])
            & (eval_pts[:, 2] >= bmin[2]) & (eval_pts[:, 2] <= bmax[2])
        )
        v_sdf = np.full(len(eval_pts), pad + 1.0, dtype=np.float32)
        idxs = np.nonzero(in_aabb)[0]

        for ii in idxs:
            p = Vector(eval_pts[ii].tolist())
            _loc, _nrm, _ti, dist = bvh.find_nearest(p)
            if dist is None:
                continue
            hits = 0
            origin = p
            for _ in range(32):
                h_loc, _hn, h_idx, _hd = bvh.ray_cast(origin, ray_dir)
                if h_idx is None:
                    break
                hits += 1
                origin = h_loc + eps_step
            v_sdf[ii] = -dist if (hits % 2 == 1) else dist

        if eval_pts is verts_w:
            w0 = cov_bary[:, 0]
            w1 = cov_bary[:, 1]
            w2 = 1.0 - w0 - w1
            return (
                w0 * v_sdf[cov_tri_v[:, 0]]
                + w1 * v_sdf[cov_tri_v[:, 1]]
                + w2 * v_sdf[cov_tri_v[:, 2]]
            )
        return v_sdf
    finally:
        ev.to_mesh_clear()


def _geodesic_surface_sdf(v_sdf, adj, smooth):
    """Convert raw 3D vertex SDF into surface-aware geodesic SDF along `adj`
    (capped at +/- smooth*0.6) so smoothing follows the skin and never bleeds
    across empty air or UV seams."""
    n = len(v_sdf)
    inside = v_sdf <= 0.0
    max_d = max(float(smooth) * 0.6, 1e-4)

    out_dist = np.full(n, max_d, dtype=np.float32)
    in_dist = np.full(n, max_d, dtype=np.float32)
    out_heap = []
    in_heap = []

    # Seed boundary edges where the volume crosses the surface
    for u in range(n):
        if not inside[u]:
            continue
        du = float(-v_sdf[u])
        for v, elen in adj[u]:
            if inside[v]:
                continue
            dv = float(v_sdf[v])
            denom = du + dv
            frac_u = (du / denom) if denom > 1e-8 else 0.5
            d_in = elen * frac_u
            d_out = elen * (1.0 - frac_u)
            if d_in < in_dist[u]:
                in_dist[u] = d_in
                heapq.heappush(in_heap, (d_in, u))
            if d_out < out_dist[v]:
                out_dist[v] = d_out
                heapq.heappush(out_heap, (d_out, v))

    # Bounded Dijkstra outward (into outside vertices)
    while out_heap:
        d, u = heapq.heappop(out_heap)
        if d > out_dist[u] or d >= max_d:
            continue
        for v, elen in adj[u]:
            if inside[v]:
                continue
            nd = d + elen
            if nd < out_dist[v]:
                out_dist[v] = nd
                heapq.heappush(out_heap, (nd, v))

    # Bounded Dijkstra inward (into inside vertices)
    while in_heap:
        d, u = heapq.heappop(in_heap)
        if d > in_dist[u] or d >= max_d:
            continue
        for v, elen in adj[u]:
            if not inside[v]:
                continue
            nd = d + elen
            if nd < in_dist[v]:
                in_dist[v] = nd
                heapq.heappush(in_heap, (nd, v))

    return np.where(inside, -in_dist, out_dist).astype(np.float32)


def _sdf_to_weight(sdf, smoothness):
    """Convert signed distance (<0 inside, >0 outside) to smooth weight in [0, 1]."""
    if smoothness <= 1e-6:
        return (sdf <= 0.0).astype(np.float32)
    half = smoothness * 0.5
    t = np.clip((sdf + half) / smoothness, 0.0, 1.0)
    return 1.0 - (t * t * (3.0 - 2.0 * t))


def _dilate_uv_margin(rgba, covered, iterations):
    """Fast in-place 4-neighbor dilation around UV islands without full-array rolls."""
    if iterations <= 0:
        return rgba
    out = rgba
    mask = covered.copy()
    for _ in range(iterations):
        m = (~mask[1:, :]) & mask[:-1, :]
        if m.any():
            out[1:, :][m] = out[:-1, :][m]
            mask[1:, :][m] = True
        m = (~mask[:-1, :]) & mask[1:, :]
        if m.any():
            out[:-1, :][m] = out[1:, :][m]
            mask[:-1, :][m] = True
        m = (~mask[:, 1:]) & mask[:, :-1]
        if m.any():
            out[:, 1:][m] = out[:, :-1][m]
            mask[:, 1:][m] = True
        m = (~mask[:, :-1]) & mask[:, 1:]
        if m.any():
            out[:, :-1][m] = out[:, 1:][m]
            mask[:, :-1][m] = True
    return out


def _paint_patches_onto_canvas(canvas, patches, covered=None):
    """Paint all enabled artificial UV patches onto `canvas` (H, W, 4) float32."""
    h, w, _ = canvas.shape
    painted = 0
    for p in patches:
        if not p.enabled:
            continue
        u0 = max(0.0, min(1.0, float(min(p.u_min, p.u_max))))
        u1 = max(0.0, min(1.0, float(max(p.u_min, p.u_max))))
        v0 = max(0.0, min(1.0, float(min(p.v_min, p.v_max))))
        v1 = max(0.0, min(1.0, float(max(p.v_min, p.v_max))))
        if u1 - u0 < 1e-5 or v1 - v0 < 1e-5:
            continue

        x0 = max(0, int(math.floor(u0 * w)))
        x1 = min(w, int(math.ceil(u1 * w)))
        y0 = max(0, int(math.floor(v0 * h)))
        y1 = min(h, int(math.ceil(v1 * h)))
        if x0 >= x1 or y0 >= y1:
            continue

        us = (np.arange(x0, x1, dtype=np.float32) + 0.5) / float(w)
        vs = (np.arange(y0, y1, dtype=np.float32) + 0.5) / float(h)
        U, V = np.meshgrid(us, vs)  # (sh, sw)

        col_a = np.array(tuple(p.color), dtype=np.float32)
        if p.fill_mode == 'GRADIENT':
            nu = (U - 0.5 * (u0 + u1)) / max(u1 - u0, 1e-6)
            nv = (V - 0.5 * (v0 + v1)) / max(v1 - v0, 1e-6)
            ang = math.radians(float(p.grad_angle))
            dx, dy = math.cos(ang), math.sin(ang)
            span = max(abs(dx) + abs(dy), 1e-6)
            proj = (nu * dx + nv * dy) / span + 0.5
            pos = float(p.grad_position)
            half_w = max(0.002, 0.5 * float(p.grad_smoothness))
            t = np.clip((proj - (pos - half_w)) / (2.0 * half_w), 0.0, 1.0)
            if float(p.grad_smoothness) > 0.01:
                t = t * t * (3.0 - 2.0 * t)
            t = t[:, :, None]
            col_b = np.array(tuple(p.color_b), dtype=np.float32)
            fill = col_a[None, None, :] * (1.0 - t) + col_b[None, None, :] * t
        elif p.fill_mode == 'RADIAL':
            uc = 0.5 * (u0 + u1)
            vc = 0.5 * (v0 + v1)
            ru = max(0.5 * (u1 - u0), 1e-6)
            rv = max(0.5 * (v1 - v0), 1e-6)
            dist = np.sqrt(((U - uc) / ru) ** 2 + ((V - vc) / rv) ** 2)
            pos = float(p.grad_position)
            half_w = max(0.002, 0.5 * float(p.grad_smoothness))
            t = np.clip((dist - (pos - half_w)) / (2.0 * half_w), 0.0, 1.0)
            if float(p.grad_smoothness) > 0.01:
                t = t * t * (3.0 - 2.0 * t)
            t = t[:, :, None]
            col_b = np.array(tuple(p.color_b), dtype=np.float32)
            fill = col_a[None, None, :] * (1.0 - t) + col_b[None, None, :] * t
        else:
            fill = np.broadcast_to(col_a, (y1 - y0, x1 - x0, 4)).copy()

        weight = np.ones((y1 - y0, x1 - x0), dtype=np.float32) * fill[:, :, 3]
        fth = float(p.feather)
        if fth > 1e-5:
            du = np.minimum(U - u0, u1 - U)
            dv = np.minimum(V - v0, v1 - V)
            d_edge = np.minimum(du, dv)
            et = np.clip(d_edge / fth, 0.0, 1.0)
            weight *= et * et * (3.0 - 2.0 * et)

        if p.empty_only and covered is not None:
            weight = np.where(covered[y0:y1, x0:x1], 0.0, weight)

        sub = canvas[y0:y1, x0:x1]
        w3 = weight[:, :, None]
        sub[:, :, :3] = sub[:, :, :3] * (1.0 - w3) + fill[:, :, :3] * w3
        sub[:, :, 3] = np.maximum(sub[:, :, 3], weight)
        painted += 1
    return painted


def _apply_patches_to_image(context, props):
    """Paint only the enabled artificial UV patches onto `props.image` in place."""
    img = props.image
    if img is None:
        return 0
    w, h = img.size[0], img.size[1]
    if w <= 0 or h <= 0:
        return 0
    raw = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(raw)
    canvas = raw.reshape(h, w, 4).copy()

    covered = None
    target = _resolve_target_mesh(context, props)
    if target is not None and any(p.enabled and p.empty_only for p in props.patches):
        try:
            covered = _rasterize_world_positions(
                context, target, props.uv_map, w, h, material_name=props.material_name.strip()
            )[0]
        except Exception:
            covered = None

    painted = _paint_patches_onto_canvas(canvas, props.patches, covered=covered)
    img.pixels.foreach_set(np.ascontiguousarray(canvas, dtype=np.float32).ravel())
    img.update()
    try:
        from . import skin_simulator as _ss
        _ss._refresh_image_preview(img)
    except Exception:
        pass
    return painted


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_volpaint_new_image(Operator):
    bl_idname = "arantools.volpaint_new_image"
    bl_label = "New Volume Texture"
    bl_description = "Create a new blank image and assign it as the Volume Paint target texture"
    bl_options = {'REGISTER', 'UNDO'}

    name: StringProperty(name="Name", default="VolumeMask")
    resolution: EnumProperty(
        name="Resolution",
        items=[
            ('512', "512 x 512", ""),
            ('1024', "1024 x 1024", ""),
            ('2048', "2048 x 2048", ""),
            ('4096', "4096 x 4096", ""),
        ],
        default='2048',
    )
    color_space: EnumProperty(
        name="Color Space",
        items=[
            ('Non-Color', "Non-Color (Mask)", "Linear mask / data texture"),
            ('sRGB', "sRGB (Color)", "Standard sRGB color texture"),
        ],
        default='Non-Color',
    )

    def invoke(self, context, event):
        props = context.scene.arantools_volpaint
        self.color_space = 'Non-Color' if props.paint_mode == 'MASK' else 'sRGB'
        return context.window_manager.invoke_props_dialog(self, width=260)

    def execute(self, context):
        res = int(self.resolution)
        img = bpy.data.images.new(
            name=self.name.strip() or "VolumeMask",
            width=res,
            height=res,
            alpha=True,
        )
        try:
            img.colorspace_settings.name = self.color_space
        except Exception:
            pass
        context.scene.arantools_volpaint.image = img
        self.report({'INFO'}, f"Created texture '{img.name}' ({res}x{res}).")
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_add_selected(Operator):
    bl_idname = "arantools.volpaint_add_selected"
    bl_label = "Add Selected Volumes"
    bl_description = "Add all selected mesh objects (excluding the Target Mesh) to the volume list"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_volpaint
        target = props.target_mesh
        existing = {v.obj for v in props.volumes if v.obj is not None}
        added = 0
        for obj in context.selected_objects:
            if obj.type != 'MESH' or obj == target or obj in existing:
                continue
            item = props.volumes.add()
            item.obj = obj
            existing.add(obj)
            added += 1
        if added:
            self.report({'INFO'}, f"Added {added} volume object(s).")
        else:
            self.report({'INFO'}, "No new mesh objects selected to add.")
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_add_slot(Operator):
    bl_idname = "arantools.volpaint_add_slot"
    bl_label = "Add Volume Slot"
    bl_description = "Add an empty volume slot"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        context.scene.arantools_volpaint.volumes.add()
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_remove_slot(Operator):
    bl_idname = "arantools.volpaint_remove_slot"
    bl_label = "Remove Volume"
    bl_description = "Remove this volume from the list"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_volpaint
        if 0 <= self.index < len(props.volumes):
            props.volumes.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_move_slot(Operator):
    bl_idname = "arantools.volpaint_move_slot"
    bl_label = "Move Volume"
    bl_description = "Reorder this volume (later volumes paint over earlier ones)"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)
    direction: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_volpaint
        nxt = self.index + self.direction
        if 0 <= self.index < len(props.volumes) and 0 <= nxt < len(props.volumes):
            props.volumes.move(self.index, nxt)
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_bake(Operator):
    bl_idname = "arantools.volpaint_bake"
    bl_label = "Bake Volume Paint"
    bl_description = "Paint all enabled volume objects onto the target texture using the chosen UV map"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_volpaint
        target = _resolve_target_mesh(context, props)
        if target is None:
            self.report({'ERROR'}, "Pick or select a Target Mesh.")
            return {'CANCELLED'}

        img = props.image
        if img is None:
            self.report({'ERROR'}, "Pick a Target Texture first.")
            return {'CANCELLED'}

        w, h = img.size[0], img.size[1]
        if w <= 0 or h <= 0:
            self.report({'ERROR'}, f"Texture '{img.name}' has no pixel data.")
            return {'CANCELLED'}

        active_vols = [v for v in props.volumes if v.enabled and v.obj is not None and v.obj.type == 'MESH']
        if not active_vols:
            self.report({'ERROR'}, "Add and enable at least one Volume Object.")
            return {'CANCELLED'}

        try:
            covered, cov_ys, cov_xs, pts, cov_tri_v, cov_bary, verts_w, adj_all, adj_no_seam = _rasterize_world_positions(
                context, target, props.uv_map, w, h, material_name=props.material_name.strip()
            )
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        if len(cov_ys) == 0:
            self.report({'ERROR'}, "No UV triangles landed inside the 0..1 texture area.")
            return {'CANCELLED'}

        # Initialize canvas
        if props.clear_image:
            canvas = np.empty((h, w, 4), dtype=np.float32)
            if props.paint_mode == 'MASK':
                bv = float(props.base_value)
                canvas[:, :, :3] = bv
                canvas[:, :, 3] = 1.0
            else:
                canvas[:, :, :] = tuple(props.base_color)
        else:
            raw = np.empty(w * h * 4, dtype=np.float32)
            img.pixels.foreach_get(raw)
            canvas = raw.reshape(h, w, 4).copy()

        cov_rgba = canvas[cov_ys, cov_xs]  # (N, 4)
        smooth = float(props.smoothness)
        pad = smooth * 0.5
        use_surface = bool(props.surface_aware) and smooth > 1e-6
        adj = adj_no_seam if props.respect_uv_seams else adj_all

        for vol in active_vols:
            if use_surface:
                v_sdf = _eval_volume_sdf(context, vol.obj, verts_w, pad)
                v_geo = _geodesic_surface_sdf(v_sdf, adj, smooth)
                w0 = cov_bary[:, 0]
                w1 = cov_bary[:, 1]
                w2 = 1.0 - w0 - w1
                sdf = (
                    w0 * v_geo[cov_tri_v[:, 0]]
                    + w1 * v_geo[cov_tri_v[:, 1]]
                    + w2 * v_geo[cov_tri_v[:, 2]]
                )
            else:
                sdf = _eval_volume_sdf(
                    context, vol.obj, pts, pad,
                    cov_tri_v=cov_tri_v, cov_bary=cov_bary, verts_w=verts_w,
                )
            weight = _sdf_to_weight(sdf, smooth)
            if props.paint_mode == 'MASK':
                v = float(vol.value)
                col = np.array([v, v, v, 1.0], dtype=np.float32)
            else:
                col = np.array(tuple(vol.color), dtype=np.float32)
                weight = weight * col[3]
            w_col = weight[:, None]
            cov_rgba[:, :3] = cov_rgba[:, :3] * (1.0 - w_col) + col[:3] * w_col
            cov_rgba[:, 3] = np.maximum(cov_rgba[:, 3], weight)

        canvas[cov_ys, cov_xs] = cov_rgba

        if props.margin > 0:
            canvas = _dilate_uv_margin(canvas, covered, int(props.margin))

        # Paint artificial / unmapped UV patches into empty UV space
        n_patches = _paint_patches_onto_canvas(canvas, props.patches, covered=covered)

        img.pixels.foreach_set(np.ascontiguousarray(canvas, dtype=np.float32).ravel())
        img.update()
        try:
            from . import skin_simulator as _ss
            _ss._refresh_image_preview(img)
        except Exception:
            pass

        patch_msg = f" + {n_patches} UV patch(es)" if n_patches else ""
        self.report(
            {'INFO'},
            f"Volume-painted {len(active_vols)} volume(s){patch_msg} onto '{img.name}' ({w}x{h}).",
        )
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_patch_add(Operator):
    bl_idname = "arantools.volpaint_patch_add"
    bl_label = "Add UV Patch"
    bl_description = "Add an artificial UV patch painted into empty UV space"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_volpaint
        p = props.patches.add()
        p.name = f"Patch_{len(props.patches):02d}"
        p.color = (0.0, 0.0, 1.0, 1.0)
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_patch_remove(Operator):
    bl_idname = "arantools.volpaint_patch_remove"
    bl_label = "Remove UV Patch"
    bl_description = "Remove this UV patch"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_volpaint
        if 0 <= self.index < len(props.patches):
            props.patches.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_patch_from_mesh(Operator):
    bl_idname = "arantools.volpaint_patch_from_mesh"
    bl_label = "Patch from Active Mesh UV"
    bl_description = "Create a Blue UV patch matching the active mesh's BodyRelativeUV (or active UV) bounds"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH' or not obj.data.uv_layers:
            self.report({'ERROR'}, "Select a mesh with a UV map first.")
            return {'CANCELLED'}
        me = obj.data
        uv = me.uv_layers.get("BodyRelativeUV") or me.uv_layers.active
        if uv is None or len(me.loops) == 0:
            self.report({'ERROR'}, f"'{obj.name}' has no UV loops.")
            return {'CANCELLED'}

        arr = np.empty(len(me.loops) * 2, dtype=np.float32)
        uv.data.foreach_get("uv", arr)
        arr = arr.reshape(-1, 2)
        pad = 0.01
        u0 = max(0.0, float(arr[:, 0].min()) - pad)
        u1 = min(1.0, float(arr[:, 0].max()) + pad)
        v0 = max(0.0, float(arr[:, 1].min()) - pad)
        v1 = min(1.0, float(arr[:, 1].max()) + pad)

        props = context.scene.arantools_volpaint
        if 0 <= self.index < len(props.patches):
            p = props.patches[self.index]
        else:
            p = props.patches.add()
            p.name = f"{obj.name}_Blue"
            p.color = (0.0, 0.0, 1.0, 1.0)
        p.u_min, p.u_max = u0, u1
        p.v_min, p.v_max = v0, v1
        p.empty_only = True

        if props.image is not None:
            _apply_patches_to_image(context, props)
        self.report({'INFO'}, f"Set UV patch '{p.name}' to U[{u0:.3f}..{u1:.3f}] V[{v0:.3f}..{v1:.3f}].")
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_paint_patches(Operator):
    bl_idname = "arantools.volpaint_paint_patches"
    bl_label = "Paint UV Patches"
    bl_description = "Paint all enabled artificial UV patches onto the target texture now"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_volpaint
        if props.image is None:
            self.report({'ERROR'}, "Pick a Target Texture first.")
            return {'CANCELLED'}
        n = _apply_patches_to_image(context, props)
        self.report({'INFO'}, f"Painted {n} UV patch(es) onto '{props.image.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_volpaint_draw_patch(Operator):
    bl_idname = "arantools.volpaint_draw_patch"
    bl_label = "Draw Patch in Image Editor"
    bl_description = "Click and drag a rectangle in the Image Editor to place this artificial UV patch (ESC / Right-Click to cancel)"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    _handle = None
    _dragging = False
    _start_uv = (0.0, 0.0)
    _cur_uv = (0.0, 0.0)
    _patch_index = -1

    @staticmethod
    def _find_image_area_region(context, mouse_x=None, mouse_y=None):
        best = (None, None)
        for area in context.window.screen.areas:
            if area.type != 'IMAGE_EDITOR':
                continue
            for reg in area.regions:
                if reg.type != 'WINDOW':
                    continue
                if mouse_x is not None and mouse_y is not None:
                    if (reg.x <= mouse_x <= reg.x + reg.width) and (reg.y <= mouse_y <= reg.y + reg.height):
                        return area, reg
                if best[0] is None:
                    best = (area, reg)
        return best

    def _draw_overlay(self):
        if not self._dragging:
            return
        u0 = max(0.0, min(1.0, min(self._start_uv[0], self._cur_uv[0])))
        u1 = max(0.0, min(1.0, max(self._start_uv[0], self._cur_uv[0])))
        v0 = max(0.0, min(1.0, min(self._start_uv[1], self._cur_uv[1])))
        v1 = max(0.0, min(1.0, max(self._start_uv[1], self._cur_uv[1])))
        if u1 - u0 < 1e-4 or v1 - v0 < 1e-4:
            return

        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA')

        tris = [(u0, v0), (u1, v0), (u1, v1), (u0, v0), (u1, v1), (u0, v1)]
        b_fill = batch_for_shader(shader, 'TRIS', {"pos": tris})
        shader.bind()
        shader.uniform_float("color", (0.15, 0.45, 1.0, 0.35))
        b_fill.draw(shader)

        border = [(u0, v0), (u1, v0), (u1, v1), (u0, v1), (u0, v0)]
        b_line = batch_for_shader(shader, 'LINE_STRIP', {"pos": border})
        gpu.state.line_width_set(2.0)
        shader.uniform_float("color", (0.3, 0.85, 1.0, 1.0))
        b_line.draw(shader)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')

    def _cleanup(self, context):
        if self._handle is not None:
            try:
                bpy.types.SpaceImageEditor.draw_handler_remove(self._handle, 'WINDOW')
            except Exception:
                pass
            self._handle = None
        for area in context.window.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.tag_redraw()
        context.workspace.status_text_set(None)

    def invoke(self, context, event):
        area, _reg = self._find_image_area_region(context)
        if area is None:
            self.report({'ERROR'}, "Open an Image Editor / UV Editor area first to draw the patch.")
            return {'CANCELLED'}

        props = context.scene.arantools_volpaint
        if 0 <= self.index < len(props.patches):
            self._patch_index = self.index
        else:
            p = props.patches.add()
            p.name = f"Patch_{len(props.patches):02d}"
            p.color = (0.0, 0.0, 1.0, 1.0)
            self._patch_index = len(props.patches) - 1

        if props.image is not None:
            try:
                area.spaces.active.image = props.image
            except Exception:
                pass

        self._dragging = False
        self._handle = bpy.types.SpaceImageEditor.draw_handler_add(
            self._draw_overlay, (), 'WINDOW', 'POST_VIEW'
        )
        context.workspace.status_text_set(
            "Draw UV Patch: Click & drag a box in the Image Editor  |  Right-Click / ESC to cancel"
        )
        context.window_manager.modal_handler_add(self)
        area.tag_redraw()
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in {'RIGHTMOUSE', 'ESC'}:
            self._cleanup(context)
            return {'CANCELLED'}

        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM'}:
            return {'PASS_THROUGH'}

        area, reg = self._find_image_area_region(context, event.mouse_x, event.mouse_y)

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if area is not None and reg is not None:
                rx = event.mouse_x - reg.x
                ry = event.mouse_y - reg.y
                u, v = reg.view2d.region_to_view(rx, ry)
                self._start_uv = (float(u), float(v))
                self._cur_uv = self._start_uv
                self._dragging = True
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        if event.type == 'MOUSEMOVE' and self._dragging:
            if reg is None:
                area, reg = self._find_image_area_region(context)
            if reg is not None:
                rx = event.mouse_x - reg.x
                ry = event.mouse_y - reg.y
                u, v = reg.view2d.region_to_view(rx, ry)
                self._cur_uv = (float(u), float(v))
                area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE' and self._dragging:
            self._dragging = False
            u0 = max(0.0, min(1.0, min(self._start_uv[0], self._cur_uv[0])))
            u1 = max(0.0, min(1.0, max(self._start_uv[0], self._cur_uv[0])))
            v0 = max(0.0, min(1.0, min(self._start_uv[1], self._cur_uv[1])))
            v1 = max(0.0, min(1.0, max(self._start_uv[1], self._cur_uv[1])))
            self._cleanup(context)

            if u1 - u0 < 0.002 or v1 - v0 < 0.002:
                self.report({'WARNING'}, "Dragged box was too small — try again.")
                return {'CANCELLED'}

            props = context.scene.arantools_volpaint
            if 0 <= self._patch_index < len(props.patches):
                p = props.patches[self._patch_index]
                p.u_min, p.u_max = u0, u1
                p.v_min, p.v_max = v0, v1
                if props.image is not None:
                    _apply_patches_to_image(context, props)
                self.report(
                    {'INFO'},
                    f"Drew UV patch '{p.name}': U[{u0:.3f}..{u1:.3f}] V[{v0:.3f}..{v1:.3f}].",
                )
            return {'FINISHED'}

        return {'RUNNING_MODAL'}


# ============================================================================
# N-Panel UI
# ============================================================================

def draw_volpaint_ui(layout, context):
    props = context.scene.arantools_volpaint
    target = _resolve_target_mesh(context, props)

    col = layout.column(align=True)
    col.prop(props, "target_mesh", text="Target")
    if props.target_mesh is None and target is not None:
        hint = col.row()
        hint.enabled = False
        hint.label(text=f"Using active: {target.name}", icon='MESH_DATA')

    trow = col.row(align=True)
    trow.prop(props, "image", text="Texture")
    trow.operator("arantools.volpaint_new_image", text="", icon='ADD')
    if target is not None and target.data.uv_layers:
        col.prop_search(props, "uv_map", target.data, "uv_layers", text="UV Map")
    else:
        col.prop(props, "uv_map", text="UV Map")

    if target is not None and len(target.data.materials) > 1:
        col.prop_search(props, "material_name", target.data, "materials", text="Mat")

    col.separator(factor=0.5)
    col.prop(props, "paint_mode", expand=True)
    col.prop(props, "smoothness", slider=True)
    srow = col.row(align=True)
    srow.prop(props, "surface_aware", text="Surface Aware")
    if props.surface_aware:
        srow.prop(props, "respect_uv_seams", text="UV Seams")
    col.prop(props, "clear_image")
    if props.clear_image:
        if props.paint_mode == 'MASK':
            col.prop(props, "base_value", slider=True)
        else:
            col.prop(props, "base_color", text="Base")
    col.prop(props, "margin")

    # ── Volume Objects List ───────────────────────────────────────────────
    col.separator(factor=0.5)
    vbox = layout.box()
    vcol = vbox.column(align=True)
    hdr = vcol.row(align=True)
    hdr.label(text=f"Volume Objects ({len(props.volumes)})", icon='CUBE')
    hdr.operator("arantools.volpaint_add_selected", text="+ Selected", icon='RESTRICT_SELECT_OFF')
    hdr.operator("arantools.volpaint_add_slot", text="", icon='ADD')

    if not props.volumes:
        vcol.label(text="Select cubes/meshes and click + Selected.", icon='INFO')
    else:
        for i, item in enumerate(props.volumes):
            row = vcol.row(align=True)
            row.prop(item, "enabled", text="")
            row.prop(item, "obj", text="")
            val_sub = row.row(align=True)
            val_sub.scale_x = 0.65
            if props.paint_mode == 'MASK':
                val_sub.prop(item, "value", text="", slider=True)
            else:
                val_sub.prop(item, "color", text="")
            if len(props.volumes) > 1:
                uop = row.operator("arantools.volpaint_move_slot", text="", icon='TRIA_UP', emboss=False)
                uop.index = i
                uop.direction = -1
                dop = row.operator("arantools.volpaint_move_slot", text="", icon='TRIA_DOWN', emboss=False)
                dop.index = i
                dop.direction = 1
            xop = row.operator("arantools.volpaint_remove_slot", text="", icon='X', emboss=False)
            xop.index = i

    # ── Artificial / Unmapped UV Patches (Empty UV Space) ─────────────────
    col.separator(factor=0.5)
    pbox = layout.box()
    pcol = pbox.column(align=True)
    phdr = pcol.row(align=True)
    phdr.label(text=f"Unmapped UV Patches ({len(props.patches)})", icon='UV')
    dop_new = phdr.operator("arantools.volpaint_draw_patch", text="Draw", icon='GREASEPENCIL')
    dop_new.index = -1
    fop_new = phdr.operator("arantools.volpaint_patch_from_mesh", text="", icon='MESH_DATA')
    fop_new.index = -1
    phdr.operator("arantools.volpaint_patch_add", text="", icon='ADD')

    if not props.patches:
        pcol.label(text="Click Draw to drag a box in the Image Editor.", icon='INFO')
    else:
        for pi, p in enumerate(props.patches):
            prow = pcol.row(align=True)
            prow.prop(
                p, "expanded", text="",
                icon='TRIA_DOWN' if p.expanded else 'TRIA_RIGHT',
                emboss=False,
            )
            prow.prop(p, "enabled", text="")
            prow.prop(p, "name", text="")
            csub = prow.row(align=True)
            csub.scale_x = 0.45
            csub.prop(p, "color", text="")
            dop = prow.operator("arantools.volpaint_draw_patch", text="", icon='GREASEPENCIL')
            dop.index = pi
            xop = prow.operator("arantools.volpaint_patch_remove", text="", icon='X', emboss=False)
            xop.index = pi

            if p.expanded:
                sub = pcol.box().column(align=True)
                urow = sub.row(align=True)
                urow.prop(p, "u_min", text="U0")
                urow.prop(p, "u_max", text="U1")
                vrow = sub.row(align=True)
                vrow.prop(p, "v_min", text="V0")
                vrow.prop(p, "v_max", text="V1")
                frow = sub.row(align=True)
                frow.prop(p, "fill_mode", text="")
                if p.fill_mode != 'SOLID':
                    crow = sub.row(align=True)
                    crow.prop(p, "color", text="Start")
                    crow.prop(p, "color_b", text="End")
                    if p.fill_mode == 'GRADIENT':
                        sub.prop(p, "grad_angle", text="Direction (°)")
                    grow = sub.row(align=True)
                    grow.prop(p, "grad_position", text="Position", slider=True)
                    grow.prop(p, "grad_smoothness", text="Smooth", slider=True)
                srow = sub.row(align=True)
                srow.prop(p, "feather", text="Edge Feather", slider=True)
                srow.prop(p, "empty_only", text="Empty Only")
                fop = sub.operator("arantools.volpaint_patch_from_mesh", text="Snap to Active Mesh UV", icon='UV_SYNC_SELECT')
                fop.index = pi

        pcol.separator(factor=0.3)
        prow_run = pcol.row()
        prow_run.enabled = (props.image is not None)
        prow_run.operator("arantools.volpaint_paint_patches", text="Paint UV Patches Now", icon='BRUSH_DATA')

    col.separator(factor=0.5)
    run = layout.row()
    run.scale_y = 1.4
    run.enabled = (target is not None and props.image is not None and len(props.volumes) > 0)
    run.operator("arantools.volpaint_bake", text="Bake Volume Paint", icon='MOD_DATA_TRANSFER')


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_VolumePaintItem,
    ARANTOOLS_PG_VolumePaintPatch,
    ARANTOOLS_PG_VolumePaintSettings,
    ARANTOOLS_OT_volpaint_new_image,
    ARANTOOLS_OT_volpaint_add_selected,
    ARANTOOLS_OT_volpaint_add_slot,
    ARANTOOLS_OT_volpaint_remove_slot,
    ARANTOOLS_OT_volpaint_move_slot,
    ARANTOOLS_OT_volpaint_bake,
    ARANTOOLS_OT_volpaint_patch_add,
    ARANTOOLS_OT_volpaint_patch_remove,
    ARANTOOLS_OT_volpaint_patch_from_mesh,
    ARANTOOLS_OT_volpaint_paint_patches,
    ARANTOOLS_OT_volpaint_draw_patch,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_volpaint = PointerProperty(
        type=ARANTOOLS_PG_VolumePaintSettings
    )


def unregister():
    _POS_CACHE.clear()
    if hasattr(bpy.types.Scene, "arantools_volpaint"):
        try:
            del bpy.types.Scene.arantools_volpaint
        except Exception:
            pass
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
