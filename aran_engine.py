"""Aran Engine link.

Marks on objects and collections decide how a .blend arrives in Aran Engine, and one button
sends the open scene to the running editor as Static Meshes plus a level that lays them out
exactly as here. The marks are ordinary properties saved in the .blend, so importing the file
by hand in the engine follows them too.

Objects      Export Mode   Auto       the object and every Auto mesh parented under it become
                                      one Static Mesh (default)
                           None       not exported
                           Self only  this object alone is one Static Mesh
             Exclude       skipped even inside an Auto parent (boolean cutters, helpers)
Collections  Export        Auto       decided by the objects inside (default)
                           As asset   also sends one mesh of everything inside, collapsed
                           Ignore     the collection and everything inside is left out
                           Landscape  everything inside becomes one voxel landscape (not
                                      Static Meshes), voxelized from the meshes at Voxel Size

The enum numbers are read by the engine (src/assets/blend/blendScene.ts): do not renumber.

Sending writes a copy of the file to the temp folder with modifiers applied (so booleans,
bevels, geometry nodes arrive as you see them), then asks the editor on 127.0.0.1 to bring it
in. The file itself is not saved or changed.
"""

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

import bpy

PORT = int(os.environ.get("ARAN_ENGINE_PORT", "5173"))

OBJECT_MODES = [
    ('NONE', "None", "Not exported", 1),
    ('AUTO', "Auto", "This object and all Auto meshes parented under it become one Static Mesh", 0),
    ('SELF', "Self only", "This object alone becomes one Static Mesh, without its children", 2),
    ('ASSET', "Asset only",
     "Like Auto (this object and the Auto meshes parented under it become one Static Mesh), "
     "but it is not placed in the level: the mesh only arrives in the Content Browser", 3),
]
COLLECTION_MODES = [
    ('AUTO', "Auto", "Decided by the objects inside", 0),
    ('ASSET', "As asset", "Also sends one Static Mesh of everything inside, collapsed", 1),
    ('IGNORE', "Ignore", "The collection and everything inside is left out of the level and of every mesh", 2),
    ('LANDSCAPE', "Landscape",
     "Everything inside becomes one voxel landscape in the level instead of Static Meshes: "
     "closed meshes are solid, an open terrain surface is solid below it", 3),
]


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------

_spreading = False


def _spread(prop):
    """Changing the active object's mark sets it on every selected object."""
    def update(self, context):
        global _spreading
        if _spreading or context is None:
            return
        layer = getattr(context, "view_layer", None)
        if layer is None or layer.objects.active != self:
            return
        _spreading = True
        try:
            value = getattr(self, prop)
            for other in context.selected_objects:
                if other != self and getattr(other, prop) != value:
                    setattr(other, prop, value)
        finally:
            _spreading = False
    return update


# ---------------------------------------------------------------------------
# Talking to the editor
# ---------------------------------------------------------------------------

