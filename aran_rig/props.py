"""Aran Rig: the blueprint, stored on the armature object (obj.aranrig).

The blueprint is the only thing the artist edits: modules (what the rig is
made of), groups (visibility + colour) and a few rig-wide settings. The
guide bones that place each module live in the same armature and are tagged
with their module's uid. Everything else in the armature is generated from
this by core.rebuild().
"""

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy.types import PropertyGroup

STAGES = [
    ('EDIT', "Edit", "Place the guides, add and remove parts of the rig. "
                     "Leaving Edit rebuilds whatever changed"),
    ('SKIN', "Skin", "Bind meshes to the rig and paint weights"),
    ('LOOK', "Look", "Groups, colours and the shapes of the controls"),
    ('ANIMATE', "Pose", "Enter Pose Mode to animate the rig and adjust the selected control"),
    ('EXPORT', "Export", "Export the character"),
]

SIDES = [
    ('C', "Centre", "One part on the middle of the character"),
    ('L', "Left", "One part on the left side"),
    ('R', "Right", "One part on the right side"),
    ('LR', "Both Sides", "A left and a right part that mirror each other"),
]

_BUSY = [0]     # > 0 while the system itself writes the blueprint (no callbacks)


class busy:
    """with busy(): ...   property callbacks do nothing inside."""

    def __enter__(self):
        _BUSY[0] += 1

    def __exit__(self, *exc):
        _BUSY[0] -= 1


def is_busy():
    return _BUSY[0] > 0


def _rig_of(pg):
    ob = pg.id_data
    return ob if isinstance(ob, bpy.types.Object) else None


def _option_changed(self, context):
    if is_busy():
        return
    from . import core
    rig = _rig_of(self)
    if rig is not None:
        core.on_option_changed(rig, self)


def _name_changed(self, context):
    if is_busy():
        return
    from . import core
    rig = _rig_of(self)
    if rig is not None:
        core.on_module_renamed(rig, self)


def _active_module_changed(self, context):
    if is_busy():
        return
    from . import core
    core.select_module(self.id_data, self.active_module)


def _group_changed(self, context):
    if is_busy():
        return
    from . import groups
    rig = _rig_of(self)
    if rig is not None:
        groups.apply(rig)


def _group_renamed(self, context):
    if is_busy():
        return
    from . import groups
    rig = _rig_of(self)
    if rig is not None:
        groups.on_group_renamed(rig, self)


def _set_parent_guide(self, name):
    """Validate Blender's bone picker before modifying either parent field."""
    from . import core, ops
    rig = self.id_data
    a = rig.aranrig
    if name:
        uid = core.guide_owner_map(rig).get(name)
    else:
        uid = next((p.uid for p in a.modules if p.type == 'root'), '')
    if uid is None or not ops.set_parent(rig, self.uid, uid, name):
        self.parent_error = "Choose a guide outside this branch"


def _set_chain_behavior(self, value):
    if self.type not in {'fk_chain', 'ik_chain'}:
        return
    with busy():
        self.type = 'ik_chain' if value else 'fk_chain'
        if value:
            self.count = max(2, self.count)
    _option_changed(self, bpy.context)


