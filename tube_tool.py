"""Tube: turn a curve, an edge-only mesh, or selected edges into a tube (modeling pie).

Sources
  Object Mode, curve          the curve object itself becomes the tube.
  Object Mode, edge-only mesh the same object becomes the tube (its edges are replaced).
  Edit Mode, selected edges   the tube is built inside the same object. Selected loose
                              ("floating") edges are replaced by it; edges that belong to
                              faces stay. You end in Edit Mode with the tube selected.
                              (With M = keep as curve, the tube is a separate curve object.)

After picking it from the pie, drag the mouse left/right to set the radius and scroll to
change the number of sides. The tube is a bevelled curve while dragging and is converted to
a real mesh on confirm (M toggles keeping it as a curve instead).
"""

import math

import bmesh
import bpy


SRC_TAG = "arantools_tube_src"


def _px_scale(context):
    """Radius per pixel of mouse travel, following the zoom level."""
    rv3d = getattr(context, "region_data", None)
    dist = rv3d.view_distance if rv3d is not None else 10.0
    return max(dist, 1e-4) / 1200.0


def _select_only(context, objs):
    # Objects may just have been removed: refresh the view layer before touching selection.
    context.view_layer.update()
    for o in context.view_layer.objects:
        if o is not None and o.select_get():
            o.select_set(False)
    for o in objs:
        o.hide_set(False)
        o.select_set(True)
    if objs:
        context.view_layer.objects.active = objs[0]


def _remove_object(obj):
    data = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if data is not None and data.users == 0:
        if isinstance(data, bpy.types.Curve):
            bpy.data.curves.remove(data)
        elif isinstance(data, bpy.types.Mesh):
            bpy.data.meshes.remove(data)


