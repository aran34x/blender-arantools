# SPDX-License-Identifier: GPL-3.0-or-later
"""Skeleton editing aids for the tree tools.

* Skeleton overlay: while a tree skeleton is in Edit Mode, its edges and
  vertices are drawn ON TOP of everything (the wood no longer hides them),
  thick and coloured by branch depth, knob edges red, twister edges cyan,
  the selection orange, the root green. The rest of the viewport can be
  dimmed so the skeleton stands out (Skeleton tab → View).
* Push In / Out: move the selected skeleton vertices along the view
  direction (towards / away from you) by dragging the mouse.
* Radius x / Twist x of the selected vertices: get / set helpers for the
  Skeleton tab fields (stored by tree_branch as POINT multipliers).
"""

import bmesh
import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector

from . import tree_branch as _tb

_HANDLER_KEY = "arantools_skeleton_overlay"

# Branch depth → edge colour (trunk warm, then cooler as they get finer).
_DEPTH_COLORS = (
    (1.00, 0.62, 0.22, 1.0),   # trunk
    (0.98, 0.90, 0.30, 1.0),   # primary
    (0.55, 0.95, 0.40, 1.0),   # secondary
    (0.40, 0.80, 1.00, 1.0),
    (0.80, 0.60, 1.00, 1.0),
    (1.00, 0.55, 0.85, 1.0),
)
_KNOB = (1.0, 0.18, 0.18, 1.0)
_TWISTER = (0.15, 1.0, 1.0, 1.0)
_SEL = (1.0, 0.45, 0.0, 1.0)
_SEL_CORE = (1.0, 0.95, 0.6, 1.0)
_RING = (1.0, 1.0, 1.0, 1.0)
_ACTIVE = (1.0, 0.95, 0.2, 1.0)    # active vertex: yellow in the ring
_ROOT = (0.2, 1.0, 0.35, 1.0)
_OUTLINE = (0.0, 0.0, 0.0, 0.9)
_VERT = (0.62, 0.62, 0.62, 1.0)
_MUL_R = (1.0, 0.85, 0.1, 1.0)     # vertex with a Radius x
_MUL_T = (0.95, 0.3, 1.0, 1.0)     # vertex with a Twist x


def _edit_skeleton_obj(context):
    obj = getattr(context, "edit_object", None)
    if obj is None or obj.type != 'MESH' or not obj.get("arantools_tree"):
        return None
    return obj


# ============================================================================
# Overlay
# ============================================================================

def _shader(names):
    import gpu
    for n in names:
        try:
            return gpu.shader.from_builtin(n)
        except (ValueError, Exception):
            continue
    return None


_DISC_SEGS = 20


class _View:
    """What the billboards need from the 3D view: pixels per world unit
    at a point, and the directions facing the camera."""

    def __init__(self, region, rv3d):
        self.persp = np.array(rv3d.perspective_matrix, dtype=np.float64)
        vi = np.array(rv3d.view_matrix.inverted(), dtype=np.float64)
        self.right, self.up, self.back = vi[:3, 0], vi[:3, 1], vi[:3, 2]
        self.eye = vi[:3, 3]
        self.is_persp = bool(rv3d.is_perspective)
        self.k = float(rv3d.window_matrix[1][1]) * region.height * 0.5

    def px_per_unit(self, pts):
        w = pts @ self.persp[3, :3] + self.persp[3, 3]
        return self.k / np.maximum(w, 1e-6)

    def to_eye(self, pts):
        if not self.is_persp:
            return np.broadcast_to(self.back, pts.shape)
        d = self.eye - pts
        n = np.linalg.norm(d, axis=1, keepdims=True)
        return d / np.maximum(n, 1e-9)


def _radius(ppu, base, min_px, mul=1.0, extra_px=0.0):
    """World radius per point: `base` world units (never thinner than
    min_px on screen) x mul, + extra_px of outline."""
    return np.maximum(base, min_px / ppu) * mul + extra_px / ppu


def _draw_tris(shader, pos, col, idx):
    from gpu_extras.batch import batch_for_shader
    batch = batch_for_shader(
        shader, 'TRIS',
        {"pos": np.ascontiguousarray(pos, dtype=np.float32),
         "color": np.ascontiguousarray(col, dtype=np.float32)},
        indices=np.ascontiguousarray(idx, dtype=np.int32))
    shader.bind()
    batch.draw(shader)


