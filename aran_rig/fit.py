"""Aran parts built from an existing skeleton. Keep pose channels and skin
weights intact by fitting rest bones in place, always from the original bind."""

import json
from mathutils import Matrix, Vector

from . import core, props as P
from .modules import FINGERS


def _part(name):
    base = name.split('_ref')[0]
    if base.startswith(('root', 'spine')):
        return "Spine"
    if base.startswith(('neck', 'head')):
        return "Head"
    if base.startswith(('arm', 'forearm', 'shoulder', 'hand') + FINGERS):
        return "Arms"
    if base.startswith(('thigh', 'leg', 'foot', 'toes')):
        return "Legs"
    return base.split('_')[0].title()


def _segment(b, guides):
    """Prefer a segment containing both endpoints, including split twist bones.
    Offset controls and poles follow their named joint."""
    from .arp import split
    base, tag, side = split(b.name)
    candidates = guides.get((tag, side), ())
    if not candidates:
        return None
    base = base.removeprefix('c_').removeprefix('p_').removeprefix('stretch_')
    if base.startswith(('arms_pole', 'arm_fk_pole', 'arm_fk_pre_pole')):
        base = 'forearm'
    if base.startswith('foot_roll'):
        base = 'foot_heel'
    def score(g):
        axis = g.tail_local - g.head_local
        def distance(p):
            v = p - g.head_local
            t = max(0, min(1, v.dot(axis) / axis.length_squared))
            return (v - axis * t).length
        stem = g.name.split('_ref')[0]
        named = base == stem or base.startswith(stem + '_')
        error = distance(b.head_local) + distance(b.tail_local)
        return (error > 1e-5, not named, -len(stem) if named else 0, error)
    return min(candidates, key=score)


def _rest(b):
    return [list(b.head_local), list(b.tail_local), list(b.matrix_local.to_3x3().col[2])]


def import_parts(rig):
    """Also upgrade older conversions before the first Edit, without an add-on."""
    a = rig.aranrig
    if a.source != 'ARP' or any(m.type == 'fitted' for m in a.modules):
        return
    from .arp import split
    guides, parts = {}, {}
    bones = rig.data.bones
    for b in bones:
        if core.role_of(rig, b) == 'GUIDE' and b.length > 0:
            guides.setdefault(split(b.name)[1:], []).append(b)
            parts.setdefault(_part(b.name), {})[b.name] = [_rest(b), {}]
    for b in bones:
        if b.name in {'c_pos', 'c_traj'} or 'ar_mod' in b or core.role_of(rig, b) == 'GUIDE':
            continue
        g = _segment(b, guides)
        if g is not None:
            parts[_part(g.name)][g.name][1][b.name] = _rest(b)
    writable = rig.data.edit_bones if rig.mode == 'EDIT' else bones
    with P.busy():
        for label, data in parts.items():
            m = a.modules.add()
            m.uid = core.new_uid(a)
            m.type = 'fitted'
            m.name = m.built_name = label
            m.guides_store = '\n'.join(data)
            m.fit_data = json.dumps(data, separators=(',', ':'))
            for _, members in data.values():
                for name in members:
                    if name in writable:
                        writable[name]['ar_fit'] = m.uid


def merge_finger_guides(rig):
    """Upgrade separate digit parts without recapturing an edited bind pose."""
    a = rig.aranrig
    fitted = [m for m in a.modules if m.type == 'fitted']
    arm = next((m for m in fitted if any(n.startswith('hand_ref')
                for n in m.guides_store.splitlines())), None)
    fingers = next((m for m in fitted if m.guides_store and
                    all(n.startswith(FINGERS) for n in m.guides_store.splitlines())), None)
    if arm is None or fingers is None:
        return
    active = a.modules[a.active_module].uid if 0 <= a.active_module < len(a.modules) else ''
    old, new = fingers.uid, arm.uid
    data = json.loads(arm.fit_data)
    data.update(json.loads(fingers.fit_data))
    with P.busy():
        arm.fit_data = json.dumps(data, separators=(',', ':'))
        arm.guides_store = '\n'.join(data)
        arm.built_hash = ''
        for b in rig.data.edit_bones:
            if b.get('ar_fit') == old:
                b['ar_fit'] = new
        for m in a.modules:
            if m.parent_uid == old:
                m.parent_uid = new
            if m.fit_links:
                links = json.loads(m.fit_links)
                if links[0] == old:
                    links[0] = new
                    m.fit_links = json.dumps(links)
        a.modules.remove(core.module_index(a, old))
        a.active_module = max(0, core.module_index(a, new if active == old else active))
        core.sort_modules(a)


