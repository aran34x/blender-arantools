"""Tree Debug tab: the wind data of EVERY tree in the scene (generated and
manual meshes), read from the evaluated meshes - exactly what the FBX export
will carry.

Per tree: kind, location, and per part (wood / leaves / trunk / hair ...):
verts, UV layers in TexCoord order, UVMap1 pivot X/Y, UVMap2 base Z + tree
max Z, UVMap3, 'Attribute' colour R/G/B/A ranges, number of distinct pivots,
and checks (missing UVs, wrong order, UVMap3 != (0,1), tree max Z that
differs between parts). Stats are gathered by Refresh (not in draw).
Show Pivots draws every distinct pivot in the viewport (trunk = red,
others = yellow) and a line up to the tree max Z.
"""
import time
import bpy
import numpy as np
from bpy.types import Operator

_CACHE = {"time": 0.0, "trees": []}
_DRAW = {"handle": None}
WIND_UVS = ('UVMap1', 'UVMap2', 'UVMap3')


# ============================================================================
# Collect
# ============================================================================

def _trees(context):
    """[(tree object, kind, [(role, part object, pivot space object)])]"""
    from . import tree_object as _to
    from . import tree_data_only as _do
    out = []
    for o in context.scene.objects:
        if _to.is_tree(o):
            parts = []
            w = _to.wood_of(o)
            lv = _to.leaves_obj_of(o)
            if w is not None:
                parts.append(("Wood", w, w))
            if lv is not None:
                parts.append(("Leaves", lv, w or o))
            out.append((o, "Generated", parts))
        elif o.get("arantools_data_trunk"):
            parts = [("Trunk", o, o)]
            hair = _do.hair_of(o)
            for lf in _do.leaves_of(o):
                role = "Hair" if lf == hair else "Leaves"
                parts.append((role, lf, o))
            out.append((o, "Manual meshes", parts))
    return sorted(out, key=lambda t: t[0].name)


def _rng(a):
    return (float(a.min()), float(a.max())) if a.size else (0.0, 0.0)


def _view_arrays(me, mw, space, uv, col):
    """Per-triangle-corner arrays for the viewport views, in WORLD space:
    pos (pushed 1 cm out along the normal so it sits on the surface),
    pivot (world), bend weight 0..1 (height above the pivot / up to tree
    max Z, in the pivot's space), and the 'Attribute' colour."""
    me.calc_loop_triangles()
    nt = len(me.loop_triangles)
    if nt == 0:
        return None
    tl = np.empty(nt * 3, np.int32)
    me.loop_triangles.foreach_get("loops", tl)
    cv = np.empty(len(me.loops), np.int32)
    me.loops.foreach_get("vertex_index", cv)
    co = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)[cv[tl]]
    try:
        cn = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get("vector", cn)
        co = co + cn.reshape(-1, 3)[tl] * 0.01
    except Exception:
        pass
    m = np.array(mw, np.float32)
    pos = co @ m[:3, :3].T + m[:3, 3]
    out = {"pos": pos}
    if col is not None:
        out["col"] = col[tl]
    if "UVMap1" in uv and "UVMap2" in uv:
        u1, u2 = uv["UVMap1"][tl], uv["UVMap2"][tl]
        pv = np.column_stack((u1[:, 0], u1[:, 1] - 1.0, u2[:, 0]))
        sm = np.array(space.matrix_world, np.float32)
        out["piv"] = pv @ sm[:3, :3].T + sm[:3, 3]
        # height in the pivot's (space) frame
        inv = np.linalg.inv(sm)
        zs = (pos @ inv[:3, :3].T + inv[:3, 3])[:, 2]
        out["bend"] = np.clip((zs - u2[:, 0]) / np.maximum(u2[:, 1] - u2[:, 0], 1e-3), 0.0, 1.0)
    return out


