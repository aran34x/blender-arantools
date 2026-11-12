"""
Brick Damage — OCD-style damage for brick / stone walls as one Geometry
Nodes modifier, meant to be tweaked live and then applied.

Every mesh island is one brick. Per brick (inside a For Each Element zone,
so each brick gets its own random values):
  1. Random transform around the brick's bounding-box centre —
     rotation, uniform scale, per-axis scale jitter, offset.
  2. Bevel with a noise-driven width (Mesh Bevel node; start/end ×
     left/right offsets each read their own noise, so the width tapers
     unevenly along every edge).
  3. Global noise BEFORE the cut — the brick is subdivided and warped as a
     whole by a low-frequency vector noise (its own noise patch per brick).
Then on all bricks:
  4. The cut — OCD 2.5.0's breakage (`OCD_Plus_2.5.0`), rebuilt
     node-for-node by `ocd_breakage.py` and verified bit-identical to the
     original. All of OCD's inputs are mirrored on this modifier with
     OCD's own defaults. Switched by the `OCD Breakage` checkbox (the
     header of the "Breakage (OCD)" panel), off by default — it's the
     expensive part.

The N-panel only has Add / Reseed / OCD on-off; every setting is edited
in the modifier itself.

A `brick_id` point attribute is written before the cut.
"""

import bpy
from bpy.types import Operator

from . import ocd_breakage


GEONODE_NAME = "AranTools_BrickDamage"
MOD_NAME = "Brick Damage"

# Bumped whenever the node tree definition changes, so an outdated group in an
# old .blend can be detected and offered for rebuild.
GEONODE_VERSION = 3

OCD_TOGGLE = "OCD Breakage"     # bool input switching the OCD cut on/off
_SEED_INPUTS = ("Seed", "Noise Seed")   # ours + OCD's, both rerolled by Reseed


# ============================================================================
# Interface
# ============================================================================
# (panel, name, socket_type, default, min, max, subtype, description)
_INPUTS = [
    ('Per Brick', 'Seed', 'NodeSocketInt', 0, -10000, 10000, None,
     "Random seed for the per-brick transform, bevel noise and warp"),
    ('Per Brick', 'Random Rotation', 'NodeSocketVector', (0.04, 0.04, 0.04), 0.0, 3.1416, 'EULER',
     "Maximum random rotation per brick, around its own centre"),
    ('Per Brick', 'Scale Min', 'NodeSocketFloat', 0.97, 0.01, 10.0, None,
     "Smallest random uniform scale per brick"),
    ('Per Brick', 'Scale Max', 'NodeSocketFloat', 1.03, 0.01, 10.0, None,
     "Largest random uniform scale per brick"),
    ('Per Brick', 'Axis Scale Jitter', 'NodeSocketFloat', 0.03, 0.0, 1.0, 'FACTOR',
     "Extra random scale per axis (0.03 = ±3 %), so bricks aren't uniformly scaled copies"),
    ('Per Brick', 'Random Offset', 'NodeSocketVector', (0.002, 0.002, 0.002), 0.0, 10.0, 'TRANSLATION',
     "Maximum random offset per brick"),
    ('Per Brick', 'World Scale', 'NodeSocketFloat', 1.0, 0.001, 1000.0, None,
     "Multiplies the distances of the per-brick, bevel and warp settings (and divides "
     "their noise scales). Defaults are tuned for a ~20 cm brick. Does not touch the "
     "OCD settings"),

    ('Bevel', 'Bevel Width', 'NodeSocketFloat', 0.006, 0.0, 10.0, 'DISTANCE',
     "Base bevel width. 0 = no bevel"),
    ('Bevel', 'Width Noise', 'NodeSocketFloat', 0.7, 0.0, 1.0, 'FACTOR',
     "How much a noise varies the bevel width along the edges (0 = constant)"),
    ('Bevel', 'Width Noise Scale', 'NodeSocketFloat', 25.0, 0.0, 1000.0, None,
     "Frequency of the bevel-width noise (per metre)"),
    ('Bevel', 'Bevel Segments', 'NodeSocketInt', 2, 1, 16, None,
     "Bevel segments"),
    ('Bevel', 'Sharp Angle', 'NodeSocketFloat', 0.5236, 0.0, 3.1416, 'ANGLE',
     "Edges sharper than this get bevelled"),

    ('Global Noise', 'Warp Strength', 'NodeSocketFloat', 0.004, 0.0, 10.0, 'DISTANCE',
     "How far the whole brick is warped by the low-frequency noise (before the cut). 0 = off"),
    ('Global Noise', 'Warp Scale', 'NodeSocketFloat', 5.0, 0.0, 1000.0, None,
     "Frequency of the warp noise (per metre)"),
    ('Global Noise', 'Warp Detail', 'NodeSocketFloat', 2.0, 0.0, 15.0, None,
     "Octaves of the warp noise"),
    ('Global Noise', 'Warp Subdivisions', 'NodeSocketInt', 3, 0, 6, None,
     "Subdivision levels added so the brick has vertices to bend"),
]

