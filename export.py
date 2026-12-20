import bpy
import os
from bpy.types import Operator


def _format_name(original, remove_str, prefix, suffix):
    name = original
    if remove_str:
        for token in [t.strip() for t in remove_str.split(',')]:
            if token:
                name = name.replace(token, "")
    return bpy.path.clean_name(f"{prefix}{name}{suffix}")


def _get_final_filename(original_name, props):
    return _format_name(original_name, props.remove_str,
                        props.prefix_str, props.suffix_str)


def _get_anim_filename(action_name, props):
    return _format_name(action_name, props.anim_remove_str,
                        props.anim_prefix_str, props.anim_suffix_str)


def _iter_armature_actions(armature):
    """Yield every action in the file whose F-curves animate pose bones —
    a heuristic for 'actions that belong to an armature' since Blender
    doesn't track which armature an action was created for."""
    if armature is None:
        return
    from .animation import _iter_action_fcurves  # layered (Blender 4.4+) safe
    for action in bpy.data.actions:
        for fc in _iter_action_fcurves(action):
            if fc.data_path.startswith('pose.bones['):
                yield action
                break


def _batch_files(context, props):
    """Mesh files 'Export Meshes' writes, as (name, [meshes]) pairs — one FBX
    each. The Export List's ticked files when it has any, otherwise one file
    per selected mesh. Files with no live meshes are left out."""
    if props.batch_files:
        files = []
        for f in props.batch_files:
            meshes = [e.obj for e in f.meshes if e.obj is not None]
            if f.enabled and meshes:
                files.append((f.name, meshes))
        return files
    return [(o.name, [o]) for o in context.selected_objects
            if o.type == 'MESH' and o != props.target_armature]


def _batch_actions(props):
    """Actions 'Animations' writes: the active one with Only Active Action,
    otherwise every armature action ticked in the Export List."""
    arm = props.target_armature
    if arm is None:
        return []
    if props.anim_only_active:
        ad = arm.animation_data
        return [ad.action] if ad and ad.action else []
    return [a for a in _iter_armature_actions(arm) if a.arantools_export]


def _arp_set(scene, prop, value):
    """Set an ARP scene property if it exists."""
    if hasattr(scene, prop):
        setattr(scene, prop, value)


def _arp_get(scene, prop, default=None):
    """Get an ARP scene property, returning default if it doesn't exist."""
    return getattr(scene, prop, default)


# ── Context helpers ────────────────────────────────────────────────────────
# Export operators are often launched from the N-panel while the user is in
# Pose Mode (working on animations). That makes bpy.ops.object.select_all()
# fail its poll ("context is incorrect"). These helpers avoid that ops call
# entirely and provide a 3D-viewport context override for mode_set, which
# also requires a proper area to run.

def _find_view3d_override(context):
    """Return a temp_override-compatible dict pointing at a 3D viewport,
    or None if no viewport is open."""
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is not None:
                return {'window': window, 'area': area, 'region': region}
    return None


def _deselect_all(context):
    """Direct-API equivalent of _deselect_all(context),
    safe to call from any mode or area."""
    for obj in context.view_layer.objects:
        obj.select_set(False)


def _ensure_object_mode(context, active_object):
    """Make `active_object` active and switch to Object Mode. Returns the
    previous mode of that object (or None if already in OBJECT mode) so the
    caller can restore it via _restore_mode()."""
    active_object.select_set(True)
    context.view_layer.objects.active = active_object
    if active_object.mode == 'OBJECT':
        return None
    prev_mode = active_object.mode
    override = _find_view3d_override(context)
    if override is not None:
        with context.temp_override(**override):
            bpy.ops.object.mode_set(mode='OBJECT')
    else:
        bpy.ops.object.mode_set(mode='OBJECT')
    return prev_mode


def _neutralize_pose(context, armature):
    """Put the armature in its neutral rest pose and return what's needed to
    undo it. ARP builds its export rig from the controllers' CURRENT pose and
    forces pose_position back to 'POSE', so Blender's Rest Position toggle
    never reaches the FBX: the action has to come off and every pose bone's
    transform has to be zeroed."""
    ad = armature.animation_data
    snap = {
        'action': ad.action if ad else None,
        'slot': getattr(ad, 'action_slot', None) if ad else None,
        'use_nla': ad.use_nla if ad else None,
        'bones': {pb.name: (pb.location.copy(), pb.rotation_quaternion.copy(),
                            pb.rotation_euler.copy(),
                            tuple(pb.rotation_axis_angle), pb.scale.copy())
                  for pb in armature.pose.bones},
    }
    if ad is not None:
        ad.action = None
        ad.use_nla = False
    for pb in armature.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    return snap


def _restore_pose(context, armature, snap):
    for name, (loc, quat, eul, axis, scale) in snap['bones'].items():
        pb = armature.pose.bones.get(name)
        if pb is None:
            continue
        pb.location = loc
        pb.rotation_quaternion = quat
        pb.rotation_euler = eul
        pb.rotation_axis_angle = axis
        pb.scale = scale
    ad = armature.animation_data
    if ad is not None:
        ad.use_nla = snap['use_nla']
        ad.action = snap['action']
        if snap['slot'] is not None and snap['action'] is not None:
            try:
                ad.action_slot = snap['slot']
            except (TypeError, RuntimeError):
                pass
    context.view_layer.update()


def _restore_mode(context, active_object, prev_mode):
    if prev_mode is None or active_object is None:
        return
    try:
        active_object.select_set(True)
        context.view_layer.objects.active = active_object
        override = _find_view3d_override(context)
        if override is not None:
            with context.temp_override(**override):
                bpy.ops.object.mode_set(mode=prev_mode)
        else:
            bpy.ops.object.mode_set(mode=prev_mode)
    except Exception as e:
        print(f"[AranTools] Could not restore mode '{prev_mode}': {e}")


