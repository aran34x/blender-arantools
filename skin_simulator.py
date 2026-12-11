"""Skin Simulator — swap marked shader Image Texture & ColorRamp nodes across
skins in 1 click (including live ColorRamp editing right in the N-panel).

Workflow
--------
1. In your materials, name or label any Image Texture or ColorRamp node you
   want swappable with a tag like ``SKIN`` (e.g. ``SKIN_BodyGradient``,
   ``SKIN_WingsProjected``).
2. Click **Scan** in the **Skins** N-panel tab (or click **Setup Bird Skins**
   to automatically wire ``Body``, ``Feathers_Body`` via ``BodyRelativeUV``,
   and ``Feathers_Wings`` via its projected map).
3. Click **+ Add Skin** to create skin variants, edit each skin's textures and
   ColorRamps live in the N-panel, and switch between skins with 1 click or ◀/▶.
4. Click **Default** anytime to restore the original textures and ramps.
"""

import json
import os
import shutil
import tempfile
import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, PropertyGroup


_SUPPORTED_NODE_TYPES = {'TEX_IMAGE', 'VALTORGB', 'RGB'}


# ============================================================================
# ColorRamp Serialization Helpers
# ============================================================================

def _serialize_ramp(node):
    if node is None or node.type != 'VALTORGB':
        return ""
    cr = node.color_ramp
    data = {
        "color_mode": cr.color_mode,
        "interpolation": cr.interpolation,
        "elements": [
            [float(el.position), [float(el.color[0]), float(el.color[1]), float(el.color[2]), float(el.color[3])]]
            for el in cr.elements
        ],
    }
    return json.dumps(data)


def _apply_ramp_json(node, ramp_json):
    if node is None or node.type != 'VALTORGB' or not ramp_json:
        return False
    try:
        data = json.loads(ramp_json)
    except (ValueError, TypeError):
        return False
    elements_data = data.get("elements")
    if not elements_data:
        return False

    cr = node.color_ramp
    try:
        cr.color_mode = data.get("color_mode", "RGB")
        cr.interpolation = data.get("interpolation", "LINEAR")
    except Exception:
        pass

    # Remove extra elements down to 1 (Blender always requires at least 1)
    while len(cr.elements) > 1:
        cr.elements.remove(cr.elements[-1])

    # Set first element
    pos0, col0 = elements_data[0]
    cr.elements[0].position = float(pos0)
    cr.elements[0].color = tuple(float(c) for c in col0)

    # Add remaining elements
    for pos, col in elements_data[1:]:
        el = cr.elements.new(float(pos))
        el.color = tuple(float(c) for c in col)
    return True


def _srgb_hex_to_linear_rgba(hex_str, alpha=1.0):
    h = hex_str.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    def _to_lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return [_to_lin(r), _to_lin(g), _to_lin(b), float(alpha)]


def _make_ramp_json(stops, interpolation="LINEAR"):
    """`stops`: list of (position, '#RRGGBB')."""
    return json.dumps({
        "color_mode": "RGB",
        "interpolation": interpolation,
        "elements": [[float(pos), _srgb_hex_to_linear_rgba(hx)] for pos, hx in stops],
    })


# ============================================================================
# Helpers
# ============================================================================

def _matches_tag(node, tag):
    if node.type not in _SUPPORTED_NODE_TYPES:
        return False
    t = (tag or "").strip().lower()
    if not t:
        return False
    return (t in (node.name or "").lower()) or (t in (node.label or "").lower())


def _find_tagged_nodes(tag):
    """Return [(mat, node), ...] for every Image Texture / ColorRamp node whose
    name or label contains `tag` (case-insensitive)."""
    hits = []
    for mat in bpy.data.materials:
        if mat is None or mat.node_tree is None:
            continue
        if mat.name.startswith("__ARANTOOLS_"):
            continue
        for node in mat.node_tree.nodes:
            if _matches_tag(node, tag):
                hits.append((mat, node))
    hits.sort(key=lambda pair: (pair[0].name.lower(), (pair[1].label or pair[1].name).lower()))
    return hits


def _resolve_node(mat_name, node_name):
    mat = bpy.data.materials.get(mat_name)
    if mat is None or mat.node_tree is None:
        return None
    return mat.node_tree.nodes.get(node_name)


def _apply_rgb_color(node, rgba):
    if node is None or node.type != 'RGB':
        return False
    try:
        node.outputs[0].default_value = tuple(float(c) for c in rgba)
        return True
    except Exception:
        return False


def _read_rgb_color(node):
    if node is None or node.type != 'RGB':
        return (1.0, 1.0, 1.0, 1.0)
    v = node.outputs[0].default_value
    return (float(v[0]), float(v[1]), float(v[2]), float(v[3]))


def _capture_active_ramps(scene):
    """Save any live edits the user made to ColorRamp or RGB nodes into the
    active skin preset before switching away."""
    props = scene.arantools_skins
    idx = props.active_skin_index
    if not (0 <= idx < len(props.skins)):
        return
    skin = props.skins[idx]
    for ov in skin.overrides:
        if ov.node_type == 'VALTORGB':
            node = _resolve_node(ov.mat_name, ov.node_name)
            if node is not None:
                ov.ramp_json = _serialize_ramp(node)
        elif ov.node_type == 'RGB':
            node = _resolve_node(ov.mat_name, ov.node_name)
            if node is not None:
                ov.rgb_color = _read_rgb_color(node)


def _sync_skin_overrides(props, skin):
    """Ensure `skin.overrides` has an entry for every scanned slot in `props.slots`."""
    existing = {(ov.mat_name, ov.node_name): ov for ov in skin.overrides}
    valid_keys = {(s.mat_name, s.node_name) for s in props.slots}

    for idx in range(len(skin.overrides) - 1, -1, -1):
        ov = skin.overrides[idx]
        if (ov.mat_name, ov.node_name) not in valid_keys:
            skin.overrides.remove(idx)

    for slot in props.slots:
        key = (slot.mat_name, slot.node_name)
        ov = existing.get(key)
        if ov is None:
            ov = skin.overrides.add()
            ov.mat_name = slot.mat_name
            ov.node_name = slot.node_name
            ov.node_type = slot.node_type
            ov.display_label = slot.display_label
            ov.image = slot.default_image
            ov.ramp_json = slot.default_ramp_json
            ov.rgb_color = tuple(slot.default_rgb)
        else:
            ov.node_type = slot.node_type
            ov.display_label = slot.display_label


def _refresh_image_preview(img, size=128):
    """Populate `img.preview` directly from in-memory `img.pixels` so unsaved/unpacked
    images render crisply in `template_icon` instead of appearing solid black."""
    if img is None:
        return
    w, h = img.size[0], img.size[1]
    if w <= 0 or h <= 0:
        return
    try:
        import numpy as _np
        prev = img.preview_ensure()
        if prev is None:
            return
        pix = _np.empty(w * h * 4, dtype=_np.float32)
        img.pixels.foreach_get(pix)
        pix = pix.reshape(h, w, 4)
        ys = _np.linspace(0, h - 1, size).astype(_np.int32)
        xs = _np.linspace(0, w - 1, size).astype(_np.int32)
        thumb = pix[_np.ix_(ys, xs)].copy()
        thumb[:, :, 3] = 1.0
        prev.image_size = (size, size)
        prev.image_pixels_float.foreach_set(thumb.ravel())
    except Exception as exc:
        print(f"[AranTools] Mask preview thumbnail warning: {exc}")


