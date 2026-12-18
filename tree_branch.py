"""
Tree Branch Skeleton — author a tree as a vertex-only mesh.

The artist draws a "stick figure" of branches with vertices + edges.
This module walks the mesh from a user-selected root vertex, partitions
it into branches (the most-aligned neighbor at each junction is the
"continuation", everything else spawns a child branch), and writes
attributes split across domains:

  EDGE  : branch_id, branch_depth, is_branch_entry
          (categorical — each edge belongs to exactly one branch, so
          downstream geonodes can group/separate cleanly without the
          junction-vertex ambiguity of point-domain storage)
  POINT : branch_t, radius, tilt, is_root, branch_base_z, branch_top_z,
          is_underground
          (smoothly varying or per-vertex; survive Mesh→Curve→Mesh)

A downstream geometry node setup then reads those attributes to sweep
real bark geometry along the skeleton.
"""

import math
import bpy
import bmesh
import numpy as np
from mathutils import Vector
from bpy.types import Operator


# ============================================================================
# Branch hierarchy analysis
# ============================================================================

def _build_branches(bm, root_vert):
    """Walk from root_vert, partition all reachable vertices into branches.

    The trunk follows the longest root-to-tip path. Side branches use
    alignment, also the tie-breaker on the trunk. Returns a list of dicts:
        {id, parent_id, depth, vert_indices}
    """
    # Accumulate remaining path lengths once, from tips back to the root.
    # Orient edges first so a stray cycle cannot trap the traversal.
    order = [root_vert]
    remaining = {root_vert.index: 0.0}
    links = []
    for v in order:
        for e in v.link_edges:
            w = e.other_vert(v)
            if w.index not in remaining:
                remaining[w.index] = 0.0
                links.append((v.index, w.index, e.calc_length()))
                order.append(w)
    for parent, child, length in reversed(links):
        remaining[parent] = max(remaining[parent], length + remaining[child])
    visited = set()
    branches = []

    def walk(start_vert, incoming_dir, parent_id, depth, entry_vert_idx):
        branch_id = len(branches)
        branches.append(None)  # reserve slot before recursing

        verts = [start_vert.index]
        visited.add(start_vert.index)
        current = start_vert
        prev_dir = incoming_dir

        while True:
            cands = [e.other_vert(current) for e in current.link_edges
                     if e.other_vert(current).index not in visited]

            if not cands:
                break

            if len(cands) == 1:
                nxt = cands[0]
            else:
                # Stable sort keeps alignment as the tie-breaker.
                if prev_dir is None:
                    cands.sort(key=lambda v: (v.co - current.co).z,
                               reverse=True)
                else:
                    def alignment(v):
                        d = v.co - current.co
                        if d.length_squared < 1e-12:
                            return -1.0
                        return d.normalized().dot(prev_dir)
                    cands.sort(key=alignment, reverse=True)

                if depth == 0:
                    cands.sort(key=lambda v: (v.co - current.co).length
                               + remaining[v.index], reverse=True)
                continuation = cands[0]
                for child in cands[1:]:
                    d = child.co - current.co
                    if d.length_squared > 1e-12:
                        child_dir = d.normalized()
                    else:
                        child_dir = Vector((0.0, 0.0, 1.0))
                    walk(child, child_dir, branch_id, depth + 1,
                         current.index)
                nxt = continuation

            d = nxt.co - current.co
            if d.length_squared > 1e-12:
                prev_dir = d.normalized()
            current = nxt
            verts.append(current.index)
            visited.add(current.index)

        branches[branch_id] = {
            "id": branch_id,
            "parent_id": parent_id,
            "depth": depth,
            "vert_indices": verts,
            # Vertex in the parent branch where this branch enters (-1 for
            # the root). The edge (entry_vert_idx → verts[0]) is the
            # "bridge edge" that connects parent's continuation point to
            # this branch's first interior vertex.
            "entry_vert_idx": entry_vert_idx,
        }

    walk(root_vert, None, -1, 0, -1)
    return branches


_BRANCH_MEMO = {}      # (root, positions, edges) → branches


