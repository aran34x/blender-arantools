"""Viewport landmark placement for a new character or a projected chain."""

import blf
import bpy
from bpy.props import EnumProperty, IntProperty
from bpy_extras import view3d_utils as view

from . import core, export, modules, ops
from .projection import Surface


def _remember_surface(rig, surface):
    refs = rig.aranrig.projection_meshes
    refs.clear()
    for obj in surface.objects:
        refs.add().obj = obj


def _meshes(context, rig):
    if rig and rig.aranrig.projection_mesh:
        return [rig.aranrig.projection_mesh]
    objects = [o for o in context.selected_objects if o.type == 'MESH']
    if rig and not objects:
        objects = [e.obj for e in rig.aranrig.projection_meshes
                   if e.obj and e.obj.type == 'MESH' and e.obj.visible_get()]
    if rig and not objects:
        objects = [o for o in export.bound_meshes(context, rig) if o.visible_get()]
    return objects


def active_hand(rig):
    """Resolve the hand on the selected side, including duplicated limbs."""
    eb = rig.data.edit_bones
    bone = eb.active
    if bone is None or not bone.name.startswith(('hand_ref',) + modules.FINGERS):
        return None
    _, marker, suffix = bone.name.partition('_ref')
    if not marker:
        return None
    hand = eb.get('hand_ref' + suffix)
    owners = core.guide_owner_map(rig)
    if hand and hand.name in owners and owners.get(bone.name) == owners[hand.name]:
        return hand
    return None


class ARANRIG_OT_auto_fingers(bpy.types.Operator):
    """Fit the active hand's finger guides to the mesh. X Mirror also fits the opposite hand"""
    bl_idname = "aranrig.auto_fingers"
    bl_label = "Auto Fingers"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        if rig is None or rig.mode != 'EDIT':
            return False
        return active_hand(rig) is not None

    def execute(self, context):
        rig = core.rig_of(context)
        arm = rig.data
        eb = arm.edit_bones
        hand = active_hand(rig)
        suffix = hand.name[len('hand_ref'):]
        chains = []
        for finger in modules.FINGERS:
            names = [f"{finger}{i}_ref{suffix}" for i in range(1, 4)]
            if all(name in eb for name in names):
                chains.append(names)
        if not chains:
            self.report({'WARNING'}, "Set Fingers on the arm before fitting the hand")
            return {'CANCELLED'}
        objects = _meshes(context, rig)
        if not objects:
            self.report({'WARNING'}, "Choose a Mesh above Auto Fingers using the dropdown or eyedropper")
            return {'CANCELLED'}
        matrix = rig.matrix_world
        inverse = matrix.inverted_safe()
        wrist, palm = matrix @ hand.head, matrix @ hand.tail
        outer = matrix @ eb[chains[0][-1]].tail
        inner = matrix @ eb[chains[-1][-1]].tail if len(chains) > 1 else palm
        try:
            surface = Surface(context, objects)
            paths = surface.hand_paths(wrist, palm, outer - inner, len(chains))
        except core.RigError as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}

        updates = {}
        mirror = arm.use_mirror_x
        for names, path in zip(chains, paths):
            local = [inverse @ point for point in path]
            for name, head, tail in zip(names, local, local[1:]):
                if (head - tail).length < 1e-6:
                    self.report({'WARNING'}, "Finger joints overlap. Check the hand guide")
                    return {'CANCELLED'}
                updates[name] = (head, tail)
                other = core.other_side(rig, name)
                if mirror and other and other in eb:
                    updates[other] = ((-head.x, head.y, head.z), (-tail.x, tail.y, tail.z))
        arm.use_mirror_x = False
        try:
            for name, (head, tail) in updates.items():
                b = eb[name]
                if b.use_connect and b.parent and '_base_ref' in b.parent.name:
                    b.parent.tail = head
                b.head, b.tail = head, tail
        finally:
            arm.use_mirror_x = mirror
        self.report({'INFO'}, f"Fitted {len(updates)//3} fingers. Check guides before rebuilding")
        return {'FINISHED'}


