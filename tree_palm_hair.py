"""Palm hair: Geometry Nodes that grow fibre-tuft hair CARDS on a palm trunk,
like Matteo's concept - a dense ring of tufts under the crown (top of the
trunk) and small tufts scattered along the trunk sides.

One node group, AranTools_PalmHair, on its own object ('<Trunk>_Hair'), reading
the Trunk object (RELATIVE). Never touches the trunk. Every tunable is a
modifier input, none capped:
  (code keys below; on the modifier each panel shows Density, Card Length,
   Card Width, ... - see LABELS)
  Crown ring : Crown Density, Ring Top, Ring Band, Crown Length, Crown Width,
               Crown Lift, Crown Droop, Crown Spread
  Scatter    : Scatter Density, Scatter Bottom, Scatter Top, Scatter Length,
               Scatter Width, Scatter Lift, Scatter Droop, Scatter Spread
  Cards      : Crown Card A / B, Scatter Card = real card MESHES (one per
               fibre bundle of the atlas, made by 'Cards from Atlas'); their
               UVs are the atlas, root = top of the UVs. Each tuft is one
               of these meshes bent along its direction, Card Width wide,
               tapering to Card Tip Width. Edit the meshes freely.
  Shared     : Length Random, Seed, Surface Offset, Material
Heights (Ring Top / Band, Scatter Bottom / Top) are fractions of the trunk
height: 0 = lowest trunk point, 1 = trunk top.
Give the hair object the 'Tree Data | Leaves' modifier (data-only mode) to
carry the wind data like the fronds.
"""
import bpy
from bpy.types import Operator

GROUP = "AranTools_PalmHair"
MOD = "Palm Hair"

# defaults sized for the hero palm (trunk ~63 m); atlas rects measured on
# the PalmFiber_Alpha render (2026-12-18)
_INPUTS = (
    # name, type, default, description
    ("Trunk", 'NodeSocketObject', None, "Palm trunk object (its evaluated mesh)"),
    ("Seed", 'NodeSocketInt', 0, "Random seed of the whole hair"),
    ("Material", 'NodeSocketMaterial', None, "Hair-card material (e.g. 'Palm | Cutout fibres')"),
    ("Crown Density", 'NodeSocketFloat', 1.2, "Crown-ring tufts per square unit of trunk surface"),
    ("Ring Top", 'NodeSocketFloat', 0.07, "Top of the crown ring, as a fraction of the trunk height down from its top"),
    ("Ring Band", 'NodeSocketFloat', 0.1, "Height of the crown ring band, fraction of the trunk height"),
    ("Crown Length", 'NodeSocketFloat', 14.0, "Crown tuft length"),
    ("Crown Width", 'NodeSocketFloat', 6.0, "Crown card width at the root"),
    ("Crown Lift", 'NodeSocketFloat', -0.8, "Start direction: + up, - down, 0 = straight out"),
    ("Crown Droop", 'NodeSocketFloat', 0.5, "How much the tuft bends down along its length (x length)"),
    ("Crown Spread", 'NodeSocketFloat', 0.35, "Random sideways turn of each tuft (radians)"),
    ("Scatter Density", 'NodeSocketFloat', 0.012, "Side tufts per square unit of trunk surface"),
    ("Scatter On Seams", 'NodeSocketBool', True, "Side tufts start only on the lines where a bark shell's lip dives into the trunk (the trunk marks its shells with palm_shell / palm_seam); off = anywhere in the band"),
    ("Scatter Seam Width", 'NodeSocketFloat', 0.3, "How close to that line a side tuft may start (distance to the trunk core)"),
    ("Scatter Bottom", 'NodeSocketFloat', 0.12, "Lowest side tuft, fraction of the trunk height"),
    ("Scatter Top", 'NodeSocketFloat', 0.85, "Highest side tuft, fraction of the trunk height"),
    ("Scatter Length", 'NodeSocketFloat', 5.0, "Side tuft length"),
    ("Scatter Width", 'NodeSocketFloat', 3.0, "Side card width at the root"),
    ("Scatter Lift", 'NodeSocketFloat', 0.0, "Side tuft start direction: + up, - down"),
    ("Scatter Droop", 'NodeSocketFloat', 0.6, "Side tuft bend down along its length (x length)"),
    ("Scatter Spread", 'NodeSocketFloat', 0.6, "Random sideways turn of each side tuft (radians)"),
    ("Crown Length Bottom", 'NodeSocketFloat', 1.0, "Card length at the bottom of the ring, x Card Length (1 = same as the top)"),
    ("Crown Width Bottom", 'NodeSocketFloat', 1.0, "Card width at the bottom of the ring, x Card Width"),
    ("Crown Shrink Curve", 'NodeSocketFloat', 1.0, "How the size goes from top to bottom: 1 = even, >1 = stays big longer, <1 = shrinks early"),
    ("Crown Droop Start", 'NodeSocketFloat', 0.0, "Where along the card the droop begins: 0 = at the root, 0.5 = halfway"),
    ("Crown Droop Shape", 'NodeSocketFloat', 2.0, "Droop curve: 1 = straight slope, 2 = soft arc, higher = drops late and hard"),
    ("Crown Roll Random", 'NodeSocketFloat', 0.0, "Random roll of each card around its own direction (radians)"),
    ("Crown Tilt Random", 'NodeSocketFloat', 0.0, "Random up / down tilt of each card"),
    ("Scatter Length Bottom", 'NodeSocketFloat', 0.4, "Card length at the bottom of the trunk band, x Card Length"),
    ("Scatter Width Bottom", 'NodeSocketFloat', 0.5, "Card width at the bottom of the trunk band, x Card Width"),
    ("Scatter Shrink Curve", 'NodeSocketFloat', 1.0, "How the size goes from top to bottom: 1 = even, >1 = stays big longer, <1 = shrinks early"),
    ("Scatter Droop Start", 'NodeSocketFloat', 0.0, "Where along the card the droop begins: 0 = at the root, 0.5 = halfway"),
    ("Scatter Droop Shape", 'NodeSocketFloat', 2.0, "Droop curve: 1 = straight slope, 2 = soft arc, higher = drops late and hard"),
    ("Scatter Roll Random", 'NodeSocketFloat', 0.8, "Random roll of each card around its own direction (radians)"),
    ("Scatter Tilt Random", 'NodeSocketFloat', 0.4, "Random up / down tilt of each card"),
    ("Length Random", 'NodeSocketFloat', 0.3, "Random length variation (+-, fraction)"),
    ("Tip Width", 'NodeSocketFloat', 0.6, "Card width at the tip, x root width"),
    ("Surface Offset", 'NodeSocketFloat', 0.05, "Roots pushed out of the trunk surface"),
    ("Crown Card A", 'NodeSocketObject', None, "Card mesh of the crown ring (picked at random with B); its UVs = its part of the atlas, root = the top of its UVs"),
    ("Crown Card B", 'NodeSocketObject', None, "Second crown-ring card mesh"),
    ("Scatter Card", 'NodeSocketObject', None, "Card mesh of the trunk-side tufts"),
)


