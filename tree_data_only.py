"""Data-only tree mode: write the tree wind data onto a READY-MADE tree
(hand-modelled trunk + leaves, e.g. the palm) WITHOUT touching its geometry.

The artist assigns a Trunk object and the Leaves (a collection, or the
selected objects). Each part gets a Geometry Nodes modifier, last in its
stack, that only STORES attributes - positions / topology never change:

Trunk  (AranTools_TreeDataTrunk)
    branch_base_x/y/z = trunk pivot (object origin XY + Pivot Offset, lowest Z)
    branch_t          = height along the trunk, 1 at and above Tip Height
    branch_depth      = 0, tree_max_z = Tree Height (0 = trunk top)
    UVMap1 = (base_x, base_y + 1)   UVMap2 = (base_z, tree_max_z)
    UVMap3 = (0, 1)                 Attribute = (0.0001, 0, 0, 1)
Leaves (AranTools_TreeDataLeaves)
    every vertex samples the nearest trunk tip (branch_t > 0.99) and takes
    its pivot + tree_max_z, exactly like the generated trees' Leaves UV:
    UVMap1/2/3 as above, Attribute = (0.001, 0.001, random(face)^2, 1)

Pivot values are in the TRUNK's object space (the trunk is the export
origin); the trunk geometry is brought into each leaf's space only for the
nearest-tip search, so leaves may have any transform / parent.
"Make Export Mesh" bakes trunk + leaves into one mesh in trunk space with
the canonical UV order, ready for the FBX export.
"""
import bpy
from bpy.types import Operator, PropertyGroup
from bpy.props import PointerProperty

TRUNK_GROUP = "AranTools_TreeDataTrunk"
LEAVES_GROUP = "AranTools_TreeDataLeaves"
TRUNK_MOD = "Tree Data | Trunk"
LEAVES_MOD = "Tree Data | Leaves"
CANONICAL_UV = ('UVMap', 'UVMap1', 'UVMap2', 'UVMap3', 'UVMap4', 'UVMap5')


# ============================================================================
# Node groups
# ============================================================================

def _new_group(name, rebuild):
    ng = bpy.data.node_groups.get(name)
    if ng is not None and not rebuild:
        return ng, False
    if ng is None:
        ng = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    else:
        ng.nodes.clear()
        for it in list(ng.interface.items_tree):
            ng.interface.remove(it)
    return ng, True


def _helpers(nt):
    def mk(typ, x, y, **kw):
        n = nt.nodes.new(typ)
        n.location = (x, y)
        for k, v in kw.items():
            setattr(n, k, v)
        return n

    def link(o, oid, i, iid):
        nt.links.new(o.outputs[oid], i.inputs[iid])
    return mk, link


def _store(mk, link, nt, src, src_out, name, dtype, domain, x, y):
    s = mk('GeometryNodeStoreNamedAttribute', x, y, data_type=dtype, domain=domain)
    s.inputs['Name'].default_value = name
    nt.links.new(src.outputs[src_out], s.inputs['Geometry'])
    return s


def _store_uvs_and_color(mk, link, nt, geo, geo_out, bx, by, bz, tmz, color_sock, x0):
    """UVMap1/2/3 + Attribute, stored in TexCoord order (creation order)."""
    by1 = mk('ShaderNodeMath', x0 - 400, 500, operation='ADD')
    nt.links.new(by, by1.inputs[0])
    by1.inputs[1].default_value = 1.0          # shader "Fix Axis" pre-compensation
    uv1 = mk('ShaderNodeCombineXYZ', x0 - 200, 500)
    nt.links.new(bx, uv1.inputs['X'])
    link(by1, 'Value', uv1, 'Y')
    uv2 = mk('ShaderNodeCombineXYZ', x0 - 200, 300)
    nt.links.new(bz, uv2.inputs['X'])
    nt.links.new(tmz, uv2.inputs['Y'])
    uv3 = mk('ShaderNodeCombineXYZ', x0 - 200, 100)
    uv3.inputs['Y'].default_value = 1.0

    s1 = _store(mk, link, nt, geo, geo_out, 'UVMap1', 'FLOAT2', 'CORNER', x0, 400)
    link(uv1, 'Vector', s1, 'Value')
    s2 = _store(mk, link, nt, s1, 'Geometry', 'UVMap2', 'FLOAT2', 'CORNER', x0 + 200, 300)
    link(uv2, 'Vector', s2, 'Value')
    s3 = _store(mk, link, nt, s2, 'Geometry', 'UVMap3', 'FLOAT2', 'CORNER', x0 + 400, 200)
    link(uv3, 'Vector', s3, 'Value')
    sc = _store(mk, link, nt, s3, 'Geometry', 'Attribute', 'FLOAT_COLOR', 'CORNER', x0 + 600, 100)
    if isinstance(color_sock, tuple):
        sc.inputs['Value'].default_value = color_sock
    else:
        nt.links.new(color_sock, sc.inputs['Value'])
    return sc


