"""Aran Rig: the panel.

One panel with five stages across the top (Edit | Skin | Look | Animate |
Export); only the current stage is drawn. draw_panel() is called by the Aran
Tools N-panel and by the Aran Tools window. Nothing is written during draw.
"""

import bpy
from bpy.types import Menu, UIList

from . import arp, core, modules, ops, shapes, templates
from . import props as P
from .icons import icon

STAGE_ICONS = {'EDIT': 'stage_edit', 'SKIN': 'stage_skin', 'LOOK': 'stage_look',
               'ANIMATE': 'stage_animate', 'EXPORT': 'stage_export'}
STAGE_HINT = {      # short: the N-panel is narrow
    'EDIT': "Place guides. Leaving Edit rebuilds.",
    'SKIN': "Bind meshes and paint weights.",
    'LOOK': "Groups, colours, control shapes.",
    'ANIMATE': "Switch limbs between IK and FK.",
    'EXPORT': "Export the character.",
}
SIDE_TEXT = {'C': "", 'L': "L", 'R': "R", 'LR': "L + R"}


def _op(layout, idname, text="", name=None, fallback='NONE', **kw):
    iv = icon(name) if name else 0
    if iv:
        return layout.operator(idname, text=text, icon_value=iv, **kw)
    return layout.operator(idname, text=text, icon=fallback, **kw)


def _label(layout, text, name=None, fallback='NONE'):
    iv = icon(name) if name else 0
    if iv:
        layout.label(text=text, icon_value=iv)
    else:
        layout.label(text=text, icon=fallback)


class ARANRIG_UL_modules(UIList):
    def draw_item(self, context, layout, data, item, icon_, active_data, active_prop, index):
        rig = item.id_data
        a = rig.aranrig
        cls = modules.TYPES.get(item.type)
        depth = getattr(self, "_depths", {}).get(item.uid)
        if depth is None:
            self._depths = core.depths(a)
            depth = self._depths.get(item.uid, 0)
        row = layout.row(align=True)
        for _ in range(depth):
            row.label(text="", icon='BLANK1')
        iv = icon(cls.icon) if cls else 0
        sub = row.row(align=True)
        sub.active = item.enabled
        if iv:
            sub.prop(item, "name", text="", emboss=False, icon_value=iv)
        else:
            sub.prop(item, "name", text="", emboss=False, icon='BONE_DATA')
        side = SIDE_TEXT.get(item.side, "")
        if side:
            s = row.row()
            s.alignment = 'RIGHT'
            s.label(text=side)
        if item.error:
            row.label(text="", icon='ERROR')
        if item.type != 'root':
            row.prop(item, "enabled", text="", emboss=False,
                     icon='CHECKBOX_HLT' if item.enabled else 'CHECKBOX_DEHLT')

    def filter_items(self, context, data, propname):
        self._depths = core.depths(data)
        return [], []


class ARANRIG_UL_groups(UIList):
    def draw_item(self, context, layout, data, item, icon_, active_data, active_prop, index):
        row = layout.row(align=True)
        if item.use_color:
            sw = row.row()
            sw.scale_x = 0.35
            sw.prop(item, "color", text="")
        row.prop(item, "name", text="", emboss=False)
        row.prop(item, "solo", text="", emboss=False,
                 icon='SOLO_ON' if item.solo else 'SOLO_OFF')
        row.prop(item, "locked", text="", emboss=False,
                 icon='RESTRICT_SELECT_ON' if item.locked else 'RESTRICT_SELECT_OFF')
        row.prop(item, "visible", text="", emboss=False,
                 icon='HIDE_OFF' if item.visible else 'HIDE_ON')


class ARANRIG_MT_add(Menu):
    bl_idname = "ARANRIG_MT_add"
    bl_label = "Add Part"

    def draw(self, context):
        layout = self.layout
        layout.label(text="Body")
        for t in modules.BODY_ORDER:
            cls = modules.TYPES[t]
            _op(layout, "aranrig.module_add", cls.label, cls.icon, 'BONE_DATA').type = t
        layout.separator()
        layout.label(text="Custom")
        for t in modules.CUSTOM_ORDER:
            cls = modules.TYPES[t]
            _op(layout, "aranrig.module_add", cls.label, cls.icon, 'BONE_DATA').type = t


class ARANRIG_MT_new(Menu):
    bl_idname = "ARANRIG_MT_new"
    bl_label = "New Rig"

    def draw(self, context):
        for key, label, _d in templates.TEMPLATE_ITEMS:
            _op(self.layout, "aranrig.new", label, 'aranrig', 'ARMATURE_DATA').template = key


