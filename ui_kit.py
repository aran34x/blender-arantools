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

Icon names:  sec_<section id, lower case>,  <tool id>,  a_<shared action>,
             b_<Blender stock icon, lower case> (the stock icon redrawn).

IconLayout(layout) wraps a tool's layout: every stock icon the tool asks for
(icon='MESH_DATA', also the icons of an expanded enum row) is swapped for its
b_ custom icon when there is one, so the inside of every tool uses the same
icon set without touching the tool's own code.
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


# ── Custom icons inside the tools ─────────────────────────────────────────

# Stock icons kept as Blender draws them: fold arrows, check boxes, spacers.
_KEEP = {'NONE', 'BLANK1', 'EYEDROPPER', 'TRIA_DOWN', 'TRIA_RIGHT', 'TRIA_UP', 'TRIA_LEFT',
         'DISCLOSURE_TRI_DOWN', 'DISCLOSURE_TRI_RIGHT', 'CHECKBOX_HLT',
         'CHECKBOX_DEHLT', 'RADIOBUT_ON', 'RADIOBUT_OFF', 'DOT', 'DOWNARROW_HLT',
         'DECORATE', 'DECORATE_KEYFRAME', 'DECORATE_ANIMATE', 'RIGHTARROW',
         'RIGHTARROW_THIN', 'KEYTYPE_KEYFRAME_VEC'}
_ICON_CALLS = {'operator', 'prop', 'label', 'menu', 'prop_enum', 'popover',
               'operator_menu_enum', 'prop_menu_enum', 'prop_with_popover',
               'prop_with_menu'}
_LAYOUT_CALLS = {'row', 'column', 'box', 'split', 'grid_flow', 'column_flow',
                 'menu_pie'}


def stock(name):
    """icon_value of the custom version of a stock icon, 0 when there is none."""
    if not name or name in _KEEP:
        return 0
    return icon('b_' + name.lower())


def _swap(kw):
    ic = kw.get('icon')
    if isinstance(ic, str) and 'icon_value' not in kw:
        iv = stock(ic)
        if iv:
            kw = dict(kw)
            del kw['icon']
            kw['icon_value'] = iv
    return kw


class IconLayout:
    """A UILayout stand-in: forwards everything, swaps stock icons for ours."""
    __slots__ = ('_l', '_vertical')

    def __init__(self, layout, vertical=True):
        object.__setattr__(self, '_l', layout)
        object.__setattr__(self, '_vertical', vertical)

    def __getattr__(self, name):
        attr = getattr(self._l, name)
        if not callable(attr):
            return attr
        if name in _LAYOUT_CALLS:
            vertical = name in ('column', 'box', 'column_flow')
            def wrapped(*a, **kw):
                return IconLayout(attr(*a, **kw), vertical)
            return wrapped
        if name in ('panel', 'panel_prop'):
            def wrapped_panel(*a, **kw):
                head, body = attr(*a, **kw)
                return (IconLayout(head, False) if head is not None else None,
                        IconLayout(body) if body is not None else None)
            return wrapped_panel
        if name == 'prop':
            return self._prop
        if name in _ICON_CALLS:
            def wrapped_call(*a, **kw):
                return attr(*a, **_swap(kw))
            return wrapped_call
        return attr

    def __setattr__(self, name, value):
        setattr(self._l, name, value)

    def __bool__(self):
        return True

    def __eq__(self, other):
        return self._l == (other._l if isinstance(other, IconLayout) else other)

    def __hash__(self):
        return hash(self._l)

    def _prop(self, data, prop, *a, **kw):
        """An expanded enum whose items have stock icons: drawn item by item
        with ours. Everything else: the icon keyword swapped."""
        if kw.get('expand') and not a and 'icon' not in kw:
            items = _enum_icons(data, prop)
            if items:
                return self._expanded(data, prop, items, kw)
        return self._l.prop(data, prop, *a, **_swap(kw))

    def _expanded(self, data, prop, items, kw):
        only_icon = kw.get('icon_only') or kw.get('text') == ""
        sub = (self._l.column if self._vertical else self._l.row)(align=True)
        for ident, name, ic in items:
            iv = stock(ic)
            ikw_ = {'icon_value': iv} if iv else ({'icon': ic} if ic and ic != 'NONE' else {})
            sub.prop_enum(data, prop, ident, text="" if only_icon else name, **ikw_)
        return None


def _enum_icons(data, prop):
    """[(identifier, name, icon)] of a static, single-choice enum with at
    least one stock icon that we redrew, else None."""
    try:
        rp = data.bl_rna.properties[prop]
    except (AttributeError, KeyError):
        return None
    if rp.type != 'ENUM' or rp.is_enum_flag:
        return None
    items = [(e.identifier, e.name, e.icon) for e in rp.enum_items]
    if not items or not any(stock(ic) for _i, _n, ic in items):
        return None
    return items


def wrap_layout(layout):
    """layout wrapped so the tool drawn into it uses our icons."""
    if isinstance(layout, IconLayout) or _PCOLL[0] is None:
        return layout
    return IconLayout(layout)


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
