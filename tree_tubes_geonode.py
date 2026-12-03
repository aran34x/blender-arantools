"""
Tree Branch Tubes Geonode — sweep a circular profile along each branch
of a skeleton mesh, producing one closed-tip / open-base tube per branch.

Pipeline:
  1. Read `is_branch_entry` (BOOL, EDGE) and delete those edges. Each
     entry edge bridges a child branch's first vertex to its junction in
     the parent branch; cutting them splits the skeleton into N
     disconnected per-branch chains.
  2. Mesh to Curve → one curve per branch. Point attributes (radius, tilt,
     branch_t, is_underground, branch_base_z, …) carry over to the curve.
  3. Stamp `is_start = True` on each curve's first point via
     Endpoint Selection (Start Size = 1, End Size = 0).
  4. Curve to Mesh, Fill Caps = True, profile = circle of N sides.
     Produces a tube per curve with both ends capped, plus an auto-
     generated UV map (UVMap, Face Corner) you can edit afterward.
  5. Capture is_start on FACE domain (FLOAT) — averages the boolean
     across each face's corners. A base-cap N-gon's corners are ALL on
     the start point so its avg = 1.0; sidewall quads average 0.5
     (2 start corners + 2 non-start); tip-cap N-gons average 0.0.
     Faces with avg > 0.99 are base caps → Delete Geometry.

Result: closed tips, open bases (ready to dock onto the parent branch),
each tube is its own connected component carrying the skeleton's
attributes for the downstream UV geonode to read.
"""

import bpy
from bpy.types import Operator


GEONODE_NAME = "AranTools_TreeBranchTubes"


