"""Per-tree settings.

The tree panel edits ONE set of scene properties (`scene.arantools_tree_branch`,
`scene.arantools_tree_lod`) and three shared taper curves. To give every
tree its own values without touching the hundreds of places that read
those properties, the scene set is treated as the *editing buffer of one
tree* (its "owner", `scene.arantools_tree_settings_owner`):

- every tree keeps a snapshot of all its settings on the skeleton object
  (`tree["arantools_tree_settings"]`, a JSON string);
- when another tree becomes the one being worked on, the buffer is saved
  to its owner and the new tree's snapshot is loaded into it (`sync`,
  called by the watcher and by every rebuild);
- while a tree is being worked on, its snapshot follows the buffer;
- a new tree starts from the property defaults (`begin_new` / `claim`).

Trees from before this existed have no snapshot: the first time the
add-on sees them they take the scene values of that moment (`_adopt`), so
nothing changes for them.

Panel state (the current tab, which sections are open) and the Clear
Skeleton View display settings are not tree settings and stay shared.
"""

import json

import bpy

from . import tree_branch as _tb

SETTINGS_KEY = "arantools_tree_settings"     # OBJECT prop on the skeleton
TREE_KEY = "arantools_tree"
_VERSION = 1

# Scene properties that are panel state, not settings of a tree.
_SHARED = {"tree_tab", "tree_mode"}
# (skel_view_*: how the skeleton is drawn in Edit Mode, the same for
# every tree.)
_SHARED_PREFIXES = ("ui_", "show_", "skel_view_")

_busy = [False]


def _is_tree(obj):
    return (obj is not None and obj.type == 'MESH'
            and bool(obj.get(TREE_KEY)))


def _is_setting(p):
    name = p.identifier
    return not (name == "rna_type" or p.is_readonly
                or p.type in {'POINTER', 'COLLECTION'}
                or name in _SHARED or name.startswith(_SHARED_PREFIXES))


def _get(group, p):
    v = getattr(group, p.identifier)
    if p.type == 'ENUM' and p.is_enum_flag:
        return sorted(v)
    if getattr(p, "is_array", False):
        return [list(r) if hasattr(r, "__len__") else r for r in v]
    return v


def _group_values(group):
    return {p.identifier: _get(group, p)
            for p in group.bl_rna.properties if _is_setting(p)}


def _apply_group(group, values):
    """Set every setting of `group` to `values` (missing ones go back to
    their default). Only writes what differs, so update callbacks and
    redraws stay quiet when nothing changed."""
    for p in group.bl_rna.properties:
        if not _is_setting(p):
            continue
        name = p.identifier
        if name not in values:
            if group.is_property_set(name):
                group.property_unset(name)
            continue
        want = values[name]
        if _get(group, p) == want:
            continue
        try:
            if p.type == 'ENUM' and p.is_enum_flag:
                want = set(want)
            setattr(group, name, want)
        except (TypeError, ValueError, AttributeError):
            pass        # e.g. an enum item that no longer exists


# ── Taper curves ────────────────────────────────────────────────────────────

_DEFAULT_CURVE = [[0.0, 1.0, 'AUTO'], [1.0, 0.0, 'AUTO']]


def _curve_values():
    out = {}
    for label in _tb._CURVE_LABELS:
        node = _tb.get_taper_curve_node(label)
        if node is not None:
            out[label] = [[p.location[0], p.location[1], p.handle_type]
                          for p in node.mapping.curves[0].points]
    return out


def _apply_curves(values):
    """Missing curves go back to the default profile. The node group is
    only created when there is something non-default to put in it."""
    values = values or {}
    if bpy.data.node_groups.get(_tb.CURVES_NODEGROUP) is None:
        if all(values.get(k, _DEFAULT_CURVE) == _DEFAULT_CURVE
               for k in _tb._CURVE_LABELS):
            return
    _tb._ensure_curves_node_group()
    for label in _tb._CURVE_LABELS:
        node = _tb.get_taper_curve_node(label)
        if node is None:
            continue
        default = ([[0., 0., 'AUTO'], [1., 1., 'AUTO']]
                   if label == _tb.CURVE_LEAF_ANGLE else _DEFAULT_CURVE)
        want = values.get(label) or default
        curve = node.mapping.curves[0]
        have = [[p.location[0], p.location[1], p.handle_type]
                for p in curve.points]
        if have == want:
            continue
        while len(curve.points) > max(2, len(want)):
            curve.points.remove(curve.points[-1])
        while len(curve.points) < len(want):
            curve.points.new(0.5, 0.5)
        for p, (x, y, handle) in zip(curve.points, want):
            p.location = (x, y)
            try:
                p.handle_type = handle
            except TypeError:
                pass
        node.mapping.update()


# ── LODs ────────────────────────────────────────────────────────────────────

def _lod_values(lod):
    out = _group_values(lod)
    out["levels"] = [_group_values(lv) for lv in lod.levels]
    return out