def _request(method, path, body=None, timeout=2.0):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (PORT, path),
        data=data,
        method=method,
        headers={"x-aran-project": "1", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


# Which open project the add-on talks to. Each project has its own address on the editor's server
# (the first one /__project, the others /__project@<id>); the add-on sends to the project whose
# editor window is connected, the one opened last when several are.
_target = {"route": "/__project", "name": "", "at": 0.0}


def _project_route():
    if time.monotonic() - _target["at"] < 3.0:
        return _target["route"]
    route, name = "/__project", ""
    try:
        projects = _request('GET', "/__projects").get("projects") or []
        connected = [p for p in projects if p.get("connected") and p.get("route")]
        if connected:
            chosen = max(connected, key=lambda p: p.get("openedAt") or 0)
            route, name = chosen["route"], chosen.get("name") or ""
    except Exception:
        pass  # An older engine without a projects list: the first project, as before.
    _target.update(route=route, name=name, at=time.monotonic())
    return route


def _call(method, route, body=None, timeout=2.0, base=None):
    return _request(method, "%s/%s" % (base or _project_route(), route), body, timeout)


def _run_job(ops, timeout):
    """Submits operations to the open editor and waits for its answer."""
    base = _project_route()
    job = _call('POST', "live/submit", {"ops": ops}, base=base)["id"]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        answer = _call('GET', "live/result/" + job, base=base)
        if answer.get("done"):
            result = answer.get("result") or {}
            if not result.get("ok"):
                raise RuntimeError(result.get("error") or "Aran Engine could not do it")
            return result.get("results") or []
        time.sleep(0.25)
    raise TimeoutError("Aran Engine did not answer")


# What the panel shows; filled by background threads, read by draw().
_state = {
    "connected": None,   # None: not asked yet
    "level": {},         # .blend path -> level name ('' when the engine has none)
    "checked": 0.0,
    "checking": False,
    "busy": False,
    "message": "",
    "error": False,
}


def _pump():
    """Main-thread timer while a background request runs: redraws the panel when its state
    changed (threads never touch Blender's data themselves)."""
    if _state.pop("dirty", False):
        wm = getattr(bpy.context, "window_manager", None)
        if wm is not None:
            for window in wm.windows:
                for area in window.screen.areas:
                    if area.type == 'VIEW_3D':
                        area.tag_redraw()
    return 0.25 if (_state["checking"] or _state["busy"]) else None


def _start_pump():
    if not bpy.app.timers.is_registered(_pump):
        bpy.app.timers.register(_pump, first_interval=0.25)


def _check(path, scene):
    """Asks the editor whether it runs and whether it has this file's level."""
    try:
        connected = bool(_call('GET', "live/status").get("connected"))
        _state["connected"] = connected
        if connected and path:
            found = _run_job([{"op": "blendLevel", "path": path, "scene": scene}], 4.0)
            _state["level"][path] = (found[0] or {}).get("name", "") if found else ""
    except Exception:
        _state["connected"] = False
    finally:
        _state["checked"] = time.monotonic()
        _state["checking"] = False
        _state["dirty"] = True


def _refresh_status(context, force=False):
    if _state["checking"] or _state["busy"]:
        return
    if not force and time.monotonic() - _state["checked"] < 5.0:
        return
    _state["checking"] = True
    _start_pump()
    threading.Thread(
        target=_check, args=(bpy.data.filepath, context.scene.name), daemon=True,
    ).start()


# ---------------------------------------------------------------------------
# The copy that is sent: this file, with modifiers applied
# ---------------------------------------------------------------------------

def _exported_objects(scene):
    """Objects reached through collections that are not ignored (as the engine reads it)."""
    kept = set(scene.collection.objects)

    def walk(collection):
        if collection.aran_export == 'IGNORE':
            return
        kept.update(collection.objects)
        for child in collection.children:
            walk(child)

    for child in scene.collection.children:
        walk(child)
    return kept


# ---------------------------------------------------------------------------
# Rigged characters
# ---------------------------------------------------------------------------

_GENERIC_RIG_NAMES = {"rig", "armature", "root", "skeleton", "metarig"}


def _sendable(obj, kept):
    return (obj.library is None and obj in kept and not obj.aran_exclude
            and obj.aran_export_mode != 'NONE')


def _deformed_by(obj, armature):
    """The mesh is skinned to this armature (an Armature modifier, or armature parenting)."""
    if any(m.type == 'ARMATURE' and m.object == armature for m in obj.modifiers):
        return True
    return obj.parent == armature and obj.parent_type == 'ARMATURE'


def rig_units(scene, kept=None):
    """The rigged characters of the scene: [(armature, [skinned mesh objects], name)].

    A character is an armature and the meshes it deforms. It goes to the engine as one
    Skeletal Mesh with its Skeleton and Animations, never as static meshes."""
    kept = _exported_objects(scene) if kept is None else kept
    stem = os.path.splitext(os.path.basename(bpy.data.filepath))[0] or "Character"
    found = []
    for armature in scene.objects:
        if armature.type != 'ARMATURE' or not _sendable(armature, kept):
            continue
        meshes = [
            o for o in scene.objects
            if o.type == 'MESH' and _sendable(o, kept) and len(o.data.polygons) > 0
            and _deformed_by(o, armature)
        ]
        if meshes:
            found.append((armature, meshes))
    units = []
    used = set()
    for armature, meshes in found:
        # Named after the character, not after the rig object ("rig", "Armature").
        name = armature.name
        if name.lower().split(".")[0] in _GENERIC_RIG_NAMES:
            name = meshes[0].name if len(meshes) == 1 else stem
        if name.lower().split(".")[0] in _GENERIC_RIG_NAMES or name in used:
            name = "%s_%s" % (stem, armature.name)
        used.add(name)
        units.append((armature, meshes, name))
    return units


def rig_helper_names(scene):
    """Objects that only exist to draw a rig: the custom shapes of its bones."""
    names = set()
    for obj in scene.objects:
        if obj.type != 'ARMATURE' or obj.pose is None:
            continue
        for bone in obj.pose.bones:
            if bone.custom_shape is not None:
                names.add(bone.custom_shape.name)
    return names


def _gltf_options(**wanted):
    """Only the options this Blender's glTF exporter knows (their names change over versions)."""
    known = bpy.ops.export_scene.gltf.get_rna_type().properties.keys()
    return {key: value for key, value in wanted.items() if key in known}


def export_rig(context, armature, meshes, path):
    """Writes one rigged character to `path` as GLB: its deform bones only (control and
    mechanism bones, their constraints and drivers are baked into them), the skinned meshes,
    and every action as a sampled animation. Selection and visibility are put back."""
    view = context.view_layer
    if context.mode != 'OBJECT' and view.objects.active is not None:
        bpy.ops.object.mode_set(mode='OBJECT')
    active = view.objects.active
    selected = [o for o in view.objects if o.select_get()]
    shown = []
    try:
        for obj in selected:
            obj.select_set(False)
        for obj in [armature] + list(meshes):
            if obj.hide_get():
                obj.hide_set(False)
                shown.append(obj)
            obj.select_set(True)
        view.objects.active = armature
        keys = any(o.data.shape_keys is not None for o in meshes)
        bpy.ops.export_scene.gltf(**_gltf_options(
            filepath=path,
            export_format='GLB',
            use_selection=True,
            export_yup=True,
            # Modifiers as seen (the Armature one stays live). Shape keys cannot survive that.
            export_apply=not keys,
            export_skins=True,
            export_def_bones=True,
            export_morph=keys,
            export_animations=True,
            export_animation_mode='ACTIONS',
            export_force_sampling=True,
            export_bake_animation=False,
            export_anim_single_armature=True,
            export_reset_pose_bones=True,
            export_optimize_animation_size=True,
            export_optimize_animation_keep_anim_armature=True,
            export_rest_position_armature=True,
            export_current_frame=False,
            export_materials='EXPORT',
            export_image_format='AUTO',
            export_texcoords=True,
            export_normals=True,
            export_tangents=False,
            export_cameras=False,
            export_lights=False,
            export_extras=False,
            check_existing=False,
        ))
    finally:
        for obj in view.objects:
            try:
                obj.select_set(obj in selected)
            except RuntimeError:
                pass
        for obj in shown:
            obj.hide_set(True)
        view.objects.active = active
    return path


# Copies animation tools keep beside an action (the Cycle Tool's backups, compare versions and
# bases: <name>_before_cycle, <name>_cycle, <name>_loop_base, the Physics Pass <name>_before_physics, <name>_physics ...): they are in the file to work with, not animations of the game.
_WORKING_ACTION = re.compile(r"(_cycle|_physics|_physics_old|_inbetween|_inbetween_old|_adjust_ref|_cartoon|_cartoon_old|_serp|_serp_old|_before_[a-z]+|_[a-z]+_base)$")


def working_action_names():
    """Names of the actions the engine must not turn into Animations."""
    names = []
    for action in bpy.data.actions:
        base = action.name
        head, dot, tail = base.rpartition(".")
        if dot and tail.isdigit():
            base = head
        if _WORKING_ACTION.search(base):
            names.append(action.name)
    return names


def write_rig_files(context, folder):
    """Exports every rigged character of the scene into `folder`. Returns (rigs, skip):
    `rigs` for the engine ({name, uid, file, meshes, armature}) and `skip`, the names of the
    objects that must not arrive as static meshes (the skinned meshes and the bone shapes)."""
    scene = context.scene
    rigs = []
    skip = set(rig_helper_names(scene))
    for armature, meshes, name in rig_units(scene):
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name) or "Character"
        path = os.path.join(folder, safe + ".glb")
        started = time.monotonic()
        try:
            export_rig(context, armature, meshes, path)
        except Exception as error:
            print("[AranTools] could not export the character %s: %s" % (name, error))
            continue
        if not os.path.isfile(path):
            continue
        print("[AranTools] Aran Engine: character %s written in %.1f s" % (name, time.monotonic() - started))
        rigs.append({
            "name": name,
            "uid": armature.aran_id,
            "file": path,
            "armature": armature.name,
            "meshes": [m.name for m in meshes],
            "skipActions": working_action_names(),
        })
        skip.update(m.name for m in meshes)
    return rigs, sorted(skip)


