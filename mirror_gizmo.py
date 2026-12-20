"""Interactive Mirror gizmo (launched from the modeling pie).

Six box-arrows (±X red, ±Y green, ±Z blue) appear on the active object. Clicking one mirrors
across that axis; the arrow picks which half is kept. The tool closes after one click; hold Shift
while clicking to keep it open and append more axes.

Modes (Ctrl + Scroll = short list, Alt + Scroll = full list, D = menu)
  MODIFIER       add a Mirror modifier, or toggle the axis on the existing one (default)
  NEWMODIFIER    always add a fresh Mirror modifier                       (A toggles)
  MODIFIERAPPLY  add a Mirror modifier and apply it straight away
  BISECT         cut the mesh at the plane, keep one half, fill the cut. No mirror
  BISECTMOD      cut the mesh at the plane, then mirror with a modifier
  SYMMETRY       destructive mesh Symmetrize
  FLIP           mirror-transform the object(s). No modifier              (F)

Selection
  1 object    mirrors across its own origin.
  2+ objects  the selected objects are mirrored across the ACTIVE object (which itself is
              left alone).

Advanced (Tab) unlocks orientation (W: Local / Global / View / Cursor; V = View) and pivot
(S: Active / Median / Cursor / Individual). Anything other than Local + Active is done with
an Empty used as the modifier's mirror object. X resets everything to default.
"""

from math import radians

import bpy
from mathutils import Matrix, Quaternion, Vector


MODES = [
    ('MODIFIER', "Modifier", "Add a Mirror modifier, or toggle the axis on the existing one"),
    ('NEWMODIFIER', "New Modifier", "Always add a new Mirror modifier"),
    ('MODIFIERAPPLY', "Modifier Apply", "Add a Mirror modifier and apply it"),
    ('BISECT', "Bisect", "Cut the mesh at the mirror plane and keep one half. No mirror"),
    ('BISECTMOD', "Bisect + Modifier", "Cut the mesh at the mirror plane, then mirror it"),
    ('SYMMETRY', "Symmetry", "Symmetrize the mesh (destructive)"),
    ('FLIP', "Flip", "Flip the object(s) over the axis. No modifier"),
]
MODES_SHORT = ['MODIFIER', 'MODIFIERAPPLY', 'BISECTMOD']
MODES_FULL = [m[0] for m in MODES]
ORIENTATIONS = ['LOCAL', 'GLOBAL', 'VIEW', 'CURSOR']
PIVOTS = ['ACTIVE', 'MEDIAN', 'CURSOR', 'INDIVIDUAL']

MIRRORABLE = {'MESH', 'CURVE'}
EMPTY_TAG = "arantools_mirror_empty"

AXIS_COLORS = ((1.0, 0.2, 0.322), (0.545, 0.863, 0.0), (0.157, 0.565, 1.0))
USED_COLOR = (0.4, 0.4, 0.4)


class ARANTOOLS_PG_MirrorGizmo(bpy.types.PropertyGroup):
    running: bpy.props.BoolProperty(default=False)
    modifier: bpy.props.StringProperty(default="")
    mode: bpy.props.EnumProperty(name="Mode", items=MODES, default='MODIFIER')
    advanced: bpy.props.BoolProperty(
        name="Advanced", default=False,
        description="Unlock orientation and pivot options")
    orientation: bpy.props.EnumProperty(
        name="Orientation", default='LOCAL',
        items=[('LOCAL', "Local", ""), ('GLOBAL', "Global", ""),
               ('VIEW', "View", ""), ('CURSOR', "Cursor", "")])
    pivot: bpy.props.EnumProperty(
        name="Pivot", default='ACTIVE',
        items=[('ACTIVE', "Active", ""), ('MEDIAN', "Median", ""),
               ('CURSOR', "Cursor", ""), ('INDIVIDUAL', "Individual", "")])
    include_active: bpy.props.BoolProperty(
        name="Include Active", default=False,
        description="With several objects selected, also mirror the active one")
    symmetrize_selected: bpy.props.BoolProperty(
        name="Symmetrize Selected Only", default=False,
        description="In Edit Mode, Symmetry only affects the selected geometry")


