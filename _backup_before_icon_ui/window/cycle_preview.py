"""Gait preview: a small side-view panel in the corner of the 3D View.

Top, "Intention": the Gait Intention drawn on a generic foot, with no rig
involved, so it follows every slider immediately. A stick figure at the
current frame, the toe's path over the loop, and the planted stretch on the
ground.

Middle: the contact bar. One row per foot across the loop: solid = planted,
light = peeling off the toe, white line = current frame.

Bottom, "On <rig>": the character's real legs (hip, knee, ankle, toe) at the
current frame, over faded copies of the whole loop sampled by the last Apply
to Character or Check Cycle.

Draw code only reads data; nothing is written to bpy.data here.
"""

import math

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from . import cycle_tool as ct

_HANDLE_KEY = "arantools_cycle_preview_handle"

_BLUE = (0.30, 0.55, 1.00, 1.0)
_RED = (1.00, 0.40, 0.32, 1.0)
_GRID = (1.0, 1.0, 1.0, 0.18)
_SPINE = (0.92, 0.92, 0.92, 1.0)
_TAIL = (1.00, 0.78, 0.30, 1.0)
_TEXT = (0.92, 0.92, 0.92, 1.0)
_DIM = (0.75, 0.75, 0.75, 0.75)
_failed = [False]


# ============================================================================
# Intention sampling (pure math, cheap enough to run every redraw)
# ============================================================================

_TYPES = {
    # thigh, shin, hip height, ankle height, toe (forward, height),
    # knee bends back?, spine angle (deg), spine bone length
    'BIRD': dict(thigh=0.175, shin=0.12, hip=0.29, ankle_h=0.036, toe=(0.045, 0.011),
                 knee_back=True, spine=40.0, seg=0.05, foot_w=0.056, hip_w=0.08),
    'HUMAN': dict(thigh=0.45, shin=0.44, hip=0.93, ankle_h=0.08, toe=(0.15, 0.02),
                  knee_back=False, spine=88.0, seg=0.13, foot_w=0.10, hip_w=0.10),
}


def figure(p, rig):
    """Proportions for the Plan view: the rig's own legs when available,
    otherwise typical ones for the Body Type."""
    f = dict(_TYPES[p.body_type])
    if rig is not None and p.foot_l in rig.pose.bones:
        try:
            fwd = ct._FORWARD[p.forward]
            fr = ct._FootRig(rig, p.foot_l, fwd)
            th = ct._arp_bone(rig, ct._ARP_THIGH, p.foot_l)
            sh = ct._arp_bone(rig, ct._ARP_SHIN, p.foot_l)
            if th is not None and sh is not None:
                o_t = fr.toe0 - fr.h0
                o_a = fr.ankle0 - fr.h0
                side = fwd.cross(Vector((0, 0, 1))).normalized()
                f.update(foot_w=abs(fr.h0.dot(side)),
                         hip_w=abs(rig.data.bones[th.name].head_local.dot(side)))
                f.update(thigh=th.length, shin=sh.length,
                         hip=rig.data.bones[th.name].head_local.z,
                         ankle_h=fr.h0.z, toe=(o_t.dot(fwd), fr.toe0.z),
                         ankle=(o_a.dot(fwd), o_a.z), real=True)
        except Exception:
            pass
    return f


def knee_2d(hip, ankle, a, b, back):
    """Two-bone IK in the side view: where the knee goes."""
    d_vec = Vector((ankle.x - hip.x, ankle.z - hip.z))
    d = max(1e-6, min(d_vec.length, (a + b) * 0.999))
    cos_a = max(-1.0, min(1.0, (a * a + d * d - b * b) / (2 * a * d)))
    sin_a = math.sqrt(1 - cos_a * cos_a)
    u = d_vec.normalized()
    n = Vector((-u.y, u.x))
    k1 = Vector((hip.x, hip.z)) + a * (u * cos_a + n * sin_a)
    k2 = Vector((hip.x, hip.z)) + a * (u * cos_a - n * sin_a)
    k = min((k1, k2), key=lambda q: q.x) if back else max((k1, k2), key=lambda q: q.x)
    return Vector((k.x, 0.0, k.y))


