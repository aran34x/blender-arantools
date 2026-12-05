"""Cycle Tool: build and check looping animation cycles (runs, walks, idles).

The loop is the scene range: every frame from frame_start to frame_end is
its own pose and the loop wraps right after frame_end (0-24 = 25 frames,
frame 25 = frame 0), so nothing holds at the loop point.

Everything written here follows the hand-keyed style of the bird's Run_24:
few keys per channel, a Cycles modifier on every curve, auto-clamped
handles, and overlap made by sliding a bone's keys in time.

- Swing: capture pose A, pose B, and key A-B-A (once or twice per loop)
  with a frame offset.
- Offset / Cascade: slide the selected bones' keys in time (cascade adds the
  offset once per hierarchy level: spine, neck, head ...).
- Mirror Half Cycle: copy the selected bones onto the other side, mirrored
  and half a loop later.
- Feet: plan both IK feet from a few numbers. The planted part is a straight
  line at constant speed (no sliding), the foot peels off its toe tip, the
  hips bounce with the steps and are lowered until no knee locks straight.
- Check: loop length mismatches, seam pops, planted-foot sliding, locked
  knees and knee snaps. Fix Loop Problems rescales curves to the loop and
  closes seams. Clean Flat Keys removes curves that never move.

Feet are planned in armature space and converted to each controller's local
channels by measuring the controller (nudge each channel, see where the bone
goes), so any controller orientation works. The rest pose is the planted
pose: feet flat on the ground under the hips.
"""

import math

import bpy
from bpy.types import Operator, PropertyGroup
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from mathutils import Euler, Matrix, Quaternion, Vector

from .animation import _iter_action_fcurves, _find_action_fcurve
from . import mirror_anim

_TRANSFORM_PROPS = ('location', 'rotation_euler', 'rotation_quaternion',
                    'rotation_axis_angle', 'scale')
_DEFAULTS = {'location': (0, 0, 0), 'rotation_euler': (0, 0, 0),
             'rotation_quaternion': (1, 0, 0, 0), 'rotation_axis_angle': (0, 0, 1, 0),
             'scale': (1, 1, 1)}
_POSE_A_KEY = "arantools_cycle_pose_a"

# Auto-Rig Pro bone names, per side suffix.
_ARP_TOE_PIVOT = "toes_end"
_ARP_THIGH = "thigh_ik"
_ARP_SHIN = "leg_ik"

# Fit to Leg Reach keeps hip-to-ankle under this share of the leg length.
# Near full extension IK knees swing fast for tiny target moves (snaps), so
# leave some bend.
_REACH_MARGIN = 0.94

_FORWARD = {
    'NEG_Y': Vector((0, -1, 0)), 'POS_Y': Vector((0, 1, 0)),
    'NEG_X': Vector((-1, 0, 0)), 'POS_X': Vector((1, 0, 0)),
}

# Last Check report per scene: list of (icon, text). Read by the panel only.
_REPORT = {}
# Last Apply to Character result per scene: (level, text).
APPLY_MSG = {}


def _tag_redraw(context):
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES'}:
                area.tag_redraw()


# ============================================================================
# Small helpers
# ============================================================================

AIR_RUN = 0.01          # Time on Ground below this = Air Run


def is_humanoid(p):
    """Humanoid mode gets the newer leg handling; Bird mode keeps the exact
    behaviour it was tuned with (same keys, value for value)."""
    return p is not None and getattr(p, "body_type", 'BIRD') == 'HUMAN'


def is_air_run(p):
    return p.contact < AIR_RUN


def speed_text(p, fps):
    if is_air_run(p):
        return "air run (no plant)"
    return f"{p.contact_length / max(p.contact_frames, 1e-6) * fps:.2f} m/s"


def loop_range(scene):
    """(start frame, loop length in frames).

    Every frame of the scene range is its own pose and the loop wraps to
    frame_start right AFTER frame_end: 0-24 is a 25-frame loop and frame 25
    equals frame 0. (Counting frame_end as a copy of frame_start would play
    that pose twice in a row: a hold at the loop point.)"""
    return scene.frame_start, max(1, scene.frame_end - scene.frame_start + 1)


def _rig(context):
    ob = context.active_object
    if ob is None or ob.type != 'ARMATURE':
        return None
    return ob


def _action(ob, create=False, write=None):
    """The armature's action. create=True makes one if missing; writing
    (create=True or write=True) first saves a backup copy of the action the
    first time the Cycle Tool changes it."""
    ad = ob.animation_data
    if ad is None:
        if not create:
            return None
        ad = ob.animation_data_create()
    if ad.action is None and create:
        from .animation import _assign_action
        _assign_action(ob, bpy.data.actions.new(ob.name + "_Cycle"))
    if ad.action is not None and (write or (write is None and create)):
        _backup(ad.action)
    return ad.action


_BACKUP_KEY = "arantools_cycle_backup"
_IS_BACKUP_KEY = "arantools_cycle_is_backup"


def _backup(action):
    """Keep an untouched copy (<name>_before_cycle, fake user) of an action
    the first time the Cycle Tool writes to it."""
    if action.get(_IS_BACKUP_KEY) or action.get(_BACKUP_KEY) is not None:
        return
    # The artist removed the backups (Animation Organization): make no new
    # one. A Cycle Tool version (<name>_cycle) is never backed up either.
    if action.get("arantools_cycle_no_backup") or action.get("arantools_cycle_is_version"):
        return
    if not any(True for _ in _iter_action_fcurves(action)):
        return                                    # nothing to keep
    b = action.copy()
    b.name = action.name + "_before_cycle"
    b.use_fake_user = True
    b[_IS_BACKUP_KEY] = True
    action[_BACKUP_KEY] = b


def backup_of(action):
    b = action.get(_BACKUP_KEY) if action is not None else None
    return b if isinstance(b, bpy.types.Action) else None


class ARANTOOLS_OT_CycleRestore(Operator):
    """Put back the action as it was before the Cycle Tool first changed it.
The changed version is kept as <name>_cycle (fake user) so you can compare"""
    bl_idname = "arantools.cycle_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (ob is not None and ob.type == 'ARMATURE'
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        from .animation import _assign_action
        ob = context.active_object
        p = context.scene.arantools_cycle
        if p.update_character:
            with suspended():
                p.update_character = False   # don't re-key the restored action
        cur = _action(ob)
        b = backup_of(cur)
        name = cur.name
        cur.name = name + "_cycle"
        cur.use_fake_user = True
        cur["arantools_cycle_is_version"] = True
        new = b.copy()
        new.name = name
        new.use_fake_user = True
        if _IS_BACKUP_KEY in new.keys():
            del new[_IS_BACKUP_KEY]
        new[_BACKUP_KEY] = b
        _assign_action(ob, new)
        CHAR_CACHE.pop(ob.name, None)
        context.view_layer.update()
        self.report({'INFO'}, f"Restored '{name}'. The Cycle Tool version is '{cur.name}'.")
        refresh(context)
        return {'FINISHED'}


def _bone_path(bone_name, prop):
    return f'pose.bones["{bone_name}"].{prop}'


def _ensure_fcurve(ob, action, bone_name, prop, index):
    path = _bone_path(bone_name, prop)
    fc = _find_action_fcurve(action, path, index)
    if fc is not None:
        return fc
    ensure = getattr(action, 'fcurve_ensure_for_datablock', None)
    if ensure is not None:
        try:
            return ensure(ob, path, index=index, group_name=bone_name)
        except Exception:
            pass
    return mirror_anim._target_fcurve(ob, action, bone_name, prop, index)


def _ensure_cycles(fc):
    if not any(m.type == 'CYCLES' for m in fc.modifiers):
        fc.modifiers.new('CYCLES')


def _has_cycles(fc):
    return any(m.type == 'CYCLES' and not m.mute for m in fc.modifiers)


def _write_keys(fc, keys):
    """Replace every key of `fc`. keys: [(frame, value, interpolation)].
    Handles are auto-clamped; the Cycles modifier makes them loop-aware."""
    kp = fc.keyframe_points
    for k in reversed(list(kp)):
        kp.remove(k, fast=True)
    keys = sorted(keys, key=lambda k: k[0])
    kp.add(len(keys))
    for p, (f, v, interp) in zip(kp, keys):
        p.co = (f, v)
        p.interpolation = interp
        p.handle_left_type = 'AUTO_CLAMPED'
        p.handle_right_type = 'AUTO_CLAMPED'
    _ensure_cycles(fc)
    fc.update()


def _shift_curve(fc, df):
    for k in fc.keyframe_points:
        k.co.x += df
        k.handle_left.x += df
        k.handle_right.x += df
    fc.update()


def _rot_prop(pb):
    if pb.rotation_mode == 'QUATERNION':
        return 'rotation_quaternion'
    if pb.rotation_mode == 'AXIS_ANGLE':
        return 'rotation_axis_angle'
    return 'rotation_euler'


def _bone_channels(pb):
    """{prop: [values]} of the bone's local transform channels."""
    rp = _rot_prop(pb)
    return {'location': list(pb.location), rp: list(getattr(pb, rp)),
            'scale': list(pb.scale)}


def _bone_curves(action, bone_names):
    """[(fcurve, bone name, prop)] for transform curves of the given bones."""
    out = []
    for fc in _iter_action_fcurves(action):
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if m and m.group(1) in bone_names and m.group(2) in _TRANSFORM_PROPS:
            out.append((fc, m.group(1), m.group(2)))
    return out


def _frame_ranges(frames):
    """[3, 4, 5, 9] -> '3-5, 9'."""
    frames = sorted(set(int(f) for f in frames))
    if not frames:
        return ""
    parts, a, b = [], frames[0], frames[0]
    for f in frames[1:]:
        if f == b + 1:
            b = f
            continue
        parts.append(f"{a}" if a == b else f"{a}-{b}")
        a = b = f
    parts.append(f"{a}" if a == b else f"{a}-{b}")
    return ", ".join(parts)


def _side_suffix(name):
    flipped = bpy.utils.flip_name(name)
    if flipped == name:
        return None
    # The suffix is the part that changed (".l", "_L", ".Left" ...).
    i = 0
    while i < len(name) and i < len(flipped) and name[i] == flipped[i]:
        i += 1
    return name[i - 1:] if i and name[i - 1] in "._-" else name[i:]


def _arp_bone(ob, base, foot_name):
    suf = _side_suffix(foot_name)
    if suf is None:
        return None
    pb = ob.pose.bones.get(base + suf)
    return pb


# ============================================================================
# Settings
# ============================================================================

def _upd(self, context):
    _on_param(self, context)        # defined further down (Live)


