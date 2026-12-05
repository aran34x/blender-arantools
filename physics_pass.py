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
from . import anim_backup as AB

TAG = "physics"     # anim_backup keys: arantools_physics_backup / _is_backup ...


def backup_of(action):
    return AB.backup_of(action, TAG)


def _action(ob):
    return AB.action_of(ob)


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
        if AB.is_backup(action, TAG):
            self.report({'ERROR'}, f"'{action.name}' is a Physics Pass backup. "
                                   "Make the animation itself active.")
            return {'CANCELLED'}
        if not (st.do_air or st.do_balance or st.do_push):
            self.report({'ERROR'}, "Turn on Jumps, Balance and/or Push.")
            return {'CANCELLED'}
        if B._prepare(context, ob, self) is None:
            return {'CANCELLED'}

        AB.prepare(context, ob, TAG, st.from_original)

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
        name = AB.restore(context, context.active_object, TAG)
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
