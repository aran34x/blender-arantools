"""Texture Paint Manager — multi-texture paint switcher with non-destructive
Base Color preview and automatic export folder (lives directly in the N-panel).

Workflow
--------
1. Add existing images, create new blank textures, or scan the active object's
   materials into the Texture Paint list.
2. Click Paint on any texture:
   - Enters Texture Paint mode with Single Image canvas set to that texture.
   - Temporarily wires the texture into Base Color on the active mesh's
     material(s) so you see exactly what you are painting in Material Preview
     and Solid (Texture) shading.
   - Original material links are saved persistently in the scene so they are
     always restored cleanly on Exit — and temporarily restored during F12
     renders via render_pre / render_post / render_cancel handlers so the
     actual render is never affected.
3. Switch between textures with one click, or click Exit Paint Mode to restore
   all materials and return to your previous mode.
4. Set an Export Folder so all edited textures are saved there automatically
   (or on demand via Export Edited / Export All) without modifying original
   source files on disk.
"""

import json
import os
import re

import bpy
import bmesh
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, PropertyGroup


_PREVIEW_NODE_NAME = "__ARANTOOLS_TEXPAINT_PREVIEW__"
_PREVIEW_UV_NODE_NAME = "__ARANTOOLS_TEXPAINT_UV__"
_TEMP_BSDF_NAME = "__ARANTOOLS_TEXPAINT_BSDF__"
_TEMP_OUTPUT_NAME = "__ARANTOOLS_TEXPAINT_OUTPUT__"
_TEMP_MAT_NAME = "__ARANTOOLS_TEXPAINT_TEMP_MAT__"
_SCULPT_PROXY_NAME = "__ARANTOOLS_SCULPT_PROXY__"
_SCULPT_COL_ATTR = "__AranPaint_Col__"

_HANDLER_NS_KEY = "arantools_texpaint_handlers"
_KEYMAP_NS_KEY = "arantools_texpaint_keymaps"

# Summary of brush shortcuts synced from Sculpt -> Image Paint (for UI display).
_SYNCED_SHORTCUT_LABELS = []

# Runtime flag: True while materials are temporarily restored for an active render.
_SUSPENDED_FOR_RENDER = False

_FORMAT_EXT = {
    'PNG': ".png",
    'TARGA': ".tga",
    'OPEN_EXR': ".exr",
    'JPEG': ".jpg",
}

_KNOWN_IMAGE_EXTS = (
    ".png", ".jpg", ".jpeg", ".tga", ".exr", ".tif", ".tiff", ".bmp", ".webp",
)


# ============================================================================
# Property Groups
# ============================================================================

class ARANTOOLS_PG_TexPaintSlot(PropertyGroup):
    image: PointerProperty(
        name="Image",
        type=bpy.types.Image,
        description="Texture image to paint",
    )
    target_object: PointerProperty(
        name="Object",
        type=bpy.types.Object,
        poll=lambda self, obj: obj is not None and obj.type == 'MESH',
        description="Mesh object this texture belongs to",
    )
    uv_map: StringProperty(
        name="UV Map",
        description="UV map on the object used when painting and previewing this texture",
        default="",
    )
    material_name: StringProperty(
        name="Material",
        description="Limit painting & baking to faces assigned to this material "
                    "(leave blank to include all materials on the mesh)",
        default="",
    )
    export_name: StringProperty(
        name="Export Name",
        description="Optional filename override (without extension). Leave blank to use the image name",
        default="",
    )
    was_edited: BoolProperty(
        name="Edited",
        description="Whether this texture has been painted / edited",
        default=False,
    )
    expanded: BoolProperty(
        name="Expanded",
        description="Show UV, Material filter, and resolution details for this texture",
        default=False,
    )


class ARANTOOLS_PG_TexPaintSettings(PropertyGroup):
    textures: CollectionProperty(type=ARANTOOLS_PG_TexPaintSlot)
    active_index: IntProperty(default=0)

    export_folder: StringProperty(
        name="Export Folder",
        description="Folder where edited textures are exported",
        subtype='DIR_PATH',
        default="",
    )
    export_format: EnumProperty(
        name="Format",
        description="Image format used when exporting painted textures",
        items=[
            ('PNG', "PNG", "Lossless PNG (.png)"),
            ('TARGA', "TGA", "Targa (.tga)"),
            ('OPEN_EXR', "EXR", "OpenEXR (.exr)"),
            ('JPEG', "JPEG", "JPEG (.jpg)"),
        ],
        default='PNG',
    )
    auto_export: BoolProperty(
        name="Auto-Export on Exit / Switch",
        description="Automatically export the painted texture to the export folder "
                    "when switching textures or exiting paint mode",
        default=True,
    )
    isolate_object: BoolProperty(
        name="Isolate Mesh While Painting",
        description="Show only the object being painted (Local View) while in Paint mode, "
                    "and restore all other objects on Exit",
        default=True,
    )
    paint_engine: EnumProperty(
        name="Paint Mode",
        description="How to paint onto the texture",
        items=[
            ('SCULPT', "Sculpt Paint (Fast)",
             "Paint at full speed in Sculpt Mode on a temporary subdivided proxy (native Sculpt "
             "shortcuts, zero freezes, zero UV overlap bugs) and automatically bake into the "
             "texture when you Exit or switch textures"),
            ('TEXTURE', "Texture Paint (Legacy)",
             "Use Blender's standard Texture Paint mode directly on the mesh"),
        ],
        default='SCULPT',
    )
    sculpt_subdiv: IntProperty(
        name="Paint Detail (Subdiv)",
        description="Temporary Simple Subdivision levels on the Sculpt Paint proxy for sharp strokes "
                    "(2 = ~16x verts, 3 = ~64x verts; deleted automatically on Exit)",
        default=2,
        min=0,
        max=4,
    )
    fast_paint: BoolProperty(
        name="Fast Paint (Clean Preview Shader & Pause Modifiers)",
        description="Bypass heavy material nodes with a clean Base Color preview shader, "
                    "pause viewport modifiers, and set Seam Bleed to 0 while painting. "
                    "Restored automatically on Exit and Render",
        default=True,
    )
    pause_armature: BoolProperty(
        name="Also Pause Armature Modifier",
        description="Temporarily disable Armature modifiers in the viewport while painting "
                    "(paints in rest pose for maximum Texture Paint speed)",
        default=False,
    )

    # Persistent JSON state for the currently active paint session so materials
    # can always be restored cleanly — even after addon reload or .blend reopen.
    session_json: StringProperty(
        name="Session State",
        default="",
        options={'HIDDEN'},
    )


# ============================================================================
# Session State Helpers
# ============================================================================

def _load_session(scene):
    props = getattr(scene, "arantools_texpaint", None)
    if props is None or not props.session_json:
        return None
    try:
        data = json.loads(props.session_json)
        if isinstance(data, dict) and data.get("active"):
            return data
    except (ValueError, TypeError):
        pass
    return None


def _save_session(scene, data):
    props = getattr(scene, "arantools_texpaint", None)
    if props is None:
        return
    if data:
        props.session_json = json.dumps(data)
    else:
        props.session_json = ""


def is_session_active(scene):
    return _load_session(scene) is not None


def get_active_paint_image_name(scene):
    data = _load_session(scene)
    return data.get("image_name", "") if data else ""


def get_active_paint_object_name(scene):
    data = _load_session(scene)
    return data.get("object_name", "") if data else ""


def _resolve_socket(sockets, index, name):
    """Resolve a node socket by index first (if name matches), then by name."""
    if 0 <= index < len(sockets) and sockets[index].name == name:
        return sockets[index]
    sock = sockets.get(name)
    if sock is not None:
        return sock
    if 0 <= index < len(sockets):
        return sockets[index]
    return None


def _socket_index(sockets, sock):
    for idx, s in enumerate(sockets):
        if s == sock:
            return idx
    return -1


