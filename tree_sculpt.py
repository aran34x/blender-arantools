"""
Tree Sculpt → normal map.

The artist commits to a sculpt: Start Sculpt copies the current Wood (trunk
and branches, no twigs) into `<Tree>_Sculpt`, voxel-remeshed so it has even
detail to sculpt on, and enters Sculpt Mode. Bake Sculpt ray-casts that
sculpt onto the Wood and writes a tangent-space normal map on UVMap4, the
sculpt atlas the wood generator writes (first free UV layer after the
UVMap / UVMap1-3 encoding; one island per skeleton branch, twigs and
leaves sit in a corner that is kept flat).

The sculpt stays as its own object. When the tree changes afterwards the
sculpt doesn't follow: Bake Sculpt again reprojects it onto the new Wood
(it works as long as the wood stays within Ray Distance of the sculpt),
or Start Sculpt over to drop it. The atlas layout depends on the skeleton
only, so LODs (fewer sides, less smoothness, pruned branches) use the
same map.
"""

import os

import bmesh
import bpy
import numpy as np
from bpy.types import Operator

from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import tree_wood_gen as _gen

SCULPT_OF_KEY = "arantools_sculpt_of"       # OBJECT prop on the sculpt
BAKED_SIG_KEY = "arantools_sculpt_baked_sig"   # tree prop: wood sig at bake
WOOD_SIG_KEY = "arantools_wood_sig"            # wood MESH prop (write_mesh)
NODE_TAG = "arantools_sculpt_normal"
CONFORM_V_KEY = "arantools_sculpt_conform_v"  # tree prop: bumped per bake
MAX_POLYS = 6_000_000


def _tree_object():
    from . import tree_object
    return tree_object


def sculpt_of(tree):
    s = getattr(tree, "arantools_tree_sculpt", None)
    return s if _tree_object().in_scene(s) else None


def image_name(tree):
    return f"{tree.name}_SculptNormal"


def baked_image(tree):
    return bpy.data.images.get(image_name(tree))


def is_stale(tree):
    """True when the wood was rebuilt differently since the last bake."""
    wood = _tree_object().wood_of(tree)
    if wood is None or tree.get(BAKED_SIG_KEY) is None:
        return False
    return wood.data.get(WOOD_SIG_KEY) != tree.get(BAKED_SIG_KEY)


def _trunk_radius(tree, props):
    rad = tree.data.attributes.get("radius")
    r = 0.0
    if rad is not None and rad.domain == 'POINT' and len(rad.data):
        buf = np.empty(len(rad.data), dtype=np.float32)
        rad.data.foreach_get("value", buf)
        r = float(buf.max())
    if r <= 0:
        r = props.base_radius
    return max(1e-4, r * props.wood_thickness)


def _wood_without_twigs(wood):
    """Copy of the wood mesh with only trunk / branch faces (material 0)."""
    me = wood.data.copy()
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.material_index != 0],
                     context='FACES')
    bm.to_mesh(me)
    bm.free()
    return me


def _area(me):
    a = np.empty(len(me.polygons), dtype=np.float64)
    me.polygons.foreach_get("area", a)
    return float(a.sum())


def _set_visible(obj, on):
    obj.hide_viewport = False
    try:
        obj.hide_set(not on)
    except RuntimeError:
        pass


def _object_mode(context):
    obj = context.view_layer.objects.active
    if obj is not None and obj.mode != 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except RuntimeError:
            pass


def _select_only(context, objs, active):
    for o in context.view_layer.objects:
        if o.select_get():
            o.select_set(False)
    for o in objs:
        o.select_set(True)
    context.view_layer.objects.active = active


def _ctx_tree(context):
    return _tree_object().tree_of(context.active_object)


# ============================================================================
# Start Sculpt
# ============================================================================

def _voxel_copy(context, src, voxel):
    """Voxel remesh through a modifier (no operator context needed)."""
    tmp = bpy.data.objects.new("_arantools_sculpt_tmp", src)
    context.scene.collection.objects.link(tmp)
    try:
        m = tmp.modifiers.new("remesh", 'REMESH')
        m.mode = 'VOXEL'
        m.voxel_size = voxel
        m.adaptivity = 0.0
        m.use_smooth_shade = True
        dg = context.evaluated_depsgraph_get()
        dg.update()
        return bpy.data.meshes.new_from_object(tmp.evaluated_get(dg),
                                               depsgraph=dg)
    finally:
        bpy.data.objects.remove(tmp)
        bpy.data.meshes.remove(src)


def _add_multires(context, obj, levels):
    """Multires, Catmull-Clark subdivided `levels` times, everything set
    to that level (the bake reads the render level)."""
    m = obj.modifiers.new("Multires", 'MULTIRES')
    with context.temp_override(object=obj, active_object=obj,
                               selected_objects=[obj],
                               selected_editable_objects=[obj]):
        for _ in range(levels):
            bpy.ops.object.multires_subdivide(modifier=m.name,
                                              mode='CATMULL_CLARK')
    m.levels = m.sculpt_levels = m.render_levels = levels
    return m


