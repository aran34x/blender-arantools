"""Numerical skin weighting. All positions are in world-space rest coordinates."""
import ctypes
import os
import re
from functools import lru_cache

import numpy as np

from .core import RigError


@lru_cache(None)
def native():
    if os.name != 'nt':
        return None
    try:
        lib = ctypes.CDLL(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                       'native', 'skin_solver.dll'))
        i = ctypes.c_int
        f = np.ctypeslib.ndpointer(np.float32, flags='C_CONTIGUOUS')
        ix = np.ctypeslib.ndpointer(np.int32, flags='C_CONTIGUOUS')
        lib.segment_dist.argtypes = [i, i, f, f, f]
        lib.segment_dist.restype = None
        lib.laplace.argtypes = [i, i, ix, ix, f, f]
        lib.laplace.restype = None
        lib.geodesic.argtypes = [i, i, i, f, ix, ix, ix, i, f]
        lib.voxel.argtypes = [i, i, i, f, f, ix, i, i, f]
        return lib
    except (OSError, AttributeError):
        return None


def _read(collection, key, width, dtype):
    a = np.empty((len(collection), width), dtype=dtype)
    collection.foreach_get(key, a.ravel())
    return a


def geometry(obj, rig, bones):
    coords = _read(obj.data.vertices, 'co', 3, np.float32)
    mat = np.asarray(obj.matrix_world, np.float32)
    x = coords @ mat[:3, :3].T + mat[:3, 3]
    segments = np.array([(rig.matrix_world @ b.head_local, rig.matrix_world @ b.tail_local)
                         for b in bones], dtype=np.float32)
    if not np.isfinite(x).all() or not np.isfinite(segments).all():
        raise RigError("Non-finite mesh or bone coordinates")
    return np.ascontiguousarray(x), segments


def _distances(x, bones):
    out = np.empty((len(x), len(bones)), np.float32)
    if native():
        native().segment_dist(*out.shape, x, bones, out)
    else:
        for j, (a, b) in enumerate(bones):
            axis = b - a
            p = x - a
            t = np.clip((p @ axis) / max(axis @ axis, 1e-20), 0, 1)
            out[:, j] = np.linalg.norm(p - t[:, None] * axis, axis=1)
    return out


class Graph:
    def __init__(self, mesh):
        edges = _read(mesh.edges, 'vertices', 2, np.int32)
        i, j = np.concatenate((edges, edges[:, ::-1])).T
        degree = np.bincount(i, minlength=len(mesh.vertices))
        self.offset = np.concatenate(([0], degree.cumsum())).astype(np.int32)
        self.adj = j[i.argsort()]

    def laplace(self, w):
        out = np.empty_like(w)
        if native():
            native().laplace(*w.shape, self.offset, self.adj, w, out)
        else:
            degree = np.diff(self.offset)
            rows = np.flatnonzero(degree)
            out.fill(0)
            for j in range(w.shape[1]):
                out[rows, j] = w[rows, j] - np.add.reduceat(
                    w[self.adj, j], self.offset[rows]) / degree[rows]
        return out

    def rigid(self, w):
        seen = np.zeros(len(w), bool)
        for i in range(len(w)):
            if seen[i]:
                continue
            island = [i]
            seen[i] = True
            for v in island:
                for j in self.adj[self.offset[v]:self.offset[v+1]]:
                    if not seen[j]:
                        island.append(j)
                        seen[j] = True
            bone = w[island].sum(axis=0).argmax()
            w[island] = 0
            w[island, bone] = 1


def _normalize(w):
    np.maximum(w, 0, out=w)
    w /= np.maximum(w.sum(axis=1, keepdims=True), 1e-30)


def _surface(x, segments, graph, d, k):
    # Sample along each shaft instead of planting a single seed at the joint.
    from mathutils.kdtree import KDTree
    tree = KDTree(len(x))
    for i, p in enumerate(x):
        tree.insert(p, i)
    tree.balance()
    seeds = set()
    for j, (a, b) in enumerate(segments):
        for pt in np.linspace(a, b, 13):
            seeds.add((tree.find(pt)[1], j))
    seeds = np.asarray(sorted(seeds), dtype=np.int32)
    if native().geodesic(*d.shape, k, x, graph.offset, graph.adj, seeds, len(seeds), d):
        raise RigError("Insufficient memory for surface distances")