class ARANTOOLS_CycleProps(PropertyGroup):
    # Timing is stored as fractions; the code works in frames through these
    # read-only values (the loop length comes from the scene range).
    @property
    def _L(self):
        return loop_range(self.id_data)[1]

    @property
    def swing_offset(self):
        return self.swing_phase * self._L

    @property
    def offset_frames(self):
        return self.offset_amount * self._L

    @property
    def contact_start(self):
        return self.land_at * self._L

    @property
    def contact_frames(self):
        return self.contact * self._L

    @property
    def toe_off_frames(self):
        return self.toe_off * self.contact_frames

    @property
    def swing_frames(self):
        return self._L - self.contact_frames

    @property
    def reach_frames(self):
        return self.reach * self.swing_frames

    @property
    def bounce_delay(self):
        return self.bounce_shift * self._L

    @property
    def fold_frames(self):
        return self.fold * self.swing_frames

    @property
    def open_frames(self):
        return self.open * self.swing_frames

    @property
    def bob_phase(self):
        return self.bob_timing * self._L

    @property
    def bob_delay(self):
        return self.bob_lag * self._L

    @property
    def tail_phase(self):
        return self.tail_timing * self._L

    @property
    def tail_delay(self):
        return self.tail_lag * self._L

    # --- Swing -------------------------------------------------------------
    swings: IntProperty(
        name="Swings per Loop", default=1, min=1, max=8,
        description="How many times the bone goes A -> B -> A in one loop. "
                    "1 for arms, spine, head; 2 for the hip bounce (one per step)")
    swing_phase: FloatProperty(
        name="Pose A At", default=0.0, soft_min=-0.5, soft_max=0.5, subtype='FACTOR',
        description="Where in the loop pose A is keyed (fraction of the loop). "
                    "Positive = later (follows), negative = earlier (leads)")

    # --- Offset ------------------------------------------------------------
    offset_amount: FloatProperty(
        name="Shift By", default=2 / 24, soft_min=-0.5, soft_max=0.5, subtype='FACTOR',
        description="How far Earlier / Later slide the selected bones' keys "
                    "in time (part of the loop: 0.08 = 2 frames of 24)")
    cascade: BoolProperty(
        name="Cascade Down Chain", default=True,
        description="Each hierarchy level of the selection gets one more step "
                    "of offset (spine 0, neck 1x, head 2x ...)")

    # --- Feet --------------------------------------------------------------
    foot_l: StringProperty(
        update=_upd,name="Left Foot Control", default="c_foot_ik.l",
                           description="Left IK foot controller")
    foot_r: StringProperty(
        update=_upd,name="Right Foot Control", default="c_foot_ik.r",
                           description="Right IK foot controller")
    forward: EnumProperty(
        update=_upd,
        name="Character Faces", default='NEG_Y',
        items=[('NEG_Y', "-Y", "Character faces -Y (Auto-Rig Pro default)"),
               ('POS_Y', "+Y", ""), ('NEG_X', "-X", ""), ('POS_X', "+X", "")],
        description="Direction the character faces, in armature space")
    land_at: FloatProperty(
        update=_upd,
        name="Left Foot Down At", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Where in the loop the left foot lands (fraction of the "
                    "loop). The right foot lands half a loop later")
    contact: FloatProperty(
        update=_upd,
        name="Time on Ground", default=0.25, min=0.0, max=0.8, subtype='FACTOR',
        description="How much of the loop each foot touches the ground, "
                    "toe-off included. 0 = Air Run: the feet circle smoothly "
                    "without planting (cartoon run). Running: 0.15-0.25; "
                    "walking: more than 0.5")
    contact_length: FloatProperty(
        update=_upd,
        name="Step Length", default=0.2, min=0.0, soft_max=1.0,
        subtype='DISTANCE', unit='LENGTH',
        description="How far the foot travels backward while it touches the "
                    "ground. With Contact Frames this sets the run speed")
    center_pull: FloatProperty(
        update=_upd,
        name="Feet Toward Center", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Where the feet land sideways: 0 = their normal width, "
                    "1 = both on the center line, one in front of the other")
    contact_offset: FloatProperty(
        update=_upd,
        name="Feet Forward / Back", default=0.0, soft_min=-0.2, soft_max=0.2,
        subtype='DISTANCE', unit='LENGTH',
        description="Move where the feet touch the ground forward (+) or "
                    "back (-). 0 = the contact is centred under the hips")
    step_width: FloatProperty(
        update=_upd,
        name="Step Width", default=0.0, soft_min=-0.1, soft_max=0.1,
        subtype='DISTANCE', unit='LENGTH',
        description="Move both feet outward (+) or toward the middle (-) "
                    "from their rest position")
    toe_off: FloatProperty(
        update=_upd,
        name="Heel Rise Time", default=1 / 3, min=0.05, max=0.6, subtype='FACTOR',
        description="Last part of the contact (fraction of the contact) where "
                    "the heel lifts and the foot peels off its toe tip")
    toe_off_angle: FloatProperty(
        update=_upd,
        name="Heel Rise Angle", default=math.radians(35), soft_min=0,
        soft_max=math.radians(90), subtype='ANGLE',
        description="Heel lift at the end of the peel (the toe tip stays on "
                    "the ground)")
    lift_height: FloatProperty(
        update=_upd,
        name="Foot Lift", default=0.08, min=0.0, soft_max=0.5,
        subtype='DISTANCE', unit='LENGTH',
        description="How high the foot comes up behind the body")
    lift_at: FloatProperty(
        update=_upd,
        name="Highest At", default=0.35, min=0.05, max=0.9, subtype='FACTOR',
        description="Where in the swing the foot is highest (0 = right after "
                    "toe-off, 1 = landing)")
    curl_angle: FloatProperty(
        update=_upd,
        name="Toe Curl in Air", default=math.radians(70), soft_min=0,
        soft_max=math.radians(150), subtype='ANGLE',
        description="Toes-down pitch at the lift peak (birds tuck the foot)")
    reach_angle: FloatProperty(
        update=_upd,
        name="Toes Up Before Landing", default=math.radians(15), soft_min=0,
        soft_max=math.radians(60), subtype='ANGLE',
        description="Toes-up pitch just before landing")
    knee_drive: FloatProperty(
        update=_upd,
        name="Knee Drive", default=0.0, min=0.0, soft_max=1.0,
        subtype='DISTANCE', unit='LENGTH',
        description="Humanoid: how high the foot is at its forward extreme, "
                    "just before it lands (the knee coming up). 0 = low reach")
    front_reach: FloatProperty(
        update=_upd,
        name="Front Reach", default=0.0, min=0.0, soft_max=1.5,
        subtype='DISTANCE', unit='LENGTH',
        description="Humanoid: how far ahead of the body the foot swings in "
                    "the air. 0 = just past the landing spot")
    kick_back: FloatProperty(
        update=_upd,
        name="Kick Back", default=0.0, min=0.0, soft_max=1.5,
        subtype='DISTANCE', unit='LENGTH',
        description="Humanoid: how far behind the body the foot goes at the "
                    "heel kick (its height is Foot Lift). 0 = just behind toe-off")
    snap: FloatProperty(
        update=_upd,
        name="Snap", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Humanoid: hold your keyed poses for a beat and whip "
                    "between them (cartoony). 0 = as keyed")
    reach: FloatProperty(
        update=_upd,
        name="Reach Time", default=2 / 18, min=0.02, max=0.4, subtype='FACTOR',
        description="Last part of the swing (fraction of the time in the air) "
                    "where the foot is fully reached forward before landing")
    reach_overshoot: FloatProperty(
        update=_upd,
        name="Reach Past Landing", default=0.15, min=0.0, soft_max=0.5,
        subtype='FACTOR',
        description="How far past the landing spot the foot reaches (x "
                    "Contact Length). Makes the foot already move backward "
                    "when it lands instead of stopping dead")

    # --- Hips --------------------------------------------------------------
    bounce: BoolProperty(
        update=_upd,
        name="Hip Bounce", default=True,
        description="Key the hips down on each landing and up in the air")
    hip_bone: StringProperty(
        update=_upd,name="Body Control", default="c_root_master.x",
                             description="Bone that moves the whole body")
    hip_height: FloatProperty(
        update=_upd,
        name="Base Height", default=0.0, soft_min=-2.0, soft_max=2.0,
        subtype='DISTANCE', unit='LENGTH',
        description="Moves the whole hip motion up (+) or down (-). 0 = the "
                    "hips' average height from your animation. Fit Hips to "
                    "Legs may lower them a bit more so no knee locks")
    bounce_down: FloatProperty(
        update=_upd,
        name="Low Offset", default=0.02, min=0.0, soft_max=0.1,
        subtype='DISTANCE', unit='LENGTH',
        description="How far below the base height the hips sink after each "
                    "landing (before Bounce Amount)")
    bounce_up: FloatProperty(
        update=_upd,
        name="High Offset", default=0.015, min=0.0, soft_max=0.1,
        subtype='DISTANCE', unit='LENGTH',
        description="How far above the base height the hips rise in the air "
                    "(before Bounce Amount)")
    bounce_scale: FloatProperty(
        update=_upd,
        name="Bounce Amount", default=1.0, min=0.0, soft_max=3.0,
        description="Scales the whole bounce: 0 = flat, 1 = the High and Low "
                    "Offsets as set, 2 = twice as bouncy")
    bounce_shift: FloatProperty(
        update=_upd,
        name="Lowest Point Delay", default=1 / 24, soft_min=-0.2, soft_max=0.25, subtype='FACTOR',
        description="How late after the middle of the contact the hips are "
                    "lowest (fraction of the loop)")
    fit_reach: BoolProperty(
        update=_upd,
        name="Fit Hips to Legs", default=False,
        description="IK snap avoidance, hip system: lower the hips until no "
                    "knee locks straight (needs Hip Bounce and an Auto-Rig Pro leg)")
    limit_legs: BoolProperty(
        update=_upd,
        name="Limit Leg Extension", default=True,
        description="IK snap avoidance, leg system: wherever a foot in the air "
                    "would stretch the leg too far, pull it progressively toward "
                    "the hip so the knee never locks straight and snaps")
    leg_soft: FloatProperty(
        update=_upd,
        name="Soft Start", default=0.88, min=0.5, max=0.99, subtype='FACTOR',
        description="Leg extension (share of the leg's length) where the "
                    "limiting starts to ease in")
    leg_max: FloatProperty(
        update=_upd,
        name="Max Extension", default=0.96, min=0.6, max=1.0, subtype='FACTOR',
        description="The leg never stretches past this share of its length")
    hold_up: FloatProperty(
        update=_upd,
        name="Hold Feet Up", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="High-speed mode: the feet don't have to touch the ground. "
                    "Lifts the lowest point of the foot path by this share of "
                    "Foot Lift (the top stays). Above 0 no foot is on the ground")
    foot_ease: FloatProperty(
        update=_upd,
        name="Exponential Easing", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="0 = a linear roll. Higher = the foot lingers at the front "
                    "and back extremes and whips through the middle (cartoony)")

    # --- Toes --------------------------------------------------------------
    toe_curl: BoolProperty(
        update=_upd,
        name="Include Toes", default=True,
        description="Apply to Character also keys the toe fold/open (once "
                    "both toe poses are captured)")
    fold: FloatProperty(
        update=_upd,
        name="Fold Time", default=3 / 18, min=0.02, max=0.6, subtype='FACTOR',
        description="How quickly the toes fold after leaving the ground "
                    "(fraction of the time in the air)")
    open: FloatProperty(
        update=_upd,
        name="Open Before Landing", default=4 / 18, min=0.02, max=0.6, subtype='FACTOR',
        description="How early before landing the toes start to open "
                    "(fraction of the time in the air). Fully open on landing")
    toe_intensity: FloatProperty(
        update=_upd,
        name="Toe Intensity", default=1.0, min=0.0, soft_max=1.5, subtype='FACTOR',
        description="How far the toes go from the base pose toward your open and "
                    "folded poses (author them extreme, then dial this down)")
    toe_base: EnumProperty(
        update=_upd,
        name="Base Pose", default='BLEND',
        items=[('BLEND', "Between", "A blend of the open and folded poses (Base Point)"),
               ('POSE', "Captured", "A base pose you captured"),
               ('REST', "Rest", "The skeleton's rest pose")],
        description="The pose the toes rest at with Toe Intensity 0")
    toe_base_point: FloatProperty(
        update=_upd,
        name="Base Point", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        description="Where the base sits between the poses: 0 = open, 1 = folded")
    fold_amount: FloatProperty(
        update=_upd,
        name="Fold Strength", default=1.0, min=0.0, soft_max=1.5,
        subtype='FACTOR',
        description="How much of the captured folded pose is used (above 1 "
                    "exaggerates it)")

    # --- Stride push --------------------------------------------------------
    surge: FloatProperty(
        update=_upd,
        name="Forward Push", default=0.015, min=0.0, soft_max=0.1,
        subtype='DISTANCE', unit='LENGTH',
        description="How far the hips surge forward on each stride (and fall "
                    "back between)")
    push_timing: FloatProperty(
        update=_upd,
        name="Push At", default=0.25, soft_min=0.0, soft_max=0.5, subtype='FACTOR',
        description="When the hips are furthest forward, after each landing "
                    "(fraction of the loop). Around the end of the contact = "
                    "the push-off")
    lean: FloatProperty(
        update=_upd,
        name="Forward Lean", default=math.radians(3), soft_min=0, soft_max=math.radians(20),
        subtype='ANGLE',
        description="How far the hips pitch forward on the push (keys the hip "
                    "bone's rotation)")

    # --- Neck: pull in & out ---------------------------------------------------
    neck_thrust: FloatProperty(
        update=_upd,
        name="Head Thrust", default=math.radians(8), soft_min=0, soft_max=math.radians(40),
        subtype='ANGLE',
        description="How far each neck bone pitches forward (head out) and "
                    "back (head in), once per step")
    neck_timing: FloatProperty(
        update=_upd,
        name="Head Out At", default=0.0, soft_min=0.0, soft_max=0.5, subtype='FACTOR',
        description="When the head is furthest out, after each landing "
                    "(fraction of the loop)")
    neck_snap: FloatProperty(
        update=_upd,
        name="Time Moving Out", default=0.3, min=0.05, max=0.95, subtype='FACTOR',
        description="Share of each step the head spends moving OUT. Low = a "
                    "quick jab forward and a slow pull back (pigeon-like); 0.5 = even")
    neck_level: FloatProperty(
        update=_upd,
        name="Keep Head Level", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
        description="The last bone of the neck chain (the head) counter-rotates "
                    "so the head stays level while the neck moves")
    neck_lag: FloatProperty(
        update=_upd,
        name="Delay per Bone", default=0.0, soft_min=0.0, soft_max=0.1, subtype='FACTOR',
        description="Each neck bone follows this much later (fraction of the loop)")

    # --- Arms ------------------------------------------------------------------
    arm_swing: FloatProperty(
        update=_upd,
        name="Arm Swing", default=math.radians(25), soft_min=-math.radians(60),
        soft_max=math.radians(80), subtype='ANGLE',
        description="Extra forward/back swing, opposite to the legs, added on top "
                    "of the arms' own animation (negative = less)")
    arm_timing: FloatProperty(
        update=_upd,
        name="Swing Timing", default=0.0, soft_min=-0.5, soft_max=0.5, subtype='FACTOR',
        description="Shift the arm swing in the loop (0 = an arm is furthest "
                    "back when the leg on its side lands)")
    elbow_bend: FloatProperty(
        update=_upd,
        name="Elbow Bend", default=0.0, soft_min=-math.radians(30), soft_max=math.radians(90),
        subtype='ANGLE', description="Extra constant elbow bend on top of the arms' pose")
    elbow_pump: FloatProperty(
        update=_upd,
        name="Elbow Pump", default=math.radians(10), soft_min=-math.radians(45),
        soft_max=math.radians(45), subtype='ANGLE',
        description="The elbow bends more when the arm is back (+) or forward (-)")
    arm_lag: FloatProperty(
        update=_upd,
        name="Delay per Bone", default=0.03, soft_min=0.0, soft_max=0.15, subtype='FACTOR',
        description="Forearm and hand trail the upper arm (fraction of the loop)")
    hand_flop: FloatProperty(
        update=_upd,
        name="Hand Flop", default=math.radians(8), soft_min=0, soft_max=math.radians(45),
        subtype='ANGLE', description="The wrist lags and flops with the swing")
    arms_out: FloatProperty(
        update=_upd,
        name="Arms Out", default=0.0, soft_min=-math.radians(30), soft_max=math.radians(45),
        subtype='ANGLE', description="Spread the arms away from the body (+) or in (-)")

    # --- Body: spine bob & tail ---------------------------------------------
    body_with_apply: BoolProperty(
        update=_upd,
        name="Include Spine, Neck & Tail", default=True,
        description="Apply to Character also keys the spine bob and the tail "
                    "(for the chains that are set)")
    bob_amount: FloatProperty(
        update=_upd,
        name="Bob Angle", default=math.radians(5), soft_min=0, soft_max=math.radians(25),
        subtype='ANGLE', description="Forward pitch of each spine bone on a landing")
    bob_freq: IntProperty(
        update=_upd,
        name="Bobs per Loop", default=2, min=1, max=4,
        description="2 = one bob per step")
    bob_timing: FloatProperty(
        update=_upd,
        name="Bob At", default=1 / 24, soft_min=-0.5, soft_max=0.5, subtype='FACTOR',
        description="When the first spine bone pitches furthest forward, after "
                    "the left landing (fraction of the loop)")
    bob_lag: FloatProperty(
        update=_upd,
        name="Delay per Bone", default=1 / 24, soft_min=0.0, soft_max=0.25, subtype='FACTOR',
        description="Each bone up the chain follows this much later (fraction "
                    "of the loop): the bob travels to the head")
    head_stabilize: FloatProperty(
        update=_upd,
        name="Steady Head", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        description="The last spine bone (head) counter-rotates to stay "
                    "level: 0 = rides along, 1 = cancels the bob")
    head_front: FloatProperty(
        update=_upd,
        name="Head Faces Front", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Humanoid: the head counter-turns to keep looking ahead "
                    "while the torso twists under it. 0 = as keyed, 1 = locked "
                    "ahead and level (its nod stays as keyed)")
    sway_amount: FloatProperty(
        update=_upd,
        name="Side Sway", default=math.radians(3), soft_min=0, soft_max=math.radians(20),
        subtype='ANGLE', description="Side-to-side turn, once per loop "
                                     "(toward the planted foot)")
    tail_lift: FloatProperty(
        update=_upd,
        name="Up & Down", default=math.radians(8), soft_min=0, soft_max=math.radians(40),
        subtype='ANGLE', description="Tail up/down per bone, twice per loop")
    tail_swing: FloatProperty(
        update=_upd,
        name="Side Swing", default=math.radians(6), soft_min=0, soft_max=math.radians(40),
        subtype='ANGLE', description="Tail side-to-side per bone, once per loop")
    tail_timing: FloatProperty(
        update=_upd,
        name="Lowest At", default=3 / 24, soft_min=-0.5, soft_max=0.5, subtype='FACTOR',
        description="When the tail's first bone is lowest, after the left "
                    "landing (fraction of the loop)")
    tail_lag: FloatProperty(
        update=_upd,
        name="Delay per Bone", default=2 / 24, soft_min=0.0, soft_max=0.3, subtype='FACTOR',
        description="Each tail bone follows this much later (fraction of the loop)")
    tail_boost: FloatProperty(
        update=_upd,
        name="Tip Moves More", default=1.0, min=0.0, soft_max=3.0,
        description="Extra motion toward the tail tip (0 = same on every "
                    "bone, 1 = the tip moves twice as much as the base)")

    # --- Live ----------------------------------------------------------------
    update_character: BoolProperty(
        update=lambda self, ctx: _on_update_toggle(self, ctx),
        name="Update Character", default=False,
        description="On: the cycle's keys are written onto the character now "
                    "and again whenever a setting changes (one undo step per "
                    "change). Off: nothing is written")
    live_rig: StringProperty(
        name="Live Rig", default="",
        description="Armature that Update Character writes to (the active one "
                    "when Update was switched on)")

    knee_poles: EnumProperty(
        update=_upd,
        name="Knee Poles", default='FIXED',
        items=[('FIXED', "Fixed", "The poles stay where you put them (constant "
                "keys; this action switches them to world space)"),
               ('FOLLOW', "Follow Foot", "Key the knee poles to follow the foot's "
                "position without turning with it"),
               ('KEEP', "Leave", "Don't touch the knee poles")],
        description="Knee pole controllers. A pole parented to the foot swings "
                    "around when the foot curls, flipping the knee")
    pole_forward: FloatProperty(
        update=_upd,
        name="Pole Forward / Back", default=0.0, soft_min=-0.5, soft_max=0.5,
        subtype='DISTANCE', unit='LENGTH',
        description="Move the knee poles forward (+) or back (-) from their "
                    "rest spot")
    pole_height: FloatProperty(
        update=_upd,
        name="Pole Height", default=0.0, soft_min=-0.5, soft_max=0.5,
        subtype='DISTANCE', unit='LENGTH',
        description="Move the knee poles up (+) or down (-) from their rest spot")
    pole_side: FloatProperty(
        update=_upd,
        name="Pole Out / In", default=0.0, soft_min=-0.3, soft_max=0.3,
        subtype='DISTANCE', unit='LENGTH',
        description="Move the knee poles away from the body (+) or toward the "
                    "middle (-), mirrored for each leg")
    body_type: EnumProperty(
        name="Character Type", default='BIRD',
        update=_upd,
        items=[('BIRD', "Bird", "Knees bend back, body leans forward. Neck thrust, "
                "toe fold and tail; the arm bones (wings) are left alone"),
               ('HUMAN', "Humanoid", "Knees bend forward, upright body. Arms swing; "
                "no neck thrust or toe fold")],
        description="Bird or Humanoid: which sections and motions the Cycle "
                    "Tool uses, and the shape of the preview figure")

    # --- Preview -----------------------------------------------------------
    show_preview: BoolProperty(
        name="Preview", default=False,
        update=lambda self, ctx: _tag_redraw(ctx),
        description="Show the gait preview in the corner of the 3D View: the "
                    "intention on top (follows every slider), your character's "
                    "legs below. Only drawn while the Cycle Tool is open in the "
                    "Animation tab")
    preview_scale: FloatProperty(
        name="Preview Size", default=1.0, min=0.5, max=2.5,
        update=lambda self, ctx: _tag_redraw(ctx),
        description="Size of the gait preview")

    # --- Panel -------------------------------------------------------------
    show_swing: BoolProperty(name="Manual Keys", default=False)
    show_intent: BoolProperty(name="Feet", default=True)
    show_apply: BoolProperty(name="Rig Setup", default=False)
    show_intent_more: BoolProperty(name="More", default=False)
    show_check: BoolProperty(name="Check", default=False)
    show_hips: BoolProperty(name="Hips", default=False)
    show_ik: BoolProperty(name="IK Snap Avoidance", default=False)
    show_tail: BoolProperty(name="Tail", default=False)
    show_toes: BoolProperty(name="Toes", default=False)
    show_body: BoolProperty(name="Spine & Head", default=False)
    show_neck: BoolProperty(name="Neck", default=False)
    show_arms: BoolProperty(name="Arms", default=False)
    show_timing: BoolProperty(name="Pose Timing", default=False)
    show_poses: BoolProperty(name="From Poses", default=False)
    adjusting: BoolProperty(name="Adjusting by Hand", default=False)


# ============================================================================
# Swing / Offset / Mirror
# ============================================================================

class _PoseOp:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (context.mode == 'POSE' and ob is not None and ob.type == 'ARMATURE'
                and bool(context.selected_pose_bones))


class ARANTOOLS_OT_CycleCaptureA(_PoseOp, Operator):
    """Remember the selected bones' current pose as pose A of a swing"""
    bl_idname = "arantools.cycle_capture_a"
    bl_label = "Capture Pose A"

    def execute(self, context):
        for pb in context.selected_pose_bones:
            pb[_POSE_A_KEY] = {k: v for k, v in _bone_channels(pb).items()}
        self.report({'INFO'}, f"Pose A captured on {len(context.selected_pose_bones)} bone(s). "
                              "Now pose B and click Key Swing.")
        return {'FINISHED'}


class ARANTOOLS_OT_CycleKeySwing(_PoseOp, Operator):
    """Key a looping swing between captured pose A and the current pose (B)
on the selected bones: A, B, A ... spread evenly over the loop, with a Cycles
modifier. Replaces the keys of the channels that differ between A and B"""
    bl_idname = "arantools.cycle_key_swing"
    bl_label = "Key Swing"

    def execute(self, context):
        ob = context.active_object
        p = context.scene.arantools_cycle
        start, L = loop_range(context.scene)
        action = _action(ob, create=True)
        step = L / (2 * p.swings)
        t0 = start + p.swing_offset
        done, missing = 0, []
        for pb in context.selected_pose_bones:
            a = pb.get(_POSE_A_KEY)
            if a is None:
                missing.append(pb.name)
                continue
            b = _bone_channels(pb)
            for prop, vb in b.items():
                va = list(a.get(prop, vb))
                for i, (x, y) in enumerate(zip(va, vb)):
                    if abs(x - y) < 1e-6:
                        continue
                    fc = _ensure_fcurve(ob, action, pb.name, prop, i)
                    if fc is None:
                        continue
                    keys = [(t0 + k * step, x if k % 2 == 0 else y, 'BEZIER')
                            for k in range(2 * p.swings + 1)]
                    _write_keys(fc, keys)
                    done += 1
        if missing:
            self.report({'WARNING'}, "No pose A on: " + ", ".join(missing))
        if not done:
            if not missing:
                self.report({'WARNING'}, "Pose B is the same as pose A: nothing to key.")
            return {'CANCELLED'}
        context.view_layer.update()
        self.report({'INFO'}, f"Keyed {done} swinging channel(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_CycleOffset(_PoseOp, Operator):
    """Slide the selected bones' keys in time (overlap). With Cascade, each
hierarchy level of the selection gets one more step: select spine, neck and
head to make the head follow the neck follow the spine"""
    bl_idname = "arantools.cycle_offset"
    bl_label = "Offset Selected"

    direction: FloatProperty(default=1.0, options={'HIDDEN'})

    def execute(self, context):
        ob = context.active_object
        action = _action(ob, write=True)
        if action is None:
            return {'CANCELLED'}
        p = context.scene.arantools_cycle
        sel = list(context.selected_pose_bones)
        depth = {pb.name: len(pb.parent_recursive) for pb in sel}
        levels = sorted(set(depth.values()))
        rank = {n: levels.index(d) for n, d in depth.items()}
        moved = 0
        for fc, bname, _prop in _bone_curves(action, set(depth)):
            steps = rank[bname] if p.cascade else 1
            if steps == 0:
                continue
            _ensure_cycles(fc)
            _shift_curve(fc, p.offset_frames * steps * self.direction)
            moved += 1
        context.view_layer.update()
        self.report({'INFO'}, f"Moved keys on {moved} curve(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_CycleMirrorHalf(_PoseOp, Operator):
    """Copy the selected bones' cycle onto their mirror bones (.l/.r ...),
mirrored and half a loop later. Key one leg or arm, get the other for free"""
    bl_idname = "arantools.cycle_mirror_half"
    bl_label = "Mirror Half Cycle"

    def execute(self, context):
        ob = context.active_object
        action = _action(ob, write=True)
        if action is None:
            return {'CANCELLED'}
        _start, L = loop_range(context.scene)
        sel = {pb.name for pb in context.selected_pose_bones}
        done, skipped = set(), set()
        for fc, bname, prop in _bone_curves(action, sel):
            mname = mirror_anim._mirror_name(bname)
            if mname is None or mname not in ob.pose.bones or mname in sel:
                skipped.add(bname)
                continue
            dst = _ensure_fcurve(ob, action, mname, prop, fc.array_index)
            if dst is None:
                skipped.add(bname)
                continue
            mirror_anim._copy_curve(fc, dst, fc.array_index in mirror_anim._FLIP.get(prop, ()))
            _ensure_cycles(fc)
            _ensure_cycles(dst)
            _shift_curve(dst, L / 2)
            done.add(mname)
        if not done:
            self.report({'WARNING'}, "No mirror bones found (or both sides selected).")
            return {'CANCELLED'}
        context.view_layer.update()
        msg = f"Mirrored onto {len(done)} bone(s), {L / 2:g} frames later."
        if skipped:
            msg += " Skipped: " + ", ".join(sorted(skipped))
        self.report({'INFO'}, msg)
        return {'FINISHED'}


# ============================================================================
# Foot planner
# ============================================================================

class _FootRig:
    """Geometry of one IK foot controller at its rest pose (basis = identity),
    computed from the bone matrices. Nothing is nudged or re-evaluated: a
    depsgraph update right after keys were written would re-play the
    animation over any nudge."""

    def __init__(self, ob, name, forward):
        self.ob = ob
        self.name = name
        pb = ob.pose.bones[name]
        self.pb = pb
        if pb.rotation_mode in {'QUATERNION', 'AXIS_ANGLE'}:
            raise ValueError(f"{name}: use an Euler rotation mode for the foot controller")
        # Armature-space frame the controller's own loc/rot/scale act in.
        M = pb.matrix @ pb.matrix_basis.inverted_safe()
        B_inv = pb.bone.matrix_local.inverted_safe()

        def rest_point(v):
            """A rest-pose point fixed to the controller, placed where it is
            with the controller at basis identity."""
            return M @ (B_inv @ v)

        self.h0 = M.translation.copy()
        bones = ob.data.bones
        toe = _arp_bone(ob, _ARP_TOE_PIVOT, name)
        self.toe0 = rest_point(bones[toe.name].head_local) if toe else self.h0.copy()
        # every point of the foot that can touch the floor: the toe pivot
        # and each toe's tip (with a strong curl these hang lowest)
        self.contacts = [self.toe0]
        for base_name in ("c_toes_middle3", "c_toes_index3", "c_toes_ring3",
                          "c_toes_thumb2", "c_toes_pinky3"):
            b = _arp_bone(ob, base_name, name)
            if b is not None:
                self.contacts.append(rest_point(bones[b.name].tail_local))
        thigh = _arp_bone(ob, _ARP_THIGH, name)
        shin = _arp_bone(ob, _ARP_SHIN, name)
        self.thigh_name = thigh.name if thigh else None
        self.reach = (thigh.length + shin.length) if (thigh and shin) else None
        ankle_rest = bones[shin.name].tail_local if shin else pb.bone.head_local
        self.ankle0 = rest_point(ankle_rest)
        self._M, self._B_inv = M, B_inv
        self._toe_cache = {}
        # ankle as a point fixed to the controller (pose-matrix space)
        self.ankle_local = B_inv @ ankle_rest
        # How far the middle of the foot (ankle to toe tip) sits from the
        # hip: the contact is centred under the hip, not around the rest foot.
        # rest pose: the same whatever frame you're on or what is keyed
        hip0 = bones[thigh.name].head_local.copy() if thigh else self.ankle0
        mid = (self.ankle0 + self.toe0) / 2
        self.center_shift = (hip0 - mid).dot(forward.normalized())

        # Location: local channel -> armature-space motion.
        self.J = M.to_3x3()
        self.Jinv = self.J.inverted_safe()

        # Pitch: the Euler channel whose axis lines up with the side axis,
        # and the sign that puts the toes down.
        fwd = forward.normalized()
        side = fwd.cross(Vector((0, 0, 1))).normalized()
        axes = [(self.J @ Vector(e)).normalized()
                for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
        self.pitch_index = max(range(3), key=lambda i: abs(axes[i].dot(side)))
        axis = axes[self.pitch_index]
        probe = Matrix.Rotation(0.1, 3, axis) @ fwd
        self.pitch_sign = 1.0 if probe.z < 0 else -1.0
        self.pitch_axis = axis * self.pitch_sign      # +theta = toes down

    def toe_tips(self, p, w):
        """[(offset from the controller, floor height)] of the toe tips with
        the captured toe poses blended open (w=0) -> folded (w=1), Toe
        Intensity and the base pose applied, mirrored for the right foot.
        Empty when no toe poses are captured or toes are off."""
        if not p.toe_curl or is_humanoid(p):
            return []
        key = round(w, 2)
        if key in self._toe_cache:
            return self._toe_cache[key]
        ob = self.ob
        poses = toe_poses(ob)
        out = []
        if "OPEN" in poses and "FOLD" in poses:
            bones = ob.data.bones
            suf = _side_suffix(self.name) or ""
            # toe bones of THIS foot: authored ones, or mirrors of them
            mine = {}
            for b in _toe_bones(ob, poses):
                if b.endswith(suf):
                    mine[b] = (b, False)
                else:
                    m = mirror_anim._mirror_name(b)
                    if m and m in ob.pose.bones and m.endswith(suf) and m not in mine:
                        mine[m] = (b, True)
            cache = {}

            def basis(name):
                src, flip = mine[name]
                pb = ob.pose.bones[name]
                chans = {}
                for prop, cur in _bone_channels(ob.pose.bones[src]).items():
                    vals = []
                    for i in range(len(cur)):
                        o = toe_channel(p, poses, src, prop, i, cur[i], 'OPEN')
                        f = toe_channel(p, poses, src, prop, i, cur[i], 'FOLD')
                        v = o + (f - o) * w
                        if flip and i in mirror_anim._FLIP.get(prop, ()):
                            v = -v
                        vals.append(v)
                    chans[prop] = vals
                rp = _rot_prop(pb)
                q = _to_quat(pb, chans.get(rp, list(_DEFAULTS[rp])))
                return Matrix.LocRotScale(Vector(chans.get('location', (0, 0, 0))), q,
                                          Vector(chans.get('scale', (1, 1, 1))))

            def pose_m(name):
                """Rest-space pose matrix; bones outside the toe set stay at rest."""
                if name in cache:
                    return cache[name]
                b = bones[name]
                if name not in mine or b.parent is None:
                    m = b.matrix_local.copy()
                else:
                    par = b.parent
                    m = pose_m(par.name) @ (par.matrix_local.inverted_safe() @ b.matrix_local)                         @ basis(name)
                cache[name] = m
                return m

            parents = {bones[n].parent.name for n in mine if bones[n].parent}
            for n in mine:
                if n in parents:
                    continue                      # only chain ends are tips
                b = bones[n]
                tip = pose_m(n) @ Vector((0.0, b.length, 0.0))
                pt = self._M @ (self._B_inv @ tip)
                floor = (self._M @ (self._B_inv @ b.tail_local)).z
                out.append((pt - self.h0, floor))
        self._toe_cache[key] = out
        return out

    def to_local(self, head, theta):
        loc = self.Jinv @ (head - self.h0)
        rot = theta * self.pitch_sign
        return loc, rot

    def rot(self, theta):
        return Matrix.Rotation(theta, 3, self.pitch_axis)


class NominalFoot:
    """A generic foot for drawing the gait intention without a rig. Forward
    is +X, up is +Z; the controller sits at the ankle."""

    def __init__(self, ankle_h=0.036, toe=(0.045, 0.011), ankle=(0.0, 0.0), leg=0.26):
        self.h0 = Vector((0.0, 0.0, ankle_h))
        self.toe0 = self.h0 + Vector((toe[0], 0.0, toe[1] - ankle_h))
        self.ankle0 = self.h0 + Vector((ankle[0], 0.0, ankle[1]))
        self.pitch_axis = Vector((0.0, 1.0, 0.0))     # +theta = toes down
        mid = (self.ankle0 + self.toe0) / 2
        self.center_shift = -mid.x
        self.leg = leg

    def rot(self, theta):
        return Matrix.Rotation(theta, 3, self.pitch_axis)


def _plan_foot(fr, p, L, fwd, width_dir):
    """Keys of one foot as [(t, head, theta, interp)], t from its landing.

    Contact Frames / Contact Length cover the whole time on the ground: the
    flat part, then the toe-off peel (the toe tip keeps travelling with the
    ground while the heel lifts)."""
    if is_air_run(p):
        return _plan_air(fr, p, L, fwd, width_dir)
    Dc = min(p.contact_frames, L * 0.8)
    Dp = min(p.toe_off_frames, Dc * 0.6)
    Ds = Dc - Dp
    e = p.foot_ease
    # Easing holds the foot at the extremes: up behind sooner, reached
    # forward sooner (and held there until it lands).
    Dr = min(p.reach_frames * (1 + 1.5 * e), (L - Dc) * 0.45)
    half = p.contact_length / 2
    v = p.contact_length / Dc
    side0 = fr.h0 - fwd * fr.h0.dot(fwd)
    side0.z = 0.0                     # how far this foot sits from the middle
    base = (fr.h0 + width_dir * (p.step_width - side0.length * p.center_pull)
            + fwd * (fr.center_shift + p.contact_offset))
    o_toe = fr.toe0 - fr.h0

    def planted(t):
        return base + fwd * (half - v * t)

    keys = [(0.0, planted(0.0), 0.0, 'LINEAR'),
            (Ds, planted(Ds), 0.0, 'BEZIER')]
    # Peel off the toe tip: the toe keeps travelling with the ground while
    # the heel lifts.
    for u in (0.5, 1.0):
        t = Ds + Dp * u
        theta = p.toe_off_angle * (u * u * (3 - 2 * u))
        toe = base + o_toe + fwd * (half - v * t)
        keys.append((t, toe - fr.rot(theta) @ o_toe, theta, 'BEZIER'))
    peel_head = keys[-1][1]
    swing = L - Dc - Dr
    t_lift = Dc + p.lift_at * (1 - 0.5 * e) * swing
    back = (peel_head - base).dot(fwd)
    f_lift = back + (half - back) * 0.2
    f_reach = half + p.reach_overshoot * p.contact_length
    z_reach = p.lift_height * 0.25
    if is_humanoid(p):
        # the two stride poses of a rough cycle: heel kick behind, knee
        # drive in front (0 = the default path above)
        if p.kick_back > 1e-6:
            f_lift = -p.kick_back
        if p.front_reach > 1e-6:
            f_reach = p.front_reach
        if p.knee_drive > 1e-6:
            z_reach = p.knee_drive
    keys.append((t_lift, base + fwd * f_lift + Vector((0, 0, p.lift_height)),
                 p.curl_angle, 'BEZIER'))
    keys.append((L - Dr, base + fwd * f_reach + Vector((0, 0, z_reach)),
                 -p.reach_angle, 'BEZIER'))
    keys.append((float(L), planted(0.0), 0.0, 'LINEAR'))
    keys = _hold_up(keys, base.z, p)
    return _ground_clear(fr, keys, L, Dc, p)


def _hold_up(keys, base_z, p):
    """Hold Feet Up: raise the lowest part of the foot path off the ground
    by a share of Foot Lift, keeping the top where it is."""
    raise_ = p.hold_up * p.lift_height
    if raise_ <= 1e-6:
        return keys
    top = max(k[1].z - base_z for k in keys)
    squash = 1 - raise_ / top if top > raise_ else 0.0
    out = []
    for t, head, theta, interp in keys:
        zr = head.z - base_z
        out.append((t, Vector((head.x, head.y, base_z + raise_ + zr * squash)), theta,
                    'BEZIER' if interp == 'LINEAR' else interp))
    return out


def _plan_air(fr, p, L, fwd, width_dir):
    """Air Run (Time on Ground = 0): the foot travels one smooth closed loop
    per cycle, never planting. Back along the bottom, up and curled behind,
    over the top, reaching forward. 8 keys, all smooth; t = 0 is the lowest
    point (Left Foot Down At)."""
    half = p.contact_length / 2
    side0 = fr.h0 - fwd * fr.h0.dot(fwd)
    side0.z = 0.0
    base = (fr.h0 + width_dir * (p.step_width - side0.length * p.center_pull)
            + fwd * (fr.center_shift + p.contact_offset))
    up = Vector((0, 0, 1))
    # (angle around the loop from the bottom, toes-down pitch there)
    poses_list = [
        (0.00, 0.0),                                   # bottom, under the body
        (0.25, p.toe_off_angle),                       # back: pushing off
        (0.375, p.curl_angle),                         # back and up: curled
        (0.50, p.curl_angle * 0.6),                    # top
        (0.625, 0.0),                                  # swinging forward
        (0.75, -p.reach_angle),                        # front: reaching
        (0.875, -p.reach_angle * 0.5),                 # coming down
        (1.0, 0.0),
    ]

    def pitch_at(ua):
        ua %= 1.0
        for (u0, t0_), (u1, t1_) in zip(poses_list, poses_list[1:]):
            if u0 <= ua <= u1:
                k = (ua - u0) / (u1 - u0)
                return t0_ + (t1_ - t0_) * k
        return 0.0
    # Exponential easing: time runs slow at the back and front extremes of
    # the loop (angle 1/4 and 3/4) and fast through the middle.
    c = 0.45 * p.foot_ease
    n = 12 if c > 0.15 else 8
    keys = []
    for k in range(n):
        th = 2 * math.pi * k / n
        a = th + c * math.sin(2 * th)
        x = -half * math.sin(a)           # backward first, forward over the top
        z = p.lift_height * (1 - math.cos(a)) / 2
        keys.append((k * L / n, base + fwd * x + up * z, pitch_at(a / (2 * math.pi)), 'BEZIER'))
    keys.append((float(L), keys[0][1].copy(), keys[0][2], 'BEZIER'))
    keys = _hold_up(keys, base.z, p)
    return _ground_clear(fr, keys, L, 0.0, p)


def _clear_count(fr, p, L):
    """How many keys the floor clearance had to add for this foot."""
    fwd = _FORWARD[p.forward]
    out = Vector((fr.h0.x, fr.h0.y, 0))
    out = out - fwd * out.dot(fwd)
    wd = out.normalized() if out.length > 1e-6 else Vector((0, 0, 0))
    _CLEAR["n"] = 0
    _plan_foot(fr, p, L, fwd, wd)
    return _CLEAR["n"]


_CLEAR = {"n": 0}


def _ground_clear(fr, keys, L, Dc, p=None):
    """In the swing, lift the foot wherever the toes would dip under the
    ground (a strong curl, a low lift, or the toe-fold poses), adding a key
    only where needed."""
    # each contact point: its offset from the controller, and its height
    # when the foot is flat on the ground (= the floor for that point)
    pts = [(c - fr.h0, c.z) for c in getattr(fr, "contacts", [fr.toe0])]
    use_toes = p is not None and hasattr(fr, "toe_tips")
    gstep = 0.5 if is_humanoid(p) else 0.25

    def points(t):
        if not use_toes:
            return pts
        return pts + fr.toe_tips(p, toe_weight(p, L, t))
    for _ in range(8):
        sample = keys_sampler(keys, L)
        worst = (0.0, None)
        t = Dc + gstep
        while t < L - 0.25:
            head, theta = sample(t)
            R = fr.rot(theta)
            depth = max(floor - (head + R @ o).z for o, floor in points(t))
            if depth > worst[0]:
                worst = (depth, t)
            t += gstep
        if worst[0] <= 1e-4:
            break
        tw = worst[1]
        _CLEAR["n"] += 1
        lift = Vector((0, 0, worst[0] + 0.003))
        near = [i for i, k in enumerate(keys) if abs(k[0] - tw) < 0.3]
        if near:                          # on a key: raise that key
            for i in near:
                t, head, theta, interp = keys[i]
                keys[i] = (t, head + lift, theta, interp)
            if keys[0][0] == 0.0 and keys[-1][0] == float(L):   # keep the loop closed
                keys[-1] = (keys[-1][0], keys[0][1].copy(), keys[0][2], keys[-1][3])
        else:
            head, theta = sample(tw)
            keys.append((tw, head + lift, theta, 'BEZIER'))
            keys.sort(key=lambda k: k[0])
    return keys


# Sampling planned keys (Hermite, cyclic) for the preview and the reach fit.

def _hermite(p0, p1, m0, m1, u, dt):
    u2, u3 = u * u, u * u * u
    return ((2 * u3 - 3 * u2 + 1) * p0 + (u3 - 2 * u2 + u) * dt * m0
            + (-2 * u3 + 3 * u2) * p1 + (u3 - u2) * dt * m1)


def keys_sampler(keys, L):
    """keys: [(t, head Vector, theta, interp)] from 0 to L (last = first + L).
    Returns f(t) -> (head, theta), looping."""
    n = len(keys)
    ts = [k[0] for k in keys]
    vals = [Vector((k[1].x, k[1].y, k[1].z, k[2])) for k in keys]

    def at(i):
        # cyclic neighbour lookup with the duplicate end key skipped
        if i < 0:
            return ts[n - 1 + i] - L, vals[n - 1 + i]
        if i >= n:
            return ts[i - n + 1] + L, vals[i - n + 1]
        return ts[i], vals[i]

    def tangent(i):
        ta, va = at(i - 1)
        tb, vb = at(i + 1)
        tv, vv = at(i)
        m = (vb - va) / max(tb - ta, 1e-6)
        # auto-clamped handles are flat at an extreme: copy that per channel
        for c in range(4):
            if (vv[c] - va[c]) * (vb[c] - vv[c]) <= 0:
                m[c] = 0.0
        return m

    tans = [tangent(i) for i in range(n)]

    def f(t):
        t = t % L
        for i in range(n - 1):
            if ts[i] <= t <= ts[i + 1]:
                dt = max(ts[i + 1] - ts[i], 1e-6)
                u = (t - ts[i]) / dt
                if keys[i][3] == 'LINEAR':
                    v = vals[i].lerp(vals[i + 1], u)
                else:
                    v = _hermite(vals[i], vals[i + 1], tans[i], tans[i + 1], u, dt)
                return Vector((v.x, v.y, v.z)), v.w
        return Vector(vals[0][:3]), vals[0][3]
    return f


def _pole_offset(ob, p, pole, fwd):
    """Pole Forward / Height / Out-In as an armature-space vector."""
    up = Vector((0, 0, 1))
    side = fwd.cross(up).normalized()
    head = ob.data.bones[pole.name].head_local
    out = side if head.dot(side) >= 0 else -side
    return fwd * p.pole_forward + up * p.pole_height + out * p.pole_side


_POLES_KEY = "arantools_cycle_poles"


def stored_poles(ob):
    """{pole bone: {"at": armature position, "rel": offset from its foot
    controller}} stored with Store Pole Positions."""
    raw = ob.get(_POLES_KEY) if ob is not None else None
    if not raw:
        return {}
    return {k: {"at": Vector(v["at"]), "rel": Vector(v["rel"])} for k, v in raw.items()}


class ARANTOOLS_OT_CycleStorePoles(Operator):
    """Remember where the knee poles are now (move them in the viewport
    first). Fixed keeps them exactly there, Follow Foot keeps that offset from
    each foot; the Pole sliders then nudge from this spot"""
    bl_idname = "arantools.cycle_store_poles"
    bl_label = "Store Pole Positions"
    bl_options = {'REGISTER', 'UNDO'}

    clear: BoolProperty(default=False, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        p = context.scene.arantools_cycle
        if self.clear:
            if _POLES_KEY in ob.keys():
                del ob[_POLES_KEY]
            self.report({'INFO'}, "Knee poles back to their rest spot.")
        else:
            out = {}
            for n in (p.foot_l, p.foot_r):
                pole = _arp_bone(ob, "c_leg_pole", n) if n in ob.pose.bones else None
                if pole is None:
                    continue
                foot = ob.pose.bones[n]
                out[pole.name] = {"at": list(pole.head), "rel": list(pole.head - foot.head)}
            if not out:
                self.report({'WARNING'}, "No knee poles found (Auto-Rig Pro c_leg_pole).")
                return {'CANCELLED'}
            ob[_POLES_KEY] = out
            with suspended():
                p.pole_forward = p.pole_height = p.pole_side = 0.0
                if p.knee_poles == 'KEEP':
                    p.knee_poles = 'FIXED'
            self.report({'INFO'}, f"Stored {len(out)} knee pole position(s).")
        refresh(context)
        _tag_redraw(context)
        return {'FINISHED'}


def _key_pole_fixed(ob, action, p, fr, start, L):
    """The knee pole stays in one spot: its rest spot moved by the Pole
    sliders. Constant keys, and the pole's parent switch keyed to world
    (Auto-Rig Pro pole_parent = 0) in this action only."""
    pole = _arp_bone(ob, "c_leg_pole", fr.name)
    if pole is None:
        return False
    fwd = _FORWARD[p.forward]
    stored = stored_poles(ob).get(pole.name)
    spot = stored["at"] if stored else ob.data.bones[pole.name].head_local
    target = spot + _pole_offset(ob, p, pole, fwd)
    # world-space frame of the pole: Child Of (world target) @ rest
    F = pole.bone.matrix_local.copy()
    for con in pole.constraints:
        if con.type == 'CHILD_OF' and con.subtarget and con.subtarget != fr.name:
            tgt = ob.pose.bones.get(con.subtarget)
            if tgt is not None:
                F = tgt.matrix @ con.inverse_matrix @ F
            break
    local = F.inverted_safe() @ target
    for i in range(3):
        _write_keys(_ensure_fcurve(ob, action, pole.name, 'location', i),
                    [(start, local[i], 'CONSTANT'), (start + L, local[i], 'CONSTANT')])
    if "pole_parent" in pole.keys():
        path = f'pose.bones["{pole.name}"]["pole_parent"]'
        fc = _find_action_fcurve(action, path, 0)
        if fc is None:
            ensure = getattr(action, 'fcurve_ensure_for_datablock', None)
            fc = ensure(ob, path, index=0, group_name=pole.name) if ensure else None
            if fc is None:
                pole["pole_parent"] = 0
                pole.keyframe_insert('["pole_parent"]', frame=start)
                fc = _find_action_fcurve(action, path, 0)
        if fc is not None:
            _write_keys(fc, [(start, 0.0, 'CONSTANT'), (start + L, 0.0, 'CONSTANT')])
    return True


def _key_pole(ob, action, fr, keys, t0):
    """Key the leg's knee pole so it follows the foot's planned position
    (keeping its rest offset) but never turns with the foot. Works whether
    the pole is parented to the foot (Auto-Rig Pro pole_parent = 1) or to
    the world. Same key times as the foot."""
    pole = _arp_bone(ob, "c_leg_pole", fr.name)
    if pole is None:
        return False
    bones = ob.data.bones
    p = bpy.context.scene.arantools_cycle
    stored = stored_poles(ob).get(pole.name)
    rel = stored["rel"] if stored else bones[pole.name].head_local - bones[fr.name].head_local
    offset = rel + _pole_offset(ob, p, pole, _FORWARD[p.forward])
    M_pole = pole.matrix @ pole.matrix_basis.inverted_safe()
    follows_foot = bool(pole.get("pole_parent", 0))
    if follows_foot:
        C_now_inv = fr.pb.matrix.inverted_safe()
        M_foot = fr.pb.matrix @ fr.pb.matrix_basis.inverted_safe()
    chans = [[], [], []]
    for t, head, theta, interp in keys:
        frame = M_pole
        if follows_foot:
            loc, rot = fr.to_local(head, theta)
            e = Euler((0.0, 0.0, 0.0), fr.pb.rotation_mode)
            e[fr.pitch_index] = rot
            C_t = M_foot @ Matrix.LocRotScale(loc, e.to_quaternion(), Vector((1, 1, 1)))
            frame = C_t @ C_now_inv @ M_pole
        target = head + offset
        local = frame.to_3x3().inverted_safe() @ (target - frame.translation)
        for i in range(3):
            chans[i].append((t0 + t, local[i], interp))
    for i in range(3):
        _write_keys(_ensure_fcurve(ob, action, pole.name, 'location', i), chans[i])
    return True


def _key_foot(ob, action, fr, keys, t0):
    loc_keys = [[], [], []]
    rot_keys = []
    for t, head, theta, interp in keys:
        loc, rot = fr.to_local(head, theta)
        for i in range(3):
            loc_keys[i].append((t0 + t, loc[i], interp))
        rot_keys.append((t0 + t, rot, interp))
    for i in range(3):
        _write_keys(_ensure_fcurve(ob, action, fr.name, 'location', i), loc_keys[i])
    _write_keys(_ensure_fcurve(ob, action, fr.name, 'rotation_euler', fr.pitch_index), rot_keys)


def _hip_dir(ob, hip_name, v):
    """Local location change that moves the hip bone 1 unit along `v`."""
    pb = ob.pose.bones[hip_name]
    J = (pb.matrix @ pb.matrix_basis.inverted_safe()).to_3x3()
    return J.inverted_safe() @ v


def _hip_up(ob, hip_name):
    """Local location change that moves the hip bone 1 unit straight up
    (armature space), from its matrices (no nudging, see _FootRig)."""
    pb = ob.pose.bones[hip_name]
    J = (pb.matrix @ pb.matrix_basis.inverted_safe()).to_3x3()
    return J.inverted_safe() @ Vector((0, 0, 1))


_HIP_BASE_KEY = "arantools_cycle_hip_base_v2"        # v1 could be already sunk


def _original(action):
    """The action as it was before the Cycle Tool wrote to it (its backup),
    or the action itself if nothing was written yet. Base poses are always
    measured here, never from keys the tool wrote: those already contain
    the bounce and the hip lowering, and measuring them again would make the
    hips sink a little more every time."""
    if action is not None:
        sb = action.get(_SNAPBASE_KEY)
        if isinstance(sb, bpy.types.Action):
            return sb         # Humanoid: the looping rough cycle, with Snap
        lb = action.get(_LOOPBASE_KEY)
        if isinstance(lb, bpy.types.Action):
            return lb         # Humanoid: the rough cycle, made to loop
    return backup_of(action) or action


def _hip_base(ob, action, hip_name, start, L):
    """The hips' average location in the original animation (kept on the
    action, so re-keying doesn't drift)."""
    stored = action.get(_HIP_BASE_KEY)
    if stored is not None and stored.get("bone") == hip_name:
        return Vector(stored["loc"])
    src = _original(action)
    base = Vector(_DEFAULTS['location'])
    for i in range(3):
        fc = _find_action_fcurve(src, _bone_path(hip_name, 'location'), i)
        if fc is not None and len(fc.keyframe_points):
            base[i] = sum(fc.evaluate(start + L * k / 24) for k in range(24)) / 24
    action[_HIP_BASE_KEY] = {"bone": hip_name, "loc": list(base)}
    return base


def hip_offset(p, L, t, land):
    """(up, forward) offset of the hips at time t: the bounce (lowest after
    each landing) and the stride push (furthest forward at Push Timing),
    both twice per loop."""
    t_low = land + p.contact_frames / 2 + p.bounce_delay
    k = p.bounce_scale
    mid = (p.bounce_up - p.bounce_down) / 2 * k
    amp = (p.bounce_up + p.bounce_down) / 2 * k
    up = mid - amp * math.cos(4 * math.pi * (t - t_low) / L) if p.bounce else 0.0
    fw = p.surge * math.cos(4 * math.pi * (t - land - p.push_timing * L) / L)
    return up, fw


def _key_hips(ob, action, p, start, L, height):
    """Hips: bounce down after each landing and up in the air, pushed forward
    on each stride, around their average position from before the first
    Apply. Keys only at the bounce and push extremes."""
    up_local = _hip_up(ob, p.hip_bone)
    fwd_local = _hip_dir(ob, p.hip_bone, _FORWARD[p.forward])
    base = _hip_base(ob, action, p.hip_bone, start, L)
    land = start + p.contact_start
    t_low = land + p.contact_frames / 2 + p.bounce_delay
    times = [t_low + k * L / 4 for k in range(4)]
    if p.surge > 1e-6:
        times += [land + p.push_timing * L + k * L / 4 for k in range(4)]
    times = _loop_times(times, L)
    for i in range(3):
        if abs(up_local[i]) < 1e-3 and (p.surge < 1e-6 or abs(fwd_local[i]) < 1e-3):
            continue
        keys = []
        for t in times:
            up, fw = hip_offset(p, L, t, land)
            v = base[i] + (height + up) * up_local[i] + fw * fwd_local[i]
            keys.append((t, v, 'BEZIER'))
        _write_keys(_ensure_fcurve(ob, action, p.hip_bone, 'location', i), keys)


def leg_points(ob, foot_name):
    """(hip, knee, ankle, toe base, toe tip) of an Auto-Rig Pro leg in
    armature space, as currently evaluated, or None. The tip is the middle
    toe's tip, so toe folds show."""
    th = _arp_bone(ob, _ARP_THIGH, foot_name)
    sh = _arp_bone(ob, _ARP_SHIN, foot_name)
    if th is None or sh is None:
        return None
    foot = _arp_bone(ob, "foot", foot_name)
    tip = _arp_bone(ob, "c_toes_middle3", foot_name) or _arp_bone(ob, _ARP_TOE_PIVOT, foot_name)
    pts = [th.head.copy(), sh.head.copy(), sh.tail.copy()]
    if foot is not None:
        pts.append(foot.tail.copy())
    if tip is not None:
        pts.append((tip.tail if tip.name.startswith("c_toes_middle") else tip.head).copy())
    return tuple(pts)


# Sampled legs per rig, for the preview overlay: {rig name: {...}}.
CHAR_CACHE = {}


def _cache_legs(ob, p, start, L, frames):
    """frames: {frame: {foot name: leg_points}}"""
    CHAR_CACHE[ob.name] = {"start": start, "L": L, "frames": frames,
                           "feet": [p.foot_l, p.foot_r]}


# ============================================================================
# Toes: fold on exit, open on landing
# ============================================================================

_TOE_POSES_KEY = "arantools_toe_poses"
_TOE_SKIP = ("_fk", "_ik", "_pole", "_track", "_end")


def toe_phases(p, L):
    """Toe key times (from landing) and weights: 0 = open, 1 = folded."""
    Dc = min(p.contact_frames, L * 0.8)
    Dp = min(p.toe_off_frames, Dc * 0.6)
    t_fold0 = Dc - Dp * 0.5
    t_fold1 = Dc + p.fold_frames
    t_open0 = L - p.open_frames
    if t_fold1 > t_open0:                    # not enough swing: meet halfway
        mid = (t_fold1 + t_open0) / 2
        t_fold1 = t_open0 = mid
    return [(0.0, 0.0), (t_fold0, 0.0), (t_fold1, 1.0), (t_open0, 1.0), (float(L), 0.0)]


def toe_weight(p, L, t):
    """Fold weight at time t from landing (smoothstep between keys)."""
    keys = toe_phases(p, L)
    t = t % L
    for (ta, wa), (tb, wb) in zip(keys, keys[1:]):
        if ta <= t <= tb:
            u = 0.0 if tb - ta < 1e-6 else (t - ta) / (tb - ta)
            u = u * u * (3 - 2 * u)
            return wa + (wb - wa) * u
    return 0.0


def _default_toe_bones(ob, foot_name):
    suf = _side_suffix(foot_name)
    if suf is None:
        return []
    return [pb.name for pb in ob.pose.bones
            if pb.name.startswith("c_toes_") and pb.name.endswith(suf)
            and not any(x in pb.name[:-len(suf)] for x in _TOE_SKIP)]


def toe_poses(ob):
    """{'OPEN': {bone: {prop: [values]}}, 'FOLD': {...}} as plain dicts."""
    raw = ob.get(_TOE_POSES_KEY)
    if raw is None:
        return {}
    out = {}
    for kind in ("OPEN", "FOLD", "BASE"):
        if kind in raw:
            out[kind] = {b: {pr: list(v) for pr, v in ch.items()}
                         for b, ch in raw[kind].items()}
    return out


def _foot_phase(p, L, bone_name):
    """0 for bones on the left foot's side, L/2 for the right."""
    suf_l = _side_suffix(p.foot_l) or ""
    return 0.0 if suf_l and bone_name.endswith(suf_l) else L / 2


def toe_channel(p, poses, bname, prop, i, current, kind):
    """Value of one toe channel for 'OPEN', 'FOLD' or 'BASE', with the base
    pose and Toe Intensity applied."""
    rest = _DEFAULTS.get(prop)
    r = rest[i] if rest and i < len(rest) else current

    def raw(k):
        pose = poses.get(k, {}).get(bname, {})
        return pose[prop][i] if prop in pose and i < len(pose[prop]) else r

    o, f = raw("OPEN"), raw("FOLD")
    if p.toe_base == 'REST':
        b = r
    elif p.toe_base == 'POSE' and "BASE" in poses:
        b = raw("BASE")
    else:
        b = o + (f - o) * p.toe_base_point
    if kind == 'BASE':
        return b
    return b + ((o if kind == 'OPEN' else f) - b) * p.toe_intensity


def _toe_bones(ob, poses):
    names = set()
    for pose in poses.values():
        names |= set(pose)
    return [n for n in names if n in ob.pose.bones]


def _key_toes(ob, action, p, start, L):
    """Key every captured toe bone (and its mirror): open on landing, folded
    in the air, around the base pose. Returns the number of bones keyed."""
    poses = toe_poses(ob)
    if "OPEN" not in poses or "FOLD" not in poses:
        return 0
    times = toe_phases(p, L)
    done = set()
    authored = set(poses.get("OPEN", {})) | set(poses.get("FOLD", {}))
    for bname in _toe_bones(ob, poses):
        pb = ob.pose.bones[bname]
        chans = _bone_channels(pb)
        targets = [(bname, False)]
        mname = mirror_anim._mirror_name(bname)
        if mname and mname in ob.pose.bones and mname not in authored:
            targets.append((mname, True))
        for prop, cur in chans.items():
            for i in range(len(cur)):
                a = toe_channel(p, poses, bname, prop, i, cur[i], 'OPEN')
                f = toe_channel(p, poses, bname, prop, i, cur[i], 'FOLD')
                if abs(a - f) < 1e-6:
                    continue
                for tname, flip in targets:
                    sgn = -1.0 if flip and i in mirror_anim._FLIP.get(prop, ()) else 1.0
                    t0 = start + p.contact_start + _foot_phase(p, L, tname)
                    keys = [(t0 + t, sgn * (a if w < 0.5 else f), 'BEZIER')
                            for t, w in times]
                    fc = _ensure_fcurve(ob, action, tname, prop, i)
                    if fc is not None:
                        _write_keys(fc, keys)
                        done.add(tname)
    return len(done)


class ARANTOOLS_OT_CycleCaptureToes(Operator):
    """Remember the current toe pose of ONE foot as the open (landing) or
the folded (exit) pose. Uses the selected toe controls, or every Auto-Rig
Pro toe of the left foot when none is selected. The other foot gets it
mirrored"""
    bl_idname = "arantools.cycle_capture_toes"
    bl_label = "Capture Toe Pose"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('OPEN', "Open", ""), ('FOLD', "Folded", ""), ('BASE', "Base", "")])

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.type == 'ARMATURE'

    def execute(self, context):
        ob = context.active_object
        p = context.scene.arantools_cycle
        names = [pb.name for pb in (context.selected_pose_bones or [])]
        if not names:
            names = _default_toe_bones(ob, p.foot_l)
        if not names:
            self.report({'WARNING'}, "Select the toe controls of one foot.")
            return {'CANCELLED'}
        # one foot only: drop bones whose mirror is also in the list
        names = [n for n in names
                 if not (mirror_anim._mirror_name(n) in names
                         and _foot_phase(p, 2, n) != 0.0)]
        raw = toe_poses(ob)
        raw[self.kind] = {n: _bone_channels(ob.pose.bones[n]) for n in names}
        ob[_TOE_POSES_KEY] = raw
        if self.kind == 'BASE':
            with suspended():
                p.toe_base = 'POSE'
        label = {"OPEN": "open", "FOLD": "folded", "BASE": "base"}[self.kind]
        self.report({'INFO'}, f"Captured the {label} toe pose on {len(names)} bone(s).")
        refresh(context)
        _tag_redraw(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleShowToes(Operator):
    """Put a captured toe pose back on the toes (both feet) so you can
tweak it and capture again"""
    bl_idname = "arantools.cycle_show_toes"
    bl_label = "Show Toe Pose"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('OPEN', "Open", ""), ('FOLD', "Folded", ""), ('BASE', "Base", "")])

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.type == 'ARMATURE'

    def execute(self, context):
        ob = context.active_object
        p = context.scene.arantools_cycle
        poses = toe_poses(ob)
        if self.kind != 'BASE' and self.kind not in poses:
            self.report({'WARNING'}, "That pose isn't captured yet.")
            return {'CANCELLED'}
        bones = _toe_bones(ob, poses) or _default_toe_bones(ob, p.foot_l)
        for bname in bones:
            src = ob.pose.bones[bname]
            for tname, flip in ((bname, False), (mirror_anim._mirror_name(bname), True)):
                if not tname or tname not in ob.pose.bones:
                    continue
                pb = ob.pose.bones[tname]
                for prop, cur in _bone_channels(src).items():
                    vals = []
                    for i in range(len(cur)):
                        if self.kind == 'BASE':
                            val = toe_channel(p, poses, bname, prop, i, cur[i], 'BASE')
                        else:
                            val = poses[self.kind].get(bname, {}).get(prop, cur)[i]
                        if flip and i in mirror_anim._FLIP.get(prop, ()):
                            val = -val
                        vals.append(val)
                    setattr(pb, prop, vals)
        context.view_layer.update()
        return {'FINISHED'}


class ARANTOOLS_OT_CycleKeyToes(Operator):
    """Key only the toe fold/open on both feet (same timing as Apply to
Character)"""
    bl_idname = "arantools.cycle_key_toes"
    bl_label = "Key Toes Only"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and len(toe_poses(ob)) == 2

    def execute(self, context):
        ob = _rig(context)
        start, L = loop_range(context.scene)
        n = _key_toes(ob, _action(ob, create=True), context.scene.arantools_cycle, start, L)
        context.view_layer.update()
        self.report({'INFO'}, f"Keyed toes on {n} bone(s).")
        return {'FINISHED'}


def _reach_report(context, ob, feet, start, L, legs=None):
    """Per foot: (locked frames, vertical lowering that would fix them).
    Fills `legs` ({frame: {foot: leg_points}}) when given."""
    scene = context.scene
    P = ob.pose.bones
    out = {}
    for fr in feet:
        out[fr.name] = ([], 0.0, False)
    keep = scene.frame_current
    for f in range(start, start + L):
        scene.frame_set(f)
        if legs is not None:
            legs[f] = {fr.name: leg_points(ob, fr.name) for fr in feet}
        for fr in feet:
            if not fr.reach or not fr.thigh_name:
                continue
            hip = P[fr.thigh_name].head
            ankle = fr.pb.matrix @ fr.ankle_local
            w = ankle - hip
            r = fr.reach * _REACH_MARGIN
            locked, need, impossible = out[fr.name]
            if w.length > r:
                locked.append(f)
                wxy = Vector((w.x, w.y)).length
                if wxy >= r:
                    impossible = True
                else:
                    need = max(need, -math.sqrt(r * r - wxy * wxy) - w.z)
            out[fr.name] = (locked, need, impossible)
    scene.frame_set(keep)
    return out


_HIP_MEMO = {}


def _hip_memo_clear():
    _HIP_MEMO.clear()


def _hip_matrix_at(ob, p, action, hip_pb, M, base, up_l, fw_l, t, land, height):
    """Armature matrix of the hip bone at time t: location from the planned
    bounce/push, rotation from its rotation curves (the keyed lean or your
    own keys), all without evaluating the scene. Remembered per time and
    height until the hip curves change (_hip_memo_clear)."""
    key = (hip_pb.name, round(t, 3), round(height, 5))
    m = _HIP_MEMO.get(key)
    if m is not None:
        return m
    m = _hip_matrix_eval(ob, p, action, hip_pb, M, base, up_l, fw_l, t, land, height)
    _HIP_MEMO[key] = m
    return m


def _hip_matrix_eval(ob, p, action, hip_pb, M, base, up_l, fw_l, t, land, height):
    up, fw = hip_offset(p, L_of(p), t, land)
    loc = base + up_l * (height + up) + fw_l * fw
    prop = _rot_prop(hip_pb)
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    vals = list(getattr(hip_pb, prop))
    for i in range(n):
        fc = _find_action_fcurve(action, _bone_path(hip_pb.name, prop), i)
        if fc is not None and len(fc.keyframe_points):
            vals[i] = fc.evaluate(t)
    q = _to_quat(hip_pb, vals)
    return M @ Matrix.LocRotScale(loc, q, hip_pb.scale)


def L_of(p):
    return loop_range(p.id_data)[1]


def _limit_extension(ob, p, fr, keys, t0, start, L):
    """Limit Leg Extension: wherever the foot (not while planted) would
    stretch the leg past Soft Start, pull it toward the hip so the extension
    eases toward Max Extension and never reaches it. Keys are moved or added
    only where needed. Returns the new keys."""
    hip_pb = ob.pose.bones.get(p.hip_bone)
    shin = _arp_bone(ob, _ARP_SHIN, fr.name)
    if not fr.reach or not fr.thigh_name or hip_pb is None or shin is None:
        return keys
    action = ob.animation_data.action
    M = hip_pb.matrix @ hip_pb.matrix_basis.inverted_safe()
    base = _hip_base(ob, action, p.hip_bone, start, L)
    up_l = _hip_up(ob, p.hip_bone)
    fw_l = _hip_dir(ob, p.hip_bone, _FORWARD[p.forward])
    thigh_local = hip_pb.matrix.inverted_safe() @ ob.pose.bones[fr.thigh_name].head
    hips_keyed = (p.bounce or p.surge > 1e-6)
    land = start + p.contact_start
    R = fr.reach
    s0, sm = p.leg_soft * R, max(p.leg_max, p.leg_soft + 0.01) * R

    def soft(d):
        if d <= s0:
            return d
        r = sm - s0
        return s0 + r * (1 - math.exp(-(d - s0) / r))

    o_ank = fr.ankle0 - fr.h0
    # roll over the frontmost toe tip (a bird's toes reach well past the IK
    # toe pivot; rolling over the pivot would push them into the ground)
    fwd_ = _FORWARD[p.forward]
    tip = max(getattr(fr, "contacts", [fr.toe0]), key=lambda c: c.dot(fwd_))
    o_toe = tip - fr.h0
    # Planted feet can't move (they'd slide): there the heel lifts instead,
    # rolling the foot over its planted toe tip, which brings the ankle
    # toward the hip while the toe stays put.
    t_free = 0.0
    Dc = 0.0
    if not is_air_run(p) and p.hold_up <= 1e-6:
        Dc = min(p.contact_frames, L * 0.8)
        t_free = Dc - min(p.toe_off_frames, Dc * 0.6)

    human = is_humanoid(p)
    lstep = 0.5 if human else 0.25
    # never roll a planted foot further (Humanoid; Bird keeps its tuning)
    heel_max = math.radians(60) if human else float("inf")

    def heel_lift(t, head, theta, thigh):
        """(head, theta) with the heel raised just enough, toe fixed; never
        past heel_max (if that isn't enough, the leg stays as is)."""
        toe = head + fr.rot(theta) @ o_toe
        best = (head, theta)
        for k in range(1, 61):
            th = theta + math.radians(k)
            if th > heel_max:
                break
            h = toe - fr.rot(th) @ o_toe
            d = (h + fr.rot(th) @ o_ank - thigh).length
            best = (h, th)
            if d <= soft(d) + 0.0005:
                break
        return best

    def thigh_at(t):
        if hips_keyed:
            H = _hip_matrix_at(ob, p, action, hip_pb, M, base, up_l, fw_l, t0 + t, land,
                               p.hip_height)
            return H @ thigh_local
        return ob.pose.bones[fr.thigh_name].head

    def excess_at(sample, t):
        head, theta = sample(t)
        w = head + fr.rot(theta) @ o_ank - thigh_at(t)
        d = w.length
        return d - soft(d), w

    # A planted foot overstretched in FRONT (at landing): shift that foot's
    # whole step back a little, balancing the stretch between landing and
    # toe-off. Moving the whole planted stretch keeps its ground speed, so
    # nothing slides; the heel lift below can't help a front foot.
    if t_free > 0 and human:
        for _ in range(3):
            sample = keys_sampler(keys, L)
            ts_ = [i * 0.25 for i in range(int(t_free / 0.25) + 1)]
            ex = [excess_at(sample, t)[0] for t in ts_]
            half_ = len(ts_) // 2
            f_ex = max(ex[:half_ + 1] or [0.0])
            b_ex = max(ex[half_:] or [0.0])
            if f_ex <= 0.0005 or f_ex <= b_ex:
                break
            back_by = (f_ex - b_ex) / 2 + 0.001
            shift = -fwd_.normalized() * back_by
            keys = [(t, h + shift, th, i) for t, h, th, i in keys]

    blocked = []
    for _ in range(24):
        sample = keys_sampler(keys, L)
        worst = (0.0, None, None)
        t = lstep if t_free > 0 else t_free + lstep
        while t < L - 0.25:
            if any(abs(t - b) < 0.6 for b in blocked):
                t += lstep
                continue
            excess, w = excess_at(sample, t)
            if excess > worst[0]:
                worst = (excess, t, w)
            t += lstep
        if worst[0] <= 0.0005:
            break
        excess, tw, w = worst
        if tw < t_free:                       # planted: heel lift, toe stays
            head, theta = sample(tw)
            h2, th2 = heel_lift(tw, head, theta, thigh_at(tw))
            if human and th2 <= theta + 1e-6:
                blocked.append(tw)                # can't help here: skip it
                continue
            near = [i for i, k in enumerate(keys) if abs(k[0] - tw) < 0.4]
            if near and all(0.0 < keys[i][0] < t_free for i in near):
                for i in near:
                    tk, hk, thk, ik = keys[i]
                    hh, tth = heel_lift(tk, hk, thk, thigh_at(tk))
                    keys[i] = (tk, hh, tth, ik)
            else:
                keys.append((tw, h2, th2, 'LINEAR'))
                keys.sort(key=lambda k: k[0])
            continue
        shift = -w.normalized() * (excess + 0.001)
        near = [i for i, k in enumerate(keys) if abs(k[0] - tw) < 0.4 and k[0] > t_free]
        if near:
            for i in near:
                tk, head, theta, interp = keys[i]
                keys[i] = (tk, head + shift, theta, interp)
            if keys[0][0] == 0.0 and keys[-1][0] == float(L):
                keys[-1] = (keys[-1][0], keys[0][1].copy(), keys[0][2], keys[-1][3])
        else:
            head, theta = sample(tw)
            keys.append((tw, head + shift, theta, 'BEZIER'))
            keys.sort(key=lambda k: k[0])
    return _ground_clear(fr, keys, L, Dc, p)


def _reach_fit(ob, p, feet, plans, start, L):
    """How far the hips must come down so no knee locks straight, worked out
    from the planned keys and the hip's own curves (no frame stepping, so it
    is instant). Returns (lowering, {foot: frames that stay out of reach})."""
    hip_pb = ob.pose.bones.get(p.hip_bone)
    hips = (p.bounce or p.surge > 1e-6) and hip_pb is not None and p.fit_reach
    if not hips:
        return 0.0, {}
    action = ob.animation_data.action
    M = hip_pb.matrix @ hip_pb.matrix_basis.inverted_safe()
    base = _hip_base(ob, action, p.hip_bone, start, L)
    up_l = _hip_up(ob, p.hip_bone)
    fw_l = _hip_dir(ob, p.hip_bone, _FORWARD[p.forward])
    up = Vector((0, 0, 1))
    land = start + p.contact_start
    hip_inv = hip_pb.matrix.inverted_safe()
    need = 0.0
    hard = {}
    for fr, (keys, t0) in zip(feet, plans):
        if not fr.reach or not fr.thigh_name:
            continue
        # the thigh joint rides on the hip bone
        thigh_local = hip_inv @ ob.pose.bones[fr.thigh_name].head
        sample = keys_sampler(keys, L)
        o_ank = fr.ankle0 - fr.h0
        r = fr.reach * _REACH_MARGIN
        for f in range(start, start + L):
            head, theta = sample((f - t0) % L)
            ankle = head + fr.rot(theta) @ o_ank
            H = _hip_matrix_at(ob, p, action, hip_pb, M, base, up_l, fw_l, f, land,
                               p.hip_height)
            w = ankle - H @ thigh_local
            wxy = (w - up * w.z).length
            if wxy >= r:
                hard.setdefault(fr.name, []).append(f)
            elif w.length > r:
                need = max(need, -math.sqrt(r * r - wxy * wxy) - w.z)
    return (need + 0.001 if need > 0 else 0.0), hard


def apply_centers(ob, p, feet, start, L):
    """Centre each foot's step under where the hips really are: their average
    place and tilt in the ORIGINAL animation (the backup), not the rest pose
    and not the current, already keyed pose. Measured once and stored, so it
    never drifts. Sets fr.center_shift on each foot."""
    geo = dict(ob.get(_GEO_KEY, {}))
    centers = dict(geo.get("center", {}))
    action = ob.animation_data.action if ob.animation_data else None
    hip_pb = ob.pose.bones.get(p.hip_bone)
    fwd = _FORWARD[p.forward].normalized()
    changed = False
    for fr in feet:
        if fr.name in centers:
            fr.center_shift = centers[fr.name]
            continue
        thigh = _arp_bone(ob, _ARP_THIGH, fr.name)
        if hip_pb is not None and thigh is not None and action is not None:
            M = hip_pb.matrix @ hip_pb.matrix_basis.inverted_safe()
            base = _hip_base(ob, action, hip_pb.name, start, L)
            q = _chain_base(ob, action, hip_pb, start, L)
            local = hip_pb.bone.matrix_local.inverted_safe() @ ob.data.bones[thigh.name].head_local
            hip0 = M @ Matrix.LocRotScale(base, q, Vector((1, 1, 1))) @ local
            mid = (fr.ankle0 + fr.toe0) / 2
            fr.center_shift = (hip0 - mid).dot(fwd)
        centers[fr.name] = fr.center_shift
        changed = True
    if changed:
        geo["center"] = centers
        ob[_GEO_KEY] = geo


def analyze(context, ob):
    """The jerkiness warnings for the current settings, worked out from the
    plan alone: nothing is keyed. Used to search for safe values."""
    _hip_memo_clear()
    p = context.scene.arantools_cycle
    start, L = loop_range(context.scene)
    names = [n for n in (p.foot_l, p.foot_r) if n and n in ob.pose.bones]
    if not names or ob.animation_data is None or ob.animation_data.action is None:
        return []
    fwd = _FORWARD[p.forward]
    feet = [_FootRig(ob, n, fwd) for n in names]
    apply_centers(ob, p, feet, start, L)
    plans = []
    for k, fr in enumerate(feet):
        out = Vector((fr.h0.x, fr.h0.y, 0))
        out = out - fwd * out.dot(fwd)
        width_dir = out.normalized() if out.length > 1e-6 else Vector((0, 0, 0))
        plans.append((_plan_foot(fr, p, L, fwd, width_dir), start + p.contact_start + k * L / 2))
    if p.limit_legs:
        plans = [(_limit_extension(ob, p, fr, keys, t0, start, L), t0)
                 for fr, (keys, t0) in zip(feet, plans)]
    hips = (p.bounce or p.surge > 1e-6) and p.hip_bone in ob.pose.bones
    lowered, hard = _reach_fit(ob, p, feet, plans, start, L) if hips else (0.0, {})
    return jerk_report(ob, p, feet, plans, start, L, lowered, hard)


def safe_value(context, ob, prop):
    """Nearest value of setting `prop` at which no warning points at it.
    Returns (value or None, [other settings the remaining warnings name])."""
    p = context.scene.arantools_cycle
    rna = p.bl_rna.properties[prop]
    is_int = rna.type == 'INT'
    cur = getattr(p, prop)
    lo = max(rna.hard_min, rna.soft_min)
    hi = min(rna.hard_max, rna.soft_max)
    if hi <= lo:
        return None, []

    def real(ws):
        return [w for w in ws if "#fix_loop" not in w["props"]]

    def problems(v):
        setattr(p, prop, int(round(v)) if is_int else v)
        return real(analyze(context, ob))

    others = set()
    with suspended():
        try:
            now = problems(cur)
            mine = [w for w in now if prop in w["props"]]
            if not mine:
                return cur, []
            for w in mine:
                others |= set(w["props"]) - {prop}
            # Safe = this setting's warnings are gone AND no new KIND of
            # problem appeared elsewhere (a weaker version of one that was
            # already there is fine; a straight leg that turns into a knee
            # whip somewhere else is not a fix).
            def kind(w):
                return " ".join(w["problem"].split(" ")[:3])
            kinds_before = {kind(w) for w in now}

            def bad(v):
                ws = problems(v)
                return (any(prop in w["props"] for w in ws)
                        or any(kind(w) not in kinds_before for w in ws))
            # search outward from the current value in growing steps: small
            # first (settings with huge ranges, like Base Height, need mm)
            found = None
            if is_int:
                steps = [float(k) for k in range(1, int(hi - lo) + 1)]
            else:
                d = max(abs(cur) * 0.02, (hi - lo) * 0.0005, 1e-4)
                steps = []
                while d <= (hi - lo) and len(steps) < 60:
                    steps.append(d)
                    d *= 1.3
            prev_d = 0.0
            for d in steps:
                for sign in (1, -1):
                    v = cur + sign * d
                    if lo <= v <= hi and not bad(v):
                        found = (v, cur + sign * prev_d)
                        break
                if found:
                    break
                prev_d = d
            if found is None:
                return None, sorted(o for o in others if not o.startswith("#"))
            good, prev = found
            if not is_int:                    # tighten to the edge
                for _ in range(8):
                    mid = (good + prev) / 2
                    if bad(mid):
                        prev = mid
                    else:
                        good = mid
                # a hair past the edge so it stays safe
                good = good + (good - prev) * 0.5
                good = min(hi, max(lo, good))
            return (int(round(good)) if is_int else good), []
        finally:
            setattr(p, prop, cur)


def key_character(context, ob):
    """Write every key of the cycle from the settings, with minimal keys:
    feet, hips (bounce + push, lowered so no knee locks), toes and body.
    Instant enough to run on every settings change. Returns (level, msg)."""
    _hip_memo_clear()
    p = context.scene.arantools_cycle
    start, L = loop_range(context.scene)
    names = [n for n in (p.foot_l, p.foot_r) if n]
    for n in names:
        if n not in ob.pose.bones:
            return ('ERROR', f"No bone named '{n}' on {ob.name}.")
    hips = (p.bounce or p.surge > 1e-6) and p.hip_bone in ob.pose.bones
    action = _action(ob, create=True)
    fwd = _FORWARD[p.forward]
    try:
        feet = [_FootRig(ob, n, fwd) for n in names]
    except ValueError as e:
        return ('ERROR', str(e))
    # Centre the stride under the hips (measured once from the original
    # animation, then kept: it never drifts)
    apply_centers(ob, p, feet, start, L)

    plans = []
    for k, fr in enumerate(feet):
        out = Vector((fr.h0.x, fr.h0.y, 0))
        out = out - fwd * out.dot(fwd)
        width_dir = out.normalized() if out.length > 1e-6 else Vector((0, 0, 0))
        t0 = start + p.contact_start + k * L / 2
        plans.append((_plan_foot(fr, p, L, fwd, width_dir), t0))

    if is_humanoid(p) and apply_snap(action, p.snap, L):
        sync_authored(ob, action, p)
    # body first: the leg limit and the hip fit follow the hips' real tilt
    toe_on = p.toe_curl and not is_humanoid(p)
    toes = _key_toes(ob, action, p, start, L) if toe_on else 0
    if not toe_on:                     # toes off: back to the original keys
        poses = toe_poses(ob)
        for b in _toe_bones(ob, poses):
            for name in (b, mirror_anim._mirror_name(b)):
                if name and name in ob.pose.bones:
                    pb = ob.pose.bones[name]
                    _restore_rotation(ob, action, name,
                                      ['location', _rot_prop(pb), 'scale'])
    if is_humanoid(p) and action.get(_HEADFRONT_KEY):
        # the head keys are Head Faces Front's from last time: start again
        # from yours
        _restore_rotation(ob, action, _head_bone(ob) or "")
        del action[_HEADFRONT_KEY]
    body = _key_body(ob, action, p, start, L) if p.body_with_apply else (0, 0, 0)
    if hips:
        _key_hips(ob, action, p, start, L, p.hip_height)
    if is_humanoid(p):
        _face_front(ob, action, p, start, L)
    _hip_memo_clear()                      # the lean / hip curves just changed

    # IK snap avoidance: legs first (pull feet in), then hips (lower them)
    if p.limit_legs:
        plans = [(_limit_extension(ob, p, fr, keys, t0, start, L), t0)
                 for fr, (keys, t0) in zip(feet, plans)]
    lowered, hard = (0.0, {})
    if hips:
        lowered, hard = _reach_fit(ob, p, feet, plans, start, L)
        if lowered:
            _key_hips(ob, action, p, start, L, p.hip_height - lowered)

    for fr, (keys, t0) in zip(feet, plans):
        _key_foot(ob, action, fr, keys, t0)
        if p.knee_poles == 'FOLLOW':
            _key_pole(ob, action, fr, keys, t0)
        elif p.knee_poles == 'FIXED':
            _key_pole_fixed(ob, action, p, fr, start, L)
    CHAR_CACHE.pop(ob.name, None)           # old strobes no longer match
    try:
        JERK[context.scene.name] = jerk_report(ob, p, feet, plans, start, L, lowered, hard)
    except Exception as e:
        JERK[context.scene.name] = [{"props": [], "problem": f"Smoothness check failed: {e!r}",
                                     "fix": ""}]

    fps = context.scene.render.fps / context.scene.render.fps_base
    msg = f"Updated {ob.name} · {speed_text(p, fps)}"
    level = 'WARNING' if hard else 'INFO'
    return (level, msg)


# ---------------------------------------------------------------------------
# Jerkiness: what in the settings makes the motion jerky, and what to change
# ---------------------------------------------------------------------------

# Last analysis per scene: [(problem, fix)]
JERK = {}


def _phase_name(p, L, t):
    """Which part of the step time t (from landing) is in, and the settings
    that shape that part: (name, [setting ids])."""
    t = t % L
    if is_air_run(p):
        u = t / L
        if u < 0.25:
            return "pushing back", ["toe_off_angle"]
        if u < 0.5:
            return "curling up behind", ["curl_angle", "lift_height"]
        if u < 0.75:
            return "swinging forward", ["curl_angle", "reach_angle"]
        return "reaching down", ["reach_angle", "contact_length"]
    Dc = min(p.contact_frames, L * 0.8)
    Dp = min(p.toe_off_frames, Dc * 0.6)
    Dr = min(p.reach_frames, (L - Dc) * 0.4)
    t_lift = Dc + p.lift_at * (L - Dc - Dr)
    if t < Dc - Dp:
        return "planted", ["contact_length", "contact"]
    if t < Dc:
        return "at toe-off", ["toe_off_angle", "toe_off"]
    if t < t_lift:
        return "lifting after toe-off", ["curl_angle", "lift_at", "lift_height"]
    if t < L - Dr:
        return "swinging forward", ["curl_angle", "reach_angle"]
    return "reaching to land", ["reach_angle", "reach"]


def _warn(out, props, problem, fix):
    out.append({"props": list(props), "problem": problem, "fix": fix})


def jerk_report(ob, p, feet, plans, start, L, lowered, hard=None):
    """Find what makes the planned motion jerky (pure math on the planned
    keys, no frame stepping). Returns [{props, problem, fix}]: each warning
    names the settings that cause it, so the panel can mark them."""
    out = []
    for name, frames in (hard or {}).items():
        _warn(out, ["contact_length", "lift_height"],
              f"The foot goes further than the leg reaches ({name}, frames "
              f"{_frame_ranges(frames)})", "Shorter Step Length or less Foot Lift")
    if not feet:
        return out
    dt = 0.25
    fr, (keys, t0) = feet[0], plans[0]
    sample = keys_sampler(keys, L)
    n = int(L / dt)
    ts = [i * dt for i in range(n)]
    smp = [sample(t) for t in ts]
    th = [q[1] for q in smp]
    o_ank = fr.ankle0 - fr.h0
    ank = [h + fr.rot(a) @ o_ank for h, a in smp]

    rates = [abs(th[(i + 1) % n] - th[i]) / dt for i in range(n)]
    i_max = max(range(n), key=lambda i: rates[i])
    if math.degrees(rates[i_max]) > 20:
        ph, props = _phase_name(p, L, ts[i_max])
        _warn(out, props, f"The foot tilts {math.degrees(rates[i_max]):.0f}° in one "
              f"frame while {ph}", "Soften this angle, or give it more time")

    hip_pb = ob.pose.bones.get(p.hip_bone)
    sh_pb = _arp_bone(ob, _ARP_SHIN, fr.name)
    if fr.reach and fr.thigh_name and hip_pb is not None and sh_pb is not None:
        th_pb = ob.pose.bones[fr.thigh_name]
        a, b = th_pb.length, sh_pb.length
        action = ob.animation_data.action
        M = hip_pb.matrix @ hip_pb.matrix_basis.inverted_safe()
        base = _hip_base(ob, action, p.hip_bone, start, L)
        up_l = _hip_up(ob, p.hip_bone)
        fw_l = _hip_dir(ob, p.hip_bone, _FORWARD[p.forward])
        thigh_local = hip_pb.matrix.inverted_safe() @ th_pb.head
        land = start + p.contact_start
        hips_keyed = (p.bounce or p.surge > 1e-6)
        bends, ext = [], []
        for i, t in enumerate(ts):
            if hips_keyed:
                H = _hip_matrix_at(ob, p, action, hip_pb, M, base, up_l, fw_l, t0 + t,
                                   land, p.hip_height - lowered)
                thigh = H @ thigh_local
            else:
                thigh = th_pb.head
            d = (ank[i] - thigh).length
            ext.append(d / (a + b))
            c = max(-1.0, min(1.0, (a * a + b * b - d * d) / (2 * a * b)))
            bends.append(180.0 - math.degrees(math.acos(c)))
        # a leg stretched straight can't bend: stiff, and IK pops in and out
        straight = sorted({int(round(t0 + ts[i])) % L + start
                           for i in range(n) if ext[i] > 0.985})
        if straight:
            _warn(out, ["leg_max", "contact_length", "lift_height", "hip_height"],
                  f"The leg is stretched straight on frames {_frame_ranges(straight)}",
                  "Lower Max Extension (IK Snap Avoidance), shorter Step Length, "
                  "less Foot Lift or lower Base Height")
        kr = [abs(bends[(i + 1) % n] - bends[i]) / dt for i in range(n)]
        i_k = max(range(n), key=lambda i: kr[i])
        if kr[i_k] > 20:
            ph, props = _phase_name(p, L, ts[i_k])
            if ext[i_k] > 0.93:
                _warn(out, ["leg_soft", "leg_max", "contact_length", "lift_height"],
                      f"The knee whips {kr[i_k]:.0f}° in one frame: the leg is almost "
                      f"straight ({ext[i_k] * 100:.0f}% of its length) while {ph}",
                      "Lower Soft Start (IK Snap Avoidance), shorter Step Length "
                      "or less Foot Lift")
            else:
                _warn(out, props, f"The knee whips {kr[i_k]:.0f}° in one frame while {ph}",
                      "Soften this setting")

    if not is_air_run(p):
        Dc = min(p.contact_frames, L * 0.8)
        ground = p.contact_length / max(Dc, 1e-6)
        fwd = _FORWARD[p.forward]

        def vel(t):
            return (sample((t + 0.25) % L)[0] - sample(t % L)[0]).dot(fwd) / 0.25
        arrive = -vel(L - 0.5)
        if abs(arrive - ground) > 0.5 * ground:
            what = ("still swinging forward" if arrive < 0 else
                    "faster than the ground" if arrive > ground else "slower than the ground")
            _warn(out, ["reach_overshoot", "reach"],
                  f"The foot lands {what} ({arrive * 100:+.1f} vs "
                  f"{ground * 100:.1f} cm per frame)",
                  "More Reach Past Landing makes it already pull back as it lands")
        v_in = (sample(Dc - 0.5)[0] - sample(Dc - 0.75)[0]).length / 0.25
        v_out = (sample(Dc + 0.5)[0] - sample(Dc + 0.25)[0]).length / 0.25
        if v_in > 1e-5 and (v_out / v_in > 2.5 or v_in / max(v_out, 1e-5) > 2.5):
            _warn(out, ["toe_off", "lift_at"],
                  f"The foot's speed jumps at toe-off ({v_in * 100:.1f} > "
                  f"{v_out * 100:.1f} cm per frame)",
                  "Balance Heel Rise Time with Highest At")

    extra = _clear_count(fr, p, L)
    if extra > 0:
        _warn(out, ["lift_height", "curl_angle"],
              f"The toes would scrape the floor, so the foot is lifted with "
              f"{extra} extra key(s)", "More Foot Lift or less Toe Curl in Air")

    if lowered > 0.002:
        _warn(out, ["hip_height"],
              f"Fit Hips to Legs pulled the hips down {lowered * 100:.1f} cm",
              "Higher would straighten a knee. The leg icon turns the fit off")

    ch = chains(ob)
    if ch['SPINE'] and p.bob_amount > 1e-5 and len(ch['SPINE']) > 1:
        over = p.head_stabilize * len(ch['SPINE']) - 1
        if over > 0.6:
            _warn(out, ["head_stabilize"],
                  f"Steady Head over-corrects: the head turns {over:.1f}x the bob "
                  "the other way", "Lower Steady Head")
    if ch.get('NECK') and p.neck_thrust > 1e-5 and p.neck_snap < 0.15:
        _warn(out, ["neck_snap"], "The head thrust snaps out very fast",
              "Raise Time Moving Out")

    bad = 0
    for fc in _iter_action_fcurves(ob.animation_data.action):
        kp = fc.keyframe_points
        if len(kp) < 2:
            continue
        vals = [k.co.y for k in kp]
        span = max(vals) - min(vals)
        if span < 1e-4 or not _has_cycles(fc):      # tiny leftovers never show
            continue
        per = kp[-1].co.x - kp[0].co.x
        ratio = L / per if per > 1e-6 else 0
        if abs(ratio - round(ratio)) > 0.01 or round(ratio) < 1 \
                or abs(kp[-1].co.y - kp[0].co.y) > span * 0.02:
            bad += 1
    if bad:
        _warn(out, ["#fix_loop"], f"{bad} curve(s) in this action don't loop on {L} "
              "frames, so they pop every loop", "Click Fix Loop Problems")
    return out


def warnings_for(scene_name, prop):
    return [w for w in JERK.get(scene_name, []) if prop in w["props"]]


_GEO_KEY = "arantools_cycle_geo_v3"   # v1: depended on the pose, v2: rest hips (wrong)
_STATE = {"suspend": 0}


def _update_rig(context):
    p = context.scene.arantools_cycle
    ob = bpy.data.objects.get(p.live_rig)
    if ob is None or ob.type != 'ARMATURE':
        ob = _rig(context)
    return ob


def refresh(context):
    """Re-write the keys now if Update Character is on (and not suspended)."""
    p = getattr(context.scene, "arantools_cycle", None)
    if p is None or _STATE["suspend"]:
        return
    if p.adjusting:                   # Adjust by Hand: your pose stays put
        _tag_redraw(context)
        return
    if not p.update_character:
        recheck(context)              # keep the yellow dots current
        _tag_redraw(context)
        return
    ob = _update_rig(context)
    if ob is None:
        return
    _STATE["suspend"] += 1
    try:
        APPLY_MSG[context.scene.name] = key_character(context, ob)
    except Exception as e:
        APPLY_MSG[context.scene.name] = ('WARNING', f"Update failed: {e!r}")
        print("Arantools Cycle Update:", repr(e))
    finally:
        _STATE["suspend"] -= 1
    _tag_redraw(context)


class suspended:
    """with suspended(): ... change many settings, no re-keying in between."""

    def __enter__(self):
        _STATE["suspend"] += 1

    def __exit__(self, *exc):
        _STATE["suspend"] -= 1


def recheck(context):
    """Update the yellow dots for the current settings without keying."""
    if _STATE["suspend"]:
        return
    p = context.scene.arantools_cycle
    ob = bpy.data.objects.get(p.live_rig)
    if ob is None or ob.type != 'ARMATURE':
        ob = _rig(context)
    if ob is None:
        return
    try:
        JERK[context.scene.name] = analyze(context, ob)
    except Exception as e:
        print("Arantools Cycle check:", repr(e))


_PENDING = {"t": 0.0, "scheduled": False}
_SETTLE = 0.15          # seconds of no change before the heavy work runs


def _settled():
    """Timer: once the sliders have been still for _SETTLE, key (Update on)
    or re-check (Update off) once, as its own undo step."""
    import time
    left = _PENDING["t"] + _SETTLE - time.monotonic()
    if left > 0:
        return left
    _PENDING["scheduled"] = False
    ctx = bpy.context
    p = getattr(getattr(ctx, "scene", None), "arantools_cycle", None)
    if p is None:
        return None
    if p.update_character:
        refresh(ctx)
        try:
            bpy.ops.ed.undo_push(message="Cycle Tool update")
        except Exception:
            pass
    else:
        recheck(ctx)
    _tag_redraw(ctx)
    return None


def _on_param(self, context):
    """A setting changed. The preview follows at once; the keying (or the
    yellow-dot check) waits until the slider has been still for a moment,
    so dragging stays smooth."""
    import time
    _tag_redraw(context)
    if _STATE["suspend"]:
        return
    _PENDING["t"] = time.monotonic()
    if not _PENDING["scheduled"] or not bpy.app.timers.is_registered(_settled):
        _PENDING["scheduled"] = True
        bpy.app.timers.register(_settled, first_interval=_SETTLE)


_READ_MARK = "arantools_cycle_read"


def _on_update_toggle(self, context):
    if self.update_character:
        ob = _rig(context)
        if ob is not None:
            self.live_rig = ob.name
            act = _action(ob)
            # First Update on an action the tool never touched: take the
            # settings from the animation, so the first write reproduces it
            # instead of applying whatever the panel happens to hold.
            # (Humanoid: also after Restore Original, which has no looped base.)
            fresh = act is not None and backup_of(act) is None and not act.get(_READ_MARK)
            if act is not None and not fresh and is_humanoid(self):
                fresh = not isinstance(act.get(_LOOPBASE_KEY), bpy.types.Action)
            if fresh:
                with suspended():
                    done = read_from_animation(context, ob)
                print("Arantools Cycle: read before the first Update:", "; ".join(done))
        refresh(context)
    else:
        APPLY_MSG.pop(context.scene.name, None)
    _tag_redraw(context)


class ARANTOOLS_OT_CycleFeet(Operator):
    """Write the cycle's keys onto the active armature once (the same keys
Update Character writes)"""
    bl_idname = "arantools.cycle_feet"
    bl_label = "Write Keys Once"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        level, msg = key_character(context, ob)
        if level == 'ERROR':
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        APPLY_MSG[context.scene.name] = (level, msg)
        _tag_redraw(context)
        self.report({level}, msg)
        return {'FINISHED'}


# ============================================================================
# Body: spine bob & tail
# ============================================================================

_CHAINS_KEY = "arantools_cycle_chains"
_CHAIN_BASE_KEY = "arantools_cycle_chain_base_v2"
_ARP_GUESS = {
    'SPINE': ["c_spine_01.x", "c_spine_02.x", "c_spine_03.x", "c_neck.x", "c_head.x"],
    'TAIL': ["c_tail_00.x", "c_tail_01.x", "c_tail_02.x", "c_tail_03.x",
             "c_tail_04.x", "c_tail_05.x", "c_tail_06.x", "c_tail_07.x"],
    'NECK': ["c_neck.x", "c_neck_01.x", "c_neck_02.x", "c_head.x"],
    # left arm, root to tip (the right one is mirrored); Auto-Rig Pro FK
    'ARM': ["c_shoulder.l", "c_arm_fk.l", "c_forearm_fk.l", "c_hand_fk.l"],
}


def chains(ob):
    raw = ob.get(_CHAINS_KEY) if ob is not None else None
    out = {'SPINE': [], 'TAIL': [], 'NECK': [], 'ARM': []}
    if raw:
        for k in out:
            out[k] = [n for n in raw.get(k, []) if n in ob.pose.bones]
    return out


def chain_off(ob, kind):
    """Bones of a chain that are switched off (stay still)."""
    raw = ob.get(_CHAINS_KEY) if ob is not None else None
    return set(raw.get(kind + "_OFF", [])) if raw else set()


def _guess_chain(ob, kind):
    return [n for n in _ARP_GUESS[kind] if n in ob.pose.bones]


def _order_chain(ob, names, hip_name):
    """Root to tip: by rest distance from the hips (rig controls are often
    not parented to each other, so hierarchy depth can't be trusted)."""
    hip = ob.data.bones.get(hip_name)
    if hip is None:
        return sorted(names, key=lambda n: (len(ob.pose.bones[n].parent_recursive), n))
    h = hip.head_local
    return sorted(names, key=lambda n: (ob.data.bones[n].head_local - h).length)


def _chain_base(ob, action, pb, start, L):
    """Base rotation (quaternion) of a chain bone: its average pose over the
    loop before the first Key Body, kept on the action."""
    store = dict(action.get(_CHAIN_BASE_KEY, {}))
    if pb.name in store:
        return Quaternion(store[pb.name])
    prop = _rot_prop(pb)
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    vals = list(_DEFAULTS[prop])[:n]
    src = _original(action)
    for i in range(n):
        fc = _find_action_fcurve(src, _bone_path(pb.name, prop), i)
        if fc is not None and len(fc.keyframe_points):
            vals[i] = sum(fc.evaluate(start + L * k / 24) for k in range(24)) / 24
    q = _to_quat(pb, vals)
    store[pb.name] = list(q)
    action[_CHAIN_BASE_KEY] = store
    return q


def _to_quat(pb, vals):
    if pb.rotation_mode == 'QUATERNION':
        return Quaternion(vals).normalized()
    if pb.rotation_mode == 'AXIS_ANGLE':
        return Quaternion(Vector(vals[1:4]), vals[0])
    return Euler(vals[:3], pb.rotation_mode).to_quaternion()


def _local_axes(pb, fwd):
    """Pitch (+ = nose down) and yaw axes of the armature, expressed in the
    space the bone's own rotation works in (current pose)."""
    up = Vector((0, 0, 1))
    side = fwd.cross(up).normalized()
    if (Matrix.Rotation(0.1, 3, side) @ fwd).z > 0:
        side = -side
    frame = (pb.matrix @ pb.matrix_basis.inverted()).to_3x3().normalized()
    inv = frame.inverted_safe()
    return (inv @ side).normalized(), (inv @ up).normalized()


def _roll_axis(pb, fwd):
    """The forward axis in the bone's own rotation space (arms out/in)."""
    frame = (pb.matrix @ pb.matrix_basis.inverted()).to_3x3().normalized()
    return (frame.inverted_safe() @ fwd.normalized()).normalized()


def _smooth(u):
    return u * u * (3 - 2 * u)


def wave(c, t, L):
    """Value of one rotation wave component at time t (frames).

    {'kind': 'cos', 'amp', 'freq', 't0'}: amp at t0, freq times per loop.
    {'kind': 'thrust', 'amp', 't_out', 'snap'}: twice per loop; +amp at
    t_out (furthest out), -amp half-way back; the move out takes `snap` of
    each step, the pull in the rest."""
    if c['kind'] == 'cos':
        return c['amp'] * math.cos(2 * math.pi * c['freq'] * (t - c['t0']) / L)
    if c['kind'] == 'const':
        return c['amp']
    P = L / 2
    d_out = max(0.02, min(0.98, c['snap'])) * P          # in -> out
    d_in = P - d_out                                     # out -> in
    u = (t - c['t_out']) % P
    if u < d_in:
        return c['amp'] * (1 - 2 * _smooth(u / d_in))
    return c['amp'] * (-1 + 2 * _smooth((u - d_in) / d_out))


def _wave_times(c, L):
    if c['kind'] == 'const':
        return [c['t0'], c['t0'] + L / 2]
    if c['kind'] == 'cos':
        step = L / (4 * c['freq'])
        return [c['t0'] + k * step for k in range(4 * c['freq'])]
    P = L / 2
    d_out = max(0.02, min(0.98, c['snap'])) * P
    t_in = c['t_out'] + (P - d_out)
    return [c['t_out'], t_in, c['t_out'] + P, t_in + P]


def _loop_times(times, L):
    """One loop of key times: everything folded into [T, T+L) after the
    earliest, near-duplicates merged, and T+L closing the loop."""
    T = min(times)
    folded = sorted(T + ((t - T) % L) for t in times)
    out = []
    for t in folded:
        if not out or t - out[-1] > 0.05:
            out.append(t)
    return out + [T + L]


def _key_waves(ob, action, name, comps, fwd, start, L):
    """Key one bone's rotation as base pose + the sum of its pitch and yaw
    waves, at the waves' extremes only (minimal keys)."""
    comps = [c for c in comps if abs(c['amp']) > 1e-6]
    if not comps:
        return False
    pb = ob.pose.bones[name]
    base = _chain_base(ob, action, pb, start, L)
    ax_p, ax_y = _local_axes(pb, fwd)
    prop = _rot_prop(pb)
    wave_times = [t for c in comps for t in _wave_times(c, L)]
    # Additive (arms): the waves go on top of the bone's own animation in
    # the original, keyed at its keys and at the waves' extremes.
    additive = any(c.get('add') for c in comps)
    orig_rot = None
    if additive:
        src = _original(action)
        n_ch = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
        fcs = [_find_action_fcurve(src, _bone_path(name, prop), i) for i in range(n_ch)]
        if any(fc is not None and len(fc.keyframe_points) for fc in fcs):
            rest = list(_DEFAULTS[prop])[:n_ch]

            def orig_rot(t):
                vals = [fc.evaluate(t) if fc is not None and len(fc.keyframe_points)
                        else rest[i] for i, fc in enumerate(fcs)]
                return _to_quat(pb, vals)
            for fc in fcs:
                if fc is not None:
                    wave_times += [k.co.x for k in fc.keyframe_points]
    times = _loop_times(wave_times, L)
    chans, prev = {}, None
    for t in times:
        pitch = sum(wave(c, t, L) for c in comps if c['axis'] == 'pitch')
        yaw = sum(wave(c, t, L) for c in comps if c['axis'] == 'yaw')
        roll = sum(wave(c, t, L) for c in comps if c['axis'] == 'roll')
        q0 = orig_rot(t) if orig_rot else base
        q = Quaternion(ax_p, pitch) @ Quaternion(ax_y, yaw) @ q0
        swing = sum(wave(c, t, L) for c in comps if c['axis'] == 'swing')
        if abs(swing) > 1e-9:
            # forward/back for a limb pointing any way: turn it about the axis
            # that moves its tip along the forward direction (+ = back)
            F = (pb.matrix @ pb.matrix_basis.inverted_safe()).to_3x3().normalized()
            tip = (F @ (q0.to_matrix() @ Vector((0.0, 1.0, 0.0)))).normalized()
            ax = fwd.normalized().cross(tip)
            if ax.length > 1e-6:
                q = Quaternion((F.inverted_safe() @ ax.normalized()).normalized(), swing) @ q
        if abs(roll) > 1e-9:
            q = Quaternion(_roll_axis(pb, fwd), roll) @ q
        if prop == 'rotation_euler':
            e = q.to_euler(pb.rotation_mode, prev) if prev else q.to_euler(pb.rotation_mode)
            prev = e
            vals = list(e)
        elif prop == 'rotation_quaternion':
            if prev is not None and prev.dot(q) < 0:
                q = -q
            prev = q
            vals = list(q)
        else:
            ax, ang = q.to_axis_angle()
            vals = [ang, *ax]
        for ci, v in enumerate(vals):
            chans.setdefault(ci, []).append((t, v, 'BEZIER'))
    for ci, keys in chans.items():
        fc = _ensure_fcurve(ob, action, name, prop, ci)
        if fc is not None:
            _write_keys(fc, keys)
    return True


def body_waves(p, L, ch, land, hip_name=None):
    """{bone: [wave components]} for spine bob/sway, tail, neck thrust and
    hip lean. Bones in several chains get all their waves added together."""
    W = {}

    def add(bone, **c):
        W.setdefault(bone, []).append(c)

    sp, tl, nk = ch.get('SPINE', []), ch.get('TAIL', []), ch.get('NECK', [])
    offs = {k: set(ch.get(k + "_OFF", ())) for k in ('SPINE', 'TAIL', 'NECK', 'ARM')}
    # the right arm is the left one mirrored: its bones count as switched off
    # when their left twin is
    offs['ARM'] |= {mirror_anim._mirror_name(b) for b in list(offs['ARM'])
                    if mirror_anim._mirror_name(b)}
    _add = add

    def add(bone, _kind=None, **c):          # noqa: F811 (wraps the add above)
        if _kind and bone in offs[_kind]:
            return
        _add(bone, **c)
    if sp and (p.bob_amount > 1e-5 or p.sway_amount > 1e-5):
        n = len(sp)
        for i, b in enumerate(sp):
            a = p.bob_amount
            if n > 1 and i == n - 1:
                a = p.bob_amount * (1 - p.head_stabilize * n)
            t0 = land + p.bob_phase + i * p.bob_delay
            add(b, 'SPINE', kind='cos', axis='pitch', amp=a, freq=p.bob_freq, t0=t0)
            add(b, 'SPINE', kind='cos', axis='yaw', amp=p.sway_amount, freq=1, t0=t0)
    if tl and (p.tail_lift > 1e-5 or p.tail_swing > 1e-5):
        n = len(tl)
        for i, b in enumerate(tl):
            k = 1 + p.tail_boost * (i / (n - 1) if n > 1 else 0)
            t0 = land + p.tail_phase + i * p.tail_delay
            # + pitch tips a backward bone up, so -lift = lowest at t0
            add(b, 'TAIL', kind='cos', axis='pitch', amp=-p.tail_lift * k, freq=2, t0=t0)
            add(b, 'TAIL', kind='cos', axis='yaw', amp=p.tail_swing * k, freq=1, t0=t0)
    if nk and p.neck_thrust > 1e-5 and not is_humanoid(p):
        n = len(nk)
        for i, b in enumerate(nk):
            t_out = land + p.neck_timing * L + i * p.neck_lag * L
            amp = p.neck_thrust
            if n > 1 and i == n - 1:            # the head: stay level
                amp = -p.neck_thrust * (n - 1) * p.neck_level
            add(b, 'NECK', kind='thrust', axis='pitch', amp=amp, t_out=t_out, snap=p.neck_snap)
    arm = ch.get('ARM', []) if is_humanoid(p) else []
    if arm and (p.arm_swing > 1e-5 or abs(p.elbow_bend) > 1e-5 or abs(p.elbow_pump) > 1e-5
                or p.hand_flop > 1e-5 or abs(p.arms_out) > 1e-5):
        # Roles from the tip: last = hand, before it = forearm, the rest
        # upper arm (a shoulder bone gets a fifth of the swing).
        n = len(arm)
        fwd_ = _FORWARD[p.forward]
        left_out = 1.0 if -fwd_.y >= 0 else -1.0     # +X side = left arm
        for side, phase, out_sign in (('L', 0.0, left_out), ('R', L / 2, -left_out)):
            t0 = land + p.arm_timing * L + phase
            for i, b in enumerate(arm):
                name = b if side == 'L' else (mirror_anim._mirror_name(b) or None)
                if not name:
                    continue
                role = 'hand' if i == n - 1 and n >= 3 else \
                       'forearm' if i == n - 2 and n >= 3 else 'upper'
                ti = t0 + i * p.arm_lag * L
                if role == 'upper':
                    k = 0.2 if "shoulder" in b else 1.0
                    # + pitch swings a hanging arm back: back when the leg on
                    # its side is forward (at that side's landing)
                    add(name, 'ARM', kind='cos', axis='swing', amp=p.arm_swing * k,
                        freq=1, t0=ti, add=True)
                    if abs(p.arms_out) > 1e-5 and k == 1.0:
                        add(name, 'ARM', kind='const', axis='roll',
                            amp=p.arms_out * out_sign, t0=ti, add=True)
                elif role == 'forearm':
                    # flexing the elbow is the other way (- pitch)
                    if abs(p.elbow_bend) > 1e-5:
                        add(name, 'ARM', kind='const', axis='swing', amp=-p.elbow_bend, t0=ti,
                            add=True)
                    add(name, 'ARM', kind='cos', axis='swing', amp=-p.elbow_pump, freq=1, t0=ti,
                        add=True)
                else:
                    add(name, 'ARM', kind='cos', axis='swing', amp=p.hand_flop, freq=1,
                        t0=ti + p.arm_lag * L, add=True)
    if hip_name and p.lean > 1e-5:
        add(hip_name, kind='cos', axis='pitch', amp=p.lean, freq=2,
            t0=land + p.push_timing * L)
    return W


def _restore_rotation(ob, action, bone, props=None):
    """Put a bone's curves (rotation, or the given props) back to the
    original animation (the backup). Used when a motion is turned off or
    down to 0, so the tool's old keys don't stay behind."""
    if backup_of(action) is None or bone not in ob.pose.bones:
        return
    # Humanoid: the looping copy of the rough cycle; Bird: the backup itself
    src = _original(action)
    pb = ob.pose.bones[bone]
    for prop in (props or [_rot_prop(pb)]):
        _restore_prop(ob, action, src, bone, prop)


def _restore_prop(ob, action, src, bone, prop):
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    for i in range(n):
        path = _bone_path(bone, prop)
        s_fc = _find_action_fcurve(src, path, i)
        d_fc = _find_action_fcurve(action, path, i)
        if s_fc is None:
            if d_fc is not None:        # wasn't animated: hold the rest value
                rest = _DEFAULTS[prop][i]
                _write_keys(d_fc, [(start_of(action), rest, 'CONSTANT')])
            continue
        if d_fc is None:
            d_fc = _ensure_fcurve(ob, action, bone, prop, i)
        if d_fc is None:
            continue
        mirror_anim._copy_curve(s_fc, d_fc, False)
        has_cyc = any(m.type == 'CYCLES' for m in s_fc.modifiers)
        for m in list(d_fc.modifiers):
            if m.type == 'CYCLES' and not has_cyc:
                d_fc.modifiers.remove(m)
        if has_cyc:
            _ensure_cycles(d_fc)
        d_fc.update()


def start_of(action):
    kps = [k.co.x for fc in _iter_action_fcurves(action) for k in fc.keyframe_points[:1]]
    return min(kps) if kps else 0.0


def _key_body(ob, action, p, start, L):
    """Returns (spine, tail, neck) bone counts keyed (hip lean included in
    the spine count's caller message separately)."""
    ch = chains(ob)
    fwd = _FORWARD[p.forward]
    land = start + p.contact_start
    hip = p.hip_bone if p.hip_bone in ob.pose.bones else None
    for k in ('SPINE', 'TAIL', 'NECK', 'ARM'):
        ch[k + "_OFF"] = chain_off(ob, k)
    W = body_waves(p, L, ch, land, hip)
    keyed = {b for b, comps in W.items() if _key_waves(ob, action, b, comps, fwd, start, L)}
    # bones whose motion is now 0 go back to the original animation
    offs = set().union(*(ch[k + "_OFF"] for k in ('SPINE', 'TAIL', 'NECK', 'ARM')))
    candidates = set(ch['SPINE']) | set(ch['TAIL']) | set(ch.get('NECK', []))
    for b in ch.get('ARM', []):
        candidates.add(b)
        m = mirror_anim._mirror_name(b)
        if m and m in ob.pose.bones:
            candidates.add(m)
    if hip:
        candidates.add(hip)
    for b in candidates - keyed - offs:
        _restore_rotation(ob, action, b)
    # switched-off bones stay still at their base pose (constant keys)
    for k in ('SPINE', 'TAIL', 'NECK', 'ARM'):
        for b in ch[k + "_OFF"]:
            if b in keyed or b not in ob.pose.bones:
                continue
            pb = ob.pose.bones[b]
            q = _chain_base(ob, action, pb, start, L)
            prop = _rot_prop(pb)
            if prop == 'rotation_euler':
                vals = list(q.to_euler(pb.rotation_mode))
            elif prop == 'rotation_quaternion':
                vals = list(q)
            else:
                ax, ang = q.to_axis_angle()
                vals = [ang, *ax]
            for ci, val in enumerate(vals):
                fc = _ensure_fcurve(ob, action, b, prop, ci)
                if fc is not None:
                    _write_keys(fc, [(start, val, 'CONSTANT'), (start + L, val, 'CONSTANT')])
    return (sum(1 for b in ch['SPINE'] if b in keyed),
            sum(1 for b in ch['TAIL'] if b in keyed),
            sum(1 for b in ch.get('NECK', []) if b in keyed))


def _select_bones(ob, names):
    for pb in ob.pose.bones:
        sel = pb.name in names
        try:
            pb.select = sel
        except AttributeError:
            pb.bone.select = sel


class ARANTOOLS_OT_CycleSetChain(Operator):
    """Use the selected bones as this chain (root to tip, ordered by the
hierarchy). With nothing selected, guess the Auto-Rig Pro bones"""
    bl_idname = "arantools.cycle_set_chain"
    bl_label = "Set Chain"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('SPINE', "Spine", ""), ('TAIL', "Tail", ""), ('NECK', "Neck", ""), ('ARM', "Arm", "")])
    guess: BoolProperty(default=False, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        names = [] if self.guess else [pb.name for pb in (context.selected_pose_bones or [])]
        if names:
            names = _order_chain(ob, names, context.scene.arantools_cycle.hip_bone)  # noqa
        else:
            names = _guess_chain(ob, self.kind)       # already root to tip
        if not names:
            self.report({'WARNING'}, "Select the bones of the chain (Pose Mode).")
            return {'CANCELLED'}
        raw = chains(ob)
        for k in ('SPINE', 'TAIL', 'NECK', 'ARM'):
            raw[k + "_OFF"] = [n for n in chain_off(ob, k) if n in raw[k]]
        raw[self.kind] = names
        raw[self.kind + "_OFF"] = [n for n in raw[self.kind + "_OFF"] if n in names]
        ob[_CHAINS_KEY] = raw
        self.report({'INFO'}, f"{self.kind.title()}: " + " > ".join(names))
        refresh(context)
        _tag_redraw(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleToggleChainBone(Operator):
    """Switch this bone on or off in the chain. Off = it stays still at its
base pose while the rest of the chain moves"""
    bl_idname = "arantools.cycle_toggle_chain_bone"
    bl_label = "Bone On / Off"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('SPINE', "Spine", ""), ('TAIL', "Tail", ""), ('NECK', "Neck", ""), ('ARM', "Arm", "")])
    bone: StringProperty()

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        raw = chains(ob)
        for k in ('SPINE', 'TAIL', 'NECK', 'ARM'):
            raw[k + "_OFF"] = sorted(chain_off(ob, k))
        offs = set(raw[self.kind + "_OFF"])
        offs ^= {self.bone}
        raw[self.kind + "_OFF"] = sorted(offs)
        ob[_CHAINS_KEY] = raw
        refresh(context)
        _tag_redraw(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleSelectChain(Operator):
    """Select the bones of this chain"""
    bl_idname = "arantools.cycle_select_chain"
    bl_label = "Select Chain"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('SPINE', "Spine", ""), ('TAIL', "Tail", ""), ('NECK', "Neck", ""), ('ARM', "Arm", "")])

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        _select_bones(ob, set(chains(ob)[self.kind]))
        return {'FINISHED'}