def ensure_trunk_group(rebuild=False):
    ng, fresh = _new_group(TRUNK_GROUP, rebuild)
    if not fresh:
        return ng
    it = ng.interface
    it.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    s = it.new_socket("Pivot Offset", in_out='INPUT', socket_type='NodeSocketVector')
    s.description = ("Moves the trunk pivot from (object origin XY, lowest Z). "
                     "Units = object space")
    s = it.new_socket("Tip Height", in_out='INPUT', socket_type='NodeSocketFloat')
    s.default_value = 0.95
    s.description = ("Fraction of the trunk height from which vertices count as the "
                     "TIP (branch_t = 1): leaves attach to the nearest tip vertex")
    s = it.new_socket("Tree Height", in_out='INPUT', socket_type='NodeSocketFloat')
    s.default_value = 0.0
    s.description = ("Tree max Z written to UVMap2.V (object space). 0 = top of "
                     "the trunk; raise it when the crown rises above the trunk")
    it.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nt = ng
    mk, link = _helpers(nt)
    gi = mk('NodeGroupInput', -1600, 0)
    go = mk('NodeGroupOutput', 2200, 0)

    pos = mk('GeometryNodeInputPosition', -1600, -300)
    sep = mk('ShaderNodeSeparateXYZ', -1400, -300)
    link(pos, 'Position', sep, 'Vector')
    stat = mk('GeometryNodeAttributeStatistic', -1200, -300, data_type='FLOAT', domain='POINT')
    link(gi, 'Geometry', stat, 'Geometry')
    link(sep, 'Z', stat, 'Attribute')

    # tip Z = min + (max - min) * Tip Height
    rng = mk('ShaderNodeMath', -1000, -450, operation='SUBTRACT')
    link(stat, 'Max', rng, 0); link(stat, 'Min', rng, 1)
    tipz = mk('ShaderNodeMath', -800, -450, operation='MULTIPLY_ADD')
    link(rng, 'Value', tipz, 0); link(gi, 'Tip Height', tipz, 1); link(stat, 'Min', tipz, 2)
    bt = mk('ShaderNodeMapRange', -600, -300, data_type='FLOAT', clamp=True)
    link(sep, 'Z', bt, 'Value')
    link(stat, 'Min', bt, 'From Min')
    link(tipz, 'Value', bt, 'From Max')

    # tree max Z = Tree Height > 0 ? Tree Height : max Z
    gt0 = mk('FunctionNodeCompare', -1000, -650, data_type='FLOAT', operation='GREATER_THAN')
    link(gi, 'Tree Height', gt0, 0)
    sw = mk('GeometryNodeSwitch', -800, -650, input_type='FLOAT')
    link(gt0, 'Result', sw, 'Switch')
    link(stat, 'Max', sw, 'False')
    link(gi, 'Tree Height', sw, 'True')

    off = mk('ShaderNodeSeparateXYZ', -1200, 300)
    link(gi, 'Pivot Offset', off, 'Vector')
    bz = mk('ShaderNodeMath', -1000, 200, operation='ADD')
    link(stat, 'Min', bz, 0); link(off, 'Z', bz, 1)

    # point attributes the leaves read
    g = gi
    cur, cur_out = g, 'Geometry'
    x = -400
    for name, src, out, dtype in (('branch_base_x', off, 'X', 'FLOAT'),
                                  ('branch_base_y', off, 'Y', 'FLOAT'),
                                  ('branch_base_z', bz, 'Value', 'FLOAT'),
                                  ('branch_t', bt, 'Result', 'FLOAT'),
                                  ('tree_max_z', sw, 'Output', 'FLOAT')):
        s = _store(mk, link, nt, cur, cur_out, name, dtype, 'POINT', x, 0)
        link(src, out, s, 'Value')
        cur, cur_out, x = s, 'Geometry', x + 200
    sd = _store(mk, link, nt, cur, cur_out, 'branch_depth', 'INT', 'POINT', x, 0)
    sd.inputs['Value'].default_value = 0

    sc = _store_uvs_and_color(mk, link, nt, sd, 'Geometry',
                              off.outputs['X'], off.outputs['Y'], bz.outputs['Value'],
                              sw.outputs['Output'], (0.0001, 0.0, 0.0, 1.0), x + 600)
    link(sc, 'Geometry', go, 'Geometry')
    return ng