def _find_active_output_node(nt):
    outputs = [n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL']
    for n in outputs:
        if getattr(n, "is_active_output", False):
            return n
    return outputs[0] if outputs else None


def _find_base_color_target(nt, output_node):
    """Find (target_node, target_socket) to attach the paint preview to."""
    if output_node is not None:
        surf = output_node.inputs.get("Surface")
        if surf and surf.is_linked:
            src = surf.links[0].from_node
            if src.type == 'BSDF_PRINCIPLED':
                bc = src.inputs.get("Base Color")
                if bc is not None:
                    return src, bc

    for n in nt.nodes:
        if n.type == 'BSDF_PRINCIPLED':
            bc = n.inputs.get("Base Color")
            if bc is not None:
                return n, bc

    if output_node is not None:
        surf = output_node.inputs.get("Surface")
        if surf and surf.is_linked:
            src = surf.links[0].from_node
            for sock_name in ("Base Color", "Color"):
                sock = src.inputs.get(sock_name)
                if sock is not None:
                    return src, sock

    return None, None


def _apply_material_preview(mat, image, uv_map="", existing_record=None, bypass_shader=True):
    """Wire `image` (using `uv_map` if given) into `mat`'s Base Color temporarily
    and return a restore record.

    When `bypass_shader` is True, routes `UVMap -> TexImage -> Temp Principled BSDF ->
    Material Output` so heavy shader graphs / bump / SSS / displacement do not slow down
    Texture Paint. The exact original Material Output link is restored on Exit & Render.
    """
    prev_use_nodes = getattr(mat, "use_nodes", True)
    if mat.node_tree is None:
        try:
            mat.use_nodes = True
        except Exception:
            return None

    nt = mat.node_tree
    if nt is None:
        return None

    if existing_record is not None:
        rec = dict(existing_record)
    else:
        prev_active = nt.nodes.active.name if nt.nodes.active else None
        rec = {
            "mat_name": mat.name,
            "prev_use_nodes": bool(prev_use_nodes),
            "prev_active_node": prev_active,
            "temp_node_name": _PREVIEW_NODE_NAME,
            "temp_uv_node_name": _PREVIEW_UV_NODE_NAME,
            "target_node_name": None,
            "target_socket_index": -1,
            "target_socket_name": "",
            "prev_links": [],
            "created_temp_bsdf": False,
            "temp_bsdf_name": None,
            "created_temp_output": False,
            "temp_output_name": None,
            "output_node_name": None,
            "prev_output_links": [],
            "bypass_shader": bool(bypass_shader),
        }

    tex_node = nt.nodes.get(_PREVIEW_NODE_NAME)
    if tex_node is None:
        tex_node = nt.nodes.new('ShaderNodeTexImage')
        tex_node.name = _PREVIEW_NODE_NAME
    tex_node.label = "AranTools Paint Preview"
    tex_node.image = image
    tex_node.use_custom_color = True
    tex_node.color = (0.18, 0.52, 0.88)

    uv_node = nt.nodes.get(_PREVIEW_UV_NODE_NAME)
    if uv_map:
        if uv_node is None:
            uv_node = nt.nodes.new('ShaderNodeUVMap')
            uv_node.name = _PREVIEW_UV_NODE_NAME
        uv_node.label = "AranTools Paint UV"
        uv_node.uv_map = uv_map
        uv_node.use_custom_color = True
        uv_node.color = (0.18, 0.52, 0.88)
        nt.links.new(uv_node.outputs["UV"], tex_node.inputs["Vector"])
    elif uv_node is not None:
        nt.nodes.remove(uv_node)
        uv_node = None

    output_node = _find_active_output_node(nt)
    use_bypass = bool(rec.get("bypass_shader", bypass_shader))
    target_node, target_sock = (None, None) if use_bypass else _find_base_color_target(nt, output_node)

    if target_node is not None and target_sock is not None:
        tex_node.location = (target_node.location.x - 320.0, target_node.location.y + 120.0)
        if uv_node is not None:
            uv_node.location = (tex_node.location.x - 220.0, tex_node.location.y)
        if existing_record is None:
            rec["target_node_name"] = target_node.name
            rec["target_socket_index"] = _socket_index(target_node.inputs, target_sock)
            rec["target_socket_name"] = target_sock.name
            rec["prev_links"] = [
                {
                    "from_node": lk.from_node.name,
                    "from_socket_index": _socket_index(lk.from_node.outputs, lk.from_socket),
                    "from_socket_name": lk.from_socket.name,
                }
                for lk in list(target_sock.links)
                if lk.from_node.name != _PREVIEW_NODE_NAME
            ]
        for lk in list(target_sock.links):
            nt.links.remove(lk)
        nt.links.new(tex_node.outputs["Color"], target_sock)
    else:
        if output_node is None:
            output_node = nt.nodes.new('ShaderNodeOutputMaterial')
            output_node.name = _TEMP_OUTPUT_NAME
            rec["created_temp_output"] = True
            rec["temp_output_name"] = output_node.name
        rec["output_node_name"] = output_node.name

        surf = output_node.inputs.get("Surface")
        if existing_record is None and surf is not None:
            rec["prev_output_links"] = [
                {
                    "from_node": lk.from_node.name,
                    "from_socket_index": _socket_index(lk.from_node.outputs, lk.from_socket),
                    "from_socket_name": lk.from_socket.name,
                }
                for lk in list(surf.links)
                if lk.from_node.name != _TEMP_BSDF_NAME
            ]

        temp_bsdf = nt.nodes.get(_TEMP_BSDF_NAME)
        if temp_bsdf is None:
            temp_bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
            temp_bsdf.name = _TEMP_BSDF_NAME
        temp_bsdf.label = "AranTools Paint Preview BSDF"
        temp_bsdf.use_custom_color = True
        temp_bsdf.color = (0.18, 0.52, 0.88)
        temp_bsdf.location = (output_node.location.x - 300.0, output_node.location.y + 180.0)
        tex_node.location = (temp_bsdf.location.x - 320.0, temp_bsdf.location.y)

        rec["created_temp_bsdf"] = True
        rec["temp_bsdf_name"] = temp_bsdf.name

        bc = temp_bsdf.inputs.get("Base Color")
        if bc is not None:
            nt.links.new(tex_node.outputs["Color"], bc)
        if surf is not None:
            for lk in list(surf.links):
                nt.links.remove(lk)
            nt.links.new(temp_bsdf.outputs["BSDF"], surf)

    nt.nodes.active = tex_node
    return rec


def _restore_material_record(rec):
    """Restore a single material from its saved session record."""
    mat = bpy.data.materials.get(rec.get("mat_name", ""))
    if mat is None or mat.node_tree is None:
        return
    nt = mat.node_tree

    for key in ("temp_node_name", "temp_uv_node_name", "temp_bsdf_name", "temp_output_name"):
        node_name = rec.get(key)
        if node_name:
            n = nt.nodes.get(node_name)
            if n is not None:
                nt.nodes.remove(n)

    target_node_name = rec.get("target_node_name")
    if target_node_name:
        target_node = nt.nodes.get(target_node_name)
        if target_node is not None:
            target_sock = _resolve_socket(
                target_node.inputs,
                rec.get("target_socket_index", -1),
                rec.get("target_socket_name", ""),
            )
            if target_sock is not None:
                for lk_info in rec.get("prev_links", []):
                    src_node = nt.nodes.get(lk_info.get("from_node", ""))
                    if src_node is None:
                        continue
                    src_sock = _resolve_socket(
                        src_node.outputs,
                        lk_info.get("from_socket_index", -1),
                        lk_info.get("from_socket_name", ""),
                    )
                    if src_sock is not None:
                        nt.links.new(src_sock, target_sock)

    if rec.get("created_temp_bsdf") and not rec.get("created_temp_output"):
        out_node = nt.nodes.get(rec.get("output_node_name", ""))
        if out_node is not None:
            surf = out_node.inputs.get("Surface")
            if surf is not None:
                for lk_info in rec.get("prev_output_links", []):
                    src_node = nt.nodes.get(lk_info.get("from_node", ""))
                    if src_node is None:
                        continue
                    src_sock = _resolve_socket(
                        src_node.outputs,
                        lk_info.get("from_socket_index", -1),
                        lk_info.get("from_socket_name", ""),
                    )
                    if src_sock is not None:
                        nt.links.new(src_sock, surf)

    prev_active = rec.get("prev_active_node")
    if prev_active:
        n = nt.nodes.get(prev_active)
        if n is not None:
            nt.nodes.active = n


def _build_temp_preview_material(image, uv_map=""):
    """Create or update the dedicated temporary preview material (never touches
    any of the user's real or shared materials)."""
    mat = bpy.data.materials.get(_TEMP_MAT_NAME)
    if mat is None:
        mat = bpy.data.materials.new(name=_TEMP_MAT_NAME)
    try:
        mat.use_nodes = True
    except Exception:
        pass
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new('ShaderNodeOutputMaterial')
    out.location = (300.0, 0.0)

    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    bsdf.location = (0.0, 0.0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tex = nt.nodes.new('ShaderNodeTexImage')
    tex.name = _PREVIEW_NODE_NAME
    tex.label = "AranTools Paint Preview"
    tex.image = image
    tex.location = (-320.0, 0.0)
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])

    if uv_map:
        uv_node = nt.nodes.new('ShaderNodeUVMap')
        uv_node.name = _PREVIEW_UV_NODE_NAME
        uv_node.uv_map = uv_map
        uv_node.location = (-540.0, 0.0)
        nt.links.new(uv_node.outputs["UV"], tex.inputs["Vector"])

    nt.nodes.active = tex
    return mat


def _apply_temp_material_override(obj, image, uv_map="", session=None):
    """Assign the isolated temp preview material to `obj`'s slots, saving the
    original slot materials in `session` so real/shared materials are untouched."""
    temp_mat = _build_temp_preview_material(image, uv_map=uv_map)
    if session is not None and "orig_slot_materials" not in session:
        session["use_temp_mat_override"] = True
        session["had_no_slots"] = (len(obj.data.materials) == 0)
        session["orig_slot_materials"] = [
            (m.name if m is not None else None) for m in obj.data.materials
        ]
    if len(obj.data.materials) == 0:
        obj.data.materials.append(temp_mat)
    else:
        for i in range(len(obj.data.materials)):
            obj.data.materials[i] = temp_mat
    return temp_mat


def _restore_session_materials(session, remove_temp_material=True):
    """Restore all materials modified by a paint session."""
    if session.get("use_temp_mat_override"):
        obj = bpy.data.objects.get(session.get("object_name", ""))
        if obj is not None and obj.type == 'MESH':
            if session.get("had_no_slots"):
                obj.data.materials.clear()
            else:
                orig = session.get("orig_slot_materials", [])
                for i, mat_name in enumerate(orig):
                    if i < len(obj.data.materials):
                        obj.data.materials[i] = bpy.data.materials.get(mat_name) if mat_name else None
        if remove_temp_material:
            temp_mat = bpy.data.materials.get(_TEMP_MAT_NAME)
            if temp_mat is not None and temp_mat.users == 0:
                bpy.data.materials.remove(temp_mat)
        return

    for rec in session.get("materials", []):
        try:
            _restore_material_record(rec)
        except Exception as exc:
            print(f"[AranTools] Texture Paint restore warning: {exc}")

    if remove_temp_material and session.get("created_temp_material"):
        obj = bpy.data.objects.get(session.get("object_name", ""))
        temp_mat_name = session.get("temp_material_name")
        if obj is not None and obj.type == 'MESH' and temp_mat_name:
            for idx in range(len(obj.data.materials) - 1, -1, -1):
                m = obj.data.materials[idx]
                if m is not None and m.name == temp_mat_name:
                    obj.data.materials.pop(index=idx)
        if temp_mat_name:
            temp_mat = bpy.data.materials.get(temp_mat_name)
            if temp_mat is not None and temp_mat.users == 0:
                bpy.data.materials.remove(temp_mat)


def _reapply_session_materials(session):
    """Re-apply paint preview materials after a render_pre suspension."""
    image = bpy.data.images.get(session.get("image_name", ""))
    if image is None:
        return

    uv_map = session.get("uv_map", "")
    if session.get("use_temp_mat_override"):
        obj = bpy.data.objects.get(session.get("object_name", ""))
        if obj is not None and obj.type == 'MESH':
            _apply_temp_material_override(obj, image, uv_map=uv_map, session=session)
        return

    if session.get("created_temp_material"):
        obj = bpy.data.objects.get(session.get("object_name", ""))
        temp_mat_name = session.get("temp_material_name") or _TEMP_MAT_NAME
        temp_mat = bpy.data.materials.get(temp_mat_name)
        if temp_mat is None:
            temp_mat = bpy.data.materials.new(name=temp_mat_name)
            try:
                temp_mat.use_nodes = True
            except Exception:
                pass
        if obj is not None and obj.type == 'MESH':
            if temp_mat not in list(obj.data.materials):
                obj.data.materials.append(temp_mat)

    for rec in session.get("materials", []):
        mat = bpy.data.materials.get(rec.get("mat_name", ""))
        if mat is not None:
            try:
                _apply_material_preview(mat, image, uv_map=uv_map, existing_record=rec)
            except Exception as exc:
                print(f"[AranTools] Texture Paint reapply warning: {exc}")