class ARANTOOLS_OT_CycleKeyBody(Operator):
    """Key only the spine bob and the tail (same timing as Apply to
Character)"""
    bl_idname = "arantools.cycle_key_body"
    bl_label = "Key Body Only"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and any(chains(ob).values())

    def execute(self, context):
        ob = _rig(context)
        start, L = loop_range(context.scene)
        sp, tl, nk = _key_body(ob, _action(ob, create=True), context.scene.arantools_cycle, start, L)
        context.view_layer.update()
        self.report({'INFO'}, f"Keyed spine ({sp}), tail ({tl}) and neck ({nk}) bones.")
        return {'FINISHED'}


class ARANTOOLS_OT_CycleResetBase(Operator):
    """Use the current pose of the spine and tail bones as the base the bob
and swing are added to (instead of the average pose from before the first
Key Body)"""
    bl_idname = "arantools.cycle_reset_base"
    bl_label = "Base = Current Pose"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and _action(ob) is not None

    def execute(self, context):
        ob = _rig(context)
        action = _action(ob)
        store = {}
        bones = {n for names in chains(ob).values() for n in names}
        if context.scene.arantools_cycle.hip_bone in ob.pose.bones:
            bones.add(context.scene.arantools_cycle.hip_bone)
        for n in sorted(bones):
                pb = ob.pose.bones[n]
                store[n] = list(_to_quat(pb, list(getattr(pb, _rot_prop(pb)))))
        action[_CHAIN_BASE_KEY] = store
        self.report({'INFO'}, f"Base pose stored for {len(store)} bone(s).")
        return {'FINISHED'}


