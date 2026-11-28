# Winterfell assets from Blender

Headless Blender scripts (`blender -b -P`) that bake light, render the sky, bake tiling materials, model the
weirwood, and bake downloaded props, weapons and hands for the Battle of Winterfell (`winterfell/`). Their output is committed under `winterfell/` and loaded by
`winterfell/js/game.js`. The game still builds its world from its own layout constants: collision, the minimap and
`HALL` live in game.js only, and every baked asset is an optional layer over the procedural game. If a file is missing,
the game falls back to what it drew before.

```
./build_all.sh                  # everything, in order (DEVICE=cpu to bake on the CPU, BLENDER=... if not on PATH)
```

or one step at a time, from this folder (`--device cpu|gpu`, default gpu; add `--python-exit-code 1` so Blender
fails on a script error):

| step | command | writes |
|---|---|---|
| dump the world | `node export_world.js` (needs `_site/` built and `npm install` in `../winterfell-e2e`) | `build/world.json` (git-ignored) |
| lightmaps | `blender -b --factory-startup -P bake_lightmaps.py -- build/world.json ../../winterfell/lightmaps` | `lightmaps/{castle,yard,halls}{,-lo}.webp`, `*.uv1`, `manifest.json` |
| sky | `blender -b --factory-startup -P render_sky.py -- build/world.json ../../winterfell/sky` | `sky/sky.webp` (4096×2048), `sky-lo.webp` |
| materials | `blender -b --factory-startup -P bake_materials.py -- ../../winterfell/textures` | `textures/{stone,darkStone}{,-lo,-normal}.webp`, `ice-normal{,-lo}.webp` |
| weirwood | `blender -b --factory-startup -P make_weirwood.py -- ../../winterfell/models` | `models/weirwood{,-lo}.glb` |
| fetch props | `node fetch_polyhaven.js` (Node 18+) | `build/polyhaven/<id>/` (git-ignored) |
| props | `blender -b --factory-startup -P make_props.py -- build/polyhaven ../../winterfell/models/props` | `models/props/props{,-lo}.glb` |
| weapons | `blender -b --factory-startup -P make_weapons.py -- build/polyhaven ../../winterfell/models/weapons` | `models/weapons/weapons{,-lo}.glb` |

Every file has a desktop version and a phone version (`-lo`, half the size, decimated for the model). game.js picks
by quality (`LO` suffix). The service worker precaches both, and skips the desktop files at install on phones. New or
renamed files must go into `PRECACHE_URLS` in `winterfell/sw.js`, and `SW_VERSION` (index.html) and `CACHE_VERSION`
(sw.js) are bumped together. The e2e `assets.spec.js` fails if a baked file is missing from the precache list,
or if any asset fails to load or apply.

Tested with Blender 5.3. Each script is a few minutes at most on a 16-thread CPU (lightmaps about 3.5 min, the
4096 sky about 5 min, materials and weirwood well under a minute).

## GPU or CPU

Each script takes the first Cycles GPU backend that has a device (OptiX, CUDA, HIP, oneAPI, Metal) unless
`--device cpu`. With an integrated GPU, the CPU can be much faster: on a Ryzen with Radeon graphics, HIP baked the halls
lightmap 4.6× slower than the 16-thread CPU. The committed files were baked on the CPU.

## Lightmaps (`bake_lightmaps.py`)

`export_world.js` loads the game in headless Chromium (`?debug=1&q=high&nobake=1`) and calls
`window.__winterfell.bakeDump()`. That dump holds every mesh game.js registers for baking (`addMesh(geo, mat, name)` →
`BAKED[name]`) in world space, plus the braziers and the lights. The bake script rebuilds those meshes triangle for
triangle, unwraps them into one atlas per group (Smart UV Project), and bakes Cycles' diffuse light:

- `sky`: the hemisphere light as a world (radiance = intensity × colour / π above the horizon, the ground colour below), with
  occlusion and bounce from a snow plane under everything.
- `moonI`: the moon's bounce light only. `moonD`: the moon's direct light with its shadows.

Desktop lightmaps hold sky + moonI: the moon stays a dynamic, shadow-mapped light there, because it also lights the
normal maps. Phone lightmaps also hold moonD, since phones have no shadow maps. The halls bake sky only, with the
ceiling made transparent to the sky. That keeps the game's look, where the hemisphere light reaches the halls, and adds
the occlusion of walls and pillars. Fires are not baked: braziers can be lit and put out, and the game lights them
dynamically.