class ARANRIG_MT_group_assign(Menu):
    bl_idname = "ARANRIG_MT_group_assign"
    bl_label = "Move to Group"

    def draw(self, context):
        rig = core.rig_of(context)
        if rig is None:
            return
        for g in rig.aranrig.groups:
            self.layout.operator("aranrig.group_assign", text=g.name).group = g.name
        self.layout.separator()
        self.layout.operator("aranrig.group_assign", text="Default Group").group = ""


class ARANRIG_MT_shapes(Menu):
    bl_idname = "ARANRIG_MT_shapes"
    bl_label = "Shape"

    def draw(self, context):
        for key, label, _d in shapes.SHAPE_ITEMS:
            self.layout.operator("aranrig.shape_set", text=label).shape = key


# ── the panel ──────────────────────────────────────────────────────────────

def draw_panel(layout, context):
    rig = core.rig_of(context)
    if rig is None:
        _draw_start(layout, context)
        return
    a = rig.aranrig
    stage = a.stage if a.stage in STAGE_ICONS else 'EDIT'

    if a.shape_edit_bone:                 # a control shape is open in Edit Mode
        box = layout.box()
        _label(box, "Editing a Shape", 'shape', 'MESH_CIRCLE')
        box.label(text=a.shape_edit_bone, icon='BONE_DATA')
        hint = box.column(align=True)
        hint.active = False
        hint.label(text="Move, scale or redraw its points.")
        row = box.row(align=True)
        row.scale_y = 1.6
        _op(row, "aranrig.shape_apply", "Apply Shape", 'rebuild', 'CHECKMARK').cancel = False
        row.operator("aranrig.shape_apply", text="Cancel", icon='X').cancel = True
        return

    head = layout.row(align=True)
    _label(head, rig.name, 'aranrig', 'ARMATURE_DATA')
    sub = head.row(align=True)
    sub.alignment = 'RIGHT'
    sub.menu("ARANRIG_MT_new", text="", icon='ADD')

    bar = layout.row(align=True)
    bar.scale_y = 1.6
    bar.scale_x = 2.0
    for key, _lab, _desc in P.STAGES:
        op = _op(bar, "aranrig.stage", "", STAGE_ICONS[key], 'DOT', depress=(key == stage))
        op.stage = key
    title = {k: lab for k, lab, _d in P.STAGES}[stage]
    info = layout.column(align=True)
    info.label(text=title)
    hint = info.row()
    hint.active = False
    hint.label(text="Kept as Auto-Rig Pro made it." if (a.source == 'ARP' and stage == 'EDIT')
               else STAGE_HINT[stage])

    if a.source == 'ARP' and stage == 'EDIT':
        _draw_edit_converted(layout, rig)
        return
    if stage == 'EDIT' and rig.mode != 'EDIT':
        box = layout.box()
        box.label(text="Edit Mode was left.", icon='INFO')
        row = box.row(align=True)
        _op(row, "aranrig.stage", "Back to Edit", 'stage_edit', 'EDITMODE_HLT').stage = 'EDIT'
        _op(row, "aranrig.stage", "Finish", 'rebuild', 'CHECKMARK').stage = 'ANIMATE'
        return
    if stage != 'EDIT' and rig.mode == 'EDIT':
        box = layout.box()
        box.label(text="The armature is in Edit Mode.", icon='INFO')
        row = box.row(align=True)
        _op(row, "aranrig.stage", "Edit the Guides", 'stage_edit', 'EDITMODE_HLT').stage = 'EDIT'
        _op(row, "aranrig.stage", "Leave", 'rebuild', 'CHECKMARK').stage = stage
        return

    {'EDIT': _draw_edit, 'SKIN': _draw_skin, 'LOOK': _draw_look,
     'ANIMATE': _draw_animate, 'EXPORT': _draw_export}[stage](layout, context, rig)


def _draw_edit_converted(layout, rig):
    a = rig.aranrig
    box = layout.box()
    _label(box, "Converted from Auto-Rig Pro", 'aranrig', 'ARMATURE_DATA')
    col = box.column(align=True)
    col.active = False
    col.label(text="Bones, names and mechanics are")
    col.label(text="Auto-Rig Pro's, kept exactly.")
    if a.convert_note:
        chk = box.column(align=True)
        if a.convert_note.startswith("CHANGED"):
            chk.alert = True
            _label(chk, a.convert_note, 'warn', 'ERROR')
        else:
            chk.label(text="Checked and unchanged:", icon='CHECKMARK')
            for part in a.convert_note.split(", "):
                chk.label(text=part, icon='BLANK1')
    note = box.column(align=True)
    note.active = False
    note.label(text="Proportions can't be edited here yet:")
    note.label(text="that would rebuild the mechanics.")


