"""Physics Pass - the one button: make a rough keyed animation physical.

Two methods (Method in the panel, ballistic.settings(...).method):

  Muscle Sim (default, muscle_sim.py): the keyed animation is the intention
     and a body with masses and muscles performs it - stiffness / wobble per
     body part, feet on the floor, gravity, jumps on their own momentum. Every
     part changes; loops come back seamless.
  Quick (ground_pass.py + ballistic.py): only the hips. Ground: the balance
     point stays over the planted feet and the body never falls faster than
     gravity. Air: the centre of mass follows a gravity parabola and the spin
     keeps constant angular momentum.

Every animation keeps its own settings, report and Hover Frames (on the
action; anim_backup.CARRY moves the settings along when a rebuild / Restore
swaps the action for a copy of its backup).

Both methods share one backup: the first press keeps the animation as it was
(<name>_before_physics, fake user, hidden in Animation Organization like the
Cycle Tool's backups). With Start From Original every press rebuilds from it,
so the settings and even the method can be changed and pressed again without
stacking. After Restore Original / Set as Original the animation is the
original itself: keys edited on it since are used by the next press (it
becomes the backup; anim_backup.edit_state).

Preview (physics_preview.py): the Muscle Sim result drawn in the viewport
before anything is keyed - ghost body, centre of mass path, planted feet,
balance point - solved again after every edit.

The button runs the pass as a job a slice at a time (a modal timer), so the
viewport stays live: progress in the panel and the status bar, Esc or Cancel
puts everything back as it was before the press. Undo is held off while it
runs (it would pull the data out from under the job).
"""

import time
import traceback

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import IntProperty
from bpy.types import Operator

from . import ballistic as B
from . import ground_pass as G
from . import anim_backup as AB
from . import muscle_sim as MS
from . import physics_corrector as PC
from . import physics_preview as PV
from .animation import _assign_action

TAG = "physics"     # anim_backup keys: arantools_physics_backup / _is_backup ...
_SLICE = 0.04       # s of work per timer tick: the viewport redraws between


def backup_of(action):
    return AB.backup_of(action, TAG)


def _action(ob):
    return AB.action_of(ob)


# ---------------------------------------------------------------------------
# The running job (one at a time)
# ---------------------------------------------------------------------------

_JOB = {}           # running: label, done, cancel


def running():
    # a job that stopped ticking (its operator died) no longer blocks
    return bool(_JOB) and time.time() - _JOB.get('tick', 0.0) < 10.0


class _Ctx:
    """What the job reads of the context, kept from the press (a modal
    operator's context is only good for the call it is passed to)."""
    def __init__(self, context, ob):
        self.scene = context.scene
        self.view_layer = context.view_layer
        self.active_object = ob


def _quick_steps(context, ob, op):
    """Method = Quick, as a step generator. Returns the report lines, or None
    (nothing changed)."""
    st = B.settings(context, ob)
    if not (st.do_air or st.do_balance or st.do_push):
        op.report({'ERROR'}, "Turn on Jumps, Balance and/or Push.")
        return None
    if B._prepare(context, ob, op) is None:
        return None
    yield ("Starting", 0.0)

    MS.hover_to_backup(_action(ob), TAG)
    AB.prepare(context, ob, TAG, st.from_original)
    st = B.settings(context, ob)            # the action may be a new copy now
    action = _action(ob)
    hover = MS.hover_ranges(action)
    tm = MS.timemap(action, TAG)
    g0, g1 = B._scene_range(context.scene)

    P = B._prepare(context, ob, op)
    yield ("Checking the balance", 0.05)
    gs0, s0, _ = G.check(context, ob, P)
    before = G.describe(gs0, s0, P)

    moved = 0.0
    if st.do_balance or st.do_push:
        yield ("Balance", 0.3)
        moved = G.run_ground(context, ob, P)
    air = []
    if st.do_air:
        P['hover'] = hover
        air = yield from PC.part(B.run_air_steps(context, ob, P), 0.5, 0.85)
        for mp in P['maps']:
            tm = MS.tm_then(tm, g0, g1, mp)
        MS._set_hover(action, hover)
        MS._store_timemap(action, TAG, tm)

    yield ("Checking the result", 0.9)
    P = B._prepare(context, ob, op)
    gs1, s1, _ = G.check(context, ob, P)
    after = G.describe(gs1, s1, P)

    if st.show_helpers:
        B._key_empty(context, f"{ob.name}_COM", s1.frames, s1.com,
                     'SPHERE', ob)
        pts = np.column_stack([gs1.zmp, np.full(len(s1.frames), gs1.zg)])
        B._key_empty(context, f"{ob.name}_Balance", s1.frames, pts,
                     'CONE', ob)

    lines = []
    if hover:
        txt = ", ".join(f"{int(round(a))}-{int(round(b))}" for a, b in hover)
        lines.append(f"Hover frames {txt}: no jump arcs there")
    if st.do_balance or st.do_push:
        lines.append(f"Hips moved up to {moved * P['unit'] * 100:.1f} cm")
        for b_, a_ in zip(before, after):
            head = b_.split(':')[0]
            lines.append(f"{head}: {b_.split(': ', 1)[1]}  ->  "
                         f"{a_.split(': ', 1)[1]}")
    return lines + air


