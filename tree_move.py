"""Move Tree — shift a whole tree with a gizmo, then Apply.

**Move** (next to Rescale) starts a mode: three arrows (X / Y / Z, a real
Blender gizmo group) sit at the trunk base and the Tree panel shows the
Offset fields with **Apply** and **Cancel**. Dragging an arrow (or typing
an offset) only moves the tree's objects as a preview: skeleton, wood,
leaves, leaf volume, guides, normals mesh, sculpt, the Toward Point
target and the LODs travel together; the live watcher is paused.

Object Mode keeps the preview transforms, including the origins. Local
mesh coordinates and pivot UVs stay unchanged. Move in Place instead
calls `translate_tree` to bake the offset into the DATA, so no object
keeps a transform from the move: skeleton / volume / guides / normals
mesh / sculpt vertices are shifted, the object origins stay where they
were (pivots in the UV encoding are measured from the origin, so this is
how a tree is re-centred on it). A part with modifiers of its own is
moved as an object instead (exact for a move). The noise fields (bark
Noise, Gnarl, leaf Normal Noise) are sampled relative to
`props.noise_origin`, which moves along, so the tree keeps its exact
look. Finish the rebuild before shifting geometry, then regenerate LODs.

The mode's state lives in this module (`_state`), not in the file:
loading a file or undoing out of it just ends the mode.
"""

import bpy
from bpy.types import GizmoGroup, Operator
from mathutils import Matrix, Vector

from . import tree_rescale as _rs

OFFSET_PROP = "arantools_tree_move_offset"
MODE_PROP = "arantools_tree_move_mode"

# tree: skeleton name being moved (None = mode off); roots: [(object name,
# matrix_basis, matrix_world)] at the start; pivot: world position of the
# gizmo at offset 0.
_state = {"tree": None, "roots": [], "pivot": Vector((0.0, 0.0, 0.0))}


def _to():
    from . import tree_object
    return tree_object


def active():
    return _state["tree"] is not None


def moving_tree():
    name = _state["tree"]
    obj = bpy.data.objects.get(name) if name else None
    return obj if obj is not None and _to().is_tree(obj) else None


def _redraw():
    wm = bpy.context.window_manager
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


# ============================================================================
# Preview
# ============================================================================

def _offset(context=None):
    wm = (context or bpy.context).window_manager
    return Vector(getattr(wm, OFFSET_PROP, (0.0, 0.0, 0.0)))


def _preview(self=None, context=None):
    """Offset changed (gizmo drag or typed): move the objects."""
    if not active():
        return
    m = Matrix.Translation(_offset(context))
    for name, _basis, world in _state["roots"]:
        o = bpy.data.objects.get(name)
        if o is not None:
            o.matrix_world = m @ world


def _restore():
    for name, basis, _world in _state["roots"]:
        o = bpy.data.objects.get(name)
        if o is not None:
            o.matrix_basis = basis
    bpy.context.view_layer.update()


def _end():
    _state["tree"] = None
    _state["roots"] = []
    try:
        _to().watch_paused[0] = False
    except Exception:
        pass
    _redraw()


def _pivot(tree):
    """World position of the trunk base (root vertex), else the origin of
    the skeleton object."""
    me = tree.data
    try:
        from . import tree_branch as _tb
        idx = _tb.get_root_vert_index(me)
    except Exception:
        idx = None
    if idx is not None and 0 <= idx < len(me.vertices):
        return tree.matrix_world @ me.vertices[idx].co
    return tree.matrix_world.translation.copy()


# ============================================================================
# Apply
# ============================================================================

def _shift_data(obj, local, done):
    """obj's data += local (object space), once per datablock."""
    d = obj.data
    if d is None:
        return False
    if d.name_full in done:
        return True
    if obj.type == 'MESH':
        d.transform(Matrix.Translation(local), shape_keys=True)
        d.update()
    elif obj.type in {'CURVE', 'SURFACE', 'FONT'}:
        d.transform(Matrix.Translation(local))
    elif obj.type == 'CURVES':
        a = d.attributes.get("position")
        if a is None:
            return False
        buf = [0.0] * (len(a.data) * 3)
        a.data.foreach_get("vector", buf)
        for i in range(0, len(buf), 3):
            buf[i] += local.x
            buf[i + 1] += local.y
            buf[i + 2] += local.z
        a.data.foreach_set("vector", buf)
        d.update_tag()
    else:
        return False
    done.add(d.name_full)
    return True


def _move_object(obj, d):
    mw = obj.matrix_world.copy()
    mw.translation = mw.translation + d
    obj.matrix_world = mw


