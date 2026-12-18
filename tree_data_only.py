"""Trees from MANUAL meshes (hand-modelled trunk + leaves, e.g. the palm):
a tree kind of the tree tool. Their geometry is never changed and they get
no extra modifiers: each part keeps only its own mesh geonodes.

Membership: every leaf object points at its trunk (Object.arantools_tree_trunk,
survives renames); the trunk carries arantools_data_trunk + its settings
(Pivot Offset, Tip Height, Tree Height on the object).

The wind data is written IN TOOL, on the evaluated meshes, when the tree is
exported (and read the same way by the Debug tab) - like the generated trees:
    trunk pivot = trunk origin XY + Pivot Offset, trunk's lowest Z  (trunk space)
    crown       = centre of the trunk vertices above 'Crown From'
    leaf pivot  = each leaf object (frond) is ONE leaf: pivot at its vertex
                  nearest the crown (where it attaches), one flutter value
                  for the whole frond x (1 - Leaf Weight)
    hair pivot  = each strand is its own leaf: pivot at its root
                  (hair_root), one flutter value per strand
    UVMap1 = (pivot_x, pivot_y + 1)   UVMap2 = (pivot_z, tree max Z)
    UVMap3 = (0, 1)
    Attribute  trunk  (0.0001, 0, 0, 1)
               leaves (0.001, 0.001, flutter, 1)
Tree max Z = Tree Height, or 0 = the top of the whole tree (trunk + leaves).
"""
import bmesh
import bpy
import numpy as np
from bpy.types import Operator, PropertyGroup
from bpy.props import PointerProperty, FloatProperty, FloatVectorProperty

CANONICAL_UV = ('UVMap', 'UVMap1', 'UVMap2', 'UVMap3', 'UVMap4', 'UVMap5', 'UVMap6')
TRUNK_COLOR = (0.0001, 0.0, 0.0, 1.0)
OLD_GROUPS = ("AranTools_TreeDataTrunk", "AranTools_TreeDataLeaves")


def _geo_object(o):
    return o is not None and o.type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT'}


# ============================================================================
# Membership
# ============================================================================

def _geo(o):
    return o is not None and o.type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT'}


def trunk_mesh_of(trunk):
    """The object whose mesh IS the trunk (Trunk Source); the tree itself
    when none is picked."""
    src = trunk.arantools_tree_trunk_source
    return src if _geo(src) and src != trunk else trunk


def leaves_of(trunk):
    """Leaves Source: the picked objects, or every mesh in a collection."""
    scn = bpy.context.scene
    objs = scn.objects if scn else bpy.data.objects
    picked = [o for o in objs if o != trunk and o.arantools_tree_trunk == trunk]
    if trunk.arantools_tree_leaves_mode == 'COLLECTION':
        c = trunk.arantools_tree_leaves_collection
        tm = trunk_mesh_of(trunk)
        out = [o for o in (c.all_objects if c else ()) if _geo(o) and o not in (trunk, tm)]
        out += [o for o in picked if o not in out and _palm_hair_mod(o)]   # its hair stays
        return sorted(out, key=lambda o: o.name)
    return sorted(picked, key=lambda o: o.name)


def _palm_hair_mod(o):
    return any(m.type == 'NODES' and m.node_group and m.node_group.name == "AranTools_PalmHair"
               for m in o.modifiers)


def data_trunk_of(obj):
    """Trunk of a manual-mesh tree, for its trunk or any of its leaves."""
    if obj is None:
        return None
    if obj.get("arantools_data_trunk"):
        return obj
    t = getattr(obj, "arantools_tree_trunk", None)
    return t if t is not None and t.get("arantools_data_trunk") else None


def hair_of(trunk):
    from . import tree_palm_hair as _ph
    for o in leaves_of(trunk):
        if any(m.type == 'NODES' and m.node_group and m.node_group.name == _ph.GROUP
               for m in o.modifiers):
            return o
    return None


def make_ready_tree(trunk, leaves):
    trunk["arantools_data_trunk"] = True
    if not isinstance(trunk.get("arantools_tree_collection"), bpy.types.Collection) \
            and trunk.users_collection:
        trunk["arantools_tree_collection"] = trunk.users_collection[0]
    for o in leaves:
        if o != trunk and _geo_object(o):
            o.arantools_tree_trunk = trunk
    return trunk


def unmake_leaf(trunk, o):
    o.arantools_tree_trunk = None


