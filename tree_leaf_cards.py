"""Leaf Card Shapes: the artist's own card meshes and UVs for the leaves.

Same idea as the feather tool's "Feather Cards Collection": the tree gets
a collection (`tree.arantools_tree_leaf_cards`, `<Tree>_LeafCards`) and
every mesh object in it is one card shape the leaf generator can pick.

- A card's UVs are its AREA of the leaf texture (edit them in the UV
  Editor like any mesh). One card per area of an atlas; New Card Shape
  can cut the texture into a columns × rows grid to start from.
- A card's DIRECTION is its Tip Axis (`obj.arantools_card_axis`): the
  object axis that runs base → tip. The object's origin is where the card
  is attached (the stem). An arrow in the viewport shows it. "Turn UV"
  turns the texture a quarter inside the card's area instead, for an area
  that was drawn sideways in the texture.
- `obj.arantools_card_weight` = how often the card is picked.

The generator side is `tree_leaves_gen.card_templates` / `card_topology`:
every quad of a leaf (crossed cards, sprays) picks its own card; the
longest card is Card Scale long and the others keep their relative size.
With no collection, or an empty one, the built-in square card (UV 0–1) is
used and nothing changes.

Live updates: `signature(tree)` is part of the watcher's card signature,
and the watcher flushes a card that is in Edit Mode, so moving UVs or
vertices of a card redraws the leaves while you work.
"""

import bpy
import bmesh
import numpy as np

from . import tree_leaves_gen as _lg

CARDS_OF_KEY = "arantools_cards_of"      # on the collection → skeleton
_HANDLER_KEY = "arantools_leaf_card_overlay"
_ARROW = (1.0, 0.75, 0.1, 0.95)

AXIS_ITEMS = [
    ('+X', "+X", "The card's tip points along the object's +X"),
    ('-X', "-X", "The card's tip points along the object's -X"),
    ('+Y', "+Y", "The card's tip points along the object's +Y"),
    ('-Y', "-Y", "The card's tip points along the object's -Y"),
    ('+Z', "+Z", "The card's tip points along the object's +Z"),
    ('-Z', "-Z", "The card's tip points along the object's -Z"),
]


def _to():
    from . import tree_object      # late: tree_object imports this module
    return tree_object


# ============================================================================
# Lookup (safe from draw)
# ============================================================================

def collection_of(tree):
    c = getattr(tree, "arantools_tree_leaf_cards", None)
    try:
        return c if c is not None and c.name in bpy.data.collections \
            else None
    except ReferenceError:
        return None


def _is_part(obj):
    """A generated / helper object of a tree (never a card shape)."""
    to = _to()
    if to.is_tree(obj):
        return True
    return any(k in obj.keys() for k in (
        to.WOOD_OF_KEY, _lg.LEAVES_OF_KEY, _lg.VOLUME_OF_KEY,
        to.GUIDES_OF_KEY, to.LEAFDEBUG_OF_KEY, to.WOODVIEW_OF_KEY,
        to.NORMALS_OF_KEY))


def card_objects(tree):
    """The card shape objects of a tree, by name."""
    c = collection_of(tree)
    if c is None:
        return []
    return sorted((o for o in c.all_objects
                   if o.type == 'MESH' and not _is_part(o)),
                  key=lambda o: o.name)


def tree_of_card(obj):
    """The tree a card shape belongs to, or None."""
    to = _to()
    try:
        colls = obj.users_collection
    except (AttributeError, ReferenceError):
        return None
    for c in colls:
        sk = c.get(CARDS_OF_KEY)
        if sk is not None and to.is_tree(sk) \
                and getattr(sk, "arantools_tree_leaf_cards", None) == c \
                and obj.type == 'MESH' and not _is_part(obj):
            return sk
    return None


def _mesh_axis(tree, ob):
    axis = tree.arantools_leaf_mesh_axis
    if axis != 'AUTO':
        return axis
    if ob.is_property_set("arantools_card_axis"):
        return ob.arantools_card_axis
    # Prefer the longest local dimension and point away from the stem.
    bounds = np.asarray(ob.bound_box) * np.asarray(ob.scale)
    lo, hi = bounds.min(axis=0), bounds.max(axis=0)
    i = max((1, 2, 0), key=lambda k: hi[k] - lo[k])
    return ('-' if abs(lo[i]) > abs(hi[i]) else '+') + 'XYZ'[i]