def _apply_lod(lod, values):
    values = dict(values or {})
    levels = values.pop("levels", [])
    _apply_group(lod, values)
    if [_group_values(lv) for lv in lod.levels] == levels:
        return
    while len(lod.levels) > len(levels):
        lod.levels.remove(len(lod.levels) - 1)
    while len(lod.levels) < len(levels):
        lod.levels.add()
    for lv, vals in zip(lod.levels, levels):
        _apply_group(lv, vals)


# ── Snapshots ───────────────────────────────────────────────────────────────

def _snapshot(scene):
    snap = {"version": _VERSION,
            "props": _group_values(scene.arantools_tree_branch),
            "curves": _curve_values()}
    lod = getattr(scene, "arantools_tree_lod", None)
    if lod is not None:
        snap["lod"] = _lod_values(lod)
    return json.dumps(snap, sort_keys=True)


def _store(scene, tree, text=None):
    """Write the scene values onto `tree` (only when they changed)."""
    text = text or _snapshot(scene)
    if tree.get(SETTINGS_KEY) != text:
        tree[SETTINGS_KEY] = text


def _load(scene, tree):
    """Put `tree`'s stored values into the scene. False if it has none."""
    text = tree.get(SETTINGS_KEY)
    if not isinstance(text, str):
        return False
    try:
        snap = json.loads(text)
    except ValueError:
        return False
    values = snap.get("props", {})
    values.setdefault("leaf_final_random_top", values.get("leaf_final_random", 0.0))
    for bound in ("min", "max"):
        old = "leaf_attach_" + bound
        if old in values:
            values.setdefault("leaf_branch_attach_" + bound, values[old])
    _apply_group(scene.arantools_tree_branch, values)
    _apply_curves(snap.get("curves"))
    lod = getattr(scene, "arantools_tree_lod", None)
    if lod is not None:
        _apply_lod(lod, snap.get("lod"))
    return True


def _adopt(scene, text=None):
    """Trees from before per-tree settings: they were all driven by the
    scene values, so those become theirs."""
    for obj in bpy.data.objects:
        if _is_tree(obj) and SETTINGS_KEY not in obj:
            if text is None:
                text = _snapshot(scene)
            obj[SETTINGS_KEY] = text


def _owner(scene):
    owner = getattr(scene, "arantools_tree_settings_owner", None)
    return owner if _is_tree(owner) else None


def has_settings(tree):
    return tree is not None and SETTINGS_KEY in tree


def sync(scene, tree):
    """Make the scene values those of `tree`. Call before anything reads
    the settings for `tree` (the watcher and the rebuilds do).

    Returns True when the panel values changed (another tree's settings
    were loaded)."""
    if _busy[0] or scene is None or not _is_tree(tree):
        return False
    if not hasattr(scene, "arantools_tree_settings_owner"):
        return False
    _busy[0] = True
    try:
        props = scene.arantools_tree_branch
        for bound in ("min", "max"):
            field = "leaf_branch_attach_" + bound
            if not props.is_property_set(field):
                setattr(props, field, getattr(props, "leaf_attach_" + bound))
        if not props.is_property_set("leaf_final_random_top"):
            props.leaf_final_random_top = props.leaf_final_random
        owner = _owner(scene)
        if owner == tree:
            _store(scene, tree)
            return False
        text = _snapshot(scene)
        _adopt(scene, text)
        if owner is not None:
            _store(scene, owner, text)
        loaded = _load(scene, tree)
        scene.arantools_tree_settings_owner = tree
        _store(scene, tree)
        return loaded
    finally:
        _busy[0] = False


def begin_new(scene):
    """A new tree is about to be made: keep the current values on the
    tree they belong to, then put every setting back to its default."""
    if not hasattr(scene, "arantools_tree_settings_owner"):
        return
    _busy[0] = True
    try:
        text = _snapshot(scene)
        _adopt(scene, text)
        owner = _owner(scene)
        if owner is not None:
            _store(scene, owner, text)
        scene.arantools_tree_settings_owner = None
        _apply_group(scene.arantools_tree_branch, {})
        _apply_curves(None)
        lod = getattr(scene, "arantools_tree_lod", None)
        if lod is not None:
            _apply_lod(lod, None)
    finally:
        _busy[0] = False


def claim(scene, tree):
    """The scene values (just reset by begin_new) are `tree`'s."""
    if not hasattr(scene, "arantools_tree_settings_owner"):
        return
    scene.arantools_tree_settings_owner = tree
    _store(scene, tree)


def release_missing(scene):
    """Don't keep a deleted tree alive just because it owns the values."""
    owner = getattr(scene, "arantools_tree_settings_owner", None)
    if owner is not None and not owner.users_scene:
        if _is_tree(owner):
            _store(scene, owner)
        scene.arantools_tree_settings_owner = None


def register():
    bpy.types.Scene.arantools_tree_settings_owner = bpy.props.PointerProperty(
        type=bpy.types.Object, options={'HIDDEN'},
        description="The tree whose settings the Tree panel is showing")


def unregister():
    if hasattr(bpy.types.Scene, "arantools_tree_settings_owner"):
        del bpy.types.Scene.arantools_tree_settings_owner
