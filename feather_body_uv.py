"""
AranTools — Body UV Transfer (Feather Objects & Any Regular Mesh)
=================================================================
Transfers a body mesh's UV map onto a second UV channel (e.g. ``BodyUV``) on
feather/fur/card meshes so textures painted on the body can be sampled directly
by the feather shader while keeping ``UVMap`` (UV0), geometry, and vertex
weights 100% untouched.

Works both:
  * Standalone on ANY selected mesh (keeps exact geometry, weights, and UV0).
  * Automatically on live Feather Objects (Body UV sub-tab, auto-rebuilds on
    feather regeneration when Live is on).
"""

import bpy
import bmesh
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty
from bpy.types import Operator, PropertyGroup
from mathutils.bvhtree import BVHTree

from . import feather_cards as fc
from . import feather_rig as fr


_SOURCE_CACHE = {}  # {key: (verts, tv, tri_uvs, bvh)}


# ============================================================================
# Source Body Mesh & BVH Projection
# ============================================================================

def _source_object(guide_obj):
    bu = guide_obj.arantools_feather_body_uv
    src = (
        bu.source
        or guide_obj.arantools_feather_rig.body
        or guide_obj.arantools_feather.surface_object
    )
    return src if src is not None and src.type == 'MESH' and len(src.data.polygons) else None


def _source_uv_layer(mesh, preferred_name=""):
    if preferred_name and preferred_name in mesh.uv_layers:
        return mesh.uv_layers[preferred_name]
    if mesh.uv_layers.active is not None:
        return mesh.uv_layers.active
    if len(mesh.uv_layers) > 0:
        return mesh.uv_layers[0]
    return None


def _source_data(src, source_uv_name=""):
    """Rest-pose (undeformed) surface of the body mesh in world space + per-triangle UVs."""
    me = src.data
    uv_layer = _source_uv_layer(me, source_uv_name)
    if uv_layer is None:
        return None

    key = (
        src.name,
        me.name,
        uv_layer.name,
        len(me.vertices),
        len(me.loops),
        tuple(round(x, 5) for row in src.matrix_world for x in row),
    )
    hit = _SOURCE_CACHE.get(key)
    if hit is not None:
        return hit

    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    mw = np.array(src.matrix_world)
    verts = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]

    me.calc_loop_triangles()
    n_tris = len(me.loop_triangles)
    tv = np.empty(n_tris * 3, dtype=np.int64)
    tl = np.empty(n_tris * 3, dtype=np.int64)
    me.loop_triangles.foreach_get("vertices", tv)
    me.loop_triangles.foreach_get("loops", tl)
    tv = tv.reshape(-1, 3)
    tl = tl.reshape(-1, 3)

    n_loops = len(me.loops)
    loop_uvs = np.empty(n_loops * 2, dtype=np.float64)
    uv_layer.data.foreach_get("uv", loop_uvs)
    loop_uvs = loop_uvs.reshape(-1, 2)
    tri_uvs = loop_uvs[tl]  # (T, 3, 2) — preserves UV seams cleanly

    bvh = BVHTree.FromPolygons(verts.tolist(), tv.tolist())
    data = (verts, tv, tri_uvs, bvh)
    _SOURCE_CACHE.clear()
    _SOURCE_CACHE[key] = data
    return data


def _project_uvs(source, points):
    """Project world-space `points` (N, 3) onto `source` and return interpolated UVs (N, 2)."""
    verts, tv, tri_uvs, bvh = source
    n = len(points)
    if n == 0:
        return np.zeros((0, 2), dtype=np.float64)

    tri = np.zeros(n, dtype=np.int64)
    loc = np.array(points, dtype=np.float64, copy=True)
    for i, p in enumerate(points.tolist()):
        hit_loc, _nrm, ti, _dist = bvh.find_nearest(p)
        if ti is not None:
            tri[i] = ti
            loc[i] = hit_loc

    a = verts[tv[tri, 0]]
    b = verts[tv[tri, 1]]
    c = verts[tv[tri, 2]]
    e1, e2, q = b - a, c - a, loc - a
    d00 = (e1 * e1).sum(1)
    d01 = (e1 * e2).sum(1)
    d11 = (e2 * e2).sum(1)
    d20 = (q * e1).sum(1)
    d21 = (q * e2).sum(1)
    den = d00 * d11 - d01 * d01
    den = np.where(np.abs(den) > 1e-24, den, 1.0)
    bv = (d11 * d20 - d01 * d21) / den
    bw = (d00 * d21 - d01 * d20) / den
    bary = np.clip(np.stack([1.0 - bv - bw, bv, bw], axis=1), 0.0, 1.0)
    bary /= np.maximum(bary.sum(1, keepdims=True), 1e-12)

    uvs = (
        tri_uvs[tri, 0] * bary[:, 0:1]
        + tri_uvs[tri, 1] * bary[:, 1:2]
        + tri_uvs[tri, 2] * bary[:, 2:3]
    )
    return uvs