def _shift_pivots(mesh, delta):
    """Translate wind pivots and height without touching bark or sculpt UVs."""
    import numpy as np
    for axis, value in zip("xyz", delta):
        attr = mesh.attributes.get("branch_base_" + axis)
        if attr:
            buf = np.empty(len(attr.data), dtype=np.float32)
            attr.data.foreach_get("value", buf)
            buf += value
            attr.data.foreach_set("value", buf)
    for name, shift in (("UVMap1", delta.xy), ("UVMap2", (delta.z, delta.z))):
        layer = mesh.uv_layers.get(name)
        if layer:
            uv = np.empty((len(mesh.loops), 2), dtype=np.float32)
            layer.uv.foreach_get("vector", uv.ravel())
            uv += shift
            layer.uv.foreach_set("vector", uv.ravel())
    mesh.update()


def translate_tree(context, tree, d, regen_lods=True):
    """Shift `tree` by the world vector `d`, into the data, and rebuild.
    Returns a list of notes for the artist."""
    to = _to()
    from . import tree_sculpt as _sculpt
    from . import tree_settings as _ts
    from . import tree_normals_gen as _ngen
    scene = context.scene
    props = scene.arantools_tree_branch
    notes = []
    d = Vector(d)
    if d.length < 1e-9:
        return notes
    context.view_layer.update()
    _ts.sync(scene, tree)
    # Finish pending edits BEFORE translating. Re-sampling the translated
    # volume can change twig choices and even the boolean topology.
    msg, note = to.rebuild_tree(tree, props)
    if msg is None:
        return [note or "Cannot move this skeleton."]
    context.view_layer.update()
    sculpt_ok = not _sculpt.is_stale(tree)
    parts = _rs.collect(tree)
    done = set()
    moved_objs = set()
    kept = []

    def local_of(o):
        return o.matrix_world.to_3x3().inverted() @ d

    def inherits(o):
        o = o.parent
        while o is not None:
            if o.name in moved_objs:
                return True
            o = o.parent
        return False

    def depth(o):
        n = 0
        while o.parent is not None:
            o = o.parent
            n += 1
        return n

    tree_local = local_of(tree)
    gen_data = set(o.data.name_full for o in parts["data"]
                   if o is not tree and o.type == 'MESH'
                   and o.data is not None
                   and _ngen.generated_mod(o) is not None)
    for o in sorted(_rs._all(parts), key=depth):
        if inherits(o):
            continue                # its moved parent takes it along
        if o in parts["data"]:
            gmod = _ngen.generated_mod(o) if o.type == 'MESH' else None
            mods = [m for m in _rs._own_modifiers(o) if m != gmod]
            if o.data is not None and o.data.name_full in done:
                continue            # shares data that is shifted already
            # A generated Normals Mesh remeshes this data on a grid: a
            # data move would change it, an object move doesn't.
            feeds = o.data is not None and o.data.name_full in gen_data
            if ((o is tree or not (mods or feeds))
                    and _shift_data(o, local_of(o), done)):
                continue
            _move_object(o, d)
            context.view_layer.update()
            moved_objs.add(o.name)
            kept.append(o.name)
        elif o is parts["sculpt"]:
            # (a Multires sculpt is reshaped: a plain data move disturbs
            # its displacements)
            if not _rs.apply_sculpt_matrix(
                    context, o, Matrix.Translation(local_of(o)), done):
                _move_object(o, d)
                context.view_layer.update()
                moved_objs.add(o.name)
        elif o in parts["generated"]:
            if o.data is not None and o.data.name_full not in done:
                delta = local_of(o)
                if _shift_data(o, delta, done):
                    _shift_pivots(o.data, delta)
        else:                       # the target, children that aren't parts
            _move_object(o, d)
            context.view_layer.update()
            moved_objs.add(o.name)
    tree.data.update()

    # The noise fields travel with the tree.
    if hasattr(props, "noise_origin"):
        props.noise_origin = Vector(props.noise_origin) + tree_local
    context.view_layer.update()

    from . import tree_branch as tb
    root, _ = to._resolve_root(tree.data)
    tb.bake_skeleton(tree, props, root)
    to._twig_stash.pop(tree.session_uid, None)
    wood = to.wood_of(tree)
    if (sculpt_ok and wood is not None
            and tree.get(_sculpt.BAKED_SIG_KEY) is not None):
        tree[_sculpt.BAKED_SIG_KEY] = wood.data.get(_sculpt.WOOD_SIG_KEY, "")
    to.remember(tree, props)
    _ts.sync(scene, tree)

    if _rs._lod_objects(tree):
        done_lods = False
        if regen_lods:
            try:
                with context.temp_override(active_object=tree, object=tree):
                    done_lods = 'FINISHED' in bpy.ops.arantools.tree_lod_generate()
                if done_lods:
                    notes.append("LODs generated again.")
            except Exception as e:
                print("arantools move: LODs:", e)
        if not done_lods:
            notes.append("Generate the LODs again (they are still at the "
                         "old place).")
    if kept:
        notes.append("Moved as an object (modifiers / generated Normals "
                     "Mesh): "
                     + ", ".join(kept) + ".")
    if parts["skipped_target"]:
        notes.append("The Toward Point target is shared and was not "
                     "moved.")
    return notes