def _settings(context):
    return context.window_manager.arantools_mirror


def _tracked_object(context):
    """The object whose Mirror modifier the gizmo reflects: with exactly two objects selected
    it is the non-active one, otherwise the active object."""
    active = context.active_object
    selected = context.selected_objects
    if len(selected) == 2:
        others = [o for o in selected if o is not active]
        if others:
            return others[0]
    return active


def _tracked_modifier(obj, s):
    """The Mirror modifier being adjusted on `obj`: the remembered one, else the last one."""
    if obj is None or obj.type not in MIRRORABLE:
        return None
    mods = [m for m in obj.modifiers if m.type == 'MIRROR']
    if not mods:
        return None
    for m in mods:
        if m.name == s.modifier:
            return m
    return mods[-1]


def _xform(context, s):
    """World location + rotation (quaternion) of the mirror plane frame."""
    active = context.active_object
    obloc, obrot, _scale = active.matrix_world.decompose()
    if s.mode == 'SYMMETRY' or not s.advanced:
        return obloc, obrot

    if s.orientation == 'GLOBAL':
        rot = Quaternion()
    elif s.orientation == 'CURSOR':
        rot = context.scene.cursor.matrix.to_quaternion()
    elif s.orientation == 'VIEW' and context.region_data is not None:
        rot = context.region_data.view_rotation.copy()
    else:
        rot = obrot

    if s.pivot == 'CURSOR':
        loc = context.scene.cursor.location.copy()
    elif s.pivot == 'MEDIAN' and context.selected_objects:
        locs = [o.matrix_world.translation for o in context.selected_objects]
        loc = sum(locs, Vector()) / len(locs)
    else:
        loc = obloc
    return loc, rot


def _needs_empty(s):
    return s.advanced and (s.orientation in {'GLOBAL', 'VIEW', 'CURSOR'}
                           or s.pivot in {'MEDIAN', 'CURSOR'})


def _sort_weighted_normal_last(obj):
    mods = obj.modifiers
    for name in [m.name for m in mods if m.type == 'WEIGHTED_NORMAL']:
        idx = mods.find(name)
        if idx != len(mods) - 1:
            mods.move(idx, len(mods) - 1)


# ============================================================================
# The mirror action (one click on an arrow)
# ============================================================================

