"""Cartoonize - one slider that makes keyed motion snappier.

  1. Time warp. The pose speed (how fast the whole body changes, mass weighted
     plus every bone equally, steady travel removed) is measured per frame.
     Time is stretched where it is slow and squeezed where it is fast, with
     the clip length kept: poses hold longer, the moves between them get
     quicker. The keys themselves move (the curves stay as sparse as they were
     keyed); handle lengths follow the local stretch.
  2. Snap. Each big move away from a pose (an extreme key: the channel turns or
     stops there) leaves fast - short departure handle - and settles slowly
     into the next pose - long arrival handle -, an exponential ease. Small
     wiggles are shaped less (scaled by the move's size against the channel's
     range).
  3. Anticipation (optional, off by default): the Cartoon Animation Filter
     (Wang, Drucker, Agrawala & Cohen, SIGGRAPH 2006),
         x* = x - A * sigma^2 * (G_sigma * x)'' ,
     which pulls back before a move and overshoots after it. Run on the pose
     bones' location / rotation, never on the contact controls (planted feet
     would dip and slide). The filtered curves are keyed every frame.

Same backup as the Physics Pass (anim_backup, tag "cartoon"): the first press
keeps <name>_before_cartoon hidden; Start From Original rebuilds from it.
"""

import math
import re

import bpy
import numpy as np
from bpy.props import BoolProperty, FloatProperty, StringProperty
from bpy.types import Operator, PropertyGroup

from . import anim_backup as AB
from . import ballistic as B
from .animation import _iter_action_fcurves

TAG = "cartoon"

_BONE_PATH = re.compile(r'^pose\.bones\["(.+?)"\]\.(location|rotation_euler|'
                        r'rotation_quaternion|rotation_axis_angle)$')

_SPEED_SIGMA = 1.5        # frames: smoothing of the pose speed
_MAX_STRETCH = 2.0        # x amount: furthest a frame is stretched / squeezed
_SNAP_IN = 1.5            # x amount: arrival handle lengthening at a pose
_SNAP_OUT = 0.55          # x amount: departure handle shortening at a pose
_FILTER_SECONDS = 0.1     # anticipation time scale (sigma)
_FILTER_GAIN = 1.5        # A at Anticipation = 1 (step overshoot ~ 0.24 A)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _gauss(x, sigma, cyclic):
    """Gaussian smoothing along axis 0 (sigma in frames)."""
    if sigma <= 0 or len(x) < 3:
        return x
    r = max(1, int(math.ceil(3 * sigma)))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    pad = np.pad(x, [(r, r)] + [(0, 0)] * (x.ndim - 1),
                 mode='wrap' if cyclic else 'edge')
    n = len(x)
    out = np.zeros(x.shape)
    for i, w in enumerate(k):
        out += w * pad[i:i + n]
    return out


def _is_cyclic(action):
    return any(m.type == 'CYCLES' for fc in _iter_action_fcurves(action)
               for m in fc.modifiers)


def _contacts(ob, st):
    """The real (deform) feet on the contact controls' sides, as the Physics
    Pass reads them (ballistic._prepare)."""
    ctrls = [n for n in B._names(st.contact_bones) if n in ob.pose.bones]
    if not ctrls:
        return []
    sides = {B._side(n) for n in ctrls}
    return [b.name for b in ob.data.bones
            if b.use_deform and B._category(b.name) == 'FOOT'
            and B._side(b.name) in sides] or ctrls


