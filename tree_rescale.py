"""Rescale Tree — make a whole tree bigger or smaller without changing how
it looks.

The pivot is the skeleton object's origin. The button starts an interactive mode
(`arantools.tree_rescale`): the tree follows the mouse like Blender's own
Scale (a plain object scale of every part, so it is instant), a factor can
be typed, Enter / click applies and Esc / right click cancels.

Applying (`rescale_tree`) does NOT leave a scale on the objects. For a
factor `s`:

- **Skeleton**: vertices × s (mesh data), its origin fixed, stored
  `radius` and the per-knob Knob Radius / Knob Length (metres) × s.
- **Leaf Volume, Direction Guides, Normals Mesh, the artist's own leaves
  mesh**: data × s and position × s. One that has modifiers of its own
  (their settings can hold sizes we can't know) gets the factor as OBJECT
  scale instead, so its evaluated shape scales exactly (its children then
  simply follow it). The generated Normals Mesh (our own GN modifier) has
  its Noise / Noise Size inputs scaled.
- **Sculpt**: scaled in its data; a Multires sculpt is reshaped onto its
  own sculpted surface × s (`_apply_sculpt_scale`; Blender's Apply Scale
  spikes some Multires displacements). The baked normal map (tangent
  space, scale-free) and Follow Sculpt Shape stay valid: no rebake.
- **Toward Point target**: moved (position × s) unless another tree uses
  the same object.
- **Settings in scene units** (`LENGTH_PROPS` × s, `PER_LENGTH_PROPS` ÷ s)
  and, only when Fit to Tree Size is OFF (with it on the leaf sizes follow
  the tree's bounding box by themselves), the leaf sizes
  (`LEAF_LENGTH_PROPS` × s) and densities (`LEAF_PER_AREA_PROPS` ÷ s²).
  Everything else is a ratio (of the trunk radius, the branch radius, the
  twig length…) and stays as it is.
- Wood and leaves are rebuilt; existing LODs are generated again.

A NEW SETTING IN SCENE UNITS MUST BE ADDED TO THE LISTS BELOW, or a
rescaled tree changes its look. `tests`: build a tree, rescale, compare
the wood / leaves with the old ones × s (see CLAUDE.md "Rescale Tree").
"""

import math

import bpy
from bpy.types import Operator
from mathutils import Matrix, Vector

# ── Settings that are sizes in scene units ─────────────────────────────────
# scene.arantools_tree_branch, metres → × s
LENGTH_PROPS = (
    "base_radius",          # Trunk Radius
    "root_radius",
    "wood_resample",        # Trunk Resolution: distance between rings
    "wood_resample_branch", # Branch Resolution
    "wood_uv_tile",         # Bark Tile Length (World Size mode)
    "wood_wobble_size",     # Gnarl Size
    "wood_noise_scale",     # Bark Noise Size
)
# per metre → ÷ s
PER_LENGTH_PROPS = (
    "wood_twist",           # degrees per metre
    "wood_twister_twist",   # Braid Twist, degrees per metre
)
# Leaves / twigs: scene units only when Fit to Tree Size is off.
LEAF_LENGTH_PROPS = (
    "leaf_clump_scale", "leaf_clump_depth_min", "leaf_clump_depth_max",
    "leaf_card_scale", "leaf_card_depth_min", "leaf_card_depth_max",
    "leaf_twig_radius", "leaf_twig_wiggle", "leaf_twig_noise_size", "leaf_guide_reach",
    "leaf_spread_radius", "leaf_normal_noise_scale",
)
LEAF_PER_AREA_PROPS = ("leaf_clump_density", "leaf_card_density")
# scene.arantools_tree_lod, metres → × s
LOD_LENGTH_PROPS = ("spacing",)
# Skeleton attributes in metres (any domain) → × s
SKELETON_LENGTH_ATTRS = ("radius", "arantools_knob_radius_m",
                         "arantools_knob_length_m")

MIN_FACTOR = 0.001
MAX_FACTOR = 1000.0


def _to():
    from . import tree_object
    return tree_object


# ============================================================================
# What belongs to the tree
# ============================================================================

