"""Array (modeling pie): drag-to-adjust Blender's new Array modifier on the active object.

Uses the Essentials "Array" geometry-nodes modifier (Add Modifier > Generate > Array), not
"Array (Legacy)". The node group is appended from Blender's Essentials library once and
reused.

Line   (1 / V)  copies along one axis. Drag = offset, Scroll = count, X = axis,
                R = Relative (object widths) / Offset (meters).
Circle (2 / B)  copies in a full ring around the object's origin. Drag = radius,
                Scroll = count, X = central axis.
Curve  (3 / N)  copies along another selected curve object. Scroll = count.

A adds another array (next axis, for grids), Q cycles the arrays on the object,
Alt+A removes the current one. Shift = precise, Ctrl = snap.
LMB / Enter confirms, RMB / Esc puts every array back exactly as it was.
"""

import math
import os

import bpy
from mathutils import Vector


AXES = "XYZ"
GROUP_NAME = "Array"

# Socket identifiers of the Essentials "Array" node group (Blender 5.x).
S_SHAPE = "Socket_2"         # menu: Line / Circle / Curve / Transform
S_COUNT = "Socket_5"         # int
S_METHOD = "Socket_14"       # menu: Relative / Offset / Endpoint
S_TRANSLATION = "Socket_8"   # vector, meters (Offset / Endpoint methods)
S_REL_OFFSET = "Socket_21"   # vector, object widths (Relative method)
S_AXIS = "Socket_11"         # menu: X / Y / Z (circle central axis)
S_RADIUS = "Socket_6"        # float (circle)
S_CURVE = "Socket_27"        # object (curve shape)
_TOUCHED = (S_SHAPE, S_COUNT, S_METHOD, S_TRANSLATION, S_REL_OFFSET, S_AXIS, S_RADIUS, S_CURVE)


# ============================================================================
# Node group / modifier helpers
# ============================================================================

def _is_array_group(group):
    if group is None:
        return False
    ids = {item.identifier for item in group.interface.items_tree if item.item_type == 'SOCKET'}
    return all(s in ids for s in (S_SHAPE, S_COUNT, S_METHOD, S_REL_OFFSET, S_RADIUS))


def _is_array(mod):
    return mod.type == 'NODES' and _is_array_group(mod.node_group)


def _array_group():
    """The Essentials Array node group: reuse one already in the file, else append it."""
    for group in bpy.data.node_groups:
        if group.name.split(".")[0] == GROUP_NAME and _is_array_group(group):
            return group
    path = os.path.join(bpy.utils.system_resource('DATAFILES'),
                        "assets", "nodes", "geometry_nodes_essentials.blend")
    with bpy.data.libraries.load(path, link=False) as (_src, dst):
        dst.node_groups = [GROUP_NAME]
    group = dst.node_groups[0]
    if group is None:
        raise RuntimeError("Could not load the Array node group from Blender's Essentials.")
    return group


def _get(mod, sid):
    value = getattr(mod.properties.inputs, sid).value
    if hasattr(value, "__len__") and not isinstance(value, str):
        return tuple(value)
    return value


def _set(mod, sid, value):
    getattr(mod.properties.inputs, sid).value = value


def _local_size(obj):
    """Size of the object's own geometry (before modifiers), in local units.
    obj.bound_box can't be used: it already includes the array copies."""
    if obj.type == 'MESH' and obj.data.vertices:
        cos = [v.co for v in obj.data.vertices]
    else:
        cos = [Vector(c) for c in obj.bound_box]
    return Vector(max(c[i] for c in cos) - min(c[i] for c in cos) for i in range(3))


def _other_curve(context, obj):
    return next((o for o in context.selected_objects
                 if o is not obj and o.type == 'CURVE'), None)


# ============================================================================
# Operator
# ============================================================================