def _draw_start(layout, context):
    if arp.looks_like_arp(context.active_object):
        box = layout.box()
        _label(box, context.active_object.name, 'aranrig', 'ARMATURE_DATA')
        hint = box.column(align=True)
        hint.active = False
        hint.label(text="This is an Auto-Rig Pro rig.")
        hint.label(text="Converting keeps every bone, name,")
        hint.label(text="constraint, driver and animation.")
        row = box.row()
        row.scale_y = 1.6
        _op(row, "aranrig.convert_arp", "Convert to Aran Rig", 'rebuild', 'FILE_REFRESH')
        layout.separator()
    col = layout.column(align=True)
    _label(col, "Aran Rig", 'aranrig', 'ARMATURE_DATA')
    hint = col.column(align=True)
    hint.active = False
    hint.label(text="Select the character's meshes,")
    hint.label(text="then pick a starting rig.")
    col.separator()
    wm = context.window_manager
    layout.prop(wm, "aranrig_template")
    row = layout.row()
    row.scale_y = 1.6
    _op(row, "aranrig.new", "New Rig", 'aranrig', 'ARMATURE_DATA').template = wm.aranrig_template
    rigs = [ob for ob in context.view_layer.objects if core.is_rig(ob)]
    if rigs:
        layout.separator()
        info = layout.column(align=True)
        info.active = False
        info.label(text="Or select a rig in the viewport:")
        for ob in rigs[:8]:
            info.label(text=ob.name, icon='ARMATURE_DATA')


def _active_module(a):
    if 0 <= a.active_module < len(a.modules):
        return a.modules[a.active_module]
    return None


def _draw_edit(layout, context, rig):
    a = rig.aranrig
    try:
        changed = core.changed_modules(rig)
    except Exception:
        changed = []
    row = layout.row(align=True)
    if changed:
        names = [m.name for m in a.modules if m.uid in changed]
        text = (f"{len(names)} part" + ("s" if len(names) != 1 else "") + " changed: "
                + ", ".join(names[:3]) + ("…" if len(names) > 3 else ""))
        _label(row, text, 'rebuild', 'FILE_REFRESH')
    else:
        row.label(text="The rig is up to date", icon='CHECKMARK')

    box = layout.box()
    head = box.row(align=True)
    _label(head, "Parts", 'guides', 'BONE_DATA')
    row = box.row()
    row.template_list("ARANRIG_UL_modules", "", a, "modules", a, "active_module", rows=7)
    col = row.column(align=True)
    col.menu("ARANRIG_MT_add", text="", icon='ADD')
    col.operator("aranrig.module_remove", text="", icon='REMOVE')
    col.separator()
    col.operator("aranrig.module_duplicate", text="", icon='DUPLICATE')
    _op(col, "aranrig.module_mirror", "", 'mirror', 'MOD_MIRROR')
    _op(col, "aranrig.pick_parent", "", 'pick', 'EYEDROPPER')

    m = _active_module(a)
    if m is not None:
        _draw_module(layout, rig, m)

    tools = layout.box()
    _label(tools, "Tools", 'rebuild', 'TOOL_SETTINGS')
    row = tools.row(align=True)
    _op(row, "aranrig.rebuild", "Rebuild Now", 'rebuild', 'FILE_REFRESH').everything = False
    row.operator("aranrig.rebuild", text="Rebuild All").everything = True
    tools.prop(rig.data, "use_mirror_x", text="Mirror Guides While Editing")


