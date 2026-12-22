bl_info = {
    "name": "Aran Tools",
    "author": "Aran",
    "version": (0, 2, 19),
    "blender": (3, 0, 0),
    "location": "View3D > Sidebar > Aran Tools",
    "description": "A collection of rigging, weight, organization, animation, and naming tools.",
    "category": "Rigging",
}

import bpy
from bpy.types import Panel

from . import rigging
from . import auto_weights
from . import animation
from . import inertia
from . import jiggle_wave
from . import serpentine
from . import mirror_anim
from . import cycle_tool
from . import ballistic
from . import ground_pass
from . import physics_pass
from . import cartoonize
from . import muscle_sim
from . import physics_preview
from . import pose_walk
from . import kimodo_motion
from . import stagger_anim
from . import naming
from . import weight_tools
from . import organization
from . import export
from . import baking
from . import island_flatten
from . import modifier_sync
from . import tree_inspect
from . import tree_branch
from . import tree_uv_geonode
from . import tree_tubes_geonode
from . import tree_blend_geonode
from . import tree_object
from . import tree_wood_gen
from . import tree_lod
from . import tree_data_only
from . import tree_palm_hair
from . import tree_debug
from . import tree_sculpt
from . import tree_rings
from . import tree_retopo
from . import primitive_buildings
from . import data_bake
from . import brick_damage
from . import edge_lining
from . import modeling_pie
from . import aran_engine
from . import scene_rescale
from . import texture_paint
from . import volume_paint
from . import skin_simulator
from . import ui_kit
from . import aran_rig
import importlib as _importlib
from . import feather_cards
_importlib.reload(feather_cards)
from . import feather_overlaps
_importlib.reload(feather_overlaps)
from . import feather_rig
_importlib.reload(feather_rig)
from . import feather_normals
_importlib.reload(feather_normals)
from . import feather_body_uv
_importlib.reload(feather_body_uv)


_PANEL_SPACE = 'VIEW_3D'
_PANEL_REGION = 'UI'
_PANEL_CATEGORY = 'Aran Tools'


# ============================================================================
# Main panel — single panel with icon tab switcher
# ============================================================================

class ARANTOOLS_OT_reload_addon(bpy.types.Operator):
    bl_idname = "arantools.reload_addon"
    bl_label = "Reload Addon"
    bl_description = "Reload Aran Tools, picking up any code changes without restarting Blender"

    def execute(self, context):
        import importlib
        import sys
        import addon_utils

        def do_reload():
            addon_utils.disable("arantools", default_set=False)
            # Reload submodules first, then the top-level package
            submod_names = sorted(
                k for k in sys.modules
                if k.startswith('arantools.')
            )
            for mod_name in submod_names:
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception as e:
                    print(f"[AranTools] reload warning – {mod_name}: {e}")
            if 'arantools' in sys.modules:
                try:
                    importlib.reload(sys.modules['arantools'])
                except Exception as e:
                    print(f"[AranTools] reload warning – arantools: {e}")

            addon_utils.enable("arantools", default_set=False)
            wm = getattr(bpy.context, "window_manager", None)
            if wm is not None:
                for win in wm.windows:
                    for area in win.screen.areas:
                        area.tag_redraw()

        bpy.app.timers.register(do_reload, first_interval=0.0)
        return {'FINISHED'}


# ============================================================================
# Tool registry  (id, name, description, tab, icon, draw-method name)
# ============================================================================

_TOOL_REGISTRY = [
    # (id, name, description, tab, icon, draw_method, is_small)
    # is_small=True: always expanded, no collapse toggle (for single-button tools)
    ('engine_level',      'Level',             'Send this scene to the running Aran Engine as Static Meshes and a level laid out exactly as here, and refresh it after changes', 'ENGINE', 'WORLD', '_draw_t_engine_level', True),
    ('engine_object',     'Object Export',     'How the selected objects arrive in Aran Engine: Export Mode (None, Auto, Self only) and Exclude from export', 'ENGINE', 'OBJECT_DATA', '_draw_t_engine_object', True),
    ('engine_send_list',  'Send List',         'Every object that will be sent to Aran Engine, with its Export Mode. Click one to select it; set every object to None to start from nothing and pick only what you want', 'ENGINE', 'PRESET', '_draw_t_engine_send_list', True),
    ('engine_collection', 'Collection Export', 'How the active collection arrives in Aran Engine: Auto, As asset or Ignore', 'ENGINE', 'OUTLINER_COLLECTION', '_draw_t_engine_collection', True),
    ('rescale_scene',  'Rescale Scene',          'Rescale everything in the scene by a factor: object positions and the mesh/data inside each object are scaled, while every object keeps its own Scale value. Location animation, light power and viewport framing follow along; modifiers are left as they are. Objects can be marked to skip the rescale', 'SCENE', 'FULLSCREEN_ENTER', '_draw_t_rescale_scene', True),
    ('edge_lining', 'Edge Lining', 'Create surface bands along marked edges and optionally place fasteners along them', 'MODELING', 'MOD_SOLIDIFY', '_draw_t_edge_lining', False),
    ('brick_damage',   'Brick Damage',           'Damage brick and stone walls with one appliable Geometry Nodes modifier. Every mesh island is a brick: random rotation/scale/offset, noise-width bevel and a global noise warp, then OCD 2.5.0\'s exact breakage as the cut', 'MODELING', 'MOD_EXPLODE', '_draw_t_brick_damage', False),
    ('aran_rig',       'Aran Rig',              'The in-house rigging system. Build a rig from parts (spine, arms, legs, custom bones and chains), place their guides in Edit, and the control rig is regenerated whenever something changes: animation, weights, shapes and your own constraints are kept. Groups replace bone collections and colours', 'ARANRIG', 'OUTLINER_OB_ARMATURE', '_draw_t_aran_rig', True),
    ('select_deform',  'Select Deform Bones',   'Select all bones with the Deform flag enabled',                                    'RIGGING',      'BONE_DATA',          '_draw_t_select_deform',  True),
    ('snap_bones',     'Snap Bones to Empties',  'In Armature Edit Mode, snap the selected bones\' joints to the closest visible empty in the scene', 'RIGGING', 'EMPTY_ARROWS',   '_draw_t_snap_bones',     False),
    ('auto_weights',   'Auto Weights (Selected)','Bind the selected mesh(es) to the armature with Blender\'s Automatic Weights, restricted to the selected bones and/or the selected mesh parts via checkboxes', 'RIGGING', 'MOD_VERTEX_WEIGHT', '_draw_t_auto_weights', False),
    ('feather_rigger', 'Feather Rigger',         'Auto-rig feather or hair mesh islands to bone chains',                            'RIGGING',      'OUTLINER_OB_CURVES', '_draw_t_feather_rigger', False),
    ('join_bind',      'Join & Bind',            'Join costume meshes and bind them to a character by transferring weights',         'RIGGING',      'MOD_DATA_TRANSFER',  '_draw_t_join_bind',      False),
    ('weight_pointer',   'Weight from Pointer',      'Bind mesh islands to bones via sharp edge or UV pointers — requires Auto-Rig Pro', 'RIGGING', 'CURVE_PATH',        '_draw_t_weight_pointer',   False),
    ('island_flatten',   'Flatten Island Weights',   'Average deform bone weights across each mesh island so the island bends as a rigid unit', 'RIGGING', 'MOD_SMOOTH', '_draw_t_island_flatten',   False),
    ('smart_transfer', 'Smart Weight Transfer',  'Copy vertex weights from a source mesh with interpolation options',               'RIGGING',       'MOD_DATA_TRANSFER',  '_draw_t_smart_transfer', False),
    ('sync_vgroups',   'Sync Vertex Groups',     'Add missing vertex groups from the armature to the active mesh',                  'RIGGING',       'GROUP_VERTEX',       '_draw_t_sync_vgroups',   True),
    ('unify_island',   'Unify Island Weights',   'Blend and unify vertex weights uniformly across UV islands',                      'RIGGING',       'SNAP_FACE',          '_draw_t_unify_island',   False),
    ('island_copy',    'Island Weight Copy',     'Copy weights from one mesh island to others using a base vertex reference',       'RIGGING',       'COPY_ID',            '_draw_t_island_copy',    False),
    ('contact_flood',  'Contact Weight Flooder', 'Flood vertex weights based on proximity or UV contact with a source object',      'RIGGING',       'PARTICLE_POINT',     '_draw_t_contact_flood',  False),
    ('island_rigid',   'Rigid Bind by Island',   'For each mesh island, assign weight 1.0 to the closest bone — a rigid bind where each island follows one bone', 'RIGGING', 'GROUP_BONE',     '_draw_t_island_rigid',   False),
    ('batch_rig',      'Batch Rig Transfer',     'Transfer rigs from a source collection to a target collection in bulk',           'SCENE', 'ARMATURE_DATA',      '_draw_t_batch_rig',      False),
    ('coll_baker',     'Collection Baker',       'Bake and rename meshes from one collection into another',                         'SCENE', 'RENDER_STILL',       '_draw_t_coll_baker',     False),
    ('mod_sync',       'Modifier Sync',          'Save a modifier stack from one object and copy or sync it to other objects',       'SCENE', 'MODIFIER',           '_draw_t_mod_sync',       False),
    ('match_bounds',   'Match Bounding Box',     'Move and scale selected objects to match the bounding box of the active object',  'SCENE', 'OBJECT_ORIGIN',      '_draw_t_match_bounds',   False),
    ('tree',           'Tree',                   'Select a skeleton drawn with vertices + edges and click Make Tree: branches are analyzed from the root (picked automatically) and the tubes, junction blending and UV/vertex-color encoding are added in one go. Recalculate after editing the skeleton; attach leaf meshes to the tree', 'TREE', 'OUTLINER_OB_CURVES', '_draw_t_tree', False),
    ('arp_export',     'ARP Batch Export',       'Export selected meshes as FBX files using Auto-Rig Pro naming conventions',       'EXPORT',       'EXPORT',             '_draw_t_arp_export',     False),
    ('export_sets',    'ARP Export Sets',        'Group meshes into named sets and batch-export each as its own FBX via Auto-Rig Pro. Overwrites existing files', 'EXPORT', 'GROUP',          '_draw_t_export_sets',    False),
    ('normal_bake',    'Normal Map Baker',       'Scan for <name> / <name>_High mesh pairs and bake a tangent-space normal map onto each low mesh, writing a PNG per texture to a folder. Selected-to-active or from-multires; per-object, by-material, or manual groups. Restores the scene afterward', 'BAKING', 'NORMALS_FACE', '_draw_t_normal_bake', False),
    ('multires_setup', 'Multires from High Poly','Add a Multires modifier to each low mesh, subdivide it, and shrinkwrap the detail onto the matching high mesh — baking the high-poly shape into the multires for a clean from-multires normal bake', 'BAKING', 'MOD_MULTIRES', '_draw_t_multires_setup', False),
    ('seq_namer',      'Object Sequence Namer',  'Name selected objects as a numbered sequence (e.g. Monkey_01, Monkey_02), filling gaps and respecting existing names', 'SCENE', 'LINENUMBERS_ON', '_draw_t_seq_namer', False),
    ('bone_renamer',   'Bone Renamer',           'Rename bones using a custom token-based format string with auto-counters',        'SCENE',       'SORTALPHA',          '_draw_t_bone_renamer',   False),
    ('anim_org',       'Animation Organization', 'Manage an armature\'s actions: list, create (with Fake User), and auto-set the timeline from a "_NNN" duration suffix', 'ANIMATION', 'ACTION',           '_draw_t_anim_org',       False),
    ('cycle_tool',     'Cycle Tool',             'Build looping run/walk cycles from a few settings: feet, hips, spine, neck, tail and toes, written as minimal keys. Yellow dots mark settings that make the motion jerky (hover them)', 'ANIMATION', 'CON_FLOOR', '_draw_t_cycle_tool', False),
    ('ballistic',      'Physics Pass',           'Make a rough keyed animation physical. Muscle Sim (default): a body with masses and muscles performs your keys - Stiffness, Wobble, per body part; loose parts lag and wobble, landings load the legs, jumps fly on their own momentum, loops come back seamless (Auto-Rig Pro bipeds). Quick: only the hips - balance point over the feet, no falling faster than gravity, jumps on a gravity arc with constant spin. Hover Frames: frames where something else holds the body up (thrusters) keep their keys and timing. Each animation keeps its own settings. One button, runs in the background (Esc cancels); the original is kept and can be restored', 'ANIMATION', 'PHYSICS', '_draw_t_ballistic', False),
    ('kimodo',         'Prompt to Animation (Kimodo)', 'Type what the character should do and get the motion on your Auto-Rig Pro rig as a new action. Uses NVIDIA Kimodo text-to-motion running as a local server in its own Python (needs an NVIDIA GPU); the motion is retargeted onto the ARP FK controls automatically. Can also retarget a Kimodo BVH file', 'ANIMATION', 'ARMATURE_DATA', '_draw_t_kimodo', False),
    ('pose_walk',      'Pose to Pose',           'Walk between a few key poses: key the whole character in some poses anywhere on the floor (a T pose here, an arms-up pose 6 m away, a turned pose back at the start) and this fills the frames between with steps, turns, arm swing and weight shift, then runs the Physics Pass body on it. The poses are kept and can be restored', 'ANIMATION', 'MOD_DASH', '_draw_t_pose_walk', False),
    ('cartoonize',     'Cartoonize',             'Make keyed animation snappier with one slider: poses hold longer, the moves between them get quicker, each big move leaves fast and settles slowly into the next pose (exponential ease). Optional anticipation and overshoot. The original is kept and can be restored', 'ANIMATION', 'IPO_EXPO', '_draw_t_cartoonize', False),
    ('spring_smooth',  'Spring Smooth Curves',   'Damped-spring resample of selected pose bones\' transform curves. Smooths motion between keyframes while preserving stop points', 'ANIMATION', 'IPO_BOUNCE',     '_draw_t_spring_smooth',  False),
    ('inertia_fix',    'Inertia Fix',            'Weighted inertia that moves your existing keys and re-aims handles instead of baking samples. Loop-aware', 'ANIMATION', 'FORCE_DRAG', '_draw_t_inertia_fix', False),
    ('jiggle_bake',    'Jiggle Bake (Loop)',     'Simulate jiggle physics on chosen bones over the scene frame range and bake a seamless loop. Every run restarts from the original animation', 'ANIMATION', 'FORCE_HARMONIC', '_draw_t_jiggle_bake', False),
    ('wave_bake',      'Serpentine Wave (Chain)', 'Looping wave travelling along a bone chain, head to tail (up-down, side-to-side, twist). Reads an existing serpentine into settings; New Version makes editable variants', 'ANIMATION', 'MOD_WAVE', '_draw_t_wave_bake', False),
    ('mirror_anim',    'Mirror Animation',       'Copy the keys of the selected bones onto their mirror bones (.L/.R, _l/_r). Keys and handles are copied, not resampled', 'ANIMATION', 'MOD_MIRROR', '_draw_t_mirror_anim', False),
    ('noise_bones',    'Noise on Bones',         'Add procedural noise FCurve modifiers to pose bones for organic motion',          'ANIMATION',    'FORCE_TURBULENCE',   '_draw_t_noise_bones',    False),
    ('stagger_anim',   'Staggered Animation',    'Offset the keys of each selected bone (Pose Mode) or object (Object Mode) one step more than the last, for a ripple / follow-through effect', 'ANIMATION', 'NLA_PUSHDOWN', '_draw_t_stagger_anim', False),
    ('anim_loop',      'Animation Loop Tools',   'Tools for looping animations', 'ANIMATION', 'FILE_REFRESH', '_draw_t_anim_loop', False),
    ('decal_projector', 'Texture Projector',     'Project one or more textures from a projector plane onto receiver meshes and bake them into target images.', 'BAKING', 'IMAGE_PLANE', '_draw_t_decal_projector', False),
    ('tree_rings',     'Wood Ring Spiral',       'Generate a randomizable growth-ring spiral between an inner and an outer shape. The spiral winds from inner to outer and never crosses the outer boundary, even when rings overlap. Great for wood-grain texture sources', 'TREE', 'FORCE_VORTEX', '_draw_t_tree_rings', False),
    ('primitive_buildings', 'Primitive Buildings Tool', 'Takes selected meshes, duplicates, joins, Smart UV projects, rotates islands to align wood grain to longest 3D bounding box edge, and separates UVs into quadrants by material', 'MODELING', 'MESH_CUBE', '_draw_t_primitive_buildings', False),
    ('tree_retopo',    'Branch Retopo (Sweep)',  'Auto-retopologise an organic branch/tree sculpt into clean quad cylinders with cylinder UVs. Detect an editable centerline skeleton (finds the cylinders / branch splits), then generate surface-fitted rings with smooth junctions. SpeedTree-style clean cage; fine bark detail goes to the Normal Map Baker', 'TREE', 'MESH_CYLINDER', '_draw_t_tree_retopo', False),
    ('feather_cards',  'Feather Object Generator', 'Author feathers as an edge-only mesh with per-edge mesh selection & direction and per-vertex radius, tilt, and smoothing metadata — generated in pure Python without Geometry Nodes', 'HAIRCARDS', 'STRANDS', '_draw_t_feather_cards', False),
    ('body_uv',        'Body UV Transfer',         'Transfer a Body Mesh UV map onto a second UV channel on any selected feather/fur/card mesh(es), keeping exact geometry, vertex weights, and UV0 untouched', 'HAIRCARDS', 'UV', '_draw_t_body_uv', False),
    ('texture_paint',  'Texture Paint',            'Paint multiple textures, enter/exit Texture Paint mode with a temporary Base Color preview that never affects renders, and export edited textures to a folder', 'TEXPAINT', 'TPAINT_HLT', '_draw_t_texture_paint', False),
    ('volume_paint',   'Volume Paint',             'Paint mask values or colors onto a texture and UVMap using 3D volume objects (cubes, spheres, or any closed mesh) with a smooth falloff slider', 'TEXPAINT', 'CUBE', '_draw_t_volume_paint', False),
    ('skin_simulator', 'Skin Simulator',           'Simulate bird skins by swapping all shader Image Texture nodes marked with a node name/label like SKIN in one click', 'SKINS', 'SHADING_RENDERED', '_draw_t_skin_simulator', False),
    ('vcol_flow',      'Vertex Color Flow',      'Bake the tangents of a drawn curve (one or many splines) into a vertex color on a mesh, as a flow direction. Smoothable, with a moving-arrow debug view that reads the vertex color', 'BAKING', 'GROUP_VCOL', '_draw_t_vcol_flow', False),
]