def _descendants(objs):
    out, todo = [], list(objs)
    seen = set(o.name for o in objs)
    while todo:
        o = todo.pop()
        for c in o.children:
            if c.name not in seen:
                seen.add(c.name)
                out.append(c)
                todo.append(c)
    return out


def _target_of(tree):
    """The Toward Point target, when this tree may move it."""
    tgt = getattr(tree, "arantools_tree_leaf_target", None)
    if tgt is None or not _to().in_scene(tgt):
        return None, False
    shared = any(o is not tree and o.get(_to().TREE_KEY)
                 and getattr(o, "arantools_tree_leaf_target", None) == tgt
                 for o in bpy.data.objects)
    if shared or _to().tree_of(tgt) is not None:
        return None, True
    return tgt, False


def collect(tree):
    """Sort the tree's objects by how the rescale treats them. Returns a
    dict: data (their data is scaled), generated (rebuilt, only moved),
    sculpt, movers (position only), others (children that are not parts:
    object scale), skipped_target (bool)."""
    to = _to()
    from . import tree_sculpt as _sculpt
    data = [tree]
    for o in (to.volume_of(tree), to.guides_of(tree),
              to.normals_mesh_of(tree)):
        if o is not None and o not in data:
            data.append(o)
    lv = to.leaves_obj_of(tree)
    generated = []
    if lv is not None:
        if lv.get(to._lg.LEAVES_OF_KEY) == tree:
            generated.append(lv)
        elif lv not in data:
            data.append(lv)
    w = to.wood_of(tree)
    if w is not None:
        generated.append(w)
    sculpt = _sculpt.sculpt_of(tree)
    tgt, skipped = _target_of(tree)
    known = set(o.name for o in data + generated)
    if sculpt is not None:
        known.add(sculpt.name)
    movers = [tgt] if tgt is not None and tgt.name not in known else []
    known.update(o.name for o in movers)
    base = data + generated + ([sculpt] if sculpt else []) + movers
    others = [o for o in _descendants(base) if o.name not in known]
    for o in others:
        # Generated helpers (wood view, leaf debug overlay) are rebuilt.
        if to.tree_of(o) == tree and o.type == 'MESH':
            generated.append(o)
    others = [o for o in others if o not in generated]
    return {"data": data, "generated": generated, "sculpt": sculpt,
            "movers": movers, "others": others, "skipped_target": skipped}


def _all(parts):
    out = list(parts["data"]) + list(parts["generated"])
    if parts["sculpt"] is not None:
        out.append(parts["sculpt"])
    return out + list(parts["movers"]) + list(parts["others"])


def _roots(objs):
    names = set(o.name for o in objs)
    return [o for o in objs if o.parent is None or o.parent.name not in names]


# ============================================================================
# Moving / scaling one object about the skeleton origin
# ============================================================================

def _move(obj, s, in_set, pivot, scale_object=False):
    """Scale offsets from the skeleton origin (uniform, so only translations
    change). scale_object: also put s on the object's own scale."""
    if obj.parent is not None and obj.parent.name in in_set:
        # The parent is rescaled too: everything in its space × s.
        mpi = obj.matrix_parent_inverse.copy()
        mpi.translation = mpi.translation * s
        obj.matrix_parent_inverse = mpi
        obj.location = obj.location * s
    elif obj.parent is None:
        obj.location = pivot + (obj.location - pivot) * s
    else:
        mw = obj.matrix_world.copy()
        mw.translation = pivot + (mw.translation - pivot) * s
        obj.matrix_world = mw
    if scale_object:
        obj.scale = obj.scale * s


def _own_modifiers(obj):
    """Modifiers that may hold sizes (the Leaves UV geonode has none)."""
    to = _to()
    out = []
    for m in obj.modifiers:
        if (m.type == 'NODES' and m.node_group is not None
                and m.node_group.name == to._uv.GEONODE_LEAVES_NAME):
            continue
        out.append(m)
    return out