def _snapshot(context, ob, tag=TAG):
    """The animation as it is before the press, for Cancel."""
    a = _action(ob)
    sc = context.scene
    snap = a.copy()
    snap.name = a.name + f"_{tag}_snap"
    snap.use_fake_user = False
    snap[AB._k(tag)['is_version']] = True        # hidden while the job runs
    return dict(snap=snap, name=a.name, fake=a.use_fake_user,
                had_backup=AB.backup_of(a, tag) is not None,
                rng=(sc.frame_start, sc.frame_end,
                     sc.frame_preview_start, sc.frame_preview_end),
                frame=sc.frame_current)


def _rollback(scene, ob, S, tag=TAG):
    """Everything back as it was before the press."""
    snap = S['snap']
    cur = _action(ob)
    made = (AB.backup_of(cur, tag)
            if cur is not None and not S['had_backup'] else None)
    if cur is not None and cur is not snap:
        cur.name = S['name'] + f"_{tag}_cancelled"
    del snap[AB._k(tag)['is_version']]
    snap.name = S['name']
    snap.use_fake_user = S['fake']
    _assign_action(ob, snap)
    if cur is not None and cur is not snap:
        if cur.users - int(cur.use_fake_user) > 0:     # NLA, another rig
            cur[AB._k(tag)['is_version']] = True
        else:
            bpy.data.actions.remove(cur)
    if made is not None:
        bpy.data.actions.remove(made)
    (scene.frame_start, scene.frame_end,
     scene.frame_preview_start, scene.frame_preview_end) = S['rng']
    scene.frame_set(S['frame'])


def _redraw(context):
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES', 'TIMELINE', 'DOPESHEET_EDITOR',
                             'GRAPH_EDITOR'}:
                area.tag_redraw()


