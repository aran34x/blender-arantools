"""Physics Pass - the one button: make a rough keyed animation physical.

  1. The first press keeps the animation as it was (<name>_before_physics,
     fake user, hidden in Animation Organization like the Cycle Tool's
     backups). With Start From Original every press rebuilds from it, so the
     settings can be tweaked and pressed again without stacking.
  2. Ground (ground_pass.py): hips shifted so the balance point stays over the
     planted feet and the body never falls faster than gravity.
  3. Air (ballistic.py): the centre of mass follows a gravity parabola and the
     spin keeps constant angular momentum.
  4. Re-measured; the before / after report is kept on the scene and drawn
     under the button.
"""

import bpy
import numpy as np
from bpy.types import Operator

from . import ballistic as B
from . import ground_pass as G
from .animation import _assign_action, _iter_action_fcurves

BACKUP_KEY = "arantools_physics_backup"        # on the action: its backup
IS_BACKUP_KEY = "arantools_physics_is_backup"  # on the backup
IS_VERSION_KEY = "arantools_physics_is_version"  # <name>_physics (Restore)
SHIFT_KEY = "arantools_physics_end_shift"      # old files: frames Keep Height added
RANGE_KEY = "arantools_physics_frame_range"    # on the backup: the clip's range


def backup_of(action):
    b = action.get(BACKUP_KEY) if action is not None else None
    return b if isinstance(b, bpy.types.Action) else None


def _make_backup(context, action):
    if not any(True for _ in _iter_action_fcurves(action)):
        return None
    b = action.copy()
    b.name = action.name + "_before_physics"
    b.use_fake_user = True
    for k in (BACKUP_KEY, SHIFT_KEY):
        if k in b.keys():
            del b[k]
    b[IS_BACKUP_KEY] = True
    sc = context.scene
    b[RANGE_KEY] = (sc.frame_start, sc.frame_end)
    action[BACKUP_KEY] = b
    return b


def _from_backup(context, ob, action, keep_as=None):
    """Replace `action` (on `ob`) by a fresh copy of its backup. The old one
    is kept as `keep_as` (tagged, hidden) or removed when nothing else uses
    it. Puts back the clip's frame range (a Keep Height retime changes it)."""
    b = backup_of(action)
    name = action.name
    sc = context.scene
    rng = b.get(RANGE_KEY)
    if rng is not None:
        sc.frame_start, sc.frame_end = int(rng[0]), int(rng[1])
    else:                                   # backup from an older version
        sc.frame_end -= int(action.get(SHIFT_KEY, 0))
        b[RANGE_KEY] = (sc.frame_start, sc.frame_end)
    new = b.copy()
    for k in (IS_BACKUP_KEY, RANGE_KEY):
        if k in new.keys():
            del new[k]
    new[BACKUP_KEY] = b
    new.use_fake_user = True
    action.name = keep_as or (name + "_physics_old")
    new.name = name
    _assign_action(ob, new)
    if keep_as:
        action.use_fake_user = True
        action[IS_VERSION_KEY] = True
        if BACKUP_KEY in action.keys():
            del action[BACKUP_KEY]
    elif action.users - int(action.use_fake_user) <= 0:
        bpy.data.actions.remove(action)
    else:                                  # still used elsewhere (NLA ...)
        action[IS_VERSION_KEY] = True
    context.view_layer.update()
    return new


def _action(ob):
    ad = ob.animation_data if ob is not None else None
    return ad.action if ad else None


