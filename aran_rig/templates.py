"""Aran Rig: starting templates for New Rig.

A template is a list of parts (in parent-first order) and, optionally, where
their guides go, in units of the character's height (left side; the right
side is mirrored). Guides not listed keep the part's own default layout.
"""

TEMPLATES = {
    'HUMAN': dict(
        label="Human",
        description="Spine, neck, head, two arms with fingers, two legs",
        parts=[
            dict(key='spine', type='spine', parent='root', count=3),
            dict(key='head', type='neck_head', parent='spine', slot='LAST', count=1),
            dict(key='arm', type='arm', parent='spine', slot='LAST', fingers=5),
            dict(key='leg', type='leg', parent='spine', slot='root_ref'),
        ],
        guides={},
    ),
    'BIRD': dict(
        label="Bird",
        description="Horizontal body, long neck, two wings, two legs, tail. A rough start: "
                    "move the guides onto the mesh",
        parts=[
            dict(key='spine', type='spine', parent='root', count=2),
            dict(key='head', type='neck_head', parent='spine', slot='LAST', count=3),
            dict(key='arm', type='arm', parent='spine', slot='LAST', fingers=0, name="Wing", feathers_arm=4,
                 feathers_forearm=6, feathers_hand=6),
            dict(key='leg', type='leg', parent='spine', slot='root_ref'),
            dict(key='tail', type='tail', parent='spine', slot='root_ref', count=3),
        ],
        guides={
            'root_ref': ((0, .10, .42), (0, .02, .46)),
            'spine_01_ref': ((0, .02, .46), (0, -.07, .50)),
            'spine_02_ref': ((0, -.07, .50), (0, -.16, .55)),
            'neck_ref': ((0, -.16, .55), (0, -.19, .64)),
            'neck_02_ref': ((0, -.19, .64), (0, -.215, .73)),
            'neck_03_ref': ((0, -.215, .73), (0, -.24, .82)),
            'head_ref': ((0, -.24, .82), (0, -.36, .86)),
            'shoulder_ref_l': ((.03, -.12, .56), (.08, -.12, .56)),
            'arm_ref_l': ((.08, -.12, .56), (.25, -.09, .56)),
            'forearm_ref_l': ((.25, -.09, .56), (.45, -.12, .56)),
            'hand_ref_l': ((.45, -.12, .56), (.62, -.11, .56)),
            'thigh_ref_l': ((.07, .02, .42), (.07, -.03, .25)),
            'leg_ref_l': ((.07, -.03, .25), (.07, .03, .06)),
            'foot_ref_l': ((.07, .03, .06), (.07, -.06, .0)),
            'toes_ref_l': ((.07, -.06, .0), (.07, -.14, .0)),
            'tail_00_ref': ((0, .10, .42), (0, .20, .415)),
            'tail_01_ref': ((0, .20, .415), (0, .30, .41)),
            'tail_02_ref': ((0, .30, .41), (0, .40, .40)),
        },
    ),
    'EMPTY': dict(
        label="Empty",
        description="Only the root controls. Add parts one by one",
        parts=[],
        guides={},
    ),
}

TEMPLATE_ITEMS = [(k, v['label'], v['description']) for k, v in TEMPLATES.items()]