class JobRunner:
    """The modal job runner as a mixin (not registered itself): runs the
step generator _job(context, ob) returns a slice at a time, so the viewport
stays live; Esc / Cancel puts the animation back as it was. A tool gives
_job, _done(ob, lines), tag and what (pose_walk.py uses it too)."""

    tag = TAG                   # anim_backup tag
    what = "Physics Pass"       # its name in messages

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not running() and ob is not None and ob.type == 'ARMATURE'
                and _action(ob) is not None)

    def execute(self, context):
        """Start to end in one go (scripts, Adjust Last Operation)."""
        ob = context.active_object
        gen = self._job(context, ob)
        if gen is None:
            return {'CANCELLED'}
        lines = PC.drain(gen)
        if lines is None:
            return {'CANCELLED'}
        self._done(ob, lines)
        return {'FINISHED'}

    def invoke(self, context, event):
        ob = context.active_object
        gen = self._job(context, ob)
        if gen is None:
            return {'CANCELLED'}
        self._ob = ob
        self._scene = context.scene
        self._gen = gen
        self._snap = _snapshot(context, ob, self.tag)
        self._started = False
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.01, window=context.window)
        wm.modal_handler_add(self)
        _JOB.clear()
        _JOB.update(label="Starting", done=0.0, cancel=False, ob=ob.name,
                    tick=time.time())
        return {'RUNNING_MODAL'}

    def _end(self, context):
        context.window_manager.event_timer_remove(self._timer)
        try:
            context.workspace.status_text_set(None)
        except Exception:
            pass
        _JOB.clear()
        _redraw(context)

    def _cancel(self, context, why=None):
        try:
            self._gen.close()
        except Exception:
            traceback.print_exc()
        try:
            if self._started:
                _rollback(self._scene, self._ob, self._snap, self.tag)
            else:                   # stopped before it changed anything
                bpy.data.actions.remove(self._snap['snap'])
        except Exception:
            traceback.print_exc()
        self._end(context)
        if why:
            self.report({'WARNING'}, why)
        return {'CANCELLED'}

    def modal(self, context, event):
        try:
            return self._modal(context, event)
        except Exception as e:
            traceback.print_exc()
            return self._cancel(context, f"{self.what} failed ({e}); the "
                                         "animation is as it was.")

    def _modal(self, context, event):
        _JOB['tick'] = time.time()
        if _JOB.get('cancel') or (event.type == 'ESC' and event.value == 'PRESS'):
            return self._cancel(context, f"{self.what} cancelled: the "
                                         "animation is as it was.")
        if event.type in {'Z', 'Y'} and (event.ctrl or event.oskey):
            return {'RUNNING_MODAL'}      # no undo while the job runs
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        end = time.perf_counter() + _SLICE
        try:
            while time.perf_counter() < end:
                label, done = next(self._gen)
                self._started = True
        except StopIteration as e:
            lines = e.value
            if lines is None:              # an error, reported by the job
                return self._cancel(context)
            try:
                bpy.data.actions.remove(self._snap['snap'])
            except Exception:
                pass
            self._end(context)
            self._done(self._ob, lines)
            return {'FINISHED'}
        except Exception as e:
            traceback.print_exc()
            return self._cancel(context, f"{self.what} failed ({e}); the "
                                         "animation is as it was.")
        _JOB.update(label=label, done=done)
        try:
            context.workspace.status_text_set(
                f"{self.what}: {label} {done * 100:.0f}%    Esc: cancel")
        except Exception:
            pass
        _redraw(context)
        return {'RUNNING_MODAL'}


class ARANTOOLS_OT_PhysicsPass(JobRunner, Operator):
    """Make the active armature's animation physical with the settings above.
Muscle Sim: a body with muscles performs the keys (every part changes).
Quick: only the hips - balance, gravity, jump arcs. Runs in the background
(Esc cancels). The first press keeps the original (<name>_before_physics);
Restore Original puts it back"""
    bl_idname = "arantools.physics_pass"
    bl_label = "Physics Pass"
    bl_options = {'REGISTER', 'UNDO'}

    def _job(self, context, ob):
        action = _action(ob)
        if AB.is_backup(action, TAG):
            self.report({'ERROR'}, f"'{action.name}' is a Physics Pass backup. "
                                   "Make the animation itself active.")
            return None
        ctx = _Ctx(context, ob)
        if B.settings(context, ob).method == 'MUSCLE':
            return MS.run_steps(ctx, ob, self, TAG)
        return _quick_steps(ctx, ob, self)

    def _done(self, ob, lines):
        st = B.settings(bpy.context, ob)
        st.report = "\n".join(lines)
        AB.mark_written(_action(ob), TAG)
        for ln in lines:
            print("[Physics]", ln)
        self.report({'INFO'}, "Physics Pass done - the report is in the panel.")


class ARANTOOLS_OT_PhysicsCancel(Operator):
    """Stop the running Physics Pass and put the animation back as it was"""
    bl_idname = "arantools.physics_cancel"
    bl_label = "Cancel"

    @classmethod
    def poll(cls, context):
        return running()

    def execute(self, context):
        _JOB['cancel'] = True
        return {'FINISHED'}


@persistent
def _on_load(_dummy):
    _JOB.clear()        # a file load ends any running job


