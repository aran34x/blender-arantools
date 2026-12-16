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


def _draw_lines(shader, coords, colors, width, viewport):
    if not coords:
        return
    from gpu_extras.batch import batch_for_shader
    batch = batch_for_shader(shader, 'LINES',
                             {"pos": coords, "color": colors})
    shader.bind()
    shader.uniform_float("viewportSize", viewport)
    shader.uniform_float("lineWidth", width)
    batch.draw(shader)


def _draw_points(shader, coords, colors, size):
    if not coords:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader
    gpu.state.point_size_set(size)
    batch = batch_for_shader(shader, 'POINTS',
                             {"pos": coords, "color": colors})
    shader.bind()
    batch.draw(shader)


def _dim_viewport(amount):
    import gpu
    from gpu_extras.batch import batch_for_shader
    sh = _shader(("UNIFORM_COLOR",))
    if sh is None:
        return
    with gpu.matrix.push_pop():
        with gpu.matrix.push_pop_projection():
            gpu.matrix.load_identity()
            gpu.matrix.load_projection_matrix(_identity())
            batch = batch_for_shader(
                sh, 'TRIS', {"pos": ((-1, -1, 0), (1, -1, 0), (1, 1, 0),
                                     (-1, -1, 0), (1, 1, 0), (-1, 1, 0))})
            sh.bind()
            sh.uniform_float("color", (0.0, 0.0, 0.0, amount))
            batch.draw(sh)


def _identity():
    from mathutils import Matrix
    return Matrix.Identity(4)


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

    line = _shader(("POLYLINE_FLAT_COLOR", "POLYLINE_SMOOTH_COLOR"))
    pts = _shader(("POINT_FLAT_COLOR", "FLAT_COLOR"))
    if line is None or pts is None:
        return
    region = context.region
    vp = (region.width, region.height)
    w = max(1.0, props.skel_view_width)

    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    gpu.state.depth_mask_set(False)
    try:
        if props.skel_view_dim > 0:
            _dim_viewport(props.skel_view_dim)
        _draw_lines(line, e_co, [_OUTLINE] * len(e_co), w + 2.5, vp)
        _draw_lines(line, e_co, e_col, w, vp)
        # Selected edges: wider, with a bright core.
        _draw_lines(line, s_co, [_OUTLINE] * len(s_co), w + 5.5, vp)
        _draw_lines(line, s_co, [_SEL] * len(s_co), w + 3.0, vp)
        _draw_lines(line, s_co, [_SEL_CORE] * len(s_co),
                    max(1.0, w * 0.45), vp)
        ps = w * 2.0 + 3.0
        _draw_points(pts, m_co, m_col, ps + 7.0)
        # Unselected vertices stay small and grey...
        _draw_points(pts, v_co, [_OUTLINE] * len(v_co), ps + 1.5)
        _draw_points(pts, v_co, v_col, ps - 1.0)
        # ...the root a bit bigger...
        _draw_points(pts, r_co, [_OUTLINE] * len(r_co), ps + 5.0)
        _draw_points(pts, r_co, [_ROOT] * len(r_co), ps + 2.5)
        # ...and the selection is a big dot with a white ring, drawn last.
        big = ps * props.skel_view_sel_size
        _draw_points(pts, sel_co, [_OUTLINE] * len(sel_co), big + 7.5)
        _draw_points(pts, sel_co, [_RING] * len(sel_co), big + 5.0)
        _draw_points(pts, sel_co, [_OUTLINE] * len(sel_co), big + 1.5)
        _draw_points(pts, sel_co, sel_col, big)
    finally:
        gpu.state.point_size_set(1.0)
        gpu.state.blend_set('NONE')
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(True)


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
