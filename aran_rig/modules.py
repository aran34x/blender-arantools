"""Aran Rig: the kinds of part a rig is made of.

Every kind is one class with the same pieces:

    guide_specs(G)        where its guides go (made / resized by core.sync_guides)
    build_bones(B, sfx)   Edit Mode: make the control, mechanism and deform bones
    build_pose(B, sfx)    Pose Mode: constraints, properties, drivers
    attach(guide)         the bone another part hangs from when it is parented to that guide
    draw_options / draw_animate    its rows in the panel

Body parts use Auto-Rig Pro's base names with Unreal style sides
(c_hand_ik_l, c_spine_01, forearm_stretch_l: _l / _r, nothing for the centre).
Rigs converted from Auto-Rig Pro keep their own names (arp.py). Custom parts are named after the module.

Deform bones only ever hang from deform bones and follow their controls
through Copy Transforms constraints: the deform bones alone are the clean
skeleton that gets exported.
"""

from math import atan2, remainder, tau
from mathutils import Quaternion, Vector

from . import core
from .core import ROOT_ATTACH, RigError, resample

Z = Vector((0.0, 0.0, 1.0))


def _mx(v, sfx):
    v = Vector(v)
    if sfx == core.SFX_R:
        v.x = -v.x
    return v


def _spec(name, head, tail, roll=0.0, parent=None, force=False, connect=False):
    return dict(name=name, head=Vector(head), tail=Vector(tail), roll=roll,
                parent=parent, force=force, connect=connect)


def pole_angle(base, tip_tail, pole_loc):
    """IK pole angle that leaves the chain exactly in its rest pose."""
    head = base.head_local
    axis = base.tail_local - head
    pole_normal = (tip_tail - head).cross(pole_loc - head)
    proj = pole_normal.cross(axis)
    x_axis = base.matrix_local.to_3x3().col[0]
    if proj.length < 1e-9 or x_axis.length < 1e-9:
        return 0.0
    angle = x_axis.angle(proj)
    if x_axis.cross(proj).angle(axis) < 1.0:
        angle = -angle
    return angle


def pole_position(a, b, c, hint, reach=0.8):
    """Where the pole goes for joints a (root), b (middle), c (end)."""
    ac = c - a
    length = (b - a).length + (c - b).length
    if ac.length > 1e-9:
        proj = a + ac * ((b - a).dot(ac) / ac.length_squared)
        d = b - proj
    else:
        d = Vector((0, 0, 0))
    if d.length < length * 1e-3:
        d = Vector(hint)
        if ac.length > 1e-9:
            d = d - ac.normalized() * d.dot(ac.normalized())
        if d.length < 1e-9:
            d = Vector((0, -1, 0))
    return b + d.normalized() * length * reach


# ── shared builders ────────────────────────────────────────────────────────

def fk_chain_bones(B, guides, ctrls, defs, ctrl_parent, def_parent, sub='main',
                   shape='ring', scale=1.0, connect=True, connect_controls=False):
    """A control and a deform bone per guide."""
    pc, pd = ctrl_parent, def_parent
    for i, (g, c, d) in enumerate(zip(guides, ctrls, defs)):
        if c:
            B.new(c, src=g, parent=pc, connect=connect_controls and i > 0, role='CTRL', sub=sub,
                  shape=shape, scale=scale)
            pc = c
        if d:
            B.new(d, src=g, parent=pd, connect=connect and i > 0, role='DEF', deform=True)
            pd = d
    return pc, pd


def fk_chain_pose(B, ctrls, defs):
    for c, d in zip(ctrls, defs):
        if c and d:
            B.copy_tf(d, c)