# modifier panels, in the order they read: the everyday knobs first
# (density, size, width), the shape knobs next, atlas UVs last and closed
PANELS = (
    ("Hair", False, ("Trunk", "Material", "Seed")),
    ("Crown Ring", False, ("Crown Density", "Crown Length", "Crown Width",
                           "Crown Length Bottom", "Crown Width Bottom", "Crown Shrink Curve",
                           "Ring Top", "Ring Band",
                           "Crown Lift", "Crown Spread", "Crown Roll Random", "Crown Tilt Random",
                           "Crown Droop", "Crown Droop Start", "Crown Droop Shape")),
    ("Trunk Scatter", False, ("Scatter Density", "Scatter On Seams", "Scatter Seam Width", "Scatter Length", "Scatter Width",
                              "Scatter Length Bottom", "Scatter Width Bottom",
                              "Scatter Shrink Curve", "Scatter Bottom", "Scatter Top",
                              "Scatter Lift", "Scatter Spread", "Scatter Roll Random",
                              "Scatter Tilt Random",
                              "Scatter Droop", "Scatter Droop Start", "Scatter Droop Shape")),
    ("Cards", False, ("Crown Card A", "Crown Card B", "Scatter Card",
                      "Tip Width", "Length Random", "Surface Offset")),
)


# key (used by the code) -> name shown on the modifier, inside its panel
LABELS = {
    "Crown Density": "Density", "Crown Length": "Card Length", "Crown Width": "Card Width",
    "Crown Lift": "Lift", "Crown Droop": "Droop", "Crown Spread": "Spread",
    "Scatter Density": "Density", "Scatter Length": "Card Length", "Scatter Width": "Card Width",
    "Scatter Bottom": "Bottom", "Scatter Top": "Top",
    "Scatter On Seams": "Start on Bark Lines", "Scatter Seam Width": "Line Width",
    "Scatter Lift": "Lift", "Scatter Droop": "Droop", "Scatter Spread": "Spread",
    "Tip Width": "Card Tip Width",
    "Crown Length Bottom": "Length at Bottom", "Crown Width Bottom": "Width at Bottom",
    "Crown Shrink Curve": "Shrink Curve", "Crown Droop Start": "Droop Start",
    "Crown Droop Shape": "Droop Shape", "Crown Roll Random": "Roll Random",
    "Crown Tilt Random": "Tilt Random",
    "Scatter Length Bottom": "Length at Bottom", "Scatter Width Bottom": "Width at Bottom",
    "Scatter Shrink Curve": "Shrink Curve", "Scatter Droop Start": "Droop Start",
    "Scatter Droop Shape": "Droop Shape", "Scatter Roll Random": "Roll Random",
    "Scatter Tilt Random": "Tilt Random",
}


def socket_keys(ng):
    """{key: interface socket} - names on the modifier can repeat across
    panels ('Card Width'), so the code finds sockets by key, stored once
    per group as key -> identifier."""
    itf = ng.interface
    by_id = {it.identifier: it for it in itf.items_tree
             if getattr(it, "item_type", "") == 'SOCKET' and it.in_out == 'INPUT'}
    stored = dict(ng.get("arantools_keys", {}))
    for it in by_id.values():                 # sockets still named by their key
        if (it.name in {k for k, *_ in _INPUTS} or it.name in OBSOLETE) and it.name not in stored:
            stored[it.name] = it.identifier
    stored = {k: v for k, v in stored.items() if v in by_id}
    ng["arantools_keys"] = stored
    return {k: by_id[v] for k, v in stored.items()}


OBSOLETE = ("Show Curves", "Card Segments", "Crown UV A Min", "Crown UV A Max",
            "Crown UV B Min", "Crown UV B Max", "Scatter UV Min", "Scatter UV Max")


