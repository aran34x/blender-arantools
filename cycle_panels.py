"""Cycle Tool UI, drawn inside the Aran Tools N-panel (Animation tab >
Cycle Tool) as collapsible sections.

Problems with the motion are not listed as text: the setting that causes
one gets a small yellow dot, and hovering the dot explains it and says what
to change. A section whose settings have a dot shows one in its header.
"""

import bpy
from bpy.types import Operator, Panel
from bpy.props import StringProperty

from . import cycle_tool as ct



def _pick_dot():
    try:
        icons = bpy.types.UILayout.bl_rna.functions['label'].parameters['icon'].enum_items.keys()
    except Exception:
        return 'ERROR'
    for name in ('STRIP_COLOR_03', 'SEQUENCE_COLOR_03', 'KEYTYPE_KEYFRAME_VEC', 'ERROR'):
        if name in icons:
            return name
    return 'ERROR'


DOT = _pick_dot()


def _warnings(context, key):
    return ct.warnings_for(context.scene.name, key)


class ARANTOOLS_OT_CycleHint(Operator):
    """Something about this setting makes the motion jerky"""
    bl_idname = "arantools.cycle_hint"
    bl_label = "Jump to Safe Value"
    bl_options = {'REGISTER', 'UNDO'}

    key: StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        ws = _warnings(context, properties.key)
        if not ws:
            return "Nothing to fix here now"
        text = "\n\n".join(f"{w['problem']}.\n> {w['fix']}." for w in ws)
        if properties.key == "#fix_loop":
            return text + "\n\nClick: Fix Loop Problems"
        return text + "\n\nClick: jump to the closest safe value"

    def execute(self, context):
        if self.key == "#fix_loop":
            return bpy.ops.arantools.cycle_fix()
        p = context.scene.arantools_cycle
        ob = bpy.data.objects.get(p.live_rig) or ct._rig(context)
        if ob is None:
            self.report({'WARNING'}, "Select the character's armature.")
            return {'CANCELLED'}
        rna = p.bl_rna.properties[self.key]
        old = getattr(p, self.key)
        value, others = ct.safe_value(context, ob, self.key)
        if value is None:
            names = ", ".join(p.bl_rna.properties[o].name for o in others
                              if o in p.bl_rna.properties)
            self.report({'WARNING'}, f"No value of {rna.name} alone fixes this"
                        + (f": try {names}" if names else "") + ".")
            return {'CANCELLED'}
        setattr(p, self.key, value)      # re-checks, and re-keys when Update is on
        if rna.subtype == 'ANGLE':
            self.report({'INFO'}, f"{rna.name}: {old * 57.2958:.1f}° > {value * 57.2958:.1f}°")
        else:
            self.report({'INFO'}, f"{rna.name}: {old:.3g} > {value:.3g}")
        return {'FINISHED'}


def _p(col, p, name, context, **kw):
    """A setting, with a yellow dot beside it when a warning points at it."""
    if _warnings(context, name):
        row = col.row(align=True)
        row.prop(p, name, **kw)
        op = row.operator("arantools.cycle_hint", text="", icon=DOT, emboss=False)
        op.key = name
    else:
        col.prop(p, name, **kw)


def _chain_row(col, ob, kind, label):
    names = ct.chains(ob)[kind] if ob is not None else []
    r = col.row(align=True)
    r.label(text=f"{label}: {names[0]} > {names[-1]}" if names else f"{label}: not set",
            icon='CHECKMARK' if names else 'ERROR')
    o = r.operator("arantools.cycle_set_chain", text="", icon='RESTRICT_SELECT_OFF')
    o.kind = kind
    o = r.operator("arantools.cycle_set_chain", text="", icon='LIGHT')
    o.kind = kind
    o.guess = True
    o = r.operator("arantools.cycle_select_chain", text="", icon='BONE_DATA')
    o.kind = kind
    if names:
        offs = ct.chain_off(ob, kind)
        grid = col.grid_flow(columns=2, even_columns=True, align=True)
        for n in names:
            o = grid.operator("arantools.cycle_toggle_chain_bone", text=n,
                              icon='CHECKBOX_DEHLT' if n in offs else 'CHECKBOX_HLT',
                              depress=n not in offs)
            o.kind = kind
            o.bone = n