def _rgba(col, n, alpha=1.0):
    c = np.array(np.broadcast_to(np.asarray(col, dtype=np.float32),
                                 (n, 4)))
    if alpha != 1.0:
        c[:, 3] *= alpha
    return c


def _draw_tubes(shader, view, a, b, ra, rb, col):
    """Edges a→b as camera-facing strips of world half-width ra / rb:
    they get thinner with distance, like tubes. Antialiased: the last
    pixel on each side fades to transparent."""
    n = len(a)
    if not n:
        return
    d = b - a
    sa = np.cross(d, view.to_eye(a))
    sb = np.cross(d, view.to_eye(b))
    sa /= np.maximum(np.linalg.norm(sa, axis=1, keepdims=True), 1e-12)
    sb /= np.maximum(np.linalg.norm(sb, axis=1, keepdims=True), 1e-12)
    ha = 0.5 / view.px_per_unit(a)          # half a pixel, in world units
    hb = 0.5 / view.px_per_unit(b)
    ia, oa = np.maximum(ra - ha, 0.0)[:, None], (ra + ha)[:, None]
    ib, ob = np.maximum(rb - hb, 0.0)[:, None], (rb + hb)[:, None]
    # Across each end: outer(0 alpha), inner, inner, outer(0 alpha).
    pos = np.stack((a - sa * oa, a - sa * ia, a + sa * ia, a + sa * oa,
                    b - sb * ob, b - sb * ib, b + sb * ib, b + sb * ob),
                   axis=1).reshape(-1, 3)
    solid, clear = _rgba(col, n), _rgba(col, n, 0.0)
    col8 = np.stack((clear, solid, solid, clear) * 2, axis=1).reshape(-1, 4)
    q = np.arange(n, dtype=np.int32)[:, None] * 8
    tri = []
    for k in range(3):                      # three quads across the strip
        tri.append(q + (k, k + 1, k + 5))
        tri.append(q + (k, k + 5, k + 4))
    _draw_tris(shader, pos, col8, np.concatenate(tri))


def _draw_discs(shader, view, c, r, col):
    """Round, camera-facing discs of world radius r at points c, with an
    antialiased rim (the last pixel fades out)."""
    n = len(c)
    if not n:
        return
    S = _DISC_SEGS
    ang = np.linspace(0.0, 2.0 * np.pi, S, endpoint=False)
    ring = (np.cos(ang)[:, None] * view.right
            + np.sin(ang)[:, None] * view.up)          # (S, 3)
    h = 0.5 / view.px_per_unit(c)
    ri, ro = np.maximum(r - h, 0.0), r + h
    rim = c[:, None, :] + ri[:, None, None] * ring[None]
    out = c[:, None, :] + ro[:, None, None] * ring[None]
    pos = np.concatenate((c[:, None, :], rim, out), axis=1).reshape(-1, 3)
    solid, clear = _rgba(col, n), _rgba(col, n, 0.0)
    colv = np.concatenate((np.repeat(solid[:, None], S + 1, axis=1),
                           np.repeat(clear[:, None], S, axis=1)),
                          axis=1).reshape(-1, 4)
    k = np.arange(S, dtype=np.int32)
    k2 = (k + 1) % S
    fan = np.stack((np.zeros_like(k), k + 1, k2 + 1), axis=1)
    band = np.concatenate((
        np.stack((k + 1, k + 1 + S, k2 + 1 + S), axis=1),
        np.stack((k + 1, k2 + 1 + S, k2 + 1), axis=1)))
    loc = np.concatenate((fan, band))                   # (3S, 3)
    base = np.arange(n, dtype=np.int32)[:, None, None] * (2 * S + 1)
    _draw_tris(shader, pos, colv, (base + loc[None]).reshape(-1, 3))


def _dim_viewport(shader, view, amount):
    """Darken what is already drawn: one quad over the whole view, built
    in WORLD space from the view's own matrices (the GPU matrix stacks
    are left alone: the gizmos drawn after us use them)."""
    inv = np.linalg.inv(view.persp)
    ndc = np.array(((-1, -1, 0, 1), (1, -1, 0, 1), (1, 1, 0, 1),
                    (-1, 1, 0, 1)), dtype=np.float64) * (1.02, 1.02, 1, 1)
    w = ndc @ inv.T
    pos = w[:, :3] / w[:, 3:4]
    col = np.broadcast_to(np.array((0.0, 0.0, 0.0, amount),
                                   dtype=np.float32), (4, 4))
    _draw_tris(shader, pos, col, np.array(((0, 1, 2), (0, 2, 3))))