# A panel-toggle socket takes its panel's name, so the OCD panel and its
# on/off checkbox share one name.
_OCD_PANEL = OCD_TOGGLE
# Old panel names → current, so Rebuild carries settings across renames.
_PANEL_ALIASES = {"Breakage (OCD)": _OCD_PANEL}


def _build_interface(nt):
    """Own inputs, then a mirror of every OCD input. Returns
    (links, menu_defaults): links = [(our socket identifier, OCD input index)]."""
    nt.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    panels = {}
    for panel, name, stype, default, mn, mx, subtype, desc in _INPUTS:
        if panel not in panels:
            panels[panel] = nt.interface.new_panel(panel, default_closed=(panel != 'Per Brick'))
        s = nt.interface.new_socket(name, in_out='INPUT', socket_type=stype,
                                    parent=panels[panel])
        s.description = desc
        if subtype:
            try:
                s.subtype = subtype
            except Exception:
                pass
        s.default_value = default
        if mn is not None:
            s.min_value = mn
            s.max_value = mx

    # OCD's interface, same order / types / defaults / ranges. Its top-level
    # sockets go into one panel; its sub-panels become sibling panels.
    main = nt.interface.new_panel(_OCD_PANEL, default_closed=True)
    # On/off for the whole (expensive) OCD cut — shown as the checkbox in
    # the panel header. Off by default.
    toggle = nt.interface.new_socket(OCD_TOGGLE, in_out='INPUT',
                                     socket_type='NodeSocketBool', parent=main)
    toggle.default_value = False
    toggle.description = "Run OCD's breakage on the bricks. Expensive — keep it off while you block out"
    try:
        toggle.is_panel_toggle = True
    except Exception:
        pass
    ocd_panels = {}
    links, menu_defaults = [], []
    ocd_index = 0
    for it in ocd_breakage.interface_items():
        if it["kind"] == 'PANEL':
            ocd_panels[it["name"]] = nt.interface.new_panel(
                f"OCD · {it['name']}", description=it["description"],
                default_closed=it["default_closed"])
            continue
        if it["in_out"] != 'INPUT':
            continue
        index = ocd_index
        ocd_index += 1
        if it["socket_type"] == 'NodeSocketGeometry':
            continue                       # fed from the bricks
        parent = ocd_panels.get(it.get("parent")) or main
        s = nt.interface.new_socket(it["name"], in_out='INPUT',
                                    socket_type=it["socket_type"], parent=parent)
        ocd_breakage.copy_socket_settings(s, it, menu_defaults)
        links.append((s.identifier, index))
    nt.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    return links, menu_defaults, toggle.identifier



# ============================================================================
# Tiny node-building helper
# ============================================================================

