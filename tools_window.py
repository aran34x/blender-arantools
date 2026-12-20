"""Aran Tools editor: every tool of the addon in its own editor / window.

Blender can't register a new editor type from Python, so this is a custom
node tree type: it shows up in the editor-type menu as "Aran Tools" and can
be docked in any area or opened in its own window.

Why nodes: a node draws real Blender UI (sliders, lists, curves) INSIDE the
editor's main region, and a script can place and size it. So every group of
settings is a "card" (one node), and the cards are laid out in a grid that
reflows to the area: one column when it is docked tall and narrow, many when
it is wide or fullscreen. A sidebar can't do that (a script can't size one).

    header   sections (the shelf's tabs)
    shelf    always on top of the view: search, Snap, and one box per tool
             of the section. A click puts the tool's cards in the workspace
             (a big tool is just a tool with several cards)
    canvas   the workspace: cards stay where the artist drags them (grip =
             the empty middle of a card's header), X takes one out, Snap
             partitions the area into columns from where they were dropped

Each editor has its own hidden node tree (".Aran Tools") that holds what it
shows (section, tool, search) and the cards. A timer (_tick) keeps the cards
in step with the page and the area's size; nothing is written during draw.

A tool splits into cards by providing  window_cards(context)  (see _PROVIDERS).
Every other tool is split automatically at its section headings and titled
boxes (tools_cards); one without any is a single card with its N-panel UI.
"""

import importlib
import sys
import traceback

import bpy
from bpy.types import Node, NodeTree, Operator
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty

TREE_ID = "AranToolsEditor"
NODE_ID = "AranToolsCard"
TREE_NAME = ".Aran Tools"

_HDR_KEY = "arantools_node_header_draw"
_CANVAS_KEY = "arantools_window_canvas"
_TIMER_KEY = "arantools_window_timer"

MARGIN = 14.0         # around the grid
GAP = 12.0            # between cards
HEAD = 20.0           # Blender's own node header: painted out (see _hide_node_headers),
                      # so it is the space above a card
CARD_MIN = 270.0      # narrowest card
CARD_MAX = 400.0      # widest card (so a few cards don't stretch across a monitor)
BUTTON_W = 190.0      # tool buttons on a section page

# tool id -> (module, function): the tool's cards in the window.
#   function(context) -> [(card id, label, draw(layout, context), kind), ...]
#   kind: '' or 'preview' (an empty card the canvas draws into)
_PROVIDERS = {
    'cycle_tool': ('cycle_panels', 'window_cards'),
    'tree': ('tree_object', 'window_cards'),
}

# Big tools: split into several cards that spread over the area. Every other
# tool is one card.
_TOOLKITS = {
    'cycle_tool', 'tree', 'anim_org', 'arp_export', 'export_sets',
    'normal_bake', 'multires_setup', 'feather_cards', 'feather_rigger',
    'jiggle_bake', 'wave_bake', 'spring_smooth', 'noise_bones', 'vcol_flow',
    'decal_projector', 'primitive_buildings', 'tree_retopo', 'tree_rings',
    'auto_weights',
}

# tool id -> scene settings groups, so search finds a tool by its settings.
_TOOL_PROPS = {
    'cycle_tool': ('arantools_cycle',),
    'tree': ('arantools_tree_branch', 'arantools_tree_lod'),
    'anim_org': ('arantools_anim_org',),
    'spring_smooth': ('arantools_curve_smooth',),
    'auto_weights': ('arantools_auto_weights',),
    'normal_bake': ('arantools_normal_bake',),
    'decal_projector': ('arantools_decal_projector',),
    'vcol_flow': ('arantools_vcol_flow',),
    'arp_export': ('arantools_arp_export',),
    'feather_cards': ('arantools_feather_ui', 'arantools_feather_rig_ui',
                      'arantools_feather_normals_ui'),
    'island_flatten': ('arantools_island_flatten',),
    'mod_sync': ('arantools_mod_sync',),
    'seq_namer': ('arantools_seq_namer',),
    'batch_rig': ('arantools_rt_props',),
    'coll_baker': ('arantools_bake_scene',),
    'primitive_buildings': ('arantools_primitive_buildings',),
    'feather_rigger': ('arantools_feather_rig',),
    'join_bind': ('arantools_adv_rigging',),
    'snap_bones': ('arantools_snap_bones',),
    'rescale_scene': ('arantools_scene_rescale',),
    'tree_retopo': ('arantools_tree_retopo',),
    'tree_rings': ('arantools_tree_rings',),
    'smart_transfer': ('arantools_smart_transfer',),
    'unify_island': ('arantools_unify_weights',),
    'island_copy': ('arantools_island_copy',),
    'contact_flood': ('arantools_contact_flood',),
    'island_rigid': ('arantools_island_rigid',),
}

DOCK_CARD = "#actions"
_RT = {}              # tree name -> layout state of that editor
_DRAWS = {}           # (tool id, card id) -> (draw, kind)
_ADD = {}             # tree name -> tool to put in a new editor's workspace
_RESHELF = set()      # tree names whose shelf must be made again (to be drawn on top)
_PENDING = []         # [(section, tool)] for an editor that is about to open
_FAILED = set()       # things whose error was already printed
_INDEX = []           # search index, built on first search
_FAST = [0]           # ticks left at the fast rate


def _pkg():
    return sys.modules[__package__]


def _once(key):
    if key in _FAILED:
        return
    _FAILED.add(key)
    print(f"[AranTools] window: {key} failed:")
    traceback.print_exc()


def is_ours(space):
    return (space is not None and space.type == 'NODE_EDITOR'
            and space.tree_type == TREE_ID)


def _kick(*_args):
    """Something changed: run the sync soon and often for a moment."""
    _FAST[0] = 12
    return None


def _editors():
    """Every Aran Tools editor on screen: (window, area, space)."""
    wm = getattr(bpy.context, "window_manager", None)
    out = []
    if wm is None:
        return out
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'NODE_EDITOR' and is_ours(area.spaces.active):
                out.append((win, area, area.spaces.active))
    return out


def showing(tool_id):
    """True while an Aran Tools editor has this tool in its workspace."""
    for _win, _area, space in _editors():
        tree = space.node_tree
        if tree is not None and tree.bl_idname == TREE_ID \
                and any(getattr(n, "tool", "") == tool_id for n in tree.nodes):
            return True
    return False


# ---------------------------------------------------------------------------
# Tree (one per editor: what it shows) and card node
# ---------------------------------------------------------------------------

def _section_items(self, context):
    return _SECTION_ITEMS


_SECTION_ITEMS = []


def _changed(self, context):
    _kick()


def _section_changed(self, context):
    _kick()


class ARANTOOLS_NT_editor(NodeTree):
    """Aran Tools: every tool of the addon in one editor"""
    bl_idname = TREE_ID
    bl_label = "Aran Tools"
    bl_icon = 'TOOL_SETTINGS'

    section: EnumProperty(name="Section", items=_section_items,
                          update=_section_changed)
    tool: StringProperty(name="Tool", update=_changed)
    # A small tool that was asked for (search, Open in Tools): its card
    # comes first on the section page.
    focus: StringProperty(update=_changed)
    search: StringProperty(
        name="Search",
        description="Find a tool or a setting in any section, by name or "
                    "description. Type and press Enter",
        update=_changed)
    # "tool/card|tool/card": the cards the artist closed, kept with the file.
    closed: StringProperty(update=_changed)
    # The action list (Animation Organization) docked on the right of
    # every page.
    dock_actions: BoolProperty(update=_changed)
    # "tool/card|tool/card": cards the artist took out of a tool that is
    # still in the workspace (they don't come back by themselves).
    removed: StringProperty()
    # Every section (tab) has its own workspace. The cards on screen are the
    # ones of section `shown`; the others wait in `layouts` (JSON:
    # {section: [[tool, card, x, y, width], ...]}, x / y from the shelf's corner).
    shown: StringProperty()
    layouts: StringProperty()