def _old_input(mod, name):
    for it in mod.node_group.interface.items_tree:
        if getattr(it, "in_out", "") == "INPUT" and it.name == name:
            ins = getattr(mod, "properties", None)
            if ins is not None and hasattr(ins, "inputs"):
                return getattr(ins.inputs, it.identifier).value
            return mod.get(it.identifier)
    return None


def migrate_old_modifiers():
    """Files made with the first version: 'Tree Data | ...' GN modifiers ->
    pointer + trunk settings; the modifiers and their node groups go."""
    n = 0
    for o in bpy.data.objects:
        for m in list(getattr(o, "modifiers", [])):
            g = m.node_group.name if m.type == 'NODES' and m.node_group else ""
            if g == OLD_GROUPS[0]:
                o["arantools_data_trunk"] = True
                o.arantools_tree_pivot_offset = _old_input(m, "Pivot Offset") or (0, 0, 0)
                o.arantools_tree_tip_height = _old_input(m, "Tip Height") or 0.95
                o.arantools_tree_height = _old_input(m, "Tree Height") or 0.0
            elif g == OLD_GROUPS[1]:
                t = _old_input(m, "Trunk")
                if t is not None:
                    o.arantools_tree_trunk = t
            else:
                continue
            o.modifiers.remove(m)
            n += 1
        for k in ("arantools_data_leaves", "arantools_data_leaf_of"):
            if k in o:
                del o[k]
    for g in OLD_GROUPS:
        ng = bpy.data.node_groups.get(g)
        if ng is not None and ng.users == 0:
            bpy.data.node_groups.remove(ng)
    return n


@bpy.app.handlers.persistent
def _on_load(_):
    try:
        migrate_old_modifiers()
    except Exception as e:
        print("arantools: manual tree migrate failed:", e)


# ============================================================================
# The data (in tool)
# ============================================================================

def _eval_mesh(o, dg, inv):
    ev = o.evaluated_get(dg)
    me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=dg)
    me.transform(inv @ o.matrix_world)
    return me


def _write(me, pivot, tmz, color_fn, branch=(0.0, 0.0)):
    """pivot: (x, y, z) for the whole part, or a per-VERTEX (n, 3) array.
    branch: UVMap6 (random 0..1, order 0..1) - one pair, or per-VERTEX (n, 2)."""
    nl = len(me.loops)
    for n in ('UVMap1', 'UVMap2', 'UVMap3', 'UVMap4', 'UVMap5', 'UVMap6'):
        if n in me.uv_layers:
            me.uv_layers.remove(me.uv_layers[n])
    # only the first artist UV is exported (Blender holds 8 UV layers): drop the rest
    for lay in [l.name for l in me.uv_layers][1:]:
        me.uv_layers.remove(me.uv_layers[lay])
    pv = np.asarray(pivot, np.float32)
    if pv.ndim == 2:
        cv = np.empty(nl, np.int32)
        me.loops.foreach_get("vertex_index", cv)
        pv = pv[cv]
    else:
        pv = np.tile(pv, (nl, 1))
    vals = {'UVMap1': np.column_stack((pv[:, 0], pv[:, 1] + 1.0)),
            'UVMap2': np.column_stack((pv[:, 2], np.full(nl, tmz, np.float32))),
            'UVMap3': np.tile(np.array((0.0, 1.0), np.float32), (nl, 1)),
            'UVMap4': np.zeros((nl, 2), np.float32),
            'UVMap5': np.zeros((nl, 2), np.float32)}
    bv = np.asarray(branch, np.float32)
    if bv.ndim == 2:
        cv = np.empty(nl, np.int32)
        me.loops.foreach_get("vertex_index", cv)
        vals['UVMap6'] = bv[cv]
    else:
        vals['UVMap6'] = np.tile(bv, (nl, 1))
    for n, v in vals.items():
        lay = me.uv_layers.new(name=n, do_init=False)
        lay.data.foreach_set("uv", np.ascontiguousarray(v, np.float32).ravel())
    ca = me.color_attributes.get("Attribute")
    if ca is not None:
        me.color_attributes.remove(ca)
    ca = me.color_attributes.new("Attribute", 'FLOAT_COLOR', 'CORNER')
    ca.data.foreach_set("color", color_fn(me).ravel())
    me.color_attributes.active_color = ca