class _B:
    def __init__(self, nt):
        self.nt = nt
        self.x = 0
        self.y = 0

    def at(self, x, y=0):
        self.x, self.y = x, y
        return self

    def node(self, typ, **props):
        n = self.nt.nodes.new(typ)
        n.location = (self.x, self.y)
        self.y -= 190
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def link(self, out, inp):
        self.nt.links.new(out, inp)

    def _set(self, sock, v):
        if isinstance(v, bpy.types.NodeSocket):
            self.link(v, sock)
        elif v is not None:
            sock.default_value = v

    def math(self, op, a, b=None, c=None, clamp=False):
        n = self.node('ShaderNodeMath', operation=op, use_clamp=clamp)
        for i, v in enumerate((a, b, c)):
            self._set(n.inputs[i], v)
        return n.outputs[0]

    def vmath(self, op, a, b=None, scale=None):
        n = self.node('ShaderNodeVectorMath', operation=op)
        self._set(n.inputs[0], a)
        self._set(n.inputs[1], b)
        if scale is not None:
            self._set(n.inputs['Scale'], scale)
        out = 'Value' if op in ('LENGTH', 'DOT_PRODUCT', 'DISTANCE') else 'Vector'
        return n.outputs[out]

    def compare(self, op, a, b):
        n = self.node('FunctionNodeCompare', data_type='FLOAT', operation=op)
        self._set(n.inputs[0], a)
        self._set(n.inputs[1], b)
        return n.outputs['Result']

    def random(self, dtype, mn, mx, idx, seed, seed_off):
        n = self.node('FunctionNodeRandomValue', data_type=dtype)
        self._set(n.inputs['Min'], mn)
        self._set(n.inputs['Max'], mx)
        self.link(idx, n.inputs['ID'])
        self.link(self.math('ADD', seed, float(seed_off)), n.inputs['Seed'])
        return n.outputs['Value']

    def noise(self, vec, scale, detail=0.0, roughness=0.5):
        n = self.node('ShaderNodeTexNoise', noise_dimensions='3D')
        self._set(n.inputs['Vector'], vec)
        self._set(n.inputs['Scale'], scale)
        self._set(n.inputs['Detail'], detail)
        self._set(n.inputs['Roughness'], roughness)
        return n


# ============================================================================
# Node group
# ============================================================================

