"""Automatic cards for the Aran Tools editor (tools_window).

A tool's N-panel UI is one draw function that stacks its sections in a
single column. In the editor every section should be its own card. Instead
of rewriting every tool, the draw function is run twice:

    1. dry, on a recording stand-in for the layout (_Rec): which calls are
       made on the top-level layout, where the section headings are;
    2. for real, once per card, on a stand-in (_Root) that lets through only
       the calls of that card and swallows the rest (_NULL).

What starts a card:
    - a heading: a label ending in ":" on the top-level layout or on a
      column made straight from it ("Spring:", "Mesh Naming:");
    - a box whose first thing is a label (its title). A fold arrow in that
      title row is dropped: the card's own header opens / closes it.
Everything before the first heading, and a tool's big action buttons, stay
in the tool's main card, which the editor pins to the left.

The two runs must make the same top-level calls in the same order. They do
unless the scene changed in between, which the next redraw puts right.
A tool whose draw can't be split (it raises on a stand-in) is remembered in
_NO_SPLIT and shown as one card.
"""

import sys
import time
import traceback

_STATUS = {'INFO', 'ERROR', 'CHECKMARK', 'CANCEL', 'QUESTION'}
_ARROWS = {'TRIA_DOWN', 'TRIA_RIGHT', 'DISCLOSURE_TRI_DOWN',
           'DISCLOSURE_TRI_RIGHT', 'DOWNARROW_HLT', 'RIGHTARROW'}
_CONTAINERS = {'row', 'column', 'split', 'box', 'grid_flow', 'column_flow'}
_CONTEXT = {'context_pointer_set', 'context_string_set'}

_NO_SPLIT = set()     # tool ids that are always one card
_PLANS = {}           # tool id -> (time, plan)


def _pkg():
    return sys.modules[__package__]


# ---------------------------------------------------------------------------
# Stand-ins
# ---------------------------------------------------------------------------

class _Null:
    """Swallows every call (the parts of the UI that belong to other cards)."""
    __slots__ = ()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self

    def __setattr__(self, name, value):
        pass

    def __call__(self, *args, **kw):
        return self

    def __iter__(self):                    # header, body = layout.panel(...)
        return iter((self, self))

    def __bool__(self):
        return True


_NULL = _Null()


class _Rec:
    """Dry run: records the calls made on the top-level layout."""

    def __init__(self, items, item=None, is_layout=False):
        d = self.__dict__
        d["_items"] = items
        d["_item"] = item                  # None: a top-level container
        d["_is_layout"] = is_layout

    def __setattr__(self, name, value):
        item = self._item
        if item is not None and name == "scale_y":
            try:
                item["scale"] = max(item["scale"], float(value))
            except Exception:
                pass

    def __iter__(self):
        return iter((self, self))

    def __bool__(self):
        return True

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kw):
            item = self._item
            if item is None:
                if name in _CONTEXT:
                    return None
                if name == "column" and self._is_layout:
                    return _Rec(self._items)          # another top-level column
                item = {"m": name, "text": kw.get("text") or "",
                        "icon": kw.get("icon") or 'NONE',
                        "op": name.startswith("operator"), "scale": 1.0,
                        "title": None, "arrow": None, "sealed": False}
                self._items.append(item)
                return _Rec(self._items, item)
            if name.startswith("operator"):
                item["op"] = True
            if not item["sealed"]:
                if name == "label":
                    item["sealed"] = True
                    icon = kw.get("icon") or 'NONE'
                    if kw.get("text") and icon not in _STATUS:
                        item["title"] = (kw["text"], icon)
                elif name == "prop" and kw.get("emboss") is False \
                        and kw.get("icon") in _ARROWS and len(args) >= 2:
                    item["arrow"] = (args[0], args[1])
                elif name not in _CONTAINERS:
                    item["sealed"] = True
            return _Rec(self._items, item)
        return call


class _Root:
    """Real run of one card: a top-level container that lets through only
    the calls that belong to this card."""

    def __init__(self, st, make, is_layout):
        d = self.__dict__
        d["_st"] = st
        d["_make"] = make
        d["_is_layout"] = is_layout
        d["_real"] = None
        d["_attrs"] = {}
        d["_calls"] = []

    def _get(self):
        d = self.__dict__
        if d["_real"] is None:
            real = d["_real"] = d["_make"]()
            for k, v in d["_attrs"].items():
                setattr(real, k, v)
            for name, args, kw in d["_calls"]:
                getattr(real, name)(*args, **kw)
        return d["_real"]

    def __setattr__(self, name, value):
        self._attrs[name] = value
        if self._real is not None:
            setattr(self._real, name, value)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kw):
            st = self._st
            if name in _CONTEXT:
                self._calls.append((name, args, kw))
                if self._real is not None:
                    getattr(self._real, name)(*args, **kw)
                return None
            if name == "column" and self._is_layout:
                return _Root(st, lambda: self._get().column(*args, **kw), False)
            i = st["i"]
            st["i"] = i + 1
            plan = st["plan"]
            gid = plan["assign"][i] if i < len(plan["assign"]) else plan["main"]
            if gid != st["gid"]:
                return _NULL
            real = self._get()
            if name == "box" and i in plan["titled"]:
                return _Box(real.column(align=True))
            return getattr(real, name)(*args, **kw)
        return call