def _swap_session_image(session, new_image, uv_map=""):
    """Fast-switch the preview texture and UV map on all preview nodes of the active session."""
    if session.get("use_temp_mat_override"):
        _build_temp_preview_material(new_image, uv_map=uv_map)
        return

    for rec in session.get("materials", []):
        mat = bpy.data.materials.get(rec.get("mat_name", ""))
        if mat is None or mat.node_tree is None:
            continue
        nt = mat.node_tree
        tex_node = nt.nodes.get(rec.get("temp_node_name", _PREVIEW_NODE_NAME))
        if tex_node is not None and tex_node.type == 'TEX_IMAGE':
            tex_node.image = new_image
            uv_node = nt.nodes.get(rec.get("temp_uv_node_name", _PREVIEW_UV_NODE_NAME))
            if uv_map:
                if uv_node is None:
                    uv_node = nt.nodes.new('ShaderNodeUVMap')
                    uv_node.name = _PREVIEW_UV_NODE_NAME
                    uv_node.label = "AranTools Paint UV"
                    uv_node.use_custom_color = True
                    uv_node.color = (0.18, 0.52, 0.88)
                    uv_node.location = (tex_node.location.x - 220.0, tex_node.location.y)
                uv_node.uv_map = uv_map
                nt.links.new(uv_node.outputs["UV"], tex_node.inputs["Vector"])
            elif uv_node is not None:
                nt.nodes.remove(uv_node)
            nt.nodes.active = tex_node


_HEAVY_MODIFIER_TYPES = {
    'SUBSURF',
    'MULTIRES',
    'SHRINKWRAP',
    'DATA_TRANSFER',
    'SOLIDIFY',
    'DISPLACE',
    'NODES',
    'REMESH',
    'DECIMATE',
    'SMOOTH',
    'CORRECTIVE_SMOOTH',
    'LAPLACIANSMOOTH',
    'SURFACE_DEFORM',
    'MESH_DEFORM',
}


def _pause_heavy_modifiers(obj, session, include_armature=False):
    """Temporarily disable viewport modifiers on `obj` during painting."""
    paused = []
    for mod in obj.modifiers:
        if not mod.show_viewport:
            continue
        if mod.type == 'ARMATURE' and not include_armature:
            continue
        mod.show_viewport = False
        paused.append(mod.name)
    session["paused_modifiers"] = paused
    return paused


def _restore_heavy_modifiers(session):
    """Restore viewport visibility of modifiers paused during painting."""
    obj = bpy.data.objects.get(session.get("object_name", ""))
    if obj is None:
        return
    for mod_name in session.get("paused_modifiers", []):
        mod = obj.modifiers.get(mod_name)
        if mod is not None:
            mod.show_viewport = True


def _reapply_heavy_modifiers_pause(session):
    obj = bpy.data.objects.get(session.get("object_name", ""))
    if obj is None:
        return
    for mod_name in session.get("paused_modifiers", []):
        mod = obj.modifiers.get(mod_name)
        if mod is not None:
            mod.show_viewport = False


def _find_view3d_area_and_region(context):
    area = getattr(context, "area", None)
    if area is None or area.type != 'VIEW_3D':
        screen = getattr(context, "screen", None)
        if screen is not None:
            area = next((a for a in screen.areas if a.type == 'VIEW_3D'), None)
    if area is None:
        return None, None, None
    space = next((s for s in area.spaces if s.type == 'VIEW_3D'), None)
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    return area, space, region


def _enter_local_view(context, obj, session):
    """Isolate `obj` in Local View without moving the camera."""
    area, space, region = _find_view3d_area_and_region(context)
    if area is None or space is None or region is None:
        return
    if space.local_view is not None:
        return
    prev_sel = [o.name for o in context.selected_objects]
    prev_mode = obj.mode
    try:
        if prev_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        context.view_layer.objects.active = obj
        with context.temp_override(area=area, region=region):
            bpy.ops.view3d.localview(frame_selected=False)
        session["entered_local_view"] = True
        session["prev_selected"] = prev_sel
    except Exception as exc:
        print(f"[AranTools] Texture Paint local view warning: {exc}")


def _exit_local_view(context, session):
    """Leave Local View if our paint session entered it."""
    if not session.get("entered_local_view"):
        return
    wm = getattr(bpy.context, "window_manager", None)
    if wm is not None:
        for win in wm.windows:
            for area in win.screen.areas:
                if area.type != 'VIEW_3D':
                    continue
                space = next((s for s in area.spaces if s.type == 'VIEW_3D'), None)
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                if space is not None and space.local_view is not None and region is not None:
                    try:
                        with context.temp_override(window=win, area=area, region=region):
                            bpy.ops.view3d.localview(frame_selected=False)
                    except Exception as exc:
                        print(f"[AranTools] Texture Paint exit local view warning: {exc}")
    session["entered_local_view"] = False


def _srgb_to_linear(arr):
    """Vectorized sRGB [0..1] -> Linear [0..1] for RGB channels."""
    return np.where(arr <= 0.04045, arr / 12.92, np.power(np.clip((arr + 0.055) / 1.055, 0.0, 1e6), 2.4))


def _build_sculpt_preview_material():
    """Clean preview material that displays the proxy's Color Attribute on Base Color."""
    mat = bpy.data.materials.get(_TEMP_MAT_NAME)
    if mat is None:
        mat = bpy.data.materials.new(name=_TEMP_MAT_NAME)
    try:
        mat.use_nodes = True
    except Exception:
        pass
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new('ShaderNodeOutputMaterial')
    out.location = (300.0, 0.0)

    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    bsdf.location = (0.0, 0.0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    attr = nt.nodes.new('ShaderNodeAttribute')
    attr.attribute_name = _SCULPT_COL_ATTR
    attr.location = (-300.0, 0.0)
    nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def _sample_image_to_proxy_color(proxy_mesh, image, uv_map=""):
    """Sample `image` pixels onto the proxy's `_SCULPT_COL_ATTR` (FLOAT_COLOR, POINT)."""
    ca = proxy_mesh.color_attributes.get(_SCULPT_COL_ATTR)
    if ca is None:
        ca = proxy_mesh.color_attributes.new(
            name=_SCULPT_COL_ATTR, type='FLOAT_COLOR', domain='POINT'
        )
    proxy_mesh.color_attributes.active_color = ca
    try:
        proxy_mesh.color_attributes.render_color_index = list(proxy_mesh.color_attributes).index(ca)
    except Exception:
        pass

    n_verts = len(proxy_mesh.vertices)
    if n_verts == 0:
        return

    cols = np.ones((n_verts, 4), dtype=np.float32)
    cols[:, :3] = 0.0

    if image is not None and image.size[0] > 0 and image.size[1] > 0:
        w, h = image.size[0], image.size[1]
        pix = np.empty(w * h * 4, dtype=np.float32)
        image.pixels.foreach_get(pix)
        pix = pix.reshape(h, w, 4)

        uv_layer = (
            proxy_mesh.uv_layers.get(uv_map)
            if uv_map and uv_map in proxy_mesh.uv_layers
            else proxy_mesh.uv_layers.active
        )
        if uv_layer is not None and len(proxy_mesh.loops) > 0:
            n_loops = len(proxy_mesh.loops)
            lv = np.empty(n_loops, dtype=np.int64)
            proxy_mesh.loops.foreach_get("vertex_index", lv)
            lu = np.empty(n_loops * 2, dtype=np.float32)
            uv_layer.data.foreach_get("uv", lu)
            lu = lu.reshape(-1, 2)

            v_uv = np.zeros((n_verts, 2), dtype=np.float32)
            v_uv[lv] = lu

            px = np.clip((v_uv[:, 0] % 1.0) * (w - 1), 0, w - 1).astype(np.int32)
            py = np.clip((v_uv[:, 1] % 1.0) * (h - 1), 0, h - 1).astype(np.int32)
            cols = pix[py, px].copy()

            if image.colorspace_settings.name == 'sRGB':
                cols[:, :3] = _srgb_to_linear(cols[:, :3])

    ca.data.foreach_set("color", np.ascontiguousarray(cols, dtype=np.float32).ravel())
    proxy_mesh.update()


def _create_sculpt_proxy(context, src_obj, image, uv_map="", subdiv_levels=2, material_name=""):
    """Build a lightweight, evaluated, subdivided proxy mesh for 120 FPS Sculpt Paint.

    If `material_name` is given (and exists on `src_obj`), faces belonging to other
    materials are stripped from the proxy so they are excluded from painting and baking.
    """
    # Remove any leftover proxy first
    old_proxy = bpy.data.objects.get(_SCULPT_PROXY_NAME)
    if old_proxy is not None:
        old_me = old_proxy.data
        bpy.data.objects.remove(old_proxy, do_unlink=True)
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)

    dg = context.evaluated_depsgraph_get()
    ev = src_obj.evaluated_get(dg)
    base_me = bpy.data.meshes.new_from_object(ev)

    # Filter out faces from other materials if a specific material is selected
    if material_name:
        keep_indices = {
            idx for idx, m in enumerate(base_me.materials)
            if m is not None and m.name == material_name
        }
        if keep_indices and len(keep_indices) < len(base_me.materials):
            bm = bmesh.new()
            bm.from_mesh(base_me)
            to_del = [f for f in bm.faces if f.material_index not in keep_indices]
            if to_del and len(to_del) < len(bm.faces):
                bmesh.ops.delete(bm, geom=to_del, context='FACES')
                loose_v = [v for v in bm.verts if not v.link_faces]
                if loose_v:
                    bmesh.ops.delete(bm, geom=loose_v, context='VERTS')
                bm.to_mesh(base_me)
                base_me.update()
            bm.free()

    proxy = bpy.data.objects.new(_SCULPT_PROXY_NAME, base_me)
    context.scene.collection.objects.link(proxy)
    proxy.matrix_world = src_obj.matrix_world.copy()
    proxy.hide_render = True  # NEVER visible in actual renders

    if subdiv_levels > 0:
        mod = proxy.modifiers.new("PaintDetail", 'SUBSURF')
        mod.subdivision_type = 'SIMPLE'
        mod.levels = subdiv_levels
        mod.render_levels = subdiv_levels
        dg.update()
        ev_p = proxy.evaluated_get(dg)
        sub_me = bpy.data.meshes.new_from_object(ev_p)
        proxy.modifiers.remove(mod)
        proxy.data = sub_me
        bpy.data.meshes.remove(base_me)

    # Clear any non-paint color attributes so Sculpt Paint always writes to _SCULPT_COL_ATTR
    me = proxy.data
    for ca in list(me.color_attributes):
        if ca.name != _SCULPT_COL_ATTR:
            me.color_attributes.remove(ca)

    _sample_image_to_proxy_color(me, image, uv_map=uv_map)

    mat = _build_sculpt_preview_material()
    me.materials.clear()
    me.materials.append(mat)
    if len(me.polygons) > 0:
        me.polygons.foreach_set("material_index", [0] * len(me.polygons))

    return proxy