# ---------------------------------------------------------------------------
# Section contents
# ---------------------------------------------------------------------------

def draw_top(layout, context):
    scene = context.scene
    p = scene.arantools_cycle
    # what kind of creature: decides the sections and motions below
    tr = layout.row(align=True)
    tr.scale_y = 1.3
    tr.prop(p, "body_type", text="")
    start, L = ct.loop_range(scene)
    fps = scene.render.fps / scene.render.fps_base
    col = layout.column(align=True)
    r = col.row(align=True)
    r.scale_y = 1.6
    r.prop(p, "update_character", toggle=True,
           icon='REC' if p.update_character else 'PAUSE',
           text=(f"Updating {p.live_rig}" if p.update_character and p.live_rig
                 else "Update Character: Off"))
    r.prop(p, "show_preview", toggle=True, text="",
           icon='HIDE_OFF' if p.show_preview else 'HIDE_ON')
    r = col.row(align=True)
    r.operator("arantools.cycle_read", icon='EYEDROPPER')
    r.operator("arantools.cycle_restore", icon='LOOP_BACK')
    if ct.is_humanoid(p):
        col.operator("arantools.cycle_store_original", icon='FILE_TICK')
        if p.adjusting:
            box = layout.box()
            t = box.column(align=True)
            t.scale_y = 0.8
            t.label(text="Adjusting by hand", icon='VIEW_PAN')
            t.label(text="Go to a frame, move the feet, hips")
            t.label(text="or anything else, then Apply.")
            r = box.row(align=True)
            r.scale_y = 1.4
            r.operator("arantools.cycle_adjust", text="Apply", icon='CHECKMARK').action = 'APPLY'
            r.operator("arantools.cycle_adjust", text="Cancel", icon='X').action = 'CANCEL'
        else:
            col.operator("arantools.cycle_adjust", icon='VIEW_PAN').action = 'ENTER'

    info = layout.column(align=True)
    info.scale_y = 0.8
    n = len(ct.JERK.get(scene.name, []))
    if n:
        info.label(text=f"{n} thing(s) to smooth: click a yellow dot to fix it", icon=DOT)
    elif scene.name in ct.JERK:
        info.label(text="Smooth: nothing to fix", icon='CHECKMARK')
    info.label(text=f"Frames {start}-{start + L - 1}, loops every {L} at {fps:g} fps · "
                    f"{ct.speed_text(p, fps)}",
               icon='TIME')


def draw_feet_contact(c, context, p, ob):
    c.label(text="Timings are parts of the loop (0.5 = half way)")
    _p(c, p, "land_at", context, slider=True)
    _p(c, p, "contact", context, slider=True)
    _p(c, p, "contact_length", context)
    _p(c, p, "center_pull", context, slider=True)


def draw_feet_air(c, context, p, ob):
    _p(c, p, "hold_up", context, slider=True)
    _p(c, p, "foot_ease", context, slider=True)
    c.separator()
    if ct.is_humanoid(p):
        # the two stride poses, each with its own foot angle
        c.label(text="Behind (heel kick)")
        _p(c, p, "kick_back", context)
        _p(c, p, "lift_height", context, text="Kick Height")
        _p(c, p, "curl_angle", context, text="Foot Angle Behind")
        _p(c, p, "lift_at", context, slider=True, text="Kick Timing")
        c.separator()
        c.label(text="In front (knee drive)")
        _p(c, p, "front_reach", context)
        _p(c, p, "knee_drive", context)
        _p(c, p, "reach_angle", context, text="Foot Angle in Front")
        return
    _p(c, p, "lift_height", context)
    _p(c, p, "lift_at", context, slider=True)