def data_meshes(trunk, depsgraph=None):
    """[(role, object, mesh)]: evaluated trunk + leaves in TRUNK space with
    the wind data written. Caller removes the meshes."""
    dg = depsgraph or bpy.context.evaluated_depsgraph_get()
    inv = trunk.matrix_world.inverted()
    tm = _eval_mesh(trunk_mesh_of(trunk), dg, inv)
    # back to trunk OBJECT space for the pivot: the mesh is already there
    co = np.empty(len(tm.vertices) * 3, np.float32)
    tm.vertices.foreach_get("co", co)
    z = co[2::3] if co.size else np.zeros(1, np.float32)
    off = trunk.arantools_tree_pivot_offset
    pivot = (off[0], off[1], float(z.min()) + off[2])
    # crown = centre of the trunk's top (vertices above Tip Height)
    pts = co.reshape(-1, 3) if co.size else np.zeros((1, 3), np.float32)
    zt = z.min() + (z.max() - z.min()) * trunk.arantools_tree_tip_height
    crown = tuple(float(v) for v in pts[z >= zt].mean(0))
    nl = len(tm.loops)
    leaf_meshes = [(o, _eval_mesh(o, dg, inv)) for o in leaves_of(trunk)]
    top = float(z.max())                   # tree max Z = top of the WHOLE tree
    for _, me in leaf_meshes:
        if len(me.vertices):
            lz = np.empty(len(me.vertices) * 3, np.float32)
            me.vertices.foreach_get("co", lz)
            top = max(top, float(lz[2::3].max()))
    tmz = trunk.arantools_tree_height if trunk.arantools_tree_height > 0 else top
    _write(tm, pivot, tmz, lambda me: np.tile(np.array(TRUNK_COLOR, np.float32), (nl, 1)))
    out = [("Trunk", trunk, tm)]
    hair = hair_of(trunk)
    weight = min(max(trunk.arantools_tree_leaf_weight, 0.0), 1.0)
    for i, (o, me) in enumerate(leaf_meshes):
        nl_ = len(me.loops)
        cv = np.empty(nl_, np.int32)
        me.loops.foreach_get("vertex_index", cv)
        vco = np.empty(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", vco)
        vco = vco.reshape(-1, 3)
        rng = np.random.default_rng(i + 1)
        if o == hair and "hair_root" in me.attributes:
            # every strand is its own leaf: pivot at its root, one flutter
            # value per strand (hair is light: no weight)
            r = np.empty(len(me.vertices) * 3, np.float32)
            me.attributes["hair_root"].data.foreach_get("vector", r)
            m = np.array(inv @ o.matrix_world, np.float32)
            r = r.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]      # hair space -> trunk
            piv = r
            key = np.round(r, 2)
            h = np.mod(np.abs(np.sin(key @ np.array([12.9898, 78.233, 37.719], np.float32))
                              * 43758.5453), 1.0)
            flutter_v = (h ** 2).astype(np.float32)
            br = np.column_stack((np.mod(h * 7.31, 1.0), np.ones(len(h)))).astype(np.float32)
        else:
            # a frond is one leaf: pivot where it attaches (its vertex nearest
            # the crown), one flutter value for the whole frond, damped by
            # Leaf Weight (heavy palm fronds flutter less)
            near = int(np.argmin(np.linalg.norm(vco - np.array(crown, np.float32), axis=1))) \
                if len(vco) else 0
            piv = tuple(float(v) for v in vco[near]) if len(vco) else crown
            flutter_v = np.full(len(me.vertices), (rng.random() ** 2) * (1.0 - weight),
                                np.float32)
            br = (float(np.random.default_rng([0xB4A, i]).random()),
                  i / max(len(leaf_meshes) - 1, 1))

        def leaf_col(me, fv=flutter_v, cv=cv):
            c = np.empty((len(me.loops), 4), np.float32)
            c[:, 0] = 0.001
            c[:, 1] = 0.001
            c[:, 2] = fv[cv] if len(fv) else 0.0
            c[:, 3] = 1.0
            return c
        _write(me, piv, tmz, leaf_col, br)
        out.append(("Hair" if o == hair else "Leaves", o, me))
    return out


def _decimate(me, ratio):
    """Collapse-decimate a part mesh in place (wind data is per part, so it
    survives: every vertex of a part carries the same pivot)."""
    tmp = bpy.data.objects.new("__tdx_dec", me)
    bpy.context.scene.collection.objects.link(tmp)
    mod = tmp.modifiers.new("LOD", 'DECIMATE')
    mod.ratio = ratio
    dg = bpy.context.evaluated_depsgraph_get()
    dg.update()
    new = bpy.data.meshes.new_from_object(tmp.evaluated_get(dg),
                                          preserve_all_data_layers=True, depsgraph=dg)
    bpy.data.objects.remove(tmp)
    me.clear_geometry()
    bm = bmesh.new()
    bm.from_mesh(new)
    bm.to_mesh(me)
    bm.free()
    bpy.data.meshes.remove(new)


