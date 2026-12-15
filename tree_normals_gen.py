"""Generated Normals Mesh: a soft blob derived from the leaf volume.

The Normals Mesh object SHARES the volume's mesh data (so it is the
volume BEFORE its modifiers, and follows every edit of it live) and runs
one geometry-nodes modifier:

    Subdivide → Scale Islands (each loose part around its own centre,
    with a random spread) → Remesh (mesh → volume → mesh, resolution =
    voxels across the bounding box, so it stays low-res whatever the
    size) → Displace along the normal with noise.

Only the leaves' soft normals read it (Normals → From: Normals Mesh).
"""

import bpy

GROUP_NAME = "AranTools_NormalsFromVolume"
MOD_NAME = "AranTools Normals"
GENERATED_KEY = "arantools_normals_generated"

# (name, socket type, default, min, max, tooltip)
INPUTS = (
    ("Subdivisions", 'NodeSocketInt', 1, 0, 4,
     "Subdivide the volume's base mesh first (smoother islands)"),
    ("Island Scale", 'NodeSocketFloat', 1.0, 0.0, 10.0,
     "Scale every loose part of the volume around its own centre"),
    ("Island Random", 'NodeSocketFloat', 0.0, 0.0, 1.0,
     "Random extra scale per loose part (0.3 = ±30 %)"),
    ("Island Seed", 'NodeSocketInt', 0, 0, 100000,
     "Seed of the per-island random scale"),
    ("Resolution", 'NodeSocketFloat', 16.0, 2.0, 256.0,
     "Remesh: voxels across the bounding box. Low = blobby, simple"),
    ("Noise", 'NodeSocketFloat', 0.3, 0.0, 100.0,
     "Push the surface in / out along its normal by up to this (m)"),
    ("Noise Size", 'NodeSocketFloat', 2.0, 0.001, 1000.0,
     "Size of the noise bumps (m)"),
    ("Noise Detail", 'NodeSocketFloat', 2.0, 0.0, 15.0,
     "Smaller bumps on top of the big ones"),
    ("Noise Seed", 'NodeSocketFloat', 0.0, -10000.0, 10000.0,
     "Change for another noise pattern"),
)


def _new(nodes, kind, x, y, **ins):
    n = nodes.new(kind)
    n.location = (x, y)
    for k, v in ins.items():
        n.inputs[k].default_value = v
    return n