def _closed(tree):
    return {k for k in tree.closed.split("|") if k}


def _removed(tree):
    return {k for k in tree.removed.split("|") if k}


def _ckey(node):
    """Key of a card in tree.closed / tree.removed."""
    return f"{node.tool}/{node.card}"


def _dockable(node):
    return node.tool == 'anim_org' and node.title == "Actions"


_ICONS = set()


def _ui():
    return _pkg().ui_kit


def _icon(name):
    if not _ICONS:
        _ICONS.update(bpy.types.UILayout.bl_rna.functions['operator']
                      .parameters['icon'].enum_items.keys())
    return name if name in _ICONS else 'NONE'


def _draw_card_header(layout, node, closed, tree):
    """Icon + name (click: open / close), the tool's name in the empty
    middle (press and drag there: move the card), then open / close and X."""
    key = _ckey(node)
    row = layout.box().row(align=True)
    left = row.row()
    left.alignment = 'LEFT'
    t = _pkg()._TOOL_BY_ID.get(node.tool)
    # A card that carries its tool's icon shows the tool's custom icon.
    own = node.tool if t is not None and node.icon == t[4] else None
    left.operator("arantools.window_card_toggle", text=node.title or " ",
                  emboss=False, **_ui().ikw(own, _icon(node.icon))).card = key
    grip = row.row()
    grip.enabled = False
    grip.label(text=t[1] if t is not None and t[1] != node.title else "")
    right = row.row(align=True)
    right.alignment = 'RIGHT'
    if _dockable(node):
        right.operator("arantools.window_dock_actions", text="",
                       icon='PINNED' if tree.dock_actions else 'UNPINNED',
                       emboss=False)
    pinned = _pkg().npanel_pinned(bpy.context.scene, node.tool)
    right.operator("arantools.npanel_pin", text="",
                   icon='SOLO_ON' if pinned else 'SOLO_OFF',
                   emboss=False).tool = node.tool
    right.operator("arantools.window_card_toggle", text="",
                   icon='RIGHTARROW' if closed else 'DOWNARROW_HLT',
                   emboss=False).card = key
    right.operator("arantools.window_card_close", text="", icon='X',
                   emboss=False).card = key


class ARANTOOLS_ND_card(Node):
    """One group of settings, or the shelf (card "#top"). A card's header
    (icon, name, open / close, X) is drawn by us in the card: Blender's node
    header can't show an icon when closed and its icon can't be clicked."""
    bl_idname = NODE_ID
    bl_label = " "
    bl_width_min = 80.0
    bl_width_max = 6000.0

    tool: StringProperty()
    card: StringProperty()
    icon: StringProperty(default='NONE')
    title: StringProperty()

    @classmethod
    def poll(cls, ntree):
        return ntree.bl_idname == TREE_ID

    def draw_buttons(self, context, layout):
        tree = self.id_data
        try:
            if self.card == "#top":
                _draw_top(layout, context, tree, self)
                return
            closed = _ckey(self) in _closed(tree)
            _draw_card_header(layout, self, closed, tree)
            if closed:
                return
            if tree.dock_actions and _dockable(self):
                _draw_actions_dock(layout, context, tree)
                return
            entry = _DRAWS.get((self.tool, self.card))
            if entry is None:                 # after a reload: ask again
                entry = {c[0]: (c[2], c[3])
                         for c in _cards_of(self.tool, context)}.get(self.card)
            if entry is None:
                layout.label(text="…")
            elif entry[1] == 'preview':
                # Empty space the canvas draws into (cycle_preview).
                sp = layout.column()
                sp.scale_y = max(1.0, self.width * _PREVIEW_ASPECT / 20.0)
                sp.label(text="")
            else:
                entry[0](layout, context)
        except Exception:
            layout.label(text="Could not draw this (see console).", icon='ERROR')
            _once(f"card '{self.tool}/{self.card}'")


_PREVIEW_ASPECT = 316.0 / 300.0       # cycle_preview PANEL_H / PANEL_W


def _draw_actions_dock(layout, context, tree):
    """The docked action list: as high as the editor."""
    from . import animation
    props = context.scene.arantools_anim_org
    col = layout.column(align=True)
    col.prop(props, "armature", text="")
    if props.armature is None:
        col.label(text="Pick an armature.", icon='INFO')
        return
    rows = _RT.get(tree.name, {}).get("dock_rows", 8)
    animation.draw_action_list(col, context, rows=rows)


# ---------------------------------------------------------------------------
# Cards of a page
# ---------------------------------------------------------------------------

def _cards_of(tool_id, context, write=False):
    """[(id, label, draw, kind, opts)] for a tool's page.

    opts: 'icon' (header icon, default the tool's) and 'pin': True stays in
    the left column, in order, whatever the area's shape; 'bottom' sits in
    the left column at the bottom of the area (a preview)."""
    pkg = _pkg()
    tool = pkg._TOOL_BY_ID.get(tool_id)
    if tool is None:
        return []
    cards = None
    prov = _PROVIDERS.get(tool_id)
    if prov is not None:
        try:
            mod = importlib.import_module(f"{__package__}.{prov[0]}")
            cards = getattr(mod, prov[1])(context)
        except Exception:
            _once(f"cards of '{tool_id}'")
    elif tool_id in _TOOLKITS:
        # Only the big tools are split into cards. A small tool is one card,
        # whatever headings it has: it is one thing to drag.
        from . import tools_cards
        cards = tools_cards.cards(tool, context, write=write)
    if not cards:
        cards = [("main", tool[1], lambda layout, ctx, t=tool: pkg.draw_tool(t, layout, ctx), '')]
    out = []
    for c in cards:
        opts = dict(c[4]) if len(c) > 4 and c[4] else {}
        opts.setdefault('icon', tool[4])
        out.append((c[0], c[1], c[2], c[3], opts))
    return out


def _goto_op(layout, text, icon, tool_id, scale=2.0):
    col = layout.column()
    col.scale_y = scale
    op = col.operator("arantools.window_add", text=text, **_ui().ikw(tool_id, icon))
    op.tool = tool_id
    op.keep = True


def _draw_top(layout, context, tree, node):
    """The shelf, always on top: search, Snap, and one box per tool of the
    section. A click on a box puts the tool in the workspace (again: takes
    it out)."""
    pkg = _pkg()
    searching = bool(tree.search.strip())

    bar = layout.row()
    row = bar.row(align=True)
    row.prop(tree, "search", text="", icon='VIEWZOOM')
    if searching:
        row.operator("arantools.window_clear_search", text="", icon='X')
    row = bar.row(align=True)
    row.alignment = 'RIGHT'
    wide = node.width > 640          # names only where the bar is wide enough
    row.operator("arantools.window_snap", text="Snap" if wide else "",
                 icon=_icon('SNAP_GRID') if _icon('SNAP_GRID') != 'NONE' else 'GRID')
    row.operator("arantools.window_add_all", text="All Tools" if wide else "",
                 icon='ADD')
    row.operator("arantools.window_toggle_all", text="Expand" if wide else "",
                 icon='TRIA_DOWN').hide = False
    row.operator("arantools.window_toggle_all", text="Collapse" if wide else "",
                 icon='TRIA_RIGHT').hide = True
    row.operator("arantools.window_clear", text="", icon='TRASH')

    if searching:
        _draw_search(layout, context, tree, node)
        return
    tools = _shelf_tools(tree)
    if not tools:
        layout.label(text="Every tool of this tab is open." if pkg.tools_in(tree.section)
                     else "No tools in this section.", icon='INFO')
        return
    # Room for the tool boxes: the canvas draws them (_draw_shelf_boxes), so
    # a press on one can start a drag (a Blender button can't be dragged).
    cols, rows = _shelf_grid(node.width, len(tools))
    sp = layout.column()
    sp.scale_y = rows * (BOX_H + BOX_GAP) / 20.0
    sp.label(text="")


