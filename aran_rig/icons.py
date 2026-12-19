"""Aran Rig: custom icons (PNG files in aran_rig/icons)."""

import os

import bpy
import bpy.utils.previews

_PCOLL = [None]
_DIR = os.path.join(os.path.dirname(__file__), "icons")


def icon(name):
    """icon_value of a custom icon, 0 when it is missing."""
    pc = _PCOLL[0]
    if pc is None:
        return 0
    p = pc.get(name)
    return p.icon_id if p is not None else 0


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