def ensure_leaves_group(rebuild=False):
    ng, fresh = _new_group(LEAVES_GROUP, rebuild)
    if not fresh:
        return ng
    it = ng.interface
    it.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    s = it.new_socket("Trunk", in_out='INPUT', socket_type='NodeSocketObject')
    s.description = "The trunk carrying the 'Tree Data | Trunk' modifier"
    s = it.new_socket("Random Blue Seed", in_out='INPUT', socket_type='NodeSocketInt')
    s.description = "Seed of the per-face flutter value written into Color.B"
    it.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nt = ng
    mk, link = _helpers(nt)
    gi = mk('NodeGroupInput', -2200, 0)
    go = mk('NodeGroupOutput', 2000, 0)

    oi = mk('GeometryNodeObjectInfo', -2000, 400, transform_space='RELATIVE')
    link(gi, 'Trunk', oi, 'Object')
    bta = mk('GeometryNodeInputNamedAttribute', -2000, 150, data_type='FLOAT')
    bta.inputs['Name'].default_value = 'branch_t'
    tip = mk('FunctionNodeCompare', -1800, 150, data_type='FLOAT', operation='GREATER_THAN')
    link(bta, 'Attribute', tip, 0)
    tip.inputs[1].default_value = 0.99
    tips = mk('GeometryNodeSeparateGeometry', -1600, 300, domain='POINT')
    link(oi, 'Geometry', tips, 'Geometry')
    link(tip, 'Result', tips, 'Selection')

    lpos = mk('GeometryNodeInputPosition', -1600, 0)
    near = mk('GeometryNodeSampleNearest', -1400, 0, domain='POINT')
    link(tips, 'Selection', near, 'Geometry')
    link(lpos, 'Position', near, 'Sample Position')

    def sample(name, y):
        a = mk('GeometryNodeInputNamedAttribute', -1400, y + 120, data_type='FLOAT')
        a.inputs['Name'].default_value = name
        si = mk('GeometryNodeSampleIndex', -1200, y, data_type='FLOAT', domain='POINT')
        link(tips, 'Selection', si, 'Geometry')
        link(a, 'Attribute', si, 'Value')
        link(near, 'Index', si, 'Index')
        return si.outputs['Value']

    bx = sample('branch_base_x', 700)
    by = sample('branch_base_y', 500)
    bz = sample('branch_base_z', 300)
    tmz = sample('tree_max_z', 100)

    foc = mk('GeometryNodeFaceOfCorner', -1200, -350)
    rnd = mk('FunctionNodeRandomValue', -1000, -350, data_type='FLOAT')
    link(foc, 'Face Index', rnd, 'ID')
    link(gi, 'Random Blue Seed', rnd, 'Seed')
    pw = mk('ShaderNodeMath', -800, -350, operation='POWER')
    link(rnd, 'Value', pw, 0)
    pw.inputs[1].default_value = 2.0
    col = mk('FunctionNodeCombineColor', -600, -350)
    col.inputs['Red'].default_value = 0.001
    col.inputs['Green'].default_value = 0.001
    if 'Alpha' in col.inputs:
        col.inputs['Alpha'].default_value = 1.0
    link(pw, 'Value', col, 'Blue')

    sc = _store_uvs_and_color(mk, link, nt, gi, 'Geometry', bx, by, bz, tmz,
                              col.outputs['Color'], 0)
    link(sc, 'Geometry', go, 'Geometry')
    return ng


