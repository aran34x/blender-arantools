"""Physics Preview - the Physics Pass' result, shown before it is applied.

With Preview on (Muscle Sim), the pass is solved in the background on a
throwaway copy of the animation and drawn in the viewport; nothing is keyed
until the Physics Pass button is pressed:

  Ghost    the corrected body, the character's own meshes skinned onto the
           solved segments (a stick figure when the rig has no mesh). Hidden
           on frames where it sits on the animation (after applying).
  Path     the centre of mass: keyed (grey) and corrected (orange on the
           floor, blue in the air - the jump arcs), a tick per frame.
  Feet     the sole points pinned to the floor, the support area under them
           and the balance point: where the floor's push acts (the line from
           it to the centre of mass is that push), from the body's path and
           spin (physics_corrector.off_balance). Green inside the support
           area, red outside - the body would topple there (Balance in the
           panel keeps it inside).

Preview Only: the character's meshes are hidden and the ghost is drawn
solid in their place, also with the viewport's overlays off - the result
plays as it would look applied. The meshes come back when it, the ghost or
the preview is turned off, when another object becomes active, before the
file is saved and when the addon is turned off (_solo_sync).

Live: after every edit of the keys or the settings the preview solves again
(once the edit is done: not while dragging, not during playback).

How it runs (a timer, _tick):
  1. read (blocking, a fraction of a second): a copy of the animation the
     pass would start from (the original with Start From Original) goes on
     the armature, the jump timing / slow-downs retime it, the keys are
     read; then the real animation, frame range and frame are put back and
     the copy is removed. (muscle_sim.read_steps)
  2. solve (a slice per tick, the viewport stays live): pure maths on what
     was read. (muscle_sim.math_steps)
The ghost shows the result at the frame it would be on after the pass (jump
timing can make the clip shorter or longer).
"""

import hashlib
import time
import traceback

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, FloatProperty, FloatVectorProperty
from bpy.types import Operator, PropertyGroup
from mathutils import Vector

from . import anim_backup as AB
from . import ballistic as B
from . import muscle_sim as MS
from . import physics_corrector as PC
from .animation import _assign_action, _iter_action_fcurves

TAG = "physics"
_SLICE = 0.02        # s of solving per tick
_IDLE = 0.25         # s between checks for edits
_SETTLE = 0.3        # s the keys must stay unchanged before a new solve
_SAME = 0.004        # m: a ghost this close to the animation is not drawn
_INFL = 3            # segments a ghost vertex follows

_ST = {}             # result, job, seen, error, skin, ...


def _tag_redraw():
    wm = bpy.context.window_manager
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def _on_show(self, context):
    _ST.pop('error', None)
    _ST.pop('failed', None)
    _ST['since'] = 0.0
    _ensure_timer()
    _solo_now()
    _tag_redraw()


def _on_look(self, context):
    _solo_now()
    _tag_redraw()


class ARANTOOLS_PG_PhysicsPreview(PropertyGroup):
    show: BoolProperty(
        name="Preview", default=False, update=_on_show,
        description="Show what the Physics Pass would do, in the viewport, "
                    "before applying it: a ghost of the corrected body, the "
                    "centre of mass' path and the planted feet. Nothing is "
                    "keyed (Muscle Sim)")
    live: BoolProperty(
        name="Live", default=True, update=_on_show,
        description="Solve the preview again after every edit of the keys or "
                    "the settings (once the edit is done). Off: only with "
                    "Update")
    ghost: BoolProperty(
        name="Ghost", default=True, update=_on_look,
        description="The corrected body. Hidden on frames where it sits on "
                    "the animation")
    path: BoolProperty(
        name="Path", default=True, update=_on_look,
        description="The centre of mass: keyed (grey) and corrected (orange "
                    "on the floor, blue in the air), a tick per frame")
    feet: BoolProperty(
        name="Feet", default=True, update=_on_look,
        description="The planted sole points, the support area and the "
                    "balance point (where the floor's push acts): green "
                    "inside the support area, red outside")
    solo: BoolProperty(
        name="Preview Only", default=False, update=_on_look,
        description="Show just the preview: the character is hidden and the "
                    "corrected body is drawn solid in its place (also with "
                    "overlays off), so it plays as it would look applied. "
                    "The character comes back when this or the preview is "
                    "turned off")
    opacity: FloatProperty(
        name="Opacity", default=0.5, min=0.05, max=1.0, subtype='FACTOR',
        update=_on_look, description="How solid the ghost is")
    color: FloatVectorProperty(
        name="Colour", subtype='COLOR', size=3, min=0.0, max=1.0,
        default=(0.25, 0.75, 1.0), update=_on_look,
        description="Colour of the ghost")
    show_report: BoolProperty(name="What it would do", default=False)


def settings(scene):
    return getattr(scene, "arantools_physics_preview", None)


# ---------------------------------------------------------------------------
# What the preview is of
# ---------------------------------------------------------------------------

class _Ctx:
    def __init__(self, scene, view_layer, ob):
        self.scene, self.view_layer, self.active_object = scene, view_layer, ob


class _Op:
    """Stands in for the operator: keeps what the pass reports."""
    def __init__(self):
        self.errors = []

    def report(self, kind, msg):
        if 'ERROR' in kind:
            self.errors.append(msg)


def _source(ctx, ob, own=None):
    """(the animation the pass would start from, its backup or None): the
    backup with Start From Original - unless the action is the original
    itself, edited since (anim_backup.edit_state; `own` when the caller
    knows)."""
    action = AB.action_of(ob)
    b = AB.backup_of(action, TAG)
    if b is None or not B.settings(ctx, ob).from_original:
        return action, None
    if own is None:
        own = AB.edit_state(action, TAG) == 'OWN'
    return (action, None) if own else (b, b)


_SKIP = {"rna_type", "report", "name"}


