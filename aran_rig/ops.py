"""Aran Rig: operators."""

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator
from mathutils import Vector

from . import arp, core, groups, modules, shapes, templates
from . import props as P


# ── blueprint editing (used by the operators and by tests) ─────────────────

def add_module(rig, type_id, name="", side=None, parent_uid="", parent_slot="",
               origin=None, direction=None, **options):
    """Add a part to the blueprint and make its guides (rig in Edit Mode)."""
    a = rig.aranrig
    cls = modules.TYPES[type_id]
    with P.busy():
        m = a.modules.add()
        m.uid = core.new_uid(a)
        m.type = type_id
        m.side = side or cls.default_side
        base = name or (cls.default_name if cls.custom else cls.label)
        if cls.custom:
            base = core.clean_name(base)
        m.name = core.unique_module_name(a, base, skip=m)
        m.built_name = m.name
        if not cls.custom:
            same = [x for x in a.modules if x.type == type_id and x != m]
            if same:
                used = {x.tag for x in same}
                i = 1
                while f"_dupli_{i:03d}" in used:
                    i += 1
                m.tag = f"_dupli_{i:03d}"
        m.parent_uid = parent_uid
        m.parent_slot = parent_slot
        for k, v in options.items():
            setattr(m, k, v)
        uid = m.uid
        core.sort_modules(a)
        m = core.module_by_uid(a, uid)
        if rig.mode == 'EDIT':
            core.sync_guides(rig, m, origin=origin, direction=direction)
        a.active_module = core.module_index(a, uid)
    return core.module_by_uid(a, uid)


def remove_module(rig, m):
    """Remove a part: its guides go now, its bones at the next rebuild. Its
    children move to its parent."""
    a = rig.aranrig
    uid = m.uid
    with P.busy():
        for c in core.children_of(a, uid):
            c.parent_uid = m.parent_uid
            c.parent_slot = m.parent_slot
        names = [n for n in m.guides_store.split("\n") if n]
        if rig.mode == 'EDIT':
            eb = rig.data.edit_bones
            for n in names:
                b = eb.get(n)
                if b is not None:
                    eb.remove(b)
        a.modules.remove(core.module_index(a, uid))
        core.sort_modules(a)
        a.active_module = min(a.active_module, len(a.modules) - 1)


def mirror_guides(rig, m, src=core.SFX_L):
    """Copy one side's guides onto the other (Edit Mode)."""
    eb = rig.data.edit_bones
    dst = core.SFX_R if src == core.SFX_L else core.SFX_L
    for n in m.guides_store.split("\n"):
        body, sfx = core.split_sfx(n)
        if sfx != src:
            continue
        s, d = eb.get(n), eb.get(body + dst)
        if s is None or d is None:
            continue
        d.head = (-s.head.x, s.head.y, s.head.z)
        d.tail = (-s.tail.x, s.tail.y, s.tail.z)
        d.roll = -s.roll