class ARANTOOLS_OT_mirror_axis(bpy.types.Operator):
    bl_idname = "arantools.mirror_axis"
    bl_label = "Mirror Axis"
    bl_description = "Mirror across this axis. Hold Shift to keep the gizmo open"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    axis: bpy.props.IntProperty(default=0, min=0, max=2)
    # True for the arrow pointing down the negative axis.
    negative: bpy.props.BoolProperty(default=False)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and context.mode in {'OBJECT', 'EDIT_MESH', 'EDIT_CURVE'}

    def invoke(self, context, event):
        result = self.execute(context)
        if not event.shift:
            _settings(context).running = False
        if context.area is not None:
            context.area.tag_redraw()
        return result

    # ── helpers ──────────────────────────────────────────────────────────────
    def _normal(self):
        n = Vector((0.0, 0.0, 0.0))
        n[self.axis] = 1.0 if self.negative else -1.0
        return n

    def _create_empty(self, context, s):
        active = context.active_object
        if s.mode != 'NEWMODIFIER':
            # Re-aiming an existing modifier: drop the empty we made for it earlier.
            mod = _tracked_modifier(active, s)
            old = mod.mirror_object if mod is not None else None
            if old is not None and old.type == 'EMPTY' and old.get(EMPTY_TAG):
                bpy.data.objects.remove(old, do_unlink=True)

        empty = bpy.data.objects.new("MirrorEmpty", None)
        empty[EMPTY_TAG] = True
        empty.empty_display_size = 0.5
        context.collection.objects.link(empty)
        loc, rot = _xform(context, s)
        empty.matrix_world = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
        empty.parent = active
        empty.matrix_parent_inverse = active.matrix_world.inverted()
        return empty

    def _mirror_mod(self, context, s, obj, mirror_object=None, new=False):
        axis = self.axis
        mod = None if new else _tracked_modifier(obj, s)
        if mod is None:
            new = True
            mod = obj.modifiers.new("Mirror", 'MIRROR')

        if new:
            for i in range(3):
                on = i == axis
                mod.use_axis[i] = on
                mod.use_bisect_axis[i] = on
                mod.use_bisect_flip_axis[i] = on and self.negative
        elif not mod.use_axis[axis]:
            mod.use_axis[axis] = True
            mod.use_bisect_axis[axis] = True
            mod.use_bisect_flip_axis[axis] = self.negative
        else:
            # Clicking an axis that is already on turns it off.
            mod.use_axis[axis] = False
            mod.use_bisect_axis[axis] = False
            mod.use_bisect_flip_axis[axis] = False

        mod.use_clip = True
        if mirror_object is not None:
            mod.mirror_object = mirror_object

        if obj is _tracked_object(context):
            s.modifier = mod.name

        if s.mode == 'MODIFIERAPPLY' and obj.type == 'MESH':
            was_edit = context.mode == 'EDIT_MESH'
            if was_edit:
                bpy.ops.object.mode_set(mode='OBJECT')
            with context.temp_override(object=obj, active_object=obj):
                bpy.ops.object.modifier_apply(modifier=mod.name)
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')

    def _flip(self, context, s):
        active = context.active_object
        if len(context.selected_objects) > 1 and not s.include_active:
            active.select_set(False)
        constraint = tuple(i == self.axis for i in range(3))
        orientation = s.orientation if s.advanced else 'LOCAL'
        pivot = s.pivot if s.advanced else 'ACTIVE'
        ts = context.scene.tool_settings
        saved = ts.transform_pivot_point
        ts.transform_pivot_point = {
            'ACTIVE': 'ACTIVE_ELEMENT', 'MEDIAN': 'MEDIAN_POINT',
            'CURSOR': 'CURSOR', 'INDIVIDUAL': 'INDIVIDUAL_ORIGINS'}[pivot]
        try:
            bpy.ops.transform.mirror(orient_type=orientation,
                                     orient_matrix_type=orientation,
                                     constraint_axis=constraint)
        finally:
            ts.transform_pivot_point = saved

    def _bisect(self, context, s, fill):
        active = context.active_object
        loc, rot = _xform(context, s)
        normal = self._normal()
        normal.rotate(rot)

        was_edit = context.mode == 'EDIT_MESH'
        if not was_edit:
            if not s.include_active and len(context.selected_objects) > 1:
                active.select_set(False)
                for obj in context.selected_objects:
                    context.view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=loc, plane_no=normal, use_fill=fill,
                            clear_inner=False, clear_outer=True)
        bpy.ops.mesh.select_all(action='DESELECT')
        if not was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
            context.view_layer.objects.active = active
            active.select_set(True)

    def _symmetry(self, context, s):
        direction = ('POSITIVE_' if not self.negative else 'NEGATIVE_') + "XYZ"[self.axis]
        was_edit = context.mode == 'EDIT_MESH'
        if not was_edit:
            bpy.ops.object.mode_set(mode='EDIT')
        if not was_edit or not s.symmetrize_selected:
            bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.symmetrize(direction=direction)
        bpy.ops.mesh.select_all(action='DESELECT')
        if not was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')

    # ── main ─────────────────────────────────────────────────────────────────
    def execute(self, context):
        s = _settings(context)
        active = context.active_object
        selected = list(context.selected_objects)
        mode = s.mode
        single = len(selected) <= 1

        if mode == 'FLIP':
            self._flip(context, s)
            return {'FINISHED'}

        if mode == 'SYMMETRY':
            if active.type != 'MESH':
                self.report({'WARNING'}, "Symmetry needs a mesh.")
                return {'CANCELLED'}
            self._symmetry(context, s)
            return {'FINISHED'}

        if mode in {'BISECT', 'BISECTMOD'}:
            if active.type != 'MESH' or any(o.type != 'MESH' for o in selected):
                self.report({'WARNING'}, "Bisect needs mesh objects only.")
                return {'CANCELLED'}
            self._bisect(context, s, fill=(mode == 'BISECT'))
            if mode == 'BISECT':
                return {'FINISHED'}

        # ── Modifier modes: MODIFIER / NEWMODIFIER / BISECTMOD / MODIFIERAPPLY ──
        new = mode in {'NEWMODIFIER', 'MODIFIERAPPLY'}
        empty = None
        mirror_object = active
        if _needs_empty(s):
            empty = self._create_empty(context, s)
            mirror_object = empty
        elif s.advanced and s.pivot == 'INDIVIDUAL':
            mirror_object = None
        local_self = s.orientation == 'LOCAL' and s.pivot in {'ACTIVE', 'INDIVIDUAL'}

        for obj in selected or [active]:
            if obj.type not in MIRRORABLE:
                continue
            if obj is active:
                if not s.advanced or local_self:
                    # The active object mirrors over its own origin.
                    if not (single or s.include_active):
                        continue
                    self._mirror_mod(context, s, obj, new=new)
                else:
                    if not (single or s.include_active or s.pivot != 'ACTIVE'):
                        continue
                    self._mirror_mod(context, s, obj, mirror_object=mirror_object, new=new)
            else:
                self._mirror_mod(context, s, obj, mirror_object=mirror_object, new=new)

            if obj.type == 'MESH' and mode != 'MODIFIERAPPLY':
                _sort_weighted_normal_last(obj)

        if empty is not None and mode == 'MODIFIERAPPLY':
            bpy.data.objects.remove(empty, do_unlink=True)
        return {'FINISHED'}


