"""Color clusters. LeafColor previews a per-card palette in Blender.
UVMap5 carries the final palette coordinate and the underlying branch signal.
The branch signal is stored inverted in V for Unreal's texture origin.
"""
import json

import bpy
import numpy as np

from . import tree_branch as _tb
from . import tree_leaves_gen as _lg


def _enabled(obj):
    return bool(obj.get("arantools_autumn", obj.name.lower().startswith("autumntree")))


def _set_enabled(obj, value):
    obj["arantools_autumn"] = bool(value)


def _nearest(tree, pts):
    """Older meshes and Cards First have no recorded twig parent.
    Find the closest hand-drawn above-ground segment in skeleton space."""
    mesh = tree.data
    root = _tb.get_root_vert_index(mesh)
    if root is None or not 0 <= root < len(mesh.vertices):
        return np.zeros(len(pts), dtype=np.int32)
    paths = _tb.build_branches(mesh, root)
    co = [v.co.copy() for v in mesh.vertices]
    roots = _tb.root_branch_ids(paths, co, root)
    best = np.full(len(pts), np.inf)
    ids = np.zeros(len(pts), dtype=np.int32)
    for path in paths:
        if path["id"] in roots:
            continue
        indices = list(path["vert_indices"])
        if path["entry_vert_idx"] >= 0:
            indices.insert(0, path["entry_vert_idx"])
        for i, j in zip(indices, indices[1:]):
            d = np.asarray(co[j] - co[i])
            delta = pts - co[i][:]
            f = np.clip((delta @ d) / max(d @ d, 1e-12), 0., 1.)
            delta -= d * f[:, None]
            dist = np.einsum("ij,ij->i", delta, delta)
            hit = dist < best
            ids[hit], best[hit] = path["id"], dist[hit]
    return ids


def _gradient(tree, branch, centers, span):
    """Map card centres to the fixed three-stop UV ramp before export."""
    coord = branch
    axis = tree.aran_cluster_axis
    if axis != 'BRANCH':
        if axis == 'RADIAL':
            field = np.linalg.norm(centers[:, :2], axis=1)
        else:
            field = centers[:, 'XYZ'.index(axis)]
        extent = float(np.ptp(field))
        spatial = ((field - field.min()) / extent if extent > 1e-8 else .5)
        coord = branch + (spatial - branch) * tree.aran_cluster_mix
    if tree.aran_autumn_noise:
        # Positive offsets move the patch pattern along the local axis.
        points = centers / span - np.asarray(tree.aran_cluster_offset)
        noise = _lg._noise_vec(points, tree.aran_autumn_size, tree.aran_autumn_seed)
        coord = coord + tree.aran_autumn_noise * noise[:, 0]
    coord = np.clip(.5 + (coord - .5 + tree.aran_autumn_bias) /
                    tree.aran_cluster_width, 0., 1.)
    if tree.aran_cluster_reverse:
        coord = 1. - coord
    # Remap the middle stop back to .5 so the Unreal ramp stays fixed.
    mid = tree.aran_cluster_mid
    high = coord >= mid
    f = np.where(high, (coord - mid) / (1. - mid), coord / mid)
    if tree.aran_cluster_interp == 'SMOOTH':
        f = f * f * (3. - 2. * f)
    elif tree.aran_cluster_interp == 'HARD':
        f = (f >= .5).astype(float)
    return .5 * (high.astype(float) + f)


def card_branches(tree, me):
    """(card per loop, branch id per card, card centres, loop vertex index)."""
    count = len(me.polygons)
    face = np.arange(count, dtype=np.int32)
    cards = me.attributes.get("card_id")
    if cards and cards.domain == 'FACE':
        cards.data.foreach_get("value", face)
    _, face = np.unique(face, return_inverse=True)
    sizes = np.empty(count, dtype=np.int32)
    me.polygons.foreach_get("loop_total", sizes)
    card = np.repeat(face, sizes)
    vi = np.empty(len(card), np.int32)
    me.loops.foreach_get("vertex_index", vi)
    xyz = np.empty((len(me.vertices), 3), np.float32)
    me.vertices.foreach_get("co", xyz.ravel())
    centers = np.column_stack([np.bincount(card, weights=axis[vi])
                               for axis in xyz.T]) / np.bincount(card)[:, None]
    attr = me.attributes.get("LeafBranch")
    if attr is not None:
        parents = np.empty(count, np.int32)
        attr.data.foreach_get("value", parents)
        ids = np.empty(len(centers), np.int32)
        ids[face] = parents
        missing = ids < 0
        if missing.any():
            ids[missing] = _nearest(tree, centers[missing])
    else:
        ids = _nearest(tree, centers)
    return card, ids, centers, vi, xyz


def branch_random(ids, salt=0xB4A):
    """0..1 per branch id, stable: pruning one branch keeps the others."""
    unique, inverse = np.unique(ids, return_inverse=True)
    return np.array([np.random.default_rng([salt, int(i)]).random()
                     for i in unique])[inverse]


