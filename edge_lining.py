"""Editable, surface-following bands on marked mesh edges."""
import bmesh
import bpy
import math


ATTRIBUTE = "aran_lining"
GROUP_TAG = "arantools_edge_lining"
VERSION = 4


def modifier_for(obj):
    if obj:
        for mod in obj.modifiers:
            if mod.type == 'NODES' and mod.node_group and mod.node_group.get(GROUP_TAG):
                return mod
    return None


def _build_group():
    group = bpy.data.node_groups.new("Aran Edge Lining", "GeometryNodeTree")
    try:
        _build_nodes(group)
        _add_realize_input(group)
    except Exception:
        bpy.data.node_groups.remove(group)
        raise
    group[GROUP_TAG] = True
    group["lining_version"] = VERSION
    return group


def _add_realize_input(group):
    if group.interface.items_tree.get("Realize Mesh"):
        return
    output = next((n for n in group.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output), None)
    socket = next((s for s in output.inputs if s.type == 'GEOMETRY' and s.is_linked), None) if output else None
    if socket is None:
        return
    source = socket.links[0].from_socket
    toggle = group.interface.new_socket(name="Realize Mesh", in_out='INPUT', socket_type='NodeSocketBool')
    toggle.force_non_field = True
    toggle.description = "Convert screw instances to mesh geometry in the modifier output"
    realize = group.nodes.new("GeometryNodeRealizeInstances")
    switch = group.nodes.new("GeometryNodeSwitch")
    switch.input_type = 'GEOMETRY'
    controls = group.nodes.new("NodeGroupInput")
    for s in controls.outputs:
        s.hide = s.identifier != toggle.identifier
    x, y = output.location
    controls.location = x, y + 130
    realize.location = x, y - 100
    switch.location = x + 210, y
    output.location.x += 420
    group.links.new(source, realize.inputs['Geometry'])
    group.links.new(source, switch.inputs['False'])
    group.links.new(realize.outputs['Geometry'], switch.inputs['True'])
    group.links.new(controls.outputs['Realize Mesh'], switch.inputs['Switch'])
    group.links.new(switch.outputs[0], socket)


@bpy.app.handlers.persistent
def upgrade_realize_inputs(_unused=None):
    for group in bpy.data.node_groups:
        if group.get(GROUP_TAG) and group.is_editable:
            _add_realize_input(group)