def export_copy_path():
    """A fresh path for the copy to send: <temp>/aran_engine/<stem>/<n>/<stem>.blend.

    Every send gets its own new folder, so Blender never has to rename an earlier copy to
    .blend1 on save. That rename fails ("Unable to make version backup") when the engine still
    holds the previous copy open. Earlier copies are removed when nothing holds them any more;
    one still in use is left and retried on the next send."""
    stem = os.path.splitext(os.path.basename(bpy.data.filepath))[0] or "untitled"
    root = os.path.join(tempfile.gettempdir(), "aran_engine")
    base = os.path.join(root, stem)
    # Copies written by older versions straight into the temp folder.
    for suffix in (".blend", ".blend1", ".blend@"):
        try:
            os.remove(os.path.join(root, stem + suffix))
        except OSError:
            pass
    if os.path.isdir(base):
        for name in os.listdir(base):
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)
    folder = os.path.join(base, str(time.time_ns()))
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, stem + ".blend")


def _name_order(name):
    """Plain names before numbered duplicates (".001"), then the shortest."""
    stem, dot, tail = name.rpartition(".")
    return (bool(dot) and tail.isdigit(), len(name), name)


def _stamp_ids():
    """Gives every object, mesh, collection, material and scene of the file a hidden permanent
    id (aran_id), so the engine still knows them after a rename. A duplicate (Shift+D copies the
    id too) gets a new one; the plainest name keeps the original."""
    for items in (bpy.data.objects, bpy.data.meshes, bpy.data.collections,
                  bpy.data.materials, bpy.data.scenes):
        seen = set()
        for item in sorted(items, key=lambda i: _name_order(i.name)):
            if item.library is not None:
                continue
            if not item.aran_id or item.aran_id in seen:
                item.aran_id = uuid.uuid4().hex[:16]
            seen.add(item.aran_id)


