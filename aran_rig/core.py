"""Aran Rig: the build engine.

    blueprint (props) + guides  --rebuild()-->  controls, mechanism, deform bones

rebuild() regenerates only the modules whose fingerprint (guides + options)
changed, plus the modules attached to them. Bone names never change between
builds, so animation, weights and drivers keep working; whatever lives on a
rebuilt bone (pose, custom property values, control shape, constraints the
artist added) is captured before and put back after.

Bones made by the system carry these custom properties on the Bone:
    ar_mod   uid of their module          ar_role  CTRL | MCH | DEF
    ar_sub   main | tweak | finger        ar_sfx   _l | _r | '' (centre)
Guides are listed by name in their module (module.guides in guide_names()).
Constraints made by the system are named "AR ...": anything else on a
generated bone is the artist's and is kept.
"""

import hashlib
import json
import re
from math import radians
import traceback

import bpy
from mathutils import Matrix, Vector

from . import props as P
from . import shapes

VERSION = 1
GUIDES_COLL = "AR Guides"
MCH_COLL = "AR Mechanism"
DEF_COLL = "AR Deform"
GROUP_PREFIX = "AR:"
CON_PREFIX = "AR "
ROOT_ATTACH = "c_traj"

DEFAULT_GROUPS = ("Body", "Tweaks", "Fingers", "Custom")


class RigError(Exception):
    pass


# ── small helpers ──────────────────────────────────────────────────────────

def is_rig(ob):
    return (ob is not None and ob.type == 'ARMATURE'
            and getattr(ob, "aranrig", None) is not None and ob.aranrig.is_rig)


def rig_of(context):
    ob = getattr(context, "active_object", None)
    if is_rig(ob):
        return ob
    # A control shape being edited (shapes.begin_edit): the panel stays on its rig.
    owner = getattr(ob, "aranrig_shape_rig", None) if ob is not None else None
    return owner if is_rig(owner) else None


def role_of(rig, bone):
    """CTRL | MCH | DEF | GUIDE | '' for a bone. Generated bones carry a tag;
    on a rig converted from Auto-Rig Pro the name decides (arp.role_of)."""
    role = bone.get("ar_role", "")
    if role:
        return role
    if rig.aranrig.source == 'ARP':
        from . import arp
        return arp.role_of(rig, bone)
    return ''


def skin_bones(rig):
    """Keep weight generation and the Skin viewport on the same skeleton."""
    guides = guide_owner_map(rig)
    return [b for b in rig.data.bones if b.use_deform and b.name not in guides
            and role_of(rig, b) != 'GUIDE']


def other_side(rig, name):
    """Name of the same bone on the other side, or ''."""
    if rig.aranrig.source == 'ARP' and name.endswith(('.l', '.r')):
        from . import arp
        return arp.flip_name(name)
    return flip_name(name)


def module_by_uid(a, uid):
    for m in a.modules:
        if m.uid == uid:
            return m
    return None


def module_index(a, uid):
    for i, m in enumerate(a.modules):
        if m.uid == uid:
            return i
    return -1


def new_uid(a):
    used = {m.uid for m in a.modules}
    rig = a.id_data
    bones = rig.data.edit_bones if rig.mode == 'EDIT' else rig.data.bones
    used.update(b.get('ar_mod') for b in bones)
    a.uid_counter += 1
    while f"m{a.uid_counter}" in used:
        a.uid_counter += 1
    return f"m{a.uid_counter}"


def instance(rig, m):
    from . import modules
    cls = modules.TYPES.get(m.type)
    return cls(rig, m) if cls else None


# Side suffixes of new rigs: Unreal style, nothing for the centre.
SFX_C, SFX_L, SFX_R = '', '_l', '_r'


def sfx_list(side):
    return {'C': [SFX_C], 'L': [SFX_L], 'R': [SFX_R], 'LR': [SFX_L, SFX_R]}[side]


def split_sfx(name):
    """(name without side, side suffix) of a bone or guide name."""
    for s in (SFX_L, SFX_R):
        if name.endswith(s):
            return name[:-len(s)], s
    return name, SFX_C


def flip_name(name):
    """The same bone on the other side, or '' for a centre bone."""
    body, s = split_sfx(name)
    if s == SFX_C:
        return ''
    return body + (SFX_R if s == SFX_L else SFX_L)


def depths(a):
    by = {m.uid: m for m in a.modules}
    out = {}
    for m in a.modules:
        d, cur, seen = 0, m, set()
        while cur.parent_uid in by and cur.uid not in seen:
            seen.add(cur.uid)
            cur = by[cur.parent_uid]
            d += 1
        out[m.uid] = d
    return out


def children_of(a, uid):
    return [m for m in a.modules if m.parent_uid == uid]


def descendants(a, uid):
    out, todo = [], [uid]
    while todo:
        u = todo.pop()
        for c in children_of(a, u):
            if c.uid not in out:
                out.append(c.uid)
                todo.append(c.uid)
    return out


def sort_modules(a):
    """Put the list in tree order: every part right under its parent."""
    active = a.modules[a.active_module].uid if 0 <= a.active_module < len(a.modules) else ''
    order = []

    def walk(uid):
        for m in a.modules:
            if m.parent_uid == uid and m.uid not in order:
                order.append(m.uid)
                walk(m.uid)

    uids = {m.uid for m in a.modules}
    for m in a.modules:                       # roots (no parent, or a lost one)
        if (not m.parent_uid or m.parent_uid not in uids) and m.uid not in order:
            order.append(m.uid)
            walk(m.uid)
    for m in a.modules:
        if m.uid not in order:
            order.append(m.uid)
    with P.busy():
        for want, uid in enumerate(order):
            cur = module_index(a, uid)
            if cur != want:
                a.modules.move(cur, want)
        if active:
            a.active_module = max(0, module_index(a, active))


def clean_name(text):
    out = "".join(ch if (ch.isalnum() or ch == '_') else '_' for ch in text.strip())
    return out.strip('_') or "bone"


def unique_module_name(a, base, skip=None):
    names = {m.name for m in a.modules if m != skip}
    if base not in names:
        return base
    i = 2
    while f"{base}_{i}" in names:
        i += 1
    return f"{base}_{i}"


def set_mode(rig, mode):
    """Make rig active and switch its mode (OBJECT / EDIT / POSE)."""
    vl = bpy.context.view_layer
    if vl.objects.active is not rig:
        cur = vl.objects.active
        if cur is not None and cur.mode != 'OBJECT':
            try:
                bpy.ops.object.mode_set(mode='OBJECT')
            except RuntimeError:
                pass
        vl.objects.active = rig
    try:
        rig.select_set(True)
    except RuntimeError:
        pass
    if rig.mode != mode:
        bpy.ops.object.mode_set(mode=mode)


