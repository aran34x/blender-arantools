"""
Tree LODs — build <Tree>_LOD0 … _LODn meshes, one object per LOD with the
wood and leaves joined (two material slots, ready for an Unreal tree
static mesh), laid out side by side along X, Y or Z for comparison.

LOD0 = the tree as it is now (current wood settings, leaves as evaluated).
Each further level has its own settings:

  Wood   sides, smoothness (rings between skeleton verts) and Prune
         (drop branches thinner than that fraction of the trunk radius,
         with everything growing off them). The wood is REGENERATED at
         those settings — no Decimate, so UVs and the alpha ramp stay
         clean.
  Leaves REMOVE: delete a fraction of the leaf pieces (loose parts) at
         random and enlarge the rest about their own centres so the
         canopy stays filled (auto scale = 1/sqrt(keep)).
         DECIMATE: reduce the leaf mesh's polygons (for blob / cluster
         leaves where removing pieces would leave holes).

The leaves of each LOD are evaluated against THAT LOD's wood (the Leaves
UV Trunk input is pointed at a temporary LOD wood), so pruned branches
don't leave leaves with pivots of branches that no longer exist.

Output goes to a "<Tree>_LODs" collection; existing LOD objects of the
same names are replaced.
"""

import math
import random
import bmesh
import bpy
from bpy.types import Operator, PropertyGroup
from mathutils import Vector, Matrix

from . import tree_object as _to
from . import tree_wood_gen as _gen
from . import tree_uv_geonode as _uv


# ============================================================================
# Properties
# ============================================================================

class ARANTOOLS_PG_TreeLODLevel(PropertyGroup):
    wood_sides: bpy.props.IntProperty(
        name="Sides", default=6, min=3, soft_max=32,
        description="Sides around each branch at this LOD")
    wood_subdiv: bpy.props.IntProperty(
        name="Smoothness", default=0, min=0, soft_max=6,
        description="Extra rings between skeleton vertices at this LOD")
    wood_res_mul: bpy.props.FloatProperty(
        name="Ring Spacing ×", default=2.0, min=1.0, soft_max=8.0,
        description="Multiplies the tree's Resolution (distance between "
                    "rings) at this LOD. Used when the tree's Wood tab has "
                    "a Trunk / Branch Resolution")
    prune: bpy.props.FloatProperty(
        name="Prune", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Remove branches thinner (at their base) than this "
                    "fraction of the trunk radius, plus everything growing "
                    "off them")
    leaves_mode: bpy.props.EnumProperty(
        name="Leaves",
        items=(('REMOVE', "Remove + Enlarge",
                "Delete some leaf pieces at random and enlarge the rest "
                "(best for leaf cards)"),
               ('DECIMATE', "Decimate",
                "Reduce the leaf mesh's polygon count (only for solid "
                "leaf meshes, not cards)")),
        default='REMOVE')
    leaves_keep: bpy.props.FloatProperty(
        name="Keep", default=0.5, min=0.01, max=1.0, subtype='FACTOR',
        description="Fraction of leaf pieces kept")
    leaves_auto_scale: bpy.props.BoolProperty(
        name="Auto Enlarge", default=True,
        description="Enlarge kept pieces by 1/sqrt(Keep) so the canopy "
                    "covers about the same area")
    leaves_scale: bpy.props.FloatProperty(
        name="Enlarge", default=1.4, min=0.1, soft_max=4.0,
        description="Scale of each kept leaf piece about its own centre")
    decimate_ratio: bpy.props.FloatProperty(
        name="Ratio", default=0.5, min=0.01, max=1.0, subtype='FACTOR',
        description="Fraction of leaf polygons kept")
    show: bpy.props.BoolProperty(default=True)


class ARANTOOLS_PG_TreeLOD(PropertyGroup):
    levels: bpy.props.CollectionProperty(type=ARANTOOLS_PG_TreeLODLevel)
    axis: bpy.props.EnumProperty(
        name="Axis",
        items=(('X', "X", "Lay the LODs out along X"),
               ('Y', "Y", "Lay the LODs out along Y"),
               ('Z', "Z", "Stack the LODs along Z")),
        default='X')
    spacing: bpy.props.FloatProperty(
        name="Spacing", default=0.0, min=0.0, unit='LENGTH',
        description="Distance between LODs. 0 = automatic (tree size "
                    "along the axis + 25%)")
    seed: bpy.props.IntProperty(
        name="Seed", default=0,
        description="Random seed for which leaf pieces are removed")


