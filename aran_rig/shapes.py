"""Aran Rig: control shapes (wire meshes used as bone custom shapes).

Shapes are in bone space, one unit = the bone's length: Y runs along the
bone. They are made on first use (never during register or draw) and kept
in a hidden collection.
"""

import math

import bpy

COLLECTION = "AranRig_Shapes"
PREFIX = "ars_"


def _ring(n=32, r=0.5, axis='Y', offset=0.0):
    vs, es = [], []
    for i in range(n):
        a = 2.0 * math.pi * i / n
        c, s = math.cos(a) * r, math.sin(a) * r
        if axis == 'Y':
            vs.append((c, offset, s))
        elif axis == 'Z':
            vs.append((c, s, offset))
        else:
            vs.append((offset, c, s))
        es.append((i, (i + 1) % n))
    return vs, es


def _join(*parts):
    vs, es = [], []
    for pv, pe in parts:
        k = len(vs)
        vs += pv
        es += [(a + k, b + k) for a, b in pe]
    return vs, es


def _poly(points, closed=True):
    n = len(points)
    es = [(i, i + 1) for i in range(n - 1)]
    if closed:
        es.append((n - 1, 0))
    return list(points), es


def _cube(h=0.5, y0=0.0, y1=1.0):
    vs = [(-h, y0, -h), (h, y0, -h), (h, y0, h), (-h, y0, h),
          (-h, y1, -h), (h, y1, -h), (h, y1, h), (-h, y1, h)]
    es = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
          (0, 4), (1, 5), (2, 6), (3, 7)]
    return vs, es


def _arrows():
    """Four arrows on the floor (bone XY plane) around a circle."""
    parts = [_ring(32, 0.5, 'Z')]
    arrow = [(-0.08, 0.5), (-0.08, 0.72), (-0.18, 0.72), (0.0, 0.95),
             (0.18, 0.72), (0.08, 0.72), (0.08, 0.5)]
    for k in range(4):
        a = k * math.pi / 2.0
        c, s = math.cos(a), math.sin(a)
        parts.append(_poly([(x * c - y * s, x * s + y * c, 0.0) for x, y in arrow], closed=False))
    return _join(*parts)


def _diamond(r=0.5):
    vs = [(r, 0, 0), (0, r, 0), (-r, 0, 0), (0, -r, 0), (0, 0, r), (0, 0, -r)]
    es = [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4),
          (0, 5), (1, 5), (2, 5), (3, 5)]
    return vs, es


def _pin():
    """A line along the bone with a small ball at the tip."""
    ball = _join(_ring(12, 0.12, 'Y', 1.0), _ring(12, 0.12, 'X'), _ring(12, 0.12, 'Z'))
    bv = [(x, y + (1.0 if i >= 12 else 0.0), z) for i, (x, y, z) in enumerate(ball[0])]
    return _join(([(0, 0, 0), (0, 0.88, 0)], [(0, 1)]), (bv, ball[1]))


def _trapezius():
    verts, edges = _cube()
    return [(x*(1-.35*y), y, z*(1-.35*y)) for x, y, z in verts], edges


def _shoulder():
    """Rounded, tapered clavicle outline in the local YZ plane."""
    points = []
    for y, z, radius, start in ((.12, -.04, .18, math.pi/2), (.86, .04, .115, -math.pi/2)):
        for i in range(9):
            angle = start + math.pi*i/8
            points.append((0., y + radius*math.cos(angle), z + radius*math.sin(angle)))
    return _poly(points)


SHAPES = {
    # id: (label, builder)
    'ring': ("Ring", lambda: _ring(32, 0.5, 'Y', 0.5)),
    'ring_base': ("Ring at Base", lambda: _ring(32, 0.5, 'Y', 0.0)),
    'square': ("Square", lambda: _poly([(-0.5, 0.5, -0.5), (0.5, 0.5, -0.5),
                                        (0.5, 0.5, 0.5), (-0.5, 0.5, 0.5)])),
    'cube': ("Box", lambda: _cube(0.5)),
    'sphere': ("Sphere", lambda: _join(_ring(24, 0.5, 'Y'), _ring(24, 0.5, 'X'),
                                       _ring(24, 0.5, 'Z'))),
    'diamond': ("Diamond", lambda: _diamond(0.5)),
    'arrows': ("Floor Arrows", _arrows),
    'floor': ("Floor Circle", lambda: _ring(48, 0.5, 'Z')),
    'pin': ("Pin", _pin),
    'shoulder': ("Shoulder", _shoulder),
    'body_box': ("Full Body Box", lambda: _cube(.5, -.5, .5)),
    'trapezius': ("Trapezius", _trapezius),
}

