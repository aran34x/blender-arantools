"""Aran Rig: groups (visibility + colour).

The artist only uses the group list in the panel. Blender shows, hides and
colours bones through bone collections and bone colours, so apply() writes
those from the groups: one collection per group ("AR:<name>") plus three for
the bones no group holds (guides, mechanism, deform). Anything changed by
hand in Blender's own Bone Collections panel is overwritten here.
"""

from . import core
from . import props as P
from .core import DEF_COLL, GROUP_PREFIX, GUIDES_COLL, MCH_COLL


def ensure_defaults(a):
    if len(a.groups):
        return
    with P.busy():
        for name in core.DEFAULT_GROUPS:
            g = a.groups.add()
            g.name = name
            g.built_name = name
            g.key = name
            if name == "Tweaks":
                g.visible = False


def group_names(a):
    return [g.name for g in a.groups]


def _by_key(a, key):
    for g in a.groups:
        if g.key == key:
            return g.name
    return ""


def group_of(rig, bone, mods, classes):
    """Name of the group a control bone belongs to."""
    a = rig.aranrig
    names = group_names(a)
    m = mods.get(bone.get("ar_mod", bone.get("ar_fit", "")))
    if m is not None and m.group and m.group in names:
        return m.group
    sub = _sub(rig, bone)
    if a.source == 'ARP' and "ar_mod" not in bone.keys():
        # Converted: a control stays with the Auto-Rig Pro collection it was in.
        if sub == 'finger' and _by_key(a, "Fingers"):
            return _by_key(a, "Fingers")
        mine = {c.name for c in bone.collections}
        for g in a.groups:
            if g.arp_coll and g.arp_coll in mine:
                return g.name
    if sub == 'tweak' and _by_key(a, "Tweaks"):
        return _by_key(a, "Tweaks")
    if sub == 'finger' and _by_key(a, "Fingers"):
        return _by_key(a, "Fingers")
    if sub == 'feather' and _by_key(a, "Feathers"):
        return _by_key(a, "Feathers")
    cls = classes.get(m.type) if m is not None else None
    want = _by_key(a, cls.default_group if cls is not None else "Body")
    if want:
        return want
    return names[0] if names else ""


def _sub(rig, bone):
    if rig.aranrig.source == 'ARP' and "ar_sub" not in bone.keys():
        from . import arp
        return arp.sub_of(rig, bone)
    return bone.get("ar_sub", "main")


def _coll(arm, name):
    c = arm.collections.get(name)
    if c is None:
        c = arm.collections.new(name)
    return c


def _lighten(rgb, amount=0.45):
    return tuple(c + (1.0 - c) * amount for c in rgb)