def _select_bone(b, state):
    try:
        b.select = state
    except AttributeError:
        pass
    for attr in ("select_head", "select_tail"):
        if hasattr(b, attr):
            try:
                setattr(b, attr, state)
            except AttributeError:
                pass


# ── guides ─────────────────────────────────────────────────────────────────

class GuideCtx:
    """What a module needs to lay out its guides (Edit Mode)."""

    def __init__(self, rig, origin=None, direction=None):
        self.rig = rig
        self.eb = rig.data.edit_bones
        self.size = rig.aranrig.size
        self.origin = origin
        self.direction = direction

    def get(self, name):
        return self.eb.get(name)

    def chain_points(self, names):
        """Joint positions of an existing guide chain, or None."""
        bones = [self.eb.get(n) for n in names]
        bones = [b for b in bones if b is not None]
        if not bones:
            return None
        return [b.head.copy() for b in bones] + [bones[-1].tail.copy()]


def resample(points, count):
    """count+1 points spread evenly along the polyline."""
    if len(points) == count + 1:
        return [p.copy() for p in points]
    lens = [(points[i + 1] - points[i]).length for i in range(len(points) - 1)]
    total = sum(lens) or 1e-9
    out = []
    for k in range(count + 1):
        d = total * k / count
        i = 0
        while i < len(lens) - 1 and d > lens[i]:
            d -= lens[i]
            i += 1
        t = d / lens[i] if lens[i] > 1e-12 else 0.0
        out.append(points[i].lerp(points[i + 1], min(max(t, 0.0), 1.0)))
    return out


def _guides_collection(arm):
    coll = arm.collections.get(GUIDES_COLL)
    if coll is None:
        coll = arm.collections.new(GUIDES_COLL)
    return coll


def side_color(a, sfx):
    return tuple({SFX_L: a.color_l, SFX_R: a.color_r}.get(sfx, a.color_c))


def _paint(bone, rgb):
    try:
        bone.color.palette = 'CUSTOM'
        bone.color.custom.normal = rgb
        bone.color.custom.select = tuple(min(1.0, c * 0.4 + 0.6) for c in rgb)
        bone.color.custom.active = (1.0, 1.0, 1.0)
    except (AttributeError, TypeError):
        pass


_CHAIN_GUIDES = {'spine', 'neck_head', 'tail', 'fk_chain', 'ik_chain'}
_CONNECTED_GUIDES = _CHAIN_GUIDES | {'arm', 'leg'}


def sync_guides(rig, m, origin=None, direction=None, reposition=False):
    """Make the module's guides match its options (Edit Mode). Existing
    guides are left where they are; missing ones are made, extra ones
    removed. reposition=True moves every guide to where the module asks
    (used when a chain's bone count changes)."""
    if m.type == 'fitted':
        return  # Existing guides retain their original parenting and connectivity.
    inst = instance(rig, m)
    if inst is None:
        return
    a = rig.aranrig
    eb = rig.data.edit_bones
    G = GuideCtx(rig, origin, direction)
    specs = inst.guide_specs(G)
    old = inst.stored_guides()
    wanted = [s['name'] for s in specs]
    for name in old:
        if name not in wanted:
            b = eb.get(name)
            if b is not None:
                eb.remove(b)
    coll = _guides_collection(rig.data)
    for s in specs:
        b = eb.get(s['name'])
        fresh = b is None
        if fresh:
            b = eb.new(s['name'])
            b.use_deform = False
        if fresh or reposition or s.get('force'):
            b.head = s['head']
            b.tail = s['tail']
            b.roll = s.get('roll', 0.0)
        if fresh:
            for c in list(b.collections):
                c.unassign(b)
            coll.assign(b)
            sfx = split_sfx(s['name'])[1]
            _paint(b, side_color(a, sfx))
    _link_guides(rig, m, inst, specs)
    with P.busy():
        m.guides_store = "\n".join(wanted)
        if m.type == 'arm':
            # Edit-mode undo can restore guides separately from object properties.
            settings = {k: getattr(m, k) for k in (*inst.options, 'name', 'group',
                                                   'export', 'enabled', 'shape_scale')}
            eb[wanted[0]]['ar_arm_settings'] = json.dumps(settings)
        # Keep the neck at the top when the spine is resampled in Edit Mode.
        if m.type == 'spine' and old and wanted and old[-1] != wanted[-1]:
            for child in a.modules:
                if child.type == 'neck_head' and child.parent_uid == m.uid and child.parent_slot == old[-1]:
                    child.parent_slot = wanted[-1]
                    sync_guides(rig, child)


def _link_guides(rig, m, inst, specs, repair_only=False):
    a, eb = rig.aranrig, rig.data.edit_bones
    repaired = 0
    if m.type == 'neck_head':
        _align_neck_slot(rig, m)
    for s in specs:                       # parents once every guide exists
        b = eb.get(s['name'])
        par = eb.get(s['parent']) if s.get('parent') else None
        if not s.get('parent') and m.parent_slot:
            side = split_sfx(s['name'])[1] if m.side == 'LR' else ''
            par = eb.get(inst.parent_guide(side))
        if b is None:
            continue
        # A neck continues the spine. Other branches (e.g. a trunk or tail)
        # can start away from the attachment bone and keep that offset.
        torso_joint = m.type in {'spine', 'neck_head'} and bool(s.get('parent'))
        if m.type == 'neck_head' and not s.get('parent'):
            parent_part = module_by_uid(a, m.parent_uid)
            torso_joint = parent_part is not None and parent_part.type == 'spine'
        direct = s.get('connect') or torso_joint
        chain = m.type in _CHAIN_GUIDES and s.get('parent')
        if repair_only and (par is None or not (direct or chain)):
            continue
        if b.parent != par:
            b.use_connect = False
            b.parent = par
        if par is None or b.use_connect:
            continue
        if direct:
            # Keep the placed joint (e.g. elbow) and the distal endpoint (wrist).
            # If they coincide, translate the child to avoid losing a zero-length bone.
            if (par.tail - b.tail).length < 1e-6:
                b.tail = par.tail + (b.tail - b.head)
            b.head = par.tail
            b.use_connect = True
        elif chain:
            # Repair old loose guides without moving the base or tip. Split
            # each gap between the two endpoints before Blender welds them.
            joint = par.tail.lerp(b.head, 0.5)
            if (joint - par.head).length > 1e-6 and (joint - b.tail).length > 1e-6:
                par.tail = joint
            elif (par.tail - b.tail).length < 1e-6:
                par.tail = b.head
            b.use_connect = True
        repaired += int(b.use_connect)
    return repaired


def _align_neck_slot(rig, m):
    """Older rigs can still reference the former top after adding spine bones."""
    parent = module_by_uid(rig.aranrig, m.parent_uid)
    if not parent or parent.type != 'spine' or not m.parent_slot.startswith('spine_'):
        return False
    tip = instance(rig, parent).child_slot(SFX_C)
    if not tip or tip == m.parent_slot:
        return False
    with P.busy():
        m.parent_slot = tip
    return True