def new_rig(context, template='HUMAN', height=0.0, name="Rig", *,
            placement=None, fingers=None):
    """Create an armature with a blueprint from a template. Ends in Edit."""
    tpl = templates.TEMPLATES[template]
    if height <= 0.0:
        height = 1.8
        tops = [max((ob.matrix_world @ Vector(c)).z for c in ob.bound_box)
                for ob in context.selected_objects if ob.type == 'MESH']
        if tops and max(tops) > 1e-4:
            height = max(tops)
    if context.active_object is not None and context.active_object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    arm = bpy.data.armatures.new(name)
    rig = bpy.data.objects.new(name, arm)
    context.collection.objects.link(rig)
    a = rig.aranrig
    for ob in context.selected_objects:
        if ob.type == 'MESH':
            a.projection_meshes.add().obj = ob
        ob.select_set(False)
    with P.busy():
        a.is_rig = True
        a.size = height
    groups.ensure_defaults(a)
    arm.display_type = 'OCTAHEDRAL'
    arm.use_mirror_x = True
    core.set_mode(rig, 'EDIT')
    root = add_module(rig, 'root', name="Root")
    keys = {'root': root.uid}
    for part in tpl['parts']:
        part = dict(part)
        key = part.pop('key')
        type_id = part.pop('type')
        if type_id == 'arm' and fingers is not None:
            part['fingers'] = fingers
        parent = core.module_by_uid(a, keys.get(part.pop('parent', 'root'), root.uid))
        slot = part.pop('slot', '')
        pname = part.pop('name', "")
        if slot == 'LAST':
            slot = core.instance(rig, parent).child_slot(core.SFX_C)
        m = add_module(rig, type_id, name=pname, parent_uid=parent.uid, parent_slot=slot,
                       **part)
        keys[key] = m.uid
    eb = arm.edit_bones
    for gname, (head, tail) in tpl['guides'].items():
        body, sfx = core.split_sfx(gname)
        sides = [gname] if sfx == core.SFX_C else [gname, body + core.SFX_R]
        for n in sides:
            b = eb.get(n)
            if b is None:
                continue
            sign = -1.0 if n != gname else 1.0
            b.head = (head[0] * height * sign, head[1] * height, head[2] * height)
            b.tail = (tail[0] * height * sign, tail[1] * height, tail[2] * height)
            b.roll = 0.0
    if tpl['guides']:                     # feathers follow the limb guides just moved
        for m in a.modules:
            stale = [n for n in m.guides_store.split("\n") if n.startswith("feather_")]
            for n in stale:
                b = eb.get(n)
                if b is not None:
                    eb.remove(b)
            if stale:
                core.sync_guides(rig, m)
    if placement:
        rig.location, fitted = placement
        arm.use_mirror_x = False
        for guide, (head, tail) in fitted.items():
            eb[guide].head, eb[guide].tail = head, tail
        arm.use_mirror_x = True
    with P.busy():
        a.active_module = 0
    core.rebuild(rig)                 # so the rig exists from the start
    core.set_stage(rig, 'EDIT')
    return rig


# ── operators ──────────────────────────────────────────────────────────────

class _RigOp:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None


class ARANRIG_OT_bone_xray(_RigOp, Operator):
    """Toggle Bone X-Ray and In Front together. If either is on, turn both off"""
    bl_idname = "aranrig.bone_xray"
    bl_label = "Bone X-Ray"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        rig = core.rig_of(context)
        space = context.space_data
        if not space or space.type != 'VIEW_3D':
            return {'CANCELLED'}
        enabled = rig.show_in_front or space.overlay.show_xray_bone
        core.set_bone_xray(context, rig, not enabled)
        return {'FINISHED'}


def _report(op, built, failed):
    if failed:
        op.report({'WARNING'}, "Could not build: " + ", ".join(failed)
                  + ". See the part list for the reason")
    elif built:
        op.report({'INFO'}, f"Rebuilt {len(built)} part" + ("s" if len(built) != 1 else "")
                  + ": " + ", ".join(built[:6]) + ("…" if len(built) > 6 else ""))


class ARANRIG_OT_new(Operator):
    """Create a new rig from a template and open it in Edit, ready to place its guides. Select the character's meshes first to size the rig to them"""
    bl_idname = "aranrig.new"
    bl_label = "New Rig"
    bl_options = {'REGISTER', 'UNDO'}

    template: EnumProperty(name="Template", items=templates.TEMPLATE_ITEMS, default='HUMAN')
    height: FloatProperty(
        name="Height", default=0.0, min=0.0, soft_max=20.0, unit='LENGTH',
        description="Height of the character. 0 = the height of the selected meshes, or 1.8 m")

    def execute(self, context):
        new_rig(context, self.template, self.height)
        return {'FINISHED'}


class ARANRIG_OT_stage(_RigOp, Operator):
    """Switch stage"""
    bl_idname = "aranrig.stage"
    bl_label = "Stage"

    stage: EnumProperty(items=P.STAGES)

    @classmethod
    def description(cls, context, properties):
        return {k: d for k, _l, d in P.STAGES}.get(properties.stage, "")

    def execute(self, context):
        rig = core.rig_of(context)
        built, failed = core.set_stage(rig, self.stage)
        _report(self, built, failed)
        return {'FINISHED'}


class ARANRIG_OT_reconnect(_RigOp, Operator):
    """Reconnect loose guide joints across the rig while keeping offset attachments in place"""
    bl_idname = "aranrig.reconnect"
    bl_label = "Reconnect"

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_ARMATURE' and core.is_rig(context.active_object)

    def execute(self, context):
        count = core.reconnect_guides(context.active_object)
        if not count:
            self.report({'INFO'}, "No loose guide joints found")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Reconnected {count} guide joint{'s' if count != 1 else ''}")
        return {'FINISHED'}


