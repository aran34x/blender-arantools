"""Branch Tiers: rings of branches up the trunk (conifers).

A pine is a straight trunk with a ring ("whorl") of branches every so
often, long at the bottom and short at the top. Drawing those by hand is
dull, so this writes them INTO the skeleton: ordinary vertices + edges,
which the rest of the tree tools treat like any hand-drawn branch.

- `generate(tree, props)` replaces the generated branches with fresh ones
  from the Tiers settings (`props.tier_*`). Generated vertices carry the
  POINT INT attribute `tier_gen`: 1 = a branch vertex, 2 = a junction
  vertex inserted into the trunk. Everything else in the skeleton is the
  artist's and is never touched.
- While a tree has tiers (`mesh["arantools_tiers"]`), `sync()` (called by
  the tree watcher) regenerates them when a Tiers setting changes, so the
  sliders are live. It only acts on a change made while that tree is the
  one being worked on, never on first sight of a tree.
- Make Editable drops the marks: the branches become normal skeleton.
- Junction vertices sit on the trunk's straight segments and
  `tree_branch.bake_skeleton` gives them an interpolated `branch_t`, so
  the trunk's taper is the same with and without tiers.

Nothing here runs for a tree without tiers.
"""

import math

import bmesh
import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector

from . import tree_branch as _tb

TIERS_KEY = "arantools_tiers"      # MESH prop: this skeleton has tiers
GEN_ATTR = "tier_gen"              # POINT INT: 1 branch, 2 trunk junction
GEN_BRANCH, GEN_JUNCTION = 1, 2

SETTINGS = ("tier_count", "tier_branches", "tier_from", "tier_to",
            "tier_length", "tier_length_top", "tier_angle",
            "tier_angle_top", "tier_curve", "tier_shoots", "tier_random",
            "tier_seed")

_GOLDEN = math.radians(137.508)


def has_tiers(tree):
    return tree is not None and bool(tree.data.get(TIERS_KEY))


def _settings_sig(props):
    return tuple(getattr(props, k) for k in SETTINGS)


# ── Removing the generated part ─────────────────────────────────────────────

def _strip(bm, lay):
    """Delete the generated branches and take the inserted junction
    vertices back out of the trunk. Returns how many vertices went."""
    gone = [v for v in bm.verts if v[lay] == GEN_BRANCH]
    n = len(gone)
    if gone:
        bmesh.ops.delete(bm, geom=gone, context='VERTS')
    for v in [v for v in bm.verts if v[lay] == GEN_JUNCTION]:
        edges = list(v.link_edges)
        if len(edges) != 2:
            v[lay] = 0          # the artist hung something on it: theirs now
            continue
        a, b = edges[0].other_vert(v), edges[1].other_vert(v)
        if bm.edges.get((a, b)) is None:
            bm.edges.new((a, b), edges[0])      # keeps the edge's marks
        bm.verts.remove(v)
        n += 1
    return n


# ── Generating ──────────────────────────────────────────────────────────────

def _trunk_chain(bm, root):
    """[(vertex, distance from the root along the trunk)]."""
    bm.verts.index_update()
    bm.verts.ensure_lookup_table()
    trunk = _tb._build_branches(bm, root)[0]["vert_indices"]
    chain, d = [], 0.0
    for i, vi in enumerate(trunk):
        v = bm.verts[vi]
        if i:
            d += (v.co - chain[-1][0].co).length
        chain.append((v, d))
    return chain


def _junction(bm, lay, chain, dist):
    """The trunk vertex at `dist` along the chain (inserted when there
    is none there) and the trunk's direction at it."""
    total = chain[-1][1]
    eps = max(1e-6, total * 1e-4)
    for i in range(len(chain) - 1):
        (va, da), (vb, db) = chain[i], chain[i + 1]
        if dist > db + eps and i < len(chain) - 2:
            continue
        seg = vb.co - va.co
        tan = seg.normalized() if seg.length > 1e-12 else Vector((0, 0, 1))
        # (never the trunk's two ends: a branch at the tip would be taken
        # for the trunk's continuation)
        if abs(dist - da) <= eps and i > 0:
            return va, tan
        if abs(dist - db) <= eps and i < len(chain) - 2:
            return vb, tan
        e = bm.edges.get((va, vb))
        f = min(0.98, max(0.02, (dist - da) / max(db - da, 1e-12)))
        _ne, nv = bmesh.utils.edge_split(e, va, f)
        nv.co = va.co + seg * f
        nv[lay] = GEN_JUNCTION
        chain.insert(i + 1, (nv, da + (db - da) * f))
        return nv, tan
    return chain[-2][0], Vector((0, 0, 1))


