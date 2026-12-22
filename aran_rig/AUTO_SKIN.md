# Auto Skin in Aran Rig

Select the rig and open **Aran Tools → Aran Rig → Skin**. The first time you enter Skin, the Meshes list starts with selected meshes, falling back to bound meshes or the meshes used for guide placement. Use **+** and Blender's picker to add a mesh, or use **Add Selected** and **Add Bound** for batches. **−** removes only the highlighted row. The list is saved with each rig.

Check the rows to include and click **Skin Selected Meshes**. Only checked meshes in the current view layer are processed, once each. The garment transfer source is always excluded. Blender Undo restores the previous bind.

## What to try

### Skin Regions

Choose a base method in **Skin**. Under **Skin Regions**, use the Bone field or **Pick Bones** in the viewport. Choose **Add Region** or click a visible region's name to select its mesh. Use Blender's native Edit Mode or Sculpt Mode. Keep the surface closed and avoid self-intersections. Return to Object Mode to refresh the preview. Regions are visible only in Skin.

- The checkbox includes a region in the solve. The eye controls visibility independently.
- **Feather** spreads outward along connected mesh edges from the cut. Enclosed vertices keep all available weight. The default 20% measures one fifth of the shortest half-width. Set zero for a hard boundary.
- **Preview Claim** colors the checked meshes as you drag Feather. Blue indicates a small claim and red indicates full weight. The preview accounts for overlapping regions and protected weights before influence pruning. It shows the region contribution alone. Leave viewport overlays on. The eye can hide the box wire while keeping its preview visible.
- **Skin Selected Meshes** computes the chosen base method, blends all enabled regions into its result and writes the weights once. Overlapping solid interiors split the available weight equally and override exterior feathering. Where only feathers overlap, regions share the correction in proportion to their masks. The strongest mask sets the blend amount. Influence limits and protected weights still apply.
- Outside regions the base result is unchanged. For corrections on a previous bind, choose **Refine Existing**. Refine uses current weights, so repeated applications can accumulate changes. Undo or run a fresh full solve to remove a previously baked correction.

### Other methods

For **Trompa's existing hands**, choose **Refine Existing**, enable **Fingers Only**, and start with **Finger Contrast 2**. Test a fist and a wide spread. Raise contrast if a neighboring digit pulls the skin. Lower it toward 1 if the knuckles look pinched. To redistribute the finger weights from the current rest skeleton instead, use **Surface Geodesic** with **Fingers Only**.

For a **new character**, finish rebuilding the rest skeleton first. Start with **Surface Diffusion**, four influences, and eight iterations. Inspect the shoulders, hips, crotch, fingers, and any long flexible chains. Try **Surface Geodesic** where separate surfaces nearly touch. Check the result in several poses before exporting.

For **clothing joined to the character**, use **Surface Diffusion** with **Prevent Weight Bleed** enabled. On Windows x64 the native solver checks paths through occupied voxels before smoothing along edges. This helps keep hanging chains such as a trunk from pulling nearby clothing. Gaps smaller than a voxel can still disappear. Increase resolution in Advanced if needed. Without the native solver, diffusion uses distance and limb rules alone. For Trompa, try six Smooth Passes and four influences. Check the armpits with the arms raised and the waistband with the legs bent.

For **separate clothes**, select the garment, choose **Garment Transfer**, and use the weighted body as **Source**. Both objects should overlap in their rest shapes. Contact Distance is a fraction of the body's bounding-box diagonal. Close samples stay fixed during interpolation. More iterations spread those samples farther through loose cloth. Zero iterations gives direct nearest-triangle transfer. The source is excluded from writes.

## Methods and local timings before volume protection

Median wall time across three runs per mode in Blender 5.2.3 on this Windows workstation. Each run started with a fresh copy of the saved Trompa mesh, 10,878 vertices and 67 deform bones. Timing includes weight reads, calculation, and writes. File loading and viewport redraw are excluded. The transfer case used matching geometry to verify correspondence. Performance on other meshes will vary.