def make_sculpt(context, tree, props):
    """Build (or replace) <Tree>_Sculpt from the current Wood.
    Returns (object, message) or (None, error).

    MULTIRES (default): the Wood itself (no twigs) + a Multires modifier,
    Catmull-Clark subdivided. Every branch is kept however thin, and the
    unsculpted surface is the smooth version of the wood, which matches
    the wood's smooth shading → an untouched sculpt bakes flat.
    VOXEL: even detail everywhere, but voxels bigger than a branch lose
    it, and the copy keeps the wood's flat facets (they bake in as
    stripes)."""
    to = _tree_object()
    wood = to.wood_of(tree)
    if wood is None or not len(wood.data.polygons):
        return None, "Make the tree first (no Wood)."
    src = _wood_without_twigs(wood)
    if not len(src.polygons):
        bpy.data.meshes.remove(src)
        return None, "The Wood has no trunk / branch faces."
    # The sculpt must shade like the plain smooth surface (the bake's low
    # mesh uses its own normals; a copy with the wood's custom normals
    # would bake their difference in).
    ca = src.attributes.get("custom_normal")
    if ca is not None:
        src.attributes.remove(ca)
    multires = props.sculpt_method == 'MULTIRES'
    if multires:
        levels = int(props.sculpt_levels)
        est = len(src.polygons) * 4 ** levels
        if est > MAX_POLYS:
            bpy.data.meshes.remove(src)
            return None, (f"About {est / 1e6:.0f} M polygons: lower "
                          "Subdivisions.")
        new = src
    else:
        voxel = _trunk_radius(tree, props) * props.sculpt_detail
        est = _area(src) / (voxel * voxel)
        if est > MAX_POLYS:
            bpy.data.meshes.remove(src)
            return None, (f"About {est / 1e6:.0f} M polygons: raise Sculpt "
                          "Detail (bigger voxels).")
        new = _voxel_copy(context, src, voxel)
    name = f"{tree.name}_Sculpt"
    old = sculpt_of(tree) or getattr(tree, "arantools_tree_sculpt", None)
    if old is not None:
        old_me = old.data
        bpy.data.objects.remove(old)
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
    new.name = name
    new.shade_smooth()
    obj = bpy.data.objects.new(name, new)
    for c in wood.users_collection:
        c.objects.link(obj)
    obj.parent = wood.parent
    obj.matrix_parent_inverse = wood.matrix_parent_inverse.copy()
    obj.matrix_basis = wood.matrix_basis.copy()
    obj.hide_render = True
    obj[SCULPT_OF_KEY] = tree
    tree.arantools_tree_sculpt = obj
    if multires:
        _add_multires(context, obj, levels)
        return obj, (f"Sculpt copy: {len(new.polygons):,} base faces, "
                     f"Multires level {levels} (~{est:,} faces).")
    return obj, f"Sculpt copy: {len(new.polygons):,} faces."


class ARANTOOLS_OT_TreeSculptStart(Operator):
    """Copy the Wood (trunk and branches, no twigs) into a sculpt object
with even detail and enter Sculpt Mode. Bake Sculpt then turns it into a
normal map on UVMap4. Replaces an existing sculpt"""
    bl_idname = "arantools.tree_sculpt_start"
    bl_label = "Start Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and _tree_object().wood_of(t) is not None

    def invoke(self, context, event):
        if sculpt_of(_ctx_tree(context)) is not None:
            return context.window_manager.invoke_confirm(
                self, event, title="Replace the existing sculpt?",
                message="The current sculpt is deleted and a fresh copy of "
                        "the Wood is made.", confirm_text="Replace")
        return self.execute(context)

    def execute(self, context):
        tree = _ctx_tree(context)
        props = context.scene.arantools_tree_branch
        _object_mode(context)
        obj, msg = make_sculpt(context, tree, props)
        if obj is None:
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        wood = _tree_object().wood_of(tree)
        _set_visible(wood, False)
        _set_visible(obj, True)
        _select_only(context, [obj], obj)
        try:
            bpy.ops.object.mode_set(mode='SCULPT')
        except RuntimeError:
            pass
        self.report({'INFO'}, msg)
        return {'FINISHED'}


# ============================================================================
# Conform: the Wood takes the sculpt's shape (before the bake)
# ============================================================================

# key → (conformed vertex coords, corner normals, faces-mesh snapshot or
# None). Rebuilds that give the same raw wood reuse it (no ray casts).
_CONFORM_CACHE = {}


def _np(coll, attr, n, width, dtype=np.float64):
    a = np.empty(n * width, dtype=dtype)
    coll.foreach_get(attr, a)
    return a.reshape(-1, width) if width > 1 else a