def _reserve_uvs(me, key, upto):
    """UVMap1..upto-1 placeholders so UVMap<upto> lands at its index."""
    owned = int(me.get(key, 0))
    for i in range(1, upto + 1):
        name = f"UVMap{i}"
        if not me.uv_layers.get(name):
            me.uv_layers.new(name=name, do_init=False)
            owned |= 1 << i
    me[key] = owned
    return owned


def write_branch_uv(tree, me):
    """UVMap6 = the branch each leaf card grew from, on EVERY generated tree:
    U = a random 0..1 per branch (randomise colour per branch in the
    shader), V = the branch's order 0..1. One value for the whole card."""
    if not len(me.polygons) or not len(me.loops):
        return
    card, ids, *_ = card_branches(tree, me)
    rnd = branch_random(ids)
    unique, inverse = np.unique(ids, return_inverse=True)
    order = inverse / max(len(unique) - 1, 1)
    owned = _reserve_uvs(me, "aran_branch_uv", 6)
    if not owned & (1 << 6):
        return          # an artist's own UVMap6: leave it
    uv = np.column_stack((rnd, order)).astype(np.float32)
    me.uv_layers["UVMap6"].uv.foreach_set("vector", uv[card].ravel())
    me.uv_layers.active_index = 0
    me.uv_layers[0].active_render = True


def paint(tree, me, rgba):
    """Write one constant tint per card, including crossed quads and UV splits."""
    count = len(me.polygons)
    if not count or not len(me.loops):
        return
    card, ids, centers, vi, xyz = card_branches(tree, me)
    seed = tree.aran_autumn_seed
    unique, inverse = np.unique(ids, return_inverse=True)
    # Hash branch IDs independently so pruning one branch does not reshuffle
    # the remaining colours. Sampling by card index would create confetti.
    branch = np.array([np.random.default_rng([seed, int(i)]).random()
                       for i in unique])[inverse]
    root = _tb.get_root_vert_index(tree.data)
    if root is not None and 0 <= root < len(tree.data.vertices):
        centers -= tree.data.vertices[root].co[:]
    span = max(float(np.ptp(xyz, axis=0).max()), 1e-6)
    hue = _gradient(tree, branch, centers, span)
    palette = np.array([tree.aran_autumn_red[:], tree.aran_autumn_orange[:],
                        tree.aran_autumn_gold[:]])
    rgb = np.column_stack([np.interp(hue, (0., .5, 1.), channel)
                           for channel in palette.T])
    rgba[vi, :3] = rgb[card]
    # Reserve GN wind slots and the wood sculpt slot before appending UV5.
    # Joining meshes by name then leaves the same indices on every LOD.
    owned = int(me.get("aran_autumn_uv", 0))
    for i in range(1, 6):
        name = f"UVMap{i}"
        if not me.uv_layers.get(name):
            me.uv_layers.new(name=name, do_init=False)
            owned |= 1 << i
    br = int(me.get("aran_branch_uv", 0))
    if br & (1 << 5):                      # a branch-UV placeholder: autumn takes it
        owned |= 1 << 5
        me["aran_branch_uv"] = br & ~(1 << 5)
    me["aran_autumn_uv"] = owned
    if not owned & (1 << 5):
        return  # Do not overwrite an artist's existing UV5.
    uv = np.column_stack((hue, 1. - branch)).astype(np.float32)
    me.uv_layers["UVMap5"].uv.foreach_set("vector", uv[card].ravel())
    me.uv_layers.active_index = 0
    me.uv_layers[0].active_render = True


def clear(me):
    if me.get("aran_autumn_uv"):
        keep = me.uv_layers.get("UVMap6") is not None     # branch UV needs the slots
        for i in range(5, 0, -1):
            layer = me.uv_layers.get(f"UVMap{i}")
            if layer and int(me["aran_autumn_uv"]) & (1 << i):
                if keep:
                    layer.uv.foreach_set("vector", np.zeros(len(layer.data) * 2, np.float32))
                    me["aran_branch_uv"] = int(me.get("aran_branch_uv", 0)) | (1 << i)
                else:
                    me.uv_layers.remove(layer)
        del me["aran_autumn_uv"]


def export_settings(tree, obj):
    """Optional FBX Custom Properties payload for the future material."""
    key = "AranAutumn"
    if tree.arantools_autumn and obj.data.uv_layers.get("UVMap5"):
        obj[key] = json.dumps({
            "version": 1, "uv": 5, "tint": tree.arantools_leaf_tint,
            "linearRGB": [list(getattr(tree, "aran_autumn_" + name))
                          for name in ("red", "orange", "gold")]
        }, separators=(",", ":"))
    elif key in obj:
        del obj[key]


