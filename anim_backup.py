"""Hidden "before" backups for animation tools that rewrite an action.

A tool with tag T (e.g. "physics", "cartoon"):
  * first run: keeps <name>_before_T (fake user) and links it from the
    action (arantools_T_backup); the backup is tagged arantools_T_is_backup
    and remembers the scene frame range.
  * rebuild ("Start From Original"): the working action is replaced by a fresh
    copy of the backup, the frame range is put back.
  * Restore Original: same, the tool's version is kept as <name>_T (tagged
    arantools_T_is_version).
Animation Organization hides every action tagged arantools_*_is_backup /
arantools_*_is_version (animation.is_cycle_extra); the Unreal export skips the
suffixes (aran_engine._WORKING_ACTION).

Edits (tools that mark what they write, mark_written): an action that is the
original itself - after Restore Original or Set as Original - and got more
keys since is still the original: the next press starts from it (it becomes
the backup), nothing is thrown away. Keys edited on a tool's result are not
used by a rebuild; edited(...) tells, so the panel can say so.

Tools chain: a backup is a copy of the action, so it carries the other tools'
links (cartoonize a physics result -> Restore of the physics pass still
works; re-running the physics pass from its original drops the cartoon, and
the next Cartoonize keeps the new physics result as its original).
"""

import hashlib

import bpy
import numpy as np

from .animation import _assign_action, _iter_action_fcurves

# Settings kept on each action (PointerProperty names on bpy.types.Action):
# when a tool swaps the action for a copy of its backup (rebuild, Restore),
# the new action takes the settings the artist was using, not the stale ones
# the backup was made with. Modules add their names at register.
CARRY = []


def copy_settings(src, dst):
    """Copy every plain setting of src's CARRY groups onto dst's."""
    for attr in CARRY:
        a, b = getattr(src, attr, None), getattr(dst, attr, None)
        if a is None or b is None:
            continue
        for p in a.bl_rna.properties:
            if p.identifier == "rna_type" or p.is_readonly or p.type in {
                    "POINTER", "COLLECTION"}:
                continue
            try:
                setattr(b, p.identifier, getattr(a, p.identifier))
            except (AttributeError, TypeError, ValueError):
                pass


def _k(tag):
    return dict(backup=f"arantools_{tag}_backup",
                is_backup=f"arantools_{tag}_is_backup",
                is_version=f"arantools_{tag}_is_version",
                range=f"arantools_{tag}_frame_range",
                timemap=f"arantools_{tag}_timemap",   # original -> this action's frames
                written=f"arantools_{tag}_written",   # see mark_written
                shift=f"arantools_{tag}_end_shift")   # old Physics Pass files


def action_of(ob):
    ad = ob.animation_data if ob is not None else None
    return ad.action if ad else None


def is_backup(action, tag):
    return bool(action is not None and action.get(_k(tag)['is_backup']))


def backup_of(action, tag):
    b = action.get(_k(tag)['backup']) if action is not None else None
    return b if isinstance(b, bpy.types.Action) else None


def keys_hash(action):
    """The keys of an action as one hash."""
    h = hashlib.blake2b(digest_size=16)
    buf = np.empty(0, np.float32)
    for fc in _iter_action_fcurves(action):
        kp = fc.keyframe_points
        n = len(kp)
        h.update(f"{fc.data_path}[{fc.array_index}]{n}{fc.extrapolation}"
                 f"{len(fc.modifiers)}{fc.mute}".encode())
        if not n:
            continue
        if len(buf) != n * 2:
            buf = np.empty(n * 2, np.float32)
        for attr in ('co', 'handle_left', 'handle_right'):
            kp.foreach_get(attr, buf)
            h.update(buf.tobytes())
    return h.hexdigest()


def mark_written(action, tag, original=False):
    """Remember what the tool left on `action`: its result (the keys' hash)
    or, original=True, the original itself (Restore, Set as Original)."""
    if action is not None:
        action[_k(tag)['written']] = "" if original else keys_hash(action)