class ARANRIG_OT_volume_placement(_RigOp, Operator):
    """Toggle between closest volume snapping and the previous snapping settings"""
    bl_idname = "aranrig.volume_placement"
    bl_label = "Volume Placement"

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_ARMATURE' and core.is_rig(context.active_object)

    def execute(self, context):
        core.volume_placement(context.scene, toggle=True)
        return {'FINISHED'}


class ARANRIG_OT_rebuild(_RigOp, Operator):
    """Rebuild changed parts and their children. Enable Force Full Rebuild for all parts"""
    bl_idname = "aranrig.rebuild"
    bl_label = "Rebuild"

    everything: BoolProperty(
        name="Everything", default=False,
        description="Rebuild every part, changed or not")

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        was_edit = a.stage == 'EDIT'
        built, failed = core.rebuild(rig, force=self.everything)
        a.force_rebuild = False
        if was_edit:
            core.set_stage(rig, 'EDIT')
        else:
            core.set_mode(rig, core.MODE_OF_STAGE.get(a.stage, 'POSE'))
        _report(self, built, failed)
        if not built and not failed:
            self.report({'INFO'}, "Nothing changed")
        return {'FINISHED'}


def _type_items(self, context):
    return [(k, c.label, c.description) for k, c in modules.TYPES.items()
            if c.removable and k != 'ik_chain']


class ARANRIG_OT_module_add(_RigOp, Operator):
    """Add a part to the rig. With a guide selected, a custom part starts at its tip and is attached to it"""
    bl_idname = "aranrig.module_add"
    bl_label = "Add Part"

    type: EnumProperty(name="Kind", items=_type_items)

    @classmethod
    def description(cls, context, properties):
        c = modules.TYPES.get(properties.type)
        return c.description if c else cls.__doc__

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        if rig.mode != 'EDIT':
            core.set_stage(rig, 'EDIT')
        cls = modules.TYPES[self.type]
        root = next((m for m in a.modules if m.type == 'root'), None)
        spine = next((m for m in a.modules if m.type == 'spine'), None)
        parent, slot, origin, direction = root, "", None, None
        side = cls.default_side
        act = rig.data.edit_bones.active
        owner = core.module_by_uid(a, core.guide_owner_map(rig).get(act.name, "")) \
            if act is not None else None
        if cls.custom:
            if owner is not None:
                parent, slot = owner, act.name
                origin, direction = act.tail.copy(), (act.tail - act.head)
                abody, asfx = core.split_sfx(act.name)
                if asfx == core.SFX_L:
                    side = 'LR' if owner.side == 'LR' else 'L'
                elif asfx == core.SFX_R:
                    side = 'LR' if owner.side == 'LR' else 'R'
                    if side == 'LR':            # lay out from the left side
                        left = rig.data.edit_bones.get(abody + core.SFX_L)
                        if left is not None:
                            slot = left.name
                            origin, direction = left.tail.copy(), (left.tail - left.head)
        elif spine is not None and self.type != 'spine':
            inst = core.instance(rig, spine)
            parent = spine
            slot = inst.gn("root", core.SFX_C) if self.type in {'leg', 'tail'} else inst.child_slot(core.SFX_C)
        m = add_module(rig, self.type, side=side,
                       parent_uid=parent.uid if parent else "", parent_slot=slot,
                       origin=origin, direction=direction)
        core.select_module(rig, core.module_index(a, m.uid))
        return {'FINISHED'}


class ARANRIG_OT_module_remove(_RigOp, Operator):
    """Remove the selected part: its guides, bones and controls go with it. Parts attached to it move to its parent"""
    bl_idname = "aranrig.module_remove"
    bl_label = "Remove Part"

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        if rig is None:
            return False
        a = rig.aranrig
        return 0 <= a.active_module < len(a.modules) and \
            modules.TYPES[a.modules[a.active_module].type].removable

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        if rig.mode != 'EDIT':
            core.set_stage(rig, 'EDIT')
        remove_module(rig, a.modules[a.active_module])
        return {'FINISHED'}