def _scale_data(obj, s, done):
    """Scale obj's data × s (once per datablock). False when the data
    can't be scaled here (the caller scales the object instead)."""
    d = obj.data
    if d is None:
        return False
    if d.name_full in done:
        return True
    m = Matrix.Scale(s, 4)
    if obj.type == 'MESH':
        d.transform(m, shape_keys=True)
        d.update()
    elif obj.type in {'CURVE', 'SURFACE', 'FONT'}:
        d.transform(m)
    elif obj.type == 'CURVES':
        a = d.attributes.get("position")
        if a is None:
            return False
        n = len(a.data)
        buf = [0.0] * (n * 3)
        a.data.foreach_get("vector", buf)
        a.data.foreach_set("vector", [v * s for v in buf])
        r = d.attributes.get("radius")
        if r is not None:
            rb = [0.0] * len(r.data)
            r.data.foreach_get("value", rb)
            r.data.foreach_set("value", [v * s for v in rb])
        d.update_tag()
    else:
        return False
    done.add(d.name_full)
    return True


def _scale_float_attr(mesh, name, s):
    a = mesh.attributes.get(name)
    if a is None or a.data_type != 'FLOAT' or not len(a.data):
        return
    buf = [0.0] * len(a.data)
    a.data.foreach_get("value", buf)
    a.data.foreach_set("value", [v * s for v in buf])


def _apply_sculpt_scale(context, obj, s, done):
    """The sculpt: s into its data (see apply_sculpt_matrix)."""
    ok = apply_sculpt_matrix(context, obj, Matrix.Scale(s, 4), done)
    if not ok:
        obj.scale = obj.scale * s
    return ok


def apply_sculpt_matrix(context, obj, m, done):
    """The sculpt: the matrix m (object space) into its data. A Multires
    sculpt keeps its detail as displacements that a plain data scale
    leaves at their old size, and Blender's Apply Scale gets a few
    hundred of them wrong (spikes). So: take the sculpted surface at the
    top level × m as the target, transform the base mesh, and Reshape the
    Multires onto the target (exact).
    (A plain data move also disturbs them.) Returns False, with the data
    untouched, when it could not be done."""
    mr = next((md for md in obj.modifiers if md.type == 'MULTIRES'), None)
    if mr is None or mr.total_levels == 0:
        if obj.data is None or obj.type != 'MESH':
            return False
        if obj.data.name_full not in done:
            obj.data.transform(m, shape_keys=True)
            obj.data.update()
            done.add(obj.data.name_full)
        return True
    if obj.data.users > 1 or obj.data.name_full in done:
        return False
    level, shown = mr.levels, mr.show_viewport
    hid = (obj.hide_viewport, obj.hide_get())
    target = cp = None
    scaled = False
    try:
        mr.show_viewport = True
        mr.levels = mr.total_levels
        obj.hide_viewport = False
        obj.hide_set(False)
        context.view_layer.update()
        dg = context.evaluated_depsgraph_get()
        target = bpy.data.meshes.new_from_object(obj.evaluated_get(dg))
        target.transform(m)
        obj.data.transform(m)
        obj.data.update()
        scaled = True
        cp = bpy.data.objects.new("_arantools_rescale_target", target)
        context.scene.collection.objects.link(cp)
        cp.matrix_world = obj.matrix_world
        context.view_layer.update()
        with context.temp_override(active_object=obj, object=obj,
                                   selected_objects=[cp, obj],
                                   selected_editable_objects=[cp, obj]):
            res = bpy.ops.object.multires_reshape(modifier=mr.name)
        if 'FINISHED' not in res:
            raise RuntimeError("Multires reshape did not run")
        done.add(obj.data.name_full)
        return True
    except Exception as e:
        print("arantools rescale: sculpt data not changed:", e)
        if scaled:
            obj.data.transform(m.inverted())
            obj.data.update()
        return False
    finally:
        if cp is not None:
            bpy.data.objects.remove(cp)
        if target is not None:
            bpy.data.meshes.remove(target)
        mr.levels = level
        mr.show_viewport = shown
        try:
            obj.hide_viewport = hid[0]
            obj.hide_set(hid[1])
        except Exception:
            pass


# ============================================================================
# Settings
# ============================================================================