def _draw_module(layout, rig, m):
    a = rig.aranrig
    cls = modules.TYPES.get(m.type)
    inst = core.instance(rig, m)
    if cls is None or inst is None:
        return
    box = layout.box()
    head = box.row(align=True)
    _label(head, f"{m.name}  ·  {cls.label}", cls.icon, 'BONE_DATA')
    if m.error:
        err = box.column(align=True)
        err.alert = True
        _label(err, "Could not build this part:", 'warn', 'ERROR')
        err.label(text=m.error)
    if m.type == 'root':
        box.prop(a, "size")
        note = box.column(align=True)
        note.active = False
        note.label(text="New parts and controls are sized from it.")
        return
    par = core.module_by_uid(a, m.parent_uid)
    row = box.row(align=True)
    where = par.name if par is not None else "Root"
    if m.parent_slot:
        where += "  ·  " + m.parent_slot.replace("_ref", "")
    row.label(text="On: " + where, icon='LINKED')
    _op(row, "aranrig.pick_parent", "", 'pick', 'EYEDROPPER')
    col = box.column()
    col.use_property_split = True
    col.use_property_decorate = False
    inst.draw_options(col)
    col.prop_search(m, "group", a, "groups", text="Group")
    if cls.has_def if hasattr(cls, "has_def") else True:
        col.prop(m, "export")
    col.prop(m, "show_advanced", icon='TRIA_DOWN' if m.show_advanced else 'TRIA_RIGHT',
             emboss=False)
    if m.show_advanced:
        col.prop(m, "shape_scale")
        col.prop(m, "enabled")


def _draw_view(layout, rig):
    row = layout.row(align=True)
    row.prop(rig.aranrig, "view", expand=True)


def _draw_skin(layout, context, rig):
    box = layout.box()
    _label(box, "Bind", 'bind', 'MOD_ARMATURE')
    hint = box.column(align=True)
    hint.active = False
    hint.label(text="Select the meshes, then the rig.")
    row = box.row()
    row.scale_y = 1.4
    _op(row, "aranrig.bind", "Bind Selected Meshes", 'bind', 'MOD_ARMATURE')
    _draw_view(layout, rig)
    note = layout.column(align=True)
    note.active = False
    note.label(text="Weight tools: Weight Tools tab.")


def _draw_groups(layout, rig, full):
    a = rig.aranrig
    box = layout.box()
    _label(box, "Groups", 'group', 'GROUP_BONE')
    row = box.row()
    row.template_list("ARANRIG_UL_groups", "", a, "groups", a, "active_group",
                      rows=max(3, min(len(a.groups), 8)))
    if not full:
        return box
    col = row.column(align=True)
    col.operator("aranrig.group_add", text="", icon='ADD')
    col.operator("aranrig.group_remove", text="", icon='REMOVE')
    col.separator()
    col.operator("aranrig.group_move", text="", icon='TRIA_UP').up = True
    col.operator("aranrig.group_move", text="", icon='TRIA_DOWN').up = False
    if 0 <= a.active_group < len(a.groups):
        g = a.groups[a.active_group]
        row = box.row(align=True)
        row.prop(g, "use_color")
        sub = row.row(align=True)
        sub.enabled = g.use_color
        sub.prop(g, "color", text="")
    box.menu("ARANRIG_MT_group_assign", text="Move Selected to Group", icon='FORWARD')
    return box


def _draw_look(layout, context, rig):
    a = rig.aranrig
    _draw_groups(layout, rig, True)

    box = layout.box()
    _label(box, "Side Colours", 'stage_look', 'COLOR')
    row = box.row(align=True)
    row.prop(a, "color_l", text="")
    row.prop(a, "color_c", text="")
    row.prop(a, "color_r", text="")
    names = box.row(align=True)
    names.active = False
    for t in ("Left", "Centre", "Right"):
        c = names.row()
        c.alignment = 'CENTER'
        c.label(text=t)

    box = layout.box()
    _label(box, "Control Shape", 'shape', 'MESH_CIRCLE')
    pb = context.active_pose_bone
    if pb is None or core.role_of(rig, pb.bone) != 'CTRL':
        hint = box.column()
        hint.active = False
        hint.label(text="Select one or more controls.")
        return
    box.label(text=pb.name, icon='BONE_DATA')
    row = box.row(align=True)
    row.scale_y = 1.4
    _op(row, "aranrig.shape_edit", "Edit Shape", 'shape', 'EDITMODE_HLT')
    _op(row, "aranrig.shape_mirror", "Mirror", 'mirror', 'MOD_MIRROR')
    row = box.row(align=True)
    cur = shapes.shape_id_of(pb.custom_shape)
    if shapes.is_user(pb.custom_shape):
        text = "Own Shape"
    else:
        text = shapes.SHAPES[cur][0] if cur in shapes.SHAPES else "Shape Library"
    row.menu("ARANRIG_MT_shapes", text=text)
    row.operator("aranrig.shape_scale", text="", icon='REMOVE').factor = 0.8
    row.operator("aranrig.shape_scale", text="", icon='ADD').factor = 1.25
    head = box.row()
    head.prop(a, "show_shape_numbers", emboss=False,
              icon='TRIA_DOWN' if a.show_shape_numbers else 'TRIA_RIGHT')
    if not a.show_shape_numbers:
        return
    col = box.column()
    col.use_property_split = True
    col.use_property_decorate = False
    col.prop(pb, "custom_shape_scale_xyz", text="Size")
    col.prop(pb, "custom_shape_translation", text="Offset")
    col.prop(pb, "custom_shape_rotation_euler", text="Rotation")