def _fitted_joints(rig, m):
    """Converted guides have no generated specs. Trust known anatomical pairs only."""
    from .modules import FINGERS
    pairs = {('shoulder', 'arm'), ('arm', 'forearm'), ('forearm', 'hand'),
             ('thigh', 'leg'), ('leg', 'foot'), ('foot', 'toes_01')}
    for finger in FINGERS:
        pairs.update((finger + str(i), finger + str(i + 1)) for i in (1, 2))
    for name in m.guides_store.splitlines():
        b = rig.data.edit_bones.get(name)
        if not b or not b.parent or '_ref' not in b.parent.name:
            continue
        parent = b.parent.name.split('_ref')[0]
        child = name.split('_ref')[0]
        if ((parent, child) in pairs
                or (parent == 'root' or parent.startswith('spine_')) and child.startswith('spine_')
                or parent.startswith('spine_') and child == 'neck'
                or parent.startswith('neck') and (child.startswith('neck_') or child == 'head')):
            yield dict(name=name, parent=b.parent.name, connect=True)


def reconnect_guides(rig):
    """Repair only existing joints, without resampling or creating guides."""
    count = 0
    with P.busy():
        for m in rig.aranrig.modules:
            if m.type == 'fitted':
                count += _link_guides(rig, m, None, _fitted_joints(rig, m), repair_only=True)
            elif m.type in _CONNECTED_GUIDES:
                inst = instance(rig, m)
                specs = inst.guide_specs(GuideCtx(rig, None, None))
                count += _link_guides(rig, m, inst, specs, repair_only=True)
    return count


def recover_arm_part(rig):
    """Reattach a missing native arm entry only when its actual guides survived."""
    from . import modules
    a = rig.aranrig
    if any(m.type == 'arm' and not m.tag for m in a.modules):
        return False
    bones = rig.data.edit_bones if rig.mode == 'EDIT' else rig.data.bones
    sides = [s for s in (SFX_L, SFX_R) if 'shoulder_ref' + s in bones]
    if not sides:
        return False
    owners = guide_owner_map(rig)
    for side in sides:
        for base in ('shoulder', 'arm', 'forearm', 'hand'):
            name = base + '_ref' + side
            if name in owners or name not in bones or GUIDES_COLL not in bones[name].collections:
                return False
    side = sides[0]
    shoulder = bones['shoulder_ref' + side]
    slot = shoulder.parent.name if shoulder.parent else ''
    root = next((m.uid for m in a.modules if m.type == 'root'), '')
    generated = bones.get('arm_stretch' + side)
    uid = generated.get('ar_mod') if generated else None
    saved = json.loads(shoulder.get('ar_arm_settings', '{}'))
    active = a.modules[a.active_module].uid if 0 <= a.active_module < len(a.modules) else ''
    with P.busy():
        m = a.modules.add()
        m.uid = uid if uid and not module_by_uid(a, uid) else new_uid(a)
        m.type = 'arm'
        m.side = 'LR' if len(sides) == 2 else side[-1].upper()
        m.parent_uid = owners.get(slot, root)
        m.parent_slot = slot if slot in owners else ''
        m.name = unique_module_name(a, saved.get('name', 'Arm'), skip=m)
        m.built_name = m.name
        for key in ('ik_default', 'group', 'export', 'enabled', 'shape_scale', 'twist'):
            if key in saved:
                setattr(m, key, saved[key])
        if generated and 'twist' not in saved:
            m.twist = sum(b.name.startswith('arm_twist_') and b.name.endswith(side)
                          and b.get('ar_mod') == uid for b in bones)
        m.fingers = sum(any(f + '1_ref' + s in bones for s in sides) for f in modules.FINGERS)
        for section, prop, _ in modules.FEATHER_ROWS:
            setattr(m, prop, sum(b.name.startswith('feather_' + section + '_')
                                  and b.name.endswith('_ref' + side) for b in bones))
        if rig.mode == 'EDIT':
            sync_guides(rig, m)
        else:
            specs = instance(rig, m).guide_specs(GuideCtx(rig))
            m.guides_store = "\n".join(s['name'] for s in specs if s['name'] in bones)
        sort_modules(a)
        if active:
            a.active_module = module_index(a, active)
        _LAST.pop(rig.name, None)
    return True


def recover_head_chains(rig):
    """Recover mirrored guide chains left without a Parts entry by older edits."""
    from . import ops
    a = rig.aranrig
    bones = rig.data.edit_bones if rig.mode == 'EDIT' else rig.data.bones
    owners = guide_owner_map(rig)
    roots = [b.name for b in bones if b.name.endswith('_01_ref_l') and b.name not in owners]
    for name in roots:
        first = bones[name]
        if not first.parent or not first.parent.name.startswith('head_ref'):
            continue
        slot = first.parent.name
        if slot not in owners:
            continue
        base = name.removesuffix('_01_ref_l')
        if not base or clean_name(base) != base:
            continue
        branches = []
        for side in (SFX_L, SFX_R):
            branch = []
            parent = slot
            while True:
                n = f"{base}_{len(branch)+1:02d}_ref{side}"
                b = bones.get(n)
                if (not b or n in owners or not b.parent or b.parent.name != parent
                        or GUIDES_COLL not in b.collections or b.get('ar_mod')):
                    break
                branch.append(n)
                parent = n
            branches.append(branch)
        count = len(branches[0])
        if not count or len(branches[1]) != count or any(m.name == base for m in a.modules):
            continue
        # Never absorb a partial branch or replace an existing rig's controls.
        if any(f"{base}_{count+1:02d}_ref{s}" in bones for s in (SFX_L, SFX_R)):
            continue
        if any(f"{base}_{i:02d}{s}" in bones or f"c_{base}_{i:02d}{s}" in bones
               for s in (SFX_L, SFX_R) for i in range(1, count+1)):
            continue
        active = a.modules[a.active_module].uid if 0 <= a.active_module < len(a.modules) else ''
        with P.busy():
            m = ops.add_module(rig, 'fk_chain', name=base, side='LR', count=count,
                               parent_uid=owners[slot], parent_slot=slot)
            m.guides_store = "\n".join(branches[0] + branches[1])
            if re.fullmatch(r'chain(?:_\d+)?', base, re.I) and count == 2:
                label = unique_module_name(a, "Ears")
                if not any(n in bones for n in instance(rig, m).all_names(label)):
                    m.name = label
                    on_module_renamed(rig, m)
            if active:
                a.active_module = module_index(a, active)