def _pose_speed(context, ob, frames, cyclic):
    """Per frame: weighted mean speed of the body's mass points (world space,
    steady horizontal travel removed). Also the jumps [(takeoff, landing)]
    as sample indices: their timing is physics and is kept."""
    st = context.scene.arantools_ballistic
    mass = B.mass_model(ob)
    if not mass:
        mass = [(b.name, 1.0) for b in ob.data.bones if b.length > 1e-6]
    contacts = _contacts(ob, st)
    s = B._sample(context, ob, frames, mass, contacts, [])
    flights = []
    if contacts:
        tol = st.contact_height * B._character_height(ob)
        flights, _edge = B._flights(B._contact_mask(s, tol))
    p = s.points                                   # (F, P, 3)
    F = len(frames)
    if cyclic:
        # the clip's last frame is its first one again (plus any travel)
        D = p[-1] - p[0]
        ext = np.concatenate([(p[-2] - D)[None], p, (p[1] + D)[None]])
        v = (ext[2:] - ext[:-2]) * 0.5
    else:
        v = np.gradient(p, axis=0)
    drift = (s.com[-1] - s.com[0]) / max(F - 1, 1)
    drift[2] = 0.0
    v = v - drift
    w = 0.5 * s.m / s.M + 0.5 / len(s.m)
    speed = np.einsum('p,fp->f', w, np.linalg.norm(v, axis=2))
    if cyclic:
        sm = _gauss(speed[:-1], _SPEED_SIGMA, True)
        speed = np.append(sm, sm[0])
    else:
        speed = _gauss(speed, _SPEED_SIGMA, False)
    return speed, flights


def _warp(speed, amount, flights=()):
    """u(i): new time of frame i (0 .. F-1 kept), dudt(i): local stretch.
    Frames from takeoff to landing keep real time (the body barely changes
    shape mid-air, which would read as a hold and stretch the hang time);
    the ground parts share the rest."""
    F = len(speed)
    mean = float(speed.mean())
    if amount <= 0 or F < 3 or mean < 1e-9:
        return np.arange(F, dtype=float), np.ones(F)
    x = np.clip(speed / mean, 0.02, 50.0)
    lim = 1.0 + _MAX_STRETCH * amount
    dens = np.clip(x ** (-1.5 * amount), 1.0 / lim, lim)
    iv = (dens[1:] + dens[:-1]) * 0.5                 # interval i -> i+1
    fixed = np.zeros(F - 1, bool)
    for a, b in flights:
        fixed[a:b] = True
    free = iv[~fixed].sum()
    room = (F - 1) - fixed.sum()
    if free < 1e-9 or room <= 0:
        return np.arange(F, dtype=float), np.ones(F)
    iv = np.where(fixed, 1.0, iv * room / free)
    u = np.concatenate([[0.0], np.cumsum(iv)])
    dudt = np.empty(F)
    dudt[0], dudt[-1] = iv[0], iv[-1]
    dudt[1:-1] = 0.5 * (iv[1:] + iv[:-1])
    return u, dudt


# ---------------------------------------------------------------------------
# Time warp + snap on the keys
# ---------------------------------------------------------------------------