class ARANRIG_OT_module_duplicate(_RigOp, Operator):
    """Make a copy of the selected part next to it, with the same settings"""
    bl_idname = "aranrig.module_duplicate"
    bl_label = "Duplicate Part"

    poll = ARANRIG_OT_module_remove.poll

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        if rig.mode != 'EDIT':
            core.set_stage(rig, 'EDIT')
        src = a.modules[a.active_module]
        inst = core.instance(rig, src)
        opts = {o: getattr(src, o) for o in inst.options}
        old = [n for n in src.guides_store.split("\n") if n]
        vals = dict(side=src.side, parent_uid=src.parent_uid, parent_slot=src.parent_slot,
                    group=src.group, shape_scale=src.shape_scale, export=src.export)
        src_name = src.name
        m = add_module(rig, src.type, name=src_name if not inst.custom else src_name + "_copy",
                       **vals, **opts)
        new = [n for n in m.guides_store.split("\n") if n]
        eb = rig.data.edit_bones
        shift = Vector((0.0, rig.aranrig.size * 0.08, 0.0))
        for o, n in zip(old, new):
            s, d = eb.get(o), eb.get(n)
            if s is not None and d is not None:
                d.head, d.tail, d.roll = s.head + shift, s.tail + shift, s.roll
        core.select_module(rig, core.module_index(a, m.uid))
        return {'FINISHED'}


def _side_center_part(rig, m):
    """Keep the original guides and their Blender references on the placed side."""
    eb = rig.data.edit_bones
    inst = core.instance(rig, m)
    names = inst.stored_guides()
    if not names or any(n not in eb for n in names):
        raise core.RigError("Restore missing guides with Rebuild Rig first")
    # A branch may start on the midline. Use its widest point to infer the side.
    x = max((v.x for n in names for v in (eb[n].head, eb[n].tail)), key=abs)
    if abs(x) < 1e-6:
        raise core.RigError("Move the guide to one side of the rig before mirroring")
    src = core.SFX_L if x > 0 else core.SFX_R
    generated = [b.name for b in eb if b.get('ar_mod') == m.uid]
    for name in set(inst.all_names() + generated + names):
        for side in (core.SFX_L, core.SFX_R):
            if name + side in eb:
                raise core.RigError(f"Bone already exists: {name + side}")
    for name in names + generated:
        b = eb[name]
        b.name = name + src
        if name in names:
            core._paint(b, core.side_color(rig.aranrig, src))
    for child in core.children_of(rig.aranrig, m.uid):
        if child.parent_slot in names:
            child.parent_slot += src
    m.guides_store = "\n".join(n + src for n in names)
    return src


class ARANRIG_OT_module_mirror(_RigOp, Operator):
    """Make a mirrored pair across local X. On an existing pair, copy the active side to the other"""
    bl_idname = "aranrig.module_mirror"
    bl_label = "Mirror Part"

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        if rig is None:
            return False
        a = rig.aranrig
        if not 0 <= a.active_module < len(a.modules):
            return False
        m = a.modules[a.active_module]
        return m.side != 'C' or getattr(modules.TYPES.get(m.type), 'custom', False)

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        if rig.mode != 'EDIT':
            core.set_stage(rig, 'EDIT')
        m = a.modules[a.active_module]
        src = core.SFX_R if m.side == 'R' else core.SFX_L
        active = core.active_bone_name(rig)
        if m.side == 'LR' and active in m.guides_store.splitlines():
            src = core.split_sfx(active)[1] or src
        with P.busy():
            if m.side == 'C':
                try:
                    src = _side_center_part(rig, m)
                except core.RigError as exc:
                    self.report({'WARNING'}, str(exc))
                    return {'CANCELLED'}
            # Blender mirrors writes to connected endpoints too. Do not let
            # temporary positions on the new side overwrite the source.
            enable_mirror = rig.data.use_mirror_x or m.side != 'LR'
            rig.data.use_mirror_x = False
            try:
                if m.side != 'LR':
                    m.side = 'LR'
                    core.sync_guides(rig, m)
                mirror_guides(rig, m, src)
            finally:
                rig.data.use_mirror_x = enable_mirror
        return {'FINISHED'}


_parent_choices = []


def _parent_items(self, context):
    # Keep enum strings alive while Blender owns the search popup.
    rig = core.rig_of(context) if context else None
    if rig is None:
        return []
    a = rig.aranrig
    excluded = {self.uid, *core.descendants(a, self.uid)} if self.uid else set()
    items = [('ROOT', "Rig Root", "Attach to the rig's master control")]
    for parent in a.modules:
        if parent.uid in excluded or parent.type == 'root' or not parent.enabled:
            continue
        for guide in parent.guides_store.splitlines():
            label = guide.replace('_ref', '')
            items.append((guide, f"{parent.name}  /  {label}", guide))
    if _parent_choices != items:
        _parent_choices[:] = items
    return _parent_choices