# ============================================================================
# Gizmo group: the six arrows
# ============================================================================

# (axis, negative, rotation angle, rotation axis) — an arrow gizmo points down its local +Z.
_ARROWS = (
    (0, False, 90, 'Y'), (0, True, -90, 'Y'),
    (1, False, -90, 'X'), (1, True, 90, 'X'),
    (2, False, 0, 'X'), (2, True, 180, 'X'),
)


class ARANTOOLS_GGT_mirror(bpy.types.GizmoGroup):
    bl_idname = "ARANTOOLS_GGT_mirror"
    bl_label = "Aran Mirror Gizmo"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT'}

    @classmethod
    def poll(cls, context):
        wm = context.window_manager
        s = getattr(wm, "arantools_mirror", None)
        if s is None or not s.running:
            return False
        obj = context.active_object
        return obj is not None and obj.type in (MIRRORABLE | {'EMPTY'})

    def setup(self, context):
        self.arrows = []
        for axis, negative, angle, rot_axis in _ARROWS:
            gz = self.gizmos.new("GIZMO_GT_arrow_3d")
            props = gz.target_set_operator("arantools.mirror_axis")
            props.axis = axis
            props.negative = negative
            gz.draw_style = 'BOX'
            gz.line_width = 3
            gz.scale_basis = 0.8
            gz.alpha = 0.5
            gz.alpha_highlight = 0.8
            self.arrows.append((gz, axis, Matrix.Rotation(radians(angle), 4, rot_axis)))
        self._colorize(None)

    def _colorize(self, mod):
        for gz, axis, _rot in self.arrows:
            used = mod is not None and mod.use_axis[axis]
            color = USED_COLOR if used else AXIS_COLORS[axis]
            gz.color = color
            gz.color_highlight = tuple(min(c * 1.6, 1.0) for c in color)

    def draw_prepare(self, context):
        s = _settings(context)
        active = context.active_object
        if active is None:
            return
        tracked = _tracked_object(context)
        mod = _tracked_modifier(tracked, s) if s.mode == 'MODIFIER' else None

        # A single object mirrored across another one: show the gizmo on that object.
        if (mod is not None and mod.mirror_object is not None
                and len(context.selected_objects) <= 1 and not s.advanced):
            loc, rot, _scale = mod.mirror_object.matrix_world.decompose()
        else:
            loc, rot = _xform(context, s)
        base = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()

        hide_z = s.advanced and s.orientation == 'VIEW' and s.mode != 'SYMMETRY'
        for gz, axis, arrow_rot in self.arrows:
            gz.matrix_basis = (base @ arrow_rot).normalized()
            gz.hide = hide_z and axis == 2
        self._colorize(mod)