def _set_scaled(group, name, factor, clamped):
    if not hasattr(group, name):
        return
    old = float(getattr(group, name))
    if old == 0.0:
        return                      # 0 = off / automatic
    want = old * factor
    setattr(group, name, want)
    got = float(getattr(group, name))
    if abs(got - want) > 1e-5 * max(1.0, abs(want)):
        p = group.bl_rna.properties.get(name)
        clamped.append(p.name if p is not None else name)


def scale_settings(scene, s, clamped=None):
    """Scale every scene-unit setting of the tree whose settings the scene
    holds right now (tree_settings.sync first)."""
    clamped = [] if clamped is None else clamped
    props = scene.arantools_tree_branch
    for n in LENGTH_PROPS:
        _set_scaled(props, n, s, clamped)
    for n in PER_LENGTH_PROPS:
        _set_scaled(props, n, 1.0 / s, clamped)
    if not getattr(props, "leaf_fit_tree", True):
        for n in LEAF_LENGTH_PROPS:
            _set_scaled(props, n, s, clamped)
        for n in LEAF_PER_AREA_PROPS:
            _set_scaled(props, n, 1.0 / (s * s), clamped)
    if hasattr(props, "noise_origin"):
        # (a position in the skeleton's space: where the noise is zero)
        props.noise_origin = [v * s for v in props.noise_origin]
    lod = getattr(scene, "arantools_tree_lod", None)
    if lod is not None:
        for n in LOD_LENGTH_PROPS:
            _set_scaled(lod, n, s, clamped)
    return clamped


# ============================================================================
# The rescale
# ============================================================================

def tree_height(tree):
    """World-space height of the skeleton (what the header shows)."""
    me = tree.data
    if not len(me.vertices):
        return 0.0
    mw = tree.matrix_world
    zs = [(mw @ v.co).z for v in me.vertices]
    return max(zs) - min(zs)


def _lod_objects(tree):
    coll = bpy.data.collections.get(f"{tree.name}_LODs")
    return list(coll.all_objects) if coll is not None else []