class ARANTOOLS_OT_PhysicsRestore(Operator):
    """Put back the animation as it was before the first Physics Pass. The
physics version is kept as <name>_physics (hidden with the backups) to compare"""
    bl_idname = "arantools.physics_restore"
    bl_label = "Restore Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not running() and ob is not None and ob.type == 'ARMATURE'
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        ob = context.active_object
        MS.hover_to_backup(_action(ob), TAG)
        name = AB.restore(context, ob, TAG)
        AB.mark_written(_action(ob), TAG, original=True)
        B.settings(context, ob).report = ""
        self.report({'INFO'}, f"Restored '{name}'. The physics version is "
                              f"'{name}_physics'.")
        return {'FINISHED'}


class ARANTOOLS_OT_PhysicsSetOriginal(Operator):
    """Use the animation as it is now (your edits included) as the original:
 every press of Physics Pass starts from it and Restore Original goes back to
 it. The old original is deleted (Ctrl+Z undoes)"""
    bl_idname = "arantools.physics_set_original"
    bl_label = "Set as Original"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not running() and ob is not None and ob.type == 'ARMATURE'
                and backup_of(_action(ob)) is not None)

    def execute(self, context):
        ob = context.active_object
        AB.set_original(context, ob, TAG)
        AB.mark_written(_action(ob), TAG, original=True)
        B.settings(context, ob).report = ""
        self.report({'INFO'}, f"'{_action(ob).name}' as it is now is the "
                              "new original.")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Hover Frames
# ---------------------------------------------------------------------------

class ARANTOOLS_OT_HoverAdd(Operator):
    """Add frames where something else holds the body up (thrusters, wires):
the timeline's preview range if one is set, else the current frame to the
end. There the body follows the keys (no gravity, no floor limits, timing
kept); arms, head and hands still react"""
    bl_idname = "arantools.physics_hover_add"
    bl_label = "Add Hover Frames"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not running() and ob is not None and ob.type == 'ARMATURE'
                and _action(ob) is not None)

    def execute(self, context):
        sc = context.scene
        if sc.use_preview_range:
            a, b = sc.frame_preview_start, sc.frame_preview_end
        else:
            a, b = sc.frame_current, sc.frame_end
        r = _action(context.active_object).arantools_hover.add()
        r.start, r.end = min(a, b), max(a, b)
        return {'FINISHED'}


class ARANTOOLS_OT_HoverRemove(Operator):
    """Remove these hover frames"""
    bl_idname = "arantools.physics_hover_remove"
    bl_label = "Remove Hover Frames"
    bl_options = {'REGISTER', 'UNDO'}

    index: IntProperty()

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return (not running() and ob is not None and ob.type == 'ARMATURE'
                and _action(ob) is not None)

    def execute(self, context):
        coll = _action(context.active_object).arantools_hover
        if 0 <= self.index < len(coll):
            coll.remove(self.index)
        return {'FINISHED'}


def _draw_hover(layout, action):
    box = layout.box()
    row = box.row(align=True)
    row.label(text="Hover Frames", icon='FORCE_WIND')
    row.operator(ARANTOOLS_OT_HoverAdd.bl_idname, text="Add", icon='ADD')
    for i, r in enumerate(action.arantools_hover):
        row = box.row(align=True)
        row.prop(r, "start")
        row.prop(r, "end")
        row.operator(ARANTOOLS_OT_HoverRemove.bl_idname, text="",
                     icon='X').index = i


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

def _fold(layout, data, prop):
    box = layout.box()
    box.prop(data, prop, icon='TRIA_DOWN' if getattr(data, prop)
             else 'TRIA_RIGHT', emboss=False)
    return box if getattr(data, prop) else None


