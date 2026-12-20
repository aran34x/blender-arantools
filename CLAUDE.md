# Tree Tools — Architecture Notes

This document describes the tree-authoring pipeline in `arantools`. It's
the reference for anyone (human or AI) extending or debugging the tree
tools. The non-tree tools in the addon are unrelated to this doc.

## Pipeline overview

```
   author skeleton            sweep tubes              bake identification
   (vertex+edge mesh)         (geonode modifier)       UVs / vertex color
   ┌──────────────┐   Setup   ┌──────────────────┐    ┌──────────────────┐
   │ Branch       │  Skeleton │ Branch Tubes     │    │ Branch UV        │  →  wood
   │ Skeleton     │  ───────→ │ Geonode          │ →  │ Geonode          │     mesh
   └──────────────┘           └──────────────────┘    └──────────────────┘
                                                           │
                                  ┌───── (leaves geonode samples nearest
                                  │       trunk tip on the wood mesh)
                                  ↓
                              ┌──────────────────┐
                              │ Leaves UV        │  →  leaves mesh
                              │ Geonode          │
                              └──────────────────┘
```

The artist authors a "stick figure" of branches as a vertex+edge mesh
(no faces). The Branch Skeleton tool walks that mesh from a designated
root vertex and stamps per-branch attributes. The Tubes geonode sweeps
a circular profile along each branch chain to make the actual wood
geometry. The Branch UV geonode bakes the identification UVs and vertex
color encoding that the SpeedTree-style Unreal master material reads.
Leaves are a separate mesh (their own generator) and get their own UV
geonode that samples the nearest trunk tip for pivot data.

## Tree object (the one-click front end)

Three objects make a tree:

| Part | What | Link |
|---|---|---|
| Skeleton | Artist's vertex+edge stick figure. `obj["arantools_tree"] = True`, root vertex, baked attributes. | — |
| Wood | `<Skeleton>_Wood`, real mesh written by `tree_wood_gen` (welded junctions + full encoding). Parented to the skeleton. | `skeleton.arantools_tree_wood` ↔ `wood["arantools_wood_of"]` |
| Leaf volume | The artist's blob mesh (e.g. `Cube` + "⛰ Subdivide" geonode) showing WHERE leaves go — never the final leaves. Once picked it shows as a wireframe (render-hidden; the eye button hides it) so it can be edited with the cards updating live. | `skeleton.arantools_tree_leaf_volume`; `volume["arantools_volume_of"]` |
| Leaves | `<Skeleton>_Leaves`, leaf cards generated in the volume's shape by `tree_leaves_gen` (or, with no volume, the artist's own card mesh). `Tree Leaves UV` LAST in its stack, `Trunk` = the Wood. | `skeleton.arantools_tree_leaves`; generated: `leaves["arantools_leaves_of"]` |

The N-panel shows one **Tree** section (`tree_object.draw_tree_panel`).
Once a tree exists it is **tabbed**: Skeleton (root, Trunk Radius, Branch
Start, taper curves, Advanced) | Wood (thickness, sides, smoothness,
weld / flare, bark UV scale) | Leaves (volume + card settings) | LODs
(levels, Generate, Validate). Only the current tab's settings are drawn.
The tab is `props.tree_tab`; `arantools.tree_select_part` sets it and
selects that part, and the watcher switches it when the artist selects a
part in the viewport (`part_kind`).
`tree_of(obj)` resolves skeleton / wood / leaves to the skeleton, so the
panel works whichever part is active. **Make Tree** (skeleton): stored
root or the vertex nearest the object origin (`mesh["arantools_root_auto"]`),
`bake_skeleton`, create/update the Wood, hook leaves, and remove the old
Tubes / UV / Blend geonode modifiers from the skeleton (old setups).

**Live updates**: persistent timer `tree_object._watch` (0.25 s, reference
in `bpy.app.driver_namespace["arantools_tree_watch"]`) watches the active
tree in Object Mode. It hashes skeleton coords/edges, root, taper-curve
points and every Shape / Junction setting; on change it re-bakes and
regenerates the Wood. First sight after load only records the hash.

