"""Writes the Aran Tools icon SVGs (64 x 64) into this folder. Dev tool: the
add-on only loads the PNGs one folder up (ui_kit.py). Render them with
    node render_icons.js [contact_sheet.png]

Names:  sec_<section id, lower case>   a section of the add-on
        <tool id>                      a tool (_TOOL_REGISTRY in __init__.py)
        a_<action>                     shared actions (run, restore, help ...)

Style (same as aran_rig/icons): thick round strokes that survive being drawn
at 16-20 px; grey for the object, one accent colour for what the tool does.
"""
import os

G = "#9a9a9a"      # quiet grey
W = "#ececec"      # light
O = "#ff9a3c"      # orange
B = "#4da3ff"      # blue
N = "#5fd38d"      # green
R = "#ff5c6c"      # red
Y = "#ffd24a"      # yellow
P = "#b58cff"      # purple
D = "#2b2b2b"      # dark (cut-outs)

HEAD = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" fill="none" stroke-linecap="round" stroke-linejoin="round">'


def bone(x1, y1, x2, y2, c, w=7):
    return (f'<path d="M{x1} {y1}L{x2} {y2}" stroke="{c}" stroke-width="{w}"/>'
            f'<circle cx="{x1}" cy="{y1}" r="{w * 0.85:.1f}" fill="{c}"/>'
            f'<circle cx="{x2}" cy="{y2}" r="{w * 0.6:.1f}" fill="{c}"/>')


def cube(c=G, w=5):
    return f'<path d="M10 20L32 8L54 20V44L32 56L10 44Z M10 20L32 32L54 20M32 32V56" stroke="{c}" stroke-width="{w}"/>'


def sq(x, y, c, r=9):
    """A mesh island: a rounded square, r = half its side."""
    return f'<rect x="{x}" y="{y}" width="{2 * r}" height="{2 * r}" rx="4" fill="{c}"/>'


def arrow_up(c=O, w=7):
    return f'<path d="M32 40V8M20 20L32 8L44 20" stroke="{c}" stroke-width="{w}"/>'


def tray(c=W, w=7):
    return f'<path d="M14 30V52H50V30" stroke="{c}" stroke-width="{w}"/>'


def tree(trunk=O, leaf=N):
    return (f'<path d="M32 58V30M32 44L20 34M32 38L44 28" stroke="{trunk}" stroke-width="6"/>'
            f'<circle cx="32" cy="20" r="14" fill="{leaf}"/><circle cx="17" cy="30" r="8" fill="{leaf}"/>'
            f'<circle cx="47" cy="26" r="8" fill="{leaf}"/>')


def feather(c=P, quill=W):
    return (f'<path d="M12 54C14 30 28 10 52 8C52 32 36 48 12 54Z" fill="{c}"/>'
            f'<path d="M8 58L44 16" stroke="{quill}" stroke-width="5"/>')


def rocket():
    return (f'<path d="M32 4C44 12 46 28 42 42H22C18 28 20 12 32 4Z" fill="{W}"/><circle cx="32" cy="22" r="6" fill="{B}"/>'
            f'<path d="M22 34L10 46H22M42 34L54 46H42" stroke="{G}" stroke-width="5"/><path d="M26 48L32 60L38 48Z" fill="{O}"/>')


def small_rocket():
    return (f'<path d="M48 34C55 39 56 48 54 56H42C40 48 41 39 48 34Z" fill="{W}"/>'
            f'<path d="M44 58L48 63L52 58Z" fill="{O}"/>')


def play(c=N):
    return f'<path d="M18 10L52 32L18 54Z" fill="{c}" stroke="{c}" stroke-width="6"/>'


def brush(tip=R):
    return (f'<path d="M44 8L56 20L30 46L18 34Z" fill="{W}"/>'
            f'<path d="M18 36C8 38 12 52 6 56C18 58 28 54 28 46Z" fill="{tip}"/>')


def image(c=W, line=B):
    return (f'<rect x="8" y="30" width="48" height="26" rx="4" stroke="{c}" stroke-width="5"/>'
            f'<path d="M8 46L22 38L34 48L44 42L56 50" stroke="{line}" stroke-width="4"/>')