def build_branches(mesh, root_index):
    """_build_branches() for a mesh datablock (Object Mode data), with the
    last few results remembered: one rebuild asks for the same walk three
    times (bake, leaves planner, wood generator) and a rebuild that only
    changed settings asks for it again. The key is the mesh's content, so
    any edit to the skeleton walks afresh. Returns new dicts every time
    (callers add keys to them / cut their vertex lists)."""
    n_v, n_e = len(mesh.vertices), len(mesh.edges)
    co = np.empty(n_v * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    ev = np.empty(n_e * 2, dtype=np.int32)
    mesh.edges.foreach_get("vertices", ev)
    key = (int(root_index), co.tobytes(), ev.tobytes())
    hit = _BRANCH_MEMO.get(key)
    if hit is None:
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bm.verts.ensure_lookup_table()
        hit = _build_branches(bm, bm.verts[root_index])
        bm.free()
        if len(_BRANCH_MEMO) >= 4:
            _BRANCH_MEMO.pop(next(iter(_BRANCH_MEMO)))
        _BRANCH_MEMO[key] = hit
    return [dict(b, vert_indices=list(b["vert_indices"])) for b in hit]


# ============================================================================
# Attribute writing
# ============================================================================

# Names match Blender's built-in curve attributes where possible — when the
# skeleton is later converted Mesh→Curve in geonodes, `radius` and `tilt`
# carry over to the curve's native sockets.
# Per-vertex multipliers the artist sets on the Skeleton tab (Edit Mode,
# selected vertices). POINT FLOAT, stored as (multiplier - 1) so a vertex
# that never got a value (new / extruded from an unset one) reads x1.
RADIUS_MUL_ATTR = "arantools_radius_mul"
TWIST_MUL_ATTR = "arantools_twist_mul"


def read_vertex_muls(mesh, name):
    """The per-vertex multiplier `name` (RADIUS_MUL_ATTR / TWIST_MUL_ATTR)
    as a list, 1.0 where unset."""
    n = len(mesh.vertices)
    a = mesh.attributes.get(name)
    if a is None or a.domain != 'POINT' or a.data_type != 'FLOAT' \
            or len(a.data) != n:
        return [1.0] * n
    out = [0.0] * n
    a.data.foreach_get("value", out)
    return [1.0 + v for v in out]


_ATTR_SPEC = [
    # branch_id / branch_depth live on EDGE domain — each edge belongs to
    # exactly one branch, so geonodes can group/separate by branch without
    # the junction-vertex ambiguity that comes with point-domain storage.
    ("branch_id",     'INT',     'EDGE'),
    ("branch_depth",  'INT',     'EDGE'),
    # True on the single "bridge" edge that connects each child branch's
    # first vertex to its junction in the parent branch. Downstream
    # geonodes delete these to split the skeleton into per-branch chains.
    ("is_branch_entry", 'BOOLEAN', 'EDGE'),
    # Smoothly varying per-vertex values that need to interpolate along
    # the branch and survive Mesh→Curve→Mesh round trips.
    ("branch_t",      'FLOAT',   'POINT'),
    ("radius",        'FLOAT',   'POINT'),
    ("tilt",          'FLOAT',   'POINT'),
    ("is_root",       'BOOLEAN', 'POINT'),
    # Per-branch pivot, stamped to every vertex of that branch. The
    # pivot is the X/Y/Z of the branch's lowest-Z vertex (its "base"),
    # which the wood shader uses as the per-branch wind sway origin.
    # The UV geonode writes:
    #   UVMap2.U = branch_base_z
    #   UVMap1 = (branch_base_x, 1 + branch_base_y)   (Y pre-baked
    #     with the +1 the shader undoes via its "1 - V" axis flip)
    ("branch_base_x",  'FLOAT',   'POINT'),
    ("branch_base_y",  'FLOAT',   'POINT'),
    ("branch_base_z",  'FLOAT',   'POINT'),
    ("branch_top_z",   'FLOAT',   'POINT'),
    # Position of the parent's junction vertex (the parent-side endpoint
    # of the deleted bridge edge). Used by the Branch Blend geonode to
    # snap each child branch's bottom ring onto the parent's tube wall.
    # For the trunk (no parent) these stay at (0, 0, 0).
    ("parent_junction_x", 'FLOAT', 'POINT'),
    ("parent_junction_y", 'FLOAT', 'POINT'),
    ("parent_junction_z", 'FLOAT', 'POINT'),
    # Any vertex whose Z sits below the root vertex's Z is an underground
    # root and the wind UV geonode masks it out (zero amplitude).
    ("is_underground", 'BOOLEAN', 'POINT'),
    # True on every vertex of a non-trunk branch. The Tubes geonode uses
    # it to start each child tube at its parent junction.
    ("has_parent",     'BOOLEAN', 'POINT'),
    # tree_root_z used to be stamped for the wind-mask geonode; the
    # current UV geonode doesn't write wind to vertex color anymore, so
    # this attribute is unused. Kept commented out so re-baking doesn't
    # leave a stale entry — re-add if a future geonode needs it.
    # ("tree_root_z",  'FLOAT',   'POINT'),
]


def _ensure_attribute(mesh, name, data_type, domain):
    """Get the attribute, or remove + recreate if its type/domain has drifted."""
    attr = mesh.attributes.get(name)
    if attr is not None and (attr.data_type != data_type or attr.domain != domain):
        mesh.attributes.remove(attr)
        attr = None
    if attr is None:
        attr = mesh.attributes.new(name=name, type=data_type, domain=domain)
    return attr


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_TreeNewSkeleton(Operator):
    """Create a fresh single-vertex mesh at the 3D cursor and drop into
edit mode so the artist can start extruding branches."""
    bl_idname  = "arantools.tree_new_skeleton"
    bl_label   = "New Tree Skeleton"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty(
        name="Name", default="TreeSkeleton",
        description="Object name for the new skeleton",
    )

    def execute(self, context):
        mesh = bpy.data.meshes.new(self.name)
        mesh.from_pydata([(0, 0, 0)], [], [])
        mesh.update()
        obj = bpy.data.objects.new(self.name, mesh)
        context.collection.objects.link(obj)
        obj.location = context.scene.cursor.location

        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        if obj.mode != 'EDIT':
            bpy.ops.object.mode_set(mode='EDIT')
        return {'FINISHED'}


# ============================================================================
# Per-category taper curves (Trunk / Branch / Root)
# ============================================================================
#
# Each category gets a Float Curve the user can edit in the N-panel. The
# X axis runs 0 (branch base) → 1 (branch tip); the Y output is the
# radius multiplier applied on top of that category's base_radius * the
# global depth_falloff^depth term.
#
# CurveMappings can't live directly on a PropertyGroup, so we stash them
# inside a hidden ShaderNodeTree with three Float Curve nodes — same
# pattern Blender itself uses for things like the brush falloff curve.

CURVES_NODEGROUP = "AranTools_TreeBranchCurves"
CURVE_TRUNK  = "trunk_taper"
CURVE_BRANCH = "branch_taper"
CURVE_ROOT   = "root_taper"
CURVE_LEAF_ANGLE = "leaf_angle_height"
_CURVE_LABELS = (CURVE_TRUNK, CURVE_BRANCH, CURVE_ROOT, CURVE_LEAF_ANGLE)


def _ensure_curves_node_group():
    """Create the hidden node group holding our three taper curves, or
    return it if it already exists. Missing curves are added on the fly
    so the group survives partial corruption."""
    ng = bpy.data.node_groups.get(CURVES_NODEGROUP)
    if ng is None:
        ng = bpy.data.node_groups.new(CURVES_NODEGROUP, 'ShaderNodeTree')
        # Fake user so it survives "save & reload" even with no references.
        ng.use_fake_user = True
    for label in _CURVE_LABELS:
        if label not in ng.nodes:
            n = ng.nodes.new('ShaderNodeFloatCurve')
            n.name  = label
            n.label = label
            # Taper falls toward the tip. Angle interpolation rises.
            cm = n.mapping
            curve = cm.curves[0]
            rising = label == CURVE_LEAF_ANGLE
            curve.points[0].location = (0.0, 0.0 if rising else 1.0)
            curve.points[1].location = (1.0, 1.0 if rising else 0.0)
            cm.update()
    return ng


def get_taper_curve_node(label):
    """Read-only lookup of one taper curve's owning Float Curve node, safe
    to call from UI draw (which forbids touching bpy.data). Returns None
    if the node group hasn't been created yet — the UI handles that."""
    ng = bpy.data.node_groups.get(CURVES_NODEGROUP)
    if ng is None:
        return None
    return ng.nodes.get(label)


def _initialize_taper_curves():
    """Initialize all three curves once and return a {label: (mapping,
    curve)} dict for fast per-vertex evaluation in the operator."""
    ng = _ensure_curves_node_group()
    out = {}
    for label in (CURVE_TRUNK, CURVE_BRANCH, CURVE_ROOT):
        node = ng.nodes.get(label)
        if node is None:
            out[label] = None
            continue
        m = node.mapping
        m.initialize()
        out[label] = (m, m.curves[0])
    return out


def _eval_taper(curves, label, t):
    """Sample one of the prepared curves at t. Returns 1.0 fallback if
    the curve is somehow missing."""
    pair = curves.get(label)
    if pair is None:
        return max(0.0, 1.0 - t)
    mapping, curve = pair
    return mapping.evaluate(curve, t)



def _leaf_debug_changed(props, context):
    """The Helper Spheres view hides the leaves while it is on."""
    from . import tree_object as _to
    try:
        tree = _to.tree_of(active_obj(context))
    except Exception:
        tree = None
    if tree is not None:
        _to.leaf_debug_visibility(tree, props.leaf_debug)


class ARANTOOLS_TreeBranch_Props(bpy.types.PropertyGroup):
    """Persistent N-panel settings for the Branch Skeleton tool.

    Kept on the Scene so the values survive between runs of the operator
    (and across Blender sessions). The operator reads from here at
    execute time — there are no F6 redo properties anymore."""

    # The ONLY radius knob: the radius at the base of the trunk. Every
    # other radius in the tree is derived — child branches inherit their
    # starting radius from the parent's radius at the junction vertex,
    # then their assigned taper curve scales it along the branch length.
    # Falloff between generations is implicit in the curve shape (e.g. a
    # curve ending at y=0.6 means each child is 60% of the parent at the
    # junction; ending at y=0 means it tapers to a point).
    base_radius: bpy.props.FloatProperty(
        name="Base Radius",
        description="Radius at the very base of the trunk. Every other "
                    "radius in the tree is inferred from this plus the "
                    "taper curves",
        default=1.0, min=0.001, soft_max=100.0,
    )
    root_follow_trunk: bpy.props.BoolProperty(
        name="Follow Trunk", default=True,
        description="Use trunk thickness and Branch Start for primary roots")
    root_radius: bpy.props.FloatProperty(
        name="Root Radius", default=0.7, min=0.001, soft_max=100.0,
        description="Starting radius of primary roots before root taper")
    branch_start: bpy.props.FloatProperty(
        name="Branch Start",
        description="How thick a branch is where it leaves its parent, as "
                    "a fraction of the parent's radius at that point. "
                    "1 = as thick as the parent there",
        default=0.7, min=0.05, soft_max=1.0, subtype='FACTOR',
    )
    # ── Wood generator (tree_wood_gen) ───────────────────────────────
    wood_sides: bpy.props.IntProperty(
        name="Sides", description="Number of sides around each branch",
        default=8, min=3, soft_max=32,
    )
    wood_subdiv: bpy.props.IntProperty(
        name="Smoothness",
        description="Extra rings between skeleton vertices (curved with "
                    "Catmull-Rom so bends are round)",
        default=1, min=0, soft_max=6,
    )
    wood_curve_smooth: bpy.props.FloatProperty(
        name="Smooth Curve",
        description="Round off the corners of the skeleton like a "
                    "Subdivision Surface does: 0 = the wood passes through "
                    "every skeleton vertex, 1 = the skeleton is the cage of "
                    "a smooth curve (above 1 smooths even more). Only the "
                    "wood changes, the skeleton you edit stays as it is",
        default=0.0, min=0.0, soft_max=1.0,
    )
    wood_resample: bpy.props.FloatProperty(
        name="Trunk Resolution",
        description="Distance between the rings along the TRUNK, in "
                    "metres: the curve is resampled evenly, whatever the "
                    "spacing of the skeleton vertices. 0 = off (Smoothness "
                    "rings between skeleton vertices instead)",
        default=0.0, min=0.0, soft_max=20.0, subtype='DISTANCE',
    )
    wood_resample_branch: bpy.props.FloatProperty(
        name="Branch Resolution",
        description="Distance between the rings along branches and roots, "
                    "in metres. 0 = off "
                    "(Smoothness rings between skeleton vertices instead: "
                    "the lightest)",
        default=0.0, min=0.0, soft_max=20.0, subtype='DISTANCE',
    )
    wood_thickness: bpy.props.FloatProperty(
        name="Thickness", description="Multiplies every branch radius",
        default=1.0, min=0.01, soft_max=10.0,
    )
    wood_weld: bpy.props.BoolProperty(
        name="Weld Junctions",
        description="Sit each branch base exactly on its parent's bark "
                    "(no poke-through, no gap)",
        default=True,
    )
    wood_flare: bpy.props.FloatProperty(
        name="Flare",
        description="How much a branch widens where it meets its parent",
        default=0.35, min=0.0, soft_max=1.5,
    )
    wood_flare_length: bpy.props.FloatProperty(
        name="Weld Distance",
        description="Length of the weld region (where the branch melts "
                    "into its parent), in branch radii",
        default=2.0, min=0.1, soft_max=8.0,
    )
    wood_connect: bpy.props.BoolProperty(
        name="Connect Meshes", description="Merge every branch into its "
        "parent (boolean union) so the wood is one connected mesh; the "
        "UV / color encoding is kept per face corner", default=True)
    wood_weld_smooth: bpy.props.IntProperty(
        name="Weld Smoothing", description="Smoothing passes on the seam "
        "where a branch meets its parent (needs Connect Meshes): rounds "
        "the crease into a fillet", default=3, min=0, soft_max=20)
    wood_junction_blend: bpy.props.FloatProperty(
        name="Junction Blend", description="Fill the crease where "
        "branches and roots meet, like a smooth blob, without changing "
        "the topology (needs Connect Meshes). 0 = off, 1 = a fillet about "
        "two branch radii wide; higher = wider and fuller",
        default=0.5, min=0.0, soft_max=2.0)
    wood_weld_segments: bpy.props.IntProperty(
        name="Weld Segments", description="Rings in the weld region; more "
        "= smoother fillet, more polygons", default=4, min=1, soft_max=12)
    wood_spread_top: bpy.props.FloatProperty(
        name="Spread Top", description="Stretch the weld footprint along "
        "the parent towards its tip", default=0.5, min=0.0, soft_max=3.0)
    wood_spread_bottom: bpy.props.FloatProperty(
        name="Spread Bottom", description="Stretch the weld footprint "
        "along the parent towards its base", default=0.25, min=0.0,
        soft_max=3.0)
    wood_normal_blend: bpy.props.FloatProperty(
        name="Normal Blend", description="Bend the normals at the branch "
        "base to the parent's surface normals so the light has no seam "
        "(SpeedTree: Light Seam Reduction)", default=0.85, min=0.0,
        max=1.0, subtype='FACTOR')
    wood_uv_match: bpy.props.BoolProperty(
        name="Continue from Parent", description="Hide junction seams: "
        "each branch's bark V starts where its parent's is at the junction "
        "(the grain runs on) and its UV seam is turned to the underside. "
        "Use World Size too for the same texture size everywhere. "
        "Replaces Random Offset on branches", default=True)
    wood_uv_scale: bpy.props.FloatProperty(
        name="Along",
        description="Bark texture repeat along the branch: 1 = one tile "
                    "per circumference of the branch base",
        default=1.0, min=0.01, soft_max=10.0,
    )
    # ── Wood UVs (bark UVMap + sculpt atlas UVMap4) ──
    wood_uv_mode: bpy.props.EnumProperty(
        name="Bark Length", description="How the bark texture repeats "
        "along a branch",
        items=(('RELATIVE', "Per Branch", "Tiles follow each branch's "
                "thickness: one tile per base circumference (× Along). "
                "Thin branches repeat more often, texels stay square"),
               ('ABSOLUTE', "World Size", "One tile every Tile Length "
                "metres on every branch: the same texel size on trunk "
                "and branches")),
        default='RELATIVE')
    wood_uv_tile: bpy.props.FloatProperty(
        name="Tile Length", description="World Size: metres of bark per "
        "texture tile along the branch", default=1.0, min=0.01,
        soft_max=200.0, subtype='DISTANCE')
    wood_uv_around: bpy.props.IntProperty(
        name="Around", description="Texture tiles around each branch",
        default=1, min=1, soft_max=8)
    wood_uv_offset_u: bpy.props.FloatProperty(
        name="Offset U", description="Shift the bark around the branch "
        "(moves the seam in the texture)", default=0.0, soft_min=-1.0,
        soft_max=1.0)
    wood_uv_offset_v: bpy.props.FloatProperty(
        name="Offset V", description="Shift the bark along the branch",
        default=0.0, soft_min=-1.0, soft_max=1.0)
    wood_uv_random: bpy.props.FloatProperty(
        name="Random Offset", description="Shift every branch's bark by a "
        "random amount (0..this, U and V) so branches don't all start on "
        "the same part of the texture", default=0.0, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    wood_atlas_pad: bpy.props.IntProperty(
        name="Island Padding", description="Sculpt atlas (UVMap4): gap "
        "between islands, in pixels of a 2048 map", default=12, min=2,
        soft_max=64)
    ui_wood_sculpt: bpy.props.BoolProperty(
        name="Sculpt", description="Show or hide these settings",
        default=True)
    ui_wood_uvs: bpy.props.BoolProperty(
        name="UVs", description="Show or hide these settings",
        default=True)
    # ── Variety (per-branch randomness, trunk + branches) ──
    wood_radius_random: bpy.props.FloatProperty(
        name="Thickness Random", description="Every branch gets a random "
        "thickness: ± this fraction", default=0.0, min=0.0, soft_max=0.9,
        subtype='FACTOR')
    wood_wobble: bpy.props.FloatProperty(
        name="Gnarl", description="Bend the branches with a smooth 3D "
        "noise, in trunk radii. Junctions move together, so nothing "
        "tears apart", default=0.0, min=0.0, soft_max=3.0)
    wood_wobble_size: bpy.props.FloatProperty(
        name="Gnarl Size", description="Length of the bends, in metres",
        default=2.0, min=0.01, soft_max=200.0, subtype='DISTANCE')
    wood_oval: bpy.props.FloatProperty(
        name="Oval", description="Squash the cross-section into an oval "
        "(real trunks are rarely round); each branch turned at random",
        default=0.0, min=0.0, soft_max=0.6, subtype='FACTOR')
    wood_oval_random: bpy.props.FloatProperty(
        name="Oval Random", description="How much Oval changes from "
        "branch to branch", default=0.5, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    wood_variety_seed: bpy.props.IntProperty(
        name="Seed", description="Variation of Thickness Random, Gnarl, "
        "Oval, Lobes, Twist and the knobs", default=0, min=0)
    # ── Twist & cross-section shape (trunk + branches) ──
    wood_twist: bpy.props.FloatProperty(
        name="Twist", description="How fast the cross-section (oval, "
        "lobes), the bark noise and the bark UVs turn along each branch, "
        "in degrees per metre. 0 = straight", default=0.0,
        soft_min=0.0, soft_max=180.0)
    wood_twist_random: bpy.props.FloatProperty(
        name="Twist Random", description="Twist speed varies by ± this "
        "fraction per branch", default=0.3, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    wood_twist_dir: bpy.props.EnumProperty(
        name="Direction", description="Which way the branches turn",
        items=(('RIGHT', "Right", "All branches turn clockwise (seen "
                "from the base)"),
               ('LEFT', "Left", "All branches turn counter-clockwise"),
               ('RANDOM', "Random", "Each branch picks a direction")),
        default='RIGHT')
    wood_twist_uv: bpy.props.BoolProperty(
        name="Twist Bark UVs", description="The bark texture spirals with "
        "the twist", default=True)
    wood_twist_noise: bpy.props.BoolProperty(
        name="Twist Noise", description="The bark Noise bumps spiral with "
        "the twist", default=True)
    wood_lobes: bpy.props.IntProperty(
        name="Lobes", description="Ridges around the branch (a fluted, "
        "buttressed cross-section); twisted they spiral. 0 = off",
        default=0, min=0, soft_max=16)
    wood_lobe_depth: bpy.props.FloatProperty(
        name="Lobe Depth", description="How deep the ridges are, as a "
        "fraction of the radius", default=0.15, min=0.0, soft_max=0.6,
        subtype='FACTOR')
    wood_lobe_sharp: bpy.props.FloatProperty(
        name="Sharpness", description="1 = soft waves, higher = narrow "
        "sharp ridges with wide grooves", default=1.0, min=0.1,
        soft_max=6.0)
    wood_lobe_random: bpy.props.FloatProperty(
        name="Lobe Random", description="Lobe depth varies by ± this "
        "fraction per branch", default=0.3, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    wood_twister_strands: bpy.props.IntProperty(
        name="Strands", description="Twister branches (cyan edges on the "
        "skeleton): how many strands are braided together", default=3,
        min=2, soft_max=8)
    wood_twister_size: bpy.props.FloatProperty(
        name="Strand Size", description="Strand radius, as a fraction of "
        "the branch radius", default=0.6, min=0.1, soft_max=1.0,
        subtype='FACTOR')
    wood_twister_spread: bpy.props.FloatProperty(
        name="Spread", description="How far the strands sit from the "
        "branch axis (fraction of the radius); low = fused, high = "
        "separate strands with deep grooves", default=0.55, min=0.0,
        soft_max=1.0, subtype='FACTOR')
    wood_twister_twist: bpy.props.FloatProperty(
        name="Braid Twist", description="How fast the strands wind round "
        "each other, in degrees per metre (added to Twist)",
        default=90.0, soft_min=-360.0, soft_max=360.0)
    wood_twister_random: bpy.props.FloatProperty(
        name="Strand Random", description="Strand sizes and braid speed "
        "vary by ± this fraction", default=0.25, min=0.0, soft_max=0.9,
        subtype='FACTOR')
    wood_twister_pulse: bpy.props.FloatProperty(
        name="Weave", description="Strands move in and out along the "
        "branch, like a woven braid", default=0.15, min=0.0, soft_max=0.8,
        subtype='FACTOR')
    wood_twister_sides: bpy.props.IntProperty(
        name="Sides per Strand", description="Twister branches get at "
        "least Strands × this many sides", default=6, min=2, soft_max=16)
    ui_wood_twist: bpy.props.BoolProperty(
        name="Twist", description="Show or hide these settings",
        default=True)
    # ── Knobs (skeleton edges marked with Mark Knob) ──
    wood_knob_length: bpy.props.FloatProperty(
        name="Knob Length", description="Length of the swollen collar at "
        "the cut end, in branch radii", default=1.2, min=0.0, soft_max=5.0)
    wood_knob_stub: bpy.props.FloatProperty(
        name="Stub Length", description="The marked edge is cut down to "
        "at most this many radii (how far the knob sticks out)",
        default=3.0, min=0.2, soft_max=20.0)
    wood_knob_swell: bpy.props.FloatProperty(
        name="Swell", description="Knob end radius × this (the callus "
        "ring around a cut branch)", default=1.25, min=0.3, soft_max=2.5)
    wood_knob_dome: bpy.props.FloatProperty(
        name="Cut Depth", description="Centre of the cut face, in radii: "
        "negative = sunken, positive = rounded", default=-0.15,
        soft_min=-1.0, soft_max=1.0)
    wood_knob_random: bpy.props.FloatProperty(
        name="Knob Random", description="Random size / length per knob",
        default=0.3, min=0.0, soft_max=0.9, subtype='FACTOR')
    ui_wood_variety: bpy.props.BoolProperty(
        name="Variety", description="Show or hide these settings",
        default=True)
    ui_wood_knobs: bpy.props.BoolProperty(
        name="Knobs", description="Show or hide these settings",
        default=True)
    # ── Bark noise (trunk + branches, not twigs) ──
    wood_noise: bpy.props.FloatProperty(
        name="Noise", description="Bumpy bark: each ring is pushed in / "
        "out by a 3D noise, as a fraction of the branch radius. Trunk and "
        "branches only (twigs stay smooth). 0 = off",
        default=0.0, min=0.0, soft_max=0.5, subtype='FACTOR')
    wood_noise_scale: bpy.props.FloatProperty(
        name="Noise Size", description="Size of the bumps, in metres",
        default=0.4, min=0.001, soft_max=50.0, subtype='DISTANCE')
    wood_noise_detail: bpy.props.IntProperty(
        name="Detail", description="Noise octaves (finer bumps on top)",
        default=3, min=1, soft_max=8)
    wood_noise_stretch: bpy.props.FloatProperty(
        name="Stretch", description="Stretch the bumps along each branch "
        "(1 = round, higher = long ridges like bark)",
        default=2.5, min=0.1, soft_max=10.0)
    wood_noise_seed: bpy.props.IntProperty(
        name="Seed", description="Noise variation", default=0, min=0)
    # Where the noise fields (bark Noise, Gnarl, leaf Normal Noise) have
    # their zero, in the skeleton's space. Move Tree shifts it with the
    # tree (and Rescale scales it) so a moved tree keeps its exact look.
    noise_origin: bpy.props.FloatVectorProperty(
        name="Noise Origin", size=3, default=(0.0, 0.0, 0.0),
        options={'HIDDEN'})
    # ── Sculpt → normal map (tree_sculpt.py) ──
    sculpt_method: bpy.props.EnumProperty(
        name="Sculpt Mesh", description="What Start Sculpt gives you to "
        "sculpt on",
        items=(('MULTIRES', "Multires", "The Wood itself with a Multires "
                "modifier (smooth subdivision): keeps every branch, an "
                "untouched area bakes flat. Detail follows the wood's "
                "polygons (big trunk faces get less)"),
               ('VOXEL', "Voxel", "Even detail everywhere (voxel "
                "remesh), good for Dyntopo; branches thinner than the "
                "voxels are lost and the wood's facets bake in")),
        default='MULTIRES')
    sculpt_conform: bpy.props.BoolProperty(
        name="Follow Sculpt Shape", description="On Bake / Rebake the "
        "Wood's trunk and branch vertices first move onto the sculpt "
        "(silhouette), then the normal map holds only the finer detail. "
        "Kept on every rebuild after that. Twigs never move",
        default=True)
    sculpt_simplify: bpy.props.FloatProperty(
        name="Simplify", description="After following the sculpt, merge "
        "trunk / branch faces that are flatter than this angle (never "
        "across UV islands or materials; ngons are triangulated). 0 = off",
        default=0.0, min=0.0, soft_max=0.5236, subtype='ANGLE')
    sculpt_levels: bpy.props.IntProperty(
        name="Subdivisions", description="Multires levels (each × 4 "
        "faces)", default=3, min=1, soft_max=6)
    sculpt_detail: bpy.props.FloatProperty(
        name="Sculpt Detail", description="Voxel size of the sculpt copy, "
        "as a fraction of the trunk radius (smaller = more polygons to "
        "sculpt on)", default=0.04, min=0.002, soft_max=0.25)
    sculpt_res: bpy.props.EnumProperty(
        name="Resolution", description="Size of the baked normal map",
        items=(('512', "512", ""), ('1024', "1024", ""),
               ('2048', "2048", ""), ('4096', "4096", "")),
        default='2048')
    sculpt_ray: bpy.props.FloatProperty(
        name="Ray Distance", description="How far the bake searches for "
        "the sculpt from the wood surface, as a fraction of the trunk "
        "radius. Raise it if the sculpt moved far from the current wood",
        default=0.35, min=0.001, soft_max=2.0)
    sculpt_flip_green: bpy.props.BoolProperty(
        name="DirectX (Unreal)", description="Flip the green channel of "
        "the saved map (Unreal's DirectX convention). The Blender preview "
        "flips it back", default=True)
    ui_wood_noise: bpy.props.BoolProperty(
        name="Noise", description="Show or hide these settings",
        default=True)
    show_lods: bpy.props.BoolProperty(name="Show LODs", default=False)
    tree_tab: bpy.props.EnumProperty(
        name="Tree Tab",
        items=(('SKELETON', "Skeleton", "", 'BONE_DATA', 0),
               ('WOOD', "Wood", "", 'MESH_CYLINDER', 1),
               ('TWIGS', "Twigs", "", 'OUTLINER_OB_CURVES', 4),
               ('LEAVES', "Leaves", "", 'OUTLINER_OB_POINTCLOUD', 2),
               ('LODS', "LODs", "", 'MOD_DECIM', 3),
               ('DEBUG', "Debug", "", 'VIEWZOOM', 5)),
        default='SKELETON',
    )
    tree_mode: bpy.props.EnumProperty(
        name="Tree Mode",
        description="Edit the tree, export it, or debug its wind data",
        items=(('EDIT', "Edit", "Edit the tree's parts", 'EDITMODE_HLT', 0),
               ('EXPORT', "Export", "LODs / export mesh for Unreal", 'EXPORT', 1),
               ('DEBUG', "Debug", "The wind data (UVs, vertex colour, pivots) "
                "of every tree", 'VIEWZOOM', 2)),
        default='EDIT',
        update=lambda self, ctx: self.tree_mode != 'DEBUG' and __import__(
            __package__ + ".tree_debug", fromlist=["leave_debug"]).leave_debug(ctx),
    )
    # ── UI only: open / closed stack blocks (never in the signatures) ──
    ui_leaf_volume: bpy.props.BoolProperty(
        name="Volume", description="Show or hide these settings",
        default=True)
    ui_leaf_clumps: bpy.props.BoolProperty(
        name="Clumps", description="Show or hide these settings",
        default=False)
    ui_leaf_cards: bpy.props.BoolProperty(
        name="Cards", description="Show or hide these settings",
        default=True)
    ui_leaf_shading: bpy.props.BoolProperty(
        name="Shading", description="Show or hide these settings",
        default=False)
    ui_leaf_direction: bpy.props.BoolProperty(
        name="Direction", description="Show or hide these settings",
        default=False)
    ui_leaf_twigs: bpy.props.BoolProperty(
        name="Twigs", description="Show or hide these settings",
        default=True)
    ui_twig_start: bpy.props.BoolProperty(name="Start", default=True)
    ui_twig_fork: bpy.props.BoolProperty(name="Forking", default=True)
    ui_twig_shape: bpy.props.BoolProperty(
        name="Shape", description="Show or hide these settings",
        default=True)
    ui_twig_direction: bpy.props.BoolProperty(
        name="Direction", description="Show or hide these settings",
        default=True)
    ui_twig_material: bpy.props.BoolProperty(
        name="Material", description="Show or hide these settings",
        default=False)
    ui_leaf_debug: bpy.props.BoolProperty(
        name="Debug View", description="Show or hide these settings",
        default=False)
    ui_leaf_flutter: bpy.props.BoolProperty(
        name="Flutter", description="Show or hide these settings",
        default=False)
    ui_wood_shape: bpy.props.BoolProperty(
        name="Shape", description="Show or hide these settings",
        default=True)
    ui_wood_junctions: bpy.props.BoolProperty(
        name="Junctions", description="Show or hide these settings",
        default=True)
    ui_wood_materials: bpy.props.BoolProperty(
        name="Materials", description="Show or hide these settings",
        default=True)
    # ── Leaves (tree_leaves_gen; sizes are for a 10 m tree, Fit to Tree) ──
    leaf_debug: bpy.props.EnumProperty(
        name="Debug", description="Show one step of the leaf generator as "
        "a wireframe overlay on top of the real leaves",
        items=(('FINAL', "Off", "No debug overlay"),
               ('CLUMP_POINTS', "1 Clump Points", "A diamond at every clump "
                "centre"),
               ('CLUMPS', "2 Clumps", "The hemisphere clumps"),
               ('CARD_POINTS', "3 Card Points", "Clumps + a diamond where "
                "each card is placed"),
               ('CARDS_FLAT', "4 Cards (flat normals)", "Cards without the "
                "smoothed hemisphere normals"),
               ('NORMALS', "5 Normals", "Cards + a tick along every "
                "smoothed normal"),
               ('SPHERES', "Helper Spheres", "The spheres the leaf normals "
                "point away from (Normals source Helper Spheres, Random "
                "Spheres or Crown Centre), shown solid INSTEAD of the "
                "leaves (the leaves come back when you leave this view)")),
        default='FINAL', update=lambda self, ctx: _leaf_debug_changed(
            self, ctx))
    leaf_twig_seed: bpy.props.IntProperty(
        name="Seed", description="Which spots get a twig and how the twigs "
        "wiggle", default=7)
    show_twig_range: bpy.props.BoolProperty(
        name="Show", default=False, options={'SKIP_SAVE'},
        description="Green allows attachment, red excludes it, amber marks fallback. Min and Max are fractions of trunk radius. If no segment matches, all eligible wood is used")
    show_twig_points: bpy.props.BoolProperty(
        name="Show Points", default=False, options={'SKIP_SAVE'},
        description="Preview sampled twig targets after Amount, before forking and bending. Viewport only")
    leaf_twig_amount: bpy.props.FloatProperty(
        name="Amount", description="Share of the clump spots that get a "
        "twig (1 = every one)", default=1.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_direction_mode: bpy.props.EnumProperty(
        name="Direction Mode", default='MIX',
        items=[('MIX', "Mix", "Blend branch, up, target and guide directions"),
               ('PINE', "Pine", "Fan out from the trunk, then turn upward toward the crown")])
    leaf_pine_start: bpy.props.FloatProperty(
        name="Start Turning Up", subtype='FACTOR', min=0, max=0.99, default=0.35,
        description="Fraction of the foliage height below which leaves point straight out")
    leaf_final_random: bpy.props.FloatProperty(
        name="Final Random Angle", subtype='ANGLE', min=0, max=math.pi / 2,
        default=0.0, description="Maximum deviation after leaf direction is applied. Uses the leaf card seed")
    leaf_final_random_top: bpy.props.FloatProperty(
        name="Top", subtype='ANGLE', min=0, max=math.pi / 2,
        default=0.0, description="Maximum leaf angle deviation at the top of the foliage")
    leaf_random_profile: bpy.props.EnumProperty(
        name="Interpolation", default='LINEAR',
        items=[('LINEAR', "Linear", "Blend bottom and top angles evenly by foliage height"),
               ('CURVE', "Custom Curve", "Draw how the angle blends from bottom to top")])
    leaf_dir_branch: bpy.props.FloatProperty(
        name="Branch", description="Leaves point the way the branch (or "
        "twig) they grow from is going", default=0.0, min=-1.0, soft_max=1.0,
        subtype='FACTOR')
    leaf_dir_up: bpy.props.FloatProperty(
        name="Up", description="Leaves point toward the sky (negative = "
        "down)", default=0.0, min=-1.0, soft_max=1.0, subtype='FACTOR')
    leaf_dir_point: bpy.props.FloatProperty(
        name="Toward Point", description="Leaves point toward the Target "
        "object (negative = away from it)", default=0.0, min=-1.0, soft_max=1.0,
        subtype='FACTOR')
    leaf_twig_leaves: bpy.props.IntProperty(
        name="Leaves per Twig", default=12, min=1, soft_max=60)
    leaf_twig_start: bpy.props.FloatProperty(
        name="Start", description="Leaves start this far along the twig "
        "(0 = at the branch, 1 = only at the tip)", default=0.35, min=0.0,
        max=0.99, subtype='FACTOR')
    leaf_twig_leaf_angle: bpy.props.FloatProperty(
        name="Angle", description="Angle between a leaf and its twig",
        default=0.7, min=0.0, max=math.pi / 2, subtype='ANGLE')
    wood_twig_material_below: bpy.props.FloatProperty(
        name="Small Branches", description="Skeleton branches thinner than "
        "this (fraction of the trunk radius) also get the Twigs material. "
        "0 = only the generated leaf twigs", default=0.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_style: bpy.props.EnumProperty(
        name="Leaf Style", description="What one leaf looks like",
        items=(('CLUMPS', "Clumps (blob)", "Round clumps covered in "
                "crossed cards (the original look)", 'MESH_UVSPHERE', 0),
               ('SINGLE', "Single Cards", "One flat card per leaf, spread "
                "over the volume surface", 'MESH_PLANE', 1),
               ('CROSSED', "Crossed Cards", "2-3 crossed cards per leaf, "
                "spread over the volume surface", 'MESH_GRID', 2),
               ('SPRAYS', "Sprays", "A fan of leaf cards coming out of "
                "one point, like the end of a twig", 'OUTLINER_OB_FORCE_FIELD',
                3)),
        default='SINGLE')
    leaf_fit_tree: bpy.props.BoolProperty(
        name="Fit to Tree Size", description="Read every leaf size as if the "
        "tree were 10 m tall and scale it to this tree's bounding box; the "
        "leaf count stays the same whatever the tree's size (bigger tree = "
        "bigger cards, not more of them)", default=True)
    leaf_card_aspect: bpy.props.FloatProperty(
        name="Aspect", description="Card width / height (1 = square, "
        "0.5 = tall and narrow)", default=1.0, min=0.05, soft_max=3.0)
    leaf_face_up: bpy.props.FloatProperty(
        name="Face Up", description="Turn the cards from facing out of the "
        "volume toward facing the sky", default=0.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_normal_source: bpy.props.EnumProperty(
        name="Normals From", description="Where the soft normal blended "
        "into the leaves comes from (Smooth Normals sets how much)",
        items=(('CLUMPS', "Helper Spheres", "Fit spheres to the canopy volume. "
                "More spheres follow smaller features"),
               ('SURFACE', "Volume", "The leaf volume's smooth normal at "
                "the nearest point"),
               ('TWIG', "Twig / Branch", "Straight out from the twig (or "
                "the nearest branch) each leaf sits on"),
               ('RANDOM', "Random Spheres", "A few random spheres inside "
                "the volume; each leaf takes the nearest one"),
               ('CENTER', "Crown Centre", "Out from the centre of the leaf "
                "volume, like one big sphere"),
               ('MESH', "Normals Mesh", "The smooth normal of a separate "
                "mesh you shape just for the shading"),
               ('HOLDERS', "Twig / Clump Spheres", "Use the original sphere at each twig tip or clump")),
        default='CLUMPS')
    leaf_normal_crown: bpy.props.FloatProperty(
        name="Crown Centre", description="Blend the finished leaf normals "
        "toward pointing out from the centre of the leaf volume, like one "
        "big sphere. Works on top of every source", default=0.0, min=0.0,
        max=1.0, subtype='FACTOR')
    leaf_normal_noise: bpy.props.FloatProperty(
        name="Noise", description="Wobble the soft normals with 3D noise "
        "(works with every source)", default=0.0, min=0.0, soft_max=2.0)
    leaf_normal_noise_scale: bpy.props.FloatProperty(
        name="Noise Size", description="Size of the noise blobs (for a "
        "10 m tree)", default=1.0, min=0.01, soft_max=10.0, unit='LENGTH')
    leaf_normal_spheres: bpy.props.IntProperty(
        name="Spheres", description="Total sphere count. One uses the volume median. "
        "More divide the volume into smaller regions", default=12,
        min=1, soft_max=100)
    leaf_sphere_blend: bpy.props.FloatProperty(
        name="Blend", description="Leaf normals come from the helper "
        "spheres melted into one smooth blob (like a smooth remesh), so "
        "leaves between two spheres don't flip. 0 = hard spheres, higher "
        "= softer, rounder blob (× the typical sphere size)",
        default=0.5, min=0.0, soft_max=2.0)
    leaf_show_spheres: bpy.props.BoolProperty(
        name="Show Spheres", description="Show the helper spheres instead "
        "of the leaves (same as Debug View → Helper Spheres)",
        get=lambda self: self.leaf_debug == 'SPHERES',
        set=lambda self, v: setattr(self, "leaf_debug",
                                    'SPHERES' if v else 'FINAL'))
    leaf_normal_seed: bpy.props.IntProperty(
        name="Seed", description="Random spheres and noise", default=3,
        min=0)
    leaf_on_branches: bpy.props.BoolProperty(
        name="Leaves on Branches", description="Also put leaves along the "
        "outermost branches of the tree, not only on the twigs",
        default=False)
    leaf_branch_levels: bpy.props.IntProperty(
        name="Branch Levels", description="1 = only the branches with no "
        "children; 2 = also their parents; 3 = once more", default=1,
        min=1, max=3)
    leaf_spread: bpy.props.EnumProperty(
        name="Spread", description="How the leaves are spread around the "
        "twigs",
        items=(('TWIGS', "On Twigs", "Along the real twigs"),
               ('VIRTUAL', "Virtual Twigs", "Scattered around the twigs: "
                "every leaf sits somewhere along its own invisible twig, "
                "whose direction you set with Along and Out"),
               ('FAN', "Fan from Tips", "On invisible twigs fanning out "
                "of each twig's tip"),
               ('SCATTER', "Scatter", "Along the twigs, then pushed a "
                "random distance in any direction")),
        default='TWIGS')
    leaf_virtual_count: bpy.props.IntProperty(
        name="Virtual per Twig", description="Fan from Tips: invisible "
        "twigs per real twig", default=3, min=1, soft_max=10)
    leaf_virtual_length: bpy.props.FloatProperty(
        name="Length", description="Fan from Tips: virtual twig length, "
        "as a share of its real twig", default=0.5, min=0.02, soft_max=1.5,
        subtype='FACTOR')
    leaf_virtual_angle: bpy.props.FloatProperty(
        name="Angle", description="Fan from Tips: how wide the fan opens "
        "around the twig's direction",
        default=0.8, min=0.0, max=3.1416, subtype='ANGLE')
    leaf_virtual_along: bpy.props.FloatProperty(
        name="Along", description="Direction of the invisible twigs, "
        "lengthwise: how far their ends run along the real twig, as a "
        "share of its length. 0 = square to the twig, negative = leaning "
        "back", default=0.15,
        soft_min=-1.0, soft_max=1.5)
    leaf_virtual_out: bpy.props.FloatProperty(
        name="Out", description="Direction of the invisible twigs, "
        "radius-wise: how far their ends stand out to the side of the "
        "real twig, as a share of its length", default=0.5, min=0.0, soft_max=1.5)
    leaf_virtual_random: bpy.props.FloatProperty(
        name="Random", description="Randomness of the invisible twigs: "
        "which way round the real twig they point and how far Along and "
        "Out they reach. 0 = a regular spiral", default=0.5,
        min=0.0, max=1.0, subtype='FACTOR')
    leaf_keep_inside: bpy.props.BoolProperty(
        name="Keep Inside Volume", description="Last step of the spread: "
        "leaves that Virtual Twigs, Fan or Scatter pushed out of the Leaf "
        "Volume are pulled back onto its surface", default=True)
    leaf_spread_radius: bpy.props.FloatProperty(
        name="Radius", description="How far leaves are pushed (for a 10 m "
        "tree)", default=0.3, min=0.0, soft_max=3.0, unit='LENGTH')
    leaf_guide_strength: bpy.props.FloatProperty(
        name="Strength", description="How much the cards turn to follow "
        "the Direction Guides", default=1.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_guide_reach: bpy.props.FloatProperty(
        name="Reach", description="The guides' effect fades out this far "
        "from the nearest guide (for a 10 m tree with Fit to Tree Size). "
        "0 = they steer every card", default=0.0, min=0.0, soft_max=10.0,
        unit='LENGTH')
    leaf_card_from_base: bpy.props.BoolProperty(
        name="Grow From Base", description="Cards start at their base "
        "point and grow outward (along the guides, if any) instead of being "
        "centred on it", default=False)
    leaf_fill_inside: bpy.props.FloatProperty(
        name="Fill Inside", description="Share of the cards scattered "
        "through the inside of the volume instead of on its surface (the "
        "volume must be closed)", default=0.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_clump_noise: bpy.props.FloatProperty(
        name="Clump Noise", description="Make the clump hemispheres lumpy: "
        "how far the noise pushes their surface in and out (fraction of "
        "the clump radius)", default=0.0, min=0.0, soft_max=1.0)
    leaf_clump_noise_scale: bpy.props.FloatProperty(
        name="Noise Size", description="How many lumps across a clump "
        "(bigger = smaller, busier lumps)", default=1.5, min=0.01,
        soft_max=10.0)
    leaf_spray_cards: bpy.props.IntProperty(
        name="Cards per Spray", description="Leaf cards in each spray",
        default=5, min=1, soft_max=16)
    leaf_spray_lift: bpy.props.FloatProperty(
        name="Lift", description="How far the spray's cards rise out of the "
        "surface (0 = flat star, 1 = straight out)", default=0.3, min=0.0,
        soft_max=1.0, subtype='FACTOR')
    leaf_clump_seed: bpy.props.IntProperty(name="Seed", default=89)
    leaf_clump_density: bpy.props.FloatProperty(
        name="Density", description="Clumps per square metre of the leaf "
        "volume surface", default=0.4, min=0.0, soft_max=2.0,
        precision=3)
    leaf_clump_scale: bpy.props.FloatProperty(
        name="Scale", description="Clump (hemisphere) radius",
        default=1.2, min=0.01, soft_max=10.0)
    leaf_hemisphere_cut: bpy.props.FloatProperty(
        name="Hemisphere", description="Keep the sphere above this height: "
        "0 = half dome, 0.6 = small cap, -1 = full sphere",
        default=0.636, min=-1.0, max=0.99)
    leaf_clump_size_min: bpy.props.FloatProperty(name="Size Min", default=0.871,
                                         min=0.0, soft_max=3.0)
    leaf_clump_size_max: bpy.props.FloatProperty(name="Size Max", default=1.0,
                                         min=0.0, soft_max=3.0)
    leaf_twig_margin: bpy.props.FloatProperty(
        name="Edge Margin", subtype='PERCENTAGE', min=0, max=100, default=10,
        description="Minimum inset from the island surface as a percentage of the distance to its center")
    leaf_twig_center: bpy.props.FloatProperty(
        name="Toward Center", subtype='PERCENTAGE', min=0, max=100, default=50,
        description="Deepest twig tip as a percentage of the way to the island center. Edge Margin is the minimum")
    leaf_clump_depth_min: bpy.props.FloatProperty(
        name="Depth Min", description="Move along the surface normal "
        "(negative = into the volume)", default=-1.5, soft_min=-10,
        soft_max=10)
    leaf_clump_depth_max: bpy.props.FloatProperty(name="Depth Max", default=0.1,
                                          soft_min=-10, soft_max=10)
    leaf_clump_rot_random: bpy.props.FloatProperty(
        name="Rotation Random", description="Random rotation per clump "
        "(radians, each axis)", default=0.486, min=0.0, soft_max=3.15)
    leaf_card_seed: bpy.props.IntProperty(name="Seed", default=89)
    leaf_card_density: bpy.props.FloatProperty(
        name="Density", description="Cards per 10 square metres of clump "
        "surface", default=30.0, min=0.0, soft_max=100.0)
    leaf_card_scale: bpy.props.FloatProperty(name="Scale", default=0.9, min=0.01,
                                     soft_max=10.0)
    leaf_card_scale_top: bpy.props.FloatProperty(
        name="Size at Top", description="Leaf size at the top of the tree, "
        "as a multiple of Scale, fading in from the bottom. 0.5 = leaves "
        "at the top are half as big. 1 = the same everywhere",
        default=1.0, min=0.0, soft_max=2.0)
    leaf_card_scale_min: bpy.props.FloatProperty(name="Scale Min", default=1.012,
                                         min=0.0, soft_max=3.0)
    leaf_card_scale_max: bpy.props.FloatProperty(name="Scale Max", default=1.0,
                                         min=0.0, soft_max=3.0)
    leaf_card_depth_min: bpy.props.FloatProperty(name="Depth Min", default=-0.4,
                                         soft_min=-5, soft_max=5)
    leaf_card_depth_max: bpy.props.FloatProperty(name="Depth Max", default=0.1,
                                         soft_min=-5, soft_max=5)
    leaf_card_rot_random: bpy.props.FloatProperty(name="Rotation Random", default=0.673,
                                          min=0.0, soft_max=3.15)
    leaf_quads_per_card: bpy.props.IntProperty(
        name="Quads per Card", description="1 = flat card, 2-3 = crossed "
        "quads", default=3, min=1, max=3)
    leaf_card_spread: bpy.props.FloatProperty(
        name="Spread", description="How far the extra quads turn away "
        "from the first (1 = 90°)", default=1.0, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    leaf_smooth_normals: bpy.props.FloatProperty(
        name="Smooth Normals", description="Blend card normals toward "
        "their clump's hemisphere normal", default=0.973, min=0.0,
        max=1.0, subtype='FACTOR')
    leaf_connect: bpy.props.BoolProperty(name="Twig Wood", default=True)
    leaf_twig_radius: bpy.props.FloatProperty(name="Twig Radius", default=0.05,
                                      min=0.001, soft_max=0.5, unit='LENGTH')
    leaf_twig_wiggle: bpy.props.FloatProperty(
        name="Perturb", default=0.5, min=0.0, soft_max=3.0, unit='LENGTH',
        description="Sideways noise strength. Ends stay fixed and short twigs limit the displacement")
    leaf_twig_radius_random: bpy.props.FloatProperty(
        name="Radius Random", description="Make some twigs thinner, by up "
        "to this share of Twig Radius", default=0.0, min=0.0, max=1.0,
        subtype='FACTOR')
    leaf_twig_tip: bpy.props.FloatProperty(
        name="Tip Thickness", description="Twig thickness at its tip, as a "
        "share of its base (0 = a point)", default=0.0, min=0.0, soft_max=1.0,
        subtype='FACTOR')
    leaf_twig_segments: bpy.props.IntProperty(
        name="Segments", description="Rings along each twig (more = "
        "smoother bends, heavier mesh)", default=8, min=2, soft_max=24)
    leaf_twig_length: bpy.props.FloatProperty(
        name="Length", description="How far each twig goes toward its "
        "target (1 = all the way)", default=1.0, min=0.05, soft_max=1.5,
        subtype='FACTOR')
    leaf_twig_length_random: bpy.props.FloatProperty(
        name="Length Random", description="Shorten some twigs by up to "
        "this share", default=0.0, min=0.0, max=1.0, subtype='FACTOR')
    leaf_twig_arc: bpy.props.FloatProperty(
        name="Arc", description="Bow the middle of each twig up (+) or "
        "down (−), as a share of its length", default=0.0, soft_min=-1.0,
        soft_max=1.0)
    leaf_twig_droop: bpy.props.FloatProperty(
        name="Droop", description="Let the tip hang down (gravity), as a "
        "share of the twig length", default=0.0, soft_min=-0.5,
        soft_max=1.0)
    leaf_twig_droop_top: bpy.props.FloatProperty(
        name="Droop at Top", description="Added to Droop at the top of the "
        "tree, fading in from the bottom. Negative with a positive Droop = "
        "twigs hang low down and rise near the top (a pine). 0 = the same "
        "everywhere", default=0.0, soft_min=-1.0, soft_max=1.0)
    leaf_twig_out: bpy.props.FloatProperty(
        name="Out from Branch", description="Leave the parent branch "
        "sideways first, then turn toward the target", default=0.0,
        min=0.0, soft_max=1.0)
    leaf_twig_noise_size: bpy.props.FloatProperty(
        name="Noise Size", min=.001, soft_max=5., default=1., unit='LENGTH',
        description="Size of the 3D noise pattern. Larger values create broader bends")
    leaf_twig_direction_mode: bpy.props.EnumProperty(
        name="Twig Direction Mode", default='MIX',
        items=[('MIX', "Mix", "Blend branch, up, target and guide directions"),
               ('PINE', "Pine", "Fan out around the trunk and to either side of each branch")])
    leaf_twig_pine_start: bpy.props.FloatProperty(
        name="Start Turning Up", subtype='FACTOR', min=0, max=0.99, default=0.35,
        description="Height where trunk twigs begin turning up toward the crown")
    leaf_twig_trunk_turn_random: bpy.props.FloatProperty(
        name="Random Turn", subtype='ANGLE', min=0, max=math.pi, default=0,
        description="Vary the heading around the trunk using the twig seed")
    leaf_twig_trunk_lift_random: bpy.props.FloatProperty(
        name="Random Lift", subtype='ANGLE', min=0, max=math.pi/2, default=0,
        description="Vary the upward angle of trunk twigs")
    leaf_twig_branch_fan: bpy.props.FloatProperty(
        name="Fan Angle", subtype='ANGLE', min=0, max=math.pi/2,
        default=math.radians(55), description="Maximum angle to either side of the local branch direction")
    leaf_twig_branch_turn_random: bpy.props.FloatProperty(
        name="Random Turn", subtype='ANGLE', min=0, max=math.pi/2, default=0,
        description="Vary the fan angle along branches and forks using the twig seed")
    leaf_twig_branch_lift_random: bpy.props.FloatProperty(
        name="Random Lift", subtype='ANGLE', min=0, max=math.pi/2, default=0,
        description="Tilt individual twigs above or below the branch fan")
    leaf_twig_dir_branch: bpy.props.FloatProperty(
        name="Branch", description="Twigs grow along their parent branch "
        "(negative = against it)", default=0.0, soft_min=-1.0, soft_max=1.0)
    leaf_twig_dir_up: bpy.props.FloatProperty(
        name="Up", description="Twigs bend upward (negative = down)",
        default=0.0, soft_min=-1.0, soft_max=1.0)
    leaf_twig_dir_up_top: bpy.props.FloatProperty(
        name="Up at Top", description="Added to Up at the top of the tree, "
        "fading in from the bottom: twigs near the top bend up more (or "
        "less, negative) than the low ones. 0 = the same everywhere",
        default=0.0, soft_min=-1.0, soft_max=1.0)
    leaf_twig_dir_point: bpy.props.FloatProperty(
        name="Toward Point", description="Twigs bend toward the Direction "
        "target object (negative = away)", default=0.0, soft_min=-1.0,
        soft_max=1.0)
    leaf_twig_dir_curves: bpy.props.FloatProperty(
        name="Curves", description="Twigs follow the direction guide "
        "curves", default=0.0, min=0.0, soft_max=1.0)
    leaf_twig_levels: bpy.props.IntProperty(
        name="Levels", description="Forking twigs: 1 = one twig per "
        "target; 2 = one stem leaves the branch toward a group of nearby "
        "targets and forks into the twigs that reach them; 3 = the stem "
        "forks twice. A stem never serves two separate parts of the leaf "
        "volume", default=1, min=1, max=3)
    leaf_twig_split: bpy.props.IntProperty(
        name="Split", description="About how many twigs each fork "
        "splits into (2 = bifurcation)", default=2, min=2, soft_max=8)
    leaf_twig_branch_from: bpy.props.FloatProperty(
        name="Fork At", description="How far along the way to its "
        "targets a stem forks (0 = right at the branch, 1 = just before "
        "the leaf volume)", default=0.5, min=0.05, max=0.95,
        subtype='FACTOR')
    leaf_pine_tier_fit: bpy.props.BoolProperty(
        name="Pine Trunk Fallback", default=True,
        description="When the nearest allowed branch would make a steep twig across tiers, "
                    "attach to the trunk near the target height, even outside Attach Min/Max. "
                    "Also limits downward spread on the trunk")
    leaf_twig_spread: bpy.props.FloatProperty(
        name="Spread Along Branch", description="0 = every twig "
        "starts at the closest point. Higher: each start slides down its "
        "branch, toward the trunk, by a random amount up to this × the "
        "twig's length (never out of the Attach range), so twigs spread "
        "along the branch", default=0.6, min=0.0, soft_max=2.0,
        subtype='FACTOR')
    leaf_branch_attach_min: bpy.props.FloatProperty(
        name="Branch Min", description="Minimum branch thickness relative to trunk radius", default=.15, min=0., max=1., subtype='FACTOR')
    leaf_branch_attach_max: bpy.props.FloatProperty(
        name="Branch Max", description="Maximum branch thickness relative to trunk radius", default=.8, min=0., max=1., subtype='FACTOR')
    leaf_attach_min: bpy.props.FloatProperty(
        name="Attach Min", description="Twigs only start where the "
        "wood is at least this thick (× trunk radius). Raise it to keep "
        "twigs off the thin branch ends",
        default=0.15, min=0.0, max=1.0, subtype='FACTOR')
    leaf_attach_max: bpy.props.FloatProperty(
        name="Attach Max", description="Twigs only start where the "
        "wood is at most this thick (× trunk radius). Lower it to keep "
        "twigs off the trunk and the thick limbs",
        default=0.8, min=0.0, max=1.0, subtype='FACTOR')
    # ── Branch Tiers (tree_tiers.py: rings of branches up the trunk) ──
    ui_tiers: bpy.props.BoolProperty(
        name="Branch Tiers", description="Show or hide these settings",
        default=False)
    tier_count: bpy.props.IntProperty(
        name="Tiers", description="Rings of branches up the trunk",
        default=8, min=1, soft_max=30)
    tier_branches: bpy.props.IntProperty(
        name="Branches per Tier", description="Branches in every ring",
        default=5, min=1, soft_max=12)
    tier_from: bpy.props.FloatProperty(
        name="From", description="Where the lowest tier sits on the trunk "
        "(0 = the base, 1 = the top)", default=0.2, min=0.0, max=1.0,
        subtype='FACTOR')
    tier_to: bpy.props.FloatProperty(
        name="To", description="Where the highest tier sits on the trunk",
        default=0.95, min=0.0, max=1.0, subtype='FACTOR')
    tier_length: bpy.props.FloatProperty(
        name="Length", description="Branch length of the lowest tier, as a "
        "share of the trunk's length", default=0.3, min=0.0, soft_max=1.0)
    tier_length_top: bpy.props.FloatProperty(
        name="Length at Top", description="Branch length of the highest "
        "tier, as a share of the trunk's length. Short = a pointed cone",
        default=0.04, min=0.0, soft_max=1.0)
    tier_angle: bpy.props.FloatProperty(
        name="Angle", description="How the lowest tier leaves the trunk: "
        "0 = level, negative = hanging, positive = rising",
        default=math.radians(-10.0), soft_min=-math.pi / 2,
        soft_max=math.pi / 2, subtype='ANGLE')
    tier_angle_top: bpy.props.FloatProperty(
        name="Angle at Top", description="The same for the highest tier",
        default=math.radians(35.0), soft_min=-math.pi / 2,
        soft_max=math.pi / 2, subtype='ANGLE')
    tier_curve: bpy.props.FloatProperty(
        name="Tip Curve", description="How much every branch turns up "
        "toward its tip (negative = droops)", default=math.radians(20.0),
        soft_min=-math.pi / 2, soft_max=math.pi / 2, subtype='ANGLE')
    tier_shoots: bpy.props.IntProperty(
        name="Side Shoots", description="Side branches on every tier "
        "branch, alternating left and right (flat boughs). 0 = none",
        default=2, min=0, soft_max=6)
    tier_random: bpy.props.FloatProperty(
        name="Random", description="Irregular spacing, turn, length and "
        "angle. 0 = perfectly regular", default=0.3, min=0.0, max=1.0,
        subtype='FACTOR')
    tier_seed: bpy.props.IntProperty(
        name="Seed", description="Variation of Random", default=0, min=0)
    preserve_radius: bpy.props.BoolProperty(
        name="Preserve Manual Radius",
        description="Keep existing per-vertex radius values from a previous "
                    "run (anything > 0). Newly added vertices still get the "
                    "computed default. Turn off to let the radius sliders "
                    "fully re-stamp the skeleton",
        # Off by default: with it on, changing Trunk Radius or a taper
        # curve and clicking Recalculate would keep the old radii.
        default=False,
    )
    # ── Skeleton view while editing (tree_skeleton_view overlay) ──
    skel_view_show: bpy.props.BoolProperty(
        name="Clear Skeleton View", description="In Edit Mode, draw the "
        "skeleton on top of everything (the wood can't hide it), thick "
        "and coloured by branch level: knobs red, twisters cyan, "
        "selection orange, root green, vertices with a Radius × yellow "
        "/ Twist × purple halo", default=True)
    skel_view_dim: bpy.props.FloatProperty(
        name="Dim Scene", description="Darken the rest of the viewport "
        "(wood, leaves, background) while the skeleton is edited",
        default=0.45, min=0.0, max=0.9, subtype='FACTOR')
    skel_view_width: bpy.props.FloatProperty(
        name="Tube Thickness", description="How thick the skeleton's "
        "edges are drawn. They have a real size in the scene, so they "
        "get thinner with distance like tubes (never under about a pixel)",
        default=3.0, min=0.2, soft_max=10.0, max=40.0)
    skel_view_point_size: bpy.props.FloatProperty(
        name="Point Size", description="Size of the vertex dots, compared "
        "to the tubes", default=1.0, min=0.2, soft_max=4.0, max=10.0)
    skel_view_sel_size: bpy.props.FloatProperty(
        name="Selected Size", description="How big the selected "
        "vertices are drawn, compared to the others", default=1.2,
        min=1.0, soft_max=4.0, max=10.0)
    skel_view_ring: bpy.props.FloatProperty(
        name="Selected Ring", description="Width of the white ring "
        "around selected vertices, as a fraction of the dot. 0 = no ring",
        default=0.2, min=0.0, soft_max=1.5, max=4.0)
    skel_view_outline: bpy.props.FloatProperty(
        name="Outline", description="Width of the black outline around "
        "tubes and dots, in pixels. 0 = none", default=1.3, min=0.0,
        soft_max=5.0, max=12.0)
    skel_view_persp: bpy.props.FloatProperty(
        name="Perspective", description="Exaggerates how much the tubes "
        "and dots shrink with distance. 0 = true size only, higher = "
        "near parts much thicker than far ones",
        default=1.0, min=0.0, soft_max=3.0, max=5.0)
    skel_view_shade: bpy.props.FloatProperty(
        name="Roundness", description="Shades the tubes and dots darker "
        "towards their sides, so they read as round", default=0.4,
        min=0.0, max=1.0, subtype='FACTOR')
    skel_view_hidden: bpy.props.FloatProperty(
        name="Behind Things", description="How differently the parts of "
        "the skeleton that are BEHIND something (another branch, the "
        "trunk, any object) are drawn: darker and see-through. A "
        "branch's own bark doesn't count. 0 = everything looks the same",
        default=0.7, min=0.0, max=1.0, subtype='FACTOR')
    ui_skel_view: bpy.props.BoolProperty(
        name="Sizes", description="Show or hide the size settings of the "
        "skeleton view", default=False)
    preserve_tilt: bpy.props.BoolProperty(
        name="Preserve Manual Tilt",
        description="Keep existing per-vertex tilt values from a previous "
                    "run. Turn off to reset all tilts to 0",
        default=True,
    )
    show_settings: bpy.props.BoolProperty(
        name="Show Settings",
        description="Show/hide the Base Radius + Taper Curves + Preserve "
                    "options. Collapse this section once you're happy "
                    "with the curves so the panel stays tidy",
        default=False,
    )
    show_advanced: bpy.props.BoolProperty(
        name="Show Advanced",
        description="Show node-group rebuild, UV order fix, attribute "
                    "clean-up and the encoding reference",
        default=False,
    )


# ============================================================================
# Root vertex storage
# ============================================================================
#
# We store the trunk-base vertex index as a mesh-data custom property so it
# travels with the object (and survives file save/load). This is the single
# source of truth — Setup reads it, "Select Root" highlights it, the UI
# displays it. The current selection is irrelevant to Setup.

ROOT_VERT_KEY = "arantools_root_vert"


def active_obj(context):
    """The active object, also when it is hidden. In the 3D viewport
    `context.active_object` is None for a hidden active object, and the
    Tree panel (and every operator's poll) would lose the tree."""
    o = context.active_object
    if o is None:
        vl = getattr(context, "view_layer", None)
        o = vl.objects.active if vl is not None else None
    return o


def get_root_vert_index(mesh):
    """Return the stored root vertex index, or None if unset."""
    if mesh is None:
        return None
    v = mesh.get(ROOT_VERT_KEY)
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def set_root_vert_index(mesh, index):
    mesh[ROOT_VERT_KEY] = int(index)


# The root is an INDEX, and deleting / dissolving skeleton vertices
# renumbers them: the stored index then names another vertex (a root's
# end became the "trunk base" on AutumnTree — a slab of a trunk lying on
# the ground). The last bake's `is_root` attribute stays on its vertex
# through such edits, so it tells where the root went.
ROOT_BAKED_KEY = "arantools_root_baked"   # index the last bake used


def moved_root_index(mesh):
    """New index of the root vertex if the indices shifted since the last
    bake (and the artist has not set another root since), else None."""
    stored = get_root_vert_index(mesh)
    if stored is None or mesh.get(ROOT_BAKED_KEY) != stored:
        return None
    a = mesh.attributes.get("is_root")
    n = len(mesh.vertices)
    if a is None or a.domain != 'POINT' or a.data_type != 'BOOLEAN' \
            or len(a.data) != n or n == 0:
        return None
    flags = [False] * n
    a.data.foreach_get("value", flags)
    if sum(flags) != 1:
        return None           # none, or copies (the root was extruded)
    i = flags.index(True)
    return None if i == stored else i


def clear_root_vert_index(mesh):
    if ROOT_VERT_KEY in mesh.keys():
        del mesh[ROOT_VERT_KEY]


class ARANTOOLS_OT_TreeSetRootFromSelection(Operator):
    """Designate the currently selected vertex as the persistent root
(trunk base) of this tree skeleton. Stored on the mesh data so Setup
Branch Skeleton can run repeatedly without re-selection. Requires
exactly one selected vertex."""
    bl_idname  = "arantools.tree_set_root_from_selection"
    bl_label   = "Set Root From Selection"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        return (obj is not None and obj.type == 'MESH'
                and obj.mode == 'EDIT')

    def execute(self, context):
        obj = active_obj(context)
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        selected = [v for v in bm.verts if v.select]
        if len(selected) != 1:
            self.report({'ERROR'},
                        f"Select exactly one vertex (got {len(selected)}).")
            return {'CANCELLED'}
        # Mesh custom-prop writes don't need an object-mode switch, but
        # bmesh changes must be flushed first to keep indices stable.
        bmesh.update_edit_mesh(obj.data)
        set_root_vert_index(obj.data, selected[0].index)
        self.report({'INFO'},
                    f"Root vertex set to #{selected[0].index}.")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSelectRoot(Operator):
    """Select the stored root vertex on the active mesh (and deselect
everything else). Useful when you've lost track of which vertex was
designated the trunk base."""
    bl_idname  = "arantools.tree_select_root"
    bl_label   = "Select Root"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        if obj is None or obj.type != 'MESH':
            return False
        return get_root_vert_index(obj.data) is not None

    def execute(self, context):
        obj = active_obj(context)
        idx = get_root_vert_index(obj.data)
        # Ensure we're in edit mode so the user can see the selection.
        if obj.mode != 'EDIT':
            bpy.ops.object.mode_set(mode='EDIT')
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        if not (0 <= idx < len(bm.verts)):
            self.report({'ERROR'},
                        f"Stored root index {idx} is out of range.")
            return {'CANCELLED'}
        # Vertex selection mode + clear, then select + make active.
        context.tool_settings.mesh_select_mode = (True, False, False)
        for v in bm.verts:
            v.select = False
        for e in bm.edges:
            e.select = False
        for f in bm.faces:
            f.select = False
        target = bm.verts[idx]
        target.select = True
        bm.select_history.clear()
        bm.select_history.add(target)
        bmesh.update_edit_mesh(obj.data)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeEnsureTaperCurves(Operator):
    """Create (or restore) the hidden Float Curve nodes that drive the
Trunk / Branch / Root taper. Normally done automatically on addon
register; this is a one-click recovery if the node group ever goes
missing."""
    bl_idname  = "arantools.tree_ensure_taper_curves"
    bl_label   = "Create Taper Curves"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        _ensure_curves_node_group()
        self.report({'INFO'}, "Taper curves ready.")
        return {'FINISHED'}


class ARANTOOLS_OT_TreeClearRoot(Operator):
    """Forget the stored root vertex. The Setup button will be disabled
until a new root is designated."""
    bl_idname  = "arantools.tree_clear_root"
    bl_label   = "Clear Root"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        if obj is None or obj.type != 'MESH':
            return False
        return get_root_vert_index(obj.data) is not None

    def execute(self, context):
        clear_root_vert_index(active_obj(context).data)
        self.report({'INFO'}, "Root vertex cleared.")
        return {'FINISHED'}


def _branch_ts(bm, verts, flag):
    """branch_t per vertex of a branch that holds inserted tier junction
    vertices (flag 2), or None when it holds none. The other vertices
    keep exactly the t they have without the junctions (by index among
    themselves); a junction gets the t of its place between its two
    neighbours, by distance."""
    hand = [i for i, vi in enumerate(verts) if flag[vi] != 2]
    if len(hand) == len(verts) or len(hand) < 2:
        return None
    ts = [0.0] * len(verts)
    for j, i in enumerate(hand):
        ts[i] = j / (len(hand) - 1)
    for i in range(hand[0]):
        ts[i] = 0.0
    for i in range(hand[-1] + 1, len(verts)):
        ts[i] = 1.0
    for a, b in zip(hand, hand[1:]):
        if b - a < 2:
            continue
        d = [0.0]
        for i in range(a, b):
            d.append(d[-1] + (bm.verts[verts[i + 1]].co
                              - bm.verts[verts[i]].co).length)
        for k in range(1, b - a):
            f = d[k] / d[-1] if d[-1] > 1e-12 else k / (b - a)
            ts[a + k] = ts[a] + (ts[b] - ts[a]) * f
    return ts


def root_branch_ids(branches, co, root_index):
    """Classify full paths, including raised buttresses and their forks.
    Shared by taper, twig exclusion and the live skeleton overlay."""
    base = co[root_index]
    heights = [v.z for v in co]
    eps = 0.01 * max(1e-6, max(heights) - min(heights))
    roots = set()
    for b in branches:  # Parent first. The longest path stays the trunk.
        ids = b["vert_indices"]
        if b["parent_id"] < 0 or not ids:
            continue
        end = co[ids[-1]]
        if (b["parent_id"] in roots or co[ids[0]].z < base.z
                or end.z <= base.z + eps
                or sum(co[i].z < base.z for i in ids) * 2 > len(ids)
                or (b["entry_vert_idx"] == root_index
                    and end.z - base.z < 0.35 * (end - base).length)):
            roots.add(b["id"])
    return roots


def bake_skeleton(obj, props, root_index):
    """Analyze the skeleton on `obj` (must be in OBJECT mode) from
    vertex `root_index` and write every attribute in _ATTR_SPEC.
    Returns a one-line summary. Shared by Setup and Make Tree."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    root = bm.verts[root_index]
    obj.data[ROOT_BAKED_KEY] = int(root_index)

    branches = build_branches(obj.data, root_index)

    # Build a (min,max)→edge-index lookup for stamping edge-domain attrs.
    bm.edges.ensure_lookup_table()
    edge_lookup = {}
    for e in bm.edges:
        a, b = e.verts[0].index, e.verts[1].index
        edge_lookup[(min(a, b), max(a, b))] = e.index

    def _edge_idx(va, vb):
        return edge_lookup.get((min(va, vb), max(va, vb)))

    # Per-vertex (POINT) value arrays. Unreachable verts stay at defaults.
    n_v = len(bm.verts)
    branch_t       = [0.0]   * n_v
    radius         = [0.0]   * n_v
    radius_base    = [0.0]   * n_v    # before the per-vertex Radius x
    r_mul          = read_vertex_muls(obj.data, RADIUS_MUL_ATTR)
    tilt           = [0.0]   * n_v
    is_root        = [False] * n_v
    is_root[root.index] = True
    branch_base_x  = [0.0]   * n_v
    branch_base_y  = [0.0]   * n_v
    branch_base_z  = [0.0]   * n_v
    branch_top_z   = [0.0]   * n_v
    parent_junction_x = [0.0] * n_v
    parent_junction_y = [0.0] * n_v
    parent_junction_z = [0.0] * n_v
    # Use the root vertex's Z as the ground threshold — anything strictly
    # below that is a root/underground vertex and gets wind-masked.
    root_z = root.co.z
    is_underground = [bm.verts[i].co.z < root_z for i in range(n_v)]
    has_parent = [False] * n_v

    # Per-edge (EDGE) value arrays. Edges not part of any branch (loose
    # or in unreachable components) keep branch_id = -1.
    n_e = len(bm.edges)
    edge_branch_id    = [-1]    * n_e
    edge_branch_depth = [-1]    * n_e
    edge_is_entry     = [False] * n_e

    roots = root_branch_ids(branches, [v.co for v in bm.verts], root_index)
    for b in branches:
        b["category"] = ('TRUNK' if b["parent_id"] == -1 else
                         'ROOT' if b["id"] in roots else 'BRANCH')

    # Branch Tiers (tree_tiers.py) insert junction vertices into the trunk
    # (POINT int tier_gen == 2). They must not shift the taper of the
    # vertices the artist drew: see _branch_ts.
    tier_flag = None
    ta = obj.data.attributes.get("tier_gen")
    if (ta is not None and ta.domain == 'POINT' and ta.data_type == 'INT'
            and len(ta.data) == n_v):
        tier_flag = [0] * n_v
        ta.data.foreach_get("value", tier_flag)
        if 2 not in tier_flag:
            tier_flag = None

    # Pre-initialize the three taper curves for fast per-vertex lookup.
    taper_curves = _initialize_taper_curves()
    category_curve = {
        'TRUNK':  CURVE_TRUNK,
        'BRANCH': CURVE_BRANCH,
        'ROOT':   CURVE_ROOT,
    }

    # Process branches parent-first (which is the natural DFS order
    # of the list: parent_id is always < self.id). Each branch reads
    # its starting radius from the parent's already-filled radius at
    # the junction vertex, so radii are continuous across branchings.
    max_depth = 0
    for b in branches:
        verts_in_branch = b["vert_indices"]
        count = len(verts_in_branch)
        cat   = b["category"]
        max_depth = max(max_depth, b["depth"])

        if b["parent_id"] == -1:
            # Root of the walk = trunk. Starts at the configured base.
            start_r = props.base_radius
        elif (cat == 'ROOT' and branches[b["parent_id"]]["category"] != 'ROOT'
              and not props.root_follow_trunk):
            start_r = props.root_radius
        else:
            # Inherit from the parent's radius at the junction vertex
            # — already computed since we iterate parent-first. The
            # junction's own Radius x is left out: it shapes the parent
            # there, children keep their size (select them too to scale).
            start_r = radius_base[b["entry_vert_idx"]] * props.branch_start

        # Per-branch pivot: the X/Y/Z of the branch's FIRST vertex
        # (vert_indices[0]). On the skeleton this is the root vertex
        # for the trunk and the first non-junction vertex for child
        # branches. After Mesh→Curve→Mesh this point becomes the
        # CENTER of each tube's bottom cross-section ring — which is
        # what the SpeedTree-style shader expects as the per-branch
        # pivot (verified by inspecting the reference asset's UVs).
        first_v = bm.verts[verts_in_branch[0]]
        base_x = first_v.co.x
        base_y = first_v.co.y
        base_z = first_v.co.z
        b_min_z = base_z   # legacy alias — pivot Z is branch start Z
        b_max_z = max(bm.verts[vi].co.z for vi in verts_in_branch)

        # Parent junction position — the parent-side endpoint of the
        # bridge edge that was deleted to disconnect this branch from
        # its parent. For the trunk (entry_vert_idx == -1) we leave
        # this at (0, 0, 0) since there's no parent.
        if b["entry_vert_idx"] >= 0:
            pj_v = bm.verts[b["entry_vert_idx"]]
            pj_x, pj_y, pj_z = pj_v.co.x, pj_v.co.y, pj_v.co.z
        else:
            pj_x = pj_y = pj_z = 0.0

        ts = (None if tier_flag is None
              else _branch_ts(bm, verts_in_branch, tier_flag))
        for i, vi in enumerate(verts_in_branch):
            t = i / max(1, count - 1) if ts is None else ts[i]
            # Per-VERTEX curve selection: any vertex below root_z
            # uses the Root curve, regardless of which branch it sits
            # in. This handles a trunk whose base dips underground.
            v_z = bm.verts[vi].co.z
            if v_z < root_z or cat == 'ROOT':
                curve_label = CURVE_ROOT
            elif cat == 'TRUNK':
                curve_label = CURVE_TRUNK
            else:
                curve_label = CURVE_BRANCH
            multiplier = _eval_taper(taper_curves, curve_label, t)
            branch_t[vi]      = t
            radius_base[vi]   = start_r * max(0.0, multiplier)
            radius[vi]        = radius_base[vi] * max(0.0, r_mul[vi])
            tilt[vi]          = 0.0
            branch_base_x[vi] = base_x
            branch_base_y[vi] = base_y
            branch_base_z[vi] = b_min_z
            branch_top_z[vi]  = b_max_z
            parent_junction_x[vi] = pj_x
            parent_junction_y[vi] = pj_y
            parent_junction_z[vi] = pj_z
            has_parent[vi] = b["parent_id"] != -1

        # Internal edges: consecutive verts inside this branch.
        for i in range(count - 1):
            ei = _edge_idx(verts_in_branch[i], verts_in_branch[i + 1])
            if ei is not None:
                edge_branch_id[ei]    = b["id"]
                edge_branch_depth[ei] = b["depth"]

        # Bridge edge: parent's junction vert → this branch's first vert.
        # Belongs to the child branch and is flagged so geonodes can cut.
        if b["entry_vert_idx"] >= 0:
            ei = _edge_idx(b["entry_vert_idx"], verts_in_branch[0])
            if ei is not None:
                edge_branch_id[ei]    = b["id"]
                edge_branch_depth[ei] = b["depth"]
                edge_is_entry[ei]     = True

    bm.free()

    mesh = obj.data

    # Overlay manually-edited values from the previous bake before we
    # stamp the computed arrays back. Radius uses a > 0 sentinel since
    # 0 is meaningless (and what Blender fills for newly added verts);
    # tilt has no sentinel so we preserve every existing entry.
    if props.preserve_radius:
        old = mesh.attributes.get("radius")
        if (old is not None and old.domain == 'POINT'
                and old.data_type == 'FLOAT'):
            prev = [0.0] * len(old.data)
            old.data.foreach_get("value", prev)
            for i in range(min(len(prev), n_v)):
                if prev[i] > 0.0:
                    radius[i] = prev[i]
    if props.preserve_tilt:
        old = mesh.attributes.get("tilt")
        if (old is not None and old.domain == 'POINT'
                and old.data_type == 'FLOAT'):
            prev = [0.0] * len(old.data)
            old.data.foreach_get("value", prev)
            tilt[:min(len(prev), n_v)] = prev[:n_v]

    values_map = {
        "branch_id":       edge_branch_id,
        "branch_depth":    edge_branch_depth,
        "is_branch_entry": edge_is_entry,
        "branch_t":        branch_t,
        "radius":          radius,
        "tilt":            tilt,
        "is_root":         is_root,
        "branch_base_x":   branch_base_x,
        "branch_base_y":   branch_base_y,
        "branch_base_z":   branch_base_z,
        "branch_top_z":    branch_top_z,
        "parent_junction_x": parent_junction_x,
        "parent_junction_y": parent_junction_y,
        "parent_junction_z": parent_junction_z,
        "is_underground":  is_underground,
        "has_parent":      has_parent,
    }
    for name, dtype, domain in _ATTR_SPEC:
        attr = _ensure_attribute(mesh, name, dtype, domain)
        # (one call per attribute: a Python loop per element was a third
        # of the bake)
        attr.data.foreach_set("value", values_map[name])


    unreachable_edges = sum(1 for bid in edge_branch_id if bid < 0)
    n_trunk  = sum(1 for b in branches if b["category"] == 'TRUNK')
    n_branch = sum(1 for b in branches if b["category"] == 'BRANCH')
    n_root   = sum(1 for b in branches if b["category"] == 'ROOT')
    msg = (f"Analyzed: {n_trunk} trunk + {n_branch} branch(es) + "
           f"{n_root} root(s), max depth {max_depth}.")
    if unreachable_edges:
        msg += f" {unreachable_edges} edge(s) unreachable from root."
    mesh.update()
    return msg


class ARANTOOLS_OT_TreeSetupBranchSkeleton(Operator):
    """Walk the skeleton from the stored root vertex, partition it into
branches (continuation chosen by smallest direction change at junctions;
upward edge at the root), and stamp branch_id / branch_depth / branch_t /
radius / tilt / is_root onto every reachable vertex. The root is the
single vertex designated via 'Set Root From Selection' — Setup never
reads the current selection. Run again after edits to re-analyze."""
    bl_idname  = "arantools.tree_setup_branch_skeleton"
    bl_label   = "Setup Branch Skeleton"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        if obj is None or obj.type != 'MESH' or obj.mode != 'EDIT':
            return False
        return get_root_vert_index(obj.data) is not None

    def execute(self, context):
        obj = active_obj(context)
        props = context.scene.arantools_tree_branch
        # The root is stored on the mesh as a single integer (custom prop
        # ROOT_VERT_KEY). We NEVER infer it from the current selection.
        stored = get_root_vert_index(obj.data)
        if stored is None:
            self.report({'ERROR'},
                        "No root vertex set. Select one and click "
                        "'Set Root From Selection'.")
            return {'CANCELLED'}
        bpy.ops.object.mode_set(mode='OBJECT')
        try:
            if not (0 <= stored < len(obj.data.vertices)):
                self.report({'ERROR'},
                            f"Stored root index {stored} is out of range "
                            f"(mesh has {len(obj.data.vertices)} verts). "
                            "Re-set the root.")
                return {'CANCELLED'}
            msg = bake_skeleton(obj, props, stored)
        finally:
            bpy.ops.object.mode_set(mode='EDIT')
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeClearBranchSkeleton(Operator):
    """Remove all branch-skeleton attributes from the active mesh
(EDGE: branch_id, branch_depth, is_branch_entry; POINT: branch_t, radius,
tilt, is_root, branch_base_z, branch_top_z, is_underground). Useful
before re-authoring from scratch."""
    bl_idname  = "arantools.tree_clear_branch_skeleton"
    bl_label   = "Clear Skeleton Attributes"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = active_obj(context)
        return obj is not None and obj.type == 'MESH'

    def execute(self, context):
        mesh = active_obj(context).data
        removed = 0
        for name, _dtype, _domain in _ATTR_SPEC:
            attr = mesh.attributes.get(name)
            if attr is not None:
                mesh.attributes.remove(attr)
                removed += 1
        self.report({'INFO'}, f"Removed {removed} attribute(s).")
        return {'FINISHED'}


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_TreeBranch_Props,
    ARANTOOLS_OT_TreeNewSkeleton,
    ARANTOOLS_OT_TreeSetRootFromSelection,
    ARANTOOLS_OT_TreeSelectRoot,
    ARANTOOLS_OT_TreeClearRoot,
    ARANTOOLS_OT_TreeEnsureTaperCurves,
    ARANTOOLS_OT_TreeSetupBranchSkeleton,
    ARANTOOLS_OT_TreeClearBranchSkeleton,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_tree_branch = bpy.props.PointerProperty(
        type=ARANTOOLS_TreeBranch_Props
    )
    # NOTE: we deliberately do NOT create the taper-curve node group here.
    # Blender disallows writes to bpy.data during addon registration; the
    # group is created lazily on first Setup run, or via the panel's
    # "Create Taper Curves" recovery button.


def unregister():
    del bpy.types.Scene.arantools_tree_branch
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