def _ensure_geonode_group(rebuild=False):
    existing = bpy.data.node_groups.get(GEONODE_NAME)
    if existing is not None and not rebuild:
        return existing
    if existing is not None:
        existing.nodes.clear()
        existing.interface.clear()
        nt = existing
    else:
        nt = bpy.data.node_groups.new(GEONODE_NAME, 'GeometryNodeTree')
    nt["arantools_version"] = GEONODE_VERSION
    nt.description = "Aran Tools — per-brick OCD-style damage (apply when happy)"

    ocd_links, ocd_menu_defaults, toggle_id = _build_interface(nt)
    b = _B(nt)

    gi = b.at(-3200, 0).node('NodeGroupInput')
    I = gi.outputs                              # noqa: E741 — short alias
    W = I['World Scale']

    def L(name):
        """A distance input multiplied by World Scale."""
        return b.math('MULTIPLY', I[name], W)

    # ── Split every mesh island into its own instance ───────────────────
    b.at(-3000, 300)
    island = b.node('GeometryNodeInputMeshIsland')
    split = b.node('GeometryNodeSplitToInstances', domain='FACE')
    b.link(I['Geometry'], split.inputs['Geometry'])
    b.link(island.outputs['Island Index'], split.inputs['Group ID'])

    b.at(-2800, 300)
    zin = b.node('GeometryNodeForeachGeometryElementInput')
    zout = b.at(4200, 300).node('GeometryNodeForeachGeometryElementOutput', domain='INSTANCE')
    zin.pair_with_output(zout)
    b.link(split.outputs['Instances'], zin.inputs['Geometry'])
    idx = zin.outputs['Index']
    seed = I['Seed']

    # ── 1. Per-brick random transform around its own centre ─────────────
    b.at(-2600, 300)
    realize = b.node('GeometryNodeRealizeInstances')
    b.link(zin.outputs['Element'], realize.inputs['Geometry'])
    brick = realize.outputs['Geometry']

    bbox = b.node('GeometryNodeBoundBox')
    b.link(brick, bbox.inputs['Geometry'])
    center = b.vmath('SCALE', b.vmath('ADD', bbox.outputs['Min'], bbox.outputs['Max']), scale=0.5)

    b.at(-2400, 300)
    rot_r = b.random('FLOAT_VECTOR', (-1, -1, -1), (1, 1, 1), idx, seed, 11)
    euler = b.vmath('MULTIPLY', rot_r, I['Random Rotation'])
    e2r = b.node('FunctionNodeEulerToRotation')
    b.link(euler, e2r.inputs['Euler'])

    s_uni = b.random('FLOAT', I['Scale Min'], I['Scale Max'], idx, seed, 12)
    # per-axis scale = (1 + rand[-1,1] * jitter) * uniform
    s_axis = b.random('FLOAT_VECTOR', (-1, -1, -1), (1, 1, 1), idx, seed, 13)
    s_axis = b.vmath('ADD', b.vmath('SCALE', s_axis, scale=I['Axis Scale Jitter']), (1.0, 1.0, 1.0))
    scale = b.vmath('SCALE', s_axis, scale=s_uni)

    off_r = b.random('FLOAT_VECTOR', (-1, -1, -1), (1, 1, 1), idx, seed, 14)
    off = b.vmath('SCALE', b.vmath('MULTIPLY', off_r, I['Random Offset']), scale=W)

    b.at(-2200, 300)
    t1 = b.node('GeometryNodeTransform')
    b.link(brick, t1.inputs['Geometry'])
    b.link(b.vmath('SCALE', center, scale=-1.0), t1.inputs['Translation'])
    t2 = b.node('GeometryNodeTransform')
    b.link(t1.outputs[0], t2.inputs['Geometry'])
    b.link(e2r.outputs[0], t2.inputs['Rotation'])
    b.link(scale, t2.inputs['Scale'])
    t3 = b.node('GeometryNodeTransform')
    b.link(t2.outputs[0], t3.inputs['Geometry'])
    b.link(b.vmath('ADD', center, off), t3.inputs['Translation'])
    brick_t = t3.outputs[0]

    # Per-brick noise space: position / World Scale + a random offset, so
    # every brick reads a different patch of every noise below.
    b.at(-2000, -600)
    boff = b.random('FLOAT_VECTOR', (-500, -500, -500), (500, 500, 500), idx, seed, 15)
    pos = b.node('GeometryNodeInputPosition').outputs[0]
    inv_w = b.math('DIVIDE', 1.0, W)
    ps = b.vmath('ADD', b.vmath('SCALE', pos, scale=inv_w), boff)

    # ── 2. Bevel with noise-driven width ────────────────────────────────
    b.at(-2000, 300)
    edge_angle = b.node('GeometryNodeInputMeshEdgeAngle')
    sharp = b.compare('GREATER_THAN', edge_angle.outputs['Unsigned Angle'], I['Sharp Angle'])

    # The Mesh Bevel node takes its width from four per-edge offsets
    # (start/end × left/right). Sampling the noise at each edge's two end
    # vertices, with a different noise patch for the left and right side,
    # makes the width taper unevenly along every edge — worn, not machined.
    edge_v = b.node('GeometryNodeInputMeshEdgeVertices')
    bev_scale = b.math('MULTIPLY', L('Bevel Width'), 1.0)

    def width_at(p_world, side_off):
        p = b.vmath('ADD', b.vmath('ADD', b.vmath('SCALE', p_world, scale=inv_w), boff), side_off)
        n = b.noise(p, I['Width Noise Scale'], detail=1.0)
        n01 = b.node('ShaderNodeMapRange', clamp=True)
        b.link(n.outputs['Fac'], n01.inputs['Value'])
        n01.inputs['From Min'].default_value = 0.3
        n01.inputs['From Max'].default_value = 0.7
        # factor = 1 + WidthNoise * (2n - 1)  →  [1 - WN, 1 + WN]
        signed = b.math('MULTIPLY_ADD', n01.outputs['Result'], 2.0, -1.0)
        factor = b.math('MULTIPLY_ADD', signed, I['Width Noise'], 1.0)
        return b.math('MULTIPLY', bev_scale, factor)

    b.at(-1800, 300)
    bevel = b.node('GeometryNodeMeshBevel')
    b.link(brick_t, bevel.inputs['Mesh'])
    b.link(sharp, bevel.inputs['Selection'])
    left, right = (0.0, 0.0, 0.0), (37.1, -12.7, 5.3)
    b.at(-1900, -900)
    b.link(width_at(edge_v.outputs['Position 1'], left), bevel.inputs['Start Left Offset'])
    b.link(width_at(edge_v.outputs['Position 1'], right), bevel.inputs['Start Right Offset'])
    b.link(width_at(edge_v.outputs['Position 2'], left), bevel.inputs['End Left Offset'])
    b.link(width_at(edge_v.outputs['Position 2'], right), bevel.inputs['End Right Offset'])
    b.link(bev_scale, bevel.inputs['Offset'])
    b.link(I['Bevel Segments'], bevel.inputs['Segments'])

    use_bevel = b.compare('GREATER_THAN', I['Bevel Width'], 0.0)
    sw_bevel = b.node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(use_bevel, sw_bevel.inputs['Switch'])
    b.link(brick_t, sw_bevel.inputs['False'])
    b.link(bevel.outputs['Mesh'], sw_bevel.inputs['True'])
    src = sw_bevel.outputs[0]           # the brick before the volume step

    # ── 3. Global noise BEFORE the cut — warp the whole brick ──────────
    # Subdivide so the low-poly brick has vertices to bend, then push every
    # point by a low-frequency vector noise (per-brick noise patch).
    b.at(-1500, 300)
    subdiv = b.node('GeometryNodeSubdivideMesh')
    b.link(src, subdiv.inputs['Mesh'])
    b.link(I['Warp Subdivisions'], subdiv.inputs['Level'])

    wnz = b.noise(ps, I['Warp Scale'], detail=I['Warp Detail'])
    warp = b.vmath('SUBTRACT', wnz.outputs['Color'], (0.5, 0.5, 0.5))
    warp = b.vmath('SCALE', warp, scale=b.math('MULTIPLY', L('Warp Strength'), 2.0))

    b.at(-1300, 300)
    set_pos = b.node('GeometryNodeSetPosition')
    b.link(subdiv.outputs['Mesh'], set_pos.inputs['Geometry'])
    b.link(warp, set_pos.inputs['Offset'])
    use_warp = b.compare('GREATER_THAN', I['Warp Strength'], 0.0)
    sw_warp = b.node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(use_warp, sw_warp.inputs['Switch'])
    b.link(src, sw_warp.inputs['False'])
    b.link(set_pos.outputs['Geometry'], sw_warp.inputs['True'])

    st_id = b.node('GeometryNodeStoreNamedAttribute', data_type='INT', domain='POINT')
    st_id.inputs['Name'].default_value = 'brick_id'
    b.link(sw_warp.outputs[0], st_id.inputs['Geometry'])
    b.link(idx, st_id.inputs['Value'])
    b.link(st_id.outputs[0], zout.inputs['Generation_0'])

    # ── 4. The cut — OCD 2.5.0's breakage, rebuilt node-for-node ────────
    # Runs on all bricks at once, exactly as OCD runs on a mesh (OCD itself
    # loops over the mesh islands). Every OCD input is mirrored on this
    # modifier and passed straight through.
    b.at(-1000, 600)
    ocd = b.node('GeometryNodeGroup')
    ocd.node_tree = ocd_breakage.ensure_group()
    ocd.label = "OCD Breakage"
    ocd.width = 220
    b.link(zout.outputs['Generation_0'], ocd.inputs[0])
    for sock_id, ocd_index in ocd_links:
        out = next(o for o in gi.outputs if o.identifier == sock_id)
        b.link(out, ocd.inputs[ocd_index])

    # OCD on/off. A Switch only evaluates the branch it picks, so with the
    # toggle off OCD costs nothing.
    sw_ocd = b.at(-750, 600).node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(next(o for o in gi.outputs if o.identifier == toggle_id), sw_ocd.inputs['Switch'])
    b.link(zout.outputs['Generation_0'], sw_ocd.inputs['False'])
    b.link(ocd.outputs[0], sw_ocd.inputs['True'])

    go = b.at(-500, 600).node('NodeGroupOutput')
    b.link(sw_ocd.outputs[0], go.inputs['Geometry'])

    for s, value in ocd_menu_defaults:     # menus resolve once linked
        s.default_value = value
    return nt