def _bake_sculpt_proxy_to_image(context, proxy, image, uv_map=""):
    """Bake `proxy`'s `_SCULPT_COL_ATTR` Color Attribute directly into `image` via Cycles EMIT."""
    if proxy is None or proxy.data is None or image is None:
        return False

    scene = context.scene
    me = proxy.data

    if proxy.mode != 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass

    if uv_map and uv_map in me.uv_layers:
        me.uv_layers[uv_map].active = True
        me.uv_layers[uv_map].active_render = True
    elif me.uv_layers.active is not None:
        me.uv_layers.active.active_render = True

    # Build temporary bake material on proxy
    bake_mat = bpy.data.materials.new(name="__ARANTOOLS_SCULPT_BAKE__")
    try:
        bake_mat.use_nodes = True
    except Exception:
        pass
    nt = bake_mat.node_tree
    nt.nodes.clear()
    attr = nt.nodes.new('ShaderNodeAttribute')
    attr.attribute_name = _SCULPT_COL_ATTR
    em = nt.nodes.new('ShaderNodeEmission')
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    nt.links.new(attr.outputs["Color"], em.inputs["Color"])
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])

    target_node = nt.nodes.new('ShaderNodeTexImage')
    target_node.image = image
    target_node.select = True
    nt.nodes.active = target_node

    orig_mats = list(me.materials)
    me.materials.clear()
    me.materials.append(bake_mat)

    orig_engine = scene.render.engine
    orig_samples = scene.cycles.samples
    bake_cfg = scene.render.bake
    orig_margin = bake_cfg.margin
    orig_clear = bake_cfg.use_clear
    orig_s2a = bake_cfg.use_selected_to_active
    orig_hide_render = proxy.hide_render

    try:
        proxy.hide_render = False
        bpy.ops.object.select_all(action='DESELECT')
        proxy.select_set(True)
        context.view_layer.objects.active = proxy

        scene.render.engine = 'CYCLES'
        scene.cycles.samples = 1
        bake_cfg.margin = 4
        bake_cfg.use_clear = True
        bake_cfg.use_selected_to_active = False

        bpy.ops.object.bake(type='EMIT', save_mode='INTERNAL')
        return True
    finally:
        proxy.hide_render = orig_hide_render
        scene.render.engine = orig_engine
        scene.cycles.samples = orig_samples
        bake_cfg.margin = orig_margin
        bake_cfg.use_clear = orig_clear
        bake_cfg.use_selected_to_active = orig_s2a
        me.materials.clear()
        for m in orig_mats:
            me.materials.append(m)
        bpy.data.materials.remove(bake_mat)


def _activate_sculpt_paint_brush(context):
    """Select Blender's Sculpt Paint brush."""
    # Blender 4.3+ / 5.x brush asset API
    try:
        bpy.ops.brush.asset_activate(
            asset_library_type='ESSENTIALS',
            relative_asset_identifier=os.path.join(
                "brushes", "essentials_brushes-mesh_sculpt.blend", "Brush", "Paint"
            ),
        )
        return
    except Exception:
        pass
    try:
        bpy.ops.wm.tool_set_by_id(name="builtin_brush.paint")
        return
    except Exception:
        pass
    br = bpy.data.brushes.get("Paint")
    if br is not None:
        try:
            context.scene.tool_settings.sculpt.brush = br
        except Exception:
            pass


def _cleanup_sculpt_proxy(context, session, bake_before_delete=True, report_fn=None):
    """Bake (optional) and tear down an active Sculpt Paint proxy session."""
    proxy = bpy.data.objects.get(session.get("proxy_name", _SCULPT_PROXY_NAME))
    image = bpy.data.images.get(session.get("image_name", ""))
    uv_map = session.get("uv_map", "")

    if proxy is not None and bake_before_delete and image is not None:
        try:
            if _bake_sculpt_proxy_to_image(context, proxy, image, uv_map=uv_map):
                slot = _find_slot_for_image(context.scene.arantools_texpaint, image)
                if slot is not None:
                    slot.was_edited = True
                _mark_and_maybe_auto_export(context.scene, image, report_fn)
        except Exception as exc:
            if report_fn:
                report_fn({'WARNING'}, f"Bake from Sculpt Paint failed: {exc}")

    _exit_local_view(context, session)
    _restore_viewport_solid_texture(context, session)

    if proxy is not None:
        if proxy.mode != 'OBJECT':
            try:
                bpy.ops.object.mode_set(mode='OBJECT')
            except Exception:
                pass
        p_me = proxy.data
        bpy.data.objects.remove(proxy, do_unlink=True)
        if p_me is not None and p_me.users == 0:
            bpy.data.meshes.remove(p_me)

    temp_mat = bpy.data.materials.get(_TEMP_MAT_NAME)
    if temp_mat is not None and temp_mat.users == 0:
        bpy.data.materials.remove(temp_mat)

    src_obj = bpy.data.objects.get(session.get("object_name", ""))
    if src_obj is not None:
        try:
            src_obj.hide_set(bool(session.get("prev_obj_hide", False)))
        except Exception:
            pass
        try:
            bpy.ops.object.select_all(action='DESELECT')
            src_obj.select_set(True)
            context.view_layer.objects.active = src_obj
        except Exception:
            pass


def _set_viewport_solid_color_type(context, session, color_type):
    """If the active 3D viewport is in Solid shading, switch its color_type
    (e.g. 'TEXTURE' or 'VERTEX') and remember the previous setting."""
    space = getattr(context, "space_data", None)
    if space is None or space.type != 'VIEW_3D':
        _a, space, _r = _find_view3d_area_and_region(context)
    if space is None or space.type != 'VIEW_3D':
        return
    if space.shading.type == 'SOLID' and space.shading.color_type != color_type:
        if "prev_solid_color_type" not in session:
            session["prev_solid_color_type"] = space.shading.color_type
        space.shading.color_type = color_type


def _set_viewport_solid_texture(context, session):
    _set_viewport_solid_color_type(context, session, 'TEXTURE')


def _restore_viewport_solid_texture(context, session):
    prev_ct = session.get("prev_solid_color_type")
    if not prev_ct:
        return
    space = getattr(context, "space_data", None)
    if space is not None and space.type == 'VIEW_3D':
        try:
            space.shading.color_type = prev_ct
        except Exception:
            pass
        return
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                for sp in area.spaces:
                    if sp.type == 'VIEW_3D':
                        try:
                            sp.shading.color_type = prev_ct
                        except Exception:
                            pass
                        return


# ============================================================================
# Sculpt -> Texture Paint Brush Shortcuts Sync
# ============================================================================

_RADIAL_STR_PROPS = (
    "data_path_primary",
    "data_path_secondary",
    "use_secondary",
    "rotation_path",
    "color_path",
    "fill_color_path",
    "fill_color_override_path",
    "fill_color_override_test_path",
    "zoom_path",
    "image_id",
)

_BRUSH_ADJUST_OPS = {
    "wm.radial_control",
    "brush.scale_size",
}


def _format_kmi_shortcut(kmi):
    parts = []
    if kmi.ctrl:
        parts.append("Ctrl")
    if kmi.shift:
        parts.append("Shift")
    if kmi.alt:
        parts.append("Alt")
    if kmi.oskey:
        parts.append("Cmd")
    parts.append(kmi.type)
    return "+".join(parts)


def _clear_brush_keymaps():
    global _SYNCED_SHORTCUT_LABELS
    _SYNCED_SHORTCUT_LABELS = []
    ns = bpy.app.driver_namespace
    items = ns.pop(_KEYMAP_NS_KEY, None)
    if not items:
        return
    for km, kmi in items:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass


def _is_sculpt_brush_kmi(kmi):
    if not kmi.active or kmi.idname not in _BRUSH_ADJUST_OPS:
        return False
    if kmi.idname == "brush.scale_size":
        return True
    props = kmi.properties
    if props is None:
        return False
    dp1 = getattr(props, "data_path_primary", "") or ""
    dp2 = getattr(props, "data_path_secondary", "") or ""
    return ("sculpt" in dp1) or ("sculpt" in dp2) or ("brush" in dp1)


