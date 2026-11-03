"""Data Bake — bake authored data into mesh attributes.

Vertex Color Flow
-----------------
Draw a Curve object (any number of splines) over a mesh to describe a flow.
The bake finds, for every vertex, the closest point on each spline, blends
the spline tangents by inverse distance, projects the result onto the
surface, smooths it across the mesh, and writes it into a color attribute:

  Object space   RGB = local direction * 0.5 + 0.5       (A = mask)
  Tangent space  RG  = (dot T, dot B) * 0.5 + 0.5, B=0.5 (A = mask)

The debug overlay draws moving arrows decoded from the COLOR ATTRIBUTE, not
from the curve, so it also shows hand-painted fixes and exactly what the
shader will read. The encoding used is stored on the mesh as
mesh["arantools_flow"] so the overlay can decode it.
"""

import math
import time

import bpy
import bmesh
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, PointerProperty,
                       StringProperty)
from bpy.types import Operator, PropertyGroup
from gpu_extras.batch import batch_for_shader
from mathutils import Vector, geometry
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

_META_KEY = "arantools_flow"
_DRAW_NS_KEY = "arantools_flow_draw_handler"
_DEPS_NS_KEY = "arantools_flow_depsgraph_handler"

# object name -> decoded data for the overlay (local space)
_flow_cache = {}
_alpha_cache = {}


# ============================================================================
# Settings
# ============================================================================

def _debug_toggled(self, context):
    _flow_cache.clear()
    _alpha_cache.clear()
    if self.show_debug and not bpy.app.timers.is_registered(_redraw_timer):
        bpy.app.timers.register(_redraw_timer)
    _tag_view3d_redraw()


def _debug_changed(self, context):
    _flow_cache.clear()
    _alpha_cache.clear()
    _tag_view3d_redraw()


def _poll_curve(self, obj):
    return obj.type == 'CURVE'


def _poll_mesh(self, obj):
    return obj.type == 'MESH'


class ARANTOOLS_PG_FlowMesh(PropertyGroup):
    obj: PointerProperty(
        name="Mesh", type=bpy.types.Object, poll=_poll_mesh,
        description="Mesh that receives the flow")
    enabled: BoolProperty(
        name="Bake", default=True,
        description="Include this mesh when baking")


class ARANTOOLS_PG_VColFlow(PropertyGroup):
    # ── Inputs ────────────────────────────────────────────────────────────
    curve: PointerProperty(
        name="Flow Curve", type=bpy.types.Object, poll=_poll_curve,
        description="Curve whose lines (splines) define the flow")
    meshes: bpy.props.CollectionProperty(type=ARANTOOLS_PG_FlowMesh)
    mesh_index: IntProperty(default=0)

    # ── Bake ──────────────────────────────────────────────────────────────
    attribute: StringProperty(
        name="Attribute",
        description="Color attribute (vertex color) the flow is written to. "
                    "Stored as a per-vertex Byte Color and kept as the FIRST color "
                    "attribute, so an ARP export with its default (sRGB) Vertex "
                    "Colors setting gives Unreal exactly these values",
        default="Flow")
    space: EnumProperty(
        name="Space",
        description="How the direction is encoded in the color",
        items=[
            ('WISP',    "Unreal Wisp Shader", "Encoded for BS_Wisp_Body_Mat_Base / BS_Wisp_FlowMap "
                                              "with 'sRGB Vertex Colors' on: the shader's axis swap "
                                              "and sRGB decode are pre-applied, so the flow and "
                                              "alpha arrive in Unreal exactly as baked"),
            ('OBJECT',  "Object",  "RGB = direction in the mesh's local space (x0.5 + 0.5)"),
            ('TANGENT', "Tangent", "RG = direction along the UV tangent / bitangent (x0.5 + 0.5), "
                                   "like a flow map. Needs a UV map"),
        ],
        default='WISP')
    uv_map: StringProperty(
        name="UV Map",
        description="UV map that defines the tangent frame. Empty = the active UV map",
        default="")
    reverse: BoolProperty(
        name="Reverse",
        description="Flip the flow, as if every spline was drawn the other way",
        default=False)
    sample_spacing: FloatProperty(
        name="Sample Spacing",
        description="Distance between samples taken along the curve. "
                    "0 = automatic (1/1000 of the mesh size)",
        default=0.0, min=0.0, subtype='DISTANCE', unit='LENGTH')
    curve_smooth: IntProperty(
        name="Curve Smoothing",
        description="Smoothing passes on the tangents along each spline before baking. "
                    "Rounds off kinks between straight segments",
        default=10, min=0)
    blend_lines: IntProperty(
        name="Blend Lines",
        description="How many of the closest splines each vertex blends between. "
                    "0 = all of them. 1 = only the closest one (hard borders)",
        default=3, min=0)
    blend_power: FloatProperty(
        name="Blend Power",
        description="Inverse-distance power. Higher = each spline dominates its "
                    "own neighborhood, lower = broader, softer blends",
        default=2.0, min=0.0)
    project: BoolProperty(
        name="Follow Surface",
        description="Remove the part of the direction that points out of the surface, "
                    "so the flow slides along the mesh",
        default=True)
    surface_smooth: IntProperty(
        name="Surface Smoothing",
        description="Smoothing passes of the baked direction across connected vertices",
        default=5, min=0)
    surface_smooth_strength: FloatProperty(
        name="Strength",
        description="How far each surface smoothing pass moves toward its neighbors' average",
        default=0.5, min=0.0, soft_max=1.0)
    mirror: BoolProperty(
        name="Mirror",
        description="Also bake the curve mirrored to the other side of the mesh, "
                    "and blend the two sides in the middle",
        default=False, update=_debug_changed)
    mirror_axis: EnumProperty(
        name="Axis",
        description="Mesh local axis the curve is mirrored across",
        items=[('X', "X", ""), ('Y', "Y", ""), ('Z', "Z", "")],
        default='X', update=_debug_changed)
    mirror_offset: FloatProperty(
        name="Center",
        description="Where the mirror plane sits along the axis, in the mesh's local "
                    "space. 0 = through the mesh origin",
        default=0.0, subtype='DISTANCE', unit='LENGTH', update=_debug_changed)
    mirror_blend: FloatProperty(
        name="Middle Blend",
        description="Width of the band around the mirror plane where the drawn side "
                    "and the mirrored side cross-fade. 0 = hard seam in the middle",
        default=0.1, min=0.0, subtype='DISTANCE', unit='LENGTH', update=_debug_changed)
    alpha_mode: EnumProperty(
        name="Alpha",
        description="What the alpha channel stores. Alpha is the mesh's opacity "
                    "and has nothing to do with the flow",
        items=[
            ('ONE',   "Solid",          "Alpha = 1 everywhere"),
            ('MESH',  "Opacity Mesh",   "Alpha = 1 inside the Opacity Mesh, 0 outside, "
                                        "with a smooth transition across its surface"),
            ('CURVE', "Curve Distance", "Alpha fades from 1 on the curve to 0 at the "
                                        "Mask Falloff distance"),
        ],
        default='ONE', update=_debug_changed)
    opacity_mesh: PointerProperty(
        name="Opacity Mesh", type=bpy.types.Object, poll=_poll_mesh,
        description="Closed (low-res) mesh: vertices inside it get alpha 1, "
                    "vertices outside get alpha 0", update=_debug_changed)
    alpha_smooth: FloatProperty(
        name="Smoothness",
        description="Width of the alpha transition, centered on the Opacity Mesh "
                    "surface: alpha is 1 at half this distance inside and 0 at half "
                    "this distance outside. 0 = hard edge",
        default=0.1, min=0.0, subtype='DISTANCE', unit='LENGTH')
    falloff: FloatProperty(
        name="Mask Falloff",
        description="Alpha fades from 1 on the curve to 0 at this distance from the "
                    "closest spline, as a strength mask. 0 = alpha is always 1",
        default=0.0, min=0.0, subtype='DISTANCE', unit='LENGTH')

    # ── Debug view ────────────────────────────────────────────────────────
    show_debug: BoolProperty(
        name="Show Flow",
        description="Draw moving arrows decoded from the flow color attribute "
                    "on every visible mesh that has one",
        default=False, update=_debug_toggled)
    arrow_count: IntProperty(
        name="Arrows",
        description="Number of arrows drawn per mesh (vertices are picked evenly at random)",
        default=1500, min=1, update=_debug_changed)
    arrow_size: FloatProperty(
        name="Arrow Size",
        description="Arrow length. 0 = automatic (from the mesh size and arrow count)",
        default=0.0, min=0.0, subtype='DISTANCE', unit='LENGTH')
    arrow_speed: FloatProperty(
        name="Speed",
        description="Arrow travel cycles per second. 0 = frozen",
        default=0.6)
    arrow_width: FloatProperty(
        name="Line Width",
        description="Arrow line width in pixels",
        default=2.0, min=0.0)
    color_mode: EnumProperty(
        name="Color",
        items=[
            ('FLOW',  "Flow Color", "Arrows use the baked vertex color"),
            ('SOLID', "Solid",      "Arrows use one color"),
        ],
        default='FLOW')
    solid_color: FloatVectorProperty(
        name="Arrow Color", subtype='COLOR', size=3,
        default=(1.0, 0.85, 0.1), min=0.0, max=1.0)
    use_xray: BoolProperty(
        name="X-Ray",
        description="Draw arrows through the mesh",
        default=False)
    show_alpha: BoolProperty(
        name="Show Alpha",
        description="Paint the alpha decoded from the color attribute over the "
                    "meshes that have one",
        default=False, update=_debug_changed)
    alpha_view: EnumProperty(
        name="Alpha View",
        items=[
            ('TINT', "Tint Transparent", "Transparent areas (alpha 0) are tinted, "
                                         "opaque areas are left alone"),
            ('GRAY', "Grayscale",        "Alpha as gray: white = opaque, black = transparent"),
        ],
        default='TINT')
    alpha_color: FloatVectorProperty(
        name="Tint Color", subtype='COLOR', size=3,
        default=(1.0, 0.1, 0.6), min=0.0, max=1.0)
    alpha_strength: FloatProperty(
        name="Overlay Strength",
        description="Opacity of the alpha overlay",
        default=0.75, min=0.0, soft_max=1.0)


