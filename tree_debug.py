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
    for n, k in (("UVMap1", "uv1"), ("UVMap2", "uv2"), ("UVMap3", "uv3"), ("UVMap6", "uv6")):
        if n in uv:
            out[k] = uv[n][tl]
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
    lay = me.uv_layers.get("UVMap6")          # branch ID (optional)
    if lay is not None:
        a = np.empty(nl * 2, np.float32)
        lay.data.foreach_get("uv", a)
        uv["UVMap6"] = a.reshape(-1, 2)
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
        st["_pivots_val"] = piv[:2000].tolist()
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
# Channel views: one data channel painted on the mesh, flat and unlit
# ============================================================================

# key, label, what it means in the wind shader, ramp ('heat' = false colour
# for positions / heights, 'grey' = black -> white)
CHANNELS = (
    ('UV1_U', "U", "UV1 U = pivot X (where the part bends)", 'heat'),
    ('UV1_V', "V", "UV1 V = pivot Y + 1", 'heat'),
    ('UV2_U', "U", "UV2 U = pivot Z (height of the pivot)", 'heat'),
    ('UV2_V', "V", "UV2 V = tree max Z (whole-tree height)", 'heat'),
    ('UV3_U', "U", "UV3 U = 0 (wind data flag)", 'grey'),
    ('UV3_V', "V", "UV3 V = 1 (wind data flag)", 'grey'),
    ('UV6_U', "U", "UV6 U = branch random 0..1 (one value per branch: colour variation)", 'heat'),
    ('UV6_V', "V", "UV6 V = branch order 0..1", 'heat'),
    ('COL_R', "R", "Colour R = part: 0.0001 trunk, 0.001 branch / leaf", 'grey'),
    ('COL_G', "G", "Colour G = 0.001 on leaves, 0 on wood", 'grey'),
    ('COL_B', "B", "Colour B = flutter, one value per leaf", 'grey'),
    ('COL_A', "A", "Colour A = wood: base 0 -> tip 1; leaves 1", 'grey'),
    ('COL_RGB', "RGB", "Colour R G B, each stretched to its range", 'grey'),
)
_CH = {c[0]: c for c in CHANNELS}
VIEWS = tuple([('OFF', "Off", "", 'HIDE_ON', 0)]
              + [(c[0], c[0].replace("_", " "), c[2], 'NONE', i + 1)
                 for i, c in enumerate(CHANNELS)])


def _values(v, ch):
    src, k = {'UV1': ("uv1", None), 'UV2': ("uv2", None), 'UV3': ("uv3", None),
              'UV6': ("uv6", None),
              'COL': ("col", None)}[ch.split("_")[0]]
    a = v.get(src)
    if a is None:
        return None
    comp = ch.split("_")[1]
    idx = {'U': 0, 'V': 1, 'R': 0, 'G': 1, 'B': 2, 'A': 3}.get(comp)
    return a[:, :3] if comp == 'RGB' else a[:, idx]


def channel_range(tree, ch):
    vals = [_values(st["_view"], ch) for _, st in tree["parts"] if st.get("_view")]
    vals = [x for x in vals if x is not None and len(x)]
    if not vals:
        return None
    a = np.concatenate(vals)
    if a.ndim == 2:
        return [(float(a[:, k].min()), float(a[:, k].max())) for k in range(3)]
    return (float(a.min()), float(a.max()))


def _heat(t):
    # blue -> cyan -> green -> yellow -> red
    t = np.clip(t, 0, 1)
    r = np.clip(1.5 - np.abs(4 * t - 3), 0, 1)
    g = np.clip(1.5 - np.abs(4 * t - 2), 0, 1)
    b = np.clip(1.5 - np.abs(4 * t - 1), 0, 1)
    return np.column_stack((r, g, b)).astype(np.float32)


def _norm(a, r):
    lo, hi = r
    return np.full(a.shape, 0.5, np.float32) if hi - lo < 1e-9 else (a - lo) / (hi - lo)


def _tree_view(context):
    """The tree the panel shows (its data is painted), or None = all."""
    from . import tree_object as _to
    from . import tree_data_only as _do
    o = context.active_object
    t = _do.data_trunk_of(o)
    if t is None and o is not None:
        try:
            t = _to.tree_of(o)
        except Exception:
            t = None
    return t.name if t is not None else None


def _shown_trees():
    return list(_CACHE["trees"])          # the view paints EVERY tree


def all_range(ch):
    """One range across all trees: the same colour = the same value."""
    rs = [channel_range(t, ch) for t in _CACHE["trees"]]
    rs = [r for r in rs if r is not None]
    if not rs:
        return None
    if ch == 'COL_RGB':
        return [(min(r[k][0] for r in rs), max(r[k][1] for r in rs)) for k in range(3)]
    return (min(r[0] for r in rs), max(r[1] for r in rs))