def _sync_sculpt_brush_keymaps():
    """Mirror the user's active Sculpt brush-adjust shortcuts (e.g. B for size,
    strength, angle, scale_size) into the Image Paint keymap."""
    global _SYNCED_SHORTCUT_LABELS
    _clear_brush_keymaps()

    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return 0

    kc_addon = wm.keyconfigs.addon
    if kc_addon is None:
        return 0

    # Read from active keyconfig (which merges user overrides over the active preset).
    km_sculpt = None
    for kc in (wm.keyconfigs.active, wm.keyconfigs.user):
        if kc is not None:
            km_sculpt = kc.keymaps.get("Sculpt")
            if km_sculpt is not None:
                break
    if km_sculpt is None:
        return 0

    km_paint = kc_addon.keymaps.new(name="Image Paint", space_type='EMPTY')
    created = []
    labels = []
    seen_sigs = set()

    for src in km_sculpt.keymap_items:
        if not _is_sculpt_brush_kmi(src):
            continue

        # Deduplicate identical key + operator bindings
        dp1_src = getattr(src.properties, "data_path_primary", "") if src.properties else ""
        sig = (
            src.idname, src.type, src.value,
            bool(src.ctrl), bool(src.shift), bool(src.alt), bool(src.oskey),
            dp1_src,
        )
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)

        kmi = km_paint.keymap_items.new(
            src.idname,
            type=src.type,
            value=src.value,
            ctrl=src.ctrl,
            shift=src.shift,
            alt=src.alt,
            oskey=src.oskey,
            key_modifier=src.key_modifier,
            repeat=src.repeat,
        )

        if src.properties is not None and kmi.properties is not None:
            if src.idname == "wm.radial_control":
                for pname in _RADIAL_STR_PROPS:
                    if hasattr(src.properties, pname) and hasattr(kmi.properties, pname):
                        val = getattr(src.properties, pname)
                        if isinstance(val, str):
                            val = val.replace("tool_settings.sculpt.", "tool_settings.image_paint.")
                            try:
                                setattr(kmi.properties, pname, val)
                            except Exception:
                                pass
                if hasattr(src.properties, "secondary_tex") and hasattr(kmi.properties, "secondary_tex"):
                    try:
                        kmi.properties.secondary_tex = src.properties.secondary_tex
                    except Exception:
                        pass
            elif src.idname == "brush.scale_size":
                if hasattr(src.properties, "scalar") and hasattr(kmi.properties, "scalar"):
                    try:
                        kmi.properties.scalar = src.properties.scalar
                    except Exception:
                        pass

        created.append((km_paint, kmi))
        lbl = _format_kmi_shortcut(src)
        if lbl not in labels:
            labels.append(lbl)

    bpy.app.driver_namespace[_KEYMAP_NS_KEY] = created
    _SYNCED_SHORTCUT_LABELS = labels
    return len(created)


def _deferred_sync_keymaps():
    try:
        _sync_sculpt_brush_keymaps()
    except Exception as exc:
        print(f"[AranTools] Texture Paint keymap sync warning: {exc}")
    return None


class ARANTOOLS_OT_texpaint_sync_keys(Operator):
    bl_idname = "arantools.texpaint_sync_keys"
    bl_label = "Sync Sculpt Brush Keys"
    bl_description = "Copy your current Sculpt mode brush shortcuts (size, strength, angle) to Texture Paint mode"

    def execute(self, context):
        n = _sync_sculpt_brush_keymaps()
        if n:
            keys = ", ".join(_SYNCED_SHORTCUT_LABELS[:6])
            self.report({'INFO'}, f"Synced {n} Sculpt brush shortcut(s) to Texture Paint ({keys}).")
        else:
            self.report({'WARNING'}, "No Sculpt brush shortcuts found to sync.")
        return {'FINISHED'}


# ============================================================================
# Render Handlers — guarantee the actual render is NEVER changed
# ============================================================================

@persistent
def _on_render_pre(scene, *_args):
    global _SUSPENDED_FOR_RENDER
    any_suspended = False
    for sc in bpy.data.scenes:
        session = _load_session(sc)
        if session is not None:
            _restore_session_materials(session, remove_temp_material=True)
            _restore_heavy_modifiers(session)
            any_suspended = True
    if any_suspended:
        _SUSPENDED_FOR_RENDER = True


@persistent
def _on_render_post_or_cancel(scene, *_args):
    global _SUSPENDED_FOR_RENDER
    if not _SUSPENDED_FOR_RENDER:
        return
    _SUSPENDED_FOR_RENDER = False
    for sc in bpy.data.scenes:
        session = _load_session(sc)
        if session is not None:
            _reapply_session_materials(session)
            _reapply_heavy_modifiers_pause(session)


def _install_render_handlers():
    ns = bpy.app.driver_namespace
    old = ns.get(_HANDLER_NS_KEY)
    if old:
        for hlist, fn in old:
            try:
                if fn in hlist:
                    hlist.remove(fn)
            except Exception:
                pass

    pairs = [
        (bpy.app.handlers.render_pre, _on_render_pre),
        (bpy.app.handlers.render_post, _on_render_post_or_cancel),
        (bpy.app.handlers.render_cancel, _on_render_post_or_cancel),
    ]
    for hlist, fn in pairs:
        if fn not in hlist:
            hlist.append(fn)
    ns[_HANDLER_NS_KEY] = pairs


def _uninstall_render_handlers():
    ns = bpy.app.driver_namespace
    old = ns.pop(_HANDLER_NS_KEY, None)
    if old:
        for hlist, fn in old:
            try:
                if fn in hlist:
                    hlist.remove(fn)
            except Exception:
                pass
    for hlist, fn in (
        (bpy.app.handlers.render_pre, _on_render_pre),
        (bpy.app.handlers.render_post, _on_render_post_or_cancel),
        (bpy.app.handlers.render_cancel, _on_render_post_or_cancel),
    ):
        try:
            if fn in hlist:
                hlist.remove(fn)
        except Exception:
            pass


# ============================================================================
# Export Helpers
# ============================================================================

def _resolve_export_folder(props):
    raw = props.export_folder.strip()
    if not raw:
        return ""
    return bpy.path.abspath(raw)


def _sanitize_filename(name):
    base = name.strip()
    lower = base.lower()
    for ext in _KNOWN_IMAGE_EXTS:
        if lower.endswith(ext):
            base = base[:-len(ext)]
            break
    base = re.sub(r'[<>:"/\\|?*]+', "_", base).strip(" .")
    return base or "Texture"


def _export_image_to_folder(img, folder, file_format, custom_name=""):
    """Save `img`'s raw pixels into `folder` without altering scene color
    management or overwriting an unrelated source file on disk."""
    os.makedirs(folder, exist_ok=True)
    ext = _FORMAT_EXT.get(file_format, ".png")
    stem = _sanitize_filename(custom_name if custom_name.strip() else img.name)
    target_path = os.path.join(folder, stem + ext)

    if img.packed_file is not None:
        w, h = img.size[0], img.size[1]
        if w <= 0 or h <= 0:
            raise RuntimeError(f"Image '{img.name}' has no pixel data.")
        tmp = bpy.data.images.new(
            name="__arantools_export_tmp__",
            width=w,
            height=h,
            alpha=img.use_alpha if hasattr(img, "use_alpha") else (img.channels == 4),
            float_buffer=img.is_float,
        )
        try:
            try:
                tmp.colorspace_settings.name = img.colorspace_settings.name
            except Exception:
                pass
            buf = [0.0] * (w * h * 4)
            img.pixels.foreach_get(buf)
            tmp.pixels.foreach_set(buf)
            tmp.filepath_raw = target_path
            tmp.file_format = file_format
            tmp.save()
        finally:
            bpy.data.images.remove(tmp)
        return target_path

    old_fp = img.filepath_raw
    old_fmt = img.file_format
    had_other_fp = bool(old_fp) and (
        os.path.normcase(bpy.path.abspath(old_fp)) != os.path.normcase(target_path)
    )

    try:
        img.filepath_raw = target_path
        img.file_format = file_format
        img.save()
    finally:
        if had_other_fp:
            img.filepath_raw = old_fp
            img.file_format = old_fmt

    return target_path


def _find_slot_for_image(props, image):
    if image is None:
        return None
    for slot in props.textures:
        if slot.image == image:
            return slot
    return None


def _mark_and_maybe_auto_export(scene, image, report_fn=None):
    """If `image` was painted (is_dirty), mark its slot as edited and, if
    auto_export + export_folder are configured, save it to the export folder."""
    if image is None:
        return False
    props = scene.arantools_texpaint
    slot = _find_slot_for_image(props, image)

    dirty = bool(image.is_dirty)
    if dirty and slot is not None:
        slot.was_edited = True

    if not dirty:
        return False

    if not props.auto_export:
        return False

    folder = _resolve_export_folder(props)
    if not folder:
        return False

    custom_name = slot.export_name if slot is not None else ""
    try:
        out_path = _export_image_to_folder(image, folder, props.export_format, custom_name)
        if report_fn:
            report_fn({'INFO'}, f"Exported '{image.name}' -> {out_path}")
        return True
    except Exception as exc:
        if report_fn:
            report_fn({'WARNING'}, f"Could not export '{image.name}': {exc}")
        return False


# ============================================================================
# Operators — Texture List Management
# ============================================================================