def _part_stats(obj, space, dg, me=None, mw=None):
    if me is None:
        ev = obj.evaluated_get(dg)
        try:
            me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True,
                                                 depsgraph=dg)
        except Exception as e:
            return {"error": str(e)}
    st = {"name": obj.name, "verts": len(me.vertices), "uvs": [u.name for u in me.uv_layers],
          "warn": [], "note": []}
    nl = len(me.loops)
    uv = {}
    for n in WIND_UVS:
        lay = me.uv_layers.get(n)
        if lay is None:
            st["warn"].append(f"no {n}")
            continue
        a = np.empty(nl * 2, np.float32)
        lay.data.foreach_get("uv", a)
        uv[n] = a.reshape(-1, 2)
    if "UVMap1" in uv:
        st["pivot_x"] = _rng(uv["UVMap1"][:, 0])
        st["pivot_y"] = _rng(uv["UVMap1"][:, 1] - 1.0)       # V = Y + 1
    if "UVMap2" in uv:
        st["base_z"] = _rng(uv["UVMap2"][:, 0])
        mz = np.unique(uv["UVMap2"][:, 1].round(3))
        st["max_z"] = [float(v) for v in mz[:4]]
    if "UVMap3" in uv:
        u3 = np.unique(uv["UVMap3"].round(4), axis=0)
        if len(u3) != 1 or tuple(u3[0]) != (0.0, 1.0):
            st["warn"].append("UVMap3 != (0,1)")
    if len(uv) == 3:
        piv = np.column_stack((uv["UVMap1"][:, 0], uv["UVMap1"][:, 1] - 1.0, uv["UVMap2"][:, 0]))
        piv = np.unique(piv.round(3), axis=0)
        st["pivots"] = len(piv)
        m = np.array(space.matrix_world)
        w = piv @ m[:3, :3].T + m[:3, 3]
        st["_pivots_world"] = w[:2000].tolist()
        st["_top_world"] = None
    # TexCoord order: artist UV first, then UVMap1..3
    names = st["uvs"]
    if all(n in names for n in WIND_UVS):
        i = [names.index(n) for n in WIND_UVS]
        if i != sorted(i) or i[0] != 1:
            if i == sorted(i):
                st["note"].append("artist UV not first: the export puts it first")
            else:
                st["warn"].append("UV order wrong")
    ca = me.color_attributes.get("Attribute")
    if ca is None:
        st["warn"].append("no 'Attribute' colour")
    else:
        c = np.empty(len(ca.data) * 4, np.float32)
        ca.data.foreach_get("color", c)
        c = c.reshape(-1, 4)
        st["col"] = [_rng(c[:, k]) for k in range(4)]
        st["_col"] = c
        if me.color_attributes.active_color is None or me.color_attributes.active_color.name != "Attribute":
            st["note"].append("'Attribute' not the active colour: the export sets it")
    try:
        st["_view"] = _view_arrays(me, mw if mw is not None else obj.matrix_world, space,
                                   uv, st.pop("_col", None))
    except Exception as e:
        st["note"].append(f"view: {e}")
    bpy.data.meshes.remove(me)
    return st


def collect(context):
    dg = context.evaluated_depsgraph_get()
    res = []
    from . import tree_data_only as _do
    for tree, kind, parts in _trees(context):
        if kind == "Manual meshes":
            try:      # the data the tool writes on export
                ps = [(role, _part_stats(o, tree, dg, me, tree.matrix_world))
                      for role, o, me in _do.data_meshes(tree, dg)]
            except Exception as e:
                ps = [("Trunk", {"name": tree.name, "error": str(e)})]
        else:
            ps = [(role, _part_stats(o, sp, dg)) for role, o, sp in parts]
        mz = {round(z, 2) for _, s in ps for z in s.get("max_z", [])}
        warn = []
        if len(mz) > 1:
            warn.append(f"tree max Z differs between parts: {sorted(mz)}")
        if not parts:
            warn.append("no parts")
        res.append({"tree": tree.name, "kind": kind, "loc": tuple(tree.matrix_world.translation),
                    "parts": ps, "warn": warn})
    _CACHE["trees"] = res
    _CACHE["time"] = time.time()
    _CACHE["batch"] = None
    return res