def _wood_mask(me):
    """Vertices of trunk / branch faces (material 0): twigs never move."""
    nf = len(me.polygons)
    mi = _np(me.polygons, "material_index", nf, 1, np.int32)
    lt = _np(me.polygons, "loop_total", nf, 1, np.int32)
    lv = _np(me.loops, "vertex_index", len(me.loops), 1, np.int32)
    on = np.zeros(len(me.vertices), dtype=bool)
    on[lv[np.repeat(mi == 0, lt)]] = True
    # Knobs keep their generated shape (often added / resized after the
    # sculpt: the sculpt there says "no knob" and dents them).
    kb = list(me.get("arantools_knob_branches", []))
    ba = me.attributes.get("branch_id")
    if kb and ba is not None:
        kb = np.array(kb, dtype=np.int32)
        if ba.domain == 'POINT':
            bid = _np(ba.data, "value", len(me.vertices), 1, np.int32)
            on &= ~np.isin(bid, kb)
        elif ba.domain == 'FACE':          # after the union
            fb = _np(ba.data, "value", nf, 1, np.int32)
            on[lv[np.repeat(np.isin(fb, kb), lt)]] = False
    return on


def _face_normals(co, me):
    """Area normals per face (numpy, fan from each face's first corner)."""
    nf = len(me.polygons)
    ls = _np(me.polygons, "loop_start", nf, 1, np.int32)
    lt = _np(me.polygons, "loop_total", nf, 1, np.int32)
    lv = _np(me.loops, "vertex_index", len(me.loops), 1, np.int32)
    fn = np.zeros((nf, 3))
    p0 = co[lv[ls]]
    for k in range(1, int(lt.max()) - 1):
        ok = lt > k + 1
        a = co[lv[ls[ok] + k]] - p0[ok]
        b = co[lv[ls[ok] + k + 1]] - p0[ok]
        fn[ok] += np.cross(a, b)
    return fn, lv, ls, lt


def _conform_offsets(wood, sculpt, me, co, nrm, mask, rad, d):
    """Per vertex: the move to the NEAREST point of the sculpt surface,
    within min(d, r) (r = the vertex's branch radius), only where the
    sculpt there faces the same way (else it is another branch / the far
    side). Long rays found neighbour branches and pulled fins out of the
    bark, so nearest-point it is. Returns (offsets, found mask)."""
    dg = bpy.context.evaluated_depsgraph_get()
    bvh = BVHTree.FromObject(sculpt, dg)
    m = sculpt.matrix_world.inverted() @ wood.matrix_world
    m3 = m.to_3x3()
    back = m.inverted()
    off = np.zeros_like(co)
    found = np.zeros(len(co), dtype=bool)
    for i in np.nonzero(mask)[0]:
        r = float(rad[i]) if rad is not None else d
        lim = max(min(d, r), 1e-5)
        p = m @ Vector(co[i])
        hit, hn, _fi, _dist = bvh.find_nearest(p, lim)
        if hit is None:
            continue
        n = (m3 @ Vector(nrm[i])).normalized()
        if hn.dot(n) < 0.5:
            continue
        off[i] = np.array(back @ hit) - co[i]
        found[i] = True
    return off, found


def _transfer_offsets(wood, sculpt, me, co, nrm, mask, rad, d):
    """Multires sculpt: carry the SCULPTED DIFFERENCE over, not the
    surface. The sculpt's base mesh is the Wood as it was at Start
    Sculpt; for each Wood vertex take the nearest point q on that base,
    ray from q along the base normal to the sculpted surface (both ways,
    within min(d, r)), and move the vertex by that difference. A Wood that
    changed since (twist, lobes, new branches) keeps its new shape and
    gets the sculpt on top: snapping it to the old surface crumpled it."""
    dg = bpy.context.evaluated_depsgraph_get()
    hi = BVHTree.FromObject(sculpt, dg)
    bm = sculpt.data
    bco = _np(bm.vertices, "co", len(bm.vertices), 3)
    polys = [tuple(pp.vertices) for pp in bm.polygons]
    base = BVHTree.FromPolygons([Vector(c) for c in bco], polys)
    m = sculpt.matrix_world.inverted() @ wood.matrix_world
    m3 = m.to_3x3()
    back3 = m.inverted().to_3x3()
    off = np.zeros_like(co)
    found = np.zeros(len(co), dtype=bool)
    for i in np.nonzero(mask)[0]:
        r = float(rad[i]) if rad is not None else d
        lim = max(min(d, r), 1e-5)
        p = m @ Vector(co[i])
        # Only where the Wood still is where it was sculpted, facing the
        # same way (a knob cap / a moved branch has no sculpt to take).
        q, qn, _fi, dist = base.find_nearest(p, 0.35 * r)
        if q is None:
            continue
        if qn.dot((m3 @ Vector(nrm[i])).normalized()) < 0.5:
            continue
        best = None
        for sgn in (1.0, -1.0):
            h, hn, _f, hd = hi.ray_cast(q - qn * sgn * 1e-6, qn * sgn, lim)
            if h is not None and hn.dot(qn) > 0.3 and (
                    best is None or hd < best[1]):
                best = (h, hd)
        if best is None:
            continue
        o = np.array(back3 @ (best[0] - q))
        ln = float(np.linalg.norm(o))
        if ln > 0.6 * r:            # never more than ~half the tube
            o *= 0.6 * r / ln
        off[i] = o
        found[i] = True
    return off, found


def _edges(me):
    e = _np(me.edges, "vertices", len(me.edges), 2, np.int32)
    return e[:, 0], e[:, 1]


