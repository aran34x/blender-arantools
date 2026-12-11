import bpy
import os
from bpy.types import Operator


# Live state for the interactive Bake Preview mode (temp objects + layout).
_BAKE_PREVIEW = {}
# Cached island pairing per (low_name, high_name) so a bake reproduces exactly
# what was shown in the preview.
_MATCH_CACHE = {}


# ============================================================================
# Normal-map baking (high → low, by naming convention)
# ============================================================================
#
# The artist names a low-poly mesh "Object" and its high-poly counterpart
# "Object<high_suffix>" (default "_High"). This tool scans for those pairs,
# bakes a tangent-space normal map from each high onto its low (Cycles
# selected-to-active) OR from each low's own Multires modifier, writes the PNG
# to an output folder, then restores the scene to exactly its prior state.
#
# Output can be per-object, grouped by material, or grouped by hand — grouped
# members all bake into one shared texture for texture packing.


# ── Output folder ───────────────────────────────────────────────────────────

def _resolve_output_folder(props):
    """Return an absolute output folder, or "" if it can't be resolved."""
    raw = props.output_folder.strip()
    if raw:
        return bpy.path.abspath(raw)
    if bpy.data.filepath:
        return os.path.join(os.path.dirname(bpy.data.filepath), "Bakes")
    return ""


def _gpu_backend_label():
    """Return a short description of the enabled Cycles GPU backend
    (e.g. 'OPTIX: NVIDIA RTX 4090'), or "" if no GPU device is enabled."""
    try:
        prefs = bpy.context.preferences.addons['cycles'].preferences
        backend = prefs.compute_device_type
        if not backend or backend == 'NONE':
            return ""
        try:
            prefs.get_devices()
        except Exception:  # noqa: BLE001
            pass
        active = [d.name for d in prefs.devices
                  if getattr(d, 'use', False) and getattr(d, 'type', '') == backend]
        if active:
            return f"{backend}: {', '.join(active)}"
        return backend
    except (KeyError, AttributeError):
        return ""


# ── Pair / target resolution ─────────────────────────────────────────────────

def _find_bake_pairs(seeds, pool, props):
    """Return [(low, high, cage), ...]. `seeds` drive which pairs to bake;
    `pool` is where partners are resolved. Selecting either member finds the
    other (the seed is normalised to its low base name)."""
    high_suffix = props.high_suffix
    cage_suffix = props.cage_suffix
    by_name = {o.name: o for o in pool if o.type == 'MESH'}

    pairs = []
    seen = set()
    for seed in seeds:
        if seed.type != 'MESH':
            continue
        if high_suffix and seed.name.endswith(high_suffix):
            base = seed.name[:-len(high_suffix)]
        else:
            base = seed.name
        if base in seen:
            continue
        low = by_name.get(base)
        high = by_name.get(base + high_suffix) if high_suffix else None
        if low is None or high is None:
            continue
        seen.add(base)
        cage = None
        if props.use_cage and cage_suffix:
            cage = by_name.get(base + cage_suffix)
        pairs.append((low, high, cage))

    pairs.sort(key=lambda p: p[0].name.lower())
    return pairs


def _find_multires_targets(seeds, pool, props):
    """Return [low, ...] meshes that carry a Multires modifier (selecting the
    high resolves to its low; a lone low with multires is also picked up)."""
    high_suffix = props.high_suffix
    by_name = {o.name: o for o in pool if o.type == 'MESH'}
    targets = []
    seen = set()
    for seed in seeds:
        if seed.type != 'MESH':
            continue
        if high_suffix and seed.name.endswith(high_suffix):
            base = seed.name[:-len(high_suffix)]
        else:
            base = seed.name
        if base in seen:
            continue
        low = by_name.get(base)
        if low is None:
            continue
        if not any(m.type == 'MULTIRES' for m in low.modifiers):
            continue
        seen.add(base)
        targets.append(low)
    targets.sort(key=lambda o: o.name.lower())
    return targets


def _selected_mesh_objects(context):
    return [o for o in context.selected_objects if o.type == 'MESH']


def _resolve_group_members(group, pool, props, multires_mode):
    """Resolve a manual group's stored objects into bakeable members
    [(low, high, cage), ...], deduped by low name."""
    high_suffix = props.high_suffix
    cage_suffix = props.cage_suffix
    by_name = {o.name: o for o in pool if o.type == 'MESH'}

    members = []
    seen = set()
    for entry in group.members:
        obj = entry.obj
        if obj is None:
            continue
        name = obj.name
        if high_suffix and name.endswith(high_suffix):
            base = name[:-len(high_suffix)]
        else:
            base = name
        if base in seen:
            continue
        low = by_name.get(base)
        if low is None:
            continue
        if multires_mode:
            if not any(m.type == 'MULTIRES' for m in low.modifiers):
                continue
            seen.add(base)
            members.append((low, None, None))
        else:
            high = by_name.get(base + high_suffix) if high_suffix else None
            if high is None:
                continue
            seen.add(base)
            cage = by_name.get(base + cage_suffix) \
                if props.use_cage and cage_suffix else None
            members.append((low, high, cage))
    return members


# ── Island-isolation helpers (per-loose-part bake, no cross-bleed) ─────────────

def _loose_part_ids(mesh):
    """Return (part_id, num_parts) where part_id is a NumPy int array giving the
    loose-part index (0..num_parts-1) of every vertex. Union-find over edges,
    vectorised where possible so it stays fast on dense high meshes."""
    import numpy as np
    n = len(mesh.vertices)
    if n == 0:
        return np.empty(0, dtype=np.int32), 0

    # Plain Python list + ints — far faster to iterate than NumPy row access.
    parent = list(range(n))

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:        # path compression
            parent[x], x = root, parent[x]
        return root

    ev = np.empty(len(mesh.edges) * 2, dtype=np.int64)
    mesh.edges.foreach_get('vertices', ev)
    ev = ev.tolist()
    for i in range(0, len(ev), 2):
        a, b = find(ev[i]), find(ev[i + 1])
        if a != b:
            parent[a] = b

    # Flatten every chain to its root, then compact roots to 0..P-1.
    roots = np.array([find(i) for i in range(n)], dtype=np.int64)
    uniq, part_id = np.unique(roots, return_inverse=True)
    return part_id.astype(np.int32), len(uniq)


def _world_coords_np(obj):
    """World-space vertex coordinates of `obj` as an (N, 3) float32 array."""
    import numpy as np
    me = obj.data
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3)
    M = np.array(obj.matrix_world, dtype=np.float32)
    return co @ M[:3, :3].T + M[:3, 3]


def _part_bounds(world, part_id, num_parts):
    """Per-part axis-aligned bounds. Returns (mins, maxs), each (num_parts, 3)."""
    import numpy as np
    mins = np.full((num_parts, 3), np.inf, dtype=np.float32)
    maxs = np.full((num_parts, 3), -np.inf, dtype=np.float32)
    np.minimum.at(mins, part_id, world)
    np.maximum.at(maxs, part_id, world)
    return mins, maxs


def _part_centroids(world, part_id, num_parts):
    """Mean position of each part. Returns (num_parts, 3) float32."""
    import numpy as np
    sums = np.zeros((num_parts, 3), dtype=np.float64)
    counts = np.zeros(num_parts, dtype=np.int64)
    np.add.at(sums, part_id, world)
    np.add.at(counts, part_id, 1)
    counts = np.maximum(counts, 1)
    return (sums / counts[:, None]).astype(np.float32)


def _centroid_dmatrix(low_centroids, high_centroids):
    """(low_P, high_P) matrix of centroid-to-centroid distances."""
    import numpy as np
    return np.linalg.norm(
        low_centroids[:, None, :] - high_centroids[None, :, :], axis=2)


def _nearest_dmatrix(low_world, low_pid, low_P, high_world, high_pid, high_P,
                     samples):
    """(low_P, high_P) cost matrix for pairing. For each low part, cost to a
    high part = the MEAN nearest-surface distance over ALL of the low part's
    sampled points to that high part (the card lying along its own high feather
    wins). This is the matching that worked well.

    To stay fast we only evaluate each low part against its nearest CANDIDATE
    high parts by centroid (the true match is virtually always among them);
    everything else keeps the centroid distance as a fallback. Per-high-part
    KD-trees are built lazily from a capped sample. More `samples` => a more
    accurate mean (samples matter again)."""
    import numpy as np
    from mathutils.kdtree import KDTree

    lc = _part_centroids(low_world, low_pid, low_P)
    hc = _part_centroids(high_world, high_pid, high_P)
    D = _centroid_dmatrix(lc, hc).astype(np.float32)   # fallback baseline

    K = int(min(high_P, 16))                            # candidate count
    cand = np.argsort(D, axis=1)[:, :K]                 # nearest K by centroid

    cap = 4000
    trees = {}

    def _tree(hp):
        kd = trees.get(hp)
        if kd is None:
            idx = np.where(high_pid == hp)[0]
            if len(idx) > cap:
                idx = idx[np.linspace(0, len(idx) - 1, cap).astype(np.int64)]
            kd = KDTree(len(idx))
            for vi in idx.tolist():
                kd.insert(high_world[vi], 0)
            kd.balance()
            trees[hp] = kd
        return kd

    for li in range(low_P):
        sidx = np.where(low_pid == li)[0]
        if len(sidx) > samples:
            sidx = sidx[np.linspace(0, len(sidx) - 1, samples).astype(np.int64)]
        pts = low_world[sidx]
        for hp in cand[li]:
            hp = int(hp)
            kd = _tree(hp)
            total = 0.0
            for p in pts:
                total += kd.find(p)[2]
            D[li, hp] = total / len(pts)
    return D


def _assign_pairs(D):
    """Greedy bijective assignment from a distance matrix. Returns a
    list `low_to_high` where low_to_high[i] is the high index paired with low i,
    or -1 if unassigned.
    """
    import numpy as np
    P_low, P_high = D.shape
    rows, cols = np.unravel_index(np.argsort(D, axis=None), D.shape)
    low_to_high = [-1] * P_low
    used_l, used_h = set(), set()
    for li, hi in zip(rows.tolist(), cols.tolist()):
        if li in used_l or hi in used_h:
            continue
        low_to_high[li] = hi
        used_l.add(li)
        used_h.add(hi)
        if len(used_l) == P_low or len(used_h) == P_high:
            break
    return low_to_high


def _grid_offsets(low_world, low_pid, low_P, high_world, high_pid, high_P,
                  low_to_high, margin_factor):
    """World-space translation per part that lays each matched pair out on a
    square 3D grid, far enough apart (cell = biggest pair + margin) that no
    pair can reach another during baking. Returns (low_offsets, high_offsets),
    each (P, 3); the matched low/high pair share the same offset so they stay
    overlapped within their cell."""
    import numpy as np
    lmin, lmax = _part_bounds(low_world, low_pid, low_P)
    hmin, hmax = _part_bounds(high_world, high_pid, high_P)
    l2h = np.array(low_to_high, dtype=np.int64)

    pair_min = lmin.copy()
    pair_max = lmax.copy()
    valid = l2h >= 0
    if np.any(valid):
        pair_min[valid] = np.minimum(lmin[valid], hmin[l2h[valid]])
        pair_max[valid] = np.maximum(lmax[valid], hmax[l2h[valid]])

    pair_center = (pair_min + pair_max) * 0.5
    cell = float((pair_max - pair_min).max()) * (1.0 + max(0.0, margin_factor))
    cell = max(cell, 1e-4)

    cols = int(np.ceil(np.sqrt(low_P)))
    low_offsets = np.zeros((low_P, 3), dtype=np.float32)
    high_offsets = np.zeros((high_P, 3), dtype=np.float32)

    assigned_highs = set(h for h in low_to_high if h >= 0)
    for j in range(high_P):
        if j not in assigned_highs:
            high_offsets[j] = np.array([0.0, 0.0, -10000.0], dtype=np.float32)

    for i in range(low_P):
        r, c = divmod(i, cols)
        target = np.array([c * cell, r * cell, 0.0], dtype=np.float32)
        off = target - pair_center[i]
        low_offsets[i] = off
        if low_to_high[i] >= 0:
            high_offsets[low_to_high[i]] = off
    return low_offsets, high_offsets