def read_guide_parents(rig):
    """Import Blender's native parenting before guide sync can undo it."""
    a = rig.aranrig
    bones = rig.data.edit_bones if rig.mode == 'EDIT' else rig.data.bones
    owners = guide_owner_map(rig)
    root = next((m.uid for m in a.modules if m.type == 'root'), '')
    changed = False
    with P.busy():
        for m in a.modules:
            if m.type in {'root', 'fitted'}:
                continue
            inst = instance(rig, m)
            if not inst:
                continue
            # Each generated part starts with its attachment guide per side.
            # Ignore internal links, even if an artist temporarily separates a joint.
            names = inst.stored_guides()
            edits = []
            for side in inst.sides():
                name = next((n for n in names if split_sfx(n)[1] == side), None)
                b = bones.get(name) if name else None
                if b is None:
                    continue
                expected = inst.parent_guide(side if m.side == 'LR' else '') if m.parent_slot else ''
                slot = b.parent.name if b.parent else ''
                if slot == expected or (not slot and expected not in bones):
                    continue
                uid = owners.get(slot) if slot else root
                if uid and uid != m.uid:
                    edits.append((uid, slot))
            if not edits:
                if m.type == 'neck_head' and _align_neck_slot(rig, m):
                    if rig.mode == 'EDIT':
                        sync_guides(rig, m)
                    changed = True
                continue
            uid, slot = edits[0]
            if uid in descendants(a, m.uid) or any(other != uid for other, _ in edits):
                m.parent_error = "Choose one parent outside this branch"
                continue
            m.parent_uid, m.parent_slot = uid, slot
            m.parent_error = ""
            if m.type == 'neck_head' and _align_neck_slot(rig, m) and rig.mode == 'EDIT':
                sync_guides(rig, m)
            if m.side == 'LR' and rig.mode == 'EDIT':
                # Both ears share a part. Resolve the matching parent on each side.
                for side in inst.sides():
                    name = next((n for n in names if split_sfx(n)[1] == side), None)
                    b = bones.get(name) if name else None
                    target = bones.get(inst.parent_guide(side)) if slot else None
                    if b and b.parent != target:
                        b.use_connect = False
                        b.parent = target
            changed = True
        if changed:
            sort_modules(a)
    return changed


def guide_owner_map(rig):
    """guide bone name -> module uid."""
    out = {}
    for m in rig.aranrig.modules:
        for n in m.guides_store.split("\n"):
            if n:
                out[n] = m.uid
    return out


def module_of_bone(rig, name):
    """uid of the module a bone (guide or generated) belongs to, or ''."""
    uid = guide_owner_map(rig).get(name)
    if uid:
        return uid
    b = rig.data.bones.get(name)
    if b is not None:
        return b.get("ar_mod", b.get("ar_fit", ""))
    return ""


# ── fingerprints ───────────────────────────────────────────────────────────

def _r(v):
    return [round(float(x), 5) for x in v]


def fingerprint(rig, m, inst):
    eb = rig.data.edit_bones
    data = [VERSION, inst.version, m.type, m.name, m.tag, m.side, m.enabled,
            m.parent_uid, m.parent_slot, round(rig.aranrig.size, 5)]
    data += [repr(getattr(m, o)) for o in inst.options]
    data.append(round(m.shape_scale, 4))
    for sfx in sfx_list(m.side):
        data.append(inst.parent_bone(sfx))
    for n in inst.stored_guides():
        b = eb.get(n)
        if b is None:
            data.append([n, None])
        else:
            data.append([n, _r(b.head), _r(b.tail), round(b.roll, 5)])
    return hashlib.md5(json.dumps(data, sort_keys=True).encode()).hexdigest()


def changed_modules(rig):
    """uids of the modules that a rebuild would regenerate (Edit Mode)."""
    a = rig.aranrig
    dirty = []
    for m in a.modules:
        inst = instance(rig, m)
        if inst is None:
            continue
        if fingerprint(rig, m, inst) != m.built_hash:
            dirty.append(m.uid)
    for uid in list(dirty):
        for d in descendants(a, uid):
            if d not in dirty:
                dirty.append(d)
    return dirty


# ── capture / restore what lives on generated bones ────────────────────────

_CON_SKIP = {'rna_type', 'type', 'name', 'is_valid', 'error_location', 'error_rotation',
             'active', 'is_override_data', 'targets'}
_PB_SKIP = {'_RNA_UI'}


def _dump_constraint(c):
    d = {'type': c.type, 'name': c.name, 'props': {}}
    for p in c.bl_rna.properties:
        k = p.identifier
        if k in _CON_SKIP or p.is_readonly:
            continue
        try:
            v = getattr(c, k)
        except AttributeError:
            continue
        if p.type in {'FLOAT', 'INT', 'BOOLEAN'} and getattr(p, 'is_array', False):
            v = tuple(v)
        elif p.type == 'COLLECTION':
            continue
        d['props'][k] = v
    return d


def _load_constraint(pb, d):
    try:
        c = pb.constraints.new(d['type'])
    except (TypeError, RuntimeError):
        return
    c.name = d['name']
    for k, v in d['props'].items():
        try:
            setattr(c, k, v)
        except (AttributeError, TypeError, ValueError):
            pass


def capture_state(rig, names):
    out = {}
    for name in names:
        pb = rig.pose.bones.get(name)
        if pb is None or pb.bone.get('ar_sub') == 'curl':
            continue
        s = {
            'loc': tuple(pb.location), 'quat': tuple(pb.rotation_quaternion),
            'euler': tuple(pb.rotation_euler), 'aa': tuple(pb.rotation_axis_angle),
            'scale': tuple(pb.scale), 'mode': pb.rotation_mode,
            'locks': (tuple(pb.lock_location), tuple(pb.lock_rotation),
                      pb.lock_rotation_w, tuple(pb.lock_scale)),
            'props': {}, 'cons': [],
            'shape': (pb.custom_shape, tuple(pb.custom_shape_scale_xyz),
                      tuple(pb.custom_shape_translation),
                      tuple(pb.custom_shape_rotation_euler),
                      pb.use_custom_shape_bone_size),
            'wire': getattr(pb, 'custom_shape_wire_width', None),
        }
        for k in pb.keys():
            if k in _PB_SKIP:
                continue
            try:
                v = pb[k]
                s['props'][k] = v.to_list() if hasattr(v, 'to_list') else v
            except Exception:
                pass
        for c in pb.constraints:
            if not c.name.startswith(CON_PREFIX):
                s['cons'].append(_dump_constraint(c))
        out[name] = s
    return out


def restore_state(rig, state):
    for name, s in state.items():
        pb = rig.pose.bones.get(name)
        if pb is None:
            continue
        pb.rotation_mode = s['mode']
        pb.location = s['loc']
        pb.rotation_quaternion = s['quat']
        pb.rotation_euler = s['euler']
        pb.rotation_axis_angle = s['aa']
        pb.scale = s['scale']
        pb.lock_location, pb.lock_rotation, pb.lock_rotation_w, pb.lock_scale = s['locks']
        for k, v in s['props'].items():
            if k in pb.keys():
                try:
                    pb[k] = v
                except Exception:
                    pass
        shape, sc, tr, ro, bs = s['shape']
        if shape is not None:
            pb.custom_shape = shape
            pb.custom_shape_scale_xyz = sc
            pb.custom_shape_translation = tr
            pb.custom_shape_rotation_euler = ro
            pb.use_custom_shape_bone_size = bs
            if s['wire'] is not None:
                pb.custom_shape_wire_width = s['wire']
        have = {c.name for c in pb.constraints}
        for d in s['cons']:
            if d['name'] not in have:
                _load_constraint(pb, d)