| Method | Seconds | Use and limits |
|---|---:|---|
| Fast Capsules | 0.152 | Inverse distance to finite bone segments. Useful for a quick first pass. Can bleed across close surfaces. |
| Surface Diffusion | 0.197 | Historical timing without volume protection. The protected solve took about one second in a separate Trompa test at resolution 80 with six smoothing passes. |
| Surface Geodesic | 0.186 | Multi-source shortest paths along mesh edges. Disconnected pieces without seeds retain capsule distances. |
| Voxel Geodesic | 0.213 | Samples a triangle shell, fills the interior, then propagates through 26-neighbor cells. Try 96–128 cells for small gaps. Open shells and sub-voxel details can produce shortcuts. |
| Biharmonic Smoothing | 0.175 | Iterative squared graph Laplacian with nonnegative normalization. A surface approximation with no tetrahedralization. |
| Blender Bone Heat | 0.801 | Blender's Automatic Weights on temporary copies. Empty results cancel the operation. Isolated missing vertices get a reported nearest-bone fallback. |
| Rigid Islands | 0.129 | One winner per connected component. For independent rigid pieces such as buckles. |
| Garment Transfer | 0.215 | Barycentric projection and distance-gated relaxation for loose areas. |
| Refine Existing | 0.090 | Reuses the existing weights. Leaves unweighted vertices alone. |

## Controls

- **Contrast** raises the relative strength of dominant bones. **Finger Contrast** separately sharpens the competition between named digits while retaining the distribution within each digit. Both are neutral at 1. Finger recognition uses common English names including thumb, index, middle, ring, pinky, and little.
- **Fingers Only** reserves the existing total weight of each vertex's finger groups. It cannot create a first hand bind. **Only Selected Bones** uses selected deform bones. **Only Selected Vertices** limits writes while keeping surrounding geometry available to the solver. Locked groups are protected by default. Influence limits apply to writable groups. Protected weights can bring the total count above the cap.
- **Max Influences** and **Remove Below** trim weak weights, followed by normalization. **Replace Amount** blends old and new weights before sharpening and pruning. **Smooth Passes** applies extra edge smoothing. **Falloff** and **Soft Radius** shape distance decay. **Anchor** retains more of the initial solution when increased.
- **Preserve Volume** sets the armature modifier's dual quaternion option. Refine Existing and Fingers Only leave modifier settings alone. Parenting is added only for unparented objects. Existing unrelated groups and modifiers remain in place.
- **Advanced → Pose Refinement** is optional. Try 0.25–0.5 and eight pose pairs. It adjusts the retained influences with a small constrained optimizer using deterministic synthetic rotations. It does not evaluate the animation, IK constraints, or corrective shapes. Check motion visually. The same sampled error decreased from 19.41 to 18.33 on Trompa at strength 0.5 with pruning disabled. That measures the optimization target, not visual quality.

The compiled Windows x64 CPU backend accelerates segment distances and graph filtering with OpenMP. Shortest-path searches use native C++. Surface and voxel geodesics require the bundled DLL. Other methods can use Blender's NumPy installation. No external model, GPU, or network service is required. Each dense solve is limited to 48 million vertex–bone pairs per mesh. Shared mesh data needs a single-user copy. The solver reads base mesh coordinates and the rest bones, so apply any required topology changes first.

## Research and implementation boundaries

- [Baran and Popović, Automatic Rigging and Animation of 3D Characters](https://people.csail.mit.edu/jovan/assets/papers/baran-2007-ara.pdf) gives the heat diffusion background. Blender supplies the bone-heat implementation.
- [Geodesic Voxel Binding for Production Character Meshes](https://diglib.cgv.tugraz.at/items/3d3458d9-bdf2-41c7-8b84-5da16b5cd637) and [A Geodesic Cut-Cell Prior for Neural Skinning, 2026](https://arxiv.org/abs/2608.11272) motivate graph distances. Aran uses a regular voxel grid or mesh edges. It does not construct cut cells or run a neural predictor.
- [Bounded Biharmonic Weights](https://igl.ethz.ch/projects/bbw/) and [Robust Biharmonic Skinning Using Geometric Fields](https://dspace.mit.edu/entities/publication/f791d23e-bc30-431c-8e1d-7351ca4ea674) describe more elaborate optimization approaches. Aran's surface filter does not implement either full solver.
- [SkinCells, revised 2026](https://arxiv.org/abs/2506.14714) motivates explicit influence budgets. Aran prunes discrete weights and does not train a continuous Voronoi field.
- [Robust Skin Weights Transfer via Weight Inpainting](https://doi.org/10.1145/3610543.3626180) motivates separating confident transfers from uncertain regions. The local variant uses nearest triangles, a distance threshold and iterative graph relaxation.
- [Pose-Interpolation Smoothness, 2026](https://arxiv.org/abs/2612.10443) motivates the optional midpoint objective. Aran uses fixed samples, sparse support, a proximity penalty and six projected gradient steps in place of the paper's full training procedure.