# ============================================================================
# Views: the wind data drawn ON the trees in the viewport
# ============================================================================

VIEWS = (('OFF', "Off", "No data view", 'HIDE_ON', 0),
         ('PARTS', "Parts", "Colour R/G: trunk red, branches orange, leaves green; "
          "wood brightness = branch_t (Alpha)", 'MESH_DATA', 1),
         ('PIVOTS', "Pivot Groups", "One colour per pivot: everything that bends "
          "around the same point has the same colour", 'EMPTY_AXIS', 2),
         ('BEND', "Bend Weight", "How far above its pivot, up to tree max Z "
          "(UVMap2): black = rigid, white = bends most", 'MOD_SIMPLEDEFORM', 3),
         ('FLUTTER', "Flutter", "Colour B: the per-leaf flutter value", 'FORCE_TURBULENCE', 4))


def _hue(h):
    h = (h % 1.0) * 6.0
    i = np.floor(h).astype(int) % 6
    f = h - np.floor(h)
    q, t = 1 - f, f
    r = np.choose(i, [1, q, 0, 0, t, 1]); g = np.choose(i, [t, 1, 1, q, 0, 0])
    b = np.choose(i, [0, 0, t, 1, 1, q])
    return np.column_stack((r, g, b)).astype(np.float32)


def _view_colours(v, mode):
    n = len(v["pos"])
    c = np.ones((n, 4), np.float32)
    if mode == 'PARTS' and "col" in v:
        a = v["col"]
        leaf = a[:, 1] > 0.0005
        trunk = (a[:, 0] < 0.0005) & ~leaf
        c[:, :3] = (0.95, 0.55, 0.1)
        c[trunk, :3] = (0.9, 0.12, 0.08)
        c[leaf, :3] = (0.2, 0.85, 0.25)
        k = ~leaf
        c[k, :3] *= (0.35 + 0.65 * np.clip(a[k, 3], 0, 1))[:, None]
    elif mode == 'PIVOTS' and "piv" in v:
        key = np.round(v["piv"], 1)
        h = np.mod(key[:, 0] * 0.1031 + key[:, 1] * 0.1137 + key[:, 2] * 0.1093, 1.0)
        h = np.mod(np.sin(h * 437.585) * 0.5 + 0.5 + key[:, 2] * 0.013, 1.0)
        c[:, :3] = _hue(h)
    elif mode == 'BEND' and "bend" in v:
        c[:, :3] = v["bend"][:, None]
    elif mode == 'FLUTTER' and "col" in v:
        b = np.clip(v["col"][:, 2], 0, 1)
        c[:, :3] = np.column_stack((b, b, b * 0.6 + 0.4))
    else:
        c[:, :3] = 0.3
    return c


def _build_batch(mode):
    import gpu
    from gpu_extras.batch import batch_for_shader
    pos, col = [], []
    for t in _CACHE["trees"]:
        for _, st in t["parts"]:
            v = st.get("_view")
            if v:
                pos.append(v["pos"]); col.append(_view_colours(v, mode))
    if not pos:
        return None
    sh = gpu.shader.from_builtin('SMOOTH_COLOR')
    return sh, batch_for_shader(sh, 'TRIS', {"pos": np.concatenate(pos),
                                             "color": np.concatenate(col)})


def _draw_view():
    import gpu
    mode = bpy.context.scene.arantools_tree_data.debug_view
    if mode == 'OFF':
        return
    b = _CACHE.get("batch")
    if b is None or _CACHE.get("batch_mode") != mode:
        b = _build_batch(mode)
        _CACHE["batch"], _CACHE["batch_mode"] = b, mode
    if b is None:
        return
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.depth_mask_set(True)
    b[0].bind()
    b[1].draw(b[0])
    gpu.state.depth_test_set('NONE')


