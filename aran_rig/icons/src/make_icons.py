"""Writes the Aran Rig icon SVGs (64 x 64) into this folder. Dev tool: the
add-on only loads the PNGs one folder up. Render them with render_icons.js.

Style: thick round strokes that survive being drawn at 16-20 px; grey for the
figure, one accent colour for what the icon is about.
"""
import os

G = "#9a9a9a"      # quiet grey
W = "#ececec"      # light
O = "#ff9a3c"      # orange  (edit / guides)
B = "#4da3ff"      # blue    (controls)
N = "#5fd38d"      # green
R = "#ff5c6c"      # red
Y = "#ffd24a"      # yellow
P = "#b58cff"      # purple

HEAD = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" fill="none" stroke-linecap="round" stroke-linejoin="round">'


def fig(spine=G, head=G, arms=G, legs=G, w=6):
    return (f'<path d="M32 22V40" stroke="{spine}" stroke-width="{w}"/>'
            f'<path d="M32 24L14 34M32 24L50 34" stroke="{arms}" stroke-width="{w}"/>'
            f'<path d="M32 40L22 59M32 40L42 59" stroke="{legs}" stroke-width="{w}"/>'
            f'<circle cx="32" cy="10" r="7" fill="{head}"/>')


def bone(x1, y1, x2, y2, c, w=7):
    return (f'<path d="M{x1} {y1}L{x2} {y2}" stroke="{c}" stroke-width="{w}"/>'
            f'<circle cx="{x1}" cy="{y1}" r="{w * 0.85:.1f}" fill="{c}"/>'
            f'<circle cx="{x2}" cy="{y2}" r="{w * 0.6:.1f}" fill="{c}"/>')


