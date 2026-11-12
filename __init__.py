bl_info = {
    "name": "Aran Tools",
    "author": "Aran",
    "version": (0, 2, 8),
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
from . import mirror_anim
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
from . import tree_rings
from . import tree_retopo
from . import primitive_buildings
from . import data_bake
from . import brick_damage
import importlib as _importlib
from . import feather_cards
_importlib.reload(feather_cards)
from . import feather_overlaps
_importlib.reload(feather_overlaps)
from . import feather_rig
_importlib.reload(feather_rig)
from . import feather_normals
_importlib.reload(feather_normals)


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
    ('brick_damage',   'Brick Damage',           'Damage brick and stone walls with one appliable Geometry Nodes modifier. Every mesh island is a brick: random rotation/scale/offset, noise-width bevel and a global noise warp, then OCD 2.5.0\'s exact breakage as the cut', 'MODELING', 'MOD_EXPLODE', '_draw_t_brick_damage', False),
    ('select_deform',  'Select Deform Bones',   'Select all bones with the Deform flag enabled',                                    'RIGGING',      'BONE_DATA',          '_draw_t_select_deform',  True),
    ('snap_bones',     'Snap Bones to Empties',  'In Armature Edit Mode, snap the selected bones\' joints to the closest visible empty in the scene', 'RIGGING', 'EMPTY_ARROWS',   '_draw_t_snap_bones',     False),
    ('auto_weights',   'Auto Weights (Selected)','Bind the selected mesh(es) to the armature with Blender\'s Automatic Weights, restricted to the selected bones and/or the selected mesh parts via checkboxes', 'RIGGING', 'MOD_VERTEX_WEIGHT', '_draw_t_auto_weights', False),
    ('feather_rigger', 'Feather Rigger',         'Auto-rig feather or hair mesh islands to bone chains',                            'RIGGING',      'OUTLINER_OB_CURVES', '_draw_t_feather_rigger', False),
    ('join_bind',      'Join & Bind',            'Join costume meshes and bind them to a character by transferring weights',         'RIGGING',      'MOD_DATA_TRANSFER',  '_draw_t_join_bind',      False),
    ('weight_pointer',   'Weight from Pointer',      'Bind mesh islands to bones via sharp edge or UV pointers — requires Auto-Rig Pro', 'RIGGING', 'CURVE_PATH',        '_draw_t_weight_pointer',   False),
    ('island_flatten',   'Flatten Island Weights',   'Average deform bone weights across each mesh island so the island bends as a rigid unit', 'RIGGING', 'MOD_SMOOTH', '_draw_t_island_flatten',   False),
    ('auto_weights_w', 'Auto Weights (Selected)','Bind the selected mesh(es) to the armature with Blender\'s Automatic Weights, restricted to the selected bones and/or the selected mesh parts via checkboxes', 'WEIGHT', 'MOD_VERTEX_WEIGHT', '_draw_t_auto_weights', False),
    ('smart_transfer', 'Smart Weight Transfer',  'Copy vertex weights from a source mesh with interpolation options',               'WEIGHT',       'MOD_DATA_TRANSFER',  '_draw_t_smart_transfer', False),
    ('sync_vgroups',   'Sync Vertex Groups',     'Add missing vertex groups from the armature to the active mesh',                  'WEIGHT',       'GROUP_VERTEX',       '_draw_t_sync_vgroups',   True),
    ('unify_island',   'Unify Island Weights',   'Blend and unify vertex weights uniformly across UV islands',                      'WEIGHT',       'SNAP_FACE',          '_draw_t_unify_island',   False),
    ('island_copy',    'Island Weight Copy',     'Copy weights from one mesh island to others using a base vertex reference',       'WEIGHT',       'COPY_ID',            '_draw_t_island_copy',    False),
    ('contact_flood',  'Contact Weight Flooder', 'Flood vertex weights based on proximity or UV contact with a source object',      'WEIGHT',       'PARTICLE_POINT',     '_draw_t_contact_flood',  False),
    ('island_rigid',   'Rigid Bind by Island',   'For each mesh island, assign weight 1.0 to the closest bone — a rigid bind where each island follows one bone', 'WEIGHT', 'GROUP_BONE',     '_draw_t_island_rigid',   False),
    ('batch_rig',      'Batch Rig Transfer',     'Transfer rigs from a source collection to a target collection in bulk',           'ORGANIZATION', 'ARMATURE_DATA',      '_draw_t_batch_rig',      False),
    ('coll_baker',     'Collection Baker',       'Bake and rename meshes from one collection into another',                         'ORGANIZATION', 'RENDER_STILL',       '_draw_t_coll_baker',     False),
    ('mod_sync',       'Modifier Sync',          'Save a modifier stack from one object and copy or sync it to other objects',       'ORGANIZATION', 'MODIFIER',           '_draw_t_mod_sync',       False),
    ('match_bounds',   'Match Bounding Box',     'Move and scale selected objects to match the bounding box of the active object',  'ORGANIZATION', 'OBJECT_ORIGIN',      '_draw_t_match_bounds',   False),
    ('tree_branch',    'Branch Skeleton',        'Author a tree as a vertex-only mesh. Select the trunk-base vertex, hit Setup, and the tool partitions the skeleton into branches and writes radius/tilt/branch_id attributes for the geonode to read', 'TREE', 'CURVE_PATH', '_draw_t_tree_branch',    False),
    ('tree_tubes',     'Branch Tubes Geonode',   'Add a Geometry Nodes modifier that sweeps a circular profile along each branch of a skeleton, producing closed-tip / open-base tubes with auto UV0', 'TREE', 'MESH_CYLINDER', '_draw_t_tree_tubes', False),
    ('tree_uv',        'Branch UV Geonode',      'Add a Geometry Nodes modifier that bakes wind/identification UVs (UVMap2, UVMap3) and the vertex-color Attribute onto a branch mesh, matching the SpeedTree-style encoding', 'TREE', 'NODETREE', '_draw_t_tree_uv',     False),
    ('tree_blend',     'Branch Blend Geonode',   'Weld the disconnected per-branch tubes into one connected mesh — pulls each child branch base ring inward to its junction point and merges by distance, preserving UVs and color attributes', 'TREE', 'MOD_REMESH',         '_draw_t_tree_blend',     False),
    ('tree_inspect',   'Tree Inspector',         'Dump UV layers, vertex colors, materials, modifiers, and collection hierarchy as a JSON report for reverse-engineering foliage/tree setups', 'TREE', 'VIEWZOOM',          '_draw_t_tree_inspect',   False),
    ('arp_export',     'ARP Batch Export',       'Export selected meshes as FBX files using Auto-Rig Pro naming conventions',       'EXPORT',       'EXPORT',             '_draw_t_arp_export',     False),
    ('export_sets',    'ARP Export Sets',        'Group meshes into named sets and batch-export each as its own FBX via Auto-Rig Pro. Overwrites existing files', 'EXPORT', 'GROUP',          '_draw_t_export_sets',    False),
    ('normal_bake',    'Normal Map Baker',       'Scan for <name> / <name>_High mesh pairs and bake a tangent-space normal map onto each low mesh, writing a PNG per texture to a folder. Selected-to-active or from-multires; per-object, by-material, or manual groups. Restores the scene afterward', 'BAKING', 'NORMALS_FACE', '_draw_t_normal_bake', False),
    ('multires_setup', 'Multires from High Poly','Add a Multires modifier to each low mesh, subdivide it, and shrinkwrap the detail onto the matching high mesh — baking the high-poly shape into the multires for a clean from-multires normal bake', 'BAKING', 'MOD_MULTIRES', '_draw_t_multires_setup', False),
    ('seq_namer',      'Object Sequence Namer',  'Name selected objects as a numbered sequence (e.g. Monkey_01, Monkey_02), filling gaps and respecting existing names', 'NAMING', 'LINENUMBERS_ON', '_draw_t_seq_namer', False),
    ('bone_renamer',   'Bone Renamer',           'Rename bones using a custom token-based format string with auto-counters',        'NAMING',       'SORTALPHA',          '_draw_t_bone_renamer',   False),
    ('anim_org',       'Animation Organization', 'Manage an armature\'s actions: list, create (with Fake User), and auto-set the timeline from a "_NNN" duration suffix', 'ANIMATION', 'ACTION',           '_draw_t_anim_org',       False),
    ('spring_smooth',  'Spring Smooth Curves',   'Damped-spring resample of selected pose bones\' transform curves. Smooths motion between keyframes while preserving stop points', 'ANIMATION', 'IPO_BOUNCE',     '_draw_t_spring_smooth',  False),
    ('inertia_fix',    'Inertia Fix',            'Weighted inertia that moves your existing keys and re-aims handles instead of baking samples. Loop-aware', 'ANIMATION', 'FORCE_DRAG', '_draw_t_inertia_fix', False),
    ('jiggle_bake',    'Jiggle Bake (Loop)',     'Simulate jiggle physics on chosen bones over the scene frame range and bake a seamless loop. Every run restarts from the original animation', 'ANIMATION', 'FORCE_HARMONIC', '_draw_t_jiggle_bake', False),
    ('wave_bake',      'Wave Bake (Chain)',      'Bake a looping travelling wave along the selected bone chain. Every run restarts from the original animation', 'ANIMATION', 'MOD_WAVE', '_draw_t_wave_bake', False),
    ('mirror_anim',    'Mirror Animation',       'Copy the keys of the selected bones onto their mirror bones (.L/.R, _l/_r). Keys and handles are copied, not resampled', 'ANIMATION', 'MOD_MIRROR', '_draw_t_mirror_anim', False),
    ('noise_bones',    'Noise on Bones',         'Add procedural noise FCurve modifiers to pose bones for organic motion',          'ANIMATION',    'FORCE_TURBULENCE',   '_draw_t_noise_bones',    False),
    ('anim_loop',      'Animation Loop Tools',   'Tools for looping animations', 'ANIMATION', 'FILE_REFRESH', '_draw_t_anim_loop', False),
    ('decal_projector', 'Decal Projector',       'Project the active texture from an active plane onto selected meshes, and bake it into a new image.', 'BAKING', 'IMAGE_PLANE', '_draw_t_decal_projector', False),
    ('tree_rings',     'Wood Ring Spiral',       'Generate a randomizable growth-ring spiral between an inner and an outer shape. The spiral winds from inner to outer and never crosses the outer boundary, even when rings overlap. Great for wood-grain texture sources', 'EXTRAS', 'FORCE_VORTEX', '_draw_t_tree_rings', False),
    ('primitive_buildings', 'Primitive Buildings Tool', 'Takes selected meshes, duplicates, joins, Smart UV projects, rotates islands to align wood grain to longest 3D bounding box edge, and separates UVs into quadrants by material', 'EXTRAS', 'MESH_CUBE', '_draw_t_primitive_buildings', False),
    ('tree_retopo',    'Branch Retopo (Sweep)',  'Auto-retopologise an organic branch/tree sculpt into clean quad cylinders with cylinder UVs. Detect an editable centerline skeleton (finds the cylinders / branch splits), then generate surface-fitted rings with smooth junctions. SpeedTree-style clean cage; fine bark detail goes to the Normal Map Baker', 'EXTRAS', 'MESH_CYLINDER', '_draw_t_tree_retopo', False),
    ('feather_cards',  'Feather Object Generator', 'Author feathers as an edge-only mesh with per-edge mesh selection & direction and per-vertex radius, tilt, and smoothing metadata — generated in pure Python without Geometry Nodes', 'HAIRCARDS', 'STRANDS', '_draw_t_feather_cards', False),
    ('vcol_flow',      'Vertex Color Flow',      'Bake the tangents of a drawn curve (one or many splines) into a vertex color on a mesh, as a flow direction. Smoothable, with a moving-arrow debug view that reads the vertex color', 'DATABAKE', 'GROUP_VCOL', '_draw_t_vcol_flow', False),
]