def _draw_overlay():
    try:
        _draw_overlay_impl()
    except Exception as e:      # never break the viewport
        print("arantools skeleton overlay:", e)


def _draw_overlay_impl():
    context = bpy.context
    obj = _edit_skeleton_obj(context)
    if obj is None:
        return
    props = getattr(context.scene, "arantools_tree_branch", None)
    if props is None or not props.skel_view_show:
        return
    sp = context.space_data
    if sp is None or sp.type != 'VIEW_3D' or not sp.overlay.show_overlays:
        return
    import gpu

    bm = bmesh.from_edit_mesh(obj.data)
    lay_d = bm.edges.layers.int.get("branch_depth")
    lay_k = bm.edges.layers.bool.get("arantools_knob")
    lay_t = bm.edges.layers.bool.get("arantools_twister")
    lay_rm = bm.verts.layers.float.get(_tb.RADIUS_MUL_ATTR)
    lay_tm = bm.verts.layers.float.get(_tb.TWIST_MUL_ATTR)
    root = obj.data.get("arantools_root_vert",
                        obj.data.get("arantools_root_auto", -1))
    mw = obj.matrix_world

    e_co, e_col, s_co = [], [], []
    for e in bm.edges:
        if e.hide:
            continue
        a, b = (mw @ e.verts[0].co)[:], (mw @ e.verts[1].co)[:]
        if lay_k is not None and e[lay_k] or e.seam:
            c = _KNOB
        elif (lay_t is not None and e[lay_t]) or not e.smooth:
            c = _TWISTER
        else:
            d = e[lay_d] if lay_d is not None else 0
            c = _DEPTH_COLORS[max(0, d) % len(_DEPTH_COLORS)]
        e_co += (a, b)
        e_col += (c, c)
        if e.select:
            s_co += (a, b)

    v_co, v_col, m_co, m_col = [], [], [], []
    sel_co, sel_col, r_co = [], [], []
    act = bm.select_history.active
    for v in bm.verts:
        if v.hide:
            continue
        p = (mw @ v.co)[:]
        if lay_rm is not None and abs(v[lay_rm]) > 1e-6:
            m_co.append(p)
            m_col.append(_MUL_R)
        elif lay_tm is not None and abs(v[lay_tm]) > 1e-6:
            m_co.append(p)
            m_col.append(_MUL_T)
        if v.select:
            sel_co.append(p)
            sel_col.append(_ACTIVE if v is act else _SEL)
        elif v.index == root:
            r_co.append(p)
        else:
            v_co.append(p)
            v_col.append(_VERT)

    sh = _shader(("SMOOTH_COLOR", "FLAT_COLOR"))
    rv3d = context.region_data
    if sh is None or rv3d is None or not e_co and not v_co and not sel_co:
        return
    view = _View(context.region, rv3d)

    def arr(lst):
        return np.asarray(lst, dtype=np.float64).reshape(-1, 3)

    ea, eb = arr(e_co[0::2]), arr(e_co[1::2])
    ecol = np.asarray(e_col[0::2], dtype=np.float32).reshape(-1, 4)
    sa, sb = arr(s_co[0::2]), arr(s_co[1::2])
    vc, mc, rc, sc = arr(v_co), arr(m_co), arr(r_co), arr(sel_co)
    allp = np.concatenate((ea, eb, vc, sc, rc))
    # Tube half-width in WORLD units, from the skeleton's size: it shrinks
    # with distance. Never under ~1 px, so far branches stay readable.
    size = float(np.linalg.norm(allp.max(axis=0) - allp.min(axis=0)))
    tube = max(size, 1e-6) * 0.0012 * props.skel_view_width
    dot = tube * 1.9 * props.skel_view_point_size
    ol = props.skel_view_outline          # black outline, pixels
    big = props.skel_view_sel_size        # selected dots x this
    ring = 1.0 + props.skel_view_ring     # white ring around them

    def R(pts, base, min_px, mul=1.0, extra_px=0.0):
        return _radius(view.px_per_unit(pts), base, min_px, mul, extra_px)

    # Leave the GPU state exactly as we found it: Blender draws the
    # transform gizmo right after this handler.
    was = (gpu.state.blend_get(), gpu.state.depth_test_get(),
           gpu.state.depth_mask_get())
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    gpu.state.depth_mask_set(False)
    try:
        if props.skel_view_dim > 0:
            _dim_viewport(sh, view, props.skel_view_dim)
        if ol > 0:
            _draw_tubes(sh, view, ea, eb, R(ea, tube, 0.8, 1.0, ol),
                        R(eb, tube, 0.8, 1.0, ol), _OUTLINE)
        _draw_tubes(sh, view, ea, eb, R(ea, tube, 0.8), R(eb, tube, 0.8),
                    ecol)
        # Selected edges: wider, with a bright core.
        if ol > 0:
            _draw_tubes(sh, view, sa, sb, R(sa, tube, 1.2, 1.3, ol),
                        R(sb, tube, 1.2, 1.3, ol), _OUTLINE)
        _draw_tubes(sh, view, sa, sb, R(sa, tube, 1.2, 1.3),
                    R(sb, tube, 1.2, 1.3), _SEL)
        _draw_tubes(sh, view, sa, sb, R(sa, tube, 0.6, 0.5),
                    R(sb, tube, 0.6, 0.5), _SEL_CORE)
        # Vertices with a multiplier: a coloured halo.
        _draw_discs(sh, view, mc, R(mc, dot, 2.5, 2.0, 1.0),
                    np.asarray(m_col, dtype=np.float32).reshape(-1, 4))
        # Unselected vertices stay small and grey...
        if ol > 0:
            _draw_discs(sh, view, vc, R(vc, dot, 2.2, 1.0, ol), _OUTLINE)
        _draw_discs(sh, view, vc, R(vc, dot, 2.2), _VERT)
        # ...the root a bit bigger...
        if ol > 0:
            _draw_discs(sh, view, rc, R(rc, dot, 3.5, 1.5, ol), _OUTLINE)
        _draw_discs(sh, view, rc, R(rc, dot, 3.5, 1.5), _ROOT)
        # ...and the selection is a big dot with a white ring, drawn last.
        if ring > 1.0:
            if ol > 0:
                _draw_discs(sh, view, sc, R(sc, dot, 3.0, big * ring, ol),
                            _OUTLINE)
            _draw_discs(sh, view, sc, R(sc, dot, 3.0, big * ring), _RING)
        if ol > 0:
            _draw_discs(sh, view, sc, R(sc, dot, 3.0, big, ol * 0.8),
                        _OUTLINE)
        _draw_discs(sh, view, sc, R(sc, dot, 3.0, big),
                    np.asarray(sel_col, dtype=np.float32).reshape(-1, 4))
    finally:
        gpu.state.blend_set(was[0])
        gpu.state.depth_test_set(was[1])
        gpu.state.depth_mask_set(was[2])