BOX_H = 26.0          # a tool box in the shelf
BOX_GAP = 4.0
BOX_W = 180.0         # narrowest box
SHELF_PAD = 10.0      # node edge to its content, sideways
SHELF_FOOT = 9.0      # node bottom to the boxes


def _shelf_tools(tree):
    """The tools the shelf offers: the section's tools that are not open."""
    have = {getattr(n, "tool", "") for n in tree.nodes}
    return [t for t in _pkg().tools_in(tree.section) if t[0] not in have]


def _shelf_grid(width, count):
    cols = max(1, int((width - 2 * SHELF_PAD + BOX_GAP) // (BOX_W + BOX_GAP)))
    return cols, max(1, -(-count // cols))


def _shelf_boxes(tree, node, ui):
    """[(tool, x0, y0, x1, y1)] in node units: where each tool's box is."""
    if tree.search.strip() or node.dimensions.y <= 0:
        return []
    tools = _shelf_tools(tree)
    if not tools:
        return []
    cols, rows = _shelf_grid(node.width, len(tools))
    left = node.location.x + SHELF_PAD
    bw = (node.width - 2 * SHELF_PAD - BOX_GAP * (cols - 1)) / cols
    top = node.location.y - node.dimensions.y / ui + SHELF_FOOT + rows * (BOX_H + BOX_GAP)
    out = []
    for i, t in enumerate(tools):
        r, c = divmod(i, cols)
        x0 = left + c * (bw + BOX_GAP)
        y1 = top - r * (BOX_H + BOX_GAP)
        out.append((t, x0, y1 - BOX_H, x0 + bw, y1))
    return out


def _build_index(context):
    pkg = _pkg()
    _INDEX.clear()
    for t in pkg._TOOL_REGISTRY:
        sec = pkg._SECTION_INFO[t[3]][1]
        _INDEX.append((f"{t[1]} {t[2]}".lower(), 0, t[1], sec, t[0], t[4]))
    scene = context.scene
    for tool_id, attrs in _TOOL_PROPS.items():
        t = pkg._TOOL_BY_ID.get(tool_id)
        if t is None:
            continue
        for attr in attrs:
            group = getattr(scene, attr, None)
            if group is None:
                continue
            for prop in group.bl_rna.properties:
                if prop.identifier in {"rna_type", "name"} or prop.is_hidden \
                        or prop.identifier.startswith(("show_", "ui_")) \
                        or prop.type in {'POINTER', 'COLLECTION'}:
                    continue
                _INDEX.append((f"{prop.name} {prop.description}".lower(), 1,
                               prop.name, t[1], tool_id, t[4]))


def _draw_search(layout, context, tree, node):
    if not _INDEX:
        _build_index(context)
    words = tree.search.strip().lower().split()
    hits = [e for e in _INDEX if all(w in e[0] for w in words)]
    # Tools first, then settings; a hit in the name before one in the description.
    hits.sort(key=lambda e: (e[1], not all(w in e[2].lower() for w in words)))
    if not hits:
        layout.label(text="Nothing matches. Try another word.", icon='INFO')
        return
    cols = max(1, int(node.width // 260))
    tools = [e for e in hits if e[1] == 0]
    settings = [e for e in hits if e[1] == 1][:60]
    if tools:
        layout.label(text="Tools")
        grid = layout.grid_flow(row_major=True, columns=cols,
                                even_columns=True, even_rows=True, align=False)
        for _txt, _k, name, sec, tool_id, icon in tools:
            _goto_op(grid, f"{name}   ({sec})", icon, tool_id, scale=1.6)
    if settings:
        layout.label(text="Settings (opens the tool that has it)")
        grid = layout.grid_flow(row_major=True, columns=cols,
                                even_columns=True, even_rows=True, align=True)
        for _txt, _k, name, tool_name, tool_id, icon in settings:
            _goto_op(grid, f"{name}   ›   {tool_name}", icon, tool_id, scale=1.2)


# ---------------------------------------------------------------------------
# Sync: cards and layout (timer, never during draw)
# ---------------------------------------------------------------------------

VGAP = max(GAP - HEAD, 4.0)     # under a card: the next one's painted-out header is the gap
CARD_W = 300.0                  # a card that was just put in the workspace


def _view(region, ui):
    """The visible part of the canvas in node units: left, bottom, right, top."""
    v2d = region.view2d
    x0, y0 = v2d.region_to_view(0, 0)
    x1, y1 = v2d.region_to_view(region.width, region.height)
    return x0 / ui, y0 / ui, x1 / ui, y1 / ui


def _shelf(tree):
    for n in tree.nodes:
        if getattr(n, "card", "") == "#top":
            return n
    n = tree.nodes.new(NODE_ID)
    n.card = "#top"
    n.label = " "
    n.select = False
    return n


def _cards(tree):
    return [n for n in tree.nodes if n.bl_idname == NODE_ID and n.tool]


def _new_card(tree, tool_id, c, x, y):
    n = tree.nodes.new(NODE_ID)
    n.tool = tool_id
    n.card = c[0]
    n.icon = c[4]['icon']
    n.title = c[1]
    n.label = " "
    n.width = CARD_W
    n.location = (x, y)
    n.select = False
    _DRAWS[(tool_id, c[0])] = (c[2], c[3])
    _RESHELF.add(tree.name)
    return n


def _switch(tree):
    """The tab changed: the cards on screen go into `layouts` under the tab
    they belong to, and the new tab's cards come back where they were."""
    if tree.shown == tree.section:
        return False
    if not tree.shown:                  # a tree from before tabs had layouts
        tree.shown = tree.section
        return False
    import json
    try:
        layouts = json.loads(tree.layouts) if tree.layouts else {}
    except ValueError:
        layouts = {}
    sh = _shelf(tree)
    ox, oy = sh.location.x, sh.location.y
    if tree.shown:
        layouts[tree.shown] = [[n.tool, n.card, n.location.x - ox, n.location.y - oy, n.width]
                               for n in _cards(tree)]
    for n in _cards(tree):
        tree.nodes.remove(n)
    for tool_id, card, x, y, w in layouts.get(tree.section, []):
        if tool_id not in _pkg()._TOOL_BY_ID:
            continue
        n = tree.nodes.new(NODE_ID)
        n.tool = tool_id
        n.card = card
        n.label = " "
        n.width = w
        n.location = (ox + x, oy + y)
        n.select = False
    _RESHELF.add(tree.name)
    tree.layouts = json.dumps(layouts)
    tree.shown = tree.section
    rt = _RT.setdefault(tree.name, {})
    rt.pop("had", None)                 # not "taken out by the artist"
    rt.pop("cols", None)
    rt.pop("spread", None)
    rt["autosnap"] = True
    return True


def add_tool(tree, context, tool_id, ui):
    """Put every card of a tool in the workspace, right of what is there.
    Returns the new nodes."""
    _switch(tree)
    cards = _cards_of(tool_id, context, write=True)
    if not cards:
        return []
    tree.removed = "|".join(sorted(k for k in _removed(tree)
                                   if not k.startswith(tool_id + "/")))
    old = _cards(tree)
    sh = _shelf(tree)
    _RT.setdefault(tree.name, {}).setdefault("spread", set()).add(tool_id)
    y = sh.location.y - max(sh.dimensions.y / ui, 60.0) - VGAP
    x = max((n.location.x + n.width for n in old), default=sh.location.x - GAP) + GAP
    return [_new_card(tree, tool_id, c, x, y - i * 40.0) for i, c in enumerate(cards)]


def remove_tool(tree, tool_id):
    for n in [n for n in _cards(tree) if n.tool == tool_id]:
        tree.nodes.remove(n)


def _show(tree, context, t):
    """Make sure a tool is in the workspace, with the shelf on its section."""
    if t is None:
        return
    if tree.section != t[3]:
        tree.section = t[3]
    _switch(tree)
    tree.search = ""
    if not any(n.tool == t[0] for n in _cards(tree)):
        ui = max(context.preferences.system.ui_scale, 0.1)
        add_tool(tree, context, t[0], ui)
        _RT.setdefault(tree.name, {})["autosnap"] = True
    tree.closed = "|".join(sorted(k for k in _closed(tree)
                                  if not k.startswith(t[0] + "/")))


def _new_tree(context):
    pkg = _pkg()
    tree = bpy.data.node_groups.new(TREE_NAME, TREE_ID)
    section, tool = _PENDING.pop(0) if _PENDING else ("", "")
    if section not in pkg._SECTION_INFO:
        section = pkg.section_of(context.scene)
    tree.section = section
    if tool in pkg._TOOL_BY_ID:
        _ADD[tree.name] = tool
    return tree


def _reconcile(tree, context, rt, ui):
    """Keep the cards in step with what each tool draws now (a tool's cards
    change with the scene), and remember the cards the artist took out."""
    nodes = tree.nodes
    seen, order = set(), []
    for n in list(nodes):
        if n.bl_idname != NODE_ID:
            nodes.remove(n)
            continue
        if n.card == "#top":
            if "#top" in seen:
                nodes.remove(n)
            seen.add("#top")
            continue
        k = (n.tool, n.card)
        if not n.tool or n.tool not in _pkg()._TOOL_BY_ID or k in seen:
            nodes.remove(n)
            continue
        seen.add(k)
        if n.tool not in order:
            order.append(n.tool)
    seen.discard("#top")

    removed = _removed(tree)
    had = rt.get("had")
    if had is not None:
        # Gone since the last look: closed with X, deleted, tool taken out.
        gone = {f"{t}/{c}" for t, c in had - seen} - removed
        if gone:
            removed |= gone
            tree.removed = "|".join(sorted(removed))

    changed = False
    for tool_id in order:
        cards = _cards_of(tool_id, context, write=True)
        ids = {c[0] for c in cards}
        mine = {n.card: n for n in nodes if n.tool == tool_id}
        x = min(n.location.x for n in mine.values())
        low = min(n.location.y - n.dimensions.y / ui for n in mine.values())
        for c in cards:
            _DRAWS[(tool_id, c[0])] = (c[2], c[3])
            n = mine.get(c[0])
            if n is None:
                if f"{tool_id}/{c[0]}" in removed:
                    continue
                _new_card(tree, tool_id, c, x, low - VGAP)
                seen.add((tool_id, c[0]))
                low -= 40.0
                changed = True
            else:
                if n.title != c[1]:
                    n.title = c[1]
                if n.icon != c[4]['icon']:
                    n.icon = c[4]['icon']
        for cid, n in mine.items():
            if cid not in ids:
                nodes.remove(n)
                seen.discard((tool_id, cid))
                changed = True
    rt["had"] = seen
    return changed


def _slots(tree, region, cols, ui):
    """Where Snap's columns put every card: [(node, x, y, width)]."""
    left, _bottom, right, top = _view(region, ui)
    sh = _shelf(tree)
    inner = max((right - left) - 2 * MARGIN, 60.0)
    k = max(1, len(cols))
    cw = min(CARD_MAX * 2.0, (inner - GAP * (k - 1)) / k)
    y_top = top + HEAD - MARGIN - sh.dimensions.y / ui - VGAP
    out = []
    for i, (names, at_right) in enumerate(cols):
        x = right - MARGIN - cw if at_right else left + MARGIN + i * (cw + GAP)
        y = 0.0
        for name in names:
            n = tree.nodes.get(name)
            if n is None:
                continue
            out.append((n, x, y_top - y, cw))
            y += (n.dimensions.y / ui if n.dimensions.y > 0 else 60.0) + VGAP
    return out


def _restack(tree, region, rt, ui):
    """Put the columns chosen by Snap in place (again while the cards'
    heights settle after their width changed)."""
    cols = rt.get("cols")
    if not cols:
        return False
    moved = False
    for n, x, y, cw in _slots(tree, region, cols, ui):
        if abs(n.width - cw) > 0.5:
            n.width = cw
            moved = True
        if abs(n.location.x - x) > 0.5 or abs(n.location.y - y) > 0.5:
            n.location = (x, y)
            moved = True
    return moved


def _columns(cards):
    """Cards that stand roughly one above the other: [[x, width, [nodes]]],
    left to right, each column top to bottom."""
    cols = []
    for n in sorted(cards, key=lambda n: n.location.x):
        if cols and n.location.x - cols[-1][0] < 0.5 * min(n.width, cols[-1][1]):
            cols[-1][2].append(n)
        else:
            cols.append([n.location.x, n.width, [n]])
    for c in cols:
        c[2].sort(key=lambda n: -n.location.y)
    return cols


def _spread_tool(tree, context, region, tool_id, ui):
    """A tool that was just put in: its cards take the columns that are
    free, as many as it needs to fit the area's height. Its main card (and a
    preview) stay in its first column, the others fill the next ones in
    order, evenly high."""
    mine = {n.card: n for n in _cards(tree) if n.tool == tool_id}
    if len(mine) < 2:
        return
    left, bottom, right, top = _view(region, ui)
    inner = max((right - left) - 2 * MARGIN, 60.0)
    n_max = max(1, int((inner + GAP) // (CARD_MIN + GAP)))
    others = [n for n in _cards(tree) if n.tool != tool_id]
    k = max(1, n_max - len(_columns(others)))
    order = [c for c in _cards_of(tool_id, context) if c[0] in mine]
    known = {c[0] for c in order}
    order += [(cid, "", None, '', {}) for cid in mine if cid not in known]

    def h(c):
        return mine[c[0]].dimensions.y / ui + VGAP

    avail = max((top - bottom) - _shelf(tree).dimensions.y / ui - 3 * MARGIN, 200.0)
    k = min(k, int(sum(h(c) for c in order) // avail) + 2)
    pinned = [c for c in order if c[4].get('pin') is True]
    low = [c for c in order if c[4].get('pin') == 'bottom']
    free = [c for c in order if not c[4].get('pin')]
    cols = []
    if k > 1 and (pinned or low) and free:
        cols.append(pinned + low)
        k -= 1
    else:
        free = pinned + low + free
    k = max(1, min(k, len(free)))
    target = sum(h(c) for c in free) / k
    fcols, y = [[]], 0.0
    for c in free:
        if fcols[-1] and len(fcols) < k and y + 0.5 * h(c) > target:
            fcols.append([])
            y = 0.0
        fcols[-1].append(c)
        y += h(c)
    cols += fcols
    x0 = min(n.location.x for n in mine.values())
    y0 = max(n.location.y for n in mine.values())
    for ci, col in enumerate(cols):
        y = 0.0
        for c in col:
            n = mine[c[0]]
            n.width = CARD_W
            n.location = (x0 + ci * (CARD_W + GAP), y0 - y)
            y += h(c)


def _plan(tree, region, ui):
    """Snap's columns for the cards as they stand now: [([node names], at
    the right edge?)]. Cards that stand roughly one above the other become a
    column, left to right in the order they are in."""
    cards = _cards(tree)
    if not cards:
        return []
    left, _bottom, right, _top = _view(region, ui)
    inner = max((right - left) - 2 * MARGIN, 60.0)
    n_max = max(1, int((inner + GAP) // (CARD_MIN + GAP)))
    docked = [n for n in cards if tree.dock_actions and _dockable(n)] if n_max > 1 else []
    cols = _columns([n for n in cards if n not in docked])
    limit = max(1, n_max - len(docked))
    while len(cols) > limit:                    # too many: join the two closest
        i = min(range(len(cols) - 1), key=lambda i: cols[i + 1][0] - cols[i][0])
        cols[i][2] += cols[i + 1][2]
        del cols[i + 1]
    out = [([n.name for n in c[2]], False) for c in cols]
    if docked:
        out.append(([n.name for n in docked], True))
    return out


def snap(tree, region, rt, ui):
    """Partition the area from where the cards were dropped; the columns
    fill the area's width."""
    cols = _plan(tree, region, ui)
    if not cols:
        rt.pop("cols", None)
        return
    rt["cols"] = cols
    rt["restack"] = 10
    _restack(tree, region, rt, ui)


def _ghost(tree, region, rt, names, ui):
    """While cards are dragged: the places they would snap to if dropped
    now, for the canvas to show (rt["ghost"], node units)."""
    names = set(names)
    rt["ghost"] = [(x, y, cw, n.dimensions.y / ui if n.dimensions.y > 0 else 60.0)
                   for n, x, y, cw in _slots(tree, region, _plan(tree, region, ui), ui)
                   if n.name in names]


def _sync():
    context = bpy.context
    ui = max(context.preferences.system.ui_scale, 0.1)
    seen = set()
    busy = False
    for win, area, space in _editors():
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None:
            continue
        tree = space.node_tree
        if tree is None or tree.bl_idname != TREE_ID or tree.name in seen:
            # A fresh editor, or a duplicated one that shares its tree.
            with context.temp_override(window=win, area=area, region=region):
                tree = _new_tree(bpy.context)
            space.node_tree = tree
            space.show_region_ui = False
            if hasattr(space, "show_region_toolbar"):
                space.show_region_toolbar = False
        seen.add(tree.name)
        rt = _RT.get(tree.name)
        if rt is None or "seen" not in rt:
            # First sight (new editor, Refit, reload): back to 1:1 zoom. A
            # fresh node editor in a small docked area starts zoomed far out.
            rt = _RT.setdefault(tree.name, {})
            rt["seen"] = True
            try:
                with context.temp_override(window=win, area=area, region=region):
                    bpy.ops.view2d.reset()
            except Exception:
                _once("view reset")
            busy = True

        if _switch(tree):
            busy = True
        with context.temp_override(window=win, area=area, region=region):
            if _reconcile(tree, bpy.context, rt, ui):
                busy = True
            tool = _ADD.pop(tree.name, None)
            if tool is not None and not any(n.tool == tool for n in _cards(tree)):
                add_tool(tree, bpy.context, tool, ui)
                rt["autosnap"] = True
                busy = True

        # The shelf hangs from the top of the view, as wide as the view.
        left, bottom, right, top = _view(region, ui)
        if tree.name in _RESHELF:
            # Blender draws a newer node over an older one: after cards were
            # added the shelf is made again, so cards scroll UNDER it.
            _RESHELF.discard(tree.name)
            old = next((n for n in tree.nodes if getattr(n, "card", "") == "#top"), None)
            if old is not None and any(n.tool for n in tree.nodes):
                keep = (old.width, tuple(old.location))
                tree.nodes.remove(old)
                sh = _shelf(tree)
                sh.width, sh.location = keep
        sh = _shelf(tree)
        x, y, w = left + MARGIN, top + HEAD - MARGIN, max((right - left) - 2 * MARGIN, 60.0)
        moved = False
        if abs(sh.width - w) > 0.5:
            sh.width = w
            moved = True
        if abs(sh.location.x - x) > 0.5 or abs(sh.location.y - y) > 0.5:
            sh.location = (x, y)
            moved = True
        for n in tree.nodes:
            if n.hide:                         # the painted-out native arrow
                n.hide = False
                moved = True
        rows = max(8, int(((top - bottom) - sh.dimensions.y / ui - 185.0) / 20.0))
        if rt.get("dock_rows") != rows:
            rt["dock_rows"] = rows
            moved = True

        drawn = all(n.dimensions.y > 0 for n in tree.nodes)
        if not drawn:
            moved = True
        elif rt.pop("autosnap", False):
            with context.temp_override(window=win, area=area, region=region):
                for tool_id in rt.pop("spread", ()):
                    try:
                        _spread_tool(tree, bpy.context, region, tool_id, ui)
                    except Exception:
                        _once("spread")
            snap(tree, region, rt, ui)
            moved = True
        elif rt.get("restack", 0) > 0:
            rt["restack"] -= 1
            if _restack(tree, region, rt, ui):
                moved = True
        if moved:
            busy = True
            area.tag_redraw()
    # Trees of editors that were closed. An editor in another workspace is
    # not on screen but still open, so every screen is checked.
    for screen in bpy.data.screens:
        for area in screen.areas:
            for sp in area.spaces:
                if sp.type == 'NODE_EDITOR' and sp.node_tree is not None:
                    seen.add(sp.node_tree.name)
    for tree in [t for t in bpy.data.node_groups
                 if t.bl_idname == TREE_ID and t.name not in seen]:
        _RT.pop(tree.name, None)
        bpy.data.node_groups.remove(tree)
    return busy


def _sync_now():
    """Sync right away (an operator, or the editor found itself without a
    page): the timer can be a moment late just after an editor opens."""
    try:
        _sync()
    except Exception:
        _once("sync")
    _kick()
    return None


def _tick():
    try:
        if _sync():
            _FAST[0] = max(_FAST[0], 4)
    except Exception:
        _once("sync")
    if _FAST[0] > 0:
        _FAST[0] -= 1
        return 0.05
    return 0.25


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

def _tool_description(tool_id):
    t = _pkg()._TOOL_BY_ID.get(tool_id)
    return t[2] if t is not None else ""


def _ours(context):
    return is_ours(context.space_data) and context.space_data.node_tree is not None


class ARANTOOLS_OT_open_tools_window(Operator):
    """Open Aran Tools: a shelf of every tool and a workspace you fill with the ones you need. Dock it anywhere through the editor type menu (Aran Tools)"""
    bl_idname = "arantools.open_tools_window"
    bl_label = "Open in Tools"

    tool: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        d = _tool_description(properties.tool)
        if d:
            return "Put this tool in the Aran Tools editor.\n\n" + d
        return cls.__doc__

    def execute(self, context):
        pkg = _pkg()
        t = pkg._TOOL_BY_ID.get(self.tool)
        section = t[3] if t is not None else pkg.section_of(context.scene)
        tool = t[0] if t is not None else ""

        # An editor that is already open (docked or in a window) is reused.
        for win, area, space in _editors():
            tree = space.node_tree
            if tree is not None and tree.bl_idname == TREE_ID:
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                if t is not None:
                    with context.temp_override(window=win, area=area, region=region):
                        _show(tree, bpy.context, t)
                else:
                    tree.section = section
                    tree.search = ""
                area.tag_redraw()
                _kick()
                return {'FINISHED'}

        wm = context.window_manager
        before = {w.as_pointer() for w in wm.windows}
        try:
            bpy.ops.wm.window_new()
        except Exception as e:
            self.report({'ERROR'}, f"Could not open a window: {e}")
            return {'CANCELLED'}
        new = [w for w in wm.windows if w.as_pointer() not in before]
        if not new:
            self.report({'ERROR'}, "Blender did not open a new window.")
            return {'CANCELLED'}
        area = max(new[0].screen.areas, key=lambda a: a.width * a.height)
        _PENDING[:] = [(section, tool)]
        area.ui_type = TREE_ID
        _sync_now()
        return {'FINISHED'}


class ARANTOOLS_OT_window_add(Operator):
    """Put this tool in the workspace"""
    bl_idname = "arantools.window_add"
    bl_label = "Add Tool"
    bl_options = {'INTERNAL'}

    tool: StringProperty(options={'HIDDEN'})
    # True (search results): never take the tool out, show it.
    keep: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        d = _tool_description(properties.tool)
        return "Put this tool in the workspace.\n\n" + d

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def _run(self, context, event):
        tree = context.space_data.node_tree
        t = _pkg()._TOOL_BY_ID.get(self.tool)
        if t is None:
            return {'CANCELLED'}
        ui = max(context.preferences.system.ui_scale, 0.1)
        rt = _RT.setdefault(tree.name, {})
        if self.keep and tree.section != t[3]:
            tree.section = t[3]
        _switch(tree)
        if any(n.tool == t[0] for n in _cards(tree)):
            if self.keep:
                _show(tree, context, t)
            else:
                remove_tool(tree, t[0])
            _kick()
            context.area.tag_redraw()
            return {'FINISHED'}
        if self.keep:
            tree.search = ""
            if tree.section != t[3]:
                tree.section = t[3]
        new = add_tool(tree, context, t[0], ui)
        tree.closed = "|".join(sorted(k for k in _closed(tree)
                                      if not k.startswith(t[0] + "/")))
        rt["autosnap"] = True
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}

    def invoke(self, context, event):
        return self._run(context, event)

    def execute(self, context):
        return self._run(context, None)


class ARANTOOLS_OT_window_drag(Operator):
    """Drag a tool from the shelf into the workspace, or a card to another place. On release the cards snap into columns. A click on a shelf box (no drag) puts the tool in; the X on its cards takes it out"""
    bl_idname = "arantools.window_drag"
    bl_label = "Drag"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    @staticmethod
    def _mouse(context, event):
        ui = max(context.preferences.system.ui_scale, 0.1)
        vx, vy = context.region.view2d.region_to_view(event.mouse_region_x,
                                                      event.mouse_region_y)
        return vx / ui, vy / ui, ui

    def invoke(self, context, event):
        region = context.region
        tree = context.space_data.node_tree
        if region is None or region.type != 'WINDOW':
            return {'PASS_THROUGH'}
        vx, vy, ui = self._mouse(context, event)
        self.tool = ""          # a shelf box was pressed
        self.names = []         # the cards that follow the mouse
        self.offs = []
        self.made = False       # the cards were made by this drag
        self.moved = False
        self.start = (event.mouse_x, event.mouse_y)
        sh = _shelf(tree)
        for t, x0, y0, x1, y1 in _shelf_boxes(tree, sh, ui):
            if x0 <= vx <= x1 and y0 <= vy <= y1:
                self.tool = t[0]
                break
        if not self.tool:
            def inside(n):
                return (n.location.x <= vx <= n.location.x + n.width
                        and n.location.y - n.dimensions.y / ui <= vy <= n.location.y)
            if inside(sh):
                return {'PASS_THROUGH'}
            for n in reversed(_cards(tree)):
                if inside(n):
                    self.names = [n.name]
                    self.offs = [(n.location.x - vx, n.location.y - vy)]
                    self.back = [tuple(n.location)]
                    break
            if not self.names:
                return {'PASS_THROUGH'}
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _follow(self, context, tree, vx, vy, ui):
        if self.tool:
            # A tool's cards hang under the mouse: one below the other, then
            # (once their heights are known) over the columns they will take.
            y = 0.0
            nodes = [n for n in (tree.nodes.get(name) for name in self.names)
                     if n is not None]
            for n in nodes:
                n.location = (vx - 60.0, vy + HEAD + 16.0 - y)
                y += (n.dimensions.y / ui if n.dimensions.y > 0 else 40.0) + VGAP
            if len(nodes) > 1 and all(n.dimensions.y > 0 for n in nodes):
                try:
                    _spread_tool(tree, context, context.region, self.tool, ui)
                except Exception:
                    _once("spread")
        else:
            for name, (ox, oy) in zip(self.names, self.offs):
                n = tree.nodes.get(name)
                if n is not None:
                    n.location = (vx + ox, vy + oy)
        _ghost(tree, context.region, _RT.setdefault(tree.name, {}), self.names, ui)
        context.area.tag_redraw()

    def modal(self, context, event):
        tree = context.space_data.node_tree
        rt = _RT.setdefault(tree.name, {})
        if event.type == 'MOUSEMOVE':
            vx, vy, ui = self._mouse(context, event)
            if not self.moved and (abs(event.mouse_x - self.start[0])
                                   + abs(event.mouse_y - self.start[1])) > 6:
                self.moved = True
                rt.pop("cols", None)           # no restacking under the drag
                if self.tool:
                    mine = [n for n in _cards(tree) if n.tool == self.tool]
                    if not mine:
                        mine = add_tool(tree, context, self.tool, ui)
                        self.made = True
                        tree.closed = "|".join(sorted(
                            k for k in _closed(tree)
                            if not k.startswith(self.tool + "/")))
                    self.names = [n.name for n in mine]
                    self.back = [tuple(n.location) for n in mine]
            if self.moved:
                self._follow(context, tree, vx, vy, ui)
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            rt.pop("ghost", None)
            if self.moved:
                rt["autosnap"] = True          # into the nearest column
                if self.tool:
                    # Already spread under the mouse: dropped as it hangs.
                    rt.get("spread", set()).discard(self.tool)
            elif self.tool:
                # A click: in, or out.
                ui = max(context.preferences.system.ui_scale, 0.1)
                if any(n.tool == self.tool for n in _cards(tree)):
                    remove_tool(tree, self.tool)
                else:
                    add_tool(tree, context, self.tool, ui)
                    tree.closed = "|".join(sorted(
                        k for k in _closed(tree) if not k.startswith(self.tool + "/")))
                rt["autosnap"] = True
            _kick()
            context.area.tag_redraw()
            return {'FINISHED'}
        if event.type in {'ESC', 'RIGHTMOUSE'}:
            rt.pop("ghost", None)
            if self.moved:
                if self.made:
                    remove_tool(tree, self.tool)
                else:
                    for name, loc in zip(self.names, self.back):
                        n = tree.nodes.get(name)
                        if n is not None:
                            n.location = loc
                rt["autosnap"] = True
            _kick()
            context.area.tag_redraw()
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}


class ARANTOOLS_OT_window_goto(Operator):
    """Put this tool in the workspace"""
    bl_idname = "arantools.window_goto"
    bl_label = "Open Tool"
    bl_options = {'INTERNAL'}

    tool: StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        return _tool_description(properties.tool) or cls.__doc__

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        _show(tree, context, _pkg()._TOOL_BY_ID.get(self.tool))
        _kick()
        return {'FINISHED'}


class ARANTOOLS_OT_window_refit(Operator):
    """Back to normal zoom, with the cards snapped into columns again (after panning or zooming away)"""
    bl_idname = "arantools.window_refit"
    bl_label = "Refit"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        _RT[context.space_data.node_tree.name] = {"autosnap": True}
        _kick()
        return {'FINISHED'}


class ARANTOOLS_OT_window_snap(Operator):
    """Snap: tidy the cards into columns that fill the editor, following where you dropped them (cards roughly one above the other become a column)"""
    bl_idname = "arantools.window_snap"
    bl_label = "Snap"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        region = context.region
        if region is None or region.type != 'WINDOW':
            return {'CANCELLED'}
        ui = max(context.preferences.system.ui_scale, 0.1)
        snap(tree, region, _RT.setdefault(tree.name, {}), ui)
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_add_all(Operator):
    """Put every tool of this tab in the workspace"""
    bl_idname = "arantools.window_add_all"
    bl_label = "All Tools"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        ui = max(context.preferences.system.ui_scale, 0.1)
        for t in _shelf_tools(tree):
            add_tool(tree, context, t[0], ui)
            tree.closed = "|".join(sorted(k for k in _closed(tree)
                                          if not k.startswith(t[0] + "/")))
        _RT.setdefault(tree.name, {})["autosnap"] = True
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_clear(Operator):
    """Take every tool out of this tab's workspace (they go back to the shelf)"""
    bl_idname = "arantools.window_clear"
    bl_label = "Clear Workspace"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        for n in _cards(tree):
            tree.nodes.remove(n)
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_toggle_all(Operator):
    """Expand or collapse every card in the workspace"""
    bl_idname = "arantools.window_toggle_all"
    bl_label = "Open / Close All"
    bl_options = {'INTERNAL'}

    hide: BoolProperty(options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        keys = {_ckey(n) for n in _cards(tree)}
        closed = _closed(tree) - keys
        if self.hide:
            closed |= keys
        tree.closed = "|".join(sorted(closed))
        _RT.setdefault(tree.name, {})["restack"] = 10
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_card_toggle(Operator):
    """Open or close this card"""
    bl_idname = "arantools.window_card_toggle"
    bl_label = "Open / Close"
    bl_options = {'INTERNAL'}

    card: StringProperty(options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        closed = _closed(tree)
        closed ^= {self.card}
        tree.closed = "|".join(sorted(closed))
        # Snapped columns close up / make room.
        _RT.setdefault(tree.name, {})["restack"] = 10
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_card_close(Operator):
    """Take this card out of the workspace (the tool's box in the shelf brings it back)"""
    bl_idname = "arantools.window_card_close"
    bl_label = "Close Card"
    bl_options = {'INTERNAL'}

    card: StringProperty(options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        for n in _cards(tree):
            if _ckey(n) == self.card:
                tree.nodes.remove(n)
                break
        _RT.setdefault(tree.name, {})["restack"] = 10
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_dock_actions(Operator):
    """Dock the action list: it becomes as high as the editor and Snap puts it in its own column on the right edge (click again for the normal list)"""
    bl_idname = "arantools.window_dock_actions"
    bl_label = "Dock Action List"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        tree = context.space_data.node_tree
        tree.dock_actions = not tree.dock_actions
        _RT.setdefault(tree.name, {})["autosnap"] = True
        _kick()
        context.area.tag_redraw()
        return {'FINISHED'}


class ARANTOOLS_OT_window_scroll(Operator):
    """Scroll the cards"""
    bl_idname = "arantools.window_scroll"
    bl_label = "Scroll"
    bl_options = {'INTERNAL'}

    delta: IntProperty(default=0, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        # Fails in every other node editor, where the wheel keeps zooming.
        return is_ours(context.space_data)

    def execute(self, context):
        region = context.region
        tree = context.space_data.node_tree
        if region is None or region.type != 'WINDOW' or tree is None:
            return {'PASS_THROUGH'}
        cards = _cards(tree)
        if not cards:
            return {'FINISHED'}
        # Not past the first card, not past the last one. The shelf follows.
        ui = max(context.preferences.system.ui_scale, 0.1)
        v2d = region.view2d
        _x, bottom = v2d.region_to_view(0, 0)
        _x, top = v2d.region_to_view(0, region.height)
        sh = _shelf(tree)
        if self.delta > 0:
            high = max(n.location.y for n in cards) * ui
            room = high + sh.dimensions.y + (MARGIN + VGAP - HEAD) * ui - top
        else:
            low = min(n.location.y * ui - n.dimensions.y for n in cards)
            room = bottom - (low - MARGIN * ui)
        step = int(min(abs(self.delta), room))
        if step <= 0:
            return {'FINISHED'}
        try:
            # pan, not scroll_up / scroll_down: those always move 40.
            bpy.ops.view2d.pan(deltax=0, deltay=step if self.delta > 0 else -step)
        except Exception:
            return {'PASS_THROUGH'}
        left, _b, _r, vtop = _view(region, ui)
        sh.location = (left + MARGIN, vtop + HEAD - MARGIN)   # no lag behind the view
        _kick()
        return {'FINISHED'}


class ARANTOOLS_OT_window_clear_search(Operator):
    """Clear the search"""
    bl_idname = "arantools.window_clear_search"
    bl_label = "Clear Search"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return _ours(context)

    def execute(self, context):
        context.space_data.node_tree.search = ""
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

def _header_draw(self, context):
    layout = self.layout
    pkg = _pkg()
    tree = context.space_data.node_tree
    ui = max(context.preferences.system.ui_scale, 0.1)
    width = context.region.width / ui

    layout.template_header()
    if tree is None or tree.bl_idname != TREE_ID:
        layout.label(text="Aran Tools")
        if not bpy.app.timers.is_registered(_sync_now):
            bpy.app.timers.register(_sync_now, first_interval=0.0)
        return

    names = width > 900                   # names only where there is room
    row = layout.row(align=True)
    for sid, label, icon, _color, _num in pkg._SECTIONS:
        if _ui().icon('sec_' + sid.lower()):      # the item carries the custom icon
            row.prop_enum(tree, "section", sid, text=label if names else "")
        else:
            row.prop_enum(tree, "section", sid, text=label if names else "", icon=icon)

    layout.separator_spacer()
    row = layout.row(align=True)
    row.operator("arantools.window_refit", text="", icon='HOME')
    row.operator("arantools.reload_addon", text="", icon='FILE_REFRESH')


def _install_header():
    """The node editor's header draws node menus; in our editor it draws the
    sections instead. Other node editors are untouched."""
    _uninstall_header()
    cls = bpy.types.NODE_HT_header
    orig = cls.draw

    def draw(self, context):
        if is_ours(context.space_data):
            try:
                _header_draw(self, context)
            except Exception:
                _once("header")
        else:
            orig(self, context)

    draw._arantools_orig = orig
    # Functions other addons appended stay reachable for append / remove.
    funcs = getattr(orig, "_draw_funcs", None)
    if funcs is not None:
        draw._draw_funcs = funcs
    cls.draw = draw
    bpy.app.driver_namespace[_HDR_KEY] = draw


def _uninstall_header():
    ours = bpy.app.driver_namespace.pop(_HDR_KEY, None)
    if ours is None:
        return
    cls = bpy.types.NODE_HT_header
    orig = ours._arantools_orig
    if cls.draw is ours:
        cls.draw = orig
        return
    # Someone appended after us: our function is now inside their list.
    funcs = getattr(cls.draw, "_draw_funcs", None)
    if funcs and ours in funcs:
        funcs[funcs.index(ours)] = orig


# ---------------------------------------------------------------------------
# Canvas: drawn content inside 'preview' cards
# ---------------------------------------------------------------------------

def _canvas_draw():
    context = bpy.context
    space = context.space_data
    if not is_ours(space):
        return
    region = context.region
    tree = space.node_tree
    if region is None or region.type != 'WINDOW' or tree is None:
        return
    try:
        _hide_node_headers(context, region, tree)
    except Exception:
        _once("card headers")
    try:
        _draw_ghost(context, region, tree)
        _draw_shelf_boxes(context, region, tree)
        _draw_cycle_preview(context, region, tree)
    except Exception:
        _once("canvas")


def _hide_node_headers(context, region, tree):
    """Paint the editor's background over Blender's own node headers: the
    cards draw their own (icon + name, click to open / close)."""
    import gpu
    from gpu_extras.batch import batch_for_shader
    ui = max(context.preferences.system.ui_scale, 0.1)
    v2d = region.view2d
    verts, tris = [], []
    shelf = next((n for n in tree.nodes if getattr(n, "card", "") == "#top"), None)
    # Region y of the shelf's bottom edge: a card that scrolled under the
    # shelf must not have its strip painted over it.
    limit = None
    if shelf is not None and shelf.dimensions.y > 0:
        limit = v2d.view_to_region(0, shelf.location.y * ui - shelf.dimensions.y,
                                   clip=False)[1]
    for node in tree.nodes:
        if node.dimensions.y <= 0:
            continue
        vx, vy = node.location.x * ui, node.location.y * ui
        l, t = v2d.view_to_region(vx, vy, clip=False)
        r, b = v2d.view_to_region(vx + node.dimensions.x, vy - HEAD * ui, clip=False)
        pad = max(3.0, (t - b) * 0.2)
        if getattr(node, "card", "") != "#top" and limit is not None:
            if b >= limit:
                continue
            if t + pad > limit:
                t, pad = limit, 0.0
        # Sideways up to the next card's strip, so no shadow shows between.
        px = (t - b) / HEAD * (GAP * 0.5 + 1.0)
        i = len(verts)
        verts += [(l - px, b), (r + px, b), (r + px, t + pad), (l - px, t + pad)]
        tris += [(i, i + 1, i + 2), (i, i + 2, i + 3)]
    if not verts:
        return
    back = context.preferences.themes[0].node_editor.space.back
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'TRIS', {"pos": verts}, indices=tris)
    gpu.state.blend_set('NONE')
    shader.bind()
    shader.uniform_float("color", (back[0], back[1], back[2], 1.0))
    batch.draw(shader)


def _draw_ghost(context, region, tree):
    """The places the dragged cards will snap to."""
    ghost = _RT.get(tree.name, {}).get("ghost")
    if not ghost:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader
    ui = max(context.preferences.system.ui_scale, 0.1)
    v2d = region.view2d
    verts, tris, lines = [], [], []
    for x, y, w, h in ghost:
        l, t = v2d.view_to_region(x * ui, (y - HEAD) * ui, clip=False)
        r, b = v2d.view_to_region((x + w) * ui, (y - h) * ui, clip=False)
        i = len(verts)
        verts += [(l, b), (r, b), (r, t), (l, t)]
        tris += [(i, i + 1, i + 2), (i, i + 2, i + 3)]
        lines += [(l, b), (r, b), (r, b), (r, t), (r, t), (l, t), (l, t), (l, b)]
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", (0.35, 0.60, 1.0, 0.22))
    batch_for_shader(shader, 'TRIS', {"pos": verts}, indices=tris).draw(shader)
    gpu.state.line_width_set(2.0)
    shader.uniform_float("color", (0.45, 0.70, 1.0, 1.0))
    batch_for_shader(shader, 'LINES', {"pos": lines}).draw(shader)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set('NONE')


def _draw_shelf_boxes(context, region, tree):
    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader
    node = next((n for n in tree.nodes if getattr(n, "card", "") == "#top"), None)
    if node is None:
        return
    ui = max(context.preferences.system.ui_scale, 0.1)
    boxes = _shelf_boxes(tree, node, ui)
    if not boxes:
        return
    v2d = region.view2d
    have = {getattr(n, "tool", "") for n in tree.nodes}
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    rects = {False: ([], []), True: ([], [])}
    texts = []
    for t, x0, y0, x1, y1 in boxes:
        l, b = v2d.view_to_region(x0 * ui, y0 * ui, clip=False)
        r, tp = v2d.view_to_region(x1 * ui, y1 * ui, clip=False)
        verts, tris = rects[t[0] in have]
        i = len(verts)
        verts += [(l, b), (r, b), (r, tp), (l, tp)]
        tris += [(i, i + 1, i + 2), (i, i + 2, i + 3)]
        texts.append((t[1], l, b, r, tp))
    gpu.state.blend_set('NONE')
    for on, col in ((False, (0.33, 0.33, 0.33, 1.0)), (True, (0.28, 0.45, 0.70, 1.0))):
        verts, tris = rects[on]
        if verts:
            batch = batch_for_shader(shader, 'TRIS', {"pos": verts}, indices=tris)
            shader.bind()
            shader.uniform_float("color", col)
            batch.draw(shader)
    gpu.state.blend_set('ALPHA')
    font = 0
    for name, l, b, r, tp in texts:
        h = tp - b
        size = h * 0.44
        blf.size(font, size)
        blf.enable(font, blf.CLIPPING)
        blf.clipping(font, l + 2, b, r - 2, tp)
        w, _h = blf.dimensions(font, name)
        blf.position(font, max(l + h * 0.3, (l + r - w) * 0.5), b + (h - size * 0.72) * 0.5, 0)
        blf.color(font, 0.92, 0.92, 0.92, 1.0)
        blf.draw(font, name)
        blf.disable(font, blf.CLIPPING)
    gpu.state.blend_set('NONE')


def _draw_cycle_preview(context, region, tree):
    node = next((n for n in tree.nodes if getattr(n, "card", "") == "preview"
                 and getattr(n, "tool", "") == 'cycle_tool'), None)
    if node is None or node.dimensions.y <= 0 \
            or "cycle_tool/preview" in _closed(tree):
        return
    from . import cycle_preview as cp
    scene = context.scene
    p = getattr(scene, "arantools_cycle", None)
    if p is None:
        return
    ui = max(context.preferences.system.ui_scale, 0.1)
    v2d = region.view2d
    vx, vy = node.location.x * ui, node.location.y * ui
    left, bottom = v2d.view_to_region(vx, vy - node.dimensions.y, clip=False)
    right, _top = v2d.view_to_region(vx + node.dimensions.x, vy, clip=False)
    shelf = next((n for n in tree.nodes if getattr(n, "card", "") == "#top"), None)
    if shelf is not None and shelf.dimensions.y > 0:
        # Scrolled under the shelf: not drawn (the canvas can't clip it).
        if _top > v2d.view_to_region(0, shelf.location.y * ui - shelf.dimensions.y,
                                     clip=False)[1]:
            return
    w = right - left
    if w < 60:
        return
    pad = w * 0.02
    s = (w - 2 * pad) / cp.PANEL_W
    cp._draw_panel(context, scene, p, region, s=s, x0=left + pad, y0=bottom + pad, bg=0.0)


def _install_canvas():
    _uninstall_canvas()
    bpy.app.driver_namespace[_CANVAS_KEY] = bpy.types.SpaceNodeEditor.draw_handler_add(
        _canvas_draw, (), 'WINDOW', 'POST_PIXEL')


def _uninstall_canvas():
    h = bpy.app.driver_namespace.pop(_CANVAS_KEY, None)
    if h is not None:
        try:
            bpy.types.SpaceNodeEditor.draw_handler_remove(h, 'WINDOW')
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

_classes = [
    ARANTOOLS_NT_editor,
    ARANTOOLS_ND_card,
    ARANTOOLS_OT_open_tools_window,
    ARANTOOLS_OT_window_add,
    ARANTOOLS_OT_window_drag,
    ARANTOOLS_OT_window_goto,
    ARANTOOLS_OT_window_snap,
    ARANTOOLS_OT_window_add_all,
    ARANTOOLS_OT_window_clear,
    ARANTOOLS_OT_window_card_close,
    ARANTOOLS_OT_window_refit,
    ARANTOOLS_OT_window_toggle_all,
    ARANTOOLS_OT_window_card_toggle,
    ARANTOOLS_OT_window_dock_actions,
    ARANTOOLS_OT_window_scroll,
    ARANTOOLS_OT_window_clear_search,
]

_keymaps = []


def _stop_timer():
    old = bpy.app.driver_namespace.pop(_TIMER_KEY, None)
    if old is not None and bpy.app.timers.is_registered(old):
        bpy.app.timers.unregister(old)


def register():
    pkg = _pkg()
    _SECTION_ITEMS[:] = [(sid, label, label, _ui().icon('sec_' + sid.lower()) or icon, i)
                         for i, (sid, label, icon, _color, _num) in enumerate(pkg._SECTIONS)]
    for c in _classes:
        bpy.utils.register_class(c)
    _install_header()
    _install_canvas()

    _stop_timer()
    bpy.app.timers.register(_tick, first_interval=0.3, persistent=True)
    bpy.app.driver_namespace[_TIMER_KEY] = _tick

    # The wheel scrolls the cards (in a node editor it zooms). The zoom is in
    # the View2D keymap, which is asked before the Node Editor one, so ours
    # goes there too. The operator only polls in our editor: everywhere else
    # the wheel does what it always did.
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is not None:
        km = kc.keymaps.new(name="View2D", space_type='EMPTY', region_type='WINDOW')
        for key, delta in (('WHEELUPMOUSE', 60), ('WHEELDOWNMOUSE', -60)):
            kmi = km.keymap_items.new("arantools.window_scroll", key, 'PRESS')
            kmi.properties.delta = delta
            _keymaps.append((km, kmi))
        # A press on a shelf box or on a card starts our drag (it passes the
        # press on when it is on neither).
        kmi = km.keymap_items.new("arantools.window_drag", 'LEFTMOUSE', 'PRESS')
        _keymaps.append((km, kmi))


def unregister():
    for km, kmi in _keymaps:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _keymaps.clear()
    _stop_timer()
    _uninstall_canvas()
    _uninstall_header()
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass
    _RT.clear()
    _DRAWS.clear()
    from . import tools_cards
    tools_cards.clear()
    _INDEX.clear()