def _write_vertex_uvs_to_mesh(mesh, uv_name, vert_uvs):
    """Write per-vertex UVs (N, 2) onto `uv_name` without disturbing UV0."""
    target_name = uv_name.strip() or "BodyUV"
    prev_active_name = mesh.uv_layers.active.name if mesh.uv_layers.active else None

    uv_layer = mesh.uv_layers.get(target_name)
    if uv_layer is None:
        uv_layer = mesh.uv_layers.new(name=target_name)

    n_loops = len(mesh.loops)
    if n_loops > 0:
        lv = np.empty(n_loops, dtype=np.int64)
        mesh.loops.foreach_get("vertex_index", lv)
        flat = np.ascontiguousarray(vert_uvs[lv], dtype=np.float32).ravel()
        uv_layer.data.foreach_set("uv", flat)

    if prev_active_name and prev_active_name in mesh.uv_layers:
        mesh.uv_layers.active = mesh.uv_layers[prev_active_name]

    mesh.update()
    return uv_layer.name


# ============================================================================
# Core Transfer — Feather Guide & Standalone Mesh
# ============================================================================

def apply_body_uv(guide_obj):
    """Build or update the Body UV layer on `guide_obj`'s generated feather mesh."""
    bu = guide_obj.arantools_feather_body_uv
    out_obj = guide_obj.arantools_feather.output_object
    if out_obj is None or out_obj.data is None or len(out_obj.data.vertices) == 0:
        return "This Feather Object has no generated feathers yet."

    src = _source_object(guide_obj)
    if src is None:
        return "Pick a Body Mesh first."

    source = _source_data(src, bu.source_uv)
    if source is None:
        return f"Body mesh '{src.name}' has no UV map."

    me = out_obj.data
    layout = fr._generated_layout(guide_obj, out_obj)
    if layout is None:
        return "Generated mesh is out of date — regenerate the feathers."

    pts, vt, cards, _gen_id = layout
    vt = fc.base_oriented_t(guide_obj, pts, vt, cards)
    n_verts = len(pts)

    if bu.mode == 'ROOT':
        roots = np.empty((len(cards), 3), dtype=np.float64)
        for idx, ((_c_idx, v0, v1, *_), _mirrored) in enumerate(cards):
            t_slice = vt[v0:v1]
            p_slice = pts[v0:v1]
            mask = t_slice <= t_slice.min() + 0.05
            roots[idx] = p_slice[mask].mean(0) if mask.any() else p_slice[0]

        root_uvs = _project_uvs(source, roots)
        vert_uvs = np.zeros((n_verts, 2), dtype=np.float64)
        for idx, ((_c_idx, v0, v1, *_), _mirrored) in enumerate(cards):
            vert_uvs[v0:v1] = root_uvs[idx]
    else:
        vert_uvs = _project_uvs(source, pts)

        if bu.seam_guard:
            roots = np.empty((len(cards), 3), dtype=np.float64)
            for idx, ((_c_idx, v0, v1, *_), _mirrored) in enumerate(cards):
                t_slice = vt[v0:v1]
                p_slice = pts[v0:v1]
                mask = t_slice <= t_slice.min() + 0.05
                roots[idx] = p_slice[mask].mean(0) if mask.any() else p_slice[0]
            root_uvs = _project_uvs(source, roots)
            thresh_sq = float(bu.seam_threshold) ** 2
            for idx, ((_c_idx, v0, v1, *_), _mirrored) in enumerate(cards):
                diff = vert_uvs[v0:v1] - root_uvs[idx]
                jumped = (diff[:, 0] ** 2 + diff[:, 1] ** 2) > thresh_sq
                if jumped.any():
                    vert_uvs[v0:v1][jumped] = root_uvs[idx]

    written_name = _write_vertex_uvs_to_mesh(me, bu.target_uv, vert_uvs)
    mode_lbl = "per-feather root" if bu.mode == 'ROOT' else "projected"
    return f"Body UV '{written_name}': {len(cards)} feather(s) ({mode_lbl}) from '{src.name}'."


