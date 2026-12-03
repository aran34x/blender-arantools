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
  3. Warps BEFORE the cut — the brick is subdivided, then offset by
     • a global warp: one world-space noise shared by the whole wall, so
       neighbouring bricks bend together, and
     • a per-brick warp: the brick's own noise patch in its local space,
       with a random strength per brick, so every brick gets its own shape.
  A `brick_id` point attribute is written, and the result goes through a
  Bake node so the whole brick stage can be baked (modifier → Bake) and
  stops recomputing while OCD is tweaked.

The cut is a SEPARATE modifier, "OCD Breakage", placed right after Brick
Damage. It is OCD 2.5.0's breakage (`OCD_Plus_2.5.0`) rebuilt node-for-node
by `ocd_breakage.py` — used directly as the modifier's node group, so its
settings are exactly OCD's and nothing wraps it. The N-panel's OCD button
adds / enables it, and turning it off disables it (viewport + render) so it
costs nothing.

Each step (per-brick transform, bevel, global warp, per-brick warp) has a
checkbox in its modifier panel header. The N-panel has matching checkboxes
for what Add puts on (or switches on an existing modifier), plus Reseed and
OCD on-off; every other setting is edited in the modifiers themselves.
"""

import bpy
from bpy.types import Operator

from . import ocd_breakage


GEONODE_NAME = "AranTools_BrickDamage"
MOD_NAME = "Brick Damage"

# Bumped whenever the node tree definition changes, so an outdated group in an
# old .blend can be detected and offered for rebuild.
GEONODE_VERSION = 8

OCD_MOD_NAME = "OCD Breakage"   # the separate OCD modifier
_OCD_SEED = "Noise Seed"        # OCD's seed input, rerolled by Reseed


# ============================================================================
# Interface
# ============================================================================
# (panel, name, socket_type, default, min, max, subtype, description)
# panel "" = top level. A Bool named after its panel is that panel's header
# checkbox (panel toggle) and switches the whole step on / off.
_TOGGLES = ('Per Brick', 'Bevel', 'Global Warp', 'Per Brick Warp')
_INPUTS = [
    ('', 'Seed', 'NodeSocketInt', 0, -10000, 10000, None,
     "Random seed for the per-brick transform, bevel noise and warp"),
    ('', 'World Scale', 'NodeSocketFloat', 1.0, 0.001, 1000.0, None,
     "Multiplies the distances of the per-brick, bevel and warp settings (and divides "
     "their noise scales). Defaults are tuned for a ~20 cm brick. Does not touch the "
     "OCD settings"),
    ('', 'Warp Subdivisions', 'NodeSocketInt', 0, 0, 6, None,
     "Subdivision levels added so the bricks have vertices to bend (used by both warps)"),

    ('Per Brick', 'Per Brick', 'NodeSocketBool', True, None, None, None,
     "Random rotation / scale / offset per brick"),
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

    ('Bevel', 'Bevel', 'NodeSocketBool', True, None, None, None,
     "Bevel every brick with a noise-varied width"),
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

    ('Global Warp', 'Global Warp', 'NodeSocketBool', True, None, None, None,
     "Warp the whole wall with one shared noise"),
    ('Global Warp', 'Warp Strength', 'NodeSocketFloat', 0.004, 0.0, 10.0, 'DISTANCE',
     "How far the wall is warped by ONE world-space noise shared by all bricks, so neighbours bend together. 0 = off"),
    ('Global Warp', 'Warp Scale', 'NodeSocketFloat', 5.0, 0.0, 1000.0, None,
     "Frequency of the warp noise (per metre)"),
    ('Global Warp', 'Warp Detail', 'NodeSocketFloat', 2.0, 0.0, 15.0, None,
     "Octaves of the warp noise"),
    ('Per Brick Warp', 'Per Brick Warp', 'NodeSocketBool', True, None, None, None,
     "Warp each brick with its own noise"),
    ('Per Brick Warp', 'Brick Warp Strength', 'NodeSocketFloat', 0.003, 0.0, 10.0, 'DISTANCE',
     "How far each brick is warped by its OWN noise (each brick gets a different shape). 0 = off"),
    ('Per Brick Warp', 'Brick Warp Scale', 'NodeSocketFloat', 8.0, 0.0, 1000.0, None,
     "Frequency of the per-brick warp noise (per metre)"),
    ('Per Brick Warp', 'Brick Warp Detail', 'NodeSocketFloat', 1.0, 0.0, 15.0, None,
     "Octaves of the per-brick warp noise"),
    ('Per Brick Warp', 'Brick Warp Random', 'NodeSocketFloat', 0.6, 0.0, 1.0, 'FACTOR',
     "Random strength per brick: 0 = every brick warped equally, 1 = anywhere from none to full"),
]

# Old panel names → current, so Rebuild carries settings across renames.
_PANEL_ALIASES = {"Global Noise": "Global Warp"}

# Panels that held OCD's settings when OCD lived inside this modifier
# (v3/v4) → the matching panel of the standalone OCD group ("" = top level).
_OLD_OCD_PANELS = {"Breakage (OCD)": "", "OCD Breakage": "",
                   "OCD · Damage Mask": "Damage Mask",
                   "OCD · Noise - Pos. Rot. Scale": "Noise - Pos. Rot. Scale"}
_OLD_OCD_TOGGLE = "OCD Breakage"


def _build_interface(nt):
    nt.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    panels = {}
    for panel, name, stype, default, mn, mx, subtype, desc in _INPUTS:
        if panel and panel not in panels:
            panels[panel] = nt.interface.new_panel(panel, default_closed=(panel != 'Per Brick'))
        s = nt.interface.new_socket(name, in_out='INPUT', socket_type=stype,
                                    parent=panels.get(panel))
        s.description = desc
        if name == panel:
            try:
                s.is_panel_toggle = True
            except Exception:
                pass
        if subtype:
            try:
                s.subtype = subtype
            except Exception:
                pass
        s.default_value = default
        if mn is not None:
            s.min_value = mn
            s.max_value = mx
    nt.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')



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

    def noise(self, coord, scale, seed_off, detail=0.0, roughness=0.5):
        """Noise at `coord * scale + seed_off`. The seed offset is added AFTER
        scaling (the node's own Scale would multiply it too), so changing the
        scale zooms the pattern around `coord = 0` instead of sliding it to
        a different, unrelated patch."""
        n = self.node('ShaderNodeTexNoise', noise_dimensions='3D')
        self._set(n.inputs['Vector'], self.vmath('ADD', self.vmath('SCALE', coord, scale=scale), seed_off))
        self._set(n.inputs['Scale'], 1.0)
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

    _build_interface(nt)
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
    # "Per Brick" off → the brick stays as it is.
    on_xf = I['Per Brick']
    sw_xf = b.node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(on_xf, sw_xf.inputs['Switch'])
    b.link(brick, sw_xf.inputs['False'])
    b.link(t3.outputs[0], sw_xf.inputs['True'])
    brick_t = sw_xf.outputs[0]
    # brick centre after the transform
    center_t = b.vmath('ADD', center, b.vmath('SCALE', off, scale=on_xf))

    # Per-brick noise space: brick-local position / World Scale, plus a
    # random offset so every brick reads a different patch of every noise
    # below. Local to the brick centre, so a noise Scale change zooms each
    # brick's pattern around its own centre (it stays in place).
    b.at(-2000, -600)
    boff = b.random('FLOAT_VECTOR', (-500, -500, -500), (500, 500, 500), idx, seed, 15)
    pos = b.node('GeometryNodeInputPosition').outputs[0]
    inv_w = b.math('DIVIDE', 1.0, W)

    def local_of(p):
        return b.vmath('SCALE', b.vmath('SUBTRACT', p, center_t), scale=inv_w)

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
        n = b.noise(local_of(p_world), I['Width Noise Scale'],
                    b.vmath('ADD', boff, side_off), detail=1.0)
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

    use_bevel = b.node('FunctionNodeBooleanMath', operation='AND')
    b.link(I['Bevel'], use_bevel.inputs[0])
    b.link(b.compare('GREATER_THAN', I['Bevel Width'], 0.0), use_bevel.inputs[1])
    use_bevel = use_bevel.outputs[0]
    sw_bevel = b.node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(use_bevel, sw_bevel.inputs['Switch'])
    b.link(brick_t, sw_bevel.inputs['False'])
    b.link(bevel.outputs['Mesh'], sw_bevel.inputs['True'])
    src = sw_bevel.outputs[0]           # the brick before the volume step

    # ── 3. Warps BEFORE the cut ──────────────────────────────────────────
    # Subdivide so the low-poly brick has vertices to bend, then add two
    # vector-noise offsets:
    #   • Global warp — ONE noise field in world space shared by the whole
    #     wall, so neighbouring bricks bend together (a wall-wide sag).
    #   • Per-brick warp — each brick reads its own noise patch in its own
    #     local space (relative to its centre), with a random strength per
    #     brick, so every brick gets an individual lumpy shape.
    b.at(-1500, 300)
    subdiv = b.node('GeometryNodeSubdivideMesh')
    b.link(src, subdiv.inputs['Mesh'])
    b.link(I['Warp Subdivisions'], subdiv.inputs['Level'])

    def vnoise(coord, scale, seed_off, detail, amplitude):
        n = b.noise(coord, scale, seed_off, detail=detail)
        v = b.vmath('SUBTRACT', n.outputs['Color'], (0.5, 0.5, 0.5))
        return b.vmath('SCALE', v, scale=b.math('MULTIPLY', amplitude, 2.0))

    # Global: world position (/ World Scale) + one offset per seed, so
    # Reseed moves the field but it stays continuous across bricks.
    gseed = b.random('FLOAT_VECTOR', (-500, -500, -500), (500, 500, 500),
                     b.node('FunctionNodeInputInt').outputs[0], seed, 16)
    g_amp = b.math('MULTIPLY', L('Warp Strength'), I['Global Warp'])
    g_warp = vnoise(b.vmath('SCALE', pos, scale=inv_w), I['Warp Scale'], gseed,
                    I['Warp Detail'], g_amp)

    # Per brick: brick-local position + the brick's own noise patch.
    b_on = b.math('MULTIPLY', L('Brick Warp Strength'), I['Per Brick Warp'])
    b_amp = b.math('MULTIPLY', b_on,
                   b.random('FLOAT', b.math('SUBTRACT', 1.0, I['Brick Warp Random']), 1.0,
                            idx, seed, 17))
    b_warp = vnoise(local_of(pos), I['Brick Warp Scale'], boff, I['Brick Warp Detail'], b_amp)
    warp = b.vmath('ADD', g_warp, b_warp)

    b.at(-1300, 300)
    set_pos = b.node('GeometryNodeSetPosition')
    b.link(subdiv.outputs['Mesh'], set_pos.inputs['Geometry'])
    b.link(warp, set_pos.inputs['Offset'])
    use_warp = b.compare('GREATER_THAN', b.math('ADD', g_amp, b_on), 0.0)
    sw_warp = b.node('GeometryNodeSwitch', input_type='GEOMETRY')
    b.link(use_warp, sw_warp.inputs['Switch'])
    b.link(src, sw_warp.inputs['False'])
    b.link(set_pos.outputs['Geometry'], sw_warp.inputs['True'])

    st_id = b.node('GeometryNodeStoreNamedAttribute', data_type='INT', domain='POINT')
    st_id.inputs['Name'].default_value = 'brick_id'
    b.link(sw_warp.outputs[0], st_id.inputs['Geometry'])
    b.link(idx, st_id.inputs['Value'])
    b.link(st_id.outputs[0], zout.inputs['Generation_0'])

    # ── 4. Bake point ──────────────────────────────────────────────────
    # Pass-through until baked. Baking it (modifier → Bake) freezes the
    # whole brick stage, so tweaking the OCD modifier after it doesn't
    # recompute the bricks.
    b.at(-1000, 600)
    bake = b.node('GeometryNodeBake')
    bake.label = "Bricks"
    # A Bake node made from Python starts with no items — add the geometry one.
    if not len(bake.bake_items):
        bake.bake_items.new('GEOMETRY', "Geometry")
    b.link(zout.outputs['Generation_0'], bake.inputs[0])

    go = b.at(-750, 600).node('NodeGroupOutput')
    b.link(bake.outputs[0], go.inputs['Geometry'])
    return nt


def group_is_outdated():
    """True if the Brick Damage or OCD Breakage group in this file is older
    than the addon's definition."""
    ng = bpy.data.node_groups.get(GEONODE_NAME)
    return (ng is not None and ng.get("arantools_version", 0) != GEONODE_VERSION) \
        or ocd_breakage.is_outdated()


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
    by_name = {}
    for (_, n), v in snap.items():
        by_name.setdefault(n, []).append(v)
    for key, item in _input_sockets(mod.node_group).items():
        # Same panel + name; else an input that moved panel (unique name).
        if key in snap:
            value = snap[key]
        elif len(by_name.get(key[1], ())) == 1:
            value = by_name[key[1]][0]
        else:
            value = getattr(item, "default_value", None)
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


def _find_nodes_modifier(obj, group_name):
    if obj is None:
        return None
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None \
                and m.node_group.name == group_name:
            return m
    return None


def find_modifier(obj):
    """The Brick Damage modifier on `obj`, or None."""
    return _find_nodes_modifier(obj, GEONODE_NAME)


def find_ocd_modifier(obj):
    """The separate OCD Breakage modifier on `obj`, or None."""
    return _find_nodes_modifier(obj, ocd_breakage.ROOT_NAME)


def _ocd_enabled(obj):
    m = find_ocd_modifier(obj)
    return bool(m and m.show_viewport)


# ============================================================================
# Operators
# ============================================================================

def _mods_using(group_name):
    return [m for o in bpy.data.objects for m in o.modifiers
            if m.type == 'NODES' and m.node_group is not None
            and m.node_group.name == group_name]


def _place_after(obj, mod, anchor):
    """Move `mod` so it sits directly after `anchor` in obj's modifier stack."""
    mods = list(obj.modifiers)
    current = mods.index(mod)
    anchor_i = mods.index(anchor)
    # Final index: right after the anchor, accounting for the anchor moving
    # up one slot when `mod` is taken out from above it.
    target = anchor_i if current < anchor_i else anchor_i + 1
    if current == target:
        return
    try:
        obj.modifiers.move(current, target)
    except Exception:
        with bpy.context.temp_override(object=obj, active_object=obj):
            bpy.ops.object.modifier_move_to_index(modifier=mod.name, index=target)


def _ensure_ocd_modifier(obj):
    """Get or create the OCD Breakage modifier, right after Brick Damage."""
    mod = find_ocd_modifier(obj)
    if mod is None:
        ng = ocd_breakage.ensure_group()
        mod = obj.modifiers.new(name=OCD_MOD_NAME, type='NODES')
        mod.node_group = ng
    brick = find_modifier(obj)
    if brick is not None:
        _place_after(obj, mod, brick)
    return mod


def _set_ocd_enabled(mod, state):
    mod.show_viewport = state
    mod.show_render = state


def rebuild_all():
    """Rebuild the OCD + Brick Damage groups, keeping every modifier's values.

    A rebuild gives every input a fresh identifier and modifiers don't
    re-initialise them (they'd read 0), so each modifier's values are saved
    by panel + name and put back afterwards. Brick Damage modifiers from
    before the split (OCD settings inside them) get those OCD settings moved
    onto a new OCD Breakage modifier."""
    bricks = [(m, _snapshot_inputs(m)) for m in _mods_using(GEONODE_NAME)]
    ocds = [(m, _snapshot_inputs(m)) for m in _mods_using(ocd_breakage.ROOT_NAME)]
    ocd_breakage.ensure_group(rebuild=True)
    ng = _ensure_geonode_group(rebuild=True)
    for m, snap in ocds:
        _restore_inputs(m, snap)
    for m, snap in bricks:
        _restore_inputs(m, snap)
        old_toggle = snap.get(("OCD Breakage", _OLD_OCD_TOGGLE))
        moved = {(_OLD_OCD_PANELS[p], n): v for (p, n), v in snap.items()
                 if p in _OLD_OCD_PANELS
                 and not (p == "OCD Breakage" and n == _OLD_OCD_TOGGLE)}
        obj = m.id_data
        if moved and find_ocd_modifier(obj) is None:
            ocd = _ensure_ocd_modifier(obj)
            _restore_inputs(ocd, moved)
            # v2 always ran OCD (no toggle); v3/v4 had a checkbox.
            _set_ocd_enabled(ocd, True if old_toggle is None else bool(old_toggle))
    return ng, len(bricks) + len(ocds)


def _ensure_groups():
    """The Brick Damage group — rebuilt first (settings kept) if outdated."""
    if group_is_outdated():
        ng, _ = rebuild_all()
        return ng
    return _ensure_geonode_group()


def _selected_modifiers(context):
    return [m for m in (find_modifier(o) for o in context.selected_objects) if m]


def _selected_meshes(context):
    return [o for o in context.selected_objects if o.type == 'MESH']


# N-panel checkboxes → the modifier's panel toggles they set on Add.
# (scene property, checkbox label, modifier toggle)
_PARTS = [
    ("arantools_bd_transform", "Transform", "Per Brick"),
    ("arantools_bd_bevel", "Bevel", "Bevel"),
    ("arantools_bd_warp", "Global Warp", "Global Warp"),
    ("arantools_bd_brick_warp", "Brick Warp", "Per Brick Warp"),
]


class ARANTOOLS_OT_BrickDamageAdd(Operator):
    """Add the Brick Damage modifier to every selected mesh with the parts
ticked in the panel (transform, bevel, global / per-brick warp). Objects that
already have it get those parts switched on / off to match"""
    bl_idname = "arantools.brick_damage_add"
    bl_label = "Add Brick Damage"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        ng = _ensure_groups()
        sc = context.scene
        added = updated = 0
        for obj in context.selected_objects:
            if obj.type != 'MESH':
                continue
            mod = find_modifier(obj)
            if mod is None:
                mod = obj.modifiers.new(name=MOD_NAME, type='NODES')
                mod.node_group = ng
                ocd = find_ocd_modifier(obj)
                if ocd is not None:             # keep OCD after the bricks
                    _place_after(obj, ocd, mod)
                added += 1
            else:
                updated += 1
            for prop, _, toggle in _PARTS:
                set_input(mod, toggle, bool(getattr(sc, prop, True)))
        msg = [f"added to {added}" if added else "", f"updated {updated}" if updated else ""]
        self.report({'INFO'}, "Brick Damage " + ", ".join(m for m in msg if m) + " object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageReseed(Operator):
    """New random seeds for every selected object with Brick Damage and/or OCD
Breakage: the per-brick transform / bevel / warp seed and OCD's noise seed"""
    bl_idname = "arantools.brick_damage_reseed"
    bl_label = "Reseed"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(find_modifier(o) or find_ocd_modifier(o) for o in context.selected_objects)

    def execute(self, context):
        import random
        count = 0
        for obj in context.selected_objects:
            mod, ocd = find_modifier(obj), find_ocd_modifier(obj)
            if mod is not None:
                set_input(mod, "Seed", random.randint(0, 9999))
            if ocd is not None:
                set_input(ocd, _OCD_SEED, random.randint(0, 9999))
            count += bool(mod or ocd)
        self.report({'INFO'}, f"Reseeded {count} object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageToggleOCD(Operator):
    """Switch OCD's breakage on or off for every selected mesh, with or without
Brick Damage. It is its own modifier (added the first time, after Brick
Damage if there is one); off disables it in viewport and render, so it
costs nothing"""
    bl_idname = "arantools.brick_damage_toggle_ocd"
    bl_label = "OCD Breakage"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return bool(_selected_meshes(context))

    def execute(self, context):
        if group_is_outdated():
            rebuild_all()
        objs = _selected_meshes(context)
        # Follow the active object's state so a mixed selection lines up.
        active = context.active_object
        lead = active if active in objs else objs[0]
        state = not _ocd_enabled(lead)
        for obj in objs:
            if state:
                _set_ocd_enabled(_ensure_ocd_modifier(obj), True)
            else:
                ocd = find_ocd_modifier(obj)
                if ocd is not None:
                    _set_ocd_enabled(ocd, False)
        self.report({'INFO'}, f"OCD breakage {'on' if state else 'off'} for "
                              f"{len(objs)} object(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BrickDamageRebuild(Operator):
    """Rebuild the Brick Damage and OCD Breakage node groups from the addon's
current definition. Modifiers keep their settings; manual edits inside the
groups are lost"""
    bl_idname = "arantools.brick_damage_rebuild"
    bl_label = "Rebuild Node Groups"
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
    """Add / Reseed / OCD on-off only; every setting lives in the modifiers."""
    sc = context.scene
    grid = layout.grid_flow(row_major=True, columns=2, even_columns=True, align=True)
    for prop, label, _ in _PARTS:
        grid.prop(sc, prop, text=label)

    col = layout.column(align=True)
    col.scale_y = 1.3
    has = any(find_modifier(o) for o in context.selected_objects)
    col.operator("arantools.brick_damage_add", icon='MOD_EXPLODE',
                 text="Update Brick Damage" if has else "Add Brick Damage")
    row = col.row(align=True)
    row.operator("arantools.brick_damage_reseed", icon='FILE_REFRESH')
    row.operator("arantools.brick_damage_toggle_ocd", icon='MOD_EXPLODE',
                 depress=_ocd_enabled(context.active_object))

    if group_is_outdated():
        box = layout.box()
        box.label(text="Node groups are from an older version.", icon='ERROR')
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
    for prop, label, toggle in _PARTS:
        setattr(bpy.types.Scene, prop, bpy.props.BoolProperty(
            name=label, default=True,
            description=f"Add Brick Damage with its '{toggle}' part switched on"))


def unregister():
    for prop, _, _ in _PARTS:
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