def _build_batch(ch):
    import gpu
    from gpu_extras.batch import batch_for_shader
    kind = _CH[ch][3]
    pos, col = [], []
    r = all_range(ch)
    if r is None:
        return None
    for t in _shown_trees():
        for _, st in t["parts"]:
            v = st.get("_view")
            a = _values(v, ch) if v else None
            if a is None:
                continue
            c = np.ones((len(a), 4), np.float32)
            if ch == 'COL_RGB':
                for k in range(3):
                    c[:, k] = _norm(a[:, k], r[k])
            elif kind == 'heat':
                c[:, :3] = _heat(_norm(a, r))
            else:
                c[:, :3] = _norm(a, r)[:, None]
            pos.append(v["pos"]); col.append(c)
    if not pos:
        return None
    sh = gpu.shader.from_builtin('SMOOTH_COLOR')
    return sh, batch_for_shader(sh, 'TRIS', {"pos": np.concatenate(pos),
                                             "color": np.concatenate(col)})


def _draw_view():
    import gpu
    ch = bpy.context.scene.arantools_tree_data.debug_view
    if ch == 'OFF':
        return
    b = _CACHE.get("batch")
    if b is None or _CACHE.get("batch_mode") != ch:
        b = _build_batch(ch)
        _CACHE["batch"], _CACHE["batch_mode"] = b, ch
    if b is None:
        return
    # its own depth: the painted tree fully covers the real mesh (no
    # z-fighting with the surface it sits on)
    fb = gpu.state.active_framebuffer_get()
    fb.clear(depth=1.0)
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.depth_mask_set(True)
    b[0].bind()
    b[1].draw(b[0])
    gpu.state.depth_test_set('NONE')


def _fmt(v):
    return f"{v:.4g}" if v != 0 and abs(v) < 0.01 else f"{v:.2f}"


def _draw_labels():
    """Numbers ON the mesh: each pivot's value for the UV channel shown,
    plus the channel legend (name, meaning, min / max) top-left."""
    import blf
    import gpu
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    ctx = bpy.context
    ch = ctx.scene.arantools_tree_data.debug_view
    if ch == 'OFF':
        return
    region, rv3d = ctx.region, ctx.region_data
    fid = 0
    blf.size(fid, 13)
    trees = _shown_trees()
    k = {'UV1_U': 0, 'UV1_V': 1, 'UV2_U': 2}.get(ch)
    if k is not None or ch == 'UV2_V':
        n = 0
        placed = []
        for t in trees:
            for role, st in t["parts"]:
                if role == "Hair":
                    continue            # one root per strand: thousands
                for w, val in zip(st.get("_pivots_world", []), st.get("_pivots_val", [])):
                    if n >= 60:
                        break
                    p = location_3d_to_region_2d(region, rv3d, w)
                    if p is None or any((p.x - q.x) ** 2 + (p.y - q.y) ** 2 < 45 ** 2
                                        for q in placed):
                        continue
                    placed.append(p)
                    if ch == 'UV2_V':
                        txt = "max Z " + " ".join(_fmt(z) for z in st.get("max_z", [])[:1])
                    else:
                        txt = ("X ", "Y ", "Z ")[k] + _fmt(val[k] + (1.0 if ch == 'UV1_V' else 0.0))
                    blf.color(fid, 0, 0, 0, 0.8)
                    blf.position(fid, p.x + 7, p.y - 1, 0)
                    blf.draw(fid, txt)
                    blf.color(fid, 1, 1, 1, 1)
                    blf.position(fid, p.x + 6, p.y, 0)
                    blf.draw(fid, txt)
                    n += 1
                if ch == 'UV2_V':
                    break          # one max Z label per tree
    # legend
    c = _CH[ch]
    rng = [channel_range(t, ch) for t in trees]
    rng = [r for r in rng if r is not None]
    x, y = 70, 90                         # bottom-left, clear of the toolbars
    blf.size(fid, 15)
    blf.color(fid, 1, 1, 1, 1)
    blf.position(fid, x, y, 0)
    blf.draw(fid, c[2])
    if rng and ch != 'COL_RGB':
        lo, hi = min(r[0] for r in rng), max(r[1] for r in rng)
        from gpu_extras.batch import batch_for_shader
        sh = gpu.shader.from_builtin('SMOOTH_COLOR')
        steps = 32
        ts = np.linspace(0, 1, steps + 1)
        cols = _heat(ts) if c[3] == 'heat' else np.repeat(ts[:, None], 3, 1).astype(np.float32)
        verts, vc = [], []
        for i in range(steps):
            x0 = x + 60 + i * 6
            for (px, py), cc in (((x0, y - 26), cols[i]), ((x0 + 6, y - 26), cols[i + 1]),
                                 ((x0 + 6, y - 12), cols[i + 1]), ((x0, y - 26), cols[i]),
                                 ((x0 + 6, y - 12), cols[i + 1]), ((x0, y - 12), cols[i])):
                verts.append((px, py)); vc.append((*cc, 1.0))
        batch_for_shader(sh, 'TRIS', {"pos": verts, "color": vc}).draw(sh)
        blf.size(fid, 13)
        blf.position(fid, x, y - 24, 0)
        blf.draw(fid, _fmt(lo))
        blf.position(fid, x + 60 + steps * 6 + 8, y - 24, 0)
        blf.draw(fid, _fmt(hi))