def _hash_group(h, pg):
    if pg is None:
        return
    for p in pg.bl_rna.properties:
        n = p.identifier
        if n in _SKIP or n.startswith("show_") or p.type in {"POINTER",
                                                             "COLLECTION"}:
            continue
        v = getattr(pg, n)
        h.update(f"{n}={v!r};".encode())


def _hover_original(action, back):
    """The action's hover ranges in the frames of the animation the pass
    starts from (as muscle_sim.hover_to_backup writes them)."""
    rs = MS.hover_ranges(action)
    if back is None:
        return [[int(round(a)), int(round(e))] for a, e in rs]
    tm = MS.timemap(action, TAG)
    inv = None if tm is None else (tm[1], tm[0])
    return [[int(round(MS.tm_apply(inv, a))), int(round(MS.tm_apply(inv, e)))]
            for a, e in rs]


def _range(scene, action, back):
    """The frame range the pass would start from."""
    k = AB._k(TAG)
    if back is not None:
        rng = back.get(k['range'])
        if rng is not None:
            return int(rng[0]), int(rng[1])
        return scene.frame_start, scene.frame_end - int(action.get(k['shift'], 0))
    return scene.frame_start, scene.frame_end


def quick_sig(ctx, ob, own=None):
    """What the pass' result depends on besides the keys (cheap, read every
    tick): the settings, hover frames, frame range."""
    scene = ctx.scene
    action = AB.action_of(ob)
    _src, back = _source(ctx, ob, own)
    h = hashlib.blake2b(digest_size=16)
    h.update(ob.name.encode())
    _hash_group(h, getattr(action, "arantools_muscle", None))
    _hash_group(h, getattr(action, "arantools_ballistic", None))
    h.update(repr((_hover_original(action, back), _range(scene, action, back),
                   scene.use_preview_range,
                   (scene.frame_preview_start, scene.frame_preview_end)
                   if scene.use_preview_range else None,
                   scene.render.fps, scene.render.fps_base)).encode())
    return h.hexdigest()


def signature(ctx, ob):
    """Everything the pass' result depends on, as one hash: the keys it
    starts from and quick_sig."""
    src, back = _source(ctx, ob)
    return quick_sig(ctx, ob, back is None) + AB.keys_hash(src)


def _watch(ctx, ob, now):
    """(hash of the keys the pass starts from, edits here the pass would not
    use, the action is its own original). The keys are hashed when something
    changed (an Action update, another action / backup, Start From Original)
    or once a second; the backup's every 10 s."""
    c = _ST.setdefault('keys', {})
    action = AB.action_of(ob)
    back = AB.backup_of(action, TAG)
    if back is not None and not B.settings(ctx, ob).from_original:
        back = None
    key = (action.name, action.as_pointer(),
           None if back is None else (back.name, back.as_pointer()))
    if not (_ST.pop('dirty', False) or c.get('key') != key
            or now - c.get('at', 0.0) > 1.0):
        return c['src'], c['edited'], c['own']
    ah = AB.keys_hash(action)
    if back is None:
        sh, edited, own = ah, False, False
    else:
        if c.get('bid') != key[2] or now - c.get('back_at', 0.0) > 10.0:
            c.update(back=AB.keys_hash(back), bid=key[2], back_at=now)
        state = AB.edit_state(action, TAG, ah, c['back'])
        own = state == 'OWN'
        edited = state == 'RESULT'
        sh = ah if own else c['back']
    c.update(key=key, at=now, src=sh, edited=edited, own=own)
    return sh, edited, own


def why_not(ctx, ob):
    """None when the preview can run on `ob`, else why not."""
    if ob is None or ob.type != 'ARMATURE':
        return "Select the armature."
    action = AB.action_of(ob)
    if action is None:
        return "The armature has no animation."
    if AB.is_backup(action, TAG):
        return "This is a Physics Pass backup."
    if B.settings(ctx, ob).method != 'MUSCLE':
        return "The preview shows Muscle Sim (set Method)."
    if ob.mode not in {'OBJECT', 'POSE'}:
        return "Leave Edit Mode."
    return None


# ---------------------------------------------------------------------------
# 1. Read (blocking; the file is as it was afterwards)
# ---------------------------------------------------------------------------

_POSE = (('location', 3), ('rotation_quaternion', 4), ('rotation_euler', 3),
         ('scale', 3))


def _pose_get(ob):
    out = {}
    n = len(ob.pose.bones)
    for attr, size in _POSE:
        a = np.empty(n * size, np.float32)
        ob.pose.bones.foreach_get(attr, a)
        out[attr] = a
    return out


def _pose_put(ob, pose):
    """Poses not keyed yet come back (reading the keys set every frame).
    True when there were any."""
    now = _pose_get(ob)
    if any(len(now[a]) != len(pose[a]) for a, _ in _POSE):
        return False
    if all(np.allclose(now[a], pose[a], atol=1e-6) for a, _ in _POSE):
        return False
    for attr, _size in _POSE:
        ob.pose.bones.foreach_set(attr, pose[attr])
    ob.update_tag(refresh={'DATA'})
    return True


def _repose():
    """Putting the frame range back makes Blender apply the animation once
    more a moment later (a frame notifier): poses not keyed yet are put
    back again on the ticks after a read."""
    rp = _ST.get('repose')
    if not rp:
        return
    ob = bpy.data.objects.get(rp[0])
    if ob is not None and ob.type == 'ARMATURE':
        _pose_put(ob, rp[1])
    rp[2] -= 1
    if rp[2] <= 0:
        _ST.pop('repose', None)