# ============================================================================
# Export Sets — group meshes into named bundles, one FBX per set
# ============================================================================

def _clean_relpath(raw):
    """Sanitize a user-entered filename, allowing forward-slash subfolders.
    'Char/Body' → 'Char/Body' (each segment passed through clean_name)."""
    raw = raw.strip().replace('\\', '/').strip('/')
    parts = [bpy.path.clean_name(p.strip()) for p in raw.split('/') if p.strip()]
    return '/'.join(parts)


class ARANTOOLS_PG_ExportSetMesh(bpy.types.PropertyGroup):
    obj: bpy.props.PointerProperty(
        name="Mesh",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == 'MESH',
    )


class ARANTOOLS_PG_ExportSet(bpy.types.PropertyGroup):
    filename: bpy.props.StringProperty(
        name="Filename",
        description="Output filename without the .fbx extension. Forward slashes "
                    "make subfolders inside the export folder (e.g. 'Char/Body')",
        default="ExportSet",
    )
    meshes: bpy.props.CollectionProperty(type=ARANTOOLS_PG_ExportSetMesh)
    expanded: bpy.props.BoolProperty(default=True)


class ARANTOOLS_PG_BatchFile(bpy.types.PropertyGroup):
    """One mesh FBX in the Export List: every mesh in it goes into the same file."""
    name: bpy.props.StringProperty(
        name="File Name",
        description="Name of this FBX before the Mesh Naming rules are applied",
        default="Mesh",
    )
    enabled: bpy.props.BoolProperty(
        name="Export",
        description="Include this file when exporting",
        default=True,
    )
    expanded: bpy.props.BoolProperty(default=True)
    meshes: bpy.props.CollectionProperty(type=ARANTOOLS_PG_ExportSetMesh)


class ARANTOOLS_PG_AnimExportItem(bpy.types.PropertyGroup):
    action: bpy.props.PointerProperty(type=bpy.types.Action)
    enabled: bpy.props.BoolProperty(default=True)


def _do_export_set(context, eset, folder, armature):
    """Select the set's meshes + armature and run ARP export to the set's
    filepath. Overwrites any existing file. Returns True on success."""
    meshes = [e.obj for e in eset.meshes if e.obj is not None]
    if not meshes:
        print(f"Skipping set '{eset.filename}': no meshes.")
        return False
    relpath = _clean_relpath(eset.filename)
    if not relpath:
        print(f"Skipping set '{eset.filename}': empty filename.")
        return False

    filepath = os.path.join(folder, f"{relpath}.fbx")
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    _deselect_all(context)
    for m in meshes:
        m.select_set(True)
    armature.select_set(True)
    context.view_layer.objects.active = armature

    print(f"Exporting set → {relpath}.fbx  ({len(meshes)} mesh(es))")
    bpy.ops.arp.arp_export_fbx_panel(filepath=filepath)
    return True


class ARANTOOLS_PG_ARPExport(bpy.types.PropertyGroup):
    target_armature: bpy.props.PointerProperty(
        type=bpy.types.Object,
        name="Armature",
        description="The Auto-Rig Pro armature to export with",
        poll=lambda self, obj: obj.type == 'ARMATURE'
    )
    export_folder: bpy.props.StringProperty(
        name="Export Folder",
        description="Folder where FBX files will be saved",
        default="//",
        subtype='DIR_PATH'
    )
    remove_str: bpy.props.StringProperty(
        name="Remove Text",
        description="Text to strip from filenames. Separate multiple with commas.",
        default=""
    )
    prefix_str: bpy.props.StringProperty(name="Prefix", default="")
    suffix_str: bpy.props.StringProperty(name="Suffix", default="")
    batch_files: bpy.props.CollectionProperty(type=ARANTOOLS_PG_BatchFile)
    mesh_rest_pose: bpy.props.BoolProperty(
        name="Meshes in Rest Pose",
        description="Export meshes in the neutral rest pose whatever action or "
                    "frame is active: the action is unassigned and every bone's "
                    "transform zeroed during the export, then put back",
        default=True,
    )

    # ── Animation-specific naming (independent of mesh naming) ──────────
    anim_remove_str: bpy.props.StringProperty(
        name="Remove Text",
        description="Text to strip from action names before exporting. "
                    "Separate multiple tokens with commas",
        default="",
    )
    anim_prefix_str: bpy.props.StringProperty(
        name="Prefix",
        description="Text prepended to each exported animation FBX filename",
        default="A_",
    )
    anim_suffix_str: bpy.props.StringProperty(
        name="Suffix",
        description="Text appended to each exported animation FBX filename",
        default="",
    )
    anim_only_active: bpy.props.BoolProperty(
        name="Only Active Action",
        description="Export only the armature's currently active action instead "
                    "of every action whose F-curves animate pose bones",
        default=False,
    )
    export_sets: bpy.props.CollectionProperty(type=ARANTOOLS_PG_ExportSet)
    export_sets_folder: bpy.props.StringProperty(
        name="Sets Folder",
        description="Folder where ARP Export Sets write their FBX files. "
                    "Independent of the ARP Batch Export folder above",
        default="//",
        subtype='DIR_PATH',
    )
    anim_export_folder: bpy.props.StringProperty(
        name="Anim Folder",
        description="Folder where the Animation Export section writes its FBX "
                    "files. Auto-created if missing",
        default="//Animations/",
        subtype='DIR_PATH',
    )
    anim_export_prefix: bpy.props.StringProperty(
        name="Prefix",
        description="Text prepended to every exported animation filename. "
                    "Sanitized for the filesystem on export",
        default="",
    )
    anim_export_items: bpy.props.CollectionProperty(type=ARANTOOLS_PG_AnimExportItem)
    anim_export_index: bpy.props.IntProperty(default=0)