def build_export_mesh(trunk, extra=(), name=None, depsgraph=None, ratio=1.0):
    """Trunk + leaves with the data, joined into ONE mesh in the trunk's
    space, canonical UV order, 'Attribute' active. Returns the new object
    (unlinked). ratio < 1 decimates trunk + leaves (not the hair)."""
    from . import tree_uv_geonode as _uv
    parts = data_meshes(trunk, depsgraph)
    meshes = []
    for role, o, me in parts:
        if ratio < 1.0 and role != "Hair" and len(me.polygons) > 8:
            _decimate(me, ratio)
        art = [u for u in me.uv_layers if u.name not in CANONICAL_UV[1:]]
        for u in art[1:]:
            me.uv_layers.remove(me.uv_layers[u.name])
        if art and art[0].name != 'UVMap':
            me.uv_layers[art[0].name].name = 'UVMap'
        meshes.append(me)
    name = name or f"{trunk.name}_Export"
    old = bpy.data.objects.get(name)
    if old is not None:
        om = old.data
        bpy.data.objects.remove(old)
        if om and om.users == 0:
            bpy.data.meshes.remove(om)
    tmp = [bpy.data.objects.new(f"__tdx_{i}", me) for i, me in enumerate(meshes)]
    coll = bpy.context.scene.collection
    for t in tmp:
        coll.objects.link(t)
    with bpy.context.temp_override(active_object=tmp[0], object=tmp[0],
                                   selected_objects=tmp, selected_editable_objects=tmp):
        bpy.ops.object.join()
    res = tmp[0]
    coll.objects.unlink(res)
    for me in meshes[1:]:
        if me.users == 0:
            bpy.data.meshes.remove(me)
    res.name = name
    res.data.name = name
    _uv._reorder_uv_layers(res.data, CANONICAL_UV)
    ca = res.data.color_attributes.get("Attribute")
    if ca is not None:
        res.data.color_attributes.active_color = ca
        res.data.color_attributes.render_color_index = list(res.data.color_attributes).index(ca)
    res.matrix_world = trunk.matrix_world.copy()
    return res


# ============================================================================
# Operators
# ============================================================================

_TABS = (('TRUNK', "Trunk", 'MESH_CYLINDER'), ('LEAVES', "Leaves", 'OUTLINER_OB_POINTCLOUD'))


class ARANTOOLS_PG_TreeDataOnly(PropertyGroup):
    tab: bpy.props.EnumProperty(
        name="Manual-mesh Tree Section",
        items=[(k, n, "", i, x) for x, (k, n, i) in enumerate(_TABS)], default='TRUNK')
    debug_view: bpy.props.EnumProperty(
        name="Data View",
        description="Draw the trees' wind data on them in the viewport",
        items=lambda self, ctx: __import__(__package__ + ".tree_debug",
                                           fromlist=["VIEWS"]).VIEWS,
        update=lambda self, ctx: __import__(__package__ + ".tree_debug",
                                            fromlist=["set_view"]).set_view(ctx))
    show_debug: bpy.props.BoolProperty(
        name="Debug", description="Show every tree's wind data under the list", default=False)


