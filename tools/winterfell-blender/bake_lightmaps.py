"""Bake lightmaps for Winterfell's static stone, headless:

    blender -b --factory-startup -P bake_lightmaps.py -- build/world.json ../../winterfell/lightmaps [--quality 1] [--only castle,halls]

world.json comes from export_world.js: every BAKED mesh exactly as game.js builds it, the braziers, and the lights. The game
keeps building its own geometry from its layout constants; this script only adds light to it. For each group it writes:

  <group>.webp      the high-quality lightmap (sRGB-encoded irradiance / pi, times `scale`)
  <group>-lo.webp   the phone lightmap, half the size
  <group>.uv1       the lightmap UVs, uint16 pairs (0..65535 = 0..1), one per vertex of each mesh's non-indexed
                    geometry, in the order game.js emits them
  manifest.json     per group: the scale, which lights each variant contains, and per mesh its vertex count and a
                    position checksum, so the game can tell when its geometry no longer matches the bake

Light units (checked with a test scene: a sun of strength 1 bakes to 1/pi, a 1 W point light at 1 m to 1/(4 pi^2), a
white world of strength 1 to 1): Cycles' diffuse light pass is irradiance / pi, and three.js lights a Lambert surface with
irradiance * albedo / pi, where its lightMap texel times lightMapIntensity is added to the irradiance. So the game sets
lightMapIntensity = pi / scale.

  HemisphereLight(sky, ground, I)  ->  world radiance I * sky / pi above the horizon, I * ground / pi below
  DirectionalLight(color, I)       ->  sun of strength I in that colour

What is baked, per group (see GROUPS): `sky` is the hemisphere light with occlusion and bounce from the snow, `moonI` is
the moon's bounce light only, `moonD` the moon's direct light with its shadows. The high-quality game keeps the moon as a
dynamic, shadow-mapped light (it lights the normal maps), so its lightmap holds sky + moonI; phones have no shadow maps, so
theirs adds moonD and the game strips the directional light from those materials. Fires are not baked: the braziers can
be lit and put out, and the game lights them dynamically.
"""
import json
import math
import os
import sys
import time

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wf_common import b, log as _log, save_webp, script_args, setup_cycles, srgb_to_linear, use_nodes  # noqa: E402

pos, opt = script_args()
WORLD = os.path.abspath(pos[0] if pos else 'build/world.json')
OUT = os.path.abspath(pos[1] if len(pos) > 1 else '../../winterfell/lightmaps')
QUALITY = float(opt.get('quality', 1))
ONLY = set(opt['only'].split(',')) if 'only' in opt else None
DEVICE = opt.get('device', 'GPU')     # GPU (the first of OptiX, CUDA, HIP, oneAPI, Metal with a device) or CPU

# Lightmap groups: meshes that share one atlas. size is the high-quality atlas; phones get half.
#   hq/lq: which baked components each variant sums. The game strips the hemisphere light from every lightmapped
#   material, and the directional light too where the variant contains moonD.
#   no_shadow: meshes that do not block the sky in this bake (the halls' ceiling: the game's hemisphere light reaches
#   the halls as if it were open, and the bake keeps that look while adding the occlusion of walls and pillars).
GROUPS = {
    'castle': dict(meshes=['castle-stone', 'castle-dark', 'castle-roof', 'keep-porch'], size=2048,
                   hq=['sky', 'moonI'], lq=['sky', 'moonI', 'moonD']),
    'yard': dict(meshes=['yard'], size=1024, hq=['sky', 'moonI'], lq=['sky', 'moonI', 'moonD']),
    'halls': dict(meshes=['halls-walls', 'halls-floor', 'halls-ceiling', 'halls-wood', 'halls-lintels'], size=2048,
                  hq=['sky'], lq=['sky'], no_shadow=['halls-ceiling']),
}
SCALE = 1.6          # stored value = irradiance / pi * SCALE; the brightest open snow-lit stone is about 0.5 before scaling
SAMPLES = dict(sky=384, moonI=192, moonD=48)
BLUR = dict(sky=1.2, moonI=2.0, moonD=0.0)   # px; the indirect parts are smooth, the moon's shadows are not
# Mean linear value of each texture the game uses (bake_materials.py prints it), times the material colour, gives the
# albedo for bounce light.
TEX_MEAN = dict(stone=0.22, darkStone=0.105, mud=0.3, floor=0.35, wood=0.3)
SNOW_ALBEDO = (0.62, 0.66, 0.72)


