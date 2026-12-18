"""Trees from MANUAL meshes (hand-modelled trunk + leaves, e.g. the palm):
a tree kind of the tree tool. Their geometry is never changed and they get
no extra modifiers: each part keeps only its own mesh geonodes.

Membership: every leaf object points at its trunk (Object.arantools_tree_trunk,
survives renames); the trunk carries arantools_data_trunk + its settings
(Pivot Offset, Tip Height, Tree Height on the object).

The wind data is written IN TOOL, on the evaluated meshes, when the tree is
exported (and read the same way by the Debug tab) - like the generated trees:
    trunk pivot = trunk origin XY + Pivot Offset, trunk's lowest Z  (trunk space)
    crown pivot = centre of the trunk vertices above Tip Height (the trunk top):
                  leaves + crown-ring hair bend there; trunk-side scatter
                  hair (hair_kind 2) takes the trunk pivot
    UVMap1 = (pivot_x, pivot_y + 1)   UVMap2 = (pivot_z, tree max Z)
    UVMap3 = (0, 1)
    Attribute  trunk  (0.0001, 0, 0, 1)
               leaves (0.001, 0.001, random(face)^2, 1), seed per leaf object
Tree max Z = Tree Height, or 0 = the top of the whole tree (trunk + leaves).
"""
import bpy
import numpy as np
from bpy.types import Operator, PropertyGroup
from bpy.props import PointerProperty, FloatProperty, FloatVectorProperty

CANONICAL_UV = ('UVMap', 'UVMap1', 'UVMap2', 'UVMap3', 'UVMap4', 'UVMap5')
TRUNK_COLOR = (0.0001, 0.0, 0.0, 1.0)
OLD_GROUPS = ("AranTools_TreeDataTrunk", "AranTools_TreeDataLeaves")


def _geo_object(o):
    return o is not None and o.type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT'}


# ============================================================================
# Membership
# ============================================================================

def leaves_of(trunk):
    scn = bpy.context.scene
    objs = scn.objects if scn else bpy.data.objects
    return sorted((o for o in objs if o != trunk and o.arantools_tree_trunk == trunk),
                  key=lambda o: o.name)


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


def _write(me, pivot, tmz, color_fn):
    """pivot: (x, y, z) for the whole part, or a per-VERTEX (n, 3) array."""
    nl = len(me.loops)
    for n in ('UVMap1', 'UVMap2', 'UVMap3'):
        if n in me.uv_layers:
            me.uv_layers.remove(me.uv_layers[n])
    pv = np.asarray(pivot, np.float32)
    if pv.ndim == 2:
        cv = np.empty(nl, np.int32)
        me.loops.foreach_get("vertex_index", cv)
        pv = pv[cv]
    else:
        pv = np.tile(pv, (nl, 1))
    vals = {'UVMap1': np.column_stack((pv[:, 0], pv[:, 1] + 1.0)),
            'UVMap2': np.column_stack((pv[:, 2], np.full(nl, tmz, np.float32))),
            'UVMap3': np.tile(np.array((0.0, 1.0), np.float32), (nl, 1))}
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
    tm = _eval_mesh(trunk, dg, inv)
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
    for i, (o, me) in enumerate(leaf_meshes):

        def leaf_col(me, seed=i):
            lt = np.empty(len(me.loops), np.int32)
            fi = np.repeat(np.arange(len(me.polygons)), [p.loop_total for p in me.polygons])
            lt[:] = fi if fi.size == len(me.loops) else 0
            rng = np.random.default_rng(seed + 1)
            fr = rng.random(max(len(me.polygons), 1)).astype(np.float32) ** 2
            c = np.empty((len(me.loops), 4), np.float32)
            c[:, 0] = 0.001
            c[:, 1] = 0.001
            c[:, 2] = fr[lt] if len(me.polygons) else 0.0
            c[:, 3] = 1.0
            return c
        piv = crown
        if o == hair and "hair_kind" in me.attributes:
            # crown-ring hair bends with the crown; the scatter tufts on the
            # trunk side (kind 2) ride the trunk, like a generated tree's
            # leaves that hang on the trunk: trunk pivot
            k = np.empty(len(me.vertices), np.int32)
            me.attributes["hair_kind"].data.foreach_get("value", k)
            piv = np.tile(np.array(crown, np.float32), (len(k), 1))
            piv[k == 2] = pivot
        _write(me, piv, tmz, leaf_col)
        out.append(("Hair" if o == hair else "Leaves", o, me))
    return out


