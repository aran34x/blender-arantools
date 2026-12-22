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
weld / flare, bark UV scale) | Twigs (count, levels, shape, direction, material;
selects the Wood, which holds them) | Leaves (volume + card settings) | LODs
(levels, Generate, Validate). Only the current tab's settings are drawn.
The tab is `props.tree_tab`; `arantools.tree_select_part` sets it and
selects that part, and the watcher switches it when the artist selects a
part in the viewport (`part_kind`).
`tree_of(obj)` resolves skeleton / wood / leaves to the skeleton, so the
panel works whichever part is active. **Make Tree** (skeleton): stored
root or the vertex nearest the object origin (`mesh["arantools_root_auto"]`),
`bake_skeleton`, create/update the Wood, hook leaves, and remove the old
Tubes / UV / Blend geonode modifiers from the skeleton (old setups).

**Per-tree settings** (`tree_settings.py`): the panel still edits the
scene groups (`scene.arantools_tree_branch`, `scene.arantools_tree_lod`)
and the three shared taper curves, but those are the editing buffer of
ONE tree, `scene.arantools_tree_settings_owner`. Every tree keeps all its
settings as JSON in `tree["arantools_tree_settings"]` (props, taper curve
points, LOD levels; not panel state: `tree_tab`, `ui_*`, `show_*`, nor
the Clear Skeleton View display `skel_view_*`, shared by all trees).
`_ts.sync(scene, tree)` (watcher tick, top of `rebuild_tree` /
`rebuild_leaves_only`) saves the buffer to its owner and loads `tree`'s
snapshot when another tree is worked on, and keeps the owner's snapshot
up to date otherwise. Make Tree on something that isn't a tree yet
(New Tree included) calls `begin_new` (all defaults) then `claim`. Trees
without a snapshot (older files) take the scene values the first time
they are seen (`_adopt`). New settings need nothing: every property of
the two groups is stored. Code that reads the settings for a tree other
than the active one must call `_ts.sync` first.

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
  are capped, and the tubes are boolean-unioned (GN Mesh Boolean via a
  temp object) → one connected mesh. Face-corner data (all UVs, color)
  survives.
  - **Fast path: MANIFOLD** (`connect_mesh`, `SOLVERS`). MANIFOLD can't
    union a mesh with itself but unions separate operands very fast.
    `_operand_groups` sorts the skeleton branches into a few groups in
    which no two tubes touch (greedy graph colouring; overlap test = band
    bounding boxes from `g["branch_ranges"]`, conservative); each group
    is one operand (FACE int `_arantools_operand`, node group
    `AranTools_WoodConnectFast2_<n>`). 300 branches: ~0.15 s vs ~17 s.
  - **Fallback: EXACT + Self Intersection** on the whole mesh, when the
    fast result isn't connected / the solver is missing.
  - The hidden base ring of a child is clamped to 0.85 × the parent's
    inradius (the parent is a polygon) so its rim can't poke out of the
    bark beside the junction.
  - **Gentle base growth** (`BASE_GROW` = 0.12 m of radius per metre of
    path): from that hidden ring a child may only widen slowly; the
    rings after it are limited to hidden radius + `BASE_GROW` × path
    length until the first ring that fits. A thick child (Branch Start
    near 1, Flare → wider than the parent) used to jump back to its
    full flared radius one ring later: a short steep cone whose rim
    poked out of the bark at the junction — a stepped collar all around
    a near-parallel branch, a "boot" heel on a shallow one. Flare never
    makes a child wider than its parent now; branches at the default
    Branch Start 0.7 are untouched (their flare ring already fits).
  - `_finish_connected` (numpy, no bmesh walk): drops tiny loose boolean
    slivers (< max(12 verts, 1 % of the biggest piece)); moves
    `branch_id` to FACE (the validator reads `branch_base_z_face`); runs
    **Weld Smoothing** as TAUBIN passes (λ 0.5 / μ -0.53, so tubes don't
    shrink — plain Laplacian smoothing pinched every branch base). The
    fillet is sized by the THINNER branch at the seam: reach =
    `Weld Segments` × `SMOOTH_REACH` (0.6) of its radius, measured as
    edge-path distance from the seam; neighbours weighted 1 / edge
    length; no vertex moves more than `SMOOTH_MAX_MOVE` (0.3) × that
    radius. (Counting edge RINGS instead dragged trunk verts across its
    long edges → spikes, gashes and black slivers at junctions.) Normals
    blend from the carried `weld_n` to the smoothed surface normal
    inside the fillet.
  - `_restamp_encoding`: the boolean interpolates corner data at the
    verts it creates (pivot 6.65 vs 6.6501 inside one branch → validator
    FAIL), so UVMap1, UVMap2, UVMap3 and color RGB are written again
    from each face's `branch_id`; alpha (`branch_t`) stays interpolated.
- Parallel-transport frames; tip collapses to a point at radius 0, else a
  cap; trunk base capped, child bases open.
- Every branch is its own island (the encoding needs one UVMap2.U per
  branch).
- **Continue from Parent** (`wood_uv_match`, default on; bark `UVMap`):
  a child's V starts at its parent's V at the junction (`uv_track`,
  nearest parent path point; replaces Random Offset on branches) and its
  U seam is turned to the underside (−Z, `bpair` handles the wrap). With
  World Size (ABSOLUTE) the texel density matches everywhere.

Writes POINT `branch_t, branch_id, branch_depth, branch_base_x/y/z,
radius` (Leaves UV samples these) and CORNER `UVMap` (bark: U around, V =
length / (2π·r_base·UV scale)), `UVMap1`, `UVMap2`, `UVMap3`, `Attribute`
in that creation order. **`PIVOT_Y_OFFSET = 1.0`** matches the UV geonode
code (`UVMap1.V = branch_base_y + 1`). The encoding table below says Y is
passed straight; the code and this constant are the source of truth until
the artist confirms otherwise.

**Bark UVs** (`UVMap`, Wood tab → UVs block): `Around` tiles around;
along either Per Branch (one tile per base circumference × `Along` =
`wood_uv_scale`, × Around so texels stay square) or World Size (one tile
per `Tile Length` m); `Offset U/V`; `Random Offset` shifts each branch
(seeded by branch id).

**Noise** (`wood_noise*`, `_noise_fn`): one 3D fBm field for the whole
tree, stretched along each branch (`Stretch`), scales each ring vertex's
radius (×1.6 so Noise ≈ peak bump, clamped ≥ 0.2). Twigs and a child's
hidden base ring are skipped. With noise on, vertex normals come from the
bumpy rings (radial normals would shade the bumps flat).

