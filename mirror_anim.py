"""Mirror animation: copy the keys of the selected pose bones onto their
mirror counterparts (Bone.L -> Bone.R, _l -> _r, Left -> Right ...).

Keys, handles and interpolation are copied 1:1 (nothing is resampled). The
mirror uses the same convention as Blender's "Paste Flipped Pose" (X mirror,
for bones created with Symmetrize): location X, and rotation Y/Z (Euler or
quaternion) are negated."""

import re

import bpy
from bpy.types import Operator
from bpy.props import BoolProperty

from .animation import _iter_action_fcurves, _find_action_fcurve

_PATH_RE = re.compile(r'^pose\.bones\["(.+?)"\]\.(\w+)$')

# prop -> set of array indices whose values get negated
_FLIP = {
    'location': {0},
    'rotation_quaternion': {2, 3},
    'rotation_euler': {1, 2},
    'rotation_axis_angle': {2, 3},
    'scale': set(),
}


def _mirror_name(name):
    flipped = bpy.utils.flip_name(name)
    return flipped if flipped != name else None


def _target_fcurve(ob, action, bone_name, prop, index):
    path = f'pose.bones["{bone_name}"].{prop}'
    fc = _find_action_fcurve(action, path, index)
    if fc is not None:
        return fc
    pb = ob.pose.bones[bone_name]
    try:
        pb.keyframe_insert(prop, index=index, frame=bpy.context.scene.frame_current)
    except Exception:
        return None
    return _find_action_fcurve(action, path, index)


def _copy_curve(src, dst, flip):
    s = -1.0 if flip else 1.0
    for kp in reversed(list(dst.keyframe_points)):
        dst.keyframe_points.remove(kp, fast=True)
    pts = src.keyframe_points
    dst.keyframe_points.add(len(pts))
    for d, k in zip(dst.keyframe_points, pts):
        d.co = (k.co[0], k.co[1] * s)
        d.interpolation = k.interpolation
        d.easing = k.easing
        d.handle_left_type = k.handle_left_type
        d.handle_right_type = k.handle_right_type
        d.handle_left = (k.handle_left[0], k.handle_left[1] * s)
        d.handle_right = (k.handle_right[0], k.handle_right[1] * s)
        d.type = k.type
    dst.extrapolation = src.extrapolation
    dst.update()


class ARANTOOLS_OT_MirrorAnim(Operator):
    """Copy the animation of the selected bones onto their mirror bones
(.L/.R, _l/_r, Left/Right). Keys and handles are copied, not resampled"""
    bl_idname = "arantools.mirror_anim"
    bl_label = "Mirror Animation"
    bl_options = {'REGISTER', 'UNDO'}

    flip: BoolProperty(
        name="Mirror Values",
        description="Negate location X and rotation Y/Z (symmetrized rigs). "
                    "Disable for a plain copy to the other side",
        default=True)

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (context.mode == 'POSE' and ob is not None and ob.type == 'ARMATURE'
                and ob.animation_data is not None and ob.animation_data.action is not None)

    def execute(self, context):
        ob = context.active_object
        action = ob.animation_data.action
        sel = {pb.name for pb in (context.selected_pose_bones or [])}
        if not sel:
            self.report({'WARNING'}, "Select the bones to mirror.")
            return {'CANCELLED'}

        todo = []
        for fc in _iter_action_fcurves(action):
            m = _PATH_RE.match(fc.data_path)
            if not m or m.group(1) not in sel or m.group(2) not in _FLIP:
                continue
            todo.append((fc, m.group(1), m.group(2)))

        bones_done, skipped = set(), set()
        for fc, bname, prop in todo:
            mname = _mirror_name(bname)
            if mname is None or mname not in ob.pose.bones:
                skipped.add(bname)
                continue
            if mname in sel:
                # Both sides selected: the other side would be overwritten
                # with data that is itself being overwritten.
                skipped.add(bname)
                continue
            dst = _target_fcurve(ob, action, mname, prop, fc.array_index)
            if dst is None:
                skipped.add(bname)
                continue
            _copy_curve(fc, dst, self.flip and fc.array_index in _FLIP[prop])
            bones_done.add(mname)

        if not bones_done:
            self.report({'WARNING'}, "No mirror bones found (or both sides selected).")
            return {'CANCELLED'}
        msg = f"Mirrored onto {len(bones_done)} bone(s)."
        if skipped:
            msg += f" Skipped: {', '.join(sorted(skipped))}"
        self.report({'INFO'}, msg)
        context.view_layer.update()
        return {'FINISHED'}