def draw_feet_heel(c, context, p, ob):
    _p(c, p, "toe_off", context, slider=True)
    _p(c, p, "toe_off_angle", context)
    if not ct.is_humanoid(p):          # Humanoid: with the stride poses above
        _p(c, p, "curl_angle", context)
        _p(c, p, "reach_angle", context)


def draw_feet_reach(c, context, p, ob):
    _p(c, p, "reach", context, slider=True)
    _p(c, p, "reach_overshoot", context)
    _p(c, p, "contact_offset", context)
    _p(c, p, "step_width", context)


def draw_feet(c, context, p, ob):
    draw_feet_contact(c, context, p, ob)
    c.separator()
    draw_feet_air(c, context, p, ob)
    c.separator()
    draw_feet_heel(c, context, p, ob)
    c.separator()
    draw_feet_reach(c, context, p, ob)


def draw_hips(c, context, p, ob):
    _p(c, p, "hip_height", context)
    c.prop(p, "bounce", toggle=True)
    if p.bounce:
        _p(c, p, "bounce_scale", context, slider=True)
        _p(c, p, "bounce_up", context)
        _p(c, p, "bounce_down", context)
        _p(c, p, "bounce_shift", context)
    c.separator()
    _p(c, p, "surge", context)
    _p(c, p, "push_timing", context, slider=True)
    _p(c, p, "lean", context)


def draw_ik(c, context, p, ob):
    c.label(text="Keeps knees from locking straight and popping.")
    c.prop(p, "limit_legs", toggle=True, icon='CON_KINEMATIC')
    if p.limit_legs:
        _p(c, p, "leg_soft", context, slider=True)
        _p(c, p, "leg_max", context, slider=True)
    c.separator()
    c.prop(p, "fit_reach", toggle=True, icon='ORIENTATION_GIMBAL')
    if p.fit_reach:
        c.label(text="Lowers the hips when the legs still can't reach.", icon='BLANK1')


def draw_spine(c, context, p, ob):
    _chain_row(c, ob, 'SPINE', "Bones")
    _p(c, p, "bob_amount", context)
    _p(c, p, "bob_freq", context)
    _p(c, p, "bob_timing", context, slider=True)
    _p(c, p, "bob_lag", context)
    _p(c, p, "head_stabilize", context, slider=True)
    if ct.is_humanoid(p):
        _p(c, p, "head_front", context, slider=True)
    _p(c, p, "sway_amount", context)


def draw_neck(c, context, p, ob):
    _chain_row(c, ob, 'NECK', "Bones")
    _p(c, p, "neck_thrust", context)
    _p(c, p, "neck_timing", context, slider=True)
    _p(c, p, "neck_snap", context, slider=True)
    _p(c, p, "neck_level", context, slider=True)
    _p(c, p, "neck_lag", context)


def draw_arms(c, context, p, ob):
    _chain_row(c, ob, 'ARM', "Left arm")
    c.label(text="The right arm follows, mirrored. Use FK arm controls.", icon='MOD_MIRROR')
    _p(c, p, "arm_swing", context)
    _p(c, p, "arm_timing", context, slider=True)
    _p(c, p, "elbow_bend", context)
    _p(c, p, "elbow_pump", context)
    _p(c, p, "arm_lag", context, slider=True)
    _p(c, p, "hand_flop", context)
    _p(c, p, "arms_out", context)