def rescale_tree(context, tree, s, regen_lods=True):
    """Rescale `tree` (the skeleton object) by `s` about its own origin
    and rebuild it. Returns a list of notes for the artist."""
    to = _to()
    from . import tree_sculpt as _sculpt
    from . import tree_settings as _ts
    from . import tree_normals_gen as _ngen
    scene = context.scene
    props = scene.arantools_tree_branch
    notes = []
    s = float(s)
    if not (MIN_FACTOR <= s <= MAX_FACTOR) or abs(s - 1.0) < 1e-9:
        return notes

    # The scene settings are one tree's at a time: make them this one's.
    context.view_layer.update()
    pivot = tree.matrix_world.translation.copy()
    _ts.sync(scene, tree)
    sculpt_ok = not _sculpt.is_stale(tree)
    parts = collect(tree)
    in_set = set(o.name for o in _all(parts))
    done = set()

    # Parents first, so a child with a parent outside the tree reads a
    # settled matrix.
    def depth(o):
        d = 0
        while o.parent is not None:
            o = o.parent
            d += 1
        return d

    kept_scale = []
    scaled_objs = set()             # these carry s as object scale

    def inherits(o):
        o = o.parent
        while o is not None:
            if o.name in scaled_objs:
                return True
            o = o.parent
        return False

    for o in sorted(_all(parts), key=depth):
        if inherits(o):
            continue                # a scaled parent takes it along whole
        if o in parts["data"]:
            gmod = _ngen.generated_mod(o) if o.type == 'MESH' else None
            mods = [m for m in _own_modifiers(o) if m != gmod]
            as_object = o is not tree and bool(mods)
            if as_object and o.data is not None \
                    and o.data.name_full in done:
                as_object = False   # shares data that is scaled already
            if not as_object and not _scale_data(o, s, done):
                as_object = True
            _move(o, s, in_set, pivot, scale_object=as_object)
            if as_object:
                kept_scale.append(o.name)
                scaled_objs.add(o.name)
            elif gmod is not None:
                # Our own Normals Mesh generator: its sizes are metres.
                for sock in ("Noise", "Noise Size"):
                    try:
                        v = to.get_mod_input(gmod, sock)
                        if v:
                            to.set_mod_input(gmod, sock, float(v) * s)
                    except Exception as e:
                        print("arantools rescale: normals mesh input:", e)
        elif o is parts["sculpt"]:
            _move(o, s, in_set, pivot)
            if not _apply_sculpt_scale(context, o, s, done):
                kept_scale.append(o.name)
                scaled_objs.add(o.name)
        elif o in parts["others"]:
            _move(o, s, in_set, pivot, scale_object=True)
        else:                           # generated parts, the target
            _move(o, s, in_set, pivot)

    for name in SKELETON_LENGTH_ATTRS:
        _scale_float_attr(tree.data, name, s)
    tree.data.update()

    clamped = scale_settings(scene, s)
    context.view_layer.update()

    msg, note = to.rebuild_tree(tree, props)
    if msg is None and note:
        notes.append(note)
    # A bake that was up to date still is: the normal map is in tangent
    # space and the wood only changed size.
    wood = to.wood_of(tree)
    if (sculpt_ok and wood is not None
            and tree.get(_sculpt.BAKED_SIG_KEY) is not None):
        tree[_sculpt.BAKED_SIG_KEY] = wood.data.get(_sculpt.WOOD_SIG_KEY, "")
    to.remember(tree, props)
    _ts.sync(scene, tree)               # the tree's own copy of the settings

    if regen_lods and _lod_objects(tree):
        try:
            with context.temp_override(active_object=tree, object=tree):
                bpy.ops.arantools.tree_lod_generate()
            notes.append("LODs generated again.")
        except Exception as e:
            print("arantools rescale: LODs:", e)
            notes.append("Generate the LODs again (they still have the "
                         "old size).")
    elif _lod_objects(tree):
        notes.append("Generate the LODs again (they still have the old "
                     "size).")
    if kept_scale:
        notes.append("Scale kept on the object (it has modifiers): "
                     + ", ".join(kept_scale) + ".")
    if clamped:
        notes.append("Hit their limit, check them: "
                     + ", ".join(clamped) + ".")
    if parts["skipped_target"]:
        notes.append("The Toward Point target is shared and was not "
                     "moved.")
    return notes


# ============================================================================
# Interactive mode
# ============================================================================

_HANDLE_KEY = "arantools_tree_rescale_draw"


def _region_point(context, co):
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    try:
        return location_3d_to_region_2d(context.region,
                                        context.region_data, co)
    except Exception:
        return None


def _draw_overlay(op):
    """Pivot ring at the skeleton origin, a line to the mouse, the factor."""
    try:
        context = bpy.context
        _draw_overlay_now(op, context)
    except ReferenceError:
        pass                       # the operator is gone


def _draw_overlay_now(op, context):
    try:
        import blf
        import gpu
        from gpu_extras.batch import batch_for_shader
    except Exception:
        return
    if (context.area is None or op._area is None
            or context.area != op._area or context.region_data is None):
        return
    piv = _region_point(context, op._pivot)
    mouse = op._mouse
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    gpu.state.line_width_set(2.0)
    if piv is not None:
        r = 9.0
        ring = [(piv.x + r * math.cos(a), piv.y + r * math.sin(a))
                for a in (i * math.tau / 24 for i in range(25))]
        sh.uniform_float("color", (1.0, 0.75, 0.2, 1.0))
        batch_for_shader(sh, 'LINE_STRIP', {"pos": ring}).draw(sh)
        if mouse is not None and op._typed == "":
            sh.uniform_float("color", (1.0, 1.0, 1.0, 0.55))
            batch_for_shader(sh, 'LINES', {"pos": [tuple(piv), mouse]}
                             ).draw(sh)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')
    if mouse is not None:
        ui = context.preferences.system.ui_scale
        blf.size(0, 15 * ui)
        blf.color(0, 1.0, 1.0, 1.0, 1.0)
        blf.position(0, mouse[0] + 18 * ui, mouse[1] + 14 * ui, 0)
        blf.draw(0, op._label())


