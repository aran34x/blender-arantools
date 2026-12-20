# Color Clusters export

Select the skeleton and open **Leaves → Color Clusters**. This defaults
on for names starting with AutumnTree. Use Material Preview to see the
result. Recalculate older trees once to record the original skeleton
branch for each card. Until then, the closest
non-root skeleton segment supplies the branch.

Each hand-drawn branch receives a seeded value. All forks, virtual fans
and crossed quads inherit that value. Patch Variation adds smooth spatial
noise per card. In By Branch mode, zero patch variation gives every card
on the same branch the same colour. Height, X, Y and Radial modes mix a
spatial gradient with branch colours using Spatial Influence.

Gradient Width controls the transition range. Gradient Offset shifts the
sample toward either end of the palette. Middle Stop moves the center
swatch. Choose Linear, Smooth or Hard Bands and use Reverse to swap the
ends. Patch Offset moves the noise pattern along local X, Y and Z in
fractions of the canopy span. All these adjustments are baked into UV5 U.

## Export

Regenerate LODs after changing the palette or masks. Export the joined
LOD meshes as FBX. Turn on **Custom Properties** to include the optional
`AranAutumn` JSON string with version, UV index, tint strength and three
linear RGB palette stops. The UV data travels independently of metadata.

| Blender layer | Meaning |
|---|---|
| UVMap | Original texture coordinates |
| UVMap1 through UVMap3 | Existing tree wind and pivot encoding |
| UVMap4 | Reserved for the wood sculpt atlas |
| UVMap5 U | Final palette position after variation and bias |
| UVMap5 V | One minus the seeded branch value, before variation or bias |

## Future Unreal material

Use texture coordinate index 5 on the foliage material only. Interpolate
the palette in linear RGB at 0 (red), 0.5 (orange), and 1 (gold) using U.
The Blender preview multiplies this colour by original base colour
luminance plus 0.5 and mixes it with the original using tint strength.
Keep the original opacity and wind inputs. The existing `Attribute` colour
layer carries wind data. `LeafColor` is the Blender preview.

Check V orientation on import against a known branch before using the
secondary mask. A V flip during import recovers the raw branch value.
The primary U mask works independently. Preserve index 5 when generating
lightmap UVs. No Unreal shader or importer changes are included here.