def sources(tree):
    """What tree_leaves_gen.card_templates() needs."""
    ob = tree.arantools_leaf_card_mesh
    if ob is not None:
        return [(ob.data, tuple(ob.scale), _mesh_axis(tree, ob), 1.0)]
    return [(o.data, tuple(o.scale), o.arantools_card_axis,
             o.arantools_card_weight) for o in card_objects(tree)]


def templates(tree):
    src = sources(tree)
    return _lg.card_templates(src) if src else None


def face_materials(ob):
    """Source polygon order, including object-level material overrides."""
    slots = [slot.material for slot in ob.material_slots]
    return tuple(slots[f.material_index] if f.material_index < len(slots)
                 else None for f in ob.data.polygons)


def signature(tree):
    """Changes whenever a card shape, its UVs or its settings change."""
    out = []
    direct = tree.arantools_leaf_card_mesh
    if direct:
        out.append(('MESH', tree.arantools_leaf_mesh_axis,
                    tree.arantools_use_card_material,
                    tuple(getattr(m, 'session_uid', 0) for m in face_materials(direct))
                    if tree.arantools_use_card_material else ()))
    for o in ([direct] if direct else card_objects(tree)):
        me = o.data
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        lv = np.empty(len(me.loops), dtype=np.int32)
        me.loops.foreach_get("vertex_index", lv)
        uv = np.zeros(len(me.loops) * 2, dtype=np.float32)
        layer = me.uv_layers.active
        if layer is not None and len(layer.uv) == len(me.loops):
            layer.uv.foreach_get("vector", uv)
        out.append((o.name, o.arantools_card_axis,
                    round(o.arantools_card_weight, 5), tuple(o.scale),
                    len(me.polygons), hash(co.tobytes()),
                    hash(lv.tobytes()), hash(uv.tobytes())))
    return tuple(out)


def editing_card(tree, active):
    """True when `active` is one of the tree's cards in Edit Mode."""
    return (active is not None and active.mode == 'EDIT'
            and active.type == 'MESH' and tree_of_card(active) == tree)


# ============================================================================
# Card geometry helpers
# ============================================================================

def _axis_vec(key):
    i, sign = _lg.CARD_AXES.get(key, _lg.CARD_AXES['+Y'])
    v = [0.0, 0.0, 0.0]
    v[i] = sign
    return i, v


def _image_aspect(mat):
    """Width / height of the first image texture of a material (1 if
    there is none)."""
    try:
        if mat is not None and mat.node_tree is not None:
            for n in mat.node_tree.nodes:
                img = getattr(n, "image", None)
                if n.type == 'TEX_IMAGE' and img is not None \
                        and img.size[0] > 0 and img.size[1] > 0:
                    return img.size[0] / img.size[1]
    except (AttributeError, ReferenceError):
        pass
    return 1.0


def _card_size(tree, props):
    """Roughly the size a leaf card has on this tree (so a new card shape
    is easy to see next to it)."""
    to = _to()
    unit = 1.0
    lv = to.leaves_obj_of(tree)
    if lv is not None and getattr(props, "leaf_fit_tree", False) \
            and "arantools_leaf_size" in lv.keys():
        unit = max(1e-6, float(lv["arantools_leaf_size"]) / _lg.REF_SIZE)
    return max(1e-4, float(getattr(props, "leaf_card_scale", 1.0)) * unit)


def ensure_collection(tree):
    c = collection_of(tree)
    if c is None:
        c = bpy.data.collections.new(f"{tree.name}_LeafCards")
        parents = list(tree.users_collection) or \
            [bpy.context.scene.collection]
        parents[0].children.link(c)
        tree.arantools_tree_leaf_cards = c
    c[CARDS_OF_KEY] = tree
    return c


def _cards_update(self, context):
    """A collection was picked on the tree: mark it as this tree's."""
    to = _to()
    if not to.is_tree(self):
        return
    for c in bpy.data.collections:
        if c.get(CARDS_OF_KEY) == self and c != self.arantools_tree_leaf_cards:
            del c[CARDS_OF_KEY]
    c = self.arantools_tree_leaf_cards
    if c is not None:
        c[CARDS_OF_KEY] = self


# ============================================================================
# Operators
# ============================================================================

