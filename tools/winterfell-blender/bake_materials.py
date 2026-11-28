"""Bake Winterfell's tiling materials from procedural Blender shaders, headless:

    blender -b --factory-startup -P bake_materials.py -- ../../winterfell/textures [--only stone,ice] [--device cpu]

For each material a 3 m (stone) or 1 m (ice) square plane carries a node shader; Cycles bakes its colour (emission
pass, so lighting stays out of it) and the tangent-space normals of its bump, and the script writes
<name>.webp / <name>-normal.webp at full size and -lo variants of what phones use at half (phones draw the
stone without normal maps). Every pattern tiles: the masonry is a brick
texture whose courses divide the square exactly, and the noise is 4D noise sampled round a torus
(cos/sin of u and of v), which repeats in both directions.

  stone      the castle's pale ashlar: courses of 0.75 m, blocks about 1 m long, frost in the joints   (game: `stone`)
  darkStone  the towers' and walls' weathered dark stone, larger blocks, water streaks              (game: `darkStone`)
  ice        frost-cracked ice for the White Walkers' blade: normals only

The game multiplies these by the material colours it already has, so they are near neutral, with the same mean
brightness as the canvas textures they replace (textures.js), which stay as the fallback.
"""
import math
import os
import sys
import time

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wf_common import box_down, image_array, link, log, node, save_webp, save_webp_raw, script_args, setup_cycles, use_nodes  # noqa: E402

pos, opt = script_args()
OUT = os.path.abspath(pos[0] if pos else '../../winterfell/textures')
ONLY = set(opt['only'].split(',')) if 'only' in opt else None
DEVICE = opt.get('device', 'GPU')