SHAPE_ITEMS = [(k, v[0], "") for k, v in SHAPES.items()]


def collection(create=True):
    coll = bpy.data.collections.get(COLLECTION)
    if coll is None and create:
        coll = bpy.data.collections.new(COLLECTION)
        coll.hide_render = True
        coll.hide_viewport = True
    return coll


def get(shape_id):
    """The wire object of a shape (made on first use). Not for draw()."""
    if shape_id not in SHAPES:
        shape_id = 'ring'
    name = PREFIX + shape_id
    ob = bpy.data.objects.get(name)
    if ob is not None and ob.type == 'MESH':
        return ob
    vs, es = SHAPES[shape_id][1]()
    me = bpy.data.meshes.new(name)
    me.from_pydata(vs, es, [])
    me.update()
    ob = bpy.data.objects.new(name, me)
    ob.hide_render = True
    collection().objects.link(ob)
    return ob


def shape_id_of(ob):
    if ob and ob.get('ar_trapezius'):
        return 'trapezius'
    if ob is not None and ob.name.startswith(PREFIX):
        return ob.name[len(PREFIX):]
    return ''


# ── editing a shape by hand (the Auto-Rig Pro way) ─────────────────────────
#
# Edit Shape gives the control its own copy of the shape, shows that mesh in
# the scene exactly where the control draws it and opens it in Edit Mode.
# Apply puts it away again; Cancel brings the old mesh back.

USER_PREFIX = "ars_user_"


def is_user(ob):
    return ob is not None and ob.name.startswith(USER_PREFIX)


def selected_controls(context, rig):
    """Keep the active control first so fields have a stable reference."""
    from . import core
    active = getattr(context, 'active_pose_bone', None)
    controls = [pb for pb in getattr(context, 'selected_pose_bones', None) or ()
                if pb.id_data == rig and core.role_of(rig, pb.bone) == 'CTRL']
    controls.sort(key=lambda pb: pb != active)
    return controls


def shape_matrix(rig, pb, *, rest=False):
    """World matrix a control's shape is drawn with."""
    from mathutils import Euler, Matrix
    host = pb.custom_shape_transform or pb
    s = list(pb.custom_shape_scale_xyz)
    if pb.use_custom_shape_bone_size:
        s = [v * pb.bone.length for v in s]
    sm = Matrix.Diagonal((s[0], s[1], s[2], 1.0))
    rm = Euler(pb.custom_shape_rotation_euler, 'XYZ').to_matrix().to_4x4()
    tm = Matrix.Translation(pb.custom_shape_translation)
    basis = host.bone.matrix_local if rest else host.matrix
    return rig.matrix_world @ basis @ tm @ rm @ sm


def fit_meshes(context, rig):
    from .export import bound_meshes
    a = rig.aranrig
    if a.control_mesh:
        return [a.control_mesh]
    if a.skin_initialized:
        candidates = [item.obj for item in a.skin_meshes if item.enabled]
    else:
        candidates = bound_meshes(context, rig) or (
            [a.projection_mesh] if a.projection_mesh else [e.obj for e in a.projection_meshes])
    return list(dict.fromkeys(ob for ob in candidates if ob and ob.type == 'MESH'
                              and ob.name in context.view_layer.objects))


