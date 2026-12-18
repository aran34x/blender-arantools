"""
Tree Object — the one-click front end for the tree pipeline.

Three objects make a tree:

  Skeleton  the artist's vertex+edge stick figure. Tagged
            obj["arantools_tree"] = True. Holds the root vertex and the
            baked skeleton attributes (tree_branch.bake_skeleton).
  Wood      "<Skeleton>_Wood", a real mesh written by tree_wood_gen
            (welded junctions + full UV / color encoding). Child of the
            skeleton (follows its transform). Linked both ways:
            skeleton.arantools_tree_wood  ↔  wood["arantools_wood_of"].
  Leaves    the artist's own leaf mesh (their generator lives on it).
            skeleton.arantools_tree_leaves. Gets the Leaves UV geonode
            LAST in its stack with Trunk = the Wood object.

**Make Tree** (on a skeleton) picks the root (stored, or nearest the
object origin), bakes, creates/updates the Wood and hooks the leaves. Old
setups' Tubes / UV / Blend modifiers on the skeleton are removed.

Live updates: a timer watches the active tree (skeleton, wood, or a leaf
mesh pointing at it) in Object Mode and regenerates when Trunk Radius,
Branch Start, the wood settings, the taper curves, the root or the
skeleton change.
"""

import time

import bmesh
import bpy
import numpy as np
from bpy.types import Operator

from . import tree_branch as _tb
from . import tree_tubes_geonode as _tubes
from . import tree_blend_geonode as _blend
from . import tree_uv_geonode as _uv
from . import tree_wood_gen as _gen
from . import tree_leaves_gen as _lg
from . import tree_sculpt as _sculpt
from . import tree_normals_gen as _ngen
from . import tree_settings as _ts
from . import tree_skeleton_view as _skv
from . import tree_autumn as _autumn
from . import tree_leaf_cards as _lc
from . import tree_rescale as _rs
from . import tree_move as _mv
from . import tree_tiers as _tiers

active_obj = _tb.active_obj


TREE_KEY = "arantools_tree"              # OBJECT prop on the skeleton
WOOD_OF_KEY = "arantools_wood_of"        # OBJECT prop on the wood → skeleton
ROOT_AUTO_KEY = "arantools_root_auto"    # MESH prop: root was auto-picked
GROUP_VER_KEY = "arantools_ver"          # node-group custom prop

# Bump when a node-group builder change must reach existing files.
GROUP_VERSIONS = {
    _uv.GEONODE_LEAVES_NAME: 1,
}

_OLD_SKELETON_GROUPS = (_tubes.GEONODE_NAME, _blend.GEONODE_BLEND_NAME,
                        _uv.GEONODE_NAME)


# ============================================================================
# Helpers (read-only ones are safe to call from draw)
# ============================================================================

def is_tree(obj):
    return (obj is not None and obj.type == 'MESH'
            and bool(obj.get(TREE_KEY, False)))


def is_skeleton_mesh(mesh):
    """A skeleton is vertices + edges with no faces."""
    return len(mesh.polygons) == 0 and len(mesh.edges) > 0


def in_scene(obj):
    """True if obj still exists AND is in the current view layer. A
    deleted object can linger in bpy.data (our pointer keeps a user) while
    no longer being in the scene — treat that as gone."""
    if obj is None:
        return False
    try:
        vl = bpy.context.view_layer
        return vl is not None and vl.objects.get(obj.name) == obj
    except ReferenceError:
        return False


def wood_of(tree):
    w = tree.arantools_tree_wood
    return w if in_scene(w) else None


def leaves_obj_of(tree):
    lv = tree.arantools_tree_leaves
    return lv if in_scene(lv) else None


def volume_shown(tree):
    """Leaf volume visible (as wire)? Read from the object itself."""
    return _visible(tree.arantools_tree_leaf_volume)


def volume_of(tree):
    v = tree.arantools_tree_leaf_volume
    return v if in_scene(v) else None


GUIDES_OF_KEY = "arantools_guides_of"     # on the Direction Guides object


def guides_of(tree):
    g = getattr(tree, "arantools_tree_leaf_guides", None)
    return g if in_scene(g) else None


NORMALS_OF_KEY = "arantools_normals_of"   # on the Normals Mesh


def normals_mesh_of(tree):
    m = getattr(tree, "arantools_tree_normals_mesh", None)
    return m if in_scene(m) and m.type == 'MESH' else None


def _guides_sig(tree, g):
    """Hash input for the guide curves (live edit included)."""
    if g is None:
        return None
    if g.type == 'CURVE':
        pts = []
        for sp in g.data.splines:
            if sp.type == 'BEZIER':
                for p in sp.bezier_points:
                    pts += (*p.co, *p.handle_left, *p.handle_right)
            else:
                for p in sp.points:
                    pts += tuple(p.co)
            pts.append(-1e9)
        geo = tuple(pts)
    elif g.type == 'CURVES':
        n = len(g.data.points)
        co = [0.0] * (n * 3)
        if n:
            g.data.attributes["position"].data.foreach_get("vector", co)
        off = [0] * (len(g.data.curves) + 1)
        g.data.curve_offset_data.foreach_get("value", off)
        geo = (tuple(co), tuple(off))
    elif g.type == 'MESH':
        co = [0.0] * (len(g.data.vertices) * 3)
        g.data.vertices.foreach_get("co", co)
        ed = [0] * (len(g.data.edges) * 2)
        g.data.edges.foreach_get("vertices", ed)
        geo = (tuple(co), tuple(ed))
    else:
        geo = None
    rel = tree.matrix_world.inverted() @ g.matrix_world
    return (g.name, geo, tuple(tuple(r) for r in rel), len(g.modifiers))


def _drop_stale(obj):
    """Delete an object the artist removed from the scene (only if it's in
    no scene at all), so a fresh one can take its name."""
    if obj is None:
        return
    try:
        if not obj.users_scene:
            mesh = obj.data if obj.type == 'MESH' else None
            bpy.data.objects.remove(obj)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
    except ReferenceError:
        pass


def find_group_mod(obj, group_name):
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None \
                and m.node_group.name == group_name:
            return m
    return None


def input_identifier(mod, socket_name):
    ng = mod.node_group if mod else None
    if ng is None:
        return None
    for item in ng.interface.items_tree:
        if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                and item.name == socket_name):
            return item.identifier
    return None


def _input_slot(mod, socket_name):
    """(owner, rna_path) for a modifier group input, or (None, None).
    Blender 5.x: mod.properties.inputs.<Socket_N>.value; older versions:
    ID property mod["Socket_N"]."""
    ident = input_identifier(mod, socket_name)
    if ident is None:
        return None, None
    props = getattr(mod, "properties", None)
    inputs = getattr(props, "inputs", None) if props is not None else None
    if inputs is not None:
        slot = getattr(inputs, ident, None)
        if slot is not None and hasattr(slot, "value"):
            return slot, "value"
        return None, None
    try:
        if ident in mod.keys():
            return mod, f'["{ident}"]'
    except TypeError:
        pass
    return None, None


def get_mod_input(mod, socket_name):
    owner, path = _input_slot(mod, socket_name)
    if owner is None:
        return None
    if path == "value":
        return owner.value
    return owner.get(path[2:-2])


def set_mod_input(mod, socket_name, value):
    owner, path = _input_slot(mod, socket_name)
    if owner is None:
        return False
    if path == "value":
        owner.value = value
    else:
        owner[path[2:-2]] = value
    return True


def draw_mod_input(layout, mod, socket_name, text=None):
    owner, path = _input_slot(mod, socket_name)
    if owner is None:
        return
    layout.prop(owner, path, text=text or socket_name)


def tree_of(obj):
    """The skeleton (tree) for a skeleton, its wood, or a leaf mesh."""
    if obj is None:
        return None
    if is_tree(obj):
        return obj
    for key in (WOOD_OF_KEY, _lg.VOLUME_OF_KEY, _lg.LEAVES_OF_KEY,
                GUIDES_OF_KEY, LEAFDEBUG_OF_KEY, WOODVIEW_OF_KEY,
                NORMALS_OF_KEY, _sculpt.SCULPT_OF_KEY):
        sk = obj.get(key)
        if is_tree(sk):
            return sk
    sk = _lc.tree_of_card(obj)          # a leaf Card Shape of a tree
    if sk is not None:
        return sk
    m = find_group_mod(obj, _uv.GEONODE_LEAVES_NAME) \
        if obj.type == 'MESH' else None
    if m is not None:
        trunk = get_mod_input(m, "Trunk")
        if is_tree(trunk):
            return trunk
        if trunk is not None:
            sk = trunk.get(WOOD_OF_KEY)
            if is_tree(sk):
                return sk
    return None


def auto_root_index(mesh):
    """Vertex nearest the object origin among verts that have edges."""
    used = set()
    for e in mesh.edges:
        used.update(e.vertices)
    best, best_key = None, None
    for v in mesh.vertices:
        if v.index not in used:
            continue
        key = (round(v.co.length, 6), v.co.z)
        if best_key is None or key < best_key:
            best, best_key = v.index, key
    return best


def _ensure_group(group_name, ensure_fn):
    want = GROUP_VERSIONS.get(group_name, 1)
    ng = bpy.data.node_groups.get(group_name)
    if ng is None:
        ng = ensure_fn()
    elif int(ng.get(GROUP_VER_KEY, 1)) < want:
        ng = ensure_fn(rebuild=True)
    ng[GROUP_VER_KEY] = want
    return ng


def _strip_old_modifiers(tree):
    """Remove the old geonode wood stack from the skeleton."""
    n = 0
    for g in _OLD_SKELETON_GROUPS:
        m = find_group_mod(tree, g)
        while m is not None:
            tree.modifiers.remove(m)
            n += 1
            m = find_group_mod(tree, g)
    return n


def ensure_wood(tree):
    wood = tree.arantools_tree_wood
    if in_scene(wood):
        return wood
    _drop_stale(wood)
    name = f"{tree.name}_Wood"
    mesh = bpy.data.meshes.new(name)
    wood = bpy.data.objects.new(name, mesh)
    for c in tree.users_collection:
        c.objects.link(wood)
    wood.parent = tree
    wood.matrix_parent_inverse.identity()
    wood[WOOD_OF_KEY] = tree
    wood[_gen.WOOD_FLAG] = True
    tree.arantools_tree_wood = wood
    return wood


def hook_leaves(tree, leaves):
    """Leaves UV modifier LAST on the leaves object (after the artist's
    generator), Trunk = the tree's Wood."""
    ng = _ensure_group(_uv.GEONODE_LEAVES_NAME,
                       _uv._ensure_leaves_geonode_group)
    m = find_group_mod(leaves, ng.name)
    if m is None:
        m = leaves.modifiers.new(name="Tree Leaves UV", type='NODES')
        m.node_group = ng
    idx = leaves.modifiers.find(m.name)
    last = len(leaves.modifiers) - 1
    if idx != last:
        leaves.modifiers.move(idx, last)
    target = wood_of(tree) or tree
    if get_mod_input(m, "Trunk") != target:
        set_mod_input(m, "Trunk", target)
    leaves.update_tag()
    return m


def _resolve_root(mesh):
    root = _tb.get_root_vert_index(mesh)
    note = ""
    moved = _tb.moved_root_index(mesh)
    if moved is not None:
        # Vertices were deleted: the root's index shifted with them.
        _tb.set_root_vert_index(mesh, moved)
        root = moved
    if root is not None and not (0 <= root < len(mesh.vertices)):
        note = f" Stored root #{root} no longer exists; picked a new one."
        root = None
    if root is None:
        root = auto_root_index(mesh)
        if root is None:
            return None, "Couldn't find a root vertex."
        _tb.set_root_vert_index(mesh, root)
        mesh[ROOT_AUTO_KEY] = True
        if not note:
            note = f" Root picked automatically: vertex #{root}."
    return root, note


def ensure_leaves_obj(tree):
    """The generated "<Tree>_Leaves" card object (parented to the tree)."""
    lv = tree.arantools_tree_leaves
    if in_scene(lv) and lv.get(_lg.LEAVES_OF_KEY) == tree:
        return lv
    if lv is not None and not in_scene(lv):
        _drop_stale(lv)
    name = f"{tree.name}_Leaves"
    mesh = bpy.data.meshes.new(name)
    lv = bpy.data.objects.new(name, mesh)
    for c in tree.users_collection:
        c.objects.link(lv)
    lv.parent = tree
    lv.matrix_parent_inverse.identity()
    lv[_lg.LEAVES_OF_KEY] = tree
    tree["_arantools_skip_leaves_update"] = True
    try:
        tree.arantools_tree_leaves = lv
    finally:
        del tree["_arantools_skip_leaves_update"]
    return lv


def plan_leaves(tree, props, root, depsgraph=None, twigs_from=None,
                twigs_only=False, **over):
    """(result dict, LeafSettings) for the tree's leaf volume, or
    (None, None) without one. Deterministic (seeded). twigs_from: see
    tree_leaves_gen.plan()."""
    vol = volume_of(tree)
    if vol is None:
        return None, None
    dg = depsgraph or bpy.context.evaluated_depsgraph_get()
    cfg = _lg.LeafSettings(props, **over)
    if not twigs_only and cfg.random_profile == 'CURVE':
        ng = _tb._ensure_curves_node_group()
        mapping = ng.nodes[_tb.CURVE_LEAF_ANGLE].mapping
        mapping.initialize()
        cfg.random_curve = np.clip(
            [mapping.evaluate(mapping.curves[0], float(x))
             for x in np.linspace(0, 1, 257)], 0., 1.)
    if cfg.direction_mode == 'PINE' or cfg.twig_direction_mode == 'PINE':
        trunk = next((b for b in _tb.build_branches(tree.data, root)
                      if b["depth"] == 0), None)
        ids = trunk["vert_indices"] if trunk else [root]
        cfg.pine_trunk = np.array([tuple(tree.data.vertices[i].co) for i in ids])
    tgt = getattr(tree, "arantools_tree_leaf_target", None)
    if tgt is not None and in_scene(tgt):
        cfg.target = tuple(tree.matrix_world.inverted()
                           @ tgt.matrix_world.translation)
    # Twigs never start on a root.
    segs = _gen.skeleton_segments(tree, root, props.wood_thickness, roots=False)
    rad = tree.data.attributes.get("radius")
    trunk_r = (rad.data[root].value * props.wood_thickness
               if rad is not None and root < len(rad.data) else 1.0)
    if not twigs_only and cfg.on_branches:
        cfg.branch_paths = _outer_branch_paths(
            tree, root, props.wood_thickness, props.leaf_branch_levels)
    if not twigs_only:
        cfg.card_templates = _lc.templates(tree)
    if tree.arantools_leaf_card_mesh:
        cfg.from_base = True
    return _lg.plan(tree, vol, segs, trunk_r, cfg, dg,
                    guides=guides_of(tree),
                    normals_obj=normals_mesh_of(tree),
                    twigs_from=twigs_from, twigs_only=twigs_only), cfg


def _outer_branch_paths(tree, root, thickness, levels):
    """Leaves on Branches: (branch id, [(Vector, radius)]) paths of the outermost
    skeleton branches (no children = level 1, their parents = 2, ...)."""
    try:
        sk = _gen.read_skeleton(tree, root)
    except Exception:
        return []
    br = sk["branches"]
    co, rad = sk["co"], sk["radius"]
    by_id = {b["id"]: b for b in br}
    # Roots never get leaves.
    roots = _gen.root_branch_ids(sk, root)
    # Knob stubs are not branches: they neither hold leaves nor stop
    # their parent from being outermost.
    kids = {}
    for b in br:
        if b["id"] not in roots and not b.get("is_knob"):
            kids.setdefault(b["parent_id"], []).append(b["id"])
    pick = {b["id"] for b in br if not kids.get(b["id"])
            and b["parent_id"] >= 0 and b["id"] not in roots
            and not b.get("cut") and not b.get("is_knob")}
    ring = set(pick)
    for _l in range(1, max(1, int(levels))):
        ring = {by_id[i]["parent_id"] for i in ring
                if by_id[i]["parent_id"] > 0
                and by_id[i]["parent_id"] not in roots}   # never the trunk
        pick |= ring
    out = []
    for i in sorted(pick):
        b = by_id[i]
        idx = list(b["vert_indices"])
        if b["entry_vert_idx"] >= 0:
            idx.insert(0, b["entry_vert_idx"])
        out.append((i, [(co[v].copy(), rad[v] * thickness) for v in idx]))
    return out


class _EditProxy:
    """Stands in for a skeleton in Edit Mode: its mesh data can't be
    written there, so the bake runs on a copy of the (synced) mesh while
    everything else (matrix, links, custom props) comes from the tree."""
    def __init__(self, tree, mesh):
        object.__setattr__(self, "_tree", tree)
        object.__setattr__(self, "data", mesh)

    def __getattr__(self, name):
        return getattr(self._tree, name)

    def get(self, *a):
        return self._tree.get(*a)


_plan_stash = {}   # skeleton session_uid → (signature, plan of that build)
_twig_stash = {}   # skeleton session_uid → (wood signature, twig paths)


def rebuild_tree(tree, props, preview=False, sig=None, defer_cards=False):
    """Bake the skeleton, regenerate the Wood and (with a leaf volume) the
    leaf cards + twigs. Returns (message or None, note).

    preview=True skips the slow boolean union of Connect Meshes (the
    tubes just overlap at the junctions): used by the live watcher while
    the artist is still dragging, the full build follows once they stop.
    In Edit Mode it reads the live edit mesh.

    sig: the watcher's signature of what is being built. The plan (bake,
    leaf plan, generated wood arrays) is kept under it, and a later call
    with the SAME signature reuses it: the full build that follows a
    preview only has to do the union. Without sig (Make Tree, Recalculate,
    LODs) everything is always computed afresh."""
    # The scene settings are one tree's at a time: make them this one's.
    if sig is None or props.id_data.arantools_tree_settings_owner != tree:
        _ts.sync(props.id_data, tree)
    tmp = None
    src = tree
    if tree.mode == 'EDIT':
        tree.update_from_editmode()
        tmp = tree.data.copy()
        src = _EditProxy(tree, tmp)
    try:
        return _rebuild(tree, src, props, preview, sig, defer_cards)
    finally:
        if tmp is not None:
            bpy.data.meshes.remove(tmp)


def _rebuild(tree, src, props, preview, sig=None, defer_cards=False):
    root, note = _resolve_root(src.data)
    if root is None:
        return None, note
    key = tree.session_uid
    plan = _plan_stash.get(key) if sig is not None else None
    if plan is not None and plan[0] == sig and tree.mode != 'EDIT':
        msg, res, lcfg, g = plan[1]
        if not defer_cards and res is not None and res.get("cards") is None:
            targets = res.get("twig_targets")
            res, lcfg = plan_leaves(src, props, root, twigs_from=res.get("twig_paths"))
            if res is not None and targets is not None:
                res["twig_targets"] = targets
            _plan_stash[key] = (sig, (msg, res, lcfg, g))
    else:
        msg = _tb.bake_skeleton(src, props, root)
        res, lcfg = plan_leaves(src, props, root, twigs_only=defer_cards)
        g = _gen.generate(src, root, _gen.GenSettings(props),
                          twigs=res["twigs"] if res else None)
        _plan_stash.clear()          # (one tree's arrays are plenty)
        if sig is not None and tree.mode != 'EDIT':
            _plan_stash[key] = (sig, (msg, res, lcfg, g))
    twigs = res["twigs"] if res else None
    # The twigs of this build, for card-only changes (rebuild_leaves_only).
    _twig_stash.pop(key, None)
    if res is not None and sig is not None:
        if props.tree_tab == 'TWIGS' and props.show_twig_points and "twig_targets" in res:
            _skv.twig_points_key = (key, sig[0])
            _skv.twig_points = res["twig_targets"]
        if len(_twig_stash) > 8:
            _twig_stash.clear()
        _twig_stash[key] = (sig[0], res.get("twig_paths"))
    wood = ensure_wood(tree)
    # (a copy of the dict: the stashed plan keeps its own Connect setting)
    g = dict(g, connect=False) if preview else g
    _gen.write_mesh(wood.data, g)
    wood.data["arantools_knob_branches"] = sorted(g.get("knob_all", ()))
    if not preview:
        # After a sculpt bake the Wood keeps the sculpt's shape.
        _sculpt.conform_wood(tree, props, wood)
    wood.update_tag()
    sync_wood_visibility(tree)
    if defer_cards:
        # Leave the existing canopy visible during a wood drag. The timer
        # completes the cards from the same twig paths as soon as it settles.
        return msg, note
    vol = volume_of(tree)
    if vol is not None:
        lv = ensure_leaves_obj(tree)
        _write_leaf_outputs(tree, lv, res, lcfg)
        lv["arantools_clumps"] = res["n_clumps"]
        lv["arantools_cards"] = res["n_cards"]
        lv["arantools_twigs"] = len(twigs)
        lv["arantools_leaf_size"] = res["size"]
        hook_leaves(tree, lv)
        vol[_lg.VOLUME_OF_KEY] = tree
        # The volume stays visible as a wireframe so it can be edited while
        # the cards update live; it never renders.
        vol.hide_render = True
        vol.display_type = 'WIRE'
        msg += (f" {res['n_clumps']} clumps, {res['n_cards']} cards, "
                f"{len(twigs)} twigs.")
    elif leaves_obj_of(tree) is not None:
        hook_leaves(tree, leaves_obj_of(tree))
    if vol is None:
        _remove_debug_obj(tree)
    apply_materials(tree)
    try:
        ensure_tree_collection(tree)
    except Exception as e:          # never let housekeeping stop a build
        print("arantools tree: collection skipped:", e)
    return msg, note


# ── One collection per tree; renaming the tree renames its parts ──────

