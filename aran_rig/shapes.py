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


def shape_matrix(rig, pb):
    """World matrix a control's shape is drawn with."""
    from mathutils import Euler, Matrix
    host = pb.custom_shape_transform or pb
    s = list(pb.custom_shape_scale_xyz)
    if pb.use_custom_shape_bone_size:
        s = [v * pb.bone.length for v in s]
    sm = Matrix.Diagonal((s[0], s[1], s[2], 1.0))
    rm = Euler(pb.custom_shape_rotation_euler, 'XYZ').to_matrix().to_4x4()
    tm = Matrix.Translation(pb.custom_shape_translation)
    return rig.matrix_world @ host.matrix @ tm @ rm @ sm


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