Units (checked with a test scene): Cycles' diffuse light pass is irradiance / π. three.js adds `lightMap ×
lightMapIntensity` to a Lambert surface's irradiance. So the files store irradiance / π × `scale`
(`manifest.json`), and the game sets `lightMapIntensity = π / scale`, times `hemi.intensity / 1.5` so they brighten
with the dawn. In each lightmapped material, game.js cuts the hemisphere light's loop out of the
`lights_fragment_begin` chunk (and the directional light's loop for phone lightmaps). three.js writes light counts into
shaders as text after `onBeforeCompile`, so `#undef` does not work there.

The geometry is not shipped. The lightmap UVs are (`<group>.uv1`: uint16 pairs, one per vertex of each mesh's
non-indexed geometry, in game.js's order). That costs a few kilobytes, where a .glb would duplicate every vertex the
game already builds. `manifest.json` records each mesh's vertex count and a checksum of its positions. If a layout
constant changes, game.js finds the mismatch, warns "lightmap … is stale", and lights that mesh without its lightmap.
Rerun the dump and the bake then.

## Sky (`render_sky.py`)

An equirectangular panorama. Cycles renders a volumetric cloud deck, 1.3–1.7 km up and 48 km across, lit by a sun lamp
from the moon. It renders twice: once lit, and once as transmittance (white seen by camera rays only, no lights).
Stars, the milky band, the moon disc (at `MOON_DIR` from the dump, 2.4° in radius, the size the sky shader brightens)
and its halo are drawn in numpy at full resolution and composited through that transmittance, because the denoiser
would remove stars a pixel wide. The game samples it by view direction: u = 0.75 + atan2(z, x) / 2π, v = 0.5 + asin(y)
/ π (three.js axes; checked with a test render). Its own lower cloud deck drifts over the top.

## Materials (`bake_materials.py`)

Node shaders on a plane: a brick texture whose courses divide the square exactly, with joints warped by noise. The
noise is 4D, sampled round a torus (cos/sin of u and v), so everything tiles. Cycles bakes the colour as emission, so no
lighting gets in, and the tangent-space normals of the bump. The stone keeps the canvas textures' scale (3 m per tile,
4 courses of 3 blocks) and mean brightness. game.js swaps the image inside the existing texture objects as it loads,
so the lightmapped copies of the materials follow. It disposes the texture first, because the GPU copy was allocated
at the canvas's smaller size.

## Weirwood (`make_weirwood.py`)

A skeleton of trunk, six roots, six limbs with forks and a leader becomes a surface through the skin modifier and
subdivision. A dense copy (about 900k vertices) gets the carving: twisting flutes, the face on the +z side (eye hollows
under a heavy brow, a nose ridge, a gaping mouth), and red sap from eyes and mouth as vertex colour. A light copy
(subdivision 3 with the flutes and face displaced in, decimated to about 11k triangles; phones about 5k) gets the dense
copy's colour × ambient occlusion and its normals by selected-to-active baking. The canopy is about 520 alpha-tested
leaf cards (phones 300) using a generated atlas of red five-lobed leaves. game.js loads the .glb with the vendored
GLTFLoader, turns its materials into Lambert ones like the rest of the world, and removes the procedural stand-in. The
collision box (±1.9 m) and `GROVE` are unchanged.

## Props (`fetch_polyhaven.js`, `make_props.py`)