class ARANTOOLS_OT_tree_leaf_card_add(bpy.types.Operator):
    bl_idname = "arantools.tree_leaf_card_add"
    bl_label = "New Card Shape"
    bl_description = (
        "Add a leaf card you can edit: its mesh is the card's shape, its "
        "UVs are the area of the leaf texture it shows (UV Editor), its "
        "origin is where it is attached. With Columns / Rows the texture "
        "is cut into a grid, one card per cell. The leaves pick between "
        "all the cards of the tree")
    bl_options = {'REGISTER', 'UNDO'}

    columns: bpy.props.IntProperty(
        name="Columns", description="Cut the texture into this many "
        "columns, one card each", default=1, min=1, soft_max=8)
    rows: bpy.props.IntProperty(
        name="Rows", description="Cut the texture into this many rows, "
        "one card each", default=1, min=1, soft_max=8)
    bounds: bpy.props.FloatVectorProperty(
        size=4, default=(0, 0, 1, 1), options={'HIDDEN', 'SKIP_SAVE'})
    image_aspect: bpy.props.FloatProperty(default=0, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' \
            and _to().tree_of(context.active_object) is not None

    def execute(self, context):
        to = _to()
        tree = to.tree_of(context.active_object)
        if tree is None:
            return {'CANCELLED'}
        props = context.scene.arantools_tree_branch
        coll = ensure_collection(tree)
        mat = getattr(tree, "arantools_mat_leaves", None)
        h = _card_size(tree, props)
        img = self.image_aspect or _image_aspect(mat)
        mw = tree.matrix_world
        xs = [(mw @ _vec(c)).x for c in tree.bound_box]
        x = max(xs) + h
        # Next to the cards that are already there.
        for o in card_objects(tree):
            x = max(x, o.matrix_world.translation.x + o.dimensions.x + h * 0.2)
        base = mw.translation
        made = []
        cols, rows = max(1, self.columns), max(1, self.rows)
        left, bottom, right, top = self.bounds
        if right <= left or top <= bottom:
            return {'CANCELLED'}
        du, dv = (right - left) / cols, (top - bottom) / rows
        for r in range(rows):
            for c in range(cols):
                u0, u1 = left + c * du, left + (c + 1) * du
                v1, v0 = top - r * dv, top - (r + 1) * dv
                w = h * (u1 - u0) / (v1 - v0) * img
                name = f"{tree.name}_LeafCard"
                me = bpy.data.meshes.new(name)
                me.from_pydata(((-w / 2, 0, 0), (w / 2, 0, 0),
                                (w / 2, 0, h), (-w / 2, 0, h)), (),
                               ((0, 1, 2, 3),))
                layer = me.uv_layers.new(name="UVMap")
                layer.uv.foreach_set(
                    "vector", (u0, v0, u1, v0, u1, v1, u0, v1))
                if mat is not None:
                    me.materials.append(mat)
                me.update()
                ob = bpy.data.objects.new(name, me)
                coll.objects.link(ob)
                ob.arantools_card_axis = '+Z'
                ob.location = (x + w / 2, base.y, base.z)
                x += w + h * 0.2
                made.append(ob)
        for o in context.selected_objects:
            o.select_set(False)
        for ob in made:
            try:
                ob.select_set(True)
            except RuntimeError:
                pass
        if made and made[0].name in context.view_layer.objects:
            context.view_layer.objects.active = made[0]
        if not to.rebuild_leaves_only(tree, props):
            self.report({'INFO'}, "Card added. Pick a leaf volume to see it "
                        "on the tree")
        to.remember(tree, props)
        return {'FINISHED'}

    def invoke(self, context, event):
        return self.execute(context)


def _vec(c):
    from mathutils import Vector
    return Vector(c)


class ARANTOOLS_OT_tree_leaf_card_select(bpy.types.Operator):
    bl_idname = "arantools.tree_leaf_card_select"
    bl_label = "Select Card Shape"
    bl_description = ("Select this card shape. Then Tab into Edit Mode to "
                      "change its shape, or open the UV Editor to move its "
                      "area on the leaf texture")
    bl_options = {'REGISTER', 'UNDO'}

    card: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        ob = bpy.data.objects.get(self.card)
        if ob is None or ob.name not in context.view_layer.objects:
            self.report({'WARNING'}, "That card is not in this view layer")
            return {'CANCELLED'}
        for o in context.selected_objects:
            o.select_set(False)
        try:
            ob.hide_set(False)
            ob.select_set(True)
        except RuntimeError:
            self.report({'WARNING'}, "Can't select it: its collection is "
                        "hidden")
            return {'CANCELLED'}
        context.view_layer.objects.active = ob
        return {'FINISHED'}


def turn_uv(mesh_obj):
    """Turn the texture a quarter inside the card's UV area: the area
    (bounding box of the UVs) stays, what was at its right ends up at its
    top. Works in Object and Edit Mode."""
    me = mesh_obj.data
    edit = mesh_obj.mode == 'EDIT'
    bm = bmesh.from_edit_mesh(me) if edit else bmesh.new()
    if not edit:
        bm.from_mesh(me)
    uvl = bm.loops.layers.uv.active
    if uvl is None or not bm.faces:
        if not edit:
            bm.free()
        return False
    loops = [lp for f in bm.faces for lp in f.loops]
    us = [lp[uvl].uv.x for lp in loops]
    vs = [lp[uvl].uv.y for lp in loops]
    u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
    du, dv = u1 - u0, v1 - v0
    if du > 1e-9 and dv > 1e-9:
        for lp in loops:
            a = (lp[uvl].uv.x - u0) / du
            b = (lp[uvl].uv.y - v0) / dv
            lp[uvl].uv = (u0 + (1.0 - b) * du, v0 + a * dv)
    if edit:
        bmesh.update_edit_mesh(me)
    else:
        bm.to_mesh(me)
        bm.free()
        me.update()
    return True


class ARANTOOLS_OT_tree_leaf_card_turn_uv(bpy.types.Operator):
    bl_idname = "arantools.tree_leaf_card_turn_uv"
    bl_label = "Turn UV 90°"
    bl_description = ("Turn the texture a quarter inside this card's area "
                      "(for a leaf drawn sideways or upside down in the "
                      "texture). The area itself stays where it is")
    bl_options = {'REGISTER', 'UNDO'}

    card: bpy.props.StringProperty()

    def execute(self, context):
        ob = bpy.data.objects.get(self.card)
        if ob is None or ob.type != 'MESH':
            return {'CANCELLED'}
        if not turn_uv(ob):
            self.report({'WARNING'}, "This card has no UV map")
            return {'CANCELLED'}
        to = _to()
        tree = tree_of_card(ob)
        if tree is not None and context.mode == 'OBJECT':
            props = context.scene.arantools_tree_branch
            to.rebuild_leaves_only(tree, props)
            to.remember(tree, props)
        return {'FINISHED'}


class ARANTOOLS_OT_tree_leaf_card_remove(bpy.types.Operator):
    bl_idname = "arantools.tree_leaf_card_remove"
    bl_label = "Remove Card Shape"
    bl_description = "Delete this card shape; the leaves stop using it"
    bl_options = {'REGISTER', 'UNDO'}

    card: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        ob = bpy.data.objects.get(self.card)
        if ob is None:
            return {'CANCELLED'}
        to = _to()
        tree = tree_of_card(ob)
        if tree is None:
            return {'CANCELLED'}
        me = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)
        props = context.scene.arantools_tree_branch
        if to.in_scene(tree):
            vl = context.view_layer
            if vl.objects.active is None:
                vl.objects.active = tree
                try:
                    tree.select_set(True)
                except RuntimeError:
                    pass
            to.rebuild_leaves_only(tree, props)
            to.remember(tree, props)
        return {'FINISHED'}