**Variety** (`wood_radius_random`, `wood_wobble*` "Gnarl", `wood_oval*`,
`wood_variety_seed`; per-branch `random.Random(seed, id)`): Thickness
Random scales a branch's path radii; Gnarl displaces every path point by
one smooth vector field (three `mnoise.noise` samples; NOT
`mnoise.noise_vector`, whose result depends on mathutils' clock-seeded
noise seed: every Blender session bent the branches differently)
evaluated at the ORIGINAL position, so a
child's first point (= the parent's junction point) moves with the
parent (twigs fade it out towards their clump end); Oval squashes the
ring. A child's hidden base ring clamp includes the parent's
multiplier × the parent's REAL width across the child at that ring
(`_parent_room`: its Oval / Lobes section, turned by the twist there;
worst case (1 − shape amount) only for braids or a child running along
the parent). Roots at the trunk's first vertex ignore the trunk's shape
(no bark to stay inside; they close the capped base together).
**Junction Blend** (`wood_junction_blend`, default 0.5, under Connect
Meshes; `_blend_junctions`, runs in `_finish_connected` before the
Taubin passes): the "blobby" fillet. Vertices within `BLEND_REACH` (2) ×
Blend radii of a seam move towards their neighbours' average, but along
the normal only OUTWARDS (a concave crease fills, round tubes can't
shrink) plus 0.3 of the sideways part; ≤ `BLEND_MAX_MOVE` × Blend × r.
Positions only — the topology is untouched. ~5 ms on the example trees.
**Rooted trunk foot**: a trunk with roots at its first vertex ends in a
DOME below it (`FOOT_DOME` 0.6 r deep, `FOOT_RINGS`), not a flat cap, and
those roots get a ROOT FLARE: after the hidden ring (which keeps its
clamp — at full radius the roots' rims crossed into a crinkled seam)
they widen towards the trunk's radius, fading over `ROOT_FLARE` (2.5)
trunk radii. Roots are thinner than the trunk (Branch Start), so the
flat cap's rim stood out as a collar ring above them (SpringTree).
**Slider limits (rule for every tree prop)**: his trees are ~10× real
size (fantasy trees) and he drags sliders, so a drag stop reads as a cap.
Use `soft_max`, never a hard `max`, unless a higher value is meaningless
or breaks code (shares / probabilities 0..1, positions along a twig,
enumerated level counts, angles at their natural limit); size the soft
range of metre values for a 100 m tree (Trunk Radius 100, Noise Size 50,
Gnarl Size / Tile Length 200).
Wood Variety / Twist / Twister / Knobs / Noise sliders have SOFT limits
only (he wants to type any value); the generator keeps it valid instead:
Oval ≤ 0.95, thickness multiplier ≥ 0.05, lobe factor ≥ 0.05, knob
jitter ≥ 0.1.

**Smooth Curve / Resolution** (Wood tab → Shape; `wood_curve_smooth`,
`wood_resample` = Trunk Resolution, `wood_resample_branch` = Branch
Resolution (he found one value far too dense on thin branches); all 0 =
off = the old `_branch_path`, bit-identical):
`_branch_curve` reads each branch's skeleton polyline as the cage of a
SUBDIVISION curve (uniform cubic B-spline, ends fixed): Smooth Curve
blends old curve → that one (radius too; above 1 the cage itself is
smoothed once per extra unit), Resolution resamples the result every N
metres (≤ `MAX_RESAMPLED_RINGS` per branch; Smoothness then only picks
Catmull-Rom vs straight for the un-smoothed share). The skeleton mesh is
never written. Junctions: inside `generate()` `co` becomes "where the
wood axis passes for this vertex" (`_limit_points`), filled parent
first, so a child starts ON the rounded parent; with Resolution, and for
twigs (planned on the raw skeleton), the start is also snapped to the
parent's final path (same code as the `_relax_bends` follow). Knob cut
length uses the curve length of the last skeleton edge. LOD levels
multiply the tree's Resolution by `wood_res_mul` (Ring Spacing ×).

**Twist & Shape** (Wood tab block): the ring is a POLAR shape f(θ) ×
radius at fixed vertex angles (rings never rotate, so faces don't shear):
Oval (polar ellipse, random phase), Lobes (n ridges, `Sharpness` =
exponent), all turned along the branch by `Twist` (deg/m, Random,
Right/Left/Random); `Twist Noise` rotates the noise sample point,
`Twist Bark UVs` shifts UVMap U per ring. A twisted shape is densified so a ring turns
it ≤ 1/8 of its symmetry period (lobes 2π/n, oval π; ≤ ~800 rings) —
long segments otherwise sheared the faces into folds.
**Shape fade** (`SHAPE_FADE` = 3 base radii, per-ring `A.sf`): a child
leaves its parent ROUND and takes its Oval / Lobes / braid along the
fade, and a trunk with roots at its first vertex fades the same way at
its foot. Never shrink a base for its own shape again: dividing the
hidden ring by the child's max shape factor (and × the parent's thinnest
side) left a third of the radius, regrown at `BASE_GROW` → pinched
bases, roots too thin to close the trunk base (step + hole under it).
`_relax_bends` (before the frames, not twigs): rings must clear each
other on the inside of a bend (`_ring_gap`: segment − r·tan(θ/2) at both
ends ≥ 20 %); close bent points are dropped (not for twisted shapes),
then crowded points relax towards their neighbours' midpoint. If that
runs out of passes (dense rings: twisted shapes, braids, high Smoothness
— it needs ~k² passes to round a corner over k points; the rings stayed
crossed = a fold), `_relax_coarse` relaxes a coarse copy (points ¾ r
apart), puts every point back on it (Catmull-Rom, same place along the
length) and polishes. A relaxed path can leave its skeleton by more than
a radius, so a child of a `relaxed` parent starts at the nearest point
of the parent's FINAL path (`_nearest_on_path`), not at the skeleton
vertex — there its capped base sat outside the bark (flat patch). Shaped rings get normals from
the ring neighbours (same block as noise).

**Twister** (skeleton edges flagged `arantools_twister` or SHARP, drawn
cyan; knobs are seams, drawn red; both marked on the Skeleton tab via
`arantools.tree_knob_mark(kind=…)`): a branch with such an edge gets
`b["twister"]`; its section is the union of `Strands` circles
(`_braid_radius`: Strand Size, Spread from the axis, Weave = in/out
pulse along the branch, per-strand size random) turning with Braid Twist
(+ Twist). At least Strands × Sides-per-Strand sides, and the path is
densified (≈16 rings per strand turn, ≤ ½ radius apart). One mesh, the
union welds it like any branch.

**Knobs**: EDGE bool `arantools_knob` on the skeleton (Mark Knob / Clear
/ Select in the Wood tab's Knobs block; Edit Mode, selected edges; the
watcher signature includes it). `read_skeleton` → `_apply_knobs`: a
branch with a knob edge keeps its verts up to that edge's far vertex
(`b["knob"]` = near vertex, radius source); the rest and every branch
growing from it get `b["cut"]` (generate prunes them; ids unchanged so
twig ids stay valid; `skeleton_segments` and the atlas skip them).
`_knob_tail`: marked edge shortened to `Stub Length` × r, radii ≥ knob
r (no taper to a point), collar to `Swell` over `Knob Length` × r, then
a rim ring (normals = branch direction, flat-shaded cut) and a fan to a
centre at `Cut Depth` × r. Still a normal child → welded by the union.
Per knob (Skeleton tab, Edit Mode, knob edges selected): WindowManager
get/set props `arantools_knob_size` ("Knob Radius") / `_stub` ("Knob
Length") read / write EDGE floats `arantools_knob_radius_m` /
`arantools_knob_length_m` in METRES (0 = automatic) on the selected knob
edges → `b["knob_abs"]`. Radius = the widest part (collar = it, no
random), Length = stub before the cut. The getter shows the automatic
value (`_knob_auto`: skeleton radius × Thickness × Swell / Stub × r) until
set; **Automatic Size** (`arantools.tree_knob_auto`) clears them. The
watcher signature hashes them. (A multiplier version was confusing.)

**Sculpt atlas `UVMap4`** (`SCULPT_UV`, created after UVMap3 → TexCoord
4): one island per SKELETON branch, sized from the skeleton only
(`_atlas_islands`: widest radius × (1+flare)(1+noise), skeleton length),
so every LOD (sides / smoothness / prune) maps onto the same texture. U =
metres around (taper keeps its shape), V = path length normalised to the
skeleton length. Tall branches are cut into chunks (`_atlas_layout`
tries a few chunk heights, keeps the best texel density; a face belongs
to its lower ring's chunk and may run `ov` past it). Shelf-packed into
[ATLAS_START, 1]²; twigs, hidden child base caps (and leaves after an
LOD join, which get 0,0) go to `ATLAS_DUMP` in the corner, which the
bake resets to flat. `Island Padding` = px of a 2048 map.

**Sculpt** (`tree_sculpt.py`, own Wood block "Sculpt → Normal Map"):
Start Sculpt copies the Wood's material-0 faces (no twigs) to
`<Tree>_Sculpt`. `Sculpt Mesh` MULTIRES (default): that copy, custom
normals dropped, + Multires Catmull-Clark × `Subdivisions` (keeps every
branch; untouched = bakes flat). VOXEL: voxel remesh at `Sculpt Detail` ×
trunk r (loses branches thinner than a voxel; his first try baked
garbage that way). Refuses > 6 M faces. `tree.arantools_tree_sculpt` ↔
`sculpt["arantools_sculpt_of"]`; `tree_of` resolves it (WOOD tab).
**Bake / Rebake = reproject**: bumps `tree["arantools_sculpt_conform_v"]`,
rebuilds the Wood raw, then `conform_wood` (with `Follow Sculpt Shape`)
moves trunk/branch verts (material 0) by the SCULPTED DIFFERENCE
(Multires: nearest point q on the sculpt's base mesh = the Wood at Start
Sculpt, ray from q along its normal to the sculpted surface within
min(Ray × trunk r, r); a changed Wood keeps its new shape + the sculpt;
Voxel: nearest point on the sculpt within min(d, r), facing check). Long
rays / snapping pulled fins out of the bark. Only where the Wood is still within 0.35 r of the base and faces the same
way; moves ≤ 0.6 r; knob branches (`mesh["arantools_knob_branches"]`,
FACE branch_id after the union) never move. `_untangle` halves moves of
faces that would newly intersect other faces (BVH overlap). `_clean_offsets` fills
verts without a hit from neighbours, replaces spikes, smooths the field, `_unfold` halves moves of verts whose
faces would flip / lose 85 % area, custom normals turned by the change of
the geometric normal, optional `Simplify` (Limited Dissolve, delimit UV /
material / sharp, ngons triangulated), UVMap2.V restamped. After the first
bake every full build conforms again (`_rebuild`, not previews);
`_CONFORM_CACHE` keeps the result per raw-wood hash. Then Cycles
selected-to-active NORMAL (tangent) onto a temp Wood copy (UVMap4 active)
with a CAGE = wood pushed out by min(Ray × trunk r, 0.6 × radius). The
high gets a PLAIN material while baking (its bark normal map / a missing
texture = magenta would bake in). Image `<Tree>_SculptNormal`, Non-Color,
`//textures/…png`; DirectX green flip on the file, flipped back in the
tagged preview nodes on the Trunk material (`<Tree>_Bark` if none), so the
viewport shows it right. Stale check: `write_mesh` stores the
skeleton-part `_union_key` as `mesh["arantools_wood_sig"]`; the bake
copies it to `tree["arantools_sculpt_baked_sig"]`.

**Knob stubs are not branches**: a knob marked on a branch's FIRST edge
sets `b["is_knob"]`: no twig attach (`skeleton_segments`), not a Leaves on
Branches holder nor a child that hides its parent's outermost status,
never twig material (`g["knob_ids"]`).

LODs pass overrides through `GenSettings(props, sides=…, subdiv=…,
prune=…)`; `prune` drops branches thinner at their base than that
fraction of the trunk radius, plus their descendants.

## Leaves (tree_leaves_gen.py) — started as a port of BS_LeafGenerator

Reference: geonode `BS_LeafGenerator` in
`A:/Unreal Projects/Bird_Simulator/3D/Trees/Tree_Template_1/BS_TreeTemplate.blend`.
Vectorised with numpy. Picking a Leaf Volume shows it as a wireframe and
rebuilds. Steps in `plan()`:
0. **Fit to Tree Size** (`leaf_fit_tree`, default on): every length is
   "for a 10 m tree" (`REF_SIZE`) and scaled by the largest side of the
   skeleton + volume bounding box; densities ÷ that factor², so the leaf
   COUNT doesn't grow with the tree (speed stays predictable).
1. Groups ("clumps", `Density` /m²) on the EVALUATED volume: aligned to
   the normal, scale × random(size min,max), moved along the normal,
   random euler ±rot. Own seed. Every style uses them as twig targets.
2. Cards by `leaf_style`: CLUMPS (old blob: hemisphere per group, cut at
   `Hemisphere`, cards on it), SINGLE (default: 1 quad on the RAW volume
   surface), CROSSED (2–3 crossed quads on the volume), SPRAYS (fan of
   `Cards per Spray` quads from one point, `Lift`). `Aspect`, `Face Up`.
   `Density` per 10 m² of the surface they sit on. Own seed.
   `Fill Inside` (non-Clumps): that share of cards goes to random points
   INSIDE the closed volume (BVH nearest-face test, no depth push).
   `Clump Noise` / `Noise Size` (Clumps): radial 3D-noise bumps on the
   hemispheres the cards are sampled on (debug Clumps view shows them).
3. **Normals** (panel block after Direction): mix(quad normal, soft
   normal, Smooth Normals). Soft normal per vertex from
   `leaf_normal_source`: CLUMPS (nearest group sphere; Twigs First: the
   twig-end sphere), SURFACE (volume smooth normal at the nearest point,
   BVH, `_surface_normals`), TWIG (radial from the twig / nearest skeleton
   or twig axis, `_nearest_axis`), RANDOM (`Spheres` random centres inside
   the volume, own seed), CENTER (volume bbox centre). CLUMPS / RANDOM
   use the SMOOTH UNION of the spheres (`_blob_normals`: gradient of
   smooth-min(|x−c|−r), softness `Blend` (`leaf_sphere_blend`) × median
   radius, 8 nearest spheres per card) — the nearest sphere alone jumped
   between centres and flipped neighbours; Clumps style (Cards First)
   keeps its own hemisphere. `Show Spheres` checkbox (`leaf_show_spheres`,
   get/set on `leaf_debug == 'SPHERES'`) sits in the block. MESH (a separate
   Normals Mesh `obj.arantools_tree_normals_mesh`, `["arantools_normals_of"]`;
   **New** copies the volume, wire, not rendered; its evaluated geometry is
   in the watcher's card signature; an eye next to the picker and a
   Normals eye in the top row (only when one exists) show / hide it).
   **Generate** (`tree_normals_gen.py`, `mode='GENERATE'`) makes it a
   derived mesh instead: it SHARES the volume's mesh data (= the volume
   before its modifiers, follows edits live), is parented to the volume
   and runs GN `AranTools_NormalsFromVolume`: Subdivide → Scale Elements
   per island (Island Scale × random ±Island Random) → Mesh to Volume
   (Voxel Amount = Resolution across the bbox) → Volume to Mesh →
   displace along the normal by 4D noise. Its inputs are drawn in the
   Normals block; Generate again reuses the object. `Noise` (`_noise_vec`, sums of sines)
   wobbles any source. Clumps style (Cards First) always uses its
   hemispheres.
   `Crown Centre` slider (`leaf_normal_crown`, 0..1, card-only): the
   FINAL normal (after Smooth Normals) is blended toward "out from the
   volume bbox centre", on top of any source (he asked for a slider on
   the final result; the CENTER source stays for old files).
3b. **Direction Guides** (`obj.arantools_tree_leaf_guides`: Curve, hair
   Curves or edge mesh; `guide["arantools_guides_of"]` = tree): each card's
   local Y (a spray's Z) turns to the guides' TANGENT (segment direction,
   curve order), IDW² over the 8 nearest segments, × `Strength`, fading
   past `Reach`. `Grow From Base` pivots cards at their base. **Draw
   Guides** makes `<Tree>_LeafGuides` (3D Curve) and enters Edit Mode with
   the Draw tool; the watcher syncs an edited guide curve
   (`update_from_editmode`) and treats guides as card-only (no wood build).
4. Twigs (one per group × `Amount`, own `Seed`) from the nearest skeleton
   point whose radius is in [Attach Min, Attach Max]·trunk radius to the
   group CENTRE. Roots are left out (`skeleton_segments(roots=False)`,
   `tree_wood_gen.root_branch_ids`: starts / mostly lies / ends at or
   below the trunk base, or leaves the trunk's first vertex rising less
   than ~20°, plus everything growing from one; Leaves on Branches uses
   the same set). `Spread Along Branch` (`leaf_twig_spread`, default 0.6,
   `_slide_back`) then slides each start back down its branch by a
   random share of the branch below it (≤ 1.5 × Spread × twig length):
   the nearest point alone put most twigs on a few spots (segment end
   vertices, the end of the thick-enough part). 0 = old behaviour.
   Planned BEFORE the cards (and after the guides, which
   can steer them). Shape: Radius Random, Tip Thickness, Segments,
   Length (share of the way to the target) / Length Random, Out from
   Branch, Arc (bell), Droop (t²), Wiggle × Waves. Twig Direction
   (`leaf_twig_dir_*`) grows the backbone step by step, steered by
   `_direction_mix` (`_TwigDir`; Branch = parent tangent, outward);
   target / guides are shared with the leaves and then enter the WOOD
   signature. Leaves / Twigs show buttons sit on the Twigs and Leaves tabs:
   **Levels** (`leaf_twig_levels` 1-3, `_twig_level`): targets grouped
   (~`Split` per parent, nearest random leader), a parent twig grows to
   each group centre, children branch off the parent (from `Branch Off
   From` to its tip) to the real targets; only the last level has
   `tw["leaf"]` (Twigs First puts leaves on those).
   **Visibility row** at the top of the Tree panel (`_visibility_row`,
   `arantools.tree_toggle_part` → `toggle_part`): Skeleton / Trunk / Twigs
   / Leaves / Volume, independent and viewport only.
   - **No stored flags.** A button's state is read from the objects
     (`part_shown` → `_visible` = `visible_get()`; trunk / twigs →
     `wood_state`), so undo, file reload, H / Alt+H and the outliner can't
     desync it. The old `tree["arantools_show_*"]` props are ignored.
   - Trunk vs Twigs: the Wood has a FACE bool `is_twig`. Both shown = the
     Wood itself, no view. Exactly one = the Wood hidden and
     `<Tree>_WoodView` shows it (same mesh data, child of the Wood, GN
     `AranTools_WoodPartView` deletes the other part, `hide_render`,
     SELECTABLE, `["arantools_woodview_of"]` = tree,
     `["arantools_woodview_part"]` = TRUNK / TWIGS). Neither = Wood
     hidden, no view. The Wood is never modified (leaves sampling,
     validator, LODs, exports stay whole) — that's why it is a proxy and
     not a viewport-only modifier on the Wood.
   - `set_wood_state` applies a state; `sync_wood_visibility` (every
     watcher tick, after each rebuild, on Select Tree) re-derives it and
     repairs: removes the view once the Wood is visible, fixes its data /
     parent / modifier, drops duplicates. It writes nothing when all is
     well. `wood_shown_obj` = what is on screen (Wood or view).
   - **Never a hidden active object**: `keep_selection` moves active +
     selection to a visible, selectable part of the tree after a toggle
     (and sets `_last_active`, so the tab doesn't jump). With everything
     hidden the skeleton stays active. In the 3D viewport
     `context.active_object` is None for a hidden active object, so every
     tree operator / the panel use `active_obj(context)` (tree_branch.py),
     which falls back to `view_layer.objects.active`.
   - Tabs (`tree_select_part`) never unhide: a hidden part's tab only
     switches the tab; Wood / Twigs select `wood_shown_obj`.
   - Edit Mode: only the object being edited can't be hidden. A part
     whose collection is hidden / excluded gives a warning, no error.
   - No active object, a non-tree, or NOTHING SELECTED in Object Mode
     (`_nothing_selected`; Blender keeps an active object after a
     deselect): the panel is only the scene's trees (`_draw_tree_list`:
     name field + eye + select, `arantools.tree_pick`; the eye,
     `arantools.tree_toggle_tree` → `set_tree_hidden`, flips the tree
     collection's view-layer eye so parts keep their own hide state, and
     clears the selection / active object of that tree; state read by
     `tree_hidden`, nothing stored; Select shows a hidden tree first; a
     short vertex count, `tree_vert_counts`; a trash button,
     `arantools.tree_delete` → `delete_tree`, confirms then deletes
     `tree_everything`: parts, the tree collection's objects, LODs, unused
     data) and **New Tree**
     (`tree_make(new=True)`, ignores the active object). Exception: a
     HIDDEN active tree part (everything hidden) keeps the tree's panel
     and eye row; `keep_selection` re-selects it once it is shown again.
   - **One collection per tree** (`ensure_tree_collection`, end of every
     `_rebuild` and on pick): `tree["arantools_tree_collection"]`, made
     under the skeleton's collection; every part in `tree_parts` (incl.
     the volume, guides, normals mesh, sculpt, WoodView) is moved there
     (hide state kept), `<Tree>_LODs` nested inside. `sync_tree_names`
     (every watcher tick) renames the collection, the generated parts
     (`_PART_SUFFIX`) and LODs when the skeleton is renamed
     (`tree["arantools_tree_name"]` = last seen name).
   `leaf_connect` is the Twigs block's on/off (twigs in the geometry at
   all).
