"""
Tree Sculpt → normal map.

The artist commits to a sculpt: Start Sculpt copies the current Wood (trunk
and branches, no twigs) into `<Tree>_Sculpt`, voxel-remeshed so it has even
detail to sculpt on, and enters Sculpt Mode. Bake Sculpt ray-casts that
sculpt onto the Wood and writes a tangent-space normal map on UVMap4, the
sculpt atlas the wood generator writes (first free UV layer after the
UVMap / UVMap1-3 encoding; one island per skeleton branch, twigs and
leaves sit in a corner that is kept flat).

The sculpt stays as its own object. When the tree changes afterwards the
sculpt doesn't follow: Bake Sculpt again reprojects it onto the new Wood
(it works as long as the wood stays within Ray Distance of the sculpt),
or Start Sculpt over to drop it. The atlas layout depends on the skeleton
only, so LODs (fewer sides, less smoothness, pruned branches) use the
same map.
"""

import os

import bmesh
import bpy
import numpy as np
from bpy.types import Operator

from . import tree_wood_gen as _gen

SCULPT_OF_KEY = "arantools_sculpt_of"       # OBJECT prop on the sculpt
BAKED_SIG_KEY = "arantools_sculpt_baked_sig"   # tree prop: wood sig at bake
WOOD_SIG_KEY = "arantools_wood_sig"            # wood MESH prop (write_mesh)
NODE_TAG = "arantools_sculpt_normal"
MAX_POLYS = 6_000_000


def _tree_object():
    from . import tree_object
    return tree_object


def sculpt_of(tree):
    s = getattr(tree, "arantools_tree_sculpt", None)
    return s if _tree_object().in_scene(s) else None


def image_name(tree):
    return f"{tree.name}_SculptNormal"


def baked_image(tree):
    return bpy.data.images.get(image_name(tree))


def is_stale(tree):
    """True when the wood was rebuilt differently since the last bake."""
    wood = _tree_object().wood_of(tree)
    if wood is None or tree.get(BAKED_SIG_KEY) is None:
        return False
    return wood.data.get(WOOD_SIG_KEY) != tree.get(BAKED_SIG_KEY)


def _trunk_radius(tree, props):
    rad = tree.data.attributes.get("radius")
    r = 0.0
    if rad is not None and rad.domain == 'POINT' and len(rad.data):
        buf = np.empty(len(rad.data), dtype=np.float32)
        rad.data.foreach_get("value", buf)
        r = float(buf.max())
    if r <= 0:
        r = props.base_radius
    return max(1e-4, r * props.wood_thickness)


def _wood_without_twigs(wood):
    """Copy of the wood mesh with only trunk / branch faces (material 0)."""
    me = wood.data.copy()
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.material_index != 0],
                     context='FACES')
    bm.to_mesh(me)
    bm.free()
    return me


def _area(me):
    a = np.empty(len(me.polygons), dtype=np.float64)
    me.polygons.foreach_get("area", a)
    return float(a.sum())


def _set_visible(obj, on):
    obj.hide_viewport = False
    try:
        obj.hide_set(not on)
    except RuntimeError:
        pass


def _object_mode(context):
    obj = context.view_layer.objects.active
    if obj is not None and obj.mode != 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except RuntimeError:
            pass


def _select_only(context, objs, active):
    for o in context.view_layer.objects:
        if o.select_get():
            o.select_set(False)
    for o in objs:
        o.select_set(True)
    context.view_layer.objects.active = active


def _ctx_tree(context):
    return _tree_object().tree_of(context.active_object)


# ============================================================================
# Start Sculpt
# ============================================================================

