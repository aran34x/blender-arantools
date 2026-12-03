"""Modeling pie menu (Shift + Q in the 3D View).

A Hard Ops-style radial menu for non-destructive modeling. First entry: Boolean.

Boolean workflow
----------------
Select the cutter(s), then the target last (the active object), and pick an operation from
the pie. For every cutter:

  * a Boolean modifier pointing at it is added to the target,
  * it is renamed to ``BOOL_<its name>``, displayed as wire and hidden from renders,
  * it is moved into the single ``BoolMeshes`` collection shared by every boolean shape.

Afterwards the cutters are left selected so they can be moved straight away.
"""

import bpy

from . import mirror_gizmo
from . import tube_tool
from . import array_tool
from . import edge_lining


BOOL_PREFIX = "BOOL_"
BOOL_COLLECTION = "BoolMeshes"
PIE_IDNAME = "ARANTOOLS_MT_modeling_pie"

_ADDON_KEYMAPS = []


# ============================================================================
# Boolean
# ============================================================================

def _bool_collection(context):
    """Get or create the single ``BoolMeshes`` collection that holds every boolean shape."""
    coll = bpy.data.collections.get(BOOL_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(BOOL_COLLECTION)
        coll.hide_render = True
    # Make sure it is reachable from this scene.
    scene_root = context.scene.collection
    if coll not in scene_root.children_recursive:
        scene_root.children.link(coll)
    return coll


def _move_to_collection(obj, coll):
    for c in list(obj.users_collection):
        if c is not coll:
            c.objects.unlink(obj)
    if obj.name not in coll.objects:
        coll.objects.link(obj)


class ARANTOOLS_OT_bool_shape(bpy.types.Operator):
    bl_idname = "arantools.bool_shape"
    bl_label = "Boolean"
    bl_description = (
        "Use the selected meshes as boolean shapes on the active mesh: adds a Boolean "
        "modifier per shape, renames the shape to BOOL_<name>, sets it to wire display "
        "and moves it to the BoolMeshes collection"
    )
    bl_options = {'REGISTER', 'UNDO'}

    operation: bpy.props.EnumProperty(
        name="Operation",
        items=[
            ('DIFFERENCE', "Difference", "Cut the shapes out of the active mesh"),
            ('UNION', "Union", "Add the shapes to the active mesh"),
            ('INTERSECT', "Intersect", "Keep only what is inside the shapes"),
        ],
        default='DIFFERENCE',
    )

    @classmethod
    def poll(cls, context):
        target = context.active_object
        if context.mode != 'OBJECT' or target is None or target.type != 'MESH':
            return False
        if not target.select_get():
            return False
        return any(o is not target and o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        target = context.active_object
        cutters = [o for o in context.selected_objects
                   if o is not target and o.type == 'MESH']
        if not cutters:
            self.report({'WARNING'}, "Select the boolean shape(s), then the target mesh last.")
            return {'CANCELLED'}

        coll = _bool_collection(context)

        for cutter in cutters:
            if not cutter.name.startswith(BOOL_PREFIX):
                cutter.name = BOOL_PREFIX + cutter.name
            mod = target.modifiers.new(name=cutter.name, type='BOOLEAN')
            mod.operation = self.operation
            mod.object = cutter

            cutter.display_type = 'WIRE'
            cutter.hide_render = True
            _move_to_collection(cutter, coll)

        # Leave the shapes selected (not the target) so they can be moved right away.
        target.select_set(False)
        context.view_layer.objects.active = cutters[-1]

        self.report({'INFO'}, f"{self.operation.title()}: {len(cutters)} shape(s) "
                              f"on {target.name} → {coll.name}")
        return {'FINISHED'}


# ============================================================================
# Solidify (drag to set thickness)
# ============================================================================

def _solidify_modifier(obj):
    """Return (modifier, created): the object's last Solidify modifier, or a new one."""
    for mod in reversed(obj.modifiers):
        if mod.type == 'SOLIDIFY':
            return mod, False
    mod = obj.modifiers.new(name="Solidify", type='SOLIDIFY')
    mod.use_even_offset = True
    mod.thickness = 0.0
    return mod, True


class ARANTOOLS_OT_solidify_drag(bpy.types.Operator):
    bl_idname = "arantools.solidify_drag"
    bl_label = "Solidify"
    bl_description = (
        "Add a Solidify modifier to the selected meshes (or reuse their existing one) and "
        "drag the mouse left/right to set the thickness"
    )
    bl_options = {'REGISTER', 'UNDO', 'GRAB_CURSOR', 'BLOCKING'}

    thickness: bpy.props.FloatProperty(
        name="Thickness", default=0.1, unit='LENGTH', subtype='DISTANCE',
        soft_min=-10.0, soft_max=10.0, min=-1e6, max=1e6,
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH'

    @staticmethod
    def _objects(context):
        objs = [o for o in context.selected_objects if o.type == 'MESH']
        active = context.active_object
        if active is not None and active.type == 'MESH' and active not in objs:
            objs.append(active)
        return objs

    # ── Non-interactive (redo panel / scripts) ───────────────────────────────
    def execute(self, context):
        for obj in self._objects(context):
            mod, _created = _solidify_modifier(obj)
            mod.thickness = self.thickness
        return {'FINISHED'}

    # ── Interactive ──────────────────────────────────────────────────────────
    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            return self.execute(context)

        # (object name, modifier name, created, original thickness)
        self._state = []
        for obj in self._objects(context):
            mod, created = _solidify_modifier(obj)
            self._state.append((obj.name, mod.name, created, mod.thickness))
        if not self._state:
            return {'CANCELLED'}

        # Start from the active object's current thickness (0 for a fresh modifier).
        active = context.active_object
        self._value = next((t for name, _m, _c, t in self._state if name == active.name),
                           self._state[0][3])
        self._last_x = event.mouse_x

        # Thickness per pixel follows the zoom level, so the drag feels the same at any scale.
        rv3d = context.region_data
        dist = rv3d.view_distance if rv3d is not None else 10.0
        self._px = max(dist, 1e-4) / 600.0
        # Ctrl-snap increment: a round number about 20 pixels wide.
        import math
        self._snap = 10.0 ** round(math.log10(self._px * 20.0))

        self._apply(context, event)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _mods(self):
        for obj_name, mod_name, created, original in self._state:
            obj = bpy.data.objects.get(obj_name)
            mod = obj.modifiers.get(mod_name) if obj is not None else None
            if mod is not None:
                yield obj, mod, created, original

    def _apply(self, context, event):
        value = self._value
        if event.ctrl:
            value = round(value / self._snap) * self._snap
        self.thickness = value
        for _obj, mod, _created, _original in self._mods():
            mod.thickness = value
        context.area.header_text_set(
            f"Solidify: {value:.4f}   |   Drag: thickness   Shift: precise   "
            f"Ctrl: snap ({self._snap:g})   LMB/Enter: confirm   RMB/Esc: cancel"
        )
        context.area.tag_redraw()

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            delta = (event.mouse_x - self._last_x) * self._px
            self._last_x = event.mouse_x
            self._value += delta * (0.1 if event.shift else 1.0)
            self._apply(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}:
            self._apply(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE'} and event.value == 'PRESS':
            context.area.header_text_set(None)
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            for obj, mod, created, original in list(self._mods()):
                if created:
                    obj.modifiers.remove(mod)
                else:
                    mod.thickness = original
            context.area.header_text_set(None)
            context.area.tag_redraw()
            return {'CANCELLED'}

        # Let the view be navigated while dragging.
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}


# ============================================================================
# Pie menu
# ============================================================================

class ARANTOOLS_MT_modeling_pie(bpy.types.Menu):
    bl_idname = PIE_IDNAME
    bl_label = "Aran Modeling"

    def draw(self, context):
        pie = self.layout.menu_pie()
        # Slot order: West, East, South, North, NW, NE, SW, SE
        pie.operator("arantools.bool_shape", text="Difference",
                     icon='SELECT_SUBTRACT').operation = 'DIFFERENCE'
        pie.operator("arantools.bool_shape", text="Union",
                     icon='SELECT_EXTEND').operation = 'UNION'
        pie.operator("arantools.bool_shape", text="Intersect",
                     icon='SELECT_INTERSECT').operation = 'INTERSECT'
        pie.operator("arantools.solidify_drag", text="Solidify", icon='MOD_SOLIDIFY')
        pie.operator("arantools.mirror_gizmo", text="Mirror", icon='MOD_MIRROR')
        pie.operator("arantools.edges_to_tube", text="Tube", icon='MESH_CYLINDER')
        pie.operator("arantools.array_drag", text="Array", icon='MOD_ARRAY')
        pie.operator("arantools.edge_lining", text="Edge Lining", icon='MOD_SOLIDIFY')


# ============================================================================
# Keymap: Shift + Q
# ============================================================================

def _register_keymaps():
    _unregister_keymaps()
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None or wm.keyconfigs.addon is None:
        return
    km = wm.keyconfigs.addon.keymaps.new(name="3D View", space_type='VIEW_3D')
    kmi = km.keymap_items.new("wm.call_menu_pie", 'Q', 'PRESS',
                              shift=True, head=True)
    kmi.properties.name = PIE_IDNAME
    _ADDON_KEYMAPS.append((km, kmi))


def _unregister_keymaps():
    for km, kmi in reversed(_ADDON_KEYMAPS):
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _ADDON_KEYMAPS.clear()


# ============================================================================
# Registration
# ============================================================================

classes = [
    edge_lining.ARANTOOLS_OT_edge_lining,
    edge_lining.ARANTOOLS_OT_realize_edge_lining,
    ARANTOOLS_OT_bool_shape,
    ARANTOOLS_OT_solidify_drag,
    ARANTOOLS_MT_modeling_pie,
]


def register():
    # Blender restricts bpy.data while enabling an add-on.
    bpy.app.timers.register(edge_lining.upgrade_realize_inputs, first_interval=0.0)
    bpy.app.handlers.load_post.append(edge_lining.upgrade_realize_inputs)
    mirror_gizmo.register()
    tube_tool.register()
    array_tool.register()
    for cls in classes:
        bpy.utils.register_class(cls)
    _register_keymaps()


def unregister():
    if bpy.app.timers.is_registered(edge_lining.upgrade_realize_inputs):
        bpy.app.timers.unregister(edge_lining.upgrade_realize_inputs)
    if edge_lining.upgrade_realize_inputs in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(edge_lining.upgrade_realize_inputs)
    _unregister_keymaps()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    array_tool.unregister()
    tube_tool.unregister()
    mirror_gizmo.unregister()