def _mesh_fingerprint(mesh):
    """Tells whether two evaluated meshes are the same shape: positions (to 0.01 mm), faces,
    material slots, shading and UVs."""
    import numpy

    digest = hashlib.sha1()

    def feed(items, attribute, kind, width):
        values = numpy.empty(len(items) * width, dtype=kind)
        if len(items):
            items.foreach_get(attribute, values)
        if kind is numpy.float32:
            values = numpy.round(values, 5) + 0.0  # -0 and 0 are the same place
        digest.update(values.tobytes())

    feed(mesh.vertices, "co", numpy.float32, 3)
    feed(mesh.loops, "vertex_index", numpy.int32, 1)
    feed(mesh.polygons, "loop_start", numpy.int32, 1)
    feed(mesh.polygons, "material_index", numpy.int32, 1)
    feed(mesh.polygons, "use_smooth", bool, 1)
    for layer in mesh.uv_layers:
        feed(layer.data, "uv", numpy.float32, 2)
    for material in mesh.materials:
        digest.update((material.name_full if material else "").encode("utf-8") + b"\n")
    return digest.hexdigest()


# How each attribute type is read for the change fingerprint: (field, values per item, dtype).
_ATTRIBUTE_FIELDS = {
    'FLOAT': ("value", 1, 'f'),
    'INT': ("value", 1, 'i'),
    'INT8': ("value", 1, 'i'),
    'BOOLEAN': ("value", 1, 'b'),
    'FLOAT_VECTOR': ("vector", 3, 'f'),
    'FLOAT2': ("vector", 2, 'f'),
    'INT32_2D': ("value", 2, 'i'),
    'INT16_2D': ("value", 2, 'i'),
    'FLOAT_COLOR': ("color", 4, 'f'),
    'BYTE_COLOR': ("color", 4, 'f'),
    'QUATERNION': ("value", 4, 'f'),
    'FLOAT4X4': ("value", 16, 'f'),
}


def _change_fingerprint(mesh):
    """Everything of a mesh the engine can read, hashed: positions, edges, faces, every named
    attribute (UVs, colours, sharp edges and faces, custom normals, material indices…), the
    corner normals Blender shades with, shape keys and material slots. Used to tell the engine
    which meshes changed since the last Send. Selection and hiding are left out (they change
    nothing in the engine). None when something could not be read: the engine then reads the
    mesh to be sure."""
    import numpy

    kinds = {'f': numpy.float32, 'i': numpy.int32, 'b': bool}
    digest = hashlib.sha1()

    def feed(items, attribute, kind, width):
        values = numpy.empty(len(items) * width, dtype=kinds[kind])
        if len(items):
            items.foreach_get(attribute, values)
        if kind == 'f':
            values = numpy.round(values, 5) + 0.0  # -0 and 0 are the same
        digest.update(values.tobytes())

    try:
        digest.update(b"%d %d %d %d\n" % (
            len(mesh.vertices), len(mesh.edges), len(mesh.loops), len(mesh.polygons)))
        feed(mesh.vertices, "co", 'f', 3)
        feed(mesh.edges, "vertices", 'i', 2)
        feed(mesh.loops, "vertex_index", 'i', 1)
        feed(mesh.polygons, "loop_start", 'i', 1)
        for attribute in sorted(mesh.attributes, key=lambda a: a.name):
            # Internal attributes (".select_vert", ".hide_poly", UV pin/select layers) are
            # selection and display state; topology is fed above.
            if attribute.name.startswith("."):
                continue
            field = _ATTRIBUTE_FIELDS.get(attribute.data_type)
            digest.update(("%s %s %s\n" % (
                attribute.name, attribute.domain, attribute.data_type)).encode("utf-8"))
            if field is None:
                if attribute.data_type == 'STRING':
                    continue
                return None
            feed(attribute.data, field[0], field[2], field[1])
        normals = getattr(mesh, "corner_normals", None)
        if normals is not None:
            feed(normals, "vector", 'f', 3)
        if mesh.shape_keys is not None:
            for block in mesh.shape_keys.key_blocks:
                digest.update(("%s %s %r %r\n" % (
                    block.name, block.relative_key.name, round(block.value, 6), block.mute)).encode("utf-8"))
                feed(block.data, "co", 'f', 3)
        for material in mesh.materials:
            digest.update((material.name_full if material else "").encode("utf-8") + b"\n")
    except Exception as error:
        print("[AranTools] could not fingerprint %s: %s" % (mesh.name, error))
        return None
    return digest.hexdigest()


def _object_print(obj, mesh_prints):
    """One exported object's fingerprint for the engine: `g` its mesh (as sent) and the
    materials of its slots, `m` its world matrix (row-major)."""
    key = obj.data.as_pointer()
    if key not in mesh_prints:
        mesh_prints[key] = _change_fingerprint(obj.data)
    mesh = mesh_prints[key]
    matrix = [round(v, 6) + 0.0 for row in obj.matrix_world for v in row]
    if mesh is None:
        return {"m": matrix}
    slots = "\n".join(
        "%s %s" % (slot.link, slot.material.name_full if slot.material else "")
        for slot in obj.material_slots
    )
    return {"g": hashlib.sha1((mesh + "\n" + slots).encode("utf-8")).hexdigest(), "m": matrix}