class ARANTOOLS_OT_PhysicsPass(Operator):
    """Make the active armature's animation physical with the settings above:
hips balanced over the feet, no falling faster than gravity, jumps on a
gravity arc with constant spin. The first press keeps the original
(<name>_before_physics); Restore Original puts it back"""
    bl_idname = "arantools.physics_pass"
    bl_label = "Physics Pass"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.type == 'ARMATURE' and _action(ob) is not None

    def execute(self, context):
        ob = context.active_object
        st = context.scene.arantools_ballistic
        action = _action(ob)
        if action.get(IS_BACKUP_KEY):
            self.report({'ERROR'}, f"'{action.name}' is a Physics Pass backup. "
                                   "Make the animation itself active.")
            return {'CANCELLED'}
        if not (st.do_air or st.do_balance or st.do_push):
            self.report({'ERROR'}, "Turn on Jumps, Balance and/or Push.")
            return {'CANCELLED'}
        if B._prepare(context, ob, self) is None:
            return {'CANCELLED'}

        if backup_of(action) is None:
            _make_backup(context, action)
        elif st.from_original:
            action = _from_backup(context, ob, action)

        P = B._prepare(context, ob, self)
        gs0, s0, _ = G.check(context, ob, P)
        before = G.describe(gs0, s0, P)

        moved = 0.0
        if st.do_balance or st.do_push:
            moved = G.run_ground(context, ob, P)
        air = B.run_air(context, ob, P) if st.do_air else []

        P = B._prepare(context, ob, self)
        gs1, s1, _ = G.check(context, ob, P)
        after = G.describe(gs1, s1, P)

        if st.show_helpers:
            B._key_empty(context, f"{ob.name}_COM", s1.frames, s1.com,
                         'SPHERE', ob)
            pts = np.column_stack([gs1.zmp, np.full(len(s1.frames), gs1.zg)])
            B._key_empty(context, f"{ob.name}_Balance", s1.frames, pts,
                         'CONE', ob)

        lines = []
        if st.do_balance or st.do_push:
            lines.append(f"Hips moved up to {moved * P['unit'] * 100:.1f} cm")
            for b_, a_ in zip(before, after):
                head = b_.split(':')[0]
                lines.append(f"{head}: {b_.split(': ', 1)[1]}  ->  "
                             f"{a_.split(': ', 1)[1]}")
        lines += air
        st.report = "\n".join(lines)
        for ln in lines:
            print("[Physics]", ln)
        self.report({'INFO'}, "Physics Pass done - the report is in the panel.")
        return {'FINISHED'}


class ARANTOOLS_OT_PhysicsRestore(Operator):
    """Put back the animation as it was before the first Physics Pass. The
physics version is kept as <name>_physics (hidden with the backups) to compare"""
    bl_idname = "arantools.physics_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (ob is not None and ob.type == 'ARMATURE'
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        ob = context.active_object
        action = _action(ob)
        name = action.name
        old = bpy.data.actions.get(name + "_physics")
        if old is not None and old.get(IS_VERSION_KEY) and old.users <= 1:
            bpy.data.actions.remove(old)
        _from_backup(context, ob, action, keep_as=name + "_physics")
        context.scene.arantools_ballistic.report = ""
        self.report({'INFO'}, f"Restored '{name}'. The physics version is "
                              f"'{name}_physics'.")
        return {'FINISHED'}


def draw_inline(layout, context):
    ob = context.active_object
    st = context.scene.arantools_ballistic
    col = layout.column(align=True)
    if ob is None or ob.type != 'ARMATURE':
        col.label(text="Select an armature with a keyed animation.", icon='INFO')
        return
    if st.root_bone not in ob.pose.bones:
        col.label(text=f"No '{st.root_bone}' - set Root Control in Advanced.",
                  icon='ERROR')

    box = layout.box()
    c = box.column(align=True)
    row = c.row(align=True)
    row.prop(st, "do_air", toggle=True, icon='PHYSICS')
    sub = row.row(align=True)
    sub.active = st.do_air
    sub.prop(st, "fix_spin", toggle=True, icon='FILE_REFRESH')
    if st.do_air:
        c.row(align=True).prop(st, "timing", expand=True)
        if st.timing != 'KEEP_BOTH':
            c.prop(st, "gravity")
    c.separator()
    row = c.row(align=True)
    row.prop(st, "do_balance", toggle=True, icon='SNAP_FACE')
    row.prop(st, "do_push", toggle=True, icon='SORT_DESC')
    c.separator()
    c.prop(st, "strength", slider=True)
    c.prop(st, "from_original")

    adv = layout.box()
    adv.prop(st, "show_advanced", icon='TRIA_DOWN' if st.show_advanced
             else 'TRIA_RIGHT', emboss=False)
    if st.show_advanced:
        c = adv.column(align=True)
        c.prop_search(st, "root_bone", ob.pose, "bones")
        c.prop(st, "contact_bones", text="Contacts")
        c.prop(st, "contact_height", slider=True)
        c.separator()
        c.prop(st, "foot_size", slider=True)
        c.prop(st, "min_push", slider=True)
        c.prop(st, "friction")
        c.prop(st, "accel_smoothing")
        c.separator()
        c.prop(st, "show_helpers")

    row = layout.row(align=True)
    row.scale_y = 1.5
    row.operator(ARANTOOLS_OT_PhysicsPass.bl_idname, icon='PHYSICS')
    row = layout.row(align=True)
    row.operator(ARANTOOLS_OT_PhysicsRestore.bl_idname, icon='RECOVER_LAST')

    if st.report:
        box = layout.box()
        c = box.column(align=True)
        for ln in st.report.split("\n"):
            c.label(text=ln)


classes = [ARANTOOLS_OT_PhysicsPass, ARANTOOLS_OT_PhysicsRestore]


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