def make_sculpt(context, tree, props):
    """Build (or replace) <Tree>_Sculpt from the current Wood.
    Returns (object, message) or (None, error)."""
    to = _tree_object()
    wood = to.wood_of(tree)
    if wood is None or not len(wood.data.polygons):
        return None, "Make the tree first (no Wood)."
    voxel = _trunk_radius(tree, props) * props.sculpt_detail
    src = _wood_without_twigs(wood)
    if not len(src.polygons):
        bpy.data.meshes.remove(src)
        return None, "The Wood has no trunk / branch faces."
    est = _area(src) / (voxel * voxel)
    if est > MAX_POLYS:
        bpy.data.meshes.remove(src)
        return None, (f"About {est / 1e6:.0f} M polygons: raise Sculpt "
                      "Detail (bigger voxels).")
    # Voxel remesh through a modifier (no operator context needed).
    tmp = bpy.data.objects.new("_arantools_sculpt_tmp", src)
    context.scene.collection.objects.link(tmp)
    try:
        m = tmp.modifiers.new("remesh", 'REMESH')
        m.mode = 'VOXEL'
        m.voxel_size = voxel
        m.adaptivity = 0.0
        m.use_smooth_shade = True
        dg = context.evaluated_depsgraph_get()
        dg.update()
        new = bpy.data.meshes.new_from_object(tmp.evaluated_get(dg),
                                              depsgraph=dg)
    finally:
        bpy.data.objects.remove(tmp)
        bpy.data.meshes.remove(src)
    name = f"{tree.name}_Sculpt"
    old = sculpt_of(tree) or getattr(tree, "arantools_tree_sculpt", None)
    if old is not None:
        old_me = old.data
        bpy.data.objects.remove(old)
        if old_me is not None and old_me.users == 0:
            bpy.data.meshes.remove(old_me)
    new.name = name
    obj = bpy.data.objects.new(name, new)
    for c in wood.users_collection:
        c.objects.link(obj)
    obj.parent = wood.parent
    obj.matrix_parent_inverse = wood.matrix_parent_inverse.copy()
    obj.matrix_basis = wood.matrix_basis.copy()
    obj.hide_render = True
    obj[SCULPT_OF_KEY] = tree
    tree.arantools_tree_sculpt = obj
    return obj, f"Sculpt copy: {len(new.polygons):,} faces."


class ARANTOOLS_OT_TreeSculptStart(Operator):
    """Copy the Wood (trunk and branches, no twigs) into a sculpt object
with even detail and enter Sculpt Mode. Bake Sculpt then turns it into a
normal map on UVMap4. Replaces an existing sculpt"""
    bl_idname = "arantools.tree_sculpt_start"
    bl_label = "Start Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and _tree_object().wood_of(t) is not None

    def invoke(self, context, event):
        if sculpt_of(_ctx_tree(context)) is not None:
            return context.window_manager.invoke_confirm(
                self, event, title="Replace the existing sculpt?",
                message="The current sculpt is deleted and a fresh copy of "
                        "the Wood is made.", confirm_text="Replace")
        return self.execute(context)

    def execute(self, context):
        tree = _ctx_tree(context)
        props = context.scene.arantools_tree_branch
        _object_mode(context)
        obj, msg = make_sculpt(context, tree, props)
        if obj is None:
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        wood = _tree_object().wood_of(tree)
        _set_visible(wood, False)
        _set_visible(obj, True)
        _select_only(context, [obj], obj)
        try:
            bpy.ops.object.mode_set(mode='SCULPT')
        except RuntimeError:
            pass
        self.report({'INFO'}, msg)
        return {'FINISHED'}


# ============================================================================
# Bake
# ============================================================================

def _flat_corner(img, frac):
    """Reset the dump corner (twigs, hidden caps, leaves) to a flat normal."""
    w, h = img.size
    n = max(1, int(frac * w))
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)
    px[:n, :n] = (0.5, 0.5, 1.0, 1.0)
    img.pixels.foreach_set(px.ravel())


def _save_image(img):
    """Next to the .blend (textures/), else packed into it."""
    if bpy.data.filepath:
        path = bpy.path.abspath(f"//textures/{img.name}.png")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        img.filepath_raw = path
        img.file_format = 'PNG'
        img.save()
        return path
    img.pack()
    return None