def write_export_copy(context, path, prints=None):
    """Saves a copy of the open file to `path` in which every exported mesh object holds its
    evaluated mesh (modifiers applied, as seen in the viewport). The open file is left exactly
    as it was: its meshes and modifiers are put back before this returns. `prints`, when given,
    is filled with each exported mesh object's fingerprint (object name -> {g, m}), by which the
    engine leaves what did not change alone."""
    scene = context.scene
    if context.mode != 'OBJECT' and context.view_layer.objects.active is not None:
        bpy.ops.object.mode_set(mode='OBJECT')
    _stamp_ids()
    depsgraph = context.evaluated_depsgraph_get()
    kept = _exported_objects(scene)
    swaps = []
    shared = {}
    try:
        for obj in scene.objects:
            if obj.type != 'MESH' or obj.library is not None or obj not in kept:
                continue
            if obj.aran_exclude or obj.aran_export_mode == 'NONE':
                continue
            if not any(m.show_viewport for m in obj.modifiers):
                continue
            try:
                mesh = bpy.data.meshes.new_from_object(
                    obj.evaluated_get(depsgraph),
                    preserve_all_data_layers=True,
                    depsgraph=depsgraph,
                )
            except RuntimeError:
                continue
            # Objects that share one mesh (Alt+D) and whose modifiers give the same result keep
            # sharing one mesh in the copy, so the engine makes one asset placed several times.
            share = (obj.data.name_full, _mesh_fingerprint(mesh))
            first = shared.get(share)
            if first is not None:
                bpy.data.meshes.remove(mesh)
                mesh = first[0]
                first[1].append(obj.name)
            else:
                shared[share] = (mesh, [obj.name])
            swaps.append((obj, obj.data, mesh, [(m, m.show_viewport) for m in obj.modifiers]))
        for mesh, names in shared.values():
            # Named after the plainest object name, so the asset keeps its identity when
            # numbered duplicates come and go.
            plainest = min(names, key=_name_order)
            mesh.name = "ARAN_EXPORT_" + plainest
            # Its identity is that object's, so renaming the object keeps the asset.
            mesh.aran_id = "o" + bpy.data.objects[plainest].aran_id
        for obj, _original, mesh, modifiers in swaps:
            obj.data = mesh
            for modifier, _shown in modifiers:
                modifier.show_viewport = False
        if prints is not None:
            # Fingerprints of the meshes exactly as the copy holds them (one per shared mesh).
            mesh_prints = {}
            for obj in scene.objects:
                if obj.type != 'MESH' or obj.library is not None or obj not in kept:
                    continue
                if obj.aran_exclude or obj.aran_export_mode == 'NONE':
                    continue
                prints[obj.name] = _object_print(obj, mesh_prints)
        bpy.ops.wm.save_as_mainfile(
            filepath=path, copy=True, compress=False, relative_remap=False, check_existing=False,
        )
    finally:
        for obj, original, mesh, modifiers in swaps:
            try:
                obj.data = original
                for modifier, shown in modifiers:
                    modifier.show_viewport = shown
            except Exception as error:  # never leave the scene half restored
                print("[AranTools] could not restore %s: %s" % (obj.name, error))
        for mesh, _names in shared.values():
            try:
                bpy.data.meshes.remove(mesh)
            except Exception:
                pass
    return path


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

def _focus_engine(title=""):
    """Brings the Aran Engine window in front of Blender (Windows). Blender is the foreground
    app when its button is pressed, so it may hand the foreground over. `title` is the title of
    the editor window that took the job, when the editor told us."""
    if os.name != 'nt' or bpy.app.background:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        )
        found = []

        def exe_of(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ""
            try:
                size = wintypes.DWORD(1024)
                buffer = ctypes.create_unicode_buffer(size.value)
                if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                    return ""
                return os.path.basename(buffer.value).lower()
            finally:
                kernel32.CloseHandle(handle)

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            text = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, text, 512)
            name = text.value
            if not name.startswith("AranEngine"):
                return True
            exe = exe_of(hwnd)
            # The desktop app, or the editor open in a browser window.
            if exe == "aranengine.exe":
                rank = 0
            elif exe in ("chrome.exe", "msedge.exe") and "World Editor" in name:
                rank = 2
            else:
                return True
            if title and name != title:
                rank += 1
            found.append((rank, hwnd))
            return True

        user32.EnumWindows(each, 0)
        if not found:
            return False
        hwnd = min(found, key=lambda item: item[0])[1]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception as error:
        print("[AranTools] could not bring Aran Engine forward: %s" % error)
        return False


def _plural(count, one, many):
    return "%d %s" % (count, one if count == 1 else many)