def _island_palette(p):
    """`p` visually distinct RGBA colours (golden-ratio hue spacing)."""
    import colorsys
    out = []
    for i in range(p):
        h = (i * 0.61803398875) % 1.0
        s = 0.55 + 0.35 * ((i % 3) / 2.0)
        r, g, b = colorsys.hsv_to_rgb(h, s, 1.0)
        out.append((r, g, b, 1.0))
    return out


def _apply_part_offsets(obj, part_id, offsets):
    """Translate each vertex of `obj` by offsets[part_id[v]] (local == world,
    objects are expected to carry an identity matrix)."""
    import numpy as np
    me = obj.data
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3) + offsets[part_id]
    me.vertices.foreach_set('co', co.reshape(-1))
    me.update()


class _BakeVisibility:
    """Temporarily make objects bakeable — un-exclude / unhide the collections
    that hold them and clear their own viewport / render / select / eye
    hides — then put every flag back exactly as it was with restore().
    Cycles bake refuses hidden, render-disabled or unselectable objects."""

    def __init__(self, context):
        self.view_layer = context.view_layer
        self._seen = set()
        self._lc = []        # (layer_collection, exclude, hide_viewport)
        self._coll = []      # (collection, hide_viewport, hide_render, hide_select)
        self._obj = []       # (object, hide_viewport, hide_render, hide_select)
        self._eye = []       # objects that were hidden with hide_set (H)
        self._lc_seen = set()
        self._coll_seen = set()
        self.changed = 0

    @staticmethod
    def _paths(lc, obj, path, out):
        path = path + [lc]
        if obj.name in lc.collection.objects:
            out.append(path)
        for ch in lc.children:
            _BakeVisibility._paths(ch, obj, path, out)

    @staticmethod
    def _cost(path):
        n = 0
        for lc in path:
            c = lc.collection
            n += lc.exclude + lc.hide_viewport + c.hide_viewport \
                + c.hide_render + c.hide_select
        return n

    def _open(self, lc, is_root):
        key = lc.as_pointer()
        if key not in self._lc_seen:
            self._lc_seen.add(key)
            if (not is_root and lc.exclude) or lc.hide_viewport:
                self._lc.append((lc, lc.exclude, lc.hide_viewport))
                if not is_root:
                    lc.exclude = False
                lc.hide_viewport = False
                self.changed += 1
        c = lc.collection
        key = c.as_pointer()
        if key not in self._coll_seen:
            self._coll_seen.add(key)
            if c.hide_viewport or c.hide_render or c.hide_select:
                self._coll.append((c, c.hide_viewport, c.hide_render,
                                   c.hide_select))
                c.hide_viewport = c.hide_render = c.hide_select = False
                self.changed += 1

    def show(self, objs):
        new = []
        for obj in objs:
            if obj is None or obj.as_pointer() in self._seen:
                continue
            self._seen.add(obj.as_pointer())
            new.append(obj)
            paths = []
            self._paths(self.view_layer.layer_collection, obj, [], paths)
            if paths:
                for i, lc in enumerate(min(paths, key=self._cost)):
                    self._open(lc, i == 0)
            if obj.hide_viewport or obj.hide_render or obj.hide_select:
                self._obj.append((obj, obj.hide_viewport, obj.hide_render,
                                  obj.hide_select))
                obj.hide_viewport = obj.hide_render = obj.hide_select = False
                self.changed += 1
        self.view_layer.update()       # bases exist again after un-exclude
        for obj in new:
            try:
                if obj.hide_get(view_layer=self.view_layer):
                    self._eye.append(obj)
                    obj.hide_set(False, view_layer=self.view_layer)
                    self.changed += 1
            except RuntimeError:
                pass

    def restore(self):
        for obj in self._eye:
            try:
                obj.hide_set(True, view_layer=self.view_layer)
            except (RuntimeError, ReferenceError):
                pass
        for obj, hv, hr, hs in self._obj:
            try:
                obj.hide_viewport, obj.hide_render, obj.hide_select = hv, hr, hs
            except ReferenceError:
                pass
        for c, hv, hr, hs in reversed(self._coll):
            try:
                c.hide_viewport, c.hide_render, c.hide_select = hv, hr, hs
            except ReferenceError:
                pass
        for lc, ex, hv in reversed(self._lc):
            try:
                lc.hide_viewport = hv
                if ex:
                    lc.exclude = True
            except (ReferenceError, AttributeError, TypeError):
                pass
        self._eye.clear(); self._obj.clear()
        self._coll.clear(); self._lc.clear()
        try:
            self.view_layer.update()
        except ReferenceError:
            pass


def _duplicate_to_world(context, src, name, temp_objects, align_delta=None):
    """Duplicate `src`, bake its world transform into the mesh (so the copy has
    an identity matrix and local==world coords), optionally shifted by
    `align_delta` (the pivot-overlap translation). Tracked for cleanup."""
    import numpy as np
    from mathutils import Matrix
    me = src.data.copy()
    obj = src.copy()
    obj.data = me
    obj.name = name
    obj.parent = None
    obj.hide_viewport = obj.hide_render = obj.hide_select = False
    context.scene.collection.objects.link(obj)
    temp_objects.append(obj)

    M = np.array(src.matrix_world, dtype=np.float32)
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get('co', co)
    world = co.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
    if align_delta is not None:
        world = world + align_delta
    me.vertices.foreach_set('co', world.reshape(-1))
    obj.matrix_world = Matrix.Identity(4)
    me.update()
    return obj


def _write_island_colors(obj, part_id, color_for_part):
    """Write a per-vertex 'IslandMatch' colour attribute so each part shows its
    matched colour in Solid-mode 'Attribute' shading."""
    import numpy as np
    me = obj.data
    existing = me.color_attributes.get("IslandMatch")
    if existing is not None:
        me.color_attributes.remove(existing)
    attr = me.color_attributes.new("IslandMatch", 'FLOAT_COLOR', 'POINT')
    cols = np.array(color_for_part, dtype=np.float32)        # (P, 4)
    per_vert = cols[part_id]                                 # (N, 4)
    attr.data.foreach_set('color', per_vert.reshape(-1))
    try:
        me.color_attributes.active_color = attr
    except Exception:
        pass
    me.update()


def _preview_set_visibility(show):
    """Show only the low or high preview object."""
    lo = bpy.data.objects.get(_BAKE_PREVIEW.get('low_prev', ''))
    hi = bpy.data.objects.get(_BAKE_PREVIEW.get('high_prev', ''))
    if lo is not None:
        lo.hide_set(show != 'LOW')
    if hi is not None:
        hi.hide_set(show != 'HIGH')


def _preview_set_explode(exploded):
    """Move the preview islands to the grid layout (or back to overlapped)."""
    for prefix in ('low', 'high'):
        obj = bpy.data.objects.get(_BAKE_PREVIEW.get(f'{prefix}_prev', ''))
        base = _BAKE_PREVIEW.get(f'{prefix}_base')
        if obj is None or base is None:
            continue
        off = _BAKE_PREVIEW.get(f'{prefix}_off')
        pid = _BAKE_PREVIEW.get(f'{prefix}_pid')
        if exploded and off is not None and pid is not None:
            co = base + off[pid]
        else:
            co = base
        obj.data.vertices.foreach_set('co', co.reshape(-1))
        obj.data.update()


def _on_preview_show(self, context):
    _preview_set_visibility(self.bake_preview_show)


def _on_preview_explode(self, context):
    _preview_set_explode(self.bake_preview_exploded)


def _cleanup_preview():
    """Delete preview temp objects and un-hide the original low/high. Leaves
    the island pairing in _MATCH_CACHE so a following bake reuses it."""
    for k in ('low_prev', 'high_prev'):
        obj = bpy.data.objects.get(_BAKE_PREVIEW.get(k, ''))
        if obj is not None:
            data = obj.data
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
                if data is not None and data.users == 0:
                    bpy.data.meshes.remove(data)
            except (RuntimeError, ReferenceError):
                pass
    for k in ('low', 'high'):
        obj = bpy.data.objects.get(_BAKE_PREVIEW.get(k, ''))
        if obj is not None:
            try:
                obj.hide_set(False)
            except (RuntimeError, ReferenceError):
                pass
    _BAKE_PREVIEW.clear()


# ── Image helpers ─────────────────────────────────────────────────────────────

def _flip_green_channel(img):
    """Invert the green channel of an image in place (OpenGL → DirectX)."""
    n = len(img.pixels)
    try:
        import numpy as np
        buf = np.empty(n, dtype=np.float32)
        img.pixels.foreach_get(buf)
        buf[1::4] = 1.0 - buf[1::4]
        img.pixels.foreach_set(buf)
    except ImportError:
        px = list(img.pixels)
        for i in range(1, n, 4):
            px[i] = 1.0 - px[i]
        img.pixels.foreach_set(px)
    img.update()