ICONS = {
    # logo: a bone inside a control ring
    'aranrig': f'<circle cx="32" cy="32" r="25" stroke="{B}" stroke-width="6"/>' + bone(20, 44, 44, 20, O, 8),

    # stages
    'stage_edit': bone(12, 50, 36, 26, O, 7)
        + f'<path d="M40 22L52 10" stroke="{W}" stroke-width="8"/><path d="M34 30L37 21L43 27Z" fill="{W}" stroke="{W}" stroke-width="3"/>',
    'stage_skin': f'<path d="M32 6C46 6 54 18 54 32S46 58 32 58 10 46 10 32 18 6 32 6Z" stroke="{W}" stroke-width="5"/>'
        f'<path d="M32 6C46 6 54 18 54 32S46 58 32 58Z" fill="{R}"/><path d="M32 6C18 6 10 18 10 32S18 58 32 58Z" fill="{B}"/>'
        f'<path d="M32 6V58" stroke="{Y}" stroke-width="7"/>',
    'stage_look': f'<path d="M32 8C16 8 6 19 6 32c0 12 9 24 22 24 5 0 6-4 4-7-3-5 0-9 6-9h8c7 0 12-5 12-12C58 16 46 8 32 8Z" fill="{W}"/>'
        f'<circle cx="20" cy="28" r="5.5" fill="{R}"/><circle cx="31" cy="19" r="5.5" fill="{Y}"/><circle cx="44" cy="22" r="5.5" fill="{B}"/><circle cx="19" cy="41" r="5.5" fill="{N}"/>',
    'stage_animate': f'<path d="M18 10L52 32L18 54Z" fill="{N}" stroke="{N}" stroke-width="6"/>',
    'stage_export': f'<path d="M14 30V52H50V30" stroke="{W}" stroke-width="7"/><path d="M32 40V8M20 20L32 8L44 20" stroke="{O}" stroke-width="7"/>',

    # body parts
    'root': f'<ellipse cx="32" cy="38" rx="24" ry="11" stroke="{B}" stroke-width="6"/>'
        f'<path d="M32 30V6M24 14L32 6L40 14" stroke="{O}" stroke-width="6"/><circle cx="32" cy="38" r="5" fill="{O}"/>',
    'spine': fig(spine=O) + f'<circle cx="32" cy="23" r="4.5" fill="{O}"/><circle cx="32" cy="31" r="4.5" fill="{O}"/><circle cx="32" cy="39" r="4.5" fill="{O}"/>',
    'head': fig(head=O) + f'<path d="M32 17V23" stroke="{O}" stroke-width="6"/>',
    'arm': fig(arms=O) + f'<circle cx="14" cy="34" r="5" fill="{O}"/><circle cx="50" cy="34" r="5" fill="{O}"/>',
    'leg': fig(legs=O) + f'<circle cx="22" cy="59" r="4.5" fill="{O}"/><circle cx="42" cy="59" r="4.5" fill="{O}"/>',
    'tail': f'<circle cx="46" cy="20" r="11" fill="{G}"/>'
        f'<path d="M40 30C34 44 26 50 10 50" stroke="{O}" stroke-width="7"/>'
        f'<circle cx="38" cy="33" r="5" fill="{O}"/><circle cx="27" cy="46" r="5" fill="{O}"/><circle cx="10" cy="50" r="5" fill="{O}"/>',

    # custom parts
    'bone': bone(14, 50, 50, 14, O, 9),
    'fk_chain': f'<path d="M10 52L26 34L42 28L56 10" stroke="{O}" stroke-width="7"/>'
        f'<circle cx="10" cy="52" r="7" fill="{O}"/><circle cx="26" cy="34" r="8" fill="#2b2b2b" stroke="{B}" stroke-width="5"/>'
        f'<circle cx="42" cy="28" r="8" fill="#2b2b2b" stroke="{B}" stroke-width="5"/><circle cx="56" cy="10" r="5" fill="{O}"/>',
    'ik_chain': f'<path d="M10 54L30 20L48 40" stroke="{O}" stroke-width="7"/><circle cx="10" cy="54" r="6.5" fill="{O}"/><circle cx="30" cy="20" r="6" fill="{O}"/>'
        f'<rect x="40" y="32" width="18" height="18" rx="3" fill="{B}"/><path d="M30 14L36 6L24 6Z" fill="{Y}" stroke="{Y}" stroke-width="4"/>',
    'handle': f'<circle cx="32" cy="32" r="22" stroke="{B}" stroke-width="6"/><ellipse cx="32" cy="32" rx="22" ry="8" stroke="{B}" stroke-width="5"/>'
        f'<circle cx="32" cy="32" r="6" fill="{Y}"/>',
    'socket': f'<circle cx="32" cy="32" r="23" stroke="{N}" stroke-width="6"/><circle cx="23" cy="32" r="5.5" fill="{W}"/><circle cx="41" cy="32" r="5.5" fill="{W}"/>'
        f'<path d="M32 9V17M32 47V55" stroke="{N}" stroke-width="6"/>',

    # actions
    'mirror': f'<path d="M32 6V58" stroke="{W}" stroke-width="5" stroke-dasharray="2 9"/><path d="M24 14V50L6 50Z" fill="{O}" stroke="{O}" stroke-width="4"/>'
        f'<path d="M40 14V50L58 50Z" stroke="{B}" stroke-width="5"/>',
    'rebuild': f'<path d="M52 32A20 20 0 1 1 44 16" stroke="{N}" stroke-width="7"/><path d="M36 6L46 16L36 24" stroke="{N}" stroke-width="7"/>'
        + bone(26, 38, 38, 26, W, 5),
    'pick': f'<path d="M12 52L16 40L36 20L44 28L24 48Z" fill="{W}" stroke="{W}" stroke-width="4"/><path d="M34 14L50 30" stroke="{B}" stroke-width="8"/>'
        f'<path d="M42 22L52 12" stroke="{B}" stroke-width="12"/>',
    'snap_ik': f'<rect x="4" y="12" width="56" height="40" rx="9" fill="{B}"/>'
        f'<text x="32" y="43" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-weight="bold" font-size="30" fill="#14253a" stroke="none">IK</text>',
    'snap_fk': f'<rect x="4" y="12" width="56" height="40" rx="9" fill="{N}"/>'
        f'<text x="32" y="43" text-anchor="middle" font-family="DejaVu Sans, Arial, sans-serif" font-weight="bold" font-size="30" fill="#12301f" stroke="none">FK</text>',
    'group': f'<circle cx="22" cy="24" r="13" fill="{R}"/><circle cx="42" cy="24" r="13" fill="{B}" fill-opacity="0.9"/><circle cx="32" cy="42" r="13" fill="{Y}" fill-opacity="0.9"/>',
    'shape': f'<circle cx="24" cy="24" r="16" stroke="{B}" stroke-width="6"/><rect x="30" y="30" width="26" height="26" rx="3" stroke="{Y}" stroke-width="6"/>',
    'bind': f'<path d="M10 14H54V50H10Z M10 32H54 M32 14V50" stroke="{G}" stroke-width="4"/>' + bone(16, 48, 48, 16, O, 7),
    'guides': f'<path d="M14 52L50 12" stroke="{O}" stroke-width="6" stroke-dasharray="1 11"/><circle cx="14" cy="52" r="8" fill="{O}"/><circle cx="50" cy="12" r="8" fill="{O}"/><circle cx="32" cy="32" r="8" fill="{O}"/>',
    'warn': f'<path d="M32 8L58 54H6Z" fill="{Y}" stroke="{Y}" stroke-width="5"/><path d="M32 24V38" stroke="#3a2c00" stroke-width="6"/><circle cx="32" cy="46" r="3.5" fill="#3a2c00"/>',
}

here = os.path.dirname(os.path.abspath(__file__))
for name, body in ICONS.items():
    with open(os.path.join(here, name + ".svg"), "w", encoding="utf-8") as fh:
        fh.write(HEAD + body + "</svg>\n")
print(len(ICONS), "icons")
