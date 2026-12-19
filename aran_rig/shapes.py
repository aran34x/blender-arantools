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