def read(ctx, ob):
    """What the solve needs of the animation as it is now (muscle_sim's Q),
    or (None, why). The armature gets a throwaway copy of the animation for
    the read; action, slot, frame range, frame and pose are put back."""
    scene = ctx.scene
    op = _Op()
    action = AB.action_of(ob)
    segs = MS.check(ob, B.settings(ctx, ob), op)
    if segs is None:
        return None, op.errors[-1]
    src, back = _source(ctx, ob)
    k = AB._k(TAG)
    ad = ob.animation_data
    slot = getattr(ad, "action_slot", None)
    slot_id = slot.identifier if slot is not None else None
    keep = (scene.frame_start, scene.frame_end, scene.frame_preview_start,
            scene.frame_preview_end, scene.frame_current, scene.frame_subframe)
    pose = _pose_get(ob)
    hover = _hover_original(action, back)
    rng = _range(scene, action, back)
    scratch = src.copy()
    scratch.name = "~physics_preview"
    scratch.use_fake_user = False
    Q = None
    try:
        for key in (k['is_backup'], k['range']):
            if key in scratch.keys():
                del scratch[key]
        if back is not None:
            AB.copy_settings(action, scratch)
            MS._set_hover(scratch, hover)
            scene.frame_start, scene.frame_end = rng
        _assign_action(ob, scratch)
        if slot_id is not None:
            same = next((s for s in scratch.slots if s.identifier == slot_id),
                        None)
            if same is not None:
                ad.action_slot = same
        ctx.view_layer.update()
        len0 = B._scene_range(scene)
        Q = PC.drain(MS.read_steps(ctx, ob, op, TAG, scratch, segs))
        if Q is not None:
            len1 = B._scene_range(scene)
            Q['grow'] = (len1[1] - len1[0]) - (len0[1] - len0[0])
            Q['segs'] = segs
            # the rest pose of the segments: the ghost's bind
            Q['rest'] = [MS._rest_frame(ob, s) for s in segs]
    finally:
        ad.action = action
        if slot is not None:
            try:
                ad.action_slot = slot
            except Exception:
                traceback.print_exc()
        for attr, v in zip(("frame_start", "frame_end", "frame_preview_start",
                            "frame_preview_end"), keep[:4]):
            if getattr(scene, attr) != v:
                setattr(scene, attr, v)
        bpy.data.actions.remove(scratch)
        scene.frame_set(keep[4], subframe=keep[5])
        ctx.view_layer.update()
        if _pose_put(ob, pose):
            _ST['repose'] = [ob.name, pose, 3]
    if Q is None:
        return None, (op.errors[-1] if op.errors else "Nothing to preview.")
    return Q, None


# ---------------------------------------------------------------------------
# 2. Result
# ---------------------------------------------------------------------------

def build(Q, name, action, sig):
    """The solved Q as what the drawing needs (numpy, world)."""
    sim, frames, rig = Q['sim'], Q['frames'], Q['rig']
    F = len(frames)
    X = np.array([[tuple(x) for x, _q in row] for row in sim], np.float32)
    Rm = np.array([[[tuple(r) for r in q.to_matrix()] for _x, q in row]
                   for row in sim], np.float32)
    com = np.array([tuple(c) for c in Q['com']], float)
    com0 = np.array([tuple(c) for c in Q['com0']], float)
    flight = np.array(Q['flight'], bool)
    held = np.array(Q['held'], bool)
    floor = Q['floor']
    # the support area under the planted soles, the point where the floor's
    # push acts and how far outside the area that is (muscle_sim.math_steps)
    hulls = [PC.support(Q['pins'][k])[0] for k in range(F)]
    zmp = np.asarray(Q['zmp'], float)
    out = np.asarray(Q['off'], float)
    # the ghost's bind: per segment, rest rotation (transposed) and COM
    rest_x = np.array([tuple(x) for x, _q in Q['rest']], np.float32)
    rest_rt = np.array([[tuple(r) for r in q.to_matrix().transposed()]
                        for _x, q in Q['rest']], np.float32)
    # the segments' start points in their own frames (stick figure)
    ends = []
    for i in range(len(rig.segs)):
        x, q = Q['keys'][0][i][0], Q['keys'][0][i][1]
        ends.append(tuple(q.conjugated() @ (Q['keys'][0][i][2] - x)))
    heads = np.array([tuple(rig.head_off[s.name]) for s in rig.segs],
                     np.float32)
    height = float(X[0, :, 2].max() - floor) or 1.0
    bad = list(Q['bad'])
    return dict(
        ob=name, action=action, sig=sig, frames=frames, f0=frames[0],
        cyclic=Q['cyclic'], period=Q['period'], X=X, Rm=Rm, com=com,
        com0=com0, flight=flight, held=held, pins=Q['pins'], hulls=hulls,
        zmp=zmp, out=out, floor=floor, height=height, rest_x=rest_x,
        rest_rt=rest_rt, ends=np.array(ends, np.float32), heads=heads,
        refs=[s.ref for s in rig.segs], names=[s.name for s in rig.segs],
        lines=list(Q['lines']) + [MS.loose_line(rig, Q['rows'], sim)],
        grow=Q['grow'], bad=bad, travel=X[-1, 0] - X[0, 0],
        stamp=time.time(), took=0.0)


def frame_index(R, frame):
    """(row of the result shown at `frame`, world offset) or (None, None)."""
    k = int(round(frame)) - R['f0']
    n = len(R['frames'])
    if R['cyclic']:
        per = n - 1
        turns = k // per
        return k - turns * per, R['travel'] * np.float32(turns)
    if 0 <= k < n:
        return k, np.zeros(3, np.float32)
    return None, None


# ---------------------------------------------------------------------------
# Ghost: the character's meshes, skinned onto the solved segments
# ---------------------------------------------------------------------------

_SOLO = "arantools_preview_hidden"      # on a mesh Preview Only has hidden


def _meshes(ob):
    out = []
    for o in bpy.data.objects:
        if o.type != 'MESH' or o.hide_viewport or not len(o.data.vertices):
            continue
        if any(m.type == 'ARMATURE' and m.object is ob and m.show_viewport
               for m in o.modifiers):
            if not o.get(_SOLO):         # hidden by Preview Only: still ours
                try:
                    if not o.visible_get():
                        continue
                except Exception:
                    pass
            out.append(o)
    return out


def _skin_key(ob):
    return (ob.name,) + tuple((o.name, o.data.name, len(o.data.vertices),
                               len(o.data.polygons)) for o in _meshes(ob))