def send_summary(result, seconds=None):
    """The panel's line after a Send: what changed and what was left alone."""
    meshes = result.get("meshes") or {}
    added = meshes.get("added", 0)
    updated = meshes.get("updated", 0)
    unchanged = meshes.get("unchanged", 0)
    landscapes = result.get("landscapes", 0)
    calm = result.get("landscapesUnchanged", 0)
    parts = []
    if added:
        parts.append(_plural(added, "new mesh", "new meshes"))
    if updated:
        parts.append(_plural(updated, "mesh changed", "meshes changed"))
    if unchanged:
        parts.append("%d unchanged" % unchanged)
    if landscapes - calm:
        parts.append(_plural(landscapes - calm, "landscape rebuilt", "landscapes rebuilt"))
    if calm:
        parts.append("landscape unchanged" if landscapes == 1 else _plural(calm, "landscape unchanged", "landscapes unchanged"))
    characters = result.get("characters") or {}
    if characters.get("added"):
        parts.append(_plural(characters["added"], "new character", "new characters"))
    if characters.get("updated"):
        parts.append(_plural(characters["updated"], "character updated", "characters updated"))
    if characters.get("animations"):
        parts.append(_plural(characters["animations"], "animation", "animations"))
    if not result.get("level") and characters:
        # A file of characters only: no level was made.
        head = "Sent " + ", ".join(characters.get("names") or [])
        if seconds is not None:
            head += " in %.1f s" % seconds
        return head + ": " + ", ".join(parts)
    if not parts:
        parts.append("%d placed" % result.get("placed", 0))
    head = "%s %s" % ("Made level" if result.get("created") else "Updated", result.get("level", ""))
    if seconds is not None:
        head += " in %.1f s" % seconds
    return head + ": " + ", ".join(parts)


def _send(path, read_path, scene, prints=None, started=None, rigs=None, skip=None):
    try:
        op = {"op": "syncBlend", "path": path, "readPath": read_path, "scene": scene}
        if prints:
            op["prints"] = prints
        if rigs:
            op["rigs"] = rigs
        if skip:
            op["skip"] = skip
        results = _run_job([op], 900.0)
        result = results[0] if results else {}
        _focus_engine(result.get("window", ""))
        if result.get("asking"):
            # Something was renamed or removed that the engine cannot place by itself: it asks
            # there, and applies the Refresh when answered.
            _state["message"] = "Aran Engine is asking how to apply this: answer there"
            _state["error"] = False
            _state["level"].pop(path, None)
            return
        _state["level"][path] = result.get("level", "")
        seconds = time.monotonic() - started if started is not None else None
        _state["message"] = send_summary(result, seconds)
        _state["error"] = False
        print("[AranTools] Aran Engine: " + _state["message"])
        if result.get("changed"):
            print("[AranTools] Aran Engine: built again: " + ", ".join(result["changed"]))
        for note in (result.get("notes") or [])[:12]:
            print("[AranTools] Aran Engine: " + note)
    except Exception as error:
        _state["message"] = str(error)
        _state["error"] = True
    finally:
        _state["busy"] = False
        _state["checked"] = time.monotonic()
        _state["dirty"] = True


class ARANTOOLS_OT_engine_send(bpy.types.Operator):
    bl_idname = "arantools.engine_send"
    bl_label = "Send to Aran Engine"
    bl_description = (
        "Send this scene to the running Aran Engine: its exported objects become Static Meshes "
        "and a level laid out exactly as here (collections set to Landscape become voxel "
        "landscapes). A rigged character (an armature and the meshes it deforms) becomes a "
        "Skeletal Mesh with its Skeleton and one Animation per action: only its deform bones "
        "are sent, with the rig's controls baked in. The first time it makes a folder named after the "
        "file in the folder open in the Content Browser; after that it updates the level and "
        "its meshes in place"
    )

    @classmethod
    def poll(cls, context):
        return bool(bpy.data.filepath) and not _state["busy"]

    def execute(self, context):
        try:
            if not _call('GET', "live/status").get("connected"):
                self.report({'ERROR'}, "Aran Engine is open but its editor is not answering "
                                       "(apply its update, or bring its window forward once)")
                return {'CANCELLED'}
        except (urllib.error.URLError, OSError, ValueError):
            self.report({'ERROR'}, "Aran Engine is not running (nothing on port %d)" % PORT)
            return {'CANCELLED'}
        started = time.monotonic()
        prints = {}
        try:
            read_path = write_export_copy(context, export_copy_path(), prints)
        except Exception as error:
            self.report({'ERROR'}, "Could not write the copy to send: %s" % error)
            return {'CANCELLED'}
        print("[AranTools] Aran Engine: copy written in %.1f s" % (time.monotonic() - started))
        # Rigged characters travel as files of their own, beside the copy.
        try:
            rigs, skip = write_rig_files(context, os.path.dirname(read_path))
        except Exception as error:
            self.report({'ERROR'}, "Could not export the rigged characters: %s" % error)
            return {'CANCELLED'}
        _state["busy"] = True
        _state["message"] = "Sending…"
        _state["error"] = False
        _start_pump()
        threading.Thread(
            target=_send,
            args=(bpy.data.filepath, read_path, context.scene.name, prints, started, rigs, skip),
            daemon=True,
        ).start()
        return {'FINISHED'}