def log(*a):
    _log('bake', *a)


def setup_scene():
    sc = setup_cycles(DEVICE, 'bake')
    sc.cycles.use_denoising = False
    sc.cycles.max_bounces = 4
    sc.cycles.diffuse_bounces = 3
    sc.cycles.glossy_bounces = 0
    sc.cycles.transmission_bounces = 0
    sc.cycles.caustics_reflective = sc.cycles.caustics_refractive = False
    sc.render.bake.target = 'IMAGE_TEXTURES'
    return sc


def make_world(sc, hemi):
    w = bpy.data.worlds.new('night')
    sc.world = w
    use_nodes(w)
    nt = w.node_tree
    nt.nodes.clear()
    k = hemi['intensity'] / math.pi
    coord = nt.nodes.new('ShaderNodeTexCoord')
    sep = nt.nodes.new('ShaderNodeSeparateXYZ')
    up = nt.nodes.new('ShaderNodeMath')
    up.operation = 'GREATER_THAN'
    up.inputs[1].default_value = 0.0
    mix = nt.nodes.new('ShaderNodeMix')
    mix.data_type = 'RGBA'
    mix.inputs['A'].default_value = (*[c * k for c in hemi['ground']], 1)
    mix.inputs['B'].default_value = (*[c * k for c in hemi['sky']], 1)
    bg = nt.nodes.new('ShaderNodeBackground')
    out = nt.nodes.new('ShaderNodeOutputWorld')
    nt.links.new(coord.outputs['Generated'], sep.inputs[0])
    nt.links.new(sep.outputs['Z'], up.inputs[0])
    nt.links.new(up.outputs[0], mix.inputs['Factor'])
    nt.links.new(mix.outputs['Result'], bg.inputs['Color'])
    nt.links.new(bg.outputs[0], out.inputs[0])
    return bg


def diffuse_material(name, rgb, emission=None):
    m = bpy.data.materials.new(name)
    use_nodes(m)
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    if emission:
        sh = nt.nodes.new('ShaderNodeEmission')
        sh.inputs['Color'].default_value = (*emission[0], 1)
        sh.inputs['Strength'].default_value = emission[1]
    else:
        sh = nt.nodes.new('ShaderNodeBsdfDiffuse')
        sh.inputs['Color'].default_value = (*rgb, 1)
    nt.links.new(sh.outputs[0], out.inputs['Surface'])
    return m