def _side(name):
    return name[-1] if name[-2:] in ('.l', '.r') else ''


def _bone_segment(ob, segs):
    """Deform bone -> segment: the segment built on it, else the nearest
    segment (rest pose) on the same side."""
    bones = ob.data.bones
    mw = ob.matrix_world
    exact = {}
    for i, s in enumerate(segs):
        for n in (s.end[0], s.start[0]):
            exact.setdefault(n, i)
    for i, s in enumerate(segs):
        exact[s.ref] = i
    A = np.array([tuple(MS._rest_pt(ob, bones[s.start[0]], s.start[1]))
                  for s in segs])
    Bp = np.array([tuple(MS._rest_pt(ob, bones[s.end[0]], s.end[1]))
                   for s in segs])
    sides = [_side(s.name) for s in segs]
    E = Bp - A
    L2 = np.maximum((E * E).sum(1), 1e-9)

    def of(name):
        if name in exact:
            return exact[name]
        b = bones.get(name)
        if b is None:
            return -1
        p = np.array(tuple(mw @ ((b.head_local + b.tail_local) * 0.5)))
        t = np.clip(((p - A) * E).sum(1) / L2, 0.0, 1.0)
        d = np.linalg.norm(A + E * t[:, None] - p, axis=1)
        sd = _side(name)
        if sd:
            d = np.where(np.array([x in ('', sd) for x in sides]), d, np.inf)
        return int(np.argmin(d))
    return of


def build_skin(ob, segs):
    """The ghost's mesh: rest positions (world), triangles, and per vertex
    the _INFL segments it follows with their weights (-1: stays put)."""
    of = _bone_segment(ob, segs)
    P, T, I, W = [], [], [], []
    base = 0
    for o in _meshes(ob):
        me = o.data
        n = len(me.vertices)
        co = np.empty(n * 3, np.float32)
        me.vertices.foreach_get('co', co)
        M = np.array(o.matrix_world, np.float32)
        co = co.reshape(n, 3) @ M[:3, :3].T + M[:3, 3]
        me.calc_loop_triangles()
        m = len(me.loop_triangles)
        tri = np.empty(m * 3, np.int32)
        me.loop_triangles.foreach_get('vertices', tri)
        g2s = [of(vg.name) for vg in o.vertex_groups]
        idx = np.full((n, _INFL), -1, np.int32)
        w = np.zeros((n, _INFL), np.float32)
        for v in me.vertices:
            acc = {}
            for ge in v.groups:
                s = g2s[ge.group] if ge.group < len(g2s) else -1
                if s >= 0 and ge.weight > 0.0:
                    acc[s] = acc.get(s, 0.0) + ge.weight
            if not acc:
                continue
            top = sorted(acc.items(), key=lambda kv: -kv[1])[:_INFL]
            tot = sum(x for _s, x in top)
            for j, (s, x) in enumerate(top):
                idx[v.index, j] = s
                w[v.index, j] = x / tot
        w[idx[:, 0] < 0, 0] = 1.0
        P.append(co)
        T.append(tri.reshape(m, 3) + base)
        I.append(idx)
        W.append(w)
        base += n
    if not P:
        return None
    return dict(P=np.ascontiguousarray(np.vstack(P), np.float32),
                T=np.ascontiguousarray(np.vstack(T).astype(np.uint32)),
                I=np.vstack(I), W=np.vstack(W))


def ghost_points(R, skin, k, off):
    """The skinned vertices of the result's row k (world, float32)."""
    S = len(R['names'])
    A = np.empty((S + 1, 3, 3), np.float32)
    t = np.empty((S + 1, 3), np.float32)
    A[:S] = R['Rm'][k] @ R['rest_rt']
    t[:S] = R['X'][k] + off - np.einsum('sab,sb->sa', A[:S], R['rest_x'])
    A[S] = np.eye(3, dtype=np.float32)        # -1: stays at rest
    t[S] = 0.0
    P, I, W = skin['P'], skin['I'], skin['W']
    out = np.zeros_like(P)
    for j in range(I.shape[1]):
        wj = W[:, j]
        use = wj > 0.0
        if not use.any():
            continue
        ij = I[use, j]
        out[use] += wj[use, None] * (np.einsum('nab,nb->na', A[ij], P[use])
                                     + t[ij])
    return np.ascontiguousarray(out, np.float32)


def same_as_animation(R, ob, k, off):
    """The armature already stands where the result's row k is."""
    mw = ob.matrix_world
    pbs = ob.pose.bones
    for i, ref in enumerate(R['refs']):
        pb = pbs.get(ref)
        if pb is None:
            continue
        h = R['X'][k, i] + off + R['Rm'][k, i] @ R['heads'][i]
        if (mw @ pb.head - Vector(h.tolist())).length > _SAME:
            return False
    return True


# ---------------------------------------------------------------------------
# The job (a timer)
# ---------------------------------------------------------------------------

def _busy_ui(wm):
    """Someone is dragging, playing or running a tool."""
    for win in wm.windows:
        if getattr(win.screen, "is_animation_playing", False):
            return True
        if len(getattr(win, "modal_operators", ())):
            return True
    return False


def status(scene):
    """(text, icon) for the panel."""
    if _ST.get('error'):
        return _ST['error'], 'ERROR'
    if _ST.get('job') is not None:
        return f"Solving {int(_ST.get('done', 0.0) * 100)}%", 'SORTTIME'
    R = _ST.get('result')
    if R is None:
        return "Waiting", 'SORTTIME'
    if _ST.get('stale'):
        pv = settings(scene)
        return ("Edited - updating" if pv is not None and pv.live
                else "Edited - press Update"), 'FILE_REFRESH'
    return f"Up to date ({R['took']:.1f} s)", 'CHECKMARK'


def result_for(ob):
    R = _ST.get('result')
    if R is None or ob is None or R['ob'] != ob.name:
        return None
    a = AB.action_of(ob)
    if a is None or a.name != R['action']:
        return None
    return R