def _clean_offsets(me, off, found, mask, rad, passes=4):
    """Make the move field smooth: verts with no hit take their
    neighbours' average (no steps where hits stop), spikes (far from the
    neighbours' average, relative to the radius) are replaced by it, then
    a few smoothing passes. Twigs (mask False) stay 0."""
    a, b = _edges(me)
    n = len(off)
    r = (rad.astype(np.float64) if rad is not None else np.ones(n))
    r = np.maximum(r, 1e-5)

    def nb_mean(f, w):
        s = np.zeros_like(f)
        c = np.zeros(n)
        np.add.at(s, a, f[b] * w[b, None])
        np.add.at(s, b, f[a] * w[a, None])
        np.add.at(c, a, w[b])
        np.add.at(c, b, w[a])
        return s / np.maximum(c, 1e-12)[:, None], c

    w = found.astype(np.float64)
    off = off.copy()
    # Fill holes from found neighbours (grows inwards a ring per pass).
    for _ in range(8):
        avg, c = nb_mean(off, w)
        fill = mask & (w == 0) & (c > 0)
        if not fill.any():
            break
        off[fill] = avg[fill]
        w[fill] = 1.0
    off[mask & (w == 0)] = 0.0
    ones = mask.astype(np.float64)
    for _ in range(passes):
        avg, c = nb_mean(off, ones)
        spike = np.linalg.norm(off - avg, axis=1) > 0.35 * r
        sel = mask & (c > 0)
        off[sel & spike] = avg[sel & spike]
        off[sel] = 0.5 * off[sel] + 0.5 * avg[sel]
    off[~mask] = 0.0
    return off


def _untangle(co, off, t, me, mask, passes=5):
    """No collapsing into itself: faces of the moved trunk / branches that
    cut through other (non-neighbouring) faces get their verts' moves
    halved until nothing intersects that didn't before."""
    nf = len(me.polygons)
    mi = _np(me.polygons, "material_index", nf, 1, np.int32)
    lt = _np(me.polygons, "loop_total", nf, 1, np.int32)
    ls = _np(me.polygons, "loop_start", nf, 1, np.int32)
    lv = _np(me.loops, "vertex_index", len(me.loops), 1, np.int32)
    faces = [tuple(lv[a:a + b]) for a, b in zip(ls, lt)]
    wood_f = mi == 0

    def pairs(pos):
        bvh = BVHTree.FromPolygons([Vector(c) for c in pos], faces)
        out = set()
        for a, b in bvh.overlap(bvh):
            if a < b and wood_f[a] and wood_f[b] \
                    and not set(faces[a]) & set(faces[b]):
                out.add((a, b))
        return out
    before = pairs(co)
    for _ in range(passes):
        bad = pairs(co + off * t[:, None]) - before
        if not bad:
            break
        vs = np.unique(np.concatenate([np.array(faces[a] + faces[b])
                                       for a, b in bad]))
        t[vs[mask[vs]]] *= 0.5
    return t


def _unfold(co, off, me, mask, passes=6):
    """Scale moves back where a face would flip or collapse (its normal
    turns > ~70° or its area drops under 15 %): no fold-overs."""
    fn0, lv, ls, lt = _face_normals(co, me)
    a0 = np.linalg.norm(fn0, axis=1)
    t = np.ones(len(co))
    t[~mask] = 0.0
    face_of = np.repeat(np.arange(len(lt)), lt)
    for _ in range(passes):
        fn1 = _face_normals(co + off * t[:, None], me)[0]
        a1 = np.linalg.norm(fn1, axis=1)
        cos = (fn0 * fn1).sum(1) / np.maximum(a0 * a1, 1e-20)
        bad = (cos < 0.35) | (a1 < 0.15 * a0)
        if not bad.any():
            break
        bv = np.unique(lv[np.isin(face_of, np.nonzero(bad)[0])])
        t[bv] *= 0.5
    return t


def _simplify(me, angle):
    """Merge near-flat trunk / branch faces (Limited Dissolve: never
    across UV islands, materials or sharp edges, so the encoding and the
    sculpt atlas stay intact), then triangulate what isn't a quad. Faces
    are only merged, never moved: it can't fold."""
    bm = bmesh.new()
    bm.from_mesh(me)
    keep = [f for f in bm.faces if f.material_index == 0]
    edges = list({e for f in keep for e in f.edges
                  if all(lf.material_index == 0 for lf in e.link_faces)})
    verts = list({v for e in edges for v in e.verts
                  if all(lf.material_index == 0 for lf in v.link_faces)})
    bmesh.ops.dissolve_limit(bm, angle_limit=angle, verts=verts, edges=edges,
                             delimit={'UV', 'MATERIAL', 'SHARP'})
    ngons = [f for f in bm.faces if len(f.verts) > 4]
    if ngons:
        bmesh.ops.triangulate(bm, faces=ngons, quad_method='BEAUTY',
                              ngon_method='BEAUTY')
    bm.to_mesh(me)
    bm.free()