def _export_mesh_files(context, props, files, folder_path, report):
    """Run ARP's FBX export once per (filename, [meshes]) with the armature,
    in the neutral pose when Meshes in Rest Pose is on. ARP settings, pose,
    selection and mode are restored afterwards. Returns the written paths."""
    scene = context.scene
    armature = props.target_armature

    # ── Store and apply required ARP settings ─────────────────────────────
    prev_sel_only   = _arp_get(scene, 'arp_ge_sel_only',   None)
    prev_bake_anim  = _arp_get(scene, 'arp_bake_anim',     None)

    _arp_set(scene, 'arp_ge_sel_only',  True)   # export selected objects only
    _arp_set(scene, 'arp_bake_anim',    False)  # no animation baking for mesh export

    prev_mode = _ensure_object_mode(context, armature)
    pose_snapshot = (_neutralize_pose(context, armature)
                     if props.mesh_rest_pose else None)

    written = []
    try:
        for filename, meshes in files:
            try:
                _deselect_all(context)
                for obj in meshes:
                    obj.select_set(True)
                armature.select_set(True)
                context.view_layer.objects.active = armature

                if not filename.strip():
                    print("Skipping a mesh file: resulting filename is empty.")
                    continue

                filepath = os.path.join(folder_path, f"{filename}.fbx")
                print(f"Exporting: {filename}.fbx  ({len(meshes)} mesh(es))")
                bpy.ops.arp.arp_export_fbx_panel(filepath=filepath)
                written.append(filepath)
            except Exception as e:
                report({'ERROR'}, f"Failed on '{filename}': {e}")
                print(f"Error on {filename}: {e}")
    finally:
        # ── Restore ARP settings ───────────────────────────────────────────
        if prev_sel_only  is not None: _arp_set(scene, 'arp_ge_sel_only',  prev_sel_only)
        if prev_bake_anim is not None: _arp_set(scene, 'arp_bake_anim',    prev_bake_anim)
        if pose_snapshot is not None:
            _restore_pose(context, armature, pose_snapshot)

        _deselect_all(context)
        armature.select_set(True)
        context.view_layer.objects.active = armature
        _restore_mode(context, armature, prev_mode)
    return written


class ARANTOOLS_OT_ARPBatchExport(Operator):
    """Batch export all selected meshes as FBX using Auto-Rig Pro.
Sets 'Selected Objects Only' and disables 'Bake Animations' automatically."""
    bl_idname = "arantools.arp_batch_export"
    bl_label = "Export Meshes"

    def execute(self, context):
        props = context.scene.arantools_arp_export
        scene = context.scene
        armature = props.target_armature
        folder_path = bpy.path.abspath(props.export_folder)

        if not armature:
            self.report({'ERROR'}, "Select the Armature in the panel first.")
            return {'CANCELLED'}
        if not os.path.exists(folder_path):
            self.report({'ERROR'}, f"Export folder does not exist: {folder_path}")
            return {'CANCELLED'}

        files = _batch_files(context, props)
        if not files:
            self.report({'WARNING'}, "No mesh files in the Export List "
                                     "and no meshes selected.")
            return {'CANCELLED'}

        written = _export_mesh_files(
            context, props, [(_get_final_filename(n, props), m) for n, m in files],
            folder_path, self.report)
        self.report({'INFO'}, f"Exported {len(written)} mesh file(s) successfully.")
        return {'FINISHED'}


class ARANTOOLS_OT_ARPAnimExport(Operator):
    """Export each of the armature's actions as its own FBX using Auto-Rig Pro.
The action is set active and ARP is told to bake only the active action, so
each call writes one file with the name produced by the Anim Naming rules.
Files go to an 'Animations' subfolder of the export folder."""
    bl_idname = "arantools.arp_anim_export"
    bl_label = "Export Animations"

    def execute(self, context):
        props = context.scene.arantools_arp_export
        scene = context.scene
        armature = props.target_armature
        folder_path = bpy.path.abspath(props.export_folder)

        if not armature:
            self.report({'ERROR'}, "Select the Armature in the panel first.")
            return {'CANCELLED'}
        if not os.path.exists(folder_path):
            self.report({'ERROR'}, f"Export folder does not exist: {folder_path}")
            return {'CANCELLED'}

        # ── Decide which actions to export ────────────────────────────────
        actions_to_export = _batch_actions(props)
        if not actions_to_export:
            self.report({'WARNING'}, "No actions ticked in the Export List "
                                     "(or no active action).")
            return {'CANCELLED'}

        anim_folder = os.path.join(folder_path, "Animations")
        os.makedirs(anim_folder, exist_ok=True)

        # ── Store ARP state + the currently-active action ─────────────────
        prev_sel_only     = _arp_get(scene, 'arp_ge_sel_only',         None)
        prev_bake_anim    = _arp_get(scene, 'arp_bake_anim',           None)
        prev_separate_fbx = _arp_get(scene, 'arp_export_separate_fbx', None)
        prev_only_active  = _arp_get(scene, 'arp_bake_only_active',    None)
        prev_action       = (armature.animation_data.action
                             if armature.animation_data else None)

        _arp_set(scene, 'arp_ge_sel_only',         True)
        _arp_set(scene, 'arp_bake_anim',           True)
        _arp_set(scene, 'arp_export_separate_fbx', False)  # one FBX per ARP call
        _arp_set(scene, 'arp_bake_only_active',    True)   # we cycle the active action

        prev_mode = _ensure_object_mode(context, armature)
        _deselect_all(context)
        armature.select_set(True)
        context.view_layer.objects.active = armature

        count = 0
        try:
            for action in actions_to_export:
                try:
                    if armature.animation_data is None:
                        armature.animation_data_create()
                    armature.animation_data.action = action

                    filename = _get_anim_filename(action.name, props)
                    if not filename.strip():
                        print(f"Skipping action '{action.name}': empty filename.")
                        continue

                    filepath = os.path.join(anim_folder, f"{filename}.fbx")
                    print(f"Exporting animation: {action.name} → {filename}.fbx")
                    bpy.ops.arp.arp_export_fbx_panel(filepath=filepath)
                    count += 1
                except Exception as e:
                    self.report({'ERROR'}, f"Failed on action '{action.name}': {e}")
                    print(f"Error on action {action.name}: {e}")
        finally:
            # ── Restore ARP state + previously-active action ──────────────
            if prev_sel_only     is not None: _arp_set(scene, 'arp_ge_sel_only',         prev_sel_only)
            if prev_bake_anim    is not None: _arp_set(scene, 'arp_bake_anim',           prev_bake_anim)
            if prev_separate_fbx is not None: _arp_set(scene, 'arp_export_separate_fbx', prev_separate_fbx)
            if prev_only_active  is not None: _arp_set(scene, 'arp_bake_only_active',    prev_only_active)
            if armature.animation_data is not None:
                armature.animation_data.action = prev_action

            _deselect_all(context)
            armature.select_set(True)
            context.view_layer.objects.active = armature
            _restore_mode(context, armature, prev_mode)

        self.report({'INFO'},
                    f"Exported {count} animation file(s) → {anim_folder}")
        return {'FINISHED'}