def _build_nodes(group):
    def socket(name, kind, direction='INPUT'):
        return group.interface.new_socket(name=name, in_out=direction, socket_type=kind)

    socket("Geometry", "NodeSocketGeometry", 'OUTPUT')
    socket("Geometry", "NodeSocketGeometry")
    for name, default, minimum, hint in (
        ("Width", 0.08, 0.0001, "Total band width across an interior edge"),
        ("Thickness", 0.015, 0.0001, "Height above the source surface"),
        ("Instance Spacing", 0.18, 0.0001, "Target distance between instances along a marked chain"),
    ):
        item = socket(name, "NodeSocketFloat")
        item.subtype = 'DISTANCE'
        item.default_value = default
        item.min_value = minimum
        item.description = hint
    socket("Instance Object", "NodeSocketObject").description = "Place the origin at the fastener base, with local Z pointing out"
    socket("Lining Material", "NodeSocketMaterial")
    rim = socket("Full Width at Rims", "NodeSocketBool")
    rim.default_value = True
    rim.description = "Extend the full width inward at open boundaries and into each face at sharp rims"
    for name, degrees, hint in (
        ("Rim Angle", 60, "Minimum bend treated as a full-width rim"),
        ("Smooth Angle", 40, "Keep edges sharper than this angle crisp on the lining"),
    ):
        angle = socket(name, "NodeSocketFloat")
        angle.subtype = 'ANGLE'
        angle.min_value, angle.max_value = 0.0, math.pi
        angle.default_value = math.radians(degrees)
        angle.description = hint
    group.is_modifier = True

    def node(kind, label, **settings):
        n = group.nodes.new(kind)
        n.label = label
        for key, value in settings.items():
            setattr(n, key, value)
        return n

    def put(n, key, value):
        if isinstance(value, bpy.types.NodeSocket):
            group.links.new(value, n.inputs[key])
        else:
            n.inputs[key].default_value = value

    def output(kind, label, values, key=0, **settings):
        n = node(kind, label, **settings)
        for k, v in values.items():
            put(n, k, v)
        return n.outputs[key]

    def vector(op, a, b=None):
        args = {0: a}
        if b is not None:
            args['Scale' if op == 'SCALE' else 1] = b
        return output("ShaderNodeVectorMath", op.title(), args,
                      'Value' if op == 'DOT_PRODUCT' else 'Vector', operation=op)

    def number(op, a, b):
        return output("ShaderNodeMath", op.title(), {0: a, 1: b}, operation=op)

    def capture(geometry, field, name, domain='POINT', kind='VECTOR'):
        n = node("GeometryNodeCaptureAttribute", name, domain=domain)
        n.capture_items.clear()
        n.capture_items.new(kind, name)
        put(n, "Geometry", geometry)
        put(n, name, field)
        return n.outputs["Geometry"], n.outputs[name]

    source = node("NodeGroupInput", "Lining controls").outputs
    mesh = source['Geometry']
    marked = output("GeometryNodeInputNamedAttribute", "Marked edges", {'Name': ATTRIBUTE},
                    'Attribute', data_type='BOOLEAN')
    pos = node("GeometryNodeInputPosition", "Corner position").outputs[0]
    normal = node("GeometryNodeInputNormal", "Surface normal").outputs[0]
    def on_domain(field, domain, kind='FLOAT_VECTOR'):
        return output("GeometryNodeFieldOnDomain", domain.title() + " value", {'Value': field},
                      domain=domain, data_type=kind)

    face_normal = on_domain(normal, 'FACE')
    edges = node("GeometryNodeEdgesOfCorner", "Edges meeting at this corner").outputs
    half = number('MULTIPLY', source['Width'], 0.5)
    face_count = node("GeometryNodeInputMeshEdgeNeighbors", "Surface edges").outputs['Face Count']
    bend = node("GeometryNodeInputMeshEdgeAngle", "Dihedral angle").outputs['Unsigned Angle']
    rim = number('MAXIMUM', number('LESS_THAN', face_count, 1.5),
                 number('GREATER_THAN', bend, source['Rim Angle']))
    width = output("GeometryNodeSwitch", "Inward width at rims", {
        'Switch': number('MULTIPLY', rim, source['Full Width at Rims']),
        'False': half, 'True': source['Width']}, input_type='FLOAT')
    work, width = capture(mesh, number('MULTIPLY', marked, width), "Per-side width", 'EDGE', 'FLOAT')
    neighbors = node("GeometryNodeInputMeshVertexNeighbors", "Incident edges").outputs['Vertex Count']
    degree = number('MULTIPLY', neighbors, on_domain(on_domain(marked, 'EDGE', 'FLOAT'), 'POINT', 'FLOAT'))
    work, tip = capture(work, number('LESS_THAN', degree, 1.5), "Open tip", kind='BOOLEAN')
    fans = output("GeometryNodeSplitEdges", "Separate the sides of marked chains",
                  {'Mesh': work, 'Selection': marked})

    # At each corner solve the two offset-line equations in the face plane.
    # An unmarked side has zero offset, so the band ends on that side.
    def side(step, edge):
        corner = output("GeometryNodeOffsetCornerInFace", "Adjacent corner", {'Offset': step})
        neighbor = output("GeometryNodeFieldAtIndex", "Adjacent position",
                          {'Index': corner, 'Value': pos}, domain='CORNER', data_type='FLOAT_VECTOR')
        direction = vector('NORMALIZE', vector('SUBTRACT', neighbor, pos))
        inward = vector('CROSS_PRODUCT', face_normal, direction) if step == 1 else vector('CROSS_PRODUCT', direction, face_normal)
        distance = output("GeometryNodeFieldAtIndex", "Adjacent rail width",
                          {'Index': edge, 'Value': width}, domain='EDGE', data_type='FLOAT')
        return inward, distance

    left, wl = side(1, edges['Next Edge Index'])
    right, wr = side(-1, edges['Previous Edge Index'])
    cosine = vector('DOT_PRODUCT', left, right)
    denominator = number('SUBTRACT', 1.0, number('MULTIPLY', cosine, cosine))
    # Use the perpendicular at collinear corners to avoid singular miters.
    def component(a, b):
        return number('DIVIDE', number('SUBTRACT', a, number('MULTIPLY', cosine, b)), denominator)

    miter = vector('ADD', vector('SCALE', left, component(wl, wr)),
                   vector('SCALE', right, component(wr, wl)))
    offset = output("GeometryNodeSwitch", "Straight corner fallback", {
        'Switch': number('LESS_THAN', denominator, 0.00001), 'False': miter,
        'True': vector('SCALE', left, number('MAXIMUM', wl, wr))}, input_type='VECTOR')
    # All faces in a sector use the same inset vertex. Exclude corners with
    # no marked edge from the mean, especially on triangulated curved panels.
    offset = on_domain(offset, 'CORNER')
    weight = on_domain(number('GREATER_THAN', number('MAXIMUM', wl, wr), 0), 'CORNER', 'FLOAT')
    shared = vector('SCALE', on_domain(offset, 'POINT'),
                    number('DIVIDE', 1, on_domain(weight, 'POINT', 'FLOAT')))
    fans, shared = capture(fans, shared, "Shared inset rail")
    fans, panel_normal = capture(fans, on_domain(face_normal, 'POINT'), "Panel shading normal")
    split = output("GeometryNodeSplitEdges", "Work per face", {'Mesh': fans})
    offset = output("GeometryNodeSwitch", "Preserve free end caps",
                    {'Switch': tip, 'True': offset, 'False': shared}, input_type='VECTOR')
    split, offset = capture(split, offset, "Inset direction")
    split, reference = capture(split, face_normal, "Original face orientation")
    # Reduce width uniformly only if the inset would reverse a face edge.
    # A common factor preserves shared rails through junctions.
    ends = node("GeometryNodeInputMeshEdgeVertices", "Face edge endpoints").outputs
    def endpoint_offset(index):
        return output("GeometryNodeFieldAtIndex", "Endpoint inset",
                      {'Index': ends[index], 'Value': offset}, domain='POINT', data_type='FLOAT_VECTOR')

    span = vector('SUBTRACT', ends['Position 2'], ends['Position 1'])
    contraction = vector('SUBTRACT', endpoint_offset('Vertex Index 1'), endpoint_offset('Vertex Index 2'))
    ratio = number('DIVIDE', vector('DOT_PRODUCT', span, contraction), vector('DOT_PRODUCT', span, span))
    worst = output("GeometryNodeAttributeStatistic", "Prevent rail crossings",
                   {'Geometry': split, 'Attribute': ratio}, 'Max', domain='EDGE', data_type='FLOAT')
    fit = number('DIVIDE', 0.999, number('MAXIMUM', worst, 0.999))
    offset = vector('SCALE', offset, fit)
    strip = node("GeometryNodeExtrudeMesh", "Build band quads", mode='EDGES')
    put(strip, 'Mesh', split)
    put(strip, 'Selection', number('MULTIPLY', marked, face_count))
    put(strip, 'Offset Scale', 0.0)
    moved = output("GeometryNodeSetPosition", "Inset the new rail",
                   {'Geometry': strip.outputs['Mesh'], 'Selection': strip.outputs['Top'], 'Offset': offset})
    sheet = output("GeometryNodeSeparateGeometry", "Keep band faces",
                   {'Geometry': moved, 'Selection': strip.outputs['Side']}, domain='FACE')
    def weld(geometry):
        return output("GeometryNodeMergeByDistance", "Weld coincident rails",
                      {'Geometry': geometry, 'Distance': 0.000001})

    sheet = output("GeometryNodeFlipFaces", "Orient each band quad outward",
                   {'Mesh': sheet, 'Selection': number('LESS_THAN', vector('DOT_PRODUCT', normal, reference), 0)})
    sheet = weld(sheet)
    # Solve N d = 1 for incident face normals. The small diagonal term
    # selects a stable minimum-length displacement on flat and folded sheets.
    components = node("ShaderNodeSeparateXYZ", "Face normal components")
    put(components, 'Vector', face_normal)
    axes = components.outputs
    matrix = {}
    for i in range(3):
        for j in range(i, 3):
            product = on_domain(number('MULTIPLY', axes[i], axes[j]), 'FACE', 'FLOAT')
            coefficient = on_domain(product, 'POINT', 'FLOAT')
            if i == j:
                coefficient = number('ADD', coefficient, 0.0001)
            matrix[4*i+j] = matrix[4*j+i] = coefficient
    matrix[15] = 1.0
    system = output("FunctionNodeCombineMatrix", "Incident face planes", matrix)
    inverse = output("FunctionNodeInvertMatrix", "Solve even offset", {'Matrix': system})
    even = output("FunctionNodeTransformDirection", "Unit shell offset",
                  {'Direction': on_domain(face_normal, 'POINT'), 'Transform': inverse})
    projection = vector('DOT_PRODUCT', even, on_domain(face_normal, 'POINT'))
    even = vector('SCALE', even, number('DIVIDE', 1.0, number('MAXIMUM', projection, 0.01)))
    sheet, lift = capture(sheet, vector('SCALE', even, source['Thickness']), "Shell lift")
    # Seat the underside slightly inside the source so coplanar faces do
    # not flicker or show back-facing triangles along the base of the rail.
    base = output("GeometryNodeSetPosition", "Seat underside inside the surface",
                  {'Geometry': sheet, 'Offset': vector('SCALE', lift, -0.01)})
    shell = node("GeometryNodeExtrudeMesh", "Raise band and close its sides", mode='FACES')
    put(shell, 'Mesh', base)
    put(shell, 'Individual', False)
    put(shell, 'Offset Scale', 0.0)
    raised = output("GeometryNodeSetPosition", "Lift each outer vertex",
                    {'Geometry': shell.outputs['Mesh'], 'Selection': shell.outputs['Top'],
                     'Offset': vector('SCALE', lift, 1.01)})
    bottom = output("GeometryNodeFlipFaces", "Shell underside", {'Mesh': base})
    def join(label, *geometries):
        n = node("GeometryNodeJoinGeometry", label)
        for geo in geometries:
            put(n, 0, geo)
        return n.outputs[0]
    solid = weld(join("Close shell", bottom, raised))
    solid = output("GeometryNodeSetShadeSmooth", "Smooth lining faces", {'Mesh': solid}, domain='FACE')
    solid = output("GeometryNodeSetShadeSmooth", "Keep sharp lips",
                   {'Mesh': solid, 'Shade Smooth': number('LESS_THAN', bend, source['Smooth Angle'])}, domain='EDGE')
    solid = output("GeometryNodeSetMaterial", "Band finish",
                   {'Geometry': solid, 'Material': source['Lining Material']})

    # Measure the original seam once. Both panel copies of an edge inherit
    # the same interval, including when their face windings are opposite.
    paths = output("GeometryNodeMeshToCurve", "Shared marked seams",
                   {'Mesh': mesh, 'Selection': number('MULTIPLY', marked, face_count)})
    length = node("GeometryNodeSplineLength", "Seam length").outputs['Length']
    count = number('MAXIMUM', 1, number('ROUND', number('DIVIDE', length, source['Instance Spacing']), 0))
    paths, pitch = capture(paths, number('DIVIDE', length, count), "Fitted pitch", 'CURVE', 'FLOAT')
    paths, total = capture(paths, length, "Seam extent", 'CURVE', 'FLOAT')
    parameter = node("GeometryNodeSplineParameter", "Distance along seam").outputs
    paths, distance = capture(paths, parameter['Length'], "Station distance", kind='FLOAT')
    ordinal = node("GeometryNodeCurveOfPoint", "Order around loop").outputs['Index in Curve']
    paths, order = capture(paths, ordinal, "Seam vertex order", kind='INT')
    wire = output("GeometryNodeCurveToMesh", "Seam intervals", {'Curve': paths})

    def endpoint(field, which, kind='FLOAT_VECTOR'):
        return output("GeometryNodeFieldAtIndex", "Edge endpoint value",
                      {'Index': ends[f'Vertex Index {which}'], 'Value': field}, domain='POINT', data_type=kind)

    start_order, end_order = (endpoint(order, i, 'INT') for i in (1, 2))
    wrap = number('GREATER_THAN', number('ABSOLUTE', number('SUBTRACT', start_order, end_order), 0), 1)
    def station(which, index):
        at_seam = number('MULTIPLY', wrap, number('LESS_THAN', index, 0.5))
        return output("GeometryNodeSwitch", "Unwrap closing interval",
                      {'Switch': at_seam, 'True': total, 'False': endpoint(distance, which, 'FLOAT')},
                      input_type='FLOAT')

    nearest = output("GeometryNodeSampleNearest", "Match the original edge midpoint",
                     {'Geometry': wire, 'Sample Position': pos}, domain='EDGE')
    def from_wire(field, kind='FLOAT'):
        return output("GeometryNodeSampleIndex", "Shared seam interval",
                      {'Geometry': wire, 'Index': nearest, 'Value': field}, domain='EDGE', data_type=kind)

    wire_start, wire_end = station(1, start_order), station(2, end_order)
    start, end = from_wire(wire_start), from_wire(wire_end)
    spacing = from_wire(pitch)
    origin = from_wire(output("GeometryNodeSwitch", "Interval origin",
                       {'Switch': number('GREATER_THAN', wire_start, wire_end),
                        'True': ends['Position 2'], 'False': ends['Position 1']}, input_type='VECTOR'), 'FLOAT_VECTOR')
    low, high = number('MINIMUM', start, end), number('MAXIMUM', start, end)
    def first_cell(bound):
        return number('CEIL', number('SUBTRACT', number('DIVIDE', bound, spacing), 0.5), 0)

    first = first_cell(low)
    # Capture endpoint fields on edges before converting the faces to points.
    guides = split
    aligned = number('LESS_THAN', vector('DOT_PRODUCT', span, vector('SUBTRACT', origin, pos)), 0)
    def along(a, b, kind='VECTOR'):
        return output("GeometryNodeSwitch", "Orient panel interval",
                      {'Switch': aligned, 'True': a, 'False': b}, input_type=kind)

    tangent = along(span, vector('SCALE', span, -1))
    tangent = vector('NORMALIZE', tangent)
    # Remove the longitudinal part of a miter so opposite screw centers
    # stay on the same cross-section of the original seam.
    inset = vector('SCALE', offset, 0.5)
    direction = vector('NORMALIZE', span)
    a, b = endpoint(inset, 1), endpoint(inset, 2)
    def lateral(v):
        return vector('SUBTRACT', v, vector('SCALE', direction, vector('DOT_PRODUCT', v, direction)))

    def edge_value(field, label, kind='VECTOR'):
        nonlocal guides
        guides, attr = capture(guides, field, label, 'EDGE', kind)
        return attr

    amount = edge_value(number('SUBTRACT', first_cell(high), first), "Fasteners in interval", 'INT')
    first_distance = edge_value(number('SUBTRACT', number('MULTIPLY', number('ADD', first, 0.5), spacing), low),
                                "First station in interval", 'FLOAT')
    step = edge_value(spacing, "Station spacing", 'FLOAT')
    base_pos = edge_value(vector('ADD', origin, lateral(along(a, b))), "Inset row start")
    edge_length = number('SQRT', vector('DOT_PRODUCT', span, span), 0)
    slope = vector('SCALE', lateral(along(vector('SUBTRACT', b, a), vector('SUBTRACT', a, b))),
                   number('DIVIDE', 1, edge_length))
    travel = edge_value(vector('ADD', tangent, slope), "Panel row direction")
    guides_normal = output("GeometryNodeSwitch", "Panel normal at open tips",
                           {'Switch': tip, 'True': reference, 'False': panel_normal}, input_type='VECTOR')
    n1, n2 = endpoint(guides_normal, 1), endpoint(guides_normal, 2)
    n_start = edge_value(along(n1, n2), "Row start normal")
    n_rate = edge_value(vector('SCALE', along(vector('SUBTRACT', n2, n1), vector('SUBTRACT', n1, n2)),
                               number('DIVIDE', 1, edge_length)), "Row normal change")
    seeds = output("GeometryNodeMeshToPoints", "One interval per panel side",
                   {'Mesh': guides, 'Selection': number('MULTIPLY', marked, face_count)}, mode='EDGES')
    copies = node("GeometryNodeDuplicateElements", "Paired screw stations", domain='POINT')
    put(copies, 'Geometry', seeds)
    put(copies, 'Amount', amount)
    travel_distance = number('ADD', first_distance, number('MULTIPLY', copies.outputs['Duplicate Index'], step))
    points, outward = capture(copies.outputs['Geometry'],
                              vector('NORMALIZE', vector('ADD', n_start, vector('SCALE', n_rate, travel_distance))),
                              "Fastener normal")
    points = output("GeometryNodeSetPosition", "Aligned panel rows",
                    {'Geometry': points, 'Position': vector('ADD', base_pos, vector('SCALE', travel, travel_distance))})
    points = weld(points)
    seat = output("GeometryNodeSampleNearestSurface", "Match the raised center rail",
                  {'Mesh': sheet, 'Value': lift, 'Sample Position': pos}, data_type='FLOAT_VECTOR')
    points = output("GeometryNodeSetPosition", "Seat on band",
                    {'Geometry': points, 'Offset': seat})
    rotation = output("FunctionNodeAlignEulerToVector", "Local Z faces outward",
                      {'Vector': outward}, axis='Z')
    obj = output("GeometryNodeObjectInfo", "Fastener geometry",
                 {'Object': source['Instance Object'], 'As Instance': True}, 'Geometry')
    instances = output("GeometryNodeInstanceOnPoints", "Fasteners",
                       {'Points': points, 'Instance': obj, 'Rotation': rotation})
    result = join("Source, lining and fasteners", mesh, solid, instances)
    end = node("NodeGroupOutput", "Result")
    put(end, 'Geometry', result)

    # Arrange by dependency depth so each calculation reads left to right.
    depth = {}
    rows = {}
    def column_for(n):
        if n.name not in depth:
            depth[n.name] = 1 + max((column_for(link.from_node) for inp in n.inputs
                                     for link in inp.links), default=-1)
        return depth[n.name]

    for n in group.nodes:
        column = column_for(n)
        n.location = (column * 220, -rows.get(column, 0) * 320)
        rows[column] = rows.get(column, 0) + 1
        n.select = False