def ensure_group():
    """Build (or rebuild if incomplete) the node group. Never call from
    register() or draw."""
    ng = bpy.data.node_groups.get(GROUP_NAME)
    if ng is not None and ng.get("_arantools_v") == 1:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(GROUP_NAME, 'GeometryNodeTree')
    ng.nodes.clear()
    ng.interface.clear()
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out='INPUT',
                            socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT',
                            socket_type='NodeSocketGeometry')
    for name, st, dflt, lo, hi, tip in INPUTS:
        s = ng.interface.new_socket(name, in_out='INPUT', socket_type=st)
        s.default_value = dflt
        s.min_value = lo
        s.max_value = hi
        s.description = tip

    N, L = ng.nodes, ng.links
    gi = _new(N, 'NodeGroupInput', -1400, 0)
    go = _new(N, 'NodeGroupOutput', 1200, 0)

    sub = _new(N, 'GeometryNodeSubdivideMesh', -1150, 100)
    L.new(gi.outputs["Geometry"], sub.inputs["Mesh"])
    L.new(gi.outputs["Subdivisions"], sub.inputs["Level"])

    # Island scale: Island Scale × random(1 - r, 1 + r) per island.
    isl = _new(N, 'GeometryNodeInputMeshIsland', -1150, -150)
    one_m = _new(N, 'ShaderNodeMath', -1150, -300)
    one_m.operation = 'SUBTRACT'
    one_m.inputs[0].default_value = 1.0
    L.new(gi.outputs["Island Random"], one_m.inputs[1])
    one_p = _new(N, 'ShaderNodeMath', -1150, -450)
    one_p.operation = 'ADD'
    one_p.inputs[0].default_value = 1.0
    L.new(gi.outputs["Island Random"], one_p.inputs[1])
    rnd = _new(N, 'FunctionNodeRandomValue', -950, -250)
    rnd.data_type = 'FLOAT'
    L.new(one_m.outputs[0], rnd.inputs["Min"])
    L.new(one_p.outputs[0], rnd.inputs["Max"])
    L.new(isl.outputs["Island Index"], rnd.inputs["ID"])
    L.new(gi.outputs["Island Seed"], rnd.inputs["Seed"])
    mul = _new(N, 'ShaderNodeMath', -750, -200)
    mul.operation = 'MULTIPLY'
    L.new(rnd.outputs["Value"], mul.inputs[0])
    L.new(gi.outputs["Island Scale"], mul.inputs[1])
    sc = _new(N, 'GeometryNodeScaleElements', -550, 100)
    sc.domain = 'FACE'
    L.new(sub.outputs["Mesh"], sc.inputs["Geometry"])
    L.new(mul.outputs[0], sc.inputs["Scale"])

    # Remesh through a volume: resolution relative to the bounding box.
    m2v = _new(N, 'GeometryNodeMeshToVolume', -350, 100)
    m2v.inputs["Resolution Mode"].default_value = 'Amount'
    L.new(sc.outputs["Geometry"], m2v.inputs["Mesh"])
    L.new(gi.outputs["Resolution"], m2v.inputs["Voxel Amount"])
    v2m = _new(N, 'GeometryNodeVolumeToMesh', -150, 100)
    L.new(m2v.outputs["Volume"], v2m.inputs["Volume"])

    # Displace along the normal: (noise - 0.5) × 2 × Noise.
    pos = _new(N, 'GeometryNodeInputPosition', -150, -200)
    nz = _new(N, 'ShaderNodeTexNoise', 100, -200)
    nz.noise_dimensions = '4D'
    inv = _new(N, 'ShaderNodeMath', -150, -350)
    inv.operation = 'DIVIDE'
    inv.inputs[0].default_value = 1.0
    L.new(gi.outputs["Noise Size"], inv.inputs[1])
    L.new(pos.outputs["Position"], nz.inputs["Vector"])
    L.new(inv.outputs[0], nz.inputs["Scale"])
    L.new(gi.outputs["Noise Detail"], nz.inputs["Detail"])
    L.new(gi.outputs["Noise Seed"], nz.inputs["W"])
    cen = _new(N, 'ShaderNodeMath', 300, -200)
    cen.operation = 'MULTIPLY_ADD'      # f × 2 - 1
    cen.inputs[1].default_value = 2.0
    cen.inputs[2].default_value = -1.0
    L.new(nz.outputs["Factor"], cen.inputs[0])
    amt = _new(N, 'ShaderNodeMath', 500, -200)
    amt.operation = 'MULTIPLY'
    L.new(cen.outputs[0], amt.inputs[0])
    L.new(gi.outputs["Noise"], amt.inputs[1])
    nrm = _new(N, 'GeometryNodeInputNormal', 500, -350)
    off = _new(N, 'ShaderNodeVectorMath', 700, -250)
    off.operation = 'SCALE'
    L.new(nrm.outputs["Normal"], off.inputs[0])
    L.new(amt.outputs[0], off.inputs["Scale"])
    sp = _new(N, 'GeometryNodeSetPosition', 900, 100)
    L.new(v2m.outputs["Mesh"], sp.inputs["Geometry"])
    L.new(off.outputs["Vector"], sp.inputs["Offset"])
    sm = _new(N, 'GeometryNodeSetShadeSmooth', 1050, 100)
    L.new(sp.outputs["Geometry"], sm.inputs["Mesh"])
    L.new(sm.outputs["Mesh"], go.inputs["Geometry"])
    ng["_arantools_v"] = 1
    return ng


def generated_mod(obj):
    """The generator modifier on a Normals Mesh, or None."""
    if obj is None:
        return None
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None \
                and m.node_group.name.startswith(GROUP_NAME):
            return m
    return None


def setup(nm, vol, set_input):
    """Make `nm` a generated Normals Mesh of `vol`: share the volume's
    base mesh, follow its transform, one generator modifier. Starting
    sizes are fitted to the volume's bounding box."""
    old = nm.data
    nm.data = vol.data
    if old is not None and old != vol.data and old.users == 0:
        bpy.data.meshes.remove(old)
    for m in list(nm.modifiers):
        nm.modifiers.remove(m)
    nm.parent = vol
    nm.matrix_parent_inverse.identity()
    nm.matrix_basis.identity()
    mod = nm.modifiers.new(MOD_NAME, 'NODES')
    mod.node_group = ensure_group()
    size = max(max(d / max(abs(k), 1e-6)
                   for d, k in zip(vol.dimensions, vol.scale)), 1e-3)
    set_input(mod, "Noise", round(size * 0.04, 3))
    set_input(mod, "Noise Size", round(size * 0.25, 3))
    nm[GENERATED_KEY] = True
    return mod