ICONS = {
    # ── sections ──────────────────────────────────────────────────────────
    'sec_modeling': cube(W) + f'<circle cx="32" cy="32" r="6" fill="{O}"/><circle cx="54" cy="20" r="6" fill="{O}"/>',
    'sec_aranrig': f'<circle cx="32" cy="32" r="25" stroke="{B}" stroke-width="6"/>' + bone(20, 44, 44, 20, O, 8),
    'sec_rigging': f'<path d="M32 6C46 6 54 18 54 32S46 58 32 58Z" fill="{R}"/><path d="M32 6C18 6 10 18 10 32S18 58 32 58Z" fill="{B}"/>'
        + bone(22, 44, 42, 20, W, 6),
    'sec_haircards': feather(),
    'sec_animation': f'<path d="M6 46C20 46 22 18 36 18S48 40 58 40" stroke="{G}" stroke-width="5"/><path d="M36 6L48 18L36 30L24 18Z" fill="{Y}"/>'
        f'<circle cx="8" cy="46" r="5" fill="{N}"/><circle cx="57" cy="40" r="5" fill="{N}"/>',
    'sec_tree': tree(),
    'sec_baking': image() + f'<path d="M32 6V24M24 17L32 25L40 17" stroke="{O}" stroke-width="6"/>',
    'sec_texpaint': brush(),
    'sec_skins': f'<rect x="8" y="8" width="30" height="30" rx="5" fill="{B}"/><rect x="18" y="18" width="30" height="30" rx="5" fill="{Y}" stroke="{D}" stroke-width="3"/>'
        f'<rect x="28" y="28" width="30" height="30" rx="5" fill="{R}" stroke="{D}" stroke-width="3"/>',
    'sec_export': tray() + arrow_up(),
    'sec_scene': f'<path d="M32 8L56 20L32 32L8 20Z" fill="{W}"/><path d="M8 32L32 44L56 32M8 44L32 56L56 44" stroke="{B}" stroke-width="5"/>',
    'sec_engine': rocket(),

    # ── Aran Engine ───────────────────────────────────────────────────────
    'engine_level': f'<path d="M4 30L24 20L44 30L24 40Z" fill="{G}"/><path d="M14 28V16H22V24M28 26V10H36V30" stroke="{W}" stroke-width="5"/>' + small_rocket(),
    'engine_object': f'<path d="M6 20L22 12L38 20V38L22 46L6 38Z M6 20L22 28L38 20M22 28V46" stroke="{W}" stroke-width="5"/>' + small_rocket(),
    'engine_send_list': f'<path d="M8 12H40M8 26H34M8 40H28" stroke="{W}" stroke-width="6"/>' + small_rocket(),
    'engine_collection': f'<path d="M4 14H20L25 20H40V44H4Z" fill="{Y}"/>' + small_rocket(),

    # ── Scene ─────────────────────────────────────────────────────────────
    'rescale_scene': f'<rect x="6" y="34" width="24" height="24" rx="3" fill="{G}"/><rect x="6" y="6" width="52" height="52" rx="4" stroke="{W}" stroke-width="5" stroke-dasharray="7 8"/>'
        f'<path d="M34 30L52 12M40 12H52V24" stroke="{O}" stroke-width="6"/>',
    'batch_rig': bone(8, 28, 22, 10, O, 5) + bone(8, 56, 22, 38, O, 5)
        + f'<path d="M30 18H44M40 13L45 18L40 23M30 46H44M40 41L45 46L40 51" stroke="{W}" stroke-width="4"/>' + sq(48, 10, G, 6) + sq(48, 38, G, 6),
    'coll_baker': f'<path d="M4 12H18L22 17H34V36H4Z" fill="{Y}"/><path d="M30 34H44V58H30" stroke="{W}" stroke-width="0"/>'
        f'<path d="M24 42V52H34M30 47L35 52L30 57" stroke="{W}" stroke-width="4"/><path d="M40 40H52L55 44H60V60H40Z" fill="{O}"/>',
    'mod_sync': f'<path d="M30 8A10 10 0 0 0 18 22L6 34L12 40L24 28A10 10 0 0 0 38 16L30 24L24 18Z" fill="{B}"/>'
        f'<path d="M56 40A14 14 0 1 1 48 30" stroke="{N}" stroke-width="5"/><path d="M42 26L50 30L46 38" stroke="{N}" stroke-width="5"/>',
    'match_bounds': f'<rect x="6" y="6" width="52" height="52" rx="3" stroke="{W}" stroke-width="5" stroke-dasharray="7 8"/><rect x="20" y="20" width="24" height="24" rx="3" fill="{O}"/>'
        f'<path d="M20 20L10 10M44 20L54 10M20 44L10 54M44 44L54 54" stroke="{O}" stroke-width="4"/>',
    'seq_namer': f'<path d="M26 14H58M26 32H58M26 50H58" stroke="{W}" stroke-width="6"/>'
        f'<circle cx="11" cy="14" r="6" fill="{O}"/><circle cx="11" cy="32" r="6" fill="{O}"/><circle cx="11" cy="50" r="6" fill="{O}"/>',
    'bone_renamer': bone(8, 30, 26, 10, O, 6)
        + f'<path d="M8 50H34" stroke="{W}" stroke-width="6"/><path d="M42 54L46 44L56 34L60 38L50 48Z" fill="{B}" stroke="{B}" stroke-width="3"/>',

    # ── Modeling ──────────────────────────────────────────────────────────
    'edge_lining': f'<path d="M8 50L32 14L56 50" stroke="{G}" stroke-width="5"/><path d="M8 50L32 14L56 50" stroke="{O}" stroke-width="11" stroke-dasharray="1 15"/>',
    'brick_damage': f'<path d="M6 10H58V28H6ZM6 36H30V54H6ZM38 36H58V54H38Z" fill="{O}"/><path d="M30 6L24 20L34 30L26 44L32 58" stroke="{D}" stroke-width="5"/>',
    'primitive_buildings': f'<path d="M8 56V26L32 8L56 26V56Z" fill="{G}"/><path d="M26 56V40H38V56" stroke="{D}" stroke-width="5"/>'
        f'<path d="M4 28L32 6L60 28" stroke="{O}" stroke-width="7"/>',

    # ── Aran Rig ──────────────────────────────────────────────────────────
    'aran_rig': f'<circle cx="32" cy="32" r="25" stroke="{B}" stroke-width="6"/>' + bone(20, 44, 44, 20, O, 8),

    # ── Rig & Weights ─────────────────────────────────────────────────────
    'select_deform': bone(12, 50, 34, 28, O, 7) + f'<rect x="30" y="6" width="28" height="28" rx="3" stroke="{W}" stroke-width="4" stroke-dasharray="6 7"/>',
    'snap_bones': bone(10, 52, 34, 28, O, 7) + f'<path d="M46 8V28M36 18H56" stroke="{B}" stroke-width="5"/>',
    'auto_weights': f'<path d="M32 6C46 6 54 18 54 32S46 58 32 58 10 46 10 32 18 6 32 6Z" fill="{B}"/><path d="M32 6C46 6 54 18 54 32S46 58 32 58Z" fill="{R}"/>'
        f'<path d="M32 14L36 27L49 27L38 35L42 48L32 40L22 48L26 35L15 27L28 27Z" fill="{W}"/>',
    'feather_rigger': f'<path d="M14 50C16 30 28 14 48 12C48 32 34 46 14 50Z" fill="{P}"/>' + bone(10, 56, 44, 18, O, 5),
    'join_bind': sq(6, 10, G, 8) + sq(6, 36, G, 8) + f'<path d="M26 18H36V44H26M36 31H44" stroke="{W}" stroke-width="4"/><circle cx="52" cy="31" r="8" fill="{O}"/>',
    'weight_pointer': sq(6, 28, G, 13) + f'<path d="M34 34L56 12M44 10H56V22" stroke="{Y}" stroke-width="6"/>',
    'island_flatten': sq(8, 8, B, 10) + sq(36, 8, R, 10) + f'<path d="M8 46H56" stroke="{W}" stroke-width="7"/><path d="M18 32V38M46 32V38" stroke="{G}" stroke-width="4"/>',
    'smart_transfer': f'<circle cx="16" cy="36" r="11" fill="{B}"/><circle cx="48" cy="36" r="11" stroke="{B}" stroke-width="5"/>'
        f'<path d="M20 18C28 8 38 8 46 18M38 17H47V8" stroke="{W}" stroke-width="5"/>',
    'sync_vgroups': bone(8, 54, 24, 38, O, 6) + f'<path d="M34 12H56M34 26H56M34 40H56" stroke="{W}" stroke-width="5"/><path d="M40 54H56M48 47V61" stroke="{N}" stroke-width="5"/>',
    'unify_island': sq(6, 6, B, 7) + sq(26, 6, P, 7) + sq(46, 6, R, 7) + f'<path d="M13 24V32M33 24V32M53 24V32" stroke="{G}" stroke-width="4"/>'
        f'<rect x="6" y="38" width="54" height="18" rx="4" fill="{P}"/>',
    'island_copy': sq(6, 20, R, 12) + f'<path d="M34 32H44M40 26L46 32L40 38" stroke="{W}" stroke-width="4"/>'
        f'<rect x="48" y="8" width="12" height="12" rx="3" fill="{R}"/><rect x="48" y="26" width="12" height="12" rx="3" fill="{R}"/><rect x="48" y="44" width="12" height="12" rx="3" fill="{R}"/>',
    'contact_flood': f'<path d="M6 46H58" stroke="{G}" stroke-width="6"/><path d="M32 8C40 20 44 24 44 30A12 12 0 0 1 20 30C20 24 24 20 32 8Z" fill="{B}"/>'
        f'<path d="M14 56H50" stroke="{B}" stroke-width="5"/>',
    'island_rigid': bone(8, 52, 28, 32, O, 7) + sq(34, 6, W, 6) + sq(46, 22, W, 6) + sq(40, 42, W, 6)
        + f'<path d="M26 30L36 14M30 34L46 28M30 40L40 46" stroke="{G}" stroke-width="3"/>',

    # ── Trees ─────────────────────────────────────────────────────────────
    'tree': tree(),
    'tree_rings': f'<circle cx="32" cy="32" r="25" stroke="{O}" stroke-width="6"/><circle cx="32" cy="32" r="15" stroke="{O}" stroke-width="5"/><circle cx="32" cy="32" r="5" fill="{W}"/>',
    'tree_retopo': f'<path d="M22 58V30L10 12M42 58V32L54 12M30 20L34 8" stroke="{G}" stroke-width="5"/>'
        f'<path d="M22 38H42M22 48H42M18 26H46" stroke="{B}" stroke-width="5"/>',

    # ── Export ────────────────────────────────────────────────────────────
    'arp_export': tray() + arrow_up() + f'<path d="M4 8H16M4 18H12" stroke="{W}" stroke-width="5"/>',
    'export_sets': f'<rect x="6" y="8" width="22" height="16" rx="3" fill="{G}"/><rect x="6" y="30" width="22" height="16" rx="3" fill="{G}"/>'
        f'<path d="M36 16H50M46 11L51 16L46 21M36 38H50M46 33L51 38L46 43" stroke="{O}" stroke-width="5"/><path d="M6 56H58" stroke="{W}" stroke-width="5"/>',

    # ── Bake ──────────────────────────────────────────────────────────────
    'normal_bake': f'<rect x="6" y="6" width="52" height="52" rx="6" fill="#8080ff"/><circle cx="26" cy="26" r="9" fill="#c0a0ff"/><circle cx="42" cy="42" r="7" fill="#60c0ff"/>',
    'multires_setup': f'<path d="M6 54V34H22V20H38V8H58" stroke="{G}" stroke-width="5"/><path d="M6 54C22 54 24 30 34 22S50 10 58 8" stroke="{O}" stroke-width="6"/>',
    'decal_projector': f'<rect x="6" y="8" width="20" height="16" rx="3" fill="{Y}"/><path d="M26 12L56 40M22 24L36 58" stroke="{Y}" stroke-width="3" stroke-dasharray="4 6"/>'
        f'<path d="M34 60L60 60L58 38L38 42Z" fill="{G}"/>',
    'vcol_flow': f'<path d="M6 46C18 22 34 52 46 22" stroke="{B}" stroke-width="7"/><path d="M36 20L48 16L50 30" stroke="{B}" stroke-width="7"/>'
        f'<circle cx="12" cy="14" r="6" fill="{R}"/><circle cx="54" cy="50" r="6" fill="{N}"/>',

    # ── Animation ─────────────────────────────────────────────────────────
    'anim_org': f'<rect x="8" y="8" width="48" height="12" rx="4" fill="{Y}"/><rect x="8" y="26" width="48" height="12" rx="4" fill="{G}"/><rect x="8" y="44" width="48" height="12" rx="4" fill="{G}"/>',
    'cycle_tool': f'<path d="M52 32A20 20 0 1 1 44 16" stroke="{N}" stroke-width="7"/><path d="M36 6L46 16L36 24" stroke="{N}" stroke-width="7"/>'
        f'<path d="M24 44L30 30L38 36L42 26" stroke="{W}" stroke-width="5"/>',
    'pose_walk': f'<circle cx="14" cy="14" r="7" fill="{G}"/><path d="M14 22V40L8 56M14 40L22 56" stroke="{G}" stroke-width="5"/>'
        f'<path d="M28 30H40M36 24L42 30L36 36" stroke="{Y}" stroke-width="4"/><circle cx="52" cy="14" r="7" fill="{O}"/>'
        f'<path d="M52 22V40L44 56M52 40L58 54M52 28L42 18" stroke="{O}" stroke-width="5"/>',
    'wave_bake': f'<path d="M4 32C12 8 22 8 30 32S48 56 60 32" stroke="{B}" stroke-width="7"/><circle cx="30" cy="32" r="6" fill="{O}"/>'
        f'<circle cx="6" cy="30" r="5" fill="{O}"/><circle cx="58" cy="34" r="5" fill="{O}"/>',
    'ballistic': f'<circle cx="32" cy="16" r="12" fill="{O}"/><path d="M32 30V50M24 42L32 52L40 42" stroke="{W}" stroke-width="6"/><path d="M8 58H56" stroke="{G}" stroke-width="6"/>',
    'cartoonize': f'<path d="M6 54C40 54 28 10 58 10" stroke="{Y}" stroke-width="7"/><path d="M44 30L50 40L60 34" stroke="{R}" stroke-width="5"/><circle cx="8" cy="54" r="5" fill="{W}"/>',
    'spring_smooth': f'<path d="M8 32L16 16L24 48L32 16L40 48L48 16L56 32" stroke="{B}" stroke-width="6"/>',
    'inertia_fix': f'<circle cx="44" cy="32" r="14" fill="{O}"/><path d="M6 20H22M4 32H24M6 44H22" stroke="{W}" stroke-width="5"/>',
    'jiggle_bake': f'<circle cx="32" cy="40" r="16" fill="{R}"/><path d="M8 28C6 36 6 44 8 52M56 28C58 36 58 44 56 52" stroke="{W}" stroke-width="5"/><path d="M32 6V24" stroke="{G}" stroke-width="5"/>',
    'noise_bones': f'<path d="M4 34L12 22L18 44L26 14L32 50L40 24L46 40L52 28L60 34" stroke="{P}" stroke-width="5"/>',
    'mirror_anim': f'<path d="M32 6V58" stroke="{W}" stroke-width="5" stroke-dasharray="2 9"/><path d="M24 14V50L6 50Z" fill="{O}" stroke="{O}" stroke-width="4"/>'
        f'<path d="M40 14V50L58 50Z" stroke="{B}" stroke-width="5"/>',
    'anim_loop': f'<path d="M20 20H44A12 12 0 0 1 44 44H20A12 12 0 0 1 20 20Z" stroke="{N}" stroke-width="7"/><path d="M28 12L20 20L28 28" stroke="{N}" stroke-width="6"/>',

    # ── Feathers ──────────────────────────────────────────────────────────
    'feather_cards': feather() + f'<path d="M46 44H62M54 36V52" stroke="{N}" stroke-width="6"/>',
    'body_uv': f'<path d="M6 6H30V30H6Z" stroke="{G}" stroke-width="4"/><path d="M6 18H30M18 6V30" stroke="{G}" stroke-width="3"/>'
        f'<path d="M34 18H44V34M38 29L44 35L50 29" stroke="{W}" stroke-width="4"/><path d="M26 58C28 46 36 38 50 38C50 50 40 56 26 58Z" fill="{P}"/>',

    # ── Texture Paint / Skins ─────────────────────────────────────────────
    'texture_paint': brush(),
    'volume_paint': cube(W, 4) + f'<path d="M10 20L32 32V56L10 44Z" fill="{R}"/><path d="M32 32L54 20V44L32 56Z" fill="{B}"/>',
    'skin_simulator': f'<rect x="6" y="6" width="24" height="24" rx="5" fill="{B}"/><rect x="34" y="34" width="24" height="24" rx="5" fill="{R}"/>'
        f'<path d="M40 10H52V22M24 54H12V42" stroke="{W}" stroke-width="5"/><path d="M47 17L52 22L57 17M7 47L12 42L17 47" stroke="{W}" stroke-width="5"/>',

    # ── shared actions ────────────────────────────────────────────────────
    'a_run': play(),
    'a_restore': f'<path d="M20 12L8 24L20 36" stroke="{W}" stroke-width="7"/><path d="M8 24H38A16 16 0 0 1 38 56H22" stroke="{W}" stroke-width="7"/>',
    'a_add': f'<path d="M32 10V54M10 32H54" stroke="{N}" stroke-width="9"/>',
    'a_remove': f'<path d="M10 32H54" stroke="{R}" stroke-width="9"/>',
    'a_trash': f'<path d="M12 16H52M24 16V8H40V16M18 16L21 56H43L46 16" stroke="{R}" stroke-width="6"/>',
    'a_pick': f'<path d="M12 52L16 40L36 20L44 28L24 48Z" fill="{W}" stroke="{W}" stroke-width="4"/><path d="M34 14L50 30" stroke="{B}" stroke-width="8"/>'
        f'<path d="M42 22L52 12" stroke="{B}" stroke-width="12"/>',
    'a_folder': f'<path d="M6 16H26L32 24H58V52H6Z" fill="{Y}"/>',
    'a_refresh': f'<path d="M52 32A20 20 0 1 1 44 16" stroke="{B}" stroke-width="7"/><path d="M36 6L46 16L36 24" stroke="{B}" stroke-width="7"/>',
    'a_settings': f'<circle cx="32" cy="32" r="10" stroke="{W}" stroke-width="7"/>'
        f'<path d="M32 6V14M32 50V58M6 32H14M50 32H58M14 14L20 20M44 44L50 50M50 14L44 20M14 50L20 44" stroke="{W}" stroke-width="7"/>',
    'a_help': f'<circle cx="32" cy="32" r="24" stroke="{G}" stroke-width="5"/><path d="M24 26C24 14 42 16 40 28C39 34 32 34 32 40" stroke="{G}" stroke-width="6"/><circle cx="32" cy="50" r="3.5" fill="{G}"/>',
    'a_pin': f'<path d="M24 8H40L38 28L48 38H16L26 28Z" stroke="{G}" stroke-width="5"/><path d="M32 38V58" stroke="{G}" stroke-width="5"/>',
    'a_pin_on': f'<path d="M24 8H40L38 28L48 38H16L26 28Z" fill="{Y}" stroke="{Y}" stroke-width="5"/><path d="M32 38V58" stroke="{Y}" stroke-width="5"/>',
    'a_ok': f'<circle cx="32" cy="32" r="24" fill="{N}"/><path d="M20 33L29 42L45 24" stroke="{D}" stroke-width="7"/>',
    'a_need': f'<circle cx="32" cy="32" r="22" stroke="{Y}" stroke-width="6"/><path d="M32 20V34" stroke="{Y}" stroke-width="7"/><circle cx="32" cy="45" r="4" fill="{Y}"/>',
    'a_eye': f'<path d="M4 32C16 12 48 12 60 32C48 52 16 52 4 32Z" stroke="{W}" stroke-width="5"/><circle cx="32" cy="32" r="8" fill="{B}"/>',
    'a_close': f'<path d="M14 14L50 50M50 14L14 50" stroke="{G}" stroke-width="8"/>',
    'a_window': f'<rect x="6" y="10" width="52" height="44" rx="5" stroke="{W}" stroke-width="5"/><path d="M6 22H58" stroke="{W}" stroke-width="5"/><rect x="14" y="30" width="16" height="16" rx="2" fill="{B}"/><rect x="36" y="30" width="14" height="16" rx="2" fill="{O}"/>',
}