_DEFAULT_LEVELS = (
    # sides, subdiv, prune, mode, keep, ratio
    (6, 0, 0.0, 'REMOVE', 0.6, 0.5),
    (5, 0, 0.25, 'REMOVE', 0.35, 0.25),
    (4, 0, 0.45, 'REMOVE', 0.2, 0.12),
)


# ============================================================================
# Helpers
# ============================================================================

def _leaves_reduce_remove(mesh, keep, scale, seed):
    """Delete a random (1-keep) of loose parts; scale the rest about
    their centres."""
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()
    seen = set()
    islands = []
    # Generated leaves: one card = several crossed quads sharing card_id.
    cid = bm.faces.layers.int.get("card_id")
    if cid is not None:
        groups = {}
        for f in bm.faces:
            groups.setdefault(f[cid], []).append(f)
        islands = list(groups.values())
        seen = {f.index for f in bm.faces}
    for f in bm.faces:
        if f.index in seen:
            continue
        stack, isl = [f], []
        seen.add(f.index)
        while stack:
            cur = stack.pop()
            isl.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf.index not in seen:
                        seen.add(nf.index)
                        stack.append(nf)
        islands.append(isl)
    rng = random.Random(seed)
    kill_faces, kept = [], []
    for isl in islands:
        (kept if rng.random() < keep else kill_faces).append(isl)
    if not kept and islands:       # always keep at least one piece
        kept.append(kill_faces.pop())
    dead = [f for isl in kill_faces for f in isl]
    if dead:
        bmesh.ops.delete(bm, geom=dead, context='FACES')
    if abs(scale - 1.0) > 1e-6:
        for isl in kept:
            vs = {v for f in isl if f.is_valid for v in f.verts}
            if not vs:
                continue
            c = sum((v.co for v in vs), Vector()) / len(vs)
            for v in vs:
                v.co = c + (v.co - c) * scale
    bm.to_mesh(mesh)
    bm.free()
    return len(kept), len(islands)


def _evaluated_copy(obj, depsgraph, name):
    ev = obj.evaluated_get(depsgraph)
    return bpy.data.meshes.new_from_object(
        ev, preserve_all_data_layers=True, depsgraph=depsgraph), name


def _remove_object(name):
    o = bpy.data.objects.get(name)
    if o is None:
        return
    mesh = o.data if o.type == 'MESH' else None
    bpy.data.objects.remove(o)
    if mesh is not None and mesh.users == 0:
        bpy.data.meshes.remove(mesh)