def _wire_material(tree, img, directx):
    """Preview: Image (UVMap4) → Normal Map → Principled on the Trunk
    material (made as <Tree>_Bark when none is picked). Our nodes are
    tagged and replaced on every bake."""
    mat = getattr(tree, "arantools_mat_trunk", None)
    if mat is None:
        mat = bpy.data.materials.get(f"{tree.name}_Bark") \
            or bpy.data.materials.new(f"{tree.name}_Bark")
        tree.arantools_mat_trunk = mat      # update puts it on the wood
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        out = next((n for n in nodes if n.type == 'OUTPUT_MATERIAL'), None) \
            or nodes.new('ShaderNodeOutputMaterial')
        bsdf = nodes.new('ShaderNodeBsdfPrincipled')
        bsdf.location = (out.location.x - 300, out.location.y)
        links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    for n in list(nodes):
        if n.get(NODE_TAG):
            nodes.remove(n)
    x, y = bsdf.location.x, bsdf.location.y - 420

    def node(kind, dx, dy=0):
        n = nodes.new(kind)
        n[NODE_TAG] = 1
        n.location = (x + dx, y + dy)
        return n
    uv = node('ShaderNodeUVMap', -1100)
    uv.uv_map = _gen.SCULPT_UV
    tex = node('ShaderNodeTexImage', -900)
    tex.image = img
    tex.label = "Sculpt Normal (UVMap4)"
    nm = node('ShaderNodeNormalMap', -250)
    nm.space = 'TANGENT'
    nm.uv_map = _gen.SCULPT_UV
    links.new(uv.outputs['UV'], tex.inputs['Vector'])
    col = tex.outputs['Color']
    if directx:      # saved DirectX: flip green back for Blender
        sep = node('ShaderNodeSeparateColor', -600)
        inv = node('ShaderNodeMath', -450, -150)
        inv.operation = 'SUBTRACT'
        inv.inputs[0].default_value = 1.0
        comb = node('ShaderNodeCombineColor', -400)
        links.new(col, sep.inputs['Color'])
        links.new(sep.outputs['Red'], comb.inputs['Red'])
        links.new(sep.outputs['Green'], inv.inputs[1])
        links.new(inv.outputs['Value'], comb.inputs['Green'])
        links.new(sep.outputs['Blue'], comb.inputs['Blue'])
        col = comb.outputs['Color']
    links.new(col, nm.inputs['Color'])
    links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
    return mat


def _make_cage(context, me, d):
    """Cage for the bake: the low pushed out along its normals by Ray
    Distance, but never more than ~a branch radius (a fixed distance on a
    thin branch shoots rays into its neighbours / parent → speckles)."""
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    nrm = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("normal", nrm)
    off = np.full(n, d, dtype=np.float64)
    ra = me.attributes.get("radius")
    if ra is not None and ra.domain == 'POINT':
        r = np.empty(n, dtype=np.float32)
        ra.data.foreach_get("value", r)
        off = np.minimum(off, np.maximum(r * 0.6, d * 0.05))
    cm = me.copy()
    cm.vertices.foreach_set(
        "co", (co.reshape(-1, 3) + nrm.reshape(-1, 3) * off[:, None]).ravel())
    cm.update()
    cage = bpy.data.objects.new("_arantools_sculpt_cage", cm)
    context.scene.collection.objects.link(cage)
    return cage