# ── builder ────────────────────────────────────────────────────────────────

class Builder:
    """Handed to the modules while they build. Edit phase: new(). Pose
    phase: the constraint helpers."""

    def __init__(self, rig):
        self.rig = rig
        self.arm = rig.data
        self.a = rig.aranrig
        self.size = self.a.size
        self.records = {}            # bone name -> record
        self.by_module = {}          # uid -> [bone names]
        self.cur = None              # (module props, sfx)
        self.info = {}               # (uid, sfx) -> whatever build_bones wants to keep

    # edit phase
    @property
    def eb(self):
        return self.arm.edit_bones

    def guide(self, name):
        b = self.eb.get(name)
        if b is None:
            raise RigError(f"Guide '{name}' is missing")
        return b

    def exists(self, name):
        return self.eb.get(name) is not None

    def new(self, name, src=None, head=None, tail=None, roll=0.0, parent=None,
            connect=False, role='MCH', sub='main', shape=None, scale=1.0,
            deform=False, length=None, rot='QUATERNION', lock=None, offset=None):
        if self.eb.get(name) is not None:
            raise RigError(f"A bone named '{name}' already exists")
        b = self.eb.new(name)
        if src is not None:
            b.head = src.head
            b.tail = src.tail
            b.roll = src.roll
        else:
            b.head = head
            b.tail = tail
            b.roll = roll
        if length is not None:
            d = (b.tail - b.head)
            if d.length > 1e-9:
                b.tail = b.head + d.normalized() * length
        if (b.tail - b.head).length < 1e-6:
            b.tail = b.head + Vector((0.0, 0.0, max(self.size * 0.01, 1e-4)))
        if parent:
            pb = self.eb.get(parent)
            if pb is not None:
                b.parent = pb
                b.use_connect = bool(connect) and (pb.tail - b.head).length < 1e-5
        b.use_deform = bool(deform)
        m, sfx = self.cur
        if not isinstance(scale, (tuple, list)):
            scale = (scale, scale, scale)
        self.records[name] = dict(role=role, sub=sub, shape=shape,
                                  scale=tuple(v * m.shape_scale for v in scale),
                                  uid=m.uid, sfx=sfx,
                                  rot=rot, lock=lock, offset=offset)
        self.by_module.setdefault(m.uid, []).append(name)
        return b

    def deform_parent(self, name):
        """name if it is (or will be) a deforming bone, else None: deform
        bones only ever hang from deform bones, so the exported skeleton is
        clean."""
        if not name:
            return None
        b = self.eb.get(name)
        while b is not None:              # nearest deforming bone up the chain
            if b.use_deform:
                return b.name
            b = b.parent
        return None

    # pose phase
    def pb(self, name):
        return self.rig.pose.bones[name]

    def con(self, owner, ctype, label):
        c = self.pb(owner).constraints.new(ctype)
        c.name = CON_PREFIX + label
        return c

    def copy_tf(self, owner, target, label="Copy"):
        c = self.con(owner, 'COPY_TRANSFORMS', label)
        c.target = self.rig
        c.subtarget = target
        c.target_space = 'POSE'
        c.owner_space = 'POSE'
        return c

    def copy_rot(self, owner, target, label="Rotation"):
        c = self.con(owner, 'COPY_ROTATION', label)
        c.target = self.rig
        c.subtarget = target
        c.target_space = 'POSE'
        c.owner_space = 'POSE'
        return c

    def prop(self, bone, key, default, lo=0.0, hi=1.0, tip=""):
        pb = self.pb(bone)
        pb[key] = default
        try:
            ui = pb.id_properties_ui(key)
            ui.update(min=lo, max=hi, soft_min=lo, soft_max=hi, description=tip)
        except (TypeError, AttributeError):
            pass
        try:
            pb.property_overridable_library_set(f'["{key}"]', True)
        except (TypeError, AttributeError, RuntimeError):
            pass

    def drive(self, constraint, bone, key, expression="v"):
        """constraint.influence = expression of v = bone[key]."""
        fc = constraint.driver_add("influence")
        d = fc.driver
        d.type = 'SCRIPTED'
        while d.variables:
            d.variables.remove(d.variables[0])
        v = d.variables.new()
        v.name = "v"
        v.type = 'SINGLE_PROP'
        v.targets[0].id = self.rig
        v.targets[0].data_path = f'pose.bones["{bone}"]["{key}"]'
        d.expression = expression

    def clear_generated_links(self, names):
        """Detach generated links before a behavior change removes their targets."""
        ad = self.rig.animation_data
        if ad is not None:
            heads = tuple(f'pose.bones["{n}"].constraints["{CON_PREFIX}' for n in names)
            curl_paths = {f'pose.bones["{n}"].rotation_axis_angle' for n in names
                          if n.startswith('mch_curl_')}
            hide_paths = {f'pose.bones["{n}"].hide' for n in names}
            for fc in list(ad.drivers):
                if fc.data_path in hide_paths and 'ar_blend' in fc.driver.variables:
                    # A recreated pose channel can retain its last driven flag.
                    pb = self.rig.path_resolve(fc.data_path[:-5], False)
                    ad.drivers.remove(fc)
                    pb.hide = False
                elif fc.data_path.startswith(heads) or fc.data_path in curl_paths:
                    ad.drivers.remove(fc)
        for name in names:
            pb = self.rig.pose.bones.get(name)
            if pb:
                for c in list(pb.constraints):
                    if c.name.startswith(CON_PREFIX):
                        pb.constraints.remove(c)

    def finish(self):
        """Tags, rotation modes, locks and shapes of everything just built."""
        for name, rec in self.records.items():
            bone = self.arm.bones.get(name)
            pb = self.rig.pose.bones.get(name)
            if bone is None or pb is None:
                continue
            bone["ar_mod"] = rec['uid']
            bone["ar_role"] = rec['role']
            bone["ar_sub"] = rec['sub']
            bone["ar_sfx"] = rec['sfx']
            pb.rotation_mode = rec['rot']
            if rec['lock']:
                for ch in rec['lock']:
                    if ch == 'L':
                        pb.lock_location = (True, True, True)
                    elif ch == 'S':
                        pb.lock_scale = (True, True, True)
                    elif ch == 'R':
                        pb.lock_rotation = (True, True, True)
                        pb.lock_rotation_w = True
            if rec['role'] == 'CTRL' and rec['shape']:
                pb.custom_shape = shapes.get(rec['shape'])
                pb.use_custom_shape_bone_size = True
                pb.custom_shape_scale_xyz = rec['scale']
                if rec['offset']:
                    pb.custom_shape_translation = rec['offset']
                if hasattr(pb, 'custom_shape_wire_width'):
                    pb.custom_shape_wire_width = 2.0


