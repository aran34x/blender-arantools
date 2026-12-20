"""Staged editing for the layered Geometry Nodes palm in Hero Area Trees."""
import bpy


def _tools():
    from . import tree_object
    return tree_object


def _palm(obj):
    while obj:
        if obj.type == 'CURVE':
            for m in obj.modifiers:
                if (m.type == 'NODES' and m.node_group and
                        m.node_group.name.startswith("Palm | Layered Trunk")):
                    return obj, m
        obj = obj.parent
    return None, None


def _fronds(obj):
    return [v for v in obj.children_recursive if v.type == 'CURVE'
            and any(m.type == 'NODES' and m.node_group and
                    m.node_group.name.startswith("Palm | Shared Leaf")
                    for m in v.modifiers)]


RIDGES = "Show ridges"
SHELLS = "Show overlapping bark"
FINAL = "Final self-boolean"


def _install(mod):
    """Keep the original graph and its input values. Switches bypass
    expensive upstream nodes when a stage is off."""
    t = _tools()
    src = mod.node_group
    if t.input_identifier(mod, FINAL):
        return
    values = {i.name: t.get_mod_input(mod, i.name) for i in src.interface.items_tree
              if i.item_type == 'SOCKET' and i.in_out == 'INPUT' and i.name != 'Spine'}
    ng = src.copy()
    ng.name = "Palm | Layered Trunk - Stages"
    nodes, links = ng.nodes, ng.links
    group = next(n for n in nodes if n.type == 'GROUP' and
                 n.node_tree.name.startswith("Palm | Interleaved bark"))
    sweep = next(n for n in nodes if n.type == 'GROUP' and
                 n.node_tree.name.startswith("Palm | Sweep along trunk"))
    smooth = next(n for n in nodes if n.type == 'SET_SHADE_SMOOTH')
    output = next(n for n in nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output)
    for label in (RIDGES, SHELLS, FINAL):
        socket = ng.interface.new_socket(name=label, in_out='INPUT',
                                         socket_type='NodeSocketBool')
        socket.default_value = label != FINAL
        socket.force_non_field = True
    inputs = nodes.new('NodeGroupInput')
    inputs.location = (group.location.x, group.location.y - 650)
    for s in inputs.outputs:
        s.hide = s.name not in (RIDGES, SHELLS, FINAL, 'Bark')

    def switch(name, kind, yes, no, loc):
        n = nodes.new('GeometryNodeSwitch')
        n.input_type = kind
        n.label = name
        n.location = loc
        links.new(inputs.outputs[name], n.inputs['Switch'])
        links.new(yes, n.inputs['True'])
        if no is not None:
            links.new(no, n.inputs['False'])
        else:
            n.inputs['False'].default_value = 0.
        return n.outputs[0]

    relief = sweep.inputs['Relief']
    links.new(switch(RIDGES, 'FLOAT', relief.links[0].from_socket, None,
                     (sweep.location.x - 210, sweep.location.y - 460)), relief)
    x, y = group.location
    bark = switch(SHELLS, 'GEOMETRY', group.outputs['Surface'],
                  group.inputs['Core'].links[0].from_socket, (x + 260, y))
    boolean = nodes.new('GeometryNodeMeshBoolean')
    boolean.operation = 'UNION'
    boolean.solver = 'EXACT'
    boolean.inputs['Self Intersection'].default_value = True
    boolean.label = "Union overlapping palm bark"
    boolean.location = (x + 500, y - 220)
    links.new(bark, boolean.inputs['Mesh 2'])
    result = switch(FINAL, 'GEOMETRY', boolean.outputs[0], bark, (x + 760, y))
    links.new(result, smooth.inputs[0])
    smooth.location = (x + 980, y)
    # Exact can discard the source material slots. Explicitly assign bark.
    material = nodes.new("GeometryNodeSetMaterial")
    material.location = (x + 1200, y)
    # Keep the existing slot replacement for previews. Exact can return
    # a mesh with zero slots, which also needs an explicit assignment.
    original = output.inputs[0].links[0].from_socket
    links.new(original, material.inputs['Geometry'])
    original.node.location = (x + 1190, y)
    material.location = (x + 1400, y)
    links.new(inputs.outputs['Bark'], material.inputs['Material'])
    links.new(material.outputs[0], output.inputs[0])
    output.location = (x + 1620, y)
    mod.node_group = ng
    for name, value in values.items():
        if value is not None:
            t.set_mod_input(mod, name, value)


def _leaves(obj, show):
    for leaf in _fronds(obj):
        key = "aran_palm_hidden"
        if not show and key not in leaf:
            leaf[key] = [int(leaf.hide_get()), int(leaf.hide_render)]
            leaf.hide_set(True)
            leaf.hide_render = True
        elif show and key in leaf:
            hidden, render = leaf[key]
            leaf.hide_set(bool(hidden))
            leaf.hide_render = bool(render)
            del leaf[key]