def transfer(source, source_weights, dest, x, s):
    """Interpolate barycentrically on close triangles. Fill uncertain regions
    by graph relaxation, holding samples within the distance cutoff fixed."""
    from mathutils.bvhtree import BVHTree
    mesh = source.data
    mesh.calc_loop_triangles()
    if not mesh.loop_triangles or not source_weights.any():
        raise RigError("Source needs faces and matching bone weights")
    mat = np.asarray(source.matrix_world, np.float32)
    verts = _read(mesh.vertices, 'co', 3, np.float32) @ mat[:3, :3].T + mat[:3, 3]
    tris = _read(mesh.loop_triangles, 'vertices', 3, np.int32)
    tree = BVHTree.FromPolygons(verts.tolist(), tris.tolist(), all_triangles=True)
    closest = np.empty_like(x)
    faces = np.empty(len(x), np.int32)
    distance = np.empty(len(x), np.float32)
    for i, p in enumerate(x):
        q, _, face, d = tree.find_nearest(p)
        if q is None:
            raise RigError("No matching surface on the source mesh")
        closest[i], faces[i], distance[i] = q, face, d
    indices = tris[faces]
    a, b, c = verts[indices].transpose(1, 0, 2)
    u, v, r = b-a, c-a, closest-a
    def dot(p, q):
        return np.einsum('ij,ij->i', p, q)
    uu, uv, vv, ru, rv = dot(u, u), dot(u, v), dot(v, v), dot(r, u), dot(r, v)
    den = np.maximum(uu*vv-uv*uv, 1e-30)
    y = (vv*ru-uv*rv) / den
    z = (uu*rv-uv*ru) / den
    w = np.zeros((len(x), source_weights.shape[1]), np.float32)
    for column, coeff in zip(indices.T, (1-y-z, y, z)):
        w += source_weights[column] * np.clip(coeff, 0, 1)[:, None]
    _normalize(w)
    if s.iterations:
        threshold = s.transfer_distance * np.linalg.norm(np.ptp(verts, axis=0))
        fill = (distance > threshold) | (w.sum(axis=1) == 0)
        graph = Graph(dest)
        for _ in range(s.iterations):
            delta = graph.laplace(w)
            w[fill] -= .75 * delta[fill]
        _normalize(w)
    return w


def _limit_reach(d, x, segments, bones):
    """Fade distant influences using the local rest mesh thickness at each shaft."""
    from mathutils.kdtree import KDTree
    tree = KDTree(len(x))
    for i, p in enumerate(x):
        tree.insert(p, i)
    tree.balance()
    nearest = d.argmin(axis=1)
    indices = {b.name: j for j, b in enumerate(bones)}
    for j, bone in enumerate(bones):
        name = bone.name
        is_digit = digit(name)
        if not is_digit and not name.startswith(('hand_', 'hand.', 'forearm_', 'forearm.')):
            continue
        # Twist segments share the forearm's cross section.
        shaft = indices.get(bone.parent.name, j) if '_twist_' in name and bone.parent else j
        a, b = segments[shaft]
        length = np.linalg.norm(b-a)
        if length < 1e-8:
            continue
        # A separate garment may have no vertices near the hand. Cap the
        # estimated thickness so a distant pocket cannot define a finger radius.
        radius = np.median([tree.find(a + t*(b-a))[2] for t in (.25, .5, .75)])
        if is_digit:
            radius = np.clip(radius, .25*length, .85*length)
        elif name.startswith(('hand_', 'hand.')):
            radius = np.clip(radius, .35*length, length)
        else:
            radius = np.clip(radius, .20*length, .46*length)
        fade = np.clip((d[:, j] / radius - 1.35) / .7, 0, 1)
        fade[nearest == j] = 0
        d[:, j] /= np.maximum(1 - fade*fade*(3-2*fade), 1e-6)


def _body_distances(d, x, segments, bones):
    """Bias deep torso surfaces toward the spine and taper limbs behind their joints."""
    indices = {b.name: j for j, b in enumerate(bones)}
    for j, bone in enumerate(bones):
        if bone.get('ar_role') != 'DEF':
            continue
        name = bone.name
        if name == 'root' or name.startswith('spine_'):
            d[:, j] *= .72
        elif name.startswith('shoulder_'):
            d[:, j] *= 1.25
        elif name.startswith(('arm_', 'thigh_', 'forearm_', 'leg_')):
            limb = bone
            if '_twist_' in name and bone.parent:
                # Twist influences share their parent's budget after diffusion.
                limb = bone.parent
                d[:, j] *= 1.5
            a, b = segments[indices.get(limb.name, j)]
            axis = b-a
            axis = axis / max(np.linalg.norm(axis), 1e-8)
            behind = np.maximum((a-x) @ axis, 0)
            d[:, j] += (7 if name.startswith('thigh_') else 2) * behind
            if name.startswith('arm_') and limb.parent and limb.parent.name in indices:
                # Fade the upper arm toward the inner end of the collarbone.
                lo, hi = segments[indices[limb.parent.name]]
                h = hi-lo
                inward = (hi-x) @ h / max(h @ h, 1e-16)
                d[:, j] *= 1 + np.clip(inward * 5, 0, 3)**2