def group_is_outdated():
    ng = bpy.data.node_groups.get(GEONODE_NAME)
    return ng is not None and ng.get("arantools_version", 0) != GEONODE_VERSION


def _input_owner(mod, identifier):
    """(data, prop_name) for a modifier input, across Blender versions.

    Blender 5.2+ exposes inputs as `mod.properties.inputs.<id>.value`;
    older versions store them as ID properties `mod["<id>"]`."""
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, identifier, None)
        if sock is not None:
            return sock, "value"
    return mod, f'["{identifier}"]'


def set_input(mod, name, value):
    """Set a modifier input by its interface name (used by tests / scripts)."""
    for item in mod.node_group.interface.items_tree:
        if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name == name:
            data, prop = _input_owner(mod, item.identifier)
            if prop == "value":
                data.value = value
            else:
                mod[item.identifier] = value
            mod.id_data.update_tag()
            return
    raise KeyError(name)


def _input_sockets(ng):
    """{(panel name, socket name): interface socket} for the group's inputs."""
    out = {}
    for item in ng.interface.items_tree:
        if item.item_type == 'SOCKET' and item.in_out == 'INPUT' \
                and item.socket_type != 'NodeSocketGeometry':
            panel = item.parent.name if item.parent else ""
            out[(_PANEL_ALIASES.get(panel, panel), item.name)] = item
    return out