def _ensure_geonode_group(rebuild=False):
    existing = bpy.data.node_groups.get(GEONODE_NAME)
    if existing is not None and not rebuild:
        return existing
    if existing is not None:
        existing.nodes.clear()
        for item in list(existing.interface.items_tree):
            try:
                existing.interface.remove(item)
            except Exception:
                pass
        nt = existing
    else:
        nt = bpy.data.node_groups.new(GEONODE_NAME, 'GeometryNodeTree')

    # ── Interface ───────────────────────────────────────────────────
    nt.interface.new_socket(
        "Geometry", in_out='INPUT', socket_type='NodeSocketGeometry'
    )
    res = nt.interface.new_socket(
        "Profile Resolution", in_out='INPUT', socket_type='NodeSocketInt'
    )
    res.default_value = 8
    res.min_value = 3
    res.max_value = 64
    res.description = "Number of sides on each branch tube"

    rmul = nt.interface.new_socket(
        "Radius Multiplier", in_out='INPUT', socket_type='NodeSocketFloat'
    )
    rmul.default_value = 1.0
    rmul.min_value = 0.001
    rmul.max_value = 10.0
    rmul.description = ("Scales the per-vertex `radius` attribute from the "
                         "skeleton. 1.0 = use as-is")

    nt.interface.new_socket(
        "Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry'
    )

    def mk(typ, x, y, **kw):
        n = nt.nodes.new(typ)
        n.location = (x, y)
        for k, v in kw.items():
            setattr(n, k, v)
        return n

    def link(o_node, o_id, i_node, i_id):
        out = o_node.outputs.get(o_id)
        if out is None and o_id in ('Geometry', 'Curve'):
            # Blender 5.x renamed some geometry outputs (e.g. Set Curve
            # Radius: Geometry → Curve). Fall back to the first output.
            out = o_node.outputs[0]
        nt.links.new(out if out is not None else o_node.outputs[o_id],
                     i_node.inputs[i_id])

    gi = mk('NodeGroupInput',  -2400, 0)
    go = mk('NodeGroupOutput',  2400, 0)

    # ── Step 1: delete the bridge edges flagged by the skeleton tool ──
    # `is_branch_entry` lives on EDGE domain and is True on exactly the
    # edges that connect a child branch's first vertex to its junction in
    # the parent. Cutting them splits the skeleton into per-branch chains.
    entry_attr = mk('GeometryNodeInputNamedAttribute', -2000, 0,
                    data_type='BOOLEAN')
    entry_attr.inputs['Name'].default_value = 'is_branch_entry'

    del_cross = mk('GeometryNodeDeleteGeometry', -1500, 0,
                    domain='EDGE', mode='EDGE_FACE')
    link(gi,         'Geometry',  del_cross, 'Geometry')
    link(entry_attr, 'Attribute', del_cross, 'Selection')

    # ── Step 2: Mesh to Curve (one curve per branch) ─────────────────
    m2c = mk('GeometryNodeMeshToCurve', -1700, 0)
    link(del_cross, 'Geometry', m2c, 'Mesh')

    # ── Step 2b: make every curve run base → tip ─────────────────────
    # Mesh to Curve picks a direction from vertex order. Reverse any
    # curve whose first point has a higher branch_t than its last.
    t_attr = mk('GeometryNodeInputNamedAttribute', -1900, -400,
                data_type='FLOAT')
    t_attr.inputs['Name'].default_value = 'branch_t'
    first_pt = mk('GeometryNodePointsOfCurve', -1900, -600)
    first_pt.inputs['Sort Index'].default_value = 0
    last_sort = mk('ShaderNodeMath', -1700, -700, operation='SUBTRACT')
    link(first_pt, 'Total', last_sort, 0)
    last_sort.inputs[1].default_value = 1.0
    last_pt = mk('GeometryNodePointsOfCurve', -1500, -700)
    link(last_sort, 'Value', last_pt, 'Sort Index')
    t_first = mk('GeometryNodeFieldAtIndex', -1500, -450,
                 domain='POINT', data_type='FLOAT')
    link(t_attr,   'Attribute',   t_first, 'Value')
    link(first_pt, 'Point Index', t_first, 'Index')
    t_last = mk('GeometryNodeFieldAtIndex', -1300, -600,
                domain='POINT', data_type='FLOAT')
    link(t_attr,  'Attribute',   t_last, 'Value')
    link(last_pt, 'Point Index', t_last, 'Index')
    backwards = mk('FunctionNodeCompare', -1100, -450,
                   data_type='FLOAT', operation='GREATER_THAN')
    link(t_first, 'Value', backwards, 0)
    link(t_last,  'Value', backwards, 1)
    reverse = mk('GeometryNodeReverseCurve', -1100, 0)
    link(m2c,       'Curve',  reverse, 'Curve')
    link(backwards, 'Result', reverse, 'Selection')

    # ── Step 2c: start every child branch AT its parent junction ─────
    # The bridge edge was deleted, so a child curve starts at its first
    # own vertex, leaving a gap to the parent. Insert one point on the
    # first segment, move it to where the first point was, then move
    # the first point onto the parent junction. The child tube now
    # grows out of the inside of its parent — no gap, no collar.
    has_parent = mk('GeometryNodeInputNamedAttribute', -1100, -900,
                    data_type='BOOLEAN')
    has_parent.inputs['Name'].default_value = 'has_parent'
    start_sel = mk('GeometryNodeCurveEndpointSelection', -1100, -1100)
    start_sel.inputs['Start Size'].default_value = 1
    start_sel.inputs['End Size'].default_value   = 0
    cut_here = mk('FunctionNodeBooleanMath', -900, -1000, operation='AND')
    link(start_sel,  'Selection', cut_here, 0)
    link(has_parent, 'Attribute', cut_here, 1)
    subdiv = mk('GeometryNodeSubdivideCurve', -900, 0)
    link(reverse,  'Curve',   subdiv, 'Curve')
    link(cut_here, 'Boolean', subdiv, 'Cuts')

    # Inserted point (index 1 in a child curve) → old first point.
    cop = mk('GeometryNodeCurveOfPoint', -900, -1300)
    is_second = mk('FunctionNodeCompare', -700, -1300,
                   data_type='INT', operation='EQUAL')
    # Older Blender keeps every type's A/B sockets (only the INT pair
    # enabled); 5.x only has the active pair. Use the enabled ones.
    cmp_in = [s for s in is_second.inputs if s.enabled]
    nt.links.new(cop.outputs['Index in Curve'], cmp_in[0])
    cmp_in[1].default_value = 1
    mid_sel = mk('FunctionNodeBooleanMath', -500, -1300, operation='AND')
    link(is_second,  'Result',    mid_sel, 0)
    link(has_parent, 'Attribute', mid_sel, 1)
    idx = mk('GeometryNodeInputIndex', -900, -1500)
    prev_idx = mk('ShaderNodeMath', -700, -1500, operation='SUBTRACT')
    link(idx, 'Index', prev_idx, 0)
    prev_idx.inputs[1].default_value = 1.0
    pos = mk('GeometryNodeInputPosition', -700, -1700)
    pos_prev = mk('GeometryNodeFieldAtIndex', -500, -1600,
                  domain='POINT', data_type='FLOAT_VECTOR')
    link(pos,      'Position', pos_prev, 'Value')
    link(prev_idx, 'Value',    pos_prev, 'Index')
    set_mid = mk('GeometryNodeSetPosition', -700, 0)
    link(subdiv,   'Curve',   set_mid, 'Geometry')
    link(mid_sel,  'Boolean', set_mid, 'Selection')
    link(pos_prev, 'Value',   set_mid, 'Position')

    # The inserted point keeps the first point's radius (not an average).
    r_src = mk('GeometryNodeInputNamedAttribute', -700, -1900,
               data_type='FLOAT')
    r_src.inputs['Name'].default_value = 'radius'
    r_prev = mk('GeometryNodeFieldAtIndex', -500, -1900,
                domain='POINT', data_type='FLOAT')
    link(r_src,    'Attribute', r_prev, 'Value')
    link(prev_idx, 'Value',     r_prev, 'Index')
    store_r = mk('GeometryNodeStoreNamedAttribute', -500, 0,
                 data_type='FLOAT', domain='POINT')
    store_r.inputs['Name'].default_value = 'radius'
    link(set_mid, 'Geometry', store_r, 'Geometry')
    link(mid_sel, 'Boolean',  store_r, 'Selection')
    link(r_prev,  'Value',    store_r, 'Value')

    # First point → parent junction.
    pj = mk('ShaderNodeCombineXYZ', -500, -2200)
    for axis in ('x', 'y', 'z'):
        a = mk('GeometryNodeInputNamedAttribute', -700, -2100 - 100 * 'xyz'.index(axis),
               data_type='FLOAT')
        a.inputs['Name'].default_value = f'parent_junction_{axis}'
        link(a, 'Attribute', pj, axis.upper())
    start_sel2 = mk('GeometryNodeCurveEndpointSelection', -500, -2500)
    start_sel2.inputs['Start Size'].default_value = 1
    start_sel2.inputs['End Size'].default_value   = 0
    j_sel = mk('FunctionNodeBooleanMath', -300, -2400, operation='AND')
    link(start_sel2, 'Selection', j_sel, 0)
    link(has_parent, 'Attribute', j_sel, 1)
    set_j = mk('GeometryNodeSetPosition', -300, 0)
    link(store_r, 'Geometry', set_j, 'Geometry')
    link(j_sel,   'Boolean',  set_j, 'Selection')
    link(pj,      'Vector',   set_j, 'Position')

    # ── Step 3: stamp is_start = True on each curve's first point ────
    endpoint = mk('GeometryNodeCurveEndpointSelection', -100, -200)
    endpoint.inputs['Start Size'].default_value = 1
    endpoint.inputs['End Size'].default_value   = 0

    store_start = mk('GeometryNodeStoreNamedAttribute', 100, 0,
                      data_type='BOOLEAN', domain='POINT')
    store_start.inputs['Name'].default_value = 'is_start'
    # Only CHILD branches get an open base (it sits inside the parent).
    # The trunk keeps its base cap so there's no hole where roots meet it.
    start_child = mk('FunctionNodeBooleanMath', 0, -300, operation='AND')
    link(endpoint,   'Selection', start_child, 0)
    link(has_parent, 'Attribute', start_child, 1)
    link(set_j,       'Geometry', store_start, 'Geometry')
    link(start_child, 'Boolean',  store_start, 'Value')

    # ── Radius × Thickness ───────────────────────────────────────────
    radius_attr = mk('GeometryNodeInputNamedAttribute', 100, 250,
                     data_type='FLOAT')
    radius_attr.inputs['Name'].default_value = 'radius'

    mul_r = mk('ShaderNodeMath', 300, 250, operation='MULTIPLY')
    link(radius_attr, 'Attribute',        mul_r, 0)
    link(gi,          'Radius Multiplier', mul_r, 1)

    set_radius = mk('GeometryNodeSetCurveRadius', 300, 0)
    link(store_start, 'Geometry', set_radius, 'Curve')
    link(mul_r,       'Value',    set_radius, 'Radius')

    # ── Step 4: Curve to Mesh with capped profile circle ─────────────
    profile = mk('GeometryNodeCurvePrimitiveCircle', 300, -300, mode='RADIUS')
    profile.inputs['Radius'].default_value = 1.0  # final size = curve radius
    link(gi, 'Profile Resolution', profile, 'Resolution')

    c2m = mk('GeometryNodeCurveToMesh', 600, 0)
    c2m.inputs['Fill Caps'].default_value = True
    link(set_radius, 'Geometry', c2m, 'Curve')
    link(profile,    'Curve',    c2m, 'Profile Curve')
    # Blender 5.x: Curve to Mesh ignores the curve radius and sizes the
    # profile by its Scale input instead (default 1 → every tube the same
    # thickness). Feed the radius in explicitly.
    if bpy.app.version >= (5, 0, 0) and 'Scale' in c2m.inputs:
        link(mul_r, 'Value', c2m, 'Scale')

    # ── Step 5: detect base caps by per-face average of is_start ─────
    is_start_attr = mk('GeometryNodeInputNamedAttribute', 100, -300,
                       data_type='BOOLEAN')
    is_start_attr.inputs['Name'].default_value = 'is_start'

    # Capture as FLOAT on FACE domain — averages booleans across each
    # face's corners (True = 1, False = 0). Base cap face avg = 1.0.
    capture_face = mk('GeometryNodeCaptureAttribute', 400, 0,
                       domain='FACE')
    if hasattr(capture_face, 'capture_items'):
        # Blender 4.2+: multi-item Capture Attribute. Socket 0 is
        # Geometry, socket 1 is the captured item (input and output).
        if len(capture_face.capture_items) == 0:
            capture_face.capture_items.new('FLOAT', "is_start")
        else:
            capture_face.capture_items[0].data_type = 'FLOAT'
    else:
        capture_face.data_type = 'FLOAT'
    link(c2m, 'Mesh', capture_face, 'Geometry')
    nt.links.new(is_start_attr.outputs['Attribute'], capture_face.inputs[1])

    is_base_cap = mk('FunctionNodeCompare', 700, -100,
                     data_type='FLOAT', operation='GREATER_THAN')
    is_base_cap.inputs[1].default_value = 0.99
    nt.links.new(capture_face.outputs[1], is_base_cap.inputs[0])

    del_base = mk('GeometryNodeDeleteGeometry', 900, 0,
                   domain='FACE', mode='ONLY_FACE')
    link(capture_face, 'Geometry', del_base, 'Geometry')
    link(is_base_cap,  'Result',   del_base, 'Selection')

    # ── Output ───────────────────────────────────────────────────────
    link(del_base, 'Geometry', go, 'Geometry')

    return nt


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_TreeAddTubesGeonode(Operator):
    """Build the Tree Branch Tubes node group if missing, then add it as
a Geometry Nodes modifier on the active mesh — should be a vertex+edge
skeleton authored with the Branch Skeleton tool (needs `is_branch_entry`
on EDGE domain and `radius` on POINT domain)."""
    bl_idname  = "arantools.tree_add_tubes_geonode"
    bl_label   = "Add Branch Tubes Geonode"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH'

    def execute(self, context):
        obj = context.active_object
        ng = _ensure_geonode_group()
        for m in obj.modifiers:
            if m.type == 'NODES' and m.node_group == ng:
                self.report({'INFO'},
                            f"'{GEONODE_NAME}' modifier already present on "
                            f"'{obj.name}'.")
                return {'CANCELLED'}
        mod = obj.modifiers.new(name="Tree Branch Tubes", type='NODES')
        mod.node_group = ng
        self.report({'INFO'},
                    f"Added '{GEONODE_NAME}' modifier to '{obj.name}'.")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeRebuildTubesGeonode(Operator):
    """Rebuild the Tree Branch Tubes node group from the addon's current
definition. Existing modifier references stay valid; only the group's
contents are replaced. Manual edits inside the group are lost."""
    bl_idname  = "arantools.tree_rebuild_tubes_geonode"
    bl_label   = "Rebuild Tubes Node Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        _ensure_geonode_group(rebuild=True)
        self.report({'INFO'}, f"Rebuilt '{GEONODE_NAME}' from source.")
        return {'FINISHED'}


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_OT_TreeAddTubesGeonode,
    ARANTOOLS_OT_TreeRebuildTubesGeonode,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