class ARANRIG_PG_module(PropertyGroup):
    uid: StringProperty()
    type: StringProperty()
    chain_behavior: EnumProperty(
        name="Behavior", options={'SKIP_SAVE'},
        items=[('FK', "FK", "Rotate individual controls", 0),
               ('IK', "IK / FK", "Add a target, pole and IK/FK switch on rebuild", 1)],
        get=lambda self: int(self.type == 'ik_chain'), set=_set_chain_behavior)
    fit_data: StringProperty()
    fit_links: StringProperty()
    name: StringProperty(
        name="Name",
        description="Name of this part. For custom parts it is also the name of their bones",
        update=_name_changed)
    built_name: StringProperty()
    tag: StringProperty(
        description="Added to the bone names of a second copy of a body part, so names stay unique")
    side: EnumProperty(name="Side", items=SIDES, default='C')
    parent_uid: StringProperty()
    parent_slot: StringProperty(
        description="The guide of the parent part this part is attached to")
    parent_guide: StringProperty(
        name="Parent", description="Pick a parent guide or clear to attach to the rig root",
        get=lambda self: self.parent_slot, set=_set_parent_guide, options={'SKIP_SAVE'})
    parent_error: StringProperty(options={'SKIP_SAVE'})
    enabled: BoolProperty(
        name="Enabled", default=True,
        description="Build this part. Off: its bones are removed from the rig, its guides and "
                    "settings are kept",
        update=_option_changed)
    export: BoolProperty(
        name="Export", default=True,
        description="Include this part's deforming bones when the character is exported")
    group: StringProperty(
        name="Group",
        description="The group this part's controls belong to. Empty: the default group for "
                    "this kind of part",
        update=_group_changed)

    # Options. Each kind of part uses some of them (modules.Module.options).
    count: IntProperty(
        name="Bones", default=3, min=1, soft_max=12,
        description="How many bones this chain has",
        update=_option_changed)
    fingers: IntProperty(
        name="Fingers", default=5, min=0, max=5,
        description="How many fingers the hand has (thumb first). 0 = no fingers",
        update=_option_changed)
    twist: IntProperty(
        name="Twist Bones", default=1, min=0, soft_max=4,
        description="Extra deforming bones along the upper and the lower part of the limb that "
                    "spread the twist, so the shoulder, wrist, hip and ankle don't collapse. "
                    "0 = none",
        update=_option_changed)
    feathers_arm: IntProperty(
        name="Arm Feathers", default=0, min=0, soft_max=20,
        description="Feathers along the upper arm. Any feathers turn the arm into a wing",
        update=_option_changed)
    feathers_forearm: IntProperty(
        name="Forearm Feathers", default=0, min=0, soft_max=20,
        description="Feathers along the forearm (the secondaries of a bird)",
        update=_option_changed)
    feathers_hand: IntProperty(
        name="Hand Feathers", default=0, min=0, soft_max=20,
        description="Feathers along the hand (the primaries of a bird)",
        update=_option_changed)
    toes: BoolProperty(
        name="Toes", default=True,
        description="Add a toes bone to the foot",
        update=_option_changed)
    ik_default: EnumProperty(
        name="Starts In",
        items=[('IK', "IK", "A new rig starts with this limb in IK"),
               ('FK', "FK", "A new rig starts with this limb in FK")],
        default='IK', update=_option_changed)
    shape_scale: FloatProperty(
        name="Control Size", default=1.0, min=0.01, soft_min=0.2, soft_max=5.0,
        description="Size of this part's controls when they are first made",
        update=_option_changed)

    guides_store: StringProperty(
        description="Names of this part's guide bones, one per line")
    built_hash: StringProperty()
    error: StringProperty()
    show_advanced: BoolProperty(name="Advanced", default=False)


class ARANRIG_PG_group(PropertyGroup):
    name: StringProperty(name="Name", update=_group_renamed)
    built_name: StringProperty()
    arp_coll: StringProperty(
        description="On a rig converted from Auto-Rig Pro: the Auto-Rig Pro bone collection "
                    "whose controls this group holds")
    key: StringProperty(
        description="Which default group this is (Body, Tweaks, Fingers, Custom), kept when it "
                    "is renamed")
    visible: BoolProperty(
        name="Visible", default=True,
        description="Show the controls of this group", update=_group_changed)
    locked: BoolProperty(
        name="Locked", default=False,
        description="Controls of this group can be seen but not selected", update=_group_changed)
    solo: BoolProperty(
        name="Solo", default=False,
        description="Show only this group (and other solo groups)", update=_group_changed)
    use_color: BoolProperty(
        name="Own Colour", default=False,
        description="Use this group's colour in place of the left / right / centre colours",
        update=_group_changed)
    color: FloatVectorProperty(
        name="Colour", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.95, 0.6, 0.1), update=_group_changed)


# ── export setup (used by export.py) ───────────────────────────────────────

class ARANRIG_PG_export_mesh(PropertyGroup):
    obj: PointerProperty(type=bpy.types.Object)
    shape_keys: BoolProperty(
        name="Shape Keys", default=True,
        description="Export this mesh's shape keys (morph targets)")
    apply_modifiers: BoolProperty(
        name="Apply Modifiers", default=True,
        description="Export this mesh with its modifiers applied. A mesh with shape keys is "
                    "always exported without them, as Blender can't apply both")


class ARANRIG_PG_export_file(PropertyGroup):
    name: StringProperty(name="File", description="Name of the FBX file, without .fbx")
    enabled: BoolProperty(name="Export", default=True,
                          description="Write this file when exporting meshes")
    meshes: CollectionProperty(type=ARANRIG_PG_export_mesh)
    active_mesh: IntProperty()
    subfolder: StringProperty(
        name="Subfolder", description="Folder inside the export folder. Empty: the export "
                                      "folder itself")