# ============================================================================
# Operators
# ============================================================================

def _ctx_tree(context):
    to = _to()
    return to.tree_of(to.active_obj(context))


class ARANTOOLS_OT_TreeMoveStart(Operator):
    """Move the whole tree with a gizmo or numeric offsets. Choose whether \
the origins travel with it or stay in place"""
    bl_idname = "arantools.tree_move_start"
    bl_label = "Move Tree"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return not active() and _ctx_tree(context) is not None

    def execute(self, context):
        to = _to()
        tree = _ctx_tree(context)
        if tree is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        context.view_layer.update()
        parts = _rs.collect(tree)
        objs = _rs._all(parts)
        names = set(o.name for o in objs)
        for o in _rs._lod_objects(tree):
            if o.name not in names:
                names.add(o.name)
                objs.append(o)
        _state["roots"] = [(o.name, o.matrix_basis.copy(),
                            o.matrix_world.copy()) for o in _rs._roots(objs)]
        _state["pivot"] = _pivot(tree)
        setattr(context.window_manager, OFFSET_PROP, (0.0, 0.0, 0.0))
        _state["tree"] = tree.name
        to.watch_paused[0] = True
        _redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_TreeMoveApply(Operator):
    """Keep the preview as object transforms or bake it into the geometry"""
    bl_idname = "arantools.tree_move_apply"
    bl_label = "Apply Move"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return active()

    def execute(self, context):
        tree = moving_tree()
        d = _offset(context)
        objects = getattr(context.window_manager, MODE_PROP) == 'OBJECT'
        to = _to()
        notes = []
        try:
            if tree is None:
                _restore()
                self.report({'WARNING'}, "The tree being moved is gone.")
                return {'CANCELLED'}
            if objects:
                # The preview already moved each hierarchy root exactly once.
                # Leave local data, pivot UVs, sculpt and LOD spacing intact.
                context.view_layer.update()
                from . import tree_settings as ts
                ts.sync(context.scene, tree)
                to.remember(tree, context.scene.arantools_tree_branch)
            else:
                _restore()
                notes = translate_tree(context, tree, d)
        finally:
            _end()
            setattr(context.window_manager, OFFSET_PROP, (0.0, 0.0, 0.0))
        self.report({'INFO'}, " ".join(
            [f"Tree moved by ({d.x:.3f}, {d.y:.3f}, {d.z:.3f})."] + notes))
        return {'FINISHED'}


class ARANTOOLS_OT_TreeMoveCancel(Operator):
    """Stop moving and put the tree back where it was"""
    bl_idname = "arantools.tree_move_cancel"
    bl_label = "Cancel Move"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return active()

    def execute(self, context):
        _restore()
        _end()
        setattr(context.window_manager, OFFSET_PROP, (0.0, 0.0, 0.0))
        return {'FINISHED'}


# ============================================================================
# Gizmo
# ============================================================================

_AXES = ((Vector((1, 0, 0)), (1.0, 0.2, 0.32)),
         (Vector((0, 1, 0)), (0.55, 0.86, 0.0)),
         (Vector((0, 0, 1)), (0.16, 0.56, 1.0)))


def _arrow_basis(index, offset):
    # Blender adds the scalar arrow offset along its own local Z.
    base = _state["pivot"] + offset
    base[index] = _state["pivot"][index]
    rot = Vector((0, 0, 1)).rotation_difference(_AXES[index][0])
    return Matrix.Translation(base) @ rot.to_matrix().to_4x4()


def _bind_arrow(gz, wm, index):
    # Bind each scalar explicitly. An indexed vector target can leave a
    # partially initialized, white arrow at the world origin.
    def read():
        return getattr(wm, OFFSET_PROP)[index]

    def write(value):
        offset = list(getattr(wm, OFFSET_PROP))
        offset[index] = value if isinstance(value, (float, int)) else value[0]
        setattr(wm, OFFSET_PROP, offset)

    gz.target_set_handler("offset", get=read, set=write)