def _volume_distances(mesh, x, segments, d, k, resolution):
    mesh.calc_loop_triangles()
    tris = _read(mesh.loop_triangles, 'vertices', 3, np.int32)
    if not len(tris) or native().voxel(*d.shape, k, x, segments, tris, len(tris),
                                       resolution, d):
        raise RigError("Cannot voxelize mesh. Check faces or lower the resolution")


def distribute_twist(w, x, segments, bones):
    """Share each limb's total influence between adjacent twist samples."""
    index = {b.name: j for j, b in enumerate(bones)}
    groups = {}
    for j, b in enumerate(bones):
        if '_twist_' in b.name and b.get('ar_role') == 'DEF' and b.parent:
            parent = index.get(b.parent.name)
            if parent is not None and '_stretch' in b.parent.name:
                groups.setdefault(parent, []).append(j)
    for parent, twists in groups.items():
        # Leave partial selections/locked twist chains alone.
        if any('_twist_' in b.name and b.name not in index for b in bones[parent].children):
            continue
        a, b = segments[parent]
        axis = b-a
        t = np.clip(((x-a) @ axis) / max(axis @ axis, 1e-20), 0, 1)
        twists.sort(key=lambda j: (segments[j, 0]-a) @ axis)
        upper = bones[parent].name.startswith(('arm_', 'thigh_'))
        cols = twists + [parent] if upper else [parent] + twists
        mass = w[:, cols].sum(axis=1)
        # Keep elbow/knee ends free of wrist/ankle roll.
        u = np.clip((t-.18)/.77, 0, 1)
        u = u*u*(3-2*u)*len(twists)
        for i, col in enumerate(cols):
            w[:, col] = mass * np.maximum(1-abs(u-i), 0)


def solve(mesh, x, segments, s, initial=None, bones=None):
    method = s.method
    if method in {'SURFACE', 'VOXEL'} and not native():
        raise RigError("Geodesic methods need the Windows x64 skin solver")
    graph = Graph(mesh) if method in {'SURFACE', 'DIFFUSE', 'BIHARMONIC', 'ISLAND'} or s.smooth else None
    if initial is None:
        w = _distances(x, segments)
        if method == 'DIFFUSE' and bones is not None and not s.fingers_only:
            # A dangling appendage can be closer to clothing than the spine.
            # Route through occupied cells first, then diffuse along mesh edges.
            paths = None
            if s.volume_paths and len(mesh.polygons) and native():
                paths = w.copy()
                _volume_distances(mesh, x, segments, paths, min(12, len(bones)), s.resolution)
            _limit_reach(w, x, segments, bones)
            if paths is not None:
                np.maximum(w, paths, out=w)
                del paths
            _body_distances(w, x, segments, bones)
        k = min(len(segments), max(4, s.influences))
        if method == 'SURFACE':
            _surface(x, segments, graph, w, k)
        elif method == 'VOXEL':
            _volume_distances(mesh, x, segments, w, k, s.resolution)
        # Relative inverse distance keeps the nearest weight at one even for
        # distant unconnected components. The radius softens joint boundaries.
        radius = max(np.median(np.linalg.norm(segments[:, 1]-segments[:, 0], axis=1))
                     * s.radius, 1e-8)
        w += radius
        np.divide(w.min(axis=1, keepdims=True), w, out=w)
        np.power(w, s.falloff, out=w)
        _normalize(w)
    else:
        w = initial.copy()
        _normalize(w)
    if method in {'DIFFUSE', 'BIHARMONIC'}:
        # Anchored graph heat or squared Laplacian regularization. These are
        # iterative surface filters, not a volumetric bounded biharmonic solve.
        anchor = w.copy()
        for _ in range(s.iterations):
            delta = graph.laplace(w)
            if method == 'BIHARMONIC':
                delta = graph.laplace(delta)
                step = .22
            else:
                step = .48
            w -= step * (delta + s.anchor * (w - anchor))
            _normalize(w)
    if method == 'ISLAND':
        graph.rigid(w)
    else:
        for _ in range(s.smooth):
            w -= .5 * graph.laplace(w)
    return w


_DIGIT = re.compile(r'(thumb|index|middle|(?<!sp)ring|pinky|pinkie|little|finger)(?=[0-9._ -]|$)', re.I)


def digit(name):
    match = _DIGIT.search(name)
    if match:
        side = re.search(r'(left|right|[._-][lr]$)', name, re.I)
        return (match.group().lower(), side.group().lower() if side else '')
    return None