def build_export_mesh(trunk, extra=(), name=None, depsgraph=None):
    """Trunk + leaves with the data, joined into ONE mesh in the trunk's
    space, canonical UV order, 'Attribute' active. Returns the new object
    (unlinked)."""
    from . import tree_uv_geonode as _uv
    parts = data_meshes(trunk, depsgraph)
    meshes = []
    for _, o, me in parts:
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


class ARANTOOLS_OT_TreeDataExportMesh(Operator):
    """Bake the tree (trunk + leaves, modifiers evaluated, wind data
written) into ONE mesh '<Trunk>_Export' in the trunk's space with the
canonical UV order, ready for the FBX export. The sources are not changed"""
    bl_idname = "arantools.tree_data_export_mesh"
    bl_label = "Make Export Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        res = build_export_mesh(trunk)
        coll_name = f"{trunk.name}_Export"
        coll = bpy.data.collections.get(coll_name)
        if coll is None:
            coll = bpy.data.collections.new(coll_name)
            (trunk.users_collection[0] if trunk.users_collection
             else context.scene.collection).children.link(coll)
        coll.objects.link(res)
        self.report({'INFO'}, f"'{res.name}': {len(res.data.vertices)} verts, "
                    f"UVs {[u.name for u in res.data.uv_layers]}")
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def _mod_inputs(layout, mod, skip=("Trunk",)):
    if mod is None or mod.node_group is None:
        return
    ins = getattr(mod, "properties", None)
    col = layout.column(align=True)
    for it in mod.node_group.interface.items_tree:
        if getattr(it, "in_out", "") != "INPUT" or it.socket_type == 'NodeSocketGeometry' \
                or it.name in skip:
            continue
        if ins is not None and hasattr(ins, "inputs"):
            col.prop(getattr(ins.inputs, it.identifier), "value", text=it.name)
        else:
            col.prop(mod, f'["{it.identifier}"]', text=it.name)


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


def _source_row(layout, obj_label):
    """'From manual mesh': where this section of the tree comes from."""
    r = layout.row(align=True)
    r.label(text="Source:")
    sub = r.row(align=True)
    sub.alignment = 'RIGHT'
    sub.label(text=f"From manual mesh   {obj_label}", icon='MESH_DATA')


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
        r = layout.row()
        r.scale_y = 1.4
        r.operator("arantools.tree_data_export_mesh", icon='EXPORT')
        layout.label(text="One mesh in trunk space, canonical UVs, for the FBX.", icon='INFO')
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
        _source_row(box, trunk.name)
        r = box.row()
        r.operator("arantools.tree_debug_select", text=f"Select {trunk.name}",
                   icon='RESTRICT_SELECT_OFF').name = trunk.name
        box.label(text="Trunk pivot: its base (origin XY, lowest Z)", icon='EMPTY_AXIS')
        box.label(text="Leaves pivot: the crown (top of the trunk)", icon='EMPTY_AXIS')
        col = box.column(align=True)
        col.prop(trunk, "arantools_tree_pivot_offset")
        col.prop(trunk, "arantools_tree_tip_height", text="Crown From (height)")
        col.prop(trunk, "arantools_tree_height")
    else:
        lv = leaves_of(trunk)
        _source_row(box, f"{len(lv)} objects")
        col = box.column(align=True)
        for o in lv:
            r = col.row(align=True)
            r.operator("arantools.tree_debug_select", text=o.name, icon='RESTRICT_SELECT_OFF',
                       emboss=False).name = o.name
            r.operator("arantools.tree_ready_remove_leaf", text="", icon='X').name = o.name
        box.operator("arantools.tree_ready_add_leaves", icon='ADD')
        hair = hair_of(trunk)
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
            _mod_inputs(hb, hm, skip=("Trunk",))


def draw_box(layout, context):          # kept for older callers
    trunk = data_trunk_of(context.active_object)
    if trunk is not None:
        draw_ready_tree(layout, context, trunk)
    else:
        draw_make(layout, context)


_classes = (ARANTOOLS_PG_TreeDataOnly, ARANTOOLS_OT_TreeMakeReady,
            ARANTOOLS_OT_TreeReadyAddLeaves, ARANTOOLS_OT_TreeReadyRemoveLeaf,
            ARANTOOLS_OT_TreeDataRemove, ARANTOOLS_OT_TreeDataExportMesh)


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
              "arantools_tree_tip_height", "arantools_tree_height"):
        delattr(O, k)
    del bpy.types.Scene.arantools_tree_data
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