class ARANTOOLS_OT_edges_to_tube(bpy.types.Operator):
    bl_idname = "arantools.edges_to_tube"
    bl_label = "Tube"
    bl_description = (
        "Turn a curve, an edge-only mesh, or the selected edges (Edit Mode) into a tube. "
        "Drag to set the radius, scroll to change the number of sides"
    )
    bl_options = {'REGISTER', 'UNDO', 'GRAB_CURSOR', 'BLOCKING'}

    radius: bpy.props.FloatProperty(
        name="Radius", default=0.05, min=0.0, soft_max=10.0,
        unit='LENGTH', subtype='DISTANCE')
    resolution: bpy.props.IntProperty(
        name="Resolution", default=2, min=0, max=32,
        description="Bevel resolution: the tube has 4 + 2 × this many sides")
    to_mesh: bpy.props.BoolProperty(
        name="Convert to Mesh", default=True,
        description="Convert the tube to a mesh when done. Off keeps an editable bevelled curve")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if obj is None:
            return False
        if context.mode == 'EDIT_MESH':
            return True
        return context.mode == 'OBJECT' and obj.type in {'MESH', 'CURVE'}

    # ── Setup: collect the sources and turn them into curves ─────────────────
    def _prepare(self, context):
        """Fill self._items with dicts: {'obj': name, 'kind': CURVE|DUP|NEW, ...}.
        Returns an error message, or None when there is something to work on."""
        self._items = []
        self._edit_objs = []
        self._data_before = ({m.name for m in bpy.data.meshes}, {c.name for c in bpy.data.curves})
        self._prev_selection = [o.name for o in context.selected_objects]
        self._prev_active = context.active_object.name
        to_convert = []

        if context.mode == 'EDIT_MESH':
            edit_objs = [o for o in context.objects_in_mode_unique_data if o.type == 'MESH']
            if not any(any(e.select for e in bmesh.from_edit_mesh(o.data).edges)
                       for o in edit_objs):
                return "Select some edges first."
            self._edit_objs = [o.name for o in edit_objs]
            # Per source object: its vertex count (the tube is joined in after it) and the
            # selected loose edges, which the tube replaces on confirm.
            self._sources = {}
            for o in edit_objs:
                bm = bmesh.from_edit_mesh(o.data)
                bm.verts.index_update()
                bm.edges.index_update()
                self._sources[o.name] = {
                    'vcount': len(bm.verts),
                    'loose': [e.index for e in bm.edges if e.select and e.is_wire]}
                o[SRC_TAG] = o.name
            before = {o.name for o in bpy.data.objects}
            bpy.ops.mesh.duplicate()
            bpy.ops.mesh.separate(type='SELECTED')
            bpy.ops.object.mode_set(mode='OBJECT')
            for o in edit_objs:
                if SRC_TAG in o:
                    del o[SRC_TAG]
            for obj in [o for o in bpy.data.objects if o.name not in before]:
                # Edges only: drop any faces that came along, and the copied modifiers.
                bm = bmesh.new()
                bm.from_mesh(obj.data)
                bmesh.ops.delete(bm, geom=list(bm.faces), context='FACES_ONLY')
                bm.to_mesh(obj.data)
                bm.free()
                obj.modifiers.clear()
                src = obj.get(SRC_TAG)
                if SRC_TAG in obj:
                    del obj[SRC_TAG]
                obj.name = "Tube"
                to_convert.append(obj)
                self._items.append({'obj': obj.name, 'kind': 'NEW', 'src': src})
        else:
            skipped = 0
            for obj in list(context.selected_objects):
                if obj.type == 'CURVE':
                    cu = obj.data
                    self._items.append({
                        'obj': obj.name, 'kind': 'CURVE',
                        'saved': (cu.dimensions, cu.bevel_mode, cu.bevel_depth,
                                  cu.bevel_resolution, cu.fill_mode, cu.use_fill_caps)})
                elif obj.type == 'MESH' and obj.data.edges and not obj.data.polygons:
                    # Work on a copy so cancelling leaves the mesh exactly as it was.
                    dup = obj.copy()
                    dup.data = obj.data.copy()
                    for coll in obj.users_collection:
                        coll.objects.link(dup)
                    obj.hide_set(True)
                    to_convert.append(dup)
                    self._items.append({'obj': dup.name, 'kind': 'DUP', 'orig': obj.name})
                else:
                    skipped += 1
            if not self._items:
                return "Needs a curve or a mesh made only of edges (or edges selected in Edit Mode)."
            if skipped:
                self.report({'INFO'}, f"Skipped {skipped} object(s) that are not curves or edge-only meshes.")

        if to_convert:
            _select_only(context, to_convert)
            bpy.ops.object.convert(target='CURVE')

        for item in self._items:
            cu = bpy.data.objects[item['obj']].data
            cu.dimensions = '3D'
            cu.bevel_mode = 'ROUND'
            cu.fill_mode = 'FULL'
            cu.use_fill_caps = True
        _select_only(context, self._objects())
        return None

    def _objects(self):
        return [bpy.data.objects[i['obj']] for i in self._items if i['obj'] in bpy.data.objects]

    def _apply(self):
        for obj in self._objects():
            obj.data.bevel_depth = self.radius
            obj.data.bevel_resolution = self.resolution

    # ── Confirm / cancel ─────────────────────────────────────────────────────
    def _finalize(self, context):
        objs = self._objects()
        _select_only(context, objs)
        if self.to_mesh and objs:
            bpy.ops.object.convert(target='MESH')

        # Edge-only meshes: the tube goes back into the ORIGINAL object (same object, same
        # modifiers / parent / references), replacing the edges.
        for item in self._items:
            if item['kind'] != 'DUP':
                continue
            orig = bpy.data.objects.get(item['orig'])
            tube = bpy.data.objects[item['obj']]
            if orig is None:
                tube.name = item['orig']
            elif self.to_mesh:
                old = orig.data
                for mat in old.materials:
                    tube.data.materials.append(mat)
                orig.data = tube.data
                _remove_object(tube)
                old_name = old.name
                if old.users == 0:
                    bpy.data.meshes.remove(old)
                orig.data.name = old_name
                orig.hide_set(False)
            else:
                # Kept as a curve: a mesh object can't hold curve data, so the curve
                # object takes the mesh's place and name.
                _remove_object(orig)
                tube.name = item['orig']
            item['obj'] = item['orig']

        if self._edit_objs:
            if self.to_mesh:
                self._join_into_sources(context)
        else:
            _select_only(context, self._objects())
        self._purge_orphans()

    def _purge_orphans(self):
        """Drop the mesh / curve datablocks this run left unused (Convert leaves the old data
        behind). Only data created during this run is touched."""
        meshes_before, curves_before = getattr(self, "_data_before", (None, None))
        if meshes_before is None:
            return
        for m in [m for m in bpy.data.meshes if m.users == 0 and m.name not in meshes_before]:
            bpy.data.meshes.remove(m)
        for c in [c for c in bpy.data.curves if c.users == 0 and c.name not in curves_before]:
            bpy.data.curves.remove(c)

    def _join_into_sources(self, context):
        """Edit Mode source: join each tube into the mesh its edges came from, delete the
        loose edges it replaces, and go back to Edit Mode with the tube selected."""
        by_src = {}
        for item in self._items:
            if item['kind'] == 'NEW' and item.get('src') in bpy.data.objects:
                by_src.setdefault(item['src'], []).append(bpy.data.objects[item['obj']])
        for src_name, tubes in by_src.items():
            src = bpy.data.objects[src_name]
            info = self._sources[src_name]
            _select_only(context, [src] + tubes)
            bpy.ops.object.join()

            bm = bmesh.new()
            bm.from_mesh(src.data)
            bm.verts.ensure_lookup_table()
            bm.edges.ensure_lookup_table()
            for v in bm.verts:
                v.select = v.index >= info['vcount']
            for e in bm.edges:
                e.select = all(v.select for v in e.verts)
            for f in bm.faces:
                f.select = all(v.select for v in f.verts)
            loose = [bm.edges[i] for i in info['loose']]
            if loose:
                verts = {v for e in loose for v in e.verts}
                bmesh.ops.delete(bm, geom=loose, context='EDGES')
                orphans = [v for v in verts if v.is_valid and not v.link_edges]
                if orphans:
                    bmesh.ops.delete(bm, geom=orphans, context='VERTS')
            bm.to_mesh(src.data)
            bm.free()
            src.data.update()

        objs = [bpy.data.objects[n] for n in self._edit_objs if n in bpy.data.objects]
        _select_only(context, objs)
        active = bpy.data.objects.get(self._prev_active)
        if active is not None:
            context.view_layer.objects.active = active
        bpy.ops.object.mode_set(mode='EDIT')

    def _revert(self, context):
        for item in self._items:
            obj = bpy.data.objects.get(item['obj'])
            if obj is None:
                continue
            if item['kind'] == 'CURVE':
                cu = obj.data
                (cu.dimensions, cu.bevel_mode, cu.bevel_depth,
                 cu.bevel_resolution, cu.fill_mode, cu.use_fill_caps) = item['saved']
            else:
                _remove_object(obj)
                if item['kind'] == 'DUP':
                    orig = bpy.data.objects.get(item['orig'])
                    if orig is not None:
                        orig.hide_set(False)

        if self._edit_objs:
            objs = [bpy.data.objects[n] for n in self._edit_objs if n in bpy.data.objects]
            _select_only(context, objs)
            active = bpy.data.objects.get(self._prev_active)
            if active is not None:
                context.view_layer.objects.active = active
            bpy.ops.object.mode_set(mode='EDIT')
        else:
            objs = [bpy.data.objects[n] for n in self._prev_selection if n in bpy.data.objects]
            _select_only(context, objs)
            active = bpy.data.objects.get(self._prev_active)
            if active is not None:
                context.view_layer.objects.active = active
        self._purge_orphans()

    # ── Non-interactive (redo panel / scripts) ───────────────────────────────
    def execute(self, context):
        error = self._prepare(context)
        if error:
            self.report({'WARNING'}, error)
            return {'CANCELLED'}
        self._apply()
        self._finalize(context)
        return {'FINISHED'}

    # ── Interactive ──────────────────────────────────────────────────────────
    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D':
            return self.execute(context)
        error = self._prepare(context)
        if error:
            self.report({'WARNING'}, error)
            return {'CANCELLED'}

        # Existing curves keep their bevel as the starting point; new tubes start at 0.
        existing = [i['saved'] for i in self._items if i['kind'] == 'CURVE']
        self._value = max((s[2] for s in existing), default=0.0)
        if existing and self._value > 0.0:
            self.resolution = existing[0][3]
        self._last_x = event.mouse_x
        self._px = _px_scale(context)
        self._snap = 10.0 ** round(math.log10(self._px * 20.0))

        self._update(context, event)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _update(self, context, event):
        value = max(self._value, 0.0)
        if event.ctrl:
            value = round(value / self._snap) * self._snap
        self.radius = value
        self._apply()
        context.area.header_text_set(
            f"Tube   Radius: {value:.4f}   Sides: {4 + 2 * self.resolution}   "
            f"Result: {'Mesh' if self.to_mesh else 'Curve'}   |   Drag: radius   "
            f"Scroll: sides   Shift: precise   Ctrl: snap ({self._snap:g})   "
            f"M: mesh/curve   LMB/Enter: confirm   RMB/Esc: cancel"
        )
        context.area.tag_redraw()

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            delta = (event.mouse_x - self._last_x) * self._px
            self._last_x = event.mouse_x
            self._value = max(self._value + delta * (0.1 if event.shift else 1.0), 0.0)
            self._update(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            step = 1 if event.type == 'WHEELUPMOUSE' else -1
            self.resolution = min(max(self.resolution + step, 0), 32)
            self._update(context, event)
            return {'RUNNING_MODAL'}

        if event.type == 'M' and event.value == 'PRESS':
            self.to_mesh = not self.to_mesh
            self._update(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}:
            self._update(context, event)
            return {'RUNNING_MODAL'}

        if event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE'} and event.value == 'PRESS':
            context.area.header_text_set(None)
            self._finalize(context)
            context.area.tag_redraw()
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            context.area.header_text_set(None)
            self._revert(context)
            context.area.tag_redraw()
            return {'CANCELLED'}

        if event.type == 'MIDDLEMOUSE':
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}


classes = [ARANTOOLS_OT_edges_to_tube]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