**Validate Tree** runs the full wood validator on the Wood and
leaves-specific checks (`_validate_leaves`: UVMap1-3 present, UVMap2.V =
tree max Z in leaves space, UVMap3 = (0,1), color (0.001, 0.001, B, 1)).
Leaves sample the wood with Object Info RELATIVE, so keep the leaves
object's origin at the tree's origin.

## Wood generator (tree_wood_gen.py)

Replaces the Tubes + Branch UV geonodes for wood (they're still registered
for old files). Per branch, parent first:
- Path = branch's skeleton verts; a child starts at its parent junction.
  Catmull-Rom `Smoothness` rings between verts (first child segment kept
  straight).
- **Weld (SpeedTree model)** — trim the path where it leaves the parent
  cylinder; insert `Weld Segments` rings over `Weld Distance` (branch
  radii). Ring 0 is projected onto the parent bark (all-or-nothing);
  every ring in the region is spread along the parent (`Spread Top` /
  `Bottom`, fading out) and pulled to the bark by (1-f)² → concave fillet.
  `Flare` widens it. Normals start as the parent surface normal and blend
  back over the region (`Normal Blend`, SpeedTree's Light Seam
  Reduction). Junctions at the parent's FIRST vertex (roots at the trunk
  base) are not projected — they start inside the capped base.