# ── Inside the tools: Blender's stock icons, redrawn ──────────────────────
# Named  b_<stock icon name, lower case>. ui_kit swaps them in for the stock
# icon of every button, field and label a tool draws (ui_kit.IconLayout).
def eye(c=W, pupil=B):
    return (f'<path d="M4 32C16 12 48 12 60 32C48 52 16 52 4 32Z" stroke="{c}" stroke-width="5"/>'
            f'<circle cx="32" cy="32" r="8" fill="{pupil}"/>')


def arrow(d, c, w=7):
    return f'<path d="{d}" stroke="{c}" stroke-width="{w}"/>'


def mesh(c=W, dot=O):
    return (f'<path d="M10 50L22 14L54 22L44 54Z M22 14L44 54" stroke="{c}" stroke-width="5"/>'
            f'<circle cx="10" cy="50" r="5" fill="{dot}"/><circle cx="22" cy="14" r="5" fill="{dot}"/>'
            f'<circle cx="54" cy="22" r="5" fill="{dot}"/><circle cx="44" cy="54" r="5" fill="{dot}"/>')


def wrench(c=B):
    return (f'<path d="M14 50L36 28" stroke="{c}" stroke-width="9"/>'
            f'<path d="M34 30A12 12 0 1 0 46 12L42 20L46 26L52 22A12 12 0 0 1 34 30Z" fill="{c}"/>')