class ARANRIG_OT_reparent(_RigOp, Operator):
    """Choose a parent guide for this part and its children, keeping their positions"""
    bl_idname = "aranrig.reparent"
    bl_label = "Reparent Branch"
    bl_property = "target"
    bl_options = {'UNDO'}

    uid: StringProperty(options={'HIDDEN'})
    target: EnumProperty(name="Parent", items=_parent_items)

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        rig = core.rig_of(context)
        if self.target == 'ROOT':
            parent = next((p.uid for p in rig.aranrig.modules if p.type == 'root'), '')
            slot = ''
        else:
            slot = self.target
            parent = core.guide_owner_map(rig).get(slot)
        if parent is None or not set_parent(rig, self.uid, parent, slot):
            self.report({'WARNING'}, "Choose a guide outside this branch")
            return {'CANCELLED'}
        core.select_module(rig, rig.aranrig.active_module)
        return {'FINISHED'}


def set_parent(rig, uid, parent_uid, slot):
    a = rig.aranrig
    m = core.module_by_uid(a, uid)
    parent = core.module_by_uid(a, parent_uid)
    if (m is None or m.type == 'root' or parent_uid == uid or parent_uid in core.descendants(a, uid)
            or (parent_uid and (parent is None or not parent.enabled))
            or (slot and (not parent or slot not in parent.guides_store.splitlines()))):
        return False
    with P.busy():
        m.parent_error = ""
        m.parent_uid = parent_uid
        m.parent_slot = slot
        if rig.mode == 'EDIT':
            if m.type == 'fitted':
                from . import fit
                fit.apply_links(rig, m, guides_only=True)
            else:
                core.sync_guides(rig, m)
        core.sort_modules(a)
        a.active_module = core.module_index(a, uid)
    return True


class ARANRIG_OT_group_add(_RigOp, Operator):
    """Add a group"""
    bl_idname = "aranrig.group_add"
    bl_label = "Add Group"

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        with P.busy():
            g = a.groups.add()
            names = {x.name for x in a.groups if x != g}
            name, i = "Group", 2
            while name in names:
                name = f"Group {i}"
                i += 1
            g.name = name
            g.built_name = name
            a.active_group = len(a.groups) - 1
        groups.apply(rig)
        return {'FINISHED'}


class ARANRIG_OT_group_remove(_RigOp, Operator):
    """Remove the selected group. Its controls go back to their default group"""
    bl_idname = "aranrig.group_remove"
    bl_label = "Remove Group"

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        return rig is not None and len(rig.aranrig.groups) > 1

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        with P.busy():
            g = a.groups[a.active_group]
            for m in a.modules:
                if m.group == g.name:
                    m.group = ""
            a.groups.remove(a.active_group)
            a.active_group = max(0, min(a.active_group, len(a.groups) - 1))
        groups.apply(rig)
        return {'FINISHED'}


class ARANRIG_OT_group_move(_RigOp, Operator):
    """Move the selected group up or down the list"""
    bl_idname = "aranrig.group_move"
    bl_label = "Move Group"

    up: BoolProperty()

    def execute(self, context):
        a = core.rig_of(context).aranrig
        i = a.active_group
        j = i - 1 if self.up else i + 1
        if 0 <= j < len(a.groups):
            with P.busy():
                a.groups.move(i, j)
                a.active_group = j
        return {'FINISHED'}


class ARANRIG_OT_group_assign(_RigOp, Operator):
    """Move the parts of the selected controls to this group"""
    bl_idname = "aranrig.group_assign"
    bl_label = "Move to Group"

    group: StringProperty()

    def execute(self, context):
        rig = core.rig_of(context)
        a = rig.aranrig
        uids = set()
        if rig.mode == 'POSE':
            for pb in context.selected_pose_bones or []:
                u = pb.bone.get("ar_mod")
                if u:
                    uids.add(u)
        if not uids and 0 <= a.active_module < len(a.modules):
            uids.add(a.modules[a.active_module].uid)
        with P.busy():
            for u in uids:
                m = core.module_by_uid(a, u)
                if m is not None:
                    m.group = self.group
        groups.apply(rig)
        return {'FINISHED'}