def _retime(action, f0, f1, u, dudt, amount, cyclic, no_snap=None):
    """Move every key in [f0, f1] to its warped time, scale its handles by the
    local stretch, then snap the poses (not where no_snap(fcurve, frame)).
    Returns the frames of the snapped poses."""
    idx = np.arange(len(u), dtype=float)

    def U(x):
        return f0 + float(np.interp(x - f0, idx, u))

    def S(x):
        return float(np.interp(x - f0, idx, dudt))

    snapped = set()
    for fc in _iter_action_fcurves(action):
        kps = [k for k in fc.keyframe_points if f0 - 1e-4 <= k.co.x <= f1 + 1e-4]
        if not kps:
            continue
        # read everything before anything moves
        rows = []
        for k in kps:
            x, y = k.co.x, k.co.y
            rows.append([x, y, k.handle_left.x - x, k.handle_left.y - y,
                         k.handle_right.x - x, k.handle_right.y - y])
        ys = [r[1] for r in rows]
        rng = (max(ys) - min(ys)) if ys else 0.0
        n = len(kps)
        new_x = [U(r[0]) for r in rows]
        frozen = [bool(no_snap and no_snap(fc, r[0])) for r in rows]
        for i, (k, r) in enumerate(zip(kps, rows)):
            x, y, lx, ly, rx, ry = r
            sc = S(x)
            lx, ly, rx, ry = lx * sc, ly, rx * sc, ry
            # snap: a pose where the channel turns or stops
            prev_y = rows[i - 1][1] if i > 0 else None
            next_y = rows[i + 1][1] if i + 1 < n else None
            extreme = (prev_y is None or next_y is None
                       or (y - prev_y) * (next_y - y) <= 0.0)
            if (extreme and amount > 0 and rng > 1e-9 and not frozen[i]
                    and k.interpolation == 'BEZIER'):
                if prev_y is not None:          # arrival: settle in slowly
                    big = min(1.0, abs(y - prev_y) / (0.25 * rng))
                    f = 1.0 + _SNAP_IN * amount * big
                    lx, ly = lx * f, ly * f
                if next_y is not None:          # departure: leave fast
                    big = min(1.0, abs(next_y - y) / (0.25 * rng))
                    f = 1.0 - _SNAP_OUT * amount * big
                    rx, ry = rx * f, ry * f
                if prev_y is not None and next_y is not None:
                    snapped.add(round(new_x[i], 3))
            for side in ('handle_left_type', 'handle_right_type'):
                if getattr(k, side) in {'AUTO', 'AUTO_CLAMPED'}:
                    setattr(k, side, 'ALIGNED')
            r[2:] = [lx, ly, rx, ry]
        # handles may not cross the neighbouring key
        for i in range(n - 1):
            gap = new_x[i + 1] - new_x[i]
            out_dx, in_dx = rows[i][4], -rows[i + 1][2]
            tot = out_dx + in_dx
            if tot > 0.95 * gap > 0:
                f = 0.95 * gap / tot
                rows[i][4] *= f
                rows[i][5] *= f
                rows[i + 1][2] *= f
                rows[i + 1][3] *= f
        if cyclic and n > 1 and abs(rows[0][0] - f0) < 1e-4 \
                and abs(rows[-1][0] - f1) < 1e-4:
            rows[0][2:4] = rows[-1][2:4]        # same key across the loop
            rows[-1][4:6] = rows[0][4:6]
        for k, r, nx in zip(kps, rows, new_x):
            y = r[1]
            k.co = (nx, y)
            k.handle_left = (nx + r[2], y + r[3])
            k.handle_right = (nx + r[4], y + r[5])
        fc.update()
    return snapped


# ---------------------------------------------------------------------------
# Anticipation / overshoot (Cartoon Animation Filter)
# ---------------------------------------------------------------------------