def _section(tree, center, x, z, limit, box):
    """Measure an axis-aligned ellipse from first exits in the control plane."""
    rays = {}
    for i in range(32):
        angle = math.tau * i / 32
        u, v = math.cos(angle), math.sin(angle)
        direction = x*u + z*v
        hit, normal, _, distance = tree.ray_cast(center, direction, limit)
        if hit is not None and normal.dot(direction) > 0 and distance > 1e-7:
            rays[i] = (abs(u), abs(v), distance)
    if len(rays) < 22:
        return None
    hits = []
    median = sorted(d for _, _, d in rays.values())[len(rays)//2]
    for i, (u, v, distance) in rays.items():
        opposite = rays.get((i+16) % 32)
        if opposite and distance > 2.4 * opposite[2]:
            distance = min(distance, 1.2 * opposite[2])
        distance = min(distance, 1.65 * median)
        hits.append((u*distance, v*distance))
    # Trim isolated rays that escaped through gaps or ran into adjacent limbs.
    def outer(samples):
        return sorted(samples)[int(.90 * len(samples))]
    rx, rz = (outer(values) for values in zip(*hits))
    if min(rx, rz) < 1e-7:
        return None
    correction = 1 if box else outer([math.hypot(u/rx, v/rz) for u, v in hits])
    return rx * correction, rz * correction


def _box_at(pb, axes, origin, size):
    """Convert an armature-space box into a shape offset from the control pivot."""
    local = pb.bone.matrix_local.inverted_safe()
    pb.custom_shape = get('cube')
    pb.use_custom_shape_bone_size = False
    pb.custom_shape_translation = local @ origin
    pb.custom_shape_rotation_euler = (local.to_3x3() @ axes.transposed()).to_euler()
    pb.custom_shape_scale_xyz = size
    pb.bone['ar_limb_box'] = True


def _palm_boxes(bones, suffix, hand, widgets, verts, margin):
    from mathutils import Matrix, Vector
    wrist = hand.head_local
    roots = [b.head_local for digit in ('index', 'middle', 'ring', 'pinky')
             if (b := bones.get('c_' + digit + '1' + suffix)) is not None]
    reach = hand.tail_local - wrist
    if len(roots) >= 2:
        reach = sum(roots, Vector()) / len(roots) - wrist
    if reach.length < 1e-6:
        reach = hand.tail_local - wrist
    y = reach.normalized()
    across = roots[-1] - roots[0] if len(roots) >= 2 else hand.matrix_local.to_3x3().col[0]
    z = across.cross(y)
    if z.length < 1e-6:
        z = y.orthogonal()
    z.normalize()
    x = y.cross(z)
    axes = Matrix((x, y, z))
    length = max(reach.length, hand.length)
    width = max(.8 * length, across.length * 1.35) if len(roots) >= 2 else length
    depth = .55 * length
    cx = cz = 0.
    # Measure only the palm slab, excluding the cuff and distal fingers.
    samples = []
    for v in verts:
        u, t, w = axes @ (v - wrist)
        if .12*length < t < length and abs(u) < width*.88 and abs(w) < length*.55:
            samples.append((u, w))
    if len(samples) >= 8:
        us, ws = map(sorted, zip(*samples))
        trim = len(samples) // 50
        left, right = us[trim], us[-1-trim]
        low, high = ws[trim], ws[-1-trim]
        if right-left > width*.5 and high-low > depth*.4:
            cx, cz = (left+right)/2, (low+high)/2
            width, depth = max(width, right-left), high-low
    for key, pb in widgets:
        factor = margin if key == 'hand_ik' else 1 + (margin-1)*.5
        origin = wrist + x*cx + z*cz + y*(length*(1-factor)/2)
        _box_at(pb, axes, origin, (width*factor, length*factor, depth*factor))


def _align_shoulder(pb):
    from mathutils import Matrix, Vector
    bone = pb.bone
    if bone.get('ar_shoulder_shape') or pb.custom_shape_transform:
        return
    if shape_id_of(pb.custom_shape) not in {'pin', 'shoulder'}:
        return
    # Project onto the chest plane so a rolled guide cannot turn the wire edge-on.
    direction = bone.tail_local - bone.head_local
    direction.y = 0.
    if direction.length < 1e-6:
        direction = Vector((1 if bone.head_local.x >= 0 else -1, 0, 0))
    direction.normalize()
    normal = Vector((0, -1 if direction.x >= 0 else 1, 0))
    axes = Matrix((normal, direction, normal.cross(direction))).transposed()
    local = bone.matrix_local.to_3x3().transposed()
    pb.custom_shape = get('shoulder')
    pb.custom_shape_rotation_euler = (local @ axes).to_euler()
    pb.custom_shape_translation = local @ Vector((0, -1.15, -.16)) * bone.length
    bone['ar_shoulder_shape'] = True


def align_body_shapes(rig):
    """Level the master box and face the shoulder outlines toward the front."""
    from mathutils import Matrix
    from . import core
    upright = Matrix.Rotation(math.pi / 2, 3, 'X')
    for m in rig.aranrig.modules:
        if m.type == 'arm' and m.enabled:
            for side in core.sfx_list(m.side):
                pb = rig.pose.bones.get('c_shoulder' + m.tag + side)
                if pb and pb.bone.get('ar_mod') == m.uid:
                    _align_shoulder(pb)
        if m.type != 'spine' or not m.enabled:
            continue
        for side in core.sfx_list(m.side):
            pb = rig.pose.bones.get('c_root_master' + m.tag + side)
            if not pb or pb.bone.get('ar_mod') != m.uid or pb.custom_shape_transform:
                continue
            kind = shape_id_of(pb.custom_shape)
            if kind == 'cube' and not pb.bone.get('ar_body_box'):
                # Upgrade the old bottom-anchored slab around the hip pivot.
                pb.custom_shape = get('body_box')
                scale = pb.custom_shape_scale_xyz
                scale.y = math.copysign(max(abs(scale.y), .6 * abs(scale.x)), scale.y)
            elif kind != 'body_box':
                continue
            pb.bone['ar_body_box'] = True
            if pb.bone.get('ar_level_root'):
                continue
            rest = (rig.matrix_world @ pb.bone.matrix_local).to_quaternion().to_matrix()
            pb.custom_shape_rotation_euler = (rest.transposed() @ upright).to_euler()
            pb.bone['ar_level_root'] = True


def fit_limb_boxes(rig, controls=None, verts=None):
    """Size stock controls around palms and shoes, preserving the bone pivots."""
    from mathutils import Matrix, Vector
    from . import core
    selected = None if controls is None else {pb.name for pb in controls}
    fitted = set()
    margin = 1 + rig.aranrig.control_margin / 100
    up = Vector((0, 0, 1))
    for m in rig.aranrig.modules:
        if m.type not in {'leg', 'arm'} or not m.enabled:
            continue
        for side in core.sfx_list(m.side):
            suffix = m.tag + side
            arm = m.type == 'arm'
            control = rig.data.bones.get(('c_hand_ik' if arm else 'c_foot_ik') + suffix)
            if not control or control.get('ar_mod') != m.uid:
                continue
            widgets = []
            stock = [('hand_ik', 'cube'), ('hand_fk', 'ring')] if arm else [
                ('foot_ik', 'cube'), ('foot_fk', 'ring'), ('foot_01', 'ring_base'),
                ('toes_ik', 'square'), ('toes_fk', 'ring')]
            for key, original in stock:
                pb = rig.pose.bones.get('c_' + key + suffix)
                if not pb or pb.custom_shape_transform:
                    continue
                if selected is None:
                    if pb.bone.get('ar_limb_box'):
                        continue
                elif pb.name not in selected:
                    continue
                if shape_id_of(pb.custom_shape) in {original, 'cube'}:
                    widgets.append((key, pb))
            if not widgets:
                continue
            if verts is None:
                inv = rig.matrix_world.inverted_safe()
                verts = []
                for ob in fit_meshes(bpy.context, rig):
                    mat = inv @ ob.matrix_world
                    verts.extend(mat @ v.co for v in ob.data.vertices)
            if arm:
                _palm_boxes(rig.data.bones, suffix, control, widgets, verts, margin)
                fitted.update(pb.name for key, pb in widgets)
                continue
            foot = control
            toe = rig.data.bones.get('c_toes_ik' + suffix)
            ankle = foot.head_local
            tip = toe.tail_local if toe else foot.tail_local
            forward = tip - ankle
            forward.z = 0
            length = max(forward.length, foot.length, 1e-5)
            forward = forward.normalized() if forward.length > 1e-6 else Vector((0, -1, 0))
            across = forward.cross(up)
            axes = Matrix((across, forward, up))
            back, front, half, center = -.38*length, (1.1 if toe else 1.65)*length, .42*length, 0.
            floor = min(tip.z, foot.tail_local.z) - .1*length
            if abs(floor) < .25*length:
                floor = 0.
            # Restrict the sample to the shoe and exclude the opposite foot.
            points = []
            for v in verts:
                if v.z > max(ankle.z, tip.z + .45*length) or v.z < floor - length:
                    continue
                if side in {'_l', '_r'} and v.x * ankle.x < 0:
                    continue
                x, y, _ = axes @ (v - ankle)
                if abs(x) < 1.1*length and -1.2*length < y < 2.5*length:
                    points.append((x, y, v.z))
            if len(points) >= 4:
                bottom = min(z for x, y, z in points)
                sole = [(x, y) for x, y, z in points if z <= max(ankle.z, bottom + .48*length)]
                xs, ys = zip(*sole)
                if max(ys)-min(ys) > .6*length and max(xs)-min(xs) > .2*length:
                    floor, back, front = bottom, min(ys), max(ys)
                    center, half = (min(xs)+max(xs))/2, (max(xs)-min(xs))/2
            span = front-back
            for key, pb in widgets:
                start, end = back, front
                width, height, base = 2*half, max(.38*span, ankle.z-floor), floor
                if key.startswith('toes'):
                    start = front - .33*span
                    base += .06*span
                    height = .09*span
                    if key == 'toes_fk':
                        width *= .88
                        height *= .75
                        start += .04*span
                elif key == 'foot_01':
                    end = back + .25*span
                    base += .06*span
                    height = .09*span
                factor = 1 + (margin-1)*.5 if key == 'foot_fk' else margin
                if key in {'foot_ik', 'foot_fk'}:
                    height *= 1 + (factor-1)*.5
                depth = (end-start)*factor
                origin = ankle + across*center + forward*((start+end-depth)/2)
                origin.z = base + height/2
                _box_at(pb, axes, origin, (width*factor, depth, height))
                fitted.add(pb.name)
    return fitted


def _trapezius_corners(bone, tree, margin):
    """Share a bisecting plane between adjacent segments in the rest chain."""
    from mathutils import Vector
    axis = (bone.tail_local - bone.head_local).normalized()
    length = max(bone.length, 1e-7)
    inverse = bone.matrix_local.inverted_safe()
    corners = []
    for tip in (False, True):
        joint = bone.tail_local if tip else bone.head_local
        neighbors = bone.children if tip else ([bone.parent] if bone.parent else [])
        linked = [b for b in neighbors if b.get('ar_role') == 'CTRL'
                  and b.get('ar_mod') == bone.get('ar_mod')
                  and ((b.head_local if tip else b.tail_local) - joint).length < length*1e-4]
        other = linked[0] if len(linked) == 1 else None
        normal = axis.copy()
        span = length
        if other:
            tangent = (other.tail_local-other.head_local).normalized()
            if tangent.dot(axis) > -.5:
                normal = (axis + tangent).normalized()
                span = min(span, other.length)
        frame = other if other and not tip else bone
        x = frame.matrix_local.to_3x3().col[0].copy()
        x = (x - normal*x.dot(normal)).normalized()
        if x.length_squared < 1e-8:
            x = normal.orthogonal().normalized()
        z = x.cross(normal)
        # Sample end caps inward to avoid missing the mesh at an exposed tip.
        inset = .45 if not tip and bone.children else .16
        center = joint if other else joint + axis * length * (-inset if tip else inset)
        radii = _section(tree, center, x, z, span*1.6, True) if tree else None
        offset = Vector()
        if radii:
            for direction, radius in zip((x, z), radii):
                plus = tree.ray_cast(center, direction, radius*2)[3]
                minus = tree.ray_cast(center, -direction, radius*2)[3]
                if plus and minus:
                    offset += direction * max(-.35*radius, min(.35*radius, (plus-minus)/2))
        else:
            radius = span * (.36 if other else .28 if tip else .46)
            radii = (radius, radius)
        rx, rz = radii
        origin = joint + offset + normal * ((-.018 if tip else .018)*span)
        for u, v in ((-1,-1), (1,-1), (1,1), (-1,1)):
            point = origin + (x*(u*rx) + z*(v*rz))*margin
            corners.append(tuple((inverse @ point) / length))
    return corners


def _fit_trapezius(pb, tree, margin):
    vertices = _trapezius_corners(pb.bone, tree, margin)
    ob = pb.custom_shape
    # Never deform the shared library mesh or a second rig's copy.
    if not ob or not ob.get('ar_trapezius') or ob.users > 2 or ob.data.users > 1:
        me = bpy.data.meshes.new("Trapezius")
        me.from_pydata(vertices, _cube()[1], [])
        ob = bpy.data.objects.new(PREFIX + 'trapezius_' + pb.name, me)
        ob['ar_trapezius'] = True
        ob.hide_render = True
        collection().objects.link(ob)
        pb.custom_shape = ob
    else:
        for vert, co in zip(ob.data.vertices, vertices):
            vert.co = co
    ob.data.update()
    pb.use_custom_shape_bone_size = True
    pb.custom_shape_scale_xyz = (1, 1, 1)
    pb.custom_shape_translation = (0, 0, 0)
    pb.custom_shape_rotation_euler = (0, 0, 0)


def fit_controls(rig, meshes, controls, *, trapezius=False):
    """Measure undeformed mesh geometry in armature space, independent of the current pose."""
    from mathutils import Euler
    from mathutils.bvhtree import BVHTree
    from . import core
    verts, faces = [], []
    inverse = rig.matrix_world.inverted_safe()
    for ob in meshes:
        transform = inverse @ ob.matrix_world
        start = len(verts)
        verts.extend(transform @ v.co for v in ob.data.vertices)
        reverse = transform.to_3x3().determinant() < 0
        for poly in ob.data.polygons:
            face = tuple(start + j for j in poly.vertices)
            faces.append(face[::-1] if reverse else face)
    if not faces and not trapezius:
        raise core.RigError("Choose a Fit Mesh with faces")
    tree = BVHTree.FromPolygons(verts, faces) if faces else None
    factor = 1 + rig.aranrig.control_margin / 100
    controls = list(controls)
    boxes = set() if trapezius else fit_limb_boxes(rig, controls, verts)
    fitted = len(boxes)
    for pb in controls:
        if pb.name in boxes:
            continue
        kind = shape_id_of(pb.custom_shape)
        if trapezius or kind == 'trapezius':
            if core.role_of(rig, pb.bone) == 'CTRL' and not pb.custom_shape_transform:
                _fit_trapezius(pb, tree, factor)
                fitted += 1
            continue
        if kind not in {'ring', 'ring_base', 'cube', 'square', 'body_box'} or core.role_of(rig, pb.bone) != 'CTRL':
            continue
        host = pb.custom_shape_transform or pb
        rest = host.bone.matrix_local
        basis = rest.to_3x3() @ Euler(pb.custom_shape_rotation_euler, 'XYZ').to_matrix()
        x, y, z = basis.col
        unit = pb.bone.length if pb.use_custom_shape_bone_size else 1.
        if unit < 1e-7:
            continue
        scale = pb.custom_shape_scale_xyz.copy()
        # Library rings sit at y=.5. Uniform diameter scaling otherwise
        # pushes short spine rings past the next joint along the bone.
        if kind == 'ring':
            scale.y = pb.bone.length / unit
        origin = rest @ pb.custom_shape_translation
        box = kind in {'square', 'cube', 'body_box'}
        offsets = (.15, .5, .85) if kind == 'cube' else (0.,) if kind == 'ring_base' else (.5,)
        if kind == 'body_box':
            offsets = (-.35, 0., .35)
        finger = pb.bone.get('ar_sub') == 'finger'
        limit = pb.bone.length * (1.1 if finger else 5.)
        sections = []
        for t in offsets:
            center = origin + y * (scale.y * unit * t)
            radii = _section(tree, center, x, z, limit, box)
            if radii:
                sections.append(radii)
        if not sections:
            continue
        rx, rz = map(max, zip(*sections))
        scale.x = math.copysign(2 * rx * factor / unit, scale.x)
        scale.z = math.copysign(2 * rz * factor / unit, scale.z)
        if kind == 'body_box':
            scale.y = math.copysign(.6 * abs(scale.x), scale.y)
        pb.custom_shape_scale_xyz = scale
        fitted += 1
    return fitted


def make_own(pb):
    """Give the control its own shape object (a copy of what it shows now)."""
    cur = pb.custom_shape
    if is_user(cur):
        return cur
    src = cur if cur is not None and cur.type == 'MESH' else get('ring')
    ob = bpy.data.objects.new(USER_PREFIX + pb.name, src.data.copy())
    ob.data.name = ob.name
    ob.hide_render = True
    collection().objects.link(ob)
    if cur is None:
        pb.use_custom_shape_bone_size = True
    pb.custom_shape = ob
    return ob


def begin_edit(context, rig, pb):
    a = rig.aranrig
    ob = make_own(pb)
    backup = ob.data.copy()
    backup.use_fake_user = True
    if context.object is not None and context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    scene_coll = context.scene.collection
    if ob.name not in scene_coll.objects:
        scene_coll.objects.link(ob)
    ob.matrix_world = shape_matrix(rig, pb)
    ob.aranrig_shape_rig = rig
    ob.show_in_front = True
    ob.hide_set(False)
    for o in context.selected_objects:
        o.select_set(False)
    ob.select_set(True)
    context.view_layer.objects.active = ob
    bpy.ops.object.mode_set(mode='EDIT')
    a.shape_edit_bone = pb.name
    a.shape_edit_object = ob
    a.shape_edit_backup = backup.name
    return ob


def end_edit(context, rig, apply=True):
    from mathutils import Matrix
    a = rig.aranrig
    ob = a.shape_edit_object
    backup = bpy.data.meshes.get(a.shape_edit_backup)
    if ob is not None:
        if context.view_layer.objects.active == ob and ob.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if not apply and backup is not None:
            edited = ob.data
            ob.data = backup
            backup.use_fake_user = False
            backup.name = ob.name
            backup = None
            if edited.users == 0:
                bpy.data.meshes.remove(edited)
        for coll in list(ob.users_collection):
            if coll.name != COLLECTION:
                coll.objects.unlink(ob)
        if ob.name not in collection().objects:
            collection().objects.link(ob)
        ob.matrix_world = Matrix.Identity(4)
        ob.aranrig_shape_rig = None
    if backup is not None:
        backup.use_fake_user = False
        if backup.users == 0:
            bpy.data.meshes.remove(backup)
    name = a.shape_edit_bone
    a.shape_edit_bone = ""
    a.shape_edit_object = None
    a.shape_edit_backup = ""
    for o in context.selected_objects:
        o.select_set(False)
    rig.select_set(True)
    context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='POSE')
    bone = rig.data.bones.get(name)
    if bone is not None:
        rig.data.bones.active = bone