# Only collapsible (non-small) tools need a BoolProperty
_OPEN_TOOL_IDS = [entry[0] for entry in _TOOL_REGISTRY if not entry[6]]


class ARANTOOLS_OT_clear_search(bpy.types.Operator):
    bl_idname = "arantools.clear_search"
    bl_label = "Clear Search"
    bl_description = "Clear the tool search filter"

    def execute(self, context):
        context.scene.arantools_search = ""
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

        search = scene.arantools_search.strip().lower()
        if search:
            self._draw_search(layout, scene, context, search)
            return

        # ── Active tab name ───────────────────────────────────────────────
        tab_info = {
            'MODELING':     ('Modeling',             'EDITMODE_HLT'),
            'RIGGING':      ('Rigging',              'ARMATURE_DATA'),
            'WEIGHT':       ('Weight Tools',         'MOD_VERTEX_WEIGHT'),
            'HAIRCARDS':    ('Haircards & Feathers', 'STRANDS'),
            'ORGANIZATION': ('Organization', 'OUTLINER'),
            'EXPORT':       ('Export',       'EXPORT'),
            'BAKING':       ('Baking',       'NORMALS_FACE'),
            'NAMING':       ('Naming',       'SORTALPHA'),
            'ANIMATION':    ('Animation',    'ANIM'),
            'TREE':         ('Tree Tools',   'OUTLINER_OB_CURVES'),
            'EXTRAS':       ('Extras',       'PLUS'),
            'DATABAKE':     ('Data Bake',    'GROUP_VCOL'),
        }
        tab_name, tab_icon = tab_info[scene.arantools_active_tab]
        layout.label(text=tab_name, icon=tab_icon)
        layout.separator(factor=0.5)

        main_row = layout.row()

        # ── Vertical icon tabs on the left with color coding ──────────────
        tab_col = main_row.column(align=True)
        tab_col.scale_x = 1.3
        tab_col.scale_y = 1.3

        tabs = [
            ('MODELING',     'EDITMODE_HLT',      'COLORSET_10_VEC'),
            ('RIGGING',      'ARMATURE_DATA',     'COLORSET_11_VEC'),
            ('WEIGHT',       'MOD_VERTEX_WEIGHT', 'COLORSET_02_VEC'),
            ('HAIRCARDS',    'STRANDS',           'COLORSET_01_VEC'),
            ('ORGANIZATION', 'OUTLINER',          'COLORSET_06_VEC'),
            ('EXPORT',       'EXPORT',            'COLORSET_12_VEC'),
            ('BAKING',       'NORMALS_FACE',      'COLORSET_09_VEC'),
            ('NAMING',       'SORTALPHA',         'COLORSET_03_VEC'),
            ('ANIMATION',    'ANIM',              'COLORSET_05_VEC'),
            ('TREE',         'OUTLINER_OB_CURVES','COLORSET_04_VEC'),
            ('EXTRAS',       'PLUS',              'COLORSET_07_VEC'),
            ('DATABAKE',     'GROUP_VCOL',        'COLORSET_08_VEC'),
        ]

        for tab_value, tab_icon, color_icon in tabs:
            row = tab_col.row(align=True)
            color_sub = row.row()
            color_sub.scale_x = 0.4
            color_sub.label(text="", icon=color_icon)
            row.prop_enum(scene, 'arantools_active_tab', tab_value, text="", icon=tab_icon)

        tab_col.separator()
        tab_col.operator("arantools.reload_addon", text="", icon='FILE_REFRESH')

        # ── Content area — collapsible tool sections ──────────────────────
        content_col = main_row.column()
        active_tab = scene.arantools_active_tab
        for tool_id, tool_name, tool_desc, tool_tab, tool_icon, draw_method, is_small in _TOOL_REGISTRY:
            if tool_tab != active_tab:
                continue
            box, expanded = self._section(content_col, scene, tool_id, tool_name, tool_icon, is_small)
            if expanded:
                getattr(self, draw_method)(box, context)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _section(self, layout, scene, tool_id, label, icon, is_small=False):
        """Draw a section header. Returns (box, is_expanded).

        Small tools are always expanded with no collapse toggle.
        Collapsible tools show a tooltip (the tool description) on the toggle.
        """
        box = layout.box()
        row = box.row(align=True)
        if is_small:
            row.label(text=label, icon=icon)
            return box, True
        prop_name = f'arantools_open_{tool_id}'
        expanded = getattr(scene, prop_name, True)
        row.prop(scene, prop_name, text="",
                 icon='TRIA_DOWN' if expanded else 'TRIA_RIGHT', emboss=False)
        row.label(text=label, icon=icon)
        return box, expanded

    def _draw_search(self, layout, scene, context, search):
        """Draw filtered tools from all tabs matching the search term."""
        tab_labels = {
            'MODELING':     ('Modeling',             'EDITMODE_HLT'),
            'RIGGING':      ('Rigging',              'ARMATURE_DATA'),
            'WEIGHT':       ('Weight Tools',         'MOD_VERTEX_WEIGHT'),
            'HAIRCARDS':    ('Haircards & Feathers', 'STRANDS'),
            'ORGANIZATION': ('Organization', 'OUTLINER'),
            'EXPORT':       ('Export',       'EXPORT'),
            'BAKING':       ('Baking',       'NORMALS_FACE'),
            'NAMING':       ('Naming',       'SORTALPHA'),
            'ANIMATION':    ('Animation',    'ANIM'),
            'TREE':         ('Tree Tools',   'OUTLINER_OB_CURVES'),
            'EXTRAS':       ('Extras',       'PLUS'),
            'DATABAKE':     ('Data Bake',    'GROUP_VCOL'),
        }
        found = False
        current_tab = None
        for tool_id, tool_name, tool_desc, tool_tab, tool_icon, draw_method, is_small in _TOOL_REGISTRY:
            if search not in tool_name.lower() and search not in tool_desc.lower():
                continue
            found = True
            if tool_tab != current_tab:
                current_tab = tool_tab
                tab_name, tab_icon = tab_labels[tool_tab]
                layout.label(text=tab_name, icon=tab_icon)
            box, expanded = self._section(layout, scene, tool_id, tool_name, tool_icon, is_small)
            if expanded:
                getattr(self, draw_method)(box, context)
        if not found:
            layout.label(text="No tools match your search.", icon='INFO')

    # ── Individual tool content ───────────────────────────────────────────────

    def _draw_t_select_deform(self, layout, context):
        layout.operator("arantools.select_deform_bones", icon='BONE_DATA')

    def _draw_t_snap_bones(self, layout, context):
        props = context.scene.arantools_snap_bones
        obj = context.active_object
        col = layout.column(align=True)

        in_edit = (obj is not None and obj.type == 'ARMATURE'
                   and obj.mode == 'EDIT')
        if not in_edit:
            col.label(text="Enter Armature Edit Mode.", icon='INFO')

        col.prop(props, "snap_mode", text="Snap")
        col.separator()
        col.prop(props, "use_max_distance")
        sub = col.row(align=True)
        sub.enabled = props.use_max_distance
        sub.prop(props, "max_distance")
        col.separator()

        row = col.row()
        row.scale_y = 1.4
        row.enabled = in_edit
        row.operator("arantools.snap_bones_to_empties",
                     text="Snap to Nearest Empty", icon='SNAP_ON')
        col.label(text="Snaps to the closest visible empty.", icon='EMPTY_ARROWS')

    def _draw_t_auto_weights(self, layout, context):
        props = context.scene.arantools_auto_weights

        sel = context.selected_objects
        meshes = [o for o in sel if o.type == 'MESH']
        armature = auto_weights.resolve_armature(context, meshes)

        # ── THE BUTTON (top, always visible) ──────────────────────────────
        run = layout.row()
        run.scale_y = 1.8
        run.enabled = bool(meshes) and armature is not None
        run.operator("arantools.auto_weights_selected",
                     text="Auto Weights", icon='MOD_VERTEX_WEIGHT')

        col = layout.column(align=True)

        # ── Selection status ──────────────────────────────────────────────
        if not meshes:
            col.label(text="Select mesh(es) (+ the armature).", icon='ERROR')
        elif armature is None:
            col.label(text="Select the armature, or a rigged mesh.",
                      icon='ERROR')
        else:
            col.label(text=f"{len(meshes)} mesh(es)  →  {armature.name}",
                      icon='CHECKMARK')

        col.separator()

        # ── Scope checkboxes ──────────────────────────────────────────────
        col.label(text="Scope:", icon='FILTER')
        col.prop(props, "only_selected_bones")
        if props.only_selected_bones:
            col.label(text="No bones selected = all deform bones.",
                      icon='BONE_DATA')
        col.prop(props, "only_selected_verts")
        if props.only_selected_verts:
            col.label(text="Select verts in Edit Mode to redo the bind.",
                      icon='INFO')
            col.label(text="Selected parts are rigged as their own mesh.",
                      icon='INFO')

        col.separator()
        col.prop(props, "contrast", slider=True)
        col.label(text=">1 sharper / harder, <1 softer blends.", icon='INFO')

        col.separator()
        box = layout.box()
        bcol = box.column(align=True)
        bcol.label(text="Remove Groups by Name", icon='GROUP_VERTEX')
        bcol.prop(props, "remove_filter", text="Contains")
        bcol.operator("arantools.remove_weight_groups",
                      text="Remove + Renormalize", icon='TRASH')

    def _draw_t_feather_rigger(self, layout, context):
        fr = context.scene.arantools_feather_rig
        col = layout.column(align=True)
        col.prop(fr, "target_armature")
        col.separator()
        col.label(text="Matching:", icon='CON_TRACKTO')
        col.prop(fr, "pointer_method", text="Island Pointer")
        col.prop(fr, "bone_target", text="Measure to")
        col.separator()
        col.label(text="Weighting:", icon='MOD_VERTEX_WEIGHT')
        col.prop(fr, "weight_method", text="Method")
        col.prop(fr, "chain_length")
        col.prop(fr, "exclusive_chains")
        col.separator()
        col.label(text="Bone Filters:", icon='FILTER')
        col.prop(fr, "use_selected_only")
        col.prop(fr, "filter_include", text="Include")
        col.prop(fr, "filter_exclude", text="Exclude")
        col.separator()
        run_row = col.row()
        run_row.enabled = fr.target_armature is not None
        run_row.scale_y = 1.4
        run_row.operator("arantools.rig_feathers", icon='AUTO')
        if fr.weight_method == 'ARP':
            col.label(text="Requires Auto-Rig Pro", icon='ERROR')

    def _draw_t_join_bind(self, layout, context):
        props = context.scene.arantools_adv_rigging
        col = layout.column(align=True)
        col.label(text="Step 1 — Join", icon='OBJECT_DATAMODE')
        col.label(text="Select costume meshes in viewport first", icon='MOUSE_LMB')
        col.prop(props, "target_collection", text="Output Collection")
        col.operator("arantools.join_targets", text="Join Selected into One Mesh", icon='OBJECT_DATAMODE')
        col.separator()
        col.label(text="Step 2 — Bind", icon='ARMATURE_DATA')
        col.label(text="Make the joined mesh active first", icon='MOUSE_LMB')
        col.prop(props, "source_mesh", text="Rigged Body")
        col.prop(props, "mapping_method", text="Vertex Mapping")
        col.operator("arantools.bind_and_transfer", text="Bind & Copy Weights", icon='ARMATURE_DATA')

    def _draw_t_weight_pointer(self, layout, context):
        props = context.scene.arantools_adv_rigging
        col = layout.column(align=True)
        col.prop(props, "sharp_edge_pointer_method", text="Pointer By")
        col.prop(props, "chain_length")
        col.operator("arantools.weight_from_pointer", icon='CURVE_PATH')
        col.operator("arantools.direct_arp_bind", icon='LINKED')

    def _draw_t_island_flatten(self, layout, context):
        props = context.scene.arantools_island_flatten
        col = layout.column(align=True)
        col.prop(props, "blend", slider=True)
        col.prop(props, "only_selected")
        col.separator()
        col.operator("arantools.island_flatten_weights", icon='MOD_SMOOTH')

    def _draw_t_smart_transfer(self, layout, context):
        props = context.scene.arantools_smart_transfer
        col = layout.column(align=True)
        col.prop(props, "source_mesh")
        col.prop(props, "interp_mode", text="")
        col.prop(props, "clean_empty")
        col.operator("arantools.smart_weight_transfer", icon='ARMATURE_DATA')

    def _draw_t_sync_vgroups(self, layout, context):
        layout.label(text="Active mesh must have an armature.", icon='INFO')
        layout.operator("arantools.sync_vertex_groups", icon='FILE_REFRESH')

    def _draw_t_unify_island(self, layout, context):
        props = context.scene.arantools_unify_weights
        col = layout.column(align=True)
        col.prop(props, "blend", slider=True)
        col.prop(props, "only_selected")
        col.operator("arantools.unify_island_weights", icon='FULLSCREEN_ENTER')

    def _draw_t_island_copy(self, layout, context):
        props = context.scene.arantools_island_copy
        col = layout.column(align=True)
        col.prop(props, "base_vertex_method", text="Base By")
        if props.base_vertex_method == 'ATTRIBUTE':
            col.prop(props, "base_attribute_name")
        col.prop(props, "blend_factor", slider=True)
        col.prop(props, "only_selected")
        col.operator("arantools.island_weight_copy", icon='FORWARD')

    def _draw_t_contact_flood(self, layout, context):
        props = context.scene.arantools_contact_flood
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
        col.operator("arantools.contact_flood", icon='DRIVER_DISTANCE')

    def _draw_t_island_rigid(self, layout, context):
        props = context.scene.arantools_island_rigid
        col = layout.column(align=True)
        col.prop(props, "armature")
        if props.armature is None:
            col.label(text="Empty = auto-detect from the active mesh.",
                      icon='INFO')
        col.separator()
        col.prop(props, "measure", text="")
        col.prop(props, "deform_only")
        col.prop(props, "only_selected")
        col.prop(props, "bind_to_armature")
        col.separator()
        row = col.row()
        row.scale_y = 1.3
        row.operator("arantools.island_rigid_bind", icon='GROUP_BONE')
        col.label(text="Each island → weight 1.0 to its nearest bone.",
                  icon='BONE_DATA')

    def _draw_t_batch_rig(self, layout, context):
        props = context.scene.arantools_rt_props
        col = layout.column(align=True)
        col.prop(props, "source_collection")
        col.prop(props, "gt_collection")
        col.prop(props, "target_collection")
        col.separator()
        col.prop(props, "apply_modifiers")
        col.prop(props, "transfer_method", text="")
        col.separator()
        col.operator("arantools.rt_populate_list", icon='FILE_REFRESH')
        if props.binding_list:
            layout.label(text="Source -> Ground Truth:")
            layout.template_list(
                "ARANTOOLS_UL_RT_BindingList", "",
                props, "binding_list",
                props, "binding_index",
                rows=4,
            )
            row = layout.row()
            row.enabled = bool(props.target_collection)
            row.operator("arantools.rt_execute_rigging", icon='PLAY')
            if not props.target_collection:
                layout.label(text="Select a Target Collection!", icon='ERROR')

    def _draw_t_coll_baker(self, layout, context):
        bake_props = context.scene.arantools_bake_scene
        col = layout.column(align=True)
        col.prop(bake_props, "source_collection")
        col.prop(bake_props, "target_collection")
        if bake_props.source_collection:
            layout.separator()
            mesh_box = layout.box()
            mesh_box.label(text="Set Target Names:", icon='OUTLINER_OB_MESH')
            for obj in bake_props.source_collection.objects:
                if obj.type != 'MESH':
                    continue
                row = mesh_box.row(align=True)
                row.label(text=obj.name, icon='MESH_DATA')
                row.prop(obj.arantools_bake_props, "target_name", text="")
            row = layout.row()
            row.scale_y = 1.4
            row.operator("arantools.collection_bake", icon='RENDER_STILL')
        else:
            layout.label(text="Select a Source Collection.", icon='INFO')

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
        col.prop(props, "source_image")
        col.separator()
        first_obj = next((item.obj for item in props.receivers if item.obj and item.obj.type == 'MESH'), None)
        if first_obj:
            col.prop_search(props, "target_uv_name", first_obj.data, "uv_layers", text="Target UV Map")
        else:
            col.prop(props, "target_uv_name", text="Target UV Map (Need Receiver)")
        col.prop(props, "resolution")
        col.prop(props, "output_name")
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
        row = col.row()
        row.scale_y = 1.5
        row.operator("arantools.decal_projector", text="Bake Decal", icon='RENDER_STILL')
        
        col.separator()
        col.operator("arantools.decal_proj_open_image", icon='IMAGE_DATA')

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

    def _draw_t_tree_branch(self, layout, context):
        from . import tree_branch as _tb
        obj = context.active_object
        col = layout.column(align=True)

        # ── Object Mode: offer to spawn a fresh skeleton ──────────────────
        if obj is None or obj.type != 'MESH':
            col.label(text="No mesh active.", icon='INFO')
            col.operator("arantools.tree_new_skeleton",
                         text="New Tree Skeleton", icon='ADD')
            return

        if obj.mode != 'EDIT':
            col.label(text="Object Mode.", icon='OBJECT_DATA')
            col.operator("arantools.tree_new_skeleton",
                         text="New Tree Skeleton", icon='ADD')
            # Root status is still meaningful in object mode (read-only)
            root_idx = _tb.get_root_vert_index(obj.data)
            rbox = layout.box()
            if root_idx is None:
                rbox.label(text="Root: (not set)", icon='X')
            else:
                rbox.label(text=f"Root: vertex #{root_idx}",
                           icon='RADIOBUT_ON')
            self._draw_branch_attr_status(layout, obj.data)
            col2 = layout.column(align=True)
            col2.label(text="Enter Edit Mode to author / re-analyze.",
                       icon='INFO')
            col2.operator("arantools.tree_clear_branch_skeleton",
                          text="Clear Attributes", icon='X')
            return

        # ── Edit Mode ─────────────────────────────────────────────────────
        # Setup button at the TOP — the artist's primary action.
        props = context.scene.arantools_tree_branch
        root_idx = _tb.get_root_vert_index(obj.data)

        top = layout.column(align=True)
        op_row = top.row()
        op_row.scale_y = 1.6
        op_row.enabled = root_idx is not None
        op_row.operator("arantools.tree_setup_branch_skeleton",
                        text="Setup Branch Skeleton", icon='CURVE_PATH')
        if root_idx is None:
            top.label(text="Designate a root vertex first.", icon='INFO')

        # ── Root vertex: the persistent trunk base ────────────────────────
        rbox = layout.box()
        if root_idx is None:
            rbox.label(text="Root: (not set)", icon='X')
        else:
            rbox.label(text=f"Root: vertex #{root_idx}", icon='RADIOBUT_ON')
        rrow = rbox.row(align=True)
        rrow.operator("arantools.tree_set_root_from_selection",
                      text="Set From Selection", icon='RESTRICT_SELECT_OFF')
        sub = rrow.row(align=True)
        sub.enabled = root_idx is not None
        sub.operator("arantools.tree_select_root",
                     text="Select", icon='RESTRICT_SELECT_OFF')
        sub.operator("arantools.tree_clear_root", text="", icon='X')

        # ── Collapsible settings ──────────────────────────────────────────
        settings = layout.box()
        header = settings.row(align=True)
        header.prop(props, "show_settings",
                    icon='TRIA_DOWN' if props.show_settings else 'TRIA_RIGHT',
                    text="", emboss=False)
        header.label(text="Trunk Base / Taper Curves / Preserve",
                     icon='SETTINGS')

        if props.show_settings:
            settings.prop(props, "base_radius", text="Base Radius")
            settings.label(text="Child branches inherit from the parent's "
                                "radius at the junction.", icon='INFO')

            # Three per-category taper curves (X = 0 base → 1 tip)
            settings.separator()
            settings.label(text="Taper Curves   (X: base → tip,  Y: radius mul)",
                           icon='IPO_EASE_IN_OUT')
            any_missing = any(_tb.get_taper_curve_node(n) is None
                              for n in (_tb.CURVE_TRUNK, _tb.CURVE_BRANCH,
                                        _tb.CURVE_ROOT))
            if any_missing:
                settings.operator("arantools.tree_ensure_taper_curves",
                                  text="Create Taper Curves", icon='FCURVE')
            else:
                for label_text, curve_name in (("Trunk",    _tb.CURVE_TRUNK),
                                               ("Branches", _tb.CURVE_BRANCH),
                                               ("Roots",    _tb.CURVE_ROOT)):
                    node = _tb.get_taper_curve_node(curve_name)
                    sub = settings.box()
                    sub.label(text=label_text, icon='FCURVE')
                    sub.template_curve_mapping(node, "mapping")

            settings.separator()
            settings.label(text="Preserve On Re-bake", icon='LOCKED')
            prow = settings.column(align=True)
            prow.prop(props, "preserve_radius")
            prow.prop(props, "preserve_tilt")

        # ── Workflow hint + Clear ─────────────────────────────────────────
        layout.label(
            text="Extrude verts → Set Root → Setup. Root is sticky.",
            icon='INFO')
        layout.operator("arantools.tree_clear_branch_skeleton",
                        text="Clear Attributes", icon='X')

        self._draw_branch_attr_status(layout, obj.data)

    def _draw_branch_attr_status(self, layout, mesh):
        """Show which skeleton attributes are present on the mesh."""
        wanted = ('branch_id', 'branch_depth', 'is_branch_entry',
                  'branch_t', 'radius', 'tilt', 'is_root')
        present = [n for n in wanted if n in mesh.attributes]
        if not present:
            return
        box = layout.box()
        box.label(text="Skeleton attributes present:", icon='CHECKMARK')
        grid = box.grid_flow(columns=2, align=True)
        for n in present:
            grid.label(text=n, icon='DOT')
        if len(present) < len(wanted):
            missing = [n for n in wanted if n not in present]
            box.label(text=f"Missing: {', '.join(missing)}", icon='ERROR')

    def _draw_t_tree_tubes(self, layout, context):
        from . import tree_tubes_geonode as _tubes
        col = layout.column(align=True)

        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            col.label(text="Select a mesh object.", icon='INFO')
            return

        # Pre-flight: the skeleton attrs must exist
        wanted_attrs = ('is_branch_entry', 'radius')
        missing = [a for a in wanted_attrs if a not in obj.data.attributes]
        if missing:
            col.label(text=f"Missing attributes: {', '.join(missing)}",
                      icon='ERROR')
            col.label(text="Run Branch Skeleton → Setup first.", icon='INFO')

        ng = bpy.data.node_groups.get(_tubes.GEONODE_NAME)
        if ng is None:
            col.label(text="Node group not yet created.", icon='INFO')
        else:
            col.label(text=f"Node group: {ng.name}", icon='NODETREE')

        has_mod = any(m.type == 'NODES' and m.node_group == ng
                      for m in obj.modifiers) if ng else False
        if has_mod:
            col.label(text="Modifier is on this mesh.", icon='CHECKMARK')

        col.separator()
        op_row = col.row()
        op_row.scale_y = 1.4
        op_row.enabled = not has_mod and not missing
        op_row.operator("arantools.tree_add_tubes_geonode",
                        text="Add to Active Mesh", icon='ADD')
        col.operator("arantools.tree_rebuild_tubes_geonode",
                     text="Rebuild Group from Source", icon='FILE_REFRESH')

        info = layout.box()
        info.label(text="Output:", icon='MESH_CYLINDER')
        info.label(text="• One tube per branch, joined by branch_id")
        info.label(text="• Tip caps closed, base caps open")
        info.label(text="• Auto UV map 'UVMap' (editable after apply)")
        info.label(text="• Skeleton attrs carry through for the UV geonode",
                   icon='INFO')

    def _draw_t_tree_blend(self, layout, context):
        from . import tree_blend_geonode as _blend
        col = layout.column(align=True)

        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            col.label(text="Select a mesh object.", icon='INFO')
            return

        ng = bpy.data.node_groups.get(_blend.GEONODE_BLEND_NAME)
        if ng is None:
            col.label(text="Node group not yet created.", icon='INFO')
        else:
            col.label(text=f"Node group: {ng.name}", icon='NODETREE')

        has_mod = any(m.type == 'NODES' and m.node_group == ng
                      for m in obj.modifiers) if ng else False
        if has_mod:
            col.label(text="Modifier is on this mesh.", icon='CHECKMARK')

        col.separator()
        op_row = col.row()
        op_row.scale_y = 1.4
        op_row.enabled = not has_mod
        op_row.operator("arantools.tree_add_blend_geonode",
                        text="Add to Active Mesh", icon='ADD')
        col.operator("arantools.tree_rebuild_blend_geonode",
                     text="Rebuild Group from Source", icon='FILE_REFRESH')

        info = layout.box()
        info.label(text="Place in modifier stack:", icon='MOD_REMESH')
        info.label(text="  Tubes → Blend → Branch UV")
        info.label(text="  (UVs are written AFTER blending)", icon='INFO')
        info.separator()
        info.label(text="What it does:", icon='QUESTION')
        info.label(text="• Instances a flared frustum (the 'collar') at")
        info.label(text="  each child branch's junction with its parent.")
        info.label(text="• Collar top welds to the child base ring.")
        info.label(text="• Collar bottom flares outward to hide the gap.")
        info.label(text="• Subdivision Surface smooths the seam.")
        info.label(text="• UVs / color / branch_* propagate to the collar.")
        info.label(text="• Trunk is left alone (no parent to bridge to).")
        info.separator()
        info.label(text="Needs parent_junction_x/y/z on the skeleton —",
                   icon='INFO')
        info.label(text="re-run Setup Branch Skeleton if missing.")

    def _draw_t_tree_uv(self, layout, context):
        from . import tree_uv_geonode as _uv
        col = layout.column(align=True)

        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            col.label(text="Select a mesh object.", icon='INFO')
            return

        # Group status
        ng = bpy.data.node_groups.get(_uv.GEONODE_NAME)
        if ng is None:
            col.label(text="Node group not yet created.", icon='INFO')
        else:
            col.label(text=f"Node group: {ng.name}", icon='NODETREE')

        # Modifier status on active obj
        has_mod = any(m.type == 'NODES' and m.node_group == ng
                      for m in obj.modifiers) if ng else False
        if has_mod:
            col.label(text="Modifier is on this mesh.", icon='CHECKMARK')
        col.separator()

        op_row = col.row()
        op_row.scale_y = 1.4
        op_row.enabled = not has_mod
        op_row.operator("arantools.tree_add_uv_geonode",
                        text="Add to Active Mesh", icon='ADD')

        col.operator("arantools.tree_rebuild_uv_geonode",
                     text="Rebuild Group from Source", icon='FILE_REFRESH')

        col.separator()
        info = layout.box()
        # Post-conversion helper: fix UV layer order after Apply Modifiers
        layout.separator()
        fix_box = layout.box()
        fix_box.label(text="After Convert-to-Mesh / Apply Modifiers:",
                      icon='UV_DATA')
        fix_box.label(text="UV layers may be jumbled — force the order:")
        fix_box.label(text="  [0] UVMap  [1] UVMap1  [2] UVMap2  [3] UVMap3")
        fr = fix_box.row()
        fr.scale_y = 1.3
        fr.operator("arantools.tree_fix_uv_order",
                    text="Fix UV Layer Order on Selected",
                    icon='FILE_REFRESH')

        info = layout.box()
        info.label(text="Wood outputs (FACE_CORNER):", icon='UV_DATA')
        info.label(text="• UVMap2 = (branch_base_z, tree_max_z)")
        info.label(text="• UVMap3 = (0, 1)   (placeholder)")
        info.label(text="• UVMap1 = (branch_base_x, branch_base_y + 1)")
        info.label(text="• Attribute:")
        info.label(text="    trunk    = (0.0001, 0, 0, 1)")
        info.label(text="    branch   = (0.001,  0, 0, branch_t)")

        # ── Leaves UV geonode (separate node group, separate modifier) ──
        layout.separator()
        leaves = layout.column(align=True)
        leaves.label(text="Leaves UV Geonode", icon='OUTLINER_OB_GREASEPENCIL')
        ng_l = bpy.data.node_groups.get(_uv.GEONODE_LEAVES_NAME)
        if ng_l is None:
            leaves.label(text="Node group not yet created.", icon='INFO')
        else:
            leaves.label(text=f"Node group: {ng_l.name}", icon='NODETREE')
        has_leaves_mod = any(m.type == 'NODES' and m.node_group == ng_l
                             for m in obj.modifiers) if ng_l else False
        if has_leaves_mod:
            leaves.label(text="Modifier is on this mesh.", icon='CHECKMARK')

        lrow = leaves.row()
        lrow.scale_y = 1.3
        lrow.enabled = not has_leaves_mod
        lrow.operator("arantools.tree_add_leaves_uv_geonode",
                      text="Add to Active Mesh", icon='ADD')
        leaves.operator("arantools.tree_rebuild_leaves_uv_geonode",
                        text="Rebuild Leaves Group", icon='FILE_REFRESH')

        linfo = layout.box()
        linfo.label(text="Leaves outputs (sampled from nearest trunk tip):",
                    icon='UV_DATA')
        linfo.label(text="• UVMap2 = (tip.branch_base_z, tree_max_z)")
        linfo.label(text="• UVMap3 = (0, 1)")
        linfo.label(text="• UVMap1 = (tip.bx, tip.by + 1)")
        linfo.label(text="• Attribute = (0.001, 0.001, random_B, 1)")
        linfo.label(text="    B is a per-face random in [0, 1]")
        linfo.label(text="Set 'Trunk' object input on the modifier!",
                    icon='INFO')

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

    def _draw_t_tree_inspect(self, layout, context):
        props = context.scene.arantools_tree_inspect
        col = layout.column(align=True)

        col.prop(props, "scope", expand=True)
        col.prop(props, "output_folder", text="Folder")
        col.prop(props, "output_filename", text="File")
        col.prop(props, "copy_to_clipboard")
        col.separator()
        csv_row = col.column(align=True)
        csv_row.prop(props, "export_loop_csv")
        if props.export_loop_csv:
            csv_row.prop(props, "csv_max_rows", text="Row Limit (0 = all)")
        col.separator()

        # Status line — how many meshes the operator will hit
        if props.scope == 'SELECTED':
            count = sum(1 for o in context.selected_objects if o.type == 'MESH')
            if count == 0:
                col.label(text="No mesh selected.", icon='ERROR')
            else:
                col.label(text=f"{count} selected mesh(es) will be inspected.",
                          icon='MESH_DATA')
        else:
            count = sum(1 for o in bpy.data.objects if o.type == 'MESH')
            col.label(text=f"{count} mesh(es) in file will be inspected.",
                      icon='MESH_DATA')

        run = col.row()
        run.scale_y = 1.4
        run.operator("arantools.tree_inspect",
                     text="Inspect & Dump Report", icon='VIEWZOOM')
        col.label(text="Reports UV ranges, vcolor distributions, shaders, mods.",
                  icon='INFO')

        # ── UV validator: checks the final evaluated mesh matches the
        # SpeedTree-style encoding the geonodes are supposed to produce.
        layout.separator()
        vbox = layout.box()
        vbox.label(text="UV Encoding Validator", icon='CHECKMARK')
        vbox.label(text="Runs on the FINAL evaluated mesh (post-modifiers).",
                   icon='INFO')
        sel_count = sum(1 for o in context.selected_objects
                        if o.type == 'MESH')
        vrow = vbox.row()
        vrow.scale_y = 1.3
        vrow.enabled = sel_count > 0
        vrow.operator("arantools.tree_validate_uvs",
                      text=f"Validate UVs ({sel_count} mesh)" if sel_count == 1
                           else f"Validate UVs ({sel_count} meshes)",
                      icon='UV_DATA')
        vbox.label(text="Results: info bar summary + clipboard + console.",
                   icon='CONSOLE')

        # ── Hand-edited geonode → source dump ─────────────────────────
        layout.separator()
        dbox = layout.box()
        dbox.label(text="Capture Hand-Edited Geonodes", icon='NODETREE')
        dbox.label(text="Serializes both UV node groups to JSON",
                   icon='COPYDOWN')
        dbox.label(text="(clipboard + tree_uv_geonodes_dump.json).",
                   icon='BLANK1')
        drow = dbox.row()
        drow.scale_y = 1.3
        drow.operator("arantools.tree_dump_uv_geonodes",
                      text="Dump UV Geonodes to Clipboard",
                      icon='NODETREE')

    def _draw_t_mod_sync(self, layout, context):
        props = context.scene.arantools_mod_sync
        col   = layout.column(align=True)

        # ── Source object ──────────────────────────────────────────────────
        col.label(text="Source Object:", icon='OBJECT_DATA')
        row = col.row(align=True)
        row.prop(props, "source_object", text="")
        row.operator("arantools.modsync_save_stack",
                     text="Save Stack", icon='IMPORT')
        col.separator()

        # ── Modifier checklist ─────────────────────────────────────────────
        if props.modifier_items:
            col.label(text="Modifiers to Copy:", icon='MODIFIER')
            mod_box = col.box()
            mod_col = mod_box.column(align=True)
            for item in props.modifier_items:
                row = mod_col.row(align=True)
                row.prop(item, "enabled", text="")
                row.label(text=item.mod_name, icon='MODIFIER_DATA')
                row.label(text=item.mod_type)
            col.separator()

            col.prop(props, "replace_all")
            col.separator()
            copy_row = col.row(align=True)
            copy_row.scale_y = 1.3
            if props.replace_all:
                copy_row.operator("arantools.modsync_copy_to_selected",
                                  text="Replace on Selected", icon='TRASH')
            else:
                copy_row.operator("arantools.modsync_copy_to_selected",
                                  text="Copy to Selected", icon='COPYDOWN')
        else:
            col.label(text="Pick a source object, then Save Stack.", icon='INFO')

        col.separator()

        # ── Last targets / reapply ─────────────────────────────────────────
        # Only show when a stack is loaded AND targets exist — the button
        # silently fails without both, so don't show it in a broken state.
        if props.modifier_items:
            if props.last_targets:
                col.label(
                    text=f"Last selection  ({len(props.last_targets)} object(s)):",
                    icon='RESTRICT_SELECT_OFF',
                )
                tgt_box = col.box()
                tgt_col = tgt_box.column(align=True)
                for entry in props.last_targets:
                    exists = bpy.data.objects.get(entry.obj_name) is not None
                    tgt_col.label(
                        text=entry.obj_name,
                        icon='OBJECT_DATA' if exists else 'ERROR',
                    )
                col.separator()
                col.operator("arantools.modsync_reapply_last", icon='FILE_REFRESH')
            else:
                col.label(text="No previous selection saved.", icon='INFO')

    def _draw_t_match_bounds(self, layout, context):
        layout.operator("arantools.match_bounds", icon='OBJECT_ORIGIN')

    def _draw_t_seq_namer(self, layout, context):
        props = context.scene.arantools_seq_namer
        col = layout.column(align=True)
        col.prop(props, "base_name", text="Base Name")
        row = col.row(align=True)
        row.prop(props, "padding", text="Digits")
        col.separator()
        col.prop(props, "replace_existing")
        col.separator()
        col.operator("arantools.sequence_name_objects", icon='LINENUMBERS_ON')

    def _draw_t_bone_renamer(self, layout, context):
        scene = context.scene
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
        col.separator()
        row = col.row(align=True)
        row.operator("arantools.rename_bone", text='Rename  (Alt+Shift+R)', icon='GREASEPENCIL')
        col.operator("arantools.reset_counter", text='Reset Counter  (Shift+Y)', icon='LOOP_BACK')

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
        col.template_list(
            "ARANTOOLS_UL_AnimOrg_Actions", "",
            bpy.data, "actions",
            props, "action_index",
            rows=8,
        )
        filt = col.row(align=True)
        filt.prop(props, "only_armature_actions", toggle=True)
        filt.prop(props, "auto_sync_timeline", toggle=True)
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
        col.label(text=f"Loop range: {scene.frame_start} - {scene.frame_end}", icon='TIME')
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
    def _draw_t_mirror_anim(self, layout, context):
        col = layout.column(align=True)
        col.label(text='Select bones (Pose Mode).', icon='INFO')
        col.label(text='Mirror bones: .L/.R, _l/_r, Left/Right.')
        row = col.row()
        row.scale_y = 1.4
        row.operator('arantools.mirror_anim', text='Mirror to Other Side', icon='MOD_MIRROR')

    def _draw_t_wave_bake(self, layout, context):
        scene = context.scene
        p = scene.arantools_wave
        col = layout.column(align=True)
        col.label(text=f"Loop range: {scene.frame_start} - {scene.frame_end}", icon='TIME')
        col.label(text="Selected bones = chain (root to tip).", icon='INFO')
        col.prop(p, "cycles", text="Frequency (x)")
        col.prop(p, "phase_mode", text="Shape")
        if p.phase_mode == 'WAVES':
            col.prop(p, "chain_waves", text="Waves Along Chain")
        else:
            col.prop(p, "phase", text="Delay / Bone")
        col.prop(p, "amplitude")
        col.prop(p, "tip_scale")
        col.prop(p, "z_offset")
        col.prop(p, "key_mode")
        if p.key_mode == 'STEPS':
            col.prop(p, "key_step")
        else:
            col.prop(p, "snap_keys")
        row = col.row(align=True)
        row.prop(p, "reverse", toggle=True)
        row.prop(p, "additive", toggle=True)
        col.separator()
        r = col.row()
        r.scale_y = 1.4
        r.operator("arantools.wave_bake", icon='MOD_WAVE')
        row = col.row(align=True)
        o = row.operator("arantools.rot_bake_restore", text="Restore Original", icon='LOOP_BACK')
        o.kind = 'WAVE'
        o = row.operator("arantools.rot_bake_commit", text="Keep Result", icon='CHECKMARK')
        o.kind = 'WAVE'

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
        col.prop(context.scene, 'arantools_fix_loop_duration')
        col.operator("arantools.fix_loop", icon='FILE_REFRESH', text="Fix Loop")
        col.operator("arantools.apply_cycles", icon='FILE_REFRESH', text="Add Cycles Before Noise")

    def _draw_t_vcol_flow(self, layout, context):
        data_bake.draw_vcol_flow_ui(layout, context)

    def _draw_t_brick_damage(self, layout, context):
        brick_damage.draw_ui(layout, context)

    def _draw_t_feather_cards(self, layout, context):
        feather_cards.draw_feather_cards_ui(layout, context)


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

    def draw(self, context):
        feather_cards.draw_feather_look_prefs(self.layout, self.feather_look)