class ARANTOOLS_OT_TreeRescale(Operator):
    """Rescale the whole tree from its own origin and keep its look: \
skeleton, leaf volume, guides and every size setting are scaled together, \
nothing keeps an object scale. Move the mouse or type a factor, Enter / \
click applies, Esc cancels"""
    bl_idname = "arantools.tree_rescale"
    bl_label = "Rescale Tree"
    bl_options = {'REGISTER', 'UNDO'}

    factor: bpy.props.FloatProperty(
        name="Factor", description="New size compared to now (2 = twice "
        "as big). The pivot is the skeleton object's origin",
        default=1.0, min=MIN_FACTOR, soft_min=0.05, soft_max=20.0,
        max=MAX_FACTOR, precision=3)
    regen_lods: bpy.props.BoolProperty(
        name="Generate LODs Again", description="When the tree has LODs, "
        "build them again at the new size", default=True)

    _area = None
    _mouse = None
    _typed = ""
    _handle = None
    _height = 0.0
    _rebase = False

    @classmethod
    def poll(cls, context):
        to = _to()
        return to.tree_of(to.active_obj(context)) is not None

    # ── shared ──────────────────────────────────────────────────────────
    def _tree(self, context):
        to = _to()
        return to.tree_of(to.active_obj(context))

    def _label(self):
        h = self._height * self.factor
        txt = self._typed + "|" if self._typed else f"{self.factor:.3f}"
        return f"× {txt}   height {self._height:.2f} m → {h:.2f} m"

    def execute(self, context):
        tree = self._tree(context)
        if tree is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        to = _to()
        to.watch_paused[0] = True
        try:
            notes = rescale_tree(context, tree, self.factor,
                                 regen_lods=self.regen_lods)
        finally:
            to.watch_paused[0] = False
        self.report({'INFO'}, " ".join(
            [f"Tree rescaled × {self.factor:.3f}."] + notes))
        return {'FINISHED'}

    # ── interactive ─────────────────────────────────────────────────────
    def invoke(self, context, event):
        tree = self._tree(context)
        if tree is None:
            return {'CANCELLED'}
        if context.area is None or context.area.type != 'VIEW_3D':
            # Started from another editor (the tools window): no viewport
            # to drag in, ask for the factor instead.
            return context.window_manager.invoke_props_dialog(self)
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        to = _to()
        self.factor = 1.0
        self._typed = ""
        context.view_layer.update()
        self._pivot = tree.matrix_world.translation.copy()
        self._height = tree_height(tree)
        parts = collect(tree)
        self._roots = _roots(_all(parts))
        self._basis = [(o, o.matrix_basis.copy(), o.matrix_world.copy())
                       for o in self._roots]
        self._area = context.area
        self._region = self._find_region(context, event)
        self._mouse = self._local(event)
        self._start = self._mouse
        self._base_factor = 1.0
        self._rebase = False
        piv = self._pivot_2d(context)
        self._use_pivot = (piv is not None and
                           (Vector(self._start) - piv).length > 30.0)
        self._handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_overlay, (self,), 'WINDOW', 'POST_PIXEL')
        to.watch_paused[0] = True
        context.window_manager.modal_handler_add(self)
        self._status(context)
        return {'RUNNING_MODAL'}

    def _find_region(self, context, event):
        # (the button sits in the sidebar: use the viewport under the
        # mouse, else the area's biggest one)
        wins = [r for r in context.area.regions if r.type == 'WINDOW']
        for r in wins:
            if (r.x <= event.mouse_x < r.x + r.width
                    and r.y <= event.mouse_y < r.y + r.height):
                return r
        if wins:
            return max(wins, key=lambda r: r.width * r.height)
        return context.region

    def _local(self, event):
        r = self._region
        return (event.mouse_x - r.x, event.mouse_y - r.y)

    def _pivot_2d(self, context):
        from bpy_extras.view3d_utils import location_3d_to_region_2d
        r = self._region
        rv3d = None
        for sp in self._area.spaces:
            if sp.type == 'VIEW_3D':
                rv3d = sp.region_3d
                if getattr(sp, "region_quadviews", None):
                    for reg, q in zip(
                            [x for x in self._area.regions
                             if x.type == 'WINDOW'], sp.region_quadviews):
                        if reg == r:
                            rv3d = q
                break
        if rv3d is None:
            return None
        try:
            return location_3d_to_region_2d(r, rv3d, self._pivot)
        except Exception:
            return None

    def _status(self, context):
        if self._area is not None:
            self._area.header_text_set(
                "Rescale Tree  " + self._label() + "    (pivot: tree "
                "origin · type a factor · Ctrl: steps of 0.1 · Enter / "
                "click: apply · Esc / right click: cancel)")

    def _preview(self):
        m = Matrix.Scale(self.factor, 4)
        m.translation = self._pivot * (1.0 - self.factor)
        for o, _basis, world in self._basis:
            o.matrix_world = m @ world

    def _restore(self):
        for o, basis, _world in self._basis:
            o.matrix_basis = basis
        # (matrix_world only follows at the next evaluation, and the
        # rescale reads it)
        bpy.context.view_layer.update()

    def _finish(self, context):
        to = _to()
        h = getattr(self, "_handle", None)
        if h is not None:
            bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
            self._handle = None
        to.watch_paused[0] = False
        area = self._area or context.area
        try:
            area.header_text_set(None)
            area.tag_redraw()
        except Exception:
            pass

    def _from_mouse(self, context, event):
        cur = Vector(self._mouse)
        start = Vector(self._start)
        piv = self._pivot_2d(context) if self._use_pivot else None
        if piv is not None and (start - piv).length > 1.0:
            f = (cur - piv).length / (start - piv).length
        else:
            # The origin is off screen / under the mouse: drag sideways.
            f = math.exp((cur.x - start.x) / 250.0)
        f *= self._base_factor
        if event.ctrl:
            f = round(f * 10.0) / 10.0
        return min(MAX_FACTOR, max(MIN_FACTOR, f))

    def modal(self, context, event):
        try:
            return self._modal(context, event)
        except Exception as e:
            # Never leave the tree half scaled or the watcher paused.
            try:
                self._restore()
            finally:
                self._finish(context)
            self.report({'ERROR'}, f"Rescale Tree stopped: {e}")
            return {'CANCELLED'}

    def _modal(self, context, event):
        if event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
                          'TRACKPADPAN', 'TRACKPADZOOM'}:
            # Look around while scaling; the drag starts over from the
            # factor reached so far (the pivot moved on screen).
            self._rebase = True
            return {'PASS_THROUGH'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._restore()
            self._finish(context)
            return {'CANCELLED'}
        if (event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}
                and event.value == 'PRESS'):
            self._restore()
            self._finish(context)
            if abs(self.factor - 1.0) < 1e-6:
                return {'CANCELLED'}
            return self.execute(context)
        if event.value == 'PRESS' and event.type == 'BACK_SPACE':
            self._typed = self._typed[:-1]
        elif event.value == 'PRESS' and event.unicode \
                and event.unicode in "0123456789.,":
            ch = "." if event.unicode == "," else event.unicode
            if ch != "." or "." not in self._typed:
                self._typed += ch
        elif event.type == 'MOUSEMOVE':
            self._mouse = self._local(event)
            if self._rebase:
                self._rebase = False
                self._start = self._mouse
                self._base_factor = self.factor
                piv = self._pivot_2d(context)
                self._use_pivot = (piv is not None and
                                   (Vector(self._start) - piv).length > 30.0)
        else:
            return {'RUNNING_MODAL'}
        if self._typed:
            try:
                f = float(self._typed)
            except ValueError:
                f = 0.0
            if f > 0.0:
                self.factor = min(MAX_FACTOR, max(MIN_FACTOR, f))
        else:
            self.factor = self._from_mouse(context, event)
        self._preview()
        self._status(context)
        self._area.tag_redraw()
        return {'RUNNING_MODAL'}

    def draw(self, context):
        col = self.layout.column()
        col.use_property_split = True
        col.prop(self, "factor")
        col.prop(self, "regen_lods")


classes = (ARANTOOLS_OT_TreeRescale,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