def mirror(rig, pbs, other_name):
    """Copy the shapes of these controls onto the same controls of the other
    side. other_name(name) gives the other side's bone name. Returns how many."""
    done = 0
    for pb in pbs:
        dst = rig.pose.bones.get(other_name(pb.name) or "")
        src = pb.custom_shape
        if dst is None or dst == pb or src is None:
            continue
        if shape_id_of(src) == 'trapezius':
            fit_controls(rig, fit_meshes(bpy.context, rig), [dst], trapezius=True)
            done += 1
            continue
        if is_user(src):
            me = src.data.copy()
            for v in me.vertices:
                v.co.x = -v.co.x
            me.update()
            ob = dst.custom_shape
            if is_user(ob) and ob != src:
                old = ob.data
                ob.data = me
                if old.users == 0:
                    bpy.data.meshes.remove(old)
            else:
                ob = bpy.data.objects.new(USER_PREFIX + dst.name, me)
                ob.hide_render = True
                collection().objects.link(ob)
            me.name = ob.name
            dst.custom_shape = ob
        else:
            dst.custom_shape = src
        dst.use_custom_shape_bone_size = pb.use_custom_shape_bone_size
        dst.custom_shape_scale_xyz = pb.custom_shape_scale_xyz
        t, r = pb.custom_shape_translation, pb.custom_shape_rotation_euler
        dst.custom_shape_translation = (-t[0], t[1], t[2])
        dst.custom_shape_rotation_euler = (r[0], -r[1], -r[2])
        if hasattr(pb, 'custom_shape_wire_width'):
            dst.custom_shape_wire_width = pb.custom_shape_wire_width
        done += 1
    return done
