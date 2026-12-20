"""Leaf atlas controls shared by the tree panel and Blender's Image Editor."""
import bpy
import numpy as np
from . import tree_leaf_cards as cards


def _tree(context):
    return cards._to().tree_of(context.active_object)


def _texture(tree):
    mat = tree.arantools_mat_leaves
    nt = mat.node_tree if mat else None
    if not nt:
        return None
    images = [n for n in nt.nodes if n.type == 'TEX_IMAGE' and n.image]
    if nt.nodes.active in images:
        return nt.nodes.active.image
    return images[0].image if images else None


def _bounds(ob):
    uv = ob.data.uv_layers.active
    if not uv or not len(uv.uv):
        return None
    points = np.empty((len(uv.uv), 2), dtype=np.float32)
    uv.uv.foreach_get('vector', points.ravel())
    return (*points.min(axis=0), *points.max(axis=0))


def _remap(ob, rect):
    old = _bounds(ob)
    if old is None:
        return False
    x, y, u, v = old
    if u - x < 1e-8 or v - y < 1e-8:
        return False
    a, b, c, d = rect
    uv = ob.data.uv_layers.active.uv
    points = np.empty((len(uv), 2), dtype=np.float32)
    uv.foreach_get('vector', points.ravel())
    points -= (x, y)
    points *= ((c - a) / (u - x), (d - b) / (v - y))
    points += (a, b)
    uv.foreach_set('vector', points.ravel())
    ob.data.update()
    return True


def _redraw(context):
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                area.tag_redraw()


class ARANTOOLS_UL_leaf_cards(bpy.types.UIList):
    def filter_items(self, context, data, propname):
        return ([self.bitflag_filter_item if ob.type == 'MESH'
                 and not cards._is_part(ob) else 0
                 for ob in data.all_objects], [])

    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        row.operator("arantools.tree_leaf_card_select", text=item.name,
                     icon='MESH_PLANE', emboss=False,
                     depress=item == context.active_object).card = item.name
        row.label(text=f"{len(item.data.polygons)} faces")
        row.prop(item, "arantools_card_weight", text="")
        row.operator("arantools.tree_leaf_card_turn_uv", text="",
                     icon='LOOP_FORWARDS').card = item.name
        row.operator("arantools.tree_leaf_card_remove", text="",
                     icon='X').card = item.name


class ARANTOOLS_OT_leaf_atlas_open(bpy.types.Operator):
    bl_idname = "arantools.leaf_atlas_open"
    bl_label = "Open Card / Image Editor"
    bl_description = "Open the leaf texture in a separate Image Editor with card regions"

    def execute(self, context):
        global _editor_area
        tree = _tree(context)
        if tree is None:
            return {'CANCELLED'}
        image = _texture(tree)
        wm = context.window_manager
        before = {w.as_pointer() for w in wm.windows}
        bpy.ops.wm.window_new()
        win = next((w for w in wm.windows if w.as_pointer() not in before), None)
        if not win:
            self.report({'WARNING'}, "Open an Image Editor and choose Aran Tools in its sidebar")
            return {'CANCELLED'}
        area = max(win.screen.areas, key=lambda a: a.width * a.height)
        area.type = 'IMAGE_EDITOR'
        _editor_area = area.as_pointer()
        space = area.spaces.active
        space.mode = 'VIEW'
        space.image = image
        space.use_image_pin = True
        space.show_region_ui = True
        wm.arantools_leaf_regions = True
        area.tag_redraw()
        def focus():
            try:
                if area.type != 'IMAGE_EDITOR':
                    return
                region = next(r for r in area.regions if r.type == 'WINDOW')
                with bpy.context.temp_override(window=win, area=area, region=region):
                    if bpy.ops.image.view_all.poll():
                        bpy.ops.image.view_all(fit_view=True)
                    sidebar = next(r for r in area.regions if r.type == 'UI')
                    sidebar.active_panel_category = 'Aran Tools'
                    area.tag_redraw()
            except (ReferenceError, RuntimeError, StopIteration, TypeError):
                pass  # The window may already have closed.
        bpy.app.timers.register(focus, first_interval=0.25)
        return {'FINISHED'}


def _line(points, color):
    import gpu
    from gpu_extras.batch import batch_for_shader
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINE_STRIP', {'pos': [(x,y,0) for x,y in points]})
    shader.bind()
    shader.uniform_float('color', color)
    batch.draw(shader)


def _draw_rect(region, rect, label, active):
    import blf
    a,b,c,d = rect
    x,y = region.view2d.view_to_region(a,b,clip=False)
    u,v = region.view2d.view_to_region(c,d,clip=False)
    color = (1, .62, .08, 1) if active else (.22, .96, .93, 1)
    _line([(x,y),(u,y),(u,v),(x,v),(x,y)], color)
    blf.size(0, 12)
    blf.position(0, x+4, v-16, 0)
    blf.color(0, *color)
    blf.draw(0, label)


def _draw():
    ctx = bpy.context
    if not ctx.window_manager.arantools_leaf_regions or ctx.mode != 'OBJECT':
        return
    tree = _tree(ctx)
    if not tree or tree.arantools_leaf_card_mesh or not ctx.space_data.image:
        return
    if ctx.space_data.image != _texture(tree) and ctx.area.as_pointer() != _editor_area:
        return
    for ob in cards.card_objects(tree):
        rect = _bounds(ob)
        if rect:
            _draw_rect(ctx.region, rect, ob.name, ob == ctx.active_object)