def _organize(ng):
    """Sockets into PANELS (existing groups too: values are kept)."""
    itf = ng.interface
    items = socket_keys(ng)
    panels = {it.name: it for it in itf.items_tree if getattr(it, "item_type", "") == 'PANEL'}
    for name, closed, socks in PANELS:
        pn = panels.get(name) or itf.new_panel(name, default_closed=closed)
        itf.move(pn, len(itf.items_tree))          # to the end, in PANELS order
        for i, sn in enumerate(socks):
            if sn in items:
                itf.move_to_parent(items[sn], pn, i)
    for k, it in socket_keys(ng).items():
        it.name = LABELS.get(k, k)


def ensure_group(rebuild=False):
    ng = bpy.data.node_groups.get(GROUP)
    if ng is not None and not rebuild:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(GROUP, 'GeometryNodeTree')
    else:
        ng.nodes.clear()          # keep the interface: modifier values survive a rebuild
    itf = ng.interface
    have = {(it.name, it.in_out) for it in itf.items_tree if hasattr(it, "in_out")}
    have |= {(k, 'INPUT') for k in socket_keys(ng)}
    if ("Geometry", 'INPUT') not in have:
        itf.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    added = []
    for name, typ, dflt, desc in _INPUTS:
        if (name, 'INPUT') in have:
            continue
        added.append(name)
        s = itf.new_socket(name, in_out='INPUT', socket_type=typ)
        s.description = desc
        if dflt is not None:
            s.default_value = dflt
    if ("Geometry", 'OUTPUT') not in have:
        itf.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    # inputs of older versions (cards are real meshes now)
    keyed = socket_keys(ng)
    for k in OBSOLETE:
        if k in keyed:
            itf.remove(keyed[k])
    for it in [it for it in itf.items_tree if getattr(it, "item_type", "") == 'PANEL'
               and it.name not in {p[0] for p in PANELS} and not it.interface_items]:
        itf.remove(it)
    _organize(ng)
    keys = {k: it.identifier for k, it in socket_keys(ng).items()}

    nt = ng

    def mk(typ, x, y, **kw):
        n = nt.nodes.new(typ)
        n.location = (x, y)
        for k, v in kw.items():
            setattr(n, k, v)
        return n

    def L(a, ao, b, bi):
        nt.links.new(a.outputs[ao], b.inputs[bi])

    def math(op, a, b=None, x=0, y=0):
        n = mk('ShaderNodeMath', x, y, operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                nt.links.new(v, n.inputs[i])
        return n.outputs[0]

    def vmath(op, a, b=None, x=0, y=0, scale=None):
        n = mk('ShaderNodeVectorMath', x, y, operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, tuple):
                n.inputs[i].default_value = v
            else:
                nt.links.new(v, n.inputs[i])
        if scale is not None:
            if isinstance(scale, (int, float)):
                n.inputs['Scale'].default_value = scale
            else:
                nt.links.new(scale, n.inputs['Scale'])
        return n.outputs['Value'] if op in ('DOT_PRODUCT', 'LENGTH', 'DISTANCE') else n.outputs['Vector']

    gi = mk('NodeGroupInput', -3000, 0)
    G = {k: next(o for o in gi.outputs if o.identifier == i) for k, i in keys.items()}
    go = mk('NodeGroupOutput', 3200, 0)

    # ── trunk + height fraction ──────────────────────────────────────
    oi = mk('GeometryNodeObjectInfo', -2800, 600, transform_space='RELATIVE')
    nt.links.new(G['Trunk'], oi.inputs['Object'])
    pos = mk('GeometryNodeInputPosition', -2800, 300)
    sep = mk('ShaderNodeSeparateXYZ', -2600, 300)
    L(pos, 'Position', sep, 'Vector')
    stat = mk('GeometryNodeAttributeStatistic', -2400, 500, data_type='FLOAT', domain='POINT')
    L(oi, 'Geometry', stat, 'Geometry')
    L(sep, 'Z', stat, 'Attribute')
    hspan = math('SUBTRACT', stat.outputs['Max'], stat.outputs['Min'], -2200, 450)
    h = math('DIVIDE', math('SUBTRACT', sep.outputs['Z'], stat.outputs['Min'], -2200, 300), hspan, -2000, 300)

    def band(lo, hi, x, y):
        a = mk('FunctionNodeCompare', x, y, data_type='FLOAT', operation='GREATER_EQUAL')
        nt.links.new(h, a.inputs[0]); nt.links.new(lo, a.inputs[1])
        b = mk('FunctionNodeCompare', x, y - 150, data_type='FLOAT', operation='LESS_EQUAL')
        nt.links.new(h, b.inputs[0]); nt.links.new(hi, b.inputs[1])
        c = mk('FunctionNodeBooleanMath', x + 200, y, operation='AND')
        L(a, 'Result', c, 0); L(b, 'Result', c, 1)
        return c.outputs[0]

    ring_hi = math('SUBTRACT', 1.0, G['Ring Top'], -2200, 100)
    ring_lo = math('SUBTRACT', ring_hi, G['Ring Band'], -2000, 100)
    sel_crown = band(ring_lo, ring_hi, -1800, 100)
    sel_scat = band(G['Scatter Bottom'], G['Scatter Top'], -1800, -300)
    def on_bark_lines(points, y):
        """Keep the side tufts that sit where a bark shell's lip dives back
        into the trunk core: the lines where the trunk's shells cross it.
        The trunk's shells store palm_shell = 1 and palm_seam = band phase
        (lip at every 4); the core has neither."""
        def nattr(nm, x, yy):
            a_ = mk('GeometryNodeInputNamedAttribute', x, yy, data_type='FLOAT')
            a_.inputs['Name'].default_value = nm
            return a_
        shell, seam = nattr('palm_shell', -1500, y - 1500), nattr('palm_seam', -1500, y - 1650)
        core = mk('GeometryNodeSeparateGeometry', -1300, y - 1400, domain='POINT')
        L(oi, 'Geometry', core, 'Geometry')
        nt.links.new(math('LESS_THAN', shell.outputs['Attribute'], 0.5, -1450, y - 1350), core.inputs['Selection'])
        prox = mk('GeometryNodeProximity', -1100, y - 1400, target_element='FACES')
        L(core, 'Selection', prox, 'Geometry')
        near = math('LESS_THAN', prox.outputs['Distance'], G['Scatter Seam Width'], -950, y - 1400)
        lip = math('GREATER_THAN', math('FLOORED_MODULO', seam.outputs['Attribute'], 4.0, -1300, y - 1650),
                   2.999, -1150, y - 1650)
        is_shell = math('GREATER_THAN', shell.outputs['Attribute'], 0.5, -1300, y - 1550)
        keep = math('MULTIPLY', math('MULTIPLY', near, lip, -800, y - 1500), is_shell, -650, y - 1500)
        use = mk('FunctionNodeBooleanMath', -800, y - 1300, operation='AND')
        nt.links.new(G['Scatter On Seams'], use.inputs[0])
        L(shell, 'Exists', use, 1)
        drop = mk('FunctionNodeBooleanMath', -500, y - 1400, operation='AND')
        L(use, 'Boolean', drop, 0)
        nt.links.new(math('LESS_THAN', keep, 0.5, -500, y - 1550), drop.inputs[1])
        dg_ = mk('GeometryNodeDeleteGeometry', -350, y - 1300, domain='POINT')
        nt.links.new(points, dg_.inputs['Geometry'])
        L(drop, 'Boolean', dg_, 'Selection')
        return dg_.outputs['Geometry']
    bands = {"Crown": (ring_lo, ring_hi), "Scatter": (G['Scatter Bottom'], G['Scatter Top'])}

    # ── one family of tufts → points carrying hair_* attributes ─────
    def family(sel, density, seed_add, length, width, lift, droop, spread, kind, y, pre):
        # where on its band the tuft grows: 0 = bottom, 1 = top -> size
        lo, hi = bands[pre]
        bpos = math('DIVIDE', math('SUBTRACT', h, lo, -1700, y + 400),
                    math('SUBTRACT', hi, lo, -1700, y + 300), -1550, y + 350)
        bpos.node.use_clamp = True
        bcur = math('POWER', bpos, G[pre + ' Shrink Curve'], -1400, y + 350)

        def lerp1(bottom, x, yy):          # bottom -> 1 along the band
            m_ = math('MULTIPLY_ADD', bcur, math('SUBTRACT', 1.0, bottom, x - 150, yy), x, yy)
            nt.links.new(bottom, m_.node.inputs[2])
            return m_
        length = math('MULTIPLY', length, lerp1(G[pre + ' Length Bottom'], -1250, y + 450), -1100, y + 450)
        width = math('MULTIPLY', width, lerp1(G[pre + ' Width Bottom'], -1250, y + 550), -1100, y + 550)
        rt = mk('FunctionNodeRandomValue', -1500, y - 1000, data_type='FLOAT')
        rt.inputs['Min'].default_value = -1.0
        rt.inputs['Max'].default_value = 1.0
        nt.links.new(math('ADD', G['Seed'], float(seed_add + 53), -1650, y - 1050), rt.inputs['Seed'])
        lift = math('MULTIPLY_ADD', rt.outputs['Value'], G[pre + ' Tilt Random'], -1350, y - 1000)
        nt.links.new(G[pre + ' Lift'], lift.node.inputs[2])
        rr = mk('FunctionNodeRandomValue', -1500, y - 1200, data_type='FLOAT')
        rr.inputs['Min'].default_value = -1.0
        rr.inputs['Max'].default_value = 1.0
        nt.links.new(math('ADD', G['Seed'], float(seed_add + 71), -1650, y - 1250), rr.inputs['Seed'])
        roll = math('MULTIPLY', rr.outputs['Value'], G[pre + ' Roll Random'], -1350, y - 1200)
        dist = mk('GeometryNodeDistributePointsOnFaces', -1500, y, distribute_method='RANDOM')
        L(oi, 'Geometry', dist, 'Mesh')
        nt.links.new(sel, dist.inputs['Selection'])
        nt.links.new(density, dist.inputs['Density'])
        seed = math('ADD', G['Seed'], float(seed_add), -1700, y - 200)
        nt.links.new(seed, dist.inputs['Seed'])
        nrm = dist.outputs['Normal']
        # outward, horizontal + lift, then a random sideways turn
        flat = vmath('MULTIPLY', nrm, (1.0, 1.0, 0.0), -1300, y - 200)
        flat = vmath('NORMALIZE', flat, None, -1150, y - 200)
        liftv = mk('ShaderNodeCombineXYZ', -1300, y - 350)
        nt.links.new(lift, liftv.inputs['Z'])
        d0 = vmath('NORMALIZE', vmath('ADD', flat, liftv.outputs[0], -1000, y - 250), None, -850, y - 250)
        rs = mk('FunctionNodeRandomValue', -1000, y - 450, data_type='FLOAT')
        rs.inputs['Min'].default_value = -1.0
        rs.inputs['Max'].default_value = 1.0
        nt.links.new(math('ADD', G['Seed'], float(seed_add + 11), -1150, y - 500), rs.inputs['Seed'])
        rot = mk('ShaderNodeVectorRotate', -700, y - 250, rotation_type='Z_AXIS')
        nt.links.new(d0, rot.inputs['Vector'])
        nt.links.new(math('MULTIPLY', rs.outputs['Value'], spread, -850, y - 450), rot.inputs['Angle'])
        hdir = rot.outputs['Vector']
        # length with random variation
        rl = mk('FunctionNodeRandomValue', -1000, y - 650, data_type='FLOAT')
        rl.inputs['Min'].default_value = -1.0
        rl.inputs['Max'].default_value = 1.0
        nt.links.new(math('ADD', G['Seed'], float(seed_add + 23), -1150, y - 700), rl.inputs['Seed'])
        lf = math('MULTIPLY_ADD', rl.outputs['Value'], G['Length Random'], -850, y - 650)
        lf.node.inputs[2].default_value = 1.0
        hlen = math('MULTIPLY', length, lf, -700, y - 650)
        # atlas pick: crown = A/B at random, scatter = 2
        if kind is None:
            rk = mk('FunctionNodeRandomValue', -1000, y - 850, data_type='FLOAT')
            rk.inputs['Min'].default_value = 0.0
            rk.inputs['Max'].default_value = 1.999
            nt.links.new(math('ADD', G['Seed'], float(seed_add + 37), -1150, y - 900), rk.inputs['Seed'])
            kind_sock = math('FLOOR', rk.outputs['Value'], None, -850, y - 850)
        else:
            kind_sock = kind
        # root pushed out of the surface
        root = vmath('ADD', mk('GeometryNodeInputPosition', -900, y + 150).outputs[0],
                     vmath('SCALE', nrm, None, -700, y + 100, scale=G['Surface Offset']), -500, y + 150)
        cur = dist.outputs['Points']
        if pre == "Scatter":
            cur = on_bark_lines(cur, y)
        x = -400
        for nm, dt, val in (('hair_root', 'FLOAT_VECTOR', root), ('hair_dir', 'FLOAT_VECTOR', hdir),
                            ('hair_len', 'FLOAT', hlen), ('hair_w', 'FLOAT', width),
                            ('hair_droop', 'FLOAT', droop), ('hair_kind', 'INT', kind_sock),
                            ('hair_roll', 'FLOAT', roll),
                            ('hair_dstart', 'FLOAT', G[pre + ' Droop Start']),
                            ('hair_dshape', 'FLOAT', G[pre + ' Droop Shape'])):
            s = mk('GeometryNodeStoreNamedAttribute', x, y, data_type=dt, domain='POINT')
            s.inputs['Name'].default_value = nm
            nt.links.new(cur, s.inputs['Geometry'])
            if isinstance(val, int):
                s.inputs['Value'].default_value = val
            else:
                nt.links.new(val, s.inputs['Value'])
            cur, x = s.outputs['Geometry'], x + 180
        return cur

    pts_c = family(sel_crown, G['Crown Density'], 0, G['Crown Length'], G['Crown Width'],
                   G['Crown Lift'], G['Crown Droop'], G['Crown Spread'], None, 800, "Crown")
    pts_s = family(sel_scat, G['Scatter Density'], 101, G['Scatter Length'], G['Scatter Width'],
                   G['Scatter Lift'], G['Scatter Droop'], G['Scatter Spread'], 2, -900, "Scatter")
    join = mk('GeometryNodeJoinGeometry', 800, 0)
    nt.links.new(pts_s, join.inputs[0])
    nt.links.new(pts_c, join.inputs[0])

    # ── one real card mesh per point, bent along its tuft ──────────
    # the card meshes (Crown Card A / B, Scatter Card) carry the shape and
    # the UVs; hair_kind picks the card. Along the card t = 0 at the top of
    # its UVs (root) -> 1 at the bottom (tip); across s = -0.5 .. 0.5.
    cards = []
    for i, key in enumerate(("Crown Card A", "Crown Card B", "Scatter Card")):
        ci = mk('GeometryNodeObjectInfo', 600, 900 - i * 250, transform_space='ORIGINAL')
        nt.links.new(G[key], ci.inputs['Object'])
        cards.append(ci)
    g2i = mk('GeometryNodeGeometryToInstance', 850, 700)
    for ci in reversed(cards):                # multi-input: last link = index 0
        L(ci, 'Geometry', g2i, 'Geometry')
    iop = mk('GeometryNodeInstanceOnPoints', 1000, 0)
    L(join, 'Geometry', iop, 'Points')
    L(g2i, 'Instances', iop, 'Instance')
    iop.inputs['Pick Instance'].default_value = True

    def attr(nm, dt, x, y):
        a = mk('GeometryNodeInputNamedAttribute', x, y, data_type=dt)
        a.inputs['Name'].default_value = nm
        return a.outputs['Attribute']
    nt.links.new(attr('hair_kind', 'INT', 850, -150), iop.inputs['Instance Index'])
    real = mk('GeometryNodeRealizeInstances', 1200, 0)
    L(iop, 'Instances', real, 'Geometry')

    # UV bounds of each card -> of this vertex's card (by hair_kind)
    def bound(out, x, y):
        sw = mk('GeometryNodeIndexSwitch', x, y, data_type='VECTOR')
        while len(sw.index_switch_items) < 3:
            sw.index_switch_items.new()
        nt.links.new(attr('hair_kind', 'INT', x - 200, y + 100), sw.inputs['Index'])
        for i, ci in enumerate(cards):
            st = mk('GeometryNodeAttributeStatistic', x - 400, y - i * 180,
                    data_type='FLOAT_VECTOR', domain='CORNER')
            L(ci, 'Geometry', st, 'Geometry')
            nt.links.new(attr('UVMap', 'FLOAT_VECTOR', x - 600, y - i * 180), st.inputs['Attribute'])
            nt.links.new(st.outputs[out], sw.inputs[i + 1])
        sep = mk('ShaderNodeSeparateXYZ', x + 200, y)
        nt.links.new(sw.outputs[0], sep.inputs[0])
        return sep
    bmin = bound('Min', 1400, -1300)
    bmax = bound('Max', 1400, -1900)
    uv = mk('ShaderNodeSeparateXYZ', 1600, -700)
    nt.links.new(attr('UVMap', 'FLOAT_VECTOR', 1400, -700), uv.inputs[0])
    t = math('DIVIDE', math('SUBTRACT', bmax.outputs['Y'], uv.outputs['Y'], 1800, -800),
             math('SUBTRACT', bmax.outputs['Y'], bmin.outputs['Y'], 1800, -950), 2000, -850)
    uc = math('MULTIPLY', math('ADD', bmin.outputs['X'], bmax.outputs['X'], 1800, -1100), 0.5, 1950, -1100)
    sx = math('DIVIDE', math('SUBTRACT', uv.outputs['X'], uc, 2100, -1050),
              math('SUBTRACT', bmax.outputs['X'], bmin.outputs['X'], 2100, -1200), 2300, -1100)

    hl = attr('hair_len', 'FLOAT', 1800, -450)
    hdir = attr('hair_dir', 'FLOAT_VECTOR', 1800, -600)
    along = vmath('SCALE', hdir, None, 2200, -500, scale=math('MULTIPLY', hl, t, 2100, -350))
    ds = attr('hair_dstart', 'FLOAT', 1600, -100)
    dt_ = math('DIVIDE', math('MAXIMUM', math('SUBTRACT', t, ds, 1700, 0), 0.0, 1850, 0),
               math('MAXIMUM', math('SUBTRACT', 1.0, ds, 1700, 100), 0.0001, 1850, 100), 2000, 50)
    dcurve = math('POWER', dt_, attr('hair_dshape', 'FLOAT', 1900, 200), 2100, 100)
    drop = math('MULTIPLY', math('MULTIPLY', attr('hair_droop', 'FLOAT', 1800, -250), hl, 2000, -250),
                dcurve, 2200, -200)
    dropv = mk('ShaderNodeCombineXYZ', 2400, -200)
    nt.links.new(math('MULTIPLY', drop, -1.0, 2300, -150), dropv.inputs['Z'])
    # across: sideways around the trunk, card width tapering to Tip Width
    side0 = vmath('NORMALIZE', vmath('CROSS_PRODUCT', (0.0, 0.0, 1.0), hdir, 2200, -1300), None, 2300, -1300)
    rot_ = mk('ShaderNodeVectorRotate', 2400, -1300, rotation_type='AXIS_ANGLE')
    nt.links.new(side0, rot_.inputs['Vector'])
    nt.links.new(hdir, rot_.inputs['Axis'])
    nt.links.new(attr('hair_roll', 'FLOAT', 2200, -1450), rot_.inputs['Angle'])
    side = rot_.outputs['Vector']
    taper = math('MULTIPLY_ADD', t, math('SUBTRACT', G['Tip Width'], 1.0, 2200, -1500), 2400, -1500)
    taper.node.inputs[2].default_value = 1.0
    wide = math('MULTIPLY', math('MULTIPLY', sx, attr('hair_w', 'FLOAT', 2300, -1650), 2500, -1600),
                taper, 2650, -1500)
    across = vmath('SCALE', side, None, 2700, -1300, scale=wide)
    newp = vmath('ADD', vmath('ADD', vmath('ADD', attr('hair_root', 'FLOAT_VECTOR', 2400, -50), along,
                                           2600, -400), dropv.outputs[0], 2750, -350),
                 across, 2900, -600)
    setp = mk('GeometryNodeSetPosition', 2600, 0)
    L(real, 'Geometry', setp, 'Geometry')
    nt.links.new(newp, setp.inputs['Position'])
    s_t = mk('GeometryNodeStoreNamedAttribute', 2800, 0, data_type='FLOAT', domain='POINT')
    s_t.inputs['Name'].default_value = 'hair_t'
    L(setp, 'Geometry', s_t, 'Geometry')
    nt.links.new(t, s_t.inputs['Value'])
    smat = mk('GeometryNodeSetMaterial', 3000, 0)
    L(s_t, 'Geometry', smat, 'Geometry')
    nt.links.new(G['Material'], smat.inputs['Material'])
    L(smat, 'Geometry', go, 'Geometry')
    if added:
        for o in bpy.data.objects:
            for md in o.modifiers:
                if md.type == 'NODES' and md.node_group == ng:
                    reset_inputs(md, only_new=True, new_names=added)
    return ng


def _set_input(mod, name, value):
    """name = the socket's key (see LABELS)."""
    keyed = socket_keys(mod.node_group)
    for it in ([keyed[name]] if name in keyed else mod.node_group.interface.items_tree):
        if getattr(it, "in_out", "") == "INPUT" and (name in keyed or it.name == name):
            ins = getattr(mod, "properties", None)
            if ins is not None and hasattr(ins, "inputs"):
                getattr(ins.inputs, it.identifier).value = value
            else:
                mod[it.identifier] = value
            return


def reset_inputs(mod, only_new=False, new_names=()):
    """Write the group defaults into the modifier (Blender 5.x leaves 0 in
    sockets added to an existing modifier)."""
    for name, typ, dflt, _ in _INPUTS:
        if dflt is None or (only_new and name not in new_names):
            continue
        _set_input(mod, name, dflt)


def _get_trunk(mod):
    for it in mod.node_group.interface.items_tree:
        if getattr(it, "in_out", "") == "INPUT" and it.name == "Trunk":
            ins = getattr(mod, "properties", None)
            if ins is not None and hasattr(ins, "inputs"):
                return getattr(ins.inputs, it.identifier).value
            return mod.get(it.identifier)
    return None


def add_palm_hair(trunk, material=None):
    """Create / refresh '<Trunk>_Hair' growing the hair on trunk."""
    name = f"{trunk.name}_Hair"
    obj = next((o for o in bpy.data.objects
                for m in o.modifiers if m.type == 'NODES' and m.node_group
                and m.node_group.name == GROUP and _get_trunk(m) == trunk), None)
    if obj is None:
        obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        (trunk.users_collection[0] if trunk.users_collection
         else bpy.context.scene.collection).objects.link(obj)
    obj.matrix_world = trunk.matrix_world.copy()
    ng = ensure_group()
    _organize(ng)
    mod = next((m for m in obj.modifiers if m.type == 'NODES' and m.node_group == ng), None)
    if mod is None:
        mod = obj.modifiers.new(MOD, 'NODES')
        mod.node_group = ng
        reset_inputs(mod)
        while obj.modifiers[0] != mod:
            obj.modifiers.move(list(obj.modifiers).index(mod), 0)
    _set_input(mod, "Trunk", trunk)
    if material is not None:
        _set_input(mod, "Material", material)
        if material.name not in [s.material.name for s in obj.material_slots if s.material]:
            obj.data.materials.append(material)
    return obj


CARD_KEYS = ("Crown Card A", "Crown Card B", "Scatter Card")
CARD_COLL = "Palm | Hair Cards"


def find_bundles(image, cell=16, grow=3):
    """Bundles in a hair-card atlas = connected areas of its alpha (an
    alpha-only image counts its grey). [(umin, umax, vmin, vmax, area)] in
    UV space, largest first."""
    import numpy as np
    w, h = image.size
    px = np.empty(w * h * 4, np.float32)
    image.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)
    a = px[..., 3] if px[..., 3].min() < 0.99 else px[..., 0]
    cov = a > 0.5                                   # row 0 = v 0
    nh, nw = h // cell, w // cell
    s = cov[:nh * cell, :nw * cell].reshape(nh, cell, nw, cell).any((1, 3))
    for _ in range(grow):
        s = s | np.roll(s, 1, 0) | np.roll(s, -1, 0) | np.roll(s, 1, 1) | np.roll(s, -1, 1)
    lab = np.zeros(s.shape, np.int32)
    out = []
    for y0, x0 in zip(*np.nonzero(s)):
        if lab[y0, x0]:
            continue
        k = len(out) + 1
        lab[y0, x0] = k
        st, cells = [(y0, x0)], []
        while st:
            cy, cx = st.pop()
            cells.append((cy, cx))
            for yy, xx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= yy < nh and 0 <= xx < nw and s[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = k
                    st.append((yy, xx))
        ys = np.array([c[0] for c in cells]); xs = np.array([c[1] for c in cells])
        sub = cov[ys.min() * cell:(ys.max() + 1) * cell, xs.min() * cell:(xs.max() + 1) * cell]
        yy, xx = np.nonzero(sub)
        if len(yy) < 50:
            out.append(None)
            continue
        y_0, x_0 = ys.min() * cell, xs.min() * cell
        out.append(((x_0 + xx.min()) / w, (x_0 + xx.max() + 1) / w,
                    (y_0 + yy.min()) / h, (y_0 + yy.max() + 1) / h, len(yy)))
    return sorted([o for o in out if o], key=lambda o: -o[4]), cov


def card_mesh(name, rect, cov, size, rows=10, pad=0.01):
    """A strip mesh hugging the fibres of one bundle: rows across from the
    root (top of the UVs) to the tip, each row as wide as the fibres there.
    UVs = the atlas; root at the origin, the card hangs down -Y."""
    import numpy as np
    umin, umax, vmin, vmax, _ = rect
    h, w = cov.shape
    verts, uvs = [], []
    for r in range(rows + 1):
        v = vmax - (vmax - vmin) * r / rows
        band = cov[max(int((v - (vmax - vmin) / rows) * h), 0):min(int((v + (vmax - vmin) / rows) * h) + 1, h),
                   int(umin * w):int(umax * w)]
        xs = np.nonzero(band.any(0))[0]
        lo, hi = ((umin + xs.min() / w, umin + (xs.max() + 1) / w) if len(xs) else (umin, umax))
        lo, hi = max(lo - pad, umin), min(hi + pad, umax)
        for u in (lo, hi):
            uvs.append((u, v))
            verts.append(((u - (umin + umax) / 2) * size, (v - vmax) * size, 0.0))
    faces = [(2 * r, 2 * r + 1, 2 * r + 3, 2 * r + 2) for r in range(rows)]
    me = bpy.data.meshes.get(name) or bpy.data.meshes.new(name)
    me.clear_geometry()
    me.from_pydata(verts, [], faces)
    uvl = me.uv_layers.get("UVMap") or me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li in poly.loop_indices:
            uvl.data[li].uv = uvs[me.loops[li].vertex_index]
    me.update()
    return me


def cards_from_atlas(mod, image, rows=10, size=20.0):
    """Card meshes for the hair modifier from the atlas image: the two
    largest bundles = crown ring (A = the upper one), the next = trunk
    tufts. Reuses / updates the card objects already set on the modifier."""
    trunk = _get_trunk(mod)
    bundles, cov = find_bundles(image)
    if len(bundles) < 2:
        return []
    crown = sorted(bundles[:2], key=lambda b: -b[3])
    picks = [crown[0], crown[1], bundles[2] if len(bundles) > 2 else crown[1]]
    keyed = socket_keys(mod.node_group)
    mat = getattr(mod.properties.inputs, keyed["Material"].identifier).value \
        if hasattr(mod, "properties") else None
    parent = (trunk.users_collection[0] if trunk and trunk.users_collection
              else bpy.context.scene.collection)
    coll = next((c for c in parent.children if c.name.startswith(CARD_COLL)), None)
    if coll is None:
        coll = bpy.data.collections.new(CARD_COLL)
        parent.children.link(coll)
    base = (trunk.matrix_world.translation if trunk else bpy.context.scene.cursor.location).copy()
    objs = []
    for i, (key, rect) in enumerate(zip(CARD_KEYS, picks)):
        cur = getattr(mod.properties.inputs, keyed[key].identifier).value
        name = cur.name if cur else f"{trunk.name if trunk else 'Palm'}_HairCard_{key.replace(' ', '')}"
        me = card_mesh(name, rect, cov, size, rows)
        o = cur or bpy.data.objects.get(name) or bpy.data.objects.new(name, me)
        o.data = me
        if not o.users_collection:
            coll.objects.link(o)
            o.location = base + __import__("mathutils").Vector((-(size * 1.2) * (i + 1), -60.0, 0.0))
            o.rotation_euler = (1.5708, 0.0, 0.0)          # stand up: the card hangs down
        if mat is not None and mat.name not in [m.name for m in me.materials if m]:
            me.materials.clear()
            me.materials.append(mat)
        getattr(mod.properties.inputs, keyed[key].identifier).value = o
        objs.append(o)
    return objs


def _hair_image(mod):
    keyed = socket_keys(mod.node_group)
    mat = getattr(mod.properties.inputs, keyed["Material"].identifier).value
    imgs = [n.image for n in (mat.node_tree.nodes if mat and mat.node_tree else [])
            if n.type == 'TEX_IMAGE' and n.image]
    return next((i for i in imgs if "alpha" in i.name.lower()), imgs[0] if imgs else None)


class ARANTOOLS_OT_PalmHairCards(Operator):
    """Make (or refresh) the card meshes from the hair material's atlas: one
real mesh per fibre bundle, its outline hugging the fibres, its UVs = that
part of the atlas. The hair is built from these meshes: edit them freely"""
    bl_idname = "arantools.palm_hair_cards"
    bl_label = "Cards from Atlas"
    bl_options = {'REGISTER', 'UNDO'}

    rows: bpy.props.IntProperty(name="Rows", default=10, min=1,
                                description="Rows along each card (bend resolution)")

    def execute(self, context):
        o = context.active_object
        from . import tree_data_only as _do
        t = _do.data_trunk_of(o)
        hair = _do.hair_of(t) if t else o
        mod = next((m for m in (hair.modifiers if hair else ()) if m.type == 'NODES'
                    and m.node_group and m.node_group.name == GROUP), None)
        if mod is None:
            self.report({'ERROR'}, "No Palm Hair here")
            return {'CANCELLED'}
        img = _hair_image(mod)
        if img is None:
            self.report({'ERROR'}, "The hair material has no image texture")
            return {'CANCELLED'}
        objs = cards_from_atlas(mod, img, self.rows)
        hair.update_tag()
        self.report({'INFO'}, f"{len(objs)} cards from {img.name}: " + ", ".join(x.name for x in objs))
        return {'FINISHED'}


class ARANTOOLS_OT_PalmHairAdd(Operator):
    """Grow palm hair cards on the active (trunk) object: a dense ring of
tufts under the crown and small tufts along the trunk sides. Creates
'<Trunk>_Hair' with the 'Palm Hair' Geometry Nodes; the trunk is not changed"""
    bl_idname = "arantools.palm_hair_add"
    bl_label = "Add Palm Hair"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        o = context.active_object
        return o is not None and o.type in {'MESH', 'CURVE'}

    def execute(self, context):
        from . import tree_data_only as _do
        mat = bpy.data.materials.get("Palm | Cutout fibres")
        trunk = _do.data_trunk_of(context.active_object) or context.active_object
        obj = add_palm_hair(trunk, mat)
        if trunk.get("arantools_data_trunk"):
            _do.make_ready_tree(trunk, [obj])     # the hair is one of the tree's leaves
        self.report({'INFO'}, f"Palm hair on '{obj.name}'")
        return {'FINISHED'}


class ARANTOOLS_OT_PalmHairRebuild(Operator):
    """Rebuild the Palm Hair node group from the add-on source (manual node edits are lost)"""
    bl_idname = "arantools.palm_hair_rebuild"
    bl_label = "Rebuild Palm Hair Nodes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ensure_group(rebuild=True)
        return {'FINISHED'}


_classes = (ARANTOOLS_OT_PalmHairAdd, ARANTOOLS_OT_PalmHairRebuild, ARANTOOLS_OT_PalmHairCards)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