def _tick():
    try:
        wait = _step()
    except Exception as e:
        traceback.print_exc()
        _ST.pop('job', None)
        _ST['error'] = f"Preview failed: {e}"
        _ST['failed'] = _ST.get('seen')
        try:
            _tag_redraw()
        except Exception:
            pass
        wait = 1.0
    _solo_now()
    return wait


# ---------------------------------------------------------------------------
# Preview Only: the character's meshes hidden while the ghost stands in
# ---------------------------------------------------------------------------

def solo_on(scene, ob):
    """Preview Only is showing `ob`'s ghost in place of its meshes."""
    pv = settings(scene)
    return (pv is not None and pv.show and pv.solo and pv.ghost
            and _ST.get('skin') is not None
            and _ST.get('shader', True) is not False
            and result_for(ob) is not None)


def _solo_sync(scene, view_layer, ob):
    """Hide the meshes the ghost is made of while Preview Only shows it, and
    show them again as soon as it does not. Only meshes hidden here carry
    _SOLO; one the artist hid stays hidden."""
    names = _ST.get('solo')
    if names is None:                # first look: left hidden in this file?
        names = _ST['solo'] = {o.name for o in bpy.data.objects
                               if o.get(_SOLO)}
    want = set()
    if scene is not None and solo_on(scene, ob):
        want = {t[0] for t in (_ST.get('skin_key') or ())[1:]}
    changed = False
    for name in names - want:
        o = bpy.data.objects.get(name)
        if o is None or not o.get(_SOLO):
            continue
        del o[_SOLO]
        for vl in ([view_layer] if view_layer is not None else
                   [v for sc in bpy.data.scenes for v in sc.view_layers]):
            try:
                o.hide_set(False, view_layer=vl)
            except RuntimeError:
                pass                 # not in this view layer
        changed = True
    names &= want
    for name in want:
        o = bpy.data.objects.get(name)
        if o is None:
            continue
        try:
            if not o.hide_get(view_layer=view_layer):
                o.hide_set(True, view_layer=view_layer)
                o[_SOLO] = True
                changed = True
        except RuntimeError:
            continue
        if o.get(_SOLO):
            names.add(name)
    if changed:
        _tag_redraw()
    return changed


def _solo_now():
    try:
        wm = bpy.context.window_manager
        if not wm.windows:
            return
        win = wm.windows[0]
        _solo_sync(win.scene, win.view_layer, win.view_layer.objects.active)
    except Exception:
        if not _ST.get('solo_failed'):
            _ST['solo_failed'] = True
            traceback.print_exc()


def _solo_off():
    """Every mesh Preview Only has hidden is shown again."""
    try:
        _solo_sync(None, None, None)
    except Exception:
        traceback.print_exc()


def _finish(job, Q, ob, sig):
    R = build(Q, ob.name, AB.action_of(ob).name, sig)
    R['took'] = time.time() - job['t0']
    _ST['result'] = R
    _ST['stale'] = False
    _ST.pop('batch', None)
    key = _skin_key(ob)
    if _ST.get('skin_key') != key:
        _ST['skin'] = build_skin(ob, Q['segs'])
        _ST['skin_key'] = key
        _ST.pop('ibo', None)


def _step():
    wm = bpy.context.window_manager
    if not wm.windows:
        return 1.0
    _repose()
    win = wm.windows[0]
    scene, view_layer = win.scene, win.view_layer
    pv = settings(scene)
    if pv is None or not pv.show:
        _ST.pop('job', None)
        return 1.0
    from . import physics_pass
    if physics_pass.running():
        _ST.pop('job', None)
        return 0.5
    ob = view_layer.objects.active
    ctx = _Ctx(scene, view_layer, ob)
    why = why_not(ctx, ob)
    if why:
        if _ST.get('error') != why:
            _ST['error'] = why
            _ST['failed'] = None
            _ST.pop('job', None)
            _tag_redraw()
        return 0.5
    job = _ST.get('job')
    now = time.time()
    if any(getattr(w.screen, "is_animation_playing", False)
           for w in wm.windows):
        # playback: a running solve goes on, nothing new is read
        if job is None:
            return _IDLE
        sig = job['sig']
    else:
        src, edited, own = _watch(ctx, ob, now)
        sig = quick_sig(ctx, ob, own) + src
        if edited != _ST.get('edited'):
            _ST['edited'] = edited
            _tag_redraw()
    if sig != _ST.get('seen'):
        _ST['seen'], _ST['since'] = sig, now
    if _ST.get('error') and _ST.get('failed') != sig:
        _ST.pop('error', None)
        _tag_redraw()

    if job is not None:
        if job['sig'] != sig or job['ob'] != ob.name:
            _ST.pop('job', None)             # edited meanwhile: start over
            return 0.05
        end = time.perf_counter() + _SLICE
        try:
            while time.perf_counter() < end:
                _label, _ST['done'] = next(job['gen'])
        except StopIteration as e:
            _ST.pop('job', None)
            _finish(job, e.value, ob, sig)
        _tag_redraw()
        return 0.01

    R = result_for(ob)
    if R is not None and R['sig'] == sig:
        if _ST.get('stale'):
            _ST['stale'] = False
            _tag_redraw()
        return _IDLE
    if not _ST.get('stale') and R is not None:
        _ST['stale'] = True
        _tag_redraw()
    if _ST.get('failed') == sig:
        return _IDLE
    if not (pv.live or _ST.get('force')):
        return _IDLE
    if now - _ST.get('since', 0.0) < _SETTLE or _busy_ui(wm):
        return 0.1
    _ST.pop('force', None)
    t0 = time.time()
    _ST['failed'] = sig              # until it works: no retry loop on a crash
    Q, err = read(ctx, ob)
    if Q is None:
        _ST['error'] = err
        _tag_redraw()
        return _IDLE
    _ST.pop('failed', None)
    _ST['job'] = dict(gen=MS.math_steps(Q), sig=sig, ob=ob.name, t0=t0)
    _ST['done'] = 0.0
    _tag_redraw()
    return 0.01