# ============================================================================
# Helpers
# ============================================================================

def _geo_object(o):
    return o is not None and o.type in {'MESH', 'CURVE', 'CURVES', 'SURFACE', 'META', 'FONT'}


def _put_last(obj, name, group):
    mod = next((m for m in obj.modifiers
                if m.type == 'NODES' and m.node_group == group), None)
    if mod is None:
        mod = obj.modifiers.new(name=name, type='NODES')
        mod.node_group = group
    # keep it last: data must be written after every shape modifier
    while obj.modifiers[-1] != mod:
        idx = list(obj.modifiers).index(mod)
        obj.modifiers.move(idx, len(obj.modifiers) - 1)
    return mod


def _set_input(mod, name, value):
    for it in mod.node_group.interface.items_tree:
        if getattr(it, "in_out", "") == "INPUT" and it.name == name:
            ins = getattr(mod, "properties", None)
            if ins is not None and hasattr(ins, "inputs"):      # Blender 5.x
                getattr(ins.inputs, it.identifier).value = value
            else:
                mod[it.identifier] = value
            return


def leaves_of(trunk):
    names = trunk.get("arantools_data_leaves", [])
    return [bpy.data.objects[n] for n in names if n in bpy.data.objects]


def data_trunk_of(obj):
    """Trunk of a data-only tree for its trunk or any of its leaves."""
    if obj is None:
        return None
    if obj.get("arantools_data_trunk"):
        return obj
    n = obj.get("arantools_data_leaf_of")
    return bpy.data.objects.get(n) if n else None


# ============================================================================
# Settings + operators
# ============================================================================

def make_ready_tree(trunk, leaves):
    """Turn trunk (+ leaves) into a ready-made tree: the attribute-only
    'Tree Data' modifiers, last in each stack. Geometry never changes."""
    tg = ensure_trunk_group()
    lg = ensure_leaves_group()
    _put_last(trunk, TRUNK_MOD, tg)
    trunk["arantools_data_trunk"] = True
    names = list(trunk.get("arantools_data_leaves", []))
    for o in leaves:
        if o == trunk or not _geo_object(o):
            continue
        m = _put_last(o, LEAVES_MOD, lg)
        _set_input(m, "Trunk", trunk)
        if o.name not in names:
            names.append(o.name)
        _set_input(m, "Random Blue Seed", names.index(o.name))
        o["arantools_data_leaf_of"] = trunk.name
    trunk["arantools_data_leaves"] = names
    return trunk


def unmake_leaf(trunk, o):
    for m in list(o.modifiers):
        if m.type == 'NODES' and m.node_group and m.node_group.name == LEAVES_GROUP:
            o.modifiers.remove(m)
    if "arantools_data_leaf_of" in o:
        del o["arantools_data_leaf_of"]
    trunk["arantools_data_leaves"] = [n for n in trunk.get("arantools_data_leaves", []) if n != o.name]


_TABS = (('TRUNK', "Trunk", 'MESH_CYLINDER'), ('LEAVES', "Leaves", 'OUTLINER_OB_POINTCLOUD'),
         ('EXPORT', "Export", 'EXPORT'), ('DEBUG', "Debug", 'VIEWZOOM'))


class ARANTOOLS_PG_TreeDataOnly(PropertyGroup):
    tab: bpy.props.EnumProperty(
        name="Ready-made Tree Tab",
        items=[(k, n, "", i, x) for x, (k, n, i) in enumerate(_TABS)], default='TRUNK')
    show_debug: bpy.props.BoolProperty(
        name="Debug", description="Show every tree's wind data under the list", default=False)