- **Connect Meshes** (default on): the projection weld above is SKIPPED
  (it fought the union: trimmed + capped bases poked out of the curved
  bark → necks and stray blobs). Each child keeps starting at its
  junction point inside the parent (Flare still widens it), child bases
  are capped, and the whole wood is boolean-unioned with itself (GN Mesh
  Boolean, EXACT + Self Intersection — MANIFOLD can't self-union) via a
  temp object → one connected mesh. Face-corner data (all UVs, color)
  survives. `_finish_connected` then: drops tiny loose boolean slivers
  (< max(12 verts, 1 % of the biggest piece)); moves `branch_id` to FACE
  (the validator reads `branch_base_z_face`); runs **Weld Smoothing** as
  TAUBIN passes (λ 0.5 / μ -0.53, so tubes don't shrink — plain
  Laplacian smoothing pinched every branch base) on the seam verts +
  `Weld Segments` rings, fading with ring distance; those verts take the
  smoothed surface normal, the rest the carried `weld_n`.
- Parallel-transport frames; tip collapses to a point at radius 0, else a
  cap; trunk base capped, child bases open.
- Every branch is its own island (the encoding needs one UVMap2.U per
  branch).

Writes POINT `branch_t, branch_id, branch_depth, branch_base_x/y/z,
radius` (Leaves UV samples these) and CORNER `UVMap` (bark: U around, V =
length / (2π·r_base·UV scale)), `UVMap1`, `UVMap2`, `UVMap3`, `Attribute`
in that creation order. **`PIVOT_Y_OFFSET = 1.0`** matches the UV geonode
code (`UVMap1.V = branch_base_y + 1`). The encoding table below says Y is
passed straight; the code and this constant are the source of truth until
the artist confirms otherwise.

LODs pass overrides through `GenSettings(props, sides=…, subdiv=…,
prune=…)`; `prune` drops branches thinner at their base than that
fraction of the trunk radius, plus their descendants.

## Leaves (tree_leaves_gen.py) — port of the artist's BS_LeafGenerator

Reference: geonode `BS_LeafGenerator` in
`A:/Unreal Projects/Bird_Simulator/3D/Trees/Tree_Template_1/BS_TreeTemplate.blend`
(defaults = its modifier values on `Tree_Leaves`). Picking a Leaf Volume
hides it and rebuilds. Steps in `plan()`:
1. Clump template: UV sphere 32×16 r=1, verts below Z = `Hemisphere`
   deleted.
2. Clumps on the EVALUATED volume (`Density` /m²): aligned to the
   surface normal, scale × random(size min,max), moved along the normal
   random(depth min,max), random euler ±rot. Own seed.
3. Cards on the clump surfaces (`Density` per 10 m², the old /10): 1–3
   crossed 1×1 quads (2nd turned Spread·90° about X, 3rd about Y), scale
   / depth / rotation randomness. Own seed.
4. Custom normals: mix(quad normal, clump sphere normal, Smooth Normals).
5. Twigs (one per clump) from the nearest skeleton point whose radius is
   in [Attach Min, Attach Max]·trunk radius to the clump CENTRE; old
   radius taper curve, bell-shaped wiggle; 4 sides; passed to the wood
   generator as extra branches.
`leaf_debug` writes one step instead of the cards (clump points,
clumps, card points, flat cards, normal ticks). LOD generation refuses
while a debug view is on. Cards carry FACE `card_id` (LOD Remove groups
crossed quads by it) and POINT `Leaf`.

## LODs (tree_lod.py)

Scene `arantools_tree_lod`: `levels` (per level: wood sides, smoothness,
prune; leaves mode REMOVE (default, for cards: delete random loose parts,
enlarge the rest by 1/√keep) or DECIMATE (solid meshes only), keep /
ratio), `axis` X/Y/Z, `spacing` (0 = auto: LOD0 size on the axis × 1.25),
`seed`. **Generate LODs** builds `<Tree>_LOD0…n` in `<Tree>_LODs`: wood
regenerated per level, leaves evaluated with their Leaves UV `Trunk`
temporarily pointed at that LOD's wood (restored after), reduced, then
joined into the wood object (wood active → UV order UVMap, UVMap1-3).
LOD0 = current settings, leaves unreduced.

**Blender 5.x modifier inputs**: geonode modifier inputs are no longer ID
properties (`mod["Socket_N"]` raises). They live at
`mod.properties.inputs.Socket_N.value`. Use `tree_object.get_mod_input` /
`set_mod_input` / `draw_mod_input`.

## Modules (tree-related)

| File | Purpose |
|---|---|
| [tree_object.py](tree_object.py) | Tree panel, Make Tree / Recalculate, live watcher, wood + leaves objects, Validate Tree, Remove. |
| [tree_wood_gen.py](tree_wood_gen.py) | Python wood mesh generator (welded junctions, flare, full encoding). |
| [tree_leaves_gen.py](tree_leaves_gen.py) | Port of BS_LeafGenerator: hemisphere clumps on the leaf volume, crossed cards, smoothed normals, twigs to clump centres, debug views. |
| [tree_lod.py](tree_lod.py) | LOD levels + Generate LODs (staggered on X/Y/Z, wood+leaves joined). |
| [tree_branch.py](tree_branch.py) | Skeleton authoring + attribute stamping (`bake_skeleton`, Object Mode); the tree PropertyGroup (radius, Branch Start, wood settings), taper curves, root vertex. |
| [tree_uv_geonode.py](tree_uv_geonode.py) | Leaves UV geonode (used) and the old wood UV geonode (old files only). |
| [tree_tubes_geonode.py](tree_tubes_geonode.py), [tree_blend_geonode.py](tree_blend_geonode.py) | Old geonode wood pipeline, kept so old files load. Make Tree removes their modifiers. |
| [tree_inspect.py](tree_inspect.py) | The wood UV validator (`_validate_tree_uvs`, used by Validate Tree). Its JSON-dump Tree Inspector panel section was removed. |

## Skeleton attribute spec (what Setup writes)

| Attribute | Type | Domain | Meaning |
|---|---|---|---|
| `branch_id` | INT | EDGE | Unique per branch; each edge belongs to exactly one branch — no junction-vertex ambiguity. |
| `branch_depth` | INT | EDGE | 0 = trunk, 1 = primary, 2 = secondary, etc. |
| `is_branch_entry` | BOOL | EDGE | True on each "bridge" edge — the single edge connecting a child branch's first vertex to its junction in the parent. The Tubes geonode deletes these to disconnect branches. |
| `branch_t` | FLOAT | POINT | 0 at branch base → 1 at branch tip. Drives alpha ramp in the wood color encoding. |
| `radius` | FLOAT | POINT | Per-vertex radius. Inherited at junctions: each child branch starts at the parent's radius at the junction vertex; the category's taper curve scales it along the branch. |
| `tilt` | FLOAT | POINT | Curve tilt. Currently always 0 unless the user manually edits. |
| `is_root` | BOOL | POINT | True on the single designated trunk-base vertex. |
| `branch_base_x` | FLOAT | POINT | X of the branch's lowest-Z vertex (per-branch pivot). Mesh-local. |
| `branch_base_y` | FLOAT | POINT | Y of the branch's lowest-Z vertex. Mesh-local. |
| `branch_base_z` | FLOAT | POINT | Z of the branch's lowest-Z vertex. Mesh-local. |
| `branch_top_z` | FLOAT | POINT | Max-Z of the branch (used by some downstream geonodes). |
| `is_underground` | BOOL | POINT | True if vertex Z is below the root vertex's Z (root-side geometry). |
| `has_parent` | BOOL | POINT | True on every vertex of a non-trunk branch. The Tubes geonode uses it to start child tubes at the junction and to keep the trunk base capped. |
| `parent_junction_x/y/z` | FLOAT | POINT | Position of the parent junction vertex (0 for the trunk). |

Why split categorical attrs onto EDGE and smoothly-varying ones onto POINT:
Each edge unambiguously belongs to ONE branch, so `branch_id` on EDGE has
no junction-vertex ambiguity. Smoothly-varying attrs (`radius`, `branch_t`,
the pivots) need to interpolate or survive Mesh→Curve→Mesh, so they go on
POINT.

## Root vertex (sticky)

The root vertex (trunk base) is stored as a mesh custom property
`mesh["arantools_root_vert"]` — a single integer index. Setup reads only
this; it never looks at the current selection. Designate via "Set Root
From Selection"; clear via the X button. The Select Root button
selects-and-frames the stored vertex from anywhere.

This was a deliberate UX decision after an earlier iteration that read
the selected vertex — that forced the artist to re-select before every
re-bake, which is annoying once the skeleton is large.

## Taper curves (radius shaping)

Three Float Curves live in a hidden ShaderNodeTree called
`AranTools_TreeBranchCurves`, with three Float Curve nodes named
`trunk_taper`, `branch_taper`, `root_taper`. The N-panel exposes them
via `template_curve_mapping` so the artist can edit each curve directly
in the panel. X axis = 0 base → 1 tip; Y axis = radius multiplier
applied on top of the per-branch starting radius.

The node group is created lazily on first Setup run (or via the
"Create Taper Curves" recovery button if the user opened a .blend before
the group existed). It is NOT created during `register()` because
Blender forbids `bpy.data` writes during addon registration.

Branch radius rule:
- Trunk starts at `props.base_radius`.
- Every child branch starts at the parent's radius at the junction
  vertex × `props.branch_start` (Branch Start, default 0.7) (looked up in the already-filled `radius` array — branches are
  processed parent-first via the DFS order from `_build_branches`).
- Along each branch, radius = `start_r * curve(t)` where `curve` is the
  category's Float Curve evaluated at `t = i / (count - 1)`.
- Per-vertex category override: any vertex with `Z < root_z` uses the
  Root curve regardless of which branch it lives in — so a trunk that
  dips underground naturally gets the root profile down there.

## Tubes geonode

Pipeline inside `AranTools_TreeBranchTubes`:

1. Read `is_branch_entry` (EDGE BOOL). Delete those edges. The mesh
   becomes N disconnected per-branch chains.
2. Mesh to Curve → N curves, one per branch. Point attributes survive
   (radius, branch_t, branch_base_z, etc.). Reverse any curve whose
   first point has a higher `branch_t` than its last (base → tip order).
3. **Start at junction** (curves with `has_parent`): Subdivide Curve adds
   one point on the first segment; that new point is moved to where the
   first point was (and given its radius); the first point is moved onto
   `parent_junction_x/y/z`. The child tube grows out of the inside of its
   parent — no gap, no collar. Pivot attributes are unchanged.
4. Stamp `is_start = True` on the first point of CHILD curves only (the
   trunk keeps its base cap so there's no hole where roots meet it).
5. radius × Radius Multiplier ("Thickness") → Set Curve Radius AND, on
   Blender 5.x, Curve to Mesh's `Scale` input. **5.x Curve to Mesh
   ignores the curve radius**; without the Scale link every tube is the
   same thickness and taper / Thickness do nothing.
6. Curve to Mesh with Fill Caps = True and a profile circle.
7. Capture `is_start` as a FLOAT on FACE domain — averages the boolean
   across each face's corners. Base cap N-gons get avg = 1.0.
8. Delete faces where the captured avg > 0.99 → child base caps removed
   (hidden inside the parent), closed tips, closed trunk base.

5.x builder gotchas: Compare only has the active type's A/B sockets
(pick `enabled` inputs, not fixed indices); Capture Attribute uses
`capture_items`; Set Curve Radius' output is `Curve`; Mesh Cone drops
`Fill Segments` when Fill Type is None; Merge by Distance outputs
`Geometry`.

The bridge-edge delete (step 1) is critical — if it doesn't run (e.g.
`is_branch_entry` is missing because Setup wasn't re-run after the
attribute was introduced), branches stay connected at junctions. Mesh
to Curve then splits ambiguously and the resulting tubes have leaked
attributes from the parent branch on their first cross-section.

## Wood UV / color encoding

What the Branch UV geonode writes onto the wood tube mesh (all
`FACE_CORNER` domain):

| Attribute | Value |
|---|---|
| `UVMap2` (Float2) | `(branch_base_z, tree_max_z)` |
| `UVMap3` (Float2) | `(0, 1)` constant placeholder |
| `UVMap1` (Float2) | `(branch_base_x, branch_base_y)` — per-branch pivot X / Y in mesh-local meters. The Unreal pivot MF reconstructs the world pivot as `(UVMap1.R, UVMap1.G - 1, UVMap2.R) * 100`, then `TransformPosition` to absolute world space. (We pass Y straight, not `Y + 1`.) |
| `Attribute` (Color) | See table below |

Wood color is depth-conditional, matching the artist's measured spec:

| Layer | R | G | B | A |
|---|---|---|---|---|
| Trunk (depth 0) | 0.0001 | 0 | 0 | 1 |
| Any branch (depth ≥ 1) | 0.001 | 0 | 0 | `branch_t` (0 at base → 1 at tip) |

Why the tiny non-zero values: the reference asset's wood R isn't exactly
0 either — it's a byte-quantized very-small float. The Unreal
`MF_VertexColorID.R` multiplies by 255 and rounds, so anything < 0.5/255
becomes ID 0. We match the reference's "tiny but distinct" values so
when both meshes go through MF_VertexColorID, trunk and branches map to
different IDs (rounded down to 0 for trunk, ~0.255 → 0 for 0.001 too,
but they're distinguishable in float form for any custom shader paths).

Alpha-at-junctions: each child branch starts at α=0 at its first vertex
(right where it sprouts from the parent) and ramps to α=1 at its tip.
So every "blend point" gets a dark band in the alpha channel.

**Implementation note**: Blender 4.5's `FunctionNodeCombineColor` (RGB
mode) has no Alpha input socket. To author per-element alpha we use
`ShaderNodeMix` in RGBA mode and set the A/B socket `default_value` as
full RGBA tuples — that gives us static colors with explicit alpha
authoring, which we then lerp between via the per-element `branch_t`.

## Leaves UV / color encoding

The Leaves UV geonode runs on the LEAF mesh (a separate object from the
wood). Each leaf vertex samples the **closest tip on a referenced trunk
object** (verts where `branch_t ≥ 0.99` on the post-tubes wood mesh) and
inherits that tip's pivot. So a leaf sways with its parent branch.

Modifier inputs:
- `Trunk` (Object pointer) — point at the wood mesh.
- `Random Blue Seed` (Int) — seed for the per-face random in Color.B.

Outputs (all CORNER):

| Attribute | Value |
|---|---|
| `UVMap2` | `(tip.branch_base_z, tree_max_z)` |
| `UVMap3` | `(0, 1)` |
| `UVMap1` | `(tip.branch_base_x, tip.branch_base_y)` |
| `Attribute` | `(0.001, 0.001, random², 1)` — see B note below |

B channel:
```
Face of Corner.Face Index → Random Value (Float, 0..1) → Math(power=2) → Mix.Factor
                                                                         (Color)
Mix.A = (0.001, 0.001, 0, 1)
Mix.B = (0.001, 0.001, 1, 1)
```
The Random ID is the *face* index (not vertex/corner index), so every
corner of a face shares one B value. The `^2` bias compresses most
leaves toward low B (gentle flutter) with a few outliers near 1.

## Validator

`tree_inspect.py` provides:
1. **Tree Inspector → Inspect & Dump Report** — full JSON dump of the
   targeted meshes (UV layers, color channels, materials, modifiers,
   per-island analysis, per-material analysis). Used to reverse-engineer
   the reference asset.
2. **UV Encoding Validator** — runs on the final evaluated mesh (post
   modifiers) of the selected object. Reports OK / WARN / FAIL per check
   to the info bar and copies a full text report to the clipboard.

Key validator checks:
- Skeleton has `is_branch_entry` flagged (catches "didn't re-run Setup"
  after the attribute was introduced).
- `UVMap2.V` is constant and equals mesh max-Z.
- `UVMap2.U` matches `branch_base_z` per loop.
- `UVMap2.U` is constant within each `branch_id` island. **If this
  fails, the cause is almost always bridge edges not being cut** — the
  validator reports connected-component count vs island count to make
  that immediately visible.
- `UVMap3` is `(0, 1)`.
- `UVMap1` exists with the right number of unique values.
- Color R has only the expected values (≈0.0001 for trunk, ≈0.001 for
  branches). Tolerates byte-quantization slack (1.5/255).
- Color A range matches branch_t ramp expectation.

## Common failure modes & debugging

| Symptom | Likely cause | Fix |
|---|---|---|
| `UVMap2.U varies within branch_id islands` (validator) | Bridge edges not deleted. `is_branch_entry` missing or only partially flagged on the skeleton. | Click Recalculate in the Tree panel on the skeleton object. |
| Wood Color.R / Color.A all zero | Old `AranTools_TreeBranchUV` group cached, hasn't been rebuilt since the encoding changed. | Tree panel → Advanced → Rebuild Tree Node Groups. |
| Leaves modifier shows no effect | `Trunk` object input on the modifier is unset. | Select the tree and pick the leaves mesh in Leaves → Object (or pick the Tree in the leaf panel). |
| Panel suddenly disappears after an edit | A draw function raised during register/draw. Common: writing to `bpy.data` during register (forbidden) or referencing a renamed socket. | Toggle the addon off+on, check System Console for the traceback. The "Create Taper Curves" recovery button handles the curve-group-missing case explicitly. |
| Mojibake (`â€"`, `â€¢`) in code or UI labels | A bulk rename through PowerShell's `Set-Content -Encoding UTF8` cp1252-double-encoded the non-ASCII chars. | Round-trip the file: read as utf-8, encode as cp1252, decode as utf-8, save as utf-8. (See git history for the one-time fix.) |

## Conventions to keep

- **`bpy.data` writes never happen during `register()` or UI draw.**
  Lazy-create on first user action (Setup operator run, recovery button
  click). Blender enforces this and silently nukes the panel if violated.
- **Always pass `encoding='utf-8'` when reading/writing files via
  Python**, and never round-trip through Windows-default encodings. The
  source files contain bullets, em-dashes, and arrows in comments;
  encoding hops will corrupt them.
- **Stable topbar/header registrations**: any `bpy.types.*.append()`
  call needs the function reference to survive script reload, otherwise
  duplicates pile up. Stash the reference in `bpy.app.driver_namespace`
  with a unique key (see `_install_topbar_button` for the pattern).
- **Operators that need a clean skeleton state should `poll()` against
  the stored root vertex**, not the live selection — root is sticky
  and the artist shouldn't have to re-select before every action.
- **When in doubt about a non-trivial change, ask the user before
  rewriting.** The encoding spec has been iterated several times based
  on the artist's inspection of the reference asset; the values aren't
  guessable from first principles.

## Data-only mode + palm hair (tree_data_only.py, tree_palm_hair.py)

For READY-MADE trees (hand-modelled trunk + leaves, e.g. the hero palm).
**Write Tree Data** adds `Tree Data | Trunk` (AranTools_TreeDataTrunk) on the
Trunk and `Tree Data | Leaves` (AranTools_TreeDataLeaves) on the Leaves
collection / selected objects, LAST in each stack. They only STORE
attributes (geometry never changes): same encoding as generated trees
(UVMap1-3 + 'Attribute'); trunk pivot = origin XY + lowest Z (+ Pivot Offset),
branch_t = height up to Tip Height, tree_max_z = Tree Height or trunk top.
Leaves sample the nearest trunk tip (RELATIVE geometry, trunk-space values),
so leaves may have any transform. **Make Export Mesh** joins trunk + leaves in
trunk space, renames each part's artist UV to 'UVMap', drops other artist /
lightmap UVs, canonical order, 'Attribute' active.
**Add Palm Hair** (active = trunk) creates `<Trunk>_Hair` with AranTools_PalmHair:
crown-ring tufts under the crown + scatter tufts on the trunk sides, cards UV'd
onto the 'Palm | Hair Atlas' bundles (V max = root). Rebuild keeps the group
interface (Blender 5.x zeroes new sockets on existing modifiers: reset_inputs).

# Aran Rig (aran_rig/)

The in-house rigging system that replaces Auto-Rig Pro. Its own section in
the N-panel (`ARANRIG`, tool `aran_rig`, drawn by
`aran_rig.ui.draw_panel`). Unrelated to the tree tools above.

```
blueprint on the armature object   guides (bones "*_ref.*")      generated
obj.aranrig: modules, groups   +   placed in Edit            →   controls (c_*), mechanism,
(props.py)                                                       deform bones   (core.rebuild)
```

- **Modules** (`modules.py`): one class per kind of part (root, spine,
  neck_head, arm, leg, tail; custom: bone, fk_chain, ik_chain, handle,
  socket). Each has `guide_specs`, `build_bones` (Edit Mode), `build_pose`
  (Pose Mode), `attach`. Body parts use Auto-Rig Pro's base names with
  Unreal style sides (`c_hand_ik_l`, `c_spine_01`, `forearm_stretch_l`: `_l` /
  `_r`, nothing for the centre; `core.SFX_*`, `core.split_sfx`; never slice
  `name[-2:]`). `ik_fk_switch`: 0 = IK, 1 = FK. The other Aran Tools still
  look for Auto-Rig Pro's `.l` / `.r` / `.x` names and do not know these yet. Bump a class's
  `version` to make existing rigs rebuild that kind.
- **Rebuild** (`core.rebuild`): fingerprint per module (guides + options);
  only changed modules and the modules attached to them are regenerated.
  Bone names never change. A bone rebuilt under the same name keeps its pose
  channel, so the system's own constraints / drivers ("AR ..." names) are
  cleared and remade and everything else on the bone is the artist's and
  stays. Generated bones are tagged on the Bone: `ar_mod`, `ar_role`
  (CTRL / MCH / DEF), `ar_sub`, `ar_sfx`.
- **Deform bones only hang from deform bones** and follow their controls by
  Copy Transforms in pose space: the deform bones alone are the export
  skeleton.
- **Stages** (`core.set_stage`): Edit | Skin | Look | Animate | Export. Edit =
  armature Edit Mode with only the guides shown; leaving it rebuilds. Stage
  buttons are operators (mode switches don't belong in property callbacks).
- **Groups** (`groups.py`) replace bone collections and colours: `apply()`
  writes the collections `AR Guides`, `AR Mechanism`, `AR Deform`,
  `AR:<group>` and the bone colours. Never ask the artist to touch Blender's
  Bone Collections panel.
- **Twist bones** (`modules.twist_build` / `twist_pose`, option `twist`):
  deform children of the segment's deform bone (`arm_twist_01_l`), the Unreal
  way. Upper segment: a `*_notwist` helper (Damped Track) gives the roll-free
  orientation, blended in by Copy Rotation; lower segment: Copy Rotation of
  the hand / foot's local Y. **Feathers** (arm options `feathers_arm` /
  `_forearm` / `_hand`): per feather an offset bone, a control and a deform
  bone on the section's deform bone; `c_feathers_<section>` turns a row,
  `feathers_fold` on `c_shoulder` closes each row onto its first feather.
  Feather controls have `ar_sub = 'feather'` and their own group.
- **Control shapes** (`shapes.py`): library shapes are shared objects
  `ars_<id>`. Edit Shape (`begin_edit`) gives the control its own
  `ars_user_<bone>` copy, links it into the scene at `shape_matrix` and opens
  it in Edit Mode; `Object.aranrig_shape_rig` keeps the panel on the rig
  meanwhile (`core.rig_of`). Apply / Cancel = `end_edit`; Mirror flips X.
- **Converted Auto-Rig Pro rigs** (`arp.py`, `aranrig.source == 'ARP'`):
  nothing is regenerated and nothing is written on bones (no `ar_*` tags):
  roles, sides and limbs come from Auto-Rig Pro's names (`core.role_of`,
  `arp.limbs`, `arp.snap`). `rebuild` returns at once, Edit only shows a note.
  Only display changes (our collections added, theirs hidden, colours).
  `arp.fingerprint` hashes bones, constraints, drivers, actions and posed
  frames; `convert` compares before / after. Keep that guarantee: any new
  write on a converted rig must stay out of what the fingerprint covers.