# Every tool has an "open" flag: its tile in the N-panel, its fold when pinned.
_OPEN_TOOL_IDS = [entry[0] for entry in _TOOL_REGISTRY]


class ARANTOOLS_OT_clear_search(bpy.types.Operator):
    bl_idname = "arantools.clear_search"
    bl_label = "Clear Search"
    bl_description = "Clear the tool search filter"

    def execute(self, context):
        context.scene.arantools_search = ""
        return {'FINISHED'}


# ============================================================================
# Sections  (id, label, icon, colour icon, enum number)
# ============================================================================
# The enum numbers are the ones the old 14 tabs used, so a saved file opens
# on the same section when it still exists.

_SECTIONS = [
    ('MODELING',  'Modeling',      'EDITMODE_HLT',       'COLORSET_10_VEC', 11),
    ('ARANRIG',   'Aran Rig',      'OUTLINER_OB_ARMATURE', 'COLORSET_06_VEC', 17),
    ('RIGGING',   'Rig & Weights', 'ARMATURE_DATA',      'COLORSET_11_VEC', 0),
    ('HAIRCARDS', 'Feathers',      'STRANDS',            'COLORSET_01_VEC', 9),
    ('ANIMATION', 'Animation',     'ANIM',               'COLORSET_05_VEC', 6),
    ('TREE',      'Trees',         'OUTLINER_OB_CURVES', 'COLORSET_04_VEC', 7),
    ('BAKING',    'Bake',          'NORMALS_FACE',       'COLORSET_09_VEC', 4),
    ('TEXPAINT',  'Texture Paint', 'TPAINT_HLT',         'COLORSET_15_VEC', 15),
    ('SKINS',     'Skins',         'SHADING_RENDERED',   'COLORSET_02_VEC', 16),
    ('EXPORT',    'Export',        'EXPORT',             'COLORSET_12_VEC', 3),
    ('SCENE',     'Scene',         'SCENE_DATA',         'COLORSET_14_VEC', 13),
    ('ENGINE',    'Aran Engine',   'WORLD',              'COLORSET_03_VEC', 14),
]
_SECTION_INFO = {s[0]: s for s in _SECTIONS}
_TAB_VALUES = tuple(s[0] for s in _SECTIONS)

_TOOL_BY_ID = {t[0]: t for t in _TOOL_REGISTRY}

# ── The N-panel: 12 sections, tools as tiles ─────────
# The N-panel used to have 17 tabs of its own. A tab remembered from then
# opens the section its tools moved to.
_OLD_TABS = {
    'WEIGHT': 'RIGGING', 'ORGANIZATION': 'SCENE', 'NAMING': 'SCENE',
    'EXTRAS': 'TREE', 'DATABAKE': 'BAKING', 'ARANENGINE': 'ENGINE',
}

# Tiles of a section, in named groups. Tools of the section that are in no
# group follow under "More", so a new tool always shows up.
_SECTION_GROUPS = {
    'RIGGING': [
        ('Bind', ['auto_weights', 'smart_transfer', 'join_bind', 'island_rigid',
                  'feather_rigger', 'weight_pointer']),
        ('Weights', ['island_flatten', 'unify_island', 'island_copy', 'contact_flood',
                     'sync_vgroups']),
        ('Bones', ['select_deform', 'snap_bones']),
    ],
    'ANIMATION': [
        ('Make Motion', ['cycle_tool', 'pose_walk', 'wave_bake', 'kimodo']),
        ('Polish', ['ballistic', 'cartoonize', 'spring_smooth', 'inertia_fix',
                    'jiggle_bake', 'noise_bones', 'stagger_anim']),
        ('Manage', ['anim_org', 'mirror_anim', 'anim_loop']),
    ],
    'SCENE': [
        ('Scene', ['rescale_scene', 'match_bounds', 'mod_sync']),
        ('Collections', ['batch_rig', 'coll_baker']),
        ('Naming', ['seq_namer', 'bone_renamer']),
    ],
}

# Short names for the tiles (two per row in a narrow sidebar).
_TILE_NAMES = {
    'auto_weights': "Auto Weights", 'smart_transfer': "Smart Transfer",
    'island_rigid': "Rigid by Island", 'weight_pointer': "From Pointer",
    'island_flatten': "Flatten Islands", 'unify_island': "Unify Islands",
    'island_copy': "Island Copy", 'contact_flood': "Contact Flood",
    'sync_vgroups': "Sync Groups", 'select_deform': "Select Deform",
    'snap_bones': "Snap to Empties", 'anim_org': "Actions",
    'spring_smooth': "Spring Smooth", 'jiggle_bake': "Jiggle Bake",
    'wave_bake': "Serpentine Wave", 'anim_loop': "Loop Tools",
    'mirror_anim': "Mirror Anim", 'batch_rig': "Batch Rig",
    'match_bounds': "Match Bounds", 'seq_namer': "Sequence Namer",
    'coll_baker': "Collection Baker", 'normal_bake': "Normal Baker",
    'multires_setup': "Multires Setup", 'decal_projector': "Texture Projector",
    'vcol_flow': "Vertex Flow", 'tree_rings': "Ring Spiral",
    'tree_retopo': "Branch Retopo", 'primitive_buildings': "Buildings",
    'arp_export': "Batch Export", 'export_sets': "Export Sets",
    'feather_cards': "Feather Objects", 'body_uv': "Body UV",
    'engine_object': "Object", 'engine_collection': "Collection",
    'kimodo': "Prompt to Anim", 'stagger_anim': "Stagger",
}

def npanel_tab(scene):
    """The N-panel's section."""
    v = getattr(scene, 'arantools_active_tab', '')
    return v if v in _SECTION_INFO else 'HAIRCARDS'


def section_groups(section):
    """[(group name or "", [tool, ...])]: the tiles of a section."""
    tools = tools_in(section)
    groups = _SECTION_GROUPS.get(section)
    if not groups:
        return [("", tools)]
    by_id = {t[0]: t for t in tools}
    out, seen = [], set()
    for name, ids in groups:
        ts = [by_id[i] for i in ids if i in by_id]
        seen.update(t[0] for t in ts)
        if ts:
            out.append((name, ts))
    rest = [t for t in tools if t[0] not in seen]
    if rest:
        out.append(("More", rest))
    return out


def npanel_tools(section):
    return [t for _name, ts in section_groups(section) for t in ts]


def tools_in(section):
    return [t for t in _TOOL_REGISTRY if t[3] == section]


def tools_matching(search):
    return [t for t in _TOOL_REGISTRY
            if search in t[1].lower() or search in t[2].lower()]


def draw_tool(tool, layout, context):
    """Draw one tool's UI into layout (N-panel). The layout is wrapped so
    the stock icons inside the tool come out as our own (ui_kit.IconLayout)."""
    getattr(_TOOL_DRAWS, tool[5])(ui_kit.wrap_layout(layout), context)


def tool_open(scene, tool_id):
    return bool(getattr(scene, f'arantools_open_{tool_id}', False))


def _redraw_all(context):
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            area.tag_redraw()


# ── Tools pinned to the N-panel (the artist's own pick, kept across files) ──

_PINS = [None]


def _pins_file():
    import os
    return os.path.join(bpy.utils.user_resource('CONFIG'), "arantools_npanel_pins.json")


def npanel_pins():
    """Ids of the tools the artist pinned to the N-panel, in pin order."""
    if _PINS[0] is None:
        import json
        try:
            with open(_pins_file(), encoding="utf-8") as fh:
                pins = [t for t in json.load(fh).get("pins", []) if t in _TOOL_BY_ID]
        except (OSError, ValueError, AttributeError):
            pins = []
        _PINS[0] = pins
    return _PINS[0]


def npanel_pinned(scene, tool_id):
    return tool_id in npanel_pins()


class ARANTOOLS_OT_npanel_pin(bpy.types.Operator):
    """Pin this tool to the 3D view's N-panel: pinned tools are listed on top of the Aran Tools tab, whatever section is open. Click again to unpin"""
    bl_idname = "arantools.npanel_pin"
    bl_label = "Pin to N-panel"
    bl_options = {'INTERNAL'}

    tool: bpy.props.StringProperty(options={'HIDDEN'})

    def execute(self, context):
        import json
        pins = npanel_pins()
        if self.tool in pins:
            pins.remove(self.tool)
        elif self.tool in _TOOL_BY_ID:
            pins.append(self.tool)
        try:
            with open(_pins_file(), "w", encoding="utf-8") as fh:
                json.dump({"pins": pins}, fh)
        except OSError:
            pass
        _redraw_all(context)
        return {'FINISHED'}


class ARANTOOLS_OT_npanel_collapse_all(bpy.types.Operator):
    """Close every tool of the N-panel"""
    bl_idname = "arantools.npanel_collapse_all"
    bl_label = "Close All Tools"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        scene = context.scene
        for tool_id in _OPEN_TOOL_IDS:
            prop = f'arantools_open_{tool_id}'
            if getattr(scene, prop, False):
                setattr(scene, prop, False)
        for area in context.screen.areas:
            area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_npanel_section(bpy.types.Operator):
    bl_idname = "arantools.npanel_section"
    bl_label = "Section"
    bl_options = {'INTERNAL'}

    section: bpy.props.StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        info = _SECTION_INFO.get(properties.section)
        if info is None:
            return "Section"
        names = ", ".join(t[1] for t in tools_in(info[0]))
        return f"{info[1]}: {names}"

    def execute(self, context):
        if self.section not in _SECTION_INFO:
            return {'CANCELLED'}
        context.scene.arantools_active_tab = self.section
        _redraw_all(context)
        return {'FINISHED'}


class ARANTOOLS_OT_npanel_tool(bpy.types.Operator):
    bl_idname = "arantools.npanel_tool"
    bl_label = "Open Tool"
    bl_options = {'INTERNAL'}

    tool: bpy.props.StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        t = _TOOL_BY_ID.get(properties.tool)
        if t is None:
            return "Open this tool"
        return (f"{t[1]}: {t[2]}.\n"
                "Click: open this tool (the one that was open closes; "
                "click it again to close it)")

    def execute(self, context):
        t = _TOOL_BY_ID.get(self.tool)
        if t is None:
            return {'CANCELLED'}
        scene = context.scene
        prop = f'arantools_open_{t[0]}'
        opening = not getattr(scene, prop, False)
        # One tool open per section. The flags stay set when the section
        # changes, so coming back shows the tool that was last used there.
        if opening:
            for other in tools_in(t[3]):
                if other[0] == t[0]:
                    continue
                oprop = f'arantools_open_{other[0]}'
                if getattr(scene, oprop, False):
                    setattr(scene, oprop, False)
        setattr(scene, prop, opening)
        _redraw_all(context)
        return {'FINISHED'}


class ARANTOOLS_OT_tool_help(bpy.types.Operator):
    bl_idname = "arantools.tool_help"
    bl_label = "About This Tool"
    bl_options = {'INTERNAL'}

    tool: bpy.props.StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        t = _TOOL_BY_ID.get(properties.tool)
        return t[2] if t is not None else "What this tool does"

    def execute(self, context):
        t = _TOOL_BY_ID.get(self.tool)
        if t is None:
            return {'CANCELLED'}
        lines = ui_kit.wrap(t[2])

        def draw(menu, _context):
            for line in lines:
                menu.layout.label(text=line)

        kw = ui_kit.ikw(t[0], t[4])
        if 'icon' in kw:
            context.window_manager.popup_menu(draw, title=t[1], icon=kw['icon'])
        else:
            context.window_manager.popup_menu(draw, title=t[1])
        return {'FINISHED'}