class ARANTOOLS_OT_edge_lining(bpy.types.Operator):
    bl_idname = "arantools.edge_lining"
    bl_label = "Edge Lining"
    bl_description = "Set up edge lining on the active mesh. In Edit Mode, mark the selected edges"
    bl_options = {'REGISTER', 'UNDO'}

    clear: bpy.props.BoolProperty(name="Clear selected marks", default=False)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj and obj.type == 'MESH' and context.mode in {'OBJECT', 'EDIT_MESH'}

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        attr = mesh.attributes.get(ATTRIBUTE)
        if attr and (attr.domain != 'EDGE' or attr.data_type not in {'INT', 'BOOLEAN'}):
            self.report({'ERROR'}, f"{ATTRIBUTE} already exists with an incompatible type")
            return {'CANCELLED'}
        if self.clear and (context.mode != 'EDIT_MESH' or not attr):
            return {'CANCELLED'}
        mod = modifier_for(obj)
        if (not mod and not self.clear) or (mod and mod.node_group.get("lining_version", 0) < VERSION):
            from .brick_damage import _snapshot_inputs, _restore_inputs

            group = next((g for g in bpy.data.node_groups
                          if g.get(GROUP_TAG) and g.get("lining_version") == VERSION), None) or _build_group()
            saved_inputs = _snapshot_inputs(mod) if mod else {}
            if not mod:
                mod = obj.modifiers.new("Edge Lining", 'NODES')
            mod.node_group = group
            mod.show_in_editmode = True
            if saved_inputs:
                _restore_inputs(mod, saved_inputs)
        if context.mode == 'EDIT_MESH':
            bm = bmesh.from_edit_mesh(mesh)
            legacy = bm.edges.layers.int.get(ATTRIBUTE)
            saved = [bool(edge[legacy]) for edge in bm.edges] if legacy else None
            if legacy:
                bm.edges.layers.int.remove(legacy)
            layer = bm.edges.layers.bool.get(ATTRIBUTE) or bm.edges.layers.bool.new(ATTRIBUTE)
            if saved is not None:
                for edge, value in zip(bm.edges, saved):
                    edge[layer] = value
            for edge in bm.edges:
                if edge.select and not edge.hide:
                    edge[layer] = not self.clear
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        elif not attr or attr.data_type == 'INT':
            saved = [bool(item.value) for item in attr.data] if attr else None
            if attr:
                mesh.attributes.remove(attr)
            attr = mesh.attributes.new(ATTRIBUTE, 'BOOLEAN', 'EDGE')
            if saved:
                attr.data.foreach_set('value', saved)
            mesh.update()
        mesh.attributes.active = mesh.attributes[ATTRIBUTE]
        return {'FINISHED'}