def _set_mask_preview_mode(scene, mode):
    """Switch Body & Feathers_Body between normal skin shading ('OFF') and
    direct viewport preview of BodyMask_Tex ('RGB', 'R', 'G', 'B')."""
    props = scene.arantools_skins
    for mat_name, is_feathers in (("Body", False), ("Feathers_Body", True)):
        mat = bpy.data.materials.get(mat_name)
        if mat is None or mat.node_tree is None:
            continue
        nt = mat.node_tree
        nodes, links = nt.nodes, nt.links
        bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
        tex_node = nodes.get("BodyMask_Tex")
        sep_node = nodes.get("BodyMask_Sep")
        mix_b = nodes.get("BodyMask_MixB")
        mix_mul = nodes.get("Mix.001") if is_feathers else None
        if bsdf is None or tex_node is None:
            continue

        base_sock = bsdf.inputs["Base Color"]
        for lk in list(base_sock.links):
            links.remove(lk)

        if mode == 'OFF':
            if is_feathers and mix_mul is not None:
                links.new(mix_mul.outputs[2], base_sock)
            elif mix_b is not None:
                links.new(mix_b.outputs[2], base_sock)
        elif mode == 'RGB':
            links.new(tex_node.outputs["Color"], base_sock)
        elif mode == 'R' and sep_node is not None:
            links.new(sep_node.outputs["Red"], base_sock)
        elif mode == 'G' and sep_node is not None:
            links.new(sep_node.outputs["Green"], base_sock)
        elif mode == 'B' and sep_node is not None:
            links.new(sep_node.outputs["Blue"], base_sock)

    props.mask_preview_mode = mode


def _apply_gradient_smoothness(scene, smoothness=None):
    """Non-destructively adjust ColorRamp interpolation and G/B channel transition
    softness on Body & Feathers_Body without modifying the mask image pixels."""
    props = getattr(scene, "arantools_skins", None)
    if props is None:
        return
    s = float(props.gradient_smoothness if smoothness is None else smoothness)
    s = max(0.0, min(1.0, s))

    if s <= 0.02:
        interp = 'CONSTANT'
    elif s <= 0.35:
        interp = 'LINEAR'
    elif s <= 0.70:
        interp = 'EASE'
    else:
        interp = 'B_SPLINE'

    # Map Range bounds for G (centered at 0.5) and B (starts at 0.01)
    g_half = max(0.005, 0.5 * s)
    g_min = 0.5 - g_half
    g_max = 0.5 + g_half
    b_min = 0.01 * (1.0 - s)
    b_max = max(b_min + 0.005, 0.02 + 0.98 * s)

    for mat_name in ("Body", "Feathers_Body"):
        mat = bpy.data.materials.get(mat_name)
        if mat is None or mat.node_tree is None:
            continue
        nodes = mat.node_tree.nodes
        for rname in ("SKIN_BodyGradient", "SKIN_SecondaryWing"):
            ramp = nodes.get(rname)
            if ramp is not None and ramp.type == 'VALTORGB':
                try:
                    ramp.color_ramp.interpolation = interp
                except Exception:
                    pass
        g_rng = nodes.get("BodyMask_GSmooth")
        if g_rng is not None and g_rng.type == 'MAP_RANGE':
            g_rng.interpolation_type = 'SMOOTHSTEP' if s > 0.02 else 'LINEAR'
            g_rng.inputs["From Min"].default_value = g_min
            g_rng.inputs["From Max"].default_value = g_max
        b_rng = nodes.get("BodyMask_BSmooth")
        if b_rng is not None and b_rng.type == 'MAP_RANGE':
            b_rng.interpolation_type = 'LINEAR'
            b_rng.inputs["From Min"].default_value = 0.005
            b_rng.inputs["From Max"].default_value = 0.02


def _on_gradient_smoothness_changed(self, context):
    scene = getattr(context, "scene", None)
    if scene is not None:
        _apply_gradient_smoothness(scene, self.gradient_smoothness)
        _capture_active_ramps(scene)


def _apply_wings_roughness(scene):
    """Live-update Feathers_Wings base roughness & roughness-pattern subtraction strength."""
    props = getattr(scene, "arantools_skins", None)
    if props is None:
        return
    fw = bpy.data.materials.get("Feathers_Wings")
    if fw is None or fw.node_tree is None:
        return
    nodes = fw.node_tree.nodes
    mul = nodes.get("WingsRough_Strength")
    if mul is not None and mul.type == 'MATH':
        mul.inputs[1].default_value = float(props.wings_roughness_strength)
    sub = nodes.get("WingsRough_Sub")
    if sub is not None and sub.type == 'MATH':
        sub.inputs[0].default_value = float(props.wings_base_roughness)


def _on_wings_roughness_changed(self, context):
    scene = getattr(context, "scene", None)
    if scene is not None:
        _apply_wings_roughness(scene)


def _apply_skin_by_index(scene, index):
    props = scene.arantools_skins
    if not (0 <= index < len(props.skins)):
        return 0

    if props.mask_preview_mode != 'OFF':
        _set_mask_preview_mode(scene, 'OFF')

    # Preserve any live ColorRamp tweaks made on the currently active skin
    if props.active_skin_index != index:
        _capture_active_ramps(scene)

    skin = props.skins[index]
    _sync_skin_overrides(props, skin)

    applied = 0
    for ov in skin.overrides:
        node = _resolve_node(ov.mat_name, ov.node_name)
        if node is None:
            continue
        if ov.node_type == 'VALTORGB':
            if _apply_ramp_json(node, ov.ramp_json):
                applied += 1
        elif ov.node_type == 'RGB':
            if _apply_rgb_color(node, ov.rgb_color):
                applied += 1
        elif ov.image is not None:
            node.image = ov.image
            applied += 1

    props.active_skin_index = index
    _apply_gradient_smoothness(scene)
    return applied


def _restore_defaults(scene):
    props = scene.arantools_skins
    if props.mask_preview_mode != 'OFF':
        _set_mask_preview_mode(scene, 'OFF')
    _capture_active_ramps(scene)
    restored = 0
    for slot in props.slots:
        node = _resolve_node(slot.mat_name, slot.node_name)
        if node is None:
            continue
        if slot.node_type == 'VALTORGB':
            if _apply_ramp_json(node, slot.default_ramp_json):
                restored += 1
        elif slot.node_type == 'RGB':
            if _apply_rgb_color(node, slot.default_rgb):
                restored += 1
        elif slot.default_image is not None:
            node.image = slot.default_image
            restored += 1
    props.active_skin_index = -1
    return restored


def _on_override_image_changed(self, context):
    """Live-update the viewport material if this override belongs to the active skin."""
    scene = getattr(context, "scene", None)
    if scene is None:
        return
    props = getattr(scene, "arantools_skins", None)
    if props is None:
        return
    idx = props.active_skin_index
    if not (0 <= idx < len(props.skins)):
        return
    active_skin = props.skins[idx]
    for ov in active_skin.overrides:
        if ov == self:
            node = _resolve_node(self.mat_name, self.node_name)
            if node is not None and node.type == 'TEX_IMAGE' and self.image is not None:
                node.image = self.image
            break


def _on_override_rgb_changed(self, context):
    """Live-update the viewport RGB node if this override belongs to the active skin."""
    scene = getattr(context, "scene", None)
    if scene is None:
        return
    props = getattr(scene, "arantools_skins", None)
    if props is None:
        return
    idx = props.active_skin_index
    if not (0 <= idx < len(props.skins)):
        return
    active_skin = props.skins[idx]
    for ov in active_skin.overrides:
        if ov == self:
            node = _resolve_node(self.mat_name, self.node_name)
            if node is not None and node.type == 'RGB':
                _apply_rgb_color(node, self.rgb_color)
            break


# ============================================================================
# Property Groups
# ============================================================================