def _anticipate(context, ob, action, f0, f1, gain, cyclic, air=(), root=None):
    """Cartoon Animation Filter on the pose bones (not the contact controls).
    The root keeps its keyed values from takeoff to landing (its arc is
    physics). Returns (bones filtered, sigma in frames)."""
    fps = context.scene.render.fps / context.scene.render.fps_base
    sigma = max(1.0, _FILTER_SECONDS * fps)
    r = max(2, int(math.ceil(3 * sigma)))
    t = np.arange(-r, r + 1, dtype=float)
    g = np.exp(-0.5 * (t / sigma) ** 2)
    g /= g.sum()
    log = (t * t / sigma ** 4 - 1.0 / sigma ** 2) * g
    log -= g * log.sum()                      # sums to 0: holds stay put
    kern = gain * sigma * sigma * log

    st = context.scene.arantools_ballistic
    skip = set(B._names(st.contact_bones))
    frames = np.arange(f0, f1 + 1)
    hold = np.zeros(len(frames))           # 1: root keeps its keyed value
    for a, b in air:
        hold[(frames > a) & (frames < b)] = 1.0
    hold = np.clip(_gauss(hold, 0.5 * sigma, cyclic) * 1.5, 0.0, 1.0) * (hold.max() > 0)
    groups = {}
    for fc in _iter_action_fcurves(action):
        m = _BONE_PATH.match(fc.data_path)
        if not m or m.group(1) in skip or m.group(1) not in ob.pose.bones:
            continue
        if len(fc.keyframe_points) < 2:
            continue
        groups.setdefault((m.group(1), m.group(2)), []).append(fc)

    bones = set()
    for (bone, kind), fcs in groups.items():
        vals = {}
        for fc in fcs:
            x = np.array([fc.evaluate(float(f)) for f in frames])
            if np.ptp(x) < 1e-6:
                continue
            body = x[:-1] if cyclic else x
            pad = np.pad(body, (r, r), mode='wrap' if cyclic else 'edge')
            y = body - np.convolve(pad, kern[::-1], mode='valid')
            if cyclic:
                y = np.append(y, y[0])
            if bone == root:
                y = y + hold * (x - y)
            vals[fc] = y
        if not vals:
            continue
        if kind == 'rotation_quaternion' and len(fcs) == 4:
            q = np.stack([vals.get(fc, np.array([fc.evaluate(float(f))
                          for f in frames])) for fc in
                          sorted(fcs, key=lambda c: c.array_index)], axis=1)
            q /= np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-9)
            vals = {fc: q[:, fc.array_index] for fc in fcs}
        for fc, y in vals.items():
            for k in [k for k in fc.keyframe_points
                      if f0 - 1e-4 <= k.co.x <= f1 + 1e-4][::-1]:
                fc.keyframe_points.remove(k, fast=True)
            for f, v in zip(frames, y):
                fc.keyframe_points.insert(float(f), float(v), options={'FAST'})
            fc.update()
        bones.add(bone)
    return len(bones), sigma


# ---------------------------------------------------------------------------
# Settings, operators, panel
# ---------------------------------------------------------------------------

class ARANTOOLS_PG_Cartoon(PropertyGroup):
    amount: FloatProperty(
        name="Cartoonize", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        description="How snappy: poses hold longer, the moves between them get "
                    "quicker, and each big move leaves fast and settles slowly "
                    "into the next pose (exponential ease). The clip length is "
                    "kept")
    anticipation: FloatProperty(
        name="Anticipation", default=0.0, min=0.0, max=1.0, subtype='FACTOR',
        description="Pull back before each move and overshoot after it "
                    "(Cartoon Animation Filter). Planted feet (the contact "
                    "controls) are left alone. The filtered curves get a key "
                    "on every frame")
    from_original: BoolProperty(
        name="Start From Original", default=True,
        description="Every press starts again from the animation as it was "
                    "before the first Cartoonize, so the sliders can be tweaked "
                    "and pressed again. Off: cartoonize the current result "
                    "again (stacks)")
    report: StringProperty(default="")


def _check(op, context):
    ob = context.active_object
    action = AB.action_of(ob)
    if AB.is_backup(action, TAG):
        op.report({'ERROR'}, f"'{action.name}' is a Cartoonize backup. "
                             "Make the animation itself active.")
        return None
    return ob