class ARANRIG_OT_shape_set(_RigOp, Operator):
    """Give the selected controls this shape"""
    bl_idname = "aranrig.shape_set"
    bl_label = "Set Shape"

    shape: EnumProperty(items=shapes.SHAPE_ITEMS)

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        rig = core.rig_of(context)
        controls = shapes.selected_controls(context, rig)
        if self.shape == 'trapezius':
            count = shapes.fit_controls(rig, shapes.fit_meshes(context, rig), controls,
                                        trapezius=True)
            if not count:
                self.report({'WARNING'}, "Select a control with its own transform")
                return {'CANCELLED'}
            return {'FINISHED'}
        ob = shapes.get(self.shape)
        for pb in controls:
            pb.custom_shape = ob
            if not pb.bone.get('ar_limb_box'):
                pb.use_custom_shape_bone_size = True
        return {'FINISHED'}


class ARANRIG_OT_fit_controls(_RigOp, Operator):
    """Fit controls to the rest mesh, including wrist-to-knuckle hand boxes and full shoe boxes. Keeps custom meshes and poses"""
    bl_idname = "aranrig.fit_controls"
    bl_label = "Fit Controls to Mesh"
    selected_only: BoolProperty(name="Selected Only", default=False)

    def execute(self, context):
        rig = core.rig_of(context)
        controls = (context.selected_pose_bones or []) if self.selected_only else rig.pose.bones
        try:
            count = shapes.fit_controls(rig, shapes.fit_meshes(context, rig), controls)
        except core.RigError as err:
            self.report({'WARNING'}, str(err))
            return {'CANCELLED'}
        if not count:
            self.report({'WARNING'}, "No matching rings or boxes inside the mesh")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Fitted {count} controls")
        return {'FINISHED'}


class ARANRIG_OT_shape_scale(_RigOp, Operator):
    """Make the shapes of the selected controls bigger or smaller"""
    bl_idname = "aranrig.shape_scale"
    bl_label = "Scale Shape"

    factor: FloatProperty(default=1.25)

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        for pb in shapes.selected_controls(context, core.rig_of(context)):
            pb.custom_shape_scale_xyz = [v * self.factor for v in pb.custom_shape_scale_xyz]
        return {'FINISHED'}


class ARANRIG_OT_shape_edit(_RigOp, Operator):
    """Edit the shape of the active control by hand: it opens in Edit Mode, right where it is drawn. The control gets its own copy, so other controls keep theirs"""
    bl_idname = "aranrig.shape_edit"
    bl_label = "Edit Shape"

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        return rig is not None and context.mode == 'POSE' and \
            context.active_pose_bone is not None and not rig.aranrig.shape_edit_bone

    def execute(self, context):
        rig = core.rig_of(context)
        shapes.begin_edit(context, rig, context.active_pose_bone)
        return {'FINISHED'}


class ARANRIG_OT_shape_apply(_RigOp, Operator):
    """Finish editing the shape and go back to the rig"""
    bl_idname = "aranrig.shape_apply"
    bl_label = "Apply Shape"

    cancel: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return "Throw the changes away and go back to the rig" if properties.cancel \
            else "Finish editing the shape and go back to the rig"

    @classmethod
    def poll(cls, context):
        rig = core.rig_of(context)
        return rig is not None and bool(rig.aranrig.shape_edit_bone)

    def execute(self, context):
        shapes.end_edit(context, core.rig_of(context), apply=not self.cancel)
        return {'FINISHED'}


class ARANRIG_OT_shape_mirror(_RigOp, Operator):
    """Copy the shapes of the selected controls onto the same controls of the other side"""
    bl_idname = "aranrig.shape_mirror"
    bl_label = "Mirror Shapes"

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        rig = core.rig_of(context)
        n = shapes.mirror(rig, context.selected_pose_bones or [],
                          lambda name: core.other_side(rig, name))
        if not n:
            self.report({'WARNING'}, "Select left or right controls")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Mirrored {n} shape" + ("s" if n != 1 else ""))
        return {'FINISHED'}