class ARANTOOLS_OT_TreeMakeReady(Operator):
    """Make a TREE from manual meshes: the ACTIVE object is the trunk, the
other selected objects are its leaves. Nothing is added to them: the tool
writes the wind data when it exports the tree"""
    bl_idname = "arantools.tree_make_ready"
    bl_label = "Make Tree from Manual Meshes"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _geo_object(context.active_object)

    def execute(self, context):
        trunk = context.active_object
        leaves = [o for o in context.selected_objects if o != trunk and _geo_object(o)]
        make_ready_tree(trunk, leaves)
        context.scene.arantools_tree_data.tab = 'TRUNK'
        self.report({'INFO'}, f"Tree '{trunk.name}': trunk + {len(leaves)} leaves")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeReadyAddLeaves(Operator):
    """Add the selected objects to this tree's leaves"""
    bl_idname = "arantools.tree_ready_add_leaves"
    bl_label = "Add Selected as Leaves"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        sel = [o for o in context.selected_objects if o != trunk and _geo_object(o)
               and data_trunk_of(o) in (None, trunk)]
        make_ready_tree(trunk, sel)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeReadyRemoveLeaf(Operator):
    """Take this object out of the tree's leaves (the object stays)"""
    bl_idname = "arantools.tree_ready_remove_leaf"
    bl_label = "Remove Leaf"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty()

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        o = bpy.data.objects.get(self.name)
        if trunk is None or o is None:
            return {'CANCELLED'}
        unmake_leaf(trunk, o)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDataRemove(Operator):
    """Stop this being a tree. The meshes were never changed and stay"""
    bl_idname = "arantools.tree_data_remove"
    bl_label = "Unmake Tree"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty()

    def execute(self, context):
        trunk = data_trunk_of(bpy.data.objects.get(self.tree_name)
                              or context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        for o in leaves_of(trunk):
            o.arantools_tree_trunk = None
        del trunk["arantools_data_trunk"]
        return {'FINISHED'}


# ---------------------------------------------------------------- LODs

def _hair_get(mod, key):
    from . import tree_palm_hair as _ph
    it = _ph.socket_keys(mod.node_group).get(key)
    if it is None:
        return None
    ins = getattr(mod, "properties", None)
    if ins is not None and hasattr(ins, "inputs"):
        return getattr(ins.inputs, it.identifier).value
    return mod[it.identifier]


_HAIR_LOD_KEYS = ("Crown Density", "Scatter Density", "Crown Width", "Scatter Width")


def build_lods(trunk, context):
    """<Trunk>_LOD0..n in '<Trunk>_LODs', stacked on the scene LOD axis.
    Per level: hair density x Keep (cards widened by 1/sqrt(Keep) with Auto
    Enlarge, else x Enlarge), trunk + leaves decimated to Ratio."""
    from mathutils import Matrix, Vector
    from . import tree_palm_hair as _ph
    lod = context.scene.arantools_tree_lod
    hair = hair_of(trunk)
    mod = next((m for m in hair.modifiers if m.type == 'NODES' and m.node_group
                and m.node_group.name == _ph.GROUP), None) if hair else None
    saved = {k: _hair_get(mod, k) for k in _HAIR_LOD_KEYS} if mod else {}
    coll = bpy.data.collections.get(f"{trunk.name}_LODs")
    if coll is None:
        coll = bpy.data.collections.new(f"{trunk.name}_LODs")
        (trunk.users_collection[0] if trunk.users_collection
         else context.scene.collection).children.link(coll)
    made, report = [], []
    try:
        for i, lv in enumerate([None] + list(lod.levels)):
            if mod is not None:
                keep = 1.0 if lv is None else lv.leaves_keep
                grow = (1.0 if lv is None else
                        (keep ** -0.5 if lv.leaves_auto_scale else lv.leaves_scale))
                for k in _HAIR_LOD_KEYS:
                    if saved.get(k) is not None:
                        _ph._set_input(mod, k, saved[k] * (keep if "Density" in k else grow))
                hair.update_tag()
            dg = context.evaluated_depsgraph_get()
            dg.update()
            name = f"{trunk.name}_LOD{i}"
            old = bpy.data.objects.get(name)
            if old is not None:
                om = old.data
                bpy.data.objects.remove(old)
                if om and om.users == 0:
                    bpy.data.meshes.remove(om)
            o = build_export_mesh(trunk, name=name, depsgraph=dg,
                                  ratio=1.0 if lv is None else lv.decimate_ratio)
            coll.objects.link(o)
            made.append(o)
            report.append(f"LOD{i}: {len(o.data.polygons)} faces")
    finally:
        for k, v in saved.items():
            if v is not None:
                _ph._set_input(mod, k, v)
        if hair:
            hair.update_tag()
    ax = 'XYZ'.index(lod.axis)
    spacing = lod.spacing
    if spacing <= 0 and made:
        pts = [made[0].matrix_world @ Vector(c) for c in made[0].bound_box]
        spacing = max(max(p[ax] for p in pts) - min(p[ax] for p in pts), 0.1) * 1.25
    for i, o in enumerate(made):
        off = Vector((0, 0, 0))
        off[ax] = spacing * (i + 1)   # LOD0 sits one step away: the editing tree stays free
        o.matrix_world = Matrix.Translation(off) @ o.matrix_world
    return made, report


class ARANTOOLS_OT_TreeDataLODs(Operator):
    """Build <Tree>_LOD0..n from this manual tree with the LOD levels below:
hair thinned by Keep (cards widened), trunk + leaves decimated by Ratio,
all wind data written; stacked along the LOD axis"""
    bl_idname = "arantools.tree_data_lods"
    bl_label = "Generate LODs"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return data_trunk_of(context.active_object) is not None and context.mode == 'OBJECT'

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if not len(context.scene.arantools_tree_lod.levels):
            bpy.ops.arantools.tree_lod_add_level()
        made, report = build_lods(trunk, context)
        self.report({'INFO'}, " | ".join(report))
        return {'FINISHED'}


def _draw_lods(layout, context):
    lod = context.scene.arantools_tree_lod
    box = layout.box()
    head = box.row(align=True)
    head.label(text="LODs", icon='MOD_DECIM')
    head.prop(lod, "axis", expand=True)
    box.prop(lod, "spacing")
    for i, lv in enumerate(lod.levels, 1):
        r = box.row(align=True)
        r.label(text=f"LOD{i}")
        r.prop(lv, "leaves_keep", text="Hair Keep")
        r.prop(lv, "decimate_ratio", text="Mesh Ratio")
        r.operator("arantools.tree_lod_remove_level", text="", icon='X').index = i - 1
    r = box.row(align=True)
    r.operator("arantools.tree_lod_add_level", text="Add Level", icon='ADD')
    r.operator("arantools.tree_data_lods", icon='MOD_DECIM')


def export_folder():
    """Same place as the other trees' FBX: <blend folder>/<blend name>/
    ExportedAssets/StaticMesh."""
    import os
    path = bpy.data.filepath
    base = os.path.splitext(os.path.basename(path))[0] if path else "Untitled"
    return os.path.join(os.path.dirname(path) if path else bpy.app.tempdir, base,
                        "ExportedAssets", "StaticMesh")


def export_name(trunk):
    return trunk.arantools_tree_export_name.strip() or f"SM_{trunk.name}"


class ARANTOOLS_OT_TreeDataExportFBX(Operator):
    """Export this tree straight to its FBX: trunk + leaves joined in the
trunk's space, canonical UVs, wind data written. Everything is built in
memory and thrown away: no extra object ever appears in the scene"""
    bl_idname = "arantools.tree_data_export_fbx"
    bl_label = "Export FBX"
    bl_options = {'REGISTER'}

    def execute(self, context):
        import os
        from mathutils import Vector
        trunk = data_trunk_of(context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        folder = export_folder()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, export_name(trunk) + ".fbx")
        sel = list(context.selected_objects)
        act = context.view_layer.objects.active
        res = build_export_mesh(trunk, name="__arantools_export_tmp")
        me = res.data
        coll = context.scene.collection
        coll.objects.link(res)
        try:
            res.matrix_world.translation = Vector((0, 0, 0))
            for o in sel:
                o.select_set(False)
            res.select_set(True)
            context.view_layer.objects.active = res
            res.name = export_name(trunk)       # FBX object name = asset name
            bpy.ops.export_scene.fbx(
                filepath=path, use_selection=True, object_types={'MESH'},
                apply_unit_scale=True, apply_scale_options='FBX_SCALE_NONE',
                mesh_smooth_type='FACE', use_tspace=False, use_mesh_modifiers=True,
                colors_type='SRGB', prioritize_active_color=True, add_leaf_bones=False,
                bake_anim=False, use_custom_props=True, axis_forward='-Y', axis_up='Z')
            n = len(me.vertices)
        finally:
            bpy.data.objects.remove(res)
            if me.users == 0:
                bpy.data.meshes.remove(me)
            for o in sel:
                if o.name in context.view_layer.objects:
                    o.select_set(True)
            context.view_layer.objects.active = act
        self.report({'INFO'}, f"Exported {os.path.basename(path)} ({n:,} verts)")
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def _mod_inputs(layout, mod, skip=("Trunk",)):
    """The modifier's inputs, grouped by its node-group panels (collapsible,
    open state kept per panel)."""
    if mod is None or mod.node_group is None:
        return
    ins = getattr(mod, "properties", None)

    def prop(col, it):
        if ins is not None and hasattr(ins, "inputs"):
            col.prop(getattr(ins.inputs, it.identifier), "value", text=it.name)
        else:
            col.prop(mod, f'["{it.identifier}"]', text=it.name)

    def ok(it):
        return getattr(it, "item_type", "") == 'SOCKET' and it.in_out == 'INPUT' \
            and it.socket_type != 'NodeSocketGeometry' and it.name not in skip

    loose = layout.column(align=True)
    for it in mod.node_group.interface.items_tree:
        if getattr(it, "item_type", "") == 'PANEL':
            kids = [c for c in it.interface_items if ok(c)]
            if not kids:
                continue
            head, body = layout.panel(f"arantools_{mod.node_group.name}_{it.name}",
                                      default_closed=it.default_closed)
            head.label(text=it.name)
            if body:
                col = body.column(align=True)
                for c in kids:
                    prop(col, c)
        elif ok(it) and it.parent.parent is None:
            prop(loose, it)


def _find_mod(o, group_name):
    return next((m for m in o.modifiers if m.type == 'NODES' and m.node_group
                 and m.node_group.name == group_name), None) if o else None


def draw_make(layout, context):
    """'Not a tree yet' offer for a ready-made mesh / curve."""
    o = context.active_object
    if not _geo_object(o) or data_trunk_of(o) is not None:
        return
    box = layout.box()
    n = len([s for s in context.selected_objects if s != o and _geo_object(s)])
    box.label(text="Tree from manual meshes?", icon='OUTLINER_OB_CURVES')
    r = box.row()
    r.scale_y = 1.4
    r.operator("arantools.tree_make_ready",
               text=f"Make Tree: '{o.name}' = trunk, {n} selected = leaves", icon='ADD')
    box.label(text="Never changes the meshes: the data is written on export.", icon='INFO')


def draw_ready_tree(layout, context, trunk):
    from . import tree_debug as _dbg
    from . import tree_palm_hair as _ph
    from . import tree_object as _to
    s = context.scene.arantools_tree_data
    props = context.scene.arantools_tree_branch
    head = layout.row(align=True)
    head.label(text=trunk.name, icon='OUTLINER_OB_CURVES')
    k = head.row()
    k.alignment = 'RIGHT'
    k.active = False
    k.label(text="from manual meshes")
    head.operator("arantools.tree_data_remove", text="", icon='X')
    _to.draw_mode_row(layout, props)

    if props.tree_mode == 'EXPORT':
        import os
        col = layout.column(align=True)
        col.prop(trunk, "arantools_tree_export_name", text="Name",
                 placeholder=f"SM_{trunk.name}")
        r = layout.row()
        r.scale_y = 1.5
        r.operator("arantools.tree_data_export_fbx", icon='EXPORT',
                   text=f"Export {export_name(trunk)}.fbx")
        sub = layout.row()
        sub.active = False
        sub.label(text=os.path.relpath(export_folder(), os.path.dirname(bpy.data.filepath))
                  if bpy.data.filepath else export_folder(), icon='FILE_FOLDER')
        _draw_lods(layout, context)
        return
    if props.tree_mode == 'DEBUG':
        _dbg.draw(layout, context, only=trunk.name)
        return

    row = layout.row(align=True)
    row.scale_y = 1.3
    row.prop(s, "tab", expand=True)
    tab = s.tab if s.tab in ('TRUNK', 'LEAVES') else 'TRUNK'
    box = layout.box()
    if tab == 'TRUNK':
        r = box.row(align=True)
        r.prop(trunk, "arantools_tree_trunk_source", text="Source",
               placeholder=f"{trunk.name} (this object)")
        tmo = trunk_mesh_of(trunk)
        r.operator("arantools.tree_debug_select", text="",
                   icon='RESTRICT_SELECT_OFF').name = tmo.name
        box.label(text="Trunk pivot: its base (origin XY, lowest Z)", icon='EMPTY_AXIS')
        box.label(text="Each frond / hair strand: its own pivot where it attaches",
                  icon='EMPTY_AXIS')
        col = box.column(align=True)
        col.prop(trunk, "arantools_tree_pivot_offset")
        col.prop(trunk, "arantools_tree_tip_height", text="Crown From (height)")
        col.prop(trunk, "arantools_tree_height")
        col.prop(trunk, "arantools_tree_leaf_weight")
    else:
        import re
        hair = hair_of(trunk)
        lv = [o for o in leaves_of(trunk) if o != hair]
        r = box.row(align=True)
        r.prop(trunk, "arantools_tree_leaves_mode", text="Source")
        if trunk.arantools_tree_leaves_mode == 'COLLECTION':
            box.prop(trunk, "arantools_tree_leaves_collection", text="")
        groups = {}
        for o in lv:
            groups.setdefault(re.sub(r"[ ._-]?\d+$", "", o.name), []).append(o)
        for base, objs in groups.items():
            if len(objs) == 1:
                r = box.row(align=True)
                r.operator("arantools.tree_debug_select", text=objs[0].name,
                           icon='RESTRICT_SELECT_OFF').name = objs[0].name
                r.operator("arantools.tree_ready_remove_leaf", text="",
                           icon='X').name = objs[0].name
                continue
            head, body = box.panel(f"arantools_leafgroup_{trunk.name}_{base}",
                                   default_closed=True)
            head.label(text=f"{base}  x{len(objs)}", icon='OUTLINER_OB_MESH')
            if body:
                col = body.column(align=True)
                for o in objs:
                    r = col.row(align=True)
                    r.operator("arantools.tree_debug_select", text=o.name,
                               icon='RESTRICT_SELECT_OFF', emboss=False).name = o.name
                    r.operator("arantools.tree_ready_remove_leaf", text="",
                               icon='X').name = o.name
        if trunk.arantools_tree_leaves_mode == 'OBJECTS':
            box.operator("arantools.tree_ready_add_leaves", icon='ADD')
        hb = layout.box()
        hb.label(text="Palm Hair", icon='CURVES')
        if hair is None:
            hb.operator("arantools.palm_hair_add", icon='ADD')
        else:
            hm = _find_mod(hair, _ph.GROUP)
            r = hb.row(align=True)
            r.operator("arantools.tree_debug_select", text=hair.name,
                       icon='RESTRICT_SELECT_OFF').name = hair.name
            r.operator("arantools.palm_hair_rebuild", text="", icon='NODETREE')
            hb.operator("arantools.palm_hair_cards", icon='MESH_GRID')
            _mod_inputs(hb, hm, skip=("Trunk",))


def draw_box(layout, context):          # kept for older callers
    trunk = data_trunk_of(context.active_object)
    if trunk is not None:
        draw_ready_tree(layout, context, trunk)
    else:
        draw_make(layout, context)


_classes = (ARANTOOLS_PG_TreeDataOnly, ARANTOOLS_OT_TreeMakeReady,
            ARANTOOLS_OT_TreeReadyAddLeaves, ARANTOOLS_OT_TreeReadyRemoveLeaf,
            ARANTOOLS_OT_TreeDataRemove, ARANTOOLS_OT_TreeDataExportFBX,
            ARANTOOLS_OT_TreeDataLODs)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_tree_data = PointerProperty(type=ARANTOOLS_PG_TreeDataOnly)
    O = bpy.types.Object
    O.arantools_tree_trunk = PointerProperty(
        type=bpy.types.Object, name="Tree Trunk",
        description="Trunk of the manual-mesh tree this object is a leaf of")
    O.arantools_tree_pivot_offset = FloatVectorProperty(
        name="Pivot Offset", subtype='TRANSLATION', size=3,
        description="Moves the pivot from (trunk origin XY, lowest Z), trunk space")
    O.arantools_tree_tip_height = FloatProperty(
        name="Tip Height", default=0.95, min=0.0, soft_max=1.0,
        description="The crown pivot (leaves + crown hair) is the centre of the "
                    "trunk vertices above this fraction of its height")
    O.arantools_tree_trunk_source = PointerProperty(
        type=bpy.types.Object, name="Trunk Source",
        description="Object whose mesh is the trunk (empty = this object)")
    O.arantools_tree_leaves_mode = bpy.props.EnumProperty(
        name="Leaves Source",
        items=(('OBJECTS', "Picked Meshes", "The objects added as leaves", 'OBJECT_DATA', 0),
               ('COLLECTION', "Collection", "Every mesh in a collection: add or remove "
                "meshes there and the tree follows", 'OUTLINER_COLLECTION', 1)),
        default='OBJECTS')
    O.arantools_tree_leaves_collection = PointerProperty(
        type=bpy.types.Collection, name="Leaves Collection")
    O.arantools_tree_leaf_weight = FloatProperty(
        name="Leaf Weight", default=0.6, min=0.0, max=1.0, subtype='FACTOR',
        description="How heavy each leaf (frond) is: damps its flutter (Colour B). "
                    "0 = a light leaf, 1 = no flutter")
    O.arantools_tree_export_name = bpy.props.StringProperty(
        name="FBX Name", description="Exported file name (without .fbx); empty = SM_<Tree>")
    O.arantools_tree_height = FloatProperty(
        name="Tree Height", default=0.0, min=0.0,
        description="Tree max Z written to UVMap2.V (trunk space). 0 = top of the whole tree")
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)


def unregister():
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    O = bpy.types.Object
    for k in ("arantools_tree_trunk", "arantools_tree_pivot_offset",
              "arantools_tree_leaf_weight", "arantools_tree_export_name",
              "arantools_tree_trunk_source", "arantools_tree_leaves_mode",
              "arantools_tree_leaves_collection",
              "arantools_tree_tip_height", "arantools_tree_height"):
        delattr(O, k)
    del bpy.types.Scene.arantools_tree_data
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