**Method** `leaf_method` (default TWIGS): VOLUME ("Cards First", above) or TWIGS ("Twigs
First": groups = twig ends (UI: Twig Density / End Depth), twigs grown
first, `Leaves per Twig` cards along each from `Start` to the tip, golden-
angle spiral, `Angle` off the twig, blade in the twig/side plane facing up,
pivot at base; then guides). `Spread` (`leaf_spread`): TWIGS, VIRTUAL
(`_directed_scatter`: a scatter with a steerable shape — every leaf
gets its own invisible twig leaving the real twig at the leaf's place,
ending `Along` (`leaf_virtual_along`, lengthwise) × twig length along it +
`Out` (`leaf_virtual_out`, radius-wise) × twig length to the side, the
side turning a golden angle per leaf; the leaf sits at a random distance
along it and is turned to grow along it (the turn fades in until the
invisible twig is 15 % of the real one long, else Out 0 → 0.00001
snapped every leaf sideways); `Random` jitters turn and reaches. Rows of leaves on a few extra holders read as "strange" /
extensions of the twig to the artist, twice), FAN (`_virtual_twigs`:
`Virtual per Twig` invisible holders fanning from each tip, Length /
Angle),
SCATTER (positions pushed up to `Radius`). **Keep Inside Volume**
(`leaf_keep_inside`, default on, `_keep_inside`) is the last step of every
spread but TWIGS: a leaf the push carried out of the Leaf Volume (BVH
nearest face, in front of it) is put back on the surface, ¼ card inside;
a leaf whose un-pushed place was already outside may stay that far out,
no further. `Leaves on Branches` adds the
outermost skeleton branches (`_outer_branch_paths`, `Levels` 1-3: no
children, + parents …) as extra holders split into twig-length pieces
(`_branch_holders`); roots (start or mostly lie below the trunk base,
and their descendants) and knob-cut branches never count. Holders carry
their own `start`. The
panel order and labels change with the method. Twigs are computed even
with Twigs to Clumps off in TWIGS (then they're only kept out of the wood).
**Materials**: `obj.arantools_mat_trunk / _twigs / _leaves` on the tree;
wood slot 0 trunk, slot 1 twigs (`assign_material_indices`: leaf twigs +
branches thinner than `wood_twig_material_below` × trunk). Clearing slots
resets face indices, so `apply_materials` restores them.
**Direction** section (`_direction_mix`): weighted sum of Branch (nearest
skeleton segment tangent; Twigs First: own twig), Up, Toward Point
(`obj.arantools_tree_leaf_target`, negative = away) and Curves (guides ×
Reach fade); strength min(1, Σ|w|); steers like the guides.
**Debug** views go to `<Tree>_LeafDebug` (wire overlay, in front, not
rendered, `["arantools_leafdebug_of"]`); the leaves always stay final.
`Helper Spheres` (SPHERES) draws the normal source's spheres SOLID
(`cards["spheres"]`: clump spheres; Twigs First: `_twig_spheres`, one per
leaf holder, radius = the nearest clump's scale (Sphere Size × Size
Min..Max), surface through the holder's end, centre that far back along
the clump normal, so size changes the shading too; random centres sized
half the distance to the nearest other centre, `_point_spheres`; crown
centre)
and HIDES the leaves (`leaf_debug_visibility`, flag `_arantools_debug_hid`
on the leaves; any other view shows them again; the Leaves eye clears the
flag so the artist's choice wins).
**Volume signature** hashes the EVALUATED volume (modifiers count).
Cards carry FACE `card_id` (a crossed card / a
spray is one id; LOD Remove groups by it) and POINT `Leaf`.

**Card Shapes & UVs** (`tree_leaf_cards.py`, Leaves tab block; he asked
to edit the card's base UVs and define areas + direction "like the
feather tool"): `tree.arantools_tree_leaf_cards` = a COLLECTION
(`<Tree>_LeafCards`, `coll["arantools_cards_of"]` = tree, nested in the
tree collection), every mesh object in it is one card, the same model as
the feather tool's Feather Cards Collection. The card's UVs = its area
of the leaf texture (edited in the UV Editor), its mesh = the shape (any
topology), its origin = where it attaches, `obj.arantools_card_axis`
(±X/±Y/±Z) = base → tip, `obj.arantools_card_weight` = pick chance.
**New Card** makes an upright quad (tip +Z) next to the tree with the
Leaves material, optionally a Columns × Rows atlas grid; **Turn UV**
rotates the texture a quarter inside the card's UV bounding box. A
viewport arrow shows base → tip (`WindowManager.arantools_card_arrows`,
POST_VIEW handler `arantools_leaf_card_overlay`). Generator:
`card_templates` puts every mesh in card space (+Y tip, +Z = thinnest
other axis, all divided by the longest card so Card Scale still sets the
size and cards keep their relative sizes), `_pick_templates` picks one
per QUAD (own rng: other randomness is untouched), arrays are padded to
the largest vertex count and `card_topology` drops the padding when
writing. No cards = the built-in quad, bit-identical; one New Card =
the same leaves as the built-in quad at Aspect 1. `Card Aspect` is
ignored with card shapes. `tree_of` resolves a card to its tree; the
watcher's card signature includes `_lc.signature` and it flushes a card
in Edit Mode (`update_from_editmode`), so UV / mesh edits update the
leaves live.

**Speed**: settings in `CARD_ONLY_PROPS` don't touch the wood; the
watcher's signature is (wood part, card part) and a card-only change only
rewrites the leaves (`rebuild_leaves_only`). The wood's
union result is cached in `tree_wood_gen._UNION_CACHE`
keyed by a checksum of the skeleton part of the generator output; a leaf/twig
change joins the new twigs to the cached union (GN Object Info + Join;
the cache group drops the cached copy's own twig faces)
instead of re-running the boolean, then `_restamp_encoding` rewrites
UVMap2.V = max Z. 300 branches (cloud box, Dec 2026): update while
dragging ~0.09 s, full build ~0.3 s (MANIFOLD union ~0.15, generate
~0.05, finish ~0.05), cached ~0.14 s; 900 branches 0.23 / 0.8 / 0.33 s.

**How it stays fast — keep these when changing the generators**:
- `generate()` does only PATH-level work per branch in Python (path,
  flare, knob, frames, UV / atlas constants) and records ring rows in an
  `_Acc`. `_assemble()` then builds ring vertices, normals, faces, bark
  UVs and atlas UVs for ALL branches at once (numpy, grouped by side
  count). Never add a per-vertex or per-face Python loop to the common
  path: put per-ring values in `_Acc` and expand them in `_assemble`.
  The exceptions are deliberate and rare: bark Noise (mathutils noise has
  no array form), knob ends (`_knob_end`), the non-Connect weld
  (`_weld_legacy`).
- g (generator output) is ARRAYS: `verts` (n,3), `normals` (n,3),
  `loop_verts` + `loop_total` (faces), `uv` / `uv4` (corners,2),
  `face_branch`, `point[...]`. There are no Python lists of tuples.
- Mesh arrays are read / written through ATTRIBUTES (`position`,
  `.corner_vert`, `.corner_edge`, `.edge_verts`, `material_index`:
  helpers `_get_positions`, `_corner_verts`, …). The classic accessors
  (`vertices.co`, `loops.vertex_index`, `polygons.material_index`) are
  ~100× slower. foreach_set wants the attribute's own dtype (float32 /
  int32). `normals_split_custom_set*` wants `.tolist()`, not a 2-D
  ndarray (7× slower).
- The union modifier is evaluated ONCE: `_eval_with_group` copies the
  evaluated mesh (`new_from_object(ev)`); `preserve_all_data_layers` +
  `depsgraph` re-runs the boolean. Loose parts come from a Mesh Island
  node (`ISLAND_ATTR`, `_islands`), not from numpy.
- Remembered between rebuilds, all keyed by CONTENT so nothing goes
  stale: the skeleton walk (`tree_branch.build_branches`, called by the
  bake, the leaves planner and the generator), the atlas layout
  (`_ATLAS_MEMO`), the union (`_UNION_CACHE`).
- Watcher: `rebuild_tree(..., sig=…)` keeps the plan (bake message, leaf
  plan, g) of a preview under the watcher signature; the full build that
  follows with the same signature only does the union (`_plan_stash`).
  `rebuild_leaves_only(..., sig)` reuses the twigs of the last build with
  the same wood signature (`_twig_stash`). Calls without `sig` (Make
  Tree, LODs) always compute everything.
- `mesh["arantools_wood_sig"]` is a stable checksum now (was `hash()`,
  salted per Blender session).
- Twig paths (`_grow_twigs`) are built for all twigs of a call at once;
  the random draws keep their order, so old seeds keep their twigs.
- Second speed pass (Dec 2026; every change checked bit-identical on the
  four ExampleTrees, mesh arrays compared against the old code):
  - `tree_leaves_gen._MEMO` (one entry per slot, keyed by content):
    `cards` = the whole `_plan_cards` result under `_cards_key` (a digest
    of everything it reads; of twigs / segments / branch paths only the
    POSITIONS, so a Thickness drag keeps its leaves), `bvh` (the
    volume's BVH), `blob` (nearest spheres per leaf), `surface`
    (nearest volume point per card vertex). **A new input
    of `_plan_cards` must be reachable from `_cards_key`** (anything on
    `cfg` is; a new argument is not).
  - Bark Noise: `_NOISE_RINGS` keeps the factors of every ring of the
    last build; a ring with the same points gets them back.
  - `_dist2`: never reduce over a 3-long last axis (`np.sum(x ** 2,
    axis=-1)` is several times slower than adding the three
    components); keep the SAME order of operations when rewriting numpy,
    so results stay bit-identical.
  - Watcher timer: `_IDLE` 0.1 s between idle looks; after an update it
    comes back after 0.016-0.04 s.

**Watcher volume check**: `_volume_geometry_sig` hashes the evaluated
volume only when that volume changed. The persistent
`depsgraph_update_post` handler (`_bump_scene_stamp`, added in
`_start_watcher`) notes which datablocks each update re-evaluated
(`_id_stamp`; an object whose modifiers read another changed object is
listed by Blender too), `_changed_stamp(vol)` is the last one that
touched the volume or its mesh. A frame change or an update that lists
nothing marks everything. So the tree's own rebuilds (Wood / Leaves
change on every drag update) no longer re-hash the volume, and an idle
tick is a dict lookup instead of `to_mesh()` + hash; without the handler
it hashes every tick.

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

## Rescale Tree (tree_rescale.py)

**Rescale** button next to Recalculate (`arantools.tree_rescale`): a
modal mode, pivot = skeleton object origin in world space. The root objects
get `T(pivot) @ Scale(f) @ T(-pivot) @ matrix_world` (the watcher is paused with
`tree_object.watch_paused`), factor = mouse distance from the origin on
screen ÷ the distance at the start (sideways drag when the origin is off
screen), typed digits, Ctrl = 0.1 steps, navigation passes through and
re-bases the drag. Enter / click → `rescale_tree(context, tree, s)`,
Esc restores `matrix_basis`. Outside a 3D viewport it asks for the factor
in a dialog; F9 redo has Factor and Generate LODs Again.

`rescale_tree` leaves NO object scale: skeleton verts, stored `radius`
and the per-knob metre attributes × s; leaf volume / guides / normals
mesh / the artist's own leaves: data × s (object scale instead when they
have modifiers of their own, children then follow; the generated Normals
Mesh gets its Noise / Noise Size inputs × s); positions × s; the Toward
Point target is moved unless another tree shares it; unknown children of
the parts get an object scale. A Multires sculpt is reshaped onto its own
top-level surface × s (plain data scale leaves the displacements
unscaled, Blender's Apply Scale spikes a few hundred of them); the baked
normal map stays valid (tangent space), `arantools_sculpt_baked_sig` is
carried over when it was up to date. Then the settings, a full rebuild,
`remember`, and Generate LODs again when the tree has LODs.

**Settings in scene units are listed in tree_rescale.py** (`LENGTH_PROPS`
× s: Trunk Radius, Resolution, Tile Length, Gnarl Size, Noise Size;
`PER_LENGTH_PROPS` ÷ s: Twist, Braid Twist (deg/m); `LOD_LENGTH_PROPS`:
spacing; with Fit to Tree Size OFF also `LEAF_LENGTH_PROPS` × s and
`LEAF_PER_AREA_PROPS` ÷ s²; with it on the leaf sizes follow the bounding
box by themselves). Everything else is a ratio. **A new setting or
attribute measured in metres must be added to those lists**, otherwise a
rescaled tree changes its look. Check: build a tree, rescale, compare
wood / leaves verts with the old ones × s (they match to ~1e-5 of the
tree height; a union seam vertex or a leaf sitting exactly on the volume
surface can differ, and Follow Sculpt Shape amplifies seam differences
on ~1 % of the verts).

## Move Tree (tree_move.py)

**Move** button next to Rescale (`arantools.tree_move_start`) starts a
MODE, not a modal operator: module state `tree_move._state` (tree name,
the root objects' start matrices, gizmo pivot = trunk base), the watcher
paused, and while it is on the Tree panel is only the move box
(`draw_active`: Offset fields, **Apply**, **Cancel**). Gizmo group
`ARANTOOLS_GGT_tree_move` (poll = mode on): three `GIZMO_GT_arrow_3d`
bound to `WindowManager.arantools_tree_move_offset[i]`; the property's
update (`_preview`) sets `Translation(offset) @ start matrix` on the
root objects (parts, target, LOD objects). Each arrow adds its own axis'
offset itself, so `_place` gives it pivot + the offset on the other two
axes. Loading a file ends the mode (`load_post`).

**Object Mode** (default) keeps the preview transforms on Apply. Object
origins and the whole hierarchy move together in world space. Local
coordinates and pivot UVs stay unchanged. Cancel restores the original
transforms in either mode.

**Move in Place** restores the matrices and calls
`translate_tree(context, tree, d)`. It completes the rebuild first, then
shifts the DATA of skeleton / volume / guides / normals mesh by d in
each object's space (origins stay: the UV pivots are measured from the
origin, this is how a tree is re-centred). Moved as an OBJECT instead:
a part with its own modifiers, and a volume that feeds a generated
Normals Mesh (its remesh grid / noise would change with a data move).
A Multires sculpt goes through `tree_rescale.apply_sculpt_matrix`
(reshape; a plain data move disturbed its displacements). The Toward
Point target moves unless shared. `props.noise_origin` (hidden, per
tree, skeleton space) += the offset: bark Noise, Gnarl and leaf Normal
Noise sample `position − noise_origin`, so the moved tree is the same
tree (Rescale scales it). **A new noise / field sampled at a position
must subtract `noise_origin`.** Shift generated geometry and pivot UVs,
rebake skeleton attributes, call `remember` and regenerate existing LODs.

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
| [tree_normals_gen.py](tree_normals_gen.py) | Generated Normals Mesh: GN group (subdivide, scale islands, remesh, noise) on a mesh sharing the volume's data. |
| [tree_sculpt.py](tree_sculpt.py) | Start Sculpt (voxel copy of the wood) and Bake Sculpt → normal map on UVMap4, preview wiring, stale check. |
| [tree_settings.py](tree_settings.py) | Per-tree settings: snapshot on each skeleton, swapped into the scene groups when the worked-on tree changes; defaults for a new tree. |
| [tree_leaf_cards.py](tree_leaf_cards.py) | Leaf Card Shapes: the collection of editable card meshes (UV area, tip axis, weight), New Card / Turn UV, direction arrows, panel block. |
| [tree_tiers.py](tree_tiers.py) | Branch Tiers: generated rings of branches in the skeleton (conifers), live sliders, Make Editable / Remove. |
| [tree_lod.py](tree_lod.py) | LOD levels + Generate LODs (staggered on X/Y/Z, wood+leaves joined). |
| [tree_rescale.py](tree_rescale.py) | Rescale Tree scales the whole tree about the skeleton object's origin and rebuilds it. |
| [tree_move.py](tree_move.py) | Move Tree: gizmo arrows + Offset fields move the whole tree as a preview, Apply bakes the offset into the data and rebuilds, Cancel restores. |
| [tree_branch.py](tree_branch.py) | Skeleton authoring + attribute stamping (`bake_skeleton`, Object Mode); the tree PropertyGroup (radius, Branch Start, wood settings), taper curves, root vertex. |
| [tree_uv_geonode.py](tree_uv_geonode.py) | Leaves UV geonode (used) and the old wood UV geonode (old files only). |
| [tree_tubes_geonode.py](tree_tubes_geonode.py), [tree_blend_geonode.py](tree_blend_geonode.py) | Old geonode wood pipeline, kept so old files load. Make Tree removes their modifiers. |
| [tree_skeleton_view.py](tree_skeleton_view.py) | Skeleton Edit Mode overlay (on top of the wood), Push In / Out along the view, Radius × / Twist × helpers for selected vertices. |
| [tree_inspect.py](tree_inspect.py) | The wood UV validator (`_validate_tree_uvs`, used by Validate Tree). Its JSON-dump Tree Inspector panel section was removed. |

## Branch Tiers (tree_tiers.py) and "at Top" settings — conifers

**Branch Tiers** (Skeleton tab block, `props.tier_*`): rings of branches
up the trunk, written INTO the skeleton as ordinary vertices + edges
(`generate`): `Tiers` × `Branches per Tier` from `From` to `To` along the
trunk (never its two ends), `Length` / `Angle` at the lowest tier
blending to `… at Top`, `Tip Curve`, `Side Shoots` (flat, alternating),
`Random` + `Seed`. Lengths are shares of the trunk length (no metre
setting → nothing for Rescale). Generated vertices carry POINT INT
`tier_gen` (1 = branch, 2 = junction vertex inserted into the trunk);
`mesh["arantools_tiers"]` marks a skeleton with tiers. Regenerating
deletes the flagged vertices and takes the junctions back out, so the
artist's own skeleton is never touched; Remove gives the original
skeleton back exactly. **Make Editable** drops the flags (normal
skeleton from then on). The sliders are live through `tree_tiers.sync`,
called by the watcher before `_signature`: it only regenerates when a
tier setting changes WHILE that tree is the active one (first sight of a
tree just records), so switching trees (per-tree settings) never
rewrites a skeleton. Do not use property update callbacks for this: the
per-tree settings swap sets every property.
`bake_skeleton` → `_branch_ts`: junction vertices get a `branch_t`
interpolated between their hand-drawn neighbours, the hand-drawn ones
keep their index-based t, so adding tiers does not change the trunk's
taper. Registered from `tree_object.register()` (not `__init__.py`).

**At Top** (all default to "no change"; height = Z between the lowest
and highest point of skeleton + volume, `LeafSettings.z_range`,
`_height`): Twigs → `Droop at Top` (`leaf_twig_droop_top`, added to
Droop by the height of the twig's start), `Up at Top`
(`leaf_twig_dir_up_top`, added to the twig Direction's Up weight);
Leaves → `Size at Top` (`leaf_card_scale_top`, multiplies the card
size; card-only).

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

## Skeleton editing aids (tree_skeleton_view.py)

- **Clear Skeleton View** (Skeleton tab, `skel_view_show` / `_dim` /
  `_width`): a POST_VIEW draw handler (key
  `arantools_skeleton_overlay` in `driver_namespace`) draws the skeleton
  in Edit Mode with no depth test, after the scene: optional dim quad
  over the viewport, then thick edges coloured by `branch_depth` (knob
  red, twister cyan), selection orange, active white, root green,
  vertices with a multiplier get a yellow (radius) / purple (twist)
  halo. Blender's own edit overlay is under the dim, so the handler
  draws the selection itself. **Edit** button = `tree_edit_skeleton`.
  Everything is camera-facing TRIANGLES in world space (numpy:
  `_draw_tubes` strips, `_draw_discs` round fans): the half-width is a
  WORLD size (skeleton bbox diagonal × 0.0012 × Thickness) so edges thin
  out with distance like tubes, clamped to a minimum in pixels
  (`_radius`, `_View.px_per_unit`); outlines add pixels. He asked for
  tubes + round points instead of fixed-pixel lines / square points.
- **Push In / Out** (`tree_push_view`): modal, moves the selected verts
  along the view's forward axis; mouse X drag (≈1:1 at the selection's
  depth), Shift slow, Ctrl 0.1 steps, typed value; works from the
  sidebar (finds the WINDOW region). Redo re-applies `distance` along
  the stored `direction`.
- **Radius × / Twist ×** per vertex: POINT FLOAT
  `arantools_radius_mul` / `arantools_twist_mul`, stored as
  multiplier − 1 (unset / new verts = ×1). WindowManager get/set props
  `arantools_vert_radius_mul` / `_twist_mul` read the active vertex and
  write all selected. `bake_skeleton` multiplies the radius after the
  taper; children inherit from the radius BEFORE the multiplier (a
  bulge stays local). The generator interpolates Twist × by `branch_t`
  along the branch and integrates the twist angle (only when Wood →
  Twist ≠ 0). Both are in the watcher signature.

## Root vertex (sticky)

The root vertex (trunk base) is stored as a mesh custom property
`mesh["arantools_root_vert"]` — a single integer index. Setup reads only
this; it never looks at the current selection. Designate via "Set Root
From Selection"; clear via the X button. The Select Root button
selects-and-frames the stored vertex from anywhere.

This was a deliberate UX decision after an earlier iteration that read
the selected vertex — that forced the artist to re-select before every
re-bake, which is annoying once the skeleton is large.

**Indices shift**: deleting / dissolving skeleton vertices renumbers them
and the stored index then names another vertex (AutumnTree: a root's end
became the trunk base). `bake_skeleton` records the index it used
(`mesh["arantools_root_baked"]`); `_resolve_root` asks
`tree_branch.moved_root_index`: if the stored index is still the baked
one but the `is_root` attribute (which follows its vertex) flags exactly
one OTHER vertex, the root moves there.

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
- **Guides are connected like Auto-Rig Pro's reference bones**
  (`core._link_guides`, called by `sync_guides`; `_spec(connect=…)`): guides
  marked `connect` and torso joints (spine, neck on the spine) are connected
  (one joint moves both bones, the placed joint is kept); fingers on the hand
  and feathers are not. A part's first guide hangs from its parent part's
  guide (`Module.parent_guide`). Older rigs' loose chain guides
  (`_CHAIN_GUIDES`) are repaired by splitting each gap half way.
  (v0.2.18 had its own `_join` version; the live folder's later rewrite
  replaced it on Dec 22 2026.)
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
  them. ONE tool open per section (he asked): a tile click opens that tool and
  closes the others of the section, a second click closes it; the flags stay
  when the section changes, so each section shows its last used tool again. A section of
  one tool, or of small tools only, is drawn open without tiles. The open
  flag is still `Scene.arantools_open_<tool id>` (every tool has one now).
- **Icons**: PNGs in `icons/`, written by `icons/src/make_icons.py` and
  rendered by `icons/src/render_icons.js` (dev only, not shipped). Names:
  `sec_<section id lower>`, `<tool id>`, `a_<shared action>`. A new tool
  needs an icon named after its id, else it falls back to its built-in icon.
  Always go through `ui_kit.ikw(name, fallback)` so a missing icon degrades
  to Blender's. Button icons stay about 16-20 px whatever the button size:
  big clickable picture tiles are not possible in a panel.
- **Icons inside the tools**: `draw_tool` wraps the layout in
  `ui_kit.IconLayout`, which swaps every stock icon a tool asks for
  (`icon='MESH_DATA'`, and the item icons of an expanded enum, redrawn as
  `prop_enum` buttons) for `icons/b_<stock name lower>.png` when it exists.
  Tools keep writing Blender's names; to restyle one, draw `b_<name>` in
  make_icons.py (`INNER`). `_KEEP` lists stock icons left alone (fold arrows,
  check boxes). Don't type-check layouts (`isinstance(layout, UILayout)`) in
  tool code: it gets the wrapper.
- **Shared pieces** in `ui_kit`: `tool_header`, `chips` ("what is missing"
  row), `primary` (main button, one height everywhere: `PRIMARY_SCALE`).
  Tools are being moved onto them section by section; a tool's settings and
  operators never change in that work, only its draw code. Plan and status:
  the "Aran Tools: icon based UI evaluation" doc.