# ── rebuild ────────────────────────────────────────────────────────────────

def generated_bones(rig, uid=None):
    """Names of the bones the system made (of one module, or all)."""
    out = []
    for b in rig.data.bones:
        u = b.get("ar_mod")
        if u and (uid is None or u == uid):
            out.append(b.name)
    return out


def rebuild(rig, force=False):
    """Regenerate what changed. Ends in Pose Mode. Returns (built names,
    error names)."""
    from . import groups
    a = rig.aranrig
    arm = rig.data
    built, failed = [], []
    from . import fit
    fit.import_parts(rig)
    recover_arm_part(rig)
    recover_head_chains(rig)
    read_guide_parents(rig)
    with P.busy():
        sort_modules(a)
        if rig.mode == 'EDIT':            # flush the edit bones, so arm.bones is current
            set_mode(rig, 'OBJECT')
        set_mode(rig, 'EDIT')
        eb = arm.edit_bones
        for m in a.modules:
            if instance(rig, m) is not None:
                sync_guides(rig, m)
        insts = {m.uid: instance(rig, m) for m in a.modules}
        hashes = {m.uid: fingerprint(rig, m, insts[m.uid])
                  for m in a.modules if insts[m.uid] is not None}
        have = {}
        for b in arm.bones:
            u = b.get("ar_mod")
            if u:
                have.setdefault(u, []).append(b.name)
        dirty = set()
        for m in a.modules:
            if insts[m.uid] is None:
                continue
            if force or hashes[m.uid] != m.built_hash:
                dirty.add(m.uid)
            elif m.enabled and not have.get(m.uid) and insts[m.uid].makes_bones:
                dirty.add(m.uid)
        for uid in list(dirty):
            dirty.update(descendants(a, uid))
        live = {m.uid for m in a.modules}
        doomed = []
        for uid, names in have.items():
            if uid in dirty or uid not in live:
                doomed += names
        if not dirty and not doomed:
            set_mode(rig, 'POSE')
            groups.apply(rig)
            return built, failed

        state = capture_state(rig, doomed)
        # Migrate the original stock finger rings once. Preserve fitted widths
        # and any user-drawn shapes, including later changes back to rings.
        for name, saved in state.items():
            bone = arm.bones.get(name)
            if not bone or bone.get('ar_sub') != 'finger' or not name.startswith('c_'):
                continue
            shape, scale, tr, ro, bs = saved['shape']
            if shapes.shape_id_of(shape) == 'ring' and 'mch_curl_' + name[2:] not in arm.bones:
                saved['shape'] = (shapes.get('cube'), (scale[0], .88, scale[2]), tr, ro, bs)
        B = Builder(rig)
        B.clear_generated_links(doomed)
        doomed_set = set(doomed)
        guides = guide_owner_map(rig)
        loose = {}                        # the artist's own bones under a rebuilt bone
        for b in eb:
            if b.name in doomed_set or b.name in guides:
                continue
            if b.parent is not None and b.parent.name in doomed_set:
                loose[b.name] = (b.parent.name, b.use_connect)
        for name in doomed:
            b = eb.get(name)
            if b is not None:
                eb.remove(b)

        ok = []
        for m in a.modules:
            if m.uid not in dirty:
                continue
            inst = insts[m.uid]
            m.error = ""
            if not m.enabled:
                m.built_hash = hashes[m.uid]
                continue
            try:
                for sfx in sfx_list(m.side):
                    B.cur = (m, sfx)
                    inst.build_bones(B, sfx)
                ok.append(m)
            except Exception as e:
                if not isinstance(e, RigError):
                    traceback.print_exc()
                m.error = str(e) or e.__class__.__name__
                m.built_hash = ""
                failed.append(m.name)
                for name in B.by_module.pop(m.uid, []):
                    B.records.pop(name, None)
                    b = eb.get(name)
                    if b is not None:
                        eb.remove(b)
        for name, (par, connect) in loose.items():
            b, p = eb.get(name), eb.get(par)
            if b is not None and p is not None:
                b.parent = p
                b.use_connect = connect

        for m in ok:
            if m.type == 'fitted':
                fit.apply_links(rig, m)
        set_mode(rig, 'POSE')
        B.finish()
        for m in ok:
            inst = insts[m.uid]
            try:
                for sfx in sfx_list(m.side):
                    B.cur = (m, sfx)
                    inst.build_pose(B, sfx)
                m.built_hash = hashes[m.uid]
                built.append(m.name)
            except Exception as e:
                traceback.print_exc()
                m.error = str(e) or e.__class__.__name__
                m.built_hash = ""
                failed.append(m.name)
        restore_state(rig, state)
        shapes.align_body_shapes(rig)
        shapes.fit_limb_boxes(rig)
        groups.apply(rig)
    return built, failed


# ── stages (Edit <-> Rig) ──────────────────────────────────────────────────

VIEW_OF_STAGE = {'EDIT': 'EDIT', 'SKIN': 'WEIGHTS', 'LOOK': 'ANIMATE',
                 'ANIMATE': 'ANIMATE', 'EXPORT': 'ANIMATE'}
MODE_OF_STAGE = {'EDIT': 'EDIT', 'SKIN': 'OBJECT', 'LOOK': 'POSE',
                 'ANIMATE': 'POSE', 'EXPORT': 'OBJECT'}


_editing_rigs = set()


_VOLUME = dict(
    snap_elements={'VOLUME'}, snap_target='CLOSEST',
    use_snap_self=True, use_snap_edit=True, use_snap_nonedit=True,
    use_snap_selectable=False, use_snap_peel_object=False,
    use_snap_align_rotation=False, use_snap_backface_culling=False,
    use_snap_translate=True, use_snap_rotate=False, use_snap_scale=False,
    snap_angle_increment_3d=radians(5), snap_angle_increment_3d_precision=radians(1),
    use_snap=True)
_previous_snap = {}


def volume_active(scene):
    settings = scene.tool_settings
    for key, value in _VOLUME.items():
        current = getattr(settings, key)
        if isinstance(value, float):
            if abs(current - value) > 1e-6:
                return False
        elif current != value:
            return False
    return True


def volume_placement(scene, *, toggle=False):
    """Automatic entry is idempotent. Only a button click restores the previous preset."""
    settings = scene.tool_settings
    uid = scene.session_uid
    if volume_active(scene):
        if not toggle:
            return
        # A file saved in Volume mode may have no earlier settings this session.
        values = _previous_snap.get(uid, {'use_snap': False})
    else:
        _previous_snap[uid] = {key: getattr(settings, key) for key in _VOLUME}
        values = _VOLUME
    for key, value in values.items():
        setattr(settings, key, value)