def _install_overlay():
    _remove_overlay()
    if bpy.app.background:
        return
    h = bpy.types.SpaceView3D.draw_handler_add(
        _draw_overlay, (), 'WINDOW', 'POST_VIEW')
    bpy.app.driver_namespace[_HANDLER_KEY] = h


def _remove_overlay():
    h = bpy.app.driver_namespace.pop(_HANDLER_KEY, None)
    if h is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
        except (ValueError, RuntimeError):
            pass


# ============================================================================
# Radius x / Twist x of the selected vertices
# ============================================================================

def _sel_verts(name=None):
    """(bmesh, selected verts, float layer `name` made if missing)."""
    obj = _edit_skeleton_obj(bpy.context)
    if obj is None:
        return None, [], None
    bm = bmesh.from_edit_mesh(obj.data)
    lay = None
    if name is not None:
        # Make the layer BEFORE collecting verts: a new layer frees the
        # BMVert references taken earlier.
        lay = bm.verts.layers.float.get(name) \
            or bm.verts.layers.float.new(name)
    verts = [v for v in bm.verts if v.select and not v.hide]
    return bm, verts, lay


def selected_count():
    return len(_sel_verts()[1])


def mul_get(name):
    """Multiplier of the active (else first) selected vertex."""
    bm, verts, _l = _sel_verts()
    if not verts:
        return 1.0
    lay = bm.verts.layers.float.get(name)
    if lay is None:
        return 1.0
    act = bm.select_history.active
    v = act if isinstance(act, bmesh.types.BMVert) and act.select \
        else verts[0]
    return 1.0 + v[lay]


def mul_set(name, value):
    bm, verts, lay = _sel_verts(name)
    if not verts or lay is None:
        return
    for v in verts:
        v[lay] = value - 1.0
    obj = bpy.context.edit_object
    bmesh.update_edit_mesh(obj.data, loop_triangles=False,
                           destructive=False)