def bake(context, tree, props):
    """Bake the sculpt onto the Wood's UVMap4. Returns (ok, message)."""
    from . import baking as _bk
    to = _tree_object()
    wood, sculpt = to.wood_of(tree), sculpt_of(tree)
    if wood is None:
        return False, "No Wood: make the tree first."
    if sculpt is None:
        return False, "No sculpt: click Start Sculpt first."
    if wood.data.uv_layers.get(_gen.SCULPT_UV) is None:
        return False, "The Wood has no UVMap4: click Recalculate."
    _object_mode(context)
    res = int(props.sculpt_res)
    img, _new = _bk._get_or_create_image(image_name(tree), res)
    _bk._fill_image(img, (0.5, 0.5, 1.0, 1.0))

    # Temp low: copy of the wood with a bake-only material (the artist's
    # materials are never touched by the bake itself).
    me = wood.data.copy()
    lay = me.uv_layers[_gen.SCULPT_UV]
    me.uv_layers.active = lay
    lay.active_render = True
    me.materials.clear()
    mat = bpy.data.materials.new("_arantools_sculpt_bake")
    mat.use_nodes = True
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    tex.image = img
    mat.node_tree.nodes.active = tex
    me.materials.append(mat)
    low = bpy.data.objects.new("_arantools_sculpt_low", me)
    context.scene.collection.objects.link(low)
    low.matrix_world = wood.matrix_world.copy()
    d = _trunk_radius(tree, props) * props.sculpt_ray
    cage = _make_cage(context, me, d)
    cage.matrix_world = wood.matrix_world.copy()
    cage.hide_render = True

    scene = context.scene
    r, cy, bk = scene.render, scene.cycles, scene.render.bake
    saved = {
        "engine": r.engine, "samples": cy.samples,
        "s2a": bk.use_selected_to_active, "cage": bk.use_cage,
        "ext": bk.cage_extrusion, "ray": bk.max_ray_distance,
        "space": bk.normal_space, "margin": bk.margin,
        "target": bk.target, "clear": bk.use_clear,
        "cage_obj": bk.cage_object,
    }
    vis = (sculpt.hide_get(), sculpt.hide_viewport, sculpt.hide_select)
    sel = [o for o in context.view_layer.objects if o.select_get()]
    act = context.view_layer.objects.active
    try:
        r.engine = 'CYCLES'
        cy.samples = 1
        bk.use_selected_to_active = True
        bk.use_cage = True
        bk.cage_object = cage
        bk.cage_extrusion = 0.0
        bk.max_ray_distance = d * 2.0
        bk.normal_space = 'TANGENT'
        bk.margin = max(4, res // 128)
        bk.target = 'IMAGE_TEXTURES'
        bk.use_clear = False
        sculpt.hide_viewport = False
        sculpt.hide_select = False
        sculpt.hide_set(False)
        _select_only(context, [sculpt, low], low)
        bpy.ops.object.bake(type='NORMAL')
    except RuntimeError as e:
        return False, f"Bake failed: {e}"
    finally:
        r.engine = saved["engine"]
        cy.samples = saved["samples"]
        bk.use_selected_to_active = saved["s2a"]
        bk.use_cage = saved["cage"]
        bk.cage_extrusion = saved["ext"]
        bk.max_ray_distance = saved["ray"]
        bk.normal_space = saved["space"]
        bk.margin = saved["margin"]
        bk.target = saved["target"]
        bk.use_clear = saved["clear"]
        bk.cage_object = saved["cage_obj"]
        cage_me = cage.data
        bpy.data.objects.remove(cage)
        bpy.data.meshes.remove(cage_me)
        bpy.data.objects.remove(low)
        bpy.data.meshes.remove(me)
        bpy.data.materials.remove(mat)
        sculpt.hide_set(vis[0])
        sculpt.hide_viewport, sculpt.hide_select = vis[1], vis[2]
        _select_only(context, [o for o in sel if o.name in
                               context.view_layer.objects], act)

    _flat_corner(img, _gen.ATLAS_START * 0.9)
    if props.sculpt_flip_green:
        _bk._flip_green_channel(img)
    img.update()
    path = _save_image(img)
    _wire_material(tree, img, props.sculpt_flip_green)
    tree[BAKED_SIG_KEY] = wood.data.get(WOOD_SIG_KEY, "")
    where = os.path.basename(path) if path else "packed in the .blend"
    return True, f"Baked {res}×{res} normal map ({where})."


class ARANTOOLS_OT_TreeSculptBake(Operator):
    """Bake the sculpt onto the Wood as a tangent-space normal map on
UVMap4 (Cycles). Run it again after the tree changed to reproject the
sculpt onto the new Wood"""
    bl_idname = "arantools.tree_sculpt_bake"
    bl_label = "Bake Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def execute(self, context):
        tree = _ctx_tree(context)
        props = context.scene.arantools_tree_branch
        ok, msg = bake(context, tree, props)
        if not ok:
            self.report({'ERROR'}, msg)
            return {'CANCELLED'}
        wood, sculpt = _tree_object().wood_of(tree), sculpt_of(tree)
        _set_visible(sculpt, False)
        _set_visible(wood, True)
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSculptToggle(Operator):
    """Show the sculpt (and sculpt it) or show the Wood"""
    bl_idname = "arantools.tree_sculpt_toggle"
    bl_label = "Show Sculpt / Wood"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def execute(self, context):
        tree = _ctx_tree(context)
        wood, sculpt = _tree_object().wood_of(tree), sculpt_of(tree)
        _object_mode(context)
        show_sculpt = not sculpt.visible_get()
        _set_visible(sculpt, show_sculpt)
        if wood is not None:
            _set_visible(wood, not show_sculpt)
        if show_sculpt:
            _select_only(context, [sculpt], sculpt)
            try:
                bpy.ops.object.mode_set(mode='SCULPT')
            except RuntimeError:
                pass
        elif wood is not None:
            _select_only(context, [wood], wood)
        return {'FINISHED'}


class ARANTOOLS_OT_TreeSculptRemove(Operator):
    """Delete the sculpt object (the baked normal map image stays)"""
    bl_idname = "arantools.tree_sculpt_remove"
    bl_label = "Delete Sculpt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        t = _ctx_tree(context)
        return t is not None and sculpt_of(t) is not None

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Delete the sculpt?",
            message="The sculpted mesh is deleted; the baked map stays.",
            confirm_text="Delete")

    def execute(self, context):
        tree = _ctx_tree(context)
        _object_mode(context)
        s = sculpt_of(tree)
        me = s.data
        bpy.data.objects.remove(s)
        if me.users == 0:
            bpy.data.meshes.remove(me)
        tree.arantools_tree_sculpt = None
        wood = _tree_object().wood_of(tree)
        if wood is not None:
            _set_visible(wood, True)
        return {'FINISHED'}