def conform_wood(tree, props, wood=None, force=False):
    """Move the Wood's trunk / branch vertices onto the sculpt's surface,
    guard against folds, optionally simplify, and keep the encoding valid.
    Runs on every full build once the sculpt was baked (reprojected) at
    least once, or with force (the bake). Returns the number of moved
    vertices, or 0."""
    s = sculpt_of(tree)
    wood = wood or _tree_object().wood_of(tree)
    if (s is None or wood is None or not props.sculpt_conform
            or not (force or tree.get(BAKED_SIG_KEY) is not None)):
        return 0
    me = wood.data
    n = len(me.vertices)
    if not n or not len(me.polygons):
        return 0
    co = _np(me.vertices, "co", n, 3)
    key = (tree.name, s.name, int(tree.get(CONFORM_V_KEY, 0)),
           hash(co.tobytes()), round(props.sculpt_ray, 5),
           round(props.sculpt_simplify, 5))
    hit = _CONFORM_CACHE.get(key)
    if hit is not None:
        if _apply_snapshot(me, hit):
            return hit[1]
        del _CONFORM_CACHE[key]
    mask = _wood_mask(me)
    nrm = _np(me.vertices, "normal", n, 3)
    ra = me.attributes.get("radius")
    rad = _np(ra.data, "value", n, 1, np.float32) \
        if ra is not None and ra.domain == 'POINT' else None
    d = _trunk_radius(tree, props) * props.sculpt_ray
    if any(md.type == 'MULTIRES' for md in s.modifiers):
        off, found = _transfer_offsets(wood, s, me, co, nrm, mask, rad, d)
    else:
        off, found = _conform_offsets(wood, s, me, co, nrm, mask, rad, d)
    off = _clean_offsets(me, off, found, mask, rad)
    t = _unfold(co, off, me, mask)
    t = _untangle(co, off, t, me, mask)
    new = co + off * t[:, None]
    moved = int((np.abs(off * t[:, None]).sum(1) > 1e-7).sum())

    # Normals: keep the wood's custom normals (weld blending) and turn
    # them by how much the shape turned at each vertex.
    custom = me.has_custom_normals
    if custom:
        cn = _np(me.corner_normals, "vector", len(me.loops), 3)
    me.vertices.foreach_set("co", new.ravel())
    me.update()
    if custom:
        nrm1 = _np(me.vertices, "normal", n, 3)
        lv = _np(me.loops, "vertex_index", len(me.loops), 1, np.int32)
        cn = cn + (nrm1 - nrm)[lv]
        cn /= np.maximum(np.linalg.norm(cn, axis=1), 1e-12)[:, None]
        me.normals_split_custom_set(cn.tolist())
    if props.sculpt_simplify > 0:
        _simplify(me, props.sculpt_simplify)
    _restamp_max_z(me)
    me.update()
    wood.update_tag()
    if len(_CONFORM_CACHE) > 8:
        clear_conform_cache()
    snap = me.copy()
    snap.name = "_arantools_conform_cache"
    _CONFORM_CACHE[key] = (snap.name, moved)
    return moved


def clear_conform_cache():
    for name, _m in _CONFORM_CACHE.values():
        snap = bpy.data.meshes.get(name)
        if snap is not None and snap.users == 0:
            bpy.data.meshes.remove(snap)
    _CONFORM_CACHE.clear()


def _apply_snapshot(me, entry):
    snap = bpy.data.meshes.get(entry[0])
    if snap is None:
        return False
    bm = bmesh.new()
    bm.from_mesh(snap)
    bm.to_mesh(me)
    bm.free()
    me.update()
    return True


def _restamp_max_z(me):
    """UVMap2.V = the mesh's max Z (the validator's rule) after moving."""
    lay = me.uv_layers.get("UVMap2")
    if lay is None or not len(me.vertices):
        return
    z = _np(me.vertices, "co", len(me.vertices), 3)[:, 2].max()
    uv = _np(lay.uv, "vector", len(me.loops), 2, np.float32)
    uv[:, 1] = z
    lay.uv.foreach_set("vector", uv.ravel())


# ============================================================================
# Bake
# ============================================================================

def _flat_corner(img, frac):
    """Reset the dump corner (twigs, hidden caps, leaves) to a flat normal."""
    w, h = img.size
    n = max(1, int(frac * w))
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)
    px[:n, :n] = (0.5, 0.5, 1.0, 1.0)
    img.pixels.foreach_set(px.ravel())


def _save_image(img):
    """Next to the .blend (textures/), else packed into it."""
    if bpy.data.filepath:
        path = bpy.path.abspath(f"//textures/{img.name}.png")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        img.filepath_raw = path
        img.file_format = 'PNG'
        img.save()
        return path
    img.pack()
    return None