class ARANTOOLS_OT_TreeMakeReady(Operator):
    """Make a TREE from ready-made meshes: the ACTIVE object is the trunk,
the other selected objects are its leaves. The tree tool then writes the
wind data (UVMap1-3 + 'Attribute' colour) onto them like on a generated
tree - their geometry is never changed"""
    bl_idname = "arantools.tree_make_ready"
    bl_label = "Make Tree (ready-made)"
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
    """Add the selected objects to this ready-made tree's leaves"""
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
    """Take this object out of the tree's leaves (removes its data modifier)"""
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
    """Stop this being a tree: removes the tree's data modifiers from the trunk
and all its leaves. The meshes themselves were never changed and stay"""
    bl_idname = "arantools.tree_data_remove"
    bl_label = "Unmake Tree"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        for o in [trunk] + leaves_of(trunk):
            for m in list(o.modifiers):
                if m.type == 'NODES' and m.node_group and \
                        m.node_group.name in (TRUNK_GROUP, LEAVES_GROUP):
                    o.modifiers.remove(m)
            for k in ("arantools_data_trunk", "arantools_data_leaves", "arantools_data_leaf_of"):
                if k in o:
                    del o[k]
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDataRebuild(Operator):
    """Rebuild the two Tree Data node groups from the add-on source"""
    bl_idname = "arantools.tree_data_rebuild"
    bl_label = "Rebuild Tree Data Nodes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ensure_trunk_group(rebuild=True)
        ensure_leaves_group(rebuild=True)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDataRewrite(Operator):
    """Re-apply the tree data to the trunk and every leaf (puts the data
modifiers back last in each stack, relinks the trunk)"""
    bl_idname = "arantools.tree_data_write"
    bl_label = "Rewrite Tree Data"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if trunk is None:
            return {'CANCELLED'}
        make_ready_tree(trunk, leaves_of(trunk))
        return {'FINISHED'}


def build_export_mesh(trunk, extra=(), name=None, depsgraph=None):
    """Evaluated trunk + leaves (+ extra objects carrying the leaves data)
    joined into ONE mesh in the trunk's object space, canonical UV order,
    'Attribute' as the active colour. Returns the new object (unlinked)."""
    import bmesh
    from . import tree_uv_geonode as _uv
    dg = depsgraph or bpy.context.evaluated_depsgraph_get()
    inv = trunk.matrix_world.inverted()
    parts = [trunk] + leaves_of(trunk) + [o for o in extra if o not in leaves_of(trunk)]
    meshes = []
    for o in parts:
        ev = o.evaluated_get(dg)
        me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=dg)
        me.transform(inv @ o.matrix_world)
        # one artist UV per part, named 'UVMap' (TexCoord 0): the first
        # non-data layer; other artist / lightmap layers would shift the
        # wind UVs off their TexCoord indices after the join.
        art = [u for u in me.uv_layers if u.name not in CANONICAL_UV[1:]]
        for u in art[1:]:
            me.uv_layers.remove(me.uv_layers[u.name])
        if art and art[0].name != 'UVMap':
            me.uv_layers[art[0].name].name = 'UVMap'
        meshes.append((o, me))
    name = name or f"{trunk.name}_Export"
    old = bpy.data.objects.get(name)
    if old is not None:
        om = old.data
        bpy.data.objects.remove(old)
        if om and om.users == 0:
            bpy.data.meshes.remove(om)
    # join through temporary objects (keeps attributes, UVs, materials)
    tmp = [bpy.data.objects.new(f"__tdx_{i}", me) for i, (_, me) in enumerate(meshes)]
    coll = bpy.context.scene.collection
    for t in tmp:
        coll.objects.link(t)
    with bpy.context.temp_override(active_object=tmp[0], object=tmp[0],
                                   selected_objects=tmp, selected_editable_objects=tmp):
        bpy.ops.object.join()
    res = tmp[0]
    coll.objects.unlink(res)
    for me in [m for _, m in meshes[1:]]:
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