def build_mesh(name, d):
    """A Blender mesh whose face k is the dump's triangle k, so loop 3k+j is the dump's vertex 3k+j. Vertices at the
    same position are shared so that the unwrap sees connected surfaces; the game's normals become custom normals."""
    pos = np.asarray(d['position'], np.float64).reshape(-1, 3)
    nrm = np.asarray(d['normal'], np.float64).reshape(-1, 3)
    n = len(pos)
    keys = np.round(pos * 1000).astype(np.int64)
    _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    verts = [b(p) for p in pos[first]]
    faces = []
    for k in range(n // 3):
        f = inverse[3 * k:3 * k + 3].tolist()
        if len(set(f)) < 3:            # collapsed by the merge: give it its own vertices
            f = []
            for j in range(3):
                verts.append(b(pos[3 * k + j]))
                f.append(len(verts) - 1)
        faces.append(f)
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    assert len(me.loops) == n, f'{name}: {len(me.loops)} loops for {n} vertices'
    me.shade_smooth()
    try:
        me.normals_split_custom_set([b(v) for v in nrm])
    except (AttributeError, RuntimeError) as e:
        log(name, 'custom normals unavailable:', e)
    me.uv_layers.new(name='lightmap')
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def checksum(d):
    p = np.asarray(d['position'], np.float64)
    return round(float(np.abs(p).sum()), 1)


def unwrap(obs, size):
    bpy.ops.object.select_all(action='DESELECT')
    for o in obs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = obs[0]
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    margin = 5.0 / size
    try:
        bpy.ops.uv.smart_project(angle_limit=math.radians(60), island_margin=margin, area_weight=0.0,
                                 correct_aspect=True, scale_to_bounds=False, margin_method='FRACTION')
    except TypeError:
        bpy.ops.uv.smart_project(angle_limit=math.radians(60), island_margin=margin)
    try:
        bpy.ops.uv.pack_islands(rotate=True, margin_method='FRACTION', margin=margin, shape_method='AABB')
    except Exception as e:      # older or newer API: smart_project's own packing is still valid
        log('pack_islands skipped:', e)
    bpy.ops.object.mode_set(mode='OBJECT')


def gauss_masked(img, mask, sigma):
    if sigma <= 0:
        return img
    r = int(math.ceil(sigma * 2.5))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    num = img * mask[..., None]
    den = mask.astype(np.float32)
    for axis in (0, 1):
        pad = [(0, 0)] * 3
        pad[axis] = (r, r)
        pn = np.pad(num, pad, mode='edge')
        pd = np.pad(den, pad[:2], mode='edge')
        acc_n = np.zeros_like(num)
        acc_d = np.zeros_like(den)
        for i, w in enumerate(k):
            sl = [slice(None)] * 2
            sl[axis] = slice(i, i + img.shape[axis])
            acc_n += w * pn[tuple(sl)]
            acc_d += w * pd[tuple(sl)]
        num, den = acc_n, acc_d
    out = num / np.maximum(den, 1e-6)[..., None]
    return np.where(mask[..., None] > 0, out, img)


def downscale(rgb, mask):
    h, w = mask.shape
    m = mask.reshape(h // 2, 2, w // 2, 2).astype(np.float32)
    s = (rgb * mask[..., None]).reshape(h // 2, 2, w // 2, 2, 3).sum(axis=(1, 3))
    c = m.sum(axis=(1, 3))
    plain = rgb.reshape(h // 2, 2, w // 2, 2, 3).mean(axis=(1, 3))
    return np.where(c[..., None] > 0, s / np.maximum(c, 1e-6)[..., None], plain)


def main():
    t0 = time.time()
    world = json.load(open(WORLD))
    sc = setup_scene()
    bg = make_world(sc, world['hemi'])

    sun = bpy.data.objects.new('moon', bpy.data.lights.new('moon', 'SUN'))
    sun.data.color = world['moon']['color']
    sun.data.energy = world['moon']['intensity']
    sun.data.angle = math.radians(1.5)
    sun.rotation_euler = Vector(b(world['moon']['dir'])).to_track_quat('Z', 'Y').to_euler()
    sc.collection.objects.link(sun)

    # Snow under everything, for the bounce light the game's hemisphere light cannot give.
    bpy.ops.mesh.primitive_plane_add(size=1, location=(80, -80, -0.03))
    snow = bpy.context.active_object
    snow.scale = (700, 700, 1)
    snow.data.materials.append(diffuse_material('snow', SNOW_ALBEDO))

    obs = {}
    for name, d in world['meshes'].items():
        ob = build_mesh(name, d)
        col = srgb_to_linear([int(d['color'][i:i + 2], 16) / 255 for i in (0, 2, 4)])
        if d['emissive']:
            mat = diffuse_material(name, None, emission=((1.0, 0.45, 0.14), 2.0))
        else:
            mat = diffuse_material(name, tuple(col * TEX_MEAN.get(d['map'], 1.0)))
        ob.data.materials.append(mat)
        obs[name] = ob
    log(f'scene built in {time.time() - t0:.1f}s')

    os.makedirs(OUT, exist_ok=True)
    man_path = os.path.join(OUT, 'manifest.json')
    manifest = json.load(open(man_path)) if os.path.exists(man_path) else {}
    manifest.update(scale=SCALE, groups=manifest.get('groups', {}))

    for gname, g in GROUPS.items():
        if ONLY and gname not in ONLY:
            continue
        tg = time.time()
        size = g['size']
        gobs = [obs[n] for n in g['meshes'] if n in obs]
        unwrap(gobs, size)
        log(gname, f'unwrapped in {time.time() - tg:.1f}s')

        for o in g.get('no_shadow', []):
            obs[o].visible_shadow = False
        comps = {}
        for comp in sorted(set(g['hq']) | set(g['lq'])):
            img = bpy.data.images.new(f'{gname}-{comp}', size, size, alpha=True, float_buffer=True)
            img.generated_color = (0, 0, 0, 0)
            for o in gobs:
                nt = o.active_material.node_tree
                tn = nt.nodes.get('bake') or nt.nodes.new('ShaderNodeTexImage')
                tn.name = 'bake'
                tn.image = img
                nt.nodes.active = tn
            bg.inputs['Strength'].default_value = 1.0 if comp == 'sky' else 0.0
            sun.hide_render = comp == 'sky'
            sc.cycles.samples = max(8, int(SAMPLES[comp] * QUALITY))
            bpy.ops.object.select_all(action='DESELECT')
            for o in gobs:
                o.select_set(True)
            bpy.context.view_layer.objects.active = gobs[0]
            tc = time.time()
            bpy.ops.object.bake(type='DIFFUSE', pass_filter={'DIRECT'} if comp == 'moonD' else
                                {'INDIRECT'} if comp == 'moonI' else {'DIRECT', 'INDIRECT'},
                                margin=6, margin_type='EXTEND', use_clear=False)
            px = np.empty(size * size * 4, np.float32)
            img.pixels.foreach_get(px)
            px = px.reshape(size, size, 4)
            comps[comp] = px
            log(gname, comp, f'{sc.cycles.samples} samples, {time.time() - tc:.1f}s')
            bpy.data.images.remove(img)
        for o in g.get('no_shadow', []):
            obs[o].visible_shadow = True

        mask = comps[next(iter(comps))][..., 3] > 0.5
        clean = {c: gauss_masked(v[..., :3], mask, BLUR[c]) for c, v in comps.items()}
        hq = sum(clean[c] for c in g['hq']) * SCALE
        lq = sum(clean[c] for c in g['lq']) * SCALE
        save_webp(os.path.join(OUT, f'{gname}.webp'), hq)
        save_webp(os.path.join(OUT, f'{gname}-lo.webp'), downscale(lq, mask))
        log(gname, 'coverage', f'{mask.mean() * 100:.0f}%', 'peak', f'{hq.max():.2f}', 'mean', f'{hq[mask].mean():.3f}')

        # Lightmap UVs in the dump's vertex order, quantised to uint16.
        meshes = []
        with open(os.path.join(OUT, f'{gname}.uv1'), 'wb') as f:
            for o in gobs:
                uv = np.empty(len(o.data.loops) * 2, np.float32)
                o.data.uv_layers['lightmap'].data.foreach_get('uv', uv)
                f.write(np.round(np.clip(uv, 0, 1) * 65535).astype('<u2').tobytes())
                d = world['meshes'][o.name]
                meshes.append([o.name, len(o.data.loops), checksum(d)])
        manifest['groups'][gname] = dict(size=size, hq=g['hq'], lq=g['lq'], meshes=meshes)
        log(gname, f'done in {time.time() - tg:.1f}s')

    with open(man_path, 'w') as f:
        json.dump(manifest, f, indent=1)
    log(f'all done in {time.time() - t0:.1f}s ->', OUT)


main()