class _Box:
    """A titled box that became a card: its title label and fold arrow are
    dropped (the card header shows them), the rest goes straight through."""

    def __init__(self, real, owner=None):
        d = self.__dict__
        d["_real"] = real
        d["_owner"] = owner or self
        d["_done"] = False

    def __setattr__(self, name, value):
        setattr(self._real, name, value)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        attr = getattr(self._real, name)
        owner = self._owner
        if owner._done or not callable(attr):
            return attr

        def call(*args, **kw):
            if owner._done:
                return attr(*args, **kw)
            if name == "label":
                owner.__dict__["_done"] = True
                return _NULL
            if name == "prop" and kw.get("emboss") is False \
                    and kw.get("icon") in _ARROWS:
                return _NULL
            if name in _CONTAINERS:
                return _Box(attr(*args, **kw), owner)
            owner.__dict__["_done"] = True
            return attr(*args, **kw)
        return call


# ---------------------------------------------------------------------------
# Plan: which top-level call goes to which card
# ---------------------------------------------------------------------------

def _is_heading(it):
    return (it["m"] == "label" and it["text"].strip().endswith(":")
            and it["icon"] not in _STATUS)


def _is_card_box(it):
    return it["m"] == "box" and it["title"] is not None


def _make_plan(tool, context):
    items = []
    _pkg().draw_tool(tool, _Rec(items, is_layout=True), context)

    n = len(items)
    assign = [0] * n                       # index into groups, -1 = dropped
    groups = [(tool[1], tool[4])]          # 0 = the tool's main card
    titled, arrows = set(), []
    cur = 0
    for i, it in enumerate(items):
        if _is_heading(it):
            groups.append((it["text"].strip().rstrip(":").strip(), it["icon"]))
            cur = len(groups) - 1
            assign[i] = -1
        elif _is_card_box(it):
            groups.append((it["title"][0].strip().rstrip(":").strip(), it["title"][1]))
            assign[i] = len(groups) - 1
            titled.add(i)
            if it["arrow"] is not None:
                arrows.append(it["arrow"])
            cur = 0
        elif it["m"] == "separator" and cur != 0:
            # After a gap inside a section: the big action buttons (or the
            # buttons that end the tool) go back to the main card.
            j = i + 1
            while j < n and items[j]["m"] != "separator" \
                    and not _is_heading(items[j]) and not _is_card_box(items[j]):
                j += 1
            run = items[i + 1:j]
            if any(r["op"] and (r["scale"] > 1.0 or j >= n) for r in run):
                cur = 0
            assign[i] = cur
        else:
            assign[i] = cur

    # The tool's last section often ends in its big run button with no gap
    # before it: that button and what follows belong to the main card.
    if cur != 0:
        idx = [i for i in range(n) if assign[i] == cur]
        big = next((k for k, i in enumerate(idx)
                    if items[i]["op"] and items[i]["scale"] > 1.0), None)
        if big is not None and big > 0:
            for i in idx[big:]:
                assign[i] = 0

    # Separators at a card's start or end are noise.
    for g in range(len(groups)):
        idx = [i for i in range(n) if assign[i] == g]
        while idx and items[idx[0]]["m"] == "separator":
            assign[idx.pop(0)] = -1
        while idx and items[idx[-1]]["m"] == "separator":
            assign[idx.pop()] = -1

    used = [g for g in range(len(groups)) if g in assign]
    cards = [("main" if g == 0 else f"g{g}", groups[g][0], groups[g][1])
             for g in used]
    return {"assign": ["main" if g == 0 else f"g{g}" if g > 0 else None
                       for g in assign],
            "main": "main", "titled": titled, "arrows": arrows, "cards": cards}


def _plan(tool, context):
    now = time.monotonic()
    hit = _PLANS.get(tool[0])
    if hit is not None and now - hit[0] < 0.03:
        return hit[1]
    plan = _make_plan(tool, context)
    _PLANS[tool[0]] = (now, plan)
    return plan


def _fail(tool, what):
    if tool[0] not in _NO_SPLIT:
        _NO_SPLIT.add(tool[0])
        print(f"[AranTools] window: '{tool[0]}' is shown as one card ({what}):")
        traceback.print_exc()


def _draw_card(tool, gid, layout, context):
    try:
        plan = _plan(tool, context)
        st = {"i": 0, "gid": gid, "plan": plan}
        _pkg().draw_tool(tool, _Root(st, lambda: layout, True), context)
    except Exception:
        _fail(tool, "draw")
        raise


def cards(tool, context, write=False):
    """[(id, label, draw, kind, opts)] when the tool's UI splits into more
    than one card, else None.

    write=True (the editor's timer, never a draw): fold arrows of boxes that
    became cards are opened, so a card is never empty behind its own header."""
    if tool[0] in _NO_SPLIT:
        return None
    try:
        plan = _plan(tool, context)
        if write:
            opened = False
            for data, attr in plan["arrows"]:
                if getattr(data, attr, True) is False:
                    setattr(data, attr, True)
                    opened = True
            if opened:
                _PLANS.pop(tool[0], None)
                plan = _plan(tool, context)
    except Exception:
        _fail(tool, "layout")
        return None
    if len(plan["cards"]) < 2:
        return None
    icons = _pkg().tools_window._icon
    out = []
    for gid, title, icon in plan["cards"]:
        opts = {'pin': True} if gid == "main" else {}
        if icons(icon) != 'NONE':
            opts['icon'] = icon
        out.append((gid, title,
                    lambda layout, ctx, g=gid: _draw_card(tool, g, layout, ctx),
                    '', opts))
    return out


def clear():
    _NO_SPLIT.clear()
    _PLANS.clear()