class ARANTOOLS_OT_realize_edge_lining(bpy.types.Operator):
    bl_idname = "arantools.realize_edge_lining"
    bl_label = "Realize Mesh"
    bl_description = "Apply Edge Lining to the active mesh, including its screw instances"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and modifier_for(context.active_object) is not None

    def execute(self, context):
        mod = modifier_for(context.active_object)
        original = mod.node_group
        group = original.copy()
        applied = False
        try:
            output = next((n for n in group.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output), None)
            socket = next((s for s in output.inputs if s.type == 'GEOMETRY' and s.is_linked), None) if output else None
            if socket is None:
                self.report({'ERROR'}, "Edge Lining has no connected geometry output")
                return {'CANCELLED'}
            upstream = socket.links[0].from_socket
            realize = group.nodes.new("GeometryNodeRealizeInstances")
            group.links.new(upstream, realize.inputs['Geometry'])
            group.links.new(realize.outputs['Geometry'], socket)
            # The copied interface keeps socket identifiers and per-object values.
            mod.node_group = group
            result = bpy.ops.object.modifier_apply(modifier=mod.name, single_user=True)
            applied = 'FINISHED' in result
            return result
        except RuntimeError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        finally:
            if not applied and mod.node_group == group:
                mod.node_group = original
            bpy.data.node_groups.remove(group)


def draw(layout, context):
    from .brick_damage import _input_owner

    row = layout.row(align=True)
    editing = context.mode == 'EDIT_MESH'
    row.operator("arantools.edge_lining", text="Mark Selected" if editing else "Set Up Edge Lining")
    if editing:
        row.operator("arantools.edge_lining", text="Clear Selected").clear = True
    mod = modifier_for(context.active_object)
    if mod:
        for item in mod.node_group.interface.items_tree:
            if (item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                    and item.socket_type != 'NodeSocketGeometry' and item.name != "Realize Mesh"):
                data, prop = _input_owner(mod, item.identifier)
                if item.socket_type in {'NodeSocketObject', 'NodeSocketMaterial'}:
                    collection = 'objects' if item.socket_type == 'NodeSocketObject' else 'materials'
                    layout.prop_search(data, prop, bpy.data, collection, text=item.name)
                else:
                    layout.prop(data, prop, text=item.name)