# ============================================================================
# Curve sampling
# ============================================================================

def _spline_points_world(spline, mw):
    """Polyline of one spline in world space, plus whether it is cyclic."""
    pts = []
    if spline.type == 'BEZIER':
        bps = spline.bezier_points
        n = len(bps)
        res = max(2, spline.resolution_u + 1)
        segs = n if spline.use_cyclic_u else n - 1
        for i in range(segs):
            a, b = bps[i], bps[(i + 1) % n]
            seg = geometry.interpolate_bezier(a.co, a.handle_right,
                                              b.handle_left, b.co, res)
            pts.extend(seg if i == 0 else seg[1:])
        if spline.use_cyclic_u and len(pts) > 1:
            pts.pop()  # last == first
    else:
        # POLY / NURBS: the control polygon (NURBS is approximated by it)
        pts = [p.co.xyz for p in spline.points]
    return [mw @ Vector(p) for p in pts], spline.use_cyclic_u


def _resample(points, cyclic, spacing):
    """Uniform arc-length resample. Returns (P (n,3), T (n,3)) or None."""
    P = np.array([p[:] for p in points], dtype=np.float64)
    if cyclic:
        P = np.vstack([P, P[:1]])
    if len(P) < 2:
        return None
    seg = np.linalg.norm(np.diff(P, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    total = s[-1]
    if total <= 1e-9:
        return None
    n = max(2, int(math.ceil(total / spacing)) + 1)
    u = np.linspace(0.0, total, n)
    R = np.column_stack([np.interp(u, s, P[:, k]) for k in range(3)])
    if cyclic:
        R = R[:-1]
        T = np.roll(R, -1, axis=0) - np.roll(R, 1, axis=0)
    else:
        T = np.gradient(R, axis=0)
    return R, T


def _smooth_along(T, cyclic, passes):
    for _ in range(passes):
        if cyclic:
            T = 0.25 * np.roll(T, 1, axis=0) + 0.5 * T + 0.25 * np.roll(T, -1, axis=0)
        else:
            Tp = np.vstack([T[:1], T[:-1]])
            Tn = np.vstack([T[1:], T[-1:]])
            T = 0.25 * Tp + 0.5 * T + 0.25 * Tn
    return T


# ── Unreal Wisp shader encoding ─────────────────────────────────────────────
# BS_Wisp_FlowMap ("sRGB Vertex Colors" on) decodes l = sRGBToLinear(color),
# then Velocity = (-(l.g - 0.5), -(l.r - 0.5), l.b - 0.5) in UE mesh-local space,
# and Flowmaps_3D moves the pattern along +Velocity. BS_Wisp_Body_Mat_Base also
# runs the alpha through sRGBToLinear before using it as opacity.
# UE local = (Blender x, -Blender y, Blender z) for an ARP/FBX export, so a
# Blender local direction d must give Velocity = (d.x, -d.y, d.z) * 0.5:
#   l.r = 0.5 + d.y/2   l.g = 0.5 - d.x/2   l.b = 0.5 + d.z/2
# and the stored color is linear_to_srgb(l), which the shader undoes exactly
# (the engine's sRGBToLinear is the standard IEC piecewise curve).

def _srgb_to_linear(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, np.power((c + 0.055) / 1.055, 2.4))


def _linear_to_srgb(l):
    l = np.clip(np.asarray(l, dtype=np.float64), 0.0, 1.0)
    return np.where(l <= 0.0031308, l * 12.92, 1.055 * np.power(l, 1.0 / 2.4) - 0.055)


def _wisp_encode_dir(d):
    l = np.column_stack([0.5 + d[:, 1] * 0.5, 0.5 - d[:, 0] * 0.5, 0.5 + d[:, 2] * 0.5])
    return _linear_to_srgb(l)


def _wisp_decode_dir(c):
    l = _srgb_to_linear(c[:, 0:3])
    return np.column_stack([(0.5 - l[:, 1]) * 2.0, (l[:, 0] - 0.5) * 2.0, (l[:, 2] - 0.5) * 2.0])


def _alpha_to_color(alpha, space):
    return _linear_to_srgb(alpha) if space == 'WISP' else alpha


def _alpha_from_color(a, space):
    return _srgb_to_linear(a) if space == 'WISP' else a


def _normalize(V):
    L = np.linalg.norm(V, axis=-1, keepdims=True)
    return V / np.maximum(L, 1e-12)


def _sample_curves(curves, spacing, smooth_passes, reverse):
    """[(P world (n,3), T world unit (n,3))] for every spline of every curve."""
    out = []
    for cu in curves:
        mw = cu.matrix_world
        for spline in cu.data.splines:
            pts, cyclic = _spline_points_world(spline, mw)
            r = _resample(pts, cyclic, spacing)
            if r is None:
                continue
            P, T = r
            T = _normalize(_smooth_along(_normalize(T), cyclic, smooth_passes))
            if reverse:
                T = -T
            out.append((P, T))
    return out


# ============================================================================
# Mesh helpers
# ============================================================================

def _mesh_arrays(mesh):
    n = len(mesh.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    mesh.vertices.foreach_get('co', co)
    nor = np.empty(n * 3, dtype=np.float64)
    mesh.vertex_normals.foreach_get('vector', nor)
    return co.reshape(n, 3), nor.reshape(n, 3)


def _tangent_frames(mesh, uv_name):
    """Per-vertex (T, B) in local space from the UV map, or None (no UVs)."""
    uv = mesh.uv_layers.get(uv_name) if uv_name else mesh.uv_layers.active
    if uv is None:
        return None
    # MikkTSpace needs tris/quads: work on a triangulated copy (same vertices)
    tmp = mesh.copy()
    try:
        if any(len(p.vertices) > 4 for p in tmp.polygons):
            bm = bmesh.new()
            bm.from_mesh(tmp)
            bmesh.ops.triangulate(bm, faces=bm.faces[:])
            bm.to_mesh(tmp)
            bm.free()
        tmp.calc_tangents(uvmap=uv.name)
        nl = len(tmp.loops)
        vi = np.empty(nl, dtype=np.int64)
        tmp.loops.foreach_get('vertex_index', vi)
        lt = np.empty(nl * 3, dtype=np.float64)
        tmp.loops.foreach_get('tangent', lt)
        sg = np.empty(nl, dtype=np.float64)
        tmp.loops.foreach_get('bitangent_sign', sg)
    finally:
        bpy.data.meshes.remove(tmp)
    nv = len(mesh.vertices)
    T = np.zeros((nv, 3))
    np.add.at(T, vi, lt.reshape(nl, 3))
    S = np.zeros(nv)
    np.add.at(S, vi, sg)
    _, N = _mesh_arrays(mesh)
    T = _normalize(T - N * np.sum(T * N, axis=1, keepdims=True))
    B = np.cross(N, T) * np.where(S < 0, -1.0, 1.0)[:, None]
    return T, B


# The flow is DATA, so it must reach the engine bit-exact. Unreal's FBX import
# (both the FBX SDK and the ufbx parser) stores the file value as bytes and the
# material's VertexColor reads those bytes raw, so the value in the FBX file is
# the value the shader sees. ARP exports with Vertex Colors = sRGB by default,
# which writes `color_srgb`. For a BYTE_COLOR attribute that is exactly the
# stored bytes, so the data goes through untouched with ARP's default settings.
# (A FLOAT_COLOR attribute would get a linear->sRGB curve applied instead.)
# Unreal also only imports the FIRST color layer, see _make_first().

def _color_prop(attr):
    """The per-element property whose value equals what the FBX file stores."""
    return 'color_srgb' if attr.data_type == 'BYTE_COLOR' else 'color'


def _read_colors(attr):
    col = np.empty(len(attr.data) * 4, dtype=np.float32)
    attr.data.foreach_get(_color_prop(attr), col)
    return col.reshape(-1, 4)


def _ensure_color_attr(mesh, name):
    attr = mesh.color_attributes.get(name)
    if attr is not None and (attr.domain != 'POINT' or attr.data_type != 'BYTE_COLOR'):
        mesh.color_attributes.remove(attr)
        attr = None
    if attr is None:
        attr = mesh.color_attributes.new(name, 'BYTE_COLOR', 'POINT')
    return attr


def _make_first(mesh, name):
    """Make `name` the first color attribute, since Unreal imports only the first
    FBX color layer. The attributes in front of it are re-created behind it with
    their data copied exactly. Returns the names that were moved."""
    names = [a.name for a in mesh.color_attributes]
    if not names or names[0] == name or name not in names:
        return []
    moved = []
    for other in names:
        if other == name:
            continue
        a = mesh.color_attributes[other]
        dtype, domain, prop = a.data_type, a.domain, _color_prop(a)
        data = np.empty(len(a.data) * 4, dtype=np.float32)
        a.data.foreach_get(prop, data)
        mesh.color_attributes.remove(a)
        b = mesh.color_attributes.new(other, dtype, domain)
        b.data.foreach_set(prop, data)
        moved.append(other)
    flow = mesh.color_attributes[name]
    mesh.color_attributes.active_color = flow
    mesh.color_attributes.render_color_index = 0
    return moved


# ============================================================================
# Bake
# ============================================================================

_AXES = {'X': 0, 'Y': 1, 'Z': 2}


def _blend_splines(samples, co_w, props):
    """Inverse-distance blend of the closest splines' tangents per vertex.
    Returns (unnormalized world flow (n,3), distance to the closest spline (n,))."""
    nv = len(co_w)
    S = len(samples)
    D = np.empty((S, nv))
    Tn = np.empty((S, nv, 3))
    for si, (P, T) in enumerate(samples):
        kd = KDTree(len(P))
        for i, p in enumerate(P):
            kd.insert(p, i)
        kd.balance()
        idx = np.empty(nv, dtype=np.int64)
        for vi in range(nv):
            _, i, d = kd.find(co_w[vi])
            idx[vi] = i
            D[si, vi] = d
        Tn[si] = T[idx]

    k = props.blend_lines if 0 < props.blend_lines < S else S
    if k < S:
        keep = np.argpartition(D, k - 1, axis=0)[:k]
        mask = np.zeros_like(D, dtype=bool)
        np.put_along_axis(mask, keep, True, axis=0)
    else:
        mask = np.ones_like(D, dtype=bool)
    W = np.where(mask, 1.0 / (np.power(D, props.blend_power) + 1e-12), 0.0)
    nearest = np.argmin(D, axis=0)
    flow = np.einsum('sv,svk->vk', W, Tn)
    weak = np.linalg.norm(flow, axis=1) < 1e-9  # opposite lines cancelled
    flow[weak] = Tn[nearest[weak], np.nonzero(weak)[0]]
    return flow, D.min(axis=0)


def _signed_distance_to_mesh(co_w, vol):
    """Signed distance of each point to the closed mesh `vol` (negative = inside)."""
    vm = vol.data
    mw = vol.matrix_world
    verts = [mw @ v.co for v in vm.vertices]
    polys = [tuple(p.vertices) for p in vm.polygons]
    if not polys:
        raise RuntimeError(f"Opacity Mesh '{vol.name}' has no faces")
    bvh = BVHTree.FromPolygons(verts, polys)
    # Inward-facing normals flip inside/outside: check the enclosed volume's sign
    vol_sign = 0.0
    for p in polys:
        a = verts[p[0]]
        for i in range(1, len(p) - 1):
            vol_sign += a.dot(verts[p[i]].cross(verts[p[i + 1]]))
    flip = -1.0 if vol_sign < 0.0 else 1.0
    sd = np.empty(len(co_w))
    for i, p in enumerate(co_w):
        loc, nrm, _, dist = bvh.find_nearest(Vector(p))
        side = (Vector(p) - loc).dot(nrm) * flip
        sd[i] = dist if side > 0.0 else -dist
    return sd


def compute_alpha(co_w, props, dmin=None):
    """Alpha (opacity) per vertex. Independent of the flow direction."""
    n = len(co_w)
    if props.alpha_mode == 'MESH':
        vol = props.opacity_mesh
        if vol is None:
            raise RuntimeError("Alpha is set to Opacity Mesh but no mesh is picked")
        sd = _signed_distance_to_mesh(co_w, vol)
        w = props.alpha_smooth
        if w <= 0.0:
            return (sd <= 0.0).astype(np.float64)
        t = np.clip(0.5 - sd / w, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)
    if props.alpha_mode == 'CURVE' and dmin is not None and props.falloff > 0.0:
        return np.clip(1.0 - dmin / props.falloff, 0.0, 1.0)
    return np.ones(n)


def bake_alpha_only(obj, props):
    """Rewrite only the alpha channel; the flow (RGB) is kept as it is."""
    mesh = obj.data
    nv = len(mesh.vertices)
    if nv == 0:
        return 0
    co_l, _ = _mesh_arrays(mesh)
    mw = np.array(obj.matrix_world)
    co_w = co_l @ mw[:3, :3].T + mw[:3, 3]
    alpha = compute_alpha(co_w, props)
    meta = mesh.get(_META_KEY)
    attr = mesh.color_attributes.get(props.attribute)
    if attr is not None and attr.domain == 'POINT':
        col = _read_colors(attr)  # keep the flow (also from an older float bake)
        space = meta.get("space", props.space) if meta else props.space
    else:
        space = props.space  # no flow yet: neutral (zero) direction
        neutral = _linear_to_srgb(0.5) if space == 'WISP' else 0.5
        col = np.full((nv, 4), neutral, dtype=np.float32)
    attr = _ensure_color_attr(mesh, props.attribute)
    col[:, 3] = _alpha_to_color(alpha, space)
    attr.data.foreach_set(_color_prop(attr), col.ravel())
    if _META_KEY not in mesh:
        mesh[_META_KEY] = {"attribute": props.attribute, "space": props.space,
                           "uv": props.uv_map}
    moved = _make_first(mesh, props.attribute)
    mesh.update()
    _flow_cache.pop(obj.name, None)
    _alpha_cache.pop(obj.name, None)
    return nv, moved


def bake_flow(obj, samples, props):
    """Bake the sampled splines into obj's color attribute. Returns vertex count."""
    mesh = obj.data
    nv = len(mesh.vertices)
    if nv == 0:
        return 0
    co_l, nor_l = _mesh_arrays(mesh)
    mw = np.array(obj.matrix_world)
    M3 = mw[:3, :3]
    M3_inv = np.linalg.inv(M3)
    co_w = co_l @ M3.T + mw[:3, 3]

    flow_w, dmin = _blend_splines(samples, co_w, props)

    if props.mirror:
        # Mirror the splines across the mesh's local plane, bake that side too,
        # then cross-fade the two sides over the middle band.
        ax = _AXES[props.mirror_axis]
        c = props.mirror_offset
        m_samples = []
        side = 0.0
        for P, T in samples:
            P_l = (P - mw[:3, 3]) @ M3_inv.T
            T_l = T @ M3_inv.T
            side += np.sum(P_l[:, ax] - c)
            P_l[:, ax] = 2.0 * c - P_l[:, ax]
            T_l[:, ax] = -T_l[:, ax]
            m_samples.append((P_l @ M3.T + mw[:3, 3], _normalize(T_l @ M3.T)))
        flow_m, dmin_m = _blend_splines(m_samples, co_w, props)
        s = (co_l[:, ax] - c) * (1.0 if side >= 0.0 else -1.0)  # + = drawn side
        half = props.mirror_blend * 0.5
        if half > 0.0:
            f = np.clip((s + half) / (2.0 * half), 0.0, 1.0)
            f = f * f * (3.0 - 2.0 * f)  # smoothstep
        else:
            f = (s >= 0.0).astype(np.float64)
        f = f[:, None]
        flow_w = _normalize(flow_w) * f + _normalize(flow_m) * (1.0 - f)
        dmin = dmin * f[:, 0] + dmin_m * (1.0 - f[:, 0])

    # Work in local space from here on
    flow = flow_w @ M3_inv.T
    N = nor_l

    def project(F):
        if not props.project:
            return _normalize(F)
        Fp = F - N * np.sum(F * N, axis=1, keepdims=True)
        bad = np.linalg.norm(Fp, axis=1) < 1e-6
        Fp[bad] = F[bad]
        return _normalize(Fp)

    flow = project(flow)

    if props.surface_smooth > 0 and len(mesh.edges):
        ev = np.empty(len(mesh.edges) * 2, dtype=np.int64)
        mesh.edges.foreach_get('vertices', ev)
        e0, e1 = ev[0::2], ev[1::2]
        deg = np.bincount(ev, minlength=nv).astype(np.float64)[:, None]
        s = props.surface_smooth_strength
        for _ in range(props.surface_smooth):
            acc = np.zeros_like(flow)
            np.add.at(acc, e0, flow[e1])
            np.add.at(acc, e1, flow[e0])
            avg = np.where(deg > 0, acc / np.maximum(deg, 1.0), flow)
            flow = project(flow + (avg - flow) * s)

    # Encode
    col = np.empty((nv, 4))
    if props.space == 'TANGENT':
        frames = _tangent_frames(mesh, props.uv_map)
        if frames is None:
            raise RuntimeError(f"'{obj.name}' has no UV map for tangent space")
        T, B = frames
        xy = np.column_stack([np.sum(flow * T, axis=1), np.sum(flow * B, axis=1)])
        xy = _normalize(xy)
        col[:, 0:2] = xy * 0.5 + 0.5
        col[:, 2] = 0.5
    elif props.space == 'WISP':
        col[:, 0:3] = _wisp_encode_dir(flow)
    else:
        col[:, 0:3] = flow * 0.5 + 0.5
    col[:, 3] = _alpha_to_color(compute_alpha(co_w, props, dmin), props.space)

    attr = _ensure_color_attr(mesh, props.attribute)
    attr.data.foreach_set(_color_prop(attr), col.astype(np.float32).ravel())
    mesh.color_attributes.active_color = attr
    mesh[_META_KEY] = {"attribute": props.attribute, "space": props.space,
                       "uv": props.uv_map}
    moved = _make_first(mesh, props.attribute)
    mesh.update()
    _flow_cache.pop(obj.name, None)
    _alpha_cache.pop(obj.name, None)
    return nv, moved


def _bbox_diag_world(obj):
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return (hi - lo).length


def _flow_inputs(context):
    props = context.scene.arantools_vcol_flow
    curves = [props.curve] if props.curve is not None else []
    meshes = []
    for item in props.meshes:
        if item.enabled and item.obj is not None and item.obj not in meshes:
            meshes.append(item.obj)
    return curves, meshes


class ARANTOOLS_OT_FlowMeshAdd(Operator):
    """Add the selected meshes to the list (an empty slot if none are selected)"""
    bl_idname = "arantools.flow_mesh_add"
    bl_label = "Add Selected Meshes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_vcol_flow
        have = {item.obj for item in props.meshes if item.obj is not None}
        new = [o for o in context.selected_objects
               if o.type == 'MESH' and o not in have]
        if not new and not any(o.type == 'MESH' for o in context.selected_objects):
            props.meshes.add()
        for o in new:
            props.meshes.add().obj = o
        props.mesh_index = len(props.meshes) - 1
        return {'FINISHED'}


class ARANTOOLS_OT_FlowMeshRemove(Operator):
    """Remove this mesh from the list"""
    bl_idname = "arantools.flow_mesh_remove"
    bl_label = "Remove Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_vcol_flow
        i = self.index if self.index >= 0 else props.mesh_index
        if 0 <= i < len(props.meshes):
            props.meshes.remove(i)
            props.mesh_index = min(props.mesh_index, len(props.meshes) - 1)
        return {'FINISHED'}


class ARANTOOLS_OT_FlowMeshClear(Operator):
    """Remove every mesh from the list"""
    bl_idname = "arantools.flow_mesh_clear"
    bl_label = "Clear Mesh List"
    bl_options = {'REGISTER', 'UNDO'}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        context.scene.arantools_vcol_flow.meshes.clear()
        return {'FINISHED'}


class ARANTOOLS_UL_FlowMeshes(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        row.prop(item, 'enabled', text="")
        sub = row.row(align=True)
        sub.active = item.enabled
        sub.prop(item, 'obj', text="")
        if item.obj is not None and item.obj.data.get(_META_KEY):
            sub.label(text="", icon='GROUP_VCOL')
        row.operator("arantools.flow_mesh_remove", text="", icon='X',
                     emboss=False).index = index


class ARANTOOLS_OT_BakeVColFlow(Operator):
    """Bake the tangents of the Flow Curve into a vertex color attribute
    on every ticked mesh in the list"""
    bl_idname = "arantools.bake_vcol_flow"
    bl_label = "Bake Flow"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        curves, meshes = _flow_inputs(context)
        return bool(curves) and bool(meshes)

    def execute(self, context):
        props = context.scene.arantools_vcol_flow
        curves, meshes = _flow_inputs(context)
        prev_mode = context.mode
        if context.object is not None and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        t0 = time.perf_counter()
        reordered = []
        total = 0
        for obj in meshes:
            spacing = props.sample_spacing or max(_bbox_diag_world(obj) / 1000.0, 1e-5)
            samples = _sample_curves(curves, spacing, props.curve_smooth, props.reverse)
            if not samples:
                self.report({'ERROR'}, "The selected curve(s) have no usable splines")
                return {'CANCELLED'}
            try:
                n, moved = bake_flow(obj, samples, props)
                total += n
                if moved:
                    reordered.append(f"{obj.name}: moved {', '.join(moved)} behind it")
            except RuntimeError as e:
                self.report({'ERROR'}, str(e))
                return {'CANCELLED'}

        if prev_mode == 'PAINT_VERTEX' and context.object.type == 'MESH':
            bpy.ops.object.mode_set(mode='VERTEX_PAINT')
        self.report({'INFO'},
                    f"Baked flow into '{props.attribute}' on {len(meshes)} mesh(es), "
                    f"{total} vertices ({time.perf_counter() - t0:.2f}s)")
        if reordered:
            self.report({'WARNING'}, f"'{props.attribute}' is now the FIRST color attribute "
                        f"(Unreal imports only the first): " + "; ".join(reordered))
        _tag_view3d_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_BakeFlowAlpha(Operator):
    """Bake only the alpha (opacity) channel on every ticked mesh in the list.
    The flow in RGB is left untouched, and no curve is needed"""
    bl_idname = "arantools.bake_vcol_flow_alpha"
    bl_label = "Bake Alpha Only"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        props = context.scene.arantools_vcol_flow
        _, meshes = _flow_inputs(context)
        return bool(meshes) and props.alpha_mode != 'CURVE'

    def execute(self, context):
        props = context.scene.arantools_vcol_flow
        _, meshes = _flow_inputs(context)
        if context.object is not None and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        t0 = time.perf_counter()
        reordered = []
        total = 0
        for obj in meshes:
            try:
                n, moved = bake_alpha_only(obj, props)
                total += n
                if moved:
                    reordered.append(f"{obj.name}: moved {', '.join(moved)} behind it")
            except RuntimeError as e:
                self.report({'ERROR'}, str(e))
                return {'CANCELLED'}
        self.report({'INFO'},
                    f"Baked alpha into '{props.attribute}' on {len(meshes)} mesh(es), "
                    f"{total} vertices ({time.perf_counter() - t0:.2f}s)")
        if reordered:
            self.report({'WARNING'}, f"'{props.attribute}' is now the FIRST color attribute "
                        f"(Unreal imports only the first): " + "; ".join(reordered))
        _tag_view3d_redraw()
        return {'FINISHED'}


# ============================================================================
# Debug overlay — decodes the COLOR ATTRIBUTE, never the curve
# ============================================================================

def _decode_alpha(obj, props):
    """Local-space triangles + per-vertex alpha read from the color attribute."""
    mesh = obj.data
    meta = mesh.get(_META_KEY)
    name = meta.get("attribute", props.attribute) if meta else props.attribute
    space = meta.get("space", 'OBJECT') if meta else props.space
    attr = mesh.color_attributes.get(name)
    nv = len(mesh.vertices)
    if attr is None or nv == 0:
        return None
    col = np.empty(len(attr.data) * 4, dtype=np.float64)
    attr.data.foreach_get(_color_prop(attr), col)
    col = col.reshape(-1, 4)
    col[:, 3] = _alpha_from_color(col[:, 3], space)
    if attr.domain == 'CORNER':
        vi = np.empty(len(mesh.loops), dtype=np.int64)
        mesh.loops.foreach_get('vertex_index', vi)
        acc = np.zeros((nv, 4))
        np.add.at(acc, vi, col)
        col = acc / np.maximum(np.bincount(vi, minlength=nv), 1)[:, None]
    mesh.calc_loop_triangles()
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get('vertices', tris)
    co, nor = _mesh_arrays(mesh)
    return {"co": co, "nor": nor, "tris": tris.reshape(-1, 3),
            "alpha": np.clip(col[:, 3], 0.0, 1.0), "diag": _bbox_diag_world(obj)}


def _alpha_overlay(data, mw, props):
    M3 = np.array(mw)[:3, :3]
    n = _normalize(data["nor"] @ np.linalg.inv(M3))
    pos = data["co"] @ M3.T + np.array(mw)[:3, 3] + n * data["diag"] * 0.0005
    a = data["alpha"][:, None]
    if props.alpha_view == 'GRAY':
        rgba = np.hstack([np.repeat(a, 3, axis=1),
                          np.full_like(a, props.alpha_strength)])
    else:
        rgb = np.broadcast_to(np.array(props.alpha_color), (len(a), 3))
        rgba = np.hstack([rgb, (1.0 - a) * props.alpha_strength])
    return (np.ascontiguousarray(pos, dtype=np.float32),
            np.ascontiguousarray(rgba, dtype=np.float32))

def _decode(obj, props):
    """Local-space positions/normals/directions/colors for a subset of vertices."""
    mesh = obj.data
    meta = mesh.get(_META_KEY)
    name = meta.get("attribute", props.attribute) if meta else props.attribute
    space = meta.get("space", 'OBJECT') if meta else props.space
    uv = meta.get("uv", "") if meta else props.uv_map
    attr = mesh.color_attributes.get(name)
    nv = len(mesh.vertices)
    if attr is None or nv == 0:
        return None

    col = np.empty(len(attr.data) * 4, dtype=np.float64)
    attr.data.foreach_get(_color_prop(attr), col)
    col = col.reshape(-1, 4)
    if attr.domain == 'CORNER':  # hand-converted attribute: average per vertex
        vi = np.empty(len(mesh.loops), dtype=np.int64)
        mesh.loops.foreach_get('vertex_index', vi)
        acc = np.zeros((nv, 4))
        np.add.at(acc, vi, col)
        col = acc / np.maximum(np.bincount(vi, minlength=nv), 1)[:, None]

    rng = np.random.default_rng(1)
    pick = np.sort(rng.permutation(nv)[:min(nv, props.arrow_count)])
    co, nor = _mesh_arrays(mesh)
    c = col[pick]
    if space == 'TANGENT':
        frames = _tangent_frames(mesh, uv)
        if frames is None:
            return None
        T, B = frames
        x = c[:, 0:1] * 2.0 - 1.0
        y = c[:, 1:2] * 2.0 - 1.0
        d = x * T[pick] + y * B[pick]
    elif space == 'WISP':
        d = _wisp_decode_dir(c)
    else:
        d = c[:, 0:3] * 2.0 - 1.0
    valid = np.linalg.norm(d, axis=1) > 1e-4
    pick, d, c = pick[valid], _normalize(d[valid]), c[valid]
    return {
        "co": co[pick], "nor": nor[pick], "dir": d,
        "rgb": np.clip(c[:, 0:3], 0.0, 1.0), "alpha": np.clip(c[:, 3], 0.0, 1.0),
        "phase": rng.random(len(pick)),
        "diag": _bbox_diag_world(obj),
    }


def _has_flow(obj, props):
    if obj.type != 'MESH':
        return False
    meta = obj.data.get(_META_KEY)
    name = meta.get("attribute", props.attribute) if meta else props.attribute
    return obj.data.color_attributes.get(name) is not None


def _arrow_lines(data, mw, props, t):
    M3 = np.array(mw)[:3, :3]
    off = np.array(mw)[:3, 3]
    p = data["co"] @ M3.T + off
    d = _normalize(data["dir"] @ M3.T)
    n = _normalize(data["nor"] @ np.linalg.inv(M3))
    n_arrows = max(len(p), 1)
    size = props.arrow_size or data["diag"] * 0.9 / math.sqrt(n_arrows)

    u = np.mod(t * props.arrow_speed + data["phase"], 1.0)[:, None]
    fade = np.sin(u * math.pi)                    # fade in, fade out
    center = p + n * size * 0.08 + d * size * (u - 0.5) * 1.5
    tip = center + d * size * 0.5
    tail = center - d * size * 0.5
    side = _normalize(np.cross(n, d))
    back = tip - d * size * 0.35
    wing_a = back + side * size * 0.22
    wing_b = back - side * size * 0.22

    # 3 segments per arrow: tail-tip, tip-wing_a, tip-wing_b
    pos = np.stack([tail, tip, tip, wing_a, tip, wing_b], axis=1).reshape(-1, 3)
    if props.color_mode == 'SOLID':
        rgb = np.broadcast_to(np.array(props.solid_color), (len(p), 3))
    else:
        rgb = data["rgb"]
    a = fade  # alpha is opacity, unrelated to the flow: arrows ignore it
    rgba = np.repeat(np.hstack([rgb, a]), 6, axis=0)
    return (np.ascontiguousarray(pos, dtype=np.float32),
            np.ascontiguousarray(rgba, dtype=np.float32))


def _mirror_plane_lines(obj, props):
    """Outline of the mirror plane (bright) and the blend band edges (dim),
    sized to the mesh's local bounding box."""
    ax = _AXES[props.mirror_axis]
    a, b = [i for i in range(3) if i != ax]
    bb = np.array(obj.bound_box)
    lo, hi = bb.min(axis=0), bb.max(axis=0)
    half = props.mirror_blend * 0.5
    mw = np.array(obj.matrix_world)
    pos, rgba = [], []
    for v, color in ((props.mirror_offset, (1.0, 1.0, 1.0, 0.9)),
                     (props.mirror_offset - half, (1.0, 1.0, 1.0, 0.35)),
                     (props.mirror_offset + half, (1.0, 1.0, 1.0, 0.35))):
        corners = []
        for ca, cb in ((lo[a], lo[b]), (hi[a], lo[b]), (hi[a], hi[b]), (lo[a], hi[b])):
            p = np.zeros(3)
            p[ax], p[a], p[b] = v, ca, cb
            corners.append(mw[:3, :3] @ p + mw[:3, 3])
        for i in range(4):
            pos += [corners[i], corners[(i + 1) % 4]]
            rgba += [color, color]
        if half <= 0.0:
            break
    return np.array(pos, dtype=np.float32), np.array(rgba, dtype=np.float32)


def _draw_flow():
    try:
        context = bpy.context
        props = getattr(context.scene, 'arantools_vcol_flow', None)
        if props is None or not (props.show_debug or props.show_alpha):
            return
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_mask_set(False)

        if props.show_alpha:
            tri_shader = gpu.shader.from_builtin('SMOOTH_COLOR')
            gpu.state.depth_test_set('LESS_EQUAL')
            for obj in context.visible_objects:
                if not _has_flow(obj, props):
                    continue
                data = _alpha_cache.get(obj.name)
                if data is None:
                    data = _decode_alpha(obj, props)
                    if data is None:
                        continue
                    _alpha_cache[obj.name] = data
                if len(data["tris"]) == 0:
                    continue
                pos, rgba = _alpha_overlay(data, obj.matrix_world, props)
                batch = batch_for_shader(tri_shader, 'TRIS',
                                         {"pos": pos, "color": rgba},
                                         indices=data["tris"])
                batch.draw(tri_shader)

        if not props.show_debug:
            gpu.state.depth_test_set('NONE')
            gpu.state.blend_set('NONE')
            return
        t = time.perf_counter()
        shader = gpu.shader.from_builtin('POLYLINE_SMOOTH_COLOR')
        region = context.region
        gpu.state.depth_test_set('ALWAYS' if props.use_xray else 'LESS_EQUAL')
        shader.uniform_float("viewportSize", (region.width, region.height))
        shader.uniform_float("lineWidth", props.arrow_width)
        for obj in context.visible_objects:
            if not _has_flow(obj, props):
                continue
            data = _flow_cache.get(obj.name)
            if data is None:
                data = _decode(obj, props)
                if data is None:
                    continue
                _flow_cache[obj.name] = data
            if len(data["co"]) == 0:
                continue
            pos, rgba = _arrow_lines(data, obj.matrix_world, props, t)
            batch = batch_for_shader(shader, 'LINES', {"pos": pos, "color": rgba})
            batch.draw(shader)
        if props.mirror:
            gpu.state.depth_test_set('ALWAYS')
            for item in props.meshes:
                obj = item.obj
                if obj is None or not item.enabled or not obj.visible_get():
                    continue
                pos, rgba = _mirror_plane_lines(obj, props)
                batch = batch_for_shader(shader, 'LINES', {"pos": pos, "color": rgba})
                batch.draw(shader)
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('NONE')
    except Exception as e:
        print(f"[AranTools flow overlay] {e}")


def _tag_view3d_redraw():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _redraw_timer():
    try:
        if not any(getattr(sc, 'arantools_vcol_flow', None) is not None
                   and sc.arantools_vcol_flow.show_debug for sc in bpy.data.scenes):
            return None
    except Exception:
        return None
    _tag_view3d_redraw()
    return 1.0 / 30.0


@persistent
def _on_depsgraph_update(scene, depsgraph):
    for cache in (_flow_cache, _alpha_cache):
        if not cache:
            continue
        for upd in depsgraph.updates:
            if upd.is_updated_geometry and isinstance(upd.id, bpy.types.Object):
                cache.pop(upd.id.name, None)
            elif isinstance(upd.id, bpy.types.Mesh):
                # Mesh data changed (vertex paint, attribute edit): drop its users
                for name in [n for n in cache
                             if (o := bpy.data.objects.get(n)) is None
                             or o.data == upd.id.original]:
                    cache.pop(name, None)


def _handlers_unregister():
    ns = bpy.app.driver_namespace
    old = ns.get(_DRAW_NS_KEY)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass
        ns[_DRAW_NS_KEY] = None
    for h in list(bpy.app.handlers.depsgraph_update_post):
        if getattr(h, "__name__", "") == _on_depsgraph_update.__name__:
            bpy.app.handlers.depsgraph_update_post.remove(h)


def _handlers_register():
    # Clear a possibly-stale handler first (survives module reload).
    _handlers_unregister()
    ns = bpy.app.driver_namespace
    ns[_DRAW_NS_KEY] = bpy.types.SpaceView3D.draw_handler_add(
        _draw_flow, (), 'WINDOW', 'POST_VIEW')
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)


# ============================================================================
# UI
# ============================================================================

def draw_vcol_flow_ui(layout, context):
    props = context.scene.arantools_vcol_flow
    curves, meshes = _flow_inputs(context)

    col = layout.column(align=True)
    col.label(text="Flow Curve:", icon='CURVE_DATA')
    col.prop(props, 'curve', text="")
    if curves:
        col.label(text=f"{len(curves[0].data.splines)} lines", icon='INFO')
    col.separator()

    row = col.row(align=True)
    row.label(text=f"Meshes ({len(meshes)} to bake):", icon='MESH_DATA')
    row.operator("arantools.flow_mesh_add", text="", icon='ADD')
    row.operator("arantools.flow_mesh_clear", text="", icon='TRASH')
    col.template_list("ARANTOOLS_UL_FlowMeshes", "", props, 'meshes',
                      props, 'mesh_index', rows=3)
    if not props.meshes:
        col.label(text="Select meshes and press +", icon='INFO')
    col.separator()

    col.label(text="Color Attribute:", icon='GROUP_VCOL')
    col.prop(props, 'attribute', text="")
    row = col.row(align=True)
    row.prop(props, 'space', text="")
    if props.space == 'TANGENT':
        target = context.active_object if context.active_object in meshes else (
            meshes[0] if meshes else None)
        if target is not None:
            col.prop_search(props, 'uv_map', target.data, 'uv_layers', text="UV Map")
        else:
            col.prop(props, 'uv_map')
    col.prop(props, 'reverse')
    col.separator()

    col.label(text="Curve:", icon='CURVE_BEZCURVE')
    col.prop(props, 'curve_smooth')
    col.prop(props, 'sample_spacing')
    col.separator()

    col.label(text="Blend:", icon='MOD_SMOOTH')
    col.prop(props, 'blend_lines')
    col.prop(props, 'blend_power')
    col.prop(props, 'project')
    col.prop(props, 'surface_smooth')
    col.prop(props, 'surface_smooth_strength', text="Smooth Strength")
    col.separator()

    mbox = col.box()
    mcol = mbox.column(align=True)
    mcol.prop(props, 'mirror', icon='MOD_MIRROR')
    sub = mcol.column(align=True)
    sub.active = props.mirror
    row = sub.row(align=True)
    row.prop(props, 'mirror_axis', expand=True)
    sub.prop(props, 'mirror_offset')
    sub.prop(props, 'mirror_blend')
    if props.mirror:
        sub.label(text="Shown in Show Flow", icon='INFO')
    col.separator()

    # ── Alpha (opacity) ───────────────────────────────────────────────────
    abox = col.box()
    acol = abox.column(align=True)
    acol.label(text="Alpha (opacity):", icon='IMAGE_ALPHA')
    acol.prop(props, 'alpha_mode', text="")
    if props.alpha_mode == 'MESH':
        acol.prop(props, 'opacity_mesh', text="")
        acol.prop(props, 'alpha_smooth')
        if props.opacity_mesh is None:
            acol.label(text="Pick a closed mesh", icon='ERROR')
    elif props.alpha_mode == 'CURVE':
        acol.prop(props, 'falloff')
    acol.label(text="Never affects the flow", icon='INFO')
    col.separator()

    row = col.row(align=True)
    row.scale_y = 1.4
    row.operator("arantools.bake_vcol_flow", icon='GROUP_VCOL',
                 text="Bake Flow + Alpha")
    col.operator("arantools.bake_vcol_flow_alpha", icon='IMAGE_ALPHA')
    col.separator()

    # ── Debug view ────────────────────────────────────────────────────────
    dbox = col.box()
    row = dbox.row(align=True)
    row.prop(props, 'show_debug', toggle=True,
             icon='HIDE_OFF' if props.show_debug else 'HIDE_ON')
    d = dbox.column(align=True)
    d.label(text="Reads the vertex color", icon='INFO')
    d.prop(props, 'arrow_count')
    d.prop(props, 'arrow_size')
    d.prop(props, 'arrow_speed')
    d.prop(props, 'arrow_width')
    row = d.row(align=True)
    row.prop(props, 'color_mode', text="")
    if props.color_mode == 'SOLID':
        row.prop(props, 'solid_color', text="")
    d.prop(props, 'use_xray')

    abox = col.box()
    row = abox.row(align=True)
    row.prop(props, 'show_alpha', toggle=True,
             icon='HIDE_OFF' if props.show_alpha else 'HIDE_ON')
    a = abox.column(align=True)
    a.label(text="Reads the vertex color alpha", icon='INFO')
    a.prop(props, 'alpha_view', text="")
    if props.alpha_view == 'TINT':
        a.prop(props, 'alpha_color')
    a.prop(props, 'alpha_strength')


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_FlowMesh,
    ARANTOOLS_PG_VColFlow,
    ARANTOOLS_OT_FlowMeshAdd,
    ARANTOOLS_OT_FlowMeshRemove,
    ARANTOOLS_OT_FlowMeshClear,
    ARANTOOLS_UL_FlowMeshes,
    ARANTOOLS_OT_BakeVColFlow,
    ARANTOOLS_OT_BakeFlowAlpha,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_vcol_flow = PointerProperty(type=ARANTOOLS_PG_VColFlow)
    _handlers_register()
    _flow_cache.clear()
    _alpha_cache.clear()
    if not bpy.app.timers.is_registered(_redraw_timer):
        bpy.app.timers.register(_redraw_timer, first_interval=0.5)


def unregister():
    _handlers_unregister()
    if bpy.app.timers.is_registered(_redraw_timer):
        bpy.app.timers.unregister(_redraw_timer)
    _flow_cache.clear()
    _alpha_cache.clear()
    if hasattr(bpy.types.Scene, 'arantools_vcol_flow'):
        del bpy.types.Scene.arantools_vcol_flow
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