_TIMER_KEY = "arantools_physics_preview_timer"
_DRAW_KEY = "arantools_physics_preview_draw"
_LOAD_KEY = "arantools_physics_preview_load"
_DEPS_KEY = "arantools_physics_preview_deps"
_SAVE_KEY = "arantools_physics_preview_save"


def _ensure_timer():
    ns = bpy.app.driver_namespace
    old = ns.get(_TIMER_KEY)
    if old is not None and bpy.app.timers.is_registered(old):
        if old is _tick:
            return
        bpy.app.timers.unregister(old)
    bpy.app.timers.register(_tick, first_interval=0.1, persistent=True)
    ns[_TIMER_KEY] = _tick


class ARANTOOLS_OT_PhysicsPreviewUpdate(Operator):
    """Solve the preview again now"""
    bl_idname = "arantools.physics_preview_update"
    bl_label = "Update"

    def execute(self, context):
        _ST['force'] = True
        _ST['since'] = 0.0
        _ST.pop('failed', None)
        _ST.pop('error', None)
        if _ST.get('result') is not None:
            _ST['result']['sig'] = None
        _ensure_timer()
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

_GHOST_VERT = """
void main()
{
  vec4 v = viewMat * vec4(pos, 1.0);
  vpos = v.xyz;
  gl_Position = projMat * v;
}
"""

_GHOST_FRAG = """
void main()
{
  vec3 n = normalize(cross(dFdx(vpos), dFdy(vpos)));
  vec3 e = mix(normalize(-vpos), vec3(0.0, 0.0, 1.0), ortho);
  float f = abs(dot(n, e));
  float rim = (1.0 - f) * (1.0 - f);
  vec3 c = color.rgb * (0.45 + 0.55 * f) + vec3(0.35 * rim);
  /* solid (Preview Only): the overlay is laid over the scene by its alpha */
  float a = mix(color.a * (0.55 + 0.45 * rim), 1.0, solid);
  /* the picked colour is a display colour; the viewport wants linear */
  fragColor = vec4(pow(c, vec3(2.2)), a);
}
"""


def _ghost_shader():
    """The ghost's shader (lit by its facing, brighter rim), or False."""
    if 'shader' in _ST:
        return _ST['shader']
    import gpu
    sh = False
    try:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', "viewMat")
        info.push_constant('MAT4', "projMat")
        info.push_constant('VEC4', "color")
        info.push_constant('FLOAT', "ortho")
        info.push_constant('FLOAT', "solid")
        info.vertex_in(0, 'VEC3', "pos")
        iface = gpu.types.GPUStageInterfaceInfo("arantools_ghost_iface")
        iface.smooth('VEC3', "vpos")
        info.vertex_out(iface)
        info.fragment_out(0, 'VEC4', "fragColor")
        info.vertex_source(_GHOST_VERT)
        info.fragment_source(_GHOST_FRAG)
        sh = gpu.shader.create_from_info(info)
    except Exception:
        traceback.print_exc()      # the ghost falls back to a stick figure
    _ST['shader'] = sh
    return sh


def _ghost_batch(R, skin, k, off):
    import gpu
    key = (R['stamp'], k, tuple(np.round(off, 4).tolist()))
    hit = _ST.get('batch')
    if hit is not None and hit[0] == key:
        return hit[1]
    pts = ghost_points(R, skin, k, off)
    fmt = gpu.types.GPUVertFormat()
    fmt.attr_add(id="pos", comp_type='F32', len=3, fetch_mode='FLOAT')
    vbo = gpu.types.GPUVertBuf(len=len(pts), format=fmt)
    vbo.attr_fill(id="pos", data=pts)
    ibo = _ST.get('ibo')
    if ibo is None:
        ibo = _ST['ibo'] = gpu.types.GPUIndexBuf(type='TRIS', seq=skin['T'])
    batch = gpu.types.GPUBatch(type='TRIS', buf=vbo, elem=ibo)
    _ST['batch'] = (key, batch)
    return batch


class _Geo:
    """Triangles and thick lines collected for one draw."""
    def __init__(self):
        self.tv, self.tc = [], []
        self.lv, self.lc = [], []

    def tri(self, a, b, c, col):
        self.tv += [a, b, c]
        self.tc += [col, col, col]

    def disc(self, c, r, ax, ay, col, n=12):
        c = tuple(float(v) for v in c)
        ring = []
        for i in range(n):
            t = 2.0 * np.pi * i / n
            cs, sn = r * float(np.cos(t)), r * float(np.sin(t))
            ring.append((c[0] + cs * ax[0] + sn * ay[0],
                         c[1] + cs * ax[1] + sn * ay[1],
                         c[2] + cs * ax[2] + sn * ay[2]))
        for i in range(n):
            self.tri(c, ring[i], ring[(i + 1) % n], col)

    def line(self, a, b, col, col2=None):
        self.lv += [tuple(float(v) for v in a), tuple(float(v) for v in b)]
        self.lc += [col, col2 or col]


def _flush(geo, width, region):
    import gpu
    from gpu_extras.batch import batch_for_shader
    if geo.tv:
        sh = gpu.shader.from_builtin('SMOOTH_COLOR')
        batch_for_shader(sh, 'TRIS', {"pos": geo.tv, "color": geo.tc}).draw(sh)
    if geo.lv:
        sh = gpu.shader.from_builtin('POLYLINE_SMOOTH_COLOR')
        sh.bind()
        sh.uniform_float("viewportSize", (region.width, region.height))
        sh.uniform_float("lineWidth", width)
        batch_for_shader(sh, 'LINES', {"pos": geo.lv, "color": geo.lc}).draw(sh)