class ARANTOOLS_PT_main(Panel):
    bl_label = "Aran Tools"
    bl_idname = "ARANTOOLS_PT_main"
    bl_space_type = _PANEL_SPACE
    bl_region_type = _PANEL_REGION
    bl_category = _PANEL_CATEGORY

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # ── Search box ────────────────────────────────────────────────────
        row = layout.row(align=True)
        row.prop(scene, 'arantools_search', text="", icon='VIEWZOOM')
        if scene.arantools_search:
            row.operator("arantools.clear_search", text="", icon='X')
        ui_kit.op(row, "arantools.npanel_collapse_all", "", 'a_close', 'TRIA_RIGHT')
        ui_kit.op(row, "arantools.reload_addon", "", 'a_refresh', 'FILE_REFRESH')

        search = scene.arantools_search.strip().lower()
        if search:
            self._draw_search(layout, scene, context, search)
            return

        # ── Active section name, then the section column at the top left ──
        active = npanel_tab(scene)
        sec = _SECTION_INFO[active]
        layout.label(text=sec[1], **ui_kit.section_ikw(sec))
        main_row = layout.row()
        strip = main_row.column(align=True)
        strip.scale_x = ui_kit.STRIP_SCALE
        strip.scale_y = ui_kit.STRIP_SCALE
        for s_ in _SECTIONS:
            strip.operator("arantools.npanel_section", text="", depress=(s_[0] == active),
                           **ui_kit.section_ikw(s_)).section = s_[0]
        layout = main_row.column()

        # ── Pinned tools first, whatever the section ──────────────────────
        pins = [_TOOL_BY_ID[t] for t in npanel_pins() if t in _TOOL_BY_ID]
        if pins:
            ui_kit.label(layout, "Pinned", 'a_pin_on', 'SOLO_ON')
            for tool in pins:
                box, expanded = self._section(layout, scene, tool, pinned=True)
                if expanded:
                    draw_tool(tool, box, context)
            layout.separator()
        pinned_ids = {t[0] for t in pins}

        if pins:
            layout.label(text=sec[1], **ui_kit.section_ikw(sec))
        groups = [(name, [t for t in ts if t[0] not in pinned_ids])
                  for name, ts in section_groups(active)]
        tools = [t for _name, ts in groups for t in ts]
        if not tools:
            if pinned_ids:
                layout.label(text="Every tool of this section is pinned above.")
            return

        # A section of one tool, or of small tools only: no tiles, all drawn.
        if len(tools) == 1 or all(t[6] for t in tools):
            for tool in tools:
                box = layout.box()
                if len(tools) > 1:      # one tool: the section title names it
                    ui_kit.tool_header(box, tool, close=False)
                draw_tool(tool, box, context)
            return

        # ── Tool tiles ────────────────────────────────────────────────────
        col = layout.column(align=True)
        for name, ts in groups:
            if not ts:
                continue
            if name:
                sub = col.row()
                sub.enabled = False
                sub.label(text=name)
            grid = col.grid_flow(row_major=True, columns=2, even_columns=True,
                                 even_rows=True, align=True)
            grid.scale_y = 1.15
            for tool in ts:
                grid.operator("arantools.npanel_tool",
                              text=_TILE_NAMES.get(tool[0], tool[1]),
                              depress=tool_open(scene, tool[0]),
                              **ui_kit.tool_ikw(tool)).tool = tool[0]
            col.separator(factor=0.6)

        # ── The open tool(s) ──────────────────────────────────────────────
        opened = [t for t in tools if tool_open(scene, t[0])][:1]   # one at a time
        if not opened:
            row = layout.row()
            row.enabled = False
            row.label(text="Pick a tool above.")
        for tool in opened:
            box = layout.box()
            ui_kit.tool_header(box, tool)
            draw_tool(tool, box, context)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _section(self, layout, scene, tool, pinned=False):
        """A folding box for one tool (pinned tools, search results).
        Returns (box, is_expanded). Small tools have no fold."""
        tool_id, label, is_small = tool[0], tool[1], tool[6]
        box = layout.box()
        row = box.row(align=True)
        if is_small:
            expanded = True
        else:
            prop_name = f'arantools_open_{tool_id}'
            expanded = getattr(scene, prop_name, True)
            row.prop(scene, prop_name, text="",
                     icon='TRIA_DOWN' if expanded else 'TRIA_RIGHT', emboss=False)
        row.label(text=label, **ui_kit.tool_ikw(tool))
        sub = row.row(align=True)
        sub.alignment = 'RIGHT'
        ui_kit.op(sub, "arantools.tool_help", "", 'a_help', 'QUESTION', emboss=False).tool = tool_id
        is_pinned = pinned or npanel_pinned(scene, tool_id)
        ui_kit.op(sub, "arantools.npanel_pin", "", 'a_pin_on' if is_pinned else 'a_pin',
                  'SOLO_ON' if is_pinned else 'SOLO_OFF', emboss=False).tool = tool_id
        return box, expanded

    def _draw_search(self, layout, scene, context, search):
        """Draw filtered tools from all sections matching the search term."""
        order = [s[0] for s in _SECTIONS]
        tools = sorted(tools_matching(search),
                       key=lambda t: order.index(t[3]) if t[3] in order else len(order))
        current = None
        for tool in tools:
            if tool[3] != current:
                current = tool[3]
                sec = _SECTION_INFO.get(current)
                if sec is not None:
                    layout.label(text=sec[1], **ui_kit.section_ikw(sec))
            box, expanded = self._section(layout, scene, tool)
            if expanded:
                draw_tool(tool, box, context)
        if not tools:
            layout.label(text="No tools match your search.", icon='INFO')