def _fill_image(img, rgba):
    """Fill an entire image with a constant RGBA colour."""
    n = len(img.pixels)
    try:
        import numpy as np
        buf = np.empty(n, dtype=np.float32)
        buf[0::4] = rgba[0]
        buf[1::4] = rgba[1]
        buf[2::4] = rgba[2]
        buf[3::4] = rgba[3]
        img.pixels.foreach_set(buf)
    except ImportError:
        img.pixels.foreach_set(list(rgba) * (n // 4))
    img.update()


def _get_or_create_image(name, res):
    """Reuse an existing image of this name or make a fresh one.
    Returns (image, created_new)."""
    img = bpy.data.images.get(name)
    if img is not None:
        # An image whose file is missing or unreadable has no pixels, and
        # Cycles refuses it ("Uninitialized image"). Turn it back into a blank
        # generated image, keeping the datablock so materials stay wired.
        try:
            img.pixels[0]  # forces the pixels to load
        except (IndexError, RuntimeError):
            if img.packed_file:
                img.unpack(method='REMOVE')
            img.source = 'GENERATED'
            img.filepath_raw = ""
            img.generated_width = res
            img.generated_height = res
            img.update()
        if tuple(img.size) != (res, res):
            try:
                img.scale(res, res)
            except RuntimeError:
                pass
        created = False
    else:
        img = bpy.data.images.new(name, width=res, height=res,
                                  alpha=False, float_buffer=False)
        created = True
    img.colorspace_settings.name = 'Non-Color'
    return img, created


# Tag so re-bakes update our nodes in place instead of stacking new ones.
_NODE_TAG = "arantools_normal"


def _prepare_target_material(obj):
    """Return the material to wire the baked normal into, creating one if the
    object has none and making a single-user copy if it's shared."""
    mesh = obj.data
    if mesh.materials:
        idx = min(obj.active_material_index, len(mesh.materials) - 1)
        mat = mesh.materials[idx]
        if mat is None:
            mat = bpy.data.materials.new(f"{obj.name}_Mat")
            mesh.materials[idx] = mat
        elif mat.users > 1:
            mat = mat.copy()
            mesh.materials[idx] = mat
    else:
        mat = bpy.data.materials.new(f"{obj.name}_Mat")
        mesh.materials.append(mat)
    return mat


def _wire_normal_map(mat, img, flip_green):
    """Build TexImage → (green flip) → Normal Map → Principled.Normal on `mat`.
    Our nodes are tagged so re-baking replaces them rather than piling up."""
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links

    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if bsdf is None:
        out = next((n for n in nodes if n.type == 'OUTPUT_MATERIAL'), None)
        if out is None:
            out = nodes.new('ShaderNodeOutputMaterial')
            out.location = (600, 0)
        bsdf = nodes.new('ShaderNodeBsdfPrincipled')
        bsdf.location = (300, 0)
        links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])

    for n in list(nodes):
        if n.get(_NODE_TAG):
            nodes.remove(n)

    tex = nodes.new('ShaderNodeTexImage')
    tex[_NODE_TAG] = 1
    tex.image = img
    tex.label = "Baked Normal"
    tex.location = (-900, -300)

    nm = nodes.new('ShaderNodeNormalMap')
    nm[_NODE_TAG] = 1
    nm.space = 'TANGENT'
    nm.location = (-200, -300)

    if flip_green:
        sep = nodes.new('ShaderNodeSeparateColor')
        sep[_NODE_TAG] = 1
        sep.location = (-650, -300)
        inv = nodes.new('ShaderNodeMath')
        inv[_NODE_TAG] = 1
        inv.operation = 'SUBTRACT'
        inv.inputs[0].default_value = 1.0
        inv.location = (-470, -430)
        comb = nodes.new('ShaderNodeCombineColor')
        comb[_NODE_TAG] = 1
        comb.location = (-400, -300)
        links.new(tex.outputs['Color'], sep.inputs['Color'])
        links.new(sep.outputs['Red'],   comb.inputs['Red'])
        links.new(sep.outputs['Green'], inv.inputs[1])
        links.new(inv.outputs['Value'], comb.inputs['Green'])
        links.new(sep.outputs['Blue'],  comb.inputs['Blue'])
        links.new(comb.outputs['Color'], nm.inputs['Color'])
    else:
        links.new(tex.outputs['Color'], nm.inputs['Color'])

    links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])


# ============================================================================
# Property groups
# ============================================================================

class ARANTOOLS_PG_BakeGroupMember(bpy.types.PropertyGroup):
    obj: bpy.props.PointerProperty(
        name="Object",
        type=bpy.types.Object,
        poll=lambda self, obj: obj.type == 'MESH',
    )