def intention(p, L, fig):
    """Everything the Plan view draws, in metres (x forward, z up)."""
    foot = ct.NominalFoot(fig['ankle_h'], fig['toe'], fig.get('ankle', (0.0, 0.0)))
    fwd = Vector((1.0, 0.0, 0.0))
    keys = ct._plan_foot(foot, p, L, fwd, Vector((0.0, 0.0, 0.0)))
    sample = ct.keys_sampler(keys, L)
    o_toe = foot.toe0 - foot.h0
    hip_rest = fig['hip'] + p.hip_height

    def foot_at(t):
        head, theta = sample(t)
        return head, head + foot.rot(theta) @ o_toe

    def toes_at(t):
        """ankle, toe base, toe tip with the fold applied (for drawing)."""
        head, theta = sample(t)
        w = ct.toe_weight(p, L, t) * min(p.toe_intensity, 1.5)
        base = head + foot.rot(theta) @ (o_toe * 0.55)
        tip = base + foot.rot(theta + w * 1.5) @ (o_toe * 0.5)
        return head + foot.rot(theta) @ (foot.ankle0 - foot.h0), base, tip

    foot_at.toes = toes_at

    def hip_at(t):
        """Hip point (x forward, z up) at time t from the left landing:
        bounce + stride push, the same math that writes the keys."""
        up, fw = ct.hip_offset(p, L, t, 0.0)
        return Vector((fw, 0.0, hip_rest + up))

    def hip_z(t):
        return hip_at(t).z

    foot_at.hip = hip_at
    return foot_at, hip_z, foot


def arm_plan(p, rig):
    """The arm swing the Plan draws (Humanoid): the poses Read measured in
    your cycle, or a plain run swing. None when arms don't apply."""
    if not ct.is_humanoid(p):
        return None
    plan = {"back": -0.6, "front": 0.7, "bend_back": 0.4, "bend_front": 1.3,
            "out_back": 0.2, "out_front": 0.1, "fout_back": 0.1, "fout_front": -0.4,
            "shoulder_w": 0.0}
    stored = rig.get(ct._ARMPLAN_KEY) if rig is not None else None
    if stored is not None:
        try:
            plan.update({k: float(stored[k]) for k in plan if k in stored})
        except (TypeError, ValueError, KeyError):
            pass
    return plan


def arm_chain(p, L, t, plan, phase, seg, front=False):
    """Shoulder-relative elbow and hand (x forward, y up) at time t from
    the left landing. phase 0 = left arm, L / 2 = right. Your swing plus
    the Arm settings, the same sign rules as the keys. front=True: seen
    from the front instead (x = away from the body, y up)."""
    w = 2.0 * math.pi / L
    t0 = p.arm_timing * L + phase                 # this arm is back-most
    c = math.cos(w * (t - t0))
    k = (1.0 - c) / 2.0                           # 0 back .. 1 front
    up = plan["back"] + (plan["front"] - plan["back"]) * k - p.arm_swing * c
    bend = (plan["bend_back"] + (plan["bend_front"] - plan["bend_back"]) * k
            + p.elbow_bend + p.elbow_pump * math.cos(w * (t - t0 - p.arm_lag * L)))
    bend = max(0.0, bend)
    elbow = seg * Vector((math.sin(up), -math.cos(up)))
    hand = elbow + seg * Vector((math.sin(up + bend), -math.cos(up + bend)))
    if not front:
        return elbow, hand

    def seen(a_fwd, a_out):
        """A bone with these side-view / front-view angles, seen from the
        front: (outward, up)."""
        ta = max(-20.0, min(20.0, math.tan(a_fwd)))
        tb = max(-20.0, min(20.0, math.tan(a_out)))
        v = Vector((ta, tb, -1.0)) * (1.0 if math.cos(a_fwd) >= 0 else -1.0)
        v.normalize()
        return seg * Vector((v.y, v.z))
    o_up = plan["out_back"] + (plan["out_front"] - plan["out_back"]) * k + p.arms_out
    o_fo = plan["fout_back"] + (plan["fout_front"] - plan["fout_back"]) * k + p.arms_out
    e = seen(up, o_up)
    return e, e + seen(up + bend, o_fo)