class ARANTOOLS_OT_PalmStage(bpy.types.Operator):
    """Select a build stage. Later stages are bypassed until enabled again.
    Viewport and render follow the current stage. Final uses Exact and may take seconds"""
    bl_idname = "arantools.palm_stage"
    bl_label = "Palm Build Stage"
    bl_options = {'REGISTER', 'UNDO'}
    stage: bpy.props.IntProperty(default=4, min=0, max=5)
    leaves_only: bpy.props.BoolProperty(default=False)
    cleanup_only: bpy.props.BoolProperty(default=False)
    edit: bpy.props.BoolProperty(default=False)

    def execute(self, context):
        obj, mod = _palm(context.active_object)
        if not obj:
            return {'CANCELLED'}
        t = _tools()
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        t._select_only(context, obj)
        if self.leaves_only:
            _leaves(obj, any("aran_palm_hidden" in v for v in _fronds(obj)))
            return {'FINISHED'}
        _install(mod)
        if self.cleanup_only:
            enabled = not t.get_mod_input(mod, FINAL)
            t.set_mod_input(mod, FINAL, enabled)
            obj.update_tag()
            self.report({'INFO'}, "Exact bark union enabled" if enabled else "Layered bark preview enabled")
            return {'FINISHED'}
        stage = self.stage
        t.set_mod_input(mod, FINAL, stage == 5)
        t.set_mod_input(mod, RIDGES, stage >= 2)
        t.set_mod_input(mod, SHELLS, stage >= 3)
        mod.show_viewport = mod.show_render = stage > 0
        _leaves(obj, stage >= 4)
        obj.update_tag()
        if self.edit:
            bpy.ops.object.mode_set(mode='EDIT')
        return {'FINISHED'}


def draw(layout, context):
    obj, mod = _palm(context.active_object)
    if not obj:
        return False
    t = _tools()
    installed = bool(t.input_identifier(mod, FINAL))
    final = installed and t.get_mod_input(mod, FINAL)
    fronds = _fronds(obj)
    leaves = not any("aran_palm_hidden" in v for v in fronds)
    ridges = not installed or t.get_mod_input(mod, RIDGES)
    shells = not installed or t.get_mod_input(mod, SHELLS)
    state = (mod.show_viewport, ridges, shells, leaves, bool(final))
    layout.label(text="Palm  /  " + obj.name, icon='OUTLINER_OB_CURVE')
    cleanup = layout.box()
    cleanup.label(text=("Bark joined by exact union" if final else
                        "Overlapping bark is still separate" if shells else "Bark layers disabled"),
                  icon='CHECKMARK' if final else 'INFO')
    row = cleanup.row()
    row.enabled = mod.show_viewport and (shells or final)
    row.scale_y = 1.35
    row.operator("arantools.palm_stage", text="Resume Editing" if final else
                 "Join Bark (Self-Boolean)", icon='LOOP_BACK' if final else 'MOD_BOOLEAN',
                 depress=bool(final)).cleanup_only = True
    cleanup.label(text="Keeps the silhouette and leaf visibility.")
    box = layout.box()
    box.label(text="Build through")
    for i, label in enumerate(("Spine", "Trunk", "Ridges", "Bark", "Leaves", "Final")):
        if i % 3 == 0:
            row = box.row(align=True)
        selected = ((not mod.show_viewport and i == 0 and not leaves) or
                    (i > 0 and state == tuple(i >= j for j in range(1, 6))))
        row.operator("arantools.palm_stage", text=label, depress=selected).stage = i
    box.label(text="Stages affect viewport and render.", icon='INFO')
    if not installed:
        box.label(text="Choose a stage to enable separate switches.")
    op = layout.operator("arantools.palm_stage", text="Edit Spine", icon='EDITMODE_HLT')
    op.stage, op.edit = 0, True
    for title, gate, fields in (
            ("Trunk", None, ("Thickness", "Base flare", "Sides", "Steps per band")),
            ("Ridges", RIDGES, ("Band count", "Relief", "Lip shape", "Sweep", "Variation", "Twist")),
            ("Overlapping Bark", SHELLS, ("Layers", "Shell lift", "Overlap", "Dip", "Rotation")),
            ("Bark Material", None, ("Bark", "Vertical tiling", "UV offset"))):
        box = layout.box()
        if installed and gate:
            row = box.row()
            row.enabled = mod.show_viewport and not final
            row.prop(t._input_slot(mod, gate)[0], "value", text=title, toggle=True)
        else:
            box.label(text=title)
        col = box.column(align=True)
        col.enabled = mod.show_viewport and not final and (
            not installed or not gate or t.get_mod_input(mod, gate))
        for field in fields:
            t.draw_mod_input(col, mod, field)
    box = layout.box()
    box.operator("arantools.palm_stage", text=f"Leaves ({len(fronds)})",
                 depress=leaves).leaves_only = True
    crown = fronds[0].parent if fronds else None
    if crown and leaves:
        box.prop(crown, "rotation_euler", index=2, text="Crown Rotation")
        box.prop(crown, "scale", text="Crown Scale")
    if context.active_object in fronds:
        leaf = context.active_object
        for m in leaf.modifiers:
            if m.type == 'NODES' and m.node_group:
                t.draw_mod_input(box, m, "Atlas variant")
                t.draw_mod_input(box, m, "Leaf profile")
    else:
        box.label(text="Select a frond to edit its curve and atlas.")
    if installed:
        box = layout.box()
        box.enabled = mod.show_viewport
        box.prop(t._input_slot(mod, FINAL)[0], "value", text="Final Self-Boolean", toggle=True)
        box.label(text="Exact union can take several seconds.", icon='INFO')
    return True