def draw_poses(c, context, p, ob):
    poses = ct.cycle_poses(ob) if ob is not None else {}
    steps = (('STRIDE', "1. Stride pose", "Mid-air: one knee forward, other leg",
              "kicked back, arms at their extremes."),
             ('DOWN', "2. Down pose (optional)", "Just after landing: weight on one",
              "foot, hips at their lowest."))
    for kind, title, l1, l2 in steps:
        c.label(text=title)
        t = c.column(align=True)
        t.scale_y = 0.75
        t.label(text=l1)
        t.label(text=l2)
        r = c.row(align=True)
        have = kind in poses
        o = r.operator("arantools.cycle_capture_pose",
                       text="Captured: capture again" if have else "Capture",
                       icon='CHECKMARK' if have else 'ADD')
        o.kind = kind
        s = r.row(align=True)
        s.enabled = have
        o = s.operator("arantools.cycle_show_pose", text="", icon='HIDE_OFF')
        o.kind = kind
        c.separator()
    r = c.row()
    r.scale_y = 1.4
    r.operator("arantools.cycle_build_poses", icon='PLAY')
    c.label(text="Replaces this action's keys (a copy is kept).", icon='INFO')


def draw_timing(c, context, p, ob):
    _p(c, p, "snap", context, slider=True)
    c.label(text="Holds your keyed poses, then whips to the next.", icon='INFO')


def draw_tail(c, context, p, ob):
    _chain_row(c, ob, 'TAIL', "Bones")
    _p(c, p, "tail_lift", context)
    _p(c, p, "tail_swing", context)
    _p(c, p, "tail_timing", context, slider=True)
    _p(c, p, "tail_lag", context)
    _p(c, p, "tail_boost", context)


def draw_toes(c, context, p, ob):
    poses = ct.toe_poses(ob) if ob is not None else {}
    c.label(text="Pose one foot's toes (extreme), then capture:")
    for kind, label in (('OPEN', "Open (landing)"), ('FOLD', "Folded (in the air)")):
        r = c.row(align=True)
        n = len(poses.get(kind, {}))
        o = r.operator("arantools.cycle_capture_toes", text=f"Capture {label}",
                       icon='CHECKMARK' if n else 'ADD')
        o.kind = kind
        o = r.operator("arantools.cycle_show_toes", text="", icon='HIDE_OFF')
        o.kind = kind
    _p(c, p, "toe_intensity", context, slider=True)
    c.label(text="Base Pose (Intensity 0):")
    c.row(align=True).prop(p, "toe_base", expand=True)
    if p.toe_base == 'BLEND':
        c.prop(p, "toe_base_point", slider=True)
    r = c.row(align=True)
    o = r.operator("arantools.cycle_show_toes", text="Show Base", icon='HIDE_OFF')
    o.kind = 'BASE'
    o = r.operator("arantools.cycle_capture_toes", text="Capture Base",
                   icon='CHECKMARK' if 'BASE' in poses else 'ADD')
    o.kind = 'BASE'
    c.separator()
    _p(c, p, "fold", context, slider=True)
    _p(c, p, "open", context, slider=True)


def draw_setup(c, context, p, ob):
    if ob is not None:
        c.prop_search(p, "foot_l", ob.pose, "bones")
        c.prop_search(p, "foot_r", ob.pose, "bones")
        c.prop_search(p, "hip_bone", ob.pose, "bones")
    c.prop(p, "forward")
    c.label(text="Knee Poles:")
    c.row(align=True).prop(p, "knee_poles", expand=True)
    if p.knee_poles != 'KEEP':
        r = c.row(align=True)
        r.operator("arantools.cycle_store_poles", icon='PINNED')
        has = bool(ct.stored_poles(ob)) if ob is not None else False
        if has:
            o = r.operator("arantools.cycle_store_poles", text="", icon='X')
            o.clear = True
        c.label(text="Stored spot" if has else "Rest spot (move the poles, then Store)",
                icon='CHECKMARK' if has else 'BLANK1')
        c.prop(p, "pole_forward")
        c.prop(p, "pole_height")
        c.prop(p, "pole_side")
    c.separator()
    r = c.row(align=True)
    r.prop(p, "toe_curl", toggle=True)
    r.prop(p, "body_with_apply", toggle=True)
    c.prop(p, "preview_scale", slider=True)