def body_chain(p, L, t, n, kind, n_neck=2, seg=0.05, spine_deg=40.0):
    """2D points (x forward, z up) of a nominal spine or tail at time t
    (from the left landing), starting at the hip (0, 0). Uses the same
    waves that are keyed (bob, sway, tail, neck thrust on the last n_neck
    spine bones, hip lean)."""
    sp = [f"s{i}" for i in range(n if kind == 'SPINE' else 4)]
    tl = [f"t{i}" for i in range(n if kind == 'TAIL' else 3)]
    nk = sp[-min(n_neck, len(sp)):] if n_neck else []
    W = ct.body_waves(p, L, {'SPINE': sp, 'TAIL': tl, 'NECK': nk}, 0.0, "hip")

    def pitch(bone):
        return sum(ct.wave(c, t, L) for c in W.get(bone, []) if c['axis'] == 'pitch')

    lean = pitch("hip")
    pts = [Vector((0.0, 0.0))]
    if kind == 'SPINE':
        ang = math.radians(spine_deg) - lean
        for b in sp:
            ang -= pitch(b)                      # + pitch = nose down
            pts.append(pts[-1] + seg * Vector((math.cos(ang), math.sin(ang))))
    else:
        ang = math.radians(165) - lean
        for b in tl:
            ang -= pitch(b)
            pts.append(pts[-1] + seg * 0.8 * Vector((math.cos(ang), math.sin(ang))))
    return pts


def _chain_live(rig, names):
    P = rig.pose.bones
    pts = [P[n].head.copy() for n in names if n in P]
    if names and names[-1] in P:
        pts.append(P[names[-1]].tail.copy())
    return pts


# ============================================================================
# Drawing helpers
# ============================================================================

def _lines(coords, color, width, region, strip=True):
    if len(coords) < 2:
        return
    gpu.state.blend_set('ALPHA')
    sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    sh.uniform_float("viewportSize", (region.width, region.height))
    sh.uniform_float("lineWidth", width)
    sh.uniform_float("color", color)
    batch_for_shader(sh, 'LINE_STRIP' if strip else 'LINES',
                     {"pos": [(x, y, 0.0) for x, y in coords]}).draw(sh)


def _rect(x0, y0, x1, y1, color):
    gpu.state.blend_set('ALPHA')
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    sh.uniform_float("color", color)
    batch_for_shader(sh, 'TRIS', {"pos": [(x0, y0), (x1, y0), (x1, y1),
                                          (x0, y0), (x1, y1), (x0, y1)]}).draw(sh)


def _dot(x, y, r, color):
    _rect(x - r, y - r, x + r, y + r, color)


def _text(x, y, s, size, color=_TEXT):
    blf.size(0, size)
    blf.color(0, *color)
    blf.position(0, x, y, 0)
    blf.draw(0, s)


class _Map:
    """Fit metres (horizontal h, vertical v) into a pixel box, same scale on
    both axes."""

    def __init__(self, box, hs, vs, pad):
        x0, y0, x1, y1 = box
        h0, h1 = min(hs), max(hs)
        v0, v1 = min(vs), max(vs)
        dh, dv = max(h1 - h0, 1e-4), max(v1 - v0, 1e-4)
        self.k = min((x1 - x0 - 2 * pad) / dh, (y1 - y0 - 2 * pad) / dv)
        self.cx = (x0 + x1) / 2 - (h0 + h1) / 2 * self.k
        self.cy = y0 + pad - v0 * self.k

    def __call__(self, h, v):
        return self.cx + h * self.k, self.cy + v * self.k


# ============================================================================
# The panel
# ============================================================================

def _rig_for_preview(context, p):
    ob = context.active_object
    if ob is not None and ob.type == 'ARMATURE' and p.foot_l in ob.pose.bones:
        return ob
    for name in ct.CHAR_CACHE:
        o = bpy.data.objects.get(name)
        if o is not None and o.type == 'ARMATURE':
            return o
    return None


def _draw():
    context = bpy.context
    scene = context.scene
    p = getattr(scene, "arantools_cycle", None)
    if p is None or not p.show_preview:
        return
    # Only while the Cycle Tool is on screen (its page in an Aran Tools
    # editor): the eye button on its first card turns this overlay off.
    # ...or its section open in the Aran Tools N-panel (Animation tab), in a
    # 3D View with the sidebar showing.
    from . import tools_window
    if not (tools_window.showing('cycle_tool') or _npanel_showing(context, scene)):
        return
    region = context.region
    if region is None or region.type != 'WINDOW':
        return
    try:
        _draw_panel(context, scene, p, region)
    except Exception as e:                     # never spam every redraw
        if not _failed[0]:
            _failed[0] = True
            print("Arantools gait preview:", repr(e))