def set_view(context):
    ch = context.scene.arantools_tree_data.debug_view
    _CACHE["view_tree"] = _tree_view(context)
    if ch != 'OFF':
        if not _CACHE["trees"]:
            collect(context)
        if _DRAW.get("view") is None:
            _DRAW["view"] = bpy.types.SpaceView3D.draw_handler_add(
                _draw_view, (), 'WINDOW', 'POST_VIEW')
            _DRAW["labels"] = bpy.types.SpaceView3D.draw_handler_add(
                _draw_labels, (), 'WINDOW', 'POST_PIXEL')
    else:
        for k in ("view", "labels"):
            if _DRAW.get(k) is not None:
                bpy.types.SpaceView3D.draw_handler_remove(_DRAW[k], 'WINDOW')
                _DRAW[k] = None
    _CACHE["batch"] = None
    for a in context.screen.areas:
        a.tag_redraw()


class ARANTOOLS_OT_TreeDebugChannel(Operator):
    """Paint this data channel on the tree (click again to turn it off)"""
    bl_idname = "arantools.tree_debug_channel"
    bl_label = "Show Channel"
    bl_options = {'REGISTER'}

    channel: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, props):
        return _CH[props.channel][2] if props.channel in _CH else "Off"

    def execute(self, context):
        s = context.scene.arantools_tree_data
        s.debug_view = 'OFF' if s.debug_view == self.channel else self.channel
        return {'FINISHED'}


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
        _CACHE["view_tree"] = _tree_view(context)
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


def _group(parts):
    """[(label, role, count, verts, warnings)]: leaves that are copies of one
    another (Palm_Frond_01..16) become one row."""
    import re
    rows = {}
    for role, st in parts:
        base = re.sub(r"[ ._-]?\d+$", "", st.get("name", "?"))
        r = rows.setdefault((role, base), [0, 0, set()])
        r[0] += 1
        r[1] += st.get("verts", 0)
        r[2].update(st.get("warn", []))
        if "error" in st:
            r[2].add(st["error"])
    return [(b, role, n, v, sorted(w)) for (role, b), (n, v, w) in rows.items()]


def draw(layout, context, only=None):
    """The Debug tab: channel buttons that paint the data on the mesh."""
    s = context.scene.arantools_tree_data
    row = layout.row(align=True)
    row.operator("arantools.tree_debug_refresh", text="Refresh", icon='FILE_REFRESH')
    row.operator("arantools.tree_debug_pivots", icon='EMPTY_AXIS', depress=pivots_shown(),
                 text="Hide Pivots" if pivots_shown() else "Show Pivots")
    t = next((x for x in _CACHE["trees"] if x["tree"] == only), None)
    if t is None:
        layout.label(text="Refresh to read the data.", icon='INFO')
        return
    cur = s.debug_view
    box = layout.box()
    for group, keys in (("UV1", ('UV1_U', 'UV1_V')), ("UV2", ('UV2_U', 'UV2_V')),
                        ("UV3", ('UV3_U', 'UV3_V')), ("UV6", ('UV6_U', 'UV6_V')),
                        ("Colour", ('COL_R', 'COL_G', 'COL_B', 'COL_A', 'COL_RGB'))):
        r = box.row(align=True)
        lab = r.row()
        lab.ui_units_x = 3
        lab.label(text=group)
        for k in keys:
            r.operator("arantools.tree_debug_channel", text=_CH[k][1],
                       depress=(cur == k)).channel = k
    if cur != 'OFF':
        c = _CH[cur]
        rng = all_range(cur)
        info = box.column(align=True)
        info.label(text=c[2], icon='INFO')
        if rng is not None and cur != 'COL_RGB':
            info.label(text=f"All trees  {_fmt(rng[0])}  ->  {_fmt(rng[1])}")
    parts = layout.column(align=True)
    for label, role, n, verts, warn in _group(t["parts"]):
        r = parts.row(align=True)
        r.label(text=f"{role}: {label}" + (f"  x{n}" if n > 1 else ""),
                icon='ERROR' if warn else 'CHECKMARK')
        sub = r.row()
        sub.alignment = 'RIGHT'
        sub.active = False
        sub.label(text=f"{verts:,} verts")
        for w in warn:
            parts.label(text=w, icon='ERROR')
    for w in t["warn"]:
        layout.label(text=w, icon='ERROR')


_classes = (ARANTOOLS_OT_TreeDebugChannel, ARANTOOLS_OT_TreeDebugRefresh, ARANTOOLS_OT_TreeDebugPivots,
            ARANTOOLS_OT_TreeDebugColour, ARANTOOLS_OT_TreeDebugSelect)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for k in ("view", "labels"):
        if _DRAW.get(k) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW[k], 'WINDOW')
            _DRAW[k] = None
    if _DRAW["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW["handle"], 'WINDOW')
        _DRAW["handle"] = None
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)


def leave_debug(context):
    """Back to a normal Blender view when the tree panel leaves Debug."""
    s = context.scene.arantools_tree_data
    if s.debug_view != 'OFF':
        s.debug_view = 'OFF'
    if pivots_shown():
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW["handle"], 'WINDOW')
        _DRAW["handle"] = None
        for a in context.screen.areas:
            a.tag_redraw()