class ARANTOOLS_PG_SkinSlot(PropertyGroup):
    mat_name: StringProperty(name="Material", default="")
    node_name: StringProperty(name="Node Name", default="")
    node_type: StringProperty(name="Node Type", default="TEX_IMAGE")
    display_label: StringProperty(name="Label", default="")
    default_image: PointerProperty(
        name="Default Image",
        type=bpy.types.Image,
        description="Original image on this node before any skin override",
    )
    default_ramp_json: StringProperty(
        name="Default Ramp",
        default="",
        options={'HIDDEN'},
    )
    default_rgb: bpy.props.FloatVectorProperty(
        name="Default RGB",
        subtype='COLOR',
        size=4,
        min=0.0, max=1.0,
        default=(1.0, 1.0, 1.0, 1.0),
    )


class ARANTOOLS_PG_SkinOverride(PropertyGroup):
    mat_name: StringProperty(name="Material", default="")
    node_name: StringProperty(name="Node Name", default="")
    node_type: StringProperty(name="Node Type", default="TEX_IMAGE")
    display_label: StringProperty(name="Label", default="")
    image: PointerProperty(
        name="Texture",
        type=bpy.types.Image,
        description="Replacement texture for this node in this skin",
        update=_on_override_image_changed,
    )
    ramp_json: StringProperty(
        name="Color Ramp Data",
        default="",
        options={'HIDDEN'},
    )
    rgb_color: bpy.props.FloatVectorProperty(
        name="Color",
        subtype='COLOR',
        size=4,
        min=0.0, max=1.0,
        default=(1.0, 1.0, 1.0, 1.0),
        update=_on_override_rgb_changed,
    )


class ARANTOOLS_PG_SkinPreset(PropertyGroup):
    name: StringProperty(name="Skin Name", default="New Skin")
    expanded: BoolProperty(name="Expanded", default=True)
    overrides: CollectionProperty(type=ARANTOOLS_PG_SkinOverride)


class ARANTOOLS_PG_SkinSimulator(PropertyGroup):
    node_tag: StringProperty(
        name="Node Tag",
        description="Match Image Texture & ColorRamp nodes whose Name or Label contains this text",
        default="SKIN",
    )
    slots: CollectionProperty(type=ARANTOOLS_PG_SkinSlot)
    skins: CollectionProperty(type=ARANTOOLS_PG_SkinPreset)
    active_skin_index: IntProperty(
        name="Active Skin",
        default=-1,
        description="-1 = Default textures/ramps, >= 0 = active skin index",
    )
    mask_preview_mode: bpy.props.EnumProperty(
        name="Mask Preview",
        description="Preview the Body Mask texture directly on the 3D bird",
        items=[
            ('OFF', "Skin", "Show normal skin shader"),
            ('RGB', "RGB", "Preview full RGB mask on Body & Feathers"),
            ('R', "R", "Preview Red channel (Body gradient)"),
            ('G', "G", "Preview Green channel (Upper Wing Coverts)"),
            ('B', "B", "Preview Blue channel (Secondary Wing Feathers)"),
        ],
        default='OFF',
    )
    gradient_smoothness: bpy.props.FloatProperty(
        name="Smoothness",
        description="Blend smoothness of color transitions (0 = crisp fixed bands, 0.35 = linear, 0.7 = ease, 1.0 = ultra-smooth B-Spline)",
        min=0.0,
        max=1.0,
        default=0.65,
        subtype='FACTOR',
        update=_on_gradient_smoothness_changed,
    )
    wings_roughness_strength: bpy.props.FloatProperty(
        name="Roughness Pattern",
        description="How much the skin's roughness pattern is subtracted from the wings' roughness (0 = off, 1 = full)",
        min=0.0,
        max=1.0,
        default=0.5,
        subtype='FACTOR',
        update=_on_wings_roughness_changed,
    )
    wings_base_roughness: bpy.props.FloatProperty(
        name="Wing Base Roughness",
        description="Base roughness of Feathers_Wings before subtracting the skin's roughness pattern",
        min=0.0,
        max=1.0,
        default=0.5,
        subtype='FACTOR',
        update=_on_wings_roughness_changed,
    )


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_skins_scan(Operator):
    bl_idname = "arantools.skins_scan"
    bl_label = "Scan Marked Nodes"
    bl_description = "Scan all materials for Image Texture & ColorRamp nodes matching the tag"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_skins
        tag = props.node_tag.strip()
        if not tag:
            self.report({'ERROR'}, "Enter a Node Tag (e.g. SKIN) first.")
            return {'CANCELLED'}

        hits = _find_tagged_nodes(tag)
        existing_defaults = {
            (s.mat_name, s.node_name): (s.default_image, s.default_ramp_json, tuple(s.default_rgb))
            for s in props.slots
        }

        props.slots.clear()
        for mat, node in hits:
            slot = props.slots.add()
            slot.mat_name = mat.name
            slot.node_name = node.name
            slot.node_type = node.type
            nice_node = node.label.strip() if node.label.strip() else node.name
            slot.display_label = f"{mat.name} · {nice_node}"
            prev_img, prev_ramp, prev_rgb = existing_defaults.get(
                (mat.name, node.name), (None, "", None)
            )
            if node.type == 'VALTORGB':
                slot.default_ramp_json = prev_ramp or _serialize_ramp(node)
            elif node.type == 'RGB':
                slot.default_rgb = prev_rgb if prev_rgb is not None else _read_rgb_color(node)
            else:
                slot.default_image = prev_img if prev_img is not None else node.image

        for skin in props.skins:
            _sync_skin_overrides(props, skin)

        if hits:
            self.report({'INFO'}, f"Found {len(hits)} node(s) matching '{tag}'.")
        else:
            self.report(
                {'WARNING'},
                f"No Image Texture / ColorRamp nodes matching '{tag}' found.",
            )
        return {'FINISHED'}


class ARANTOOLS_OT_skins_add(Operator):
    bl_idname = "arantools.skins_add"
    bl_label = "Add Skin"
    bl_description = "Create a new skin preset"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_skins
        if len(props.slots) == 0:
            bpy.ops.arantools.skins_scan()

        skin = props.skins.add()
        skin.name = f"Skin_{len(props.skins):02d}"
        skin.expanded = True
        _sync_skin_overrides(props, skin)
        return {'FINISHED'}


class ARANTOOLS_OT_skins_duplicate(Operator):
    bl_idname = "arantools.skins_duplicate"
    bl_label = "Duplicate Skin"
    bl_description = "Duplicate this skin preset"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_skins
        if not (0 <= self.index < len(props.skins)):
            return {'CANCELLED'}
        if props.active_skin_index == self.index:
            _capture_active_ramps(context.scene)
        src = props.skins[self.index]
        dst = props.skins.add()
        dst.name = f"{src.name}_Copy"
        dst.expanded = True
        for ov in src.overrides:
            nov = dst.overrides.add()
            nov.mat_name = ov.mat_name
            nov.node_name = ov.node_name
            nov.node_type = ov.node_type
            nov.display_label = ov.display_label
            nov.image = ov.image
            nov.ramp_json = ov.ramp_json
            nov.rgb_color = tuple(ov.rgb_color)
        return {'FINISHED'}


class ARANTOOLS_OT_skins_remove(Operator):
    bl_idname = "arantools.skins_remove"
    bl_label = "Delete Skin"
    bl_description = "Remove this skin preset"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_skins
        if not (0 <= self.index < len(props.skins)):
            return {'CANCELLED'}

        if props.active_skin_index == self.index:
            _restore_defaults(context.scene)
        elif props.active_skin_index > self.index:
            props.active_skin_index -= 1

        props.skins.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_skins_apply(Operator):
    bl_idname = "arantools.skins_apply"
    bl_label = "Apply Skin"
    bl_description = "Simulate this skin by replacing all tagged textures and ColorRamps"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_skins
        if not (0 <= self.index < len(props.skins)):
            return {'CANCELLED'}
        n = _apply_skin_by_index(context.scene, self.index)
        self.report({'INFO'}, f"Applied skin '{props.skins[self.index].name}' ({n} node(s)).")
        return {'FINISHED'}


