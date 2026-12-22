"""Aran Rig: the in-house rigging system of Aran Tools.

    props      the blueprint (modules, groups, settings) on the armature
    modules    the kinds of part: spine, arm, leg ... and the custom ones
    core       the build engine: guides, fingerprints, incremental rebuild
    groups     groups -> bone collections, colours, selectability
    shapes     control shapes, Edit Shape / Apply / Mirror
    arp        taking over an Auto-Rig Pro rig without changing it
    export     FBX export: files, meshes, actions; own engine and Auto-Rig Pro's
    templates  starting rigs
    ops / ui   operators and the panel
    icons      the custom icons
"""

from . import props, shapes, core, groups, modules, templates, arp, export, ops, points, skin, icons, ui

_MODULES = (props, export, ops, points, skin, icons, ui)


def register():
    for m in _MODULES:
        m.register()
    core.start_watch()


def unregister():
    core.stop_watch()
    for m in reversed(_MODULES):
        try:
            m.unregister()
        except Exception:
            pass