def draw(layout, tree):
    box = layout.box()
    box.prop(tree, "arantools_autumn", text="Color Clusters", toggle=True)
    if not tree.arantools_autumn:
        return
    row = box.row(align=True)
    for label in ("red", "orange", "gold"):
        row.prop(tree, "aran_autumn_" + label, text="")
    col = box.column(align=True)
    row = col.row(align=True)
    row.prop(tree, "aran_cluster_interp", text="")
    row.prop(tree, "aran_cluster_reverse", toggle=True)
    col.prop(tree, "aran_cluster_mid", slider=True)
    col.prop(tree, "arantools_leaf_tint", text="Tint Strength", slider=True)
    box.label(text="Gradient")
    col = box.column(align=True)
    col.prop(tree, "aran_cluster_axis", text="")
    if tree.aran_cluster_axis != 'BRANCH':
        col.prop(tree, "aran_cluster_mix", slider=True)
    col.prop(tree, "aran_cluster_width", slider=True)
    col.prop(tree, "aran_autumn_bias", slider=True)
    col.prop(tree, "aran_autumn_seed")
    box.label(text="Patches")
    col = box.column(align=True)
    col.prop(tree, "aran_autumn_noise", slider=True)
    col.prop(tree, "aran_autumn_size", slider=True)
    col.label(text="Patch Offset")
    row = col.row(align=True)
    for i, axis in enumerate("XYZ"):
        row.prop(tree, "aran_cluster_offset", index=i, text=axis)
    box.label(text="UV5   •   Palette / Branch", icon='UV_DATA')


def register(update):
    ob, prop = bpy.types.Object, bpy.props
    ob.arantools_autumn = prop.BoolProperty(
        name="Color Clusters", get=_enabled, set=_set_enabled, update=update,
        description="Colour leaf clusters by skeleton branch and export the mask in UVMap5")
    ob.aran_autumn_seed = prop.IntProperty(name="Branch Seed", min=0, default=4, update=update)
    ob.aran_autumn_bias = prop.FloatProperty(
        name="Gradient Offset", soft_min=-1., soft_max=1., default=0., update=update,
        description="Shift the sampled gradient toward the first or last color")
    ob.aran_cluster_width = prop.FloatProperty(
        name="Gradient Width", min=.001, soft_min=.01, soft_max=2., default=1.,
        update=update, description="Smaller values narrow the transition around the center")
    ob.aran_cluster_mid = prop.FloatProperty(
        name="Middle Stop", min=.001, max=.999, default=.5, update=update,
        description="Position of the middle swatch along the gradient")
    ob.aran_cluster_interp = prop.EnumProperty(
        name="Interpolation", update=update, default='LINEAR',
        items=[('LINEAR', "Linear", "Even transition between colors"),
               ('SMOOTH', "Smooth", "Ease into each color"),
               ('HARD', "Hard Bands", "Snap to the nearest color")])
    ob.aran_cluster_reverse = prop.BoolProperty(name="Reverse", update=update)
    ob.aran_cluster_axis = prop.EnumProperty(
        name="Gradient Source", update=update, default='BRANCH',
        items=[('BRANCH', "By Branch", "One seeded value per skeleton branch"),
               ('Z', "Height (Z)", "Bottom to top of the canopy"),
               ('X', "Across X", "Along the local X axis"),
               ('Y', "Across Y", "Along the local Y axis"),
               ('RADIAL', "Radial", "From the trunk base outward in the XY plane")])
    ob.aran_cluster_mix = prop.FloatProperty(
        name="Spatial Influence", min=0., max=1., default=1., subtype='FACTOR',
        update=update, description="Zero uses branch colors, one uses only the spatial gradient before patches")
    ob.aran_cluster_offset = prop.FloatVectorProperty(
        name="Patch Offset", size=3, soft_min=-1., soft_max=1., precision=3,
        update=update, description="Move the patch pattern in local XYZ. One unit spans the canopy")
    ob.aran_autumn_noise = prop.FloatProperty(name="Patch Variation", min=0., max=1.,
                                             default=.28, update=update)
    ob.aran_autumn_size = prop.FloatProperty(name="Patch Size", min=.001, soft_max=.5, precision=3,
                                            default=.085, update=update,
                                            description="Patch size relative to canopy width")
    for label, color in (("red", (.78, .025, .009)), ("orange", (1., .19, .015)),
                         ("gold", (1., .64, .045))):
        setattr(ob, "aran_autumn_" + label, prop.FloatVectorProperty(
            name={"red": "Start", "orange": "Middle", "gold": "End"}[label],
            size=3, subtype='COLOR', min=0., max=1.,
            default=color, update=update))


def unregister():
    for name in ("arantools_autumn", "aran_autumn_seed", "aran_autumn_bias",
                 "aran_autumn_noise", "aran_autumn_size", "aran_autumn_red",
                 "aran_autumn_orange", "aran_autumn_gold", "aran_cluster_width",
                 "aran_cluster_mid", "aran_cluster_interp", "aran_cluster_reverse",
                 "aran_cluster_axis", "aran_cluster_mix", "aran_cluster_offset"):
        delattr(bpy.types.Object, name)