def muls_differ(name):
    """True if the selected vertices don't all share one value."""
    bm, verts, _l = _sel_verts()
    lay = bm.verts.layers.float.get(name) if bm is not None else None
    if lay is None or len(verts) < 2:
        return False
    v0 = verts[0][lay]
    return any(abs(v[lay] - v0) > 1e-6 for v in verts)


class ARANTOOLS_OT_TreeVertMulReset(Operator):
    """Set Radius x and Twist x of the selected skeleton vertices back
to 1"""
    bl_idname = "arantools.tree_vert_mul_reset"
    bl_label = "Reset Multipliers"
    bl_options = {'REGISTER', 'UNDO'}

    which: bpy.props.EnumProperty(
        items=(('BOTH', "Both", ""), ('RADIUS', "Radius", ""),
               ('TWIST', "Twist", "")), default='BOTH')

    @classmethod
    def poll(cls, context):
        return _edit_skeleton_obj(context) is not None

    def execute(self, context):
        for kind, name in (('RADIUS', _tb.RADIUS_MUL_ATTR),
                           ('TWIST', _tb.TWIST_MUL_ATTR)):
            if self.which in ('BOTH', kind):
                mul_set(name, 1.0)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSelectMultiplied(Operator):
    """Select the skeleton vertices that have a Radius x or Twist x
other than 1"""
    bl_idname = "arantools.tree_select_multiplied"
    bl_label = "Select Changed Vertices"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _edit_skeleton_obj(context) is not None

    def execute(self, context):
        obj = context.edit_object
        bm = bmesh.from_edit_mesh(obj.data)
        lays = [bm.verts.layers.float.get(n)
                for n in (_tb.RADIUS_MUL_ATTR, _tb.TWIST_MUL_ATTR)]
        lays = [l for l in lays if l is not None]
        n = 0
        for v in bm.verts:
            on = any(abs(v[l]) > 1e-6 for l in lays)
            v.select_set(on)
            n += on
        bm.select_flush_mode()
        bmesh.update_edit_mesh(obj.data, loop_triangles=False,
                               destructive=False)
        self.report({'INFO'}, f"{n} vertex(es) with a multiplier.")
        return {'FINISHED'}


# ============================================================================
# Push In / Out (view space)
# ============================================================================

def _view_region(context):
    """(region, region_3d) of the 3D view the operator works in — also
    when it's started from the sidebar."""
    area = context.area
    if area is None or area.type != 'VIEW_3D':
        return None, None
    if context.region is not None and context.region.type == 'WINDOW' \
            and context.region_data is not None:
        return context.region, context.region_data
    best = None
    for r in area.regions:
        if r.type == 'WINDOW' and (best is None
                                   or r.width * r.height
                                   > best.width * best.height):
            best = r
    return best, area.spaces.active.region_3d