class Graph:
    """Small wrapper to write node maths as expressions."""

    def __init__(self, nt):
        self.nt = nt

    def n(self, kind, **kw):
        return node(self.nt, kind, **kw)

    def math(self, op, a, b_=None, c=None):
        m = self.n('ShaderNodeMath', _operation=op)
        for i, v in enumerate((a, b_, c)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                m.inputs[i].default_value = v
            else:
                self.nt.links.new(v, m.inputs[i])
        return m.outputs[0]

    def noise(self, vec, w, scale, detail=6.0, rough=0.55, dist=0.0):
        t = self.n('ShaderNodeTexNoise', Scale=scale, Detail=detail, Roughness=rough, Distortion=dist)
        t.noise_dimensions = '4D'
        self.nt.links.new(vec, t.inputs['Vector'])
        self.nt.links.new(w, t.inputs['W'])
        return t.outputs['Fac']

    def ramp(self, x, a, b_, lo=0.0, hi=1.0):
        m = self.n('ShaderNodeMapRange', **{'From Min': a, 'From Max': b_, 'To Min': lo, 'To Max': hi})
        self.nt.links.new(x, m.inputs['Value'])
        return m.outputs['Result']

    def mix_rgb(self, fac, a, b_):
        m = self.n('ShaderNodeMix', _data_type='RGBA')
        for k, v in (('Factor', fac), ('A', a), ('B', b_)):
            if isinstance(v, (tuple, list)):
                m.inputs[k].default_value = (*v, 1) if len(v) == 3 else v
            elif isinstance(v, (int, float)):
                m.inputs[k].default_value = v
            else:
                self.nt.links.new(v, m.inputs[k])
        return m.outputs['Result']

    def torus(self, offset=0.0):
        """A point on a torus for each UV: (cos 2pi u, sin 2pi u, cos 2pi v) and W = sin 2pi v; noise of it tiles."""
        tc = self.n('ShaderNodeTexCoord')
        sep = self.n('ShaderNodeSeparateXYZ')
        self.nt.links.new(tc.outputs['UV'], sep.inputs[0])
        tau = 2 * math.pi
        au = self.math('MULTIPLY', sep.outputs['X'], tau)
        av = self.math('MULTIPLY', sep.outputs['Y'], tau)
        comb = self.n('ShaderNodeCombineXYZ')
        self.nt.links.new(self.math('ADD', self.math('COSINE', au), offset), comb.inputs[0])
        self.nt.links.new(self.math('SINE', au), comb.inputs[1])
        self.nt.links.new(self.math('COSINE', av), comb.inputs[2])
        return comb.outputs[0], self.math('SINE', av), tc.outputs['UV']


def masonry(g, *, base, mortar, rows, cols, mortar_w, tone, frost, streak, lichen, seed):
    '''Colour and height (0..1) of ashlar courses; returns (color socket, height socket).
    (4D noise with detail clusters round 0.5, about +-0.1, hence the narrow ramps.)'''
    vec, w, uv = g.torus(seed)
    # Joints wander: the brick lookup is pushed about by a tiling noise, so no course is ruler-straight.
    wn = g.n('ShaderNodeTexNoise', Scale=4.0, Detail=3.0, Roughness=0.5)
    wn.noise_dimensions = '4D'
    g.nt.links.new(vec, wn.inputs['Vector'])
    g.nt.links.new(w, wn.inputs['W'])
    off = g.n('ShaderNodeVectorMath', _operation='MULTIPLY_ADD')
    off.inputs[1].default_value = (0.022, 0.022, 0.0)
    off.inputs[2].default_value = (-0.011, -0.011, 0.0)
    g.nt.links.new(wn.outputs['Color'], off.inputs[0])
    wuv = g.n('ShaderNodeVectorMath', _operation='ADD')
    g.nt.links.new(uv, wuv.inputs[0])
    g.nt.links.new(off.outputs[0], wuv.inputs[1])
    br = g.n('ShaderNodeTexBrick', Scale=1.0, **{'Mortar Size': mortar_w, 'Mortar Smooth': 0.7, 'Bias': 0.0,
                                                  'Brick Width': 1.0 / cols, 'Row Height': 1.0 / rows})
    br.offset = 0.5
    br.offset_frequency = 2
    br.squash = 1.0
    br.squash_frequency = 1
    br.inputs['Color1'].default_value = (1, 1, 1, 1)
    br.inputs['Color2'].default_value = (1 - tone, 1 - tone, 1 - tone, 1)
    br.inputs['Mortar'].default_value = (0, 0, 0, 1)
    g.nt.links.new(wuv.outputs[0], br.inputs['Vector'])
    joint = br.outputs['Fac']                      # 1 in the mortar, falling off over the rounded arris
    tone_v = g.n('ShaderNodeSeparateColor')
    g.nt.links.new(br.outputs['Color'], tone_v.inputs[0])
    tone_v = tone_v.outputs['Red']                 # per-block brightness, 1 - tone .. 1
    coarse = g.noise(vec, w, 3.0, detail=5.0, rough=0.55, dist=0.4)
    mid = g.noise(vec, w, 9.0, detail=5.0, rough=0.55)
    fine = g.noise(vec, w, 30.0, detail=6.0, rough=0.65)
    stain = g.ramp(g.noise(vec, w, 1.6, detail=4.0, rough=0.5), 0.47, 0.6)
    # Chips: the noise bites into the arrises here and there.
    chip = g.math('MULTIPLY', g.ramp(mid, 0.52, 0.6), g.ramp(joint, 0.0, 0.5))
    edge = g.math('MINIMUM', g.math('ADD', joint, chip), 1.0)
    # Hairline cracks: Voronoi cell edges, only where a mask lets them through.
    vor = g.n('ShaderNodeTexVoronoi', Scale=2.5, Randomness=1.0)
    vor.voronoi_dimensions = '4D'
    vor.feature = 'DISTANCE_TO_EDGE'
    g.nt.links.new(vec, vor.inputs['Vector'])
    g.nt.links.new(w, vor.inputs['W'])
    crack = g.math('MULTIPLY', g.ramp(vor.outputs['Distance'], 0.012, 0.0), g.ramp(mid, 0.5, 0.56))
    pillow = g.math('SUBTRACT', 1.0, edge)
    surf = g.math('ADD', g.math('MULTIPLY', g.ramp(coarse, 0.38, 0.62), 0.6), g.math('MULTIPLY', g.ramp(fine, 0.35, 0.65), 0.4))
    h = g.math('SUBTRACT', g.math('ADD', g.math('MULTIPLY', pillow, 0.65), g.math('MULTIPLY', surf, 0.35)), g.math('MULTIPLY', crack, 0.25))
    # Colour: block tone, grain and blotches, stains; dark mortar and cracks; then frost, lichen, streaks.
    k = g.math('MULTIPLY', g.math('MULTIPLY', g.ramp(fine, 0.38, 0.62, 0.78, 1.18), g.ramp(coarse, 0.4, 0.6, 0.84, 1.12)), tone_v)
    k = g.math('MULTIPLY', k, g.ramp(stain, 0.0, 1.0, 1.0, 0.72))
    k = g.math('MULTIPLY', k, g.math('SUBTRACT', 1.0, g.math('MULTIPLY', crack, 0.6)))
    comb = g.n('ShaderNodeCombineColor')
    for i, c in enumerate(base):
        g.nt.links.new(g.math('MULTIPLY', k, c), comb.inputs[i])
    col = comb.outputs[0]
    col = g.mix_rgb(g.math('MULTIPLY', chip, 0.5), col, tuple(c * 1.25 for c in base))       # fresh pale stone in the chips
    # arrises darken towards the joint, as weathering and shadow collect there; then the mortar itself
    col = g.mix_rgb(g.math('MULTIPLY', g.ramp(joint, 0.0, 0.5), 0.6), col, tuple(c * 0.3 for c in base))
    col = g.mix_rgb(g.ramp(joint, 0.45, 0.9), col, mortar)
    if lichen:
        lz = g.ramp(g.noise(vec, w, 6.0, detail=6.0, rough=0.6), 0.55, 0.62)
        col = g.mix_rgb(g.math('MULTIPLY', g.math('MULTIPLY', lz, lichen), pillow), col, (0.11, 0.115, 0.075))
    if frost:
        fz = g.math('MULTIPLY', g.ramp(g.noise(vec, w, 7.0, detail=3.0, rough=0.45), 0.46, 0.56), g.ramp(joint, 0.2, 0.75))
        col = g.mix_rgb(g.math('MULTIPLY', fz, frost), col, (0.5, 0.54, 0.6))
    if streak:
        # dark water streaks running down the face: tiling noise stretched along v
        tc = g.n('ShaderNodeTexCoord')
        sep = g.n('ShaderNodeSeparateXYZ')
        g.nt.links.new(tc.outputs['UV'], sep.inputs[0])
        su = g.math('MULTIPLY', sep.outputs['X'], 2 * math.pi)
        sv = g.math('MULTIPLY', sep.outputs['Y'], 2 * math.pi)
        comb2 = g.n('ShaderNodeCombineXYZ')
        g.nt.links.new(g.math('MULTIPLY', g.math('COSINE', su), 5.0), comb2.inputs[0])
        g.nt.links.new(g.math('MULTIPLY', g.math('SINE', su), 5.0), comb2.inputs[1])
        g.nt.links.new(g.math('MULTIPLY', g.math('COSINE', sv), 0.25), comb2.inputs[2])
        t = g.n('ShaderNodeTexNoise', Scale=1.0, Detail=4.0, Roughness=0.5)
        t.noise_dimensions = '4D'
        g.nt.links.new(comb2.outputs[0], t.inputs['Vector'])
        g.nt.links.new(g.math('MULTIPLY', g.math('SINE', sv), 0.25), t.inputs['W'])
        st = g.ramp(t.outputs['Fac'], 0.52, 0.62)
        col = g.mix_rgb(g.math('MULTIPLY', st, streak), col, tuple(c * 0.45 for c in base))
    return col, h


def ice(g):
    vec, w, uv = g.torus(0.0)
    vor = g.n('ShaderNodeTexVoronoi', Scale=6.0, Randomness=1.0)
    vor.voronoi_dimensions = '4D'
    vor.feature = 'DISTANCE_TO_EDGE'
    g.nt.links.new(vec, vor.inputs['Vector'])
    g.nt.links.new(w, vor.inputs['W'])
    cracks = g.ramp(vor.outputs['Distance'], 0.0, 0.04)
    fine = g.noise(vec, w, 30.0, detail=6.0, rough=0.6)
    swirl = g.noise(vec, w, 4.0, detail=4.0, dist=1.5)
    h = g.math('ADD', g.math('MULTIPLY', cracks, 0.5), g.math('ADD', g.math('MULTIPLY', fine, 0.25), g.math('MULTIPLY', swirl, 0.25)))
    return g.mix_rgb(0.0, (0.5, 0.5, 0.5), (0.5, 0.5, 0.5)), h


MATERIALS = {
    # mean sRGB of the canvas versions: stone [134,133,136], darkStone [93,93,97] (textures.js)
    'stone': dict(size_m=3.0, px=1024, bump=0.035, build=lambda g: masonry(
        g, base=(0.32, 0.315, 0.32), mortar=(0.06, 0.057, 0.056), rows=4, cols=3, mortar_w=0.018, tone=0.5,
        frost=0.55, streak=0.0, lichen=0.6, seed=0.0)),
    'darkStone': dict(size_m=3.0, px=1024, bump=0.045, build=lambda g: masonry(
        g, base=(0.15, 0.15, 0.16), mortar=(0.025, 0.024, 0.025), rows=4, cols=3, mortar_w=0.02, tone=0.5,
        frost=0.3, streak=0.4, lichen=0.3, seed=1.7)),
    'ice': dict(size_m=1.0, px=512, bump=0.01, normal_only=True, build=ice),
}


def bake(sc, name, spec):
    t0 = time.time()
    for o in list(sc.objects):
        bpy.data.objects.remove(o)
    bpy.ops.mesh.primitive_plane_add(size=spec['size_m'])
    ob = bpy.context.active_object
    m = bpy.data.materials.new(name)
    use_nodes(m)
    nt = m.node_tree
    nt.nodes.clear()
    g = Graph(nt)
    col, h = spec['build'](g)
    out = g.n('ShaderNodeOutputMaterial')
    em = g.n('ShaderNodeEmission', Strength=1.0)
    nt.links.new(col, em.inputs['Color'])
    bump = g.n('ShaderNodeBump', Strength=1.0, Distance=spec['bump'])
    nt.links.new(h, bump.inputs['Height'])
    dif = g.n('ShaderNodeBsdfDiffuse')
    nt.links.new(bump.outputs['Normal'], dif.inputs['Normal'])
    ob.data.materials.append(m)
    px = spec['px']
    tn = g.n('ShaderNodeTexImage')
    nt.nodes.active = tn

    def run(kind, surface, **kw):
        nt.links.new(surface, out.inputs['Surface'])
        img = bpy.data.images.new(f'{name}-{kind}', px, px, float_buffer=True)
        tn.image = img
        bpy.ops.object.bake(type=kind, margin=0, **kw)
        a = image_array(img)[..., :3]
        bpy.data.images.remove(img)
        return a

    sc.cycles.samples = 4
    os.makedirs(OUT, exist_ok=True)
    normal = run('NORMAL', dif.outputs[0], normal_space='TANGENT')
    save_webp_raw(os.path.join(OUT, f'{name}-normal.webp'), normal, quality=92)
    if spec.get('normal_only'):      # phones draw the stone without normal maps, but the ice blade keeps one
        save_webp_raw(os.path.join(OUT, f'{name}-normal-lo.webp'), box_down(normal), quality=90)
    if not spec.get('normal_only'):
        color = run('EMIT', em.outputs[0])
        save_webp(os.path.join(OUT, f'{name}.webp'), color, quality=88)
        save_webp(os.path.join(OUT, f'{name}-lo.webp'), box_down(color), quality=86)
        log('materials', name, f'mean {color.mean():.3f}')
    log('materials', name, f'{px}px, {time.time() - t0:.0f}s')


def main():
    sc = setup_cycles(DEVICE, 'materials')
    sc.render.bake.target = 'IMAGE_TEXTURES'
    for name, spec in MATERIALS.items():
        if ONLY and name not in ONLY:
            continue
        bake(sc, name, spec)
    log('materials', 'done ->', OUT)


main()
