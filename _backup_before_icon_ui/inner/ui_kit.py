"""Aran Tools: the shared look of every panel.

Custom icons (PNG files in icons/, drawn by icons/src/make_icons.py) and the
few layout pieces every tool is built from, so the tools can't drift apart:

    icon(name)            icon_value of a custom icon, 0 when it is missing
    ikw(name, fallback)   the icon keyword(s) for a layout call
    op / label            operator / label with a custom icon
    tool_header           icon + name, help, pin, close
    heading / hint        title of a group of settings / one quiet line
    chips                 the "what is missing" row (green = there, yellow = needed)
    primary               the tool's one main button: same height everywhere

Icon names:  sec_<section id, lower case>,  <tool id>,  a_<shared action>.
Nothing here writes to bpy.data; safe to call from draw.
"""

import os

import bpy
import bpy.utils.previews

_PCOLL = [None]
_DIR = os.path.join(os.path.dirname(__file__), "icons")

PRIMARY_SCALE = 1.5       # height of every tool's main button
STRIP_SCALE = 1.35        # section strip and step strips


def icon(name):
    """icon_value of a custom icon, 0 when it is missing."""
    pc = _PCOLL[0]
    if pc is None or not name:
        return 0
    p = pc.get(name)
    return p.icon_id if p is not None else 0


def ikw(name, fallback='NONE'):
    """Keywords for a layout call: the custom icon, else Blender's `fallback`."""
    iv = icon(name)
    return {'icon_value': iv} if iv else {'icon': fallback}


def section_ikw(section):
    """section: a row of _SECTIONS (id, label, built-in icon, ...)."""
    return ikw('sec_' + section[0].lower(), section[2])


def tool_ikw(tool):
    """tool: a row of _TOOL_REGISTRY (id, name, description, section, built-in icon, ...)."""
    return ikw(tool[0], tool[4])


def op(layout, idname, text=None, name=None, fallback='NONE', **kw):
    """Operator button with a custom icon. text=None: the operator's own label."""
    if text is not None:
        kw['text'] = text
    return layout.operator(idname, **ikw(name, fallback), **kw)


def label(layout, text, name=None, fallback='NONE'):
    layout.label(text=text, **ikw(name, fallback))


def tool_header(layout, tool, pinned=False, close=True):
    """Icon + name on the left; help, pin and close on the right."""
    row = layout.row(align=True)
    row.label(text=tool[1], **tool_ikw(tool))
    right = row.row(align=True)
    right.alignment = 'RIGHT'
    op(right, "arantools.tool_help", "", 'a_help', 'QUESTION', emboss=False).tool = tool[0]
    op(right, "arantools.npanel_pin", "", 'a_pin_on' if pinned else 'a_pin',
       'SOLO_ON' if pinned else 'SOLO_OFF', emboss=False).tool = tool[0]
    if close:
        op(right, "arantools.npanel_tool", "", 'a_close', 'X', emboss=False).tool = tool[0]
    return row


def chips(layout, items):
    """The "what is missing" row.  items: [(text, ok), ...]"""
    flow = layout.column_flow(columns=2 if len(items) > 1 else 1, align=True)
    for text, ok in items:
        label(flow, text, 'a_ok' if ok else 'a_need', 'CHECKMARK' if ok else 'ERROR')
    return flow


def primary(layout, idname, text=None, name=None, fallback='NONE', enabled=True, **kw):
    """The tool's main button: always last, always the same height.
    Returns the operator's properties."""
    row = layout.row(align=True)
    row.scale_y = PRIMARY_SCALE
    row.enabled = bool(enabled)
    return op(row, idname, text, name, fallback, **kw)


def heading(layout, text, name=None, fallback='NONE'):
    """Title of a group of settings."""
    layout.label(text=text, **ikw(name, fallback))


def hint(layout, text):
    """One quiet line of explanation (use sparingly: tooltips come first)."""
    row = layout.row()
    row.enabled = False
    row.label(text=text)


def wrap(text, width=46):
    """Text broken into lines for a narrow popup."""
    import textwrap
    out = []
    for para in str(text).split("\n"):
        out += textwrap.wrap(para, width) or [""]
    return out


def register():
    pc = bpy.utils.previews.new()
    if os.path.isdir(_DIR):
        for fn in sorted(os.listdir(_DIR)):
            if fn.lower().endswith(".png"):
                try:
                    pc.load(fn[:-4], os.path.join(_DIR, fn), 'IMAGE')
                except (KeyError, RuntimeError):
                    pass
    _PCOLL[0] = pc


def unregister():
    if _PCOLL[0] is not None:
        bpy.utils.previews.remove(_PCOLL[0])
        _PCOLL[0] = None