def _grow(bm, lay, start, origin, heading, elev, curve, length, nseg):
    """A chain of `nseg` edges from the vertex `start` at `origin`:
    `heading` = horizontal unit direction, elevation `elev` at the base
    turning by `curve` to the tip. Returns [(vertex, heading fraction)]."""
    out, prev, p = [], start, origin.copy()
    step = length / nseg
    for i in range(nseg):
        e = elev + curve * (i + 0.5) / nseg
        p = p + (heading * math.cos(e) + Vector((0, 0, math.sin(e)))) * step
        v = bm.verts.new(p)
        v[lay] = GEN_BRANCH
        bm.edges.new((prev, v))
        out.append((v, (i + 1) / nseg))
        prev = v
    return out


def generate(tree, props):
    """Write the tiers into the skeleton (Object Mode). Returns the
    number of branches made, or None when the tree has no usable trunk."""
    me = tree.data
    root_i = _tb.get_root_vert_index(me)
    if root_i is None or not (0 <= root_i < len(me.vertices)):
        return None
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        lay = bm.verts.layers.int.get(GEN_ATTR) or \
            bm.verts.layers.int.new(GEN_ATTR)
        bm.verts.ensure_lookup_table()
        root = bm.verts[root_i]
        if root[lay]:
            root[lay] = 0
        _strip(bm, lay)
        chain = _trunk_chain(bm, root)
        total = chain[-1][1] if len(chain) > 1 else 0.0
        if total < 1e-6:
            return None

        rng = np.random.default_rng(int(props.tier_seed) & 0x7fffffff)
        rnd = max(0.0, min(1.0, props.tier_random))
        tiers = max(1, int(props.tier_count))
        per = max(1, int(props.tier_branches))
        shoots = max(0, int(props.tier_shoots))
        lo = max(0.02, min(0.98, props.tier_from))
        hi = max(lo, min(0.98, props.tier_to))
        gap = (hi - lo) / max(1, tiers - 1)
        nseg = max(3, shoots + 1)
        made = 0
        for k in range(tiers):
            s = k / (tiers - 1) if tiers > 1 else 0.0
            u = lo + (hi - lo) * s + rnd * 0.35 * gap * rng.uniform(-1, 1)
            jv, _tan = _junction(bm, lay, chain,
                                 max(0.02, min(0.98, u)) * total)
            length = total * max(0.0, props.tier_length + s * (
                props.tier_length_top - props.tier_length))
            elev = props.tier_angle + s * (props.tier_angle_top
                                           - props.tier_angle)
            phase = k * _GOLDEN + rnd * rng.uniform(0, 2 * math.pi)
            for j in range(per):
                az = phase + 2 * math.pi * (
                    j + rnd * 0.5 * rng.uniform(-1, 1)) / per
                L = length * (1.0 + rnd * 0.35 * rng.uniform(-1, 1))
                e0 = elev + rnd * math.radians(10) * rng.uniform(-1, 1)
                side = 1.0 if rng.random() < 0.5 else -1.0
                if L < 1e-6:
                    continue
                heading = Vector((math.cos(az), math.sin(az), 0.0))
                pts = _grow(bm, lay, jv, jv.co, heading, e0,
                            props.tier_curve, L, nseg)
                made += 1
                for m in range(min(shoots, nseg - 1)):
                    v, f = pts[m]
                    a2 = az + side * math.radians(50) * (1 if m % 2 == 0
                                                         else -1)
                    _grow(bm, lay, v, v.co,
                          Vector((math.cos(a2), math.sin(a2), 0.0)),
                          e0 + props.tier_curve * f, props.tier_curve * 0.5,
                          L * (1.0 - f) * 0.8 + L * 0.08, 2)
                    made += 1
        bm.verts.index_update()
        root_new = root.index
        bm.to_mesh(me)
    finally:
        bm.free()
    _tb.set_root_vert_index(me, root_new)
    me[TIERS_KEY] = True
    me.update()
    return made


def clear(tree, keep):
    """keep=True: the generated branches become normal skeleton;
    False: they are removed. Either way the tree has no tiers after."""
    me = tree.data
    root_i = _tb.get_root_vert_index(me)
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        lay = bm.verts.layers.int.get(GEN_ATTR)
        if lay is not None:
            bm.verts.ensure_lookup_table()
            root = (bm.verts[root_i] if root_i is not None
                    and 0 <= root_i < len(bm.verts) else None)
            if not keep:
                if root is not None:
                    root[lay] = 0
                _strip(bm, lay)
            bm.verts.index_update()
            if root is not None:
                root_i = root.index
            bm.to_mesh(me)
    finally:
        bm.free()
    attr = me.attributes.get(GEN_ATTR)
    if attr is not None:
        me.attributes.remove(attr)
    if root_i is not None:
        _tb.set_root_vert_index(me, root_i)
    if TIERS_KEY in me.keys():
        del me[TIERS_KEY]
    me.update()


# ── Live sliders (called by the tree watcher, Object Mode) ──────────────────