def draw_manual(c, context, p, ob):
    c.label(text="Swing a bone between two poses:")
    r = c.row(align=True)
    r.operator("arantools.cycle_capture_a", text="Capture Pose A", icon='COPYDOWN')
    r.operator("arantools.cycle_key_swing", text="Key Swing to Current", icon='IPO_SINE')
    r = c.row(align=True)
    r.prop(p, "swings")
    r.prop(p, "swing_phase", slider=True)
    c.separator()
    c.label(text="Slide selected bones' keys in time:")
    r = c.row(align=True)
    r.prop(p, "offset_amount", slider=True)
    r.prop(p, "cascade", toggle=True)
    r = c.row(align=True)
    o = r.operator("arantools.cycle_offset", text="Earlier", icon='TRIA_LEFT')
    o.direction = -1.0
    o = r.operator("arantools.cycle_offset", text="Later", icon='TRIA_RIGHT')
    o.direction = 1.0
    c.separator()
    c.operator("arantools.cycle_mirror_half", icon='MOD_MIRROR')


def draw_check(c, context, p, ob):
    c.operator("arantools.cycle_check", icon='VIEWZOOM')
    r = c.row(align=True)
    r.operator("arantools.cycle_fix", icon='FILE_REFRESH')
    if _warnings(context, "#fix_loop"):
        op = r.operator("arantools.cycle_hint", text="", icon=DOT, emboss=False)
        op.key = "#fix_loop"
    r.operator("arantools.cycle_clean", icon='TRASH')
    lines = ct._REPORT.get(context.scene.name)
    if lines:
        rc = c.column(align=True)
        rc.scale_y = 0.8
        for icon, text in lines:
            rc.label(text=text, icon=icon)


# (id, label, icon, draw, settings it holds (for the header dot), closed?)
SECTIONS = [
    ("poses", "From Poses", 'ARMATURE_DATA', draw_poses, set(), True),
    ("feet", "Feet", 'CON_FLOOR', draw_feet,
     {"land_at", "contact", "contact_length", "center_pull", "hold_up", "foot_ease",
      "lift_height", "lift_at", "kick_back", "knee_drive", "front_reach",
      "toe_off", "toe_off_angle", "curl_angle", "reach_angle", "reach",
      "reach_overshoot", "contact_offset", "step_width"}, False),
    ("hips", "Hips", 'ORIENTATION_GIMBAL', draw_hips,
     {"hip_height", "bounce_scale", "bounce_up", "bounce_down", "bounce_shift", "surge",
      "push_timing", "lean"}, True),
    ("ik", "IK Snap Avoidance", 'CON_KINEMATIC', draw_ik, {"leg_soft", "leg_max"}, True),
    ("spine", "Spine & Head", 'BONE_DATA', draw_spine,
     {"bob_amount", "bob_freq", "bob_timing", "bob_lag", "head_stabilize", "head_front",
      "sway_amount"}, True),
    ("neck", "Neck (Head Thrust)", 'FORWARD', draw_neck,
     {"neck_thrust", "neck_timing", "neck_snap", "neck_level", "neck_lag"}, True),
    ("arms", "Arms", 'VIEW_PAN', draw_arms,
     {"arm_swing", "arm_timing", "elbow_bend", "elbow_pump", "arm_lag", "hand_flop",
      "arms_out"}, True),
    ("timing", "Pose Timing", 'IPO_CONSTANT', draw_timing, {"snap"}, True),
    ("tail", "Tail", 'GP_SELECT_STROKES', draw_tail,
     {"tail_lift", "tail_swing", "tail_timing", "tail_lag", "tail_boost"}, True),
    ("toes", "Toes (Fold & Open)", 'HAND', draw_toes,
     {"toe_intensity", "fold", "open"}, True),
    ("setup", "Rig Setup", 'ARMATURE_DATA', draw_setup, set(), True),
    ("manual", "Manual Keys", 'IPO_SINE', draw_manual, set(), True),
    ("check", "Check", 'VIEWZOOM', draw_check, {"#fix_loop"}, True),
]