class ARANTOOLS_OT_Cartoonize(Operator):
    """Make the active armature's animation snappier with the sliders above:
longer holds, quicker moves, fast departures and slow settles, optional
anticipation and overshoot. The first press keeps the original
(<name>_before_cartoon); Restore Original puts it back"""
    bl_idname = "arantools.cartoonize"
    bl_label = "Cartoonize"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (ob is not None and ob.type == 'ARMATURE'
                and AB.action_of(ob) is not None)

    def execute(self, context):
        ob = _check(self, context)
        if ob is None:
            return {'CANCELLED'}
        st = context.scene.arantools_cartoon
        if st.amount <= 0 and st.anticipation <= 0:
            self.report({'ERROR'}, "Cartoonize and Anticipation are both 0.")
            return {'CANCELLED'}
        action = AB.prepare(context, ob, TAG, st.from_original)
        f0, f1 = B._scene_range(context.scene)
        if f1 - f0 < 3:
            self.report({'ERROR'}, "The frame range is too short.")
            return {'CANCELLED'}
        cyclic = _is_cyclic(action)
        frames = list(range(f0, f1 + 1))
        lines = []

        root = context.scene.arantools_ballistic.root_bone
        root_path = f'pose.bones["{root}"].'
        speed, flights = _pose_speed(context, ob, frames, cyclic)
        air = [(frames[a], frames[b]) for a, b in flights]

        def no_snap(fc, x):          # the root's jump arc is physics
            return (fc.data_path.startswith(root_path)
                    and any(a < x < b for a, b in air))

        if st.amount > 0:
            u, dudt = _warp(speed, st.amount, flights)
            poses = _retime(action, f0, f1, u, dudt, st.amount, cyclic, no_snap)
            air = [(f0 + u[a], f0 + u[b]) for a, b in flights]  # new time
            lines.append(f"Holds up to x{dudt.max():.1f} longer, fast moves "
                         f"down to x{dudt.min():.2f}")
            lines.append(f"{len(poses)} poses snapped (leave fast, settle slow)")
        if flights:
            lines.append(f"{len(flights)} jump(s): airtime and arc kept")
        if st.anticipation > 0:
            n, sigma = _anticipate(context, ob, action, f0, f1,
                                   _FILTER_GAIN * st.anticipation, cyclic,
                                   air, root)
            lines.append(f"Anticipation / overshoot on {n} bones "
                         f"(~{2 * sigma:.0f} frames)")
        if cyclic:
            lines.append("Looping clip: the loop stays seamless")
        context.view_layer.update()
        st.report = "\n".join(lines)
        for ln in lines:
            print("[Cartoonize]", ln)
        self.report({'INFO'}, "Cartoonize done - the report is in the panel.")
        return {'FINISHED'}


class ARANTOOLS_OT_CartoonRestore(Operator):
    """Put back the animation as it was before the first Cartoonize. The
cartoon version is kept as <name>_cartoon (hidden with the backups) to compare"""
    bl_idname = "arantools.cartoon_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (ob is not None and ob.type == 'ARMATURE'
                and AB.backup_of(AB.action_of(ob), TAG) is not None)

    def execute(self, context):
        name = AB.restore(context, context.active_object, TAG)
        context.scene.arantools_cartoon.report = ""
        self.report({'INFO'}, f"Restored '{name}'. The cartoon version is "
                              f"'{name}_cartoon'.")
        return {'FINISHED'}


def draw_inline(layout, context):
    ob = context.active_object
    st = context.scene.arantools_cartoon
    if ob is None or ob.type != 'ARMATURE':
        layout.label(text="Select an armature with a keyed animation.",
                     icon='INFO')
        return
    box = layout.box()
    c = box.column(align=True)
    c.prop(st, "amount", slider=True)
    c.prop(st, "anticipation", slider=True)
    c.separator()
    c.prop(st, "from_original")

    row = layout.row(align=True)
    row.scale_y = 1.5
    row.operator(ARANTOOLS_OT_Cartoonize.bl_idname, icon='IPO_EXPO')
    layout.row(align=True).operator(ARANTOOLS_OT_CartoonRestore.bl_idname,
                                    icon='RECOVER_LAST')
    if st.report:
        c = layout.box().column(align=True)
        for ln in st.report.split("\n"):
            c.label(text=ln)


classes = [ARANTOOLS_PG_Cartoon, ARANTOOLS_OT_Cartoonize,
           ARANTOOLS_OT_CartoonRestore]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_cartoon = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_Cartoon)


def unregister():
    if hasattr(bpy.types.Scene, "arantools_cartoon"):
        del bpy.types.Scene.arantools_cartoon
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