class ARANTOOLS_OT_skins_step(Operator):
    bl_idname = "arantools.skins_step"
    bl_label = "Cycle Skin"
    bl_description = "Switch to the previous or next skin"
    bl_options = {'REGISTER', 'UNDO'}

    direction: IntProperty(default=1)

    def execute(self, context):
        props = context.scene.arantools_skins
        count = len(props.skins)
        if count == 0:
            return {'CANCELLED'}
        cur = props.active_skin_index
        if cur < 0:
            nxt = 0 if self.direction > 0 else count - 1
        else:
            nxt = (cur + self.direction) % count
        _apply_skin_by_index(context.scene, nxt)
        self.report({'INFO'}, f"Skin: {props.skins[nxt].name}")
        return {'FINISHED'}


class ARANTOOLS_OT_skins_restore_default(Operator):
    bl_idname = "arantools.skins_restore_default"
    bl_label = "Default"
    bl_description = "Restore the original default textures and ColorRamps on all tagged nodes"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        n = _restore_defaults(context.scene)
        self.report({'INFO'}, f"Restored Default textures & ramps ({n} node(s)).")
        return {'FINISHED'}


class ARANTOOLS_OT_skins_capture_ramp(Operator):
    bl_idname = "arantools.skins_capture_ramp"
    bl_label = "Save Ramp to Skin"
    bl_description = "Save current live ColorRamp edits into the active skin preset"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        _capture_active_ramps(context.scene)
        self.report({'INFO'}, "Saved live ColorRamp(s) into the active skin.")
        return {'FINISHED'}