def _snapshot_inputs(mod):
    snap = {}
    for key, item in _input_sockets(mod.node_group).items():
        data, prop = _input_owner(mod, item.identifier)
        try:
            v = data.value if prop == "value" else mod[item.identifier]
        except Exception:
            continue
        if hasattr(v, "__len__") and not isinstance(v, str):
            v = tuple(v)
        snap[key] = v
    return snap


def _restore_inputs(mod, snap):
    """Put saved values back; inputs that didn't exist before get the default."""
    for key, item in _input_sockets(mod.node_group).items():
        value = snap.get(key, getattr(item, "default_value", None))
        if value is None:
            continue
        data, prop = _input_owner(mod, item.identifier)
        try:
            if prop == "value":
                data.value = value
            else:
                mod[item.identifier] = value
        except Exception:
            pass
    mod.id_data.update_tag()


def find_modifier(obj):
    if obj is None:
        return None
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None \
                and m.node_group.name == GEONODE_NAME:
            return m
    return None


# ============================================================================
# Operators
# ============================================================================

def _all_modifiers():
    return [m for o in bpy.data.objects for m in o.modifiers
            if m.type == 'NODES' and m.node_group is not None
            and m.node_group.name == GEONODE_NAME]


def rebuild_all():
    """Rebuild the OCD + Brick Damage groups, keeping every modifier's values.

    A rebuild gives every input a fresh identifier and modifiers don't
    re-initialise them (they'd read 0), so each Brick Damage modifier's
    values are saved by panel + name and put back afterwards."""
    saved = [(m, _snapshot_inputs(m)) for m in _all_modifiers()]
    ocd_breakage.ensure_group(rebuild=True)
    ng = _ensure_geonode_group(rebuild=True)
    for m, snap in saved:
        _restore_inputs(m, snap)
    return ng, len(saved)


def _selected_modifiers(context):
    return [m for m in (find_modifier(o) for o in context.selected_objects) if m]