def draw_inline(layout, context):
    ob = context.active_object
    col = layout.column(align=True)
    if ob is None or ob.type != 'ARMATURE':
        col.label(text="Select an armature with a keyed animation.", icon='INFO')
        return
    action = _action(ob)
    st = B.settings(context)
    if action is None:
        col.label(text="The armature has no animation.", icon='INFO')
        return
    busy = running()
    col.label(text=f"Settings of '{action.name}'", icon='ACTION')
    if st.root_bone not in ob.pose.bones:
        col.label(text=f"No '{st.root_bone}' - set Root Control in Advanced.",
                  icon='ERROR')
    muscle = st.method == 'MUSCLE'
    body = layout.column()
    body.enabled = not busy
    body.row(align=True).prop(st, "method", expand=True)

    box = body.box()
    c = box.column(align=True)
    if muscle:
        MS.draw_main(c, context)
        c.separator()
        c.prop(st, "do_air", text="Real Jump Timing")
    else:
        row = c.row(align=True)
        row.prop(st, "do_air", toggle=True, icon='PHYSICS')
        sub = row.row(align=True)
        sub.active = st.do_air
        sub.prop(st, "fix_spin", toggle=True, icon='FILE_REFRESH')
        if st.do_air:
            c.row(align=True).prop(st, "timing", expand=True)
            if st.timing != 'KEEP_BOTH':
                c.prop(st, "gravity")
        c.separator()
        row = c.row(align=True)
        row.prop(st, "do_balance", toggle=True, icon='SNAP_FACE')
        row.prop(st, "do_push", toggle=True, icon='SORT_DESC')
        c.separator()
        c.prop(st, "strength", slider=True)
    c.prop(st, "from_original")

    if not AB.is_backup(action, TAG):
        _draw_hover(body, action)
    if muscle:
        MS.draw_parts(body, context)

    adv = _fold(body, st, "show_advanced")
    if adv:
        c = adv.column(align=True)
        c.prop_search(st, "root_bone", ob.pose, "bones")
        if muscle:
            c.separator()
            MS.draw_advanced(c, context)
            c.separator()
            c.prop(st, "gravity")
            c.prop(st, "friction")
        else:
            c.prop(st, "contact_bones", text="Contacts")
            c.prop(st, "contact_height", slider=True)
            c.separator()
            c.prop(st, "foot_size", slider=True)
            c.prop(st, "min_push", slider=True)
            c.prop(st, "friction")
            c.prop(st, "accel_smoothing")
            c.separator()
            c.prop(st, "show_helpers")

    if not busy:
        PV.draw_panel(layout, context, muscle)
    if busy:
        box = layout.box()
        c = box.column(align=True)
        c.progress(factor=_JOB.get('done', 0.0), type='BAR',
                   text=f"{_JOB.get('label', '')} "
                        f"{_JOB.get('done', 0.0) * 100:.0f}%")
        row = c.row(align=True)
        row.scale_y = 1.3
        row.operator(ARANTOOLS_OT_PhysicsCancel.bl_idname, icon='CANCEL',
                     text="Cancel (Esc)")
    else:
        row = layout.row(align=True)
        row.scale_y = 1.5
        pv = PV.settings(context.scene)
        row.operator(ARANTOOLS_OT_PhysicsPass.bl_idname,
                     text="Apply Physics Pass" if muscle and pv is not None
                     and pv.show else "Physics Pass",
                     icon='FORCE_HARMONIC' if muscle else 'PHYSICS')
    row = layout.row(align=True)
    row.operator(ARANTOOLS_OT_PhysicsRestore.bl_idname, icon='RECOVER_LAST')
    row.operator(ARANTOOLS_OT_PhysicsSetOriginal.bl_idname, icon='PINNED')

    if st.report and not busy:
        box = layout.box()
        c = box.column(align=True)
        for ln in st.report.split("\n"):
            c.label(text=ln)


classes = [ARANTOOLS_OT_PhysicsPass, ARANTOOLS_OT_PhysicsCancel,
           ARANTOOLS_OT_PhysicsRestore, ARANTOOLS_OT_PhysicsSetOriginal,
           ARANTOOLS_OT_HoverAdd, ARANTOOLS_OT_HoverRemove]

_HANDLER_KEY = "arantools_physics_on_load"


def register():
    for c in classes:
        bpy.utils.register_class(c)
    ns = bpy.app.driver_namespace
    old = ns.get(_HANDLER_KEY)
    if old in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(old)
    bpy.app.handlers.load_pre.append(_on_load)
    ns[_HANDLER_KEY] = _on_load


def unregister():
    ns = bpy.app.driver_namespace
    old = ns.pop(_HANDLER_KEY, None)
    if old in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(old)
    _JOB.clear()
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