def edit_state(action, tag, ah=None, bh=None):
    """'OWN': the action is the original itself with keys edited since - the
    tool starts from it. 'RESULT': keys edited on the tool's result (a
    rebuild from the original would not use them). None: neither, or not
    known (nothing marked). ah / bh: the action's / backup's keys_hash when
    the caller has them."""
    b = backup_of(action, tag)
    mark = action.get(_k(tag)['written']) if action is not None else None
    if b is None or mark is None:
        return None
    ah = keys_hash(action) if ah is None else ah
    bh = keys_hash(b) if bh is None else bh
    if ah == bh:
        return None
    if mark == "":
        return 'OWN'
    return None if ah == mark else 'RESULT'


def make_backup(context, action, tag):
    """Keep <name>_before_<tag> of `action` (once)."""
    k = _k(tag)
    if not any(True for _ in _iter_action_fcurves(action)):
        return None
    b = action.copy()
    b.name = action.name + f"_before_{tag}"
    b.use_fake_user = True
    for key in (k['backup'], k['shift'], k['is_version'], k['timemap']):
        if key in b.keys():
            del b[key]
    b[k['is_backup']] = True
    sc = context.scene
    b[k['range']] = (sc.frame_start, sc.frame_end)
    action[k['backup']] = b
    return b


def from_backup(context, ob, action, tag, keep_as=None):
    """Replace `action` (on `ob`) by a fresh copy of its backup and put the
    clip's frame range back. The old action is kept as `keep_as` (tagged as
    the tool's version) or removed when nothing else uses it."""
    k = _k(tag)
    b = backup_of(action, tag)
    name = action.name
    sc = context.scene
    rng = b.get(k['range'])
    if rng is not None:
        sc.frame_start, sc.frame_end = int(rng[0]), int(rng[1])
    else:
        sc.frame_end -= int(action.get(k['shift'], 0))
        b[k['range']] = (sc.frame_start, sc.frame_end)
    new = b.copy()
    for key in (k['is_backup'], k['range']):
        if key in new.keys():
            del new[key]
    new[k['backup']] = b
    new.use_fake_user = True
    copy_settings(action, new)
    action.name = keep_as or (name + f"_{tag}_old")
    new.name = name
    _assign_action(ob, new)
    if keep_as:
        action.use_fake_user = True
        action[k['is_version']] = True
        if k['backup'] in action.keys():
            del action[k['backup']]
    elif action.users - int(action.use_fake_user) <= 0:
        bpy.data.actions.remove(action)
    else:                                  # still used elsewhere (NLA ...)
        action[k['is_version']] = True
    context.view_layer.update()
    return new


def restore(context, ob, tag):
    """Restore Original: the tool's version is kept as <name>_<tag>."""
    action = action_of(ob)
    name = action.name
    old = bpy.data.actions.get(f"{name}_{tag}")
    if old is not None and old.get(_k(tag)['is_version']) and old.users <= 1:
        bpy.data.actions.remove(old)
    from_backup(context, ob, action, tag, keep_as=f"{name}_{tag}")
    return name


def set_original(context, ob, tag):
    """The animation as it is now becomes the original: the old backup is
    dropped and a new one kept (with the current frame range)."""
    k = _k(tag)
    action = action_of(ob)
    old = backup_of(action, tag)
    for key in (k['backup'], k['timemap']):     # its own frames are original now
        if key in action.keys():
            del action[key]
    if old is not None and old is not action:
        # other hidden versions may still link it: those links just clear
        bpy.data.actions.remove(old)
    b = make_backup(context, action, tag)
    if _k(tag)['written'] in action.keys():
        mark_written(action, tag, original=True)
    return b


def prepare(context, ob, tag, from_original):
    """Before a tool writes: keep the backup the first time, or rebuild from
    it. Returns the action to work on."""
    action = action_of(ob)
    if backup_of(action, tag) is None:
        make_backup(context, action, tag)
        return action
    if from_original:
        if edit_state(action, tag) == 'OWN':
            # the original itself, edited since: that is the original now
            set_original(context, ob, tag)
            return action
        return from_backup(context, ob, action, tag)
    return action
