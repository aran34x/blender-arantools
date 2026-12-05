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

Tools chain: a backup is a copy of the action, so it carries the other tools'
links (cartoonize a physics result -> Restore of the physics pass still
works; re-running the physics pass from its original drops the cartoon, and
the next Cartoonize keeps the new physics result as its original).
"""

import bpy

from .animation import _assign_action, _iter_action_fcurves


def _k(tag):
    return dict(backup=f"arantools_{tag}_backup",
                is_backup=f"arantools_{tag}_is_backup",
                is_version=f"arantools_{tag}_is_version",
                range=f"arantools_{tag}_frame_range",
                shift=f"arantools_{tag}_end_shift")   # old Physics Pass files


def action_of(ob):
    ad = ob.animation_data if ob is not None else None
    return ad.action if ad else None


def is_backup(action, tag):
    return bool(action is not None and action.get(_k(tag)['is_backup']))


def backup_of(action, tag):
    b = action.get(_k(tag)['backup']) if action is not None else None
    return b if isinstance(b, bpy.types.Action) else None


def make_backup(context, action, tag):
    """Keep <name>_before_<tag> of `action` (once)."""
    k = _k(tag)
    if not any(True for _ in _iter_action_fcurves(action)):
        return None
    b = action.copy()
    b.name = action.name + f"_before_{tag}"
    b.use_fake_user = True
    for key in (k['backup'], k['shift'], k['is_version']):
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


def prepare(context, ob, tag, from_original):
    """Before a tool writes: keep the backup the first time, or rebuild from
    it. Returns the action to work on."""
    action = action_of(ob)
    if backup_of(action, tag) is None:
        make_backup(context, action, tag)
        return action
    if from_original:
        return from_backup(context, ob, action, tag)
    return action