class ARANRIG_PG_export(PropertyGroup):
    folder: StringProperty(name="Folder", subtype='DIR_PATH',
                           options={'PATH_SUPPORTS_BLEND_RELATIVE'},
                           description="Where the FBX files are written")
    engine: EnumProperty(
        name="Engine",
        items=[('ARAN', "Aran Rig", "Aran Rig's own exporter: deforming bones only, no "
                                    "Auto-Rig Pro needed"),
               ('ARP', "Auto-Rig Pro", "Auto-Rig Pro's exporter with these files and actions. "
                                       "Same bone names and hierarchy as your earlier exports")],
        default='ARAN')
    files: CollectionProperty(type=ARANRIG_PG_export_file)
    active_file: IntProperty()
    units_x100: BoolProperty(
        name="Unreal Units", default=True,
        description="Write the character in centimetres (x100) so the skeleton arrives in "
                    "Unreal with scale 1")
    root_bone: BoolProperty(
        name="Root Bone", default=True,
        description="Put a bone named 'root' at the top of the skeleton. It follows the "
                    "floor control, which is what Unreal reads as root motion")
    anim_folder: StringProperty(
        name="Animations Subfolder", default="Animations",
        description="Folder inside the export folder for the animation files")
    anim_prefix: StringProperty(name="Prefix", default="",
                                description="Put in front of every animation file name")
    anim_one_file: BoolProperty(
        name="All in One File", default=False,
        description="Write every ticked action into one FBX in place of one FBX per action")
    show_options: BoolProperty(name="Options", default=False)


class ARANRIG_PG_skin_mesh(PropertyGroup):
    obj: PointerProperty(name="Mesh", type=bpy.types.Object,
                         poll=lambda self, obj: obj.type == 'MESH')
    enabled: BoolProperty(name="Include", default=True,
                          description="Include this mesh in the next skin operation")


def _shape_field(attr, *, uniform=False, **options):
    """Read the active shape live and propagate each drag increment to the selection."""
    # Aran Tools reloads props before shapes. Resolve the current helper
    # only when Blender reads or edits a field, after registration.
    def selection(self):
        from .shapes import selected_controls
        return selected_controls(bpy.context, self.id_data)

    scale = attr == 'custom_shape_scale_xyz'

    def read(self):
        controls = selection(self)
        values = tuple(getattr(controls[0], attr)) if controls else (1. if scale else 0.,)*3
        return max(map(abs, values)) if uniform else values

    def write(self, value):
        controls = selection(self)
        if not controls:
            return
        old = tuple(getattr(controls[0], attr))
        if uniform:
            size = max(map(abs, old))
            factor = value / size if size else 1.
        for pb in controls:
            current = getattr(pb, attr)
            if uniform:
                result = [v * factor for v in current] if size else [value]*3
            elif scale:
                result = [v * new / ref if ref else v + new
                          for v, new, ref in zip(current, value, old)]
            else:
                result = [v + (new - ref) for v, new, ref in zip(current, value, old)]
            setattr(pb, attr, result)

    prop = FloatProperty if uniform else FloatVectorProperty
    return prop(get=read, set=write, options={'SKIP_SAVE'}, **options)