class _ToolDraws:
    """Every tool's UI, as  _draw_t_<tool>(layout, context).

    Not a Panel: the N-panel draws them through draw_tool()."""


    def _draw_t_engine_level(self, layout, context):
        aran_engine.draw_level(layout, context)

    def _draw_t_engine_object(self, layout, context):
        aran_engine.draw_object(layout, context)

    def _draw_t_engine_collection(self, layout, context):
        aran_engine.draw_collection(layout, context)

    def _draw_t_engine_send_list(self, layout, context):
        aran_engine.draw_send_list(layout, context)

    # ── Rig & Weights ─────────────────────────────────────────────────────────
    # Every tool: "what is missing" chips, settings, then one main button.

    @staticmethod
    def _active_mesh(context):
        obj = context.active_object
        return obj if obj is not None and obj.type == 'MESH' else None

    def _draw_t_select_deform(self, layout, context):
        obj = context.active_object
        has_arm = obj is not None and obj.type == 'ARMATURE'
        ui_kit.chips(layout, [("Armature active" if has_arm else "Select an armature", has_arm)])
        ui_kit.primary(layout, "arantools.select_deform_bones", None,
                       'select_deform', 'BONE_DATA')

    def _draw_t_snap_bones(self, layout, context):
        props = context.scene.arantools_snap_bones
        obj = context.active_object
        in_edit = (obj is not None and obj.type == 'ARMATURE'
                   and obj.mode == 'EDIT')
        ui_kit.chips(layout, [("Armature in Edit Mode" if in_edit
                               else "Enter Armature Edit Mode", in_edit)])

        col = layout.column(align=True)
        col.prop(props, "snap_mode", text="Snap")
        col.separator()
        col.prop(props, "use_max_distance")
        sub = col.row(align=True)
        sub.enabled = props.use_max_distance
        sub.prop(props, "max_distance")

        ui_kit.primary(layout, "arantools.snap_bones_to_empties", "Snap to Nearest Empty",
                       'snap_bones', 'SNAP_ON', enabled=in_edit)

    def _draw_t_auto_weights(self, layout, context):
        props = context.scene.arantools_auto_weights

        sel = context.selected_objects
        meshes = [o for o in sel if o.type == 'MESH']
        armature = auto_weights.resolve_armature(context, meshes)

        ui_kit.chips(layout, [
            (f"{len(meshes)} mesh(es) selected" if meshes else "Select mesh(es)", bool(meshes)),
            (armature.name if armature is not None else "Armature or rigged mesh",
             armature is not None),
        ])

        col = layout.column(align=True)
        ui_kit.heading(col, "Scope", None, 'FILTER')
        col.prop(props, "only_selected_bones")
        col.prop(props, "only_selected_verts")
        col.separator()
        col.prop(props, "contrast", slider=True)

        ui_kit.primary(layout, "arantools.auto_weights_selected", "Auto Weights",
                       'auto_weights', 'MOD_VERTEX_WEIGHT',
                       enabled=bool(meshes) and armature is not None)

        box = layout.box()
        bcol = box.column(align=True)
        ui_kit.heading(bcol, "Remove Groups by Name", 'a_trash', 'GROUP_VERTEX')
        bcol.prop(props, "remove_filter", text="Contains")
        bcol.operator("arantools.remove_weight_groups",
                      text="Remove + Renormalize", icon='TRASH')

    def _draw_t_feather_rigger(self, layout, context):
        fr = context.scene.arantools_feather_rig
        has_arm = fr.target_armature is not None
        items = [("Armature picked" if has_arm else "Pick the armature", has_arm)]
        if fr.weight_method == 'ARP':
            has_arp = hasattr(bpy.ops, "arp") and hasattr(bpy.ops.arp, "bind_to_rig")
            items.append(("Auto-Rig Pro" if has_arp else "Needs Auto-Rig Pro", has_arp))
        ui_kit.chips(layout, items)

        col = layout.column(align=True)
        col.prop(fr, "target_armature")
        col.separator()
        ui_kit.heading(col, "Matching", None, 'CON_TRACKTO')
        col.prop(fr, "pointer_method", text="Island Pointer")
        col.prop(fr, "bone_target", text="Measure to")
        col.separator()
        ui_kit.heading(col, "Weighting", None, 'MOD_VERTEX_WEIGHT')
        col.prop(fr, "weight_method", text="Method")
        col.prop(fr, "chain_length")
        col.prop(fr, "exclusive_chains")
        col.separator()
        ui_kit.heading(col, "Bone Filters", None, 'FILTER')
        col.prop(fr, "use_selected_only")
        col.prop(fr, "filter_include", text="Include")
        col.prop(fr, "filter_exclude", text="Exclude")

        ui_kit.primary(layout, "arantools.rig_feathers", None,
                       'feather_rigger', 'AUTO', enabled=has_arm)

    def _draw_t_join_bind(self, layout, context):
        props = context.scene.arantools_adv_rigging
        joinable = sum(1 for o in context.selected_objects
                       if o.type in {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'})
        mesh = self._active_mesh(context)

        box = layout.box()
        col = box.column(align=True)
        ui_kit.heading(col, "1  Join", None, 'OBJECT_DATAMODE')
        ui_kit.chips(col, [(f"{joinable} costume mesh(es) selected" if joinable
                            else "Select the costume meshes", bool(joinable))])
        col.prop(props, "target_collection", text="Output Collection")
        ui_kit.primary(col, "arantools.join_targets", "Join Selected into One Mesh",
                       'join_bind', 'OBJECT_DATAMODE', enabled=bool(joinable))

        box = layout.box()
        col = box.column(align=True)
        ui_kit.heading(col, "2  Bind", None, 'ARMATURE_DATA')
        ui_kit.chips(col, [
            ("Joined mesh active" if mesh else "Make the joined mesh active", bool(mesh)),
            ("Rigged body picked" if props.source_mesh else "Pick the rigged body",
             bool(props.source_mesh)),
        ])
        col.prop(props, "source_mesh", text="Rigged Body")
        col.prop(props, "mapping_method", text="Vertex Mapping")
        ui_kit.primary(col, "arantools.bind_and_transfer", "Bind & Copy Weights",
                       'a_run', 'ARMATURE_DATA')

    def _draw_t_weight_pointer(self, layout, context):
        props = context.scene.arantools_adv_rigging
        col = layout.column(align=True)
        col.prop(props, "sharp_edge_pointer_method", text="Pointer By")
        col.prop(props, "chain_length")
        ui_kit.primary(layout, "arantools.weight_from_pointer", None,
                       'weight_pointer', 'CURVE_PATH')
        layout.operator("arantools.direct_arp_bind", icon='LINKED')

    def _draw_t_island_flatten(self, layout, context):
        props = context.scene.arantools_island_flatten
        col = layout.column(align=True)
        col.prop(props, "blend", slider=True)
        col.prop(props, "only_selected")
        ui_kit.primary(layout, "arantools.island_flatten_weights", None,
                       'island_flatten', 'MOD_SMOOTH')

    def _draw_t_smart_transfer(self, layout, context):
        props = context.scene.arantools_smart_transfer
        has_src = props.source_mesh is not None
        ui_kit.chips(layout, [("Source picked" if has_src else "Pick the source mesh", has_src)])
        col = layout.column(align=True)
        col.prop(props, "source_mesh")
        col.prop(props, "interp_mode", text="")
        col.prop(props, "clean_empty")
        ui_kit.primary(layout, "arantools.smart_weight_transfer", None,
                       'smart_transfer', 'ARMATURE_DATA')

    def _draw_t_sync_vgroups(self, layout, context):
        mesh = self._active_mesh(context)
        has_arm = mesh is not None and any(
            m.type == 'ARMATURE' and m.object for m in mesh.modifiers)
        ui_kit.chips(layout, [
            ("Mesh active" if mesh else "Select a mesh", bool(mesh)),
            ("Has an armature" if has_arm else "Mesh needs an armature", has_arm),
        ])
        ui_kit.primary(layout, "arantools.sync_vertex_groups", None,
                       'sync_vgroups', 'FILE_REFRESH')

    def _draw_t_unify_island(self, layout, context):
        props = context.scene.arantools_unify_weights
        mesh = self._active_mesh(context)
        ok = mesh is not None and bool(mesh.vertex_groups)
        ui_kit.chips(layout, [("Weighted mesh active" if ok
                               else "Select a mesh with vertex groups", ok)])
        col = layout.column(align=True)
        col.prop(props, "blend", slider=True)
        col.prop(props, "only_selected")
        ui_kit.primary(layout, "arantools.unify_island_weights", None,
                       'unify_island', 'FULLSCREEN_ENTER')

    def _draw_t_island_copy(self, layout, context):
        props = context.scene.arantools_island_copy
        mesh = self._active_mesh(context)
        ui_kit.chips(layout, [("Mesh active" if mesh else "Select a mesh", bool(mesh))])
        col = layout.column(align=True)
        col.prop(props, "base_vertex_method", text="Base By")
        if props.base_vertex_method == 'ATTRIBUTE':
            col.prop(props, "base_attribute_name")
        col.prop(props, "blend_factor", slider=True)
        col.prop(props, "only_selected")
        ui_kit.primary(layout, "arantools.island_weight_copy", None,
                       'island_copy', 'FORWARD')

    def _draw_t_contact_flood(self, layout, context):
        props = context.scene.arantools_contact_flood
        has_src = props.source is not None
        ui_kit.chips(layout, [("Source picked" if has_src else "Pick the source object", has_src)])
        col = layout.column(align=True)
        col.prop(props, "source")
        col.prop(props, "blend", slider=True)
        col.prop(props, "use_selection")
        col.prop(props, "use_uv")
        if props.use_uv:
            sub = col.box()
            sub.prop(props, "uv_name")
            row = sub.row(align=True)
            row.prop(props, "uv_axis", expand=True)
            row.prop(props, "uv_direction", expand=True)
        ui_kit.primary(layout, "arantools.contact_flood", None,
                       'contact_flood', 'DRIVER_DISTANCE')

    def _draw_t_island_rigid(self, layout, context):
        props = context.scene.arantools_island_rigid
        mesh = self._active_mesh(context)
        ui_kit.chips(layout, [("Mesh active" if mesh else "Select a mesh", bool(mesh))])
        col = layout.column(align=True)
        col.prop(props, "armature")
        col.separator()
        col.prop(props, "measure", text="")
        col.prop(props, "deform_only")
        col.prop(props, "only_selected")
        col.prop(props, "bind_to_armature")
        ui_kit.primary(layout, "arantools.island_rigid_bind", None,
                       'island_rigid', 'GROUP_BONE')

    # ── Scene ─────────────────────────────────────────────────────────────────

    def _draw_t_batch_rig(self, layout, context):
        props = context.scene.arantools_rt_props
        ui_kit.chips(layout, [
            ("Source" if props.source_collection else "Pick Source", bool(props.source_collection)),
            ("Ground Truth" if props.gt_collection else "Pick Ground Truth", bool(props.gt_collection)),
            ("Target" if props.target_collection else "Pick Target", bool(props.target_collection)),
        ])
        col = layout.column(align=True)
        col.prop(props, "source_collection")
        col.prop(props, "gt_collection")
        col.prop(props, "target_collection")
        col.separator()
        col.prop(props, "apply_modifiers")
        col.prop(props, "transfer_method", text="")
        col.separator()
        ui_kit.op(col, "arantools.rt_populate_list", None, 'a_refresh', 'FILE_REFRESH')
        if props.binding_list:
            ui_kit.heading(layout, "Source -> Ground Truth")
            layout.template_list(
                "ARANTOOLS_UL_RT_BindingList", "",
                props, "binding_list",
                props, "binding_index",
                rows=4,
            )
            ui_kit.primary(layout, "arantools.rt_execute_rigging", None, 'batch_rig', 'PLAY',
                           enabled=bool(props.target_collection))

    def _draw_t_coll_baker(self, layout, context):
        bake_props = context.scene.arantools_bake_scene
        has_src = bool(bake_props.source_collection)
        ui_kit.chips(layout, [("Source picked" if has_src else "Pick a Source Collection", has_src)])
        col = layout.column(align=True)
        col.prop(bake_props, "source_collection")
        col.prop(bake_props, "target_collection")
        if has_src:
            mesh_box = layout.box()
            ui_kit.heading(mesh_box, "Target Names", None, 'OUTLINER_OB_MESH')
            for obj in bake_props.source_collection.objects:
                if obj.type != 'MESH':
                    continue
                row = mesh_box.row(align=True)
                row.label(text=obj.name, icon='MESH_DATA')
                row.prop(obj.arantools_bake_props, "target_name", text="")
        ui_kit.primary(layout, "arantools.collection_bake", None, 'coll_baker', 'RENDER_STILL',
                       enabled=has_src)

    def _draw_t_arp_export(self, layout, context):
        from . import export as _export
        props = context.scene.arantools_arp_export
        col = layout.column(align=True)
        col.prop(props, "target_armature")
        col.prop(props, "export_folder")
        col.separator()

        # ── Mesh naming ───────────────────────────────────────────────────
        col.label(text="Mesh Naming:", icon='OBJECT_DATAMODE')
        col.prop(props, "remove_str", text="Remove")
        row = col.row(align=True)
        row.prop(props, "prefix_str", text="Prefix")
        row.prop(props, "suffix_str", text="Suffix")
        col.prop(props, "mesh_rest_pose")

        col2 = layout.column(align=True)
        col2.separator()

        # ── Anim naming ───────────────────────────────────────────────────
        col2.label(text="Anim Naming:", icon='ANIM')
        col2.prop(props, "anim_remove_str", text="Remove")
        row = col2.row(align=True)
        row.prop(props, "anim_prefix_str", text="Prefix")
        row.prop(props, "anim_suffix_str", text="Suffix")
        col2.prop(props, "anim_only_active")

        # ── Export List: every file the buttons below will write ──────────
        mesh_files = _export._batch_files(context, props)
        actions = _export._batch_actions(props)
        box = layout.box()
        box.label(text="Export List", icon='PRESET')

        def _file_row(parent, ticked_owner, ticked_prop, name, out_name, icon):
            r = parent.row(align=True)
            if ticked_owner is not None:
                r.prop(ticked_owner, ticked_prop, text="")
            split = r.split(factor=0.45, align=True)
            split.label(text=name, icon=icon)
            if out_name:
                split.label(text=out_name + ".fbx", icon='FORWARD')
            else:
                split.label(text="[EMPTY NAME]", icon='ERROR')
            return r

        # Mesh files: each is one FBX holding all of its meshes
        hdr = box.row(align=True)
        pose = "rest pose" if props.mesh_rest_pose else "current pose"
        hdr.label(text=f"Mesh Files ({len(mesh_files)}, {pose})",
                  icon='OUTLINER_OB_MESH')
        hdr.operator("arantools.batch_file_add", text="", icon='ADD')
        if props.batch_files:
            hdr.operator("arantools.batch_file_clear", text="", icon='TRASH')
            for i, f in enumerate(props.batch_files):
                fbox = box.box()
                r = fbox.row(align=True)
                r.prop(f, "expanded", text="", emboss=False,
                       icon='TRIA_DOWN' if f.expanded else 'TRIA_RIGHT')
                r.prop(f, "enabled", text="")
                r.prop(f, "name", text="")
                r.operator("arantools.batch_file_add_meshes", text="",
                           icon='ADD').index = i
                r.operator("arantools.batch_file_select", text="",
                           icon='RESTRICT_SELECT_OFF').index = i
                r.operator("arantools.batch_file_remove", text="",
                           icon='X').index = i
                out = _export._get_final_filename(f.name, props)
                live = sum(1 for e in f.meshes if e.obj is not None)
                fbox.label(text=(f"{out}.fbx  ({live} mesh{'es' if live != 1 else ''})"
                                 if out else "[EMPTY NAME]"),
                           icon='FORWARD' if out and live else 'ERROR')
                if not f.expanded:
                    continue
                mcol = fbox.column(align=True)
                if not f.meshes:
                    mcol.label(text="Empty: select meshes, then +.", icon='INFO')
                for mi, entry in enumerate(f.meshes):
                    mr = mcol.row(align=True)
                    mr.label(text=entry.obj.name if entry.obj else "[deleted mesh]",
                             icon='MESH_DATA' if entry.obj else 'ERROR')
                    op = mr.operator("arantools.batch_file_remove_mesh",
                                     text="", icon='X', emboss=False)
                    op.index = i
                    op.mesh_index = mi
        elif mesh_files:
            for name, _meshes in mesh_files:
                _file_row(box, None, "", name,
                          _export._get_final_filename(name, props), 'MESH_DATA')
            box.label(text="One file per selected mesh. + makes a file "
                           "from the selection.", icon='INFO')
        else:
            box.label(text="Select meshes, then + to make a file.", icon='INFO')

        # Animations
        box.separator()
        arm = props.target_armature
        hdr = box.row(align=True)
        if arm is None:
            hdr.label(text="Animations", icon='ANIM')
            box.label(text="Pick an armature above.", icon='INFO')
        elif props.anim_only_active:
            hdr.label(text="Animations (active only)", icon='ANIM')
            if actions:
                _file_row(box, None, "", actions[0].name,
                          _export._get_anim_filename(actions[0].name, props),
                          'ACTION')
            else:
                box.label(text="Armature has no active action.", icon='INFO')
        else:
            all_actions = list(_export._iter_armature_actions(arm))
            hdr.label(text=f"Animations ({len(actions)}/{len(all_actions)})",
                      icon='ANIM')
            hdr.operator("arantools.batch_anim_tick_all", text="All").state = True
            hdr.operator("arantools.batch_anim_tick_all", text="None").state = False
            if not all_actions:
                box.label(text="No armature actions found.", icon='INFO')
            for act in all_actions:
                _file_row(box, act, "arantools_export", act.name,
                          _export._get_anim_filename(act.name, props), 'ACTION')

        # ── Export bone preview ───────────────────────────────────────────
        if arm is not None:
            on = _export._bone_preview_on(arm)
            prow = layout.row()
            prow.operator("arantools.arp_bone_preview",
                          text="Hide Bone Preview" if on else "Show Export Bones",
                          icon='HIDE_ON' if on else 'BONE_DATA', depress=on)
            rep = _export._preview_report.get(arm.name) if on else None
            if rep:
                pbox = layout.box()
                pcol = pbox.column(align=True)
                pcol.label(text=f"{rep['exported']} bones exported (shown + selected)",
                           icon='CHECKMARK')

                def _names(title, names, icon):
                    if not names:
                        return
                    pcol.separator()
                    pcol.label(text=f"{title} ({len(names)}):", icon=icon)
                    for n in names[:12]:
                        pcol.label(text="    " + n)
                    if len(names) > 12:
                        pcol.label(text=f"    … and {len(names) - 12} more")

                _names("Mesh is weighted to these but they are NOT exported "
                       "(tag as Custom Bones)", rep.get('weighted_missing', []), 'ERROR')
                if rep.get('weighted_missing'):
                    trow = pcol.row()
                    trow.scale_y = 1.2
                    trow.operator("arantools.arp_tag_weighted_custom",
                                  text=f"Tag {len(rep['weighted_missing'])} as "
                                       "Custom Bones", icon='BONE_DATA')
                _names("Custom (cc) bones NOT exported", rep['cc_missing'], 'ERROR')
                _names("Other deform bones not exported", rep['deform_missing'], 'INFO')
                _names("Exported under another name", rep['renamed'], 'INFO')
            elif on:
                layout.label(text="Preview active (details lost on reload).",
                             icon='INFO')

        # ── Export buttons ────────────────────────────────────────────────
        total = len(mesh_files) + len(actions)
        big = layout.row()
        big.scale_y = 1.4
        big.enabled = bool(arm) and total > 0
        big.operator("arantools.batch_export_all",
                     text=f"Export All ({total} file{'s' if total != 1 else ''})",
                     icon='EXPORT')
        row = layout.row(align=True)
        row.enabled = bool(arm)
        row.operator("arantools.arp_batch_export", text="Meshes Only", icon='MESH_DATA')
        row.operator("arantools.arp_anim_export",  text="Animations Only", icon='ANIM')
        layout.label(text="Animations go to <Export Folder>/Animations. "
                          "Requires Auto-Rig Pro", icon='INFO')

    def _draw_t_export_sets(self, layout, context):
        from . import export as _export
        props = context.scene.arantools_arp_export
        col = layout.column(align=True)

        # ── Dedicated folder for this tool ────────────────────────────────
        col.prop(props, "export_sets_folder", text="Folder")
        if props.target_armature is None:
            col.label(text="Set Armature in ARP Batch Export above.",
                      icon='ERROR')
        else:
            col.label(text=f"Armature: {props.target_armature.name}",
                      icon='ARMATURE_DATA')
        col.separator()

        # ── Add buttons ───────────────────────────────────────────────────
        add_row = col.row(align=True)
        add_row.scale_y = 1.2
        add_row.operator("arantools.expset_add_from_selection",
                         text="+ From Selection", icon='RESTRICT_SELECT_OFF')
        add_row.operator("arantools.expset_add",
                         text="+ Empty", icon='NEWFOLDER')

        if not props.export_sets:
            col.separator()
            col.label(text="No sets yet. Select meshes → '+ From Selection'.",
                      icon='INFO')
            return

        # ── Duplicate-filename detector ───────────────────────────────────
        name_counts = {}
        for s in props.export_sets:
            nm = _export._clean_relpath(s.filename)
            if nm:
                name_counts[nm] = name_counts.get(nm, 0) + 1

        # ── One box per set ───────────────────────────────────────────────
        for i, eset in enumerate(props.export_sets):
            box = layout.box()
            header = box.row(align=True)
            header.prop(eset, "expanded", text="", emboss=False,
                        icon='TRIA_DOWN' if eset.expanded else 'TRIA_RIGHT')
            header.prop(eset, "filename", text="")
            op = header.operator("arantools.expset_remove",
                                 text="", icon='X')
            op.index = i

            if not eset.expanded:
                continue

            body = box.column(align=True)

            # Preview: cleaned filename
            clean = _export._clean_relpath(eset.filename)
            if not clean:
                body.label(text="Empty filename — set will be skipped.",
                           icon='ERROR')
            elif name_counts.get(clean, 0) > 1:
                body.label(text=f"Org:  {eset.filename}", icon='OBJECT_DATAMODE')
                body.label(text=f"New:  {clean}.fbx  (duplicate!)", icon='ERROR')
            else:
                body.label(text=f"Org:  {eset.filename}", icon='OBJECT_DATAMODE')
                body.label(text=f"New:  {clean}.fbx", icon='FORWARD')

            # Mesh summary
            valid = [e.obj for e in eset.meshes if e.obj is not None]
            missing = len(eset.meshes) - len(valid)
            if valid:
                names = ", ".join(m.name for m in valid[:6])
                if len(valid) > 6:
                    names += f" … (+{len(valid) - 6})"
                body.label(text=f"Meshes ({len(valid)}): {names}",
                           icon='MESH_DATA')
            else:
                body.label(text="No meshes yet — pick selection.", icon='INFO')
            if missing:
                body.label(text=f"{missing} deleted reference(s).", icon='ERROR')

            # Mesh management buttons
            mbtn = body.row(align=True)
            for op_id, text, icon in (
                ("arantools.expset_set_meshes", "Set",    'IMPORT'),
                ("arantools.expset_add_meshes", "Add",    'ADD'),
                ("arantools.expset_clear",      "Clear",  'X'),
                ("arantools.expset_select",     "Select", 'RESTRICT_SELECT_OFF'),
            ):
                op = mbtn.operator(op_id, text=text, icon=icon)
                op.index = i

            # Per-set export
            ex_row = body.row()
            ex_row.scale_y = 1.2
            ex_row.enabled = bool(valid) and bool(clean) \
                             and props.target_armature is not None
            op = ex_row.operator("arantools.expset_export",
                                 text="Export This Set", icon='EXPORT')
            op.index = i

        # ── Batch button ──────────────────────────────────────────────────
        layout.separator()
        big = layout.row()
        big.scale_y = 1.4
        big.enabled = props.target_armature is not None
        big.operator("arantools.expset_export_all",
                     text="Export All Sets", icon='EXPORT')
        layout.label(text="Overwrites existing files. Requires Auto-Rig Pro.",
                     icon='INFO')

        # ── Animation Export sub-section ──────────────────────────────────
        layout.separator(factor=2.0)
        anim_header = layout.row()
        anim_header.label(text="Animation Export", icon='ANIM')

        acol = layout.column(align=True)
        acol.prop(props, "anim_export_folder", text="Folder")
        acol.prop(props, "anim_export_prefix", text="Prefix")

        if props.target_armature is None:
            acol.label(text="Pick an armature above first.", icon='ERROR')
            return

        # Refresh / select-all / select-none
        list_btns = acol.row(align=True)
        list_btns.operator("arantools.anim_export_refresh",
                           text="Refresh", icon='FILE_REFRESH')
        list_btns.operator("arantools.anim_export_select_all", text="All")
        list_btns.operator("arantools.anim_export_select_none", text="None")

        if not props.anim_export_items:
            acol.label(text="Click Refresh to list armature actions.",
                       icon='INFO')
            return

        layout.template_list(
            "ARANTOOLS_UL_AnimExportList", "",
            props, "anim_export_items",
            props, "anim_export_index",
            rows=6,
        )

        # ── Single-line preview + button for full popup ───────────────────
        enabled_items = [it for it in props.anim_export_items
                         if it.enabled and it.action is not None]
        prev_col = layout.column(align=True)
        if enabled_items:
            first = enabled_items[0]
            base = bpy.path.clean_name(props.anim_export_prefix + first.action.name)
            if base:
                prev_col.label(text=f"e.g.  {base}.fbx   "
                                    f"({len(enabled_items)} total)",
                               icon='FILE')
            else:
                prev_col.label(text="[EMPTY FILENAME]", icon='ERROR')
            prev_col.operator("arantools.anim_export_preview_paths",
                              text="Preview All Paths", icon='VIEWZOOM')
        else:
            prev_col.label(text="No actions ticked.", icon='INFO')

        big2 = layout.row()
        big2.scale_y = 1.4
        big2.enabled = bool(enabled_items)
        big2.operator("arantools.anim_export_run",
                      text="Export Selected Animations", icon='EXPORT')
        layout.label(text="Filename = Prefix + Action name. Overwrites existing.",
                     icon='INFO')

    def _draw_t_normal_bake(self, layout, context):
        from . import baking as _baking
        props = context.scene.arantools_normal_bake
        multires = props.bake_mode == 'MULTIRES'

        # ── Bake Preview mode takes over the panel ────────────────────────
        if props.bake_preview_active:
            box = layout.box()
            box.label(text="BAKE PREVIEW", icon='HIDE_OFF')
            box.label(text="Matched islands share one colour.", icon='COLOR')
            row = box.row(align=True)
            row.prop(props, "bake_preview_show", expand=True)
            box.prop(props, "bake_preview_exploded", toggle=True,
                     icon='MOD_EXPLODE')
            box.separator()
            run = box.row(align=True)
            run.scale_y = 1.4
            run.operator("arantools.bake_preview_bake",
                         text="Bake Now", icon='RENDER_STILL')
            run.operator("arantools.bake_preview_exit",
                         text="Exit", icon='X')
            box.label(text="Check each high feather got its own colour.",
                      icon='INFO')
            return

        col = layout.column(align=True)

        # ── Method ────────────────────────────────────────────────────────
        col.label(text="Method:", icon='RENDER_STILL')
        col.prop(props, "bake_mode", expand=True)
        col.separator()

        # ── Naming rules ──────────────────────────────────────────────────
        col.label(text="Naming Rule:", icon='SORTALPHA')
        col.prop(props, "high_suffix", text="High Suffix")
        if not multires:
            cage_row = col.row(align=True)
            cage_row.prop(props, "use_cage", text="")
            sub = cage_row.row(align=True)
            sub.enabled = props.use_cage
            sub.prop(props, "cage_suffix", text="Cage Suffix")
        col.separator()

        # ── Output ────────────────────────────────────────────────────────
        col.label(text="Output:", icon='FILE_FOLDER')
        folder_row = col.row(align=True)
        folder_row.prop(props, "output_folder", text="Folder")
        folder_row.operator("arantools.open_bake_folder", text="", icon='FOLDER_REDIRECT')
        if not props.output_folder.strip():
            resolved = _baking._resolve_output_folder(props)
            if resolved:
                col.label(text="→ " + resolved, icon='BLANK1')
            else:
                col.label(text="Save the .blend or pick a folder.", icon='ERROR')
        col.prop(props, "image_suffix", text="Map Suffix")
        col.prop(props, "resolution", text="Size")
        col.separator()

        # ── Bake settings ─────────────────────────────────────────────────
        col.label(text="Bake Settings:", icon='RENDER_STILL')
        if props.grouping != 'MANUAL':
            col.prop(props, "scope", expand=True)
        col.prop(props, "samples")
        col.prop(props, "margin")
        if not multires:
            col.prop(props, "cage_extrusion")
            col.prop(props, "max_ray_distance")
        col.prop(props, "flip_green")
        if not multires:
            col.prop(props, "align_pivots")
            col.prop(props, "isolate_islands")
            if props.isolate_islands:
                box = col.box()
                box.prop(props, "isolate_match", text="Match")
                if props.isolate_match == 'NEAREST':
                    box.prop(props, "isolate_samples", text="Samples")
                box.prop(props, "explode_margin", text="Grid Margin")
                box.label(text="Islands laid on a 3D grid, then ONE bake.",
                          icon='MOD_EXPLODE')
                box.label(text="Needs EQUAL island counts (low = high).",
                          icon='INFO')
                pv = box.row()
                pv.scale_y = 1.3
                pv.operator("arantools.bake_preview_enter",
                            text="Enter Bake Preview", icon='HIDE_OFF')
        col.prop(props, "assign_to_material")
        col.separator()
        col.prop(props, "grouping", text="Group")

        # ── Compute device ────────────────────────────────────────────────
        col.separator()
        col.label(text="Cycles Device:", icon='SYSTEM')
        col.prop(props, "cycles_device", expand=True)
        if props.cycles_device == 'GPU':
            backend = _baking._gpu_backend_label()
            if backend:
                col.label(text=f"Backend: {backend}", icon='BLANK1')
            else:
                col.label(text="No GPU enabled — set it in Preferences > "
                               "System.", icon='ERROR')

        # ── Target preview ────────────────────────────────────────────────
        pool = list(context.scene.objects)

        if props.grouping == 'MANUAL':
            runnable = self._draw_bake_groups(layout, context, props,
                                              pool, multires, _baking)
        elif props.grouping == 'MATERIAL':
            runnable = self._draw_material_groups(layout, context, props,
                                                  pool, multires, _baking)
        else:
            if props.scope == 'SELECTED':
                seeds = list(context.selected_objects)
            else:
                seeds = pool

            prev = layout.box()
            if multires:
                targets = _baking._find_multires_targets(seeds, pool, props)
                if not targets:
                    prev.label(text="No meshes with a Multires modifier in scope.",
                               icon='INFO')
                    prev.label(text="Use 'Multires from High Poly' first.",
                               icon='MOD_MULTIRES')
                else:
                    prev.label(text=f"{len(targets)} multires mesh(es):",
                               icon='MOD_MULTIRES')
                    for low in targets[:8]:
                        prev.label(text=low.name, icon='DOT')
                    if len(targets) > 8:
                        prev.label(text=f"… (+{len(targets) - 8} more)")
                runnable = bool(targets)
            else:
                pairs = _baking._find_bake_pairs(seeds, pool, props)
                if not pairs:
                    prev.label(text=f"No '<name>' + '{props.high_suffix}' pairs found.",
                               icon='INFO')
                    if props.scope == 'SELECTED':
                        prev.label(text="Select the low OR the high mesh.",
                                   icon='MOUSE_LMB')
                else:
                    prev.label(text=f"{len(pairs)} pair(s) → low ← high:",
                               icon='NORMALS_FACE')
                    for low, high, cage in pairs[:6]:
                        txt = f"{low.name}  ←  {high.name}"
                        if cage is not None:
                            txt += f"  [cage: {cage.name}]"
                        prev.label(text=txt, icon='DOT')
                    if len(pairs) > 6:
                        prev.label(text=f"… (+{len(pairs) - 6} more)")
                runnable = bool(pairs)

        # ── Run ───────────────────────────────────────────────────────────
        run = layout.row()
        run.scale_y = 1.4
        run.enabled = runnable
        run.operator("arantools.normal_bake",
                     text="Bake Normal Maps", icon='RENDER_STILL')
        layout.label(text="Uses Cycles. Scene state is restored after baking.",
                     icon='INFO')
        if props.assign_to_material:
            layout.label(text="Switch viewport to Material Preview to see it.",
                         icon='SHADING_RENDERED')

        # ── Last baked: open the resulting texture(s) ─────────────────────
        if props.last_baked:
            done = layout.box()
            done.label(text=f"Last Baked ({len(props.last_baked)}):",
                       icon='TEXTURE')
            for i, entry in enumerate(props.last_baked):
                row = done.row(align=True)
                row.label(text=entry.name, icon='IMAGE_DATA')
                op = row.operator("arantools.open_baked_texture",
                                  text="Open", icon='ZOOM_ALL')
                op.index = i

    def _draw_bake_groups(self, layout, context, props, pool, multires, _baking):
        """Draw the group manager. Returns True if at least one group has
        bakeable members."""
        col = layout.column(align=True)
        add_row = col.row(align=True)
        add_row.scale_y = 1.2
        add_row.operator("arantools.bakegroup_add_from_selection",
                         text="+ From Selection", icon='RESTRICT_SELECT_OFF')
        add_row.operator("arantools.bakegroup_add",
                         text="+ Empty", icon='NEWFOLDER')

        if not props.bake_groups:
            col.label(text="No groups yet. Select meshes → '+ From Selection'.",
                      icon='INFO')
            return False

        any_runnable = False
        for i, group in enumerate(props.bake_groups):
            box = layout.box()
            header = box.row(align=True)
            header.prop(group, "expanded", text="", emboss=False,
                        icon='TRIA_DOWN' if group.expanded else 'TRIA_RIGHT')
            header.prop(group, "name", text="")
            op = header.operator("arantools.bakegroup_remove", text="", icon='X')
            op.index = i

            members = _baking._resolve_group_members(group, pool, props, multires)
            if members:
                any_runnable = True

            if not group.expanded:
                continue

            body = box.column(align=True)
            name = group.name.strip()
            if name:
                body.label(text=f"→ {name}{props.image_suffix}.png",
                           icon='IMAGE_DATA')
            else:
                body.label(text="Empty texture name — group skipped.",
                           icon='ERROR')

            if members:
                body.label(text=f"{len(members)} bakeable:", icon='CHECKMARK')
                for low, high, _cage in members[:6]:
                    txt = low.name if high is None else f"{low.name} ← {high.name}"
                    body.label(text=txt, icon='DOT')
                if len(members) > 6:
                    body.label(text=f"… (+{len(members) - 6} more)")
            else:
                body.label(text="No bakeable members (check naming / multires).",
                           icon='INFO')

            btns = body.row(align=True)
            for op_id, text, icon in (
                ("arantools.bakegroup_set_members", "Set",    'IMPORT'),
                ("arantools.bakegroup_add_members", "Add",    'ADD'),
                ("arantools.bakegroup_clear",       "Clear",  'X'),
                ("arantools.bakegroup_select",      "Select", 'RESTRICT_SELECT_OFF'),
            ):
                op = btns.operator(op_id, text=text, icon=icon)
                op.index = i

        return any_runnable

    def _draw_material_groups(self, layout, context, props, pool, multires,
                              _baking):
        """Preview the by-material grouping. Returns True if anything bakes."""
        if props.scope == 'SELECTED':
            seeds = list(context.selected_objects)
        else:
            seeds = pool
        if multires:
            members = [(low, None, None)
                       for low in _baking._find_multires_targets(seeds, pool, props)]
        else:
            members = list(_baking._find_bake_pairs(seeds, pool, props))

        buckets = {}
        no_mat = []
        for m in members:
            mat = m[0].active_material
            if mat is None:
                no_mat.append(m[0].name)
            else:
                buckets.setdefault(mat.name, []).append(m)

        box = layout.box()
        if not buckets:
            box.label(text="No low meshes with a material in scope.", icon='INFO')
            if members:
                box.label(text="Assign a material to group by it.",
                          icon='MATERIAL')
        else:
            box.label(text=f"{len(buckets)} texture(s) by material:",
                      icon='MATERIAL')
            for mat_name, mem in list(buckets.items())[:8]:
                box.label(text=f"{mat_name}{props.image_suffix}  "
                               f"({len(mem)} mesh)", icon='IMAGE_DATA')
            if len(buckets) > 8:
                box.label(text=f"… (+{len(buckets) - 8} more)")
        if no_mat:
            box.label(text=f"{len(no_mat)} mesh(es) skipped (no material).",
                      icon='ERROR')
        return bool(buckets)

    def _draw_t_decal_projector(self, layout, context):
        props = context.scene.arantools_decal_projector
        col = layout.column(align=True)
        col.prop(props, "projector_obj")
        col.separator()
        
        col.label(text="Receivers:")
        for i, item in enumerate(props.receivers):
            row = col.row(align=True)
            row.prop(item, "obj", text="")
            op = row.operator("arantools.decal_proj_remove", text="", icon='X')
            op.index = i
            
        col.operator("arantools.decal_proj_add", text="Add Receiver", icon='PLUS')
        col.separator()

        # ── Source Images (single or multi-image batch) ───────────────────
        col.label(text="Source Images:")
        if len(props.source_images) == 0:
            srow = col.row(align=True)
            srow.prop(props, "source_image", text="")
            bop = srow.operator("arantools.decal_proj_browse_image", text="", icon='FILE_FOLDER')
            bop.index = -1
        else:
            for i, slot in enumerate(props.source_images):
                sbox = col.box()
                r1 = sbox.row(align=True)
                r1.prop(slot, "enabled", text="")
                r1.prop(slot, "image", text="")
                bop = r1.operator("arantools.decal_proj_browse_image", text="", icon='FILE_FOLDER')
                bop.index = i
                resolved = baking._decal_resolve_output_name(props, slot) if slot.image else ""
                if resolved and bpy.data.images.get(resolved) is not None:
                    iop = r1.operator("arantools.decal_proj_open_image", text="", icon='IMAGE_DATA')
                    iop.image_name = resolved
                rop = r1.operator("arantools.decal_proj_remove_image", text="", icon='X', emboss=False)
                rop.index = i
                r2 = sbox.row(align=True)
                r2.prop(slot, "output_name", text="Out")
                if not slot.output_name.strip() and resolved:
                    hint = sbox.row()
                    hint.enabled = False
                    hint.label(text=f"→ {resolved}", icon='FORWARD')

        col.operator("arantools.decal_proj_add_image", text="Add Source Image", icon='PLUS')
        col.separator()

        first_obj = next((item.obj for item in props.receivers if item.obj and item.obj.type == 'MESH'), None)
        if first_obj:
            col.prop_search(props, "target_uv_name", first_obj.data, "uv_layers", text="Target UV Map")
        else:
            col.prop(props, "target_uv_name", text="Target UV Map (Need Receiver)")
        col.prop(props, "resolution")
        col.prop(
            props,
            "output_name",
            text="Output Prefix" if len(props.source_images) > 0 else "Output Name",
        )
        col.prop(props, "export_folder", text="Export Folder")
        col.prop(props, "clip_texture")
        
        box = col.box()
        row = box.row(align=True)
        row.prop(props, "show_advanced", text="",
                 icon='TRIA_DOWN' if props.show_advanced else 'TRIA_RIGHT', emboss=False)
        row.label(text="Advanced", icon='PREFERENCES')
        if props.show_advanced:
            box.prop(props, "samples")
            box.prop(props, "margin")
            box.prop(props, "clear_image")
            
        col.separator()
        enabled_count = (
            sum(1 for s in props.source_images if s.enabled and s.image is not None)
            if len(props.source_images) > 0
            else (1 if props.source_image is not None else 0)
        )
        bake_lbl = (
            f"Bake {enabled_count} Textures"
            if len(props.source_images) > 0 and enabled_count != 1
            else "Bake Texture"
        )
        row = col.row()
        row.scale_y = 1.5
        row.operator("arantools.decal_projector", text=bake_lbl, icon='RENDER_STILL')
        
        if len(props.source_images) == 0:
            col.separator()
            col.operator("arantools.decal_proj_open_image", text="Inspect Baked Texture", icon='IMAGE_DATA')

    def _draw_t_multires_setup(self, layout, context):
        from . import baking as _baking
        props = context.scene.arantools_normal_bake
        col = layout.column(align=True)

        col.label(text="Naming Rule:", icon='SORTALPHA')
        col.prop(props, "high_suffix", text="High Suffix")
        col.separator()

        col.label(text="Multires:", icon='MOD_MULTIRES')
        col.prop(props, "multires_subdivisions")
        col.prop(props, "multires_wrap_method", text="Projection")
        if props.multires_wrap_method == 'PROJECT':
            col.prop(props, "multires_project_limit")
        col.separator()

        col.prop(props, "scope", expand=True)

        pool = list(context.scene.objects)
        if props.scope == 'SELECTED':
            seeds = list(context.selected_objects)
        else:
            seeds = pool
        pairs = _baking._find_bake_pairs(seeds, pool, props)

        prev = layout.box()
        if not pairs:
            prev.label(text=f"No '<name>' + '{props.high_suffix}' pairs found.",
                       icon='INFO')
            if props.scope == 'SELECTED':
                prev.label(text="Select the low OR the high mesh.",
                           icon='MOUSE_LMB')
        else:
            prev.label(text=f"{len(pairs)} pair(s) → low ← high:",
                       icon='MOD_MULTIRES')
            for low, high, _cage in pairs[:6]:
                prev.label(text=f"{low.name}  ←  {high.name}", icon='DOT')
            if len(pairs) > 6:
                prev.label(text=f"… (+{len(pairs) - 6} more)")

        run = layout.row()
        run.scale_y = 1.4
        run.enabled = bool(pairs)
        run.operator("arantools.multires_from_high",
                     text="Build Multires from High Poly", icon='MOD_MULTIRES')
        layout.label(text="Then bake with method 'From Multires'.", icon='INFO')

    def _draw_t_aran_rig(self, layout, context):
        aran_rig.ui.draw_panel(layout, context)

    def _draw_t_tree(self, layout, context):
        tree_object.draw_tree_panel(layout, context)

    def _draw_t_primitive_buildings(self, layout, context):
        props = context.scene.arantools_primitive_buildings
        
        is_generated = False
        source_name = ""
        if context.active_object and "arantools_batch_source" in context.active_object:
            is_generated = True
            source_name = context.active_object["arantools_batch_source"]
            
        row = layout.row()
        row.label(text="Primitive Buildings", icon='MOD_BUILD')
        row.operator("arantools.primitive_buildings_help", text="", icon='QUESTION')
        
        layout.prop(props, "target_material")
        layout.label(text="Generation Settings:")
        layout.prop(props, "grain_axis")
        
        layout.separator()
        
        # ZenUV Section
        row = layout.row(align=True)
        row.prop(props, "ui_show_zenuv", icon='TRIA_DOWN' if props.ui_show_zenuv else 'TRIA_RIGHT', text="", emboss=False)
        row.label(text="ZenUV Trim Mappings")
        if props.ui_show_zenuv:
            box = layout.box()
            box.prop(props, "use_zenuv")
            if props.use_zenuv:
                box.operator("arantools.update_trim_mapping", icon='FILE_REFRESH')
                if not props.trim_mappings:
                    box.label(text="Click Refresh to load trims", icon='INFO')
                for mapping in props.trim_mappings:
                    row = box.row()
                    row.label(text=mapping.trim_name)
                    row.prop(mapping, "material", text="")
            else:
                box.prop(props, "uv_shift")
        
        layout.separator()
        
        # UV Settings Section
        row = layout.row(align=True)
        row.prop(props, "ui_show_uv", icon='TRIA_DOWN' if props.ui_show_uv else 'TRIA_RIGHT', text="", emboss=False)
        row.label(text="UV Settings")
        if props.ui_show_uv:
            box = layout.box()
            box.prop(props, "uv_normalize_scale")
            row = box.row()
            row.enabled = props.uv_normalize_scale
            row.prop(props, "uv_scale_multiplier")
            box.prop(props, "uv_border_margin")
            box.prop(props, "uv_randomize")
            if props.uv_randomize:
                box.prop(props, "uv_randomize_amount")
            box.prop(props, "uv_mark_seams")
        
        layout.separator()
        
        # Naming Section
        row = layout.row(align=True)
        row.prop(props, "ui_show_naming", icon='TRIA_DOWN' if props.ui_show_naming else 'TRIA_RIGHT', text="", emboss=False)
        row.label(text="Naming")
        if props.ui_show_naming:
            box = layout.box()
            row2 = box.row(align=True)
            row2.prop(props, "batch_name_replace_old")
            row2.prop(props, "batch_name_replace_new")
            
            row3 = box.row(align=True)
            row3.prop(props, "batch_name_add_prefix")
            row3.prop(props, "batch_name_add_suffix")
        
        layout.separator()
        
        # Collection Section
        row = layout.row(align=True)
        row.prop(props, "ui_show_collection", icon='TRIA_DOWN' if props.ui_show_collection else 'TRIA_RIGHT', text="", emboss=False)
        row.label(text="Output Collection")
        if props.ui_show_collection:
            box = layout.box()
            box.prop(props, "target_collection", text="")
        
        layout.separator()
        
        # Copy Modifiers Section
        row = layout.row(align=True)
        row.prop(props, "ui_show_modifiers", icon='TRIA_DOWN' if props.ui_show_modifiers else 'TRIA_RIGHT', text="", emboss=False)
        row.label(text="Copy Modifiers")
        if props.ui_show_modifiers:
            box = layout.box()
            box.prop(props, "modifier_source_object")
            if props.modifier_source_object:
                inner_box = box.box()
                if len(props.modifier_items) == 0:
                    inner_box.label(text="No modifiers found")
                for item in props.modifier_items:
                    inner_box.prop(item, "use", text=item.name)
        
        layout.separator()
        if is_generated:
            box = layout.box()
            row = box.row()
            row.label(text=f"Source: {source_name}", icon='LINKED')
            op = row.operator("arantools.refresh_primitive_building", text="Refresh Generation", icon='FILE_REFRESH')
            op.source_name = source_name
        else:
            # Generate Section
            row = layout.row(align=True)
            row.prop(props, "ui_show_generate", icon='TRIA_DOWN' if props.ui_show_generate else 'TRIA_RIGHT', text="", emboss=False)
            row.label(text="Generate")
            if props.ui_show_generate:
                gen_box = layout.box()
                
                # Single Generation Section
                row = gen_box.row(align=True)
                row.prop(props, "ui_show_single_gen", icon='TRIA_DOWN' if props.ui_show_single_gen else 'TRIA_RIGHT', text="", emboss=False)
                row.label(text="Single Generation")
                if props.ui_show_single_gen:
                    box = gen_box.box()
                    box.operator("arantools.primitive_buildings_tool", text="Generate from Selection", icon='MOD_BUILD')
                    box.operator("arantools.primitive_buildings_children", text="Generate from Children", icon='OUTLINER_OB_EMPTY')
                    
                # Batch Generation Section
                row = gen_box.row(align=True)
                row.prop(props, "ui_show_batch_gen", icon='TRIA_DOWN' if props.ui_show_batch_gen else 'TRIA_RIGHT', text="", emboss=False)
                row.label(text="Batch Processing")
                if props.ui_show_batch_gen:
                    box = gen_box.box()
                    box.prop(props, "batch_name_prefix")
                    
                    prefix = props.batch_name_prefix
                    if prefix:
                        match_count = sum(1 for o in context.scene.objects if prefix in o.name)
                        box.label(text=f"Will process {match_count} base objects", icon='INFO')
                        if match_count > 0:
                            example_obj = next(o for o in context.scene.objects if prefix in o.name)
                            base_name = example_obj.name
                            if props.batch_name_replace_old:
                                base_name = base_name.replace(props.batch_name_replace_old, props.batch_name_replace_new)
                            final_example = f"{props.batch_name_add_prefix}{base_name}{props.batch_name_add_suffix}"
                            box.label(text=f"Example: {final_example}", icon='FILE_BLANK')
                            
                    row_btn = box.row(align=True)
                    row_btn.operator("arantools.batch_primitive_buildings", text="Generate All (Batch)", icon='GROUP')
                    row_btn.prop(props, "batch_target_z", text="Target Z")


    def _draw_t_tree_rings(self, layout, context):
        container = context.scene.arantools_tree_rings

        # ── Pair manager (list + side buttons) ───────────────────────────────
        list_row = layout.row()
        list_row.template_list(
            "ARANTOOLS_UL_spiral_pairs", "",
            container, "pairs",
            container, "active_index",
            rows=3,
        )
        side = list_row.column(align=True)
        side.operator("arantools.tree_rings_add", text="", icon='ADD')
        side.operator("arantools.tree_rings_remove", text="", icon='REMOVE')
        side.separator()
        side.operator("arantools.tree_rings_duplicate", text="", icon='DUPLICATE')
        side.separator()
        side.operator("arantools.tree_rings_move", text="", icon='TRIA_UP').direction = 'UP'
        side.operator("arantools.tree_rings_move", text="", icon='TRIA_DOWN').direction = 'DOWN'

        layout.prop(container, "live_update")

        idx = container.active_index
        if not (0 <= idx < len(container.pairs)):
            layout.label(text="Add a spiral pair to begin.", icon='INFO')
            return
        item = container.pairs[idx]

        # ── Selected pair's settings ─────────────────────────────────────────
        box = layout.box()
        col = box.column(align=True)

        col.label(text="Shapes:", icon='MESH_CIRCLE')
        in_row = col.row(align=True)
        in_row.alert = item.inner_object is None
        in_row.prop(item, "inner_object", text="Inner")
        op = in_row.operator("arantools.tree_rings_set_shape", text="", icon='EYEDROPPER')
        op.slot = 'INNER'
        out_row = col.row(align=True)
        out_row.alert = item.outer_object is None
        out_row.prop(item, "outer_object", text="Outer")
        op = out_row.operator("arantools.tree_rings_set_shape", text="", icon='EYEDROPPER')
        op.slot = 'OUTER'
        col.label(text="Eyedropper = use active object.", icon='INFO')
        col.separator()

        col.label(text="Spiral:", icon='FORCE_VORTEX')
        col.prop(item, "rings")
        col.prop(item, "points_per_ring")
        col.prop(item, "start_angle")
        col.prop(item, "thickness")
        col.prop(item, "z_rise")
        col.prop(item, "connect_ends")
        if item.connect_ends:
            col.prop(item, "connect_blend")
        col.separator()

        col.label(text="Variation:", icon='MOD_NOISE')
        col.prop(item, "irregularity", slider=True)

        # Irregularity-along-length curve (0 = inner → 1 = outer). Pin it to 0
        # at the left to lock the innermost points onto the Inner shape.
        curve_node = tree_rings._get_item_curve_node(item)
        if curve_node is not None:
            col.label(text="Irregularity over length:", icon='FCURVE')
            col.template_curve_mapping(curve_node, "mapping")
            row = col.row(align=True)
            row.operator("arantools.tree_rings_ensure_curve",
                         text="Reset Curve", icon='LOOP_BACK').reset = True
            row.label(text="Press Generate after editing.", icon='INFO')
        else:
            col.operator("arantools.tree_rings_ensure_curve",
                         text="Add Irregularity Curve", icon='FCURVE').reset = False

        col.prop(item, "lumpiness")
        col.prop(item, "ring_drift")
        col.prop(item, "seed")
        if container.live_update and item.rings * item.points_per_ring > tree_rings.LIVE_MAX_POINTS:
            col.label(text="Live paused (too heavy) — use Generate.", icon='ERROR')

        ready = item.inner_object is not None and item.outer_object is not None
        gen = layout.row(align=True)
        gen.scale_y = 1.4
        gen.enabled = ready
        gen.operator("arantools.tree_rings_generate",
                     text="Generate", icon='FORCE_VORTEX')
        gen.operator("arantools.tree_rings_randomize",
                     text="Randomize", icon='FILE_REFRESH')
        if not ready:
            layout.label(text="Assign an Inner and Outer shape.", icon='ERROR')
        else:
            layout.label(text="Stays inside Outer even when rings overlap.",
                         icon='INFO')
        layout.operator("arantools.tree_rings_generate_all",
                        text="Generate All", icon='FORCE_VORTEX')

    def _draw_t_tree_retopo(self, layout, context):
        from . import tree_retopo as _rt
        props = context.scene.arantools_tree_retopo
        obj = context.active_object

        # ── Source sculpt ──────────────────────────────────────────────────
        col = layout.column(align=True)
        col.prop(props, "source", text="Sculpt")
        if props.source is None:
            col.label(text="Set the Source sculpt (surface to wrap).",
                      icon='INFO')

        # ── Manual skeleton (recommended) ──────────────────────────────────
        mbox = layout.box()
        mbox.label(text="Manual Skeleton", icon='OUTLINER_OB_CURVES')
        mbox.operator("arantools.tree_retopo_new_skeleton",
                      text="New Manual Skeleton", icon='ADD')
        mbox.label(text="Edit Mode → extrude verts along each branch.",
                   icon='EDITMODE_HLT')
        rrow = mbox.row(align=True)
        rrow.operator("arantools.tree_retopo_mark_roots",
                      text="Mark Roots", icon='RADIOBUT_ON')
        rrow.operator("arantools.tree_retopo_select_roots",
                      text="Select", icon='RESTRICT_SELECT_OFF')
        rrow.operator("arantools.tree_retopo_clear_roots",
                      text="", icon='X')
        # Root count on the active skeleton
        if obj is not None and obj.type == 'MESH':
            nroots = len(_rt._get_roots(obj.data))
            if nroots:
                mbox.label(text=f"{nroots} root(s) marked on '{obj.name}'.",
                           icon='CHECKMARK')
            else:
                mbox.label(text="Select root verts, then Mark Roots.",
                           icon='INFO')
        mbox.label(text="Several roots OK — one per branch system.")

        # ── Generate ───────────────────────────────────────────────────────
        layout.separator()
        g = layout.column(align=True)
        g.label(text="Generate Retopo", icon='MESH_CYLINDER')
        g.prop(props, "radial_segments", text="Sides")
        g.prop(props, "uv_v_mode", text="UV V")
        g.prop(props, "ray_clamp")
        g.prop(props, "surface_offset")
        g.prop(props, "cap_tips")
        g.prop(props, "junction_merge", text="Junction Weld")
        g.prop(props, "add_subsurf")
        if props.add_subsurf:
            g.prop(props, "subsurf_levels", text="Subsurf Levels")

        gen = layout.row()
        gen.scale_y = 1.4
        gen.operator("arantools.tree_retopo_generate",
                     text="Generate from Active Skeleton", icon='MESH_CYLINDER')
        layout.label(text="Active = skeleton, Source = sculpt to wrap.",
                     icon='INFO')

        # ── Auto detect (experimental, collapsible) ─────────────────────────
        adv = layout.box()
        header = adv.row(align=True)
        header.prop(props, "show_advanced",
                    icon='TRIA_DOWN' if props.show_advanced else 'TRIA_RIGHT',
                    text="", emboss=False)
        header.label(text="Auto Detect (experimental)", icon='SHADERFX')
        if props.show_advanced:
            c = adv.column(align=True)
            c.label(text="Needs a watertight solid sculpt.", icon='INFO')
            c.prop(props, "root_mode", text="Root")
            c.prop(props, "process_scope", text="Parts")
            c.prop(props, "skeleton_detail")
            c.prop(props, "contract_iterations")
            c.prop(props, "contract_strength", slider=True)
            c.operator("arantools.tree_retopo_detect",
                       text="Detect Skeleton", icon='OUTLINER_OB_CURVES')
            c.operator("arantools.tree_retopo_full",
                       text="Full Auto Retopo", icon='SHADERFX')

    def _draw_t_mod_sync(self, layout, context):
        props = context.scene.arantools_mod_sync
        loaded = bool(props.modifier_items)
        ui_kit.chips(layout, [
            ("Source picked" if props.source_object else "Pick a source object",
             bool(props.source_object)),
            (f"{len(props.modifier_items)} modifier(s) saved" if loaded else "Save its stack", loaded),
        ])
        col = layout.column(align=True)

        # ── Source object ──────────────────────────────────────────────────
        ui_kit.heading(col, "Source Object", None, 'OBJECT_DATA')
        row = col.row(align=True)
        row.prop(props, "source_object", text="")
        row.operator("arantools.modsync_save_stack",
                     text="Save Stack", icon='IMPORT')

        if not loaded:
            return
        col.separator()

        # ── Modifier checklist ─────────────────────────────────────────────
        ui_kit.heading(col, "Modifiers to Copy", None, 'MODIFIER')
        mod_box = col.box()
        mod_col = mod_box.column(align=True)
        for item in props.modifier_items:
            row = mod_col.row(align=True)
            row.prop(item, "enabled", text="")
            row.label(text=item.mod_name, icon='MODIFIER_DATA')
            row.label(text=item.mod_type)
        col.separator()
        col.prop(props, "replace_all")

        if props.replace_all:
            ui_kit.primary(layout, "arantools.modsync_copy_to_selected",
                           "Replace on Selected", 'mod_sync', 'TRASH')
        else:
            ui_kit.primary(layout, "arantools.modsync_copy_to_selected",
                           "Copy to Selected", 'mod_sync', 'COPYDOWN')

        # ── Last targets / reapply ─────────────────────────────────────────
        # Only with a stack loaded AND targets: the button silently fails
        # without both.
        if props.last_targets:
            box = layout.box()
            tgt_col = box.column(align=True)
            ui_kit.heading(tgt_col, f"Last selection ({len(props.last_targets)})",
                           None, 'RESTRICT_SELECT_OFF')
            for entry in props.last_targets:
                exists = bpy.data.objects.get(entry.obj_name) is not None
                tgt_col.label(
                    text=entry.obj_name,
                    icon='OBJECT_DATA' if exists else 'ERROR',
                )
            ui_kit.op(tgt_col, "arantools.modsync_reapply_last", None, 'a_refresh', 'FILE_REFRESH')

    def _draw_t_match_bounds(self, layout, context):
        n = len(context.selected_objects)
        ok = context.active_object is not None and n >= 2
        ui_kit.chips(layout, [("Active + selected objects" if ok
                               else "Select objects, the target last", ok)])
        ui_kit.primary(layout, "arantools.match_bounds", None, 'match_bounds', 'OBJECT_ORIGIN')

    def _draw_t_seq_namer(self, layout, context):
        props = context.scene.arantools_seq_namer
        n = len(context.selected_objects)
        ui_kit.chips(layout, [(f"{n} object(s) selected" if n else "Select objects", bool(n))])
        col = layout.column(align=True)
        col.prop(props, "base_name", text="Base Name")
        row = col.row(align=True)
        row.prop(props, "padding", text="Digits")
        col.separator()
        col.prop(props, "replace_existing")
        ui_kit.primary(layout, "arantools.sequence_name_objects", None,
                       'seq_namer', 'LINENUMBERS_ON')

    def _draw_t_bone_renamer(self, layout, context):
        scene = context.scene
        ok = context.mode == 'EDIT_ARMATURE' and context.active_bone is not None
        ui_kit.chips(layout, [("Bone active in Edit Mode" if ok
                               else "Armature Edit Mode, a bone active", ok)])
        col = layout.column(align=True)
        col.prop(scene, 'arantools_format', text='Format')
        col.separator()
        row = col.row(align=True)
        row.prop(scene, 'arantools_t1', text='T1')
        row.prop(scene, 'arantools_t2', text='T2')
        row = col.row(align=True)
        row.prop(scene, 'arantools_t3', text='T3')
        row.prop(scene, 'arantools_t4', text='T4')
        col.separator()
        row = col.row(align=True)
        row.prop(scene, 'arantools_n1', text='N1')
        row.prop(scene, 'arantools_n2', text='N2')
        row.prop(scene, 'arantools_n3', text='N3')
        col.prop(scene, 'arantools_inc', text='Counter (INC)')
        col.separator()
        preview = scene.arantools_format
        preview = preview.replace('N1', '0' + str(scene.arantools_n1))
        preview = preview.replace('N2', '0' + str(scene.arantools_n2))
        preview = preview.replace('N3', '0' + str(scene.arantools_n3))
        preview = preview.replace('T1', scene.arantools_t1)
        preview = preview.replace('T2', scene.arantools_t2)
        preview = preview.replace('T3', scene.arantools_t3)
        preview = preview.replace('T4', scene.arantools_t4)
        preview = preview.replace('INC', '0' + str(scene.arantools_inc))
        preview_box = col.box()
        preview_box.label(text=preview if preview else "(empty)", icon='BONE_DATA')
        ui_kit.primary(layout, "arantools.rename_bone", 'Rename  (Alt+Shift+R)',
                       'bone_renamer', 'GREASEPENCIL')
        ui_kit.op(layout, "arantools.reset_counter", 'Reset Counter  (Shift+Y)',
                  'a_restore', 'LOOP_BACK')

    def _draw_t_anim_org(self, layout, context):
        from . import animation as _anim
        props = context.scene.arantools_anim_org
        col = layout.column(align=True)

        col.prop(props, "armature")
        if props.armature is None:
            col.label(text="Pick an armature to begin.", icon='INFO')
            return

        arm = props.armature
        col.separator()

        # ── Active action status ─────────────────────────────────────────
        if arm.animation_data and arm.animation_data.action:
            act = arm.animation_data.action
            info = col.row(align=True)
            info.label(text="Active:  " + act.name, icon='ACTION')
            info.operator("arantools.animorg_sync_timeline", text="", icon='TIME')
            parsed = _anim._parse_duration(act.name)
            if parsed is None:
                col.label(text="Name has no '_NNN' duration suffix.", icon='ERROR')
        else:
            col.label(text="No active action on this armature.", icon='INFO')

        col.separator()

        # ── Visualization (collapsible) ──────────────────────────────────
        ov = col.box()
        header = ov.row(align=True)
        header.prop(props, "show_visualization",
                    icon='TRIA_DOWN' if props.show_visualization else 'TRIA_RIGHT',
                    text="", emboss=False)
        header.label(text="Visualization", icon='OVERLAY')
        if props.show_visualization:
            body = ov.column(align=True)
            body.prop(props, "show_action_overlay",
                      text="Show Action in Viewport",
                      icon='HIDE_OFF' if props.show_action_overlay else 'HIDE_ON')
            if props.show_action_overlay:
                row = body.row(align=True)
                row.prop(props, "overlay_text_size", text="Size")
                row.prop(props, "overlay_color", text="")

        col.separator()

        # ── Action list ──────────────────────────────────────────────────
        col.label(text="Actions:", icon='OUTLINER_DATA_GP_LAYER')
        _anim.draw_action_list(col, context)
        col.operator("arantools.animorg_purge_foreign_actions",
                     text="Remove Foreign Actions", icon='TRASH')

        col.separator()

        # ── New action ───────────────────────────────────────────────────
        col.label(text="Create New Action:", icon='ADD')
        col.prop(props, "new_action_basename", text="Name")
        row = col.row(align=True)
        row.prop(props, "start_frame", text="Start")
        row.prop(props, "new_action_duration", text="End")
        base = props.new_action_basename.strip().rstrip('_')
        if base:
            col.label(text=f"→ {base}_{props.new_action_duration}   "
                          f"(timeline {props.start_frame} → "
                          f"{props.new_action_duration})",
                      icon='TIME')
        else:
            col.label(text="Enter a name.", icon='INFO')
        create_row = col.row()
        create_row.scale_y = 1.3
        create_row.operator("arantools.animorg_new_action",
                            text="Create & Activate", icon='ADD')

        # ── Export Settings (collapsible) ────────────────────────────────
        col.separator()
        exp_box = col.box()
        exp_header = exp_box.row(align=True)
        exp_header.prop(props, "show_export_settings",
                        icon='TRIA_DOWN' if props.show_export_settings else 'TRIA_RIGHT',
                        text="", emboss=False)
        exp_header.label(text="Quick Export Settings", icon='EXPORT')

        if props.show_export_settings:
            from . import export as _export
            has_arp = hasattr(bpy.types, "ARP_OT_export_fbx_panel") or \
                      "arp_export_fbx_panel" in dir(getattr(bpy.ops, "arp", object()))
            
            exp_body = exp_box.column(align=True)
            if not has_arp:
                exp_body.label(text="Requires Auto-Rig Pro addon", icon='ERROR')
            else:
                exp_body.prop(props, "export_folder", text="Folder")
                exp_body.separator()
                
                exp_body.label(text="Action Naming:", icon='OBJECT_DATAMODE')
                exp_body.prop(props, "export_remove_str", text="Remove")
                row_naming = exp_body.row(align=True)
                row_naming.prop(props, "export_prefix_str", text="Prefix")
                row_naming.prop(props, "export_suffix_str", text="Suffix")
                
                # Live Preview
                exp_body.separator()
                if len(bpy.data.actions) > 0 and props.action_index < len(bpy.data.actions):
                    act = bpy.data.actions[props.action_index]
                    final_name = _export._format_name(act.name, props.export_remove_str, props.export_prefix_str, props.export_suffix_str)
                    
                    preview_box = exp_body.box()
                    preview_box.label(text="Preview (from list selection):", icon='HIDE_OFF')
                    preview_box.label(text="Org:  " + act.name, icon='ACTION')
                    if not final_name:
                        preview_box.label(text="New:  [EMPTY NAME]", icon='ERROR')
                    else:
                        preview_box.label(text="New:  " + final_name + ".fbx", icon='FORWARD')
                else:
                    exp_body.label(text="Select an action to preview naming.", icon='INFO')

        # ── Import Animations (collapsible) ──────────────────────────────
        col.separator()
        imp_box = col.box()
        imp_header = imp_box.row(align=True)
        imp_header.prop(props, "show_import_panel",
                        icon='TRIA_DOWN' if props.show_import_panel else 'TRIA_RIGHT',
                        text="", emboss=False)
        imp_header.label(text="Import Animations", icon='IMPORT')
        
        if props.show_import_panel:
            imp_body = imp_box.column(align=True)
            imp_body.prop(props, "import_filepath", text="File")
            
            row = imp_body.row()
            row.scale_y = 1.2
            row.operator("arantools.animorg_load_external", text="Load & Compare", icon='FILE_REFRESH')
            
            if len(props.imported_actions) > 0:
                imp_body.separator()
                imp_body.label(text="Actions to Import:", icon='ACTION')
                imp_body.template_list(
                    "ARANTOOLS_UL_AnimOrg_ImportedActions", "",
                    props, "imported_actions",
                    props, "import_active_index",
                    rows=5,
                )
                
                row = imp_body.row(align=True)
                row.scale_y = 1.2
                row.operator("arantools.animorg_apply_import", text="Apply Selected", icon='CHECKMARK')
                row.operator("arantools.animorg_cancel_import", text="Cancel", icon='X')

    def _draw_t_spring_smooth(self, layout, context):
        props = context.scene.arantools_curve_smooth
        col   = layout.column(align=True)

        # ── Channels + per-axis locks ─────────────────────────────────────
        col.label(text="Channels  /  Axes:", icon='DECORATE_KEYFRAME')

        for chan_prop, axes_prop, label, icon in (
            ('apply_location', 'location_axes', 'Location', 'OBJECT_ORIGIN'),
            ('apply_rotation', 'rotation_axes', 'Rotation', 'ORIENTATION_GIMBAL'),
            ('apply_scale',    'scale_axes',    'Scale',    'OBJECT_DATAMODE'),
        ):
            row = col.row(align=True)
            row.prop(props, chan_prop, text=label, toggle=True, icon=icon)
            axis_row = row.row(align=True)
            axis_row.enabled = getattr(props, chan_prop)
            axis_row.prop(props, axes_prop, text="", toggle=True)
        col.separator()

        # ── Spring parameters ─────────────────────────────────────────────
        col.label(text="Spring:", icon='IPO_BOUNCE')
        col.prop(props, "stiffness", slider=True)
        col.prop(props, "damping",   slider=True)
        col.prop(props, "blend",     slider=True, text="Strength")
        col.separator()

        # ── Stop preservation ─────────────────────────────────────────────
        col.label(text="Stop Points:", icon='SNAP_MIDPOINT')
        col.prop(props, "preserve_stops")
        sub = col.column(align=True)
        sub.enabled = props.preserve_stops
        sub.prop(props, "stop_tolerance")
        col.separator()

        # ── Advanced ──────────────────────────────────────────────────────
        col.prop(props, "substeps")
        col.separator()

        # ── Decimate (uses Blender's graph.decimate) ──────────────────────
        col.label(text="Decimate:", icon='SHARPCURVE')
        col.prop(props, "decimate_after")
        sub = col.column(align=True)
        sub.enabled = props.decimate_after
        sub.prop(props, "decimate_mode", text="")
        if props.decimate_mode == 'ERROR':
            sub.prop(props, "decimate_error")
        else:
            sub.prop(props, "decimate_ratio", slider=True)
        col.separator()

        # ── Apply ─────────────────────────────────────────────────────────
        if context.mode != 'POSE':
            col.label(text="Enter Pose Mode to run.", icon='ERROR')
        elif not (context.selected_pose_bones or []):
            col.label(text="Select pose bones first.", icon='INFO')
        apply_row = col.row()
        apply_row.scale_y = 1.4
        apply_row.operator("arantools.spring_smooth_curves",
                           text="Spring Smooth", icon='IPO_BOUNCE')
        col.operator("arantools.decimate_smooth_curves",
                     text="Decimate Only", icon='SHARPCURVE')

    def _draw_t_ballistic(self, layout, context):
        physics_pass.draw_inline(layout, context)

    def _draw_t_pose_walk(self, layout, context):
        pose_walk.draw_inline(layout, context)

    def _draw_t_kimodo(self, layout, context):
        kimodo_motion.draw_inline(layout, context)

    def _draw_t_cartoonize(self, layout, context):
        cartoonize.draw_inline(layout, context)

    def _draw_t_inertia_fix(self, layout, context):
        col = layout.column(align=True)
        col.label(text='Select bones (Pose) or objects.', icon='INFO')
        col.label(text='Tweak live in Adjust Last Operation.')
        col.prop(context.scene, 'arantools_time_scale', slider=True)
        row = col.row()
        row.scale_y = 1.4
        row.operator('arantools.inertia_fix', text='Inertia Fix...', icon='FORCE_DRAG')

    def _draw_t_jiggle_bake(self, layout, context):
        scene = context.scene
        ob = context.active_object
        col = layout.column(align=True)
        if ob is None or ob.type != 'ARMATURE':
            col.label(text="Select an armature.", icon='ERROR')
            return
        col.label(text=f"Loop: {scene.frame_start}-{scene.frame_end}, "
                       f"{scene.frame_end - scene.frame_start + 1} frames", icon='TIME')
        col.prop(scene, 'arantools_time_scale', slider=True)

        # -- Groups --
        row = col.row()
        row.template_list("ARANTOOLS_UL_JiggleGroups", "", ob, "arantools_jiggle_groups",
                          ob, "arantools_jiggle_group_index", rows=3)
        side = row.column(align=True)
        side.operator("arantools.jiggle_add_group", text="", icon='ADD')
        side.operator("arantools.jiggle_remove_group", text="", icon='REMOVE')

        gs = ob.arantools_jiggle_groups
        gi = ob.arantools_jiggle_group_index
        if not (0 <= gi < len(gs)):
            col.label(text="Add a group to start.", icon='INFO')
            return
        grp = gs[gi]
        p = grp.settings

        # -- Bones of active group --
        box = col.box()
        box.label(text=f"Bones in '{grp.name}':", icon='BONE_DATA')
        box.template_list("ARANTOOLS_UL_JiggleBones", "", grp, "bones",
                          grp, "bone_index", rows=3)
        row = box.row(align=True)
        row.operator("arantools.jiggle_add_bones", text="Add Selected", icon='ADD')
        row.operator("arantools.jiggle_remove_bones", text="Remove", icon='REMOVE')
        row.operator("arantools.jiggle_select_bones", text="", icon='RESTRICT_SELECT_OFF')

        # -- Settings of active group --
        col.separator()
        col.label(text=f"Settings for '{grp.name}':", icon='PREFERENCES')
        col.prop(p, "weight")
        col.prop(p, "response")
        col.prop(p, "damping", slider=True)
        col.prop(p, "strength", slider=True)
        col.prop(p, "gravity")
        col.prop(p, "max_angle")
        col.prop(p, "limit_softness", slider=True)
        col.prop(p, "substeps")
        col.separator()
        col.prop(scene, "arantools_jiggle_auto", toggle=True, icon='FILE_REFRESH')
        r = col.row(align=True)
        r.scale_y = 1.4
        o = r.operator("arantools.jiggle_bake", text="Bake All Groups", icon='FORCE_HARMONIC')
        o.only_active = False
        o = r.operator("arantools.jiggle_bake", text="Active Only", icon='GROUP_BONE')
        o.only_active = True
        row = col.row(align=True)
        o = row.operator("arantools.rot_bake_restore", text="Restore Original", icon='LOOP_BACK')
        o.kind = 'JIGGLE'
        o = row.operator("arantools.rot_bake_commit", text="Keep Result", icon='CHECKMARK')
        o.kind = 'JIGGLE'
    def _draw_t_cycle_tool(self, layout, context):
        from . import cycle_panels
        cycle_panels.draw_inline(layout, context)

    def _draw_t_mirror_anim(self, layout, context):
        col = layout.column(align=True)
        col.label(text='Select bones (Pose Mode).', icon='INFO')
        col.label(text='Mirror bones: .L/.R, _l/_r, Left/Right.')
        row = col.row()
        row.scale_y = 1.4
        row.operator('arantools.mirror_anim', text='Mirror to Other Side', icon='MOD_MIRROR')

    def _draw_t_wave_bake(self, layout, context):
        serpentine.draw_inline(layout, context)

    def _draw_t_stagger_anim(self, layout, context):
        props = context.scene.arantools_stagger_anim
        col = layout.column(align=True)
        col.prop(props, "offset")
        col.prop(props, "order", text="Sort By")
        col.prop(props, "channels", text="Channels")
        col.prop(props, "reverse")
        layout.label(text="Pose Mode: selected bones. Object Mode: selected objects.",
                     icon='INFO')
        ui_kit.primary(layout, "arantools.stagger_apply", name="stagger_anim", fallback='NLA_PUSHDOWN')

    def _draw_t_noise_bones(self, layout, context):
        scene = context.scene
        col   = layout.column(align=True)

        # ── Timing ────────────────────────────────────────────────────────
        col.label(text="Timing:", icon='TIME')
        col.prop(scene, 'arantools_frame_start',    text='Start Frame')
        col.prop(scene, 'arantools_frame_length',   text='Last Frame')
        col.prop(scene, 'arantools_blend_duration', text='Blend In/Out')
        col.separator()

        # ── Rotation ──────────────────────────────────────────────────────
        col.label(text="Rotation:", icon='ORIENTATION_GIMBAL')
        col.prop(scene, 'arantools_rotation_strength', text='Strength', slider=True)
        col.prop(scene, 'arantools_rotation_scale',
                 text='Time Scale  (↑ = slower)', slider=True)
        col.separator()

        # ── Location ──────────────────────────────────────────────────────
        col.label(text="Location:", icon='OBJECT_ORIGIN')
        col.prop(scene, 'arantools_location_strenght', text='Strength', slider=True)
        col.prop(scene, 'arantools_location_scale',
                 text='Time Scale  (↑ = slower)', slider=True)
        col.separator()

        # ── Advanced ──────────────────────────────────────────────────────
        adv_box = col.box()
        adv_row = adv_box.row(align=True)
        adv_row.prop(scene, 'arantools_advanced_options',
                     icon='TRIA_DOWN' if scene.arantools_advanced_options else 'TRIA_RIGHT',
                     emboss=False, text="Advanced")

        if scene.arantools_advanced_options:
            sub = adv_box.column(align=True)

            # ── Rotation per-axis ──────────────────────────────────────
            sub.label(text="Rotation Axis:", icon='ORIENTATION_GIMBAL')
            row = sub.row(align=True)
            row.label(text="Strength")
            row.prop(scene, 'arantools_rotation_axis_multipliers',
                     text='', slider=True)
            row = sub.row(align=True)
            row.label(text="Scale")
            row.prop(scene, 'arantools_rotation_axis_multiplier_speed',
                     text='', slider=True)
            sub.separator()

            # ── Location per-axis ──────────────────────────────────────
            sub.label(text="Location Axis:", icon='OBJECT_ORIGIN')
            row = sub.row(align=True)
            row.label(text="Strength")
            row.prop(scene, 'arantools_location_axis_multipliers',
                     text='', slider=True)
            row = sub.row(align=True)
            row.label(text="Scale")
            row.prop(scene, 'arantools_location_axis_multiplier_speed',
                     text='', slider=True)
            sub.separator()

            # ── Divisors ───────────────────────────────────────────────
            sub.label(text="Divisors:", icon='DRIVER_TRANSFORM')
            sub.prop(scene, 'arantools_location_strength_divisor',
                     text='Loc Strength ÷')
            sub.prop(scene, 'arantools_scale_divisor',
                     text='Scale ÷')

        col.separator()

        # ── Apply ─────────────────────────────────────────────────────────
        col.label(text="Apply:", icon='FORCE_TURBULENCE')
        apply_row = col.row(align=True)
        apply_row.scale_y = 1.3
        apply_row.operator("arantools.apply_noise_rotation", icon='ORIENTATION_GIMBAL')
        apply_row.operator("arantools.apply_noise_location", icon='OBJECT_ORIGIN')
        apply_row.operator("arantools.apply_noise_both",     icon='FORCE_TURBULENCE')
        col.separator()
        col.operator("arantools.remove_noise", icon='X')

    def _draw_t_anim_loop(self, layout, context):
        col = layout.column(align=True)
        sc = context.scene
        r = col.row(align=True)
        r.prop(sc, 'arantools_fix_loop_duration',
               text=("Loop Duration (scene range)" if sc.arantools_fix_loop_duration <= 0
                     else "Loop Duration"))
        if sc.arantools_fix_loop_duration > 0:
            o = r.operator("wm.context_set_float", text="", icon='TIME')
            o.data_path = "scene.arantools_fix_loop_duration"
            o.value = 0.0
        if sc.arantools_fix_loop_duration <= 0:
            col.label(text=f"= {sc.frame_end - sc.frame_start + 1} frames "
                           f"({sc.frame_start}-{sc.frame_end}, no hold)", icon='BLANK1')
        col.operator("arantools.fix_loop", icon='FILE_REFRESH', text="Fix Loop")
        col.operator("arantools.apply_cycles", icon='FILE_REFRESH', text="Add Cycles Before Noise")

    def _draw_t_vcol_flow(self, layout, context):
        data_bake.draw_vcol_flow_ui(layout, context)

    def _draw_t_edge_lining(self, layout, context):
        edge_lining.draw(layout, context)

    def _draw_t_brick_damage(self, layout, context):
        brick_damage.draw_ui(layout, context)

    def _draw_t_rescale_scene(self, layout, context):
        scene_rescale.draw_ui(layout, context)

    def _draw_t_feather_cards(self, layout, context):
        feather_cards.draw_feather_cards_ui(layout, context)

    def _draw_t_body_uv(self, layout, context):
        feather_body_uv.draw_standalone_body_uv_ui(layout, context)

    def _draw_t_texture_paint(self, layout, context):
        texture_paint.draw_texpaint_ui(layout, context)

    def _draw_t_volume_paint(self, layout, context):
        volume_paint.draw_volpaint_ui(layout, context)

    def _draw_t_skin_simulator(self, layout, context):
        skin_simulator.draw_skins_ui(layout, context)


_TOOL_DRAWS = _ToolDraws()


# ============================================================================
# Registration
# ============================================================================

_TOPBAR_DRAW_KEY = "arantools_export_for_unreal_topbar_draw"


def _draw_export_for_unreal_topbar(self, context):
    """Always-accessible 'Checkout' and 'Export for Unreal' buttons in Blender's topbar.

    They only draw if the underlying operators (`pptools.checkout_scene` and 
    `object.exportforunreal`) are registered by their respective addons."""
    
    self.layout.separator(factor=0.5)

    checkout_exists = hasattr(bpy.types, "PPTOOLS_OT_checkout_scene") or \
                      "checkout_scene" in dir(getattr(bpy.ops, "pptools", object()))
    if checkout_exists:
        self.layout.operator("pptools.checkout_scene",
                             text="Checkout File",
                             icon='FILE_TICK')

    op_exists = hasattr(bpy.types, "OBJECT_OT_exportforunreal") or \
                "exportforunreal" in dir(getattr(bpy.ops, "object", object()))
    
    if op_exists:
        self.layout.operator("object.exportforunreal",
                             text="Export for Unreal",
                             icon='EXPORT')


def _purge_orphan_topbar_buttons():
    """Walk the topbar header's internal draw-function list and remove
    any leftover draw functions whose __name__ matches ours. This handles
    stale duplicates left over from prior reloads where the function
    reference was lost (the public remove() API needs the exact function
    object, which we no longer have for those orphans)."""
    hdr = bpy.types.TOPBAR_HT_upper_bar
    target_name = _draw_export_for_unreal_topbar.__name__
    # Blender stores appended draw functions on the bound draw method.
    # Attribute name has varied across versions; check the known ones.
    for attr in ('_draw_funcs', '_draw_funcs_post', '_draw_funcs_pre'):
        funcs = getattr(hdr.draw, attr, None)
        if not funcs:
            continue
        for fn in list(funcs):
            if getattr(fn, '__name__', '') == target_name:
                try:
                    hdr.remove(fn)
                except (ValueError, AttributeError):
                    pass


def _install_topbar_button():
    """Register the topbar button — idempotent across Reload Scripts.

    The trick: `TOPBAR_HT_upper_bar.remove(fn)` only works if `fn` is the
    exact same function OBJECT that was previously appended. After a
    script reload, the new register() has a different module-level fn
    reference, so `remove()` would fail to find the old one and we'd
    end up with duplicate buttons stacking up.

    We keep the stable reference in `bpy.app.driver_namespace` (a persistent
    dict that survives module reload), so each new register can find and
    remove the previous instance before appending the current one."""
    _purge_orphan_topbar_buttons()
    old_fn = bpy.app.driver_namespace.get(_TOPBAR_DRAW_KEY)
    if old_fn is not None:
        try:
            bpy.types.TOPBAR_HT_upper_bar.remove(old_fn)
        except (ValueError, AttributeError):
            pass
    bpy.types.TOPBAR_HT_upper_bar.append(_draw_export_for_unreal_topbar)
    bpy.app.driver_namespace[_TOPBAR_DRAW_KEY] = _draw_export_for_unreal_topbar


def _uninstall_topbar_button():
    fn = bpy.app.driver_namespace.pop(_TOPBAR_DRAW_KEY, None)
    if fn is not None:
        try:
            bpy.types.TOPBAR_HT_upper_bar.remove(fn)
        except (ValueError, AttributeError):
            pass
    # Also try the current module-level reference, in case driver_namespace
    # was wiped between scripts reloads.
    try:
        bpy.types.TOPBAR_HT_upper_bar.remove(_draw_export_for_unreal_topbar)
    except (ValueError, AttributeError):
        pass


class ARANTOOLS_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    # Registered by feather_cards.register(), which runs before this class is registered
    feather_look: bpy.props.PointerProperty(type=feather_cards.ARANTOOLS_PG_FeatherLook)
    # Registered by kimodo_motion.register(), which also runs first
    kimodo: bpy.props.PointerProperty(type=kimodo_motion.ARANTOOLS_PG_KimodoPrefs)

    def draw(self, context):
        feather_cards.draw_feather_look_prefs(self.layout, self.feather_look)
        self.layout.separator()
        kimodo_motion.draw_prefs(self.layout, self.kimodo)


classes = [
    ARANTOOLS_OT_reload_addon,
    ARANTOOLS_OT_clear_search,
    ARANTOOLS_OT_npanel_pin,
    ARANTOOLS_OT_npanel_collapse_all,
    ARANTOOLS_OT_npanel_section,
    ARANTOOLS_OT_npanel_tool,
    ARANTOOLS_OT_tool_help,
    ARANTOOLS_PT_main,
    ARANTOOLS_AddonPreferences,
]


def _tab_file():
    import os
    return os.path.join(bpy.utils.user_resource('CONFIG'), "arantools_last_tab.json")


def _load_last_tab():
    import json
    try:
        with open(_tab_file(), encoding="utf-8") as fh:
            tab = json.load(fh).get("tab")
        tab = _OLD_TABS.get(tab, tab)
        return tab if tab in _SECTION_INFO else None
    except (OSError, ValueError, AttributeError):
        return None


def _save_last_tab(self, context):
    import json
    try:
        with open(_tab_file(), "w", encoding="utf-8") as fh:
            json.dump({"tab": self.arantools_active_tab}, fh)
    except OSError:
        pass


def _apply_last_tab(*_args):
    """Put the remembered tab on every scene (new session, new file, reload)."""
    tab = _load_last_tab()
    try:
        for sc in bpy.data.scenes:
            want = tab or npanel_tab(sc)
            if sc.arantools_active_tab != want:
                sc.arantools_active_tab = want
    except Exception:
        pass
    return None


@bpy.app.handlers.persistent
def _on_load_post(*_args):
    _apply_last_tab()


def register():
    ui_kit.register()
    rigging.register()
    auto_weights.register()
    animation.register()
    stagger_anim.register()
    inertia.register()
    jiggle_wave.register()
    serpentine.register()
    mirror_anim.register()
    cycle_tool.register()
    ballistic.register()
    physics_pass.register()
    cartoonize.register()
    muscle_sim.register()
    physics_preview.register()
    pose_walk.register()
    kimodo_motion.register()
    naming.register()
    weight_tools.register()
    organization.register()
    export.register()
    baking.register()
    island_flatten.register()
    modifier_sync.register()
    tree_inspect.register()
    tree_branch.register()
    tree_uv_geonode.register()
    tree_tubes_geonode.register()
    tree_blend_geonode.register()
    tree_object.register()
    tree_lod.register()
    tree_data_only.register()
    tree_palm_hair.register()
    tree_debug.register()
    tree_sculpt.register()
    tree_rings.register()
    primitive_buildings.register()
    data_bake.register()
    brick_damage.register()
    modeling_pie.register()
    aran_engine.register()
    scene_rescale.register()
    texture_paint.register()
    volume_paint.register()
    skin_simulator.register()
    tree_retopo.register()
    feather_cards.register()
    feather_overlaps.register()
    feather_rig.register()
    feather_normals.register()
    feather_body_uv.register()
    aran_rig.register()

    bpy.types.Scene.arantools_active_tab = bpy.props.EnumProperty(
        items=[(sid, "", label, icon, num)
               for sid, label, icon, _color, num in _SECTIONS],
        default=_load_last_tab() or 'HAIRCARDS',
        update=_save_last_tab,
    )

    bpy.types.Scene.arantools_time_scale = bpy.props.FloatProperty(
        name="Time Scale",
        description="Global physics time scale for Jiggle and Inertia bakes. "
                    "1 = real time, 0.5 = calculated in half-speed slow motion "
                    "(softer, lazier, bigger swings), 2 = fast-forward",
        default=1.0, min=0.05, soft_min=0.1, soft_max=2.0, max=10.0,
        update=lambda self, ctx: jiggle_wave._auto_jiggle(self, ctx),
    )

    bpy.types.Scene.arantools_search = bpy.props.StringProperty(
        name="Search Tools",
        description="Filter tools by name or description",
        default="",
        options={'TEXTEDIT_UPDATE'},
    )

    _tool_desc_map = {entry[0]: entry[2] for entry in _TOOL_REGISTRY}
    for tool_id in _OPEN_TOOL_IDS:
        setattr(bpy.types.Scene, f'arantools_open_{tool_id}',
                bpy.props.BoolProperty(
                    default=(tool_id in ('feather_cards', 'body_uv', 'texture_paint', 'volume_paint', 'skin_simulator')),
                    description=_tool_desc_map[tool_id],
                ))

    for cls in classes:
        bpy.utils.register_class(cls)

    # Add the always-accessible Export-for-Unreal button to the topbar.
    _install_topbar_button()

    # Remember the last open tab across sessions / file loads / reloads.
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)
    bpy.app.timers.register(_apply_last_tab, first_interval=0.1)


def unregister():
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    _uninstall_topbar_button()
    for attr in ('arantools_active_tab', 'arantools_search', *[f'arantools_open_{tid}' for tid in _OPEN_TOOL_IDS]):
        if hasattr(bpy.types.Scene, attr):
            try:
                delattr(bpy.types.Scene, attr)
            except Exception:
                pass
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    for _mod in (
        aran_rig,
        scene_rescale,
        skin_simulator,
        volume_paint,
        texture_paint,
        aran_engine,
        kimodo_motion,
        pose_walk,
        physics_preview,
        muscle_sim,
        cartoonize,
        physics_pass,
        ballistic,
        cycle_tool,
        mirror_anim,
        serpentine,
        jiggle_wave,
        inertia,
        feather_body_uv,
        feather_normals,
        feather_rig,
        feather_overlaps,
        feather_cards,
        tree_retopo,
        modeling_pie,
        brick_damage,
        data_bake,
        primitive_buildings,
        tree_rings,
        tree_debug,
        tree_palm_hair,
        tree_data_only,
        tree_lod,
        tree_sculpt,
        tree_object,
        tree_blend_geonode,
        tree_tubes_geonode,
        tree_uv_geonode,
        tree_branch,
        tree_inspect,
        modifier_sync,
        island_flatten,
        baking,
        export,
        organization,
        weight_tools,
        naming,
        stagger_anim,
        animation,
        auto_weights,
        rigging,
        ui_kit,
    ):
        try:
            _mod.unregister()
        except Exception:
            pass