class ARANTOOLS_GGT_tree_move(GizmoGroup):
    bl_idname = "ARANTOOLS_GGT_tree_move"
    bl_label = "Move Tree"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'3D', 'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return active()

    def setup(self, context):
        wm = context.window_manager
        self.arrows = []
        off = _offset(context)
        for i, (_axis, color) in enumerate(_AXES):
            gz = self.gizmos.new("GIZMO_GT_arrow_3d")
            gz.matrix_basis = _arrow_basis(i, off)
            gz.draw_style = 'NORMAL'
            gz.color = color
            gz.alpha = 0.85
            gz.color_highlight = (1.0, 1.0, 1.0)
            gz.alpha_highlight = 1.0
            gz.line_width = 3.0
            gz.scale_basis = 1.4
            gz.use_draw_modal = True
            self.arrows.append(gz)
            _bind_arrow(gz, wm, i)

    def _place(self, context):
        """Each arrow adds its own axis' offset itself: give it the pivot
        plus the offset on the two other axes."""
        off = _offset(context)
        for i, gz in enumerate(self.arrows):
            gz.matrix_basis = _arrow_basis(i, off)

    def refresh(self, context):
        self._place(context)

    def draw_prepare(self, context):
        self._place(context)


# ============================================================================
# Panel
# ============================================================================

def draw_button(row):
    """The Move button (next to Recalculate / Rescale)."""
    row.operator("arantools.tree_move_start", text="Move",
                 icon='EMPTY_ARROWS')


def draw_active(layout, context):
    """While a tree is being moved the Tree panel is only this. Returns
    True when it drew."""
    if not active():
        return False
    box = layout.box()
    box.label(text=f"Moving '{_state['tree']}'", icon='EMPTY_ARROWS')
    box.row(align=True).prop(context.window_manager, MODE_PROP, expand=True)
    if getattr(context.window_manager, MODE_PROP) == 'OBJECT':
        box.label(text="Origins move with the tree.", icon='OBJECT_ORIGIN')
    else:
        box.label(text="Origins stay in place.", icon='OBJECT_ORIGIN')
    col = box.column(align=True)
    col.label(text="Drag the arrows in the viewport,")
    col.label(text="or type the offset:")
    box.prop(context.window_manager, OFFSET_PROP, text="")
    row = box.row(align=True)
    row.scale_y = 1.6
    row.operator("arantools.tree_move_apply", text="Apply",
                 icon='CHECKMARK')
    row.operator("arantools.tree_move_cancel", text="Cancel", icon='X')
    return True


# ============================================================================
# Register
# ============================================================================

@bpy.app.handlers.persistent
def _on_load(*_args):
    # Another file: whatever was being moved is gone.
    _state["tree"] = None
    _state["roots"] = []
    try:
        _to().watch_paused[0] = False
    except Exception:
        pass


classes = (ARANTOOLS_OT_TreeMoveStart, ARANTOOLS_OT_TreeMoveApply,
           ARANTOOLS_OT_TreeMoveCancel, ARANTOOLS_GGT_tree_move)


def register():
    setattr(bpy.types.WindowManager, MODE_PROP, bpy.props.EnumProperty(
        name="Move Mode", options={'SKIP_SAVE'}, default='OBJECT',
        items=[('OBJECT', "Object Mode",
                "Move the objects and origins in world space, keeping local pivots unchanged"),
               ('DATA', "Move in Place",
                "Shift geometry and wind pivots relative to fixed tree origins")]))
    setattr(bpy.types.WindowManager, OFFSET_PROP, bpy.props.FloatVectorProperty(
        name="Offset", description="How far the tree moves along world axes",
        size=3, subtype='TRANSLATION', unit='LENGTH', precision=3,
        update=_preview))
    for cls in classes:
        bpy.utils.register_class(cls)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    if _on_load not in bpy.app.handlers.undo_post:
        bpy.app.handlers.undo_post.append(_on_load)


def unregister():
    if active():
        try:
            _restore()
        except Exception:
            pass
    _state["tree"] = None
    _state["roots"] = []
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    if _on_load in bpy.app.handlers.undo_post:
        bpy.app.handlers.undo_post.remove(_on_load)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    if hasattr(bpy.types.WindowManager, OFFSET_PROP):
        delattr(bpy.types.WindowManager, OFFSET_PROP)
    if hasattr(bpy.types.WindowManager, MODE_PROP):
        delattr(bpy.types.WindowManager, MODE_PROP)