# ============================================================================
# Panel block
# ============================================================================

def draw_block(layout, tree, props, context):
    """Body of the Leaves tab's "Card Shapes & UVs" block."""
    layout.prop(tree, "arantools_leaf_card_mesh", text="Card Mesh")
    source = tree.arantools_leaf_card_mesh
    if source:
        layout.prop(tree, "arantools_leaf_mesh_axis", text="Tip Axis")
        layout.prop(tree, "arantools_use_card_material")
        if not source.data.uv_layers.active:
            layout.label(text="Source has no UV map", icon='ERROR')
        if tree.arantools_use_card_material and not any(face_materials(source)):
            layout.label(text="Using tree leaf material", icon='INFO')
        layout.label(text="Clear Card Mesh to use the collection.", icon='INFO')
        return
    if context.area is None or context.area.type != 'IMAGE_EDITOR':
        layout.operator("arantools.leaf_atlas_open", icon='IMAGE_DATA')
    layout.prop(tree, "arantools_tree_leaf_cards", text="Collection")
    wm = context.window_manager
    row = layout.row(align=True)
    row.prop(wm, "arantools_card_columns")
    row.prop(wm, "arantools_card_rows")
    cols, rows = wm.arantools_card_columns, wm.arantools_card_rows
    label = "New Card" if cols * rows == 1 else f"Add {cols * rows} Cards from UV Grid"
    op = layout.operator("arantools.tree_leaf_card_add", text=label, icon='ADD')
    op.columns, op.rows = cols, rows
    cards = card_objects(tree)
    if not cards:
        col = layout.column(align=True)
        col.label(text="No card shapes: the square card is used.",
                  icon='INFO')
        col.label(text="One editable card per UV grid cell.")
        return
    active = context.active_object
    col = layout.column(align=True)
    col.template_list("ARANTOOLS_UL_leaf_cards", tree.name, collection_of(tree),
                      "all_objects", wm, "arantools_leaf_card_index", rows=4)
    if active in cards:
        col.prop(active, "arantools_card_axis")
        col.prop(active, "arantools_card_weight")
    layout.prop(context.window_manager, "arantools_card_arrows")
    col = layout.column(align=True)
    col.label(text="Edit a card (Tab) or its UVs: leaves follow.",
              icon='INFO')
    col.label(text="Origin = where it attaches. Arrow = base to tip.")
    col.label(text="Card Aspect is not used: the shape is the mesh.")