class ARANRIG_PG_rig(PropertyGroup):
    is_rig: BoolProperty()
    rebuild_advanced: BoolProperty(name="Advanced", options={'SKIP_SAVE'})
    force_rebuild: BoolProperty(name="Force Full Rebuild", options={'SKIP_SAVE'},
        description="Regenerate every part on the next manual rebuild, including unchanged parts")
    prior_display: StringProperty()
    prior_names: BoolProperty()
    skin_names: BoolProperty()
    show_control_transforms: BoolProperty(name="Local Transforms", options={'SKIP_SAVE'})
    skin_meshes: CollectionProperty(type=ARANRIG_PG_skin_mesh)
    reserve_bone: StringProperty(name="Deform Bone")
    preview_claim: BoolProperty(name="Preview Claim", default=True,
        description="Show this region's share of available weight before influence limits. Blue is low, red is full")
    skin_index: IntProperty(default=0, min=0)
    skin_initialized: BoolProperty()
    control_mesh: PointerProperty(
        name="Fit Mesh", type=bpy.types.Object, poll=lambda self, obj: obj.type == 'MESH',
        description="Measure this mesh in its rest shape. Clear to use the Skin list or rig meshes")
    control_margin: FloatProperty(name="Clearance", default=12, min=0, max=100,
        subtype='PERCENTAGE', description="Extra space around the measured surface")
    projection_mesh: PointerProperty(
        name="Mesh", type=bpy.types.Object,
        poll=lambda self, obj: obj.type == 'MESH',
        description="Mesh for Auto Fingers and projected chains. Clear to use selected, remembered or bound meshes")
    projection_meshes: CollectionProperty(type=ARANRIG_PG_export_mesh)
    export: PointerProperty(type=ARANRIG_PG_export)
    source: StringProperty(
        description="Original bone naming and control conventions")
    convert_note: StringProperty()
    shape_edit_bone: StringProperty()
    shape_edit_object: PointerProperty(type=bpy.types.Object)
    shape_edit_backup: StringProperty()
    shape_move: _shape_field('custom_shape_translation', name="Move", subtype='TRANSLATION',
        precision=4, step=.1, description="Move all selected shapes along their local bone axes")
    shape_rotate: _shape_field('custom_shape_rotation_euler', name="Rotate", subtype='EULER',
        description="Add the same local rotation change to each selected shape")
    shape_resize: _shape_field('custom_shape_scale_xyz', name="Scale", subtype='XYZ',
        precision=4, step=.5, description="Scale each selected shape proportionally along this axis")
    shape_uniform: _shape_field('custom_shape_scale_xyz', uniform=True, name="Uniform Scale",
        min=.00001, precision=4, step=.5,
        description="Resize all selected shapes proportionally using the active shape's largest scale axis")
    stage: StringProperty(default='EDIT')
    view: EnumProperty(
        name="View",
        description="Which bones are on screen",
        items=[('ANIMATE', "Controls", "The controls, filtered by the group eyes"),
               ('WEIGHTS', "Deform", "Only the bones the mesh is weighted to"),
               ('EDIT', "Guides", "Only the guides"),
               ('ALL', "Everything", "Every bone, for debugging")],
        default='ANIMATE', update=_group_changed)
    size: FloatProperty(
        name="Height", default=1.8, min=0.001, soft_min=0.1, soft_max=20.0, unit='LENGTH',
        description="Height of the character. New parts and new controls are sized from it")
    modules: CollectionProperty(type=ARANRIG_PG_module)
    active_module: IntProperty(update=_active_module_changed)
    groups: CollectionProperty(type=ARANRIG_PG_group)
    active_group: IntProperty()
    color_l: FloatVectorProperty(
        name="Left", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.8, 0.432, 0.0), update=_group_changed)       # Auto-Rig Pro's left
    color_r: FloatVectorProperty(
        name="Right", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.602, 0.667, 1.0), update=_group_changed)     # Auto-Rig Pro's right
    color_c: FloatVectorProperty(
        name="Centre", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.205, 0.86, 0.86), update=_group_changed)     # Auto-Rig Pro's middle
    prev_mode: StringProperty(default='POSE')
    prev_stage: StringProperty()
    prev_view: StringProperty()
    prev_position: StringProperty()
    uid_counter: IntProperty()


classes = (ARANRIG_PG_module, ARANRIG_PG_group, ARANRIG_PG_export_mesh,
           ARANRIG_PG_export_file, ARANRIG_PG_export, ARANRIG_PG_skin_mesh, ARANRIG_PG_rig)


def register():
    from . import modules
    bpy.types.PoseBone.aranrig_curl = FloatProperty(
        name="Curl", min=-.4, max=1., options={'SKIP_SAVE'},
        description="Rotate and select the finger controls. Clear Rotation resets them",
        get=modules.read_curl, set=modules.write_curl)
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Object.aranrig = PointerProperty(type=ARANRIG_PG_rig)
    bpy.types.Object.aranrig_shape_rig = PointerProperty(
        type=bpy.types.Object,
        description="The rig this control shape is being edited for")
    from . import templates
    bpy.types.WindowManager.aranrig_template = EnumProperty(
        name="Start From", description="What the new rig starts with",
        items=templates.TEMPLATE_ITEMS, default='HUMAN')


def unregister():
    if hasattr(bpy.types.PoseBone, "aranrig_curl"):
        del bpy.types.PoseBone.aranrig_curl
    if hasattr(bpy.types.WindowManager, "aranrig_template"):
        del bpy.types.WindowManager.aranrig_template
    if hasattr(bpy.types.Object, "aranrig_shape_rig"):
        del bpy.types.Object.aranrig_shape_rig
    if hasattr(bpy.types.Object, "aranrig"):
        del bpy.types.Object.aranrig
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