# ============================================================================
# Options menu (D)
# ============================================================================

class ARANTOOLS_MT_mirror_options(bpy.types.Menu):
    bl_idname = "ARANTOOLS_MT_mirror_options"
    bl_label = "Mirror"

    def draw(self, context):
        s = _settings(context)
        layout = self.layout
        layout.label(text="Mode")
        layout.prop(s, "mode", expand=True)
        layout.separator()
        if s.advanced:
            layout.label(text="Orientation")
            layout.prop(s, "orientation", expand=True)
            layout.separator()
            layout.label(text="Pivot Point")
            layout.prop(s, "pivot", expand=True)
            layout.separator()
        layout.prop(s, "advanced", toggle=True, icon='ORIENTATION_GIMBAL')
        layout.prop(s, "include_active")
        layout.prop(s, "symmetrize_selected")


# ============================================================================
# The tool: shows the gizmo and handles the hotkeys until a click / exit
# ============================================================================

_PASS_THROUGH = {
    'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'LEFTMOUSE', 'MIDDLEMOUSE',
    'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'WHEELINMOUSE', 'WHEELOUTMOUSE',
    'TRACKPADPAN', 'TRACKPADZOOM', 'MOUSEROTATE', 'MOUSESMARTZOOM',
    'NDOF_MOTION', 'TIMER', 'TIMER0', 'TIMER1', 'TIMER2', 'TIMER_REPORT',
    'TIMERREGION', 'WINDOW_DEACTIVATE', 'NONE',
    'NUMPAD_0', 'NUMPAD_1', 'NUMPAD_2', 'NUMPAD_3', 'NUMPAD_4', 'NUMPAD_5',
    'NUMPAD_6', 'NUMPAD_7', 'NUMPAD_8', 'NUMPAD_9', 'NUMPAD_PERIOD',
    'NUMPAD_PLUS', 'NUMPAD_MINUS', 'NUMPAD_SLASH',
    'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_ALT', 'RIGHT_ALT',
}