# ============================================================================
# ARP Batch Export — Export List operators
# ============================================================================

def _batch_file(context, index):
    files = context.scene.arantools_arp_export.batch_files
    return files[index] if 0 <= index < len(files) else None


class ARANTOOLS_OT_BatchFile_Add(Operator):
    """Add a mesh file to the Export List, filled with the selected meshes.
Every mesh in a file is written into that one FBX. Once the list has
files, Export Meshes writes the list instead of the selection."""
    bl_idname  = "arantools.batch_file_add"
    bl_label   = "Add File"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_arp_export
        meshes = _selected_meshes(context, props.target_armature)
        f = props.batch_files.add()
        active = context.active_object
        if active in meshes:
            f.name = active.name
        elif meshes:
            f.name = meshes[0].name
        for obj in meshes:
            f.meshes.add().obj = obj
        return {'FINISHED'}


class ARANTOOLS_OT_BatchFile_Remove(Operator):
    """Remove this file from the Export List."""
    bl_idname  = "arantools.batch_file_remove"
    bl_label   = "Remove File"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if 0 <= self.index < len(props.batch_files):
            props.batch_files.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_BatchFile_Clear(Operator):
    """Remove every mesh file from the Export List (falls back to the
selection: one file per selected mesh)."""
    bl_idname  = "arantools.batch_file_clear"
    bl_label   = "Clear Mesh Files"
    bl_options = {'REGISTER', 'UNDO'}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        context.scene.arantools_arp_export.batch_files.clear()
        return {'FINISHED'}


class ARANTOOLS_OT_BatchFile_AddMeshes(Operator):
    """Add the selected meshes to this file."""
    bl_idname  = "arantools.batch_file_add_meshes"
    bl_label   = "Add Selected to File"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        f = _batch_file(context, self.index)
        if f is None:
            return {'CANCELLED'}
        props = context.scene.arantools_arp_export
        have = {e.obj for e in f.meshes}
        added = 0
        for obj in _selected_meshes(context, props.target_armature):
            if obj not in have:
                f.meshes.add().obj = obj
                added += 1
        if not added:
            self.report({'WARNING'}, "No new meshes selected.")
            return {'CANCELLED'}
        return {'FINISHED'}


class ARANTOOLS_OT_BatchFile_RemoveMesh(Operator):
    """Take this mesh out of the file."""
    bl_idname  = "arantools.batch_file_remove_mesh"
    bl_label   = "Remove Mesh from File"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()
    mesh_index: bpy.props.IntProperty()

    def execute(self, context):
        f = _batch_file(context, self.index)
        if f is not None and 0 <= self.mesh_index < len(f.meshes):
            f.meshes.remove(self.mesh_index)
        return {'FINISHED'}


class ARANTOOLS_OT_BatchFile_Select(Operator):
    """Select this file's meshes in the viewport."""
    bl_idname  = "arantools.batch_file_select"
    bl_label   = "Select File Meshes"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        f = _batch_file(context, self.index)
        if f is None:
            return {'CANCELLED'}
        meshes = [e.obj for e in f.meshes
                  if e.obj is not None and e.obj.name in context.view_layer.objects]
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        _deselect_all(context)
        for obj in meshes:
            obj.select_set(True)
        if meshes:
            context.view_layer.objects.active = meshes[0]
        return {'FINISHED'}


class ARANTOOLS_OT_BatchAnim_TickAll(Operator):
    """Tick or untick every armature action in the Export List."""
    bl_idname  = "arantools.batch_anim_tick_all"
    bl_label   = "Tick All Actions"
    bl_options = {'REGISTER', 'UNDO'}

    state: bpy.props.BoolProperty(default=True)

    def execute(self, context):
        props = context.scene.arantools_arp_export
        for action in _iter_armature_actions(props.target_armature):
            action.arantools_export = self.state
        return {'FINISHED'}


class ARANTOOLS_OT_BatchExportAll(Operator):
    """Export everything ticked in the Export List: the meshes, then every
animation, each as its own FBX via Auto-Rig Pro."""
    bl_idname = "arantools.batch_export_all"
    bl_label  = "Export All"

    def execute(self, context):
        props = context.scene.arantools_arp_export
        ran = False
        if _batch_files(context, props):
            bpy.ops.arantools.arp_batch_export()
            ran = True
        if _batch_actions(props):
            bpy.ops.arantools.arp_anim_export()
            ran = True
        if not ran:
            self.report({'WARNING'}, "Export List is empty.")
            return {'CANCELLED'}
        return {'FINISHED'}