def _show_guides(rig):
    """Share the reference view between the stage button and Blender's Tab."""
    from . import fit, groups
    if rig.aranrig.stage == 'SKIN':
        from . import reserve
        reserve.hide_regions(rig)
    fit.import_parts(rig)
    fit.merge_finger_guides(rig)
    fit.import_hierarchy(rig)
    fit.initialize_hashes(rig)
    recover_arm_part(rig)
    recover_head_chains(rig)
    read_guide_parents(rig)
    a = rig.aranrig
    if rig.name not in _editing_rigs or not a.prev_stage:
        volume_placement(bpy.context.scene)
    with P.busy():
        if not a.prev_stage:
            a.prev_stage = a.stage if a.stage != 'EDIT' else 'ANIMATE'
            a.prev_view = a.view if a.view != 'EDIT' else VIEW_OF_STAGE[a.prev_stage]
            a.prev_position = rig.data.pose_position if a.view != 'EDIT' else 'POSE'
        a.stage = 'EDIT'
        a.view = 'EDIT'
        # Entering through Tab bypasses the stage button's guide sync.
        for m in a.modules:
            if m.type in _CONNECTED_GUIDES:
                sync_guides(rig, m)
    rig.data.pose_position = 'REST'
    groups.apply_visibility(rig)
    _editing_rigs.add(rig.name)


def set_bone_xray(context, rig, enabled):
    """Keep the rig's In Front flag and the current viewport overlay in sync."""
    rig.show_in_front = enabled
    space = context.space_data
    if space and space.type == 'VIEW_3D':
        space.overlay.show_xray_bone = enabled
    elif context.screen:
        # A mode change detected by the timer has no active area.
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.spaces.active.overlay.show_xray_bone = enabled


def _restore_view(rig):
    from . import groups
    a = rig.aranrig
    with P.busy():
        # Keep Edit until Finish or a stage switch rebuilds modified guides.
        a.view = a.prev_view
        rig.data.pose_position = a.prev_position
        a.prev_stage = ''
    groups.apply_visibility(rig)
    if rig.mode == 'POSE':
        set_bone_xray(bpy.context, rig, False)
    _editing_rigs.discard(rig.name)


def set_stage(rig, stage):
    """Leaving Edit rebuilds changed parts. Returns (built, failed)."""
    from . import groups
    a = rig.aranrig
    built, failed = [], []
    if a.stage in {'SKIN', 'RESERVE'}:
        from . import reserve
        if bpy.context.active_object and bpy.context.active_object.get('ar_reserve_bone'):
            reserve._activate(bpy.context, rig)
        reserve.hide_regions(rig)
    if stage == 'SKIN':
        from . import skin
        skin.initialize_meshes(bpy.context, rig)
    if stage == 'EDIT':
        if rig.mode != 'EDIT':
            a.prev_mode = rig.mode if rig.mode in {'OBJECT', 'POSE'} else 'POSE'
        set_mode(rig, 'EDIT')
        _show_guides(rig)
        rig.show_in_front = True
        with P.busy():
            for m in a.modules:
                if m.type not in _CONNECTED_GUIDES and instance(rig, m) is not None:
                    sync_guides(rig, m)
        groups.apply_visibility(rig)
        return built, failed
    if a.stage == 'EDIT' or rig.mode == 'EDIT':
        built, failed = rebuild(rig)
    with P.busy():
        a.prev_stage = ''
        a.stage = stage
        a.view = VIEW_OF_STAGE[stage]
    rig.data.pose_position = 'REST' if stage == 'SKIN' else 'POSE'
    _editing_rigs.discard(rig.name)
    set_mode(rig, MODE_OF_STAGE[stage])
    if stage == 'ANIMATE':
        set_bone_xray(bpy.context, rig, False)
    if stage in {'LOOK', 'ANIMATE'}:
        shapes.align_body_shapes(rig)
        shapes.fit_limb_boxes(rig)
    groups.apply(rig)
    if stage == 'SKIN':
        from . import reserve
        reserve.enter(bpy.context, rig)
    return built, failed


# ── callbacks from the blueprint ───────────────────────────────────────────

def on_option_changed(rig, m):
    """An option changed in the panel: in Edit, show it on the guides now."""
    if rig.mode != 'EDIT':
        return
    inst = instance(rig, m)
    if inst is None:
        return
    with P.busy():
        sync_guides(rig, m, reposition=False)


def on_module_renamed(rig, m):
    """Custom parts are named after their module: rename guides and bones
    with it (Blender then fixes animation paths and vertex groups)."""
    a = rig.aranrig
    inst = instance(rig, m)
    with P.busy():
        new = unique_module_name(a, clean_name(m.name), skip=m)
        if new != m.name:
            m.name = new
        old = m.built_name
        if inst is None or not inst.named_after_module or not old or old == new:
            m.built_name = new
            return
        pairs = inst.rename_pairs(old, new)
        bones = rig.data.edit_bones if rig.mode == 'EDIT' else rig.data.bones
        stored = m.guides_store.split("\n")
        for src, dst in pairs:
            b = bones.get(src)
            if b is not None and bones.get(dst) is None:
                b.name = dst
            stored = [dst if n == src else n for n in stored]
        m.guides_store = "\n".join(stored)
        for c in children_of(a, m.uid):
            for src, dst in pairs:
                if c.parent_slot == src:
                    c.parent_slot = dst
        m.built_name = new


_SELECTING = [False]


def select_module(rig, index):
    """The list selection changed: select that part's guides / controls."""
    if _SELECTING[0] or not is_rig(rig):
        return
    a = rig.aranrig
    if not (0 <= index < len(a.modules)):
        return
    m = a.modules[index]
    if bpy.context.view_layer.objects.active is not rig:
        return
    try:
        if rig.mode == 'EDIT':
            eb = rig.data.edit_bones
            names = [n for n in m.guides_store.split("\n") if n]
            for b in eb:
                _select_bone(b, b.name in names)
            first = eb.get(names[0]) if names else None
            if first is not None:
                eb.active = first
        elif rig.mode == 'POSE':
            first = None
            for pb in rig.pose.bones:
                bone = pb.bone
                mine = (bone.get("ar_mod", bone.get("ar_fit")) == m.uid
                        and role_of(rig, bone) == 'CTRL')
                target = pb if hasattr(pb, "select") else bone
                try:
                    target.select = mine
                except AttributeError:
                    pass
                if mine and first is None:
                    first = bone
            if first is not None:
                rig.data.bones.active = first
    except (RuntimeError, ReferenceError):
        pass


def active_bone_name(rig):
    try:
        if rig.mode == 'EDIT':
            b = rig.data.edit_bones.active
        else:
            b = rig.data.bones.active
        return b.name if b is not None else ""
    except (RuntimeError, ReferenceError, AttributeError):
        return ""