def apply(rig):
    """Write bone collections, colours and selectability from the groups."""
    from . import modules
    a = rig.aranrig
    arm = rig.data
    ensure_defaults(a)
    if not _by_key(a, "Feathers") and any(
            m.type == 'arm' and (m.feathers_arm or m.feathers_forearm or m.feathers_hand)
            for m in a.modules):
        with P.busy():                    # wings get their own group, once
            g = a.groups.add()
            g.name = g.built_name = g.key = "Feathers"
    if rig.mode == 'EDIT':
        apply_visibility(rig)
        return
    mods = {m.uid: m for m in a.modules}
    guides = core.guide_owner_map(rig)
    gprops = {g.name: g for g in a.groups}
    system = {GUIDES_COLL: _coll(arm, GUIDES_COLL), MCH_COLL: _coll(arm, MCH_COLL),
              DEF_COLL: _coll(arm, DEF_COLL)}
    gcolls = {g.name: _coll(arm, GROUP_PREFIX + g.name) for g in a.groups}
    ours = set(system) | {GROUP_PREFIX + n for n in gcolls}

    converted = a.source == 'ARP'
    if converted:
        from . import arp
    for bone in arm.bones:
        role = core.role_of(rig, bone)
        if converted and "ar_sfx" not in bone.keys():
            sfx = arp.side_of(bone.name)
        else:
            sfx = bone.get("ar_sfx", core.split_sfx(bone.name)[1])
        target, rgb, lock = None, None, False
        if bone.name in guides or role == 'GUIDE':
            target = system[GUIDES_COLL]
            rgb = None if converted else core.side_color(a, core.split_sfx(bone.name)[1])
        elif role == 'CTRL':
            gname = group_of(rig, bone, mods, modules.TYPES)
            target = gcolls.get(gname)
            g = gprops.get(gname)
            own = g is not None and g.use_color
            if converted and not own and "ar_role" not in bone.keys():
                rgb = None                # Auto-Rig Pro's own colour stays
            else:
                rgb = tuple(g.color) if own else core.side_color(a, sfx)
            if rgb is not None and _sub(rig, bone) != 'main':
                rgb = _lighten(rgb)
            lock = bool(g.locked) if g is not None else False
        elif role == 'MCH':
            target = system[MCH_COLL]
        elif role == 'DEF':
            target = system[DEF_COLL]
        if target is None:
            continue
        for c in list(bone.collections):
            if c != target and (c.name in ours or c.name.startswith(GROUP_PREFIX)
                                or c.name in system):
                c.unassign(bone)
        if target.name not in [c.name for c in bone.collections]:
            target.assign(bone)
        if rgb is not None:
            core._paint(bone, rgb)
        if role == 'CTRL':
            bone.hide_select = lock

    for c in list(arm.collections_all):
        if c.name.startswith(GROUP_PREFIX) and c.name not in ours:
            arm.collections.remove(c)
        elif converted and c.name not in ours:
            c.is_visible = False          # Auto-Rig Pro's own: kept, only hidden
    apply_visibility(rig)


def limb_controls(limb):
    """Return mode-specific controls, leaving shared shoulders and digits alone."""
    fk = list(limb.get('fk', ())) or [row[1] for row in limb.get('chain', ())]
    if limb.get('end'):
        fk.append(limb['end'][1])
    ik = [limb['ik_ctrl'], limb['pole'], *limb.get('reset', ())]
    for i, f in limb.get('match', ()):
        ik.append(i)
        fk.append(f)
    return ik, fk


def ensure_limb_visibility(rig):
    """Drive pose visibility alongside the constraints, including during playback."""
    from . import ops
    if rig.mode == 'EDIT' or not rig.is_editable:
        return
    show_all = rig.aranrig.view == 'ALL'
    if rig.get('_ar_show_all_limbs') != show_all:
        rig['_ar_show_all_limbs'] = show_all
        rig.update_tag()
    anim = rig.animation_data
    used = {fc.data_path for fc in anim.drivers} if anim else set()
    for _, _, limb in ops.all_limbs(rig):
        switch = rig.pose.bones.get(limb['ik_ctrl'])
        if not switch or 'ik_fk_switch' not in switch:
            continue
        for is_fk, names in enumerate(limb_controls(limb)):
            for name in names:
                pb = rig.pose.bones.get(name)
                if not pb or not hasattr(pb, 'hide') or pb.path_from_id('hide') in used:
                    continue
                if pb.hide or core.role_of(rig, pb.bone) != 'CTRL':
                    continue
                driver = pb.driver_add('hide').driver
                driver.type = 'SCRIPTED'
                for key, path in [('ar_blend', switch.path_from_id() + '["ik_fk_switch"]'),
                                  ('ar_all', '["_ar_show_all_limbs"]')]:
                    var = driver.variables.new()
                    var.name = key
                    var.type = 'SINGLE_PROP'
                    var.targets[0].id = rig
                    var.targets[0].data_path = path
                driver.expression = 'not ar_all and ar_blend ' + ('< 0.5' if is_fk else '>= 0.5')
                used.add(pb.path_from_id('hide'))