def build(context, surface, points, kind, count, fingers, rig=None):
    """Return the editable rig and any recommendations for checking the fit."""
    if kind == 'HUMAN':
        origin, size, guides, detected = surface.character(points, fingers)
        if any((b - a).length < surface.eps for a, b in guides.values()):
            raise core.RigError("Overlapping joints. Undo the last points and adjust placement")
        rig = ops.new_rig(context, 'HUMAN', size, placement=(origin, guides), fingers=fingers)
        _remember_surface(rig, surface)
        note = ("Check estimated finger guides where the scan could not separate digits"
                if detected < fingers - 1 else "")
        return rig, note

    path = surface.chain(points, count)
    if any((b - a).length < surface.eps for a, b in zip(path, path[1:])):
        raise core.RigError("Move the chain points farther apart")
    if rig is None:
        rig = ops.new_rig(context, 'EMPTY', surface.size)
        rig.location = path[0]
        context.view_layer.update()
        _remember_surface(rig, surface)
    inverse = rig.matrix_world.inverted_safe()
    local = [inverse @ p for p in path]
    a = rig.aranrig
    active = rig.data.edit_bones.active
    owner = core.guide_owner_map(rig).get(active.name) if active else None
    root = next((m.uid for m in a.modules if m.type == 'root'), "")
    m = ops.add_module(rig, kind, count=count, parent_uid=owner or root,
                       parent_slot=active.name if owner else "")
    for name, head, tail in zip(m.guides_store.splitlines(), local, local[1:]):
        bone = rig.data.edit_bones[name]
        bone.head, bone.tail = head, tail
    _, failed = core.rebuild(rig)
    core.set_stage(rig, 'EDIT')
    core.select_module(rig, a.active_module)
    return rig, ("Check chain settings for " + ", ".join(failed) if failed else "")