_seen = [None, None]       # skeleton session_uid, settings it was built with


def sync(tree, props):
    """Regenerate the tiers of `tree` when a Tiers setting changed while
    it was the tree being worked on. True when the skeleton changed."""
    if not has_tiers(tree) or tree.mode != 'OBJECT':
        if tree is None or tree.mode == 'OBJECT':
            _seen[0] = None
        return False
    sig = _settings_sig(props)
    if _seen[0] != tree.session_uid:
        _seen[0], _seen[1] = tree.session_uid, sig      # first sight
        return False
    if _seen[1] == sig:
        return False
    _seen[1] = sig
    return generate(tree, props) is not None


def remember(tree, props):
    _seen[0], _seen[1] = tree.session_uid, _settings_sig(props)


# ── Operators ───────────────────────────────────────────────────────────────

def _ctx_tree(context):
    from . import tree_object as _to
    return _to.tree_of(_tb.active_obj(context))


class _TierOp:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        tree = _ctx_tree(context)
        return (tree is not None
                and _tb.get_root_vert_index(tree.data) is not None)

    def _run(self, context, fn):
        """fn(tree, props) with the skeleton in Object Mode, then one
        full rebuild of the tree."""
        from . import tree_object as _to
        tree = _ctx_tree(context)
        props = context.scene.arantools_tree_branch
        was_edit = tree.mode == 'EDIT'
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            out = fn(tree, props)
            if out is not False:
                _to.rebuild_tree(tree, props)
                _to.remember(tree, props)
                remember(tree, props)
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')
        return out


class ARANTOOLS_OT_TreeTiersAdd(_TierOp, Operator):
    """Grow rings of branches up the trunk, as on a pine. They are part \
of the skeleton, and follow the Tiers settings until you make them editable"""
    bl_idname = "arantools.tree_tiers_add"
    bl_label = "Add Branch Tiers"

    def execute(self, context):
        def add(tree, props):
            n = generate(tree, props)
            return False if n is None else n
        n = self._run(context, add)
        if n is False:
            self.report({'WARNING'}, "The trunk needs at least one edge "
                        "going up from the root")
            return {'CANCELLED'}
        self.report({'INFO'}, f"{n} tier branches")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeTiersKeep(_TierOp, Operator):
    """Turn the generated tier branches into normal skeleton you can \
edit by hand. The Tiers settings stop changing them"""
    bl_idname = "arantools.tree_tiers_keep"
    bl_label = "Make Editable"

    def execute(self, context):
        self._run(context, lambda t, p: clear(t, True))
        return {'FINISHED'}


class ARANTOOLS_OT_TreeTiersRemove(_TierOp, Operator):
    """Remove the generated tier branches (branches you drew stay)"""
    bl_idname = "arantools.tree_tiers_remove"
    bl_label = "Remove Tiers"

    def execute(self, context):
        self._run(context, lambda t, p: clear(t, False))
        return {'FINISHED'}


# ── Panel ───────────────────────────────────────────────────────────────────

def draw(layout, tree, props):
    """The Branch Tiers block of the Skeleton tab."""
    from . import tree_object as _to
    _h, b = _to._stack_block(layout, props, "ui_tiers", "Branch Tiers",
                             'OUTLINER_OB_FORCE_FIELD')
    if b is None:
        return
    on = has_tiers(tree)
    col = b.column(align=True)
    r = col.row(align=True)
    r.prop(props, "tier_count")
    r.prop(props, "tier_branches", text="Per Tier")
    r = col.row(align=True)
    r.prop(props, "tier_from")
    r.prop(props, "tier_to")
    col = b.column(align=True)
    r = col.row(align=True)
    r.prop(props, "tier_length")
    r.prop(props, "tier_length_top", text="At Top")
    r = col.row(align=True)
    r.prop(props, "tier_angle")
    r.prop(props, "tier_angle_top", text="At Top")
    col.prop(props, "tier_curve")
    col.prop(props, "tier_shoots")
    r = b.row(align=True)
    r.prop(props, "tier_random")
    r.prop(props, "tier_seed")
    if not on:
        row = b.row()
        row.scale_y = 1.3
        row.operator("arantools.tree_tiers_add", icon='ADD')
        return
    r = b.row(align=True)
    r.operator("arantools.tree_tiers_keep", icon='GREASEPENCIL')
    r.operator("arantools.tree_tiers_remove", text="Remove", icon='X')
    if tree.mode == 'EDIT':
        b.label(text="Sliders apply when you leave Edit Mode.", icon='INFO')
    else:
        b.label(text="Sliders redraw these branches. Make Editable",
                icon='INFO')
        b.label(text="first if you want to shape them by hand.")


classes = (ARANTOOLS_OT_TreeTiersAdd, ARANTOOLS_OT_TreeTiersKeep,
           ARANTOOLS_OT_TreeTiersRemove)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