def _get_input(mod, name):
    item = _input_sockets(mod.node_group).get((_OCD_PANEL, name)) \
        or next((it for (_, n), it in _input_sockets(mod.node_group).items() if n == name), None)
    if item is None:
        return None
    data, prop = _input_owner(mod, item.identifier)
    return data.value if prop == "value" else mod[item.identifier]


class ARANTOOLS_OT_BrickDamageAdd(Operator):
    """Add the Brick Damage geometry-nodes modifier to every selected mesh.
Each mesh island is one brick: random transform, noisy bevel, global warp,
and (when switched on) OCD's breakage. Tweak it in the modifier stack"""
    bl_idname = "arantools.brick_damage_add"
    bl_label = "Add Brick Damage"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        if group_is_outdated():
            ng, _ = rebuild_all()
        else:
            ng = _ensure_geonode_group()
        added = 0
        for obj in context.selected_objects:
            if obj.type != 'MESH' or find_modifier(obj) is not None:
                continue
            mod = obj.modifiers.new(name=MOD_NAME, type='NODES')
            mod.node_group = ng
            added += 1
        if not added:
            self.report({'INFO'}, "Brick Damage is already on every selected mesh.")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Added Brick Damage to {added} object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageReseed(Operator):
    """New random seeds for every selected Brick Damage object — the per-brick
transform / bevel / warp seed and OCD's noise seed"""
    bl_idname = "arantools.brick_damage_reseed"
    bl_label = "Reseed"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return bool(_selected_modifiers(context))

    def execute(self, context):
        import random
        mods = _selected_modifiers(context)
        for mod in mods:
            for name in _SEED_INPUTS:
                try:
                    set_input(mod, name, random.randint(0, 9999))
                except KeyError:
                    pass
        self.report({'INFO'}, f"Reseeded {len(mods)} object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageToggleOCD(Operator):
    """Switch OCD's breakage on or off for every selected Brick Damage
object (expensive — leave it off while blocking out)"""
    bl_idname = "arantools.brick_damage_toggle_ocd"
    bl_label = "OCD Breakage"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return bool(_selected_modifiers(context))

    def execute(self, context):
        mods = _selected_modifiers(context)
        # Follow the active object's state so a mixed selection lines up.
        lead = find_modifier(context.active_object) or mods[0]
        state = not bool(_get_input(lead, OCD_TOGGLE))
        for mod in mods:
            set_input(mod, OCD_TOGGLE, state)
        self.report({'INFO'}, f"OCD breakage {'on' if state else 'off'} for "
                              f"{len(mods)} object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageRebuild(Operator):
    """Rebuild the Brick Damage node group from the addon's current definition.
Modifiers keep pointing at it; manual edits inside the group are lost"""
    bl_idname = "arantools.brick_damage_rebuild"
    bl_label = "Rebuild Node Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        _, count = rebuild_all()
        self.report({'INFO'}, f"Rebuilt '{GEONODE_NAME}' and the OCD breakage group "
                              f"({count} modifier(s) kept their settings).")
        return {'FINISHED'}


# ============================================================================
# UI (drawn from the main Aran Tools panel)
# ============================================================================

def draw_ui(layout, context):
    """Add / Reseed / OCD on-off only — every setting lives in the modifier."""
    col = layout.column(align=True)
    col.scale_y = 1.3
    col.operator("arantools.brick_damage_add", icon='MOD_EXPLODE')
    row = col.row(align=True)
    row.operator("arantools.brick_damage_reseed", icon='FILE_REFRESH')
    mod = find_modifier(context.active_object)
    on = bool(mod and _get_input(mod, OCD_TOGGLE))
    row.operator("arantools.brick_damage_toggle_ocd", icon='MOD_EXPLODE', depress=on)

    if group_is_outdated():
        box = layout.box()
        box.label(text="Node group is from an older version.", icon='ERROR')
        box.operator("arantools.brick_damage_rebuild", icon='FILE_REFRESH')


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_OT_BrickDamageAdd,
    ARANTOOLS_OT_BrickDamageReseed,
    ARANTOOLS_OT_BrickDamageToggleOCD,
    ARANTOOLS_OT_BrickDamageRebuild,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