def clock(c=W, hand=O):
    return (f'<circle cx="32" cy="32" r="24" stroke="{c}" stroke-width="5"/>'
            f'<path d="M32 18V32L42 40" stroke="{hand}" stroke-width="6"/>')


def curve(c=B, w=6):
    return f'<path d="M6 50C20 50 22 14 32 14S44 50 58 50" stroke="{c}" stroke-width="{w}"/>'


def gear(c=W):
    return (f'<circle cx="32" cy="32" r="10" stroke="{c}" stroke-width="7"/>'
            f'<path d="M32 6V16M32 48V58M6 32H16M48 32H58M14 14L21 21M43 43L50 50M14 50L21 43M43 21L50 14" stroke="{c}" stroke-width="7"/>')


INNER = {
    'info': f'<circle cx="32" cy="32" r="24" fill="{B}"/><path d="M32 30V46" stroke="{D}" stroke-width="7"/><circle cx="32" cy="20" r="4.5" fill="{D}"/>',
    'error': f'<path d="M32 6L60 56H4Z" fill="{R}"/><path d="M32 24V38" stroke="{D}" stroke-width="7"/><circle cx="32" cy="47" r="4" fill="{D}"/>',
    'warning': f'<path d="M32 6L60 56H4Z" fill="{Y}"/><path d="M32 24V38" stroke="{D}" stroke-width="7"/><circle cx="32" cy="47" r="4" fill="{D}"/>',
    'checkmark': arrow("M10 34L26 50L54 16", N, 9),
    'file_tick': f'<path d="M14 6H38L50 18V58H14Z" stroke="{W}" stroke-width="5"/>' + arrow("M22 38L30 46L44 28", N, 6),
    'add': f'<path d="M32 10V54M10 32H54" stroke="{N}" stroke-width="9"/>',
    'plus': f'<path d="M32 10V54M10 32H54" stroke="{N}" stroke-width="9"/>',
    'remove': f'<path d="M10 32H54" stroke="{R}" stroke-width="9"/>',
    'x': f'<path d="M14 14L50 50M50 14L14 50" stroke="{G}" stroke-width="8"/>',
    'cancel': f'<circle cx="32" cy="32" r="24" stroke="{R}" stroke-width="6"/><path d="M15 15L49 49" stroke="{R}" stroke-width="6"/>',
    'trash': f'<path d="M12 16H52M24 16V8H40V16M18 16L21 56H43L46 16" stroke="{R}" stroke-width="6"/>',
    'file_refresh': f'<path d="M52 32A20 20 0 1 1 44 16" stroke="{B}" stroke-width="7"/><path d="M36 6L46 16L36 24" stroke="{B}" stroke-width="7"/>',
    'loop_back': f'<path d="M20 12L8 24L20 36" stroke="{W}" stroke-width="7"/><path d="M8 24H38A16 16 0 0 1 38 56H22" stroke="{W}" stroke-width="7"/>',
    'recover_last': f'<path d="M20 12L8 24L20 36" stroke="{O}" stroke-width="7"/><path d="M8 24H38A16 16 0 0 1 38 56H22" stroke="{O}" stroke-width="7"/>',
    'loop_forwards': f'<path d="M44 12L56 24L44 36" stroke="{W}" stroke-width="7"/><path d="M56 24H26A16 16 0 0 0 26 56H42" stroke="{W}" stroke-width="7"/>',
    'forward': arrow("M8 32H52M38 18L52 32L38 46", O, 8),
    'arrow_leftright': arrow("M6 32H58M18 20L6 32L18 44M46 20L58 32L46 44", W, 6),
    'export': f'<path d="M14 30V52H50V30" stroke="{W}" stroke-width="7"/>' + arrow("M32 40V8M20 20L32 8L44 20", O),
    'import': f'<path d="M14 30V52H50V30" stroke="{W}" stroke-width="7"/>' + arrow("M32 6V38M20 26L32 38L44 26", B),
    'file_folder': f'<path d="M6 16H26L32 24H58V52H6Z" fill="{Y}"/>',
    'newfolder': f'<path d="M6 16H26L32 24H58V52H6Z" fill="{Y}"/><path d="M32 30V48M23 39H41" stroke="{D}" stroke-width="6"/>',
    'folder_redirect': f'<path d="M6 16H26L32 24H58V52H6Z" fill="{Y}"/>' + arrow("M20 40H42M34 32L42 40L34 48", D, 6),
    'file': f'<path d="M14 6H38L50 18V58H14Z" stroke="{W}" stroke-width="5"/><path d="M38 6V18H50" stroke="{W}" stroke-width="5"/>',
    'file_blank': f'<path d="M14 6H38L50 18V58H14Z" stroke="{G}" stroke-width="5"/>',
    'hide_off': eye(),
    'hide_on': f'<path d="M4 32C16 46 48 46 60 32" stroke="{G}" stroke-width="5"/><path d="M14 42L8 50M32 46V54M50 42L56 50" stroke="{G}" stroke-width="5"/>',
    'restrict_select_off': f'<path d="M16 6L16 50L27 39L35 58L43 54L35 36H50Z" fill="{W}"/>',
    'restrict_select_on': f'<path d="M16 6L16 50L27 39L35 58L43 54L35 36H50Z" fill="{G}"/>',
    'restrict_render_off': f'<rect x="6" y="18" width="40" height="32" rx="5" fill="{W}"/><path d="M46 28L58 20V48L46 40Z" fill="{W}"/><circle cx="26" cy="34" r="8" fill="{B}"/>',
    'render_still': f'<rect x="6" y="18" width="40" height="32" rx="5" fill="{W}"/><path d="M46 28L58 20V48L46 40Z" fill="{W}"/><circle cx="26" cy="34" r="8" fill="{B}"/>',
    'mesh_data': mesh(),
    'outliner_ob_mesh': mesh(),
    'object_data': mesh(W, B),
    'object_datamode': f'<path d="M10 20L32 8L54 20V44L32 56L10 44Z M10 20L32 32L54 20M32 32V56" stroke="{W}" stroke-width="5"/><circle cx="32" cy="32" r="6" fill="{O}"/>',
    'cube': f'<path d="M10 20L32 8L54 20V44L32 56L10 44Z M10 20L32 32L54 20M32 32V56" stroke="{W}" stroke-width="5"/>',
    'mesh_plane': f'<path d="M6 40L26 24H58L38 40Z" stroke="{W}" stroke-width="5"/>',
    'mesh_cone': f'<path d="M32 6L12 52H52Z" stroke="{W}" stroke-width="5"/><ellipse cx="32" cy="52" rx="20" ry="5" stroke="{W}" stroke-width="5"/>',
    'mesh_circle': f'<circle cx="32" cy="32" r="22" stroke="{W}" stroke-width="5" stroke-dasharray="10 6"/>',
    'mesh_cylinder': f'<ellipse cx="32" cy="14" rx="18" ry="7" stroke="{W}" stroke-width="5"/><path d="M14 14V50M50 14V50" stroke="{W}" stroke-width="5"/><path d="M14 50A18 7 0 0 0 50 50" stroke="{W}" stroke-width="5"/>',
    'vertexsel': f'<path d="M10 54L54 10" stroke="{G}" stroke-width="4"/><circle cx="32" cy="32" r="10" fill="{O}"/>',
    'edgesel': f'<path d="M10 54L54 10" stroke="{O}" stroke-width="8"/><circle cx="10" cy="54" r="5" fill="{W}"/><circle cx="54" cy="10" r="5" fill="{W}"/>',
    'bone_data': '',
    'armature_data': '',
    'outliner_data_armature': '',
    'group_bone': '',
    'linked': f'<path d="M26 38L38 26" stroke="{W}" stroke-width="6"/><rect x="6" y="30" width="24" height="16" rx="8" transform="rotate(-45 18 38)" stroke="{B}" stroke-width="6"/><rect x="34" y="18" width="24" height="16" rx="8" transform="rotate(-45 46 26)" stroke="{B}" stroke-width="6"/>',
    'unlinked': f'<rect x="6" y="30" width="24" height="16" rx="8" transform="rotate(-45 18 38)" stroke="{G}" stroke-width="6"/><rect x="34" y="18" width="24" height="16" rx="8" transform="rotate(-45 46 26)" stroke="{G}" stroke-width="6"/>',
    'image_data': f'<rect x="6" y="10" width="52" height="44" rx="5" stroke="{W}" stroke-width="5"/><path d="M8 46L22 32L34 44L44 36L56 46" stroke="{B}" stroke-width="5"/><circle cx="42" cy="22" r="5" fill="{Y}"/>',
    'image_alpha': f'<rect x="6" y="10" width="52" height="44" rx="5" stroke="{W}" stroke-width="5"/><rect x="12" y="16" width="10" height="10" fill="{G}"/><rect x="32" y="16" width="10" height="10" fill="{G}"/><rect x="22" y="26" width="10" height="10" fill="{G}"/><rect x="42" y="26" width="10" height="10" fill="{G}"/><rect x="12" y="36" width="10" height="10" fill="{G}"/><rect x="32" y="36" width="10" height="10" fill="{G}"/>',
    'texture': f'<rect x="8" y="8" width="48" height="48" rx="5" fill="{O}"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{D}" stroke-width="4"/>',
    'node_texture': f'<rect x="8" y="8" width="48" height="48" rx="5" fill="{O}"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{D}" stroke-width="4"/>',
    'material': f'<circle cx="32" cy="32" r="24" fill="{R}"/><circle cx="24" cy="24" r="8" fill="{W}" opacity="0.7"/>',
    'color': f'<circle cx="22" cy="24" r="14" fill="{R}"/><circle cx="42" cy="24" r="14" fill="{N}" opacity="0.85"/><circle cx="32" cy="42" r="14" fill="{B}" opacity="0.85"/>',
    'group_vcol': f'<circle cx="22" cy="24" r="14" fill="{R}"/><circle cx="42" cy="24" r="14" fill="{N}" opacity="0.85"/><circle cx="32" cy="42" r="14" fill="{B}" opacity="0.85"/>',
    'uv': f'<rect x="8" y="8" width="48" height="48" rx="4" stroke="{G}" stroke-width="4"/><path d="M16 46L26 18L48 26L40 48Z" stroke="{O}" stroke-width="5"/>',
    'uv_data': f'<rect x="8" y="8" width="48" height="48" rx="4" stroke="{G}" stroke-width="4"/><path d="M16 46L26 18L48 26L40 48Z" stroke="{O}" stroke-width="5"/>',
    'uv_sync_select': f'<rect x="8" y="8" width="48" height="48" rx="4" stroke="{G}" stroke-width="4"/><path d="M16 46L26 18L48 26L40 48Z" stroke="{B}" stroke-width="5"/>',
    'time': clock(),
    'anim': f'<path d="M6 46H58" stroke="{G}" stroke-width="4"/><path d="M14 46L22 38L30 46L22 54Z" fill="{Y}"/><path d="M34 46L42 38L50 46L42 54Z" fill="{Y}"/><path d="M10 30C22 6 42 6 54 30" stroke="{O}" stroke-width="5"/>',
    'action': f'<path d="M6 46H58" stroke="{G}" stroke-width="4"/><path d="M14 46L22 38L30 46L22 54Z" fill="{Y}"/><path d="M34 46L42 38L50 46L42 54Z" fill="{Y}"/><path d="M10 30C22 6 42 6 54 30" stroke="{O}" stroke-width="5"/>',
    'keyframe': f'<path d="M32 8L56 32L32 56L8 32Z" fill="{Y}"/>',
    'keyingset': f'<path d="M24 10L44 30L24 50L4 30Z" fill="{Y}"/><path d="M42 14L60 32L42 50" stroke="{Y}" stroke-width="5"/>',
    'fcurve': curve(),
    'ipo_sine': f'<path d="M4 32C14 6 22 6 32 32S50 58 60 32" stroke="{B}" stroke-width="6"/>',
    'ipo_linear': arrow("M8 54L56 10", B, 6),
    'ipo_expo': f'<path d="M6 56C34 56 44 40 58 6" stroke="{B}" stroke-width="6"/>',
    'ipo_bounce': f'<path d="M4 54C10 10 18 10 24 54C28 30 34 30 38 54C40 42 44 42 46 54" stroke="{B}" stroke-width="5"/><circle cx="54" cy="48" r="6" fill="{O}"/>',
    'play': f'<path d="M18 10L52 32L18 54Z" fill="{N}" stroke="{N}" stroke-width="6"/>',
    'rec': f'<circle cx="32" cy="32" r="18" fill="{R}"/>',
    'record_on': f'<circle cx="32" cy="32" r="18" fill="{R}"/>',
    'pinned': f'<path d="M24 8H40L38 28L48 38H16L26 28Z" fill="{Y}" stroke="{Y}" stroke-width="5"/><path d="M32 38V58" stroke="{Y}" stroke-width="5"/>',
    'unpinned': f'<path d="M24 8H40L38 28L48 38H16L26 28Z" stroke="{G}" stroke-width="5"/><path d="M32 38V58" stroke="{G}" stroke-width="5"/>',
    'solo_on': f'<path d="M32 6L39 23L57 24L43 36L48 54L32 44L16 54L21 36L7 24L25 23Z" fill="{Y}"/>',
    'fake_user_on': f'<path d="M32 54L8 30A13 13 0 0 1 32 14A13 13 0 0 1 56 30Z" fill="{R}"/>',
    'locked': f'<rect x="12" y="28" width="40" height="28" rx="5" fill="{Y}"/><path d="M20 28V20A12 12 0 0 1 44 20V28" stroke="{Y}" stroke-width="6"/>',
    'preferences': gear(),
    'system': gear(G),
    'modifier': wrench(),
    'modifier_data': wrench(),
    'question': f'<circle cx="32" cy="32" r="24" stroke="{G}" stroke-width="5"/><path d="M24 26C24 14 42 16 40 28C39 34 32 34 32 40" stroke="{G}" stroke-width="6"/><circle cx="32" cy="50" r="3.5" fill="{G}"/>',
    'eyedropper': f'<path d="M12 52L16 40L36 20L44 28L24 48Z" fill="{W}" stroke="{W}" stroke-width="4"/><path d="M34 14L50 30" stroke="{B}" stroke-width="8"/>',
    'viewzoom': f'<circle cx="26" cy="26" r="16" stroke="{W}" stroke-width="6"/><path d="M38 38L56 56" stroke="{W}" stroke-width="8"/>',
    'zoom_all': f'<path d="M8 22V8H22M42 8H56V22M56 42V56H42M22 56H8V42" stroke="{W}" stroke-width="6"/><circle cx="32" cy="32" r="8" fill="{B}"/>',
    'fullscreen_enter': f'<path d="M8 22V8H22M42 8H56V22M56 42V56H42M22 56H8V42" stroke="{O}" stroke-width="6"/>',
    'view_pan': f'<path d="M32 6V58M6 32H58" stroke="{W}" stroke-width="5"/><path d="M24 14L32 6L40 14M24 50L32 58L40 50M14 24L6 32L14 40M50 24L58 32L50 40" stroke="{W}" stroke-width="5"/>',
    'duplicate': f'<rect x="20" y="20" width="36" height="36" rx="5" fill="{B}"/><rect x="8" y="8" width="36" height="36" rx="5" stroke="{W}" stroke-width="5"/>',
    'copydown': f'<rect x="20" y="20" width="36" height="36" rx="5" fill="{B}"/><rect x="8" y="8" width="36" height="36" rx="5" stroke="{W}" stroke-width="5"/>',
    'mod_mirror': f'<path d="M32 4V60" stroke="{G}" stroke-width="4" stroke-dasharray="6 5"/><path d="M26 14L8 32L26 50Z" fill="{W}"/><path d="M38 14L56 32L38 50Z" stroke="{O}" stroke-width="5"/>',
    'strands': f'<path d="M12 58C12 40 20 30 20 8M26 58C26 40 34 30 34 8M40 58C40 40 48 30 48 8" stroke="{P}" stroke-width="5"/>',
    'greasepencil': f'<path d="M44 8L56 20L24 52L10 54L12 40Z" fill="{W}"/><path d="M12 40L24 52" stroke="{N}" stroke-width="5"/>',
    'outliner_ob_greasepencil': f'<path d="M44 8L56 20L24 52L10 54L12 40Z" fill="{W}"/><path d="M12 40L24 52" stroke="{N}" stroke-width="5"/>',
    'outliner_data_gp_layer': f'<path d="M6 24L32 12L58 24L32 36Z" fill="{N}"/><path d="M6 36L32 48L58 36" stroke="{W}" stroke-width="5"/>',
    'outliner_ob_curves': f'<path d="M12 58C12 40 20 30 20 8M26 58C26 40 34 30 34 8M40 58C40 40 48 30 48 8" stroke="{N}" stroke-width="5"/>',
    'outliner_collection': f'<rect x="8" y="14" width="48" height="40" rx="5" stroke="{W}" stroke-width="5"/><path d="M8 24H56" stroke="{W}" stroke-width="5"/>',
    'collection_new': f'<rect x="8" y="14" width="48" height="40" rx="5" stroke="{W}" stroke-width="5"/><path d="M32 30V48M23 39H41" stroke="{N}" stroke-width="6"/>',
    'group': f'<rect x="8" y="14" width="48" height="40" rx="5" stroke="{W}" stroke-width="5"/><path d="M8 24H56" stroke="{W}" stroke-width="5"/>',
    'orientation_gimbal': f'<circle cx="32" cy="32" r="22" stroke="{R}" stroke-width="5"/><ellipse cx="32" cy="32" rx="22" ry="9" stroke="{N}" stroke-width="5"/><ellipse cx="32" cy="32" rx="9" ry="22" stroke="{B}" stroke-width="5"/>',
    'orientation_normal': f'<path d="M6 48H58" stroke="{W}" stroke-width="6"/>' + arrow("M32 48V10M22 20L32 10L42 20", B, 6),
    'object_origin': f'<circle cx="32" cy="32" r="14" stroke="{W}" stroke-width="5"/><circle cx="32" cy="32" r="5" fill="{O}"/>',
    'empty_arrows': arrow("M14 50V14M14 50H50M14 50L40 24", W, 5) + f'<circle cx="14" cy="50" r="5" fill="{O}"/>',
    'empty_single_arrow': arrow("M32 56V10M22 20L32 10L42 20", W, 6),
    'outliner_ob_empty': arrow("M14 50V14M14 50H50M14 50L40 24", W, 5),
    'snap_face': f'<path d="M6 46L26 30H58L38 46Z" fill="{B}"/>' + arrow("M32 6V30", O, 6),
    'snap_midpoint': f'<path d="M8 50L56 14" stroke="{W}" stroke-width="5"/><path d="M32 22L42 32L32 42L22 32Z" fill="{O}"/>',
    'sharpcurve': f'<path d="M6 54L32 10L58 54" stroke="{B}" stroke-width="6"/>',
    'curve_bezcurve': f'<path d="M8 50C8 18 56 46 56 14" stroke="{B}" stroke-width="6"/><circle cx="8" cy="50" r="5" fill="{O}"/><circle cx="56" cy="14" r="5" fill="{O}"/>',
    'curve_path': f'<path d="M8 50C24 50 20 14 36 14S56 32 56 32" stroke="{B}" stroke-width="6"/>',
    'curve_data': curve(),
    'force_vortex': f'<path d="M32 32m-4 0a4 4 0 1 1 8 0a10 10 0 1 1 -20 0a16 16 0 1 1 32 0a22 22 0 1 1 -44 0" stroke="{B}" stroke-width="5"/>',
    'force_turbulence': f'<path d="M6 20C18 8 26 32 38 20S56 14 58 20M6 36C18 24 26 48 38 36S56 30 58 36M6 52C18 40 26 64 38 52" stroke="{B}" stroke-width="5"/>',
    'force_harmonic': f'<path d="M32 4V14M32 50V60" stroke="{W}" stroke-width="5"/><path d="M32 14L46 20L18 26L46 32L18 38L46 44L32 50" stroke="{O}" stroke-width="5"/>',
    'force_wind': f'<path d="M6 20H40A8 8 0 1 0 32 12M6 34H50A8 8 0 1 1 42 42M6 48H30" stroke="{B}" stroke-width="5"/>',
    'force_drag': f'<path d="M6 32H42" stroke="{W}" stroke-width="6"/><path d="M42 14V50M52 20V44" stroke="{O}" stroke-width="6"/>',
    'physics': f'<circle cx="32" cy="22" r="14" fill="{B}"/><path d="M10 56H54" stroke="{W}" stroke-width="5"/><path d="M32 40V50" stroke="{O}" stroke-width="5"/>',
    'mod_explode': f'<rect x="24" y="24" width="16" height="16" rx="3" fill="{O}"/><rect x="6" y="6" width="12" height="12" rx="3" fill="{W}"/><rect x="46" y="6" width="12" height="12" rx="3" fill="{W}"/><rect x="6" y="46" width="12" height="12" rx="3" fill="{W}"/><rect x="46" y="46" width="12" height="12" rx="3" fill="{W}"/>',
    'mod_multires': f'<rect x="8" y="8" width="48" height="48" rx="4" stroke="{W}" stroke-width="4"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{B}" stroke-width="3"/>',
    'mod_particles': f'<circle cx="16" cy="44" r="5" fill="{W}"/><circle cx="30" cy="26" r="5" fill="{O}"/><circle cx="46" cy="40" r="5" fill="{W}"/><circle cx="50" cy="14" r="5" fill="{O}"/><circle cx="20" cy="14" r="4" fill="{G}"/>',
    'mod_data_transfer': f'<circle cx="14" cy="32" r="10" fill="{B}"/><circle cx="50" cy="32" r="10" stroke="{W}" stroke-width="5"/>' + arrow("M24 32H38M32 26L38 32L32 38", O, 5),
    'mod_build': f'<rect x="6" y="40" width="16" height="16" fill="{W}"/><rect x="24" y="40" width="16" height="16" fill="{W}"/><rect x="42" y="40" width="16" height="16" fill="{W}"/><rect x="6" y="22" width="16" height="16" fill="{W}"/><rect x="24" y="22" width="16" height="16" fill="{O}"/>',
    'mod_solidify': f'<path d="M6 30L26 16H58L38 30Z" fill="{W}"/><path d="M6 30V44L38 44L58 30V16" stroke="{O}" stroke-width="5"/><path d="M38 30V44" stroke="{O}" stroke-width="5"/>',
    'mod_smooth': f'<path d="M4 44C16 20 48 20 60 44" stroke="{B}" stroke-width="7"/>',
    'mod_decim': f'<path d="M8 52L32 8L56 52Z" stroke="{W}" stroke-width="5"/><path d="M20 30H44" stroke="{O}" stroke-width="5"/>',
    'mod_wave': f'<path d="M4 32C14 12 22 12 32 32S50 52 60 32" stroke="{B}" stroke-width="6"/>',
    'mod_vertex_weight': f'<rect x="6" y="20" width="52" height="24" rx="4" fill="{B}"/><rect x="32" y="20" width="26" height="24" rx="4" fill="{R}"/>',
    'mod_screw': f'<path d="M20 10L44 18L20 26L44 34L20 42L44 50" stroke="{O}" stroke-width="5"/>',
    'mod_remesh': f'<rect x="8" y="8" width="48" height="48" rx="4" stroke="{W}" stroke-width="4"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{O}" stroke-width="3"/>',
    'mod_noise': f'<path d="M4 40L12 24L20 44L28 16L36 40L44 28L52 46L60 30" stroke="{B}" stroke-width="5"/>',
    'mod_dash': f'<path d="M6 32H16M24 32H40M48 32H58" stroke="{W}" stroke-width="7"/>',
    'mod_array': f'<rect x="4" y="22" width="16" height="20" rx="3" fill="{W}"/><rect x="24" y="22" width="16" height="20" rx="3" fill="{B}"/><rect x="44" y="22" width="16" height="20" rx="3" fill="{B}" opacity="0.6"/>',
    'shaderfx': f'<path d="M32 6L38 26L58 32L38 38L32 58L26 38L6 32L26 26Z" fill="{P}"/>',
    'overlay': f'<rect x="6" y="18" width="34" height="34" rx="5" fill="{G}"/><rect x="24" y="8" width="34" height="34" rx="5" stroke="{W}" stroke-width="5"/>',
    'shading_rendered': f'<circle cx="32" cy="32" r="24" fill="{W}"/><path d="M32 8A24 24 0 0 1 32 56Z" fill="{G}"/>',
    'sculptmode_hlt': f'<circle cx="26" cy="38" r="20" fill="{O}"/><path d="M38 26L56 8" stroke="{W}" stroke-width="8"/>',
    'editmode_hlt': mesh(W, O),
    'brush_data': f'<path d="M44 8L56 20L30 46L18 34Z" fill="{W}"/><path d="M18 36C8 38 12 52 6 56C18 58 28 54 28 46Z" fill="{R}"/>',
    'shapekey_data': f'<path d="M8 52C8 30 20 12 32 12S56 30 56 52" stroke="{W}" stroke-width="5"/><path d="M8 52H56" stroke="{O}" stroke-width="5"/>',
    'driver_transform': f'<circle cx="16" cy="48" r="9" fill="{P}"/><path d="M22 42L46 18M36 16H48V28" stroke="{W}" stroke-width="5"/>',
    'con_kinematic': f'<path d="M10 54L24 24L50 14" stroke="{W}" stroke-width="7"/><circle cx="24" cy="24" r="6" fill="{O}"/><circle cx="50" cy="14" r="6" fill="{B}"/>',
    'light': f'<circle cx="32" cy="26" r="16" fill="{Y}"/><path d="M24 46H40M26 54H38" stroke="{W}" stroke-width="5"/>',
    'world': f'<circle cx="32" cy="32" r="24" stroke="{B}" stroke-width="5"/><path d="M8 32H56M32 8C20 20 20 44 32 56C44 44 44 20 32 8" stroke="{B}" stroke-width="4"/>',
    'preset': f'<path d="M14 8H50V56L32 44L14 56Z" fill="{O}"/>',
    'auto': f'<path d="M36 4L14 36H30L26 60L50 26H34Z" fill="{Y}"/>',
    'normals_face': f'<path d="M6 46L26 32H58L38 46Z" fill="{G}"/>' + arrow("M32 40V8M24 16L32 8L40 16", B, 5),
    'normals_vertex_face': f'<path d="M6 46L26 32H58L38 46Z" fill="{G}"/>' + arrow("M26 32V8M18 16L26 8L34 16", B, 5),
    'sort_desc': arrow("M14 8V54M6 46L14 54L22 46", W, 5) + f'<path d="M30 14H58M30 28H50M30 42H42" stroke="{W}" stroke-width="5"/>',
    'sortalpha': f'<path d="M8 50L18 14L28 50M11 38H25" stroke="{W}" stroke-width="5"/>' + arrow("M46 10V54M38 46L46 54L54 46", O, 5),
    'sortsize': f'<rect x="6" y="40" width="12" height="16" fill="{W}"/><rect x="26" y="26" width="12" height="30" fill="{W}"/><rect x="46" y="10" width="12" height="46" fill="{O}"/>',
    'select_extend': f'<rect x="6" y="14" width="30" height="30" rx="4" fill="{B}"/><rect x="28" y="20" width="30" height="30" rx="4" fill="{B}" opacity="0.6"/>',
    'select_subtract': f'<rect x="6" y="14" width="30" height="30" rx="4" fill="{B}"/><rect x="28" y="20" width="30" height="30" rx="4" stroke="{G}" stroke-width="5"/>',
    'select_intersect': f'<rect x="6" y="14" width="30" height="30" rx="4" stroke="{G}" stroke-width="5"/><rect x="28" y="20" width="30" height="30" rx="4" stroke="{G}" stroke-width="5"/><rect x="28" y="20" width="8" height="24" fill="{B}"/>',
    'filter': f'<path d="M6 10H58L38 34V54L26 48V34Z" fill="{W}"/>',
    'con_trackto': f'<circle cx="46" cy="18" r="10" stroke="{O}" stroke-width="5"/><circle cx="46" cy="18" r="3" fill="{O}"/>' + arrow("M10 54L38 26", W, 6),
    'pause': f'<path d="M22 12V52M42 12V52" stroke="{W}" stroke-width="10"/>',
    'con_floor': f'<path d="M4 52H60" stroke="{O}" stroke-width="6"/><circle cx="32" cy="30" r="14" fill="{W}"/>',
    'gp_select_strokes': f'<path d="M8 46C20 14 36 54 56 18" stroke="{N}" stroke-width="6"/>',
    'hand': f'<path d="M18 34V18A4 4 0 0 1 26 18V30V12A4 4 0 0 1 34 12V30V16A4 4 0 0 1 42 16V32V24A4 4 0 0 1 50 24V40C50 52 42 58 32 58C24 58 18 52 14 44L10 36A4 4 0 0 1 18 34Z" fill="{W}"/>',
    'curves': f'<path d="M12 58C12 40 20 30 20 8M26 58C26 40 34 30 34 8M40 58C40 40 48 30 48 8" stroke="{N}" stroke-width="5"/>',
    'outliner_ob_curve': curve(),
    'driver_distance': f'<circle cx="12" cy="32" r="7" fill="{P}"/><circle cx="52" cy="32" r="7" fill="{P}"/><path d="M20 32H44" stroke="{W}" stroke-width="5" stroke-dasharray="6 5"/>',
    'group_vertex': f'<path d="M10 50L22 14L54 22L44 54Z" stroke="{G}" stroke-width="4"/><circle cx="10" cy="50" r="6" fill="{R}"/><circle cx="22" cy="14" r="6" fill="{R}"/><circle cx="54" cy="22" r="6" fill="{B}"/><circle cx="44" cy="54" r="6" fill="{B}"/>',
    'image_plane': f'<path d="M6 46L20 18H58L44 46Z" fill="{W}"/><path d="M14 42L26 30L34 38L42 32L48 42" stroke="{B}" stroke-width="4"/>',
    'image': f'<rect x="6" y="10" width="52" height="44" rx="5" stroke="{W}" stroke-width="5"/><path d="M8 46L22 32L34 44L44 36L56 46" stroke="{B}" stroke-width="5"/>',
    'ipo_constant': f'<path d="M6 44H30V20H58" stroke="{B}" stroke-width="6"/>',
    'linenumbers_on': f'<path d="M10 12V24M8 34H16L8 46H16" stroke="{O}" stroke-width="4"/><path d="M26 18H56M26 40H56" stroke="{W}" stroke-width="5"/>',
    'mesh_cube': f'<path d="M10 20L32 8L54 20V44L32 56L10 44Z M10 20L32 32L54 20M32 32V56" stroke="{W}" stroke-width="5"/>',
    'mesh_grid': f'<rect x="8" y="8" width="48" height="48" rx="3" stroke="{W}" stroke-width="4"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{W}" stroke-width="3"/>',
    'grid': f'<rect x="8" y="8" width="48" height="48" rx="3" stroke="{W}" stroke-width="4"/><path d="M8 24H56M8 40H56M24 8V56M40 8V56" stroke="{W}" stroke-width="3"/>',
    'mesh_icosphere': f'<circle cx="32" cy="32" r="24" stroke="{W}" stroke-width="5"/><path d="M32 8L14 44H50ZM14 44L32 56L50 44" stroke="{W}" stroke-width="4"/>',
    'mesh_uvsphere': f'<circle cx="32" cy="32" r="24" stroke="{W}" stroke-width="5"/><ellipse cx="32" cy="32" rx="24" ry="9" stroke="{W}" stroke-width="4"/><ellipse cx="32" cy="32" rx="9" ry="24" stroke="{W}" stroke-width="4"/>',
    'sphere': f'<circle cx="32" cy="32" r="24" fill="{W}"/><circle cx="24" cy="24" r="7" fill="{B}"/>',
    'cone': f'<path d="M32 6L12 52H52Z" stroke="{W}" stroke-width="5"/>',
    'mod_boolean': f'<circle cx="24" cy="32" r="16" fill="{W}"/><circle cx="40" cy="32" r="16" fill="{O}" opacity="0.85"/>',
    'normals_vertex': f'<path d="M6 46L26 32H58L38 46Z" fill="{G}"/><circle cx="26" cy="32" r="5" fill="{O}"/>' + arrow("M26 32V8M18 16L26 8L34 16", B, 5),
    'outliner_ob_force_field': f'<circle cx="32" cy="32" r="6" fill="{O}"/><circle cx="32" cy="32" r="16" stroke="{B}" stroke-width="4"/><circle cx="32" cy="32" r="26" stroke="{B}" stroke-width="3" stroke-dasharray="6 5"/>',
    'outliner_ob_pointcloud': f'<circle cx="16" cy="20" r="6" fill="{N}"/><circle cx="36" cy="14" r="6" fill="{N}"/><circle cx="50" cy="30" r="6" fill="{N}"/><circle cx="26" cy="36" r="6" fill="{N}"/><circle cx="42" cy="50" r="6" fill="{N}"/><circle cx="14" cy="50" r="6" fill="{N}"/>',
    'particle_point': f'<circle cx="32" cy="32" r="10" fill="{O}"/>',
    'pivot_median': f'<circle cx="14" cy="16" r="6" fill="{W}"/><circle cx="50" cy="20" r="6" fill="{W}"/><circle cx="30" cy="50" r="6" fill="{W}"/><circle cx="31" cy="28" r="6" fill="{O}"/>',
    'snap_on': f'<path d="M14 8V32A18 18 0 0 0 50 32V8" stroke="{R}" stroke-width="9"/><path d="M14 8V18M50 8V18" stroke="{W}" stroke-width="9"/>',
    'solo_off': f'<path d="M32 6L39 23L57 24L43 36L48 54L32 44L16 54L21 36L7 24L25 23Z" stroke="{G}" stroke-width="4"/>',
    'sorttime': clock(W, B),
    'speaker': f'<path d="M8 24H20L34 10V54L20 40H8Z" fill="{W}"/><path d="M42 22C48 28 48 36 42 42M48 14C58 24 58 40 48 50" stroke="{B}" stroke-width="5"/>',
    'tool_settings': gear(),
    'properties': gear(),
    'scene_data': f'<path d="M6 48L22 24L34 40L44 28L58 48Z" fill="{W}"/><circle cx="46" cy="14" r="6" fill="{Y}"/>',
    'scene': f'<path d="M6 48L22 24L34 40L44 28L58 48Z" fill="{W}"/><circle cx="46" cy="14" r="6" fill="{Y}"/>',
    'tpaint_hlt': f'<path d="M44 8L56 20L30 46L18 34Z" fill="{W}"/><path d="M18 36C8 38 12 52 6 56C18 58 28 54 28 46Z" fill="{O}"/>',
    'url': f'<circle cx="32" cy="32" r="24" stroke="{B}" stroke-width="5"/><path d="M8 32H56M32 8C20 20 20 44 32 56C44 44 44 20 32 8" stroke="{B}" stroke-width="4"/>',
    'xray': f'<rect x="6" y="14" width="32" height="32" rx="4" fill="{W}" opacity="0.5"/><rect x="26" y="20" width="32" height="32" rx="4" stroke="{W}" stroke-width="5"/>',
    'cursor': f'<circle cx="32" cy="32" r="16" stroke="{R}" stroke-width="5" stroke-dasharray="8 5"/><path d="M32 4V20M32 44V60M4 32H20M44 32H60" stroke="{W}" stroke-width="4"/>',
    'text': f'<path d="M10 12H54M32 12V56" stroke="{W}" stroke-width="8"/>',
    'output': f'<rect x="6" y="18" width="40" height="32" rx="5" fill="{W}"/><path d="M46 28L58 20V48L46 40Z" fill="{W}"/>',
    'copy_id': f'<rect x="20" y="20" width="36" height="36" rx="5" fill="{B}"/><rect x="8" y="8" width="36" height="36" rx="5" stroke="{W}" stroke-width="5"/>',
    'window': f'<rect x="6" y="10" width="52" height="44" rx="5" stroke="{W}" stroke-width="5"/><path d="M6 22H58" stroke="{W}" stroke-width="5"/>',
    'project': arrow("M6 32H40M28 20L40 32L28 44", O, 6) + f'<path d="M50 10V54" stroke="{W}" stroke-width="6"/>',
    'user': f'<circle cx="32" cy="20" r="11" fill="{W}"/><path d="M10 58C10 40 54 40 54 58Z" fill="{W}"/>',
    'mouse_lmb': f'<rect x="16" y="6" width="32" height="52" rx="16" stroke="{W}" stroke-width="5"/><path d="M16 22A16 16 0 0 1 32 6V26H16Z" fill="{O}"/>',
}
_BONE = bone(18, 46, 46, 18, W, 8)
for _n in ('bone_data', 'armature_data', 'outliner_data_armature', 'group_bone'):
    INNER[_n] = _BONE
for _n, _b in INNER.items():
    ICONS['b_' + _n] = _b

here = os.path.dirname(os.path.abspath(__file__))
for name, body in ICONS.items():
    with open(os.path.join(here, name + ".svg"), "w", encoding="utf-8") as fh:
        fh.write(HEAD + body + "</svg>\n")
print(len(ICONS), "icons")