class ARANTOOLS_OT_leaf_region(bpy.types.Operator):
    bl_idname = "arantools.leaf_region"
    bl_label = "Draw Card Region"
    bl_description = "Drag a rectangle over the texture. Right-click or Esc cancels"
    bl_options = {'UNDO'}
    replace: bpy.props.BoolProperty(default=False, options={'SKIP_SAVE'})

    def invoke(self, context, event):
        global _editor_area
        area = context.area
        self.region = next(r for r in area.regions if r.type == 'WINDOW')
        self.area = area
        self.tree = _tree(context)
        self.image = area.spaces.active.image
        self.card = context.active_object if self.replace else None
        if not self.image or not self.tree or context.mode != 'OBJECT':
            return {'CANCELLED'}
        if self.replace and self.card not in cards.card_objects(self.tree):
            return {'CANCELLED'}
        _editor_area = area.as_pointer()
        context.window_manager.arantools_leaf_regions = True
        self.start = self.rect = None
        self.handle = bpy.types.SpaceImageEditor.draw_handler_add(
            self.preview, (), 'WINDOW', 'POST_PIXEL')
        area.header_text_set("Drag a card region    |    Esc to cancel")
        context.window.cursor_modal_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def preview(self):
        if self.rect and bpy.context.area == self.area:
            _draw_rect(self.region, self.rect, "UV", True)

    def cancel(self, context):
        if self.handle is not None:
            bpy.types.SpaceImageEditor.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
        context.window.cursor_modal_restore()
        self.area.header_text_set(None)
        _redraw(context)

    def modal(self, context, event):
        if (event.type in {'ESC', 'RIGHTMOUSE'} or context.mode != 'OBJECT'
                or _tree(context) != self.tree or self.area.type != 'IMAGE_EDITOR'
                or self.area.spaces.active.image != self.image):
            self.cancel(context)
            return {'CANCELLED'}
        if event.type not in {'LEFTMOUSE', 'MOUSEMOVE'}:
            return {'PASS_THROUGH'} if self.start is None else {'RUNNING_MODAL'}
        region = self.region
        x,y = event.mouse_x-region.x, event.mouse_y-region.y
        u,v = region.view2d.region_to_view(x,y)
        u,v = max(0,min(1,u)), max(0,min(1,v))
        if self.start is None:
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and (
                    0 <= x < region.width and 0 <= y < region.height):
                self.start = u,v
            return {'RUNNING_MODAL'}
        a,b = self.start
        self.rect = min(a,u), min(b,v), max(a,u), max(b,v)
        self.area.tag_redraw()
        if event.type != 'LEFTMOUSE' or event.value != 'RELEASE':
            return {'RUNNING_MODAL'}
        self.cancel(context)
        w,h = self.image.size
        if abs(a-u)*w < 1 or abs(b-v)*h < 1:
            self.report({'WARNING'}, "Draw a region at least one pixel wide and high")
            return {'CANCELLED'}
        if not self.replace:
            return bpy.ops.arantools.tree_leaf_card_add(
                bounds=self.rect, columns=1, rows=1, image_aspect=w/h)
        if not _remap(self.card, self.rect):
            self.report({'WARNING'}, "This card needs a non-empty UV map")
            return {'CANCELLED'}
        to = cards._to()
        props = context.scene.arantools_tree_branch
        to.rebuild_leaves_only(self.tree, props)
        to.remember(self.tree, props)
        return {'FINISHED'}

def _buttons(layout, context, tree):
    row = layout.row(align=True)
    row.enabled = bool(context.space_data.image) and context.mode == 'OBJECT'
    row.operator("arantools.leaf_region", text="Draw Card", icon='GREASEPENCIL').replace = False
    if context.active_object in cards.card_objects(tree):
        row.operator("arantools.leaf_region", text="Redraw UVs", icon='UV').replace = True
    row.prop(context.window_manager, "arantools_leaf_regions", text="", icon='OVERLAY')


def _header(self, context):
    tree = _tree(context)
    if tree and not tree.arantools_leaf_card_mesh and context.space_data.mode == 'VIEW':
        _buttons(self.layout, context, tree)


class ARANTOOLS_PT_leaf_atlas(bpy.types.Panel):
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = 'Aran Tools'
    bl_label = 'Leaf Cards'

    @classmethod
    def poll(cls, context):
        return _tree(context) is not None

    def draw(self, context):
        tree = _tree(context)
        layout = self.layout
        layout.label(text=tree.name, icon='OUTLINER_OB_MESH')
        if not tree.arantools_leaf_card_mesh:
            _buttons(layout, context, tree)
        cards.draw_block(layout, tree, context.scene.arantools_tree_branch, context)


_editor_area = 0
_handle = None
classes = (ARANTOOLS_UL_leaf_cards, ARANTOOLS_OT_leaf_atlas_open,
           ARANTOOLS_OT_leaf_region, ARANTOOLS_PT_leaf_atlas)


def register():
    global _handle
    bpy.types.WindowManager.arantools_leaf_regions = bpy.props.BoolProperty(
        name="Show Card Regions", default=False, options={'SKIP_SAVE'}, update=cards._redraw)
    bpy.types.WindowManager.arantools_leaf_card_index = bpy.props.IntProperty(
        default=0, min=0, options={'SKIP_SAVE'})
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.IMAGE_HT_header.append(_header)
    if not bpy.app.background:
        _handle = bpy.types.SpaceImageEditor.draw_handler_add(_draw, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceImageEditor.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
    bpy.types.IMAGE_HT_header.remove(_header)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.WindowManager.arantools_leaf_card_index
    del bpy.types.WindowManager.arantools_leaf_regions