classes = [
    ARANTOOLS_OT_reload_addon,
    ARANTOOLS_OT_clear_search,
    ARANTOOLS_PT_main,
    ARANTOOLS_AddonPreferences,
]


def register():
    rigging.register()
    auto_weights.register()
    animation.register()
    inertia.register()
    jiggle_wave.register()
    mirror_anim.register()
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
    tree_rings.register()
    primitive_buildings.register()
    data_bake.register()
    brick_damage.register()
    tree_retopo.register()
    feather_cards.register()
    feather_overlaps.register()
    feather_rig.register()
    feather_normals.register()

    bpy.types.Scene.arantools_active_tab = bpy.props.EnumProperty(
        items=[
            ('MODELING',      "", "Modeling",             'EDITMODE_HLT',       11),
            ('RIGGING',       "", "Rigging",              'ARMATURE_DATA',      0),
            ('WEIGHT',        "", "Weight Tools",         'MOD_VERTEX_WEIGHT',  1),
            ('HAIRCARDS',     "", "Haircards & Feathers", 'STRANDS',            9),
            ('ORGANIZATION',  "", "Organization",         'OUTLINER',           2),
            ('EXPORT',        "", "Export",               'EXPORT',             3),
            ('BAKING',        "", "Baking",               'NORMALS_FACE',       4),
            ('NAMING',        "", "Naming",               'SORTALPHA',          5),
            ('ANIMATION',     "", "Animation",            'ANIM',               6),
            ('TREE',          "", "Tree Tools",           'OUTLINER_OB_CURVES', 7),
            ('EXTRAS',        "", "Extras",               'PLUS',               8),
            ('DATABAKE',      "", "Data Bake",            'GROUP_VCOL',         10),
        ],
        default='HAIRCARDS',
    )

    bpy.types.Scene.arantools_time_scale = bpy.props.FloatProperty(
        name="Time Scale",
        description="Global physics time scale for Jiggle and Inertia bakes. "
                    "1 = real time, 0.5 = calculated in half-speed slow motion "
                    "(softer, lazier, bigger swings), 2 = fast-forward",
        default=1.0, min=0.05, soft_min=0.1, soft_max=2.0, max=10.0,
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
                    default=(tool_id == 'feather_cards'),
                    description=_tool_desc_map[tool_id],
                ))

    for cls in classes:
        bpy.utils.register_class(cls)

    # Add the always-accessible Export-for-Unreal button to the topbar.
    _install_topbar_button()


def unregister():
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
        mirror_anim,
        jiggle_wave,
        inertia,
        feather_normals,
        feather_rig,
        feather_overlaps,
        feather_cards,
        tree_retopo,
        brick_damage,
        data_bake,
        primitive_buildings,
        tree_rings,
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
        animation,
        auto_weights,
        rigging,
    ):
        try:
            _mod.unregister()
        except Exception:
            pass