class ARANRIG_OT_convert_arp(Operator):
    """Take over this Auto-Rig Pro rig. Bones, names, constraints, drivers and animation stay exactly as they are; this is checked and reported"""
    bl_idname = "aranrig.convert_arp"
    bl_label = "Convert from Auto-Rig Pro"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return arp.looks_like_arp(context.active_object)

    def execute(self, context):
        rig = context.active_object
        same, before, _after = arp.convert(context, rig)
        if not same:
            self.report({'ERROR'}, "Converted, but something changed: "
                        + rig.aranrig.convert_note + ". Undo (Ctrl Z) and report this")
            return {'FINISHED'}
        self.report({'INFO'}, "Converted. Checked and unchanged: " + rig.aranrig.convert_note)
        return {'FINISHED'}


def all_limbs(rig):
    """[(module instance, sfx, limb dict)] for every IK / FK limb of the rig."""
    out = [(None, '', limb) for limb in arp.limbs(rig)] if rig.aranrig.source == 'ARP' else []
    for m in rig.aranrig.modules:
        if not m.enabled:
            continue
        inst = core.instance(rig, m)
        if inst is None:
            continue
        for sfx in core.sfx_list(m.side):
            limb = inst.limb(sfx)
            if limb is not None and limb['ik_ctrl'] in rig.pose.bones:
                out.append((inst, sfx, limb))
    return out


def limbs_of_selection(context, rig):
    """[(module instance, sfx, limb dict)] for the selected controls."""
    a = rig.aranrig
    out, seen = [], set()
    bones = [pb.bone for pb in (context.selected_pose_bones or [])]
    act = rig.data.bones.active
    if act is not None and act not in bones:
        bones.append(act)
    if a.source == 'ARP':
        names = {b.name for b in bones}
        out.extend(x for x in all_limbs(rig) if x[2].get('arp') and x[2]['controls'] & names)
    for bone in bones:
        uid, sfx = bone.get("ar_mod", ""), bone.get("ar_sfx", "")
        if not uid or (uid, sfx) in seen:
            continue
        seen.add((uid, sfx))
        m = core.module_by_uid(a, uid)
        inst = core.instance(rig, m) if m is not None else None
        limb = inst.limb(sfx) if inst is not None else None
        if limb is not None:
            out.append((inst, sfx, limb))
    return out