# ============================================================================
# Direction arrows (viewport overlay)
# ============================================================================

def _arrow_lines(ob):
    """World-space line segments of a card's base → tip arrow."""
    from mathutils import Vector
    me = ob.data
    if not len(me.vertices):
        return []
    ti, t = _axis_vec(ob.arantools_card_axis)
    bb = [Vector(c) for c in ob.bound_box]
    lo = min(c[ti] for c in bb)
    hi = max(c[ti] for c in bb)
    sign = t[ti]
    tip_d = hi if sign > 0 else -lo        # how far the tip is, from 0
    base_d = min(0.0, lo if sign > 0 else -hi)
    if tip_d - base_d < 1e-9:
        return []
    # Side axis: the wider of the two others.
    rest = [i for i in (0, 1, 2) if i != ti]
    ext = [max(c[i] for c in bb) - min(c[i] for c in bb) for i in rest]
    si = rest[0] if ext[0] >= ext[1] else rest[1]
    mid = 0.5 * (max(c[si] for c in bb) + min(c[si] for c in bb))
    tv = Vector(t)
    sv = Vector([1.0 if i == si else 0.0 for i in range(3)])
    length = tip_d - base_d
    a = tv * base_d
    b = tv * tip_d
    head = length * 0.18
    pts = [a, b, b, b - tv * head + sv * head * 0.6,
           b, b - tv * head - sv * head * 0.6,
           # the base: a short bar across the stem
           a - sv * head * 0.6, a + sv * head * 0.6]
    off = sv * mid * 0.0
    mw = ob.matrix_world
    return [mw @ (p + off) for p in pts]


def _draw_overlay():
    try:
        _draw_overlay_impl()
    except Exception as e:      # never break the viewport
        print("arantools leaf card overlay:", e)


def _draw_overlay_impl():
    context = bpy.context
    wm = context.window_manager
    if not getattr(wm, "arantools_card_arrows", False):
        return
    active = context.active_object
    if active is None:
        return
    to = _to()
    tree = to.tree_of(active)
    if tree is None or collection_of(tree) is None:
        return
    pts = []
    for ob in card_objects(tree):
        try:
            if not ob.visible_get():
                continue
        except RuntimeError:
            continue
        pts.extend(_arrow_lines(ob))
    if not pts:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader
    region = context.region
    shader = None
    for name in ('POLYLINE_UNIFORM_COLOR', 'UNIFORM_COLOR'):
        try:
            shader = gpu.shader.from_builtin(name)
            poly = name.startswith('POLYLINE')
            break
        except Exception:
            continue
    if shader is None:
        return
    batch = batch_for_shader(shader, 'LINES',
                             {"pos": [tuple(p) for p in pts]})
    was = (gpu.state.blend_get(), gpu.state.depth_test_get())
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    try:
        shader.bind()
        if poly:
            shader.uniform_float(
                "viewportSize", (float(region.width), float(region.height)))
            shader.uniform_float("lineWidth", 3.0)
        shader.uniform_float("color", _ARROW)
        batch.draw(shader)
    finally:
        gpu.state.blend_set(was[0])
        gpu.state.depth_test_set(was[1])


