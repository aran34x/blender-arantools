"""World-space surface sampling for character landmarks and free chains."""

import heapq
from math import cos, sin, pi

from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import core, modules

Z = Vector((0, 0, 1))



class Surface:
    def __init__(self, context, objects):
        self.objects = list(objects)
        graph = context.evaluated_depsgraph_get()
        verts, faces = [], []
        for obj in self.objects:
            evaluated = obj.evaluated_get(graph)
            mesh = evaluated.to_mesh()
            try:
                matrix = evaluated.matrix_world
                offset = len(verts)
                verts.extend(matrix @ v.co for v in mesh.vertices)
                faces.extend(tuple(offset + i for i in p.vertices) for p in mesh.polygons)
            finally:
                evaluated.to_mesh_clear()
        if not faces:
            raise core.RigError("Select a mesh with faces")
        self.tree = BVHTree.FromPolygons(verts, faces)
        self.vertices = verts
        self.faces = faces
        low = Vector(tuple(min(v[i] for v in verts) for i in range(3)))
        high = Vector(tuple(max(v[i] for v in verts) for i in range(3)))
        self.size = max((high - low).length, 1e-5)
        self.eps = self.size * 1e-6

    def pick(self, origin, ray, limit=1e12):
        """Midpoint of the first shell crossed. Open sheets use the surface."""
        p, normal, _, distance = self.tree.ray_cast(origin, ray, limit)
        if p is None:
            return None
        q, back, _, _ = self.tree.ray_cast(p + ray * self.eps, ray, max(0, limit - distance))
        if q is None or normal.dot(ray) * back.dot(ray) >= 0:
            return p
        return (p + q) * .5

    def center(self, p, tangent, radius):
        """Relax toward the midpoints of opposing wall hits in a cross section."""
        if tangent.length < self.eps:
            return p
        u = tangent.orthogonal().normalized()
        v = tangent.normalized().cross(u)
        for _ in range(3):
            step = Vector()
            count = 0
            for i in range(8):
                angle = i * pi / 8
                d = cos(angle) * u + sin(angle) * v
                a, na, _, _ = self.tree.ray_cast(p, d, radius)
                b, nb, _, _ = self.tree.ray_cast(p, -d, radius)
                if a is not None and b is not None and na.dot(d) * nb.dot(d) < 0:
                    step += (a + b) * .5 - p
                    count += 1
            if count < 3 or step.length < self.eps:
                break
            p = p + step * (1.4 / count)
        return p

    def chain(self, points, count, radius=None):
        """Sample densely before resampling into the requested bone count."""
        length = sum((b - a).length for a, b in zip(points, points[1:]))
        radius = radius or min(self.size, length * .45)
        path = core.resample(points, max(count * 3, 12, len(points) * 2))
        for _ in range(2):
            updated = [path[0]]
            for i in range(1, len(path) - 1):
                a, p, b = path[i-1:i+2]
                probe = p.lerp((a + b) * .5, .25)
                updated.append(self.center(probe, b - a, radius))
            path = updated + [path[-1]]
        return core.resample(path, count)

    def _sections(self, wrist, axis, lateral):
        """Intersect the mesh with successive planes across the hand. Shared
        edges join the intersections into separate contours even where fingers
        hide each other in the view. Only process faces near the hand."""
        length = axis.length
        forward = axis.normalized()
        normal = forward.cross(lateral)
        local = {}
        for i, v in enumerate(self.vertices):
            delta = v - wrist
            if delta.length < 1.45 * length:
                local[i] = Vector((delta.dot(forward), delta.dot(lateral),
                                   delta.dot(normal))) / length
        rows = [dict() for _ in range(32)]
        for face in self.faces:
            if face[0] not in local or not all(i in local for i in face):
                continue
            for i, j in zip(face, face[1:] + face[:1]):
                a, b = local[i], local[j]
                if a.x > b.x:
                    a, b = b, a
                lo = max(0, int((a.x - .44) * 50))
                hi = min(len(rows), int((b.x - .44) * 50) + 1)
                for k in range(lo, hi):
                    x = .44001 + k * .02
                    if a.x <= x < b.x:
                        rows[k].setdefault((min(i, j), max(i, j)), []).append(face)
        for k, edges in enumerate(rows):
            x = .44001 + k * .02
            by_face = {}
            for edge, faces in edges.items():
                for face in faces:
                    by_face.setdefault(face, []).append(edge)
            centers = []
            while edges:
                stack = [next(iter(edges))]
                loop = []
                while stack:
                    edge = stack.pop()
                    if edge not in edges:
                        continue
                    a, b = (local[i] for i in edge)
                    loop.append(a.lerp(b, (x - a.x) / (b.x - a.x)))
                    for face in edges.pop(edge):
                        stack.extend(by_face.pop(face, ()))
                if len(loop) < 3:
                    continue
                ys, zs = [p.y for p in loop], [p.z for p in loop]
                width = max(max(ys)-min(ys), max(zs)-min(zs))
                y, z = (max(ys)+min(ys))*.5, (max(zs)+min(zs))*.5
                if .012 < width < .29 and abs(y) < .56 and abs(z) < .48:
                    centers.append(wrist + length * (x*forward + y*lateral + z*normal))
            yield sorted(centers, key=lambda p: p.dot(lateral))

    def hand_paths(self, wrist, palm, thumb_side, count):
        """Find branches of the surface distance field starting at the wrist.
        The peaks are fingertips. Their prominence rejects small bumps on
        knuckles, and connected level sets follow bends in individual fingers."""
        axis = palm - wrist
        size = axis.length
        if size < self.eps:
            raise core.RigError("Lengthen the hand guide from wrist to knuckles")
        axis.normalize()
        lateral = thumb_side - axis * thumb_side.dot(axis)
        if lateral.length < self.eps:
            raise core.RigError("Move the thumb guide to the thumb side of the hand")
        lateral.normalize()
        verts = self.vertices
        edges, dist = {}, {}
        for i, v in enumerate(verts):
            delta = v - wrist
            t = delta.dot(axis)
            if -.35 * size < t < 3.5 * size and (delta - axis*t).length < 1.9 * size:
                edges[i] = set()
                if t <= 0:
                    dist[i] = 0.
        for face in self.faces:
            if face[0] not in edges:
                continue
            for i, j in zip(face, face[1:] + face[:1]):
                if i in edges and j in edges:
                    edges[i].add(j)
                    edges[j].add(i)
        queue = [(0., i) for i in dist]
        heapq.heapify(queue)
        while queue:
            depth, i = heapq.heappop(queue)
            if depth != dist[i]:
                continue
            for j in edges[i]:
                d = depth + (verts[i] - verts[j]).length
                if d < dist.get(j, float('inf')):
                    dist[j] = d
                    heapq.heappush(queue, (d, j))

        # Sweep from the tips back to the palm. At a saddle the shorter
        # branch ends. Keep the highest peak alive until the wrist.
        owner, prominence = {}, {}
        def root(i):
            while owner[i] != i:
                owner[i] = owner[owner[i]]
                i = owner[i]
            return i
        for i in sorted(dist, key=dist.get, reverse=True):
            roots = {root(j) for j in edges[i] if j in owner}
            leader = max(roots, key=dist.get) if roots else i
            owner[i] = leader
            for j in roots - {leader}:
                prominence[j] = dist[j] - dist[i]
                owner[j] = leader
        for i in owner:
            if owner[i] == i:
                prominence[i] = dist[i]
        peaks = [i for i in prominence if prominence[i] > .1 * size
                 and (verts[i] - wrist).dot(axis) > .3 * size]
        peaks.sort(key=prominence.get, reverse=True)
        peaks = peaks[:count]
        if len(peaks) < count:
            raise core.RigError(f"Found {len(peaks)} of {count} fingers. Check the hand guide and mesh")
        peaks.sort(key=lambda i: (verts[i] - wrist).dot(lateral), reverse=True)
        branches = []
        for peak in peaks:
            path = []
            # Interpolate each ring on edges, avoiding vertex-density bias.
            for step in range(1, 41):
                level = dist[peak] - step * size * .055
                if level <= 0:
                    break
                todo, seen, ring = [peak], {peak}, []
                while todo:
                    i = todo.pop()
                    for j in edges[i]:
                        if dist[j] < level:
                            t = (dist[i] - level) / (dist[i] - dist[j])
                            ring.append(verts[i].lerp(verts[j], t))
                        elif j not in seen:
                            seen.add(j)
                            todo.append(j)
                if not ring or any(q in seen for q in peaks if q != peak):
                    break
                center = sum(ring, Vector()) / len(ring)
                if max((v - center).length for v in ring) > size * .35:
                    break
                path.append(center)
            if len(path) < 3:
                raise core.RigError("Could not separate the fingers. Check the wrist and knuckles")
            path.reverse()
            branches.append(path)

        # A surface branch stops at the web, well past the knuckle. Infer
        # the buried part from the hand span instead of the exposed length.
        reach = max((path[-1] - wrist).length for path in branches)
        across = branches[1][0] - branches[-1][0] if count > 2 else lateral
        across.normalize()
        paths = []
        for i, path in enumerate(branches):
            thumb = i == 0
            start = path[0]
            ray = start - wrist
            depth = ray.length
            if depth < self.eps:
                raise core.RigError("Check the wrist and hand direction")
            radius = reach * (.32 if thumb else .55)
            # Retain the finger spacing across the palm, with a slight fan.
            side = ray.dot(across) * across
            toward = wrist + side * (.48 if thumb else .72)
            root = start.lerp(toward, max(0., 1 - radius / depth))
            normal = (start - toward).cross(across).normalized()
            if normal.length < .5:
                normal = axis.cross(lateral).normalized()
            # Probe palm thickness only. Full radial relaxation in the palm
            # would pull all four roots toward the same center.
            buried = []
            for k in range(5):
                p = root.lerp(start, k / 5)
                a, na, _, _ = self.tree.ray_cast(p, normal, reach * .32)
                b, nb, _, _ = self.tree.ray_cast(p, -normal, reach * .32)
                if a is not None and b is not None and na.dot(normal)*nb.dot(normal) < 0:
                    mid = (a + b) * .5
                    if (mid - p).length < reach * .105:
                        p = mid
                buried.append(p)
            # At the outer palm a thickness ray can miss both walls. Search
            # nearby interior points, penalizing sideways drift into a neighbor.
            base = buried[0]
            margin = reach * .055
            def clearance(q):
                surface, n, _, distance = self.tree.find_nearest(q)
                return min(margin, distance) if (surface-q).dot(n) > 0 else -distance
            if clearance(base) < margin:
                options = (base + reach * .02 * (j * normal + k * across)
                           for j in range(-6, 7) for k in range(-4, 5))
                buried[0] = max(options, key=lambda q: clearance(q) - .24 * (q-base).length)
                for k in range(1, 5):
                    buried[k] += (buried[0] - base) * (1 - k/5)
            # Ignore noisy peaks around the rounded fingertip. Estimate the
            # cap along the last shaft segment and stop just inside the skin.
            shaft = core.resample(path, 8)
            end = shaft[6]
            direction = (end - shaft[3]).normalized()
            cap, _, _, _ = self.tree.ray_cast(end, direction, reach * .16)
            if cap is not None and (cap - path[-1]).length < reach * .09:
                shaft[-1] = end.lerp(cap, .89)
            line = buried + shaft
            # Smooth the web transition and place the long proximal segment
            # first, leaving shorter middle and distal segments.
            line = [line[0]] + [b.lerp((a+c)*.5, .5) for a,b,c in zip(line,line[1:],line[2:])] + [line[-1]]
            samples = core.resample(line, 100)
            joints = [samples[k] for k in ((0, 43, 74, 100) if thumb else (0, 46, 76, 100))]
            for j in (1, 2):
                joints[j] = self.center(joints[j], joints[j+1]-joints[j-1], reach * .092)
            paths.append(joints)
        return paths

    def fingers(self, wrist, tip, thumb, count):
        """Track separated digits along the palm, falling back to a fan where
        silhouettes merge. Thumb direction disambiguates index vs pinky."""
        axis = tip - wrist
        length = axis.length
        forward = axis.normalized()
        lateral = thumb - wrist
        lateral -= forward * lateral.dot(forward)
        if lateral.length < length * .035:
            raise core.RigError("Place the thumb tip farther from the middle finger")
        lateral.normalize()
        n = count - 1
        paths = [self.chain([wrist + axis * .22 + lateral * (.13 * length), thumb],
                            3, length * .115)]
        if not n:
            return paths, 0
        rows = list(self._sections(wrist, axis, lateral))
        # Remove the thumb where its distal section reaches the finger scan.
        for row in rows:
            if row and (row[-1] - thumb).length < .17 * length:
                row.pop()
        candidates = [i for i in range(7, 23) if len(rows[i]) == n]
        best = min(candidates, key=lambda i: abs(i - 14)) if candidates else None
        detected = 0
        for k in range(n):
            if best is None:
                offset = (min(1, n - 1) - k) * .115
                start = wrist + .52 * axis + lateral * (offset * length)
                end = wrist + axis * (.98 - .12 * abs(offset) / .2) + lateral * (offset * length)
                path = [start, tip if offset == 0 else end]
            else:
                seed = rows[best][-1-k]
                path = [seed]
                for step in (-1, 1):
                    prev = seed
                    for i in range(best + step, len(rows) if step > 0 else -1, step):
                        if not rows[i]:
                            break
                        q = min(rows[i], key=lambda v: (v - prev).length)
                        if (q - prev).length > .055 * length:
                            break
                        path.insert(0 if step < 0 else len(path), q)
                        prev = q
                if (path[0] - wrist).dot(forward) > length * .55:
                    path.insert(0, path[0] - forward * ((path[0] - wrist).dot(forward) - .52 * length))
                if (path[-1] - path[0]).length < .17 * length:
                    path.append(path[0] + axis * .31)
                else:
                    detected += 1
            paths.append(self.chain(path, 3, .085 * length))
        return paths, detected

    def character(self, points, fingers):
        pelvis, neck, shoulder, elbow, wrist, tip = points[:6]
        knee, ankle = points[-2:]
        h = (neck.z - ankle.z) / .79
        if h < self.eps or not ankle.z < knee.z < pelvis.z < neck.z:
            raise core.RigError("Check pelvis, neck, knee and ankle order on an upright character")
        side = 1 if shoulder.x > pelvis.x else -1
        if (any((p.x - pelvis.x) * side <= 0 for p in (elbow, wrist, knee, ankle))
                or (wrist - tip).length < .02 * h):
            raise core.RigError("Mark one side of the body and check the wrist and fingertip")
        neck = neck.copy()
        neck.x = pelvis.x
        # A front click can hit a chin, trunk or accessory before the neck.
        if abs(neck.y - pelvis.y) > h * .1:
            neck.y = (pelvis.y + shoulder.y) * .5
            neck.y = self.center(neck, Z, h * .1).y
        ankle = self.center(ankle, ankle - knee, h * .09)
        knee = self.center(knee, ankle - pelvis, h * .09)
        elbow = self.center(elbow, wrist - shoulder, h * .075)
        wrist = self.center(wrist, tip - elbow, h * .045)
        foot = [v for v in self.vertices if abs(v.x - ankle.x) < h * .06
                and abs(v.y - ankle.y) < h * .2 and ankle.z - h * .13 < v.z < ankle.z]
        floor = min((v.z for v in foot), default=ankle.z - .05 * h)
        reach = max((ankle.y - v.y for v in foot), default=.12 * h)
        reach = reach if reach > h * .055 else .12 * h
        toe = Vector((ankle.x, ankle.y - reach * .96, floor + .012 * h))
        ball = Vector((ankle.x, ankle.y - reach * .62, floor + .018 * h))
        crown = max((v.z for v in self.vertices if (v - neck).length < h * .23),
                    default=neck.z + h * .16)
        head = neck + Z * max(.11 * h, crown - neck.z)
        hip = Vector((knee.x, pelvis.y, pelvis.z))
        collar = neck.lerp(shoulder, .22)
        origin = Vector((pelvis.x, pelvis.y, floor))
        guides = {}
        def place(names, path, paired=False):
            for name, a, b in zip(names, path, path[1:]):
                for suffix, sign in ((('_l', side), ('_r', -side)) if paired else (('', 1),)):
                    p, q = a - origin, b - origin
                    p.x *= sign
                    q.x *= sign
                    guides[name + '_ref' + suffix] = (p, q)
        place(['root', 'spine_01', 'spine_02', 'spine_03'], core.resample([pelvis, neck], 4))
        place(['neck', 'head'], [neck, neck.lerp(head, .32), head])
        place(['shoulder', 'arm', 'forearm', 'hand'],
              [collar, shoulder, elbow, wrist, wrist.lerp(tip, .52)], True)
        place(['thigh', 'leg', 'foot', 'toes'], [hip, knee, ankle, ball, toe], True)
        detected = 0
        if fingers:
            paths, detected = self.fingers(wrist, tip, points[6], fingers)
            for name, path in zip(modules.FINGERS, paths):
                place([name + str(j) for j in (1, 2, 3)], path, True)
        return origin, h, guides, detected