- **Export** (`export.py`, settings in `obj.aranrig.export`, classes in
  `props.py`): files (name, meshes, per mesh Shape Keys / Apply Modifiers,
  subfolder), actions ticked with `Action.arantools_export` (shared with the
  old Batch Export), options per rig. Engine `ARAN` (`write_fbx`): temporary
  skeleton of the deform bones (`export_bones`), a floor `root` that follows
  `c_traj` with the rig's own `root` (hips) written as `pelvis`, mesh copies
  in world space x100, actions baked with numpy onto NLA strips, Blender's FBX
  exporter; everything temporary is removed and the scene put back (`_Keep`).
  Engine `ARP` (`write_fbx_arp`, default on converted rigs) drives Auto-Rig
  Pro's exporter so those files stay what they were. Test: `t9` style round
  trip (export, import back, compare bones per frame).
- **Icons**: PNGs in `aran_rig/icons`, drawn by `icons/src/make_icons.py` and
  rendered by `icons/src/render_icons.js` (dev only, not shipped).
- Headless test: `pip install bpy==5.2.x`, `ops.new_rig(context, 'HUMAN', 1.8)`,
  `core.set_stage(rig, 'ANIMATE')`. The converter was only ever run on a stand-in
  built with Auto-Rig Pro's names, not on a real Auto-Rig Pro rig. Spec: the "Custom rigging system
  specification" doc (phases 2-4 are not built: Unreal exporter, converter
  from Auto-Rig Pro, twist bones, face, retargeting).