def _draw_animate(layout, context, rig):
    """Simple on purpose: one IK | FK switch per limb, then the group eyes."""
    limbs = ops.all_limbs(rig) if rig.mode == 'POSE' else []
    picked = {x[2]['ik_ctrl'] for x in ops.limbs_of_selection(context, rig)} \
        if rig.mode == 'POSE' else set()
    box = layout.box()
    _label(box, "IK / FK", 'ik_chain', 'CON_KINEMATIC')
    if not limbs:
        hint = box.column()
        hint.active = False
        hint.label(text="This rig has no IK limbs.")
    col = box.column(align=True)
    col.scale_y = 1.25
    for inst, sfx, limb in limbs:
        ik = rig.pose.bones.get(limb['ik_ctrl'])
        if ik is None or "ik_fk_switch" not in ik.keys():
            continue
        fk = float(ik["ik_fk_switch"]) >= 0.5
        side = limb.get('side') or {core.SFX_L: "Left ", core.SFX_R: "Right "}.get(sfx, "")
        name = limb.get('label') or inst.m.name
        # Two fixed halves, so every row lines up: name | IK FK
        row = col.split(factor=0.5, align=True)
        row.label(text=side + name,
                  icon='RADIOBUT_ON' if limb['ik_ctrl'] in picked else 'RADIOBUT_OFF')
        sw = row.row(align=True)
        op = _op(sw, "aranrig.snap", "IK", None, 'NONE', depress=not fk)
        op.to = 'IK'
        op.limb = limb['ik_ctrl']
        op = _op(sw, "aranrig.snap", "FK", None, 'NONE', depress=fk)
        op.to = 'FK'
        op.limb = limb['ik_ctrl']
    if picked:
        row = box.row(align=True)
        _op(row, "aranrig.snap", "Selected to IK", 'snap_ik', 'CON_KINEMATIC').to = 'IK'
        _op(row, "aranrig.snap", "Selected to FK", 'snap_fk', 'CON_ROTLIKE').to = 'FK'
        box.operator("aranrig.snap_range", text="Selected Over a Frame Range", icon='KEYFRAME')
    folds = [pb for pb in rig.pose.bones if modules.FOLD_PROP in pb.keys()] \
        if rig.mode == 'POSE' else []
    if folds:
        wb = layout.box()
        _label(wb, "Wings", 'arm', 'OUTLINER_DATA_ARMATURE')
        col = wb.column(align=True)
        for pb in folds:
            side = {core.SFX_L: "Left ", core.SFX_R: "Right "}.get(
                core.split_sfx(pb.name)[1], "")
            col.prop(pb, f'["{modules.FOLD_PROP}"]', text=side + "Fold", slider=True)
    row = layout.row(align=True)
    row.operator("aranrig.reset_pose", text="Reset Selected", icon='LOOP_BACK').everything = False
    row.operator("aranrig.reset_pose", text="Reset All").everything = True
    _draw_groups(layout, rig, False)
    _draw_view(layout, rig)


def _draw_export(layout, context, rig):
    box = layout.box()
    _label(box, "Export", 'stage_export', 'EXPORT')
    col = box.column(align=True)
    col.active = False
    if rig.aranrig.source == 'ARP':
        col.label(text="Converted rigs still export with")
        col.label(text="Auto-Rig Pro's exporter, as before.")
    else:
        col.label(text="The Unreal exporter for Aran Rig")
        col.label(text="is the next step of this system.")
        col.label(text="Auto-Rig Pro's export can't read this rig.")
    n = sum(1 for b in rig.data.bones if b.use_deform)
    box.label(text=f"{n} deforming bones will export.", icon='BONE_DATA')


classes = (ARANRIG_UL_modules, ARANRIG_UL_groups, ARANRIG_MT_add, ARANRIG_MT_new,
           ARANRIG_MT_group_assign, ARANRIG_MT_shapes)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
