"""Rescale Scene — uniformly rescale everything in the scene by a factor.

Each object keeps its own Scale property untouched. What changes:
  * positions  — object locations (and parent-inverse / Child Of offsets),
                 pose-bone locations, and their animation curves
  * the data   — mesh / curve / text / surface / metaball / lattice /
                 armature / hair curves / point cloud / grease pencil
                 geometry, plus the size-like settings of empties, cameras,
                 lights, light probes and speakers

Math: a uniform scale S about the pivot, conjugated through every matrix in
the hierarchy (S·M·S⁻¹), only scales each matrix's translation. So scaling
every local translation by s and every data block by s gives exactly the
same picture, scaled by s, with no object-level scale baked anywhere.

Modifiers are deliberately left alone (their distances are not rescaled).
"""

import bpy
from mathutils import Matrix, Vector
from bpy.props import FloatProperty, EnumProperty, BoolProperty, PointerProperty
from bpy.types import Operator, PropertyGroup


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------

def _mul_attrs(data, names, s):
    for n in names:
        if hasattr(data, n):
            try:
                setattr(data, n, getattr(data, n) * s)
            except Exception:
                pass


def _scale_attribute(attrs, name, s):
    """Scale a FLOAT_VECTOR or FLOAT attribute in place."""
    attr = attrs.get(name) if attrs is not None else None
    if attr is None or len(attr.data) == 0:
        return
    n = len(attr.data)
    if attr.data_type == 'FLOAT_VECTOR':
        buf = [0.0] * (n * 3)
        attr.data.foreach_get('vector', buf)
        attr.data.foreach_set('vector', [v * s for v in buf])
    elif attr.data_type == 'FLOAT':
        buf = [0.0] * n
        attr.data.foreach_get('value', buf)
        attr.data.foreach_set('value', [v * s for v in buf])


def _fcurves_for(action, slot):
    """FCurves of an action for one slot (slotted actions, Blender 4.4+),
    falling back to the legacy flat list."""
    if action is None:
        return []
    try:
        from bpy_extras.anim_utils import action_get_channelbag_for_slot
        if slot is not None:
            bag = action_get_channelbag_for_slot(action, slot)
            return list(bag.fcurves) if bag is not None else []
    except Exception:
        pass
    legacy = getattr(action, "fcurves", None)
    return list(legacy) if legacy is not None else []


def _actions_of(id_block):
    """(action, slot) pairs used by an ID's animation: active + NLA strips."""
    ad = getattr(id_block, "animation_data", None)
    if ad is None:
        return []
    out = []
    if ad.action is not None:
        out.append((ad.action, getattr(ad, "action_slot", None)))
    for track in ad.nla_tracks:
        for strip in track.strips:
            if strip.action is not None:
                out.append((strip.action, getattr(strip, "action_slot", None)))
    return out


def _scale_fcurve(fc, s, offset=0.0):
    for kp in fc.keyframe_points:
        kp.co.y = kp.co.y * s + offset
        kp.handle_left.y = kp.handle_left.y * s + offset
        kp.handle_right.y = kp.handle_right.y * s + offset
    fc.update()


def _is_translation_path(path):
    if path in ("location", "delta_location"):
        return True
    return path.startswith("pose.bones[") and path.endswith("].location")


# ----------------------------------------------------------------------------
# Data-block scaling (each data block is scaled once even if shared)
# ----------------------------------------------------------------------------