def _lod_collection(tree):
    name = f"{tree.name}_LODs"
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        parent = tree.users_collection[0] if tree.users_collection \
            else bpy.context.scene.collection
        parent.children.link(coll)
    return coll


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_TreeLODAddLevel(Operator):
    """Add an LOD level (copies the settings of the last one, a bit
lower). With no levels yet, adds the three default levels"""
    bl_idname = "arantools.tree_lod_add_level"
    bl_label = "Add LOD Level"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        lod = context.scene.arantools_tree_lod
        if len(lod.levels) == 0:
            for sides, sub, prune, mode, keep, ratio in _DEFAULT_LEVELS:
                lv = lod.levels.add()
                lv.wood_sides, lv.wood_subdiv, lv.prune = sides, sub, prune
                lv.leaves_mode, lv.leaves_keep = mode, keep
                lv.decimate_ratio = ratio
            return {'FINISHED'}
        last = lod.levels[-1]
        lv = lod.levels.add()
        lv.wood_sides = max(3, last.wood_sides - 1)
        lv.wood_subdiv = 0
        lv.prune = min(1.0, last.prune + 0.15)
        lv.leaves_mode = last.leaves_mode
        lv.leaves_keep = max(0.05, last.leaves_keep * 0.6)
        lv.leaves_auto_scale = last.leaves_auto_scale
        lv.leaves_scale = last.leaves_scale
        lv.decimate_ratio = max(0.02, last.decimate_ratio * 0.5)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeLODRemoveLevel(Operator):
    """Remove this LOD level"""
    bl_idname = "arantools.tree_lod_remove_level"
    bl_label = "Remove LOD Level"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        lod = context.scene.arantools_tree_lod
        if 0 <= self.index < len(lod.levels):
            lod.levels.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeLODGenerate(Operator):
    """Build <Tree>_LOD0 … _LODn: wood regenerated at each level's
settings, leaves reduced, joined into one object per LOD and laid out
along the chosen axis"""
    bl_idname = "arantools.tree_lod_generate"
    bl_label = "Generate LODs"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _to.tree_of(_to.active_obj(context))
        return (t is not None and _to.wood_of(t) is not None
                and context.mode == 'OBJECT')

    def execute(self, context):
        tree = _to.tree_of(_to.active_obj(context))
        _to._finish_preview(context.scene)
        _to._ts.sync(context.scene, tree)
        props = context.scene.arantools_tree_branch
        lod = context.scene.arantools_tree_lod
        wood = _to.wood_of(tree)
        leaves = _to.leaves_obj_of(tree)
        root = _to._tb.get_root_vert_index(tree.data)
        if root is None:
            self.report({'ERROR'}, "Recalculate the tree first.")
            return {'CANCELLED'}

        res, _lc = _to.plan_leaves(tree, props, root)
        # Older saves have a canopy but no parent IDs. Refresh once from
        # the same plan used for the LOD wood before reducing the cards.
        if (tree.arantools_autumn and res and leaves is not None
                and leaves == _to._generated_leaves(tree)
                and (not leaves.data.uv_layers.get("UVMap5") or
                      not leaves.data.attributes.get("LeafBranch"))):
            _to._write_leaf_outputs(tree, leaves, res, _lc)
        twigs = res["twigs"] if res else None
        coll = _lod_collection(tree)
        leaves_mod = (_to.find_group_mod(leaves, _uv.GEONODE_LEAVES_NAME)
                      if leaves else None)
        orig_trunk = (_to.get_mod_input(leaves_mod, "Trunk")
                      if leaves_mod else None)
        prev_active = context.view_layer.objects.active
        prev_sel = list(context.selected_objects)

        levels = [None] + list(lod.levels)       # None = LOD0
        made, report = [], []
        try:
            for i, lv in enumerate(levels):
                name = f"{tree.name}_LOD{i}"
                _remove_object(name)

                # ── Wood for this LOD ─────────────────────────────────
                if lv is None:
                    cfg = _gen.GenSettings(props)
                else:
                    cfg = _gen.GenSettings(props, sides=lv.wood_sides,
                                           subdiv=lv.wood_subdiv,
                                           resample=(props.wood_resample
                                                     * lv.wood_res_mul),
                                           resample_branch=(
                                               props.wood_resample_branch
                                               * lv.wood_res_mul),
                                           prune=lv.prune)
                wmesh = bpy.data.meshes.new(name)
                _gen.write_mesh(wmesh, _gen.generate(tree, root, cfg,
                                                     twigs=twigs))
                for mat in wood.data.materials:
                    wmesh.materials.append(mat)
                lod_obj = bpy.data.objects.new(name, wmesh)
                coll.objects.link(lod_obj)
                lod_obj.matrix_world = wood.matrix_world.copy()
                lod_obj[_gen.WOOD_FLAG] = True
                n_wood = len(wmesh.polygons)

                # ── Leaves for this LOD ───────────────────────────────
                n_leaf, leaf_note = 0, ""
                if leaves is not None:
                    if leaves_mod is not None:
                        _to.set_mod_input(leaves_mod, "Trunk", lod_obj)
                        leaves.update_tag()
                    dg = context.evaluated_depsgraph_get()
                    dg.update()
                    lmesh = bpy.data.meshes.new_from_object(
                        leaves.evaluated_get(dg),
                        preserve_all_data_layers=True, depsgraph=dg)
                    lmesh.name = f"{name}_leaves_tmp"
                    if lv is not None and lv.leaves_mode == 'REMOVE':
                        scale = (1.0 / math.sqrt(lv.leaves_keep)
                                 if lv.leaves_auto_scale else lv.leaves_scale)
                        k, tot = _leaves_reduce_remove(
                            lmesh, lv.leaves_keep, scale, lod.seed + i)
                        leaf_note = f" leaves {k}/{tot} pieces"
                    tmp = bpy.data.objects.new(f"{name}_leaves_tmp", lmesh)
                    coll.objects.link(tmp)
                    tmp.matrix_world = leaves.matrix_world.copy()
                    if lv is not None and lv.leaves_mode == 'DECIMATE' \
                            and lv.decimate_ratio < 1.0:
                        dec = tmp.modifiers.new("LOD Decimate", 'DECIMATE')
                        dec.ratio = lv.decimate_ratio
                        dg = context.evaluated_depsgraph_get()
                        dg.update()
                        dmesh = bpy.data.meshes.new_from_object(
                            tmp.evaluated_get(dg),
                            preserve_all_data_layers=True, depsgraph=dg)
                        tmp.modifiers.remove(dec)
                        old = tmp.data
                        tmp.data = dmesh
                        bpy.data.meshes.remove(old)
                    n_leaf = len(tmp.data.polygons)
                    # Join leaves into the wood (wood stays active so its
                    # UV layer order UVMap, UVMap1-3 wins).
                    with context.temp_override(
                            active_object=lod_obj, object=lod_obj,
                            selected_objects=[lod_obj, tmp],
                            selected_editable_objects=[lod_obj, tmp]):
                        bpy.ops.object.join()

                _to._autumn.export_settings(tree, lod_obj)
                made.append(lod_obj)
                report.append(f"LOD{i}: {n_wood + n_leaf} faces"
                              f" (wood {n_wood}, leaves {n_leaf}){leaf_note}")
        finally:
            if leaves_mod is not None:
                _to.set_mod_input(leaves_mod, "Trunk", orig_trunk)
                leaves.update_tag()

        # ── Lay out along the axis ────────────────────────────────────
        ax = {'X': 0, 'Y': 1, 'Z': 2}[lod.axis]
        spacing = lod.spacing
        if spacing <= 0 and made:
            pts = [made[0].matrix_world @ Vector(c)
                   for c in made[0].bound_box]
            size = max(p[ax] for p in pts) - min(p[ax] for p in pts)
            spacing = max(size, 0.1) * 1.25
        for i, o in enumerate(made):
            off = Vector((0, 0, 0))
            off[ax] = spacing * (i + 1)   # LOD0 sits one step away: the editing tree stays free
            o.matrix_world = Matrix.Translation(off) @ o.matrix_world

        for o in context.selected_objects:
            o.select_set(False)
        for o in prev_sel:
            if o.name in context.view_layer.objects:
                o.select_set(True)
        context.view_layer.objects.active = prev_active
        print("Tree LODs:\n  " + "\n  ".join(report))
        self.report({'INFO'}, " | ".join(report))
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def draw_lod_box(layout, tree, context, collapsible=True):
    props = context.scene.arantools_tree_branch
    lod = context.scene.arantools_tree_lod
    if collapsible:
        box = layout.box()
        head = box.row(align=True)
        head.prop(props, "show_lods", text="", emboss=False,
                  icon='TRIA_DOWN' if props.show_lods else 'TRIA_RIGHT')
        head.label(text=f"LODs ({len(lod.levels) + 1})", icon='MOD_DECIM')
        if not props.show_lods:
            return
    else:
        box = layout.column()
    row = box.row(align=True)
    row.prop(lod, "axis", expand=True)
    box.prop(lod, "spacing")
    box.label(text="LOD0 = the tree as it is now.", icon='INFO')

    for i, lv in enumerate(lod.levels):
        b = box.box()
        h = b.row(align=True)
        h.prop(lv, "show", text="", emboss=False,
               icon='TRIA_DOWN' if lv.show else 'TRIA_RIGHT')
        h.label(text=f"LOD{i + 1}")
        h.operator("arantools.tree_lod_remove_level", text="",
                   icon='X').index = i
        if not lv.show:
            continue
        c = b.column(align=True)
        c.label(text="Wood")
        c.prop(lv, "wood_sides")
        if props.wood_resample > 0 or props.wood_resample_branch > 0:
            c.prop(lv, "wood_res_mul")
        if props.wood_resample <= 0 or props.wood_resample_branch <= 0:
            c.prop(lv, "wood_subdiv")
        c.prop(lv, "prune")
        c = b.column(align=True)
        c.prop(lv, "leaves_mode")
        if lv.leaves_mode == 'REMOVE':
            c.prop(lv, "leaves_keep")
            c.prop(lv, "leaves_auto_scale")
            if not lv.leaves_auto_scale:
                c.prop(lv, "leaves_scale")
        else:
            c.prop(lv, "decimate_ratio")

    box.operator("arantools.tree_lod_add_level",
                 text="Add LOD Level" if len(lod.levels) else
                      "Add Default LOD Levels (3)", icon='ADD')
    if any(l.leaves_mode == 'REMOVE' for l in lod.levels):
        box.prop(lod, "seed")
    row = box.row()
    row.scale_y = 1.4
    row.operator("arantools.tree_lod_generate", icon='MOD_DECIM')


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_PG_TreeLODLevel,
    ARANTOOLS_PG_TreeLOD,
    ARANTOOLS_OT_TreeLODAddLevel,
    ARANTOOLS_OT_TreeLODRemoveLevel,
    ARANTOOLS_OT_TreeLODGenerate,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_tree_lod = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_TreeLOD)


def unregister():
    del bpy.types.Scene.arantools_tree_lod
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