class ARANRIG_OT_points(bpy.types.Operator):
    """Click to place points. Orbit with MMB, focus the last point with F, Backspace to undo, Enter to build"""
    bl_idname = "aranrig.points"
    bl_label = "Rig From Points"
    bl_options = {'UNDO'}

    kind: EnumProperty(items=[('HUMAN', "Character", "Fit an upright character facing -Y"),
                              ('fk_chain', "Chain", "Place connected guides and choose behavior later")])

    @classmethod
    def poll(cls, context):
        return context.area and context.area.type == 'VIEW_3D' and (
            (context.mode == 'OBJECT' and any(o.type == 'MESH' for o in context.selected_objects))
            or (context.mode == 'EDIT_ARMATURE' and core.is_rig(context.active_object)))

    def invoke(self, context, event):
        self.rig = core.rig_of(context) if context.mode == 'EDIT_ARMATURE' else None
        if self.rig and self.kind == 'HUMAN':
            return {'CANCELLED'}
        objects = _meshes(context, self.rig)
        if not objects:
            self.report({'WARNING'}, "Choose a Mesh in Rig From Points" if self.rig else "Select a mesh")
            return {'CANCELLED'}
        try:
            self.surface = Surface(context, objects)
        except core.RigError as err:
            self.report({'WARNING'}, str(err))
            return {'CANCELLED'}
        self.area = context.area
        self.region = next(r for r in self.area.regions if r.type == 'WINDOW')
        self.rv = self.area.spaces.active.region_3d
        self.points = []
        self.message = ""
        wm = context.window_manager
        self.count = wm.aranrig_chain_count
        self.fingers = wm.aranrig_fingers
        self.labels = []
        if self.kind == 'HUMAN':
            tip = {0: "Hand tip", 1: "Palm tip", 2: "Index fingertip"}.get(
                self.fingers, "Middle fingertip")
            self.labels = ["Pelvis", "Neck base", "Shoulder", "Elbow", "Wrist", tip]
            if self.fingers:
                self.labels.append("Thumb tip")
            self.labels.extend(["Knee", "Ankle"])
        self.handle = bpy.types.SpaceView3D.draw_handler_add(self.draw_points, (), 'WINDOW', 'POST_PIXEL')
        wm.modal_handler_add(self)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def draw_points(self):
        if bpy.context.region != self.region:
            return
        def text(x, y, label, size, color):
            blf.size(0, size)
            blf.position(0, x, y, 0)
            blf.color(0, *color, 1)
            blf.draw(0, label)
        orange = (1, .65, .18)
        white = (1, 1, 1)
        blf.enable(0, blf.SHADOW)
        blf.shadow(0, 5, 0, 0, 0, 1)
        try:
            n = len(self.points)
            if self.labels:
                prompt = (f"{n+1}/{len(self.labels)}   {self.labels[n]}   ·   Use the same side"
                          if n < len(self.labels) else "Enter to build character")
            else:
                prompt = ("Chain start" if not n else "Next joint or tip") + f"   ·   {self.count} bones"
            text(72, 120, self.message or prompt, 18, orange)
            text(72, 94, "MMB orbit    Shift MMB pan    Wheel zoom    F focus last point", 14, white)
            text(72, 68, "Click to place    Backspace to undo    Enter to build    Esc to cancel", 14, white)
            for i, point in enumerate(self.points):
                xy = view.location_3d_to_region_2d(self.region, self.rv, point)
                if xy is not None:
                    text(xy.x - 7, xy.y - 7, "●", 20, orange)
                    text(xy.x + 10, xy.y + 4, self.labels[i] if self.labels else str(i+1), 13, white)
        finally:
            blf.disable(0, blf.SHADOW)

    def cancel(self, context):
        if self.handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
            self.area.tag_redraw()

    def modal(self, context, event):
        # Sidebar invocations can retain the UI region. Start native navigation
        # in the actual viewport so the drag receives its mouse moves there.
        if event.value != 'PRESS' or event.alt:
            return {'PASS_THROUGH'}
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            region = self.region
            if not (region.x <= event.mouse_x < region.x + region.width and
                    region.y <= event.mouse_y < region.y + region.height):
                return {'PASS_THROUGH'}
            with context.temp_override(area=self.area, region=region):
                if event.type != 'MIDDLEMOUSE':
                    bpy.ops.view3d.zoom('INVOKE_DEFAULT', delta=1 if event.type == 'WHEELUPMOUSE' else -1)
                elif event.shift:
                    bpy.ops.view3d.move('INVOKE_DEFAULT')
                elif event.ctrl:
                    bpy.ops.view3d.zoom('INVOKE_DEFAULT')
                else:
                    bpy.ops.view3d.rotate('INVOKE_DEFAULT')
            return {'RUNNING_MODAL'}
        if (event.type.startswith(('NUMPAD_', 'NDOF_', 'TRACKPAD', 'WHEEL'))
                and event.type != 'NUMPAD_ENTER') or event.type in {
                    'MOUSEROTATE', 'MOUSESMARTZOOM'}:
            return {'PASS_THROUGH'}
        self.area.tag_redraw()
        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self.cancel(context)
            return {'CANCELLED'}
        if event.type == 'BACK_SPACE' or (event.type == 'Z' and event.ctrl):
            self.message = ""
            if self.points:
                self.points.pop()
        elif event.type == 'F':
            if self.points:
                self.rv.view_location = self.points[-1]
                self.rv.view_distance = min(self.rv.view_distance, self.surface.size * .25)
                self.message = ""
            else:
                self.message = "Place a point first to focus on it."
        elif event.type == 'LEFTMOUSE':
            if self.labels and len(self.points) == len(self.labels):
                return {'RUNNING_MODAL'}
            region = self.region
            xy = event.mouse_x - region.x, event.mouse_y - region.y
            if not (0 <= xy[0] < region.width and 0 <= xy[1] < region.height):
                return {'RUNNING_MODAL'}
            ray = view.region_2d_to_vector_3d(region, self.rv, xy)
            origin = view.region_2d_to_origin_3d(region, self.rv, xy)
            p = self.surface.pick(origin, ray)
            self.message = ""
            if p is None:
                self.message = "Missed the selected mesh. Try again."
            elif self.points and (p - self.points[-1]).length < self.surface.eps:
                self.message = "Choose a different point."
            else:
                self.points.append(p)
        elif event.type in {'RET', 'NUMPAD_ENTER'}:
            if len(self.points) < (len(self.labels) or 2):
                self.message = "Place the remaining points first."
                return {'RUNNING_MODAL'}
            try:
                _, note = build(context, self.surface, self.points, self.kind,
                                self.count, self.fingers, self.rig)
            except core.RigError as err:
                self.message = str(err)
                return {'RUNNING_MODAL'}
            except Exception:
                self.cancel(context)
                raise
            self.cancel(context)
            self.report({'WARNING'} if note else {'INFO'}, note or "Check the guides in Edit Mode")
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


def register():
    bpy.types.WindowManager.aranrig_fingers = IntProperty(name="Fingers per hand", min=0, max=5, default=5)
    bpy.types.WindowManager.aranrig_chain_count = IntProperty(name="Bones", min=2, max=64, default=5)
    bpy.utils.register_class(ARANRIG_OT_points)
    bpy.utils.register_class(ARANRIG_OT_auto_fingers)


def unregister():
    bpy.utils.unregister_class(ARANRIG_OT_auto_fingers)
    bpy.utils.unregister_class(ARANRIG_OT_points)
    del bpy.types.WindowManager.aranrig_chain_count
    del bpy.types.WindowManager.aranrig_fingers