class ARANTOOLS_OT_skins_browse_image(Operator):
    bl_idname = "arantools.skins_browse_image"
    bl_label = "Load Skin Texture"
    bl_description = "Load an image file from disk into this skin slot"
    bl_options = {'REGISTER', 'UNDO'}

    skin_index: IntProperty(default=-1)
    override_index: IntProperty(default=-1)
    filepath: StringProperty(subtype='FILE_PATH')
    filter_glob: StringProperty(
        default="*.png;*.jpg;*.jpeg;*.tga;*.exr;*.tif;*.tiff;*.bmp;*.webp",
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.filepath:
            return {'CANCELLED'}
        try:
            img = bpy.data.images.load(self.filepath, check_existing=True)
        except Exception as exc:
            self.report({'ERROR'}, f"Could not load image: {exc}")
            return {'CANCELLED'}

        props = context.scene.arantools_skins
        if (
            0 <= self.skin_index < len(props.skins)
            and 0 <= self.override_index < len(props.skins[self.skin_index].overrides)
        ):
            ov = props.skins[self.skin_index].overrides[self.override_index]
            ov.image = img
        return {'FINISHED'}


class ARANTOOLS_OT_skins_preview_mask(Operator):
    bl_idname = "arantools.skins_preview_mask"
    bl_label = "Preview Mask on Bird"
    bl_description = "Temporarily show the Body Mask texture (RGB / R / G / B) directly on Body & Feathers to verify UVs"
    bl_options = {'REGISTER', 'UNDO'}

    mode: StringProperty(default='RGB')

    def execute(self, context):
        _set_mask_preview_mode(context.scene, self.mode)
        mask_node = _resolve_node("Feathers_Body", "BodyMask_Tex") or _resolve_node("Body", "BodyMask_Tex")
        if mask_node is not None and mask_node.image is not None:
            _refresh_image_preview(mask_node.image)
        label = "Normal Skin" if self.mode == 'OFF' else f"Mask ({self.mode})"
        self.report({'INFO'}, f"Viewport preview: {label}")
        return {'FINISHED'}


def _load_from_saved_blend(attr_name, datablock_name):
    """Load a datablock copy from the saved `.blend` on disk even though it is
    currently open (Blender blocks `libraries.load` on `bpy.data.filepath` directly)."""
    src = bpy.data.filepath
    if not src or not os.path.isfile(src):
        return None
    fd, tmp_path = tempfile.mkstemp(prefix="arantools_recover_", suffix=".blend")
    os.close(fd)
    try:
        shutil.copy2(src, tmp_path)
        with bpy.data.libraries.load(tmp_path, link=False) as (data_from, data_to):
            names = getattr(data_from, attr_name, [])
            if datablock_name in names:
                setattr(data_to, attr_name, [datablock_name])
        loaded = getattr(data_to, attr_name, [])
        return loaded[0] if loaded else None
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


class ARANTOOLS_OT_skins_setup_bird(Operator):
    bl_idname = "arantools.skins_setup_bird"
    bl_label = "Setup Bird Gradient + Skins"
    bl_description = (
        "Wire Body (UVMap) & Feathers_Body (BodyRelativeUV) to map the body mask texture "
        "through a SKIN ColorRamp, mark Feathers_Wings' projected map as SKIN, and create "
        "the Blossom/Spring + seasonal skin presets in this file"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = context.scene
        props = scene.arantools_skins

        # 0. Transfer BodyRelativeUV from BodyRetopo ONLY onto BodyFeathers.001 & WingsFeathers.
        #    Protect SecondaryWingsFeathers (hand-mapped onto the Blue channel u=[0.28..0.61], v=[0.25..0.29]),
        #    and if it was accidentally overwritten in memory, restore its original BodyRelativeUV from disk!
        body_obj = bpy.data.objects.get("BodyRetopo")
        if body_obj is not None and body_obj.type == 'MESH':
            import numpy as _np
            from . import feather_body_uv as _fbu
            for fname in ("BodyFeathers.001", "WingsFeathers"):
                fobj = bpy.data.objects.get(fname)
                if fobj is None or fobj.type != 'MESH':
                    continue
                fme = fobj.data
                u0 = fme.uv_layers.get("UVMap")
                ub = fme.uv_layers.get("BodyRelativeUV")
                needs_transfer = (ub is None)
                if u0 is not None and ub is not None and len(fme.loops) > 0:
                    a0 = _np.empty(len(fme.loops) * 2, dtype=_np.float32)
                    ab = _np.empty(len(fme.loops) * 2, dtype=_np.float32)
                    u0.data.foreach_get("uv", a0)
                    ub.data.foreach_get("uv", ab)
                    needs_transfer = float(_np.abs(a0 - ab).max()) < 0.01
                if needs_transfer:
                    try:
                        _fbu.apply_body_uv_standalone(
                            fobj,
                            body_obj,
                            source_uv="UVMap",
                            target_uv="BodyRelativeUV",
                            mode='ROOT',
                        )
                    except Exception as exc:
                        print(f"[AranTools] BodyRelativeUV transfer warning ({fname}): {exc}")

        # Tag SecondaryWingsFeathers with pass_index=2 so SKIN_SecondaryWing works
        # both via the Blue channel AND even after re-baking Volume Paint without Blue
        sw_obj = bpy.data.objects.get("SecondaryWingsFeathers")
        if sw_obj is not None and sw_obj.type == 'MESH':
            sw_obj.pass_index = 2
            if bpy.data.filepath:
                import numpy as _np
                sw_me = sw_obj.data
                sw_ub = sw_me.uv_layers.get("BodyRelativeUV")
                if sw_ub is not None and len(sw_me.loops) > 0:
                    cur_uv = _np.empty(len(sw_me.loops) * 2, dtype=_np.float32)
                    sw_ub.data.foreach_get("uv", cur_uv)
                    cur_uv = cur_uv.reshape(-1, 2)
                    # Original Blue-channel UV sits tightly in v in [0.24..0.30]
                    if float(cur_uv[:, 1].max()) > 0.35 or float(cur_uv[:, 1].min()) < 0.20:
                        try:
                            disk_me = _load_from_saved_blend("meshes", sw_me.name)
                            if disk_me is not None:
                                disk_ub = disk_me.uv_layers.get("BodyRelativeUV")
                                if disk_ub is not None and len(disk_me.loops) == len(sw_me.loops):
                                    buf = _np.empty(len(disk_me.loops) * 2, dtype=_np.float32)
                                    disk_ub.data.foreach_get("uv", buf)
                                    sw_ub.data.foreach_set("uv", buf)
                                    sw_me.update()
                                bpy.data.meshes.remove(disk_me)
                        except Exception as exc:
                            print(f"[AranTools] Restore SecondaryWingsFeathers UV warning: {exc}")

        # Pick the R/G/B packed mask texture (prefer Bird_Color_SchemeGradient!)
        mask_img = bpy.data.images.get("Bird_Color_SchemeGradient")
        if mask_img is None:
            vp = getattr(scene, "arantools_volpaint", None)
            if vp is not None and vp.image is not None:
                mask_img = vp.image
        if mask_img is None:
            mask_img = (
                bpy.data.images.get("VolumeMask")
                or bpy.data.images.get("PlainsColorScheme")
                or bpy.data.images.get("Bird_Protagonist Texture_ColorMask.png")
            )
        if mask_img is not None:
            import numpy as _np
            w, h = mask_img.size[0], mask_img.size[1]
            # Auto-recover if an earlier run accidentally wiped an unsaved in-memory mask to black
            if w > 0 and h > 0 and bpy.data.filepath:
                cur_pix = _np.empty(w * h * 4, dtype=_np.float32)
                mask_img.pixels.foreach_get(cur_pix)
                if float(cur_pix.reshape(-1, 4)[:, :3].max()) < 0.001:
                    try:
                        disk_img = _load_from_saved_blend("images", mask_img.name)
                        if disk_img is not None:
                            dw, dh = disk_img.size[0], disk_img.size[1]
                            if dw == w and dh == h:
                                disk_pix = _np.empty(dw * dh * 4, dtype=_np.float32)
                                disk_img.pixels.foreach_get(disk_pix)
                                if float(disk_pix.reshape(-1, 4)[:, :3].max()) > 0.001:
                                    mask_img.pixels.foreach_set(disk_pix)
                                    mask_img.update()
                                    if mask_img.preview is not None:
                                        mask_img.preview.reload()
                            bpy.data.images.remove(disk_img)
                    except Exception as exc:
                        print(f"[AranTools] Restore mask image warning: {exc}")

            # CRITICAL: NEVER assign colorspace_settings.name if already 'Non-Color'!
            # On an unpacked/unsaved image, assigning colorspace_settings.name triggers
            # Blender to reload from disk (filepath='') and wipes all in-memory pixels to black!
            if mask_img.colorspace_settings.name != 'Non-Color':
                saved_pix = None
                if w > 0 and h > 0 and mask_img.packed_file is None and not mask_img.filepath:
                    saved_pix = _np.empty(w * h * 4, dtype=_np.float32)
                    mask_img.pixels.foreach_get(saved_pix)
                try:
                    mask_img.colorspace_settings.name = 'Non-Color'
                except Exception:
                    pass
                if saved_pix is not None:
                    mask_img.pixels.foreach_set(saved_pix)
                    mask_img.update()

            # Ensure SecondaryWingsFeathers has an artificial Blue UV patch in Volume Paint
            # AND paint it into empty UV space if the Blue channel is missing (e.g. after re-bake)
            if sw_obj is not None and sw_obj.type == 'MESH' and w > 0 and h > 0:
                sw_ub = sw_obj.data.uv_layers.get("BodyRelativeUV")
                if sw_ub is not None and len(sw_obj.data.loops) > 0:
                    sw_uv = _np.empty(len(sw_obj.data.loops) * 2, dtype=_np.float32)
                    sw_ub.data.foreach_get("uv", sw_uv)
                    sw_uv = sw_uv.reshape(-1, 2)
                    pad = 0.01
                    u0 = max(0.0, float(sw_uv[:, 0].min()) - pad)
                    u1 = min(1.0, float(sw_uv[:, 0].max()) + pad)
                    v0 = max(0.0, float(sw_uv[:, 1].min()) - pad)
                    v1 = min(1.0, float(sw_uv[:, 1].max()) + pad)

                    vp = getattr(scene, "arantools_volpaint", None)
                    if vp is not None:
                        sec_patch = next((p for p in vp.patches if p.name == "SecondaryWings_Blue"), None)
                        if sec_patch is None:
                            sec_patch = vp.patches.add()
                            sec_patch.name = "SecondaryWings_Blue"
                            sec_patch.u_min, sec_patch.u_max = u0, u1
                            sec_patch.v_min, sec_patch.v_max = v0, v1
                            sec_patch.fill_mode = 'GRADIENT'
                            sec_patch.color = (0.0, 0.0, 0.15, 1.0)
                            sec_patch.color_b = (0.0, 0.0, 1.0, 1.0)
                            sec_patch.grad_angle = 90.0
                            sec_patch.grad_position = 0.5
                            sec_patch.grad_smoothness = 1.0
                            sec_patch.empty_only = False
                            sec_patch.expanded = True

                    chk = _np.empty(w * h * 4, dtype=_np.float32)
                    mask_img.pixels.foreach_get(chk)
                    chk_img = chk.reshape(h, w, 4)
                    if float(chk_img[:, :, 2].max()) < 0.01:
                        try:
                            from . import volume_paint as _vp_mod
                            if vp is not None and len(vp.patches) > 0:
                                prev_img = vp.image
                                vp.image = mask_img
                                _vp_mod._apply_patches_to_image(context, vp)
                                vp.image = prev_img or mask_img
                        except Exception as exc:
                            print(f"[AranTools] Paint SecondaryWings Blue patch warning: {exc}")

            _refresh_image_preview(mask_img)

        # Create/get a solid crimson-red image for the Regular skin's wing/tail feathers
        reg_red_img = bpy.data.images.get("RegularWings_Red")
        if reg_red_img is None:
            reg_red_img = bpy.data.images.new("RegularWings_Red", width=32, height=32, alpha=False)
            reg_red_img.generated_color = (0.72, 0.08, 0.08, 1.0)
            try:
                reg_red_img.colorspace_settings.name = 'sRGB'
            except Exception:
                pass

        # Blank black roughness pattern for Regular skin (0 subtraction)
        reg_rough_img = bpy.data.images.get("RegularWings_NoRough")
        if reg_rough_img is None:
            reg_rough_img = bpy.data.images.new("RegularWings_NoRough", width=32, height=32, alpha=False)
            reg_rough_img.generated_color = (0.0, 0.0, 0.0, 1.0)
            try:
                reg_rough_img.colorspace_settings.name = 'Non-Color'
            except Exception:
                pass

        # Helper to load projected wing maps from <blend_dir>/textures/FeatherColorings/
        fc_dir = ""
        if bpy.data.filepath:
            fc_dir = os.path.join(os.path.dirname(bpy.data.filepath), "textures", "FeatherColorings")

        def _get_projected_img(filename, non_color=False):
            if filename == "RegularWings_Red":
                return reg_red_img
            if filename == "RegularWings_NoRough":
                return reg_rough_img
            stem = os.path.splitext(filename)[0]
            img = None
            for cand in (filename, stem):
                hit = bpy.data.images.get(cand)
                if hit is not None:
                    img = hit
                    break
            if img is None and fc_dir:
                full = os.path.join(fc_dir, filename)
                if os.path.isfile(full):
                    try:
                        img = bpy.data.images.load(full, check_existing=True)
                    except Exception:
                        pass
            if img is not None and non_color and img.colorspace_settings.name != 'Non-Color':
                try:
                    img.colorspace_settings.name = 'Non-Color'
                except Exception:
                    pass
            return img

        # R-channel body gradient calibrated to exact measured BodyFeathers.001 R zones:
        #   R ~ 0.063 = Rump / Tail base (VP_Tail)
        #   R ~ 0.157 = Neck / Shoulders (VP_Nck — darker!)
        #   R ~ 0.471 = Mid Back / Torso (VP_Body — lighter!)
        #   R ~ 1.000 = Head / Crown (VP_Head — brightest!)
        #   G = 1.00  = Upper Wing Coverts (WingsFeathers / VP_Wings)
        #   B > 0.01  = Secondary Wing Feathers (SecondaryWingsFeathers)
        #   Note: Nape accent diamond (HeadHair), Primaries, and Tail use Feathers_Wings (*Main.png).
        regular_ramp = _make_ramp_json([
            (0.00, "#F4F4F4"),
            (1.00, "#F4F4F4"),
        ])

        spring_ramp = _make_ramp_json([
            (0.06, "#DCD4B8"),  # Rump / tail base (warm pale cream-olive)
            (0.16, "#EBD2D0"),  # Neck / shoulders (soft blush pink)
            (0.47, "#E6DDD0"),  # Mid back (warm cream)
            (0.95, "#F6F2E8"),  # Head / crown (bright ivory)
        ])

        summer_ramp = _make_ramp_json([
            (0.06, "#DED2AE"),  # Rump / tail base (light sand)
            (0.16, "#9B9668"),  # Neck / shoulders (darker olive-tan)
            (0.47, "#DFC896"),  # Mid back (warm sand-gold)
            (0.95, "#F7F2E6"),  # Head / crown (bright ivory)
        ])

        autumn_ramp = _make_ramp_json([
            (0.06, "#D8A86C"),  # Rump / tail base (warm golden tan)
            (0.16, "#E29D5C"),  # Neck / shoulders (warm peach-amber)
            (0.47, "#E5B884"),  # Mid back (light peach-tan)
            (0.95, "#F2E4CC"),  # Head / crown (warm cream)
        ])

        winter_ramp = _make_ramp_json([
            (0.06, "#BCC2BC"),  # Rump / tail base (light silver-gray)
            (0.16, "#737B74"),  # Neck / shoulders (darker olive-slate)
            (0.47, "#B3BBB6"),  # Mid back (lighter cool silver)
            (0.95, "#F5F8FA"),  # Head / crown (snow white)
        ])

        plains_ramp = _make_ramp_json([
            (0.06, "#B5BAC4"),  # Rump / tail base (cool pale gray-blue)
            (0.16, "#DCD5B8"),  # Neck / shoulders (warm cream-ivory)
            (0.47, "#B2B7C0"),  # Mid back (cool soft gray)
            (0.95, "#EFEAD8"),  # Head / crown (warm ivory)
        ])

        def _wire_mask_and_ramp(mat, uv_name, link_to_mix_b=False):
            if mat is None or mat.node_tree is None:
                return
            nt = mat.node_tree
            nodes, links = nt.nodes, nt.links

            uv_node = nodes.get("BodyMask_UV") or nodes.new('ShaderNodeUVMap')
            uv_node.name = "BodyMask_UV"
            uv_node.uv_map = uv_name
            uv_node.location = (-1180.0, 260.0)

            tex_node = nodes.get("BodyMask_Tex") or nodes.new('ShaderNodeTexImage')
            tex_node.name = "BodyMask_Tex"
            tex_node.label = "Body Mask (R=Body G=Wings B=Secondary)"
            if mask_img is not None:
                tex_node.image = mask_img
            tex_node.location = (-940.0, 260.0)
            links.new(uv_node.outputs["UV"], tex_node.inputs["Vector"])

            sep_node = nodes.get("BodyMask_Sep") or nodes.new('ShaderNodeSeparateColor')
            sep_node.name = "BodyMask_Sep"
            sep_node.location = (-660.0, 260.0)
            links.new(tex_node.outputs["Color"], sep_node.inputs["Color"])

            # R channel -> SKIN_BodyGradient (Tail -> Back -> Nape -> Head)
            ramp_node = nodes.get("SKIN_BodyGradient") or nodes.new('ShaderNodeValToRGB')
            ramp_node.name = "SKIN_BodyGradient"
            ramp_node.label = "SKIN_BodyGradient"
            ramp_node.location = (-440.0, 380.0)
            links.new(sep_node.outputs["Red"], ramp_node.inputs["Fac"])
            _apply_ramp_json(ramp_node, spring_ramp)

            # G channel -> Map Range (smoothness) -> SKIN_WingCoverts RGB mixed over body gradient
            wing_rgb = nodes.get("SKIN_WingCoverts") or nodes.new('ShaderNodeRGB')
            wing_rgb.name = "SKIN_WingCoverts"
            wing_rgb.label = "SKIN_WingCoverts"
            wing_rgb.location = (-440.0, 120.0)

            g_smooth = nodes.get("BodyMask_GSmooth") or nodes.new('ShaderNodeMapRange')
            g_smooth.name = "BodyMask_GSmooth"
            g_smooth.clamp = True
            g_smooth.interpolation_type = 'SMOOTHSTEP'
            g_smooth.inputs["From Min"].default_value = 0.175
            g_smooth.inputs["From Max"].default_value = 0.825
            g_smooth.inputs["To Min"].default_value = 0.0
            g_smooth.inputs["To Max"].default_value = 1.0
            g_smooth.location = (-440.0, -40.0)
            links.new(sep_node.outputs["Green"], g_smooth.inputs["Value"])

            mix_g = nodes.get("BodyMask_MixG") or nodes.new('ShaderNodeMix')
            mix_g.name = "BodyMask_MixG"
            mix_g.data_type = 'RGBA'
            mix_g.blend_type = 'MIX'
            mix_g.clamp_factor = True
            mix_g.location = (-160.0, 300.0)
            links.new(g_smooth.outputs["Result"], mix_g.inputs[0])
            links.new(ramp_node.outputs["Color"], mix_g.inputs[6])
            links.new(wing_rgb.outputs["Color"], mix_g.inputs[7])

            # B channel -> SKIN_SecondaryWing ColorRamp (driven by Blue gradient!)
            # Mixed over result wherever B > 0.01 OR SecondaryWingsFeathers (Object Index == 2)
            sec_ramp = nodes.get("SKIN_SecondaryWing")
            if sec_ramp is not None and sec_ramp.type != 'VALTORGB':
                nodes.remove(sec_ramp)
                sec_ramp = None
            if sec_ramp is None:
                sec_ramp = nodes.new('ShaderNodeValToRGB')
            sec_ramp.name = "SKIN_SecondaryWing"
            sec_ramp.label = "SKIN_SecondaryWing"
            sec_ramp.location = (-220.0, 40.0)
            links.new(sep_node.outputs["Blue"], sec_ramp.inputs["Fac"])

            b_smooth = nodes.get("BodyMask_BSmooth") or nodes.new('ShaderNodeMapRange')
            b_smooth.name = "BodyMask_BSmooth"
            b_smooth.clamp = True
            b_smooth.interpolation_type = 'LINEAR'
            b_smooth.inputs["From Min"].default_value = 0.005
            b_smooth.inputs["From Max"].default_value = 0.02
            b_smooth.inputs["To Min"].default_value = 0.0
            b_smooth.inputs["To Max"].default_value = 1.0
            b_smooth.location = (-340.0, -140.0)
            links.new(sep_node.outputs["Blue"], b_smooth.inputs["Value"])

            obj_info = nodes.get("BodyMask_ObjInfo") or nodes.new('ShaderNodeObjectInfo')
            obj_info.name = "BodyMask_ObjInfo"
            obj_info.location = (-540.0, -300.0)

            idx_mask = nodes.get("BodyMask_IdxThresh") or nodes.new('ShaderNodeMath')
            idx_mask.name = "BodyMask_IdxThresh"
            idx_mask.operation = 'GREATER_THAN'
            idx_mask.inputs[1].default_value = 1.5
            idx_mask.location = (-340.0, -300.0)
            links.new(obj_info.outputs["Object Index"], idx_mask.inputs[0])

            sec_fac = nodes.get("BodyMask_SecFac") or nodes.new('ShaderNodeMath')
            sec_fac.name = "BodyMask_SecFac"
            sec_fac.operation = 'MAXIMUM'
            sec_fac.use_clamp = True
            sec_fac.location = (-160.0, -180.0)
            links.new(b_smooth.outputs["Result"], sec_fac.inputs[0])
            links.new(idx_mask.outputs["Value"], sec_fac.inputs[1])

            mix_b = nodes.get("BodyMask_MixB") or nodes.new('ShaderNodeMix')
            mix_b.name = "BodyMask_MixB"
            mix_b.data_type = 'RGBA'
            mix_b.blend_type = 'MIX'
            mix_b.clamp_factor = True
            mix_b.location = (60.0, 260.0)
            links.new(sec_fac.outputs["Value"], mix_b.inputs[0])
            links.new(mix_g.outputs[2], mix_b.inputs[6])
            links.new(sec_ramp.outputs["Color"], mix_b.inputs[7])

            final_out = mix_b.outputs[2]

            if link_to_mix_b:
                mix_mul = nodes.get("Mix.001")
                if mix_mul is not None and len(mix_mul.inputs) >= 8:
                    b_sock = mix_mul.inputs[7]
                    for lk in list(b_sock.links):
                        links.remove(lk)
                    links.new(final_out, b_sock)
                else:
                    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
                    if bsdf is not None:
                        links.new(final_out, bsdf.inputs["Base Color"])
            else:
                bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
                if bsdf is not None:
                    links.new(final_out, bsdf.inputs["Base Color"])

        # 1. Wire Body (UVMap -> R/G/B mask -> Gradient + WingCoverts + SecondaryWing)
        _wire_mask_and_ramp(bpy.data.materials.get("Body"), "UVMap", link_to_mix_b=False)

        # 2. Wire Feathers_Body (BodyRelativeUV -> R/G/B mask -> Gradient + WingCoverts + SecondaryWing)
        _wire_mask_and_ramp(bpy.data.materials.get("Feathers_Body"), "BodyRelativeUV", link_to_mix_b=True)

        # 3. Mark Feathers_Wings projected map as SKIN_WingsProjected & wire SKIN_WingsRoughPattern
        fw = bpy.data.materials.get("Feathers_Wings")
        if fw is not None and fw.node_tree is not None:
            nt = fw.node_tree
            nodes, links = nt.nodes, nt.links
            bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
            proj_node = nodes.get("Image Texture.002")
            if proj_node is None and bsdf and bsdf.inputs["Base Color"].is_linked:
                src = bsdf.inputs["Base Color"].links[0].from_node
                if src.type == 'TEX_IMAGE':
                    proj_node = src
            if proj_node is not None:
                proj_node.label = "SKIN_WingsProjected"

            # Wire per-skin Roughness Pattern (Emissive_UV -> SKIN_WingsRoughPattern * Strength -> Base - Pattern -> Roughness)
            if bsdf is not None:
                uv_src = nodes.get("Attribute.002")
                if uv_src is None:
                    uv_src = nodes.get("WingsRough_UV") or nodes.new('ShaderNodeUVMap')
                    uv_src.name = "WingsRough_UV"
                    uv_src.uv_map = "Emissive_UV"
                    uv_src.location = (-860.0, -260.0)
                    uv_out = uv_src.outputs["UV"]
                else:
                    uv_out = uv_src.outputs["Vector"]

                r_tex = nodes.get("SKIN_WingsRoughPattern") or nodes.new('ShaderNodeTexImage')
                r_tex.name = "SKIN_WingsRoughPattern"
                r_tex.label = "SKIN_WingsRoughPattern"
                r_tex.location = (-600.0, -260.0)
                links.new(uv_out, r_tex.inputs["Vector"])

                r_mul = nodes.get("WingsRough_Strength") or nodes.new('ShaderNodeMath')
                r_mul.name = "WingsRough_Strength"
                r_mul.operation = 'MULTIPLY'
                r_mul.inputs[1].default_value = float(props.wings_roughness_strength)
                r_mul.location = (-300.0, -260.0)
                links.new(r_tex.outputs["Color"], r_mul.inputs[0])

                r_sub = nodes.get("WingsRough_Sub") or nodes.new('ShaderNodeMath')
                r_sub.name = "WingsRough_Sub"
                r_sub.operation = 'SUBTRACT'
                r_sub.use_clamp = True
                r_sub.inputs[0].default_value = float(props.wings_base_roughness)
                r_sub.location = (-120.0, -260.0)
                links.new(r_mul.outputs["Value"], r_sub.inputs[1])
                links.new(r_sub.outputs["Value"], bsdf.inputs["Roughness"])

        # 4. Scan tagged SKIN nodes into the Skins panel
        props.node_tag = "SKIN"
        bpy.ops.arantools.skins_scan()

        # 5. Populate or update all 6 skin presets (Regular + 5 Seasonal Skins)
        #    (name, R_ramp, G_wing_coverts_hex, B_secondary_ramp, projected_wing_file, rough_pattern_file)
        preset_specs = [
            ("Regular", regular_ramp, "#F4F4F4", _make_ramp_json([(0.0, "#C82828"), (1.0, "#C82828")]), "RegularWings_Red", "RegularWings_NoRough"),
            ("Spring",  spring_ramp,  "#EAD7D0", _make_ramp_json([(0.15, "#F2C8D0"), (0.85, "#E892A8")]), "SpringMain.png",  "Spring_Roughness.png"),
            ("Summer",  summer_ramp,  "#B8B078", _make_ramp_json([(0.15, "#EFE2BE"), (0.85, "#E4D4A8")]), "SummerMain.png",  "Summer_Roughness.png"),
            ("Autumn",  autumn_ramp,  "#EEB882", _make_ramp_json([(0.15, "#D63C2E"), (0.85, "#EB6A2B")]), "AutumnMain.png",  "Autumn_Roughness.png"),
            ("Winter",  winter_ramp,  "#98A096", _make_ramp_json([(0.15, "#DCE6EE"), (0.85, "#F4F8FC")]), "WinterMain.png",  "Winter_Roughness.png"),
            ("Plains",  plains_ramp,  "#DFD8BA", _make_ramp_json([(0.15, "#B0BE54"), (0.85, "#7E9A48")]), "PlainsMain.png",  "Plains_Roughness.png"),
        ]

        by_name = {s.name: s for s in props.skins}
        for p_name, p_ramp, g_hex, b_ramp, proj_filename, rough_filename in preset_specs:
            skin = by_name.get(p_name)
            if skin is None:
                skin = props.skins.add()
                skin.name = p_name
                by_name[p_name] = skin
            skin.expanded = (p_name == "Spring")
            _sync_skin_overrides(props, skin)

            chosen_img = _get_projected_img(proj_filename, non_color=False)
            rough_img = _get_projected_img(rough_filename, non_color=True)
            g_col = _srgb_hex_to_linear_rgba(g_hex)

            for ov in skin.overrides:
                if ov.node_type == 'VALTORGB':
                    if "Secondary" in ov.node_name or "Secondary" in ov.display_label:
                        ov.ramp_json = b_ramp
                    else:
                        ov.ramp_json = p_ramp
                elif ov.node_type == 'RGB':
                    ov.rgb_color = tuple(g_col)
                elif ov.node_type == 'TEX_IMAGE':
                    if "Rough" in ov.node_name or "Rough" in ov.display_label:
                        if rough_img is not None:
                            ov.image = rough_img
                    elif chosen_img is not None:
                        ov.image = chosen_img

        # Apply Spring right away
        spring_idx = next((i for i, s in enumerate(props.skins) if s.name == "Spring"), 0)
        if len(props.skins) > 0:
            props.active_skin_index = -1
            _apply_skin_by_index(scene, spring_idx)

        self.report(
            {'INFO'},
            f"Wired Body & Feathers_Body (BodyRelativeUV + ColorRamp) + Feathers_Wings and loaded {len(props.skins)} skin(s).",
        )
        return {'FINISHED'}


# ============================================================================
# N-Panel UI
# ============================================================================

def draw_skins_ui(layout, context):
    props = context.scene.arantools_skins

    # ── Node Tag & Scan ───────────────────────────────────────────────────
    sbox = layout.box()
    scol = sbox.column(align=True)
    row = scol.row(align=True)
    row.prop(props, "node_tag", text="Tag")
    row.operator("arantools.skins_scan", text="Scan", icon='FILE_REFRESH')

    if props.slots:
        hint = scol.row()
        hint.enabled = False
        hint.label(
            text=f"{len(props.slots)} marked node(s) found",
            icon='CHECKMARK',
        )
    else:
        scol.label(
            text=f"Name/label Image or ColorRamp nodes with '{props.node_tag}'.",
            icon='INFO',
        )

    # One-click Bird Skins setup (if Body / Feathers_Body materials exist in this file)
    if bpy.data.materials.get("Feathers_Body") is not None or bpy.data.materials.get("Body") is not None:
        scol.separator(factor=0.4)
        scol.operator("arantools.skins_setup_bird", text="Setup Bird Gradient + Skins", icon='COLOR')

        # Show the exact Gradient Mask image being read by Body / Feathers_Body + visual preview
        mask_node = _resolve_node("Feathers_Body", "BodyMask_Tex") or _resolve_node("Body", "BodyMask_Tex")
        if mask_node is not None and mask_node.type == 'TEX_IMAGE':
            mrow = scol.row(align=True)
            mrow.label(text="Mask:", icon='IMAGE_DATA')
            mrow.prop(mask_node, "image", text="")
            if mask_node.image is not None:
                cs = mask_node.image.colorspace_settings.name
                w, h = mask_node.image.size[0], mask_node.image.size[1]
                mh = scol.row()
                mh.enabled = False
                mh.label(text=f"Reading '{mask_node.image.name}' ({w}x{h}, {cs})", icon='LOCKED')
                # Show visual thumbnail of the mask image right in the N-panel
                if mask_node.image.preview is not None:
                    tbox = scol.box()
                    tbox.template_icon(icon_value=mask_node.image.preview.icon_id, scale=5.5)
                # 1-click viewport preview on Body & Feathers (verify UVs & R/G/B channels live!)
                prow = scol.row(align=True)
                prow.label(text="View on Bird:")
                for mode_id, mode_lbl in (('OFF', "Skin"), ('RGB', "RGB"), ('R', "R"), ('G', "G"), ('B', "B")):
                    pop = prow.operator(
                        "arantools.skins_preview_mask",
                        text=mode_lbl,
                        depress=(props.mask_preview_mode == mode_id),
                    )
                    pop.mode = mode_id

        # Wing Roughness Pattern subtraction controls (if wired on Feathers_Wings)
        if _resolve_node("Feathers_Wings", "WingsRough_Strength") is not None:
            scol.separator(factor=0.3)
            rrow = scol.row(align=True)
            rrow.prop(props, "wings_roughness_strength", text="Rough Pattern", slider=True)
            rrow.prop(props, "wings_base_roughness", text="Base", slider=True)

    # ── Quick Skin Switcher ───────────────────────────────────────────────
    if props.skins:
        qbox = layout.box()
        qrow = qbox.row(align=True)
        qrow.scale_y = 1.25
        op_prev = qrow.operator("arantools.skins_step", text="", icon='TRIA_LEFT')
        op_prev.direction = -1
        if 0 <= props.active_skin_index < len(props.skins):
            active_name = props.skins[props.active_skin_index].name
            qrow.label(text=f" {active_name}", icon='SHADING_RENDERED')
        else:
            qrow.label(text=" Default", icon='MATERIAL')
        op_next = qrow.operator("arantools.skins_step", text="", icon='TRIA_RIGHT')
        op_next.direction = 1
        qrow.operator(
            "arantools.skins_restore_default",
            text="Default",
            icon='LOOP_BACK',
            depress=(props.active_skin_index < 0),
        )

    # ── Skins List ────────────────────────────────────────────────────────
    add_row = layout.row(align=True)
    add_row.scale_y = 1.2
    add_row.operator("arantools.skins_add", text="Add Skin", icon='ADD')

    for si, skin in enumerate(props.skins):
        is_active = (si == props.active_skin_index)
        box = layout.box()
        hdr = box.row(align=True)
        hdr.prop(
            skin,
            "expanded",
            text="",
            icon='TRIA_DOWN' if skin.expanded else 'TRIA_RIGHT',
            emboss=False,
        )
        aop = hdr.operator(
            "arantools.skins_apply",
            text="",
            icon='RADIOBUT_ON' if is_active else 'RADIOBUT_OFF',
            depress=is_active,
        )
        aop.index = si
        hdr.prop(skin, "name", text="")
        dop = hdr.operator("arantools.skins_duplicate", text="", icon='DUPLICATE', emboss=False)
        dop.index = si
        xop = hdr.operator("arantools.skins_remove", text="", icon='X', emboss=False)
        xop.index = si

        if not skin.expanded:
            continue

        if not skin.overrides:
            ocol = box.column(align=True)
            ocol.label(text="No marked nodes yet — click Scan above.", icon='INFO')
            continue

        ocol = box.column(align=True)
        for oi, ov in enumerate(skin.overrides):
            if ov.node_type == 'VALTORGB':
                ocol.label(text=ov.display_label, icon='COLOR')
                if is_active:
                    node = _resolve_node(ov.mat_name, ov.node_name)
                    if node is not None:
                        ocol.template_color_ramp(node, "color_ramp", expand=True)
                        srow = ocol.row(align=True)
                        srow.prop(props, "gradient_smoothness", text="Smooth", slider=True)
                        srow.operator("arantools.skins_capture_ramp", text="Save", icon='CHECKMARK')
                else:
                    h = ocol.row()
                    h.enabled = False
                    h.label(text="Activate skin to edit gradient live", icon='INFO')
            elif ov.node_type == 'RGB':
                crow = ocol.row(align=True)
                crow.label(text=ov.display_label, icon='COLOR')
                crow.prop(ov, "rgb_color", text="")
            else:
                ocol.label(text=ov.display_label, icon='NODE_TEXTURE')
                orow = ocol.row(align=True)
                orow.prop(ov, "image", text="")
                bop = orow.operator("arantools.skins_browse_image", text="", icon='FILE_FOLDER')
                bop.skin_index = si
                bop.override_index = oi


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_SkinSlot,
    ARANTOOLS_PG_SkinOverride,
    ARANTOOLS_PG_SkinPreset,
    ARANTOOLS_PG_SkinSimulator,
    ARANTOOLS_OT_skins_scan,
    ARANTOOLS_OT_skins_add,
    ARANTOOLS_OT_skins_duplicate,
    ARANTOOLS_OT_skins_remove,
    ARANTOOLS_OT_skins_apply,
    ARANTOOLS_OT_skins_step,
    ARANTOOLS_OT_skins_restore_default,
    ARANTOOLS_OT_skins_capture_ramp,
    ARANTOOLS_OT_skins_browse_image,
    ARANTOOLS_OT_skins_preview_mask,
    ARANTOOLS_OT_skins_setup_bird,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_skins = PointerProperty(type=ARANTOOLS_PG_SkinSimulator)


def unregister():
    if hasattr(bpy.types.Scene, "arantools_skins"):
        try:
            del bpy.types.Scene.arantools_skins
        except Exception:
            pass
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