_C_GROUND = (1.0, 0.55, 0.1)
_C_AIR = (0.25, 0.7, 1.0)
_C_KEYED = (0.75, 0.75, 0.75)
_C_GOOD = (0.3, 1.0, 0.4)
_C_BAD = (1.0, 0.2, 0.15)
_C_PIN = (1.0, 0.85, 0.2)


def _draw():
    try:
        _draw_all()
    except Exception:
        if not _ST.get('draw_failed'):
            _ST['draw_failed'] = True
            traceback.print_exc()
    finally:
        try:
            import gpu
            gpu.state.blend_set('NONE')
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)
            gpu.state.color_mask_set(True, True, True, True)
        except Exception:
            pass


def _draw_all():
    import gpu
    context = bpy.context
    scene = context.scene
    pv = settings(scene)
    if pv is None or not pv.show:
        return
    sd = context.space_data
    if sd is None:
        return
    ob = context.view_layer.objects.active
    solo = solo_on(scene, ob)        # the ghost alone, also without overlays
    over = sd.overlay.show_overlays
    if not (over or solo):
        return
    R = result_for(ob)
    if R is None:
        return
    rv3d = context.region_data
    region = context.region
    k, off = frame_index(R, scene.frame_current)
    if k is None and solo:           # outside the clip: its first / last pose
        k = 0 if scene.frame_current < R['f0'] else len(R['frames']) - 1
        off = np.zeros(3, np.float32)
    H = R['height']
    vi = rv3d.view_matrix.inverted()
    right = tuple(vi.col[0][:3])
    up = tuple(vi.col[1][:3])
    fade = 0.45 if _ST.get('stale') else 1.0
    floor = R['floor'] + 0.002 * H

    # ----- ghost -----
    if pv.ghost and k is not None and (solo or not same_as_animation(
            R, ob, k, off)):
        skin = _ST.get('skin')
        sh = _ghost_shader() if skin is not None else False
        col = (*pv.color, pv.opacity * fade)
        if skin is not None and sh:
            batch = _ghost_batch(R, skin, k, off)
            sh.bind()
            sh.uniform_float("viewMat", rv3d.view_matrix)
            sh.uniform_float("projMat", rv3d.window_matrix)
            sh.uniform_float("color", col)
            sh.uniform_float("ortho", 0.0 if rv3d.is_perspective else 1.0)
            sh.uniform_float("solid", 1.0 if solo else 0.0)
            gpu.state.depth_test_set('LESS_EQUAL')
            gpu.state.depth_mask_set(True)
            gpu.state.blend_set('NONE')
            if solo:                             # in the character's place
                batch.draw(sh)
                gpu.state.depth_mask_set(False)
            else:
                gpu.state.color_mask_set(False, False, False, False)
                batch.draw(sh)                   # depth only: one clean layer
                gpu.state.color_mask_set(True, True, True, True)
                gpu.state.depth_mask_set(False)
                gpu.state.blend_set('ALPHA')
                batch.draw(sh)
        else:
            # no mesh on this rig: a stick figure
            geo = _Geo()
            for i in range(len(R['names'])):
                x = R['X'][k, i] + off
                e = R['Rm'][k, i] @ R['ends'][i]
                geo.line(x + e, x - e, (*pv.color, 0.9 * fade))
            gpu.state.blend_set('ALPHA')
            gpu.state.depth_test_set('ALWAYS')
            _flush(geo, 4.0, region)

    gpu.state.blend_set('ALPHA')
    gpu.state.depth_mask_set(False)

    # ----- feet: pins, support area, balance point -----
    if pv.feet and over:
        geo = _Geo()
        fx, fy = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
        seen = set()
        for row in R['pins']:
            for p in row:
                if p is None:
                    continue
                key = (round(p.x, 3), round(p.y, 3))
                if key in seen:
                    continue
                seen.add(key)
                geo.disc((p.x, p.y, floor), 0.006 * H, fx, fy,
                         (*_C_PIN, 0.25 * fade), 8)
        if k is not None:
            o2 = (float(off[0]), float(off[1]))
            hull = [(x + o2[0], y + o2[1]) for x, y in R['hulls'][k]]
            hc = _C_BAD if R['out'][k] > MS.OFF_BALANCE else _C_GOOD
            for i in range(1, len(hull) - 1):
                geo.tri((*hull[0], floor), (*hull[i], floor),
                        (*hull[i + 1], floor), (*hc, 0.18 * fade))
            if len(hull) > 1:
                for i in range(len(hull)):
                    a, b = hull[i], hull[(i + 1) % len(hull)]
                    geo.line((*a, floor), (*b, floor), (*hc, 0.9 * fade))
            for p in R['pins'][k]:
                if p is not None:
                    geo.disc((p.x + o2[0], p.y + o2[1], floor), 0.012 * H,
                             fx, fy, (*_C_PIN, 0.95 * fade), 10)
        gpu.state.depth_test_set('LESS_EQUAL')
        _flush(geo, 2.0, region)
        if k is not None and not np.isnan(R['zmp'][k, 0]):
            geo = _Geo()
            z = (R['zmp'][k, 0] + float(off[0]),
                 R['zmp'][k, 1] + float(off[1]), floor)
            c = R['com'][k] + off
            hc = _C_BAD if R['out'][k] > MS.OFF_BALANCE else _C_GOOD
            geo.line(z, c, (*hc, 0.9 * fade), (*hc, 0.15 * fade))
            geo.disc(z, 0.02 * H, fx, fy, (*hc, 1.0 * fade), 16)
            gpu.state.depth_test_set('ALWAYS')
            _flush(geo, 2.0, region)

    # ----- centre of mass paths -----
    if pv.path and over:
        n = len(R['frames'])
        for depth, dim in (('ALWAYS', 0.3), ('LESS_EQUAL', 1.0)):
            geo = _Geo()
            for i in range(n - 1):
                geo.line(R['com0'][i], R['com0'][i + 1],
                         (*_C_KEYED, 0.5 * dim * fade))
            gpu.state.depth_test_set(depth)
            _flush(geo, 1.5, region)
            geo = _Geo()
            for i in range(n - 1):
                air = R['flight'][i] and R['flight'][i + 1]
                geo.line(R['com'][i], R['com'][i + 1],
                         (*(_C_AIR if air else _C_GROUND), dim * fade))
            for i in range(n):
                geo.disc(R['com'][i], 0.006 * H, right, up,
                         (*(_C_AIR if R['flight'][i] else _C_GROUND),
                          dim * fade), 6)
            _flush(geo, 3.0, region)
        if k is not None:
            geo = _Geo()
            geo.disc(R['com0'][k] + off, 0.014 * H, right, up,
                     (*_C_KEYED, 0.9 * fade), 16)
            c = _C_AIR if R['flight'][k] else _C_GROUND
            geo.disc(R['com'][k] + off, 0.024 * H, right, up,
                     (1.0, 1.0, 1.0, fade), 20)
            geo.disc(R['com'][k] + off, 0.018 * H, right, up,
                     (*c, fade), 20)
            gpu.state.depth_test_set('ALWAYS')
            _flush(geo, 2.0, region)


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

