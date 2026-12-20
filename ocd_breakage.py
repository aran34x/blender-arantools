"""
OCD breakage — a node-for-node rebuild of OCD 2.5.0's `OCD_Plus_2.5.0`
geometry-nodes group (and the two HERO helper groups it nests).

The graph is stored as data in `ocd_breakage_data.json` (serialized from
OCD's own data.blend) and recreated here exactly: same nodes, node
settings, socket defaults, dynamic items (repeat / capture / menu / index
switch), zone pairing, and links in the same order (multi-input order
matters for Join Geometry). Brick Damage nests the result as its final
"cut" step, so the breakage is identical to running OCD on the brick.

NOTE: this reproduces VFXGuide's paid OCD node setup. Keep arantools
private while this file and the JSON are in it.
"""

import json
import os

import bpy


DATA_FILE = os.path.join(os.path.dirname(__file__), "ocd_breakage_data.json")
ROOT_NAME = "AranTools_OCD_Breakage"
_PREFIX = "AranTools_OCD_"

# Bump when the builder or the JSON changes so old groups get rebuilt.
BUILD_VERSION = 1


def _load():
    with open(DATA_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def _tree_name(data, original):
    return ROOT_NAME if original == data["root"] else _PREFIX + original


def _set(obj, attr, value):
    try:
        setattr(obj, attr, value)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Interface
# ----------------------------------------------------------------------------

_SOCKET_ATTRS = ('subtype', 'min_value', 'max_value', 'hide_value', 'hide_in_modifier',
                 'force_non_field', 'structure_type', 'default_attribute_name',
                 'attribute_domain', 'default_input', 'menu_expanded', 'optional_label',
                 'layer_selection_field', 'is_panel_toggle', 'is_inspect_output')


def _build_interface(nt, items):
    panels = {}
    menu_defaults = []
    for it in items:
        parent = panels.get(it.get("parent"))
        if it["kind"] == 'PANEL':
            p = nt.interface.new_panel(it["name"], description=it["description"],
                                       default_closed=it["default_closed"])
            if parent is not None:
                nt.interface.move_to_parent(p, parent, len(parent.interface_items))
            panels[it["name"]] = p
            continue
        s = nt.interface.new_socket(it["name"], in_out=it["in_out"],
                                    socket_type=it["socket_type"], parent=parent)
        copy_socket_settings(s, it, menu_defaults)
    return menu_defaults


def copy_socket_settings(s, it, menu_defaults):
    """Copy description / range / subtype / default from serialized `it` onto
    interface socket `s`. Menu defaults are queued (they only resolve once
    the socket is linked to a Menu Switch)."""
    s.description = it["description"]
    for a in _SOCKET_ATTRS:
        if a in it and it[a] is not None:
            _set(s, a, it[a])
    dv = it.get("default_value")
    if dv is not None:
        if it["socket_type"] == 'NodeSocketMenu':
            menu_defaults.append((s, dv))
        else:
            _set(s, 'default_value', dv)


# ----------------------------------------------------------------------------
# Nodes
# ----------------------------------------------------------------------------

def _apply_props(node, props):
    # Enums first (data_type / domain / mode change which sockets exist),
    # then everything else; a second pass catches order-dependent ones.
    enums = {k: v for k, v in props.items() if isinstance(v, str) or isinstance(v, list)}
    rest = {k: v for k, v in props.items() if k not in enums}
    for _ in range(2):
        for k, v in enums.items():
            _set(node, k, set(v) if isinstance(v, list) else v)
        for k, v in rest.items():
            _set(node, k, v)


def _apply_items(node, nd):
    t = nd["type"]
    if t == 'GeometryNodeRepeatOutput':
        node.repeat_items.clear()
        for i in nd["repeat_items"]:
            node.repeat_items.new(i["socket_type"], i["name"])
    elif t == 'GeometryNodeCaptureAttribute':
        node.capture_items.clear()
        # new() takes a socket type; the item's data_type is the attribute
        # type — create with the matching socket type, then set it exactly.
        to_socket = {'FLOAT_VECTOR': 'VECTOR', 'FLOAT_COLOR': 'RGBA', 'BYTE_COLOR': 'RGBA',
                     'QUATERNION': 'ROTATION', 'FLOAT4X4': 'MATRIX', 'INT8': 'INT',
                     'FLOAT2': 'VECTOR', 'INT32_2D': 'INT_VECTOR'}
        for i in nd["capture_items"]:
            item = node.capture_items.new(to_socket.get(i["data_type"], i["data_type"]), i["name"])
            _set(item, 'data_type', i["data_type"])
    elif t == 'GeometryNodeIndexSwitch':
        items = node.index_switch_items
        while len(items) < nd["index_switch_count"]:
            items.new()
        while len(items) > nd["index_switch_count"]:
            items.remove(items[len(items) - 1])
    elif t == 'GeometryNodeMenuSwitch':
        node.enum_items.clear()
        for i in nd["enum_items"]:
            e = node.enum_items.new(i["name"])
            e.description = i["description"]


# ----------------------------------------------------------------------------
# OCD's two preview materials, recreated exactly (same names, so a file
# that also uses OCD shares them instead of duplicating).
# ----------------------------------------------------------------------------

def _ensure_material(name):
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    if name == '.ocd.mask':                 # Damage Highlight colour
        rgb = nt.nodes.new('ShaderNodeRGB')
        rgb.outputs['Color'].default_value = (0.3878316581249237, 0.02354852482676506,
                                              0.001907019643113017, 1.0)
        nt.links.new(rgb.outputs['Color'], out.inputs['Surface'])
    elif name == '.ocd_mat_override':       # UV checker preview
        coord = nt.nodes.new('ShaderNodeTexCoord')
        mapping = nt.nodes.new('ShaderNodeMapping')
        mapping.vector_type = 'POINT'
        checker = nt.nodes.new('ShaderNodeTexChecker')
        checker.inputs['Color1'].default_value = (0.8, 0.8, 0.8, 1.0)
        checker.inputs['Color2'].default_value = (0.55, 0.55, 0.55, 1.0)
        checker.inputs['Scale'].default_value = 30.0
        nt.links.new(coord.outputs['UV'], mapping.inputs['Vector'])
        nt.links.new(mapping.outputs['Vector'], checker.inputs['Vector'])
        nt.links.new(checker.outputs['Color'], out.inputs['Surface'])
    return mat


def _find_socket(sockets, index, identifier):
    # By index only: rebuilt groups / dynamic items get fresh identifiers
    # (Socket_N, Item_N), so an identifier lookup can hit the wrong socket.
    # The socket lists themselves are recreated in the same order.
    return sockets[index] if index < len(sockets) else None


def _build_tree(data, td, built):
    name = _tree_name(data, td["name"])
    nt = bpy.data.node_groups.get(name)
    if nt is None:
        nt = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    else:
        nt.nodes.clear()
        nt.interface.clear()

    menu_defaults = _build_interface(nt, td["interface"])

    nodes = {}
    for nd in td["nodes"]:
        n = nt.nodes.new(nd["type"])
        n.name = nd["name"]
        nodes[nd["name"]] = n
    # Second pass: settings that may depend on other nodes existing.
    for nd in td["nodes"]:
        n = nodes[nd["name"]]
        n.label = nd["label"]
        if nd["type"] == 'GeometryNodeGroup' and nd.get("node_tree"):
            n.node_tree = built[nd["node_tree"]]
        _apply_props(n, nd["props"])
        _apply_items(n, nd)
        tm = nd.get("texture_mapping")
        if tm:
            m = n.texture_mapping
            m.vector_type = tm["vector_type"]
            m.translation, m.rotation, m.scale = tm["translation"], tm["rotation"], tm["scale"]
    for nd in td["nodes"]:
        if nd["type"] == 'GeometryNodeRepeatInput':
            nodes[nd["name"]].pair_with_output(nodes[nd["paired_output"]])
    for nd in td["nodes"]:
        n = nodes[nd["name"]]
        if nd["parent"]:
            n.parent = nodes[nd["parent"]]
        n.location = nd["location"]
        n.width = nd["width"]
        n.hide = nd["hide"]
        n.mute = nd["mute"]

    # Socket defaults (dynamic sockets exist now).
    for nd in td["nodes"]:
        n = nodes[nd["name"]]
        for i, sd in enumerate(nd["inputs"]):
            s = _find_socket(n.inputs, i, sd["identifier"])
            if s is None:
                continue
            s.hide = sd["hide"]
            v = sd["value"]
            if isinstance(v, dict) and "__material__" in v:
                _set(s, 'default_value', _ensure_material(v["__material__"]))
            elif sd["has"] and v is not None:
                _set(s, 'default_value', v)
        for i, sd in enumerate(nd["outputs"]):
            s = _find_socket(n.outputs, i, sd["identifier"])
            if s is not None:
                s.hide = sd["hide"]

    # Links. Multi-input sockets (Join Geometry, Mesh Boolean "Mesh 2")
    # insert each new link at the FRONT, so their links are created in
    # reverse to end up in the original order — the order is significant.
    def is_multi(ld):
        s = _find_socket(nodes[ld["to_node"]].inputs, ld["to_index"], ld["to_id"])
        return s is not None and s.is_multi_input

    single = [ld for ld in td["links"] if not is_multi(ld)]
    multi = [ld for ld in td["links"] if is_multi(ld)]
    reroute_type = {nd["name"]: nd["props"]["socket_idname"] for nd in td["nodes"]
                    if nd["type"] == 'NodeReroute' and "socket_idname" in nd["props"]}

    def pin(node):
        t = reroute_type.get(node.name)
        if t and node.socket_idname != t:
            _set(node, 'socket_idname', t)

    for ld in single + list(reversed(multi)):
        fn, tn = nodes[ld["from_node"]], nodes[ld["to_node"]]
        # Reroute types are re-inferred as links change; pin them first.
        # (Changing the type rebuilds its sockets, so resolve them after.)
        pin(fn)
        pin(tn)
        fs = _find_socket(fn.outputs, ld["from_index"], ld["from_id"])
        ts = _find_socket(tn.inputs, ld["to_index"], ld["to_id"])
        muted = ld["muted"]
        link = nt.links.new(fs, ts)
        if link is None:
            raise RuntimeError(f"OCD rebuild: could not link {fn.name}.{fs.name} "
                               f"-> {tn.name}.{ts.name}")
        link.is_muted = muted

    # Reroute socket types get re-inferred while linking; pin the originals.
    for nd in td["nodes"]:
        if nd["type"] == 'NodeReroute' and "socket_idname" in nd["props"]:
            _set(nodes[nd["name"]], 'socket_idname', nd["props"]["socket_idname"])

    for s, dv in menu_defaults:
        _set(s, 'default_value', dv)

    nt["arantools_ocd_build"] = BUILD_VERSION
    return nt


def is_outdated():
    """The group exists but was built by an older version of this builder."""
    nt = bpy.data.node_groups.get(ROOT_NAME)
    return nt is not None and nt.get("arantools_ocd_build") != BUILD_VERSION


def ensure_group(rebuild=False):
    """Return the rebuilt OCD breakage group, building it if missing/outdated."""
    nt = bpy.data.node_groups.get(ROOT_NAME)
    if nt is not None and not rebuild and nt.get("arantools_ocd_build") == BUILD_VERSION:
        return nt
    data = _load()
    built = {}

    def build(original):
        if original in built:
            return built[original]
        td = data["trees"][original]
        for nd in td["nodes"]:                      # nested groups first
            if nd["type"] == 'GeometryNodeGroup' and nd.get("node_tree"):
                build(nd["node_tree"])
        built[original] = _build_tree(data, td, built)
        return built[original]

    return build(data["root"])


def interface_items():
    """The OCD group's interface items (panels and sockets) in order, as
    serialized — so Brick Damage can mirror them onto its own modifier."""
    data = _load()
    return data["trees"][data["root"]]["interface"]