# ============================================================================
# Read from Animation: fill the settings from the current action
# ============================================================================

def _wrap(x, period):
    """x into [-period/2, period/2)."""
    return (x + period / 2) % period - period / 2


def _harmonic(xs, k, L):
    """Amplitude and peak time (frames from the first sample) of the k-th
    harmonic of a looping signal sampled once per frame."""
    n = len(xs)
    re = sum(x * math.cos(2 * math.pi * k * t / L) for t, x in enumerate(xs)) * 2 / n
    im = sum(x * math.sin(2 * math.pi * k * t / L) for t, x in enumerate(xs)) * 2 / n
    amp = math.hypot(re, im)
    peak = (math.atan2(im, re) / (2 * math.pi * k) * L) % (L / k)
    return amp, peak


def _unwrap(vals):
    out = [vals[0]]
    for v in vals[1:]:
        d = _wrap(v - out[-1], 2 * math.pi)
        out.append(out[-1] + d)
    return out


def _planted_run(zs, tol, along=None):
    """Longest cyclic run of planted frames: (first index, length) or None.

    Planted = near the lowest height (tol) and, when `along` (the toe's
    position along the forward axis per frame) is given, sliding backward
    with the ground: hand-keyed feet wobble a few mm in height while planted,
    and a foot that has just lifted off is still low but has stopped
    sliding back."""
    n = len(zs)
    low = min(zs)
    on = [z - low < tol for z in zs]
    if along is not None:
        back = [along[i - 1] - along[i] for i in range(n)]     # into frame i
        moving = sorted(b for b, o in zip(back, on) if o and b > 0)
        if moving:
            ground = moving[len(moving) // 2]
            on = [o and (back[i] > 0.5 * ground or back[(i + 1) % n] > 0.5 * ground)
                  for i, o in enumerate(on)]
    if all(on) or not any(on):
        return None
    best = None
    for i in range(n):
        if on[i] and not on[i - 1]:          # a run starts here
            j = 0
            while on[(i + j) % n] and j < n:
                j += 1
            if best is None or j > best[1]:
                best = (i, j)
    return best


def read_from_animation(context, ob):
    """Measure the active action and write the Cycle settings. Returns a
    list of what was read."""
    if is_humanoid(context.scene.arantools_cycle):
        return _read_humanoid(context, ob)       # rough cycles; Bird below is unchanged
    scene = context.scene
    p = scene.arantools_cycle
    start, L = loop_range(scene)
    fwd = _FORWARD[p.forward]
    up = Vector((0, 0, 1))
    side = fwd.cross(up).normalized()
    P = ob.pose.bones
    action = _action(ob)
    done = []

    feet = []
    for n in (p.foot_l, p.foot_r):
        if n in P:
            try:
                feet.append(_FootRig(ob, n, fwd))
            except ValueError:
                pass
    ch = chains(ob)
    hip_pb = P.get(p.hip_bone)

    # ---- sample every frame of the loop once -----------------------------
    keep = scene.frame_current
    S = {"toe": {fr.name: [] for fr in feet}, "head": {fr.name: [] for fr in feet},
         "hip": [], "hip_pos": [], "dirs": {}}
    names = ([p.hip_bone] if hip_pb else []) + ch['SPINE'] + ch['TAIL']
    for nme in names:
        S["dirs"][nme] = []
    for f in range(start, start + L):
        scene.frame_set(f)
        for fr in feet:
            toe = _arp_bone(ob, _ARP_TOE_PIVOT, fr.name)
            S["toe"][fr.name].append((toe.head if toe else fr.pb.head).copy())
            S["head"][fr.name].append(fr.pb.head.copy())
        if hip_pb:
            S["hip"].append(hip_pb.head.z)
            S["hip_pos"].append(hip_pb.head.copy())
        for nme in names:
            pb = P[nme]
            S["dirs"][nme].append((pb.tail - pb.head).normalized())
    scene.frame_set(keep)

    # ---- feet ---------------------------------------------------------------
    if feet:
        fl = feet[0]
        tol = (fl.reach or 0.15) * 0.03        # ~9 mm on this bird
        zs = [t.z for t in S["toe"][fl.name]]
        run = _planted_run(zs, tol, [t.dot(fwd) for t in S["toe"][fl.name]])
        if run:
            i0, n_on = run
            p.land_at = i0 / L
            p.contact = max(1, n_on - 1) / L
            toes = S["toe"][fl.name]
            a, b = toes[i0], toes[(i0 + n_on - 1) % L]
            p.contact_length = max(0.0, (a - b).dot(fwd))
            # toe-off: planted frames at the end where the heel is up
            pf = _find_action_fcurve(action, _bone_path(fl.name, 'rotation_euler'), fl.pitch_index) \
                if action else None
            if pf is not None:
                theta = [pf.evaluate(start + i) * fl.pitch_sign for i in range(L)]
                peel = 0
                for j in range(n_on - 1, 0, -1):
                    if theta[(i0 + j) % L] > math.radians(8):
                        peel += 1
                    else:
                        break
                peel_frames = max(1, min(peel, int(p.contact_frames * 0.6) or 1))
                p.toe_off = min(0.6, peel_frames / max(p.contact_frames, 1e-6))
                p.toe_off_angle = max(0.0, theta[(i0 + n_on - 1) % L])
                swing = [theta[(i0 + n_on - 1 + j) % L] for j in range(L - n_on + 1)]
                p.curl_angle = max(0.0, max(swing))
                p.reach_angle = max(0.0, -min(swing[len(swing) // 2:]))
            heads = S["head"][fl.name]
            hz = [h.z - fl.h0.z for h in heads]
            k_top = max(range(L), key=lambda i: hz[i])
            p.lift_height = max(0.0, hz[k_top])
            # same timing formula as the planner (_plan_foot)
            Dc = min(p.contact_frames, L * 0.8)
            e = p.foot_ease
            Dr = min(p.reach_frames * (1 + 1.5 * e), (L - Dc) * 0.45)
            t_top = (k_top - i0) % L
            p.lift_at = min(0.9, max(0.05, (t_top - Dc)
                                     / max((L - Dc - Dr) * (1 - 0.5 * e), 1e-6)))
            # where the contact sits and how wide, against the same centring
            # the planner keeps (stored the first time it keyed this rig)
            apply_centers(ob, p, feet, start, L)
            offs, widths = [], []
            for k, fr in enumerate(feet):
                tz = [t.z for t in S["toe"][fr.name]]
                r = _planted_run(tz, tol, [t.dot(fwd) for t in S["toe"][fr.name]])
                if not r:
                    continue
                land = S["toe"][fr.name][r[0]]
                mid_planned = fr.toe0 + fwd * (fr.center_shift + p.contact_length / 2)
                offs.append((land - mid_planned).dot(fwd))
                out = Vector((fr.h0.x, fr.h0.y, 0))
                out = out - fwd * out.dot(fwd)
                if out.length > 1e-6:
                    # the planner moves the foot by Step Width minus the
                    # Feet Toward Center pull: undo the pull here
                    widths.append((land - fr.toe0).dot(out.normalized())
                                  + out.length * p.center_pull)
            if offs:
                p.contact_offset = sum(offs) / len(offs)
            if widths:
                p.step_width = sum(widths) / len(widths)
            done.append(f"feet: lands at {p.land_at:.2f}, contact {p.contact:.2f} of the "
                        f"loop, {p.contact_length * 100:.0f} cm")
        else:
            done.append("feet: never planted (left foot), timing not read")

    # ---- hips ---------------------------------------------------------------
    if S["hip"]:
        zs = S["hip"]
        mean = sum(zs) / L
        p.bounce_down = max(0.0, mean - min(zs))
        p.bounce_up = max(0.0, max(zs) - mean)
        t_min = min(range(L), key=lambda i: zs[i])
        p.bounce_shift = _wrap(t_min - p.contact_start - p.contact_frames / 2, L / 2) / L
        p.hip_height = 0.0
        p.bounce_scale = 1.0
        p.bounce = (p.bounce_down + p.bounce_up) > 1e-4
        if action is not None and _HIP_BASE_KEY in action.keys():
            del action[_HIP_BASE_KEY]          # re-measure the average on Apply
        # stride push: forward surge and forward lean, twice per loop
        # Only motion that repeats every STEP counts as push/lean; a
        # once-per-loop sway or pitch stays as you keyed it (not replaced).
        fw = [h.dot(fwd) for h in S["hip_pos"]]
        amp, pk = _harmonic(fw, 2, L)
        amp1, _ = _harmonic(fw, 1, L)
        p.surge = amp if amp > amp1 else 0.0
        p.push_timing = ((pk - p.contact_start) % (L / 2)) / L
        hp = _unwrap([math.atan2(d.z, d.dot(fwd)) for d in S["dirs"][p.hip_bone]])
        lamp, lpk = _harmonic([-x for x in hp], 2, L)
        lamp1, _ = _harmonic([-x for x in hp], 1, L)
        p.lean = lamp if lamp > lamp1 else 0.0
        done.append(f"hips: bounce {p.bounce_down * 100:.1f} cm down, "
                    f"{p.bounce_up * 100:.1f} cm up, push {p.surge * 100:.1f} cm, "
                    f"lean {math.degrees(p.lean):.1f} deg")

    # ---- spine and tail: local pitch / yaw waves -----------------------------
    def angles(nme, back):
        ds = S["dirs"][nme]
        sgn = -1.0 if back else 1.0
        pitch = _unwrap([math.atan2(d.z, sgn * d.dot(fwd)) * sgn for d in ds])
        yaw = _unwrap([math.atan2(d.dot(side), sgn * d.dot(fwd)) for d in ds])
        return pitch, yaw

    def local_waves(chain, back):
        ref = p.hip_bone if hip_pb else None
        prev = angles(ref, False) if ref else ([0.0] * L, [0.0] * L)
        out = []
        for nme in chain:
            cur = angles(nme, back)
            # same convention for parent and child: compare as world pitch
            out.append(([c - q for c, q in zip(cur[0], prev[0])],
                        [c - q for c, q in zip(cur[1], prev[1])]))
            prev = cur
        return out

    if ch['SPINE']:
        waves = local_waves(ch['SPINE'], False)
        k = 2
        best = max((1, 2, 3), key=lambda kk: _harmonic([-x for x in waves[0][0]], kk, L)[0])
        k = best
        amp0, pk0 = _harmonic([-x for x in waves[0][0]], k, L)
        if len(waves) > 1:
            amps = [_harmonic([-x for x in w[0]], k, L) for w in waves[:-1]]
            p.bob_amount = sum(a for a, _ in amps) / len(amps)
            dl = [_wrap(amps[i + 1][1] - amps[i][1], L / k) for i in range(len(amps) - 1)]
            if dl:
                p.bob_lag = max(0.0, sum(dl) / len(dl)) / L
            # head: signed amplitude along the chain's own phase
            n = len(waves)
            xs = [-x for x in waves[-1][0]]
            t_head = pk0 + (n - 1) * p.bob_delay      # when the head's own wave peaks
            re = sum(x * math.cos(2 * math.pi * k * (t - t_head) / L)
                     for t, x in enumerate(xs)) * 2 / L
            if p.bob_amount > 1e-5:
                p.head_stabilize = min(1.0, max(0.0, (1 - re / p.bob_amount) / n))
        else:
            p.bob_amount = amp0
        p.bob_freq = k
        p.bob_timing = _wrap(pk0 - p.contact_start, L / k) / L
        p.sway_amount = _harmonic(waves[0][1], 1, L)[0]
        done.append(f"spine: bob {math.degrees(p.bob_amount):.1f} deg x{k}, "
                    f"delay {p.bob_lag:.3f} per bone")
    if ch['TAIL']:
        waves = local_waves(ch['TAIL'], True)
        lifts = [_harmonic([-x for x in w[0]], 2, L) for w in waves]
        swings = [_harmonic(w[1], 1, L) for w in waves]
        p.tail_lift = lifts[0][0]
        p.tail_swing = swings[0][0]
        p.tail_timing = _wrap(lifts[0][1] + L / 4 - p.contact_start, L / 2) / L
        if len(lifts) > 1:
            dl = [_wrap(lifts[i + 1][1] - lifts[i][1], L / 2) for i in range(len(lifts) - 1)]
            p.tail_lag = max(0.0, sum(dl) / len(dl)) / L
            if lifts[0][0] > 1e-5:
                p.tail_boost = max(0.0, lifts[-1][0] / lifts[0][0] - 1)
        done.append(f"tail: lift {math.degrees(p.tail_lift):.1f} deg, "
                    f"swing {math.degrees(p.tail_swing):.1f} deg")
    if action is not None and (ch['SPINE'] or ch['TAIL']) and _CHAIN_BASE_KEY in action.keys():
        del action[_CHAIN_BASE_KEY]
    if action is not None:
        action[_READ_MARK] = True
    return done


# ============================================================================
# Humanoid: Read from a rough, broken cycle
# ============================================================================

_LOOPBASE_KEY = "arantools_cycle_loop_base"
_SNAPBASE_KEY = "arantools_cycle_snap_base"
_ARMPLAN_KEY = "arantools_cycle_armplan"


def _moving(fc):
    vals = [k.co.y for k in fc.keyframe_points]
    return len(vals) > 1 and max(vals) - min(vals) > 1e-6


def apply_snap(action, snap, L):
    """Humanoid: rebuild the snap base from the loop base. Every key of the
    rough cycle becomes a short hold (two keys with the same value), so the
    poses are held and the moves between them get faster. 0 = a plain copy."""
    lb = action.get(_LOOPBASE_KEY)
    sb = action.get(_SNAPBASE_KEY)
    if not (isinstance(lb, bpy.types.Action) and isinstance(sb, bpy.types.Action)):
        return False
    src = {(fc.data_path, fc.array_index): fc for fc in _iter_action_fcurves(lb)}
    for dst in _iter_action_fcurves(sb):
        fc = src.get((dst.data_path, dst.array_index))
        if fc is None or not _moving(fc):
            continue
        if snap <= 1e-4:
            mirror_anim._copy_curve(fc, dst, False)
            _ensure_cycles(dst)
            continue
        ks = [(k.co.x, k.co.y) for k in fc.keyframe_points]
        if abs(ks[-1][1] - ks[0][1]) < 1e-6 and abs((ks[-1][0] - ks[0][0]) - L) < 0.01:
            ks = ks[:-1]                       # drop the closing copy
        n = len(ks)
        out = []
        for i, (t, val) in enumerate(ks):
            t_prev = ks[i - 1][0] if i > 0 else ks[-1][0] - L
            t_next = ks[i + 1][0] if i < n - 1 else ks[0][0] + L
            h = snap * 0.45 * min(t - t_prev, t_next - t)
            out += [(t - h, val, 'BEZIER'), (t + h, val, 'BEZIER')]
        out.append((out[0][0] + L, out[0][1], 'BEZIER'))
        _write_keys(dst, out)
    return True


def sync_authored(ob, action, p):
    """Humanoid: bring the (snapped) rough cycle into the working action for
    everything the planner doesn't drive: feet, knee poles, toes and the
    hips' position are left alone."""
    sb = action.get(_SNAPBASE_KEY)
    if not isinstance(sb, bpy.types.Action):
        return
    P = ob.pose.bones
    skip = {p.foot_l, p.foot_r}
    for n in (p.foot_l, p.foot_r):
        pole = _arp_bone(ob, "c_leg_pole", n) if n in P else None
        if pole is not None:
            skip.add(pole.name)
    for fc in _iter_action_fcurves(sb):
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if not m or not _moving(fc):
            continue
        bone, prop = m.group(1), m.group(2)
        if bone in skip or bone not in P or (bone == p.hip_bone and prop == 'location'):
            continue
        dst = _ensure_fcurve(ob, action, bone, prop, fc.array_index)
        if dst is not None:
            mirror_anim._copy_curve(fc, dst, False)
            _ensure_cycles(dst)


def fix_loops(action, start, L, bones=None):
    """Make every moving curve of `action` loop over L frames: add Cycles,
    stretch/squash the keys to a whole number of repeats, set the last key
    equal to the first. Returns (rescaled, closed, added)."""
    rescaled = closed = added = 0
    for fc in _iter_action_fcurves(action):
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if bones is not None and (not m or m.group(1) not in bones):
            continue
        kp = fc.keyframe_points
        if len(kp) < 2:
            continue
        vals = [k.co.y for k in kp]
        if max(vals) - min(vals) < 1e-5:
            continue
        if not _has_cycles(fc):
            fc.modifiers.new('CYCLES')
            added += 1
        first = kp[0].co.x
        per = kp[-1].co.x - first
        if per > 1e-6:
            n = max(1, round(L / per))
            target = L / n
            if abs(per - target) > 0.01:
                sc_ = target / per
                for k in kp:
                    for pt in (k.co, k.handle_left, k.handle_right):
                        pt.x = first + (pt.x - first) * sc_
                rescaled += 1
        dv = kp[0].co.y - kp[-1].co.y
        if abs(dv) > 1e-6:
            last = kp[-1]
            last.co.y += dv
            last.handle_left.y += dv
            last.handle_right.y += dv
            closed += 1
        fc.update()
    return rescaled, closed, added


def _read_humanoid(context, ob):
    """Humanoid Read from Animation: make sense of a rough, broken cycle.

    The upper body stays as keyed (only made to loop, in a working copy:
    the untouched rough keys remain the Restore Original backup). The stride
    is measured where the feet are furthest apart, each foot lands where it
    was keyed lowest, and the hips get the keyed bounce or a run bounce
    scaled to the legs. Returns a list of what was read."""
    from .animation import _assign_action
    scene = context.scene
    p = scene.arantools_cycle
    start, L = loop_range(scene)
    fwd = _FORWARD[p.forward]
    P = ob.pose.bones
    action = _action(ob)
    done = []

    # 1. the untouched rough keys stay as the backup; a looping copy of them
    #    is what the tool builds on (hip base, body bases, centring)
    _backup(action)
    raw = backup_of(action) or action
    old_lb = action.get(_LOOPBASE_KEY)
    if isinstance(old_lb, bpy.types.Action):
        try:
            bpy.data.actions.remove(old_lb)
        except Exception:
            pass
    lb = raw.copy()
    lb.name = action.name + "_loop_base"
    lb.use_fake_user = True
    lb[_IS_BACKUP_KEY] = True
    for k in (_BACKUP_KEY, _HIP_BASE_KEY, _CHAIN_BASE_KEY, _LOOPBASE_KEY, _SNAPBASE_KEY):
        if k in lb.keys():
            del lb[k]
    r_, c_, a_ = fix_loops(lb, start, L)
    action[_LOOPBASE_KEY] = lb
    old_sb = action.get(_SNAPBASE_KEY)
    if isinstance(old_sb, bpy.types.Action):
        try:
            bpy.data.actions.remove(old_sb)
        except Exception:
            pass
    sb = lb.copy()                          # the loop base with Snap applied
    sb.name = action.name + "_snap_base"
    sb.use_fake_user = True
    sb[_IS_BACKUP_KEY] = True
    action[_SNAPBASE_KEY] = sb
    apply_snap(action, p.snap, L)
    fix_loops(action, start, L)
    if r_ or c_ or a_:
        done.append(f"made it loop ({c_} seam(s) closed, Cycles on {a_} curve(s))")
    for k in (_HIP_BASE_KEY, _CHAIN_BASE_KEY):
        if k in action.keys():
            del action[k]
    if _GEO_KEY in ob.keys():
        del ob[_GEO_KEY]

    # 2. bone chains for this type (the ones you set are kept)
    raw_ch = chains(ob)
    for k in ('SPINE', 'TAIL', 'NECK', 'ARM'):
        raw_ch[k + "_OFF"] = sorted(chain_off(ob, k))
    assigned = []
    for k in ('SPINE', 'TAIL', 'ARM'):
        if not raw_ch[k]:
            raw_ch[k] = _guess_chain(ob, k)
        if raw_ch[k]:
            assigned.append(f"{k.lower()} {len(raw_ch[k])}")
    ob[_CHAINS_KEY] = raw_ch
    if assigned:
        done.append("bones: " + ", ".join(assigned))

    # 3. sample the rough cycle itself (not keys the tool wrote)
    feet = []
    for n in (p.foot_l, p.foot_r):
        if n in P:
            try:
                feet.append(_FootRig(ob, n, fwd))
            except ValueError:
                pass
    arm = raw_ch.get('ARM', [])
    arm_names, fore_names = [], []
    if len(arm) >= 3:
        for n in (arm[-3], mirror_anim._mirror_name(arm[-3])):
            if n and n in P:
                arm_names.append(n)
        for n in (arm[-2], mirror_anim._mirror_name(arm[-2])):
            if n and n in P:
                fore_names.append(n)
    hip_pb = P.get(p.hip_bone)
    keep = scene.frame_current
    S = {"head": {fr.name: [] for fr in feet}, "th": {fr.name: [] for fr in feet},
         "hipz": [], "arm": {n: [] for n in arm_names + fore_names}}
    _assign_action(ob, lb)
    try:
        for f in range(start, start + L):
            scene.frame_set(f)
            for fr in feet:
                S["head"][fr.name].append(fr.pb.head.copy())
                S["th"][fr.name].append(fr.pb.rotation_euler[fr.pitch_index] * fr.pitch_sign)
            if hip_pb is not None:
                S["hipz"].append(hip_pb.head.z)
            for n in arm_names + fore_names:
                S["arm"][n].append((P[n].tail - P[n].head).normalized())
    finally:
        _assign_action(ob, action)
        scene.frame_set(keep)

    # 4. legs
    if len(feet) == 2:
        apply_centers(ob, p, feet, start, L)
        R = feet[0].reach or 0.5
        xs = [[(h - fr.h0).dot(fwd) - fr.center_shift for h in S["head"][fr.name]] for fr in feet]
        zs = [[max(0.0, h.z - fr.h0.z) for h in S["head"][fr.name]] for fr in feet]
        i_ext = max(range(L), key=lambda i: abs(xs[0][i] - xs[1][i]))
        spread = abs(xs[0][i_ext] - xs[1][i_ext])
        # Each foot's two stride poses: furthest forward (the knee drive,
        # just before it lands) and furthest back (the heel kick, just
        # after push-off). Averaged over both feet.
        i_front = [max(range(L), key=lambda i: xs[k][i]) for k in (0, 1)]
        i_back = [min(range(L), key=lambda i: xs[k][i]) for k in (0, 1)]

        def avg(vals):
            return sum(vals) / len(vals)
        xf = avg([xs[k][i_front[k]] for k in (0, 1)])
        zf = avg([zs[k][i_front[k]] for k in (0, 1)])
        tf = avg([S["th"][feet[k].name][i_front[k]] for k in (0, 1)])
        xb = avg([xs[k][i_back[k]] for k in (0, 1)])
        zb = avg([zs[k][i_back[k]] for k in (0, 1)])
        tb = avg([S["th"][feet[k].name][i_back[k]] for k in (0, 1)])
        lim = math.radians(80)
        # Timing. From a foot's front pose to its heel kick there are three
        # moves: down to the ground, the slide back, the kick up. An even
        # split keeps all three at about the same speed (a run: short
        # ground time).
        gap = (i_back[0] - i_front[0]) % L
        if gap < 3:
            gap = L / 2
        third = gap / 3.0
        p.contact = min(0.4, max(0.08, third / L))
        # a planted foot slides back much less than the feet are apart in
        # the air: about a third of the spread, kept within the leg
        p.contact_length = min(max(spread * 0.35, 0.15 * R), 0.55 * R)
        p.front_reach = max(0.0, xf)
        p.knee_drive = zf
        p.kick_back = max(0.0, -xb)
        p.lift_height = max(zb, 0.05 * R)                  # heel kick height
        p.reach_angle = max(-lim, min(lim, -tf))           # foot angle at the knee drive
        p.curl_angle = max(-lim, min(lim, tb))             # foot angle at the heel kick
        p.toe_off_angle = math.radians(30)
        p.contact_offset = 0.0
        p.step_width = 0.0
        p.center_pull = 0.0
        p.hold_up = 0.0
        p.foot_ease = 0.0
        # Timing: a foot swings forward through the air, lands a few frames
        # after its front pose and slides back on the ground. (A rough cycle
        # often has the ground key between back and front: the wrong way.)
        Dc = p.contact_frames
        p.reach = min(0.4, max(0.02, third / max(L - Dc, 1.0)))
        Dr = min(p.reach_frames, (L - Dc) * 0.45)
        land_left = (i_front[0] + Dr) % L
        p.land_at = land_left / L
        t_lift = (i_back[0] - land_left) % L               # the heel kick pose on its frame
        p.lift_at = min(0.9, max(0.05, (t_lift - Dc) / max(L - Dc - Dr, 1e-6)))
        done.append(f"stride poses: knee drive at frame {start + i_front[0]} "
                    f"({p.front_reach * 100:.0f} cm ahead, {p.knee_drive * 100:.0f} cm up), "
                    f"heel kick at frame {start + i_back[0]} ({p.kick_back * 100:.0f} cm back, "
                    f"{p.lift_height * 100:.0f} cm up); step {p.contact_length * 100:.0f} cm; "
                    f"left foot lands frame {start + land_left:.0f}")

        # 5. hips: your bounce if you keyed one, else a run bounce for this leg
        p.bounce = True
        p.bounce_scale = 1.0
        hz = S["hipz"]
        if hz and max(hz) - min(hz) > 0.01 * R:
            mean = sum(hz) / len(hz)
            p.bounce_down = mean - min(hz)
            p.bounce_up = max(hz) - mean
            i_min = min(range(L), key=lambda i: hz[i])
            p.bounce_shift = _wrap(i_min - p.contact_start - p.contact_frames / 2, L / 2) / L
            done.append(f"hips: your bounce {p.bounce_down * 100:.1f}/{p.bounce_up * 100:.1f} cm")
        else:
            p.bounce_down = 0.06 * R
            p.bounce_up = 0.035 * R
            p.bounce_shift = 1 / 24
            done.append(f"hips: run bounce {p.bounce_down * 100:.1f}/{p.bounce_up * 100:.1f} cm "
                        "(none keyed)")
        p.surge = 0.025 * R
        p.push_timing = 0.25
        p.lean = 0.0                       # your keyed lean is kept
        p.hip_height = 0.0
        th_b = _arp_bone(ob, _ARP_THIGH, feet[0].name)
        sh_b = _arp_bone(ob, _ARP_SHIN, feet[0].name)
        if th_b is not None and sh_b is not None:
            bones = ob.data.bones
            stand = (bones[th_b.name].head_local - bones[sh_b.name].tail_local).length / R
            if stand > 0.86:
                p.hip_height = -(stand - 0.86) * R
                done.append(f"hips lowered {-p.hip_height * 100:.0f} cm (rest pose stands "
                            f"with {stand * 100:.0f}% straight legs)")

        # 6. arms keep your keys; the Arm settings add on top (start at 0),
        #    timed to your own swing
        if len(arm_names) == 2:
            def fang(d):
                return math.atan2(d.dot(fwd), -d.z)       # + = forward of straight down
            aL = S["arm"][arm_names[0]][i_ext]
            aR = S["arm"][arm_names[1]][i_ext]
            angL, angR = fang(aL), fang(aR)
            t_back_left = (start + i_ext) if angL < angR else (start + i_ext + L / 2)
            p.arm_timing = _wrap((t_back_left - (start + p.contact_start)) / L, 1.0)
            plan = {"back": min(angL, angR), "front": max(angL, angR),
                    "bend_back": 0.3, "bend_front": 1.2}
            # seen from the front: how far out each arm is (+ = away from the body)
            side = fwd.cross(Vector((0.0, 0.0, 1.0)))
            sL = ob.data.bones[arm_names[0]].head_local.dot(side)
            sgn = 1.0 if sL >= 0 else -1.0

            def oang(d, k):
                return math.atan2(k * d.dot(side), -d.z)
            left_back = angL < angR
            oL, oR = oang(aL, sgn), oang(aR, -sgn)
            plan["out_back"], plan["out_front"] = (oL, oR) if left_back else (oR, oL)
            plan["shoulder_w"] = abs(sL)
            if len(fore_names) == 2:
                fL = S["arm"][fore_names[0]][i_ext]
                fR = S["arm"][fore_names[1]][i_ext]
                bL = aL.angle(fL, 0.0)
                bR = aR.angle(fR, 0.0)
                plan["bend_back"], plan["bend_front"] = (bL, bR) if left_back else (bR, bL)
                gL, gR = oang(fL, sgn), oang(fR, -sgn)
                plan["fout_back"], plan["fout_front"] = (gL, gR) if left_back else (gR, gL)
            ob[_ARMPLAN_KEY] = plan
            done.append(f"arms: your swing kept ({math.degrees(abs(angL - angR)):.0f}° apart "
                        "at the stride)")
    p.arm_swing = 0.0
    p.elbow_pump = 0.0
    p.elbow_bend = 0.0
    p.arms_out = 0.0
    p.hand_flop = 0.0
    # body waves off: your own twist and swing are kept
    p.bob_amount = 0.0
    p.sway_amount = 0.0
    p.tail_lift = 0.0
    p.tail_swing = 0.0
    p.limit_legs = True
    p.fit_reach = False
    action[_READ_MARK] = True
    return done


class ARANTOOLS_OT_CycleRead(Operator):
    """Fill the Gait Intention, Placement and Body settings by measuring the
current action (landing frame, contact, lift, foot angles, hip bounce,
spine bob, tail). Apply to Character then rebuilds it cleanly"""
    bl_idname = "arantools.cycle_read"
    bl_label = "Read from Animation"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and _action(ob) is not None

    def execute(self, context):
        ob = _rig(context)
        with suspended():
            done = read_from_animation(context, ob)
        refresh(context)
        APPLY_MSG[context.scene.name] = ('INFO', "Read: " + ". ".join(done))
        _tag_redraw(context)
        self.report({'INFO'}, "Read from animation: " + "; ".join(done))
        return {'FINISHED'}


# ============================================================================
# Humanoid: head faces front, Store New Original, cycle from poses
# ============================================================================

_HEADFRONT_KEY = "arantools_cycle_head_front"     # on the action: head keys are ours


def _head_bone(ob):
    """The head: the last bone of the Spine chain, else ARP's c_head.x."""
    sp = chains(ob).get('SPINE', [])
    if sp:
        return sp[-1]
    return "c_head.x" if "c_head.x" in ob.pose.bones else None


def _face_front(ob, action, p, start, L):
    """Humanoid, Head Faces Front: the head counter-turns so it keeps
    looking ahead while the torso twists under it. Its nod stays as keyed;
    the turn and sideways tilt are taken out (by the given amount). Eight
    keys per loop."""
    name = _head_bone(ob)
    if not name or name not in ob.pose.bones:
        return 0
    if p.head_front <= 1e-4:
        return 0
    pb = ob.pose.bones[name]
    # Where the head and the thing it sits on point, at eight moments of the
    # loop. Rigs hang the head on constraints, so this is read from the
    # evaluated rig (the only place the tool steps through frames).
    scene = bpy.context.scene
    f0, sub0 = scene.frame_current, scene.frame_subframe
    N = 8
    times = [start + L * i / N for i in range(N)]
    pqs, hqs = [], []
    try:
        for t in times:
            fi = int(math.floor(t))
            scene.frame_set(fi, subframe=t - fi)
            M = pb.matrix
            hqs.append(M.to_quaternion())
            pqs.append((M @ pb.matrix_basis.inverted()).to_quaternion())
    finally:
        scene.frame_set(f0, subframe=sub0)
    # Ahead and level, with the nod it has at that moment: the turn and the
    # sideways tilt it picks up from the torso are what gets taken out.
    fwd = _FORWARD[p.forward]
    side = fwd.cross(Vector((0.0, 0.0, 1.0)))
    rest = ob.data.bones[name].matrix_local.to_quaternion()
    targets = []
    for hq in hqs:
        v = (hq @ rest.inverted()) @ fwd
        nod = math.atan2(v.z, math.sqrt(max(0.0, 1.0 - v.z * v.z)))
        tq = Quaternion(side, nod) @ rest
        if tq.dot(hq) < 0:
            tq.negate()
        targets.append(tq)

    prop = _rot_prop(pb)
    n = 4 if prop in ('rotation_quaternion', 'rotation_axis_angle') else 3
    rows = []
    prev_e = None
    prev_q = None
    for pq, hq, tq in zip(pqs, hqs, targets):
        q = pq.inverted() @ hq.slerp(tq, min(1.0, p.head_front))
        if prop == 'rotation_euler':
            e = q.to_euler(pb.rotation_mode, prev_e) if prev_e is not None \
                else q.to_euler(pb.rotation_mode)
            prev_e = e
            rows.append(list(e))
        elif prop == 'rotation_quaternion':
            if prev_q is not None and q.dot(prev_q) < 0:
                q.negate()
            prev_q = q
            rows.append(list(q))
        else:
            axis, ang = q.to_axis_angle()
            rows.append([ang, axis.x, axis.y, axis.z])
    for i in range(n):
        fc = _ensure_fcurve(ob, action, name, prop, i)
        if fc is None:
            continue
        keys = [(t, r[i], 'BEZIER') for t, r in zip(times, rows)]
        keys.append((start + L, rows[0][i], 'BEZIER'))
        _write_keys(fc, keys)
    action[_HEADFRONT_KEY] = True
    return N


def _planned_bones(ob, p):
    """Bones whose keys the planner owns (never part of the 'original')."""
    P = ob.pose.bones
    out = {p.foot_l, p.foot_r}
    for n in (p.foot_l, p.foot_r):
        pole = _arp_bone(ob, "c_leg_pole", n) if n in P else None
        if pole is not None:
            out.add(pole.name)
    return out


def _fcurve_in(action, path, index, group):
    """The curve in an action that may not be the assigned one."""
    fc = _find_action_fcurve(action, path, index)
    if fc is not None:
        return fc
    for layer in getattr(action, 'layers', []):
        for strip in layer.strips:
            for cb in strip.channelbags:
                try:
                    return cb.fcurves.new(path, index=index, group_name=group)
                except Exception:
                    pass
    try:
        return action.fcurves.new(path, index=index, action_group=group)
    except Exception:
        return None


# settings that add motion on top of the original: once the result is stored
# as the new original they are part of it, so they go back to 0
_ADDED = ("arm_swing", "elbow_pump", "elbow_bend", "arms_out", "hand_flop", "bob_amount",
          "sway_amount", "tail_lift", "tail_swing", "neck_thrust", "lean", "snap",
          "head_front")


def store_original(context, ob):
    """Humanoid: what the character does now becomes the original the tool
    builds on (and what Restore Original returns to), for everything except
    the feet, knee poles and the hips' position, which stay planned.
    Returns (curves stored, settings reset)."""
    p = context.scene.arantools_cycle
    action = _action(ob)
    skip = _planned_bones(ob, p)
    targets = [(backup_of(action), False)]
    for k in (_LOOPBASE_KEY, _SNAPBASE_KEY):
        a = action.get(k)
        if isinstance(a, bpy.types.Action):
            targets.append((a, True))
    n = 0
    for fc in list(_iter_action_fcurves(action)):
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if not m or m.group(2) not in _TRANSFORM_PROPS or not len(fc.keyframe_points):
            continue
        bone, prop = m.group(1), m.group(2)
        if bone in skip or (bone == p.hip_bone and prop == 'location'):
            continue
        for tgt, loops in targets:
            if tgt is None:
                continue
            dst = _fcurve_in(tgt, fc.data_path, fc.array_index, bone)
            if dst is None:
                continue
            mirror_anim._copy_curve(fc, dst, False)
            if loops:
                _ensure_cycles(dst)
        n += 1
    for k in (_CHAIN_BASE_KEY, _HEADFRONT_KEY):
        if k in action.keys():
            del action[k]
    reset = []
    for name in _ADDED:
        if abs(getattr(p, name)) > 1e-6:
            setattr(p, name, 0.0)
            reset.append(p.bl_rna.properties[name].name)
    return n, reset


class ARANTOOLS_OT_CycleStoreOriginal(Operator):
    """You changed the animation by hand: store what the character does now
as the new original the tool builds on (and what Restore Original returns
to). Without this, Update puts your old keys back.
The feet, knee poles and the hips' position stay planned from the settings.
Settings that add motion (Snap, arm swing, Head Faces Front...) return to 0:
their result is now part of the original"""
    bl_idname = "arantools.cycle_store_original"
    bl_label = "Store as New Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return (ob is not None and is_humanoid(context.scene.arantools_cycle)
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        ob = _rig(context)
        with suspended():
            n, reset = store_original(context, ob)
        refresh(context)
        msg = f"Stored {n} curves as the new original."
        if reset:
            msg += " Back to 0 (now part of it): " + ", ".join(reset) + "."
        self.report({'INFO'}, msg)
        _tag_redraw(context)
        return {'FINISHED'}


# ---- Cycle from poses -------------------------------------------------------

_POSES_KEY = "arantools_cycle_poses"        # on the rig: JSON {kind: pose}
_FROMPOSES_KEY = "arantools_cycle_from_poses"   # on the action: built from poses


def cycle_poses(ob):
    import json
    raw = ob.get(_POSES_KEY) if ob is not None else None
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {}


def _pose_candidates(ob, action):
    """Bones a pose can hold: the rig's controllers (c_...), anything keyed,
    or every bone on a rig without c_ controllers."""
    P = ob.pose.bones
    keyed = set()
    if action is not None:
        keyed = {m.group(1) for fc in _iter_action_fcurves(action)
                 for m in [mirror_anim._PATH_RE.match(fc.data_path)] if m}
    has_c = any(pb.name.startswith("c_") for pb in P)
    return [pb for pb in P if pb.name in keyed or not has_c or pb.name.startswith("c_")]


def capture_cycle_pose(context, ob, kind):
    """Remember the pose on screen as the stride or down pose."""
    import json
    p = context.scene.arantools_cycle
    P = ob.pose.bones
    fwd = _FORWARD[p.forward]
    bones = {pb.name: _bone_channels(pb) for pb in _pose_candidates(ob, _action(ob))}
    pose = {"bones": bones}
    feet = [P[n] for n in (p.foot_l, p.foot_r) if n in P]
    if len(feet) == 2:
        # which foot is in front (stride) / carries the weight (down: the lower)
        pose["front"] = 0 if feet[0].head.dot(fwd) >= feet[1].head.dot(fwd) else 1
        dz = feet[0].head.z - feet[1].head.z
        pose["low"] = None if abs(dz) < 1e-3 else (0 if dz < 0 else 1)
    allp = cycle_poses(ob)
    allp[kind] = pose
    ob[_POSES_KEY] = json.dumps(allp)
    return len(bones)


def _apply_pose(ob, pose):
    P = ob.pose.bones
    for name, ch in pose.get("bones", {}).items():
        pb = P.get(name)
        if pb is None:
            continue
        for prop, vals in ch.items():
            try:
                setattr(pb, prop, vals)
            except Exception:
                pass


def _mirrored(bones, name):
    """The channels `name` has in the mirrored pose."""
    m = mirror_anim._mirror_name(name)
    src = bones.get(m) if m and m in bones else bones.get(name)
    out = {}
    for prop, vals in (src or {}).items():
        flip = mirror_anim._FLIP.get(prop, ())
        out[prop] = [-v if i in flip else v for i, v in enumerate(vals)]
    return out


def build_from_poses(context, ob):
    """Write a rough cycle from the captured poses: stride pose, (down pose),
    mirrored stride pose half a loop later, (mirrored down pose), stride pose.
    It replaces the action's keys; the previous keys are kept in a copy.
    Returns a list of what was done. Read from Animation takes it from there."""
    scene = context.scene
    p = scene.arantools_cycle
    start, L = loop_range(scene)
    P = ob.pose.bones
    poses = cycle_poses(ob)
    stride = poses.get('STRIDE')
    if not stride:
        raise ValueError("Capture the stride pose first.")
    down = poses.get('DOWN')
    done = []
    action = _action(ob, create=True)

    # keep what was there
    old = backup_of(action)
    if old is not None and action.get(_FROMPOSES_KEY):
        try:                                    # an earlier build from poses
            bpy.data.actions.remove(old)
        except Exception:
            pass
    elif old is not None:
        old.name = action.name + "_before_poses"
        old.use_fake_user = True
        done.append(f"your previous keys stay in '{old.name}'")
    elif any(True for _ in _iter_action_fcurves(action)):
        keep = action.copy()
        keep.name = action.name + "_before_poses"
        keep.use_fake_user = True
        keep[_IS_BACKUP_KEY] = True
        done.append(f"your previous keys stay in '{keep.name}'")
    for k in (_LOOPBASE_KEY, _SNAPBASE_KEY):
        a = action.get(k)
        if isinstance(a, bpy.types.Action):
            try:
                bpy.data.actions.remove(a)
            except Exception:
                pass
    for k in (_BACKUP_KEY, _HIP_BASE_KEY, _CHAIN_BASE_KEY, _LOOPBASE_KEY, _SNAPBASE_KEY,
              _READ_MARK, _HEADFRONT_KEY):
        if k in action.keys():
            del action[k]
    for k in (_GEO_KEY, _ARMPLAN_KEY):
        if k in ob.keys():
            del ob[k]

    A = stride["bones"]
    # the down pose goes a quarter loop after the stride pose, on the foot
    # that was in front; posed on the other foot, it is used mirrored
    D = None
    if down:
        D = down["bones"]
        if down.get("low") is not None and stride.get("front") is not None \
                and down["low"] != stride["front"]:
            D = {n: _mirrored(D, n) for n in D}
            done.append("down pose mirrored (it stands on the stride's back foot)")

    def moved(bones, name):
        for prop, vals in bones.get(name, {}).items():
            d = _DEFAULTS.get(prop)
            if d and any(abs(v - dv) > 1e-4 for v, dv in zip(vals, d)):
                return True
        return False

    posed = set()
    for name in A:
        if name not in P:
            continue
        m = mirror_anim._mirror_name(name) or name
        if any(moved(src, n) for src in ((A, D) if D else (A,)) for n in (name, m)):
            posed.add(name)

    # bones keyed before but at rest in the poses: back to rest
    for fc in list(_iter_action_fcurves(action)):
        m = mirror_anim._PATH_RE.match(fc.data_path)
        if m and m.group(1) not in posed and m.group(2) in _DEFAULTS:
            d = _DEFAULTS[m.group(2)]
            if fc.array_index < len(d):
                _write_keys(fc, [(start, d[fc.array_index], 'CONSTANT')])

    two_pi = 2 * math.pi
    for name in sorted(posed):
        a = A[name]
        am = _mirrored(A, name)
        seq = [(0.0, a), (0.5, am), (1.0, a)]
        if D and name in D:
            seq = [(0.0, a), (0.25, D[name]), (0.5, am), (0.75, _mirrored(D, name)), (1.0, a)]
        for prop in a:
            rows = [list(ch.get(prop, a[prop])) for _, ch in seq]
            if prop == 'rotation_quaternion':
                for i in range(1, len(rows) - 1):
                    if sum(x * y for x, y in zip(rows[i], rows[i - 1])) < 0:
                        rows[i] = [-x for x in rows[i]]
            elif prop == 'rotation_euler':          # never the long way round
                for i in range(1, len(rows) - 1):
                    for j in range(3):
                        while rows[i][j] - rows[i - 1][j] > math.pi:
                            rows[i][j] -= two_pi
                        while rows[i][j] - rows[i - 1][j] < -math.pi:
                            rows[i][j] += two_pi
            for j in range(len(rows[0])):
                fc = _ensure_fcurve(ob, action, name, prop, j)
                if fc is not None:
                    _write_keys(fc, [(start + f * L, r[j], 'BEZIER')
                                     for (f, _), r in zip(seq, rows)])
    action[_FROMPOSES_KEY] = True
    done.insert(0, f"{len(posed)} bones: stride" + (" > down" if D else "")
                + " > mirrored stride" + (" > mirrored down" if D else ""))
    return done


class ARANTOOLS_OT_CycleCapturePose(Operator):
    """Remember the pose on screen for Build Cycle from Poses.
Stride: mid-air, one knee driven forward, the other leg kicked back, the
arms at their extremes, the body leaning and twisted as you want it.
Down (optional): just after landing, the weight on one foot, hips at their
lowest: the squash"""
    bl_idname = "arantools.cycle_capture_pose"
    bl_label = "Capture Pose"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('STRIDE', "Stride", ""), ('DOWN', "Down", "")])

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        n = capture_cycle_pose(context, _rig(context), self.kind)
        self.report({'INFO'}, f"{self.kind.title()} pose captured ({n} bones).")
        _tag_redraw(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleShowPose(Operator):
    """Put the captured pose back on the character (to look at it or change
it, then capture again). With Shift: forget this pose"""
    bl_idname = "arantools.cycle_show_pose"
    bl_label = "Show Captured Pose"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(items=[('STRIDE', "Stride", ""), ('DOWN', "Down", "")])
    forget: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def invoke(self, context, event):
        self.forget = bool(event.shift)
        return self.execute(context)

    def execute(self, context):
        import json
        ob = _rig(context)
        poses = cycle_poses(ob)
        if self.kind not in poses:
            self.report({'WARNING'}, "No such pose captured yet.")
            return {'CANCELLED'}
        if self.forget:
            del poses[self.kind]
            ob[_POSES_KEY] = json.dumps(poses)
            self.report({'INFO'}, f"{self.kind.title()} pose forgotten.")
        else:
            _apply_pose(ob, poses[self.kind])
            context.view_layer.update()
        _tag_redraw(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleBuildPoses(Operator):
    """Build a whole run cycle from the captured poses. The stride pose
swings to its mirror half a loop later and back (with the down pose in
between, if captured); the feet and hips are then planned from it, the same
way Read from Animation treats a rough cycle.
Replaces the keys of the current action (the old ones are kept in a copy)"""
    bl_idname = "arantools.cycle_build_poses"
    bl_label = "Build Cycle from Poses"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and 'STRIDE' in cycle_poses(ob)

    def execute(self, context):
        ob = _rig(context)
        p = context.scene.arantools_cycle
        try:
            with suspended():
                p.update_character = False
                p.body_type = 'HUMAN'
                done = build_from_poses(context, ob)
                context.view_layer.update()
                done += read_from_animation(context, ob)
                p.live_rig = ob.name
                p.update_character = True
        except ValueError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        refresh(context)
        self.report({'INFO'}, "Cycle from poses: " + "; ".join(done))
        _tag_redraw(context)
        return {'FINISHED'}


# ---- Adjust by Hand ---------------------------------------------------------
# Enter, move things on the character at any frame, Apply: the tool compares
# the pose with what it had keyed there and changes the settings that produce
# that part of the motion (feet, hips) or keys it into the original (the rest).

_ADJ = {"ref": "", "static": {}}
# what the Humanoid panel calls these settings
_HUMAN_LABELS = {"lift_height": "Kick Height", "curl_angle": "Foot Angle Behind",
                 "reach_angle": "Foot Angle in Front", "lift_at": "Kick Timing"}
_ADJ_EPS = 1e-4


def adjust_enter(context, ob):
    p = context.scene.arantools_cycle
    action = _action(ob)
    old = bpy.data.actions.get(_ADJ["ref"]) if _ADJ["ref"] else None
    if old is not None:
        bpy.data.actions.remove(old)
    ref = action.copy()                      # what was keyed when you started
    ref.name = action.name + "_adjust_ref"
    ref[_IS_BACKUP_KEY] = True
    _ADJ["ref"] = ref.name
    _ADJ["static"] = {pb.name: _bone_channels(pb) for pb in _pose_candidates(ob, action)}
    p.adjusting = True


def _adjust_end(context):
    ref = bpy.data.actions.get(_ADJ["ref"]) if _ADJ["ref"] else None
    if ref is not None:
        bpy.data.actions.remove(ref)
    _ADJ["ref"] = ""
    _ADJ["static"] = {}
    context.scene.arantools_cycle.adjusting = False


def _insert_looping(fc, t, v, start, L, snap=0.0):
    """Set the curve to v at time t (wrapped into the loop), keeping it a
    loop. snap: use an existing key's frame if one is this close (a rough
    cycle's mirrored pose is rarely exactly half a loop away)."""
    t = start + (t - start) % L
    if snap > 0:
        near = [k.co.x for k in fc.keyframe_points if start - 1e-4 <= k.co.x <= start + L + 1e-4]
        if near:
            best = min(near, key=lambda x: abs(x - t))
            if abs(best - t) <= snap:
                t = start if abs(best - (start + L)) < 1e-4 else best
    times = [t] + ([start + L] if abs(t - start) < 1e-4 else [])
    keys = [(k.co.x, k.co.y, k.interpolation) for k in fc.keyframe_points
            if all(abs(k.co.x - tt) > 1e-3 for tt in times)]
    keys += [(tt, v, 'BEZIER') for tt in times]
    _write_keys(fc, keys)


def _fmt(p, name, v):
    sub = p.bl_rna.properties[name].subtype
    if sub == 'ANGLE':
        return f"{math.degrees(v):.0f}°"
    if sub == 'DISTANCE':
        return f"{v * 100:.1f} cm"
    return f"{v:.3f}"


def adjust_apply(context, ob):
    """Work out what the hand-made changes on this frame mean. Returns a
    list of what was changed."""
    scene = context.scene
    p = scene.arantools_cycle
    action = _action(ob)
    ref = bpy.data.actions.get(_ADJ["ref"]) if _ADJ["ref"] else None
    if ref is None:
        raise ValueError("Nothing to compare with: enter Adjust by Hand again.")
    start, L = loop_range(scene)
    f = scene.frame_current + scene.frame_subframe
    fwd = _FORWARD[p.forward]
    P = ob.pose.bones
    static = _ADJ["static"]
    done = []

    def base_val(act, pb, prop, i, t):
        fc = _find_action_fcurve(act, _bone_path(pb.name, prop), i) if act else None
        if fc is not None and len(fc.keyframe_points):
            return fc.evaluate(t)
        st = static.get(pb.name)
        if st and prop in st:
            return st[prop][i]
        return _DEFAULTS[prop][i]

    def delta(pb, prop):
        now = list(getattr(pb, prop))
        return [now[i] - base_val(ref, pb, prop, i, f) for i in range(len(now))]

    wanted = {}                               # setting -> [changes]

    def want(name, d):
        if abs(d) > _ADJ_EPS:
            wanted.setdefault(name, []).append(d)

    # ---- feet ----------------------------------------------------------
    names = [n for n in (p.foot_l, p.foot_r) if n in P]
    feet = []
    try:
        feet = [_FootRig(ob, n, fwd) for n in names]
    except ValueError:
        feet = []
    if len(feet) == 2:
        apply_centers(ob, p, feet, start, L)
    air = is_air_run(p)
    Dc = min(p.contact_frames, L * 0.8)
    Dp = min(p.toe_off_frames, Dc * 0.6)
    Ds = Dc - Dp
    e = p.foot_ease
    Dr = min(p.reach_frames * (1 + 1.5 * e), (L - Dc) * 0.45)
    t_lift = Dc + p.lift_at * (1 - 0.5 * e) * (L - Dc - Dr)
    t_reach = L - Dr
    for k, fr in enumerate(feet):
        pb = fr.pb
        dl = Vector(delta(pb, 'location'))
        dr = delta(pb, 'rotation_euler')
        J = fr.Jinv.inverted()
        dh = J @ dl
        dth = dr[fr.pitch_index] * fr.pitch_sign
        side_name = "Left" if k == 0 else "Right"
        # the foot's other two turns (toes in / out, roll) are yours: keyed
        # here, and mirrored on the other foot half a loop later
        other = [i for i in range(3) if i != fr.pitch_index and abs(dr[i]) > _ADJ_EPS]
        if other:
            mpb = feet[1 - k].pb if len(feet) == 2 else None
            flip = mirror_anim._FLIP['rotation_euler']
            for i in other:
                fc = _ensure_fcurve(ob, action, pb.name, 'rotation_euler', i)
                if fc is not None:
                    if not len(fc.keyframe_points):
                        v0 = base_val(None, pb, 'rotation_euler', i, f)
                        _write_keys(fc, [(start, v0, 'BEZIER'), (start + L, v0, 'BEZIER')])
                    _insert_looping(fc, f, base_val(ref, pb, 'rotation_euler', i, f) + dr[i],
                                    start, L)
                if mpb is not None:
                    fc = _ensure_fcurve(ob, action, mpb.name, 'rotation_euler', i)
                    if fc is not None:
                        if not len(fc.keyframe_points):
                            v0 = base_val(None, mpb, 'rotation_euler', i, f)
                            _write_keys(fc, [(start, v0, 'BEZIER'), (start + L, v0, 'BEZIER')])
                        s = -1.0 if i in flip else 1.0
                        t2 = f + L / 2
                        _insert_looping(fc, t2, base_val(ref, mpb, 'rotation_euler', i, t2)
                                        + s * dr[i], start, L, snap=0.75)
            done.append(f"{side_name} foot: turn / roll keyed here, mirrored on the other foot")
        if dh.length <= _ADJ_EPS and abs(dth) <= _ADJ_EPS:
            continue
        if air:
            done.append(f"{side_name} foot: Air Run has no stride poses to adjust "
                        "(raise Time on Ground first)")
            continue
        out = Vector((fr.h0.x, fr.h0.y, 0))
        out = out - fwd * out.dot(fwd)
        if out.length > 1e-6:
            want("step_width", dh.dot(out.normalized()))
        dx, dz = dh.dot(fwd), dh.z
        tau = (f - (start + p.contact_start + k * L / 2)) % L
        head_now = fr.h0 + J @ Vector(pb.location)
        x_abs = (head_now - fr.h0).dot(fwd) - fr.center_shift - p.contact_offset
        z_abs = head_now.z - fr.h0.z
        if tau <= Dc:
            want("contact_offset", dx)
            if tau > Ds and Dp > 1e-6:
                u = (tau - Ds) / Dp
                w = u * u * (3 - 2 * u)
                if w > 0.2:
                    want("toe_off_angle", dth / w)
            where = "on the ground"
        elif abs(tau - t_lift) <= abs(tau - t_reach):
            if is_humanoid(p):
                want("kick_back", -dx if p.kick_back > 1e-6 else -x_abs)
            want("lift_height", dz)
            want("curl_angle", dth)
            where = "at its heel kick"
        else:
            if is_humanoid(p):
                want("front_reach", dx if p.front_reach > 1e-6 else x_abs)
                want("knee_drive", dz if p.knee_drive > 1e-6 else z_abs)
            want("reach_angle", -dth)
            where = "at its front pose"
        done.append(f"{side_name} foot read {where}")

    # ---- hips: height is planned, the rest is yours ---------------------
    hip = P.get(p.hip_bone)
    if hip is not None:
        dl = Vector(delta(hip, 'location'))
        if dl.length > _ADJ_EPS:
            Jh = (hip.matrix @ hip.matrix_basis.inverted_safe()).to_3x3()
            want("hip_height", (Jh @ dl).z)

    for name, ds in wanted.items():
        old = getattr(p, name)
        setattr(p, name, old + sum(ds) / len(ds))
        new = getattr(p, name)
        if abs(new - old) > 1e-6:
            label = (_HUMAN_LABELS.get(name) if is_humanoid(p) else None)                 or p.bl_rna.properties[name].name
            done.append(f"{label} {_fmt(p, name, old)} > "
                        f"{_fmt(p, name, new)}")

    # ---- everything else: keyed into the original, mirrored half a loop on
    planned = _planned_bones(ob, p)
    targets = [backup_of(action)]
    for key in (_LOOPBASE_KEY, _SNAPBASE_KEY):
        a = action.get(key)
        if isinstance(a, bpy.types.Action):
            targets.append(a)
    targets = [t for t in targets if t is not None]
    n_bones = 0
    for pb in _pose_candidates(ob, ref):
        if pb.name in planned:
            continue
        props = [_rot_prop(pb)] + ([] if pb.name == p.hip_bone else ['location'])
        hit = False
        for prop in props:
            d = delta(pb, prop)
            if not any(abs(x) > _ADJ_EPS for x in d):
                continue
            hit = True
            mname = mirror_anim._mirror_name(pb.name)
            mpb = P.get(mname) if mname else pb
            flip = mirror_anim._FLIP.get(prop, ())
            for tgt in targets:
                for i, di in enumerate(d):
                    for bone, t, dv, snap in ((pb, f, di, 0.0),
                                              (mpb, f + L / 2, -di if i in flip else di, 0.75)):
                        if bone is None:
                            continue
                        path = _bone_path(bone.name, prop)
                        fc = _find_action_fcurve(tgt, path, i)
                        if fc is None or not len(fc.keyframe_points):
                            fc = fc or _fcurve_in(tgt, path, i, bone.name)
                            if fc is None:
                                continue
                            v0 = base_val(None, bone, prop, i, t)
                            _write_keys(fc, [(start, v0, 'BEZIER'), (start + L, v0, 'BEZIER')])
                        _insert_looping(fc, t, fc.evaluate(start + (t - start) % L) + dv,
                                        start, L, snap)
        n_bones += hit
    if n_bones:
        if _CHAIN_BASE_KEY in action.keys():
            del action[_CHAIN_BASE_KEY]
        if targets:
            done.append(f"{n_bones} other bone(s) keyed into the original here, mirrored "
                        "half a loop later")
        else:
            done.append(f"{n_bones} other bone(s) changed but there is no original to key")
    return done


class ARANTOOLS_OT_CycleAdjust(Operator):
    """Adjust by Hand. Enter, go to any frame and move things on the
character, then Apply: the tool compares with what it had keyed there.
Feet: the frame decides what changes (heel kick: Kick Back / Kick Height /
Foot Angle Behind; front pose: Front Reach / Knee Drive / Foot Angle in
Front; on the ground: Feet Forward / Back, Heel Rise Angle; sideways: Step
Width; turning the toes in or out or rolling the foot is keyed as is).
Hips up / down: Base Height. Any other bone: keyed into the original at that
frame, and mirrored half a loop later"""
    bl_idname = "arantools.cycle_adjust"
    bl_label = "Adjust by Hand"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(items=[('ENTER', "Enter", ""), ('APPLY', "Apply", ""),
                                ('CANCEL', "Cancel", "")])

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return (ob is not None and is_humanoid(context.scene.arantools_cycle)
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        ob = _rig(context)
        p = context.scene.arantools_cycle
        if self.action == 'ENTER':
            adjust_enter(context, ob)
            self.report({'INFO'}, "Adjust by Hand: go to a frame, move things, then Apply.")
        elif self.action == 'CANCEL':
            ref = bpy.data.actions.get(_ADJ["ref"]) if _ADJ["ref"] else None
            if ref is not None:                 # auto-keyed changes: undo them
                act = _action(ob)
                for fc in _iter_action_fcurves(ref):
                    dst = _find_action_fcurve(act, fc.data_path, fc.array_index)
                    if dst is not None:
                        mirror_anim._copy_curve(fc, dst, False)
            _adjust_end(context)
            context.scene.frame_set(context.scene.frame_current)
            refresh(context)
        else:
            try:
                with suspended():
                    done = adjust_apply(context, ob)
            except ValueError as e:
                _adjust_end(context)
                self.report({'ERROR'}, str(e))
                return {'CANCELLED'}
            _adjust_end(context)
            context.scene.frame_set(context.scene.frame_current)
            refresh(context)
            msg = "; ".join(done) if done else "nothing was moved on this frame"
            APPLY_MSG[context.scene.name] = ('INFO', "Adjusted: " + msg)
            self.report({'INFO'}, "Adjust by Hand: " + msg)
        _tag_redraw(context)
        return {'FINISHED'}


# ============================================================================
# Check / Fix / Clean
# ============================================================================

def _knee_angle(P, thigh, shin):
    a = P[thigh].tail - P[thigh].head
    b = P[shin].tail - P[shin].head
    if a.length < 1e-9 or b.length < 1e-9:
        return 0.0
    return math.degrees(a.angle(b))


def check_cycle(context, ob):
    scene = context.scene
    p = scene.arantools_cycle
    start, L = loop_range(scene)
    action = _action(ob)
    lines = []
    if action is None:
        return [('ERROR', "No action on the armature.")]
    lines.append(('TIME', f"{action.name}: frames {start}-{start + L - 1}, loops every {L}"))

    period_bad, seam_bad, no_cycles, moving = [], [], [], 0
    for fc in _iter_action_fcurves(action):
        kp = fc.keyframe_points
        if len(kp) < 2:
            continue
        vals = [k.co.y for k in kp]
        span = max(vals) - min(vals)
        if span < 1e-4:
            continue
        moving += 1
        m = mirror_anim._PATH_RE.match(fc.data_path)
        label = f"{m.group(1)} {m.group(2)}[{fc.array_index}]" if m else \
            f"{fc.data_path}[{fc.array_index}]"
        if _has_cycles(fc):
            per = kp[-1].co.x - kp[0].co.x
            ratio = L / per if per > 1e-6 else 0
            if abs(ratio - round(ratio)) > 0.01 or round(ratio) < 1:
                period_bad.append(f"{label}: loops every {per:g}")
            jump = abs(kp[-1].co.y - kp[0].co.y)
            if jump > span * 0.02:
                seam_bad.append(f"{label}: jumps {jump:.3g} at the seam")
        else:
            if abs(fc.evaluate(start) - fc.evaluate(start + L)) > span * 0.02:
                no_cycles.append(label)
    lines.append(('INFO', f"{moving} moving curve(s)."))
    for title, items, icon in (("Loop length is not the loop", period_bad, 'ERROR'),
                               ("Last key differs from first (pop)", seam_bad, 'ERROR'),
                               ("No Cycles and start != end", no_cycles, 'ERROR')):
        if items:
            lines.append((icon, f"{title}: {len(items)}"))
            for it in items[:12]:
                lines.append(('BLANK1', "   " + it))
            if len(items) > 12:
                lines.append(('BLANK1', f"   ... {len(items) - 12} more"))
    if not (period_bad or seam_bad or no_cycles):
        lines.append(('CHECKMARK', "Every moving curve loops cleanly."))

    # --- Feet ---------------------------------------------------------------
    P = ob.pose.bones
    feet = []
    for n in (p.foot_l, p.foot_r):
        if n in P:
            toe = _arp_bone(ob, _ARP_TOE_PIVOT, n)
            th = _arp_bone(ob, _ARP_THIGH, n)
            sh = _arp_bone(ob, _ARP_SHIN, n)
            feet.append((n, toe.name if toe else n, th.name if th else None,
                         sh.name if sh else None))
    if not feet:
        return lines
    fps = scene.render.fps / scene.render.fps_base
    keep = scene.frame_current
    samples = {n: [] for n, *_ in feet}
    legs = {}
    for f in range(start, start + L + 1):
        scene.frame_set(f)
        if f < start + L:
            legs[f] = {n: leg_points(ob, n) for n, *_ in feet}
        for n, toe, th, sh in feet:
            pt = P[toe].head.copy()
            knee = _knee_angle(P, th, sh) if th and sh else None
            samples[n].append((f, pt, knee))
    scene.frame_set(keep)
    _cache_legs(ob, p, start, L, legs)

    fwd = _FORWARD[p.forward]
    speeds = {}
    for n, toe, th, sh in feet:
        s = samples[n]
        ground = min(x[1].z for x in s)
        tol = 0.004 if not th else P[th].length * 0.03
        planted = [i for i, x in enumerate(s) if x[1].z - ground < tol]
        v = []
        for i in planted:
            if i + 1 < len(s) and (i + 1) in planted:
                d = s[i + 1][1] - s[i][1]
                v.append(-d.dot(fwd) * fps)
        side = n
        if planted:
            lines.append(('SNAP_FACE', f"{side}: planted {len(planted)} frame(s) "
                                        f"({_frame_ranges(s[i][0] for i in planted)})"))
        else:
            lines.append(('ERROR', f"{side}: never on the ground"))
        if v:
            mean = sum(v) / len(v)
            speeds[n] = mean
            spread = max(v) - min(v)
            icon = 'CHECKMARK' if spread < max(0.05, abs(mean) * 0.15) else 'ERROR'
            lines.append((icon, f"   ground speed {mean:.2f} m/s, varies {spread:.2f}"))
        knees = [x[2] for x in s if x[2] is not None]
        if knees:
            locked = [s[i][0] for i, x in enumerate(s) if x[2] is not None and x[2] < 3.0]
            snaps = [s[i + 1][0] for i in range(len(s) - 1)
                     if s[i][2] is not None and abs(s[i + 1][2] - s[i][2]) > 25.0]
            if locked:
                lines.append(('ERROR', f"   knee straight on {_frame_ranges(locked)}"))
            if snaps:
                lines.append(('ERROR', f"   knee snaps (>25 deg/frame) on {_frame_ranges(snaps)}"))
            if not locked and not snaps:
                lines.append(('CHECKMARK', f"   knee bends {min(knees):.0f}-{max(knees):.0f} deg, smooth"))
    if len(speeds) == 2:
        a, b = speeds.values()
        if abs(a - b) > max(0.05, abs(a) * 0.1):
            lines.append(('ERROR', f"Feet move at different speeds ({a:.2f} vs {b:.2f} m/s): "
                                   "one will slide in game"))
    return lines


class ARANTOOLS_OT_CycleCheck(Operator):
    """Check the active armature's action as a loop: curves whose loop length
does not match the scene range, seam pops, planted-foot sliding, knees that
lock straight or snap"""
    bl_idname = "arantools.cycle_check"
    bl_label = "Check Cycle"

    @classmethod
    def poll(cls, context):
        return _rig(context) is not None

    def execute(self, context):
        ob = _rig(context)
        lines = check_cycle(context, ob)
        _REPORT[context.scene.name] = lines
        bad = sum(1 for icon, _t in lines if icon == 'ERROR')
        text = "\n".join(t for _i, t in lines)
        context.window_manager.clipboard = text
        self.report({'WARNING' if bad else 'INFO'},
                    f"Check: {bad} problem(s). Full report copied to the clipboard.")
        return {'FINISHED'}


class ARANTOOLS_OT_CycleFix(Operator):
    """Make every moving curve loop over the scene range: add missing Cycles
modifiers, stretch or squash each curve's keys so it repeats exactly once (or
a whole number of times) per loop, and set the last key equal to the first"""
    bl_idname = "arantools.cycle_fix"
    bl_label = "Fix Loop Problems"
    bl_options = {'REGISTER', 'UNDO'}

    selected_only: BoolProperty(name="Selected Bones Only", default=False)

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and _action(ob) is not None

    def execute(self, context):
        ob = _rig(context)
        start, L = loop_range(context.scene)
        sel = {pb.name for pb in (context.selected_pose_bones or [])} if self.selected_only else None
        rescaled, closed, added = fix_loops(_action(ob, write=True), start, L, sel)
        context.view_layer.update()
        self.report({'INFO'}, f"Rescaled {rescaled}, closed {closed} seam(s), "
                              f"added Cycles to {added} curve(s).")
        refresh(context)
        return {'FINISHED'}


class ARANTOOLS_OT_CycleClean(Operator):
    """Delete curves of the active action that never move and sit at the
bone's rest value (keys that do nothing). Curves holding a non-rest pose are
kept"""
    bl_idname = "arantools.cycle_clean"
    bl_label = "Clean Flat Keys"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = _rig(context)
        return ob is not None and _action(ob) is not None

    def execute(self, context):
        ob = _rig(context)
        action = _action(ob, write=True)
        removed = kept = 0
        doomed = []
        for fc in _iter_action_fcurves(action):
            m = mirror_anim._PATH_RE.match(fc.data_path)
            if not m or m.group(2) not in _DEFAULTS:
                continue
            vals = [k.co.y for k in fc.keyframe_points]
            if not vals or max(vals) - min(vals) > 1e-6:
                continue
            rest = _DEFAULTS[m.group(2)][fc.array_index] if fc.array_index < len(_DEFAULTS[m.group(2)]) else None
            # A Cycles modifier changes nothing on a flat curve; noise would.
            busy = any(m.type != 'CYCLES' for m in fc.modifiers)
            if rest is not None and abs(vals[0] - rest) < 1e-5 and not busy:
                doomed.append(fc)
            else:
                kept += 1
        for fc in doomed:
            removed += _remove_fcurve(action, fc)
        context.view_layer.update()
        self.report({'INFO'}, f"Removed {removed} flat curve(s); kept {kept} flat curve(s) "
                              "that hold a non-rest pose.")
        refresh(context)
        return {'FINISHED'}


def _remove_fcurve(action, fc):
    legacy = getattr(action, 'fcurves', None)
    if legacy is not None:
        try:
            legacy.remove(fc)
            return 1
        except Exception:
            pass
    for layer in getattr(action, 'layers', []):
        for strip in getattr(layer, 'strips', []):
            for bag in getattr(strip, 'channelbags', []):
                try:
                    bag.fcurves.remove(fc)
                    return 1
                except Exception:
                    continue
    return 0


# ============================================================================
# UI
# ============================================================================

# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_CycleProps,
    ARANTOOLS_OT_CycleCaptureA,
    ARANTOOLS_OT_CycleKeySwing,
    ARANTOOLS_OT_CycleOffset,
    ARANTOOLS_OT_CycleMirrorHalf,
    ARANTOOLS_OT_CycleFeet,
    ARANTOOLS_OT_CycleCaptureToes,
    ARANTOOLS_OT_CycleShowToes,
    ARANTOOLS_OT_CycleKeyToes,
    ARANTOOLS_OT_CycleSetChain,
    ARANTOOLS_OT_CycleToggleChainBone,
    ARANTOOLS_OT_CycleSelectChain,
    ARANTOOLS_OT_CycleKeyBody,
    ARANTOOLS_OT_CycleResetBase,
    ARANTOOLS_OT_CycleRestore,
    ARANTOOLS_OT_CycleRead,
    ARANTOOLS_OT_CycleStorePoles,
    ARANTOOLS_OT_CycleStoreOriginal,
    ARANTOOLS_OT_CycleCapturePose,
    ARANTOOLS_OT_CycleShowPose,
    ARANTOOLS_OT_CycleBuildPoses,
    ARANTOOLS_OT_CycleAdjust,
    ARANTOOLS_OT_CycleCheck,
    ARANTOOLS_OT_CycleFix,
    ARANTOOLS_OT_CycleClean,
]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_cycle = PointerProperty(type=ARANTOOLS_CycleProps)
    from . import cycle_preview, cycle_panels
    cycle_preview.register()
    cycle_panels.register()


def unregister():
    from . import cycle_preview, cycle_panels
    cycle_panels.unregister()
    cycle_preview.unregister()
    if hasattr(bpy.types.Scene, 'arantools_cycle'):
        del bpy.types.Scene.arantools_cycle
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