class ARANTOOLS_OT_texpaint_new_image(Operator):
    bl_idname = "arantools.texpaint_new_image"
    bl_label = "New Paint Texture"
    bl_description = "Create a new blank image and add it to the Texture Paint list"
    bl_options = {'REGISTER', 'UNDO'}

    name: StringProperty(name="Name", default="Paint_Texture")
    resolution: EnumProperty(
        name="Resolution",
        items=[
            ('512', "512 x 512", ""),
            ('1024', "1024 x 1024", ""),
            ('2048', "2048 x 2048", ""),
            ('4096', "4096 x 4096", ""),
            ('CUSTOM', "Custom", ""),
        ],
        default='2048',
    )
    width: IntProperty(name="Width", default=2048, min=16, max=16384)
    height: IntProperty(name="Height", default=2048, min=16, max=16384)
    color: FloatVectorProperty(
        name="Fill Color",
        subtype='COLOR',
        size=4,
        min=0.0, max=1.0,
        default=(0.0, 0.0, 0.0, 1.0),
    )
    color_space: EnumProperty(
        name="Color Space",
        items=[
            ('sRGB', "sRGB (Color)", "Standard sRGB color texture"),
            ('Non-Color', "Non-Color (Mask / Data)", "Linear data / mask / roughness texture"),
        ],
        default='sRGB',
    )
    use_alpha: BoolProperty(name="Alpha", default=True)
    enter_immediately: BoolProperty(
        name="Start Painting Immediately",
        default=True,
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "name")
        layout.prop(self, "resolution")
        if self.resolution == 'CUSTOM':
            row = layout.row(align=True)
            row.prop(self, "width")
            row.prop(self, "height")
        layout.prop(self, "color")
        layout.prop(self, "color_space")
        layout.prop(self, "use_alpha")
        layout.prop(self, "enter_immediately")

    def execute(self, context):
        if self.resolution == 'CUSTOM':
            w, h = self.width, self.height
        else:
            w = h = int(self.resolution)

        img = bpy.data.images.new(
            name=self.name.strip() or "Paint_Texture",
            width=w,
            height=h,
            alpha=self.use_alpha,
        )
        img.generated_color = tuple(self.color)
        try:
            img.colorspace_settings.name = self.color_space
        except Exception:
            pass

        props = context.scene.arantools_texpaint
        slot = props.textures.add()
        slot.image = img
        slot.was_edited = False
        obj = context.active_object
        if obj is not None and obj.type == 'MESH':
            slot.target_object = obj
            if obj.data.uv_layers.active is not None:
                slot.uv_map = obj.data.uv_layers.active.name
            if len(obj.data.materials) > 1 and obj.active_material is not None:
                slot.material_name = obj.active_material.name
        new_idx = len(props.textures) - 1
        props.active_index = new_idx

        if self.enter_immediately:
            if obj is not None and obj.type == 'MESH':
                bpy.ops.arantools.texpaint_enter(index=new_idx)

        self.report({'INFO'}, f"Created texture '{img.name}' ({w}x{h}).")
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_add_slot(Operator):
    bl_idname = "arantools.texpaint_add_slot"
    bl_label = "Add Texture Slot"
    bl_description = "Add an empty slot to pick an existing image from the file"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_texpaint
        slot = props.textures.add()
        obj = context.active_object
        if obj is not None and obj.type == 'MESH':
            slot.target_object = obj
            if obj.data.uv_layers.active is not None:
                slot.uv_map = obj.data.uv_layers.active.name
            if len(obj.data.materials) > 1 and obj.active_material is not None:
                slot.material_name = obj.active_material.name
        props.active_index = len(props.textures) - 1
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_remove_slot(Operator):
    bl_idname = "arantools.texpaint_remove_slot"
    bl_label = "Remove Texture Slot"
    bl_description = "Remove this texture from the paint list (keeps the image in Blender)"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_texpaint
        if not (0 <= self.index < len(props.textures)):
            return {'CANCELLED'}

        slot = props.textures[self.index]
        active_img_name = get_active_paint_image_name(context.scene)
        if slot.image is not None and slot.image.name == active_img_name:
            bpy.ops.arantools.texpaint_exit()

        props.textures.remove(self.index)
        props.active_index = min(props.active_index, max(0, len(props.textures) - 1))
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_scan_material(Operator):
    bl_idname = "arantools.texpaint_scan_material"
    bl_label = "Scan Material Textures"
    bl_description = "Add all Image Texture nodes from the active mesh's material(s) to the paint list"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH'

    def execute(self, context):
        obj = context.active_object
        props = context.scene.arantools_texpaint
        existing = {
            s.image for s in props.textures
            if s.image is not None and (s.target_object == obj or s.target_object is None)
        }
        default_uv = obj.data.uv_layers.active.name if obj.data.uv_layers.active else ""

        added = 0
        for mat in obj.data.materials:
            if mat is None or mat.node_tree is None:
                continue
            for node in mat.node_tree.nodes:
                if node.type != 'TEX_IMAGE':
                    continue
                if node.name == _PREVIEW_NODE_NAME:
                    continue
                img = node.image
                if img is None or img in existing:
                    continue
                # Detect UV Map node connected to this image texture if present.
                detected_uv = default_uv
                vec_in = node.inputs.get("Vector")
                if vec_in and vec_in.is_linked:
                    src_node = vec_in.links[0].from_node
                    if src_node.type == 'UVMAP' and src_node.uv_map:
                        detected_uv = src_node.uv_map
                slot = props.textures.add()
                slot.image = img
                slot.target_object = obj
                slot.uv_map = detected_uv
                if len(obj.data.materials) > 1:
                    slot.material_name = mat.name
                existing.add(img)
                added += 1

        if added:
            self.report({'INFO'}, f"Added {added} texture(s) from '{obj.name}' materials.")
        else:
            self.report({'INFO'}, "No new material textures found.")
        return {'FINISHED'}


# ============================================================================
# Operators — Enter / Switch / Exit Paint Mode
# ============================================================================