class ARANTOOLS_PG_BakeGroup(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty(
        name="Texture Name",
        description="Output texture base name for this group. All members bake "
                    "into this one image (the suffix is added automatically)",
        default="Texture",
    )
    members: bpy.props.CollectionProperty(type=ARANTOOLS_PG_BakeGroupMember)
    expanded: bpy.props.BoolProperty(default=True)


class ARANTOOLS_PG_BakedResult(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty()      # image / texture name
    filepath: bpy.props.StringProperty()  # absolute path to the saved PNG


class ARANTOOLS_PG_NormalBake(bpy.types.PropertyGroup):
    bake_mode: bpy.props.EnumProperty(
        name="Method",
        description="How the normal map is captured",
        items=[
            ('S2A', "Selected → Active",
             "Cast rays from the low mesh outward to the high mesh. Needs a "
             "high/low pair. Uses extrusion or a cage"),
            ('MULTIRES', "From Multires",
             "Bake the low mesh's own Multires modifier detail onto its base "
             "level. No ray casting, so it avoids cage/extrusion artifacts. "
             "Build the multires first with the Multires from High Poly tool"),
        ],
        default='S2A',
    )
    high_suffix: bpy.props.StringProperty(
        name="High Suffix",
        description="Suffix that marks the high-poly mesh. "
                    "Low 'Trunk' pairs with high 'Trunk_High'",
        default="_High",
    )
    cage_suffix: bpy.props.StringProperty(
        name="Cage Suffix",
        description="Suffix of an optional cage mesh (e.g. 'Trunk_Cage'). "
                    "Only used when Use Cage is on",
        default="_Cage",
    )
    output_folder: bpy.props.StringProperty(
        name="Output Folder",
        description="Folder where the baked normal maps are written. "
                    "Leave empty to use a 'Bakes' folder next to the .blend",
        default="",
        subtype='DIR_PATH',
    )
    image_suffix: bpy.props.StringProperty(
        name="Map Suffix",
        description="Appended to the texture name for the output file "
                    "(e.g. 'Trunk' + '_N' → Trunk_N.png)",
        default="_N",
    )
    resolution: bpy.props.EnumProperty(
        name="Resolution",
        description="Output texture size (square)",
        items=[
            ('512',  "512",  ""),
            ('1024', "1024", ""),
            ('2048', "2048", ""),
            ('4096', "4096", ""),
        ],
        default='2048',
    )
    samples: bpy.props.IntProperty(
        name="Samples",
        description="Cycles samples for the bake. Normal maps need very few; "
                    "1 is usually enough and fastest",
        default=1, min=1, max=64,
    )
    margin: bpy.props.IntProperty(
        name="Margin",
        description="Pixel bleed past UV island edges. Prevents seams when "
                    "the texture is mip-mapped or filtered",
        default=16, min=0, max=64,
    )
    cage_extrusion: bpy.props.FloatProperty(
        name="Extrusion",
        description="How far the low mesh is inflated along its normals before "
                    "rays are fired inward at the high mesh. Raise until the "
                    "whole high surface is captured",
        default=0.05, min=0.0, soft_max=1.0, subtype='DISTANCE',
    )
    max_ray_distance: bpy.props.FloatProperty(
        name="Max Ray Dist",
        description="How far rays travel inward. 0 = unlimited (auto). "
                    "Raise to avoid missing geometry, lower to avoid catching "
                    "the wrong surface",
        default=0.0, min=0.0, soft_max=1.0, subtype='DISTANCE',
    )
    use_cage: bpy.props.BoolProperty(
        name="Use Cage",
        description="Use a per-pair cage mesh ('<name><cage_suffix>') to control "
                    "ray direction instead of plain extrusion",
        default=False,
    )
    flip_green: bpy.props.BoolProperty(
        name="Flip Green (DirectX / Unreal)",
        description="Invert the green channel so the map reads as DirectX-style "
                    "(Unreal Engine, 3ds Max). Off = OpenGL (Blender, Unity)",
        default=True,
    )
    align_pivots: bpy.props.BoolProperty(
        name="Overlap Pivots",
        description="Temporarily move each high mesh (and its cage) so its "
                    "origin coincides with the low mesh's origin during the "
                    "bake, then restore. Lets you keep the pair moved apart "
                    "in the viewport — they only overlap while baking",
        default=True,
    )
    isolate_islands: bpy.props.BoolProperty(
        name="Isolate Islands (Exploded)",
        description="Pair each low loose-part with one high loose-part, lay "
                    "every pair out on a 3D grid (so pairs are physically far "
                    "apart), and bake once. No neighbour can bleed in. Requires "
                    "EQUAL island counts on low and high. Selected→Active only; "
                    "cage is ignored in this mode",
        default=False,
    )
    explode_margin: bpy.props.FloatProperty(
        name="Grid Margin",
        description="Extra spacing between grid cells, as a fraction of the "
                    "largest island. Raise if you see any cross-island bleed",
        default=0.5, min=0.0, soft_max=3.0,
    )
    # ── Interactive Bake Preview state ──
    bake_preview_active: bpy.props.BoolProperty(default=False)
    bake_preview_show: bpy.props.EnumProperty(
        name="Show",
        items=[('LOW', "Low Poly", "Show the low-poly preview"),
               ('HIGH', "High Poly", "Show the high-poly preview")],
        default='LOW',
        update=_on_preview_show,
    )
    bake_preview_exploded: bpy.props.BoolProperty(
        name="Exploded",
        description="Preview the exploded grid layout the bake will use",
        default=False,
        update=_on_preview_explode,
    )
    isolate_match: bpy.props.EnumProperty(
        name="Match By",
        description="How each low loose-part is paired with a high loose-part",
        items=[
            ('NEAREST', "Nearest Surface",
             "Pair by smallest average distance from sampled low points to the "
             "nearest high vertex. Best for thin, curved or overlapping parts "
             "(feathers, hair, leaves) where bounding boxes overlap"),
            ('BBOX', "Bounding Box Overlap",
             "Pair by greatest 3D bounding-box overlap (nearest box-center if "
             "nothing overlaps). Fastest, but only reliable for well-separated "
             "chunky parts"),
        ],
        default='NEAREST',
    )
    isolate_samples: bpy.props.IntProperty(
        name="Match Samples",
        description="Nearest-Surface only: how many vertices per low part are "
                    "sampled when finding its nearest high part. Higher = more "
                    "accurate matching, slower",
        default=200, min=8, max=5000,
    )
    assign_to_material: bpy.props.BoolProperty(
        name="Assign to Material",
        description="Wire the baked map into the low mesh's material (Principled "
                    "BSDF → Normal) so you see it immediately in Material Preview / "
                    "Rendered. Makes a single-user copy of a shared material first "
                    "so other objects keep their own normals",
        default=True,
    )
    cycles_device: bpy.props.EnumProperty(
        name="Device",
        description="Which device Cycles uses for the bake. GPU needs a backend "
                    "enabled in Preferences > System > Cycles Render Devices",
        items=[
            ('GPU', "GPU Compute", "Bake on the GPU (CUDA / OptiX / HIP / Metal / oneAPI)"),
            ('CPU', "CPU",         "Bake on the CPU"),
        ],
        default='GPU',
    )

    # ── Multires-setup tool (build a multires on the low from the high) ──
    multires_subdivisions: bpy.props.IntProperty(
        name="Subdivisions",
        description="How many Catmull-Clark levels to add to the Multires "
                    "modifier before shrinkwrapping it to the high mesh",
        default=4, min=1, max=8,
    )
    multires_wrap_method: bpy.props.EnumProperty(
        name="Projection",
        description="How the subdivided multires is snapped onto the high mesh",
        items=[
            ('PROJECT', "Project",
             "Cast rays along vertex normals (both directions) onto the high "
             "mesh. Best general result for matching surfaces"),
            ('NEAREST_SURFACEPOINT', "Nearest Surface",
             "Snap each vertex to the closest point on the high surface"),
            ('NEAREST_VERTEX', "Nearest Vertex",
             "Snap each vertex to the closest high-mesh vertex"),
            ('TARGET_PROJECT', "Target Normal Project",
             "Project using the high mesh's interpolated normals"),
        ],
        default='PROJECT',
    )
    multires_project_limit: bpy.props.FloatProperty(
        name="Project Limit",
        description="Max distance a ray may travel in Project mode "
                    "(0 = unlimited)",
        default=0.0, min=0.0, soft_max=1.0, subtype='DISTANCE',
    )
    scope: bpy.props.EnumProperty(
        name="Scope",
        description="Which objects to scan for high/low pairs",
        items=[
            ('SELECTED', "Selected", "Only the objects selected in the viewport"),
            ('SCENE',    "Scene",    "Every mesh in the current scene"),
        ],
        default='SCENE',
    )
    grouping: bpy.props.EnumProperty(
        name="Group Into Textures",
        description="How baked maps are grouped into output textures. For "
                    "shared textures the members' UVs must occupy different "
                    "regions of 0-1 space (texture packing)",
        items=[
            ('OBJECT', "Per Object",
             "One texture per low mesh, named after the mesh"),
            ('MATERIAL', "By Material",
             "One texture per material — every low mesh using that material "
             "bakes into it, named after the material"),
            ('MANUAL', "Manual Groups",
             "Define groups by hand; each group bakes into one shared texture"),
        ],
        default='OBJECT',
    )
    bake_groups: bpy.props.CollectionProperty(type=ARANTOOLS_PG_BakeGroup)
    bake_group_index: bpy.props.IntProperty(default=0)
    # Textures produced by the most recent bake (for the "Open" buttons).
    last_baked: bpy.props.CollectionProperty(type=ARANTOOLS_PG_BakedResult)


# ============================================================================
# Operator — bake
# ============================================================================

class ARANTOOLS_OT_NormalBake(Operator):
    """Scan for <name> / <name><suffix> mesh pairs and bake a tangent-space
normal map onto each low mesh, writing a PNG per texture to the output folder,
then restore the scene."""
    bl_idname = "arantools.normal_bake"
    bl_label = "Bake Normal Maps"
    bl_options = {'REGISTER'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        scene = context.scene

        pool = list(scene.objects)
        multires_mode = props.bake_mode == 'MULTIRES'
        suffix = props.image_suffix

        # Build a list of bake jobs: (image_name, [(low, high, cage), ...]).
        jobs = []
        if props.grouping == 'MANUAL':
            if not props.bake_groups:
                self.report({'WARNING'},
                            "No bake groups defined. Add one, or switch "
                            "grouping to Per Object / By Material.")
                return {'CANCELLED'}
            claimed = set()  # a low maps to exactly one output texture
            for group in props.bake_groups:
                name = group.name.strip()
                if not name:
                    continue
                members = _resolve_group_members(group, pool, props,
                                                 multires_mode)
                members = [m for m in members if m[0].name not in claimed]
                for m in members:
                    claimed.add(m[0].name)
                if members:
                    jobs.append((f"{name}{suffix}", members))
            if not jobs:
                self.report({'WARNING'},
                            "No bakeable members in any group (check naming / "
                            "multires modifiers).")
                return {'CANCELLED'}
        else:
            members = self._scope_members(context, props, pool, multires_mode)
            if not members:
                if multires_mode:
                    self.report({'WARNING'},
                                "No meshes with a Multires modifier found in "
                                "scope. Build one with 'Multires from High "
                                "Poly' first.")
                else:
                    self.report({'WARNING'},
                                f"No high/low pairs found (looking for '<name>' "
                                f"+ '{props.high_suffix}').")
                return {'CANCELLED'}

            if props.grouping == 'MATERIAL':
                buckets = {}
                no_mat = []
                for m in members:
                    mat = m[0].active_material
                    if mat is None:
                        no_mat.append(m[0].name)
                        continue
                    buckets.setdefault(mat.name, []).append(m)
                jobs = [(f"{mat_name}{suffix}", mem)
                        for mat_name, mem in buckets.items()]
                if no_mat:
                    print(f"[AranTools] Skipped (no material): "
                          f"{', '.join(no_mat)}")
                if not jobs:
                    self.report({'WARNING'},
                                "No low meshes have a material to group by.")
                    return {'CANCELLED'}
            else:  # OBJECT
                jobs = [(f"{m[0].name}{suffix}", [m]) for m in members]

        folder = _resolve_output_folder(props)
        if not folder:
            self.report({'ERROR'},
                        "No output folder set — pick a folder, or save the "
                        ".blend to use the default 'Bakes' folder beside it.")
            return {'CANCELLED'}
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            self.report({'ERROR'}, f"Cannot create output folder: {e}")
            return {'CANCELLED'}

        res = int(props.resolution)

        # ── Pre-flight: exploded-island mode needs equal island counts ─────
        self._part_cache = {}
        if props.isolate_islands and not multires_mode:
            mismatched = []
            for _img_name, members in jobs:
                for low, high, _cage in members:
                    lp = self._parts(low.data)[1]
                    hp = self._parts(high.data)[1]
                    if lp != hp:
                        mismatched.append(f"{low.name} ({lp}) vs "
                                          f"{high.name} ({hp})")
            if mismatched:
                self.report({'ERROR'},
                            "Isolate Islands needs equal island counts. "
                            "Mismatched: " + "; ".join(mismatched[:4])
                            + ("…" if len(mismatched) > 4 else ""))
                return {'CANCELLED'}

        # ── Record everything we are about to change ──────────────────────
        view_layer = context.view_layer
        prev_active = view_layer.objects.active
        prev_selected = [o for o in view_layer.objects if o.select_get()]
        prev_mode = prev_active.mode if prev_active else 'OBJECT'

        if prev_active and prev_active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        # Unhide whatever the bake needs (hidden objects, excluded / hidden
        # collections); restored in the finally below.
        vis = _BakeVisibility(context)
        vis.show([o for _n, mem in jobs for m in mem for o in m])

        prev_engine = scene.render.engine
        bake = scene.render.bake
        prev_bake = {
            'use_selected_to_active': bake.use_selected_to_active,
            'cage_extrusion':         bake.cage_extrusion,
            'max_ray_distance':       bake.max_ray_distance,
            'use_cage':               bake.use_cage,
            'cage_object':            bake.cage_object,
            'margin':                 bake.margin,
            'margin_type':            bake.margin_type,
            'use_clear':              bake.use_clear,
            'normal_space':           bake.normal_space,
            'normal_r':               bake.normal_r,
            'normal_g':               bake.normal_g,
            'normal_b':               bake.normal_b,
        }
        for key in ('use_multires', 'type', 'use_lores_mesh'):
            if hasattr(bake, key):
                prev_bake[key] = getattr(bake, key)
        prev_samples = None
        prev_device = None

        temp_images = []
        temp_mats = []
        temp_objects = []      # temporary per-island low/high objects to delete
        restore_indices = []   # (mesh, original material_index array)
        restore_matrices = []  # (object, original matrix_world)

        baked, failed = [], []
        self._iso_skipped = 0   # isolate pairs that fell back to a whole bake

        try:
            scene.render.engine = 'CYCLES'
            prev_samples = scene.cycles.samples
            scene.cycles.samples = props.samples
            prev_device = scene.cycles.device
            scene.cycles.device = props.cycles_device

            bake.margin = props.margin

            if multires_mode:
                if hasattr(bake, 'use_multires'):
                    bake.use_multires = True
                if hasattr(bake, 'type'):
                    bake.type = 'NORMALS'
                if hasattr(bake, 'use_lores_mesh'):
                    bake.use_lores_mesh = False
                bake.use_selected_to_active = False
            else:
                if hasattr(bake, 'use_multires'):
                    bake.use_multires = False
                bake.use_selected_to_active = True
                bake.cage_extrusion = props.cage_extrusion
                bake.max_ray_distance = props.max_ray_distance
                bake.normal_space = 'TANGENT'
                bake.normal_r = 'POS_X'
                bake.normal_g = 'NEG_Y' if props.flip_green else 'POS_Y'
                bake.normal_b = 'POS_Z'

            for img_name, members in jobs:
                try:
                    self._bake_job(context, img_name, members, props, res,
                                   folder, multires_mode, temp_images,
                                   temp_mats, restore_indices, restore_matrices,
                                   temp_objects)
                    baked.append(img_name)
                except Exception as e:  # noqa: BLE001 — report and continue
                    failed.append((img_name, str(e)))
                    print(f"[AranTools] Bake failed for '{img_name}': {e}")
        finally:
            # Delete temporary per-island low/high objects (and their meshes).
            for obj in temp_objects:
                try:
                    data = obj.data
                    bpy.data.objects.remove(obj, do_unlink=True)
                    if data is not None and data.users == 0:
                        bpy.data.meshes.remove(data)
                except (RuntimeError, ReferenceError):
                    pass

            for obj, mat_world in restore_matrices:
                try:
                    obj.matrix_world = mat_world
                except ReferenceError:
                    pass

            for mesh, orig in restore_indices:
                try:
                    if len(mesh.polygons) == len(orig):
                        mesh.polygons.foreach_set('material_index', orig)
                    mesh.materials.pop(index=len(mesh.materials) - 1)
                except (RuntimeError, ReferenceError):
                    pass
            for mat in temp_mats:
                try:
                    bpy.data.materials.remove(mat)
                except (RuntimeError, ReferenceError):
                    pass
            for img in temp_images:
                try:
                    bpy.data.images.remove(img)
                except (RuntimeError, ReferenceError):
                    pass

            for key, val in prev_bake.items():
                try:
                    setattr(bake, key, val)
                except (TypeError, ReferenceError):
                    pass
            if prev_samples is not None:
                scene.cycles.samples = prev_samples
            if prev_device is not None:
                scene.cycles.device = prev_device
            scene.render.engine = prev_engine

            for o in view_layer.objects:
                o.select_set(o in prev_selected)
            view_layer.objects.active = prev_active
            if prev_active and prev_mode != 'OBJECT':
                try:
                    bpy.ops.object.mode_set(mode=prev_mode)
                except RuntimeError:
                    pass
            vis.restore()

        # ── Remember what we produced (for the "Open Baked Texture" UI) ────
        props.last_baked.clear()
        for img_name in baked:
            entry = props.last_baked.add()
            entry.name = img_name
            entry.filepath = os.path.join(folder, f"{img_name}.png")

        if failed and not baked:
            self.report({'ERROR'},
                        f"All {len(failed)} bake(s) failed — see System Console.")
            return {'CANCELLED'}
        msg = f"Baked {len(baked)} normal map(s) → {folder}"
        if failed:
            msg += f"  ({len(failed)} failed — see console)"
        self.report({'INFO'}, msg)
        if self._iso_skipped:
            self.report({'WARNING'},
                        f"Isolate Islands skipped on {self._iso_skipped} "
                        f"pair(s): a mesh had only 1 loose part (likely the "
                        f"welded high). Baked whole — see console.")
        return {'FINISHED'}

    # ------------------------------------------------------------------ #

    def _parts(self, mesh):
        """Cached loose-part ids for a mesh: (part_id, num_parts)."""
        cache = getattr(self, '_part_cache', None)
        if cache is None:
            cache = self._part_cache = {}
        key = mesh.name
        if key not in cache:
            cache[key] = _loose_part_ids(mesh)
        return cache[key]

    # ------------------------------------------------------------------ #

    def _scope_members(self, context, props, pool, multires_mode):
        """Resolve the scope (selected / scene) into bakeable members."""
        if props.scope == 'SELECTED':
            seeds = list(context.selected_objects)
        else:
            seeds = pool
        if multires_mode:
            return [(low, None, None)
                    for low in _find_multires_targets(seeds, pool, props)]
        return list(_find_bake_pairs(seeds, pool, props))

    # ------------------------------------------------------------------ #

    def _bake_job(self, context, img_name, members, props, res, folder,
                  multires_mode, temp_images, temp_mats, restore_indices,
                  restore_matrices, temp_objects):
        """Bake every member of one job into a single shared image, then save
        and assign it. The first member clears the image, the rest accumulate
        into it (texture packing). Raises on failure."""
        img, created = _get_or_create_image(img_name, res)
        if not props.assign_to_material and created:
            temp_images.append(img)

        # In isolate mode each pass bakes only one part's UV region, so we never
        # clear per-pass. Pre-fill the whole map with the neutral tangent normal
        # so any ray miss reads as flat blue instead of black speckle.
        isolate = props.isolate_islands and not multires_mode
        if isolate:
            _fill_image(img, (0.5, 0.5, 1.0, 1.0))

        targets = {}
        if props.assign_to_material:
            if props.grouping == 'MATERIAL':
                # Every member of a by-material job already shares one material;
                # wire the baked normal into that single material in place —
                # don't copy it per object (which would spawn duplicate preview
                # materials and unshare the original).
                shared = members[0][0].active_material if members else None
                if shared is not None:
                    targets[shared.name] = shared
            else:
                for low, _h, _c in members:
                    mat = _prepare_target_material(low)
                    targets[mat.name] = mat

        for i, (low, high, cage) in enumerate(members):
            do_clear = (i == 0) and not isolate
            if multires_mode:
                self._bake_one_multires(context, low, img, do_clear,
                                        temp_mats, restore_indices)
            elif props.isolate_islands:
                self._bake_one_pair_exploded(
                    context, low, high, cage, img, do_clear, props,
                    temp_mats, restore_indices, restore_matrices,
                    temp_objects)
            else:
                self._bake_one_pair(context, low, high, cage, img, do_clear,
                                    props, temp_mats, restore_indices,
                                    restore_matrices)

        if multires_mode and props.flip_green:
            _flip_green_channel(img)

        filepath = os.path.join(folder, f"{img_name}.png")
        img.filepath_raw = filepath
        img.file_format = 'PNG'
        img.save()

        for mat in targets.values():
            _wire_normal_map(mat, img, props.flip_green)

    # ------------------------------------------------------------------ #

    def _setup_bake_target(self, low, img, temp_mats, restore_indices):
        """Give the low mesh a temp single-slot material whose active node is
        `img`, reassigning all faces to it."""
        mat = bpy.data.materials.new(f"_AranBake_{low.name}")
        mat.use_nodes = True
        temp_mats.append(mat)
        node = mat.node_tree.nodes.new('ShaderNodeTexImage')
        node.image = img
        node.select = True
        mat.node_tree.nodes.active = node

        mesh = low.data
        orig = [0] * len(mesh.polygons)
        mesh.polygons.foreach_get('material_index', orig)
        restore_indices.append((mesh, orig))
        mesh.materials.append(mat)
        temp_index = len(mesh.materials) - 1
        mesh.polygons.foreach_set(
            'material_index', [temp_index] * len(mesh.polygons))

    def _bake_one_pair(self, context, low, high, cage, img, do_clear, props,
                       temp_mats, restore_indices, restore_matrices):
        """Selected-to-active bake of one high→low pair into `img`."""
        scene = context.scene
        view_layer = context.view_layer

        if props.align_pivots:
            target = low.matrix_world.translation.copy()
            for obj in (high, cage):
                if obj is None:
                    continue
                restore_matrices.append((obj, obj.matrix_world.copy()))
                m = obj.matrix_world.copy()
                m.translation = target
                obj.matrix_world = m
            view_layer.update()

        self._setup_bake_target(low, img, temp_mats, restore_indices)

        for o in view_layer.objects:
            o.select_set(False)
        high.select_set(True)
        low.select_set(True)
        view_layer.objects.active = low

        bake = scene.render.bake
        bake.use_clear = do_clear
        if cage is not None:
            bake.use_cage = True
            bake.cage_object = cage
        else:
            bake.use_cage = False
            bake.cage_object = None

        result = bpy.ops.object.bake(type='NORMAL')
        if 'FINISHED' not in result:
            raise RuntimeError(f"bake operator returned {result}")

    # ------------------------------------------------------------------ #

    def _setup_iso_bake_target(self, obj, img, temp_mats):
        """Give a temporary island object a single material whose active node
        is `img`, so the whole part bakes into that image."""
        mat = bpy.data.materials.new(f"_AranBakeIso_{obj.name}")
        mat.use_nodes = True
        temp_mats.append(mat)
        node = mat.node_tree.nodes.new('ShaderNodeTexImage')
        node.image = img
        node.select = True
        mat.node_tree.nodes.active = node

        me = obj.data
        me.materials.clear()
        me.materials.append(mat)
        if len(me.polygons):
            me.polygons.foreach_set('material_index', [0] * len(me.polygons))

    def _delete_temp_object(self, obj, temp_objects):
        """Remove a temporary object and its (now-orphan) mesh data."""
        try:
            data = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if data is not None and data.users == 0:
                bpy.data.meshes.remove(data)
        except (RuntimeError, ReferenceError):
            pass
        if obj in temp_objects:
            temp_objects.remove(obj)

    def _pair_islands(self, low, high, props, align_delta):
        """Return (low_pid, low_P, high_pid, high_P, low_to_high), reusing a
        cached pairing for this (low, high) when one exists (e.g. from the Bake
        Preview), otherwise computing and caching it."""
        import numpy as np
        low_pid, low_P = self._parts(low.data)
        high_pid, high_P = self._parts(high.data)

        key = (low.name, high.name)
        cached = _MATCH_CACHE.get(key)
        if (cached and cached['low_P'] == low_P and cached['high_P'] == high_P
                and cached['metric'] == props.isolate_match):
            return low_pid, low_P, high_pid, high_P, cached['low_to_high']

        low_world = _world_coords_np(low)
        high_world = _world_coords_np(high)
        if align_delta is not None:
            high_world = high_world + align_delta

        if props.isolate_match == 'NEAREST':
            D = _nearest_dmatrix(low_world, low_pid, low_P,
                                 high_world, high_pid, high_P,
                                 props.isolate_samples)
        else:
            D = _centroid_dmatrix(
                _part_centroids(low_world, low_pid, low_P),
                _part_centroids(high_world, high_pid, high_P))
        low_to_high = _assign_pairs(D)
        _MATCH_CACHE[key] = {'low_to_high': low_to_high, 'low_P': low_P,
                             'high_P': high_P, 'metric': props.isolate_match}
        return low_pid, low_P, high_pid, high_P, low_to_high

    def _bake_one_pair_exploded(self, context, low, high, cage, img, do_clear,
                                props, temp_mats, restore_indices,
                                restore_matrices, temp_objects):
        """Exploded-grid bake: pair each low island with one high island, lay
        every pair out on a 3D grid on temporary world-space copies (matched
        low+high share a cell, all pairs far apart), then do ONE bake. Physical
        separation — not deletion — guarantees no cross-island bleed, and UVs
        are untouched so the result lands in the right texels."""
        scene = context.scene
        view_layer = context.view_layer

        try:
            import numpy as np
        except ImportError:
            raise RuntimeError("Isolate Islands needs NumPy (bundled with "
                               "Blender). Disable the option to bake normally.")

        if not low.data.uv_layers:
            raise RuntimeError("low mesh has no UV map")

        align_delta = None
        if props.align_pivots:
            d = low.matrix_world.translation - high.matrix_world.translation
            align_delta = np.array((d.x, d.y, d.z), dtype=np.float32)

        low_pid, low_P, high_pid, high_P, low_to_high = self._pair_islands(
            low, high, props, align_delta)
        print(f"[AranTools] exploded '{low.name}' ← '{high.name}': "
              f"low parts={low_P}, high parts={high_P}")

        if low_P <= 1 or high_P <= 1:
            print("[AranTools]   -> only 1 island; baked whole (no explode).")
            self._iso_skipped += 1
            self._bake_one_pair(context, low, high, cage, img, do_clear, props,
                                temp_mats, restore_indices, restore_matrices)
            return
        if low_P != high_P:
            print(f"[AranTools] WARNING: island counts differ ({low_P} vs {high_P}). Unmatched islands will be ignored.")

        low_world = _world_coords_np(low)
        high_world = _world_coords_np(high)
        if align_delta is not None:
            high_world = high_world + align_delta
        low_off, high_off = _grid_offsets(low_world, low_pid, low_P,
                                          high_world, high_pid, high_P,
                                          low_to_high, props.explode_margin)

        low_exp = _duplicate_to_world(context, low, f"_BakeExp_Low_{low.name}",
                                      temp_objects)
        high_exp = _duplicate_to_world(context, high,
                                       f"_BakeExp_High_{high.name}",
                                       temp_objects, align_delta=align_delta)
        _apply_part_offsets(low_exp, low_pid, low_off)
        _apply_part_offsets(high_exp, high_pid, high_off)
        self._setup_iso_bake_target(low_exp, img, temp_mats)

        for o in view_layer.objects:
            o.select_set(False)
        high_exp.select_set(True)
        low_exp.select_set(True)
        view_layer.objects.active = low_exp

        bake = scene.render.bake
        bake.use_cage = False
        bake.cage_object = None
        bake.use_clear = do_clear        # image was pre-filled neutral by the job
        try:
            result = bpy.ops.object.bake(type='NORMAL')
            if 'FINISHED' not in result:
                raise RuntimeError(f"bake operator returned {result}")
        finally:
            self._delete_temp_object(low_exp, temp_objects)
            self._delete_temp_object(high_exp, temp_objects)

    def _bake_one_multires(self, context, low, img, do_clear,
                           temp_mats, restore_indices):
        """Multires bake of one low mesh's own detail into `img`."""
        scene = context.scene
        view_layer = context.view_layer
        mesh = low.data

        if not mesh.uv_layers:
            raise RuntimeError("mesh has no UV map")
        mod = next((m for m in low.modifiers if m.type == 'MULTIRES'), None)
        if mod is None:
            raise RuntimeError("no Multires modifier")
        mod.show_viewport = True
        if mod.total_levels:
            mod.levels = mod.total_levels

        self._setup_bake_target(low, img, temp_mats, restore_indices)

        for o in view_layer.objects:
            o.select_set(False)
        low.select_set(True)
        view_layer.objects.active = low

        scene.render.bake.use_clear = do_clear
        result = bpy.ops.object.bake_image()
        if 'FINISHED' not in result:
            raise RuntimeError(f"bake_image operator returned {result}")


# ============================================================================
# Operator — open output / texture
# ============================================================================

class ARANTOOLS_OT_OpenBakeFolder(Operator):
    """Open the normal-map output folder in the system file browser"""
    bl_idname = "arantools.open_bake_folder"
    bl_label = "Open Output Folder"
    bl_options = {'REGISTER'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        folder = _resolve_output_folder(props)
        if not folder:
            self.report({'ERROR'},
                        "No output folder set — pick a folder, or save the "
                        ".blend first.")
            return {'CANCELLED'}
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            self.report({'ERROR'}, f"Cannot create output folder: {e}")
            return {'CANCELLED'}
        bpy.ops.wm.path_open(filepath=folder)
        return {'FINISHED'}


class ARANTOOLS_OT_OpenBakedTexture(Operator):
    """Show a texture from the last bake in an Image Editor (or the system
image viewer if no editor is available)"""
    bl_idname = "arantools.open_baked_texture"
    bl_label = "Open Baked Texture"
    bl_options = {'REGISTER'}

    index: bpy.props.IntProperty(default=0)

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if not (0 <= self.index < len(props.last_baked)):
            self.report({'ERROR'}, "No baked texture to open.")
            return {'CANCELLED'}
        entry = props.last_baked[self.index]
        path = entry.filepath
        if not path or not os.path.isfile(path):
            self.report({'ERROR'}, f"File not found: {path}")
            return {'CANCELLED'}

        img = bpy.data.images.get(entry.name)
        if img is None:
            try:
                img = bpy.data.images.load(path, check_existing=True)
            except RuntimeError as e:
                self.report({'ERROR'}, f"Could not load image: {e}")
                return {'CANCELLED'}
        else:
            img.reload()

        for area in context.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.spaces.active.image = img
                self.report({'INFO'}, f"Opened {entry.name}")
                return {'FINISHED'}
        try:
            bpy.ops.wm.window_new()
            win = context.window_manager.windows[-1]
            area = win.screen.areas[0]
            area.type = 'IMAGE_EDITOR'
            area.spaces.active.image = img
            self.report({'INFO'}, f"Opened {entry.name} in a new window")
            return {'FINISHED'}
        except RuntimeError:
            bpy.ops.wm.path_open(filepath=path)
            return {'FINISHED'}


# ============================================================================
# Operator — multires setup
# ============================================================================

class ARANTOOLS_OT_MultiresFromHigh(Operator):
    """For each <name> / <name><suffix> pair, add a Multires modifier to the
low mesh, subdivide it, and shrinkwrap the subdivided detail onto the high
mesh — baking the high-poly shape into the multires. Leaves the low mesh with
a multires modifier ready for a 'From Multires' bake."""
    bl_idname = "arantools.multires_from_high"
    bl_label = "Build Multires from High Poly"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        scene = context.scene
        view_layer = context.view_layer

        pool = list(scene.objects)
        if props.scope == 'SELECTED':
            seeds = list(context.selected_objects)
        else:
            seeds = pool
        pairs = _find_bake_pairs(seeds, pool, props)
        if not pairs:
            self.report({'WARNING'},
                        f"No high/low pairs found (looking for '<name>' + "
                        f"'{props.high_suffix}').")
            return {'CANCELLED'}

        prev_active = view_layer.objects.active
        prev_selected = [o for o in view_layer.objects if o.select_get()]
        prev_mode = prev_active.mode if prev_active else 'OBJECT'
        if prev_active and prev_active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        vis = _BakeVisibility(context)
        done, failed = [], []
        try:
            vis.show([o for p in pairs for o in p[:2]])
            for low, high, _cage in pairs:
                try:
                    self._build(context, low, high, props)
                    done.append(low.name)
                except Exception as e:  # noqa: BLE001
                    failed.append((low.name, str(e)))
                    print(f"[AranTools] Multires setup failed for "
                          f"'{low.name}': {e}")
        finally:
            for o in view_layer.objects:
                o.select_set(o in prev_selected)
            view_layer.objects.active = prev_active
            if prev_active and prev_mode != 'OBJECT':
                try:
                    bpy.ops.object.mode_set(mode=prev_mode)
                except RuntimeError:
                    pass
            vis.restore()

        if failed and not done:
            self.report({'ERROR'},
                        f"All {len(failed)} setup(s) failed — see console.")
            return {'CANCELLED'}
        msg = f"Built multires on {len(done)} mesh(es)"
        if failed:
            msg += f"  ({len(failed)} failed — see console)"
        self.report({'INFO'}, msg)
        return {'FINISHED'}

    def _build(self, context, low, high, props):
        view_layer = context.view_layer

        for o in view_layer.objects:
            o.select_set(False)
        low.select_set(True)
        view_layer.objects.active = low

        mod = next((m for m in low.modifiers if m.type == 'MULTIRES'), None)
        if mod is None:
            mod = low.modifiers.new(name="Multires", type='MULTIRES')
        mod.show_viewport = True

        target_levels = props.multires_subdivisions
        guard = 0
        while mod.total_levels < target_levels and guard < target_levels + 2:
            bpy.ops.object.multires_subdivide(modifier=mod.name,
                                              mode='CATMULL_CLARK')
            guard += 1
        mod.levels = mod.total_levels
        mod.sculpt_levels = mod.total_levels

        sw = low.modifiers.new(name="_AranShrinkwrap", type='SHRINKWRAP')
        sw.target = high
        sw.wrap_method = props.multires_wrap_method
        if props.multires_wrap_method == 'PROJECT':
            sw.use_negative_direction = True
            sw.use_positive_direction = True
            sw.project_limit = props.multires_project_limit

        try:
            bpy.ops.object.modifier_apply(modifier=sw.name)
        except RuntimeError as e:
            if sw.name in low.modifiers:
                low.modifiers.remove(sw)
            raise RuntimeError(f"could not apply shrinkwrap: {e}")


# ============================================================================
# Bake-group management operators
# ============================================================================

class ARANTOOLS_OT_BakeGroup_AddFromSelection(Operator):
    """Create a new bake group from the selected meshes. The texture name
defaults to the first object's name."""
    bl_idname = "arantools.bakegroup_add_from_selection"
    bl_label = "Add Group from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        meshes = _selected_mesh_objects(context)
        if not meshes:
            self.report({'WARNING'}, "Select one or more meshes first.")
            return {'CANCELLED'}
        group = props.bake_groups.add()
        group.name = meshes[0].name
        for m in meshes:
            group.members.add().obj = m
        props.bake_group_index = len(props.bake_groups) - 1
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_Add(Operator):
    """Add a new empty bake group."""
    bl_idname = "arantools.bakegroup_add"
    bl_label = "Add Empty Group"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        group = props.bake_groups.add()
        group.name = f"Texture_{len(props.bake_groups):02d}"
        props.bake_group_index = len(props.bake_groups) - 1
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_Remove(Operator):
    """Delete this bake group."""
    bl_idname = "arantools.bakegroup_remove"
    bl_label = "Delete Group"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if 0 <= self.index < len(props.bake_groups):
            props.bake_groups.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_SetMembers(Operator):
    """Replace this group's members with the current selection."""
    bl_idname = "arantools.bakegroup_set_members"
    bl_label = "Set from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if not (0 <= self.index < len(props.bake_groups)):
            return {'CANCELLED'}
        group = props.bake_groups[self.index]
        group.members.clear()
        for m in _selected_mesh_objects(context):
            group.members.add().obj = m
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_AddMembers(Operator):
    """Append the current selection to this group (no duplicates)."""
    bl_idname = "arantools.bakegroup_add_members"
    bl_label = "Add from Selection"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if not (0 <= self.index < len(props.bake_groups)):
            return {'CANCELLED'}
        group = props.bake_groups[self.index]
        existing = {e.obj.name for e in group.members if e.obj is not None}
        added = 0
        for m in _selected_mesh_objects(context):
            if m.name in existing:
                continue
            group.members.add().obj = m
            added += 1
        self.report({'INFO'}, f"Added {added} mesh(es) to group.")
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_Clear(Operator):
    """Remove all members from this group."""
    bl_idname = "arantools.bakegroup_clear"
    bl_label = "Clear Members"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if 0 <= self.index < len(props.bake_groups):
            props.bake_groups[self.index].members.clear()
        return {'FINISHED'}


class ARANTOOLS_OT_BakeGroup_Select(Operator):
    """Select this group's members in the viewport (deselects everything else)."""
    bl_idname = "arantools.bakegroup_select"
    bl_label = "Select Members"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        if not (0 <= self.index < len(props.bake_groups)):
            return {'CANCELLED'}
        group = props.bake_groups[self.index]
        for o in context.view_layer.objects:
            o.select_set(False)
        last = None
        for entry in group.members:
            if entry.obj is not None:
                entry.obj.select_set(True)
                last = entry.obj
        if last is not None:
            context.view_layer.objects.active = last
        return {'FINISHED'}


# ============================================================================
# Bake Preview — interactive island-matching check
# ============================================================================

class ARANTOOLS_OT_BakePreviewEnter(Operator):
    """Enter an interactive preview of the exploded-island bake: overlaps the
high/low pair on temporary copies, colours each matched island pair, and lets
you toggle High/Low and the exploded grid before committing to a bake"""
    bl_idname = "arantools.bake_preview_enter"
    bl_label = "Enter Bake Preview"
    bl_options = {'REGISTER'}

    def execute(self, context):
        import numpy as np
        props = context.scene.arantools_normal_bake
        scene = context.scene

        pool = list(scene.objects)
        seeds = (list(context.selected_objects)
                 if props.scope == 'SELECTED' else pool)
        pairs = _find_bake_pairs(seeds, pool, props)
        if not pairs:
            self.report({'ERROR'},
                        f"No high/low pair found (need '<name>' + "
                        f"'{props.high_suffix}').")
            return {'CANCELLED'}
        low, high, _cage = pairs[0]

        low_pid, low_P = _loose_part_ids(low.data)
        high_pid, high_P = _loose_part_ids(high.data)
        if low_P != high_P:
            self.report({'WARNING'},
                        f"Island counts differ: {low.name}={low_P}, "
                        f"{high.name}={high_P}. Unmatched islands will be ignored.")
        if low_P <= 1:
            self.report({'ERROR'}, "Only one island — nothing to isolate.")
            return {'CANCELLED'}

        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        align_delta = None
        if props.align_pivots:
            d = low.matrix_world.translation - high.matrix_world.translation
            align_delta = np.array((d.x, d.y, d.z), dtype=np.float32)

        low_world = _world_coords_np(low)
        high_world = _world_coords_np(high)
        if align_delta is not None:
            high_world = high_world + align_delta

        if props.isolate_match == 'NEAREST':
            D = _nearest_dmatrix(low_world, low_pid, low_P,
                                 high_world, high_pid, high_P,
                                 props.isolate_samples)
        else:
            D = _centroid_dmatrix(
                _part_centroids(low_world, low_pid, low_P),
                _part_centroids(high_world, high_pid, high_P))
        low_to_high = _assign_pairs(D)
        _MATCH_CACHE[(low.name, high.name)] = {
            'low_to_high': low_to_high, 'low_P': low_P, 'high_P': high_P,
            'metric': props.isolate_match}

        low_off, high_off = _grid_offsets(low_world, low_pid, low_P,
                                          high_world, high_pid, high_P,
                                          low_to_high, props.explode_margin)

        _cleanup_preview()
        throwaway = []
        low_prev = _duplicate_to_world(context, low, "_BakePreview_Low",
                                       throwaway)
        high_prev = _duplicate_to_world(context, high, "_BakePreview_High",
                                        throwaway, align_delta=align_delta)

        palette = _island_palette(low_P)
        _write_island_colors(low_prev, low_pid, palette)
        high_palette = [(0.0, 0.0, 0.0, 1.0)] * high_P
        for i in range(low_P):
            if low_to_high[i] >= 0:
                high_palette[low_to_high[i]] = palette[i]
        _write_island_colors(high_prev, high_pid, high_palette)

        def _base(obj):
            n = len(obj.data.vertices)
            a = np.empty(n * 3, dtype=np.float32)
            obj.data.vertices.foreach_get('co', a)
            return a.reshape(-1, 3)

        _BAKE_PREVIEW.clear()
        _BAKE_PREVIEW.update({
            'low': low.name, 'high': high.name,
            'low_prev': low_prev.name, 'high_prev': high_prev.name,
            'low_pid': low_pid, 'high_pid': high_pid,
            'low_off': low_off, 'high_off': high_off,
            'low_base': _base(low_prev), 'high_base': _base(high_prev),
        })

        low.hide_set(True)
        high.hide_set(True)

        props.bake_preview_active = True
        props.bake_preview_exploded = False
        props.bake_preview_show = 'LOW'
        _preview_set_visibility('LOW')

        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                shading = area.spaces.active.shading
                shading.type = 'SOLID'
                shading.color_type = 'VERTEX'

        self.report({'INFO'},
                    f"Bake Preview: {low_P} matched island pair(s).")
        return {'FINISHED'}


class ARANTOOLS_OT_BakePreviewExit(Operator):
    """Leave Bake Preview: delete the preview copies and restore the originals.
The island pairing stays cached so the next bake reproduces what you saw"""
    bl_idname = "arantools.bake_preview_exit"
    bl_label = "Exit Bake Preview"
    bl_options = {'REGISTER'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        _cleanup_preview()
        props.bake_preview_active = False
        self.report({'INFO'}, "Exited Bake Preview (pairing cached).")
        return {'FINISHED'}


class ARANTOOLS_OT_BakePreviewBake(Operator):
    """Exit the preview and immediately bake using the cached island pairing"""
    bl_idname = "arantools.bake_preview_bake"
    bl_label = "Bake Now"
    bl_options = {'REGISTER'}

    def execute(self, context):
        props = context.scene.arantools_normal_bake
        props.isolate_islands = True
        _cleanup_preview()
        props.bake_preview_active = False
        return bpy.ops.arantools.normal_bake()


class ARANTOOLS_PG_DecalSourceImage(bpy.types.PropertyGroup):
    enabled: bpy.props.BoolProperty(
        name="Bake",
        description="Include this image when baking",
        default=True,
    )
    image: bpy.props.PointerProperty(
        type=bpy.types.Image,
        name="Source Image",
        description="Image texture to project from the projector plane",
    )
    output_name: bpy.props.StringProperty(
        name="Output Name",
        description="Name of the baked image (leave blank to auto-name from Output Prefix + image name)",
        default="",
    )
    output_file: bpy.props.StringProperty(
        name="Save File",
        description="Optional file path (or folder) to automatically save this baked texture to disk",
        subtype='FILE_PATH',
        default="",
    )


class ARANTOOLS_PG_DecalProjector(bpy.types.PropertyGroup):
    projector_obj: bpy.props.PointerProperty(
        type=bpy.types.Object,
        name="Projector Plane",
        description="The plane mesh that projects its texture",
    )
    receivers: bpy.props.CollectionProperty(
        type=ARANTOOLS_PG_BakeGroupMember,
        name="Receivers",
        description="Meshes to receive the projection",
    )
    source_image: bpy.props.PointerProperty(
        type=bpy.types.Image,
        name="Source Image",
        description="The image texture to project (used when the Source Images list is empty)",
    )
    source_images: bpy.props.CollectionProperty(
        type=ARANTOOLS_PG_DecalSourceImage,
        name="Source Images",
        description="Multiple images to project and bake in one batch",
    )
    target_uv_name: bpy.props.StringProperty(
        name="Target UV Map",
        description="Name of the UV map to bake to on the receiver meshes",
        default="UVMap",
    )
    resolution: bpy.props.EnumProperty(
        name="Resolution",
        description="Output texture size (square)",
        items=[
            ('512',  "512",  ""),
            ('1024', "1024", ""),
            ('2048', "2048", ""),
            ('4096', "4096", ""),
        ],
        default='2048',
    )
    output_name: bpy.props.StringProperty(
        name="Output Name",
        description="Name of the new image to bake into",
        default="ProjectedDecal",
    )
    export_folder: bpy.props.StringProperty(
        name="Export Folder",
        description="Optional folder where all baked textures are automatically saved as PNGs",
        subtype='DIR_PATH',
        default="",
    )
    clip_texture: bpy.props.BoolProperty(
        name="Clip Texture",
        description="Clip the texture to the projector bounds (prevents repeating)",
        default=True,
    )
    samples: bpy.props.IntProperty(
        name="Samples",
        description="Cycles samples for the bake. 1 is usually enough for Emit bakes, higher for anti-aliasing",
        default=1, min=1, max=64,
    )
    margin: bpy.props.IntProperty(
        name="Margin",
        description="Pixel bleed past UV island edges. Prevents seams when mip-mapped",
        default=16, min=0, max=64,
    )
    clear_image: bpy.props.BoolProperty(
        name="Clear Image",
        description="Erase the target image before baking. Turn off to paint decals over existing textures without erasing",
        default=False,
    )
    show_advanced: bpy.props.BoolProperty(
        name="Advanced",
        default=False,
    )


class ARANTOOLS_OT_DecalProjector_AddReceiver(Operator):
    bl_idname = "arantools.decal_proj_add"
    bl_label = "Add Receiver"
    bl_options = {'REGISTER', 'UNDO'}
    
    def execute(self, context):
        context.scene.arantools_decal_projector.receivers.add()
        return {'FINISHED'}


class ARANTOOLS_OT_DecalProjector_RemoveReceiver(Operator):
    bl_idname = "arantools.decal_proj_remove"
    bl_label = "Remove Receiver"
    bl_options = {'REGISTER', 'UNDO'}
    index: bpy.props.IntProperty()
    
    def execute(self, context):
        context.scene.arantools_decal_projector.receivers.remove(self.index)
        return {'FINISHED'}


class ARANTOOLS_OT_DecalProjector_AddImage(Operator):
    bl_idname = "arantools.decal_proj_add_image"
    bl_label = "Add Source Image"
    bl_description = "Add an image to project and bake from the projector plane"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.arantools_decal_projector
        # If migrating from the single source_image field, carry it over as the first item.
        if len(props.source_images) == 0 and props.source_image is not None:
            first = props.source_images.add()
            first.image = props.source_image
            first.output_name = props.output_name
        props.source_images.add()
        return {'FINISHED'}


class ARANTOOLS_OT_DecalProjector_BrowseImage(Operator):
    bl_idname = "arantools.decal_proj_browse_image"
    bl_label = "Load Source Image"
    bl_description = "Pick an image file from disk for this projection slot"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty(default=-1)
    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    filter_glob: bpy.props.StringProperty(
        default="*.png;*.jpg;*.jpeg;*.tga;*.exr;*.tif;*.tiff;*.bmp;*.webp",
        options={'HIDDEN'},
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.filepath:
            return {'CANCELLED'}
        try:
            img = bpy.data.images.load(self.filepath, check_existing=True)
        except Exception as exc:
            self.report({'ERROR'}, f"Could not load image: {exc}")
            return {'CANCELLED'}

        props = context.scene.arantools_decal_projector
        if 0 <= self.index < len(props.source_images):
            props.source_images[self.index].image = img
        else:
            props.source_image = img
        self.report({'INFO'}, f"Loaded '{img.name}'")
        return {'FINISHED'}


def _decal_save_baked_image(img, out_name, export_dir):
    """Save `img` as `<export_dir>/<out_name>.png`."""
    raw = (export_dir or "").strip()
    if not raw:
        return ""
    folder = bpy.path.abspath(raw)
    os.makedirs(folder, exist_ok=True)
    stem = os.path.splitext(out_name)[0] if out_name.lower().endswith(".png") else out_name
    path = os.path.join(folder, f"{stem}.png")
    img.filepath_raw = path
    img.file_format = 'PNG'
    img.save()
    return path


class ARANTOOLS_OT_DecalProjector_RemoveImage(Operator):
    bl_idname = "arantools.decal_proj_remove_image"
    bl_label = "Remove Source Image"
    bl_description = "Remove this source image from the projection list"
    bl_options = {'REGISTER', 'UNDO'}
    index: bpy.props.IntProperty()

    def execute(self, context):
        props = context.scene.arantools_decal_projector
        if 0 <= self.index < len(props.source_images):
            props.source_images.remove(self.index)
        return {'FINISHED'}


def _decal_resolve_output_name(props, slot):
    """Resolve the baked output image name for a multi-image slot."""
    if slot.output_name.strip():
        return slot.output_name.strip()
    src_name = slot.image.name if slot.image else "Decal"
    stem = os.path.splitext(src_name)[0]
    prefix = props.output_name.strip()
    if prefix:
        return f"{prefix}_{stem}"
    return f"{stem}_Baked"


class ARANTOOLS_OT_DecalProjector(Operator):
    """Project one or more textures from a projector plane onto receiver meshes"""
    bl_idname = "arantools.decal_projector"
    bl_label = "Bake Texture Projection"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        props = context.scene.arantools_decal_projector
        active = props.projector_obj
        
        if not active or active.type != 'MESH':
            self.report({'ERROR'}, "Please select a valid Projector Plane mesh.")
            return {'CANCELLED'}
            
        receivers = [item.obj for item in props.receivers if item.obj and item.obj.type == 'MESH']
        
        if not receivers:
            self.report({'ERROR'}, "No valid receiver meshes found in the selected collection.")
            return {'CANCELLED'}
        
        # Collect projection jobs: [(source_image, output_name), ...]
        jobs = []
        if len(props.source_images) > 0:
            for slot in props.source_images:
                if slot.enabled and slot.image is not None:
                    jobs.append((slot.image, _decal_resolve_output_name(props, slot)))
            if not jobs:
                self.report({'ERROR'}, "Enable at least one Source Image with an image assigned.")
                return {'CANCELLED'}
        else:
            source_image = props.source_image
            if not source_image:
                self.report({'ERROR'}, "Please select a Source Image to project.")
                return {'CANCELLED'}
            jobs.append((source_image, props.output_name.strip() or "ProjectedDecal"))

        # 2. Create/prepare target images for all jobs
        res = int(props.resolution)
        prepared_jobs = []
        for src_img, out_name in jobs:
            img = bpy.data.images.get(out_name)
            if img:
                if tuple(img.size) != (res, res):
                    try:
                        img.scale(res, res)
                    except RuntimeError:
                        pass
            else:
                img = bpy.data.images.new(out_name, width=res, height=res, alpha=True, float_buffer=False)
            prepared_jobs.append((src_img, out_name, img))
            
        # 3. Calculate Projector World Space Tangents
        proj_me = active.data
        if not proj_me.polygons:
            self.report({'ERROR'}, "Projector has no faces.")
            return {'CANCELLED'}
            
        if not proj_me.uv_layers.active:
            self.report({'ERROR'}, "Projector must have an active UV map to define its projection space.")
            return {'CANCELLED'}
            
        poly = proj_me.polygons[0]
        if len(poly.loop_indices) < 3:
            self.report({'ERROR'}, "Projector polygon must have at least 3 vertices.")
            return {'CANCELLED'}
            
        l0, l1, l2 = poly.loop_indices[0], poly.loop_indices[1], poly.loop_indices[2]
        
        mw = active.matrix_world
        v0 = mw @ proj_me.vertices[proj_me.loops[l0].vertex_index].co
        v1 = mw @ proj_me.vertices[proj_me.loops[l1].vertex_index].co
        v2 = mw @ proj_me.vertices[proj_me.loops[l2].vertex_index].co
        
        uv_layer = proj_me.uv_layers.active.data
        uv0 = uv_layer[l0].uv
        uv1 = uv_layer[l1].uv
        uv2 = uv_layer[l2].uv
        
        edge1 = v1 - v0
        edge2 = v2 - v0
        duv1 = uv1 - uv0
        duv2 = uv2 - uv0
        
        det = duv1.x * duv2.y - duv1.y * duv2.x
        if abs(det) < 1e-6:
            self.report({'ERROR'}, "Projector UV map has zero area.")
            return {'CANCELLED'}
            
        dPdu = (edge1 * duv2.y - edge2 * duv1.y) / det
        dPdv = (edge2 * duv1.x - edge1 * duv2.x) / det
        
        dot_u = dPdu.dot(dPdu)
        dot_v = dPdv.dot(dPdv)
        if dot_u < 1e-6 or dot_v < 1e-6:
            self.report({'ERROR'}, "Projector geometry is degenerate.")
            return {'CANCELLED'}

        # 4. Setup receivers
        temp_materials = []
        mat_node_pairs = []  # [(tex_image_node, bake_target_node), ...]
        original_materials = {}
        original_uvs = {}
        
        orig_selected = context.selected_objects
        orig_active = context.active_object
        vis = _BakeVisibility(context)

        try:
            vis.show(receivers)
            for obj in receivers:
                # Store original UV state
                me = obj.data
                uv_layers = me.uv_layers
                if props.target_uv_name not in uv_layers:
                    self.report({'WARNING'}, f"Object '{obj.name}' missing UV map '{props.target_uv_name}'. Skipping.")
                    continue
                    
                original_uvs[obj] = uv_layers.active
                uv_layers[props.target_uv_name].active_render = True
                uv_layers[props.target_uv_name].active = True
                
                # Store original materials
                original_materials[obj] = [slot.material for slot in obj.material_slots]
                
                # Create temp material
                mat = bpy.data.materials.new(name=f"_BakeTemp_{obj.name}")
                temp_materials.append(mat)
                mat.use_nodes = True
                nt = mat.node_tree
                nodes, links = nt.nodes, nt.links
                nodes.clear()
                
                geo = nodes.new('ShaderNodeNewGeometry')
                
                # D = Position - v0
                sub = nodes.new('ShaderNodeVectorMath')
                sub.operation = 'SUBTRACT'
                sub.inputs[1].default_value = (v0.x, v0.y, v0.z)
                links.new(geo.outputs['Position'], sub.inputs[0])
                
                # dot_U = dot(D, dPdu)
                dot_u_node = nodes.new('ShaderNodeVectorMath')
                dot_u_node.operation = 'DOT_PRODUCT'
                dot_u_node.inputs[1].default_value = (dPdu.x, dPdu.y, dPdu.z)
                links.new(sub.outputs['Vector'], dot_u_node.inputs[0])
                
                # U_offset = dot_U / dot(dPdu, dPdu)
                div_u = nodes.new('ShaderNodeMath')
                div_u.operation = 'DIVIDE'
                div_u.inputs[1].default_value = dot_u
                links.new(dot_u_node.outputs['Value'], div_u.inputs[0])
                
                # U = U_offset + uv0.x
                add_u = nodes.new('ShaderNodeMath')
                add_u.operation = 'ADD'
                add_u.inputs[1].default_value = uv0.x
                links.new(div_u.outputs['Value'], add_u.inputs[0])
                
                # dot_V = dot(D, dPdv)
                dot_v_node = nodes.new('ShaderNodeVectorMath')
                dot_v_node.operation = 'DOT_PRODUCT'
                dot_v_node.inputs[1].default_value = (dPdv.x, dPdv.y, dPdv.z)
                links.new(sub.outputs['Vector'], dot_v_node.inputs[0])
                
                # V_offset = dot_V / dot(dPdv, dPdv)
                div_v = nodes.new('ShaderNodeMath')
                div_v.operation = 'DIVIDE'
                div_v.inputs[1].default_value = dot_v
                links.new(dot_v_node.outputs['Value'], div_v.inputs[0])
                
                # V = V_offset + uv0.y
                add_v = nodes.new('ShaderNodeMath')
                add_v.operation = 'ADD'
                add_v.inputs[1].default_value = uv0.y
                links.new(div_v.outputs['Value'], add_v.inputs[0])
                
                # Combine XYZ
                comb = nodes.new('ShaderNodeCombineXYZ')
                links.new(add_u.outputs['Value'], comb.inputs[0])
                links.new(add_v.outputs['Value'], comb.inputs[1])
                
                tex_image = nodes.new('ShaderNodeTexImage')
                tex_image.image = prepared_jobs[0][0]
                tex_image.extension = 'CLIP' if props.clip_texture else 'EXTEND'
                
                emission = nodes.new('ShaderNodeEmission')
                output = nodes.new('ShaderNodeOutputMaterial')
                
                bake_target = nodes.new('ShaderNodeTexImage')
                bake_target.image = prepared_jobs[0][2]
                bake_target.select = True
                nt.nodes.active = bake_target
                mat_node_pairs.append((tex_image, bake_target))
                
                links.new(comb.outputs['Vector'], tex_image.inputs['Vector'])
                links.new(tex_image.outputs['Color'], emission.inputs['Color'])
                links.new(emission.outputs['Emission'], output.inputs['Surface'])
                
                # Assign temp material
                if not obj.data.materials:
                    obj.data.materials.append(mat)
                else:
                    for i in range(len(obj.material_slots)):
                        obj.material_slots[i].material = mat
                    
            if not original_materials:
                self.report({'ERROR'}, "No valid receivers to bake.")
                return {'CANCELLED'}
                
            # 5. Bake
            bpy.ops.object.select_all(action='DESELECT')
            bpy.context.view_layer.objects.active = receivers[0]
            for obj in receivers:
                obj.select_set(True)
            
            # Switch to Cycles
            orig_engine = context.scene.render.engine
            orig_samples = context.scene.cycles.samples
            
            bake_settings = context.scene.render.bake
            orig_margin = bake_settings.margin
            orig_clear = bake_settings.use_clear
            orig_s2a = bake_settings.use_selected_to_active
            
            context.scene.render.engine = 'CYCLES'
            context.scene.cycles.samples = props.samples
            bake_settings.margin = props.margin
            bake_settings.use_clear = props.clear_image
            bake_settings.use_selected_to_active = False
            
            baked_names = []
            saved_count = 0
            export_dir = props.export_folder.strip()
            for src_img, out_name, out_img in prepared_jobs:
                for tex_node, target_node in mat_node_pairs:
                    tex_node.image = src_img
                    target_node.image = out_img
                bpy.ops.object.bake(type='EMIT', save_mode='INTERNAL')
                if export_dir:
                    try:
                        _decal_save_baked_image(out_img, out_name, export_dir)
                        saved_count += 1
                    except Exception as exc:
                        self.report({'WARNING'}, f"Baked '{out_name}', but failed to save: {exc}")
                baked_names.append(out_name)
            
            context.scene.render.engine = orig_engine
            context.scene.cycles.samples = orig_samples
            bake_settings.margin = orig_margin
            bake_settings.use_clear = orig_clear
            bake_settings.use_selected_to_active = orig_s2a
            
            saved_suffix = f" ({saved_count} saved to disk)" if saved_count else ""
            if len(baked_names) == 1:
                self.report({'INFO'}, f"Baked to image '{baked_names[0]}'{saved_suffix}")
            else:
                self.report({'INFO'}, f"Baked {len(baked_names)} images{saved_suffix}: {', '.join(baked_names)}")
            
        finally:
            # 6. Restore
            bpy.ops.object.select_all(action='DESELECT')
            try:
                if orig_active:
                    bpy.context.view_layer.objects.active = orig_active
                for obj in orig_selected:
                    obj.select_set(True)
            except ReferenceError:
                pass
                
            for obj, mats in original_materials.items():
                for i, mat in enumerate(mats):
                    if i < len(obj.material_slots):
                        obj.material_slots[i].material = mat
            for obj, uv in original_uvs.items():
                if uv:
                    uv.active_render = True
            for mat in temp_materials:
                bpy.data.materials.remove(mat)
            
            # Restore selection
            try:
                for obj in receivers:
                    obj.select_set(True)
                active.select_set(True)
                bpy.context.view_layer.objects.active = active
            except RuntimeError:
                pass
            vis.restore()

        return {'FINISHED'}


class ARANTOOLS_OT_DecalProjector_OpenImage(Operator):
    bl_idname = "arantools.decal_proj_open_image"
    bl_label = "Inspect Baked Texture"
    bl_options = {'REGISTER'}

    image_name: bpy.props.StringProperty(default="")

    def execute(self, context):
        props = context.scene.arantools_decal_projector
        name = self.image_name.strip() or props.output_name
        img = bpy.data.images.get(name)
        if not img:
            self.report({'ERROR'}, f"Image '{name}' not found. Bake it first.")
            return {'CANCELLED'}

        for area in context.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.spaces.active.image = img
                return {'FINISHED'}
        try:
            bpy.ops.wm.window_new()
            win = context.window_manager.windows[-1]
            area = win.screen.areas[0]
            area.type = 'IMAGE_EDITOR'
            area.spaces.active.image = img
            return {'FINISHED'}
        except RuntimeError:
            self.report({'WARNING'}, "Could not open new window.")
            return {'CANCELLED'}


# ============================================================================
# Registration
# ============================================================================

classes = [
    ARANTOOLS_PG_BakeGroupMember,
    ARANTOOLS_PG_BakeGroup,
    ARANTOOLS_PG_BakedResult,
    ARANTOOLS_PG_NormalBake,
    ARANTOOLS_OT_NormalBake,
    ARANTOOLS_OT_OpenBakeFolder,
    ARANTOOLS_OT_OpenBakedTexture,
    ARANTOOLS_OT_MultiresFromHigh,
    ARANTOOLS_OT_BakeGroup_AddFromSelection,
    ARANTOOLS_OT_BakeGroup_Add,
    ARANTOOLS_OT_BakeGroup_Remove,
    ARANTOOLS_OT_BakeGroup_SetMembers,
    ARANTOOLS_OT_BakeGroup_AddMembers,
    ARANTOOLS_OT_BakeGroup_Clear,
    ARANTOOLS_OT_BakeGroup_Select,
    ARANTOOLS_OT_BakePreviewEnter,
    ARANTOOLS_OT_BakePreviewExit,
    ARANTOOLS_OT_BakePreviewBake,
    ARANTOOLS_PG_DecalSourceImage,
    ARANTOOLS_PG_DecalProjector,
    ARANTOOLS_OT_DecalProjector_AddReceiver,
    ARANTOOLS_OT_DecalProjector_RemoveReceiver,
    ARANTOOLS_OT_DecalProjector_AddImage,
    ARANTOOLS_OT_DecalProjector_BrowseImage,
    ARANTOOLS_OT_DecalProjector_RemoveImage,
    ARANTOOLS_OT_DecalProjector,
    ARANTOOLS_OT_DecalProjector_OpenImage,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.arantools_normal_bake = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_NormalBake
    )
    bpy.types.Scene.arantools_decal_projector = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_DecalProjector
    )


def unregister():
    # Tidy up any leftover preview temp objects before unregistering.
    try:
        _cleanup_preview()
    except Exception:
        pass
    _MATCH_CACHE.clear()
    del bpy.types.Scene.arantools_normal_bake
    del bpy.types.Scene.arantools_decal_projector
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