`props.json` lists the props: each names a [Poly Haven](https://polyhaven.com) model (all CC0), optionally a `part`
pattern to keep only some of its objects (one barrel out of a group, three rocks out of a set), triangle budgets for
desktop and phones, and how much snow settles on it. `fetch_polyhaven.js` downloads the 1k glTF of each with its
textures into `build/polyhaven/<id>/`, checks every file against the MD5 the Poly Haven API publishes, and writes a
`source.json` with the name, authors and licence. Downloaded files are data: the script only writes inside each
asset's folder.

`make_props.py` imports each source, decimates a copy to the budget and bakes the source onto it (colour with snow on
upward faces, times ambient occlusion, and tangent normals) into one 512 px tile of a shared atlas (4 tiles across).
Sources with a single material keep their own UVs, rescaled to fill the tile; the others are unwrapped again. It
writes one file with a mesh per prop, named after it: `props.glb` (about 1.6 MB, 2048-wide atlas plus normal map)
and `props-lo.glb` (about 380 KB, decimated further, half-size atlas, no normal map). About 40 s on the CPU.

game.js places props with `prop(name, x, z, ry, scale, y)` in its layout and sets up their collision itself, so the
layout and collision stay in game.js. `loadProps()` merges every placement in each 40 m cell into one mesh (one draw
call per cell), skips cells past the fog, and removes the boxes that stood in for the crates and barrels. To add a
prop: add it to `props.json`, run both scripts, then call `prop()` where it goes.

| prop | Poly Haven model | by |
|---|---|---|
| barrel | Wooden Barrels 01 (one barrel) | James Ray Cock |
| crate | Wooden Crate 02 | James Ray Cock, Jurita Burger |
| crateSmall | Wooden Crate 01 | James Ray Cock |
| bucket | Wooden Bucket 01 | James Ray Cock |
| shield | Kite Shield | Ulan Cabanilla |
| stump | Tree Stump 01 | Rob Tuytel |
| log | Dead Tree Trunk | Rob Tuytel |
| rockA, rockB, rockC | Rock Moss Set 01 (three of its rocks) | Kless Gyzen |

All CC0, so no credit is required; it is given here anyway.

## Weapons and hands (`make_weapons.py`)

`weapons.json` lists the first-person weapons and hands. The longsword is Poly Haven's Antique Estoc (James Ray Cock,
Ulan Cabanilla), the arakh its Wooden Handle Saber (Ulan Cabanilla) and the dragonglass dagger the hilt of its Ornate
Medieval Dagger (Sofia Pahaoja), all CC0 and fetched with the props. Each is centred on the point where the hand
closes, scaled and turned to fit, and decimated, keeping its UVs; the dagger's blade becomes a separate mesh,
`daggerBlade`, which the game draws in its dragonglass material. The script models the rest:

- the spear: an ash shaft with a leather-wrapped grip, an iron socket and butt, and a leaf blade with a midrib;
- the torch: a rough-hewn shaft and a head of pitch-soaked cloth, charred at the top and bound with cord;
- the bow: yew limbs on game.js's bow profile (`BOW_TIP`), a leather grip and horn nocks, in the bow's own units;
- the hands, gloved: each finger is a jointed chain whose phalanges lie tangent to the grip, so the hand really
  closes round it, with a thumb wrapping the other way. A skin modifier gives them volume, and they are fused with a
  rounded palm and the wrist by voxel remeshing. A cuff, a bracer with three straps and a wool sleeve go up the
  forearm. `fist` closes round a 21 mm grip (sword, spear, torch, bow) and `fistSmall` round 15 mm (dagger, arakh).
  `drawHand` hooks the first two fingers round the bowstring either side of the arrow, and is placed so the string
  runs up its y axis.

Everything bakes like the props, plus roughness and metalness, into a 3×3 atlas of 512 px tiles: `weapons.glb`
(about 1.5 MB: colour, normal and metal/roughness maps) and `weapons-lo.glb` (about 500 KB, decimated, maps at half
size, no normal map). Meshes are in each weapon's frame: metres, grip at the origin, blade up, player behind (+z).
The sword and arakh carry `flames` (points down the blade) in their glTF extras for the game's fire. game.js's
`loadWeapons()` swaps the meshes in, places the hands (`HANDS`) and sets each weapon's view scale (`WEAPON_SCALE`).
About 50 s on the CPU.

## Not done

- No mesh compression. `gltfpack` (meshopt) could not be installed in the session that built this, so the .glb files
  are plain (geometry plus WebP textures, `EXT_texture_webp`), and the unused meshopt decoder was not vendored.
- The braziers, banners, tables and figures are still game.js's procedural models. The weirwood, the first-person
  weapons and hands were remodelled, and the crates, barrels, shields, stumps, logs and rocks come from Poly Haven.
  The nocked arrow and the allies' weapons are still procedural. Poly Haven's pines were too heavy for the
  forest (hundreds of thousands of triangles each), so the trees stay procedural.