TREE_COLL_KEY = "arantools_tree_collection"
TREE_NAME_KEY = "arantools_tree_name"
# part getter → name suffix (generated parts only are renamed)
_PART_SUFFIX = (("_Wood", lambda t: wood_of(t)),
                ("_Leaves", lambda t: _generated_leaves(t)),
                ("_WoodView", lambda t: _woodview_of(t)),
                ("_LeafDebug", lambda t: _debug_obj_of(t)),
                ("_LeafGuides", lambda t: _generated(t, guides_of(t),
                                                     GUIDES_OF_KEY)),
                ("_NormalsMesh", lambda t: _generated(t, normals_mesh_of(t),
                                                      NORMALS_OF_KEY)),
                ("_Sculpt", lambda t: _sculpt.sculpt_of(t)))


def _generated(tree, obj, key):
    return obj if obj is not None and obj.get(key) == tree else None


def _generated_leaves(tree):
    return _generated(tree, leaves_obj_of(tree), _lg.LEAVES_OF_KEY)


def tree_parts(tree):
    """Every object that belongs to the tree (skeleton first)."""
    out = [tree]
    for _suf, get in _PART_SUFFIX:
        try:
            o = get(tree)
        except Exception:
            o = None
        if o is not None and o not in out:
            out.append(o)
    for o in (leaves_obj_of(tree), volume_of(tree), guides_of(tree),
              normals_mesh_of(tree)):
        if o is not None and o not in out:
            out.append(o)
    return out


def tree_collection(tree):
    c = tree.get(TREE_COLL_KEY)
    return c if isinstance(c, bpy.types.Collection) and \
        bpy.data.collections.get(c.name) == c else None


def _layer_collection(view_layer, coll):
    """The view layer's entry for `coll` (None when it isn't in it)."""
    stack = [view_layer.layer_collection]
    while stack:
        lc = stack.pop()
        if lc.collection == coll:
            return lc
        stack.extend(lc.children)
    return None


def tree_hidden(context, tree):
    """The whole tree is hidden: its collection's eye is off (or the
    collection is excluded). Read from the view layer, nothing stored."""
    coll = tree_collection(tree)
    lc = _layer_collection(context.view_layer, coll) if coll else None
    if lc is None:
        return False
    return lc.hide_viewport or lc.exclude or coll.hide_viewport


def set_tree_hidden(context, tree, hide):
    """Hide / show the whole tree through its collection, so every part
    keeps its own eye state for when the tree is shown again. Returns a
    warning text or None."""
    coll = tree_collection(tree)
    if coll is None:
        try:
            coll = ensure_tree_collection(tree, context.scene)
        except Exception as e:
            return f"Couldn't group '{tree.name}' in a collection: {e}"
    lc = _layer_collection(context.view_layer, coll)
    if lc is None:
        return f"'{tree.name}' isn't in this view layer"
    if hide:
        parts = set(tree_parts(tree)) | set(coll.all_objects)
        vl = context.view_layer
        for o in parts:
            try:
                o.select_set(False)
            except RuntimeError:
                pass
        if vl.objects.active in parts:
            vl.objects.active = None     # the panel stays on the tree list
        lc.hide_viewport = True
    else:
        if lc.exclude:
            lc.exclude = False
            lc = _layer_collection(context.view_layer, coll) or lc
        lc.hide_viewport = False
        coll.hide_viewport = False
    return None


def ensure_tree_collection(tree, scene=None):
    """Put the tree's parts in its own collection (made under the
    collection the skeleton was in) and nothing else."""
    scene = scene or bpy.context.scene
    coll = tree_collection(tree)
    if coll is None:
        parent = next((c for c in tree.users_collection
                       if c != scene.collection and c.get(TREE_COLL_KEY)
                       is None), scene.collection)
        coll = bpy.data.collections.new(tree.name)
        coll[TREE_COLL_KEY + "_of"] = tree
        parent.children.link(coll)
        tree[TREE_COLL_KEY] = coll
    if tree.get(TREE_NAME_KEY) is None:
        tree[TREE_NAME_KEY] = tree.name
    for o in tree_parts(tree):
        if coll in o.users_collection and len(o.users_collection) == 1:
            continue
        try:
            hid = o.hide_get()          # relinking makes a new base
        except RuntimeError:
            hid = None
        if coll not in o.users_collection:
            coll.objects.link(o)
        for c in list(o.users_collection):
            if c != coll:
                c.objects.unlink(o)
        if hid is not None:
            try:
                o.hide_set(hid)
            except RuntimeError:
                pass
    lods = bpy.data.collections.get(f"{tree.name}_LODs")
    if lods is not None and lods.name not in coll.children:
        for c in bpy.data.collections:
            if lods.name in c.children:
                c.children.unlink(lods)
        if lods.name in scene.collection.children:
            scene.collection.children.unlink(lods)
        coll.children.link(lods)
    return coll


def sync_tree_names(scene):
    """A renamed skeleton renames its collection and generated parts."""
    for tree in scene.objects:
        if not is_tree(tree):
            continue
        old = tree.get(TREE_NAME_KEY)
        if old == tree.name:
            continue
        tree[TREE_NAME_KEY] = tree.name
        if old is None:
            continue
        coll = tree_collection(tree)
        if coll is not None and coll.name != tree.name:
            coll.name = tree.name
        for suf, get in _PART_SUFFIX:
            try:
                o = get(tree)
            except Exception:
                o = None
            if o is not None and o.name.startswith(old):
                o.name = tree.name + suf
                if o.type == 'MESH' and o.data.users == 1:
                    o.data.name = o.name
        lods = bpy.data.collections.get(f"{old}_LODs")
        if lods is not None:
            lods.name = f"{tree.name}_LODs"
            for o in lods.all_objects:
                if o.name.startswith(old + "_LOD"):
                    o.name = tree.name + o.name[len(old):]


LEAFDEBUG_OF_KEY = "arantools_leafdebug_of"


def _debug_obj_of(tree):
    for o in tree.children:
        if o.get(LEAFDEBUG_OF_KEY) == tree:
            return o
    return None


def _remove_debug_obj(tree):
    o = _debug_obj_of(tree)
    if o is not None:
        me = o.data
        bpy.data.objects.remove(o)
        if me.users == 0:
            bpy.data.meshes.remove(me)


# ── Part visibility (the eye row at the top of the Tree panel) ──────────
#
# The truth is always the OBJECTS' own viewport visibility, never a stored
# flag: undo, file reload, H / Alt+H and the outliner eyes can't get out of
# step with the buttons.
#
# Trunk and twigs are one mesh (the Wood). To show only one of them the
# Wood is hidden and `<Tree>_WoodView` shows that part: an object sharing
# the Wood's mesh data, child of the Wood, with a modifier deleting the
# other part's faces (FACE bool `is_twig`). The Wood itself is never
# touched, so the leaves' sampling, the validator, LODs and exports see
# the whole mesh. (A viewport-only modifier on the Wood would be simpler
# but the leaves' Object Info, Validate and any viewport-evaluated export
# would then read a wood with a part missing.)

WOODVIEW_OF_KEY = "arantools_woodview_of"
WOODVIEW_PART_KEY = "arantools_woodview_part"     # 'TRUNK' / 'TWIGS'
WOODVIEW_GROUP = "AranTools_WoodPartView"
WOODVIEW_MOD = "Part View"


def _visible(obj):
    """Really visible in this view layer's viewport."""
    try:
        return obj is not None and in_scene(obj) and obj.visible_get()
    except (RuntimeError, ReferenceError):
        return False


def _set_shown(obj, show):
    """Show / hide in the viewport. False when it could not be done (not
    in this view layer, or its collection is hidden)."""
    try:
        if show and obj.hide_viewport:
            obj.hide_viewport = False
        if obj.hide_get() == show:
            obj.hide_set(not show)
    except (RuntimeError, ReferenceError):
        return False
    return _visible(obj) == show


def _woodviews(tree):
    return [o for o in bpy.data.objects
            if o.get(WOODVIEW_OF_KEY) == tree]


def _woodview_of(tree):
    return next((o for o in _woodviews(tree) if in_scene(o)), None)


def _remove_woodviews(tree):
    for o in _woodviews(tree):
        bpy.data.objects.remove(o)


def _woodview_group():
    """Keeps the faces whose is_twig equals Keep Twigs."""
    ng = bpy.data.node_groups.get(WOODVIEW_GROUP)
    if ng is not None:
        return ng
    ng, gi, go = _gen._group_io(WOODVIEW_GROUP)
    ng.interface.new_socket("Keep Twigs", in_out='INPUT',
                            socket_type='NodeSocketBool')
    na = ng.nodes.new('GeometryNodeInputNamedAttribute')
    na.data_type = 'BOOLEAN'
    na.inputs["Name"].default_value = _gen.IS_TWIG_ATTR
    xor = ng.nodes.new('FunctionNodeBooleanMath')
    xor.operation = 'XOR'
    dele = ng.nodes.new('GeometryNodeDeleteGeometry')
    dele.domain = 'FACE'
    lk = ng.links.new
    lk(na.outputs["Attribute"], xor.inputs[0])
    lk(gi.outputs["Keep Twigs"], xor.inputs[1])
    lk(gi.outputs["Geometry"], dele.inputs["Geometry"])
    lk(xor.outputs[0], dele.inputs["Selection"])
    lk(dele.outputs["Geometry"], go.inputs["Geometry"])
    return ng


def wood_state(tree):
    """(trunk shown, twigs shown), read from the objects."""
    wood = wood_of(tree)
    if wood is None:
        return False, False
    if _visible(wood):
        return True, True
    view = _woodview_of(tree)
    if not _visible(view):
        return False, False
    twigs = view.get(WOODVIEW_PART_KEY) == 'TWIGS'
    return not twigs, twigs


def wood_shown_obj(tree):
    """The object that shows the wood right now: the Wood, its one-part
    view, or None when trunk and twigs are both hidden."""
    wood = wood_of(tree)
    if _visible(wood):
        return wood
    view = _woodview_of(tree)
    return view if _visible(view) else None


def _wood_busy(tree):
    """The Wood or its view is in Edit / Sculpt… Mode: hands off."""
    objs = [tree.arantools_tree_wood] + _woodviews(tree)
    return any(o is not None and o.mode != 'OBJECT' for o in objs)


def _ensure_woodview(tree, wood, part):
    """The one-part view of the Wood, made or repaired. Writes only what
    differs, so calling it every watcher tick costs nothing."""
    views = _woodviews(tree)
    view = next((o for o in views if in_scene(o)), None)
    for o in views:
        if o is not view:
            bpy.data.objects.remove(o)
    changed = False
    if view is None:
        view = bpy.data.objects.new(f"{tree.name}_WoodView", wood.data)
        for c in wood.users_collection:
            c.objects.link(view)
        view[WOODVIEW_OF_KEY] = tree
        changed = True
    if view.data != wood.data:
        view.data = wood.data
        changed = True
    if view.parent != wood:
        view.parent = wood
        view.matrix_parent_inverse.identity()
        changed = True
    for attr, val in (("hide_render", True), ("hide_select", False),
                      ("display_type", wood.display_type)):
        if getattr(view, attr) != val:
            setattr(view, attr, val)
            changed = True
    if view.get(WOODVIEW_PART_KEY) != part:
        view[WOODVIEW_PART_KEY] = part
        changed = True
    mod = view.modifiers.get(WOODVIEW_MOD)
    if mod is None or mod.type != 'NODES':
        mod = view.modifiers.new(WOODVIEW_MOD, 'NODES')
        changed = True
    if mod.node_group is None or mod.node_group.name != WOODVIEW_GROUP:
        mod.node_group = _woodview_group()
        changed = True
    if not mod.show_viewport:
        mod.show_viewport = True
        changed = True
    keep = part == 'TWIGS'
    if bool(get_mod_input(mod, "Keep Twigs")) != keep:
        set_mod_input(mod, "Keep Twigs", keep)
        changed = True
    if changed:
        view.update_tag()
    return view, changed


def set_wood_state(tree, trunk, twigs):
    """Show trunk / twigs independently. Both: the Wood, no view. One: the
    Wood hidden, its view shows that part. Neither: the Wood hidden, no
    view. True when the viewport now shows exactly that."""
    wood = wood_of(tree)
    if wood is None:
        _remove_woodviews(tree)
        return False
    if trunk == twigs:
        ok = _set_shown(wood, trunk)
        if ok or not trunk:
            _remove_woodviews(tree)
        return ok
    view, _ch = _ensure_woodview(tree, wood, 'TWIGS' if twigs else 'TRUNK')
    ok = _set_shown(view, True)
    if ok:
        _set_shown(wood, False)
    else:
        _remove_woodviews(tree)     # can't be shown here: no leftovers
    return ok


def sync_wood_visibility(tree):
    """Bring the Wood and its view back in line with what is on screen
    (after a rebuild, undo, file load, Alt+H, a deleted view…). Reads the
    state from the objects and re-applies it. True if anything changed."""
    views = _woodviews(tree)
    if not views or _wood_busy(tree):
        return False
    wood = wood_of(tree)
    vl = bpy.context.view_layer
    act = vl.objects.active if vl is not None else None
    lost = act is not None and act in views
    if wood is not None and not _visible(wood):
        # One part on screen, or the view is hidden too (H, a hidden
        # collection): keep it, in good repair, with the part it shows.
        view = _woodview_of(tree)
        part = view.get(WOODVIEW_PART_KEY) if view is not None else None
        if part in ('TRUNK', 'TWIGS'):
            return _ensure_woodview(tree, wood, part)[1]
    # The whole Wood is on screen (or gone): the view has no job left.
    sel = lost and act.select_get()
    _remove_woodviews(tree)
    if lost:
        pick = wood if _visible(wood) else None
        if pick is not None:
            if sel:
                pick.select_set(True)
            vl.objects.active = pick
        else:
            keep_selection(bpy.context, tree)
    return True


def apply_wood_visibility(tree):
    """Old name, kept for callers: re-sync the Wood and its view."""
    sync_wood_visibility(tree)


def tree_part_objects(tree):
    """Every object of the tree an artist can select, best first."""
    return [wood_of(tree), _woodview_of(tree), tree, leaves_obj_of(tree),
            volume_of(tree)]


def _activate_tree(context, tree):
    """Make the tree active without touching the selection: the skeleton,
    or a visible part of it when the skeleton is hidden."""
    pick = next((o for o in [tree] + tree_part_objects(tree)
                 if _visible(o) and not o.hide_select), tree)
    context.view_layer.objects.active = pick


def _select_only(context, obj):
    global _last_active
    for o in list(context.selected_objects):
        try:
            o.select_set(False)
        except RuntimeError:
            pass
    vl = context.view_layer
    if obj is not None:
        try:
            obj.select_set(True)
        except RuntimeError:
            pass
        vl.objects.active = obj
        _last_active = obj.session_uid      # no tab jump for our own pick


def keep_selection(context, tree, prefer=None):
    """After a part was hidden (or removed): if the active object is gone
    from view, make a visible, selectable part of the same tree active and
    selected, so the artist never ends up with a hidden active object.
    Nothing visible at all: the (hidden) skeleton stays active, so the
    panel still shows this tree (see `active_obj`)."""
    global _last_active
    vl = context.view_layer
    act = vl.objects.active
    if act is not None and act.mode != 'OBJECT':
        return
    if prefer is None and act is not None and tree_of(act) == tree \
            and _visible(act):
        # Shown again after everything was hidden: it is active but not
        # selected, and with nothing selected the panel is the tree list.
        if not act.select_get():
            try:
                act.select_set(True)
            except RuntimeError:
                pass
        return
    cands = [prefer] + tree_part_objects(tree)
    pick = next((o for o in cands
                 if o is not None and _visible(o) and not o.hide_select),
                None)
    if pick is not None:
        _select_only(context, pick)
        return
    _select_only(context, None)
    vl.objects.active = tree
    _last_active = tree.session_uid


def part_shown(tree, part):
    """Viewport visibility of a tree part (the top Show row)."""
    if part == 'SKELETON':
        return _visible(tree)
    if part == 'LEAVES':
        return _visible(leaves_obj_of(tree))
    if part == 'VOLUME':
        return _visible(volume_of(tree))
    if part == 'NORMALS':
        return _visible(normals_mesh_of(tree))
    trunk, twigs = wood_state(tree)
    return trunk if part == 'TRUNK' else twigs


def toggle_part(context, tree, part):
    """Flip one eye. Returns a warning for the artist, or None."""
    show = not part_shown(tree, part)
    if part in ('TRUNK', 'TWIGS'):
        if wood_of(tree) is None:
            return "Recalculate the tree first"
        if _wood_busy(tree):
            return "Leave Edit Mode on the wood first"
        trunk, twigs = wood_state(tree)
        if part == 'TRUNK':
            trunk = show
        else:
            twigs = show
        ok = set_wood_state(tree, trunk, twigs)
    else:
        obj = {'SKELETON': tree, 'LEAVES': leaves_obj_of(tree),
               'VOLUME': volume_of(tree),
               'NORMALS': normals_mesh_of(tree)}[part]
        if obj is None:
            return {'VOLUME': "Pick a leaf volume first",
                    'NORMALS': "This tree has no Normals Mesh"}.get(
                        part, "This tree has no leaves")
        if not show and obj.mode != 'OBJECT':
            return "Leave Edit Mode first"
        if _DEBUG_HID_KEY in obj.keys():
            del obj[_DEBUG_HID_KEY]      # the artist's eye wins
        if part in ('VOLUME', 'NORMALS') and show:
            obj.display_type = 'WIRE'
        ok = _set_shown(obj, show)
    keep_selection(context, tree)
    if not ok:
        return ("Can't show it here: its collection is hidden or not in "
                "this view layer" if show else "Couldn't hide that part")
    return None


_DEBUG_HID_KEY = "_arantools_debug_hid"


def leaf_debug_visibility(tree, mode):
    """Helper Spheres view: hide the leaves (remembered on them); any other
    view: show them again if a debug view hid them. Leaves the artist hid
    with the eye stay hidden."""
    lv = leaves_obj_of(tree)
    if lv is None:
        return
    if mode == 'SPHERES':
        if _visible(lv) and _set_shown(lv, False):
            lv[_DEBUG_HID_KEY] = True
            keep_selection(bpy.context, tree)
    elif lv.get(_DEBUG_HID_KEY):
        del lv[_DEBUG_HID_KEY]
        _set_shown(lv, True)