def _spans(frames, most=6):
    spans, cur = [], [frames[0]]
    for f in frames[1:]:
        if f > cur[-1] + 1:
            spans.append(cur)
            cur = []
        cur.append(f)
    spans.append(cur)
    return ", ".join(f"{s[0]}-{s[-1]}" if len(s) > 1 else f"{s[0]}"
                     for s in spans[:most]) + (" ..." if len(spans) > most else "")


def draw_panel(layout, context, muscle):
    scene = context.scene
    pv = settings(scene)
    if pv is None:
        return
    box = layout.box()
    row = box.row(align=True)
    row.prop(pv, "show", icon='HIDE_OFF' if pv.show else 'HIDE_ON',
             toggle=True)
    if not pv.show:
        return
    row.prop(pv, "live", toggle=True, icon='FILE_REFRESH')
    if not pv.live:
        row.operator(ARANTOOLS_OT_PhysicsPreviewUpdate.bl_idname, text="",
                     icon='PLAY')
    if not muscle:
        box.label(text="The preview shows Muscle Sim (set Method).",
                  icon='INFO')
        return
    row = box.row(align=True)
    row.prop(pv, "ghost", toggle=True)
    row.prop(pv, "path", toggle=True)
    row.prop(pv, "feet", toggle=True)
    row = box.row(align=True)
    row.active = pv.ghost
    row.prop(pv, "solo", toggle=True,
             icon='SOLO_ON' if pv.solo else 'SOLO_OFF')
    row = box.row(align=True)
    sub = row.row(align=True)
    sub.active = not (pv.solo and pv.ghost)      # Preview Only is solid
    sub.prop(pv, "opacity", slider=True)
    row.prop(pv, "color", text="")
    text, icon = status(scene)
    box.label(text=text, icon=icon)
    if _ST.get('edited'):
        c = box.column(align=True)
        c.label(text="Keys edited here are not used:", icon='ERROR')
        c.label(text="the pass starts from the original.", icon='BLANK1')
        c.operator("arantools.physics_set_original",
                   text="Use My Edits (Set as Original)", icon='PINNED')
    R = result_for(context.active_object)
    if R is None:
        return
    c = box.column(align=True)
    if R['grow']:
        c.label(text=f"The clip would be {R['grow']:+d} frames", icon='TIME')
    if R['bad']:
        c.label(text=f"Off balance: frames {_spans(R['bad'])}", icon='ERROR')
    c.prop(pv, "show_report", icon='TRIA_DOWN' if pv.show_report
           else 'TRIA_RIGHT', emboss=False)
    if pv.show_report:
        for ln in R['lines']:
            c.label(text=ln)


# ---------------------------------------------------------------------------

@persistent
def _on_load(_dummy):
    _ST.clear()


@persistent
def _on_save(_dummy):
    _solo_off()          # the file keeps the character visible; the next
                         # tick hides it again


@persistent
def _on_depsgraph(_scene, depsgraph):
    if depsgraph.id_type_updated('ACTION'):
        _ST['dirty'] = True


classes = [ARANTOOLS_PG_PhysicsPreview, ARANTOOLS_OT_PhysicsPreviewUpdate]


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.arantools_physics_preview = bpy.props.PointerProperty(
        type=ARANTOOLS_PG_PhysicsPreview)
    ns = bpy.app.driver_namespace
    old = ns.get(_DRAW_KEY)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass
    if not bpy.app.background:
        ns[_DRAW_KEY] = bpy.types.SpaceView3D.draw_handler_add(
            _draw, (), 'WINDOW', 'POST_VIEW')
    old = ns.get(_LOAD_KEY)
    if old in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(old)
    bpy.app.handlers.load_post.append(_on_load)
    ns[_LOAD_KEY] = _on_load
    old = ns.get(_DEPS_KEY)
    if old in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(old)
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    ns[_DEPS_KEY] = _on_depsgraph
    old = ns.get(_SAVE_KEY)
    if old in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(old)
    bpy.app.handlers.save_pre.append(_on_save)
    ns[_SAVE_KEY] = _on_save
    _ensure_timer()


def unregister():
    ns = bpy.app.driver_namespace
    old = ns.pop(_TIMER_KEY, None)
    if old is not None and bpy.app.timers.is_registered(old):
        bpy.app.timers.unregister(old)
    old = ns.pop(_DRAW_KEY, None)
    if old is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(old, 'WINDOW')
        except Exception:
            pass
    old = ns.pop(_LOAD_KEY, None)
    if old in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(old)
    old = ns.pop(_DEPS_KEY, None)
    if old in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(old)
    old = ns.pop(_SAVE_KEY, None)
    if old in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(old)
    _solo_off()
    _ST.clear()
    if hasattr(bpy.types.Scene, "arantools_physics_preview"):
        del bpy.types.Scene.arantools_physics_preview
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