def _wire_material(tree, img, directx):
    """Preview: Image (UVMap4) → Normal Map → Principled on the Trunk
    material (made as <Tree>_Bark when none is picked). Our nodes are
    tagged and replaced on every bake."""
    mat = getattr(tree, "arantools_mat_trunk", None)
    if mat is None:
        mat = bpy.data.materials.get(f"{tree.name}_Bark") \
            or bpy.data.materials.new(f"{tree.name}_Bark")
        tree.arantools_mat_trunk = mat      # update puts it on the wood
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        out = next((n for n in nodes if n.type == 'OUTPUT_MATERIAL'), None) \
            or nodes.new('ShaderNodeOutputMaterial')
        bsdf = nodes.new('ShaderNodeBsdfPrincipled')
        bsdf.location = (out.location.x - 300, out.location.y)
        links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    for n in list(nodes):
        if n.get(NODE_TAG):
            nodes.remove(n)
    x, y = bsdf.location.x, bsdf.location.y - 420

    def node(kind, dx, dy=0):
        n = nodes.new(kind)
        n[NODE_TAG] = 1
        n.location = (x + dx, y + dy)
        return n
    uv = node('ShaderNodeUVMap', -1100)
    uv.uv_map = _gen.SCULPT_UV
    tex = node('ShaderNodeTexImage', -900)
    tex.image = img
    img.colorspace_settings.name = 'Non-Color'
    tex.label = "Sculpt Normal (UVMap4)"
    nm = node('ShaderNodeNormalMap', -250)
    nm.space = 'TANGENT'
    nm.uv_map = _gen.SCULPT_UV
    links.new(uv.outputs['UV'], tex.inputs['Vector'])
    col = tex.outputs['Color']
    if directx:      # saved DirectX: flip green back for Blender
        sep = node('ShaderNodeSeparateColor', -600)
        inv = node('ShaderNodeMath', -450, -150)
        inv.operation = 'SUBTRACT'
        inv.inputs[0].default_value = 1.0
        comb = node('ShaderNodeCombineColor', -400)
        links.new(col, sep.inputs['Color'])
        links.new(sep.outputs['Red'], comb.inputs['Red'])
        links.new(sep.outputs['Green'], inv.inputs[1])
        links.new(inv.outputs['Value'], comb.inputs['Green'])
        links.new(sep.outputs['Blue'], comb.inputs['Blue'])
        col = comb.outputs['Color']
    links.new(col, nm.inputs['Color'])
    links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
    return mat


def _make_cage(context, me, d):
    """Cage for the bake: the low pushed out along its normals by Ray
    Distance, but never more than ~a branch radius (a fixed distance on a
    thin branch shoots rays into its neighbours / parent → speckles)."""
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    nrm = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("normal", nrm)
    off = np.full(n, d, dtype=np.float64)
    ra = me.attributes.get("radius")
    if ra is not None and ra.domain == 'POINT':
        r = np.empty(n, dtype=np.float32)
        ra.data.foreach_get("value", r)
        off = np.minimum(off, np.maximum(r * 0.6, d * 0.05))
    cm = me.copy()
    cm.vertices.foreach_set(
        "co", (co.reshape(-1, 3) + nrm.reshape(-1, 3) * off[:, None]).ravel())
    cm.update()
    cage = bpy.data.objects.new("_arantools_sculpt_cage", cm)
    context.scene.collection.objects.link(cage)
    return cage