def sent_objects(scene):
    """The objects whose mark sends them: reached through a collection that is not ignored,
    not excluded, Export Mode not None. (An Auto mesh parented under another sent object
    arrives as part of that object's Static Mesh.)"""
    kept = _exported_objects(scene)
    return sorted((o for o in scene.objects
                   if o in kept and o.library is None and o.type == 'MESH'
                   and not o.aran_exclude and o.aran_export_mode != 'NONE'),
                  key=lambda o: o.name.lower())


class ARANTOOLS_OT_engine_all_none(bpy.types.Operator):
    bl_idname = "arantools.engine_all_none"
    bl_label = "Set Every Object to None"
    bl_description = (
        "Set the Export Mode of every object in this scene to None, so nothing is sent. Then "
        "set Auto (or Self only, Asset only) on just the objects you want. Objects you make "
        "afterwards start at Auto again"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        global _spreading
        count = 0
        _spreading = True
        try:
            for obj in context.scene.objects:
                if obj.library is None and obj.aran_export_mode != 'NONE':
                    obj.aran_export_mode = 'NONE'
                    count += 1
        finally:
            _spreading = False
        self.report({'INFO'}, "%d object(s) set to None" % count)
        return {'FINISHED'}


class ARANTOOLS_OT_engine_select(bpy.types.Operator):
    bl_idname = "arantools.engine_select"
    bl_label = "Select"
    bl_description = "Select this object (its Export Mode is in Object Export)"
    bl_options = {'INTERNAL', 'UNDO'}

    name: bpy.props.StringProperty(options={'HIDDEN'})

    def execute(self, context):
        obj = context.scene.objects.get(self.name)
        if obj is None or obj.name not in context.view_layer.objects:
            self.report({'WARNING'}, "'%s' is not in this view layer" % self.name)
            return {'CANCELLED'}
        for other in context.selected_objects:
            other.select_set(False)
        try:
            obj.select_set(True)
        except RuntimeError:
            self.report({'WARNING'}, "'%s' can't be selected (hidden?)" % self.name)
            return {'CANCELLED'}
        context.view_layer.objects.active = obj
        return {'FINISHED'}


_MODE_LABEL = {m[0]: m[1] for m in OBJECT_MODES}
SEND_LIST_MAX = 60


def draw_send_list(layout, context):
    scene = context.scene
    col = layout.column(align=True)
    sent = sent_objects(scene)
    col.label(text="%d mesh object(s) will be sent" % len(sent),
              icon='CHECKMARK' if sent else 'INFO')
    for obj in sent[:SEND_LIST_MAX]:
        row = col.row(align=True)
        row.operator("arantools.engine_select", text=obj.name, icon='OBJECT_DATA',
                     emboss=False).name = obj.name
        sub = row.row(align=True)
        sub.alignment = 'RIGHT'
        sub.label(text=_MODE_LABEL.get(obj.aran_export_mode, obj.aran_export_mode))
    if len(sent) > SEND_LIST_MAX:
        col.label(text="… and %d more" % (len(sent) - SEND_LIST_MAX), icon='BLANK1')
    special = [c for c in bpy.data.collections if c.aran_export in {'ASSET', 'LANDSCAPE'}
               and c.library is None]
    if special:
        col.separator(factor=0.5)
        for c in special:
            col.label(text="%s: %s" % (c.name, "one asset" if c.aran_export == 'ASSET'
                                       else "voxel landscape"),
                      icon='OUTLINER_COLLECTION')
    col.separator()
    col.operator("arantools.engine_all_none", icon='CANCEL')


# ---------------------------------------------------------------------------
# Panel sections (drawn by ARANTOOLS_PT_main)
# ---------------------------------------------------------------------------

def draw_object(layout, context):
    obj = context.active_object
    selected = context.selected_objects
    if obj is None or (not selected and not obj.select_get()):
        layout.label(text="Select an object.", icon='INFO')
        return
    col = layout.column(align=True)
    col.label(text=obj.name, icon='OBJECT_DATA')
    col.separator(factor=0.5)
    col.label(text="Export Mode:")
    grid = col.grid_flow(row_major=True, columns=2, even_columns=True, even_rows=True, align=True)
    for mode in OBJECT_MODES:
        grid.prop_enum(obj, "aran_export_mode", mode[0])
    if obj.aran_export_mode != 'NONE':
        col.separator(factor=0.5)
        col.prop(obj, "aran_folder", icon='FILE_FOLDER')
    col.separator(factor=0.5)
    col.prop(obj, "aran_exclude")
    others = [o for o in selected if o != obj]
    if others:
        col.separator(factor=0.5)
        col.label(text="Applies to all %d selected" % (len(others) + 1), icon='RESTRICT_SELECT_OFF')


def draw_collection(layout, context):
    collection = context.collection
    if collection is None or collection == context.scene.collection:
        layout.label(text="Select a collection in the Outliner.", icon='INFO')
        return
    col = layout.column(align=True)
    col.label(text="Collection: " + collection.name, icon='OUTLINER_COLLECTION')
    col.separator(factor=0.5)
    col.label(text="Export:")
    grid = col.grid_flow(row_major=True, columns=2, even_columns=True, even_rows=True, align=True)
    for mode in COLLECTION_MODES:
        grid.prop_enum(collection, "aran_export", mode[0])
    if collection.aran_export == 'ASSET':
        col.separator(factor=0.5)
        col.prop(collection, "aran_folder", icon='FILE_FOLDER')
    if collection.aran_export == 'LANDSCAPE':
        col.separator(factor=0.5)
        col.prop(collection, "aran_landscape_voxel")
        col.separator(factor=0.5)
        col.label(text="Its meshes become one voxel", icon='INFO')
        col.label(text="landscape, not Static Meshes.", icon='BLANK1')


def draw_level(layout, context):
    _refresh_status(context)
    col = layout.column(align=True)
    path = bpy.data.filepath
    connected = _state["connected"]
    if connected is None:
        col.label(text="Looking for Aran Engine…", icon='TIME')
    elif connected:
        col.label(text="Aran Engine is running", icon='CHECKMARK')
        if _target["name"]:
            col.label(text="Project: " + _target["name"], icon='FILE_FOLDER')
    else:
        col.label(text="Aran Engine is not running", icon='ERROR')
    level = _state["level"].get(path, "")
    if level:
        col.label(text="Level: " + level, icon='WORLD')
    col.separator(factor=0.5)
    row = col.row()
    row.scale_y = 1.5
    if not path:
        row.enabled = False
        row.operator("arantools.engine_send", text="Save the file first", icon='FILE_TICK')
    elif _state["busy"]:
        row.enabled = False
        row.operator("arantools.engine_send", text="Sending…", icon='TIME')
    elif level:
        row.operator("arantools.engine_send", text="Refresh", icon='FILE_REFRESH')
    else:
        row.operator("arantools.engine_send", text="Send to Aran Engine", icon='EXPORT')
    if _state["message"] and not _state["busy"]:
        col.separator(factor=0.5)
        col.label(text=_state["message"], icon='ERROR' if _state["error"] else 'INFO')
    if not level and path:
        col.separator(factor=0.5)
        col.label(text="Goes into the folder open in", icon='FILE_FOLDER')
        col.label(text="the Content Browser.", icon='BLANK1')


classes = (
    ARANTOOLS_OT_engine_send,
    ARANTOOLS_OT_engine_all_none,
    ARANTOOLS_OT_engine_select,
)


ID_OWNERS = (
    bpy.types.Object, bpy.types.Mesh, bpy.types.Collection, bpy.types.Material, bpy.types.Scene,
)


def register():
    bpy.types.Object.aran_export_mode = bpy.props.EnumProperty(
        name="Export Mode",
        description="How this object arrives in Aran Engine",
        items=OBJECT_MODES,
        default='AUTO',
        update=_spread("aran_export_mode"),
    )
    bpy.types.Object.aran_exclude = bpy.props.BoolProperty(
        name="Exclude from export",
        description="Skipped by Aran Engine even when a parent is Auto (boolean cutters, helpers)",
        default=False,
        update=_spread("aran_exclude"),
    )
    bpy.types.Object.aran_folder = bpy.props.StringProperty(
        name="Folder",
        description=(
            "Subfolder of the level's Meshes folder in Aran Engine's Content Browser that this "
            "object's Static Mesh goes into (Props, or Props/Small). Empty: the Meshes folder"
        ),
        default="",
        maxlen=120,
        update=_spread("aran_folder"),
    )
    bpy.types.Collection.aran_folder = bpy.props.StringProperty(
        name="Folder",
        description=(
            "Subfolder of the level's Meshes folder in Aran Engine's Content Browser that this "
            "collection's Static Mesh goes into. Empty: the Meshes folder"
        ),
        default="",
        maxlen=120,
    )
    bpy.types.Collection.aran_export = bpy.props.EnumProperty(
        name="Export",
        description="How this collection arrives in Aran Engine",
        items=COLLECTION_MODES,
        default='AUTO',
    )
    bpy.types.Collection.aran_landscape_voxel = bpy.props.FloatProperty(
        name="Voxel Size",
        description=(
            "Edge of one landscape voxel. Smaller keeps more of the mesh's detail and takes "
            "longer to build; a very large landscape is made coarser by the engine"
        ),
        default=0.5,
        min=0.1,
        max=4.0,
        step=5,
        precision=2,
        subtype='DISTANCE',
        unit='LENGTH',
    )
    for owner in ID_OWNERS:
        owner.aran_id = bpy.props.StringProperty(
            name="Aran Engine ID",
            description="Permanent id by which Aran Engine knows this after a rename",
            default="",
            options={'HIDDEN'},
        )
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    for owner, name in (
        (bpy.types.Object, "aran_export_mode"),
        (bpy.types.Object, "aran_exclude"),
        (bpy.types.Collection, "aran_export"),
        (bpy.types.Collection, "aran_landscape_voxel"),
        (bpy.types.Object, "aran_folder"),
        (bpy.types.Collection, "aran_folder"),
        *((owner, "aran_id") for owner in ID_OWNERS),
    ):
        if hasattr(owner, name):
            try:
                delattr(owner, name)
            except Exception:
                pass