class ARANTOOLS_OT_array_drag(bpy.types.Operator):
    bl_idname = "arantools.array_drag"
    bl_label = "Array"
    bl_description = (
        "Add or adjust Blender's Array modifier on the active object: drag for the offset, "
        "scroll for the count. 1 = Line, 2 = Circle, 3 = Curve, X = axis, A = add another"
    )
    bl_options = {'REGISTER', 'UNDO', 'GRAB_CURSOR', 'BLOCKING'}

    shape: bpy.props.EnumProperty(
        name="Shape", default='Line',
        items=[('Line', "Line", ""), ('Circle', "Circle", ""), ('Curve', "Curve", "")])
    count: bpy.props.IntProperty(name="Count", default=2, min=1, max=10000)
    axis: bpy.props.EnumProperty(
        name="Axis", default='X', items=[('X', "X", ""), ('Y', "Y", ""), ('Z', "Z", "")])
    offset: bpy.props.FloatProperty(
        name="Offset", default=1.0,
        description="Line: object widths (relative) or meters. Circle: radius")
    relative: bpy.props.BoolProperty(name="Relative", default=True)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.type in {'MESH', 'CURVE'}
                and context.mode in {'OBJECT', 'EDIT_MESH', 'EDIT_CURVE'})

    # ── Modifier <-> operator values ─────────────────────────────────────────
    def _read(self, mod):
        shape = _get(mod, S_SHAPE)
        self.shape = shape if shape in {'Line', 'Circle', 'Curve'} else 'Line'
        self.count = _get(mod, S_COUNT)
        if self.shape == 'Circle':
            self.axis = _get(mod, S_AXIS)
            self.offset = _get(mod, S_RADIUS)
            return
        self.relative = _get(mod, S_METHOD) != 'Offset'
        vec = _get(mod, S_REL_OFFSET if self.relative else S_TRANSLATION)
        i = max(range(3), key=lambda k: abs(vec[k]))
        self.axis = AXES[i]
        self.offset = vec[i]

    def _write(self, obj, mod, context=None):
        _set(mod, S_SHAPE, self.shape)
        _set(mod, S_COUNT, self.count)
        if self.shape == 'Circle':
            _set(mod, S_AXIS, self.axis)
            _set(mod, S_RADIUS, max(self.offset, 0.0))
        elif self.shape == 'Curve':
            curve = _other_curve(context or bpy.context, obj)
            if curve is not None:
                _set(mod, S_CURVE, curve)
        else:
            vec = [0.0, 0.0, 0.0]
            vec[AXES.index(self.axis)] = self.offset
            if self.relative:
                _set(mod, S_METHOD, 'Relative')
                _set(mod, S_REL_OFFSET, vec)
            else:
                _set(mod, S_METHOD, 'Offset')
                _set(mod, S_TRANSLATION, vec)
        obj.update_tag()

    def _new_mod(self, obj):
        mod = obj.modifiers.new(GROUP_NAME, 'NODES')
        mod.node_group = _array_group()
        created = getattr(self, "_created_mods", None)
        if created is not None:
            created.append(mod.name)
        return mod

    # ── Non-interactive (redo panel / scripts) ───────────────────────────────
    def execute(self, context):
        obj = context.active_object
        mods = [m for m in obj.modifiers if _is_array(m)]
        mod = mods[-1] if mods else self._new_mod(obj)
        self._write(obj, mod, context)
        return {'FINISHED'}

    # ── Interactive ──────────────────────────────────────────────────────────
    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            return self.execute(context)
        obj = context.active_object
        self._obj = obj.name
        self._created_mods = []
        self._removed = []          # pre-existing arrays removed with Alt+A (hidden until confirm)
        self._message = ""

        # Snapshot every existing array so cancel can restore it.
        self._snap = {
            m.name: ({s: _get(m, s) for s in _TOUCHED}, m.show_viewport)
            for m in obj.modifiers if _is_array(m)}

        mods = self._arrays(obj)
        if mods:
            self._mod = mods[-1].name
            self._read(mods[-1])
        else:
            self._mod = self._new_mod(obj).name
            self.shape, self.count, self.axis, self.offset, self.relative = 'Line', 2, 'X', 1.0, True

        rv3d = context.region_data
        dist = rv3d.view_distance if rv3d is not None else 10.0
        scale = max(max(abs(s) for s in obj.matrix_world.to_scale()), 1e-6)
        self._px = max(dist, 1e-4) / 600.0 / scale            # local units per pixel
        self._step = 10.0 ** round(math.log10(self._px * 20.0))
        self._value = self.offset
        self._last_x = event.mouse_x

        self._update(context, event)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _arrays(self, obj):
        return [m for m in obj.modifiers if _is_array(m) and m.name not in self._removed]

    def _current(self):
        obj = bpy.data.objects[self._obj]
        return obj, obj.modifiers[self._mod]

    def _axis_size(self, obj):
        return max(_local_size(obj)[AXES.index(self.axis)], 1e-6)

    def _select_mod(self, name):
        obj = bpy.data.objects[self._obj]
        self._mod = name
        self._read(obj.modifiers[name])
        self._value = self.offset

    def _update(self, context, event):
        value = self._value
        if event.ctrl:
            step = 0.1 if (self.shape == 'Line' and self.relative) else self._step
            value = round(value / step) * step
        if self.shape == 'Circle':
            value = max(value, 0.0)
        self.offset = value
        obj, mod = self._current()
        self._write(obj, mod, context)

        arrays = self._arrays(obj)
        index = [m.name for m in arrays].index(self._mod) + 1
        text = f"Array {index}/{len(arrays)} [{self.shape}]   Count: {self.count}   "
        if self.shape == 'Line':
            unit = "Offset (relative)" if self.relative else "Offset (m)"
            text += f"Axis: {self.axis}   {unit}: {value:.4f}   |   Drag: offset   "
        elif self.shape == 'Circle':
            text += f"Axis: {self.axis}   Radius: {value:.4f}   |   Drag: radius   "
        else:
            text += "|   "
        text += "Scroll: count   1/2/3: line/circle/curve   "
        if self.shape != 'Curve':
            text += "X: axis   "
        if self.shape == 'Line':
            text += "R: relative/meters   "
        text += ("A: add array   Alt+A: remove   Q: next array   Shift: precise   Ctrl: snap   "
                 "LMB/Enter: confirm   RMB/Esc: cancel")
        if self._message:
            text = f"{self._message}   ||   {text}"
        context.area.header_text_set(text)
        context.area.tag_redraw()

    def modal(self, context, event):
        obj, mod = self._current()
        press = event.value == 'PRESS'

        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            if self.shape == 'Curve':
                self._last_x = event.mouse_x
                return {'RUNNING_MODAL'}
            dx = (event.mouse_x - self._last_x) * self._px
            self._last_x = event.mouse_x
            if self.shape == 'Line' and self.relative:
                dx /= self._axis_size(obj)
            self._value += dx * (0.1 if event.shift else 1.0)
            self._update(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            step = 1 if event.type == 'WHEELUPMOUSE' else -1
            self.count = min(max(self.count + step, 1), 10000)
            self._update(context, event)
            return {'RUNNING_MODAL'}

        self._message = ""
        if press and event.type == 'X' and self.shape != 'Curve':
            self.axis = AXES[(AXES.index(self.axis) + 1) % 3]
        elif press and event.type == 'R' and self.shape == 'Line':
            # Keep the copies where they are: convert between widths and meters.
            size = self._axis_size(obj)
            self._value = self._value * size if self.relative else self._value / size
            self.relative = not self.relative
        elif press and event.type in {'ONE', 'V'} and self.shape != 'Line':
            self.shape, self.axis, self.relative, self._value = 'Line', 'X', True, 1.0
        elif press and event.type in {'TWO', 'B'} and self.shape != 'Circle':
            self.shape = 'Circle'
            self.axis = 'Z'
            self._value = max(max(_local_size(obj)), 1e-3)
            self.count = max(self.count, 6)
        elif press and event.type in {'THREE', 'N'} and self.shape != 'Curve':
            if _other_curve(context, obj) is None:
                self._message = "Curve: also select a curve object first"
            else:
                self.shape = 'Curve'
        elif press and event.type == 'A' and event.alt:
            return self._remove_current(context, event)
        elif press and event.type == 'A':
            next_axis = AXES[(AXES.index(self.axis) + 1) % 3] if self.shape == 'Line' else 'X'
            self._mod = self._new_mod(obj).name
            self.shape, self.count, self.axis, self.relative = 'Line', 2, next_axis, True
            self._value = 1.0
        elif press and event.type == 'Q':
            names = [m.name for m in self._arrays(obj)]
            if len(names) > 1:
                self._select_mod(names[(names.index(self._mod) + 1) % len(names)])
        elif event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}:
            pass
        elif press and event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE'}:
            return self._confirm(context)
        elif press and event.type in {'RIGHTMOUSE', 'ESC'}:
            return self._cancel(context)
        elif event.type == 'MIDDLEMOUSE':
            return {'PASS_THROUGH'}
        else:
            return {'RUNNING_MODAL'}

        self._update(context, event)
        return {'RUNNING_MODAL'}

    def _remove_current(self, context, event):
        obj, mod = self._current()
        if self._mod in self._created_mods:
            obj.modifiers.remove(mod)
            self._created_mods.remove(self._mod)
        else:
            mod.show_viewport = False
            self._removed.append(self._mod)
        remaining = self._arrays(obj)
        if not remaining:
            return self._confirm(context)
        self._select_mod(remaining[-1].name)
        self._update(context, event)
        return {'RUNNING_MODAL'}

    def _confirm(self, context):
        obj = bpy.data.objects[self._obj]
        for name in self._removed:
            mod = obj.modifiers.get(name)
            if mod is not None:
                obj.modifiers.remove(mod)
        context.area.header_text_set(None)
        context.area.tag_redraw()
        return {'FINISHED'}

    def _cancel(self, context):
        obj = bpy.data.objects[self._obj]
        for name in self._created_mods:
            mod = obj.modifiers.get(name)
            if mod is not None:
                obj.modifiers.remove(mod)
        for name, (values, shown) in self._snap.items():
            mod = obj.modifiers.get(name)
            if mod is None:
                continue
            for sid, value in values.items():
                _set(mod, sid, value)
            mod.show_viewport = shown
        obj.update_tag()
        context.area.header_text_set(None)
        context.area.tag_redraw()
        return {'CANCELLED'}


classes = [ARANTOOLS_OT_array_drag]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