# ============================================================================
# Panel
# ============================================================================

def draw_sculpt(layout, tree, props):
    """The Wood tab's Sculpt block."""
    s = sculpt_of(tree)
    col = layout.column(align=True)
    if s is None:
        col.prop(props, "sculpt_detail")
        row = col.row()
        row.scale_y = 1.3
        row.operator("arantools.tree_sculpt_start", icon='SCULPTMODE_HLT')
        layout.label(text="Copies the Wood (no twigs) to sculpt on.",
                     icon='INFO')
    else:
        row = col.row(align=True)
        row.operator("arantools.tree_sculpt_toggle",
                     text="Show Wood" if s.visible_get() else "Show Sculpt",
                     icon='HIDE_OFF')
        row.operator("arantools.tree_sculpt_remove", text="", icon='TRASH')
        sub = col.row(align=True)
        sub.prop(props, "sculpt_detail")
        sub.operator("arantools.tree_sculpt_start", text="",
                     icon='FILE_REFRESH')
    col = layout.column(align=True)
    col.prop(props, "sculpt_res")
    col.prop(props, "sculpt_ray")
    col.prop(props, "sculpt_flip_green")
    row = layout.row()
    row.scale_y = 1.3
    row.enabled = s is not None
    stale = is_stale(tree)
    row.alert = stale
    row.operator("arantools.tree_sculpt_bake",
                 text="Rebake (reproject)" if stale or baked_image(tree)
                 else "Bake Sculpt", icon='RENDER_STILL')
    if stale:
        layout.label(text="Wood changed since the bake.", icon='ERROR')
    img = baked_image(tree)
    if img is not None:
        layout.label(text=f"{img.name} → UVMap4", icon='IMAGE_DATA')


classes = (
    ARANTOOLS_OT_TreeSculptStart,
    ARANTOOLS_OT_TreeSculptBake,
    ARANTOOLS_OT_TreeSculptToggle,
    ARANTOOLS_OT_TreeSculptRemove,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Object.arantools_tree_sculpt = bpy.props.PointerProperty(
        name="Sculpt Object",
        description="The sculpted copy of this tree's Wood",
        type=bpy.types.Object,
    )


def unregister():
    del bpy.types.Object.arantools_tree_sculpt
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