def import_hierarchy(rig):
    """Capture original external parents once, including on older conversions.
    Leave world-space IK targets, poles and stretch helpers in their own spaces."""
    a = rig.aranrig
    pending = [m for m in a.modules if m.type == 'fitted' and not m.fit_links]
    if not pending:
        return
    eb = rig.data.edit_bones
    owners = core.guide_owner_map(rig)
    with P.busy():
        for m in pending:
            guides = {}
            for name in m.guides_store.splitlines():
                b = eb.get(name)
                if b and (not b.parent or owners.get(b.parent.name) != m.uid):
                    guides[name] = [b.parent.name if b.parent else '', b.use_connect]
            slot = next((p for p, _ in guides.values() if p in owners), '')
            uid = owners.get(slot, '')
            if uid and uid in core.descendants(a, m.uid):
                continue
            links = {}
            for b in eb:
                if b.get('ar_fit') != m.uid or not b.parent:
                    continue
                if ((uid and b.parent.get('ar_fit') == uid) or
                        (not uid and b.name.startswith('c_root_master'))):
                    links[b.name] = [b.parent.name, b.use_connect]
            m.parent_uid, m.parent_slot = uid, slot
            m.fit_links = json.dumps([uid, slot, guides, links])
        core.sort_modules(a)


def apply_links(rig, m, guides_only=False):
    """Restore exact original links or move the part's entry bones with offset."""
    if not m.fit_links:
        return
    from .arp import side_of
    uid, slot, guides, links = json.loads(m.fit_links)
    original = (uid, slot) == (m.parent_uid, m.parent_slot)
    inst = core.instance(rig, m)
    eb = rig.data.edit_bones
    for is_guide, rows in ((True, guides), (False, links)):
        if guides_only and not is_guide:
            continue
        for name, (old, connected) in rows.items():
            b = eb.get(name)
            if b is None:
                continue
            if original:
                target = old
            elif is_guide:
                target = inst.parent_guide(side_of(name))
            else:
                target = inst.parent_bone(side_of(name))
            parent = eb.get(target) if target else None
            if target and parent is None:
                continue
            if b.parent != parent:
                b.use_connect = False
                b.parent = parent
                if original and connected and parent and (parent.tail - b.head).length < 1e-6:
                    b.use_connect = True


def initialize_hashes(rig):
    """The first Edit provides Blender's roll values for the captured rest pose.
    A guide already moved before the timer ran must still trigger a build."""
    for m in rig.aranrig.modules:
        if m.type != 'fitted' or m.built_hash or m.error:
            continue
        for name, (rest, _) in json.loads(m.fit_data).items():
            b = rig.data.edit_bones.get(name)
            if (b is None or (b.head - Vector(rest[0])).length > 1e-6
                    or (b.tail - Vector(rest[1])).length > 1e-6
                    or (b.z_axis - Vector(rest[2])).length > 1e-4):
                break
        else:
            m.built_hash = core.fingerprint(rig, m, core.instance(rig, m))


def _basis(axis, z):
    y = axis.normalized()
    x = y.cross(z).normalized()
    return Matrix((x, y, x.cross(y))).transposed()


def rebuild(builder, module):
    """Fit axial bones to the segment. Carry offset handles with the local
    frame, preserving their perpendicular distance and original roll."""
    data = json.loads(module.fit_data)
    changes = {}
    for name, (rest, members) in data.items():
        guide = builder.guide(name)
        start, end, z = map(Vector, rest)
        axis = end - start
        direction = guide.tail - guide.head
        if direction.length < 1e-6:
            raise core.RigError(f"Guide '{name}' is too short")
        # EditBone axes can differ slightly from the saved rest matrix.
        rotation = (Matrix.Identity(3) if (direction - axis).length < 1e-6
                    and (guide.z_axis - z).length < 1e-4 else
                    _basis(direction, guide.z_axis) @ _basis(axis, z).transposed())
        def point(p):
            offset = p - start
            t = max(0, min(1, offset.dot(axis) / axis.length_squared))
            return guide.head + t * direction + rotation @ (offset - t * axis)
        for bone_name, record in members.items():
            bone = builder.eb.get(bone_name)
            if bone is None:
                continue
            h, t, normal = map(Vector, record)
            head, tail = point(h), point(t)
            if ((head - bone.head).length < 1e-6 and (tail - bone.tail).length < 1e-6
                    and (rotation @ normal - bone.z_axis).length < 1e-4):
                continue
            changes[bone_name] = (head, tail, rotation @ normal, bone.length)
    ratios = {}
    # Each side has its own bind. Mirroring Python writes here would overwrite
    # the opposite side's offsets and roll on asymmetric characters.
    mirror = builder.arm.use_mirror_x
    builder.arm.use_mirror_x = False
    try:
        for name, (head, tail, normal, old_length) in changes.items():
            b = builder.eb[name]
            b.head, b.tail = head, tail
            b.align_roll(normal)
            if old_length > 1e-6:
                ratios[name] = b.length / old_length
    finally:
        builder.arm.use_mirror_x = mirror
    builder.info[module.uid] = ratios


def update_stretches(builder, module):
    for name, ratio in builder.info[module.uid].items():
        for c in builder.rig.pose.bones[name].constraints:
            if c.type == 'STRETCH_TO' and c.rest_length and 'pole_line' not in name:
                c.rest_length *= ratio