def bake(context, tree, props):
    """Bake the sculpt onto the Wood's UVMap4. Returns (ok, message)."""
    from . import baking as _bk
    to = _tree_object()
    wood, sculpt = to.wood_of(tree), sculpt_of(tree)
    if wood is None:
        return False, "No Wood: make the tree first."
    if sculpt is None:
        return False, "No sculpt: click Start Sculpt first."
    if wood.data.uv_layers.get(_gen.SCULPT_UV) is None:
        return False, "The Wood has no UVMap4: click Recalculate."
    _object_mode(context)
    # Reproject = 1. the Wood rebuilt raw and its vertices moved onto the
    # sculpt (silhouette), fold-guarded and simplified; 2. the normal map
    # bakes only what that low mesh can't hold.
    tree[CONFORM_V_KEY] = int(tree.get(CONFORM_V_KEY, 0)) + 1
    to.rebuild_tree(tree, props)
    moved = conform_wood(tree, props, wood, force=True)
    res = int(props.sculpt_res)
    img, _new = _bk._get_or_create_image(image_name(tree), res)
    # Data, not colour: an sRGB normal map shades wrong in the viewport.
    img.colorspace_settings.name = 'Non-Color'
    _bk._fill_image(img, (0.5, 0.5, 1.0, 1.0))

    # Temp low: copy of the wood with a bake-only material (the artist's
    # materials are never touched by the bake itself).
    me = wood.data.copy()
    lay = me.uv_layers[_gen.SCULPT_UV]
    me.uv_layers.active = lay
    lay.active_render = True
    me.materials.clear()
    mat = bpy.data.materials.new("_arantools_sculpt_bake")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    tex.image = img
    mat.node_tree.nodes.active = tex
    me.materials.append(mat)
    low = bpy.data.objects.new("_arantools_sculpt_low", me)
    context.scene.collection.objects.link(low)
    low.matrix_world = wood.matrix_world.copy()
    d = _trunk_radius(tree, props) * props.sculpt_ray
    cage = _make_cage(context, me, d)
    cage.matrix_world = wood.matrix_world.copy()
    cage.hide_render = True

    scene = context.scene
    r, cy, bk = scene.render, scene.cycles, scene.render.bake
    saved = {
        "engine": r.engine, "samples": cy.samples,
        "s2a": bk.use_selected_to_active, "cage": bk.use_cage,
        "ext": bk.cage_extrusion, "ray": bk.max_ray_distance,
        "space": bk.normal_space, "margin": bk.margin,
        "target": bk.target, "clear": bk.use_clear,
        "cage_obj": bk.cage_object,
    }
    vis = (sculpt.hide_get(), sculpt.hide_viewport, sculpt.hide_select)
    # The high's own shading counts in a selected-to-active normal bake: a
    # bark material with a normal map (or a missing texture = magenta)
    # would bake in. Plain material while baking.
    s_mats = list(sculpt.data.materials)
    s_link = [sl.link for sl in sculpt.material_slots]
    s_objm = [sl.material if sl.link == 'OBJECT' else None
              for sl in sculpt.material_slots]
    sculpt.data.materials.clear()
    sculpt.data.materials.append(mat)
    sel = [o for o in context.view_layer.objects if o.select_get()]
    act = context.view_layer.objects.active
    try:
        r.engine = 'CYCLES'
        cy.samples = 1
        bk.use_selected_to_active = True
        bk.use_cage = True
        bk.cage_object = cage
        bk.cage_extrusion = 0.0
        bk.max_ray_distance = d * 2.0
        bk.normal_space = 'TANGENT'
        bk.margin = max(4, res // 128)
        bk.target = 'IMAGE_TEXTURES'
        bk.use_clear = False
        sculpt.hide_viewport = False
        sculpt.hide_select = False
        sculpt.hide_set(False)
        _select_only(context, [sculpt, low], low)
        bpy.ops.object.bake(type='NORMAL')
    except RuntimeError as e:
        return False, f"Bake failed: {e}"
    finally:
        r.engine = saved["engine"]
        cy.samples = saved["samples"]
        bk.use_selected_to_active = saved["s2a"]
        bk.use_cage = saved["cage"]
        bk.cage_extrusion = saved["ext"]
        bk.max_ray_distance = saved["ray"]
        bk.normal_space = saved["space"]
        bk.margin = saved["margin"]
        bk.target = saved["target"]
        bk.use_clear = saved["clear"]
        bk.cage_object = saved["cage_obj"]
        cage_me = cage.data
        bpy.data.objects.remove(cage)
        bpy.data.meshes.remove(cage_me)
        bpy.data.objects.remove(low)
        bpy.data.meshes.remove(me)
        bpy.data.materials.remove(mat)
        sculpt.data.materials.clear()
        for m_ in s_mats:
            sculpt.data.materials.append(m_)
        for sl, link, om in zip(sculpt.material_slots, s_link, s_objm):
            sl.link = link
            if link == 'OBJECT':
                sl.material = om
        sculpt.hide_set(vis[0])
        sculpt.hide_viewport, sculpt.hide_select = vis[1], vis[2]
        _select_only(context, [o for o in sel if o.name in
                               context.view_layer.objects], act)

    _flat_corner(img, _gen.ATLAS_START * 0.9)
    if props.sculpt_flip_green:
        _bk._flip_green_channel(img)
    img.update()
    path = _save_image(img)
    _wire_material(tree, img, props.sculpt_flip_green)
    tree[BAKED_SIG_KEY] = wood.data.get(WOOD_SIG_KEY, "")
    where = os.path.basename(path) if path else "packed in the .blend"
    shape = f" {moved:,} wood vertices follow the sculpt." if moved else ""
    return True, f"Baked {res}×{res} normal map ({where}).{shape}"


class ARANTOOLS_OT_TreeSculptBake(Operator):
    """Bake the sculpt onto the Wood as a tangent-space normal map on
UVMap4 (Cycles). Run it again after the tree changed to reproject the
sculpt onto the new Wood"""
    bl_idname = "arantools.tree_sculpt_bake"
    bl_label = "Bake Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def execute(self, context):
        tree = _ctx_tree(context)
        props = context.scene.arantools_tree_branch
        ok, msg = bake(context, tree, props)
        if not ok:
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        wood, sculpt = _tree_object().wood_of(tree), sculpt_of(tree)
        _set_visible(sculpt, False)
        _set_visible(wood, True)
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSculptToggle(Operator):
    """Show the sculpt (and sculpt it) or show the Wood"""
    bl_idname = "arantools.tree_sculpt_toggle"
    bl_label = "Show Sculpt / Wood"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def execute(self, context):
        tree = _ctx_tree(context)
        wood, sculpt = _tree_object().wood_of(tree), sculpt_of(tree)
        _object_mode(context)
        show_sculpt = not sculpt.visible_get()
        _set_visible(sculpt, show_sculpt)
        if wood is not None:
            _set_visible(wood, not show_sculpt)
        if show_sculpt:
            _select_only(context, [sculpt], sculpt)
            try:
                bpy.ops.object.mode_set(mode='SCULPT')
            except RuntimeError:
                pass
        elif wood is not None:
            _select_only(context, [wood], wood)
        return {'FINISHED'}


_NORMAL_SOURCE = "arantools_bark_with_normal"


def _normal_inputs(mat):
    if mat and mat.node_tree:
        for node in mat.node_tree.nodes:
            if node.type == 'BSDF_PRINCIPLED' and node.inputs['Normal'].is_linked:
                yield node.inputs['Normal']


class ARANTOOLS_OT_TreeNormalToggle(Operator):
    """Disconnect the trunk shader's Normal input on a private material copy.
    Restore switches back to the original material. Images and sculpt stay intact"""
    bl_idname = "arantools.tree_normal_toggle"
    bl_label = "Remove Normal Map"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        tree = _ctx_tree(context)
        mat = getattr(tree, "arantools_mat_trunk", None)
        if not mat:
            return {'CANCELLED'}
        source = mat.get(_NORMAL_SOURCE)
        if source and not any(_normal_inputs(mat)):
            tree.arantools_mat_trunk = source
        elif any(_normal_inputs(mat)):
            private = mat.copy()
            private.name = f"{tree.name} - Bark without normal"
            private[_NORMAL_SOURCE] = mat
            for socket in _normal_inputs(private):
                private.node_tree.links.remove(socket.links[0])
            tree.arantools_mat_trunk = private
        else:
            return {'CANCELLED'}
        return {'FINISHED'}


def draw_normal_toggle(layout, tree):
    mat = getattr(tree, "arantools_mat_trunk", None)
    if not mat:
        return
    if any(_normal_inputs(mat)):
        layout.operator("arantools.tree_normal_toggle", text="Remove Normal Map", icon='UNLINKED')
    elif mat.get(_NORMAL_SOURCE):
        layout.operator("arantools.tree_normal_toggle", text="Restore Normal Map", icon='LOOP_BACK')


class ARANTOOLS_OT_TreeSculptRemove(Operator):
    """Delete the sculpt object (the baked normal map image stays)"""
    bl_idname = "arantools.tree_sculpt_remove"
    bl_label = "Delete Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Delete the sculpt?",
            message="The sculpted mesh is deleted; the baked map stays.",
            confirm_text="Delete")

    def execute(self, context):
        tree = _ctx_tree(context)
        _object_mode(context)
        s = sculpt_of(tree)
        me = s.data
        bpy.data.objects.remove(s)
        if me.users == 0:
            bpy.data.meshes.remove(me)
        tree.arantools_tree_sculpt = None
        wood = _tree_object().wood_of(tree)
        if wood is not None:
            _set_visible(wood, True)
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def _draw_method(col, props, refresh=False):
    col.prop(props, "sculpt_method", text="")
    sub = col.row(align=True)
    sub.prop(props, "sculpt_levels" if props.sculpt_method == 'MULTIRES'
             else "sculpt_detail")
    if refresh:
        sub.operator("arantools.tree_sculpt_start", text="",
                     icon='FILE_REFRESH')