def follow_limb_selection(rig):
    """Keep the active control usable when its counterpart becomes visible."""
    from . import ops
    active = rig.data.bones.active
    if not active or rig.aranrig.view != 'ANIMATE':
        return
    current = rig.pose.bones.get(active.name)
    if not current or not getattr(current, 'hide', False) or not current.select:
        return
    for _, _, limb in ops.all_limbs(rig):
        ik, fk = limb_controls(limb)
        if current.name not in ik + fk:
            continue
        pairs = dict(limb.get('match', ()))
        pairs.update({f: i for i, f in limb.get('match', ())})
        tip = fk[len(fk) - len(limb.get('match', ())) - 1]
        name = pairs.get(current.name, tip if current.name in ik else ik[0])
        target = rig.pose.bones.get(name)
        if (target and not target.hide and not target.bone.hide_select and not target.bone.hide
                and any(c.is_visible_effectively for c in target.bone.collections)):
            current.select = False
            target.select = True
            rig.data.bones.active = target.bone
        return


def apply_visibility(rig):
    a = rig.aranrig
    arm = rig.data
    view = a.view
    if view in {'ALL', 'ANIMATE'} and rig.mode != 'EDIT':
        ensure_limb_visibility(rig)
    if a.stage == 'SKIN' and rig.mode != 'EDIT':
        if not a.prior_display:
            a.prior_display = arm.display_type
            a.prior_names = arm.show_names
            arm.show_names = a.skin_names
        arm.display_type = 'OCTAHEDRAL'
        deform = _coll(arm, DEF_COLL)
        names = {b.name for b in core.skin_bones(rig)}
        for b in arm.bones:
            if b.name in names:
                if DEF_COLL not in b.collections:
                    deform.assign(b)
                if b.hide:
                    b['ar_hidden_before_skin'] = True
                    b.hide = False
            elif DEF_COLL in b.collections:
                deform.unassign(b)
        for c in arm.collections_all:
            c.is_solo = c == deform
        deform.is_visible = True
        return
    if a.prior_display:
        arm.display_type = a.prior_display
        a.skin_names = arm.show_names
        arm.show_names = a.prior_names
        a.prior_display = ''
        bones = arm.edit_bones if rig.mode == 'EDIT' else arm.bones
        for b in bones:
            if b.get('ar_hidden_before_skin'):
                b.hide = True
                del b['ar_hidden_before_skin']
    if view == 'EDIT' and arm.collections.get(GUIDES_COLL) is not None:
        # A bone can also belong to an original ARP collection. Solo takes
        # precedence over visibility, including on nested collections.
        for c in arm.collections_all:
            c.is_solo = c.name == GUIDES_COLL
        arm.collections[GUIDES_COLL].is_visible = True
        return
    table = {GUIDES_COLL: view in {'EDIT', 'ALL'}, MCH_COLL: view == 'ALL',
             DEF_COLL: view in {'WEIGHTS', 'ALL'}}
    for name, show in table.items():
        c = arm.collections.get(name)
        if c is not None:
            c.is_visible = show
            if hasattr(c, "is_solo"):
                c.is_solo = False
    for g in a.groups:
        c = arm.collections.get(GROUP_PREFIX + g.name)
        if c is None:
            continue
        c.is_visible = view == 'ALL' or (view == 'ANIMATE' and g.visible)
        if hasattr(c, "is_solo"):
            c.is_solo = bool(g.solo) and view == 'ANIMATE'


def on_group_renamed(rig, g):
    a = rig.aranrig
    with P.busy():
        new = g.name.strip() or "Group"
        others = {x.name for x in a.groups if x != g}
        base, i = new, 2
        while new in others:
            new = f"{base} {i}"
            i += 1
        if new != g.name:
            g.name = new
        old = g.built_name
        if old and old != new:
            for m in a.modules:
                if m.group == old:
                    m.group = new
            c = rig.data.collections.get(GROUP_PREFIX + old)
            if c is not None and rig.data.collections.get(GROUP_PREFIX + new) is None:
                c.name = GROUP_PREFIX + new
        g.built_name = new
    apply(rig)