def apply_body_uv_standalone(target_obj, body_obj, source_uv="", target_uv="BodyUV",
                             mode='ROOT', seam_guard=True, seam_threshold=0.18):
    """Transfer Body UV onto any regular (baked/weighted/joined) feather mesh."""
    if target_obj is None or target_obj.type != 'MESH' or len(target_obj.data.vertices) == 0:
        return "Select a target mesh with vertices."
    if body_obj is None or body_obj.type != 'MESH' or len(body_obj.data.polygons) == 0:
        return "Pick a valid Body Mesh."

    source = _source_data(body_obj, source_uv)
    if source is None:
        return f"Body mesh '{body_obj.name}' has no UV map."

    me = target_obj.data
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    mw = np.array(target_obj.matrix_world)
    pts = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]

    if mode in {'ROOT', 'CENTER', 'UV_BASE'} or seam_guard:
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.verts.ensure_lookup_table()
        visited = [False] * n
        islands = []
        for v in bm.verts:
            if visited[v.index]:
                continue
            stack = [v]
            visited[v.index] = True
            island = []
            while stack:
                cur = stack.pop()
                island.append(cur.index)
                for e in cur.link_edges:
                    nb = e.other_vert(cur)
                    if not visited[nb.index]:
                        visited[nb.index] = True
                        stack.append(nb)
            islands.append(island)
        bm.free()

        bvh = source[3]
        roots = np.empty((len(islands), 3), dtype=np.float64)

        if mode == 'CENTER':
            for idx, island in enumerate(islands):
                roots[idx] = pts[island].mean(axis=0)
        elif mode == 'UV_BASE':
            # Use UV0's V coordinate to locate the true feather base, auto-detecting
            # whether low-V or high-V sits closer to the body mesh.
            uv0 = me.uv_layers.get("UVMap") or me.uv_layers.active
            if uv0 is not None and len(me.loops) > 0:
                n_loops = len(me.loops)
                lv = np.empty(n_loops, dtype=np.int64)
                me.loops.foreach_get("vertex_index", lv)
                lu = np.empty(n_loops * 2, dtype=np.float64)
                uv0.data.foreach_get("uv", lu)
                lu = lu.reshape(-1, 2)
                v_sum = np.zeros(n, dtype=np.float64)
                v_cnt = np.zeros(n, dtype=np.int64)
                np.add.at(v_sum, lv, lu[:, 1])
                np.add.at(v_cnt, lv, 1)
                vert_v = v_sum / np.maximum(v_cnt, 1)

                low_pts = np.empty((len(islands), 3), dtype=np.float64)
                high_pts = np.empty((len(islands), 3), dtype=np.float64)
                for idx, island in enumerate(islands):
                    arr = np.array(island, dtype=np.int64)
                    vv = vert_v[arr]
                    vmin, vmax = float(vv.min()), float(vv.max())
                    span = max(vmax - vmin, 1e-6)
                    low_m = vv <= vmin + span * 0.12
                    high_m = vv >= vmax - span * 0.12
                    low_pts[idx] = pts[arr[low_m]].mean(axis=0) if low_m.any() else pts[arr[0]]
                    high_pts[idx] = pts[arr[high_m]].mean(axis=0) if high_m.any() else pts[arr[-1]]

                # Auto-detect which UV end is the real root (closer to body surface)
                sample_n = min(len(islands), 200)
                step = max(1, len(islands) // sample_n)
                d_low, d_high = 0.0, 0.0
                for idx in range(0, len(islands), step):
                    dl = bvh.find_nearest(low_pts[idx].tolist())[3]
                    dh = bvh.find_nearest(high_pts[idx].tolist())[3]
                    if dl is not None:
                        d_low += dl
                    if dh is not None:
                        d_high += dh
                roots = low_pts if d_low <= d_high else high_pts
            else:
                for idx, island in enumerate(islands):
                    roots[idx] = pts[island].mean(axis=0)
        else:
            # 'ROOT' (and seam-guard anchor for 'PROJECTED'): closest vertex to body
            for idx, island in enumerate(islands):
                best_dist = float("inf")
                best_pt = pts[island[0]]
                for vi in island:
                    p = pts[vi]
                    _loc, _nrm, _ti, dist = bvh.find_nearest(p.tolist())
                    if dist is not None and dist < best_dist:
                        best_dist = dist
                        best_pt = p
                roots[idx] = best_pt

        root_uvs = _project_uvs(source, roots)

        if mode in {'ROOT', 'CENTER', 'UV_BASE'}:
            vert_uvs = np.zeros((n, 2), dtype=np.float64)
            for idx, island in enumerate(islands):
                vert_uvs[island] = root_uvs[idx]
        else:
            vert_uvs = _project_uvs(source, pts)
            thresh_sq = float(seam_threshold) ** 2
            for idx, island in enumerate(islands):
                arr = np.array(island, dtype=np.int64)
                diff = vert_uvs[arr] - root_uvs[idx]
                jumped = (diff[:, 0] ** 2 + diff[:, 1] ** 2) > thresh_sq
                if jumped.any():
                    vert_uvs[arr[jumped]] = root_uvs[idx]
    else:
        vert_uvs = _project_uvs(source, pts)

    written_name = _write_vertex_uvs_to_mesh(me, target_uv, vert_uvs)
    return f"Body UV '{written_name}' written to '{target_obj.name}' from '{body_obj.name}'."


def reapply_after_regenerate(guide_obj):
    """Called by feather_cards.py after a full rebuild (which wipes extra UV layers)."""
    bu = getattr(guide_obj, "arantools_feather_body_uv", None)
    if bu is None or not bu.enabled or not bu.live:
        return
    if _source_object(guide_obj) is None:
        return
    try:
        apply_body_uv(guide_obj)
    except Exception as exc:
        print(f"[AranTools] Feather Body UV warning: {exc}")


# ============================================================================
# Settings — Feather Object & Standalone Tool
# ============================================================================

def _poll_mesh(self, obj):
    fprops = getattr(obj, "arantools_feather", None)
    return obj is not None and obj.type == 'MESH' and not (
        fprops and (fprops.is_feather_guide or fprops.is_feather_output)
    )


def _setting_changed(self, context):
    _SOURCE_CACHE.clear()
    owner = self.id_data
    if isinstance(owner, bpy.types.Object) and self.enabled and self.live:
        try:
            apply_body_uv(owner)
        except Exception:
            pass


class ARANTOOLS_PG_FeatherBodyUV(PropertyGroup):
    enabled: BoolProperty(
        name="Enable Body UV",
        default=False,
        update=_setting_changed,
        description="Write a second UV layer on the generated feathers sampled from the Body Mesh",
    )
    source: PointerProperty(
        name="Body Mesh",
        type=bpy.types.Object,
        poll=_poll_mesh,
        update=_setting_changed,
        description="Body mesh whose UV map the feathers sample (empty = uses Rig tab's Body Mesh or Surface Object)",
    )
    source_uv: StringProperty(
        name="Body UV Layer",
        default="",
        update=_setting_changed,
        description="UV layer on the Body Mesh to sample (leave blank to use its active UV layer)",
    )
    target_uv: StringProperty(
        name="Feather UV Layer",
        default="BodyUV",
        update=_setting_changed,
        description="Name of the second UV layer written onto the generated feathers (UVMap stays untouched as UV0)",
    )
    mode: EnumProperty(
        name="Mapping",
        items=[
            ('ROOT', "Per-Feather Root",
             "Each feather gets a single UV coordinate from the body spot where its root sits "
             "(clean color per feather, zero seam stretching)"),
            ('PROJECTED', "Project onto Body",
             "Every vertex of each feather projects onto the body mesh so painted markings flow "
             "continuously across feathers"),
        ],
        default='ROOT',
        update=_setting_changed,
    )
    seam_guard: BoolProperty(
        name="Seam Guard",
        default=True,
        update=_setting_changed,
        description="In Project mode, keep vertices that cross a body UV seam anchored to the feather's root UV",
    )
    seam_threshold: FloatProperty(
        name="Seam Threshold",
        default=0.18,
        min=0.01,
        max=1.0,
        subtype='FACTOR',
        update=_setting_changed,
        description="Max UV distance from a feather's root before Seam Guard snaps a vertex back to the root UV",
    )
    live: BoolProperty(
        name="Live",
        default=True,
        description="Update Body UV immediately when settings change and whenever feathers regenerate",
    )


class ARANTOOLS_PG_BodyUVTool(PropertyGroup):
    body_mesh: PointerProperty(
        name="Body Mesh",
        type=bpy.types.Object,
        poll=lambda self, obj: obj is not None and obj.type == 'MESH',
        description="Body mesh whose UV map will be sampled onto the selected target mesh(es)",
    )
    source_uv: StringProperty(
        name="Body UV Layer",
        default="",
        description="UV layer on the Body Mesh to sample (leave blank to use its active UV layer)",
    )
    target_uv: StringProperty(
        name="Target UV Layer",
        default="BodyUV",
        description="Name of the UV layer created/updated on each selected mesh (existing UV0, weights, and geometry stay untouched)",
    )
    mode: EnumProperty(
        name="Placement",
        items=[
            ('ROOT', "Closest Point (Root)",
             "Each feather gets 1 UV from the single vertex closest to the body mesh"),
            ('CENTER', "Feather Middle (Center)",
             "Each feather gets 1 UV from its 3D center projected onto the body mesh (matches visible silhouette)"),
            ('UV_BASE', "UV Base (True Root)",
             "Each feather gets 1 UV from its UVMap base vertices (auto-detects root end, never fooled by dipping tips)"),
            ('PROJECTED', "Per-Vertex (Projected)",
             "Every vertex projects onto the nearest point on the body so gradients flow smoothly across each feather"),
        ],
        default='CENTER',
    )
    seam_guard: BoolProperty(
        name="Seam Guard",
        default=True,
        description="In Project mode, keep vertices that cross a body UV seam anchored to their island's root UV",
    )
    seam_threshold: FloatProperty(
        name="Seam Threshold",
        default=0.18,
        min=0.01,
        max=1.0,
        subtype='FACTOR',
        description="Max UV distance from an island's root before Seam Guard snaps a vertex back to the root UV",
    )


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_feather_body_uv_apply(Operator):
    bl_idname = "arantools.feather_body_uv_apply"
    bl_label = "Update Body UV"
    bl_description = "Rebuild the feathers' Body UV layer from the Body Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return fc.get_feather_guide_from_context(context) is not None

    def execute(self, context):
        _SOURCE_CACHE.clear()
        guide_obj = fc.get_feather_guide_from_context(context)
        guide_obj.arantools_feather_body_uv.enabled = True
        msg = apply_body_uv(guide_obj)
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_body_uv_transfer_selected(Operator):
    bl_idname = "arantools.body_uv_transfer_selected"
    bl_label = "Transfer Body UV"
    bl_description = (
        "Write a Body UV layer onto all selected mesh(es) by sampling the Body Mesh's UV "
        "(keeps exact geometry, vertex weights, and existing UV layers untouched)"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_body_uv
        body = props.body_mesh
        if body is None or body.type != 'MESH':
            self.report({'ERROR'}, "Pick a Body Mesh first.")
            return {'CANCELLED'}

        targets = [o for o in context.selected_objects if o.type == 'MESH' and o != body]
        if not targets:
            self.report({'ERROR'}, "Select one or more feather/target meshes.")
            return {'CANCELLED'}

        _SOURCE_CACHE.clear()
        uv_name = props.target_uv.strip() or "BodyUV"
        last_msg = ""
        for obj in targets:
            last_msg = apply_body_uv_standalone(
                obj,
                body,
                source_uv=props.source_uv,
                target_uv=uv_name,
                mode=props.mode,
                seam_guard=props.seam_guard,
                seam_threshold=props.seam_threshold,
            )

        if len(targets) == 1:
            self.report({'INFO'}, last_msg)
        else:
            self.report(
                {'INFO'},
                f"Transferred '{uv_name}' onto {len(targets)} mesh(es) from '{body.name}'.",
            )
        return {'FINISHED'}


# ============================================================================
# UI — Feather Object Sub-Tab & Standalone N-Panel Tool
# ============================================================================

def draw_body_uv_ui(layout, context, guide_obj):
    bu = guide_obj.arantools_feather_body_uv

    box = layout.box()
    col = box.column(align=True)
    col.label(text="Body UV Source", icon='UV')
    col.prop(bu, "source", text="Body Mesh")
    if bu.source is None:
        src = _source_object(guide_obj)
        hint = col.row()
        hint.enabled = False
        hint.label(text=f"Using '{src.name}'" if src else "Pick a Body Mesh (or set Rig/Surface Body)")

    src = _source_object(guide_obj)
    if src is not None and len(src.data.uv_layers) > 1:
        col.prop_search(bu, "source_uv", src.data, "uv_layers", text="Body UV")
    col.prop(bu, "target_uv", text="Feather UV")

    col.separator(factor=0.5)
    col.label(text="Placement:", icon='SNAP_FACE')
    col.prop(bu, "mode", expand=True)
    if bu.mode == 'PROJECTED':
        col.prop(bu, "seam_guard")
        if bu.seam_guard:
            col.prop(bu, "seam_threshold", slider=True)

    col.separator(factor=0.5)
    row = col.row(align=True)
    row.scale_y = 1.3
    row.operator("arantools.feather_body_uv_apply", text="Update Body UV", icon='FILE_REFRESH')
    row.prop(bu, "live", text="Live", toggle=True, icon='AUTO')

    out_obj = guide_obj.arantools_feather.output_object
    if out_obj is not None and out_obj.data is not None:
        uv_name = bu.target_uv.strip() or "BodyUV"
        has_uv = uv_name in out_obj.data.uv_layers
        status = col.row()
        status.enabled = False
        if has_uv:
            status.label(text=f"UV layer '{uv_name}' active on '{out_obj.name}'", icon='CHECKMARK')
        else:
            status.label(text=f"Click Update Body UV to create '{uv_name}'", icon='INFO')


def draw_standalone_body_uv_ui(layout, context):
    props = context.scene.arantools_body_uv
    body = props.body_mesh
    targets = [o for o in context.selected_objects if o.type == 'MESH' and o != body]
    sample_target = (
        context.active_object
        if context.active_object in targets
        else (targets[0] if targets else None)
    )

    col = layout.column(align=True)
    col.prop(props, "body_mesh", text="Body Mesh")
    if body is not None and body.data is not None and len(body.data.uv_layers) > 1:
        col.prop_search(props, "source_uv", body.data, "uv_layers", text="Body UV")

    if sample_target is not None and sample_target.data is not None and len(sample_target.data.uv_layers) > 0:
        col.prop_search(props, "target_uv", sample_target.data, "uv_layers", text="Target UV")
    else:
        col.prop(props, "target_uv", text="Target UV")

    col.separator(factor=0.5)
    col.label(text="Placement:", icon='SNAP_FACE')
    col.prop(props, "mode", expand=True)
    if props.mode == 'PROJECTED':
        col.prop(props, "seam_guard")
        if props.seam_guard:
            col.prop(props, "seam_threshold", slider=True)

    col.separator(factor=0.5)
    run = col.row()
    run.scale_y = 1.4
    run.enabled = (body is not None and len(targets) > 0)
    run.operator("arantools.body_uv_transfer_selected", text="Transfer Body UV", icon='UV')

    if body is None:
        col.label(text="Pick the bird/character Body Mesh above.", icon='INFO')
    elif not targets:
        col.label(text="Select the feather mesh(es) to receive Body UV.", icon='INFO')
    else:
        col.label(text=f"{len(targets)} mesh(es)  ←  {body.name}", icon='CHECKMARK')
    hint = col.row()
    hint.enabled = False
    hint.label(text="Keeps mesh, weights & UV0 untouched.", icon='LOCKED')


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_FeatherBodyUV,
    ARANTOOLS_PG_BodyUVTool,
    ARANTOOLS_OT_feather_body_uv_apply,
    ARANTOOLS_OT_body_uv_transfer_selected,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.arantools_feather_body_uv = PointerProperty(type=ARANTOOLS_PG_FeatherBodyUV)
    bpy.types.Scene.arantools_body_uv = PointerProperty(type=ARANTOOLS_PG_BodyUVTool)


def unregister():
    _SOURCE_CACHE.clear()
    if hasattr(bpy.types.Object, "arantools_feather_body_uv"):
        del bpy.types.Object.arantools_feather_body_uv
    if hasattr(bpy.types.Scene, "arantools_body_uv"):
        del bpy.types.Scene.arantools_body_uv
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