# ── Export bone preview ─────────────────────────────────────────────────────
# ARP picks export bones with a lot of rules (deform, twist, bend, facial,
# 'cc' custom-bone tags, humanoid remap…). Rather than re-implement them, the
# preview runs a real throwaway ARP export and reads the bone names back out
# of the FBX, so what you see is exactly what Unreal gets.
_PREVIEW_KEY = "arantools_bone_preview"   # armature custom prop: undo snapshot
_preview_report = {}                      # armature name -> results for the panel


def _fbx_bone_names(filepath):
    """Names of every skeleton node (LimbNode) in a binary FBX."""
    from io_scene_fbx import parse_fbx
    root, _version = parse_fbx.parse(filepath)
    names = []
    for elem in root.elems:
        if elem.id != b'Objects':
            continue
        for ob in elem.elems:
            if ob.id == b'Model' and len(ob.props) > 2 and ob.props[2] == b'LimbNode':
                names.append(ob.props[1].split(b'\x00\x01')[0].decode('utf-8'))
    return names


def _bone_preview_on(armature):
    return _PREVIEW_KEY in armature.keys()


def _bone_preview_restore(armature):
    import json
    raw = armature.get(_PREVIEW_KEY)
    if raw is None:
        return
    snap = json.loads(raw)
    for name, visible in snap['collections'].items():
        coll = armature.data.collections_all.get(name)
        if coll is not None:
            coll.is_visible = visible
    for name, hidden in snap['hide'].items():
        bone = armature.data.bones.get(name)
        if bone is not None:
            bone.hide = hidden
    armature.show_in_front = snap['in_front']
    del armature[_PREVIEW_KEY]
    _preview_report.pop(armature.name, None)