def _scale_data(obj, s, done, report):
    data = obj.data
    if data is None:
        return
    key = data.as_pointer()
    if key in done:
        return
    done.add(key)
    if data.library is not None:
        report.append(f"skipped linked data '{data.name}'")
        return

    M = Matrix.Scale(s, 4)
    t = obj.type

    if t == 'MESH':
        data.transform(M, shape_keys=True)
        data.update()

    elif t in {'CURVE', 'SURFACE'}:
        data.transform(M, shape_keys=True)
        _mul_attrs(data, ("bevel_depth", "extrude", "offset"), s)
        data.update_tag()

    elif t == 'FONT':
        _mul_attrs(data, ("size", "offset_x", "offset_y", "extrude",
                          "bevel_depth", "offset"), s)
        for box in data.text_boxes:
            _mul_attrs(box, ("x", "y", "width", "height"), s)

    elif t == 'META':
        for el in data.elements:
            el.co = el.co * s
            _mul_attrs(el, ("radius", "size_x", "size_y", "size_z"), s)
        _mul_attrs(data, ("resolution", "render_resolution"), s)

    elif t == 'LATTICE':
        try:
            data.transform(M, shape_keys=True)
        except TypeError:
            data.transform(M)

    elif t == 'ARMATURE':
        data.transform(M)
        for b in data.bones:
            _mul_attrs(b, ("head_radius", "tail_radius", "envelope_distance"), s)

    elif t == 'CURVES':
        _scale_attribute(data.attributes, "position", s)
        _scale_attribute(data.attributes, "radius", s)
        data.update_tag()

    elif t == 'POINTCLOUD':
        _scale_attribute(data.attributes, "position", s)
        _scale_attribute(data.attributes, "radius", s)
        data.update_tag()

    elif t == 'GREASEPENCIL':
        seen = set()
        for layer in data.layers:
            for frame in layer.frames:
                dr = getattr(frame, "drawing", None)
                if dr is None or dr.as_pointer() in seen:
                    continue
                seen.add(dr.as_pointer())
                _scale_attribute(dr.attributes, "position", s)
                _scale_attribute(dr.attributes, "radius", s)
                if hasattr(dr, "tag_positions_changed"):
                    dr.tag_positions_changed()
        data.update_tag()

    elif t == 'CAMERA':
        _mul_attrs(data, ("clip_start", "clip_end", "ortho_scale", "display_size"), s)
        _mul_attrs(data.dof, ("focus_distance",), s)

    elif t == 'LIGHT':
        _mul_attrs(data, ("shadow_soft_size", "size", "size_y",
                          "cutoff_distance", "shadow_buffer_clip_start"), s)

    elif t == 'LIGHT_PROBE':
        _mul_attrs(data, ("influence_distance", "clip_start", "clip_end",
                          "data_display_size"), s)

    elif t == 'SPEAKER':
        _mul_attrs(data, ("distance_reference", "distance_max"), s)

    elif t == 'VOLUME':
        report.append(f"volume '{obj.name}': VDB grids can't be rescaled")


def _scale_light_power(obj, s, done):
    """Keep lit look: irradiance falls off with 1/d², so power × s²."""
    if obj.type != 'LIGHT' or obj.data is None or obj.data.library is not None:
        return
    key = ("power", obj.data.as_pointer())
    if key in done or obj.data.type == 'SUN':
        return
    done.add(key)
    obj.data.energy *= s * s