# Panels: sections, tiles, icons (ui_kit.py)

Every tool is drawn by one function (`_ToolDraws._draw_t_<tool>`), hosted by
the N-panel (`ARANTOOLS_PT_main`). The separate Aran Tools window (node
editor of cards, tools_window.py / tools_cards.py) was removed at his request
(Dec 20 2026): he only uses the N-panel. Don't bring it back.

- **Sections**: `_SECTIONS` (12).
  The N-panel's old 17 tabs are gone; `_OLD_TABS` maps a remembered old tab
  to its section. `Scene.arantools_active_tab` holds the section id.
- **N-panel layout**: search row, section name, then the section column at the TOP LEFT, outside the tool content (he wants it there, top aligned, never centred;
  `arantools.npanel_section`), pinned tools as folding boxes, then the
  section's tools as tiles (`arantools.npanel_tool`, two per row, grouped by
  `_SECTION_GROUPS`, short names in `_TILE_NAMES`) and the open tool(s) under
  them. A tile click opens that tool and closes the others of the section
  (`_ALWAYS_OPEN` stay; Ctrl / Shift click keeps the others). A section of
  one tool, or of small tools only, is drawn open without tiles. The open
  flag is still `Scene.arantools_open_<tool id>` (every tool has one now).
- **Icons**: PNGs in `icons/`, written by `icons/src/make_icons.py` and
  rendered by `icons/src/render_icons.js` (dev only, not shipped). Names:
  `sec_<section id lower>`, `<tool id>`, `a_<shared action>`. A new tool
  needs an icon named after its id, else it falls back to its built-in icon.
  Always go through `ui_kit.ikw(name, fallback)` so a missing icon degrades
  to Blender's. Button icons stay about 16-20 px whatever the button size:
  big clickable picture tiles are not possible in a panel.
- **Shared pieces** in `ui_kit`: `tool_header`, `chips` ("what is missing"
  row), `primary` (main button, one height everywhere: `PRIMARY_SCALE`).
  Tools are being moved onto them section by section; a tool's settings and
  operators never change in that work, only its draw code. Plan and status:
  the "Aran Tools: icon based UI evaluation" doc.