class ARANTOOLS_OT_texpaint_enter(Operator):
    bl_idname = "arantools.texpaint_enter"
    bl_label = "Paint Texture"
    bl_description = (
        "Enter Texture Paint mode on this texture and temporarily assign it to "
        "Base Color for the duration of editing (does not affect renders)"
    )
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty(default=-1)

    def execute(self, context):
        scene = context.scene
        props = scene.arantools_texpaint
        if not (0 <= self.index < len(props.textures)):
            self.report({'ERROR'}, "Invalid texture slot.")
            return {'CANCELLED'}

        slot = props.textures[self.index]
        image = slot.image
        if image is None:
            self.report({'ERROR'}, "Pick or create an image for this slot first.")
            return {'CANCELLED'}

        obj = slot.target_object if (slot.target_object is not None and slot.target_object.type == 'MESH') else context.active_object
        existing_session = _load_session(scene)

        if (obj is None or obj.type != 'MESH') and existing_session is not None:
            prev_obj = bpy.data.objects.get(existing_session.get("object_name", ""))
            if prev_obj is not None and prev_obj.type == 'MESH':
                obj = prev_obj

        if obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a mesh object to paint on.")
            return {'CANCELLED'}

        # Remember object & UV map on this slot
        if slot.target_object is None:
            slot.target_object = obj
        if not slot.uv_map and obj.data.uv_layers.active is not None:
            slot.uv_map = obj.data.uv_layers.active.name
        uv_map = slot.uv_map if (slot.uv_map and slot.uv_map in obj.data.uv_layers) else ""
        mat_filter = slot.material_name.strip() if slot.material_name else ""

        if context.view_layer.objects.active != obj:
            context.view_layer.objects.active = obj

        props.active_index = self.index

        # ── SCULPT PAINT ENGINE (120 FPS PBVH Paint Proxy) ────────────────
        if props.paint_engine == 'SCULPT':
            # Case 1: Already sculpt-painting on the SAME object & SAME material filter — fast swap!
            if (
                existing_session is not None
                and existing_session.get("engine") == "SCULPT"
                and existing_session.get("object_name") == obj.name
                and existing_session.get("material_name", "") == mat_filter
            ):
                proxy = bpy.data.objects.get(existing_session.get("proxy_name", _SCULPT_PROXY_NAME))
                if proxy is not None:
                    prev_img = bpy.data.images.get(existing_session.get("image_name", ""))
                    prev_uv = existing_session.get("uv_map", "")
                    if prev_img is not None and prev_img != image:
                        if _bake_sculpt_proxy_to_image(context, proxy, prev_img, uv_map=prev_uv):
                            pslot = _find_slot_for_image(props, prev_img)
                            if pslot is not None:
                                pslot.was_edited = True
                            _mark_and_maybe_auto_export(scene, prev_img, self.report)

                    _sample_image_to_proxy_color(proxy.data, image, uv_map=uv_map)
                    existing_session["image_name"] = image.name
                    existing_session["uv_map"] = uv_map
                    _save_session(scene, existing_session)

                    bpy.ops.object.select_all(action='DESELECT')
                    proxy.select_set(True)
                    context.view_layer.objects.active = proxy
                    if proxy.mode != 'SCULPT':
                        try:
                            bpy.ops.object.mode_set(mode='SCULPT')
                        except Exception:
                            pass
                    _activate_sculpt_paint_brush(context)
                    self.report({'INFO'}, f"Sculpt-painting '{image.name}' on '{obj.name}'.")
                    return {'FINISHED'}

            # Tear down any previous session (Texture or Sculpt on another object)
            if existing_session is not None:
                if existing_session.get("engine") == "SCULPT":
                    _cleanup_sculpt_proxy(context, existing_session, bake_before_delete=True, report_fn=self.report)
                else:
                    prev_img = bpy.data.images.get(existing_session.get("image_name", ""))
                    if prev_img is not None:
                        _mark_and_maybe_auto_export(scene, prev_img, self.report)
                    _restore_session_materials(existing_session, remove_temp_material=True)
                    _restore_heavy_modifiers(existing_session)
                    _restore_viewport_solid_texture(context, existing_session)
                    _exit_local_view(context, existing_session)
                _save_session(scene, None)

            prev_mode = obj.mode
            if prev_mode != 'OBJECT':
                try:
                    bpy.ops.object.mode_set(mode='OBJECT')
                except Exception:
                    pass

            proxy = _create_sculpt_proxy(
                context, obj, image, uv_map=uv_map, subdiv_levels=props.sculpt_subdiv,
                material_name=mat_filter,
            )
            session = {
                "active": True,
                "engine": "SCULPT",
                "object_name": obj.name,
                "proxy_name": proxy.name,
                "image_name": image.name,
                "uv_map": uv_map,
                "material_name": mat_filter,
                "prev_mode": prev_mode if prev_mode not in ('TEXTURE_PAINT', 'SCULPT') else 'OBJECT',
                "prev_obj_hide": bool(obj.hide_get()),
            }

            obj.hide_set(True)
            _set_viewport_solid_color_type(context, session, 'VERTEX')
            if props.isolate_object:
                _enter_local_view(context, proxy, session)
            _save_session(scene, session)

            bpy.ops.object.select_all(action='DESELECT')
            proxy.select_set(True)
            context.view_layer.objects.active = proxy
            try:
                bpy.ops.object.mode_set(mode='SCULPT')
            except Exception as exc:
                self.report({'WARNING'}, f"Could not enter Sculpt Mode: {exc}")
            _activate_sculpt_paint_brush(context)

            self.report(
                {'INFO'},
                f"Sculpt-painting '{image.name}' ({len(proxy.data.vertices):,} verts). "
                "Click Exit Paint Mode to bake into texture.",
            )
            return {'FINISHED'}

        # ── TEXTURE PAINT ENGINE (Legacy) ─────────────────────────────────
        # If switching from Sculpt Paint session, bake & clean it up first.
        if existing_session is not None and existing_session.get("engine") == "SCULPT":
            _cleanup_sculpt_proxy(context, existing_session, bake_before_delete=True, report_fn=self.report)
            _save_session(scene, None)
            existing_session = None

        # Case 1: Already painting on the SAME object — fast-swap texture & UV map!
        if existing_session is not None and existing_session.get("object_name") == obj.name:
            prev_img = bpy.data.images.get(existing_session.get("image_name", ""))
            if prev_img is not None and prev_img != image:
                _mark_and_maybe_auto_export(scene, prev_img, self.report)

            if uv_map:
                obj.data.uv_layers.active = obj.data.uv_layers[uv_map]
            _swap_session_image(existing_session, image, uv_map=uv_map)
            existing_session["image_name"] = image.name
            existing_session["uv_map"] = uv_map
            _save_session(scene, existing_session)

            ip = scene.tool_settings.image_paint
            ip.mode = 'IMAGE'
            ip.canvas = image

            if obj.mode != 'TEXTURE_PAINT':
                try:
                    bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
                except Exception as exc:
                    self.report({'WARNING'}, f"Could not enter Texture Paint mode: {exc}")

            self.report({'INFO'}, f"Now painting '{image.name}' on '{obj.name}'.")
            return {'FINISHED'}

        # Case 2: Already painting on a DIFFERENT object — cleanly exit first.
        if existing_session is not None:
            prev_img = bpy.data.images.get(existing_session.get("image_name", ""))
            if prev_img is not None:
                _mark_and_maybe_auto_export(scene, prev_img, self.report)
            _restore_session_materials(existing_session, remove_temp_material=True)
            _restore_heavy_modifiers(existing_session)
            _restore_viewport_solid_texture(context, existing_session)
            if "prev_seam_bleed" in existing_session:
                try:
                    scene.tool_settings.image_paint.seam_bleed = existing_session["prev_seam_bleed"]
                except Exception:
                    pass
            prev_uv_obj = bpy.data.objects.get(existing_session.get("object_name", ""))
            prev_uv_name = existing_session.get("prev_active_uv", "")
            if prev_uv_obj is not None and prev_uv_obj.type == 'MESH' and prev_uv_name in prev_uv_obj.data.uv_layers:
                prev_uv_obj.data.uv_layers.active = prev_uv_obj.data.uv_layers[prev_uv_name]
            _exit_local_view(context, existing_session)
            _save_session(scene, None)

        # Start fresh paint session on `obj`
        ip = scene.tool_settings.image_paint
        prev_mode = obj.mode
        prev_active_uv = obj.data.uv_layers.active.name if obj.data.uv_layers.active else ""
        session = {
            "active": True,
            "object_name": obj.name,
            "image_name": image.name,
            "uv_map": uv_map,
            "prev_active_uv": prev_active_uv,
            "prev_mode": prev_mode if prev_mode != 'TEXTURE_PAINT' else 'OBJECT',
            "prev_paint_mode": ip.mode,
            "prev_canvas": ip.canvas.name if ip.canvas else None,
            "created_temp_material": False,
            "temp_material_name": None,
            "materials": [],
        }

        if uv_map:
            obj.data.uv_layers.active = obj.data.uv_layers[uv_map]

        if props.fast_paint:
            # Use a dedicated isolated temp material on `obj` so shared materials
            # (like Body used by 20+ hair/feather objects) are NEVER touched.
            _apply_temp_material_override(obj, image, uv_map=uv_map, session=session)
        else:
            used_indices = {p.material_index for p in obj.data.polygons} if obj.data.polygons else set()
            unique_mats = []
            seen_names = set()
            for idx, m in enumerate(obj.data.materials):
                if used_indices and idx not in used_indices:
                    continue
                if m is not None and m.name not in seen_names:
                    unique_mats.append(m)
                    seen_names.add(m.name)

            if not unique_mats:
                temp_mat = bpy.data.materials.new(name=_TEMP_MAT_NAME)
                try:
                    temp_mat.use_nodes = True
                except Exception:
                    pass
                obj.data.materials.append(temp_mat)
                unique_mats.append(temp_mat)
                session["created_temp_material"] = True
                session["temp_material_name"] = temp_mat.name

            for mat in unique_mats:
                rec = _apply_material_preview(
                    mat, image, uv_map=uv_map, bypass_shader=False
                )
                if rec is not None:
                    session["materials"].append(rec)

        _set_viewport_solid_texture(context, session)
        paused_mods = []
        if props.fast_paint:
            paused_mods = _pause_heavy_modifiers(
                obj, session, include_armature=props.pause_armature
            )
            if hasattr(ip, "seam_bleed"):
                session["prev_seam_bleed"] = int(ip.seam_bleed)
                ip.seam_bleed = 0
        if props.isolate_object:
            _enter_local_view(context, obj, session)
        _save_session(scene, session)

        ip.mode = 'IMAGE'
        ip.canvas = image

        if obj.mode != 'TEXTURE_PAINT':
            try:
                bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
            except Exception as exc:
                self.report({'WARNING'}, f"Preview active, but mode switch failed: {exc}")

        extra = f" (paused {len(paused_mods)} modifier(s), bleed=0)" if paused_mods else ""
        self.report({'INFO'}, f"Painting '{image.name}' on '{obj.name}'{extra}.")
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_exit(Operator):
    bl_idname = "arantools.texpaint_exit"
    bl_label = "Exit Paint Mode"
    bl_description = (
        "Restore original material Base Color, exit Texture Paint mode, and "
        "auto-export if enabled"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = context.scene
        session = _load_session(scene)

        if session is None:
            obj = context.active_object
            if obj is not None and obj.mode in ('TEXTURE_PAINT', 'SCULPT'):
                try:
                    bpy.ops.object.mode_set(mode='OBJECT')
                except Exception:
                    pass
            return {'FINISHED'}

        if session.get("engine") == "SCULPT":
            _cleanup_sculpt_proxy(context, session, bake_before_delete=True, report_fn=self.report)
            _save_session(scene, None)
            self.report({'INFO'}, "Baked Sculpt Paint to texture and restored mesh.")
            return {'FINISHED'}

        img = bpy.data.images.get(session.get("image_name", ""))
        if img is not None:
            _mark_and_maybe_auto_export(scene, img, self.report)

        _restore_session_materials(session, remove_temp_material=True)
        _restore_heavy_modifiers(session)
        _restore_viewport_solid_texture(context, session)

        # Restore previously active UV map on the painted mesh
        prev_uv_obj = bpy.data.objects.get(session.get("object_name", ""))
        prev_uv_name = session.get("prev_active_uv", "")
        if prev_uv_obj is not None and prev_uv_obj.type == 'MESH' and prev_uv_name in prev_uv_obj.data.uv_layers:
            prev_uv_obj.data.uv_layers.active = prev_uv_obj.data.uv_layers[prev_uv_name]

        ip = scene.tool_settings.image_paint
        if "prev_seam_bleed" in session and hasattr(ip, "seam_bleed"):
            try:
                ip.seam_bleed = int(session["prev_seam_bleed"])
            except Exception:
                pass
        prev_pm = session.get("prev_paint_mode")
        if prev_pm:
            try:
                ip.mode = prev_pm
            except Exception:
                pass
        prev_canvas_name = session.get("prev_canvas")
        if prev_canvas_name:
            prev_c = bpy.data.images.get(prev_canvas_name)
            if prev_c is not None:
                try:
                    ip.canvas = prev_c
                except Exception:
                    pass

        target_mode = session.get("prev_mode", "OBJECT")
        obj = context.active_object
        if obj is None:
            obj = bpy.data.objects.get(session.get("object_name", ""))
        if obj is not None and obj.mode == 'TEXTURE_PAINT':
            try:
                bpy.ops.object.mode_set(mode=target_mode)
            except Exception:
                try:
                    bpy.ops.object.mode_set(mode='OBJECT')
                except Exception:
                    pass

        _exit_local_view(context, session)
        _save_session(scene, None)
        self.report({'INFO'}, "Exited Texture Paint and restored materials.")
        return {'FINISHED'}


# ============================================================================
# Operators — Exporting Textures
# ============================================================================

class ARANTOOLS_OT_texpaint_collapse_all(Operator):
    bl_idname = "arantools.texpaint_collapse_all"
    bl_label = "Expand / Collapse All Textures"
    bl_description = "Expand or collapse all texture items in the list"

    expand: BoolProperty(default=False)

    def execute(self, context):
        props = context.scene.arantools_texpaint
        for slot in props.textures:
            slot.expanded = self.expand
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_export_one(Operator):
    bl_idname = "arantools.texpaint_export_one"
    bl_label = "Export Texture"
    bl_description = "Export this texture to the Export Folder"

    index: IntProperty(default=-1)

    def execute(self, context):
        props = context.scene.arantools_texpaint
        folder = _resolve_export_folder(props)
        if not folder:
            self.report({'ERROR'}, "Set an Export Folder first.")
            return {'CANCELLED'}
        if not (0 <= self.index < len(props.textures)):
            return {'CANCELLED'}

        slot = props.textures[self.index]
        if slot.image is None:
            self.report({'ERROR'}, "Slot has no image.")
            return {'CANCELLED'}

        if slot.image.is_dirty:
            slot.was_edited = True

        try:
            out_path = _export_image_to_folder(
                slot.image, folder, props.export_format, slot.export_name
            )
        except Exception as exc:
            self.report({'ERROR'}, f"Export failed: {exc}")
            return {'CANCELLED'}

        self.report({'INFO'}, f"Exported '{slot.image.name}' -> {out_path}")
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_export_edited(Operator):
    bl_idname = "arantools.texpaint_export_edited"
    bl_label = "Export Edited Textures"
    bl_description = "Export all edited textures in the list to the Export Folder"

    def execute(self, context):
        props = context.scene.arantools_texpaint
        folder = _resolve_export_folder(props)
        if not folder:
            self.report({'ERROR'}, "Set an Export Folder first.")
            return {'CANCELLED'}

        exported = 0
        errors = []
        for slot in props.textures:
            img = slot.image
            if img is None:
                continue
            if img.is_dirty:
                slot.was_edited = True
            if not slot.was_edited:
                continue
            try:
                _export_image_to_folder(img, folder, props.export_format, slot.export_name)
                exported += 1
            except Exception as exc:
                errors.append(f"{img.name}: {exc}")

        if errors:
            self.report({'WARNING'}, f"Exported {exported}, {len(errors)} failed: {errors[0]}")
        elif exported == 0:
            self.report({'INFO'}, "No edited textures to export.")
        else:
            self.report({'INFO'}, f"Exported {exported} edited texture(s) to {folder}")
        return {'FINISHED'}


class ARANTOOLS_OT_texpaint_export_all(Operator):
    bl_idname = "arantools.texpaint_export_all"
    bl_label = "Export All Textures"
    bl_description = "Export every texture in the list to the Export Folder"

    def execute(self, context):
        props = context.scene.arantools_texpaint
        folder = _resolve_export_folder(props)
        if not folder:
            self.report({'ERROR'}, "Set an Export Folder first.")
            return {'CANCELLED'}

        exported = 0
        errors = []
        for slot in props.textures:
            img = slot.image
            if img is None:
                continue
            if img.is_dirty:
                slot.was_edited = True
            try:
                _export_image_to_folder(img, folder, props.export_format, slot.export_name)
                exported += 1
            except Exception as exc:
                errors.append(f"{img.name}: {exc}")

        if errors:
            self.report({'WARNING'}, f"Exported {exported}, {len(errors)} failed: {errors[0]}")
        elif exported == 0:
            self.report({'INFO'}, "No textures in list to export.")
        else:
            self.report({'INFO'}, f"Exported {exported} texture(s) to {folder}")
        return {'FINISHED'}


# ============================================================================
# N-Panel UI
# ============================================================================

def draw_texpaint_ui(layout, context):
    scene = context.scene
    props = scene.arantools_texpaint
    session = _load_session(scene)
    active_img_name = session.get("image_name", "") if session else ""
    active_obj_name = session.get("object_name", "") if session else ""

    # ── Active Paint Session Banner ───────────────────────────────────────
    if session is not None:
        banner = layout.box()
        bcol = banner.column(align=True)
        is_sculpt_eng = (session.get("engine") == "SCULPT")
        bcol.label(text=f"Painting: {active_img_name}", icon='SCULPTMODE_HLT' if is_sculpt_eng else 'TPAINT_HLT')
        if active_obj_name:
            if is_sculpt_eng:
                proxy = bpy.data.objects.get(session.get("proxy_name", _SCULPT_PROXY_NAME))
                v_cnt = f" ({len(proxy.data.vertices):,} verts)" if proxy and proxy.data else ""
                bcol.label(text=f"Mesh: {active_obj_name} — Sculpt Proxy{v_cnt}", icon='MESH_DATA')
            else:
                bcol.label(text=f"Mesh: {active_obj_name}  (Base Color preview)", icon='MESH_DATA')
                pobj = bpy.data.objects.get(active_obj_name)
                if pobj is not None and pobj.type == 'MESH':
                    active_mods = [m.type for m in pobj.modifiers if m.show_viewport]
                    mod_txt = ", ".join(active_mods[:3]) if active_mods else "none"
                    bcol.label(
                        text=f"{len(pobj.data.polygons):,} faces · mods: {mod_txt}",
                        icon='INFO',
                    )
        exit_row = bcol.row()
        exit_row.scale_y = 1.4
        exit_row.operator(
            "arantools.texpaint_exit",
            text="Bake & Exit Paint" if is_sculpt_eng else "Exit Paint Mode",
            icon='CHECKMARK',
        )
        bcol.label(text="Actual renders stay unaffected.", icon='RESTRICT_RENDER_OFF')

    # ── Texture List Controls ─────────────────────────────────────────────
    ctrl = layout.row(align=True)
    ctrl.operator("arantools.texpaint_new_image", text="New", icon='ADD')
    ctrl.operator("arantools.texpaint_add_slot", text="Existing", icon='IMAGE_DATA')
    ctrl.operator("arantools.texpaint_scan_material", text="From Mat", icon='MATERIAL')
    layout.prop(props, "paint_engine", expand=True)
    if props.paint_engine == 'SCULPT':
        layout.prop(props, "sculpt_subdiv")
        layout.prop(props, "isolate_object")
    else:
        layout.prop(props, "isolate_object")
        layout.prop(props, "fast_paint")
        if props.fast_paint:
            layout.prop(props, "pause_armature")

    # ── Texture Slots (filtered to the currently selected mesh object) ────
    active_obj = context.active_object
    # If currently painting on our Sculpt proxy, filter slots by the source mesh!
    if (
        session is not None
        and session.get("engine") == "SCULPT"
        and active_obj is not None
        and active_obj.name == session.get("proxy_name")
    ):
        active_obj = bpy.data.objects.get(session.get("object_name", "")) or active_obj
    has_mesh = active_obj is not None and active_obj.type == 'MESH'

    if not has_mesh:
        empty_box = layout.box()
        empty_box.label(text="Select a mesh object to view / paint its textures.", icon='INFO')
    else:
        visible_slots = [
            (i, slot)
            for i, slot in enumerate(props.textures)
            if slot.target_object == active_obj or slot.target_object is None
        ]
        if not visible_slots:
            empty_box = layout.box()
            ecol = empty_box.column(align=True)
            ecol.label(text=f"No textures for '{active_obj.name}' yet.", icon='INFO')
            ecol.label(text="Click New, Existing, or From Mat above.")
        else:
            list_box = layout.box()
            lcol = list_box.column(align=True)
            if len(visible_slots) > 1:
                hdr = lcol.row(align=True)
                hdr.label(text=f"Textures ({len(visible_slots)})", icon='IMAGE_DATA')
                any_open = any(s.expanded for _, s in visible_slots)
                cop = hdr.operator(
                    "arantools.texpaint_collapse_all",
                    text="",
                    icon='TRIA_UP' if any_open else 'TRIA_DOWN',
                    emboss=False,
                )
                cop.expand = not any_open

            for i, slot in visible_slots:
                img = slot.image
                is_painting_this = (
                    session is not None
                    and img is not None
                    and img.name == active_img_name
                    and active_obj_name == active_obj.name
                )
                is_dirty = bool(img.is_dirty) if img is not None else False
                is_edited = slot.was_edited or is_dirty

                row = lcol.row(align=True)
                row.prop(
                    slot,
                    "expanded",
                    text="",
                    icon='TRIA_DOWN' if slot.expanded else 'TRIA_RIGHT',
                    emboss=False,
                )

                if is_painting_this:
                    btn = row.row(align=True)
                    btn.operator(
                        "arantools.texpaint_exit",
                        text="Exit",
                        icon='CHECKMARK',
                        depress=True,
                    )
                else:
                    btn = row.row(align=True)
                    btn.enabled = img is not None
                    op = btn.operator("arantools.texpaint_enter", text="Paint", icon='BRUSH_DATA')
                    op.index = i

                row.prop(slot, "image", text="")

                if img is not None and _resolve_export_folder(props):
                    eop = row.operator("arantools.texpaint_export_one", text="", icon='EXPORT')
                    eop.index = i

                rop = row.operator("arantools.texpaint_remove_slot", text="", icon='X', emboss=False)
                rop.index = i

                if slot.expanded:
                    dbox = lcol.box()
                    dcol = dbox.column(align=True)
                    if active_obj.data.uv_layers:
                        dcol.prop_search(slot, "uv_map", active_obj.data, "uv_layers", text="UV")
                    if len(active_obj.data.materials) > 1:
                        dcol.prop_search(slot, "material_name", active_obj.data, "materials", text="Mat")
                    if img is not None:
                        w, h = img.size[0], img.size[1]
                        cs = img.colorspace_settings.name
                        status = "Unsaved*" if is_dirty else ("Edited" if is_edited else "Clean")
                        dcol.label(
                            text=f"{w}x{h}  ·  {cs}  ·  {status}",
                            icon='RECORD_ON' if is_dirty else ('CHECKMARK' if is_edited else 'IMAGE_DATA'),
                        )

    # ── Export Folder Section ─────────────────────────────────────────────
    layout.separator(factor=0.5)
    ebox = layout.box()
    ecol = ebox.column(align=True)
    ecol.label(text="Export Edited Textures", icon='FILE_FOLDER')
    ecol.prop(props, "export_folder", text="Folder")
    ecol.prop(props, "export_format", text="Format")
    ecol.prop(props, "auto_export")

    edited_count = sum(
        1 for s in props.textures
        if s.image is not None and (s.was_edited or s.image.is_dirty)
    )
    has_folder = bool(_resolve_export_folder(props))

    erow = ecol.row(align=True)
    erow.enabled = has_folder and bool(props.textures)
    erow.scale_y = 1.2
    erow.operator(
        "arantools.texpaint_export_edited",
        text=f"Export Edited ({edited_count})",
        icon='EXPORT',
    )
    erow.operator("arantools.texpaint_export_all", text="All", icon='FILE_TICK')

    if not has_folder:
        ecol.label(text="Pick an Export Folder to save edited textures.", icon='INFO')

    # ── Sculpt Brush Shortcuts Sync ───────────────────────────────────────
    layout.separator(factor=0.3)
    krow = layout.row(align=True)
    krow.operator("arantools.texpaint_sync_keys", text="Sync Sculpt Brush Keys", icon='KEYINGSET')
    if _SYNCED_SHORTCUT_LABELS:
        khint = layout.row()
        khint.enabled = False
        keys_txt = ", ".join(_SYNCED_SHORTCUT_LABELS[:5])
        if len(_SYNCED_SHORTCUT_LABELS) > 5:
            keys_txt += " …"
        khint.label(text=f"Active: {keys_txt}", icon='CHECKMARK')


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_PG_TexPaintSlot,
    ARANTOOLS_PG_TexPaintSettings,
    ARANTOOLS_OT_texpaint_sync_keys,
    ARANTOOLS_OT_texpaint_new_image,
    ARANTOOLS_OT_texpaint_add_slot,
    ARANTOOLS_OT_texpaint_remove_slot,
    ARANTOOLS_OT_texpaint_scan_material,
    ARANTOOLS_OT_texpaint_enter,
    ARANTOOLS_OT_texpaint_exit,
    ARANTOOLS_OT_texpaint_collapse_all,
    ARANTOOLS_OT_texpaint_export_one,
    ARANTOOLS_OT_texpaint_export_edited,
    ARANTOOLS_OT_texpaint_export_all,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_texpaint = PointerProperty(
        type=ARANTOOLS_PG_TexPaintSettings
    )
    _install_render_handlers()
    bpy.app.timers.register(_deferred_sync_keymaps, first_interval=0.5)


def unregister():
    _clear_brush_keymaps()
    _uninstall_render_handlers()
    if hasattr(bpy.types.Scene, "arantools_texpaint"):
        try:
            del bpy.types.Scene.arantools_texpaint
        except Exception:
            pass
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