def draw_sculpt(layout, tree, props):
    """The Wood tab's Sculpt block."""
    s = sculpt_of(tree)
    col = layout.column(align=True)
    if s is None:
        _draw_method(col, props)
        row = col.row()
        row.scale_y = 1.3
        row.operator("arantools.tree_sculpt_start", icon='SCULPTMODE_HLT')
        layout.label(text="Copies the Wood (no twigs) to sculpt on.",
                     icon='INFO')
    else:
        row = col.row(align=True)
        row.operator("arantools.tree_sculpt_toggle",
                     text="Show Wood" if s.visible_get() else "Show Sculpt",
                     icon='HIDE_OFF')
        row.operator("arantools.tree_sculpt_remove", text="", icon='TRASH')
        _draw_method(col, props, refresh=True)
    col = layout.column(align=True)
    col.prop(props, "sculpt_conform")
    sub = col.row()
    sub.enabled = props.sculpt_conform
    sub.prop(props, "sculpt_simplify")
    col = layout.column(align=True)
    col.prop(props, "sculpt_res")
    col.prop(props, "sculpt_ray")
    col.prop(props, "sculpt_flip_green")
    row = layout.row()
    row.scale_y = 1.3
    row.enabled = s is not None
    stale = is_stale(tree)
    row.alert = stale
    row.operator("arantools.tree_sculpt_bake",
                 text="Rebake (reproject)" if stale or baked_image(tree)
                 else "Bake Sculpt", icon='RENDER_STILL')
    if stale:
        layout.label(text="Wood changed since the bake.", icon='ERROR')
    draw_normal_toggle(layout, tree)
    img = baked_image(tree)
    if img is not None:
        layout.label(text=f"{img.name} → UVMap4", icon='IMAGE_DATA')


classes = (
    ARANTOOLS_OT_TreeNormalToggle,
    ARANTOOLS_OT_TreeSculptStart,
    ARANTOOLS_OT_TreeSculptBake,
    ARANTOOLS_OT_TreeSculptToggle,
    ARANTOOLS_OT_TreeSculptRemove,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Object.arantools_tree_sculpt = bpy.props.PointerProperty(
        name="Sculpt Object",
        description="The sculpted copy of this tree's Wood",
        type=bpy.types.Object,
    )


def unregister():
    del bpy.types.Object.arantools_tree_sculpt
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