def set_view(context):
    mode = context.scene.arantools_tree_data.debug_view
    if mode != 'OFF':
        if not _CACHE["trees"]:
            collect(context)
        if _DRAW.get("view") is None:
            _DRAW["view"] = bpy.types.SpaceView3D.draw_handler_add(
                _draw_view, (), 'WINDOW', 'POST_VIEW')
    elif _DRAW.get("view") is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW["view"], 'WINDOW')
        _DRAW["view"] = None
    _CACHE["batch"] = None
    for a in context.screen.areas:
        a.tag_redraw()


# ============================================================================
# Viewport pivots
# ============================================================================

def _draw_pivots():
    import gpu
    from gpu_extras.batch import batch_for_shader
    sh = gpu.shader.from_builtin('POINT_UNIFORM_COLOR')
    gpu.state.point_size_set(9.0)
    gpu.state.depth_test_set('NONE')
    for t in _CACHE["trees"]:
        for role, st in t["parts"]:
            pts = st.get("_pivots_world")
            if not pts:
                continue
            col = (1.0, 0.15, 0.1, 1.0) if role in ("Trunk", "Wood") else (1.0, 0.85, 0.1, 1.0)
            sh.bind()
            sh.uniform_float("color", col)
            batch_for_shader(sh, 'POINTS', {"pos": pts}).draw(sh)
    gpu.state.point_size_set(1.0)


def pivots_shown():
    return _DRAW["handle"] is not None


class ARANTOOLS_OT_TreeDebugRefresh(Operator):
    """Read the wind data of every tree in the scene (UVs, vertex colour,
pivots) from the evaluated meshes"""
    bl_idname = "arantools.tree_debug_refresh"
    bl_label = "Refresh Tree Data"
    bl_options = {'REGISTER'}

    def execute(self, context):
        collect(context)
        for a in context.screen.areas:
            a.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDebugPivots(Operator):
    """Show / hide every tree's pivots in the viewport (red = trunk / wood,
yellow = leaves): where the wind bends each part around"""
    bl_idname = "arantools.tree_debug_pivots"
    bl_label = "Show Pivots"
    bl_options = {'REGISTER'}

    def execute(self, context):
        if _DRAW["handle"] is None:
            collect(context)
            _DRAW["handle"] = bpy.types.SpaceView3D.draw_handler_add(
                _draw_pivots, (), 'WINDOW', 'POST_VIEW')
        else:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW["handle"], 'WINDOW')
            _DRAW["handle"] = None
        for a in context.screen.areas:
            a.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDebugColour(Operator):
    """Solid viewport: show the 'Attribute' vertex colour (the wind colour
data) instead of the material colour, or back"""
    bl_idname = "arantools.tree_debug_colour"
    bl_label = "View Wind Colour"
    bl_options = {'REGISTER'}

    def execute(self, context):
        sh = context.space_data.shading if context.space_data and \
            context.space_data.type == 'VIEW_3D' else None
        if sh is None:
            for a in context.screen.areas:
                if a.type == 'VIEW_3D':
                    sh = a.spaces.active.shading
                    break
        if sh is None:
            return {'CANCELLED'}
        if sh.type == 'SOLID' and sh.color_type == 'VERTEX':
            sh.color_type = 'MATERIAL'
        else:
            sh.type = 'SOLID'
            sh.color_type = 'VERTEX'
        return {'FINISHED'}


class ARANTOOLS_OT_TreeDebugSelect(Operator):
    """Select this tree part"""
    bl_idname = "arantools.tree_debug_select"
    bl_label = "Select Part"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty()

    def execute(self, context):
        o = bpy.data.objects.get(self.name)
        if o is None or context.view_layer.objects.get(o.name) is None:
            return {'CANCELLED'}
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for s in context.selected_objects:
            s.select_set(False)
        o.hide_set(False)
        o.select_set(True)
        context.view_layer.objects.active = o
        return {'FINISHED'}