class ARANTOOLS_OT_TreeDataExportMesh(Operator):
    """Bake the data-only tree (trunk + leaves, modifiers evaluated) into ONE
mesh '<Trunk>_Export' in the trunk's space with the canonical UV order,
ready for the FBX export. The source objects are not changed"""
    bl_idname = "arantools.tree_data_export_mesh"
    bl_label = "Make Export Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        trunk = data_trunk_of(context.active_object)
        if trunk is None or not trunk.get("arantools_data_trunk"):
            self.report({'ERROR'}, "Write Tree Data first")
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
    box.label(text="Ready-made tree?", icon='OUTLINER_OB_CURVES')
    r = box.row()
    r.scale_y = 1.4
    r.operator("arantools.tree_make_ready",
               text=f"Make Tree: '{o.name}' = trunk, {n} selected = leaves", icon='ADD')
    box.label(text="Writes the wind data only, never changes the meshes.", icon='INFO')


def draw_ready_tree(layout, context, trunk):
    from . import tree_debug as _dbg
    from . import tree_palm_hair as _ph
    s = context.scene.arantools_tree_data
    head = layout.row(align=True)
    head.label(text=trunk.name, icon='OUTLINER_OB_CURVES')
    k = head.row()
    k.alignment = 'RIGHT'
    k.active = False
    k.label(text="Ready-made tree")
    head.operator("arantools.tree_data_remove", text="", icon='X')
    row = layout.row(align=True)
    row.scale_y = 1.3
    row.prop(s, "tab", expand=True)
    tab = s.tab
    if tab == 'TRUNK':
        r = layout.row()
        r.operator("arantools.tree_debug_select", text=f"Trunk: {trunk.name}",
                   icon='RESTRICT_SELECT_OFF').name = trunk.name
        _mod_inputs(layout, _find_mod(trunk, TRUNK_GROUP))
        r = layout.row(align=True)
        r.operator("arantools.tree_data_write", text="Rewrite Tree Data", icon='FILE_REFRESH')
        r.operator("arantools.tree_data_rebuild", text="", icon='NODETREE')
    elif tab == 'LEAVES':
        col = layout.column(align=True)
        lv = leaves_of(trunk)
        col.label(text=f"Leaves ({len(lv)})", icon='OUTLINER_OB_POINTCLOUD')
        for o in lv:
            r = col.row(align=True)
            r.operator("arantools.tree_debug_select", text=o.name, icon='RESTRICT_SELECT_OFF',
                       emboss=False).name = o.name
            r.operator("arantools.tree_ready_remove_leaf", text="", icon='X').name = o.name
        layout.operator("arantools.tree_ready_add_leaves", icon='ADD')
        hair = bpy.data.objects.get(f"{trunk.name}_Hair")
        box = layout.box()
        box.label(text="Palm Hair", icon='CURVES')
        if hair is None:
            r = box.row()
            r.operator("arantools.palm_hair_add", icon='ADD')
        else:
            hm = _find_mod(hair, _ph.GROUP)
            r = box.row(align=True)
            r.operator("arantools.tree_debug_select", text=hair.name,
                       icon='RESTRICT_SELECT_OFF').name = hair.name
            r.operator("arantools.palm_hair_rebuild", text="", icon='NODETREE')
            _mod_inputs(box, hm, skip=("Trunk",))
    elif tab == 'EXPORT':
        r = layout.row()
        r.scale_y = 1.4
        r.operator("arantools.tree_data_export_mesh", icon='EXPORT')
        layout.label(text="One mesh in trunk space, canonical UVs, for the FBX.", icon='INFO')
    else:
        _dbg.draw(layout, context, only=trunk.name)


def draw_box(layout, context):          # kept for older callers
    trunk = data_trunk_of(context.active_object)
    if trunk is not None:
        draw_ready_tree(layout, context, trunk)
    else:
        draw_make(layout, context)


_classes = (ARANTOOLS_PG_TreeDataOnly, ARANTOOLS_OT_TreeMakeReady,
            ARANTOOLS_OT_TreeReadyAddLeaves, ARANTOOLS_OT_TreeReadyRemoveLeaf,
            ARANTOOLS_OT_TreeDataRemove, ARANTOOLS_OT_TreeDataRebuild,
            ARANTOOLS_OT_TreeDataExportMesh, ARANTOOLS_OT_TreeDataRewrite)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_tree_data = PointerProperty(type=ARANTOOLS_PG_TreeDataOnly)


def unregister():
    del bpy.types.Scene.arantools_tree_data
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
