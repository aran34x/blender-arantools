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

here = os.path.dirname(os.path.abspath(__file__))
for name, body in ICONS.items():
    with open(os.path.join(here, name + ".svg"), "w", encoding="utf-8") as fh:
        fh.write(HEAD + body + "</svg>\n")
print(len(ICONS), "icons")