# ============================================================================
# UI
# ============================================================================

def _n(v):
    return f"{v:.4g}" if abs(v) < 0.01 and v != 0 else f"{v:.2f}"


def _f(r):
    return _n(r[0]) if abs(r[1] - r[0]) < 1e-6 else f"{_n(r[0])} .. {_n(r[1])}"


def draw(layout, context, only=None):
    """The Debug tab. only = tree name to show just that tree first-open."""
    row = layout.row(align=True)
    row.scale_y = 1.3
    row.operator("arantools.tree_debug_refresh", icon='FILE_REFRESH')
    row.operator("arantools.tree_debug_pivots", icon='EMPTY_AXIS', depress=pivots_shown(),
                 text="Hide Pivots" if pivots_shown() else "Show Pivots")
    row.operator("arantools.tree_debug_colour", icon='VPAINT_HLT', text="Wind Colour")
    vr = layout.row(align=True)
    vr.prop(context.scene.arantools_tree_data, "debug_view", expand=True)
    trees = _CACHE["trees"]
    if not trees:
        layout.label(text="Refresh to read every tree's data.", icon='INFO')
        return
    age = time.time() - _CACHE["time"]
    sub = layout.row()
    sub.active = False
    sub.label(text=f"{len(trees)} trees, read {int(age)} s ago")
    for t in sorted(trees, key=lambda t: (t["tree"] != only, t["tree"])):
        box = layout.box()
        head = box.row(align=True)
        bad = bool(t["warn"]) or any(s.get("warn") for _, s in t["parts"])
        head.label(text=t["tree"], icon='ERROR' if bad else 'CHECKMARK')
        k = head.row()
        k.alignment = 'RIGHT'
        k.active = False
        lx, ly, lz = t["loc"]
        k.label(text=f"{t['kind']}  ({lx:.0f}, {ly:.0f}, {lz:.0f})")
        for w in t["warn"]:
            box.label(text=w, icon='ERROR')
        for role, st in t["parts"]:
            col = box.column(align=True)
            r = col.row(align=True)
            r.operator("arantools.tree_debug_select", text=f"{role}: {st.get('name', '?')}",
                       icon='RESTRICT_SELECT_OFF', emboss=False).name = st.get("name", "")
            c = r.row()
            c.alignment = 'RIGHT'
            c.active = False
            c.label(text=f"{st.get('verts', 0):,} verts")
            if "error" in st:
                col.label(text=st["error"], icon='ERROR')
                continue
            g = col.column(align=True)
            g.scale_y = 0.8
            g.label(text="UVs: " + ", ".join(st["uvs"]))
            if "pivot_x" in st:
                g.label(text=f"UVMap1 pivot X {_f(st['pivot_x'])}   Y {_f(st['pivot_y'])}")
            if "base_z" in st:
                g.label(text=f"UVMap2 base Z {_f(st['base_z'])}   tree max Z "
                             + ", ".join(f"{z:.2f}" for z in st["max_z"]))
            if "pivots" in st:
                g.label(text=f"{st['pivots']} distinct pivot(s)")
            if "col" in st:
                cr = st["col"]
                g.label(text="Colour  R " + _f(cr[0]) + "  G " + _f(cr[1]) + "  B " + _f(cr[2])
                        + "  A " + _f(cr[3]))
            for w in st["warn"]:
                g.label(text=w, icon='ERROR')
            for w in st.get("note", []):
                g.label(text=w, icon='INFO')


_classes = (ARANTOOLS_OT_TreeDebugRefresh, ARANTOOLS_OT_TreeDebugPivots,
            ARANTOOLS_OT_TreeDebugColour, ARANTOOLS_OT_TreeDebugSelect)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    if _DRAW.get("view") is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW["view"], 'WINDOW')
        _DRAW["view"] = None
    if _DRAW["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW["handle"], 'WINDOW')
        _DRAW["handle"] = None
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