class ARANTOOLS_OT_BonePreview(Operator):
    """Show in the viewport exactly which bones Auto-Rig Pro will export:
runs a throwaway ARP export of the first mesh file, reads the skeleton back
from the FBX, then hides every other bone and selects the exported ones.
Also flags 'cc' custom bones and deform bones that don't make it in.
Click again to put the rig's bone visibility back"""
    bl_idname = "arantools.arp_bone_preview"
    bl_label  = "Show Export Bones"

    # Re-runs (Tag as Custom Bones) pass the meshes of the previous preview,
    # since the preview itself leaves only the armature selected.
    mesh_names: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.scene.arantools_arp_export.target_armature is not None

    def execute(self, context):
        import json, shutil, tempfile
        props = context.scene.arantools_arp_export
        arm = props.target_armature

        if _bone_preview_on(arm):
            _bone_preview_restore(arm)
            self.report({'INFO'}, "Bone preview off.")
            return {'FINISHED'}

        if self.mesh_names:
            meshes = [bpy.data.objects[n] for n in self.mesh_names.split('\n')
                      if n in bpy.data.objects]
            files = [("", meshes)] if meshes else []
        else:
            files = _batch_files(context, props)
        if not files:
            self.report({'ERROR'}, "Add a mesh file (or select a mesh) first: "
                                   "ARP needs a mesh to export a skeleton.")
            return {'CANCELLED'}

        tmp = tempfile.mkdtemp(prefix="arantools_bones_")
        try:
            written = _export_mesh_files(context, props,
                                         [("bone_preview", files[0][1])],
                                         tmp, self.report)
            if not written or not os.path.exists(written[0]):
                self.report({'ERROR'}, "ARP export failed: see the console.")
                return {'CANCELLED'}
            exported = _fbx_bone_names(written[0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        bones = arm.data.bones
        in_rig = [n for n in exported if n in bones]
        renamed = [n for n in exported if n not in bones]
        keep = set(in_rig)
        cc_missing = [b.name for b in bones if 'cc' in b.keys() and b.name not in keep]
        deform_missing = [b.name for b in bones
                          if b.use_deform and b.name not in keep
                          and 'cc' not in b.keys()]
        # Worst case: the exported meshes are weighted to a bone that isn't
        # exported, so that part won't deform in the engine.
        groups = {g.name for m in files[0][1] for g in m.vertex_groups}
        weighted_missing = [n for n in deform_missing if n in groups]
        deform_missing = [n for n in deform_missing if n not in groups]

        # Snapshot what we touch so the second click restores it exactly.
        arm[_PREVIEW_KEY] = json.dumps({
            'collections': {c.name: c.is_visible for c in arm.data.collections_all},
            'hide': {b.name: b.hide for b in bones},
            'in_front': arm.show_in_front,
        })
        for coll in arm.data.collections_all:
            coll.is_visible = True
        for b in bones:
            b.hide = b.name not in keep
        for pb in arm.pose.bones:   # Blender 5: selection lives on pose bones
            pb.select = pb.name in keep
        arm.show_in_front = True

        _preview_report[arm.name] = {
            'exported': len(exported),
            'renamed': renamed,
            'meshes': [m.name for m in files[0][1]],
            'cc_missing': cc_missing,
            'weighted_missing': weighted_missing,
            'deform_missing': deform_missing,
        }

        # Pose Mode so the selection highlight is visible.
        _deselect_all(context)
        arm.select_set(True)
        context.view_layer.objects.active = arm
        override = _find_view3d_override(context)
        try:
            if override is not None:
                with context.temp_override(**override):
                    bpy.ops.object.mode_set(mode='POSE')
            else:
                bpy.ops.object.mode_set(mode='POSE')
        except RuntimeError:
            pass

        msg = f"{len(exported)} bones exported"
        if weighted_missing or cc_missing:
            msg += (f" — {len(weighted_missing)} weighted and "
                    f"{len(cc_missing)} custom (cc) bones left out")
        self.report({'WARNING'} if weighted_missing or cc_missing else {'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TagWeightedCustomBones(Operator):
    """Tag every bone the mesh is weighted to but ARP leaves out as an ARP
Custom Bone (the same 'cc' tag ARP's own Custom Bones button writes), then
re-run the export bone preview to confirm they now export"""
    bl_idname  = "arantools.arp_tag_weighted_custom"
    bl_label   = "Tag as Custom Bones"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        arm = context.scene.arantools_arp_export.target_armature
        return (arm is not None
                and _preview_report.get(arm.name, {}).get('weighted_missing'))

    def execute(self, context):
        arm = context.scene.arantools_arp_export.target_armature
        names = _preview_report[arm.name]['weighted_missing']
        meshes = _preview_report[arm.name]['meshes']
        for n in names:
            # ARP tags pose AND edit bones (edit-bone props live on the Bone).
            if n in arm.pose.bones:
                arm.pose.bones[n]['cc'] = 1
            if n in arm.data.bones:
                arm.data.bones[n]['cc'] = 1
        self.report({'INFO'}, f"Tagged {len(names)} bone(s) as Custom Bones.")
        _bone_preview_restore(arm)
        bpy.ops.arantools.arp_bone_preview(mesh_names='\n'.join(meshes))
        return {'FINISHED'}


# ============================================================================
# Export Set operators
# ============================================================================

def _selected_meshes(context, armature):
    return [o for o in context.selected_objects
            if o.type == 'MESH' and o != armature]


class ARANTOOLS_OT_ExpSet_AddFromSelection(Operator):
    """Create a new export set populated with the currently selected meshes.
The filename defaults to the first mesh's name."""
    bl_idname  = "arantools.expset_add_from_selection"
    bl_label   = "Add Set from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_arp_export
        meshes = _selected_meshes(context, props.target_armature)
        if not meshes:
            self.report({'WARNING'}, "Select one or more meshes first.")
            return {'CANCELLED'}
        new_set = props.export_sets.add()
        new_set.filename = meshes[0].name
        for m in meshes:
            entry = new_set.meshes.add()
            entry.obj = m
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_Add(Operator):
    """Add a new empty export set."""
    bl_idname  = "arantools.expset_add"
    bl_label   = "Add Empty Set"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_arp_export
        new_set = props.export_sets.add()
        new_set.filename = f"ExportSet_{len(props.export_sets):02d}"
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_Remove(Operator):
    """Delete this export set."""
    bl_idname  = "arantools.expset_remove"
    bl_label   = "Delete Set"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if 0 <= self.index < len(props.export_sets):
            props.export_sets.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_SetMeshes(Operator):
    """Replace this set's meshes with the current viewport selection."""
    bl_idname  = "arantools.expset_set_meshes"
    bl_label   = "Set from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if not (0 <= self.index < len(props.export_sets)):
            return {'CANCELLED'}
        eset = props.export_sets[self.index]
        meshes = _selected_meshes(context, props.target_armature)
        eset.meshes.clear()
        for m in meshes:
            entry = eset.meshes.add()
            entry.obj = m
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_AddMeshes(Operator):
    """Append the current viewport selection to this set (no duplicates)."""
    bl_idname  = "arantools.expset_add_meshes"
    bl_label   = "Add from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if not (0 <= self.index < len(props.export_sets)):
            return {'CANCELLED'}
        eset = props.export_sets[self.index]
        existing = {e.obj.name for e in eset.meshes if e.obj is not None}
        added = 0
        for m in _selected_meshes(context, props.target_armature):
            if m.name in existing:
                continue
            entry = eset.meshes.add()
            entry.obj = m
            added += 1
        self.report({'INFO'}, f"Added {added} mesh(es) to set.")
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_Clear(Operator):
    """Remove all meshes from this set."""
    bl_idname  = "arantools.expset_clear"
    bl_label   = "Clear Meshes"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if 0 <= self.index < len(props.export_sets):
            props.export_sets[self.index].meshes.clear()
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_Select(Operator):
    """Select this set's meshes in the viewport (deselects everything else)."""
    bl_idname  = "arantools.expset_select"
    bl_label   = "Select Meshes"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        if not (0 <= self.index < len(props.export_sets)):
            return {'CANCELLED'}
        eset = props.export_sets[self.index]
        _deselect_all(context)
        last = None
        for entry in eset.meshes:
            if entry.obj is not None:
                entry.obj.select_set(True)
                last = entry.obj
        if last is not None:
            context.view_layer.objects.active = last
        return {'FINISHED'}


class ARANTOOLS_OT_ExpSet_ExportOne(Operator):
    """Export only this set to its FBX via Auto-Rig Pro. Overwrites existing file."""
    bl_idname  = "arantools.expset_export"
    bl_label   = "Export Set"

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_arp_export
        scene = context.scene
        armature = props.target_armature
        folder = bpy.path.abspath(props.export_sets_folder)

        if not armature:
            self.report({'ERROR'}, "Select the Armature in the panel first.")
            return {'CANCELLED'}
        if not os.path.exists(folder):
            self.report({'ERROR'}, f"Sets folder does not exist: {folder}")
            return {'CANCELLED'}
        if not (0 <= self.index < len(props.export_sets)):
            return {'CANCELLED'}

        prev_sel_only  = _arp_get(scene, 'arp_ge_sel_only', None)
        prev_bake_anim = _arp_get(scene, 'arp_bake_anim',   None)
        _arp_set(scene, 'arp_ge_sel_only', True)
        _arp_set(scene, 'arp_bake_anim',   False)

        prev_mode = _ensure_object_mode(context, armature)

        ok = False
        try:
            ok = _do_export_set(context, props.export_sets[self.index],
                                folder, armature)
        except Exception as e:
            self.report({'ERROR'}, f"Export failed: {e}")
        finally:
            if prev_sel_only  is not None: _arp_set(scene, 'arp_ge_sel_only', prev_sel_only)
            if prev_bake_anim is not None: _arp_set(scene, 'arp_bake_anim',   prev_bake_anim)
            _deselect_all(context)
            armature.select_set(True)
            context.view_layer.objects.active = armature
            _restore_mode(context, armature, prev_mode)

        if ok:
            self.report({'INFO'}, "Exported set.")
            return {'FINISHED'}
        self.report({'WARNING'}, "Set skipped — empty meshes or empty filename.")
        return {'CANCELLED'}


class ARANTOOLS_OT_ExpSet_ExportAll(Operator):
    """Batch-export every set to its own FBX via Auto-Rig Pro.
Overwrites any existing files at the target paths."""
    bl_idname = "arantools.expset_export_all"
    bl_label  = "Export All Sets"

    def execute(self, context):
        props = context.scene.arantools_arp_export
        scene = context.scene
        armature = props.target_armature
        folder = bpy.path.abspath(props.export_sets_folder)

        if not armature:
            self.report({'ERROR'}, "Select the Armature in the panel first.")
            return {'CANCELLED'}
        if not os.path.exists(folder):
            self.report({'ERROR'}, f"Sets folder does not exist: {folder}")
            return {'CANCELLED'}
        if len(props.export_sets) == 0:
            self.report({'WARNING'}, "No export sets defined.")
            return {'CANCELLED'}

        prev_sel_only  = _arp_get(scene, 'arp_ge_sel_only', None)
        prev_bake_anim = _arp_get(scene, 'arp_bake_anim',   None)
        _arp_set(scene, 'arp_ge_sel_only', True)
        _arp_set(scene, 'arp_bake_anim',   False)

        prev_mode = _ensure_object_mode(context, armature)

        count = 0
        try:
            for eset in props.export_sets:
                try:
                    if _do_export_set(context, eset, folder, armature):
                        count += 1
                except Exception as e:
                    self.report({'ERROR'},
                                f"Failed on set '{eset.filename}': {e}")
                    print(f"Error on set '{eset.filename}': {e}")
        finally:
            if prev_sel_only  is not None: _arp_set(scene, 'arp_ge_sel_only', prev_sel_only)
            if prev_bake_anim is not None: _arp_set(scene, 'arp_bake_anim',   prev_bake_anim)
            _deselect_all(context)
            armature.select_set(True)
            context.view_layer.objects.active = armature
            _restore_mode(context, armature, prev_mode)

        self.report({'INFO'},
                    f"Exported {count}/{len(props.export_sets)} set(s).")
        return {'FINISHED'}


# ============================================================================
# Animation Export — armature-only, per-action selection
# ============================================================================

class ARANTOOLS_UL_AnimExportList(bpy.types.UIList):
    """One row per action: enabled checkbox, name, active-on-armature dot,
    fake-user indicator."""

    def draw_item(self, context, layout, data, item, icon,
                  active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        if item.action is None:
            row.label(text="[deleted action]", icon='ERROR')
            return
        arm = context.scene.arantools_arp_export.target_armature
        is_active = (arm is not None
                     and arm.animation_data is not None
                     and arm.animation_data.action == item.action)
        row.label(text=item.action.name,
                  icon='PLAY' if is_active else 'ACTION')
        if item.action.use_fake_user:
            row.label(text="", icon='FAKE_USER_ON')


class ARANTOOLS_OT_AnimExport_Refresh(Operator):
    """Rebuild the action list from every armature action in the file.
Existing entries keep their enabled state (matched by action name)."""
    bl_idname  = "arantools.anim_export_refresh"
    bl_label   = "Refresh List"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_arp_export
        prev_state = {
            item.action.name: item.enabled
            for item in props.anim_export_items
            if item.action is not None
        }
        actions = sorted(set(_iter_armature_actions(props.target_armature)),
                         key=lambda a: a.name)
        props.anim_export_items.clear()
        for action in actions:
            entry = props.anim_export_items.add()
            entry.action = action
            entry.enabled = prev_state.get(action.name, True)
        self.report({'INFO'}, f"Listed {len(actions)} armature action(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_AnimExport_SelectAll(Operator):
    """Enable every action in the list for export."""
    bl_idname  = "arantools.anim_export_select_all"
    bl_label   = "All"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for item in context.scene.arantools_arp_export.anim_export_items:
            item.enabled = True
        return {'FINISHED'}


class ARANTOOLS_OT_AnimExport_SelectNone(Operator):
    """Disable every action in the list."""
    bl_idname  = "arantools.anim_export_select_none"
    bl_label   = "None"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        for item in context.scene.arantools_arp_export.anim_export_items:
            item.enabled = False
        return {'FINISHED'}


class ARANTOOLS_OT_AnimExport_PreviewPaths(Operator):
    """Show the full export path of every enabled action in a wide popup
that isn't constrained by the N-panel width."""
    bl_idname = "arantools.anim_export_preview_paths"
    bl_label  = "Preview Export Paths"

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=900)

    def execute(self, context):
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        props = context.scene.arantools_arp_export
        abs_folder = bpy.path.abspath(props.anim_export_folder)
        enabled_items = [it for it in props.anim_export_items
                         if it.enabled and it.action is not None]

        layout.label(text=f"{len(enabled_items)} action(s) → {abs_folder}",
                     icon='ANIM')
        layout.separator()

        if not enabled_items:
            layout.label(text="No actions ticked for export.", icon='INFO')
            return

        col = layout.column(align=True)
        for it in enabled_items:
            base = bpy.path.clean_name(props.anim_export_prefix + it.action.name)
            if not base:
                col.label(text=f"{it.action.name}  →  [EMPTY NAME — SKIPPED]",
                          icon='ERROR')
                continue
            full = os.path.join(abs_folder, f"{base}.fbx")
            col.label(text=full, icon='FILE')


class ARANTOOLS_OT_AnimExport_Run(Operator):
    """Export every enabled action as its own FBX via Auto-Rig Pro.
Only the armature is selected (no meshes). Filenames use the Anim Naming
rules from ARP Batch Export. Files go to the Anim Folder, overwriting
anything already there. The folder is created if missing."""
    bl_idname = "arantools.anim_export_run"
    bl_label  = "Export Selected Animations"

    def execute(self, context):
        props = context.scene.arantools_arp_export
        scene = context.scene
        armature = props.target_armature

        if not armature:
            self.report({'ERROR'}, "Select the Armature in the panel first.")
            return {'CANCELLED'}

        actions = [item.action for item in props.anim_export_items
                   if item.enabled and item.action is not None]
        if not actions:
            self.report({'WARNING'}, "No actions ticked for export.")
            return {'CANCELLED'}

        folder = bpy.path.abspath(props.anim_export_folder)
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as e:
            self.report({'ERROR'}, f"Could not create folder: {e}")
            return {'CANCELLED'}

        # Save ARP state + previously-active action
        prev_sel_only     = _arp_get(scene, 'arp_ge_sel_only',         None)
        prev_bake_anim    = _arp_get(scene, 'arp_bake_anim',           None)
        prev_separate_fbx = _arp_get(scene, 'arp_export_separate_fbx', None)
        prev_only_active  = _arp_get(scene, 'arp_bake_only_active',    None)
        prev_action       = (armature.animation_data.action
                             if armature.animation_data else None)

        _arp_set(scene, 'arp_ge_sel_only',         True)
        _arp_set(scene, 'arp_bake_anim',           True)
        _arp_set(scene, 'arp_export_separate_fbx', False)
        _arp_set(scene, 'arp_bake_only_active',    True)

        prev_mode = _ensure_object_mode(context, armature)
        _deselect_all(context)
        armature.select_set(True)
        context.view_layer.objects.active = armature

        count = 0
        try:
            for action in actions:
                try:
                    if armature.animation_data is None:
                        armature.animation_data_create()
                    armature.animation_data.action = action

                    filename = bpy.path.clean_name(
                        props.anim_export_prefix + action.name
                    )
                    if not filename:
                        print(f"Skipping action '{action.name}': empty filename.")
                        continue

                    filepath = os.path.join(folder, f"{filename}.fbx")
                    print(f"Exporting animation: {action.name} → {filename}.fbx")
                    bpy.ops.arp.arp_export_fbx_panel(filepath=filepath)
                    count += 1
                except Exception as e:
                    self.report({'ERROR'},
                                f"Failed on action '{action.name}': {e}")
                    print(f"Error on action {action.name}: {e}")
        finally:
            if prev_sel_only     is not None: _arp_set(scene, 'arp_ge_sel_only',         prev_sel_only)
            if prev_bake_anim    is not None: _arp_set(scene, 'arp_bake_anim',           prev_bake_anim)
            if prev_separate_fbx is not None: _arp_set(scene, 'arp_export_separate_fbx', prev_separate_fbx)
            if prev_only_active  is not None: _arp_set(scene, 'arp_bake_only_active',    prev_only_active)
            if armature.animation_data is not None:
                armature.animation_data.action = prev_action

            _deselect_all(context)
            armature.select_set(True)
            context.view_layer.objects.active = armature
            _restore_mode(context, armature, prev_mode)

        self.report({'INFO'}, f"Exported {count} animation(s) → {folder}")
        return {'FINISHED'}


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_PG_ExportSetMesh,
    ARANTOOLS_PG_ExportSet,
    ARANTOOLS_PG_BatchFile,
    ARANTOOLS_PG_AnimExportItem,
    ARANTOOLS_PG_ARPExport,
    ARANTOOLS_OT_ARPBatchExport,
    ARANTOOLS_OT_ARPAnimExport,
    ARANTOOLS_OT_BatchFile_Add,
    ARANTOOLS_OT_BatchFile_Remove,
    ARANTOOLS_OT_BatchFile_Clear,
    ARANTOOLS_OT_BatchFile_AddMeshes,
    ARANTOOLS_OT_BatchFile_RemoveMesh,
    ARANTOOLS_OT_BatchFile_Select,
    ARANTOOLS_OT_BatchAnim_TickAll,
    ARANTOOLS_OT_BatchExportAll,
    ARANTOOLS_OT_BonePreview,
    ARANTOOLS_OT_TagWeightedCustomBones,
    ARANTOOLS_OT_ExpSet_AddFromSelection,
    ARANTOOLS_OT_ExpSet_Add,
    ARANTOOLS_OT_ExpSet_Remove,
    ARANTOOLS_OT_ExpSet_SetMeshes,
    ARANTOOLS_OT_ExpSet_AddMeshes,
    ARANTOOLS_OT_ExpSet_Clear,
    ARANTOOLS_OT_ExpSet_Select,
    ARANTOOLS_OT_ExpSet_ExportOne,
    ARANTOOLS_OT_ExpSet_ExportAll,
    ARANTOOLS_UL_AnimExportList,
    ARANTOOLS_OT_AnimExport_Refresh,
    ARANTOOLS_OT_AnimExport_SelectAll,
    ARANTOOLS_OT_AnimExport_SelectNone,
    ARANTOOLS_OT_AnimExport_PreviewPaths,
    ARANTOOLS_OT_AnimExport_Run,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_arp_export = bpy.props.PointerProperty(type=ARANTOOLS_PG_ARPExport)
    # Stored on the action itself, so the tick survives renames and reloads.
    bpy.types.Action.arantools_export = bpy.props.BoolProperty(
        name="Export",
        description="Include this action in the ARP Batch Export list",
        default=True,
    )


def unregister():
    del bpy.types.Action.arantools_export
    del bpy.types.Scene.arantools_arp_export
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