_LAST = {}
_MODE = {}                # rig name -> its mode at the last tick
_foot_orientation = {}
_foot_owner = object()


def _restore_foot_axes():
    for scene in bpy.data.scenes:
        saved = _foot_orientation.get(scene.session_uid)
        if saved:
            for index, orientation in saved.items():
                slot = scene.transform_orientation_slots[index]
                if slot.type == 'GLOBAL':
                    try:
                        slot.type = orientation
                    except (TypeError, ValueError):
                        # A custom orientation may have been deleted.
                        slot.type = 'GLOBAL' if index == 0 else 'DEFAULT'
    _foot_orientation.clear()


def _sync_world_axes():
    """Use world axes for the feet and the master waist control."""
    ctx = bpy.context
    scene = ctx.scene
    rig = getattr(ctx, 'active_object', None)
    pb = None
    if scene and is_rig(rig) and rig.mode == 'POSE' and rig.data.bones.active:
        pb = rig.pose.bones.get(rig.data.bones.active.name)
    align = (pb and pb.name.startswith(('c_foot_', 'c_toes_', 'c_root_master'))
             and getattr(pb, 'select', getattr(pb.bone, 'select', False))
             and role_of(rig, pb.bone) == 'CTRL')
    if _foot_orientation and (not align or scene.session_uid not in _foot_orientation):
        _restore_foot_axes()
    if align:
        saved = _foot_orientation.setdefault(scene.session_uid, {})
        for index, slot in enumerate(scene.transform_orientation_slots):
            # Move, rotate and scale can override the shared orientation.
            if slot.type not in {'DEFAULT', 'GLOBAL'}:
                saved.setdefault(index, slot.type)
                slot.type = 'GLOBAL'


def _watch():
    """Keeps the module list on the part whose bone is active in the
    viewport. Timer, 0.3 s."""
    try:
        ctx = bpy.context
        rig = rig_of(ctx)
        _sync_world_axes()
        # Tab and a change of active object can occur within one timer tick.
        if not P.is_busy():
            for name in tuple(_editing_rigs):
                previous = bpy.data.objects.get(name)
                if not is_rig(previous) or not previous.aranrig.prev_stage:
                    _editing_rigs.discard(name)
                elif previous.mode != 'EDIT':
                    _restore_view(previous)
        if rig is not None:
            # Entering Pose Mode opens the Animate view (Look is also a Pose
            # Mode stage, so it stays).
            a = rig.aranrig
            if a.stage == 'RESERVE' and not P.is_busy():
                # Files saved with the former separate region tab.
                a.stage = 'SKIN'
            if a.stage == 'SKIN' and ctx.active_object and ctx.active_object.get('ar_reserve_bone'):
                cage = ctx.active_object
                if _LAST.get(('cage', rig.name)) != cage.session_uid:
                    a.reserve_bone = cage['ar_reserve_bone']
                    _LAST[('cage', rig.name)] = cage.session_uid
                display = 'SOLID' if cage.mode == 'SCULPT' else 'WIRE'
                if cage.display_type != display:
                    cage.display_type = display
            else:
                _LAST.pop(('cage', rig.name), None)
            was = _MODE.get(rig.name)
            if was is None and a.stage == 'SKIN':
                from . import reserve
                for cage in reserve.regions(rig).values():
                    cage.hide_select = False
            _MODE[rig.name] = rig.mode
            if rig.mode == 'POSE' and was != 'POSE' and a.stage != 'SKIN' and not P.is_busy():
                from . import groups, modules
                shapes.align_body_shapes(rig)
                groups.ensure_limb_visibility(rig)
                modules.convert_static_curls(rig)
            if rig.mode == 'POSE' and not P.is_busy():
                from . import groups
                groups.follow_limb_selection(rig)
            if not P.is_busy():
                if a.stage == 'SKIN' and not a.skin_initialized and rig.mode == 'OBJECT':
                    from . import skin
                    skin.initialize_meshes(ctx, rig)
                if rig.mode == 'EDIT' and (was != 'EDIT' or a.view != 'EDIT'):
                    _show_guides(rig)
                elif rig.mode == 'EDIT' and (recover_arm_part(rig) or read_guide_parents(rig)):
                    for area in ctx.screen.areas if ctx.screen else ():
                        area.tag_redraw()
                elif rig.mode != 'EDIT' and a.prev_stage:
                    _restore_view(rig)
            if (rig.mode == 'POSE' and was not in (None, 'POSE')
                    and a.stage == 'EXPORT' and not P.is_busy()):
                with P.busy():
                    a.stage = 'ANIMATE'
                    a.view = 'ANIMATE'
                from . import groups
                groups.apply_visibility(rig)
                for win in ctx.window_manager.windows:
                    for area in win.screen.areas:
                        area.tag_redraw()
        if rig is not None and rig.mode in {'EDIT', 'POSE'}:
            name = active_bone_name(rig)
            key = rig.name
            if name and _LAST.get(key) != name:
                _LAST[key] = name
                if rig.aranrig.stage == 'SKIN' and rig.mode == 'POSE':
                    bone = rig.data.bones.active
                    if bone and bone.use_deform:
                        rig.aranrig.reserve_bone = name
                uid = module_of_bone(rig, name)
                a = rig.aranrig
                idx = module_index(a, uid) if uid else -1
                if idx >= 0 and idx != a.active_module:
                    with P.busy():
                        a.active_module = idx
                    wm = ctx.window_manager
                    for win in wm.windows:
                        for area in win.screen.areas:
                            if area.type in {'VIEW_3D', 'NODE_EDITOR'}:
                                area.tag_redraw()
    except Exception:
        pass
    return 0.3


_WATCH_KEY = "arantools_aranrig_watch"


def _startup_snap():
    # Registration can run before Blender has loaded the startup scene.
    if bpy.context.scene is None:
        return 0.1
    volume_placement(bpy.context.scene)


def start_watch():
    stop_watch()
    bpy.msgbus.subscribe_rna(key=(bpy.types.ArmatureBones, "active"),
                             owner=_foot_owner, args=(), notify=_sync_world_axes)
    bpy.app.driver_namespace[_WATCH_KEY] = _watch
    bpy.app.timers.register(_watch, first_interval=0.5, persistent=True)
    if not bpy.app.background:
        bpy.app.timers.register(_startup_snap, persistent=True)


def stop_watch():
    bpy.msgbus.clear_by_owner(_foot_owner)
    if _foot_orientation:
        _restore_foot_axes()
    _previous_snap.clear()
    if bpy.app.timers.is_registered(_startup_snap):
        bpy.app.timers.unregister(_startup_snap)
    fn = bpy.app.driver_namespace.pop(_WATCH_KEY, None)
    if fn is not None and bpy.app.timers.is_registered(fn):
        bpy.app.timers.unregister(fn)