def finish(w, names, s):
    """Sharpen competing digits together while retaining blends within a digit."""
    np.power(w, s.contrast, out=w)
    _normalize(w)
    if s.finger_contrast != 1:
        digits = {}
        for j, name in enumerate(names):
            key = digit(name)
            if key:
                digits.setdefault(key, []).append(j)
        if digits:
            mass = np.column_stack([w[:, cols].sum(axis=1) for cols in digits.values()])
            total = mass.sum(axis=1, keepdims=True)
            target = np.power(mass / np.maximum(total, 1e-20), s.finger_contrast)
            _normalize(target)
            ratios = target * total / np.maximum(mass, 1e-20)
            for j, cols in enumerate(digits.values()):
                w[:, cols] *= ratios[:, j, None]
    if s.influences < w.shape[1]:
        # Process in blocks so the int64 partition indices stay small.
        for start in range(0, len(w), 8192):
            part = w[start:start+8192]
            drop = np.argpartition(part, -s.influences, axis=1)[:, :-s.influences]
            np.put_along_axis(part, drop, 0, axis=1)
    if s.prune:
        threshold = np.minimum(w.max(axis=1, keepdims=True), s.prune)
        w[w < threshold] = 0
    _normalize(w)
    if not np.isfinite(w).all():
        raise RigError("Solver returned invalid weights")
    return w


def _pose_gaps(bones, segments, samples):
    """Midpoint minus mean endpoint skin transforms for synthetic FK poses.
    No scene evaluation, keyframes, constraint changes or random global state."""
    from mathutils import Quaternion, Vector
    rng = np.random.default_rng(128)
    indices = {b.name: i for i, b in enumerate(bones)}
    parents = []
    for bone in bones:
        parent = bone.parent
        while parent and parent.name not in indices:
            parent = parent.parent
        parents.append(indices[parent.name] if parent else -1)
    order = []
    def visit(i):
        if i >= 0 and i not in order:
            visit(parents[i])
            order.append(i)
    for i in range(len(bones)):
        visit(i)
    gaps = np.empty((samples, len(bones), 3, 4), np.float32)
    for sample in range(samples):
        states = {}
        for i in order:
            a, b = [Quaternion(Vector(rng.normal(size=3)), float(rng.uniform(-.5, .5)))
                    for _ in range(2)]
            pivot = Vector(segments[i, 0])
            transforms = []
            for j, q in enumerate((a, b, a.slerp(b, .5))):
                mat = q.to_matrix().to_4x4()
                mat.translation = pivot - q @ pivot
                if parents[i] >= 0:
                    mat = states[parents[i]][j] @ mat
                transforms.append(mat)
            states[i] = transforms
            p, q, mid = transforms
            gaps[sample, i] = np.asarray(mid - (p + q) * .5)[:3]
    return gaps


def pose_refine(w, x, bones, segments, s):
    """Sparse, anchored approximation of the PIS midpoint objective (2026).
    Optimize on each vertex's existing support with a fixed set of pose pairs.
    A proximity penalty limits drift toward a single rigid joint."""
    gaps = _pose_gaps(bones, segments, s.pose_samples)
    k = min(s.influences, len(bones))
    for start in range(0, len(w), 4096):
        block = w[start:start+4096]
        rows = np.flatnonzero((block > 0).sum(axis=1) > 1)
        if not len(rows):
            continue
        ids = np.argpartition(block[rows], -k, axis=1)[:, -k:]
        ix = (rows[:, None], ids)
        base = block[ix]
        p = x[start + rows]
        gram = np.zeros((len(p), k, k), np.float32)
        for sample in gaps:
            mat = sample[ids]
            residual = np.einsum('nkij,nj->nki', mat[:, :, :, :3], p) + mat[:, :, :, 3]
            residual[base == 0] = 0
            gram += residual @ residual.transpose(0, 2, 1)
        gram /= np.maximum(gram.trace(axis1=1, axis2=2)[:, None, None], 1e-20)
        candidate = base.copy()
        for _ in range(6):
            gradient = np.einsum('nij,nj->ni', gram, candidate)
            candidate -= .5 * (gradient + candidate - base)
            # Euclidean projection onto the simplex of active influences.
            candidate[base == 0] = -10
            sorted_w = np.sort(candidate, axis=1)[:, ::-1]
            cutoff = ((sorted_w.cumsum(axis=1)-1) / np.arange(1, k+1)).max(axis=1)
            np.maximum(candidate - cutoff[:, None], 0, out=candidate)
        block[ix] = base + s.pose_strength * (candidate - base)
    _normalize(w)