def _npanel_showing(context, scene):
    if getattr(scene, "arantools_active_tab", None) != 'ANIMATION':
        return False
    if not getattr(scene, "arantools_open_cycle_tool", False):
        return False
    area = context.area
    space = area.spaces.active if area else None
    return space is not None and space.type == 'VIEW_3D' and \
        getattr(space, "show_region_ui", False)


PANEL_W, PANEL_H = 300, 316          # preview size at scale 1


def _draw_panel(context, scene, p, region, s=None, x0=None, y0=None, bg=0.72):
    if s is None:
        s = p.preview_scale * context.preferences.system.ui_scale
    start, L = ct.loop_range(scene)
    t_now = (scene.frame_current + scene.frame_subframe - start) % L
    fps = scene.render.fps / scene.render.fps_base

    W = 300 * s
    hA, hB, hC, head = 118 * s, 30 * s, 128 * s, 16 * s
    rig = _rig_for_preview(context, p)
    total = head + hA + hB + head + hC + 8 * s
    x0 = 60 * s if x0 is None else x0
    y0 = 40 * s if y0 is None else y0
    x1 = x0 + W
    top = y0 + total

    gpu.state.blend_set('ALPHA')
    _rect(x0, y0, x1, top, (0.05, 0.05, 0.06, bg))

    # ---------------- 1. Intention --------------------------------------
    y = top - head
    _text(x0 + 8 * s, y + 4 * s, "Plan", 11 * s)
    _text(x0 + 44 * s, y + 4 * s, "(what Update writes)", 9 * s, _DIM)
    _text(x1 - 112 * s, y + 4 * s, ct.speed_text(p, fps), 10 * s, _DIM)
    f_w = (104 if ct.is_humanoid(p) else 70) * s           # arms need room
    fbox = (x1 - f_w, y - hA, x1 - 6 * s, y)             # front view
    box = (x0 + 6 * s, y - hA, fbox[0] - 4 * s, y)
    fig = figure(p, rig)
    foot_at, hip_z, nom = intention(p, L, fig)
    seg, sdeg = fig['seg'], fig['spine']
    if fig.get('real'):            # scale the body to the rig's legs
        seg = (fig['thigh'] + fig['shin']) * 0.18
    N = 48
    path = [foot_at(L * i / N) for i in range(N + 1)]
    hs = [q.x for a, b in path for q in (a, b)] + [0.0]
    vs = [q.z for a, b in path for q in (a, b)] + [0.0, hip_z(0) + p.bounce_up]
    ch = ct.chains(rig) if rig is not None else {'SPINE': [], 'TAIL': []}
    n_sp = len(ch['SPINE']) or 4
    n_tl = len(ch['TAIL']) or (3 if p.body_type == 'BIRD' else 0)
    n_nk = len(ch.get('NECK', [])) or 2
    hz0 = hip_z(0)
    for kind, n in (('SPINE', n_sp), ('TAIL', n_tl)):
        if not n:
            continue
        for q in body_chain(p, L, 0.0, n, kind, n_nk, seg, sdeg):
            hs.append(q.x)
            vs.append(hz0 + q.y + 0.04)
    m = _Map(box, hs, vs, 6 * s)
    gx0, gy = m(min(hs) - 0.03, 0.0)
    gx1, _ = m(max(hs) + 0.03, 0.0)
    _lines([(gx0, gy), (gx1, gy)], _GRID, 1.5 * s, region)
    # planted stretch: where the toe is on the ground
    flat = [b.x for a, b in path if b.z <= nom.toe0.z + 1e-4]
    if flat and not ct.is_air_run(p):
        _lines([m(min(flat), 0.0), m(max(flat), 0.0)], (1, 1, 1, 0.55), 4 * s, region)
    _lines([m(b.x, b.z) for a, b in path], (1, 1, 1, 0.22), 1.2 * s, region)
    hip = foot_at.hip(t_now - p.contact_start)
    hx, hy = m(hip.x, hip.z)
    for phase, col in ((L / 2, _RED), (0.0, _BLUE)):       # right behind
        ankle, base, tip = foot_at.toes(t_now - p.contact_start - phase)
        knee = knee_2d(hip, ankle, fig['thigh'], fig['shin'], fig['knee_back'])
        pts = [m(q.x, q.z) for q in (hip, knee, ankle, base, tip)]
        _lines(pts, col, 3 * s, region)
    t_body = t_now - p.contact_start
    aplan = arm_plan(p, rig)
    arm_front = None                    # (shoulder height, arm bone length)
    for kind, n, col in (('TAIL', n_tl, _TAIL), ('SPINE', n_sp, _SPINE)):
        if not n:
            continue
        pts = body_chain(p, L, t_body, n, kind, n_nk, seg, sdeg)
        if kind == 'SPINE' and aplan is not None and len(pts) > 1:
            # arms hang from the top of the spine, below the neck; the far
            # (right) arm first so the near one is drawn over the body
            sh = pts[max(1, len(pts) - 1 - min(n_nk, len(pts) - 2))]
            a_seg = (len(pts) - 1) * seg * 0.42
            arm_front = (hip.z + sh.y, a_seg)
            for phase, acol in ((L / 2, _RED), (0.0, _BLUE)):
                e, h = arm_chain(p, L, t_body, aplan, phase, a_seg)
                _lines([m(hip.x + q.x, hip.z + q.y) for q in (sh, sh + e, sh + h)],
                       acol, 2.2 * s, region)
        _lines([m(hip.x + q.x, hip.z + q.y) for q in pts], col, 2.5 * s, region)
    _dot(hx, hy, 3.5 * s, _TEXT)

    # front view: how wide the feet land (Feet Toward Center / Step Width)
    _rect(fbox[0], fbox[1], fbox[2], fbox[3], (1, 1, 1, 0.04))
    _text(fbox[0] + 3 * s, fbox[3] - 11 * s, "front", 8 * s, _DIM)
    fw_ = max(0.0, fig['foot_w'] * (1 - p.center_pull) + p.step_width)
    span = max(fig['hip_w'], fig['foot_w'], fw_) * 1.6
    f_top = hip.z + 0.02
    if arm_front is not None:           # room for the arms (Humanoid)
        sh_z, a_seg = arm_front
        sh_w = aplan["shoulder_w"] or fig['hip_w'] * 1.6
        span = max(span, sh_w + a_seg * 1.3)
        f_top = sh_z + a_seg * 0.5
    mf = _Map((fbox[0], fbox[1], fbox[2], fbox[3] - 12 * s), [-span, span],
              [0.0, f_top], 4 * s)
    _lines([mf(-span, 0.0), mf(span, 0.0)], _GRID, 1.2 * s, region)
    for side, phase, col in ((-1, L / 2, _RED), (1, 0.0, _BLUE)):
        ankle, base, tip = foot_at.toes(t_now - p.contact_start - phase)
        hpt = mf(side * fig['hip_w'], hip.z)
        apt = mf(side * fw_, ankle.z)
        tpt = mf(side * fw_, min(base.z, tip.z))
        _lines([hpt, apt, tpt], col, 2.5 * s, region)
    _lines([mf(-fig['hip_w'], hip.z), mf(fig['hip_w'], hip.z)], _TEXT, 2 * s, region)
    if arm_front is not None:
        _lines([mf(0.0, hip.z), mf(0.0, sh_z)], _SPINE, 2 * s, region)
        _lines([mf(-sh_w, sh_z), mf(sh_w, sh_z)], _TEXT, 2 * s, region)
        for side, phase, col in ((-1, L / 2, _RED), (1, 0.0, _BLUE)):
            e, h = arm_chain(p, L, t_body, aplan, phase, a_seg, front=True)
            _lines([mf(side * sh_w, sh_z), mf(side * (sh_w + e.x), sh_z + e.y),
                    mf(side * (sh_w + h.x), sh_z + h.y)], col, 2.2 * s, region)

    # ---------------- contact bar ----------------------------------------
    y = box[1] - 4 * s
    bx0, bx1 = x0 + 22 * s, x1 - 8 * s
    row_h = (hB - 8 * s) / 2

    def tx_(t):
        return bx0 + (bx1 - bx0) * (t / L)
    Dc = min(p.contact_frames, L * 0.8)
    Dp = min(p.toe_off_frames, Dc * 0.6)
    for k, (lab, col, phase) in enumerate((("L", _BLUE, 0.0), ("R", _RED, L / 2))):
        ry1 = y - k * (row_h + 3 * s)
        ry0 = ry1 - row_h
        _rect(bx0, ry0, bx1, ry1, (1, 1, 1, 0.07))
        _text(x0 + 8 * s, ry0 + 1 * s, lab, 10 * s, col)
        c0 = (p.contact_start + phase) % L
        for a, b, alpha in ((0.0, Dc - Dp, 0.95), (Dc - Dp, Dc, 0.45)):
            ta, tb = c0 + a, c0 + b
            for lo, hi in ((ta, min(tb, L)), (max(ta - L, 0.0), tb - L)):
                if hi > lo:
                    _rect(tx_(lo), ry0, tx_(hi), ry1, (col[0], col[1], col[2], alpha))
    px = tx_(t_now)
    _lines([(px, y + 2 * s), (px, y - hB + 4 * s)], (1, 1, 1, 0.95), 1.5 * s, region)

    # ---------------- 2. On character -------------------------------------
    y = y - hB - 2 * s
    if rig is None:
        _text(x0 + 8 * s, y - 14 * s, "Select the character's armature", 11 * s, _DIM)
        return
    _text(x0 + 8 * s, y - 12 * s, f"On {rig.name}", 11 * s)
    _text(x0 + 8 * s + blf.dimensions(0, f"On {rig.name}  ")[0], y - 12 * s,
          "(what is keyed now)", 9 * s, _DIM)
    y -= head
    box = (x0 + 6 * s, y - hC, x1 - 6 * s, y)
    fwd = ct._FORWARD[p.forward]
    feet = [n for n in (p.foot_l, p.foot_r) if n in rig.pose.bones]
    live = {n: ct.leg_points(rig, n) for n in feet}
    live = {n: v for n, v in live.items() if v is not None}
    if not live:
        _text(x0 + 8 * s, y - 20 * s, "No Auto-Rig Pro legs found", 10 * s, _DIM)
        return
    cache = ct.CHAR_CACHE.get(rig.name)
    strobes = []
    if cache:
        for f in sorted(cache["frames"])[::2]:
            for n, pts in cache["frames"][f].items():
                if pts is not None and n in live:
                    strobes.append((n, pts))
    every = [q for _n, pts in strobes for q in pts] + [q for pts in live.values() for q in pts]
    for names in ct.chains(rig).values():
        every += _chain_live(rig, names)
    for n in (p.foot_l, p.foot_r):
        pole = ct._arp_bone(rig, "c_leg_pole", n) if n in rig.pose.bones else None
        if pole is not None:
            every.append(pole.head.copy())
    hs = [q.dot(fwd) for q in every]
    vs = [q.z for q in every] + [0.0]
    m = _Map(box, hs, vs, 6 * s)
    gx0, gy = m(min(hs) - 0.02, 0.0)
    gx1, _ = m(max(hs) + 0.02, 0.0)
    _lines([(gx0, gy), (gx1, gy)], _GRID, 1.5 * s, region)
    col_of = {p.foot_l: _BLUE, p.foot_r: _RED}
    for n, pts in strobes:
        c = col_of.get(n, _TEXT)
        _lines([m(q.dot(fwd), q.z) for q in pts], (c[0], c[1], c[2], 0.13), 1.5 * s, region)
    for n in (p.foot_r, p.foot_l):                 # left drawn on top
        if n in live:
            _lines([m(q.dot(fwd), q.z) for q in live[n]], col_of.get(n, _TEXT), 3 * s, region)
    for n, col in ((p.foot_l, _BLUE), (p.foot_r, _RED)):
        pole = ct._arp_bone(rig, "c_leg_pole", n) if n in rig.pose.bones else None
        if pole is not None:
            q = pole.head
            px, py = m(q.dot(fwd), q.z)
            _rect(px - 3 * s, py - 3 * s, px + 3 * s, py + 3 * s, (col[0], col[1], col[2], 0.6))
    rch = ct.chains(rig)
    for kind, col in (('TAIL', _TAIL), ('SPINE', _SPINE)):
        pts = _chain_live(rig, rch[kind])
        if len(pts) > 1:
            _lines([m(q.dot(fwd), q.z) for q in pts], col, 2.5 * s, region)
    hip = live[next(iter(live))][0]
    _dot(*m(hip.dot(fwd), hip.z), 3.5 * s, _TEXT)
    if not cache:
        _text(x0 + 8 * s, box[1] + 2 * s, "Check Cycle to see the whole loop", 9 * s, _DIM)


# ============================================================================
# Registration
# ============================================================================

def register():
    ns = bpy.app.driver_namespace
    old = ns.get(_HANDLE_KEY)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass
    ns[_HANDLE_KEY] = bpy.types.SpaceView3D.draw_handler_add(_draw, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    ns = bpy.app.driver_namespace
    h = ns.pop(_HANDLE_KEY, None)
    if h is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
        except Exception:
            pass