class ARANRIG_OT_snap(_RigOp, Operator):
    """Switch the selected limbs between IK and FK without moving them. With Auto Keying on, the switch and the controls are keyed"""
    bl_idname = "aranrig.snap"
    bl_label = "Snap IK / FK"

    to: EnumProperty(items=[('IK', "IK", "Switch to IK, keeping the pose"),
                            ('FK', "FK", "Switch to FK, keeping the pose")])
    limb: StringProperty(
        description="IK control of the limb to switch. Empty: the limbs of the selected controls",
        options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        rig = core.rig_of(context)
        key = context.scene.tool_settings.use_keyframe_insert_auto
        if self.limb:
            limbs = [x for x in all_limbs(rig) if x[2]['ik_ctrl'] == self.limb]
        else:
            limbs = limbs_of_selection(context, rig)
        if not limbs:
            self.report({'WARNING'}, "Select a control of an arm, a leg or an IK chain")
            return {'CANCELLED'}
        for _inst, _sfx, limb in limbs:
            if limb.get('arp'):
                arp.snap(rig, limb, self.to, key=key)
            else:
                modules.snap_limb(rig, limb, self.to, key=key)
        return {'FINISHED'}


class ARANRIG_OT_snap_range(_RigOp, Operator):
    """Switch the selected limbs to IK or FK on every frame of a range, keying each frame, so the motion stays the same"""
    bl_idname = "aranrig.snap_range"
    bl_label = "Snap IK / FK Over Frames"

    to: EnumProperty(name="To", items=[('IK', "IK", ""), ('FK', "FK", "")], default='FK')
    frame_start: bpy.props.IntProperty(name="Start")
    frame_end: bpy.props.IntProperty(name="End")

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def invoke(self, context, event):
        sc = context.scene
        self.frame_start = sc.frame_preview_start if sc.use_preview_range else sc.frame_start
        self.frame_end = sc.frame_preview_end if sc.use_preview_range else sc.frame_end
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        rig = core.rig_of(context)
        limbs = limbs_of_selection(context, rig)
        if not limbs:
            self.report({'WARNING'}, "Select a control of an arm, a leg or an IK chain")
            return {'CANCELLED'}
        sc = context.scene
        was = sc.frame_current
        a, b = sorted((self.frame_start, self.frame_end))
        # Read every frame's pose before the first key changes it.
        for _inst, _sfx, limb in limbs:
            ik = rig.pose.bones[limb['ik_ctrl']]
            src = 0.0 if self.to == 'FK' else 1.0
            for f in range(a, b + 1):
                sc.frame_set(f)
                ik["ik_fk_switch"] = src
                rig.update_tag()
                context.view_layer.update()
                if limb.get('arp'):
                    arp.snap(rig, limb, self.to, key=True)
                else:
                    modules.snap_limb(rig, limb, self.to, key=True)
        sc.frame_set(was)
        self.report({'INFO'}, f"Keyed {b - a + 1} frames")
        return {'FINISHED'}


class ARANRIG_OT_reset_pose(_RigOp, Operator):
    """Reset transforms and finger curl, keeping IK / FK switches unchanged"""
    bl_idname = "aranrig.reset_pose"
    bl_label = "Reset Pose"

    everything: BoolProperty(
        name="All Controls", default=False, options={'SKIP_SAVE'},
        description="Reset every control, not only the selected ones")

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and context.mode == 'POSE'

    def execute(self, context):
        rig = core.rig_of(context)
        if self.everything:
            pbs = [pb for pb in rig.pose.bones if core.role_of(rig, pb.bone) == 'CTRL']
        else:
            pbs = list(context.selected_pose_bones or [])
        for pb in pbs:
            owner = pb
            if pb.bone.get('ar_sub') == 'finger':
                while owner and 'finger_curl' not in owner:
                    owner = owner.parent
                if owner:
                    owner['finger_curl'] = 0.
            if pb.name.startswith(('c_hand_fk', 'c_hand_ik')):
                hand = rig.pose.bones.get(pb.name.replace('c_hand_fk', 'c_hand_ik', 1))
                if hand and 'hand_curl' in hand:
                    hand['hand_curl'] = 0.
            pb.location = (0, 0, 0)
            pb.rotation_quaternion = (1, 0, 0, 0)
            pb.rotation_euler = (0, 0, 0)
            pb.rotation_axis_angle = (0, 0, 1, 0)
            pb.scale = (1, 1, 1)
        rig.update_tag()
        self.report({'INFO'}, f"Reset {len(pbs)} control" + ("s" if len(pbs) != 1 else ""))
        return {'FINISHED'}


class ARANRIG_OT_bind(_RigOp, Operator):
    """Bind the selected meshes to the rig with automatic weights on its deforming bones"""
    bl_idname = "aranrig.bind"
    bl_label = "Bind"

    @classmethod
    def poll(cls, context):
        return core.rig_of(context) is not None and \
            any(ob.type == 'MESH' for ob in context.selected_objects)

    def execute(self, context):
        rig = core.rig_of(context)
        meshes = [ob for ob in context.selected_objects if ob.type == 'MESH']
        core.set_mode(rig, 'OBJECT')
        was = rig.data.pose_position
        rig.data.pose_position = 'REST'
        for ob in context.selected_objects:
            ob.select_set(False)
        for ob in meshes:
            ob.select_set(True)
        rig.select_set(True)
        context.view_layer.objects.active = rig
        try:
            bpy.ops.object.parent_set(type='ARMATURE_AUTO')
        except RuntimeError as e:
            rig.data.pose_position = was
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        rig.data.pose_position = was
        self.report({'INFO'}, f"Bound {len(meshes)} mesh" + ("es" if len(meshes) != 1 else ""))
        return {'FINISHED'}


classes = (
    ARANRIG_OT_new, ARANRIG_OT_stage, ARANRIG_OT_rebuild, ARANRIG_OT_volume_placement,
    ARANRIG_OT_reconnect, ARANRIG_OT_bone_xray,
    ARANRIG_OT_module_add, ARANRIG_OT_module_remove, ARANRIG_OT_module_duplicate,
    ARANRIG_OT_module_mirror, ARANRIG_OT_reparent,
    ARANRIG_OT_group_add, ARANRIG_OT_group_remove, ARANRIG_OT_group_move,
    ARANRIG_OT_group_assign, ARANRIG_OT_shape_set, ARANRIG_OT_shape_scale, ARANRIG_OT_fit_controls,
    ARANRIG_OT_shape_edit, ARANRIG_OT_shape_apply, ARANRIG_OT_shape_mirror,
    ARANRIG_OT_convert_arp,
    ARANRIG_OT_snap, ARANRIG_OT_snap_range, ARANRIG_OT_reset_pose, ARANRIG_OT_bind,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