class ARANTOOLS_OT_TreePushView(Operator):
    """Push the selected skeleton vertices away from you (drag right) or
pull them towards you (drag left), along the view direction.
Shift = slow, Ctrl = steps of 0.1, type a number for an exact distance.
Click / Enter to confirm, right-click / Esc to cancel"""
    bl_idname = "arantools.tree_push_view"
    bl_label = "Push In / Out"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING', 'GRAB_CURSOR'}

    distance: bpy.props.FloatProperty(
        name="Distance", description="How far the vertices moved; "
        "positive = away from the view", subtype='DISTANCE',
        unit='LENGTH')
    direction: bpy.props.FloatVectorProperty(
        name="View Direction", size=3, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return (_edit_skeleton_obj(context) is not None
                and context.area is not None
                and context.area.type == 'VIEW_3D')

    # ── helpers ──
    def _apply(self, context):
        obj = context.edit_object
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        d = self._local_dir * self.distance
        for i, co in self._orig:
            bm.verts[i].co = co + d
        bmesh.update_edit_mesh(obj.data, loop_triangles=False,
                               destructive=False)

    def _header(self, context):
        txt = (f"Push In / Out: {self._typed}" if self._typed
               else f"Push In / Out: {self.distance:.4g}")
        context.area.header_text_set(
            txt + "   (drag right = away, left = towards you · Shift slow"
            " · Ctrl 0.1 steps · type a value · click / Enter confirm ·"
            " Esc cancel)")

    def _local(self, obj, world_dir):
        m = obj.matrix_world.inverted_safe().to_3x3()
        return m @ world_dir

    def execute(self, context):
        # Redo panel / F9: re-apply with the stored direction.
        obj = context.edit_object
        bm = bmesh.from_edit_mesh(obj.data)
        d = Vector(self.direction)
        if d.length_squared < 1e-12:
            return {'CANCELLED'}
        self._local_dir = self._local(obj, d)
        self._orig = [(v.index, v.co.copy()) for v in bm.verts
                      if v.select and not v.hide]
        self._apply(context)
        return {'FINISHED'}

    def invoke(self, context, event):
        obj = context.edit_object
        region, rv3d = _view_region(context)
        if rv3d is None:
            self.report({'ERROR'}, "Use it in a 3D view.")
            return {'CANCELLED'}
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        self._orig = [(v.index, v.co.copy()) for v in bm.verts
                      if v.select and not v.hide]
        if not self._orig:
            self.report({'WARNING'}, "Select skeleton vertices first.")
            return {'CANCELLED'}
        fwd = rv3d.view_rotation @ Vector((0.0, 0.0, -1.0))
        self.direction = fwd
        self._local_dir = self._local(obj, fwd)
        # Metres per pixel at the selection's depth, so the vertices
        # follow the mouse about 1:1 however far the view is.
        mw = obj.matrix_world
        c = sum((mw @ co for _i, co in self._orig), Vector()) \
            / len(self._orig)
        self._mpp = _metres_per_pixel(region, rv3d, c)
        self._x0 = event.mouse_x
        self._typed = ""
        self.distance = 0.0
        self._area = context.area
        self._header(context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        t = event.type
        if t in {'MOUSEMOVE', 'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_CTRL',
                 'RIGHT_CTRL'} and not self._typed:
            dx = event.mouse_x - self._x0
            dist = dx * self._mpp * (0.1 if event.shift else 1.0)
            if event.ctrl:
                dist = round(dist * 10.0) / 10.0
            self.distance = dist
            self._apply(context)
            self._header(context)
            return {'RUNNING_MODAL'}
        if event.value == 'PRESS':
            num = {'ZERO': "0", 'ONE': "1", 'TWO': "2", 'THREE': "3",
                   'FOUR': "4", 'FIVE': "5", 'SIX': "6", 'SEVEN': "7",
                   'EIGHT': "8", 'NINE': "9", 'NUMPAD_0': "0",
                   'NUMPAD_1': "1", 'NUMPAD_2': "2", 'NUMPAD_3': "3",
                   'NUMPAD_4': "4", 'NUMPAD_5': "5", 'NUMPAD_6': "6",
                   'NUMPAD_7': "7", 'NUMPAD_8': "8", 'NUMPAD_9': "9",
                   'PERIOD': ".", 'NUMPAD_PERIOD': ".", 'MINUS': "-",
                   'NUMPAD_MINUS': "-"}.get(t)
            if num is not None or t == 'BACK_SPACE':
                if t == 'BACK_SPACE':
                    self._typed = self._typed[:-1]
                elif num == "-":
                    self._typed = (self._typed[1:]
                                   if self._typed.startswith("-")
                                   else "-" + self._typed)
                else:
                    self._typed += num
                try:
                    self.distance = float(self._typed) if self._typed \
                        not in ("", "-", ".", "-.") else 0.0
                except ValueError:
                    pass
                self._apply(context)
                self._header(context)
                return {'RUNNING_MODAL'}
        if t in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE'} \
                and event.value == 'PRESS':
            self._area.header_text_set(None)
            return {'FINISHED'}
        if t in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self.distance = 0.0
            self._apply(context)
            self._area.header_text_set(None)
            return {'CANCELLED'}
        if t in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
                 'TRACKPADPAN', 'TRACKPADZOOM'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}


def _metres_per_pixel(region, rv3d, world_point):
    from bpy_extras import view3d_utils as vu
    p2 = vu.location_3d_to_region_2d(region, rv3d, world_point)
    if p2 is None:
        return 0.01
    a = vu.region_2d_to_location_3d(region, rv3d, p2, world_point)
    b = vu.region_2d_to_location_3d(region, rv3d, p2 + Vector((1, 0)),
                                    world_point)
    return max((b - a).length, 1e-6)


classes = (
    ARANTOOLS_OT_TreeVertMulReset,
    ARANTOOLS_OT_TreeSelectMultiplied,
    ARANTOOLS_OT_TreePushView,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    _install_overlay()


def unregister():
    _remove_overlay()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