def _scale_constraints(constraints, s):
    for con in constraints:
        if hasattr(con, "inverse_matrix"):
            m = con.inverse_matrix.copy()
            m.translation = m.translation * s
            con.inverse_matrix = m
        if con.type == 'LIMIT_LOCATION':
            _mul_attrs(con, ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z"), s)
        elif con.type == 'LIMIT_DISTANCE':
            _mul_attrs(con, ("distance",), s)
        elif con.type == 'STRETCH_TO':
            _mul_attrs(con, ("rest_length",), s)


# ----------------------------------------------------------------------------
# Main routine
# ----------------------------------------------------------------------------

def rescale_scene(context, s, pivot, lights, viewports, animation):
    scene = context.scene
    report = []
    objs = list(scene.objects)
    obj_set = set(objs)
    # Offset added to root translations so scaling happens about the pivot.
    d = pivot * (1.0 - s)

    done_data = set()
    done_fc = set()

    def included(o):
        return o.library is None and not o.arantools_rescale_exclude

    for obj in objs:
        if obj.library is not None:
            report.append(f"skipped linked object '{obj.name}'")

    # Data shared between a rescaled and a skipped object: rescaled wins.
    data_users = {}
    for obj in objs:
        if obj.data is not None:
            data_users.setdefault(obj.data.as_pointer(), set()).add(included(obj))
    for obj in objs:
        if (obj.data is not None and included(obj)
                and len(data_users[obj.data.as_pointer()]) == 2
                and ("warn", obj.data.as_pointer()) not in done_data):
            done_data.add(("warn", obj.data.as_pointer()))
            report.append(f"'{obj.data.name}' is shared with a skipped object, "
                          f"so the skipped object changes size too")

    # Objects whose rescale state differs from their parent's: the plain
    # "scale every local translation" rule doesn't hold across that border,
    # so their parent-inverse gets solved afterwards to hit the target.
    # Data is scaled about each object's own origin (S), the world about the
    # pivot (A), so a rescaled object's new world matrix is A·W·S⁻¹.
    A = Matrix.Translation(d) @ Matrix.Scale(s, 4)
    S_inv = Matrix.Scale(1.0 / s, 4)
    boundary = []
    for obj in objs:
        p = obj.parent
        if p is not None and p in obj_set and included(obj) != included(p):
            W = obj.matrix_world.copy()
            target = A @ W @ S_inv if included(obj) else W
            depth, q = 0, p
            while q is not None:
                depth, q = depth + 1, q.parent
            boundary.append((depth, obj, target))

    for obj in objs:
        if not included(obj):
            continue
        # Root = nothing above it gets the same conjugation, so it gets the
        # pivot offset. A child of a skipped parent is fixed up later.
        is_root = obj.parent is None or obj.parent not in obj_set
        free_child = not is_root and not included(obj.parent)

        # ── Transform: scale translations only, never obj.scale ──────────
        obj.location = obj.location * s + (d if is_root else Vector())
        obj.delta_location = obj.delta_location * s
        if not is_root and not free_child:
            m = obj.matrix_parent_inverse.copy()
            m.translation = m.translation * s
            obj.matrix_parent_inverse = m

        _scale_constraints(obj.constraints, s)

        if obj.type == 'EMPTY':
            obj.empty_display_size *= s
        if obj.instance_type == 'COLLECTION' and obj.instance_collection:
            coll = obj.instance_collection
            if coll.library is None and ("coll", coll.as_pointer()) not in done_data:
                done_data.add(("coll", coll.as_pointer()))
                coll.instance_offset = coll.instance_offset * s

        if obj.pose is not None:
            for pb in obj.pose.bones:
                pb.location = pb.location * s
                _scale_constraints(pb.constraints, s)

        # ── Data ─────────────────────────────────────────────────────────
        _scale_data(obj, s, done_data, report)
        if lights:
            _scale_light_power(obj, s, done_data)

        # ── Animation ────────────────────────────────────────────────────
        if animation:
            for action, slot in _actions_of(obj):
                if action.library is not None:
                    continue
                for fc in _fcurves_for(action, slot):
                    if not _is_translation_path(fc.data_path):
                        continue
                    k = fc.as_pointer()
                    if k in done_fc:
                        continue
                    done_fc.add(k)
                    off = 0.0
                    if is_root and fc.data_path == "location" and 0 <= fc.array_index < 3:
                        off = d[fc.array_index]
                    _scale_fcurve(fc, s, off)

    # ── Border fix-up, parents first ────────────────────────────────────
    for _depth, obj, target in sorted(boundary, key=lambda b: b[0]):
        context.view_layer.update()
        local = obj.matrix_parent_inverse @ obj.matrix_basis
        parent_frame = obj.matrix_world @ local.inverted_safe()
        obj.matrix_parent_inverse = (parent_frame.inverted_safe() @ target
                                     @ obj.matrix_basis.inverted_safe())

    # ── World mist & 3D cursor ───────────────────────────────────────────
    world = scene.world
    if world is not None and world.library is None:
        _mul_attrs(world.mist_settings, ("start", "depth"), s)
    scene.cursor.location = scene.cursor.location * s + d

    # ── Viewports: keep the same framing ─────────────────────────────────
    if viewports:
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                if area.type != 'VIEW_3D':
                    continue
                for space in area.spaces:
                    if space.type != 'VIEW_3D':
                        continue
                    space.clip_start *= s
                    space.clip_end *= s
                    r3d = space.region_3d
                    if r3d is not None:
                        r3d.view_location = r3d.view_location * s + d
                        r3d.view_distance *= s
                area.tag_redraw()

    context.view_layer.update()
    return sum(1 for o in objs if included(o)), report


# ----------------------------------------------------------------------------
# Properties / operator / UI
# ----------------------------------------------------------------------------

class ARANTOOLS_PG_SceneRescale(PropertyGroup):
    factor: FloatProperty(
        name="Factor",
        description="Multiply every position and every mesh/data size in the scene by this. "
                    "Object Scale values are left untouched",
        default=0.01, min=1e-6, soft_min=0.001, soft_max=1000.0, precision=4,
    )
    pivot: EnumProperty(
        name="Pivot",
        items=[
            ('ORIGIN', "World Origin", "Scale about (0, 0, 0)"),
            ('CURSOR', "3D Cursor", "Scale about the 3D cursor"),
        ],
        default='ORIGIN',
    )
    scale_animation: BoolProperty(
        name="Animation",
        description="Scale location keyframes of objects and pose bones too",
        default=True,
    )
    compensate_lights: BoolProperty(
        name="Light Power",
        description="Multiply point/spot/area light power by factor² so lighting looks the same "
                    "at the new size (sun lights are unaffected)",
        default=True,
    )
    adjust_viewports: BoolProperty(
        name="Viewports",
        description="Scale the 3D viewports' view distance and clip range so the framing stays the same",
        default=True,
    )


class ARANTOOLS_OT_rescale_scene(Operator):
    bl_idname = "arantools.rescale_scene"
    bl_label = "Rescale Scene"
    bl_description = ("Rescale everything in the scene by the factor: object positions and the "
                      "mesh/data inside each object. Each object keeps its own Scale value. "
                      "Modifiers are not adjusted")
    bl_options = {'REGISTER', 'UNDO'}

    factor: FloatProperty(name="Factor", default=0.0, min=0.0,
                          description="Override factor (0 = use the panel value)")

    def execute(self, context):
        props = context.scene.arantools_scene_rescale
        s = self.factor if self.factor > 0.0 else props.factor
        if s <= 0.0:
            self.report({'ERROR'}, "Factor must be positive")
            return {'CANCELLED'}
        if abs(s - 1.0) < 1e-9:
            self.report({'INFO'}, "Factor is 1, nothing to do")
            return {'CANCELLED'}

        if context.mode != 'OBJECT':
            try:
                bpy.ops.object.mode_set(mode='OBJECT')
            except Exception:
                self.report({'ERROR'}, "Switch to Object Mode first")
                return {'CANCELLED'}

        pivot = (context.scene.cursor.location.copy() if props.pivot == 'CURSOR'
                 else Vector((0.0, 0.0, 0.0)))
        n, notes = rescale_scene(context, s, pivot,
                                 lights=props.compensate_lights,
                                 viewports=props.adjust_viewports,
                                 animation=props.scale_animation)
        for line in notes:
            print(f"[AranTools] Rescale Scene: {line}")
        msg = f"Rescaled {n} objects by {s:g}"
        if notes:
            msg += f" ({len(notes)} warnings, see System Console)"
            self.report({'WARNING'}, msg)
        else:
            self.report({'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_rescale_set_skip(Operator):
    bl_idname = "arantools.rescale_set_skip"
    bl_label = "Set Rescale Skip"
    bl_description = "Mark the selected objects to be skipped by (or included in) Rescale Scene"
    bl_options = {'REGISTER', 'UNDO'}

    skip: BoolProperty(default=True)

    @classmethod
    def poll(cls, context):
        return bool(context.selected_objects)

    def execute(self, context):
        for o in context.selected_objects:
            o.arantools_rescale_exclude = self.skip
        return {'FINISHED'}


class ARANTOOLS_OT_rescale_select_skipped(Operator):
    bl_idname = "arantools.rescale_select_skipped"
    bl_label = "Select Skipped"
    bl_description = "Select every object in the scene that Rescale Scene will skip"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        found = 0
        for o in context.scene.objects:
            sel = o.arantools_rescale_exclude and o.visible_get()
            try:
                o.select_set(sel)
            except RuntimeError:
                continue
            found += sel
        self.report({'INFO'}, f"{found} skipped object(s) selected")
        return {'FINISHED'}


def draw_ui(layout, context):
    props = context.scene.arantools_scene_rescale
    col = layout.column(align=True)
    col.prop(props, "factor")
    row = col.row(align=True)
    for v in (0.01, 0.1, 10.0, 100.0):
        op = row.operator("arantools.rescale_scene", text=f"×{v:g}")
        op.factor = v
    layout.prop(props, "pivot", expand=True)
    row = layout.row(align=True)
    row.prop(props, "scale_animation", toggle=True)
    row.prop(props, "compensate_lights", toggle=True)
    row.prop(props, "adjust_viewports", toggle=True)

    # ── Per-object skip ──────────────────────────────────────────────────
    box = layout.box()
    skipped = sum(1 for o in context.scene.objects if o.arantools_rescale_exclude)
    box.label(text=f"Skipped objects: {skipped}", icon='HIDE_ON' if skipped else 'HIDE_OFF')
    ob = context.active_object
    if ob is not None:
        box.prop(ob, "arantools_rescale_exclude", text=f"Skip '{ob.name}'")
    row = box.row(align=True)
    row.operator("arantools.rescale_set_skip", text="Skip Selected", icon='HIDE_ON').skip = True
    row.operator("arantools.rescale_set_skip", text="Include Selected", icon='HIDE_OFF').skip = False
    box.operator("arantools.rescale_select_skipped", icon='RESTRICT_SELECT_OFF')

    big = layout.row()
    big.scale_y = 1.4
    op = big.operator("arantools.rescale_scene", icon='FULLSCREEN_ENTER',
                      text=f"Rescale Scene ×{props.factor:g}")
    op.factor = 0.0
    layout.label(text="Object Scale values and modifiers stay as they are", icon='INFO')


classes = (
    ARANTOOLS_PG_SceneRescale,
    ARANTOOLS_OT_rescale_scene,
    ARANTOOLS_OT_rescale_set_skip,
    ARANTOOLS_OT_rescale_select_skipped,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_scene_rescale = PointerProperty(type=ARANTOOLS_PG_SceneRescale)
    bpy.types.Object.arantools_rescale_exclude = BoolProperty(
        name="Skip Rescale",
        description="Rescale Scene leaves this object exactly as it is: same world position, "
                    "same size, even if its parent or children get rescaled",
        default=False,
    )


def unregister():
    if hasattr(bpy.types.Object, "arantools_rescale_exclude"):
        del bpy.types.Object.arantools_rescale_exclude
    if hasattr(bpy.types.Scene, "arantools_scene_rescale"):
        del bpy.types.Scene.arantools_scene_rescale
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