# ---------------------------------------------------------------------------
# Inside the Aran Tools N-panel (Animation tab > Cycle Tool)
# ---------------------------------------------------------------------------

# sections that belong to one creature type only
_ONLY = {"poses": {'HUMAN'}, "arms": {'HUMAN'}, "timing": {'HUMAN'}, "neck": {'BIRD'}, "toes": {'BIRD'}}


def section_allowed(sid, p):
    allowed = _ONLY.get(sid)
    return allowed is None or p.body_type in allowed


_SHOW = {"feet": "show_intent", "hips": "show_hips", "ik": "show_ik", "spine": "show_body",
         "neck": "show_neck", "tail": "show_tail", "toes": "show_toes", "arms": "show_arms", "timing": "show_timing", "poses": "show_poses",
         "setup": "show_apply", "manual": "show_swing", "check": "show_check"}


def draw_inline(layout, context):
    p = context.scene.arantools_cycle
    ob = ct._rig(context)
    draw_top(layout, context)
    for sid, label, icon, fn, props, _closed in SECTIONS:
        if not section_allowed(sid, p):
            continue
        flag = _SHOW[sid]
        box = layout.box()
        row = box.row(align=True)
        open_ = getattr(p, flag)
        row.prop(p, flag, text="", icon='TRIA_DOWN' if open_ else 'TRIA_RIGHT', emboss=False)
        row.label(text=label, icon=icon)
        if any(_warnings(context, k) for k in props):
            row.label(text="", icon=DOT)
        if open_:
            fn(box.column(align=True), context, p, ob)


# ---------------------------------------------------------------------------
# In the Aran Tools editor: every group is its own card (tools_window.py)
# ---------------------------------------------------------------------------

# (card id, label, icon, draw, settings it holds (for the mark in the title))
_WINDOW_CARDS = [
    ("feet_contact", "Feet: On the Ground", 'CON_FLOOR', draw_feet_contact,
     {"land_at", "contact", "contact_length", "center_pull"}),
    ("feet_air", "Feet: In the Air", 'CON_FLOOR', draw_feet_air,
     {"hold_up", "foot_ease", "lift_height", "lift_at", "kick_back", "knee_drive",
      "front_reach"}),
    ("feet_heel", "Feet: Heel & Toe Angles", 'CON_FLOOR', draw_feet_heel,
     {"toe_off", "toe_off_angle", "curl_angle", "reach_angle"}),
    ("feet_reach", "Feet: Reach & Placement", 'CON_FLOOR', draw_feet_reach,
     {"reach", "reach_overshoot", "contact_offset", "step_width"}),
] + [(sid, label, icon, fn, props) for sid, label, icon, fn, props, _closed in SECTIONS
     if sid != "feet"]


def _card(fn):
    def draw(layout, context):
        fn(layout.column(align=True), context, context.scene.arantools_cycle,
           ct._rig(context))
    return draw


def window_cards(context):
    """[(card id, label, draw(layout, context), kind, opts)] for the editor.

    The main card and the preview are pinned: always the left column."""
    cards = [("top", "Cycle Tool", draw_top, '', {'pin': True, 'icon': 'CON_FLOOR'}),
             ("preview", "Preview", None, 'preview', {'pin': 'bottom', 'icon': 'HIDE_OFF'})]
    p = context.scene.arantools_cycle
    for cid, label, icon, fn, props in _WINDOW_CARDS:
        if not section_allowed(cid, p):
            continue
        if any(_warnings(context, k) for k in props):
            label += "  (!)"                  # a setting here has a yellow dot
        cards.append((cid, label, _card(fn), '', {'icon': icon}))
    return cards


_classes = [ARANTOOLS_OT_CycleHint]


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