# ============================================================================
# Mirror Action (Animation Organization right-click): a mirrored copy of a
# whole action. Bone curves go to the other side (same flip convention as
# above), the action name's side words flip (Turn_Left_30 -> Turn_Right_30).
# The copy remembers its source so Remirror can rebuild it after the source
# was edited.
# ============================================================================

MIRROR_SOURCE_KEY = "arantools_mirror_source"   # on the mirror: source action
MIRROR_SIG_KEY = "arantools_mirror_sig"         # source signature when mirrored

_ANY_BONE_RE = re.compile(r'^pose\.bones\["(.+?)"\](.*)$')
_NAME_PIECES = re.compile(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+|[^A-Za-z\d]+')
_SIDE_SWAP = {"left": "right", "right": "left", "l": "r", "r": "l"}
_DURATION_RE = re.compile(r'(_\d+)$')


def _match_case(word, like):
    if like.isupper():
        return word.upper()
    if like[:1].isupper():
        return word.capitalize()
    return word


def mirror_action_name(name):
    """Turn_Left_30 -> Turn_Right_30, Walk_L -> Walk_R, TurnLeft -> TurnRight.
    A name without a side word gets '_Mirror' before its '_NNN' suffix."""
    pieces = _NAME_PIECES.findall(name)
    if "".join(pieces) == name:
        out, changed = [], False
        for p in pieces:
            swap = _SIDE_SWAP.get(p.lower())
            if swap is not None:
                out.append(_match_case(swap, p))
                changed = True
            else:
                out.append(p)
        if changed:
            return "".join(out)
    m = _DURATION_RE.search(name)
    if m:
        return name[:m.start()] + "_Mirror" + m.group(1)
    return name + "_Mirror"


def _flip_bone(name, bones):
    flipped = bpy.utils.flip_name(name)
    if flipped == name:
        return name
    if bones is not None and flipped not in bones:
        return name
    return flipped


def action_signature(action):
    """Cheap fingerprint of an action's keys (paths, keys, handles)."""
    import zlib
    from array import array
    crc = 0
    curves = sorted(_iter_action_fcurves(action),
                    key=lambda f: (f.data_path, f.array_index))
    for fc in curves:
        crc = zlib.crc32(f"{fc.data_path}[{fc.array_index}]".encode(), crc)
        n = len(fc.keyframe_points)
        for attr in ("co", "handle_left", "handle_right"):
            buf = array('f', [0.0]) * (2 * n)
            fc.keyframe_points.foreach_get(attr, buf)
            crc = zlib.crc32(buf.tobytes(), crc)
        ipo = array('i', [0]) * n
        fc.keyframe_points.foreach_get("interpolation", ipo)
        crc = zlib.crc32(ipo.tobytes(), crc)
    return f"{crc:08x}"


def mirror_source(action):
    src = action.get(MIRROR_SOURCE_KEY)
    return src if isinstance(src, bpy.types.Action) else None


# Staleness is checked while the list draws: cache per action for a second.
_stale_cache = {}


def mirror_is_stale(action):
    import time
    src = mirror_source(action)
    if src is None:
        return False
    now = time.monotonic()
    key = action.name_full
    hit = _stale_cache.get(key)
    if hit is not None and now - hit[0] < 1.0:
        return hit[1]
    stale = action.get(MIRROR_SIG_KEY) != action_signature(src)
    _stale_cache[key] = (now, stale)
    return stale


def _build_mirror(src, arm):
    """New action: src with every bone moved to its mirror bone and the
    transform values flipped. Keys and handles are kept, not resampled."""
    bones = set(arm.data.bones.keys()) if arm is not None else None
    new = src.copy()
    for k in [k for k in new.keys() if k.startswith("arantools_")]:
        del new[k]
    new.use_fake_user = True

    renames, groups = [], set()
    for fc in _iter_action_fcurves(new):
        m = _ANY_BONE_RE.match(fc.data_path)
        if not m:
            continue   # object-level curves stay as they are
        bname, rest = m.group(1), m.group(2)
        prop = rest[1:] if rest.startswith(".") else None
        if prop in _FLIP and fc.array_index in _FLIP[prop]:
            for k in fc.keyframe_points:
                k.co[1] = -k.co[1]
                k.handle_left[1] = -k.handle_left[1]
                k.handle_right[1] = -k.handle_right[1]
        target = _flip_bone(bname, bones)
        if target != bname:
            renames.append((fc, f'pose.bones["{target}"]{rest}'))
        if fc.group is not None:
            groups.add(fc.group)
    # Two passes so .l <-> .r swaps never meet a name already taken.
    for i, (fc, _path) in enumerate(renames):
        fc.data_path = f"\x01mirror{i}"
    for fc, path in renames:
        fc.data_path = path
    groups = list(groups)
    targets = [_flip_bone(g.name, bones) for g in groups]
    for i, g in enumerate(groups):
        g.name = f"\x01mirror{i}"
    for g, t in zip(groups, targets):
        g.name = t
    for fc in _iter_action_fcurves(new):
        fc.update()
    new[MIRROR_SOURCE_KEY] = src
    new[MIRROR_SIG_KEY] = action_signature(src)
    return new


def mirror_into(src, target_name, arm):
    """Build the mirror of `src` and give it `target_name`, replacing (and
    remapping every user of) an action already called that."""
    new = _build_mirror(src, arm)
    old = bpy.data.actions.get(target_name)
    if old is not None and mirror_source(src) == old:
        # Mirroring a mirror back onto its own source: src becomes the
        # original, so it stops pointing at what it replaces.
        for k in (MIRROR_SOURCE_KEY, MIRROR_SIG_KEY):
            if k in src.keys():
                del src[k]
    if old is not None and old != src:
        old.user_remap(new)
        bpy.data.actions.remove(old)
    new.name = target_name
    _stale_cache.pop(target_name, None)
    return new


def _list_action(context):
    """The action whose row was right-clicked in the action list."""
    ui_list = getattr(context, "ui_list", None)
    if ui_list is not None and getattr(ui_list, "bl_idname", "") != "ARANTOOLS_UL_AnimOrg_Actions":
        return None
    # Set per row by ARANTOOLS_UL_AnimOrg_Actions.draw_item.
    act = getattr(context, "arantools_list_action", None)
    if isinstance(act, bpy.types.Action):
        return act
    ptr = getattr(context, "button_pointer", None)
    if isinstance(ptr, bpy.types.Action):
        return ptr
    op = getattr(context, "button_operator", None)
    name = getattr(op, "action_name", "") if op is not None else ""
    if name:
        return bpy.data.actions.get(name)
    # Right-click on the row itself (the action_index button): the active row.
    props = getattr(context.scene, "arantools_anim_org", None)
    if ptr is not None and ptr == props and props is not None:
        if 0 <= props.action_index < len(bpy.data.actions):
            return bpy.data.actions[props.action_index]
    return None


def _show_mirror(context, action):
    from .animation import _assign_action, _parse_duration, _apply_duration_to_timeline
    props = context.scene.arantools_anim_org
    arm = props.armature
    if arm is None:
        return
    _assign_action(arm, action)
    d = _parse_duration(action.name)
    if d is not None:
        _apply_duration_to_timeline(context.scene, d)
    idx = bpy.data.actions.find(action.name)
    if idx >= 0:
        props.action_index = idx


class ARANTOOLS_OT_AnimOrg_MirrorAction(Operator):
    """Make a mirrored copy of this action: left and right bones swap, the
    pose is flipped, and the name's side flips (Turn_Left -> Turn_Right).
    The copy remembers this action, so it can be remirrored after edits"""
    bl_idname = "arantools.animorg_mirror_action"
    bl_label = "Mirror"
    bl_options = {'REGISTER', 'UNDO'}

    action_name: bpy.props.StringProperty()

    def _names(self):
        src = bpy.data.actions.get(self.action_name)
        return src, (mirror_action_name(src.name) if src else "")

    def invoke(self, context, event):
        src, target = self._names()
        if src is None:
            return self.execute(context)
        old = bpy.data.actions.get(target)
        if old is not None and mirror_source(old) != src:
            return context.window_manager.invoke_props_dialog(
                self, title=f"Replace '{target}'?", confirm_text="Replace")
        return self.execute(context)

    def draw(self, context):
        src, target = self._names()
        self.layout.label(text=f"'{target}' already exists.", icon='ERROR')
        self.layout.label(text=f"It will be replaced by the mirror of '{src.name}'.")

    def execute(self, context):
        src, target = self._names()
        if src is None:
            self.report({'ERROR'}, f"Action '{self.action_name}' not found.")
            return {'CANCELLED'}
        arm = context.scene.arantools_anim_org.armature
        new = mirror_into(src, target, arm)
        _show_mirror(context, new)
        self.report({'INFO'}, f"Mirrored '{src.name}' -> '{new.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_AnimOrg_Remirror(Operator):
    """Rebuild this mirrored action from its source, so the source's edits
    show up here. Edits made on this mirror itself are replaced"""
    bl_idname = "arantools.animorg_remirror_action"
    bl_label = "Remirror"
    bl_options = {'REGISTER', 'UNDO'}

    action_name: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, properties):
        a = bpy.data.actions.get(properties.action_name)
        src = mirror_source(a) if a else None
        if src is None:
            return cls.__doc__
        state = "has changed since" if mirror_is_stale(a) else "is unchanged since"
        return (f"Rebuild from '{src.name}' ({state} the last mirror). "
                "Edits made on this mirror itself are replaced")

    def execute(self, context):
        a = bpy.data.actions.get(self.action_name)
        src = mirror_source(a) if a else None
        if src is None:
            self.report({'ERROR'}, "This action has no mirror source.")
            return {'CANCELLED'}
        arm = context.scene.arantools_anim_org.armature
        was_shown = (arm is not None and arm.animation_data is not None
                     and arm.animation_data.action == a)
        new = mirror_into(src, a.name, arm)
        if was_shown:
            _show_mirror(context, new)
        self.report({'INFO'}, f"Remirrored '{new.name}' from '{src.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_AnimOrg_UnlinkMirror(Operator):
    """Forget which action this mirror was made from (it becomes a normal action)"""
    bl_idname = "arantools.animorg_unlink_mirror"
    bl_label = "Unlink Mirror Source"
    bl_options = {'REGISTER', 'UNDO'}

    action_name: bpy.props.StringProperty()

    def execute(self, context):
        a = bpy.data.actions.get(self.action_name)
        if a is None:
            return {'CANCELLED'}
        for k in (MIRROR_SOURCE_KEY, MIRROR_SIG_KEY):
            if k in a.keys():
                del a[k]
        _stale_cache.pop(a.name_full, None)
        return {'FINISHED'}


def _draw_list_context_menu(self, context):
    action = _list_action(context)
    if action is None:
        return
    layout = self.layout
    layout.separator()
    op = layout.operator(ARANTOOLS_OT_AnimOrg_MirrorAction.bl_idname,
                         text=f"Mirror  →  {mirror_action_name(action.name)}",
                         icon='MOD_MIRROR')
    op.action_name = action.name
    src = mirror_source(action)
    if src is not None:
        stale = mirror_is_stale(action)
        op = layout.operator(ARANTOOLS_OT_AnimOrg_Remirror.bl_idname,
                             text=f"Remirror from {src.name}"
                                  + ("  (changed)" if stale else ""),
                             icon='FILE_REFRESH')
        op.action_name = action.name
        op = layout.operator(ARANTOOLS_OT_AnimOrg_UnlinkMirror.bl_idname,
                             text="Unlink Mirror Source", icon='UNLINKED')
        op.action_name = action.name


def draw_mirror_status(row, action):
    """Action-list row: a refresh button when the source changed since the
    mirror was made, a mirror icon when it is up to date."""
    if mirror_source(action) is None:
        return
    if mirror_is_stale(action):
        sub = row.row(align=True)
        sub.alert = True
        op = sub.operator(ARANTOOLS_OT_AnimOrg_Remirror.bl_idname, text="",
                          icon='FILE_REFRESH')
        op.action_name = action.name
    else:
        row.label(text="", icon='MOD_MIRROR')


_MENU_NS_KEY = "arantools_mirror_list_menu"


def _menu_unregister():
    menu = getattr(bpy.types, "UI_MT_list_item_context_menu", None)
    old = bpy.app.driver_namespace.get(_MENU_NS_KEY)
    if menu is not None and old is not None:
        try:
            menu.remove(old)
        except Exception:
            pass
    bpy.app.driver_namespace[_MENU_NS_KEY] = None


def _menu_register():
    _menu_unregister()
    menu = getattr(bpy.types, "UI_MT_list_item_context_menu", None)
    if menu is not None:
        menu.append(_draw_list_context_menu)
        bpy.app.driver_namespace[_MENU_NS_KEY] = _draw_list_context_menu


classes = [
    ARANTOOLS_OT_MirrorAnim,
    ARANTOOLS_OT_AnimOrg_MirrorAction,
    ARANTOOLS_OT_AnimOrg_Remirror,
    ARANTOOLS_OT_AnimOrg_UnlinkMirror,
]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    _menu_register()


def unregister():
    _menu_unregister()
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