def _install_overlay():
    _remove_overlay()
    if bpy.app.background:
        return
    h = bpy.types.SpaceView3D.draw_handler_add(
        _draw_overlay, (), 'WINDOW', 'POST_VIEW')
    bpy.app.driver_namespace[_HANDLER_KEY] = h


def _remove_overlay():
    h = bpy.app.driver_namespace.pop(_HANDLER_KEY, None)
    if h is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
        except (ValueError, RuntimeError):
            pass


# ============================================================================
# Registration
# ============================================================================

classes = (
    ARANTOOLS_OT_tree_leaf_card_add,
    ARANTOOLS_OT_tree_leaf_card_select,
    ARANTOOLS_OT_tree_leaf_card_turn_uv,
    ARANTOOLS_OT_tree_leaf_card_remove,
)


def _redraw(self, context):
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'IMAGE_EDITOR'}:
                area.tag_redraw()


def register():
    from . import tree_leaf_editor
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.arantools_leaf_card_mesh = bpy.props.PointerProperty(
        name="Card Mesh", type=bpy.types.Object,
        description="Use this mesh and its active UV map instead of the card collection. Clear to restore the collection or default quad",
        poll=lambda self, ob: ob != self and ob.type == 'MESH'
        and bool(ob.data.polygons) and not _is_part(ob))
    bpy.types.Object.arantools_leaf_mesh_axis = bpy.props.EnumProperty(
        name="Tip Axis", items=[('AUTO', "Auto", "Use the card's tip setting or its longest local axis")] + AXIS_ITEMS, default='AUTO',
        description="Local direction from the card origin toward its tip")
    bpy.types.Object.arantools_use_card_material = bpy.props.BoolProperty(
        name="Use Card Material", default=True,
        description="Use the material assigned to each card face, falling back to the tree leaf material")
    bpy.types.Object.arantools_tree_leaf_cards = bpy.props.PointerProperty(
        name="Card Shapes",
        description="Collection of leaf card meshes. Every mesh in it is "
                    "a card the leaves can use: its shape, and its UVs as "
                    "the area of the leaf texture (like the feather "
                    "tool's cards collection). Empty = the square card",
        type=bpy.types.Collection, update=_cards_update)
    bpy.types.Object.arantools_card_axis = bpy.props.EnumProperty(
        name="Tip Axis",
        description="Leaf card: which way this card runs from its base "
                    "(the stem, at the object's origin) to its tip",
        items=AXIS_ITEMS, default='+Y')
    bpy.types.Object.arantools_card_weight = bpy.props.FloatProperty(
        name="Weight",
        description="Leaf card: how often this card is picked compared "
                    "with the others (0 = never)",
        default=1.0, min=0.0, soft_max=10.0)
    bpy.types.WindowManager.arantools_card_arrows = bpy.props.BoolProperty(
        name="Show Direction Arrows",
        description="Draw an arrow from base to tip on every card shape "
                    "of the tree in the viewport",
        default=True, update=_redraw)
    bpy.types.WindowManager.arantools_ui_card_shapes = \
        bpy.props.BoolProperty(
            name="Card Shapes & UVs",
            description="Show or hide these settings", default=True)
    for prop, label in (("arantools_card_columns", "Columns"),
                        ("arantools_card_rows", "Rows")):
        setattr(bpy.types.WindowManager, prop, bpy.props.IntProperty(
            name=label, min=1, soft_max=8, default=1, options={'SKIP_SAVE'},
            description="Divide the texture into a grid when adding cards"))
    _install_overlay()
    tree_leaf_editor.register()


def unregister():
    from . import tree_leaf_editor
    tree_leaf_editor.unregister()
    del bpy.types.Object.arantools_leaf_card_mesh
    del bpy.types.Object.arantools_leaf_mesh_axis
    del bpy.types.Object.arantools_use_card_material
    _remove_overlay()
    del bpy.types.WindowManager.arantools_card_columns
    del bpy.types.WindowManager.arantools_card_rows
    for owner, name in ((bpy.types.Object, "arantools_tree_leaf_cards"),
                        (bpy.types.Object, "arantools_card_axis"),
                        (bpy.types.Object, "arantools_card_weight"),
                        (bpy.types.WindowManager, "arantools_card_arrows"),
                        (bpy.types.WindowManager,
                         "arantools_ui_card_shapes")):
        if hasattr(owner, name):
            delattr(owner, name)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