class ARANTOOLS_OT_mirror_gizmo(bpy.types.Operator):
    bl_idname = "arantools.mirror_gizmo"
    bl_label = "Mirror"
    bl_description = (
        "Interactive mirror gizmo: click an arrow to mirror across that axis. "
        "Shift-click keeps it open. With several objects selected they are mirrored "
        "across the active one"
    )
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type in (MIRRORABLE | {'EMPTY'})
                and context.mode in {'OBJECT', 'EDIT_MESH', 'EDIT_CURVE'})

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            self.report({'WARNING'}, "Mirror gizmo needs a 3D View.")
            return {'CANCELLED'}
        s = _settings(context)
        mods = [m for m in getattr(_tracked_object(context), "modifiers", []) if m.type == 'MIRROR']
        s.modifier = mods[-1].name if mods else ""

        space = context.space_data
        self._area = context.area
        self._space = space
        self._restore = (space.show_gizmo, space.show_gizmo_context)
        space.show_gizmo = True
        space.show_gizmo_context = False

        s.running = True
        self._header(context)
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _header(self, context):
        s = _settings(context)
        mode = bpy.types.UILayout.enum_item_name(s, "mode", s.mode)
        text = f"Mirror: {mode}"
        if s.advanced:
            text += f"  |  {s.orientation.title()} / {s.pivot.title()}"
            if _needs_empty(s) and s.mode not in {'FLIP', 'SYMMETRY', 'BISECT'}:
                text += " (empty)"
        if len(context.selected_objects) >= 2 and s.mode in {'MODIFIER', 'NEWMODIFIER'}:
            text += "  |  across active"
        text += ("     Click arrow: mirror   Shift+Click: keep open   A: new modifier   "
                 "F: flip   Ctrl/Alt+Scroll: mode   D: menu   Tab: advanced   ")
        if s.advanced:
            text += "W: orientation   S: pivot   "
        text += "V: view   X: reset   RMB/Esc: exit"
        self._area.header_text_set(text)

    def _finish(self, context):
        s = _settings(context)
        s.running = False
        try:
            self._space.show_gizmo, self._space.show_gizmo_context = self._restore
            self._area.header_text_set(None)
            self._area.tag_redraw()
        except ReferenceError:
            pass
        return {'FINISHED'}

    def modal(self, context, event):
        s = _settings(context)
        if not s.running or context.active_object is None:
            return self._finish(context)
        if event.type in {'RIGHTMOUSE', 'ESC'}:
            if event.value == 'PRESS':
                return self._finish(context)
            return {'RUNNING_MODAL'}

        press = event.value == 'PRESS'
        handled = True
        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'} and (event.ctrl or event.alt):
            modes = MODES_FULL if event.alt else MODES_SHORT
            cur = s.mode if s.mode in modes else 'MODIFIER'
            step = 1 if event.type == 'WHEELUPMOUSE' else -1
            s.mode = modes[(modes.index(cur) + step) % len(modes)]
        elif event.type == 'TAB' and press:
            s.advanced = not s.advanced
        elif event.type == 'D' and press:
            bpy.ops.wm.call_menu(name=ARANTOOLS_MT_mirror_options.bl_idname)
        elif event.type == 'A' and press:
            s.mode = 'NEWMODIFIER' if s.mode == 'MODIFIER' else 'MODIFIER'
        elif event.type == 'F' and press:
            s.mode = 'FLIP'
        elif event.type == 'V' and press:
            s.advanced = True
            s.orientation = 'VIEW'
        elif event.type == 'W' and press and s.advanced:
            s.orientation = ORIENTATIONS[(ORIENTATIONS.index(s.orientation) + 1) % len(ORIENTATIONS)]
        elif event.type == 'S' and press and s.advanced:
            s.pivot = PIVOTS[(PIVOTS.index(s.pivot) + 1) % len(PIVOTS)]
        elif event.type == 'X' and press:
            s.mode = 'MODIFIER'
            s.orientation = 'LOCAL'
            s.pivot = 'ACTIVE'
        else:
            handled = False

        if handled:
            self._header(context)
            self._area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type in _PASS_THROUGH:
            if event.type in {'MOUSEMOVE', 'LEFTMOUSE'}:
                self._header(context)
            return {'PASS_THROUGH'}
        # Other keys are held back while the gizmo is up (RMB / Esc exits).
        return {'RUNNING_MODAL'}


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_PG_MirrorGizmo,
    ARANTOOLS_OT_mirror_axis,
    ARANTOOLS_MT_mirror_options,
    ARANTOOLS_OT_mirror_gizmo,
    ARANTOOLS_GGT_mirror,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.arantools_mirror = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_MirrorGizmo)


def unregister():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is not None and hasattr(wm, "arantools_mirror"):
        wm.arantools_mirror.running = False
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    if hasattr(bpy.types.WindowManager, "arantools_mirror"):
        del bpy.types.WindowManager.arantools_mirror