def _leaf_preview_material(source):
    """Keep the original material intact on reference meshes."""
    if source and source.node_tree and any(
            n.type == 'VERTEX_COLOR' and n.layer_name == 'LeafColor'
            and n.outputs['Color'].is_linked for n in source.node_tree.nodes):
        return source
    for existing in bpy.data.materials:
        if source is not None and existing.get("aran_leaf_source") == source:
            return existing
        if source is None and existing.get("aran_leaf_default"):
            return existing
    if source is None:
        mat = bpy.data.materials.new("Aran Leaf Preview")
        mat["aran_leaf_default"] = True
    else:
        mat = source.copy()
        mat.name = source.name + " - Tree Tint"
        mat["aran_leaf_source"] = source
    if not mat.node_tree:
        mat.use_nodes = True
    nt = mat.node_tree
    shaders = [n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED']
    if not shaders:
        bpy.data.materials.remove(mat)
        return source
    for shader in shaders:
        base = shader.inputs['Base Color']
        original = base.links[0].from_socket if base.is_linked else None
        def node(kind, x, y, label):
            n = nt.nodes.new(kind)
            n.parent = shader.parent
            n.location = (shader.location.x + x, shader.location.y + y)
            n.label = label
            return n
        attr = node('ShaderNodeVertexColor', -660, 420, "Tree Leaf Color")
        attr.layer_name = 'LeafColor'
        # Use the old shader's brightness for detail, without its hue.
        # The alpha channel controls tint strength, never leaf opacity.
        light = node('ShaderNodeRGBToBW', -660, 180, "Leaf detail")
        shade = node('ShaderNodeMath', -465, 180, "Preserve shading")
        shade.operation = 'ADD'
        shade.inputs[1].default_value = 0.5
        tint = node('ShaderNodeMixRGB', -270, 420, "Tint × detail")
        tint.blend_type = 'MULTIPLY'
        tint.inputs[0].default_value = 1.0
        mix = node('ShaderNodeMixRGB', -75, 265, "Leaf Tint Strength")
        for socket in (light.inputs[0], mix.inputs[1]):
            if original:
                nt.links.new(original, socket)
            else:
                socket.default_value = base.default_value
        nt.links.new(light.outputs[0], shade.inputs[0])
        nt.links.new(attr.outputs['Color'], tint.inputs[1])
        nt.links.new(shade.outputs[0], tint.inputs[2])
        nt.links.new(attr.outputs['Alpha'], mix.inputs[0])
        nt.links.new(tint.outputs[0], mix.inputs[2])
        nt.links.new(mix.outputs[0], base)
    return mat


def _sync_leaf_slot(tree, lv):
    source = tree.arantools_leaf_card_mesh
    faces = (_lc.face_materials(source)
             if source and tree.arantools_use_card_material else ())
    mat = tree.arantools_mat_leaves
    me = lv.data
    if any(faces):
        # A direct template repeats its faces in source polygon order.
        # The active material slot is only a UI selection.
        fallback = mat or next(m for m in faces if m)
        if tree.arantools_autumn and tree.arantools_leaf_tint:
            tinted = {m: _leaf_preview_material(m or fallback) for m in set(faces)}
            faces = [tinted[m] for m in faces]
        used = list(dict.fromkeys(m or fallback for m in faces))
        if list(me.materials) != used:
            me.materials.clear()
            for slot in used:
                me.materials.append(slot)
        if len(used) > 1 and len(me.polygons) and len(me.polygons) % len(faces) == 0:
            indices = np.array([used.index(m or fallback) for m in faces], dtype=np.int32)
            me.polygons.foreach_set("material_index", np.tile(indices, len(me.polygons) // len(faces)))
            me.update()
        lv["aran_using_card_material"] = True
        return True
    if mat and list(me.materials) != [mat]:
        me.materials.clear()
        me.materials.append(mat)
    if lv.get("aran_using_card_material"):
        if not mat:
            me.materials.clear()
        del lv["aran_using_card_material"]
    return False


def _leaf_color_update(tree, context=None):
    """Refresh the shader attribute without rebuilding wood or cards."""
    lv = _generated_leaves(tree)
    if lv is None:
        return
    me = lv.data
    attr = me.color_attributes.get("LeafColor")
    if attr is None:
        attr = me.color_attributes.new(name="LeafColor", type='FLOAT_COLOR',
                                       domain='POINT')
    rgba = np.empty((len(attr.data), 4), dtype=np.float32)
    rgba[:, :3] = tree.arantools_leaf_color
    using_card = _sync_leaf_slot(tree, lv)
    autumn = tree.arantools_autumn
    rgba[:, 3] = 0.0 if using_card and not autumn else tree.arantools_leaf_tint
    if autumn:
        _autumn.paint(tree, me, rgba)
        attr = me.color_attributes["LeafColor"]
    elif me.get("aran_autumn_uv"):
        _autumn.clear(me)
        attr = me.color_attributes["LeafColor"]
    attr.data.foreach_set("color", rgba.ravel())
    _autumn.write_branch_uv(tree, me)
    attr = me.color_attributes["LeafColor"]
    _autumn.export_settings(tree, lv)
    me.update()
    if not (autumn or tree.is_property_set("arantools_leaf_color") or
            tree.is_property_set("arantools_leaf_tint")):
        return
    strength = 0.0 if using_card else tree.arantools_leaf_tint
    if strength:
        source = tree.arantools_mat_leaves or lv.active_material
        preview = _leaf_preview_material(source)
        if preview != tree.arantools_mat_leaves:
            tree.arantools_mat_leaves = preview
    # Solid shading with Color set to Object uses the display color.
    if "aran_original_display" not in lv:
        lv["aran_original_display"] = list(lv.color)
    old = lv["aran_original_display"]
    lv.color = (*(a + (b - a) * strength for a, b in
                  zip(old, tree.arantools_leaf_color)), old[3])
    lv.update_tag()


def _restore_leaf_previews(scene):
    """Repair saved tint values once after opening a file or reloading."""
    for tree in scene.objects:
        if (is_tree(tree) and tree.is_editable and
                (tree.arantools_autumn or tree.arantools_leaf_card_mesh or
                 tree.is_property_set("arantools_leaf_color") or
                 tree.is_property_set("arantools_leaf_tint"))):
            _leaf_color_update(tree)


def _write_leaf_outputs(tree, lv, res, lcfg):
    """Final cards into the leaves object; a debug view (if any) into its
    own overlay object (wire, in front, never rendered)."""
    _lg.write_leaves(lv.data, res, lcfg)
    _leaf_color_update(tree)
    lv.update_tag()
    # The leaves hidden by a debug view come back once it is off (also
    # old files from the removed "Twigs Only" view).
    if lv.get(_DEBUG_HID_KEY) and lcfg.debug != 'SPHERES':
        leaf_debug_visibility(tree, lcfg.debug)
    if res.get("debug") is None:
        _remove_debug_obj(tree)
        return
    dbg = _debug_obj_of(tree)
    if dbg is None:
        name = f"{tree.name}_LeafDebug"
        dbg = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        for c in tree.users_collection:
            c.objects.link(dbg)
        dbg.parent = tree
        dbg.matrix_parent_inverse.identity()
        dbg[LEAFDEBUG_OF_KEY] = tree
        dbg.hide_render = True
        dbg.hide_select = True
    solid = lcfg.debug == 'SPHERES'
    dbg.display_type = 'SOLID' if solid else 'WIRE'
    dbg.show_in_front = not solid
    _lg.write_debug(dbg.data, res)
    dbg.update_tag()


def apply_materials(tree):
    """Put the picked Trunk / Twigs / Leaves materials on the wood (slot 0
    trunk, slot 1 twigs) and the generated leaves. Untouched when none of
    a part's pickers is set."""
    mt = getattr(tree, "arantools_mat_trunk", None)
    mw = getattr(tree, "arantools_mat_twigs", None)
    wood = tree.arantools_tree_wood
    if wood is not None and (mt or mw):
        want = [mt or mw, mw or mt]
        if list(wood.data.materials) != want:
            me = wood.data
            # Clearing the slots resets every face's index: keep them.
            idx = np.empty(len(me.polygons), dtype=np.int32)
            me.polygons.foreach_get("material_index", idx)
            me.materials.clear()
            for m in want:
                me.materials.append(m)
            me.polygons.foreach_set("material_index", idx)
            me.update()
    lv = _generated_leaves(tree)
    if lv is not None:
        _sync_leaf_slot(tree, lv)


def _materials_update(self, context):
    if is_tree(self):
        apply_materials(self)
        _leaf_color_update(self)


def rebuild_leaves_only(tree, props, sig=None):
    """Only card settings changed: rewrite the leaf cards, leave the
    skeleton and the wood alone (the twigs don't depend on the cards).
    sig: the watcher's signature; when its wood part is the one the twigs
    of the last build were grown for, those twigs are reused instead of
    grown again (most of the time of a card change on a twiggy tree)."""
    if sig is None or props.id_data.arantools_tree_settings_owner != tree:
        _ts.sync(props.id_data, tree)
    vol = volume_of(tree)
    if vol is None:
        return False
    if tree.mode == 'EDIT':
        tree.update_from_editmode()
        if not is_skeleton_mesh(tree.data):
            return False
        tmp = tree.data.copy()
        try:
            return _refresh_cards(tree, _EditProxy(tree, tmp), props, sig)
        finally:
            bpy.data.meshes.remove(tmp)
    return _refresh_cards(tree, tree, props, sig)


def _refresh_cards(tree, src, props, sig):
    root, _note = _resolve_root(src.data)
    if root is None:
        return False
    if src is not tree:
        _tb.bake_skeleton(src, props, root)
    kept = _twig_stash.get(tree.session_uid) if sig is not None else None
    res, lcfg = plan_leaves(
        src, props, root,
        twigs_from=(kept[1] if kept is not None and kept[0] == sig[0]
                    and kept[1] is not None else None))
    if sig is not None and (kept is None or kept[0] != sig[0]):
        _twig_stash[tree.session_uid] = (sig[0], res.get("twig_paths"))
    lv = ensure_leaves_obj(tree)
    _write_leaf_outputs(tree, lv, res, lcfg)
    lv["arantools_clumps"] = res["n_clumps"]
    lv["arantools_twigs"] = len(res["twigs"])
    lv["arantools_cards"] = res["n_cards"]
    lv["arantools_leaf_size"] = res["size"]
    return True


# ============================================================================
# Live update watcher
# ============================================================================

_last_sig = {}   # skeleton session_uid → signature of the last build
_pending = {}    # skeleton session_uid → time of the last preview build
_SETTLE = 0.24   # s without changes before the full (connected) build
_DIRTY = "dirty"  # _last_sig value forcing a rebuild (left Edit Mode)
_last_active = None   # for syncing the tab with viewport selection


def _signature(obj, props, range_keys=None):
    mesh = obj.data
    if obj.mode == 'EDIT':
        # Live Edit Mode: the edit mesh, not the (stale) mesh data.
        bm = bmesh.from_edit_mesh(mesh)
        co = [c for v in bm.verts for c in v.co]
        ed = [v.index for e in bm.edges for v in e.verts]
        kl = bm.edges.layers.bool.get(_gen.KNOB_ATTR)
        tl = bm.edges.layers.bool.get(_gen.TWISTER_ATTR)
        knobs = (_knob_vals_bm(bm),
                 tuple(e.index for e in bm.edges
                       if _mark_flag(e, 'KNOB', kl)),
                 tuple(e.index for e in bm.edges
                       if _mark_flag(e, 'TWISTER', tl)),
                 _vert_muls_bm(bm))
    else:
        co = [0.0] * (len(mesh.vertices) * 3)
        mesh.vertices.foreach_get("co", co)
        ed = [0] * (len(mesh.edges) * 2)
        mesh.edges.foreach_get("vertices", ed)
        knobs = (_knob_vals_mesh(mesh),
                 tuple(np.nonzero(_knob_mask(mesh))[0].tolist()),
                 tuple(np.nonzero(_knob_mask(mesh, 'TWISTER'))[0].tolist()),
                 _vert_muls_mesh(mesh))
    curves = []
    for label in (_tb.CURVE_TRUNK, _tb.CURVE_BRANCH, _tb.CURVE_ROOT):
        node = _tb.get_taper_curve_node(label)
        if node is None:
            curves.append(None)
            continue
        curves.append(tuple((p.location[0], p.location[1], p.handle_type)
                            for p in node.mapping.curves[0].points))
    gen = tuple(getattr(props, k) for k in (
        "base_radius", "branch_start", "preserve_radius", "preserve_tilt",
        "root_follow_trunk", "root_radius",
        "wood_sides", "wood_subdiv", "wood_curve_smooth", "wood_resample",
        "wood_resample_branch",
        "wood_thickness", "wood_weld",
        "wood_flare", "wood_flare_length", "wood_uv_scale", "wood_uv_match",
        "wood_weld_segments", "wood_spread_top", "wood_spread_bottom",
        "wood_normal_blend", "wood_connect", "wood_weld_smooth",
        "wood_junction_blend",
        "wood_twig_material_below", "wood_noise", "wood_noise_scale",
        "wood_noise_detail", "wood_noise_stretch", "wood_noise_seed",
        "wood_uv_mode", "wood_uv_tile", "wood_uv_around",
        "wood_uv_offset_u", "wood_uv_offset_v", "wood_uv_random",
        "wood_atlas_pad", "wood_radius_random", "wood_wobble",
        "wood_wobble_size", "wood_oval", "wood_oval_random",
        "wood_variety_seed", "wood_knob_length", "wood_knob_swell",
        "wood_knob_dome", "wood_knob_random", "wood_knob_stub",
        "wood_twist", "wood_twist_random", "wood_twist_dir",
        "wood_twist_uv", "wood_twist_noise", "wood_lobes",
        "wood_lobe_depth", "wood_lobe_sharp", "wood_lobe_random",
        "wood_twister_strands", "wood_twister_size", "wood_twister_spread",
        "wood_twister_twist", "wood_twister_random", "wood_twister_pulse",
        "wood_twister_sides", "sculpt_conform", "sculpt_simplify"))
    leaf = tuple(getattr(props, k) for k in _lg.SIGNATURE_PROPS
                 if k not in _lg.CARD_ONLY_PROPS)
    leaf += (props.leaf_pine_tier_fit and (props.leaf_direction_mode == 'PINE'
              or props.leaf_twig_direction_mode == 'PINE'),)
    tgt = getattr(obj, "arantools_tree_leaf_target", None)
    nm = normals_mesh_of(obj) if props.leaf_normal_source == 'MESH' \
        else None
    cards = (tuple(getattr(props, k) for k in _lg.CARD_ONLY_PROPS),
             _guides_sig(obj, guides_of(obj)),
             tuple(tgt.matrix_world.translation) if tgt is not None
             else None,
             (nm.name, _volume_geometry_sig(nm),
              tuple(tuple(r) for r in nm.matrix_world))
             if nm is not None else None,
             _lc.signature(obj))
    if props.leaf_twig_dir_curves or props.leaf_twig_dir_point:
        leaf = leaf + cards[1:]     # guides / target steer the twigs too
    if props.leaf_random_profile == 'CURVE':
        node = _tb.get_taper_curve_node(_tb.CURVE_LEAF_ANGLE)
        if node:
            cards += (tuple((*p.location, p.handle_type)
                            for p in node.mapping.curves[0].points),)
    vol = volume_of(obj)
    vsig = None
    if vol is not None:
        vco = _volume_geometry_sig(vol)
        rel = obj.matrix_world.inverted() @ vol.matrix_world
        vsig = (vol.name, vco, tuple(tuple(r) for r in rel),
                len(vol.modifiers))
    # (everything that touches the skeleton / wood / twigs, card-only).
    if range_keys is not None:
        range_keys.append((obj.session_uid, obj.mode, hash((tuple(co), tuple(ed),
                           knobs, gen, _tb.get_root_vert_index(mesh), tuple(curves)))))
    return (hash((tuple(co), tuple(ed), knobs, gen, leaf, vsig,
                  _tb.get_root_vert_index(mesh), tuple(curves))),
            hash(cards))


_scene_stamp = [0]     # bumped by every depsgraph update / frame change
_vol_sig_cache = {}    # volume session_uid → (stamp, geometry signature)
_STAMP_KEY = "arantools_tree_scene_stamp"


@bpy.app.handlers.persistent
def _bump_scene_stamp(*_args):
    _scene_stamp[0] += 1


def _volume_geometry_sig(vol):
    """Hash of the EVALUATED volume (modifiers / geonodes included), so
    changing a modifier's settings regrows the leaves too.

    Evaluating + hashing a heavy volume on every watcher tick is wasted
    work while nothing happens, so the result is kept until Blender
    reports a depsgraph update (any edit, modifier tweak, transform…) or a
    frame change: an idle tick costs a dict lookup."""
    try:
        # Flushes pending edits first (their handler bumps the stamp).
        dg = bpy.context.evaluated_depsgraph_get()
    except RuntimeError:
        return b""
    # (No handler — e.g. unregistered — means no stamps: always look.)
    watching = _bump_scene_stamp in bpy.app.handlers.depsgraph_update_post
    stamp = _scene_stamp[0]
    hit = _vol_sig_cache.get(vol.session_uid)
    if watching and hit is not None and hit[0] == stamp:
        return hit[1]
    vco = b""
    try:
        ev = vol.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            arr = np.empty(len(me.vertices) * 3, dtype=np.float32)
            me.vertices.foreach_get("co", arr)
            vco = (len(me.polygons), hash(arr.tobytes()))
        finally:
            ev.to_mesh_clear()
    except RuntimeError:
        pass
    if len(_vol_sig_cache) > 32:
        _vol_sig_cache.clear()
    _vol_sig_cache[vol.session_uid] = (stamp, vco)
    return vco


def remember(obj, props):
    _last_sig[obj.session_uid] = _signature(obj, props)
    _pending.pop(obj.session_uid, None)


# Set while Rescale Tree drags the tree about (tree_rescale.py): the
# watcher must not rebuild a tree that is only being previewed.
watch_paused = [False]


_editing_skeleton = None
_front_override = None


def _sync_skeleton_edit(ctx, active):
    """Keep native picking consistent with the skeleton overlay, including Tab."""
    global _editing_skeleton, _front_override
    tree = active if is_tree(active) and active.mode == 'EDIT' else None
    front = tree if tree and ctx.scene.arantools_tree_branch.skel_view_show else None
    if _front_override is not None:
        try:
            if _front_override != front:
                _front_override.show_in_front = False
                _front_override = None
        except ReferenceError:  # file load or undo
            _front_override = None
    if front and not front.show_in_front:
        front.show_in_front = True
        _front_override = front
    uid = tree.session_uid if tree else None
    if uid == _editing_skeleton:
        return
    _editing_skeleton = uid
    if tree and len(ctx.objects_in_mode) == 1:
        # A face-only selection tool has nothing to pick on an edge graph.
        # Leave intentional edge selection alone after entering the mode.
        vert, edge, face = ctx.tool_settings.mesh_select_mode
        if not vert and (not edge or (tree.data.total_vert_sel and not tree.data.total_edge_sel)):
            bpy.ops.mesh.select_mode(type='VERT')


def _preview_attach_range(ctx, tree, props, key):
    # Read a private bake only when the skeleton changes. Slider drags
    # just split cached segments, including partial edges at both limits.
    if key != _skv.range_key:
        _skv.range_key = None
        if tree.mode == 'EDIT':
            tree.update_from_editmode()
        tmp = tree.data.copy()
        try:
            src = _EditProxy(tree, tmp)
            root, _ = _resolve_root(tmp)
            if root is None or tmp.polygons or not tmp.edges:
                return False
            _tb.bake_skeleton(src, props, root)
            thick = props.wood_thickness
            _skv.range_segments = _gen.skeleton_segments(src, root, thick, roots=False)
            _skv.range_radius = tmp.attributes["radius"].data[root].value * thick
        finally:
            bpy.data.meshes.remove(tmp)
        _skv.range_key = key
        _skv.range_limits = None
    limits = (props.leaf_attach_min, props.leaf_attach_max,
              props.leaf_pine_tier_fit and (props.leaf_direction_mode == 'PINE'
              or props.leaf_twig_direction_mode == 'PINE'),
              props.leaf_branch_attach_min, props.leaf_branch_attach_max)
    if limits == _skv.range_limits:
        return False
    changed = _skv.range_limits is not None and limits != _skv.range_limits
    blocked = []
    allowed = _lg._attach_range(_skv.range_segments, limits[0] * _skv.range_radius,
                                limits[1] * _skv.range_radius, blocked,
                                (limits[3] * _skv.range_radius, limits[4] * _skv.range_radius))
    _skv.set_attach_ranges(allowed, blocked, limits)
    _redraw(ctx)
    return changed


def _preview_twig_points(ctx, tree, props, sig):
    # Reuse the planner's exact sampling and Amount mask. No card or wood
    # generation when toggling the overlay, and no mesh reads during draw.
    key = (tree.session_uid, sig[0])
    if _skv.twig_points_key == key:
        return
    points = np.empty((0, 3))
    vol = volume_of(tree)
    if vol is not None:
        if tree.mode == 'EDIT':
            tree.update_from_editmode()
        root = _tb.get_root_vert_index(tree.data)
        if root is not None and 0 <= root < len(tree.data.vertices):
            # Blender exposes empty attribute arrays on the live edit mesh.
            tmp = tree.data.copy() if tree.mode == 'EDIT' else None
            try:
                src = _EditProxy(tree, tmp) if tmp is not None else tree
                if tmp is not None:
                    _tb.bake_skeleton(src, props, root)
                segs = _gen.skeleton_segments(src, root, props.wood_thickness, roots=False)
            finally:
                if tmp is not None:
                    bpy.data.meshes.remove(tmp)
            points = _lg.plan(tree, vol, segs, 1.0, _lg.LeafSettings(props),
                              ctx.evaluated_depsgraph_get(), targets_only=True)["twig_targets"]
    _skv.twig_points_key, _skv.twig_points = key, points
    _redraw(ctx)


@bpy.app.handlers.persistent
def _finish_preview(scene, *_args):
    """Finish the outgoing tree before another tree owns the panel or a save."""
    if not isinstance(scene, bpy.types.Scene):
        scene = bpy.context.scene
    tree = getattr(scene, "arantools_tree_settings_owner", None)
    if not is_tree(tree) or tree.session_uid not in _pending:
        return
    props = scene.arantools_tree_branch
    editing = tree.mode == 'EDIT'
    if editing:
        tree.update_from_editmode()
    if not is_skeleton_mesh(tree.data):
        _pending.pop(tree.session_uid, None)
        return
    sig = _signature(tree, props)
    if not (editing and _last_sig.get(("edit", tree.session_uid)) == sig
            and _twig_stash.get(tree.session_uid, (None,))[0] == sig[0]
            and rebuild_leaves_only(tree, props, sig)):
        rebuild_tree(tree, props, preview=editing, sig=sig)
    _pending.pop(tree.session_uid, None)
    _last_sig[("edit", tree.session_uid) if editing else tree.session_uid] = sig


def _watch():
    global _last_active
    if watch_paused[0]:
        return 0.25
    try:
        ctx = bpy.context
        if getattr(ctx, "scene", None) is not None:
            # Blender clears driver_namespace on file load.
            ns = bpy.app.driver_namespace
            if ns.get("arantools_leaf_preview_init") != (id(_watch), ctx.scene.session_uid):
                ns["arantools_leaf_preview_init"] = (id(_watch), ctx.scene.session_uid)
                _restore_leaf_previews(ctx.scene)
            sync_tree_names(ctx.scene)
        view_layer = getattr(ctx, "view_layer", None)
        active = view_layer.objects.active if view_layer else None
        _sync_skeleton_edit(ctx, active)
        uid = active.session_uid if active is not None else None
        if uid != _last_active:
            _last_active = uid
            kind = part_kind(active)
            props = ctx.scene.arantools_tree_branch
            if kind == 'WOOD' and props.tree_tab == 'TWIGS':
                kind = None             # the twigs live in the wood
            if kind is not None and props.tree_tab != kind \
                    and props.tree_tab != 'DEBUG':
                props.tree_tab = kind
                for win in ctx.window_manager.windows:
                    for area in win.screen.areas:
                        if area.type == 'VIEW_3D':
                            area.tag_redraw()
        tree = tree_of(active)
        if _pending and ctx.scene.arantools_tree_settings_owner != tree:
            _finish_preview(ctx.scene)
        if tree is None:
            _ts.release_missing(ctx.scene)
            return 0.25
        # Each tree has its own settings: the panel shows this tree's.
        if _ts.sync(ctx.scene, tree):
            _redraw(ctx)
        if sync_wood_visibility(tree):
            # A leftover view may have been removed while it was active.
            active = view_layer.objects.active
            _last_active = active.session_uid if active is not None else None
            _redraw(ctx)
        editing = tree.mode == 'EDIT'
        if editing and active != tree:
            return 0.25
        guide_edit = (active is not None and active.mode != 'OBJECT'
                      and active == guides_of(tree))
        if guide_edit and active.mode == 'EDIT' and active.type == 'CURVE':
            active.update_from_editmode()     # edit-curve → its data
        # A leaf Card Shape being edited (mesh or UVs): leaves follow.
        card_edit = _lc.editing_card(tree, active)
        if card_edit:
            active.update_from_editmode()
            guide_edit = True
        if (not editing and not guide_edit and active is not None
                and active.mode != 'OBJECT'):
            return 0.25
        props = ctx.scene.arantools_tree_branch
        # Branch Tiers sliders: redraw the generated branches first, the
        # changed skeleton is then picked up like any edit.
        _tiers.sync(tree, props)
        ranges = [] if props.tree_tab == 'TWIGS' and props.show_twig_range else None
        sig = _signature(tree, props, ranges)
        key = tree.session_uid
        skey = ("edit", key) if editing else key
        old = _last_sig.get(skey)
        if ranges:
            try:
                dragging = _preview_attach_range(ctx, tree, props, ranges[0])
            except Exception as exc:
                _skv.range_key = None
                print("arantools twig ranges:", exc)
                dragging = False
            if dragging and old is not None and old != sig:
                # Leave the heavy wood and foliage rebuild to _finish_preview.
                _last_sig[skey] = sig
                if editing:
                    _last_sig[key] = _DIRTY
                _pending[key] = time.monotonic()
                return 0.016
        else:
            _skv.range_key = None
        if (props.tree_tab == 'TWIGS' and props.show_twig_points
                and (old is None or old == sig)):
            try:
                _preview_twig_points(ctx, tree, props, sig)
            except Exception as exc:
                # An incomplete edit mesh must not block the normal bake.
                _skv.twig_points = np.empty((0, 3))
                _skv.twig_points_key = None
                print("arantools twig targets:", exc)
        if not editing:
            _last_sig.pop(("edit", key), None)
        if old is None:
            _last_sig[skey] = sig     # first look (load / Edit Mode entered)
            return 0.04
        if (old != sig and isinstance(old, tuple)
                and old[0] == sig[0] and key not in _pending):
            # Only card settings moved: the wood stays, cards are instant.
            if rebuild_leaves_only(tree, props, sig):
                _last_sig[skey] = sig
                _redraw(ctx)
                return 0.016
        if old != sig:
            # Still changing (drag, slider): fast preview, full build later.
            if editing:
                bm = bmesh.from_edit_mesh(tree.data)
                if bm.faces or not bm.edges:
                    return 0.1
            elif not is_skeleton_mesh(tree.data):
                return 0.25
            defer = (props.tree_tab in {'SKELETON', 'WOOD', 'TWIGS'}
                     and not guide_edit and leaves_obj_of(tree) is not None
                     and volume_of(tree) is not None
                     and (not isinstance(old, tuple) or old[0] != sig[0]))
            rebuild_tree(tree, props, preview=True, sig=sig, defer_cards=defer)
            _last_sig[skey] = sig
            if editing:
                # What we bake into the mesh in Edit Mode is overwritten
                # when the artist leaves it: rebuild once more then.
                _last_sig[key] = _DIRTY
            _pending[key] = time.monotonic()
            _redraw(ctx)
            return 0.016
        if key in _pending:
            if time.monotonic() - _pending[key] < _SETTLE:
                return 0.025
            _finish_preview(ctx.scene)
            _redraw(ctx)
        return 0.05
    except Exception as e:  # never let the timer die
        print("arantools tree watcher:", e)
    return 0.25


def _redraw(ctx):
    for win in ctx.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


_WATCH_KEY = "arantools_tree_watch"


def _start_watcher():
    ns = bpy.app.driver_namespace
    old = ns.get(_WATCH_KEY)
    if old is not None and bpy.app.timers.is_registered(old):
        bpy.app.timers.unregister(old)
    ns[_WATCH_KEY] = _watch
    bpy.app.timers.register(_watch, first_interval=0.5, persistent=True)
    _remove_stamp_handlers()
    ns[_STAMP_KEY] = _bump_scene_stamp
    bpy.app.handlers.depsgraph_update_post.append(_bump_scene_stamp)
    bpy.app.handlers.frame_change_post.append(_bump_scene_stamp)
    bpy.app.handlers.save_pre.append(_finish_preview)


def _remove_stamp_handlers():
    for fn in list(bpy.app.handlers.save_pre):
        if (getattr(fn, "__module__", None) == __name__
                and getattr(fn, "__name__", "") == "_finish_preview"):
            bpy.app.handlers.save_pre.remove(fn)
    old = bpy.app.driver_namespace.pop(_STAMP_KEY, None)
    for lst in (bpy.app.handlers.depsgraph_update_post,
                bpy.app.handlers.frame_change_post):
        for fn in [f for f in lst if f is old
                   or getattr(f, "__name__", "") == "_bump_scene_stamp"]:
            lst.remove(fn)
    _vol_sig_cache.clear()


def _stop_watcher():
    _sync_skeleton_edit(bpy.context, None)
    ns = bpy.app.driver_namespace
    old = ns.pop(_WATCH_KEY, None)
    if old is not None and bpy.app.timers.is_registered(old):
        bpy.app.timers.unregister(old)
    _remove_stamp_handlers()


# ============================================================================
# Properties
# ============================================================================

def _leaves_poll(self, obj):
    return (obj.type == 'MESH' and obj is not self and not is_tree(obj)
            and not obj.get(WOOD_OF_KEY))


def _volume_poll(self, obj):
    return _leaves_poll(self, obj) and not obj.get(_lg.LEAVES_OF_KEY)


def _leaves_update(self, context):
    if self.get("_arantools_skip_leaves_update"):
        return
    if self.arantools_tree_leaves is not None and is_tree(self):
        hook_leaves(self, self.arantools_tree_leaves)


def _guides_poll(self, obj):
    return (obj.type in {'CURVE', 'CURVES', 'MESH'} and obj is not self
            and not is_tree(obj) and not obj.get(WOOD_OF_KEY)
            and not obj.get(_lg.LEAVES_OF_KEY)
            and obj != self.arantools_tree_leaf_volume)


def _guides_update(self, context):
    if not is_tree(self):
        return
    for o in bpy.data.objects:
        if o.get(GUIDES_OF_KEY) == self and o != self.arantools_tree_leaf_guides:
            del o[GUIDES_OF_KEY]
    g = self.arantools_tree_leaf_guides
    if g is not None:
        g[GUIDES_OF_KEY] = self
    if context.mode == 'OBJECT':
        props = context.scene.arantools_tree_branch
        if not rebuild_leaves_only(self, props):
            rebuild_tree(self, props)
        remember(self, props)


def _volume_update(self, context):
    """Picking a leaf volume grows the cards right away."""
    if not is_tree(self):
        return
    old = [o for o in bpy.data.objects
           if o.get(_lg.VOLUME_OF_KEY) == self
           and o != self.arantools_tree_leaf_volume]
    for o in old:                       # previous volume: show it again
        del o[_lg.VOLUME_OF_KEY]
        o.hide_render = False
        o.display_type = 'TEXTURED'
        try:
            o.hide_set(False)
        except RuntimeError:
            pass
    if context.mode == 'OBJECT':
        rebuild_tree(self, context.scene.arantools_tree_branch)
        remember(self, context.scene.arantools_tree_branch)


# ============================================================================
# Operators
# ============================================================================

# Starter trunk: Make Tree with no skeleton to work from (nothing
# selected, an empty / single-vertex mesh, or a mesh with faces) builds a
# straight 3-vertex trunk so the artist has a real tree to start from.
# Height = this × Trunk Radius (default radius 1 m → a 10 m trunk).
STARTER_TRUNK_HEIGHT_PER_RADIUS = 10.0


def _starter_trunk(base, props):
    """3 vertices straight up from `base`, and the 2 edges joining them."""
    x, y, z = base
    h = STARTER_TRUNK_HEIGHT_PER_RADIUS * props.base_radius
    verts = [(x, y, z), (x, y, z + h * 0.5), (x, y, z + h)]
    return verts, [(0, 1), (1, 2)]


def _fill_starter_trunk(mesh, props):
    """Turn an empty or single-vertex mesh into the starter trunk, keeping
    that vertex as the trunk base (root)."""
    base = tuple(mesh.vertices[0].co) if len(mesh.vertices) else (0, 0, 0)
    verts, edges = _starter_trunk(base, props)
    mesh.clear_geometry()
    mesh.from_pydata(verts, edges, [])
    mesh.update()
    _tb.set_root_vert_index(mesh, 0)


def _new_starter_skeleton(context, props):
    """A new skeleton object at the 3D cursor holding the starter trunk;
    becomes the only selected, active object."""
    mesh = bpy.data.meshes.new("TreeSkeleton")
    verts, edges = _starter_trunk((0, 0, 0), props)
    mesh.from_pydata(verts, edges, [])
    mesh.update()
    _tb.set_root_vert_index(mesh, 0)
    obj = bpy.data.objects.new("TreeSkeleton", mesh)
    context.collection.objects.link(obj)
    obj.location = context.scene.cursor.location
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    return obj


def _can_fill_in_place(obj):
    """An empty or single-vertex mesh (e.g. from New Tree Skeleton): safe
    to replace with the starter trunk, nothing of the artist's is lost."""
    m = obj.data
    return (len(m.polygons) == 0 and len(m.edges) == 0
            and len(m.vertices) <= 1)


class ARANTOOLS_OT_TreeMake(Operator):
    """Turn the active vertex+edge skeleton into a tree: analyze its
branches from the root vertex (picked automatically if none is set) and
generate the Wood mesh with welded junctions and the full UV / color
encoding. With no skeleton selected it starts a new tree with a
3-vertex trunk. Run again to recalculate (it also updates by itself in
Object Mode)"""
    bl_idname  = "arantools.tree_make"
    bl_label   = "Make Tree"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode in ('OBJECT', 'EDIT_MESH')

    new: bpy.props.BoolProperty(
        name="New", default=False, options={'SKIP_SAVE'},
        description="Always start a new tree (ignore the active object)")

    @classmethod
    def description(cls, context, properties):
        if properties.new:
            return ("Start a new tree: a trunk skeleton at the 3D cursor, "
                    "made into a tree")
        return ("Make the active skeleton a tree (or recalculate it); with "
                "nothing usable active, start a new tree")

    def execute(self, context):
        active = None if self.new else active_obj(context)
        props = context.scene.arantools_tree_branch
        was_edit = active is not None and active.mode == 'EDIT'
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        tree = tree_of(active)
        if tree is None:
            # A new tree starts from the default settings (the values on
            # screen stay with the tree they belong to).
            _ts.begin_new(context.scene)
            if (active is not None and active.type == 'MESH'
                    and _can_fill_in_place(active)):
                _fill_starter_trunk(active.data, props)
                tree = active
            elif (active is not None and active.type == 'MESH'
                    and is_skeleton_mesh(active.data)):
                tree = active
            else:
                tree = _new_starter_skeleton(context, props)
                was_edit = False     # the new tree stays in Object Mode
            _ts.claim(context.scene, tree)
        try:
            return self._run(tree, props)
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')

    def _run(self, tree, props):
        mesh = tree.data
        if not is_skeleton_mesh(mesh):
            if len(mesh.polygons):
                self.report({'ERROR'},
                            f"'{tree.name}' has faces. Make Tree needs a "
                            "skeleton made of vertices and edges only.")
            else:
                self.report({'ERROR'},
                            f"'{tree.name}' has no edges to build branches "
                            "from.")
            return {'CANCELLED'}
        first_time = not is_tree(tree)
        tree[TREE_KEY] = True
        stripped = _strip_old_modifiers(tree)
        msg, note = rebuild_tree(tree, props)
        if msg is None:
            self.report({'ERROR'}, note)
            return {'CANCELLED'}
        if leaves_obj_of(tree) is not None:
            hook_leaves(tree, leaves_obj_of(tree))
        remember(tree, props)
        verb = "Tree made." if first_time else "Tree recalculated."
        if stripped:
            verb += " Old geonode modifiers removed from the skeleton."
        self.report({'INFO'}, f"{verb} {msg}{note}")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeLeavesFromSelection(Operator):
    """Use the other selected mesh as this tree's leaf volume: it turns
into a wireframe and is filled with leaf cards. Click the volume, then
Shift+click the tree (so the tree is active)"""
    bl_idname  = "arantools.tree_leaves_from_selection"
    bl_label   = "Grow Leaves in Selected Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        tree = tree_of(active_obj(context))
        return tree is not None and any(
            _volume_poll(tree, o) for o in context.selected_objects)

    def execute(self, context):
        tree = tree_of(active_obj(context))
        leaves = next(o for o in context.selected_objects
                      if _volume_poll(tree, o))
        tree.arantools_tree_leaf_volume = leaves   # update grows the cards
        _activate_tree(context, tree)
        self.report({'INFO'}, f"Growing leaves of '{tree.name}' inside "
                              f"'{leaves.name}' (now a wireframe).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeUseAsLeaves(Operator):
    """Use the active mesh as the chosen tree's leaf volume: it turns into
a wireframe and is filled with leaf cards in its shape"""
    bl_idname  = "arantools.tree_use_as_leaves"
    bl_label   = "Grow Leaves Here"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        o = active_obj(context)
        return o is not None and o.type == 'MESH' and tree_of(o) is None

    def execute(self, context):
        tree = bpy.data.objects.get(self.tree_name)
        leaves = active_obj(context)
        if not is_tree(tree) or not _volume_poll(tree, leaves):
            return {'CANCELLED'}
        tree.arantools_tree_leaf_volume = leaves   # update grows the cards
        _activate_tree(context, tree)
        self.report({'INFO'}, f"Growing leaves of '{tree.name}' inside "
                              f"'{leaves.name}' (now a wireframe).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeTogglePart(Operator):
    bl_idname = "arantools.tree_toggle_part"
    bl_label = "Show / Hide Tree Part"
    bl_options = {'REGISTER', 'UNDO'}

    part: bpy.props.EnumProperty(items=(
        ('SKELETON', "Skeleton", ""), ('TRUNK', "Trunk", ""),
        ('TWIGS', "Twigs", ""), ('LEAVES', "Leaves", ""),
        ('VOLUME', "Volume", ""), ('NORMALS', "Normals Mesh", "")))

    @classmethod
    def description(cls, context, properties):
        return {
            'SKELETON': "Show or hide the skeleton (stick figure)",
            'TRUNK': "Show or hide the trunk and branches (the twigs stay "
                     "as they are). Viewport only",
            'TWIGS': "Show or hide the twigs (the trunk stays as it is). "
                     "Viewport only: they're still exported and in LODs",
            'LEAVES': "Show or hide the leaves. Viewport only: they're "
                      "still rendered and in LODs",
            'VOLUME': "Show or hide the leaf volume's wireframe (edit it "
                      "while shown, the leaves follow live)",
            'NORMALS': "Show or hide the Normals Mesh's wireframe (it only "
                       "shapes the leaf shading, never rendered)",
        }[properties.part]

    @classmethod
    def poll(cls, context):
        return tree_of(active_obj(context)) is not None

    def execute(self, context):
        tree = tree_of(active_obj(context))
        msg = toggle_part(context, tree, self.part)
        if msg:
            self.report({'WARNING'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TreePick(Operator):
    """Select this tree (its first visible part)"""
    bl_idname = "arantools.tree_pick"
    bl_label = "Select Tree"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty()

    def execute(self, context):
        tree = bpy.data.objects.get(self.tree_name)
        if not is_tree(tree):
            self.report({'WARNING'}, "That tree is gone")
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if tree_hidden(context, tree):
            set_tree_hidden(context, tree, False)
        sync_wood_visibility(tree)
        keep_selection(context, tree, prefer=tree)
        try:
            ensure_tree_collection(tree, context.scene)
        except Exception as e:
            print("arantools tree: collection skipped:", e)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeToggleTree(Operator):
    """Hide or show this whole tree (every part of it, LODs included)"""
    bl_idname = "arantools.tree_toggle_tree"
    bl_label = "Hide / Show Tree"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty()

    def execute(self, context):
        tree = bpy.data.objects.get(self.tree_name)
        if not (is_tree(tree) or (tree and tree.get("arantools_data_trunk"))):
            self.report({'WARNING'}, "That tree is gone")
            return {'CANCELLED'}
        hide = not tree_hidden(context, tree)
        if hide and context.mode != 'OBJECT':
            active = active_obj(context)
            if tree_of(active) == tree:
                bpy.ops.object.mode_set(mode='OBJECT')
        msg = set_tree_hidden(context, tree, hide)
        if msg:
            self.report({'WARNING'}, msg)
            return {'CANCELLED'}
        return {'FINISHED'}


def tree_everything(tree):
    """(objects, collections) that make up the tree as the outliner shows
    it: every part, whatever sits in its collection (LODs included) and
    any object that resolves to it."""
    objs = set(tree_parts(tree))
    colls = []
    coll = tree_collection(tree)
    if coll is not None:
        objs.update(coll.all_objects)
        colls = list(coll.children_recursive) + [coll]
    lods = bpy.data.collections.get(f"{tree.name}_LODs")
    if lods is not None and lods not in colls:
        objs.update(lods.all_objects)
        colls = list(lods.children_recursive) + [lods] + colls
    for o in bpy.data.objects:
        if o not in objs and o.type != 'EMPTY':
            try:
                if tree_of(o) == tree:
                    objs.add(o)
            except Exception:
                pass
    return objs, colls


def delete_tree(context, tree):
    """Delete the whole tree: its objects, their data when nothing else
    uses it, and its collections. Returns the number of objects."""
    objs, colls = tree_everything(tree)
    for d in (_last_sig, _pending):
        d.pop(tree.session_uid, None)
        d.pop(("edit", tree.session_uid), None)
    datas = {o.data for o in objs if o.data is not None}
    n = len(objs)
    for o in objs:
        bpy.data.objects.remove(o, do_unlink=True)
    for d in datas:
        if d.users == 0:
            try:
                bpy.data.batch_remove([d])
            except Exception:
                pass
    for c in colls:
        if not c.all_objects:
            bpy.data.collections.remove(c)
    return n


class ARANTOOLS_OT_TreeDelete(Operator):
    """Delete this whole tree: skeleton, wood, leaves, leaf volume,
guides, LODs and its collection. Ctrl+Z brings it back"""
    bl_idname = "arantools.tree_delete"
    bl_label = "Delete Tree"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    def invoke(self, context, event):
        tree = bpy.data.objects.get(self.tree_name)
        if not is_tree(tree):
            self.report({'WARNING'}, "That tree is gone")
            return {'CANCELLED'}
        objs, _colls = tree_everything(tree)
        return context.window_manager.invoke_confirm(
            self, event, title=f"Delete '{tree.name}'?",
            message=f"Deletes the whole tree: {len(objs)} object(s), "
                    "with its skeleton, leaf volume and LODs.",
            confirm_text="Delete", icon='WARNING')

    def execute(self, context):
        tree = bpy.data.objects.get(self.tree_name)
        if not is_tree(tree):
            self.report({'WARNING'}, "That tree is gone")
            return {'CANCELLED'}
        name = tree.name
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        n = delete_tree(context, tree)
        self.report({'INFO'}, f"Deleted '{name}' ({n} objects).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSelectPart(Operator):
    """Make a part of the tree active (and the only selection)"""
    bl_idname  = "arantools.tree_select_part"
    bl_label   = "Select Tree Part"
    bl_options = {'REGISTER', 'UNDO'}

    part: bpy.props.EnumProperty(items=(
        ('SKELETON', "Skeleton", ""), ('WOOD', "Wood", ""),
        ('TWIGS', "Twigs", ""), ('LEAVES', "Leaves", ""),
        ('LODS', "LODs", ""), ('DEBUG', "Debug", "")))

    @classmethod
    def description(cls, context, properties):
        return {
            'SKELETON': "Skeleton: root, trunk radius, taper curves "
                        "(selects the skeleton)",
            'WOOD': "Wood: thickness, sides, junctions (selects the wood)",
            'TWIGS': "Twigs: how many, their shape and direction "
                     "(selects the wood, which holds them)",
            'LEAVES': "Leaves: leaf volume and cards (selects the leaves)",
            'LODS': "LODs: build and lay out the LOD meshes",
            'DEBUG': "Debug: the wind data (UVs, vertex colour, pivots) of "
                     "every tree in the scene",
        }[properties.part]

    @classmethod
    def poll(cls, context):
        return tree_of(active_obj(context)) is not None

    def execute(self, context):
        global _last_active
        tree = tree_of(active_obj(context))
        context.scene.arantools_tree_branch.tree_tab = self.part
        target = {'SKELETON': tree, 'WOOD': wood_of(tree),
                  'TWIGS': wood_of(tree),
                  'LEAVES': leaves_obj_of(tree),
                  'LODS': None, 'DEBUG': None}[self.part]
        if self.part in ('WOOD', 'TWIGS'):
            # What is on screen: the Wood, or its one-part view.
            target = wood_shown_obj(tree)
        elif not _visible(target):
            target = None
        # A hidden part stays hidden (the eyes at the top decide that):
        # only the tab changes, the selection stays on something visible.
        if target is None or context.mode != 'OBJECT':
            return {'FINISHED'}
        _select_only(context, target)
        _last_active = target.session_uid   # don't let the sync undo it
        return {'FINISHED'}


def _validate_leaves(leaves, wood, context):
    """Leaves-specific checks on the evaluated leaves mesh: UV layers
    present, UVMap2.V = the WOOD's max Z, UVMap3 = (0,1), color
    (0.001, 0.001, B, 1)."""
    res = []
    m = find_group_mod(leaves, _uv.GEONODE_LEAVES_NAME)
    if m is None:
        return [('FAIL', "No Leaves UV modifier.")]
    if leaves.modifiers[-1] != m:
        res.append(('WARN', "Leaves UV isn't last in the modifier stack."))
    dg = context.evaluated_depsgraph_get()
    wz = max((wood.matrix_world @ v.co).z for v in wood.data.vertices) \
        if wood and len(wood.data.vertices) else None
    ev = leaves.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        names = [u.name for u in me.uv_layers]
        for n in ("UVMap1", "UVMap2", "UVMap3"):
            res.append(('OK' if n in names else 'FAIL',
                        f"{n} {'present' if n in names else 'MISSING'}."))
        if "UVMap2" in names and len(me.loops):
            vs = {round(d.vector[1], 4) for d in me.uv_layers["UVMap2"].uv}
            if len(vs) != 1:
                res.append(('FAIL', f"UVMap2.V not constant ({len(vs)} values)."))
            elif wz is not None:
                v = next(iter(vs))
                # Leaves sample the wood in leaves-local space.
                local_wz = wz - leaves.matrix_world.translation.z
                ok = abs(v - local_wz) < 1e-3
                res.append(('OK' if ok else 'WARN',
                            f"UVMap2.V = {v:.4f} (tree max Z in leaves "
                            f"space {local_wz:.4f})."
                            + ("" if ok else " Keep the leaves object's "
                               "origin at the tree's origin.")))
        if "UVMap3" in names and len(me.loops):
            ok = all(abs(d.vector[0]) < 1e-5 and abs(d.vector[1] - 1) < 1e-5
                     for d in me.uv_layers["UVMap3"].uv)
            res.append(('OK' if ok else 'FAIL', "UVMap3 = (0, 1)."
                        if ok else "UVMap3 is not (0, 1)."))
        ca = me.color_attributes.get("Attribute")
        if ca is None:
            res.append(('FAIL', "No 'Attribute' color."))
        else:
            bad = sum(1 for d in ca.data
                      if abs(d.color[0] - 0.001) > 0.006
                      or abs(d.color[1] - 0.001) > 0.006
                      or abs(d.color[3] - 1) > 0.006)
            res.append(('OK' if bad == 0 else 'FAIL',
                        "Color = (0.001, 0.001, B, 1)." if bad == 0 else
                        f"{bad} color values aren't (0.001, 0.001, B, 1)."))
    finally:
        ev.to_mesh_clear()
    return res


class ARANTOOLS_OT_TreeValidate(Operator):
    """Check the Wood mesh (and the leaves, if set) against the UV /
vertex-color encoding. Summary in the info bar, full report on the
clipboard and in the console"""
    bl_idname  = "arantools.tree_validate"
    bl_label   = "Validate Tree"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        t = tree_of(active_obj(context))
        return t is not None and wood_of(t) is not None

    def execute(self, context):
        from . import tree_inspect as _ti
        tree = tree_of(active_obj(context))
        lines, worst = [], 'OK'
        rank = {'OK': 0, 'WARN': 1, 'FAIL': 2}
        wood = wood_of(tree)
        leaves = leaves_obj_of(tree)
        checks = [(wood, _ti._validate_tree_uvs(wood, context))]
        if leaves is not None:
            checks.append((leaves, _validate_leaves(leaves, wood, context)))
        for o, results in checks:
            lines.append(f"=== {o.name} ===")
            for level, msg in results:
                lines.append(f"[{level:>4}] {msg}")
                if rank.get(level, 0) > rank[worst]:
                    worst = level
        text = "\n".join(lines)
        print(text)
        context.window_manager.clipboard = text
        n_fail = sum(1 for l in lines if l.startswith("[FAIL"))
        n_warn = sum(1 for l in lines if l.startswith("[WARN"))
        self.report({'ERROR' if worst == 'FAIL' else
                     'WARNING' if worst == 'WARN' else 'INFO'},
                    f"Tree check: {n_fail} fail, {n_warn} warn "
                    "(report on clipboard).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeLeafReseed(Operator):
    """Roll a new random seed (the leaves update live)"""
    bl_idname  = "arantools.tree_leaf_reseed"
    bl_label   = "New Random Seed"
    bl_options = {'REGISTER', 'UNDO'}

    target: bpy.props.EnumProperty(items=(('CLUMPS', "Clumps", ""),
                                          ('CARDS', "Cards", ""),
                                          ('TWIGS', "Twigs", "")))

    def execute(self, context):
        import random as _r
        p = context.scene.arantools_tree_branch
        if self.target == 'CLUMPS':
            p.leaf_clump_seed = _r.randint(0, 99999)
        elif self.target == 'TWIGS':
            p.leaf_twig_seed = _r.randint(0, 99999)
        else:
            p.leaf_card_seed = _r.randint(0, 99999)
        return {'FINISHED'}


# Everything the Twigs tab shows (not the seed, the method or the
# target / guide objects): what "Defaults" puts back.
TWIG_PROPS = (
    "leaf_clump_density", "leaf_twig_margin", "leaf_twig_center",
    "leaf_twig_amount", "leaf_attach_min", "leaf_attach_max",
    "leaf_branch_attach_min", "leaf_branch_attach_max",
    "leaf_twig_spread", "leaf_pine_tier_fit", "leaf_twig_levels", "leaf_twig_split",
    "leaf_twig_branch_from", "leaf_twig_radius", "leaf_twig_radius_random",
    "leaf_twig_tip", "leaf_twig_out", "leaf_twig_arc", "leaf_twig_droop",
    "leaf_twig_wiggle", "leaf_twig_noise_size", "leaf_twig_segments",
    "leaf_twig_direction_mode", "leaf_twig_pine_start",
    "leaf_twig_trunk_turn_random", "leaf_twig_trunk_lift_random",
    "leaf_twig_branch_fan", "leaf_twig_branch_turn_random", "leaf_twig_branch_lift_random",
    "leaf_twig_dir_branch", "leaf_twig_dir_up", "leaf_twig_dir_point",
    "leaf_twig_dir_curves", "leaf_twig_length", "leaf_twig_length_random",
    "wood_twig_material_below",
)


class ARANTOOLS_OT_TreeTwigDefaults(Operator):
    """Put every setting of the Twigs tab back to its default for this
tree (the seed, the materials and the direction objects stay)"""
    bl_idname  = "arantools.tree_twig_defaults"
    bl_label   = "Twig Defaults"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        p = context.scene.arantools_tree_branch
        n = 0
        for name in TWIG_PROPS:
            if name in p.bl_rna.properties and p.is_property_set(name):
                p.property_unset(name)
                n += 1
        tree = tree_of(_tb.active_obj(context))
        if tree is not None:
            rebuild_tree(tree, p)
            remember(tree, p)
        self.report({'INFO'}, "Twig settings back to defaults (%d changed)."
                    % n)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeToggleVolume(Operator):
    """Show or hide the leaf volume's wireframe. While shown you can edit
its shape and the leaf cards follow live"""
    bl_idname  = "arantools.tree_toggle_volume"
    bl_label   = "Show / Hide Leaf Volume"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = tree_of(active_obj(context))
        return t is not None and volume_of(t) is not None

    def execute(self, context):
        tree = tree_of(active_obj(context))
        msg = toggle_part(context, tree, 'VOLUME')
        if msg:
            self.report({'WARNING'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeMakeNormalsMesh(Operator):
    bl_idname = "arantools.tree_make_normals_mesh"
    bl_label = "Make Normals Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.EnumProperty(items=(
        ('COPY', "Copy", "A plain copy of the leaf volume to edit freely"),
        ('GENERATE', "Generate", "Derived from the volume before its "
         "modifiers: subdivided, islands scaled, remeshed low-res, "
         "displaced with noise. Follows volume edits live")),
        default='COPY')

    @classmethod
    def description(cls, context, properties):
        if properties.mode == 'GENERATE':
            return ("Generate a Normals Mesh from the leaf volume (before "
                    "its modifiers): subdivide, scale the islands, remesh "
                    "low-res from the bounding box, displace with noise. "
                    "It follows the volume live; only the leaf shading "
                    "reads it")
        return ("Make a Normals Mesh: a copy of the leaf volume that only "
                "shapes the leaf shading. Edit it freely (sculpt, smooth, "
                "inflate); the leaves keep their place and take their soft "
                "normals from it")

    @classmethod
    def poll(cls, context):
        t = tree_of(_tb.active_obj(context))
        return t is not None and volume_of(t) is not None

    def execute(self, context):
        tree = tree_of(_tb.active_obj(context))
        vol = volume_of(tree)
        cur = normals_mesh_of(tree)
        if self.mode == 'GENERATE' and cur is not None \
                and cur.get(NORMALS_OF_KEY) == tree and cur != vol \
                and cur.mode == 'OBJECT':
            nm = cur                         # regenerate in place
        else:
            nm = vol.copy()
            nm.data = vol.data.copy()
            nm.name = f"{tree.name}_NormalsMesh"
            for k in list(nm.keys()):
                del nm[k]
            nm.parent = None
            for c in vol.users_collection:
                c.objects.link(nm)
            nm.matrix_world = vol.matrix_world.copy()
        nm[NORMALS_OF_KEY] = tree
        if self.mode == 'GENERATE':
            _ngen.setup(nm, vol, set_mod_input)
        else:
            if _ngen.GENERATED_KEY in nm.keys():
                del nm[_ngen.GENERATED_KEY]
        nm.display_type = 'WIRE'
        nm.hide_render = True
        tree.arantools_tree_normals_mesh = nm
        context.scene.arantools_tree_branch.leaf_normal_source = 'MESH'
        try:
            nm.hide_set(False)
        except RuntimeError:
            pass
        ensure_tree_collection(tree)
        self.report({'INFO'}, f"{nm.name}: " + (
            "tweak it in Normals (it follows the volume)"
            if self.mode == 'GENERATE' else "edit it to shape the shading"))
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDrawGuides(Operator):
    """Make an empty curve for Direction Guides and start drawing it: draw
strokes in the direction the leaves should grow (each stroke's direction
counts, so draw from the branch outward). Leave Edit Mode when done"""
    bl_idname  = "arantools.tree_draw_guides"
    bl_label   = "Draw Guides"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = tree_of(active_obj(context))
        return (t is not None and volume_of(t) is not None
                and context.mode == 'OBJECT')

    def execute(self, context):
        tree = tree_of(active_obj(context))
        g = guides_of(tree)
        if g is None or g.type != 'CURVE':
            cu = bpy.data.curves.new(f"{tree.name}_LeafGuides", 'CURVE')
            cu.dimensions = '3D'
            g = bpy.data.objects.new(cu.name, cu)
            for c in tree.users_collection:
                c.objects.link(g)
            g.parent = tree
            g.matrix_parent_inverse.identity()
            g.show_in_front = True
            tree.arantools_tree_leaf_guides = g
        for o in context.selected_objects:
            o.select_set(False)
        g.hide_set(False)
        g.select_set(True)
        context.view_layer.objects.active = g
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            bpy.ops.wm.tool_set_by_id(name="builtin.draw")
            ts = context.scene.tool_settings.curve_paint_settings
            ts.depth_mode = 'SURFACE'     # strokes land on the leaves
        except Exception:
            pass
        self.report({'INFO'}, "Draw strokes the way the leaves should grow, "
                    "then leave Edit Mode (Tab).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeRemove(Operator):
    """Delete the generated Wood object and untag the skeleton. The
skeleton, its attributes and the leaves mesh are kept"""
    bl_idname  = "arantools.tree_remove"
    bl_label   = "Remove Tree (keep skeleton)"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return tree_of(active_obj(context)) is not None

    def execute(self, context):
        tree = tree_of(active_obj(context))
        wood = tree.arantools_tree_wood
        _remove_woodviews(tree)
        if wood is not None:
            mesh = wood.data
            bpy.data.objects.remove(wood)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        tree.arantools_tree_wood = None
        _remove_debug_obj(tree)
        lv = tree.arantools_tree_leaves
        if lv is not None and lv.get(_lg.LEAVES_OF_KEY) == tree:
            mesh = lv.data
            bpy.data.objects.remove(lv)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        vol = tree.arantools_tree_leaf_volume
        if vol is not None:
            vol.hide_render = False
            vol.display_type = 'TEXTURED'
            if in_scene(vol):
                vol.hide_set(False)
            if _lg.VOLUME_OF_KEY in vol.keys():
                del vol[_lg.VOLUME_OF_KEY]
        _strip_old_modifiers(tree)
        if TREE_KEY in tree.keys():
            del tree[TREE_KEY]
        context.view_layer.objects.active = tree
        self.report({'INFO'}, "Tree removed; skeleton kept.")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeRebuildAllGroups(Operator):
    """Rebuild the Leaves UV node group from the addon's current
definition. Manual edits inside the group are lost"""
    bl_idname  = "arantools.tree_rebuild_all_groups"
    bl_label   = "Rebuild Leaves Node Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ng = _uv._ensure_leaves_geonode_group(rebuild=True)
        ng[GROUP_VER_KEY] = GROUP_VERSIONS.get(ng.name, 1)
        self.report({'INFO'}, "Rebuilt the Leaves UV node group.")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSetRootHere(Operator):
    """Use the selected vertex as the trunk base (Edit Mode on the
skeleton, one vertex selected). The tree rebuilds when you leave Edit
Mode"""
    bl_idname  = "arantools.tree_set_root_here"
    bl_label   = "Set Root From Selection"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        return (obj is not None and obj.type == 'MESH'
                and obj.mode == 'EDIT')

    def execute(self, context):
        obj = active_obj(context)
        r = bpy.ops.arantools.tree_set_root_from_selection()
        if 'FINISHED' not in r:
            return {'CANCELLED'}
        if ROOT_AUTO_KEY in obj.data.keys():
            del obj.data[ROOT_AUTO_KEY]
        if is_tree(obj):
            bpy.ops.arantools.tree_make()
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def _draw_root_row(layout, obj):
    mesh = obj.data
    root = _tb.get_root_vert_index(mesh)
    row = layout.row(align=True)
    if root is None:
        row.label(text="Root: picked on Make Tree", icon='RADIOBUT_OFF')
    else:
        auto = " (auto)" if mesh.get(ROOT_AUTO_KEY) else ""
        row.label(text=f"Root: vertex #{root}{auto}", icon='RADIOBUT_ON')
    sub = row.row(align=True)
    sub.operator("arantools.tree_set_root_here", text="", icon='EYEDROPPER')
    sub2 = sub.row(align=True)
    sub2.enabled = root is not None
    sub2.operator("arantools.tree_select_root", text="",
                  icon='RESTRICT_SELECT_OFF')
    sub2.operator("arantools.tree_clear_root", text="", icon='X')


def _draw_taper(layout, props):
    box = layout.box()
    head = box.row(align=True)
    head.prop(props, "show_settings", text="", emboss=False,
              icon='TRIA_DOWN' if props.show_settings else 'TRIA_RIGHT')
    head.label(text="Taper Curves", icon='FCURVE')
    if not props.show_settings:
        return
    if any(_tb.get_taper_curve_node(n) is None
           for n in (_tb.CURVE_TRUNK, _tb.CURVE_BRANCH, _tb.CURVE_ROOT)):
        box.operator("arantools.tree_ensure_taper_curves",
                     text="Create Taper Curves", icon='FCURVE')
    else:
        box.label(text="X: base → tip   Y: radius multiplier")
        for label_text, curve_name in (("Trunk",    _tb.CURVE_TRUNK),
                                       ("Branches", _tb.CURVE_BRANCH),
                                       ("Roots",    _tb.CURVE_ROOT)):
            sub = box.column()
            sub.label(text=label_text)
            sub.template_curve_mapping(
                _tb.get_taper_curve_node(curve_name), "mapping")
    col = box.column(align=True)
    col.prop(props, "preserve_radius")
    col.prop(props, "preserve_tilt")


def _draw_advanced(layout, tree, props):
    box = layout.box()
    head = box.row(align=True)
    head.prop(props, "show_advanced", text="", emboss=False,
              icon='TRIA_DOWN' if props.show_advanced else 'TRIA_RIGHT')
    head.label(text="Advanced", icon='PREFERENCES')
    if not props.show_advanced:
        return
    col = box.column(align=True)
    col.operator("arantools.tree_rebuild_all_groups", icon='FILE_REFRESH')
    col.operator("arantools.tree_fix_uv_order",
                 text="Fix UV Layer Order (selected)", icon='UV_DATA')
    if tree is not None:
        col.operator("arantools.tree_remove", icon='TRASH')

    ref = box.column(align=True)
    ref.label(text="Wood encoding (face corner):", icon='UV_DATA')
    ref.label(text="UVMap  = bark (U around, V along)")
    ref.label(text=f"UVMap1 = (base_x, base_y + {_gen.PIVOT_Y_OFFSET:g})")
    ref.label(text="UVMap2 = (base_z, tree_max_z)")
    ref.label(text="UVMap3 = (0, 1)")
    ref.label(text="Color trunk  = (0.0001, 0, 0, 1)")
    ref.label(text="Color branch = (0.001, 0, 0, branch_t)")
    ref.label(text="Leaves: pivots from nearest tip,")
    ref.label(text="  Color = (0.001, 0.001, random², 1)")


TABS = (('SKELETON', "Skeleton", 'BONE_DATA'),
        ('WOOD', "Wood", 'MESH_CYLINDER'),
        ('TWIGS', "Twigs", 'OUTLINER_OB_CURVES'),
        ('LEAVES', "Leaves", 'OUTLINER_OB_POINTCLOUD'),
)

# Top row for every tree (generated or from manual meshes)
MODES = (('EDIT', "Edit", 'EDITMODE_HLT'), ('EXPORT', "Export", 'EXPORT'),
         ('DEBUG', "Debug", 'VIEWZOOM'))


def draw_mode_row(layout, props):
    row = layout.row(align=True)
    row.scale_y = 1.45
    row.prop(props, "tree_mode", expand=True)


def part_kind(obj):
    """Which tab an object belongs to, or None."""
    if obj is None:
        return None
    if is_tree(obj):
        return 'SKELETON'
    if is_tree(obj.get(WOOD_OF_KEY)) or is_tree(obj.get(_sculpt.SCULPT_OF_KEY)):
        return 'WOOD'
    sk = obj.get(WOODVIEW_OF_KEY)
    if is_tree(sk):
        return 'TWIGS' if part_shown(sk, 'TWIGS') else 'WOOD'
    if tree_of(obj) is not None:
        return 'LEAVES'
    return None


def _draw_tabs(layout, props):
    row = layout.row(align=True)
    row.scale_y = 1.3
    for key, label, icon in TABS:
        op = row.operator("arantools.tree_select_part", text=label,
                          icon=icon, depress=(props.tree_tab == key))
        op.part = key


# ── Stack blocks: every generator step is a collapsible box, like a
# modifier (triangle, icon, name, on/off switch), in pipeline order. ──

def _stack_block(layout, props, flag, title, icon, enable=None):
    """One block of the stack. -> (header row, body column or None when
    collapsed). `enable` = (data, attr): on/off checkbox in the header;
    off greys the body."""
    box = layout.box()
    head = box.row(align=True)
    is_open = getattr(props, flag, True)
    head.prop(props, flag, text="", icon_only=True, emboss=False,
              icon='DOWNARROW_HLT' if is_open else 'RIGHTARROW')
    on = True
    if enable is not None:
        data, attr = enable
        on = bool(getattr(data, attr))
    lab = head.row(align=True)
    lab.active = on
    lab.label(text=title, icon=icon)
    if enable is not None:
        head.prop(data, attr, text="")
    if not is_open:
        return head, None
    body = box.column()
    body.active = on
    return head, body


def _seed_row(layout, props, attr, target):
    row = layout.row(align=True)
    row.prop(props, attr, text="Seed")
    row.operator("arantools.tree_leaf_reseed", text="",
                 icon='FILE_REFRESH').target = target


def _leaf_volume_pick(box, tree):
    """Volume picker + eye. False when there is no volume yet (no
    generator settings to show)."""
    vol = volume_of(tree)
    row = box.row(align=True)
    row.prop(tree, "arantools_tree_leaf_volume", text="Volume")
    if tree.arantools_tree_leaf_volume is not None and vol is None:
        box.label(text="That volume was deleted: pick another one.",
                  icon='ERROR')
    if vol is not None:
        shown = volume_shown(tree)
        row.operator("arantools.tree_toggle_volume", text="",
                     icon='HIDE_OFF' if shown else 'HIDE_ON')
        return True
    box.operator("arantools.tree_leaves_from_selection",
                 icon='RESTRICT_SELECT_OFF')
    col = box.column(align=True)
    col.label(text="Pick the blob mesh that shows where")
    col.label(text="the leaves go: it turns into a wireframe")
    col.label(text="and fills with leaf cards in its shape.")
    own = leaves_obj_of(tree)
    if own is not None:
        box.label(text=f"Using your own leaf mesh '{own.name}'.",
                  icon='INFO')
    return False


def _leaf_volume_body(box, tree, props):
    """Counts, method / style, fit, leaf material (a volume is picked)."""
    lv = leaves_obj_of(tree)
    if lv is None:
        box.label(text="Leaves object missing: click Recalculate.",
                  icon='ERROR')
    else:
        box.label(text=f"{lv.get('arantools_clumps', 0)} clumps, "
                       f"{lv.get('arantools_cards', 0)} cards, "
                       f"{lv.get('arantools_twigs', 0)} twigs",
                  icon='CHECKMARK')
    col = box.column(align=True)
    col.prop(props, "leaf_style", text="Style")
    row = box.row(align=True)
    row.prop(props, "leaf_fit_tree")
    if lv is not None and props.leaf_fit_tree and "arantools_leaf_size" in lv:
        size = lv["arantools_leaf_size"]
        row.label(text=f"{size:.1f} m tree: sizes ×{size / _lg.REF_SIZE:.2f}")
    source = tree.arantools_leaf_card_mesh
    if source and tree.arantools_use_card_material and any(_lc.face_materials(source)):
        box.label(text="Using card face materials", icon='MATERIAL')
    else:
        box.prop(tree, "arantools_mat_leaves", text="Leaf Material")
        if not tree.arantools_autumn:
            box.prop(tree, "arantools_leaf_color", text="Leaf Color")
            box.prop(tree, "arantools_leaf_tint", text="Tint Strength", slider=True)


def _leaf_debug_body(box, props):
    box.prop(props, "leaf_debug", text="Show")
    if props.leaf_debug == 'SPHERES':
        src = props.leaf_normal_source
        if src in ('CLUMPS', 'HOLDERS', 'RANDOM', 'CENTER'):
            box.label(text="Spheres shown instead of the leaves.",
                      icon='INFO')
        else:
            box.label(text="This Normals source has no spheres.",
                      icon='ERROR')
    elif props.leaf_debug != 'FINAL':
        box.label(text="Wire overlay on top of the leaves (not rendered).",
                  icon='INFO')
    else:
        box.label(text="Pick a step to see it as a wire overlay.")


VIS_PARTS = (('SKELETON', "Skeleton"), ('TRUNK', "Trunk"),
             ('TWIGS', "Twigs"), ('LEAVES', "Leaves"), ('VOLUME', "Volume"))


def tree_vert_counts(tree):
    """(total, wood, leaves) vertex counts of the generated meshes. Read
    straight from the mesh data (a stored length, no evaluation), so the
    panel can show it on every redraw and it is never out of date."""
    n = []
    for o in (wood_of(tree), leaves_obj_of(tree)):
        try:
            n.append(len(o.data.vertices)
                     if o is not None and o.type == 'MESH' else 0)
        except ReferenceError:
            n.append(0)
    return n[0] + n[1], n[0], n[1]


def _vert_count_row(layout, tree):
    total, wood, leaves = tree_vert_counts(tree)
    row = layout.row()
    row.label(text=f"{total:,} verts", icon='VERTEXSEL')
    sub = row.row()
    sub.alignment = 'RIGHT'
    sub.active = False
    sub.label(text=f"wood {wood:,}  ·  leaves {leaves:,}")


def _visibility_row(layout, tree):
    """One eye button per part, independent (top of the Tree panel),
    under the tree's total vertex count."""
    _vert_count_row(layout, tree)
    row = layout.row(align=True)
    parts = VIS_PARTS
    if normals_mesh_of(tree) is not None:
        parts = parts + (('NORMALS', "Normals"),)
    for part, label in parts:
        shown = part_shown(tree, part)
        sub = row.row(align=True)
        if part == 'VOLUME':
            sub.enabled = volume_of(tree) is not None
        elif part == 'LEAVES':
            sub.enabled = leaves_obj_of(tree) is not None
        elif part in ('TRUNK', 'TWIGS'):
            sub.enabled = wood_of(tree) is not None
        sub.operator("arantools.tree_toggle_part", text=label,
                     icon='HIDE_OFF' if shown else 'HIDE_ON',
                     depress=shown).part = part


def _leaf_head(box, tree, props):
    """Volume picker, counts, method / style, debug (the Leaves card).
    False when there is no volume yet."""
    if not _leaf_volume_pick(box, tree):
        return False
    _leaf_volume_body(box, tree, props)
    _autumn.draw(box, tree)
    _leaf_debug_body(box, props)
    return True


def _clumps_title(props):
    if props.leaf_style == 'CLUMPS':
        return "Clumps"
    return "Clumps (hidden helpers)"


def _leaf_clumps(cb, props):
    blob = props.leaf_style == 'CLUMPS'
    if not blob:
        cb.label(text="Invisible in this style: they only shade")
        cb.label(text="the cards and are where the twigs end.")
    _seed_row(cb, props, "leaf_clump_seed", 'CLUMPS')
    col = cb.column(align=True)
    col.prop(props, "leaf_clump_density")
    col.prop(props, "leaf_clump_scale")
    if blob:
        col.prop(props, "leaf_hemisphere_cut")
        r = col.row(align=True)
        r.prop(props, "leaf_clump_noise")
        r.prop(props, "leaf_clump_noise_scale")
    col = cb.column(align=True)
    col.label(text="Randomness")
    r = col.row(align=True)
    r.prop(props, "leaf_clump_size_min")
    r.prop(props, "leaf_clump_size_max")
    r = col.row(align=True)
    r.prop(props, "leaf_clump_depth_min")
    r.prop(props, "leaf_clump_depth_max")
    col.prop(props, "leaf_clump_rot_random")


def _leaf_cards(kb, props):
    style = props.leaf_style
    pine = props.leaf_direction_mode == 'PINE'
    _seed_row(kb, props, "leaf_card_seed", 'CARDS')
    col = kb.column(align=True)
    col.prop(props, "leaf_twig_leaves")
    r = col.row(align=True)
    r.prop(props, "leaf_twig_start")
    if not pine:
        r.prop(props, "leaf_twig_leaf_angle")
    _leaf_spread(kb, props)
    col = kb.column(align=True)
    col.prop(props, "leaf_card_scale")
    col.prop(props, "leaf_card_scale_top")
    col.prop(props, "leaf_card_aspect")
    if style == 'CROSSED':
        col.prop(props, "leaf_quads_per_card")
        if not pine:
            col.prop(props, "leaf_card_spread")
    if style == 'SPRAYS':
        col.prop(props, "leaf_spray_cards")
        if not pine:
            col.prop(props, "leaf_spray_lift")
    if not pine:
        col.prop(props, "leaf_face_up")
    col = kb.column(align=True)
    col.label(text="Randomness")
    r = col.row(align=True)
    r.prop(props, "leaf_card_scale_min")
    r.prop(props, "leaf_card_scale_max")
    if not pine:
        col.prop(props, "leaf_card_rot_random")


def _leaf_normals(nb, tree, props):
    """Normals: where the soft normal comes from, how much it's used."""
    nb.prop(props, "leaf_normal_source", text="From")
    src = props.leaf_normal_source
    if src in ('CLUMPS', 'HOLDERS', 'RANDOM', 'CENTER'):
        r = nb.row(align=True)
        r.prop(props, "leaf_show_spheres")
        if src != 'CENTER':
            r.prop(props, "leaf_sphere_blend")
    col = nb.column(align=True)
    if src == 'HOLDERS':
        col.prop(props, "leaf_clump_scale", text="Sphere Size")
        r = col.row(align=True)
        r.prop(props, "leaf_clump_size_min")
        r.prop(props, "leaf_clump_size_max")
    elif src in ('CLUMPS', 'RANDOM'):
        r = col.row(align=True)
        r.prop(props, "leaf_normal_spheres")
        seed = r.row(align=True)
        seed.enabled = src == 'RANDOM' or props.leaf_normal_spheres > 1 or props.leaf_normal_noise > 0
        seed.prop(props, "leaf_normal_seed")
        if src == 'CLUMPS':
            col.label(text="Volume median" if props.leaf_normal_spheres == 1
                      else "Size fits each region of the volume")
    elif src == 'MESH':
        r = col.row(align=True)
        nm = normals_mesh_of(tree)
        r.prop(tree, "arantools_tree_normals_mesh", text="")
        if nm is not None:
            shown = part_shown(tree, 'NORMALS')
            r.operator("arantools.tree_toggle_part", text="",
                       icon='HIDE_OFF' if shown else 'HIDE_ON',
                       depress=shown).part = 'NORMALS'
        r = col.row(align=True)
        r.operator("arantools.tree_make_normals_mesh", text="Copy Volume",
                   icon='DUPLICATE').mode = 'COPY'
        r.operator("arantools.tree_make_normals_mesh", text="Generate",
                   icon='MOD_REMESH').mode = 'GENERATE'
        if nm is None:
            col.label(text="Pick a mesh, copy the volume or generate one.",
                      icon='INFO')
        mod = _ngen.generated_mod(nm)
        if mod is not None:
            g = nb.column(align=True)
            g.label(text="Generated from the volume (before modifiers)")
            draw_mod_input(g, mod, "Subdivisions")
            g.separator()
            draw_mod_input(g, mod, "Island Scale")
            r = g.row(align=True)
            draw_mod_input(r, mod, "Island Random", text="Random")
            draw_mod_input(r, mod, "Island Seed", text="Seed")
            g.separator()
            draw_mod_input(g, mod, "Resolution", text="Remesh Resolution")
            g.separator()
            r = g.row(align=True)
            draw_mod_input(r, mod, "Noise")
            draw_mod_input(r, mod, "Noise Size", text="Size")
            r = g.row(align=True)
            draw_mod_input(r, mod, "Noise Detail", text="Detail")
            draw_mod_input(r, mod, "Noise Seed", text="Seed")
    col = nb.column(align=True)
    r = col.row(align=True)
    r.prop(props, "leaf_normal_noise")
    r.prop(props, "leaf_normal_noise_scale", text="Size")
    if src not in ('CLUMPS', 'RANDOM') and props.leaf_normal_noise > 0:
        col.prop(props, "leaf_normal_seed")
    col = nb.column(align=True)
    col.prop(props, "leaf_smooth_normals")
    col.prop(props, "leaf_normal_crown")


def _leaf_spread(kb, props):
    """Twigs First: how leaves are spread around the twigs."""
    kb.prop(props, "leaf_spread")
    m = props.leaf_spread
    col = kb.column(align=True)
    if m == 'VIRTUAL':
        r = col.row(align=True)
        r.prop(props, "leaf_virtual_along")
        r.prop(props, "leaf_virtual_out")
        col.prop(props, "leaf_virtual_random")
    elif m == 'FAN':
        col.prop(props, "leaf_virtual_count")
        r = col.row(align=True)
        r.prop(props, "leaf_virtual_length")
        r.prop(props, "leaf_virtual_angle")
    elif m == 'SCATTER':
        col.prop(props, "leaf_spread_radius")
    if m != 'TWIGS':
        kb.prop(props, "leaf_keep_inside")
    r = kb.row(align=True)
    r.prop(props, "leaf_on_branches")
    sub = r.row(align=True)
    sub.active = props.leaf_on_branches
    sub.prop(props, "leaf_branch_levels", text="Levels")


def _leaf_angle_controls(gb, props):
    gb.label(text="Final Random Angle")
    row = gb.row(align=True)
    row.prop(props, "leaf_final_random", text="Bottom", slider=True)
    row.prop(props, "leaf_final_random_top", text="Top", slider=True)
    gb.prop(props, "leaf_random_profile", text="")
    if props.leaf_random_profile == 'CURVE':
        node = _tb.get_taper_curve_node(_tb.CURVE_LEAF_ANGLE)
        if node:
            gb.template_curve_mapping(node, "mapping")
        else:
            gb.operator("arantools.tree_ensure_taper_curves", text="Create Angle Curve")


def _root_radius_controls(col, props):
    row = col.row(align=True)
    if props.root_follow_trunk:
        row.label(text=f"Root Radius  {props.base_radius * props.branch_start:.3f}")
    else:
        row.prop(props, "root_radius")
    row.prop(props, "root_follow_trunk", toggle=True)


def _leaf_guides(gb, tree, props):
    """Direction: what the leaves point along."""
    gb.prop(props, "leaf_direction_mode", text="Mode")
    if props.leaf_direction_mode == 'PINE':
        gb.prop(props, "leaf_pine_start", slider=True)
        _leaf_angle_controls(gb, props)
        return
    col = gb.column(align=True)
    col.prop(props, "leaf_dir_branch")
    col.prop(props, "leaf_dir_up")
    r = col.row(align=True)
    r.prop(props, "leaf_dir_point")
    r.prop(tree, "arantools_tree_leaf_target", text="")
    if props.leaf_dir_point != 0 and \
            getattr(tree, "arantools_tree_leaf_target", None) is None:
        gb.label(text="Pick a Target object (e.g. an Empty).", icon='INFO')
    gb.label(text="Curves", icon='CURVE_BEZCURVE')
    row = gb.row(align=True)
    row.prop(tree, "arantools_tree_leaf_guides", text="")
    row.operator("arantools.tree_draw_guides", text="Draw",
                 icon='GREASEPENCIL')
    if guides_of(tree) is not None:
        col = gb.column(align=True)
        col.prop(props, "leaf_guide_strength", text="Curves")
        col.prop(props, "leaf_guide_reach")
    gb.prop(props, "leaf_card_from_base")
    _leaf_angle_controls(gb, props)


def _twig_count(tb, props):
    """The twig rule, in its order: spots in the volume → closest allowed
    point on the tree → fork (Twigs block)."""
    tb.operator("arantools.tree_twig_defaults", text="Defaults",
                icon='LOOP_BACK')
    if props.tree_tab == 'TWIGS':
        tb.prop(props, "show_twig_points", text="Show Points", toggle=True,
                icon='HIDE_OFF' if props.show_twig_points else 'HIDE_ON')
    _seed_row(tb, props, "leaf_twig_seed", 'TWIGS')
    col = tb.column(align=True)
    col.prop(props, "leaf_clump_density", text="Twig Density")
    col.prop(props, "leaf_twig_amount")
    col.prop(props, "leaf_twig_margin", slider=True)
    col.prop(props, "leaf_twig_center", slider=True)


def _twig_start(tb, props):
    col = tb.column(align=True)
    r = col.row(align=True)
    r.prop(props, "show_twig_range", toggle=True,
           icon='HIDE_OFF' if props.show_twig_range else 'HIDE_ON')
    for label, prefix in (("Trunk", "leaf_attach_"), ("Branches", "leaf_branch_attach_")):
        r = col.row(align=True)
        r.label(text=label)
        r.prop(props, prefix + "min", text="Min", slider=True)
        r.prop(props, prefix + "max", text="Max", slider=True)
    col.prop(props, "leaf_twig_spread")
    if props.leaf_direction_mode == 'PINE' or props.leaf_twig_direction_mode == 'PINE':
        col.prop(props, "leaf_pine_tier_fit")


def _twig_fork(tb, props):
    col = tb.column(align=True)
    col.prop(props, "leaf_twig_levels")
    sub = col.column(align=True)
    sub.active = props.leaf_twig_levels > 1
    sub.prop(props, "leaf_twig_split")
    sub.prop(props, "leaf_twig_branch_from")


def _twig_shape(tb, props):
    tb.label(text="Thickness")
    col = tb.column(align=True)
    col.prop(props, "leaf_twig_radius")
    col.prop(props, "leaf_twig_radius_random")
    col.prop(props, "leaf_twig_tip")
    if props.leaf_twig_direction_mode != 'PINE':
        tb.label(text="Bend")
        col = tb.column(align=True)
        col.prop(props, "leaf_twig_out")
        col.prop(props, "leaf_twig_arc")
        col.prop(props, "leaf_twig_droop")
        col.prop(props, "leaf_twig_droop_top")
    tb.label(text="Noise")
    col = tb.column(align=True)
    col.prop(props, "leaf_twig_noise_size")
    col.prop(props, "leaf_twig_wiggle")
    tb.prop(props, "leaf_twig_segments")


def _twig_direction(gb, tree, props):
    """Direction for the twigs: same mix as the leaves, own weights."""
    gb.prop(props, "leaf_twig_direction_mode", text="Mode")
    if props.leaf_twig_direction_mode == 'PINE':
        col = gb.column(align=True)
        col.label(text="From Trunk")
        col.prop(props, "leaf_twig_pine_start", slider=True)
        col.prop(props, "leaf_twig_trunk_turn_random", slider=True)
        col.prop(props, "leaf_twig_trunk_lift_random", slider=True)
        col = gb.column(align=True)
        col.label(text="From Branches")
        col.prop(props, "leaf_twig_branch_fan", slider=True)
        col.prop(props, "leaf_twig_branch_turn_random", slider=True)
        col.prop(props, "leaf_twig_branch_lift_random", slider=True)
        return
    col = gb.column(align=True)
    col.prop(props, "leaf_twig_dir_branch")
    col.prop(props, "leaf_twig_dir_up")
    col.prop(props, "leaf_twig_dir_up_top")
    r = col.row(align=True)
    r.prop(props, "leaf_twig_dir_point")
    r.prop(tree, "arantools_tree_leaf_target", text="")
    r = col.row(align=True)
    r.prop(props, "leaf_twig_dir_curves")
    r.prop(tree, "arantools_tree_leaf_guides", text="")
    r.operator("arantools.tree_draw_guides", text="", icon='GREASEPENCIL')


def _leaf_twigs(tb, props, switch=True):
    """All twig settings in one body (the Aran Tools editor card)."""
    _twig_count(tb, props)
    _twig_start(tb, props)
    _twig_fork(tb, props)
    _twig_shape(tb, props)


def _draw_twigs_stack(layout, tree, props):
    """Twig placement, shape, direction and material."""
    stack = layout.column()
    if volume_of(tree) is None:
        _leaf_volume_pick(stack, tree)
        return
    _h, b = _stack_block(stack, props, "ui_leaf_twigs", "Twigs",
                         'OUTLINER_OB_CURVES')
    if b is not None:
        _twig_count(b, props)
    for key, title, draw in (("ui_twig_start", "Start", _twig_start),
                             ("ui_twig_fork", "Forking", _twig_fork)):
        _h, b = _stack_block(stack, props, key, title, 'OUTLINER_OB_CURVES')
        if b is not None:
            draw(b, props)
    _h, b = _stack_block(stack, props, "ui_twig_shape", "Shape",
                         'CURVE_DATA')
    if b is not None:
        _twig_shape(b, props)
    _h, b = _stack_block(stack, props, "ui_twig_direction", "Direction",
                         'ORIENTATION_GIMBAL')
    if b is not None:
        _twig_direction(b, tree, props)
    _h, b = _stack_block(stack, props, "ui_twig_material", "Material",
                         'MATERIAL')
    if b is not None:
        b.prop(tree, "arantools_mat_twigs", text="Twig Material")
        b.prop(props, "wood_twig_material_below")


def _flutter_mod(tree):
    lv = leaves_obj_of(tree)
    if lv is None:
        return None
    return find_group_mod(lv, _uv.GEONODE_LEAVES_NAME)


def _leaf_flutter(box, tree):
    m = _flutter_mod(tree)
    if m is not None:
        draw_mod_input(box, m, "Random Blue Seed", text="Flutter Seed")


def _draw_leaves_box(layout, tree, props, context):
    """The Leaves tab: one block per generator step, in running order."""
    stack = layout.column()
    head, body = _stack_block(stack, props, "ui_leaf_volume", "Volume",
                              'MESH_ICOSPHERE')
    vol = volume_of(tree)
    if body is None and vol is not None:
        head.label(text=vol.name)
    has_vol = vol is not None
    if body is not None:
        has_vol = _leaf_volume_pick(body, tree)
        if has_vol:
            _leaf_volume_body(body, tree, props)
    elif not has_vol:
        stack.label(text="Open Volume and pick where the leaves go.",
                    icon='INFO')
    if not has_vol:
        return

    _autumn.draw(stack, tree)

    def cards():
        _h, b = _stack_block(
            stack, props, "ui_leaf_cards",
            "Leaves on Twigs", 'MESH_PLANE')
        if b is not None:
            _leaf_cards(b, props)

    def shapes():
        _h, b = _stack_block(stack, context.window_manager,
                             "arantools_ui_card_shapes",
                             "Card Shapes & UVs", 'UV')
        if b is not None:
            _lc.draw_block(b, tree, props, context)

    def normals():
        _h, b = _stack_block(stack, props, "ui_leaf_shading", "Normals",
                             'NORMALS_VERTEX')
        if b is not None:
            _leaf_normals(b, tree, props)

    def direction():
        _h, b = _stack_block(stack, props, "ui_leaf_direction", "Direction",
                             'ORIENTATION_GIMBAL')
        if b is not None:
            _leaf_guides(b, tree, props)

    steps = (cards, shapes, direction, normals)
    for step in steps:
        step()

    h, b = _stack_block(stack, props, "ui_leaf_debug", "Debug View",
                        'VIEWZOOM')
    if b is None:
        h.prop(props, "leaf_debug", text="")
    else:
        _leaf_debug_body(b, props)
    if _flutter_mod(tree) is not None:
        _h, b = _stack_block(stack, props, "ui_leaf_flutter", "Flutter",
                             'FORCE_WIND')
        if b is not None:
            _leaf_flutter(b, tree)


def _short_count(n):
    """12,345 → '12.3k' (the list rows are narrow)."""
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f}k"
    return f"{n / 1_000_000:.2f}M"


def _tree_icon(tree):
    """The tree collection's icon, in its outliner colour tag."""
    coll = tree_collection(tree)
    if coll is None:
        return 'OBJECT_DATA'
    tag = coll.color_tag                # 'NONE' or 'COLOR_01' … 'COLOR_08'
    if tag.startswith('COLOR_'):
        return 'COLLECTION_' + tag
    return 'OUTLINER_COLLECTION'


def _draw_tree_list(layout, context):
    """Trees in the scene: a name field (renames the tree, its parts and
    its collection) and a button that selects it."""
    from . import tree_data_only as _do
    trees = [o for o in context.scene.objects if is_tree(o)]
    ready = sorted((o for o in context.scene.objects if o.get("arantools_data_trunk")),
                   key=lambda o: o.name)
    dbg = context.scene.arantools_tree_data
    box = layout.box()
    head = box.row()
    head.label(text=f"Trees ({len(trees) + len(ready)})", icon='OUTLINER_OB_CURVES')
    head.prop(dbg, "show_debug", text="", icon='VIEWZOOM')
    if trees:
        total = sum(tree_vert_counts(t)[0] for t in trees)
        sub = head.row()
        sub.alignment = 'RIGHT'
        sub.active = False
        sub.label(text=f"{total:,} verts")
    if not trees and not ready:
        box.label(text="No trees yet: New Tree below.")
        return
    col = box.column(align=True)
    for t in ready:
        row = col.row(align=True)
        hidden = tree_hidden(context, t)
        name = row.row(align=True)
        name.active = not hidden
        name.prop(t, "name", text="", icon=_tree_icon(t))
        cnt = row.row(align=True)
        cnt.alignment = 'RIGHT'
        cnt.active = not hidden
        cnt.label(text=f"manual, {len(_do.leaves_of(t))} leaves")
        row.operator("arantools.tree_toggle_tree", text="",
                     icon='HIDE_ON' if hidden else 'HIDE_OFF',
                     depress=not hidden).tree_name = t.name
        row.operator("arantools.tree_debug_select", text="",
                     icon='RESTRICT_SELECT_OFF').name = t.name
        row.operator("arantools.tree_data_remove", text="",
                     icon='TRASH').tree_name = t.name
    for t in sorted(trees, key=lambda o: o.name):
        row = col.row(align=True)
        hidden = tree_hidden(context, t)
        name = row.row(align=True)
        name.active = not hidden        # greyed like in the outliner
        name.prop(t, "name", text="", icon=_tree_icon(t))
        cnt = row.row(align=True)
        cnt.alignment = 'RIGHT'
        cnt.active = not hidden
        cnt.label(text=_short_count(tree_vert_counts(t)[0]))
        row.operator("arantools.tree_toggle_tree", text="",
                     icon='HIDE_ON' if hidden else 'HIDE_OFF',
                     depress=not hidden).tree_name = t.name
        row.operator("arantools.tree_pick", text="",
                     icon='RESTRICT_SELECT_OFF').tree_name = t.name
        row.operator("arantools.tree_delete", text="",
                     icon='TRASH').tree_name = t.name
    if dbg.show_debug:
        from . import tree_debug as _dbg
        _dbg.draw(box.column(), context)


def _nothing_selected(context, obj):
    """Object Mode with no object selected: the panel is only the tree
    list + New Tree, even though Blender keeps an active object. Not when
    the active object is a hidden tree part (everything hidden): then the
    tree's controls, with its eye row, stay so it can be shown again."""
    if context.mode != 'OBJECT':
        return False
    if any(True for _o in context.view_layer.objects.selected):
        return False
    return obj is None or _visible(obj)


def draw_tree_panel(layout, context):
    from . import tree_lod as _lod
    if _mv.draw_active(layout, context):
        return                  # a tree is being moved: Apply / Cancel
    obj = active_obj(context)
    props = context.scene.arantools_tree_branch

    # Ready-made tree (trunk / leaves of one): its own tabs
    from . import tree_data_only as _do
    ready = _do.data_trunk_of(obj)
    if ready is not None:
        _do.draw_ready_tree(layout, context, ready)
        return

    if obj is None or obj.type != 'MESH' or _nothing_selected(context, obj):
        if obj is not None and not _nothing_selected(context, obj):
            _do.draw_make(layout, context)
        _draw_tree_list(layout, context)
        row = layout.row()
        row.scale_y = 1.8
        row.operator("arantools.tree_make", text="New Tree",
                     icon='ADD').new = True
        return

    tree = tree_of(obj)

    # ── Not a tree yet ───────────────────────────────────────────────────
    if tree is None:
        if len(obj.data.polygons) and obj.mode != 'EDIT':
            col = layout.column(align=True)
            trees = [o for o in context.scene.objects if is_tree(o)]
            if trees:
                col.label(text="Is this where a tree's leaves go?",
                          icon='OUTLINER_OB_GREASEPENCIL')
                for t in trees:
                    r = col.row()
                    r.scale_y = 1.4
                    r.operator("arantools.tree_use_as_leaves",
                               text=f"Grow Leaves Here for '{t.name}'",
                               icon='LINKED').tree_name = t.name
                col.separator()
            _do.draw_make(col, context)
            row = col.row()
            row.scale_y = 1.4
            row.operator("arantools.tree_make", text="Make New Tree",
                         icon='OUTLINER_OB_CURVES')
            col.label(text="Starts a new tree with a trunk, or select a",
                      icon='INFO')
            col.label(text="skeleton (vertices + edges only).")
            col.separator()
            col.operator("arantools.tree_new_skeleton",
                         text="New Tree Skeleton", icon='ADD')
            _draw_tree_list(layout, context)
            return
        row = layout.row()
        row.scale_y = 1.8
        row.operator("arantools.tree_make", text="Make Tree",
                     icon='OUTLINER_OB_CURVES')
        col = layout.column(align=True)
        col.prop(props, "base_radius", text="Trunk Radius")
        col.prop(props, "branch_start")
        _root_radius_controls(col, props)
        _draw_root_row(layout, obj)
        _draw_taper(layout, props)
        layout.operator("arantools.tree_new_skeleton",
                        text="New Tree Skeleton", icon='ADD')
        _draw_tree_list(layout, context)
        return

    # ── Tree: show / hide each part, then tabs ───────────────────────────
    _visibility_row(layout, tree)
    draw_mode_row(layout, props)
    if props.tree_mode == 'EXPORT':
        _lod.draw_lod_box(layout, tree, context, collapsible=False)
        layout.separator()
        layout.operator("arantools.tree_validate", icon='CHECKMARK')
        return
    if props.tree_mode == 'DEBUG':
        from . import tree_debug as _dbg
        _dbg.draw(layout, context, only=tree.name)
        return
    _draw_tabs(layout, props)
    tab = props.tree_tab
    if tab in ('LODS', 'DEBUG'):            # old panel state: now modes
        tab = 'SKELETON'
    missing = _draw_missing(layout, tree)
    if True:
        if not missing:
            row = layout.row(align=True)
            row.operator("arantools.tree_make", text="Recalculate",
                         icon='FILE_REFRESH')
            row.operator("arantools.tree_rescale", text="Rescale",
                         icon='FULLSCREEN_ENTER')
            _mv.draw_button(row)
        if tree.mode == 'EDIT':
            layout.label(text="Quick preview until you leave Edit Mode.",
                         icon='INFO')
        if missing:
            pass
        elif any(
                find_group_mod(tree, g) for g in _OLD_SKELETON_GROUPS):
            layout.label(text="Old setup: click Recalculate to upgrade.",
                         icon='ERROR')

    if tab == 'SKELETON':
        _draw_root_row(layout, tree)
        col = layout.column(align=True)
        col.prop(props, "base_radius", text="Trunk Radius")
        col.prop(props, "branch_start")
        _root_radius_controls(col, props)
        _skeleton_view(layout, tree, props)
        _skeleton_verts(layout, tree, props)
        _skeleton_knobs(layout, tree)
        _tiers.draw(layout, tree, props)
        _draw_taper(layout, props)
        _draw_advanced(layout, tree, props)

    elif tab == 'WOOD':
        _draw_wood_stack(layout, tree, props)

    elif tab == 'TWIGS':
        _draw_twigs_stack(layout, tree, props)

    elif tab == 'LEAVES':
        _draw_leaves_box(layout, tree, props, context)



def _wood_shape(layout, props):
    col = layout.column(align=True)
    col.prop(props, "wood_thickness")
    col.prop(props, "wood_sides")
    col = layout.column(align=True)
    col.prop(props, "wood_curve_smooth")
    col.prop(props, "wood_resample")
    col.prop(props, "wood_resample_branch")
    sub = col.row(align=True)
    # A Resolution places the rings; Smoothness is for what has none.
    sub.active = props.wood_resample <= 0 or props.wood_resample_branch <= 0
    sub.prop(props, "wood_subdiv")


def _draw_wood_stack(layout, tree, props):
    """The Wood tab as stack blocks: Shape, Junctions, Materials."""
    stack = layout.column()
    _h, b = _stack_block(stack, props, "ui_wood_shape", "Shape",
                         'MESH_CYLINDER')
    if b is not None:
        _wood_shape(b, props)
    _h, b = _stack_block(stack, props, "ui_wood_noise", "Noise",
                         'MOD_NOISE')
    if b is not None:
        _wood_noise(b, props)
    _h, b = _stack_block(stack, props, "ui_wood_twist", "Twist & Shape",
                         'MOD_SCREW')
    if b is not None:
        _wood_twist(b, props)
    _h, b = _stack_block(stack, props, "ui_wood_variety", "Variety",
                         'FORCE_TURBULENCE')
    if b is not None:
        _wood_variety(b, props)
    _h, b = _stack_block(stack, props, "ui_wood_knobs", "Knob Shape",
                         'MESH_CONE')
    if b is not None:
        _wood_knobs(b, tree, props)
    _h, b = _stack_block(stack, props, "ui_wood_junctions", "Junctions",
                         'MOD_BOOLEAN')
    if b is not None:
        _wood_junctions(b, props)
    _h, b = _stack_block(stack, props, "ui_wood_uvs", "UVs", 'UV')
    if b is not None:
        _wood_uvs(b, tree, props)
    _h, b = _stack_block(stack, props, "ui_wood_sculpt",
                         "Sculpt → Normal Map", 'SCULPTMODE_HLT')
    if b is not None:
        _sculpt.draw_sculpt(b, tree, props)
    _h, b = _stack_block(stack, props, "ui_wood_materials", "Materials",
                         'MATERIAL')
    if b is not None:
        _wood_materials_body(b, tree, props)


def _wood_uvs(box, tree, props):
    """Bark UVs (UVMap), then the sculpt atlas (UVMap4)."""
    box.label(text="Bark (UVMap)", icon='TEXTURE')
    col = box.column(align=True)
    col.prop(props, "wood_uv_mode", text="")
    col.prop(props, "wood_uv_around")
    if props.wood_uv_mode == 'ABSOLUTE':
        col.prop(props, "wood_uv_tile")
    else:
        col.prop(props, "wood_uv_scale")
    col = box.column(align=True)
    r = col.row(align=True)
    r.prop(props, "wood_uv_offset_u", text="Offset U")
    r.prop(props, "wood_uv_offset_v", text="V")
    col.prop(props, "wood_uv_random")
    box.prop(props, "wood_uv_match")
    box.separator()
    box.label(text="Sculpt Atlas (UVMap4)", icon='UV_DATA')
    box.prop(props, "wood_atlas_pad")


def _wood_variety(box, props):
    col = box.column(align=True)
    col.prop(props, "wood_radius_random")
    col = box.column(align=True)
    col.prop(props, "wood_wobble")
    sub = col.column(align=True)
    sub.active = props.wood_wobble > 0
    sub.prop(props, "wood_wobble_size")
    box.prop(props, "wood_variety_seed")


def _wood_twist(box, props):
    """Twist & shape: the cross-section (oval, lobes) and what turns."""
    col = box.column(align=True)
    col.prop(props, "wood_oval")
    sub = col.column(align=True)
    sub.active = props.wood_oval > 0
    sub.prop(props, "wood_oval_random")
    col = box.column(align=True)
    col.prop(props, "wood_lobes")
    sub = col.column(align=True)
    sub.active = props.wood_lobes > 0
    sub.prop(props, "wood_lobe_depth")
    sub.prop(props, "wood_lobe_sharp")
    sub.prop(props, "wood_lobe_random")
    col = box.column(align=True)
    col.prop(props, "wood_twist")
    sub = col.column(align=True)
    sub.active = props.wood_twist != 0
    sub.prop(props, "wood_twist_random")
    sub.row(align=True).prop(props, "wood_twist_dir", expand=True)
    r = sub.row(align=True)
    r.prop(props, "wood_twist_uv", text="Bark UVs", toggle=True)
    r.prop(props, "wood_twist_noise", text="Noise", toggle=True)
    box.label(text="Twister (cyan skeleton edges)", icon='MOD_SCREW')
    col = box.column(align=True)
    col.prop(props, "wood_twister_strands")
    col.prop(props, "wood_twister_size")
    col.prop(props, "wood_twister_spread")
    col.prop(props, "wood_twister_twist")
    col.prop(props, "wood_twister_pulse")
    col.prop(props, "wood_twister_random")
    col.prop(props, "wood_twister_sides")
    if (props.wood_twist and props.wood_oval <= 0
            and props.wood_lobes == 0 and props.wood_noise <= 0):
        box.label(text="Add Oval, Lobes or Noise to see the twist.",
                  icon='INFO')
    box.prop(props, "wood_variety_seed")


_MUL_ATTRS = (_tb.RADIUS_MUL_ATTR, _tb.TWIST_MUL_ATTR)


def _vert_muls_mesh(me):
    """Watcher signature part: the per-vertex Radius x / Twist x."""
    out = []
    for name in _MUL_ATTRS:
        a = me.attributes.get(name)
        if a is not None and a.domain == 'POINT' \
                and a.data_type == 'FLOAT':
            v = np.zeros(len(a.data), dtype=np.float32)
            a.data.foreach_get("value", v)
            out.append(hash(v.tobytes()))
    return tuple(out)


def _vert_muls_bm(bm):
    out = []
    for name in _MUL_ATTRS:
        lay = bm.verts.layers.float.get(name)
        if lay is not None:
            out.append(hash(np.array([v[lay] for v in bm.verts],
                                     dtype=np.float32).tobytes()))
    return tuple(out)


def _knob_vals_mesh(me):
    out = []
    for name in (_gen.KNOB_SIZE_ATTR, _gen.KNOB_STUB_ATTR):
        a = me.attributes.get(name)
        if a is not None and a.domain == 'EDGE':
            v = np.zeros(len(me.edges), dtype=np.float32)
            a.data.foreach_get("value", v)
            out.append(hash(v.tobytes()))
    return tuple(out)


def _knob_vals_bm(bm):
    out = []
    for name in (_gen.KNOB_SIZE_ATTR, _gen.KNOB_STUB_ATTR):
        lay = bm.edges.layers.float.get(name)
        if lay is not None:
            out.append(hash(tuple(e[lay] for e in bm.edges)))
    return tuple(out)


def _sel_knob_edges(create=None):
    """Edit Mode skeleton: (bmesh, selected knob edges, layer of `create`
    made if missing)."""
    obj = bpy.context.edit_object
    if obj is None or obj.type != 'MESH' or not obj.get("arantools_tree"):
        return None, [], None
    bm = bmesh.from_edit_mesh(obj.data)
    lay = None
    if create is not None:
        # Make the layer BEFORE collecting edges: a new layer frees the
        # BMEdge references taken earlier.
        lay = bm.edges.layers.float.get(create) \
            or bm.edges.layers.float.new(create)
    kl = bm.edges.layers.bool.get(_gen.KNOB_ATTR)
    edges = [e for e in bm.edges if e.select and _mark_flag(e, 'KNOB', kl)]
    return bm, edges, lay


def _knob_auto(bm, e, name):
    """What the generator makes for this knob edge when nothing is set:
    widest radius = branch radius at the knob × Thickness × Swell; length
    = Stub Length × that branch radius (≤ the edge)."""
    props = bpy.context.scene.arantools_tree_branch
    rl = bm.verts.layers.float.get("radius")
    r = max((v[rl] for v in e.verts), default=0.0) if rl is not None \
        else 0.0
    r = max(r, 1e-4) * props.wood_thickness
    if name == _gen.KNOB_SIZE_ATTR:
        return r * max(0.3, props.wood_knob_swell)
    return min(e.calc_length(), props.wood_knob_stub * r)


def _knob_get(name):
    bm, edges, _l = _sel_knob_edges()
    if not edges:
        return 0.0
    lay = bm.edges.layers.float.get(name)
    v = edges[0][lay] if lay is not None else 0.0
    return v if v > 0 else _knob_auto(bm, edges[0], name)


def _knob_set(name, value):
    bm, edges, lay = _sel_knob_edges(create=name)
    if not edges or lay is None:
        return
    for e in edges:
        e[lay] = value
    bmesh.update_edit_mesh(bpy.context.edit_object.data,
                           loop_triangles=False, destructive=False)


def _knob_mask(me, kind='KNOB'):
    """Object Mode: bool per edge, the kind's attribute or display flag
    (knob: seam, twister: sharp)."""
    n = len(me.edges)
    m = np.zeros(n, dtype=bool)
    name = _gen.KNOB_ATTR if kind == 'KNOB' else _gen.TWISTER_ATTR
    a = me.attributes.get(name)
    if a is not None and a.domain == 'EDGE':
        a.data.foreach_get("value", m)
    f = np.zeros(n, dtype=bool)
    if kind == 'KNOB':
        me.edges.foreach_get("use_seam", f)
    else:
        sa = me.attributes.get("sharp_edge")
        if sa is not None and sa.domain == 'EDGE':
            sa.data.foreach_get("value", f)
    return m | f


def _knob_count(tree, kind='KNOB'):
    me = tree.data
    if tree.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(me)
        name = _gen.KNOB_ATTR if kind == 'KNOB' else _gen.TWISTER_ATTR
        lay = bm.edges.layers.bool.get(name)
        return sum(1 for e in bm.edges if _mark_flag(e, kind, lay))
    return int(_knob_mask(me, kind).sum())


def _skeleton_view(layout, tree, props):
    """Skeleton tab: how the skeleton is drawn while it's edited."""
    box = layout.box()
    row = box.row(align=True)
    row.prop(props, "skel_view_show", text="Clear Skeleton View",
             icon='HIDE_OFF' if props.skel_view_show else 'HIDE_ON')
    row.operator("arantools.tree_edit_skeleton",
                 text="Restore Edit" if tree.mode == 'EDIT' else "Edit",
                 icon='EDITMODE_HLT')
    if props.skel_view_show:
        box.prop(props, "skel_view_dim", slider=True)
        row = box.row(align=True)
        row.prop(props, "ui_skel_view", text="Sizes", emboss=False,
                 icon='TRIA_DOWN' if props.ui_skel_view else 'TRIA_RIGHT')
        if props.ui_skel_view:
            col = box.column(align=True)
            col.prop(props, "skel_view_width")
            col.prop(props, "skel_view_point_size")
            col.prop(props, "skel_view_sel_size")
            col.prop(props, "skel_view_ring")
            col.prop(props, "skel_view_outline")
            col = box.column(align=True)
            col.prop(props, "skel_view_persp", slider=True)
            col.prop(props, "skel_view_shade", slider=True)
            col.prop(props, "skel_view_hidden", slider=True)
        if tree.mode != 'EDIT':
            box.label(text="Shown on top of the wood in Edit Mode.",
                      icon='INFO')


def _skeleton_verts(layout, tree, props):
    """Skeleton tab (Edit Mode): Push In / Out, Radius x and Twist x of
    the selected vertices."""
    if tree.mode != 'EDIT':
        return
    box = layout.box()
    n = _skv.selected_count()
    box.label(text=f"Selected vertices: {n}" if n
              else "Select skeleton vertices", icon='VERTEXSEL')
    col = box.column(align=True)
    col.enabled = n > 0
    row = col.row(align=True)
    row.scale_y = 1.3
    row.operator("arantools.tree_push_view", text="Push In / Out (View)",
                 icon='EMPTY_SINGLE_ARROW')
    wm = bpy.context.window_manager
    col.separator()
    for name, prop, which in (
            (_tb.RADIUS_MUL_ATTR, "arantools_vert_radius_mul", 'RADIUS'),
            (_tb.TWIST_MUL_ATTR, "arantools_vert_twist_mul", 'TWIST')):
        row = col.row(align=True)
        row.prop(wm, prop)
        row.operator("arantools.tree_vert_mul_reset", text="",
                     icon='LOOP_BACK').which = which
        if n > 1 and _skv.muls_differ(name):
            row.label(text="", icon='ERROR')
    if props.wood_twist == 0.0 and _skv.mul_get(_tb.TWIST_MUL_ATTR) != 1.0:
        box.label(text="Twist x scales Wood → Twist (now 0).", icon='INFO')
    box.operator("arantools.tree_select_multiplied", icon='RESTRICT_SELECT_OFF')


def _skeleton_knobs(layout, tree):
    """Skeleton tab: mark knob (red) and twister (cyan) edges."""
    box = layout.box()
    box.label(text="Mark Edges (select them in Edit Mode)", icon='EDGESEL')
    for kind, label, color, icon in (
            ('KNOB', "Knob", "red", 'MESH_CONE'),
            ('TWISTER', "Twister", "cyan", 'MOD_SCREW')):
        n = _knob_count(tree, kind)
        row = box.row(align=True)
        op = row.operator("arantools.tree_knob_mark",
                          text=f"{label} ({n})" if n else label, icon=icon)
        op.kind, op.clear = kind, False
        op = row.operator("arantools.tree_knob_mark", text="",
                          icon='REMOVE')
        op.kind, op.clear = kind, True
        row.operator("arantools.tree_knob_select", text="",
                     icon='RESTRICT_SELECT_OFF').kind = kind
    box.label(text="Knob = cut stub (red), Twister = braided "
              "strands (cyan).", icon='INFO')
    # Per-knob size: the selected knob edges (Edit Mode).
    if tree.mode == 'EDIT':
        _bm, edges, _l = _sel_knob_edges()
        if edges:
            wm = bpy.context.window_manager
            col = box.column(align=True)
            col.label(text=f"Selected knob(s): {len(edges)}",
                      icon='MESH_CONE')
            col.prop(wm, "arantools_knob_size")
            col.prop(wm, "arantools_knob_stub")
            col.operator("arantools.tree_knob_auto", icon='LOOP_BACK')
        else:
            box.label(text="Select a knob edge to set its own size.",
                      icon='RESTRICT_SELECT_OFF')


def _wood_knobs(box, tree, props):
    n = _knob_count(tree)
    box.label(text=f"{n} knob edge(s), marked on the Skeleton tab." if n
              else "Mark knob edges on the Skeleton tab.", icon='INFO')
    col = box.column(align=True)
    col.prop(props, "wood_knob_stub")
    col.prop(props, "wood_knob_length")
    col.prop(props, "wood_knob_swell")
    col.prop(props, "wood_knob_dome")
    col.prop(props, "wood_knob_random")


_MARK_KINDS = (('KNOB', "Knob", "The branch ends at the edge in a cut "
                 "stub (drawn red: seam)"),
               ('TWISTER', "Twister", "The branch is built from braided "
                "strands (drawn cyan: sharp)"))


def _mark_flag(e, kind, lay):
    """Is bmesh edge e marked as `kind` (attribute or its display flag)?"""
    if kind == 'KNOB':
        return e.seam or (lay is not None and e[lay])
    return (not e.smooth) or (lay is not None and e[lay])


def _show_marks(context):
    for area in context.screen.areas if context.screen else ():
        if area.type == 'VIEW_3D':
            for sp in area.spaces:
                if sp.type == 'VIEW_3D':
                    sp.overlay.show_edge_seams = True
                    sp.overlay.show_edge_sharp = True


def _edit_skeleton(context, tree, select_mode='EDGE'):
    if (tree.mode == 'EDIT' and context.edit_object == tree
            and len(context.objects_in_mode) == 1):
        return True
    if context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    # Even an active skeleton can be unselected, or selected together
    # with its generated meshes. Never edit those meshes alongside it.
    _select_only(context, tree)
    if select_mode == 'VERT':
        context.tool_settings.mesh_select_mode = (True, False, False)
    bpy.ops.object.mode_set(mode='EDIT')
    _sync_skeleton_edit(context, tree)
    if select_mode and select_mode != 'VERT':
        bpy.ops.mesh.select_mode(type=select_mode)
    _show_marks(context)
    return False


class ARANTOOLS_OT_TreeKnobMark(Operator):
    """Mark (or clear) the selected skeleton edges. Knob: the branch ends
at that edge in a short swollen cut stub, still welded (red). Twister: the
branch is built from braided strands, still one mesh (cyan). Enters Edit
Mode on the skeleton if needed"""
    bl_idname = "arantools.tree_knob_mark"
    bl_label = "Mark Skeleton Edges"
    bl_options = {'REGISTER', 'UNDO'}

    clear: bpy.props.BoolProperty(name="Clear", default=False)
    kind: bpy.props.EnumProperty(name="Kind", items=_MARK_KINDS,
                                 default='KNOB')

    @classmethod
    def poll(cls, context):
        return tree_of(context.active_object) is not None

    def execute(self, context):
        tree = tree_of(context.active_object)
        if not _edit_skeleton(context, tree):
            self.report({'INFO'}, "Select the edges, then click again.")
            return {'FINISHED'}
        bm = bmesh.from_edit_mesh(tree.data)
        name = _gen.KNOB_ATTR if self.kind == 'KNOB' else _gen.TWISTER_ATTR
        lay = bm.edges.layers.bool.get(name) \
            or bm.edges.layers.bool.new(name)
        on = not self.clear
        n = 0
        for e in bm.edges:
            if e.select:
                e[lay] = on
                if self.kind == 'KNOB':
                    e.seam = on              # drawn red in Edit Mode
                else:
                    e.smooth = not on        # sharp: drawn cyan
                n += 1
        _show_marks(context)
        bmesh.update_edit_mesh(tree.data, loop_triangles=False,
                               destructive=False)
        if not n:
            self.report({'WARNING'}, "Select skeleton edges first.")
            return {'CANCELLED'}
        self.report({'INFO'}, f"{'Cleared' if self.clear else 'Marked'} "
                    f"{n} {self.kind.lower()} edge(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeEditSkeleton(Operator):
    """Edit only the skeleton in vertex mode. Restore Edit also activates
the Move tool. With no selection, pick the root or first visible vertex"""
    bl_idname = "arantools.tree_edit_skeleton"
    bl_label = "Edit Skeleton"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return tree_of(active_obj(context)) is not None

    def execute(self, context):
        tree = tree_of(active_obj(context))
        if not tree.visible_get():
            self.report({'WARNING'}, "Show the skeleton first (eye row).")
            return {'CANCELLED'}
        restore = tree.mode == 'EDIT'
        _edit_skeleton(context, tree, select_mode='VERT')
        if tuple(context.tool_settings.mesh_select_mode) != (True, False, False):
            bpy.ops.mesh.select_mode(type='VERT')
        bm = bmesh.from_edit_mesh(tree.data)
        if not any(v.select and not v.hide for v in bm.verts):
            root = _tb.get_root_vert_index(tree.data)
            pick = next((v for v in bm.verts if not v.hide and v.index == root),
                        None)
            if pick is None:
                pick = next((v for v in bm.verts if not v.hide), None)
            if pick is None:
                self.report({'WARNING'}, "No visible vertices. Use Alt+H to reveal hidden points.")
            else:
                pick.select_set(True)
                bm.select_history.add(pick)
                bm.select_flush_mode()
                bmesh.update_edit_mesh(tree.data, loop_triangles=False, destructive=False)
        area = context.area
        if area and area.type == 'VIEW_3D':
            space = area.spaces.active
            space.show_gizmo = space.show_gizmo_tool = True
            space.overlay.show_overlays = True
            if restore:
                bpy.ops.wm.tool_set_by_id(name="builtin.move")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeKnobAuto(bpy.types.Operator):
    """Give the selected knob(s) back their automatic radius and length
(from Wood → Knob Shape)"""
    bl_idname = "arantools.tree_knob_auto"
    bl_label = "Automatic Size"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return bool(_sel_knob_edges()[1])

    def execute(self, context):
        for name in (_gen.KNOB_SIZE_ATTR, _gen.KNOB_STUB_ATTR):
            bm, edges, lay = _sel_knob_edges()
            lay = bm.edges.layers.float.get(name)
            if lay is not None:
                for e in edges:
                    e[lay] = 0.0
        bmesh.update_edit_mesh(context.edit_object.data,
                               loop_triangles=False, destructive=False)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeKnobSelect(Operator):
    """Select the knob / twister edges of the skeleton (Edit Mode)"""
    bl_idname = "arantools.tree_knob_select"
    bl_label = "Select Marked Edges"
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(name="Kind", items=_MARK_KINDS,
                                 default='KNOB')

    @classmethod
    def poll(cls, context):
        return tree_of(context.active_object) is not None

    def execute(self, context):
        tree = tree_of(context.active_object)
        _edit_skeleton(context, tree)
        bpy.ops.mesh.select_mode(type='EDGE')
        bm = bmesh.from_edit_mesh(tree.data)
        name = _gen.KNOB_ATTR if self.kind == 'KNOB' else _gen.TWISTER_ATTR
        lay = bm.edges.layers.bool.get(name)
        for v in bm.verts:
            v.select = False
        for e in bm.edges:
            e.select = _mark_flag(e, self.kind, lay)
        _show_marks(context)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(tree.data, loop_triangles=False,
                               destructive=False)
        return {'FINISHED'}


def _wood_noise(box, props):
    box.prop(props, "wood_noise")
    sub = box.column(align=True)
    sub.active = props.wood_noise > 0
    sub.prop(props, "wood_noise_scale")
    sub.prop(props, "wood_noise_stretch")
    sub.prop(props, "wood_noise_detail")
    sub.prop(props, "wood_noise_seed")
    if props.wood_noise > 0 and props.wood_resample > 0:
        if props.wood_resample > props.wood_noise_scale:
            box.label(text="Lower Trunk Resolution for finer bumps.",
                      icon='INFO')
    elif props.wood_noise > 0 and props.wood_subdiv < 2:
        box.label(text="Raise Smoothness for finer bumps.", icon='INFO')


def _wood_junctions(box, props):
    box.prop(props, "wood_weld")
    sub = box.column(align=True)
    sub.prop(props, "wood_flare_length")
    sub.prop(props, "wood_weld_segments")
    sub.prop(props, "wood_flare")
    sub = box.column(align=True)
    sub.active = props.wood_weld
    r = sub.row(align=True)
    r.prop(props, "wood_spread_top", text="Spread Top")
    r.prop(props, "wood_spread_bottom", text="Bottom")
    sub.prop(props, "wood_normal_blend")
    box.prop(props, "wood_connect")
    sub = box.column()
    sub.active = props.wood_connect
    sub.prop(props, "wood_weld_smooth")
    sub.prop(props, "wood_junction_blend")


# ============================================================================
# Aran Tools editor: every group of settings is its own card (tools_window.py)
# ============================================================================

def _ctx_tree(context):
    obj = active_obj(context)
    if obj is None or obj.type != 'MESH':
        return None
    return tree_of(obj)


def _tree_card(fn):
    """A card that needs the active tree: draw(layout, tree, props, context)."""
    def draw(layout, context):
        tree = _ctx_tree(context)
        if tree is None:
            layout.label(text="Select the tree.", icon='INFO')
            return
        fn(layout, tree, context.scene.arantools_tree_branch, context)
    return draw


def missing_parts(tree):
    """Generated parts the artist deleted (the skeleton is still there)."""
    out = []
    if wood_of(tree) is None:
        out.append("Wood")
    if volume_of(tree) is not None and leaves_obj_of(tree) is None:
        out.append("Leaves")
    return out


def _draw_missing(layout, tree):
    """Big Rebuild Tree button when generated meshes were deleted."""
    missing = missing_parts(tree)
    if not missing:
        return False
    box = layout.box()
    box.alert = True
    box.label(text=f"{' and '.join(missing)} deleted.", icon='ERROR')
    row = box.row()
    row.scale_y = 1.6
    row.operator("arantools.tree_make", text="Rebuild Tree",
                 icon='FILE_REFRESH')
    box.label(text="Makes them again from the skeleton and settings.")
    return True


def _card_main(layout, tree, props, context):
    if _mv.draw_active(layout, context):
        return
    _visibility_row(layout, tree)
    _draw_tabs(layout, props)
    missing = _draw_missing(layout, tree)
    if not missing:
        row = layout.row()
        row.scale_y = 1.4
        row.operator("arantools.tree_make", text="Recalculate",
                     icon='FILE_REFRESH')
        row.operator("arantools.tree_rescale", text="Rescale",
                     icon='FULLSCREEN_ENTER')
        _mv.draw_button(row)
    if tree.mode == 'EDIT':
        layout.label(text="Quick preview until you leave Edit Mode.",
                     icon='INFO')
    if missing:
        pass
    elif any(find_group_mod(tree, g) for g in _OLD_SKELETON_GROUPS):
        layout.label(text="Old setup: click Recalculate to upgrade.", icon='ERROR')
    layout.operator("arantools.tree_validate", icon='CHECKMARK')
    layout.operator("arantools.tree_new_skeleton", text="New Tree Skeleton", icon='ADD')


def _card_skeleton(layout, tree, props, context):
    _draw_root_row(layout, tree)
    col = layout.column(align=True)
    col.prop(props, "base_radius", text="Trunk Radius")
    col.prop(props, "branch_start")
    _root_radius_controls(col, props)
    col = layout.column(align=True)
    col.prop(props, "preserve_radius")
    col.prop(props, "preserve_tilt")
    _skeleton_knobs(layout, tree)
    _tiers.draw(layout, tree, props)


def _card_taper(curve_name):
    def draw(layout, tree, props, context):
        node = _tb.get_taper_curve_node(curve_name)
        if node is None:
            layout.operator("arantools.tree_ensure_taper_curves",
                            text="Create Taper Curves", icon='FCURVE')
            return
        layout.label(text="X: base → tip   Y: radius multiplier")
        layout.template_curve_mapping(node, "mapping")
    return draw


def _card_wood(layout, tree, props, context):
    _wood_shape(layout, props)
    _wood_materials(layout.box(), tree, props)


def _wood_materials(box, tree, props):
    box.label(text="Materials", icon='MATERIAL')
    _wood_materials_body(box, tree, props)


def _wood_materials_body(box, tree, props):
    col = box.column(align=True)
    col.prop(tree, "arantools_mat_trunk", text="Trunk")
    _sculpt.draw_normal_toggle(col, tree)
    col.prop(tree, "arantools_mat_twigs", text="Twigs")
    box.prop(props, "wood_twig_material_below")


def _card_leaves(layout, tree, props, context):
    if _leaf_head(layout, tree, props):
        _leaf_flutter(layout, tree)


def _card_lods(layout, tree, props, context):
    from . import tree_lod as _lod
    _lod.draw_lod_box(layout, tree, context, collapsible=False)


def _card_advanced(layout, tree, props, context):
    col = layout.column(align=True)
    col.operator("arantools.tree_rebuild_all_groups", icon='FILE_REFRESH')
    col.operator("arantools.tree_fix_uv_order",
                 text="Fix UV Layer Order (selected)", icon='UV_DATA')
    col.operator("arantools.tree_remove", icon='TRASH')


def window_cards(context):
    """[(card id, label, draw(layout, context), kind)] for the editor.

    No tree selected: one card with the Make Tree UI. A tree: one card per
    group of settings, the leaf generator's only once a volume is picked."""
    tree = _ctx_tree(context)
    if tree is None:
        return [("setup", "Tree", draw_tree_panel, '')]
    cards = [
        ("main", "Tree", 'OUTLINER_OB_CURVES', _card_main),
        ("skeleton", "Skeleton", 'BONE_DATA', _card_skeleton),
        ("taper_trunk", "Taper: Trunk", 'FCURVE', _card_taper(_tb.CURVE_TRUNK)),
        ("taper_branch", "Taper: Branches", 'FCURVE', _card_taper(_tb.CURVE_BRANCH)),
        ("taper_root", "Taper: Roots", 'FCURVE', _card_taper(_tb.CURVE_ROOT)),
        ("wood", "Wood", 'MESH_CYLINDER', _card_wood),
        ("junctions", "Wood: Junctions", 'MESH_CYLINDER',
         lambda layout, tree, props, context: _wood_junctions(layout, props)),
        ("wood_noise", "Wood: Noise", 'MOD_NOISE',
         lambda layout, tree, props, context: _wood_noise(layout, props)),
        ("wood_twist", "Wood: Twist & Shape", 'MOD_SCREW',
         lambda layout, tree, props, context: _wood_twist(layout, props)),
        ("wood_variety", "Wood: Variety", 'FORCE_TURBULENCE',
         lambda layout, tree, props, context: _wood_variety(layout, props)),
        ("wood_knobs", "Wood: Knob Shape", 'MESH_CONE',
         lambda layout, tree, props, context:
         _wood_knobs(layout, tree, props)),
        ("wood_uvs", "Wood: UVs", 'UV',
         lambda layout, tree, props, context:
         _wood_uvs(layout, tree, props)),
        ("wood_sculpt", "Wood: Sculpt", 'SCULPTMODE_HLT',
         lambda layout, tree, props, context:
         _sculpt.draw_sculpt(layout, tree, props)),
        ("leaves", "Leaves", 'OUTLINER_OB_POINTCLOUD', _card_leaves),
    ]
    if volume_of(tree) is not None:
        # Same bodies as the panel's stack blocks, in generator order.
        kards = ("leaf_cards", "Leaves on Twigs", 'MESH_PLANE',
                 lambda layout, tree, props, context:
                 _leaf_cards(layout, props))
        shapes = ("leaf_card_shapes", "Leaves: Card Shapes & UVs", 'UV',
                  lambda layout, tree, props, context:
                  _lc.draw_block(layout, tree, props, context))
        normals = ("leaf_shading", "Leaves: Normals", 'NORMALS_VERTEX',
                   lambda layout, tree, props, context:
                   _leaf_normals(layout, tree, props))
        guides = ("leaf_guides", "Leaves: Direction", 'ORIENTATION_GIMBAL',
                  lambda layout, tree, props, context:
                  _leaf_guides(layout, tree, props))
        twigs = ("leaf_twigs", "Twigs", 'OUTLINER_OB_CURVES',
                 lambda layout, tree, props, context:
                 _leaf_twigs(layout, props))
        tdir = ("twig_direction", "Twigs: Direction", 'ORIENTATION_GIMBAL',
                lambda layout, tree, props, context:
                _twig_direction(layout, tree, props))
        cards += [twigs, tdir]
        cards += [kards, shapes, guides, normals]
    cards += [("lods", "LODs", 'MOD_DECIM', _card_lods),
              ("advanced", "Advanced", 'PREFERENCES', _card_advanced)]
    # The main card is pinned: always top left.
    return [(cid, label, _tree_card(fn), '', {'icon': icon, 'pin': cid == "main"})
            for cid, label, icon, fn in cards]


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_OT_TreeKnobMark,
    ARANTOOLS_OT_TreeKnobSelect,
    ARANTOOLS_OT_TreeKnobAuto,
    ARANTOOLS_OT_TreeMake,
    ARANTOOLS_OT_TreeLeavesFromSelection,
    ARANTOOLS_OT_TreeUseAsLeaves,
    ARANTOOLS_OT_TreeSelectPart,
    ARANTOOLS_OT_TreeValidate,
    ARANTOOLS_OT_TreeLeafReseed,
    ARANTOOLS_OT_TreeTwigDefaults,
    ARANTOOLS_OT_TreeToggleVolume,
    ARANTOOLS_OT_TreeDrawGuides,
    ARANTOOLS_OT_TreeMakeNormalsMesh,
    ARANTOOLS_OT_TreeTogglePart,
    ARANTOOLS_OT_TreePick,
    ARANTOOLS_OT_TreeToggleTree,
    ARANTOOLS_OT_TreeDelete,
    ARANTOOLS_OT_TreeRemove,
    ARANTOOLS_OT_TreeRebuildAllGroups,
    ARANTOOLS_OT_TreeSetRootHere,
    ARANTOOLS_OT_TreeEditSkeleton,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    _ts.register()
    bpy.types.WindowManager.arantools_knob_size = bpy.props.FloatProperty(
        name="Knob Radius", description="Radius of the selected knob(s) "
        "at their widest, in scene units. Shows the automatic size until "
        "you change it (Wood → Knob Shape sets the automatic one)",
        min=0.0, soft_max=100.0, subtype='DISTANCE', unit='LENGTH',
        get=lambda self: _knob_get(_gen.KNOB_SIZE_ATTR),
        set=lambda self, v: _knob_set(_gen.KNOB_SIZE_ATTR, v))
    bpy.types.WindowManager.arantools_knob_stub = bpy.props.FloatProperty(
        name="Knob Length", description="How far the selected knob(s) "
        "stick out along their edge before the cut, in scene units",
        min=0.0, soft_max=200.0, subtype='DISTANCE', unit='LENGTH',
        get=lambda self: _knob_get(_gen.KNOB_STUB_ATTR),
        set=lambda self, v: _knob_set(_gen.KNOB_STUB_ATTR, v))
    bpy.types.WindowManager.arantools_vert_radius_mul = \
        bpy.props.FloatProperty(
            name="Radius ×", description="Thickness multiplier of the "
            "selected skeleton vertices (on top of Trunk Radius, Branch "
            "Start and the taper curves). Child branches keep their own "
            "size: select them too to scale them",
            min=0.0, soft_max=4.0, step=5,
            get=lambda self: _skv.mul_get(_tb.RADIUS_MUL_ATTR),
            set=lambda self, v: _skv.mul_set(_tb.RADIUS_MUL_ATTR, v))
    bpy.types.WindowManager.arantools_vert_twist_mul = \
        bpy.props.FloatProperty(
            name="Twist ×", description="Twist speed multiplier at the "
            "selected skeleton vertices (× Wood → Twist & Shape → Twist; "
            "blends along the branch). 0 = no twist there, negative turns "
            "the other way",
            soft_min=-4.0, soft_max=4.0, step=5,
            get=lambda self: _skv.mul_get(_tb.TWIST_MUL_ATTR),
            set=lambda self, v: _skv.mul_set(_tb.TWIST_MUL_ATTR, v))
    bpy.types.Object.arantools_tree_leaves = bpy.props.PointerProperty(
        name="Leaves Object",
        description="The separate mesh your leaves are generated on. It "
                    "gets the Leaves UV modifier (last in its stack) with "
                    "this tree's Wood as its Trunk, so leaves sway with "
                    "their nearest branch",
        type=bpy.types.Object,
        poll=_leaves_poll,
        update=_leaves_update,
    )
    bpy.types.Object.arantools_tree_leaf_volume = bpy.props.PointerProperty(
        name="Leaf Volume",
        description="Blob mesh that shows where the leaves go. It shows "
                    "as a wireframe and is filled with leaf cards in its shape",
        type=bpy.types.Object,
        poll=_volume_poll,
        update=_volume_update,
    )
    bpy.types.Object.arantools_tree_leaf_guides = bpy.props.PointerProperty(
        name="Direction Guides",
        description="Curves you draw (a Curve, hair Curves or an edge "
                    "mesh): every leaf card turns to follow the direction "
                    "the nearest curves run, blended between them",
        type=bpy.types.Object,
        poll=_guides_poll,
        update=_guides_update,
    )
    for attr, label, desc in (
            ("arantools_mat_trunk", "Trunk Material",
             "Material for the trunk and branches of the Wood"),
            ("arantools_mat_twigs", "Twigs Material",
             "Material for the leaf twigs (and small branches, see Small "
             "Branches)"),
            ("arantools_mat_leaves", "Leaves Material",
             "Material for the generated leaf cards")):
        setattr(bpy.types.Object, attr, bpy.props.PointerProperty(
            name=label, description=desc, type=bpy.types.Material,
            update=_materials_update))
    bpy.types.Object.arantools_leaf_color = bpy.props.FloatVectorProperty(
        name="Leaf Color", subtype='COLOR', size=3, min=0, max=1,
        default=(0.24, 0.5, 0.08), update=_leaf_color_update,
        description="Preview color for shaders reading the LeafColor attribute")
    bpy.types.Object.arantools_leaf_tint = bpy.props.FloatProperty(
        name="Tint Strength", subtype='FACTOR', min=0, max=1, default=1.0,
        update=_leaf_color_update, description="Zero restores the original material")
    bpy.types.Object.arantools_tree_normals_mesh = bpy.props.PointerProperty(
        name="Normals Mesh", description="A mesh that only shapes the "
                    "leaf shading (Normals From: Normals Mesh)",
        type=bpy.types.Object,
        poll=lambda self, o: o.type == 'MESH',
    )
    bpy.types.Object.arantools_tree_leaf_target = bpy.props.PointerProperty(
        name="Target", description="Toward Point: the leaves point toward "
                    "(or away from) this object",
        type=bpy.types.Object,
    )
    bpy.types.Object.arantools_tree_wood = bpy.props.PointerProperty(
        name="Wood Object",
        description="The generated wood mesh of this tree",
        type=bpy.types.Object,
    )
    _autumn.register(_leaf_color_update)
    _skv.register()
    _lc.register()
    _rs.register()
    _mv.register()
    _tiers.register()
    _start_watcher()


def unregister():
    _tiers.unregister()
    _mv.unregister()
    _rs.unregister()
    _lc.unregister()
    _skv.unregister()
    _autumn.unregister()
    for name in ("arantools_knob_size", "arantools_knob_stub",
                 "arantools_vert_radius_mul", "arantools_vert_twist_mul"):
        if hasattr(bpy.types.WindowManager, name):
            delattr(bpy.types.WindowManager, name)
    _stop_watcher()
    del bpy.types.Object.arantools_tree_wood
    del bpy.types.Object.arantools_tree_leaf_volume
    del bpy.types.Object.arantools_tree_leaf_guides
    del bpy.types.Object.arantools_tree_leaf_target
    del bpy.types.Object.arantools_tree_normals_mesh
    for attr in ("arantools_mat_trunk", "arantools_mat_twigs",
                 "arantools_mat_leaves"):
        delattr(bpy.types.Object, attr)
    del bpy.types.Object.arantools_leaf_color
    del bpy.types.Object.arantools_leaf_tint
    del bpy.types.Object.arantools_tree_leaves
    _ts.unregister()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