def limb_bones(B, chain, end, ctrl_parent, def_parent, ik_ctrl, pole, hint,
               scale=1.0, ik_shape='cube', ik_size=(0.055, 0.03)):
    """IK + FK limb. chain: [(guide, fk, ik, def)], end: (guide, fk, ik, def)
    or None (the IK control then sits at the tip of the last bone).
    ik_size: width and height of the IK control's box, in character heights
    (so a long hand or foot bone doesn't get a giant box)."""
    pf = pi = ctrl_parent
    pd = def_parent
    for i, (g, fk, ik, df) in enumerate(chain):
        B.new(fk, src=g, parent=pf, role='CTRL', shape='ring', scale=0.5 * scale,
              lock='L' if i > 0 else None)
        B.new(ik, src=g, parent=pi, connect=i > 0)
        B.new(df, src=g, parent=pd, connect=i > 0, role='DEF', deform=True)
        pf, pi, pd = fk, ik, df
    world = ROOT_ATTACH if B.exists(ROOT_ATTACH) else None
    last = chain[-1][0]
    if end is not None:
        ge, efk, eik, edf = end
        B.new(efk, src=ge, parent=pf, role='CTRL', shape='ring', scale=1.2 * scale, lock='L')
        ln = max((ge.tail - ge.head).length, 1e-6)
        B.new(ik_ctrl, src=ge, parent=world, role='CTRL', shape=ik_shape,
              scale=(ik_size[0] * B.size / ln * scale, 1.0, ik_size[1] * B.size / ln * scale))
        B.new(eik, src=ge, parent=pi)
        B.new(edf, src=ge, parent=pd, role='DEF', deform=True)
        tip = ge.head.copy()
    else:
        tip = last.tail.copy()
        B.new(ik_ctrl, src=last, parent=world, role='CTRL', shape=ik_shape, scale=0.6 * scale)
        b = B.eb[ik_ctrl]
        d = last.tail - last.head
        b.head = tip
        b.tail = tip + d * 0.4
        b.roll = last.roll
    mid = chain[len(chain) // 2][0]
    pos = pole_position(chain[0][0].head, mid.head, tip, hint)
    size = (chain[0][0].tail - chain[0][0].head).length
    B.new(pole, head=pos, tail=pos + Z * size * 0.25, parent=world, role='CTRL',
          shape='sphere', scale=0.6 * scale, lock='RS')


def limb_pose(B, chain, end, ik_ctrl, pole, target=None, start_fk=False):
    rig = B.rig
    target = target or ik_ctrl
    bones = rig.data.bones
    last_ik = chain[-1][2]
    c = B.con(last_ik, 'IK', "IK")
    c.target = rig
    c.subtarget = target
    c.pole_target = rig
    c.pole_subtarget = pole
    c.chain_count = len(chain)
    c.use_stretch = False
    tip = bones[last_ik].tail_local
    c.pole_angle = pole_angle(bones[chain[0][2]], tip, bones[pole].head_local)
    B.prop(ik_ctrl, "ik_fk_switch", 1.0 if start_fk else 0.0,
           tip="0 = IK, 1 = FK")
    rows = [(fk, ik, df) for _g, fk, ik, df in chain]
    if end is not None:
        _ge, efk, eik, edf = end
        B.copy_rot(eik, target)
        rows.append((efk, eik, edf))
    for fk, ik, df in rows:
        B.copy_tf(df, ik, "IK")
        k = B.copy_tf(df, fk, "FK")
        B.drive(k, ik_ctrl, "ik_fk_switch")


# ── twist bones ────────────────────────────────────────────────────────────
#
# A limb segment is cut in count + 1 pieces. The upper segment's twist bones
# take the pieces from the root on: the first one keeps the shoulder's (hip's)
# roll and each next one turns a step further with the arm. The lower
# segment's take the pieces toward the wrist (ankle) and pick up a growing
# share of the hand's (foot's) roll. They are children of the segment's
# deform bone, the Unreal way (upperarm_twist_01 under upperarm).

def twist_names(n, base, sfx, count):
    return [n(f"{base}_twist_{k + 1:02d}", sfx) for k in range(count)]


def twist_build(B, n, sfx, base, g, df, count, upper, anchor):
    if count <= 0:
        return
    head = g.head.copy()
    d = g.tail - g.head
    pieces = count + 1
    if upper:
        B.new(n(base + "_notwist", sfx), src=g, parent=anchor)
    for k, name in enumerate(twist_names(n, base, sfx, count)):
        i = k if upper else k + 1
        B.new(name, head=head + d * (i / pieces), tail=head + d * ((i + 1) / pieces),
              roll=g.roll, parent=df, role='DEF', deform=True)


def twist_pose(B, n, sfx, base, df, count, upper, end_def):
    if count <= 0:
        return
    rig = B.rig
    names = twist_names(n, base, sfx, count)
    if upper:
        nt = n(base + "_notwist", sfx)
        c = B.con(nt, 'COPY_LOCATION', "Follow")
        c.target = rig
        c.subtarget = df
        c = B.con(nt, 'DAMPED_TRACK', "Aim")
        c.target = rig
        c.subtarget = df
        c.head_tail = 1.0
        c.track_axis = 'TRACK_Y'
        for k, name in enumerate(names):
            c = B.copy_rot(name, nt, "Twist")
            c.influence = 1.0 - k / count
    else:
        for k, name in enumerate(names):
            c = B.con(name, 'COPY_ROTATION', "Twist")
            c.target = rig
            c.subtarget = end_def
            c.use_x = False
            c.use_z = False
            c.euler_order = 'YXZ'
            c.target_space = 'LOCAL'
            c.owner_space = 'LOCAL'
            c.influence = (k + 1) / count


# ── feathers ───────────────────────────────────────────────────────────────
#
# A row of feathers per arm section. Each feather: an offset bone on the
# section's deform bone, its control, its deform bone. A row control turns
# the whole row (added to every feather in the feather's own axes); Fold on
# the shoulder control closes each row's fan onto its first feather.

FEATHER_ROWS = (('arm', 'feathers_arm', 0.20), ('forearm', 'feathers_forearm', 0.24),
                ('hand', 'feathers_hand', 0.30))
FOLD_PROP = "feathers_fold"


def feather_names(n, sec, i, sfx):
    b = f"feather_{sec}_{i + 1:02d}"
    return n(b + "_off", sfx), n("c_" + b, sfx), n(b, sfx)


def _key(pb, paths):
    for p in paths:
        try:
            pb.keyframe_insert(p)
        except (RuntimeError, TypeError):
            pass


def _rot_path(pb):
    return {'QUATERNION': 'rotation_quaternion',
            'AXIS_ANGLE': 'rotation_axis_angle'}.get(pb.rotation_mode, 'rotation_euler')


# ── base ───────────────────────────────────────────────────────────────────

class Module:
    type_id = ''
    label = ''
    icon = 'bone'
    description = ''
    custom = False                 # a custom part (named after the module)
    default_group = 'Body'
    default_side = 'C'
    default_name = ''
    options = ()                   # option property names shown for this kind
    version = 1                    # bump to make existing rigs rebuild this kind
    named_after_module = False
    makes_bones = True
    removable = True
    ATTACH = {}                    # guide base -> bone base, where they differ

    def __init__(self, rig, m):
        self.rig = rig
        self.m = m
        self.a = rig.aranrig

    # names
    def n(self, base, sfx):
        return f"{base}{self.m.tag}{sfx}"

    def gn(self, base, sfx):
        return f"{base}_ref{self.m.tag}{sfx}"

    def sides(self):
        return core.sfx_list(self.m.side)

    def stored_guides(self):
        return [n for n in self.m.guides_store.split("\n") if n]

    # parenting
    def attach(self, guide_name):
        """The bone of this part that a child parented to guide_name hangs from."""
        if not guide_name:
            return ''
        body, sfx = core.split_sfx(guide_name)
        tag = self.m.tag
        if tag and body.endswith(tag):
            body = body[:-len(tag)]
        if body.endswith('_ref'):
            body = body[:-4]
        body = self.ATTACH.get(body, body)
        return f"{body}{tag}{sfx}"

    def child_slot(self, sfx):
        """Guide a child attaches to when it names none (or one that is gone)."""
        mine = [g for g in self.stored_guides() if core.split_sfx(g)[1] == sfx] \
            or self.stored_guides()
        return mine[-1] if mine else ''

    def parent_guide(self, sfx):
        pm = core.module_by_uid(self.a, self.m.parent_uid)
        if pm is None:
            return ''
        pinst = core.instance(self.rig, pm)
        if pinst is None:
            return ''
        slot = self.m.parent_slot
        guides = pinst.stored_guides()
        if slot and sfx:
            for left, right in (('_l', '_r'), ('.l', '.r')):
                if slot.endswith((left, right)):
                    paired = slot[:-2] + (left if sfx == core.SFX_L else right)
                    if paired in guides:
                        slot = paired
                    break
        if guides and slot not in guides:
            return pinst.child_slot(sfx if pm.side == 'LR' else core.split_sfx(slot)[1])
        return slot

    def parent_bone(self, sfx):
        if self.type_id == 'root':
            return ''
        pm = core.module_by_uid(self.a, self.m.parent_uid)
        if pm is None:
            return ROOT_ATTACH
        pinst = core.instance(self.rig, pm)
        if pinst is None:
            return ROOT_ATTACH
        slot = self.parent_guide(sfx)
        return pinst.attach(slot) if slot else pinst.root_attach(sfx)

    def root_attach(self, sfx):
        return ROOT_ATTACH

    # to implement
    def guide_specs(self, G):
        return []

    def build_bones(self, B, sfx):
        pass

    def build_pose(self, B, sfx):
        pass

    def rename_pairs(self, old, new):
        return []

    # panel
    def draw_options(self, layout):
        m = self.m
        for o in self.options:
            layout.prop(m, o)

    def draw_animate(self, layout, sfx, icons):
        return False

    def limb(self, sfx):
        """IK / FK description for the snap tools, or None."""
        return None


# ── root ───────────────────────────────────────────────────────────────────

class Root(Module):
    type_id = 'root'
    label = "Root"
    icon = 'root'
    description = "The two floor controls that move the whole character"
    removable = False

    def attach(self, guide_name):
        return ROOT_ATTACH

    def build_bones(self, B, sfx):
        ln = B.size * 0.25
        B.new("c_pos", head=(0, 0, 0), tail=(0, ln, 0), role='CTRL', shape='arrows',
              scale=2.6)
        B.new("c_traj", head=(0, 0, 0), tail=(0, ln, 0), parent="c_pos", role='CTRL',
              shape='floor', scale=2.0)


# ── spine ──────────────────────────────────────────────────────────────────

class Spine(Module):
    type_id = 'spine'
    label = "Spine"
    icon = 'spine'
    description = "Pelvis and a chain of spine bones"
    options = ('count',)

    def _names(self):
        return [f"spine_{i + 1:02d}" for i in range(self.m.count)]

    def guide_specs(self, G):
        H = G.size
        root = self.gn("root", core.SFX_C)
        specs = [_spec(root, (0, 0, .53 * H), (0, 0, .60 * H))]
        old = [g for g in self.stored_guides() if g.startswith("spine_")]
        pts = G.chain_points(old)
        force = bool(pts) and len(old) != self.m.count
        if pts:
            pts = resample(pts, self.m.count)
        else:
            pts = resample([Vector((0, 0, .60 * H)), Vector((0, 0, .84 * H))], self.m.count)
        prev = root
        for i, base in enumerate(self._names()):
            name = self.gn(base, core.SFX_C)
            specs.append(_spec(name, pts[i], pts[i + 1], parent=prev, force=force))
            prev = name
        return specs

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        g_root = B.guide(self.gn("root", sfx))
        B.new(self.n("c_root_master", sfx), src=g_root, parent=par, role='CTRL',
              shape='body_box', scale=(3.6, 2.16, 2.6))
        B.new(self.n("c_root", sfx), src=g_root, parent=self.n("c_root_master", sfx),
              role='CTRL', shape='ring', scale=4.0)
        B.new(self.n("root", sfx), src=g_root, parent=B.deform_parent(par), role='DEF',
              deform=True)
        guides = [B.guide(self.gn(b, sfx)) for b in self._names()]
        fk_chain_bones(B, guides, [self.n("c_" + b, sfx) for b in self._names()],
                       [self.n(b, sfx) for b in self._names()],
                       self.n("c_root_master", sfx), self.n("root", sfx), scale=3.2)

    def build_pose(self, B, sfx):
        B.copy_tf(self.n("root", sfx), self.n("c_root", sfx))
        fk_chain_pose(B, [self.n("c_" + b, sfx) for b in self._names()],
                      [self.n(b, sfx) for b in self._names()])


# ── neck + head ────────────────────────────────────────────────────────────

class NeckHead(Module):
    type_id = 'neck_head'
    label = "Neck and Head"
    icon = 'head'
    description = "One or more neck bones and the head"
    options = ('count',)

    def _necks(self):
        return ["neck"] + [f"neck_{i + 1:02d}" for i in range(1, self.m.count)]

    def guide_specs(self, G):
        H = G.size
        old = [g for g in self.stored_guides() if g.startswith("neck")]
        pts = G.chain_points(old)
        force = bool(pts) and len(old) != self.m.count
        if pts:
            pts = resample(pts, self.m.count)
        else:
            pts = resample([Vector((0, 0, .84 * H)), Vector((0, 0, .89 * H))], self.m.count)
        specs, prev = [], None
        for i, base in enumerate(self._necks()):
            name = self.gn(base, core.SFX_C)
            specs.append(_spec(name, pts[i], pts[i + 1], parent=prev, force=force))
            prev = name
        head = self.gn("head", core.SFX_C)
        cur = G.get(head)
        if cur is not None and force:
            d = cur.tail - cur.head
            specs.append(_spec(head, pts[-1], pts[-1] + d, parent=prev, force=True))
        else:
            specs.append(_spec(head, pts[-1], pts[-1] + Vector((0, 0, .11 * H)), parent=prev))
        return specs

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        bases = self._necks() + ["head"]
        guides = [B.guide(self.gn(b, sfx)) for b in bases]
        ctrls = [self.n("c_" + b, sfx) for b in bases]
        defs = [self.n(b, sfx) for b in bases]
        fk_chain_bones(B, guides[:-1], ctrls[:-1], defs[:-1], par, B.deform_parent(par),
                       scale=2.2)
        B.new(ctrls[-1], src=guides[-1], parent=ctrls[-2], role='CTRL', shape='ring',
              scale=1.6)
        B.new(defs[-1], src=guides[-1], parent=defs[-2], role='DEF', deform=True)

    def build_pose(self, B, sfx):
        bases = self._necks() + ["head"]
        fk_chain_pose(B, [self.n("c_" + b, sfx) for b in bases],
                      [self.n(b, sfx) for b in bases])


# ── arm ────────────────────────────────────────────────────────────────────

FINGERS = ("thumb", "index", "middle", "ring", "pinky")


def _curl_angles(digit):
    return (.48, .85, .72) if digit == 'thumb' else (1.05, 1.4, .98)


def _curl_joints(owner):
    """Resolve the same local bend axes used by older animated curl drivers."""
    pose = owner.id_data.pose.bones
    hand = owner.name.startswith('c_hand_ik')
    prefix = 'c_hand_ik' if hand else next(
        ('c_' + d + '1' for d in FINGERS if owner.name.startswith('c_' + d + '1')), None)
    if not prefix:
        return
    suffix = owner.name[len(prefix):]
    for digit in FINGERS:
        if not hand and prefix != 'c_' + digit + '1':
            continue
        for i, angle in enumerate(_curl_angles(digit), 1):
            name = digit + str(i) + suffix
            ctrl = pose.get('c_' + name)
            offset = pose.get('mch_curl_' + name)
            if ctrl and offset and ctrl.parent == offset:
                axis = Vector(offset.rotation_axis_angle[1:]).normalized()
                if axis.length_squared:
                    yield ctrl, axis, angle


def _bend(q, axis):
    # Extract the twist about the bend axis, retaining spread and manual roll.
    return remainder(2 * atan2(Vector(q[1:]).dot(axis), q.w), tau)


def read_curl(owner):
    values = [_bend(pb.matrix_basis.to_quaternion(), axis) / angle
              for pb, axis, angle in _curl_joints(owner)]
    return sum(values) / len(values) if values else 0.


def _rotate_joint(pb, axis, delta):
    q = Quaternion(axis, delta) @ pb.matrix_basis.to_quaternion()
    if pb.rotation_mode == 'QUATERNION':
        q.make_compatible(pb.rotation_quaternion)
        pb.rotation_quaternion = q
        return 'rotation_quaternion'
    if pb.rotation_mode == 'AXIS_ANGLE':
        pb.rotation_axis_angle = (q.angle, *q.axis)
        return 'rotation_axis_angle'
    pb.rotation_euler = q.to_euler(pb.rotation_mode, pb.rotation_euler)
    return 'rotation_euler'


def write_curl(owner, value):
    import bpy
    rig = owner.id_data
    auto = bpy.context.scene.tool_settings.use_keyframe_insert_auto
    for pb, axis, angle in _curl_joints(owner):
        delta = value * angle - _bend(pb.matrix_basis.to_quaternion(), axis)
        channel = _rotate_joint(pb, axis, delta)
        # Native Clear Rotation acts on the current selection.
        if hasattr(pb, 'select'):
            pb.select = True
        else:
            pb.bone.select = True
        if auto:
            pb.keyframe_insert(data_path=channel, group=pb.name, options={'INSERTKEY_NEEDED'})
    rig.update_tag()


def convert_static_curls(rig):
    """Move legacy, unanimated offsets onto the visible FK controls once."""
    anim = rig.animation_data
    if anim and (anim.action or anim.nla_tracks or any(
            fc.data_path.endswith(('["finger_curl"]', '["hand_curl"]')) for fc in anim.drivers)):
        return
    pose = rig.pose.bones
    for hand in pose:
        if 'hand_curl' not in hand or not hand.name.startswith('c_hand_ik'):
            continue
        suffix = hand.name[len('c_hand_ik'):]
        changed = False
        for digit in FINGERS:
            first = pose.get('c_' + digit + '1' + suffix)
            if not first or 'finger_curl' not in first:
                continue
            amount = min(1., max(-.4, first['finger_curl'] + hand['hand_curl']))
            if not first['finger_curl'] and not hand['hand_curl']:
                continue
            joints = list(_curl_joints(first))
            if len(joints) != 3:
                continue
            for pb, axis, angle in joints:
                _rotate_joint(pb, axis, angle * amount)
            first['finger_curl'] = 0.
            changed = True
        if changed:
            hand['hand_curl'] = 0.
            rig.update_tag()


class Arm(Module):
    type_id = 'arm'
    label = "Arm"
    icon = 'arm'
    description = "Shoulder, arm with IK and FK, hand and fingers"
    default_side = 'LR'
    options = ('fingers', 'twist', 'feathers_arm', 'feathers_forearm', 'feathers_hand',
               'ik_default')
    version = 3
    ATTACH = {'arm': 'arm_stretch', 'forearm': 'forearm_stretch'}

    def feather_rows(self):
        return [(sec, getattr(self.m, prop), ln) for sec, prop, ln in FEATHER_ROWS
                if getattr(self.m, prop) > 0]

    def attach(self, guide_name):
        body = core.split_sfx(guide_name)[0]
        if body.startswith("feather_"):            # a part hung on a feather guide
            tag = self.m.tag
            if tag and body.endswith(tag):
                body = body[:-len(tag)]
            return f"{body[:-4]}{tag}{core.split_sfx(guide_name)[1]}"
        return super().attach(guide_name)

    def guide_specs(self, G):
        H = G.size
        specs = []
        for sfx in self.sides():
            sh, ar, fo, ha = (self.gn(b, sfx) for b in ("shoulder", "arm", "forearm", "hand"))
            specs += [
                _spec(sh, _mx((.02 * H, 0, .82 * H), sfx), _mx((.10 * H, 0, .82 * H), sfx)),
                _spec(ar, _mx((.10 * H, 0, .82 * H), sfx), _mx((.26 * H, .012 * H, .82 * H), sfx),
                      parent=sh, connect=True),
                _spec(fo, _mx((.26 * H, .012 * H, .82 * H), sfx), _mx((.41 * H, 0, .82 * H), sfx),
                      parent=ar, connect=True),
                _spec(ha, _mx((.41 * H, 0, .82 * H), sfx), _mx((.46 * H, 0, .82 * H), sfx),
                      parent=fo, connect=True),
            ]
            cur = G.get(ha)
            hh = cur.head.copy() if cur is not None else specs[-1]['head']
            ht = cur.tail.copy() if cur is not None else specs[-1]['tail']
            d = ht - hh
            L = d.length or H * .05
            d = d.normalized() if d.length > 1e-9 else Vector((1, 0, 0))
            lat = d.cross(Z)
            if lat.length < 1e-6:
                lat = Vector((0, -1, 0))
            lat.normalize()
            if sfx == core.SFX_R:
                lat = -lat
            spread = (0.0, 0.36, 0.12, -0.12, -0.36)
            for f in range(self.m.fingers):
                fn = FINGERS[f]
                if f == 0:
                    base = hh + d * (L * 0.25) + lat * (L * 0.45)
                    fd = (d * 0.6 + lat * 0.8).normalized()
                    lens = (0.42, 0.34, 0.28)
                else:
                    base = ht + lat * (L * spread[f])
                    fd = d
                    lens = (0.48, 0.32, 0.26)
                prev, p = ha, base
                for j, ln in enumerate(lens):
                    name = self.gn(f"{fn}{j + 1}", sfx)
                    q = p + fd * (L * ln)
                    specs.append(_spec(name, p, q, parent=prev, connect=j > 0))
                    prev, p = name, q
            by = {s['name']: s for s in specs}
            back = Vector((0, 1, 0))
            for sec, count, ln in self.feather_rows():
                gname = self.gn(sec, sfx)
                cur = G.get(gname)
                a = cur.head.copy() if cur is not None else Vector(by[gname]['head'])
                b = cur.tail.copy() if cur is not None else Vector(by[gname]['tail'])
                along = (b - a).normalized() if (b - a).length > 1e-9 else Vector((1, 0, 0))
                for i in range(count):
                    t = (i + 0.5) / count
                    fd = back
                    if sec == 'hand':              # primaries fan out toward the wing tip
                        fd = (back * (1.0 - t) + along * t).normalized()
                    p = a + (b - a) * t
                    specs.append(_spec(self.gn(f"feather_{sec}_{i + 1:02d}", sfx), p,
                                       p + fd * (H * ln), parent=gname))
        return specs

    def _limb(self, sfx):
        n = self.n
        return dict(
            chain=[("arm", n("c_arm_fk", sfx), n("arm_ik", sfx), n("arm_stretch", sfx)),
                   ("forearm", n("c_forearm_fk", sfx), n("forearm_ik", sfx),
                    n("forearm_stretch", sfx))],
            end=("hand", n("c_hand_fk", sfx), n("hand_ik", sfx), n("hand", sfx)),
            ik_ctrl=n("c_hand_ik", sfx), pole=n("c_arms_pole", sfx))

    def limb(self, sfx):
        d = self._limb(sfx)
        d['label'] = self.m.name.split('_')[0] or "Arm"
        return d

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        n = self.n
        g = lambda b: B.guide(self.gn(b, sfx))
        B.new(n("c_shoulder", sfx), src=g("shoulder"), parent=par, role='CTRL',
              shape='shoulder', scale=1.0)
        B.new(n("shoulder", sfx), src=g("shoulder"), parent=B.deform_parent(par),
              role='DEF', deform=True)
        L = self._limb(sfx)
        chain = [(g(b), fk, ik, df) for b, fk, ik, df in L['chain']]
        e = L['end']
        end = (g(e[0]), e[1], e[2], e[3])
        limb_bones(B, chain, end, n("c_shoulder", sfx), n("shoulder", sfx),
                   L['ik_ctrl'], L['pole'], hint=(0, 1, 0))
        for f in range(self.m.fingers):
            bases = [f"{FINGERS[f]}{j}" for j in (1, 2, 3)]
            parent = deform = n("hand", sfx)
            for j, b in enumerate(bases):
                offset, ctrl = n("mch_curl_" + b, sfx), n("c_" + b, sfx)
                B.new(offset, src=g(b), parent=parent, sub='curl', rot='AXIS_ANGLE')
                B.new(ctrl, src=g(b), parent=offset, role='CTRL', sub='finger',
                      shape='cube', scale=(.8, .88, .8))
                B.new(n(b, sfx), src=g(b), parent=deform, connect=j > 0, role='DEF', deform=True)
                parent, deform = ctrl, n(b, sfx)
        tw = self.m.twist
        twist_build(B, n, sfx, "arm", g("arm"), n("arm_stretch", sfx), tw, True,
                    n("c_shoulder", sfx))
        twist_build(B, n, sfx, "forearm", g("forearm"), n("forearm_stretch", sfx), tw, False,
                    None)
        for sec, count, _ln in self.feather_rows():
            host = n(self.ATTACH.get(sec, sec), sfx)
            gs = [g(f"feather_{sec}_{i + 1:02d}") for i in range(count)]
            sg = g(sec)
            mid = (sg.head + sg.tail) * 0.5
            avg = sum(((x.tail - x.head) for x in gs), Vector((0, 0, 0))) / count
            B.new(n(f"c_feathers_{sec}", sfx), head=mid, tail=mid + avg * 0.5,
                  roll=gs[count // 2].roll, parent=host, role='CTRL', sub='feather',
                  shape='sphere', scale=0.35, lock='L')
            for i, fg in enumerate(gs):
                off, ctrl, df = feather_names(n, sec, i, sfx)
                B.new(off, src=fg, parent=host)
                B.new(ctrl, src=fg, parent=off, role='CTRL', sub='feather', shape='pin',
                      scale=1.0, lock='L')
                B.new(df, src=fg, parent=host, role='DEF', deform=True)

    def build_pose(self, B, sfx):
        n = self.n
        B.copy_tf(n("shoulder", sfx), n("c_shoulder", sfx))
        L = self._limb(sfx)
        limb_pose(B, [(None,) + c[1:] for c in L['chain']], (None,) + L['end'][1:],
                  L['ik_ctrl'], L['pole'], start_fk=self.m.ik_default == 'FK')
        tw = self.m.twist
        twist_pose(B, n, sfx, "arm", n("arm_stretch", sfx), tw, True, None)
        twist_pose(B, n, sfx, "forearm", n("forearm_stretch", sfx), tw, False, n("hand", sfx))
        rows = self.feather_rows()
        if rows:
            B.prop(n("c_shoulder", sfx), FOLD_PROP, 0.0,
                   tip="0 = feathers spread as posed, 1 = each row closed onto its first feather")
        for sec, count, _ln in rows:
            first = feather_names(n, sec, 0, sfx)[0]
            for i in range(count):
                off, ctrl, df = feather_names(n, sec, i, sfx)
                c = B.con(off, 'COPY_ROTATION', "Row")
                c.target = B.rig
                c.subtarget = n(f"c_feathers_{sec}", sfx)
                c.target_space = 'LOCAL_OWNER_ORIENT'
                c.owner_space = 'LOCAL'
                c.mix_mode = 'AFTER'
                if i > 0:
                    c = B.copy_rot(off, first, "Fold")
                    B.drive(c, n("c_shoulder", sfx), FOLD_PROP)
                B.copy_tf(df, ctrl)
        if self.m.fingers:
            self._curl(B, sfx)
        for f in range(self.m.fingers):
            bases = [f"{FINGERS[f]}{j}" for j in (1, 2, 3)]
            fk_chain_pose(B, [n("c_" + b, sfx) for b in bases], [n(b, sfx) for b in bases])

    def _curl(self, B, side):
        """Drive local offsets, keeping the animator's FK channels free."""
        def name(base):
            return self.n(base, side)
        bones = B.arm.bones
        hand = name("c_hand_ik")
        B.prop(hand, "hand_curl", 0., -.4, 1., "Curl all fingers on this hand")
        digits = FINGERS[:self.m.fingers]
        outer = bones[name(digits[-1] + '1')].head_local
        sign = -1 if side == core.SFX_R else 1
        across = Vector((0, sign, 0))
        if len(digits) >= 3:
            across = (outer - bones[name('index1')].head_local).normalized() * sign
        for digit in digits:
            first = name("c_" + digit + "1")
            B.prop(first, "finger_curl", 0., -.4, 1., "Curl all three joints of this finger")
            angles = _curl_angles(digit)
            for j, angle in enumerate(angles, 1):
                pb = B.pb(name(f"mch_curl_{digit}{j}"))
                basis = pb.bone.matrix_local.to_3x3()
                axis = across.copy()
                if digit == 'thumb' and len(digits) > 1:
                    axis = basis.col[1].cross(outer - pb.bone.head_local)
                local = basis.transposed() @ axis
                local.y = 0.
                if local.length < 1e-6:
                    local = Vector((1, 0, 0))
                pb.rotation_axis_angle = (0., *local.normalized())
                driver = pb.driver_add('rotation_axis_angle', 0).driver
                driver.type = 'SCRIPTED'
                for var, owner, prop in [('digit', first, 'finger_curl'), ('grip', hand, 'hand_curl')]:
                    v = driver.variables.new()
                    v.name = var
                    v.type = 'SINGLE_PROP'
                    v.targets[0].id = B.rig
                    v.targets[0].data_path = B.pb(owner).path_from_id() + f'["{prop}"]'
                driver.expression = f"{angle} * min(1, max(-0.4, digit + grip))"


# ── leg ────────────────────────────────────────────────────────────────────

class Leg(Module):
    type_id = 'leg'
    label = "Leg"
    icon = 'leg'
    description = "Leg with IK and FK, foot with ball roll, toes"
    default_side = 'LR'
    options = ('toes', 'twist', 'ik_default')
    version = 2
    ATTACH = {'thigh': 'thigh_stretch', 'leg': 'leg_stretch', 'toes': 'toes_01'}

    def guide_specs(self, G):
        H = G.size
        specs = []
        for sfx in self.sides():
            th, le, fo, to = (self.gn(b, sfx) for b in ("thigh", "leg", "foot", "toes"))
            specs += [
                _spec(th, _mx((.055 * H, 0, .53 * H), sfx), _mx((.055 * H, -.012 * H, .29 * H), sfx)),
                _spec(le, _mx((.055 * H, -.012 * H, .29 * H), sfx), _mx((.055 * H, 0, .05 * H), sfx),
                      parent=th, connect=True),
                _spec(fo, _mx((.055 * H, 0, .05 * H), sfx), _mx((.055 * H, -.08 * H, .012 * H), sfx),
                      parent=le, connect=True),
            ]
            if self.m.toes:
                cur = G.get(fo)
                p = cur.tail.copy() if cur is not None else specs[-1]['tail']
                d = Vector((0, -1, 0))
                if cur is not None:
                    d = Vector(((cur.tail - cur.head).x, (cur.tail - cur.head).y, 0))
                    d = d.normalized() if d.length > 1e-9 else Vector((0, -1, 0))
                specs.append(_spec(to, p, p + d * (.05 * H), parent=fo, connect=True))
        return specs

    def _limb(self, sfx):
        n = self.n
        return dict(
            chain=[("thigh", n("c_thigh_fk", sfx), n("thigh_ik", sfx), n("thigh_stretch", sfx)),
                   ("leg", n("c_leg_fk", sfx), n("leg_ik", sfx), n("leg_stretch", sfx))],
            end=("foot", n("c_foot_fk", sfx), n("foot_ik", sfx), n("foot", sfx)),
            ik_ctrl=n("c_foot_ik", sfx), pole=n("c_leg_pole", sfx))

    def limb(self, sfx):
        d = self._limb(sfx)
        d['label'] = self.m.name.split('_')[0] or "Leg"
        d['reset'] = [self.n("c_foot_01", sfx)]
        if self.m.toes:
            d['match'] = [(self.n("c_toes_ik", sfx), self.n("c_toes_fk", sfx))]
        return d

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        n = self.n
        g = lambda b: B.guide(self.gn(b, sfx))
        L = self._limb(sfx)
        chain = [(g(b), fk, ik, df) for b, fk, ik, df in L['chain']]
        e = L['end']
        end = (g(e[0]), e[1], e[2], e[3])
        limb_bones(B, chain, end, par, B.deform_parent(par), L['ik_ctrl'], L['pole'],
                   hint=(0, -1, 0), ik_size=(0.06, 0.04))
        foot = g("foot")
        ik = n("c_foot_ik", sfx)
        if self.m.toes:
            toes = g("toes")
            B.new(n("c_foot_01", sfx), src=toes, parent=ik, role='CTRL', shape='ring_base',
                  scale=1.6, lock='LS')
            B.new(n("c_toes_ik", sfx), src=toes, parent=ik, role='CTRL', shape='square',
                  scale=1.2, lock='L')
            B.new(n("c_toes_fk", sfx), src=toes, parent=n("c_foot_fk", sfx), role='CTRL',
                  shape='ring', scale=1.2, lock='L')
            B.new(n("toes_01", sfx), src=toes, parent=n("foot", sfx), role='DEF', deform=True)
        else:
            d = foot.tail - foot.head
            B.new(n("c_foot_01", sfx), head=foot.tail.copy(), tail=foot.tail + d * 0.4,
                  roll=foot.roll, parent=ik, role='CTRL', shape='ring_base', scale=1.6,
                  lock='LS')
        B.new(n("foot_ik_target", sfx), src=foot, parent=n("c_foot_01", sfx))
        tw = self.m.twist
        twist_build(B, n, sfx, "thigh", g("thigh"), n("thigh_stretch", sfx), tw, True, par)
        twist_build(B, n, sfx, "leg", g("leg"), n("leg_stretch", sfx), tw, False, None)

    def build_pose(self, B, sfx):
        n = self.n
        L = self._limb(sfx)
        limb_pose(B, [(None,) + c[1:] for c in L['chain']], (None,) + L['end'][1:],
                  L['ik_ctrl'], L['pole'], target=n("foot_ik_target", sfx),
                  start_fk=self.m.ik_default == 'FK')
        tw = self.m.twist
        twist_pose(B, n, sfx, "thigh", n("thigh_stretch", sfx), tw, True, None)
        twist_pose(B, n, sfx, "leg", n("leg_stretch", sfx), tw, False, n("foot", sfx))
        if self.m.toes:
            B.copy_tf(n("toes_01", sfx), n("c_toes_ik", sfx), "IK")
            k = B.copy_tf(n("toes_01", sfx), n("c_toes_fk", sfx), "FK")
            B.drive(k, L['ik_ctrl'], "ik_fk_switch")


# ── tail ───────────────────────────────────────────────────────────────────

class Tail(Module):
    type_id = 'tail'
    label = "Tail"
    icon = 'tail'
    description = "A chain of tail bones"
    options = ('count',)

    def _names(self):
        return [f"tail_{i:02d}" for i in range(self.m.count)]

    def guide_specs(self, G):
        H = G.size
        old = self.stored_guides()
        pts = G.chain_points(old)
        force = bool(pts) and len(old) != self.m.count
        if pts:
            pts = resample(pts, self.m.count)
        else:
            pts = resample([Vector((0, .06 * H, .53 * H)), Vector((0, .40 * H, .45 * H))],
                           self.m.count)
        specs, prev = [], None
        for i, base in enumerate(self._names()):
            name = self.gn(base, core.SFX_C)
            specs.append(_spec(name, pts[i], pts[i + 1], parent=prev, force=force))
            prev = name
        return specs

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        bases = self._names()
        fk_chain_bones(B, [B.guide(self.gn(b, sfx)) for b in bases],
                       [self.n("c_" + b, sfx) for b in bases],
                       [self.n(b, sfx) for b in bases], par, B.deform_parent(par), scale=0.8)

    def build_pose(self, B, sfx):
        bases = self._names()
        fk_chain_pose(B, [self.n("c_" + b, sfx) for b in bases],
                      [self.n(b, sfx) for b in bases])


# ── custom parts ───────────────────────────────────────────────────────────

class Custom(Module):
    custom = True
    default_group = 'Custom'
    named_after_module = True
    default_name = "custom"
    has_ctrl = True
    has_def = True

    def base(self, name=None):
        return core.clean_name(self.m.name if name is None else name)

    def bases(self, name=None):
        """Bone base names (no prefix, no side) for a module name."""
        return [self.base(name)]

    def _g(self, base, sfx):
        return f"{base}_ref{sfx}"

    def all_names(self, name=None):
        out = []
        for sfx in self.sides():
            for b in self.bases(name):
                out.append(self._g(b, sfx))
                out.append(f"c_{b}{sfx}")
                out.append(f"{b}{sfx}")
            out += self.extra_names(self.base(name), sfx)
        return out

    def extra_names(self, base, sfx):
        return []

    def rename_pairs(self, old, new):
        return [(a, b) for a, b in zip(self.all_names(old), self.all_names(new)) if a != b]

    def attach(self, guide_name):
        if not guide_name:
            return ''
        body, sfx = core.split_sfx(guide_name)
        if body.endswith('_ref'):
            body = body[:-4]
        return f"{body}{sfx}" if self.has_def else f"c_{body}{sfx}"

    def _points(self, G, sfx, count):
        """Default joint positions of a new chain of count bones."""
        H = G.size
        o = Vector(G.origin) if G.origin is not None else Vector((0, 0, H * 1.02))
        d = Vector(G.direction) if G.direction is not None else Vector((0, 0, 1))
        if d.length < 1e-9:
            d = Vector((0, 0, 1))
        d.normalize()
        step = H * 0.06
        pts = [o + d * (step * i) for i in range(count + 1)]
        if self.m.side == 'LR' and G.origin is None:
            pts = [p + Vector((H * 0.12, 0, 0)) for p in pts]
        if sfx == core.SFX_R and self.m.side == 'LR':
            pts = [_mx(p, core.SFX_R) for p in pts]
        return pts

    def guide_specs(self, G):
        specs = []
        for sfx in self.sides():
            bases = self.bases()
            old = [n for n in self.stored_guides() if n.endswith(sfx)]
            pts = G.chain_points(old)
            force = bool(pts) and len(old) != len(bases)
            pts = resample(pts, len(bases)) if pts else self._points(G, sfx, len(bases))
            prev = None
            for i, b in enumerate(bases):
                name = self._g(b, sfx)
                specs.append(_spec(name, pts[i], pts[i + 1], parent=prev, force=force))
                prev = name
        return specs


class CustomBone(Custom):
    type_id = 'bone'
    label = "Bone"
    icon = 'bone'
    description = "One control and one deforming bone"
    default_name = "bone"

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        b = self.base()
        g = B.guide(self._g(b, sfx))
        B.new(f"c_{b}{sfx}", src=g, parent=par, role='CTRL', shape='cube', scale=0.5)
        B.new(f"{b}{sfx}", src=g, parent=B.deform_parent(par), role='DEF', deform=True)

    def build_pose(self, B, sfx):
        b = self.base()
        B.copy_tf(f"{b}{sfx}", f"c_{b}{sfx}")


class CustomFK(Custom):
    type_id = 'fk_chain'
    version = 2
    label = "Chain"
    icon = 'fk_chain'
    description = "Add connected guides and choose their behavior in the part settings"
    default_name = "chain"
    options = ('count',)

    def bases(self, name=None):
        b = self.base(name)
        return [f"{b}_{i + 1:02d}" for i in range(self.m.count)]

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        bases = self.bases()
        fk_chain_bones(B, [B.guide(self._g(b, sfx)) for b in bases],
                       [f"c_{b}{sfx}" for b in bases], [f"{b}{sfx}" for b in bases],
                       par, B.deform_parent(par), scale=1.0, connect_controls=True)

    def build_pose(self, B, sfx):
        bases = self.bases()
        fk_chain_pose(B, [f"c_{b}{sfx}" for b in bases], [f"{b}{sfx}" for b in bases])


class CustomIK(Custom):
    type_id = 'ik_chain'
    label = "Chain"
    icon = 'fk_chain'
    description = "A chain with an IK target, a pole and an IK / FK switch: extra limb, mechanical arm"
    default_name = "limb"
    options = ('count', 'ik_default')

    def bases(self, name=None):
        b = self.base(name)
        return [f"{b}_{i + 1:02d}" for i in range(max(2, self.m.count))]

    def extra_names(self, base, sfx):
        out = [f"c_{base}_ik{sfx}", f"c_{base}_pole{sfx}"]
        for b in self.bases(base):
            out += [f"c_{b}_fk{sfx}", f"{b}_ik{sfx}"]
        return out

    def _points(self, G, sfx, count):
        pts = super()._points(G, sfx, count)
        # a slight bend, so the IK knows which way to fold
        H = G.size
        for i in range(1, len(pts) - 1):
            pts[i] = pts[i] + Vector((0, -H * 0.01, 0))
        return pts

    def _limb(self, sfx):
        b = self.base()
        return dict(
            chain=[(x, f"c_{x}_fk{sfx}", f"{x}_ik{sfx}", f"{x}{sfx}") for x in self.bases()],
            end=None, ik_ctrl=f"c_{b}_ik{sfx}", pole=f"c_{b}_pole{sfx}")

    def limb(self, sfx):
        d = self._limb(sfx)
        d['label'] = self.m.name
        return d

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        L = self._limb(sfx)
        chain = [(B.guide(self._g(x, sfx)), fk, ik, df) for x, fk, ik, df in L['chain']]
        limb_bones(B, chain, None, par, B.deform_parent(par), L['ik_ctrl'], L['pole'],
                   hint=(0, -1, 0))

    def build_pose(self, B, sfx):
        L = self._limb(sfx)
        limb_pose(B, [(None,) + c[1:] for c in L['chain']], None, L['ik_ctrl'], L['pole'],
                  start_fk=self.m.ik_default == 'FK')


class CustomHandle(Custom):
    type_id = 'handle'
    label = "Handle"
    icon = 'handle'
    description = "A control with no deforming bone: slider, prop target, look-at target"
    default_name = "handle"
    has_def = False

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        b = self.base()
        B.new(f"c_{b}{sfx}", src=B.guide(self._g(b, sfx)), parent=par, role='CTRL',
              shape='sphere', scale=0.6)


class CustomSocket(Custom):
    type_id = 'socket'
    label = "Socket"
    icon = 'socket'
    description = "An exported bone with no control: an attach point for the game engine"
    default_name = "socket"
    has_ctrl = False

    def build_bones(self, B, sfx):
        par = self.parent_bone(sfx)
        b = self.base()
        g = B.guide(self._g(b, sfx))
        dp = B.deform_parent(par)
        B.new(f"{b}{sfx}", src=g, parent=dp or par, role='DEF', deform=True)


class Fitted(Module):
    """Existing weighted skeleton, edited through its captured guides."""
    type_id = 'fitted'
    label = "Guides"
    icon = 'guides'
    makes_bones = False
    removable = False

    def attach(self, guide_name):
        body = guide_name.replace('_ref', '')
        for name in (body, 'c_' + body, body.replace('.', '_stretch.')):
            if name in self.rig.data.bones:
                return name
        return ROOT_ATTACH

    def build_bones(self, B, sfx):
        from . import fit
        fit.rebuild(B, self.m)

    def build_pose(self, B, sfx):
        from . import fit
        fit.update_stretches(B, self.m)


TYPES = {c.type_id: c for c in (Root, Fitted, Spine, NeckHead, Arm, Leg, Tail,
                                CustomBone, CustomFK, CustomIK, CustomHandle, CustomSocket)}
BODY_ORDER = ('spine', 'neck_head', 'arm', 'leg', 'tail')
CUSTOM_ORDER = ('bone', 'fk_chain', 'handle', 'socket')


# ── IK / FK snapping ───────────────────────────────────────────────────────

def snap_limb(rig, limb, to, key=False):
    """Switch a limb to IK or FK without moving it. limb: Module.limb()."""
    import bpy
    pbs = rig.pose.bones
    vl = bpy.context.view_layer
    ik = pbs.get(limb['ik_ctrl'])
    if ik is None:
        return False
    rows = [(fk, df) for _g, fk, _ik, df in limb['chain']]
    end = limb.get('end')
    touched = []
    if to == 'FK':
        mats = [pbs[df].matrix.copy() for _fk, df in rows]
        if end is not None:
            rows.append((end[1], end[3]))
            mats.append(pbs[end[3]].matrix.copy())
        for (fk, _df), mat in zip(rows, mats):
            pbs[fk].matrix = mat
            vl.update()
            touched.append(pbs[fk])
        for ikc, fkc in limb.get('match', []):
            if ikc in pbs and fkc in pbs:
                pbs[fkc].matrix = pbs[ikc].matrix.copy()
                vl.update()
                touched.append(pbs[fkc])
        ik["ik_fk_switch"] = 1.0
    else:
        fks = [pbs[fk] for fk, _df in rows]
        for name in limb.get('reset', []):
            if name in pbs:
                pbs[name].rotation_quaternion = (1, 0, 0, 0)
                pbs[name].rotation_euler = (0, 0, 0)
                touched.append(pbs[name])
        vl.update()
        if end is not None:
            target = pbs[end[1]].matrix.copy()
            tip = pbs[end[1]].head.copy()
        else:
            last = fks[-1]
            target = last.matrix.copy()
            target.translation = last.tail
            tip = last.tail.copy()
        ik.matrix = target
        vl.update()
        touched.append(ik)
        pole = pbs.get(limb['pole'])
        if pole is not None:
            mid = fks[len(fks) // 2]
            hint = pole.head - mid.head
            pos = pole_position(fks[0].head.copy(), mid.head.copy(), tip, hint)
            mat = pole.bone.matrix_local.copy()
            mat.translation = pos
            pole.matrix = mat
            vl.update()
            touched.append(pole)
        for ikc, fkc in limb.get('match', []):
            if ikc in pbs and fkc in pbs:
                pbs[ikc].matrix = pbs[fkc].matrix.copy()
                vl.update()
                touched.append(pbs[ikc])
        ik["ik_fk_switch"] = 0.0
    if ik not in touched:
        touched.append(ik)
    if key:
        for pb in touched:
            _key(pb, ('location', _rot_path(pb), 'scale'))
        _key(ik, ('["ik_fk_switch"]',))
    rig.update_tag()
    vl.update()
    return True
