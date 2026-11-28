"""Turn the downloaded Poly Haven props (props.json, fetch_polyhaven.js) into one light game asset, headless:

    blender -b --factory-startup -P make_props.py -- build/polyhaven ../../winterfell/models/props [--device cpu]

For each prop: import the source glTF, keep the parts it names, join them and centre them on the origin in plan
(heights stay as authored, so the ground is at 0). A copy decimated to the prop's triangle budget keeps the source's
UVs (or gets new ones if the source has several materials), and Cycles bakes onto it from the full-detail source: the
colour, with snow settled on upward faces, as emission (no light gets in); the source's normals, normal maps
included; and ambient occlusion, multiplied into the colour.

The props share one atlas, a 512 px square each, so the game can draw every prop in a part of the map with a single
draw call. Writes props.glb (desktop: the colour and normal atlases, a mesh per prop named after it) and props-lo.glb
(phones: meshes decimated further to `trisLo`, the colour atlas at half size, no normal map). Axes are glTF's, y up,
with the source's front (-y in Blender) towards +z.
"""
import json
import math
import os
import re
import sys
import time

import bpy
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wf_common import (box_down, export, gltf_material, image_array, link, log, node, save_webp, save_webp_raw,  # noqa: E402
                       script_args, setup_cycles, tri_count, use_nodes)

HERE = os.path.dirname(os.path.abspath(__file__))
pos, opt = script_args()
SRC = os.path.abspath(pos[0] if pos else os.path.join(HERE, 'build', 'polyhaven'))
OUT = os.path.abspath(pos[1] if len(pos) > 1 else os.path.join(HERE, '..', '..', 'winterfell', 'models', 'props'))
DEVICE = opt.get('device', 'GPU')
BUILD = os.path.join(HERE, 'build', 'props')
PROPS = json.load(open(os.path.join(HERE, 'props.json')))['props']
SNOW = (0.80, 0.84, 0.90)       # linear albedo of settled snow, a little bluer and darker than the ground's
TILE = 512                      # each prop's square in the atlas (phones get the atlas at half size)
INSET = 6 / TILE                # margin kept round each square, against bleeding between props at small mip levels


def inset_image(a):
    """Shrink a TILE-square map by the inset, padding its border with the nearest edge pixels."""
    m = round(INSET * TILE)
    n = TILE - 2 * m
    idx = np.clip((np.arange(n) + 0.5) * TILE / n, 0, TILE - 1).astype(int)
    small = a[idx][:, idx]
    return np.pad(small, ((m, m), (m, m), (0, 0)), mode='edge')


def select(objs, active=None):
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = active or (objs[0] if objs else None)


def load_source(p):
    """Import the source, keep the meshes matching `part`, and join them into one object centred in plan."""
    sc = bpy.context.scene
    before = set(sc.objects)
    bpy.ops.import_scene.gltf(filepath=os.path.join(SRC, p['id'], p['id'] + '.gltf'))
    new = [o for o in sc.objects if o not in before]
    keep = [o for o in new if o.type == 'MESH' and (not p.get('part') or re.search(p['part'], o.name))]
    if not keep:
        raise RuntimeError(f"{p['id']}: no mesh matches {p.get('part')!r}")
    select(keep)
    bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
    for o in new:
        if o not in keep:
            bpy.data.objects.remove(o)
    select(keep)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    if len(keep) > 1:
        bpy.ops.object.join()
    high = bpy.context.view_layer.objects.active
    high.name = 'high'
    co = np.empty(len(high.data.vertices) * 3)
    high.data.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3)
    lo, hi = co.min(0), co.max(0)
    co[:, 0] -= (lo[0] + hi[0]) / 2
    co[:, 1] -= (lo[1] + hi[1]) / 2
    high.data.vertices.foreach_set('co', co.ravel())
    high.data.update()
    return high, float(np.linalg.norm(hi - lo))


def bake_shaders(high, snow, size):
    """Give each source material three outputs to switch between: colour (with snow) as emission, the original
    BSDF (for its normals), and ambient occlusion as emission."""
    outs = []
    for m in high.data.materials:
        nt = m.node_tree
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        out = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
        base = bsdf.inputs['Base Color']
        col = base.links[0].from_socket if base.links else None
        rgb = node(nt, 'ShaderNodeRGB')
        rgb.outputs[0].default_value = tuple(base.default_value)
        col = col or rgb.outputs[0]
        if snow > 0:
            # Snow lies where the surface faces up, broken up by noise; steeper faces catch less.
            geo = node(nt, 'ShaderNodeNewGeometry')
            sep = node(nt, 'ShaderNodeSeparateXYZ')
            link(nt, (geo, 'Normal'), (sep, 0))
            tc = node(nt, 'ShaderNodeTexCoord')
            nz = node(nt, 'ShaderNodeTexNoise', Scale=6.0 / max(size, 0.3), Detail=4.0)
            link(nt, (tc, 'Object'), (nz, 'Vector'))
            m1 = node(nt, 'ShaderNodeMath', _operation='SUBTRACT', _use_clamp=False)
            m1.inputs[1].default_value = 0.92 - 0.42 * snow
            link(nt, (sep, 'Z'), (m1, 0))
            m2 = node(nt, 'ShaderNodeMath', _operation='MULTIPLY_ADD')
            m2.inputs[1].default_value = 5.0
            link(nt, (m1, 0), (m2, 0))
            m3 = node(nt, 'ShaderNodeMath', _operation='SUBTRACT')
            m3.inputs[1].default_value = 0.5
            link(nt, (nz, 'Fac'), (m3, 0))
            m4 = node(nt, 'ShaderNodeMath', _operation='MULTIPLY')
            m4.inputs[1].default_value = 2.5
            link(nt, (m3, 0), (m4, 0))
            link(nt, (m4, 0), (m2, 2))
            m5 = node(nt, 'ShaderNodeMath', _operation='MULTIPLY', _use_clamp=True)
            m5.inputs[1].default_value = min(1.0, snow * 1.3)
            link(nt, (m2, 0), (m5, 0))
            # The mix node has a socket per data type under each name: take the colour ones.
            mix = node(nt, 'ShaderNodeMix', _data_type='RGBA')
            a, b_ = [s for s in mix.inputs if s.type == 'RGBA'][:2]
            b_.default_value = (*SNOW, 1.0)
            link(nt, (m5, 0), (mix, 0))
            nt.links.new(col, a)
            col = next(s for s in mix.outputs if s.type == 'RGBA')
        em = node(nt, 'ShaderNodeEmission', Strength=1.0)
        nt.links.new(col, em.inputs['Color'])
        ao = node(nt, 'ShaderNodeAmbientOcclusion', Distance=min(0.8, max(0.06, size * 0.12)), _samples=16)
        em2 = node(nt, 'ShaderNodeEmission', Strength=1.0)
        link(nt, (ao, 'AO'), (em2, 'Color'))
        outs.append((nt, out, {'color': em.outputs[0], 'normal': bsdf.outputs[0], 'ao': em2.outputs[0]}))

    def show(kind):
        for nt, out, o in outs:
            nt.links.new(o[kind], out.inputs['Surface'])
    return show


def make_low(high, tris, size, tex):
    """A copy decimated to `tris` triangles with one bake material. A source with one material keeps its own UVs,
    which are laid out with care and survive decimation; one with several, whose UVs overlap, gets a fresh atlas."""
    fresh = len({m.name for m in high.data.materials}) > 1
    low = high.copy()
    low.data = high.data.copy()
    low.name = 'low'
    bpy.context.scene.collection.objects.link(low)
    n = tri_count(low)
    if n > tris:
        d = low.modifiers.new('dec', 'DECIMATE')
        d.ratio = tris / n
        select([low])
        bpy.ops.object.modifier_apply(modifier='dec')
    uvs = low.data.uv_layers
    keep = None if fresh else (uvs.active.name if uvs.active else None)
    for name in [u.name for u in uvs if u.name != keep]:
        uvs.remove(uvs[name])
    if keep is None:
        uvs.new(name='UVMap')
    else:
        # A part of a set (one rock of several) uses only its corner of the shared UV square: stretch it to fill.
        uv = uvs[keep].data
        a = np.empty(len(uv) * 2)
        uv.foreach_get('uv', a)
        a = a.reshape(-1, 2)
        lo_, hi_ = a.min(0), a.max(0)
        a = (a - lo_) / np.maximum(hi_ - lo_, 1e-6)
        uv.foreach_set('uv', a.ravel())
    low.data.materials.clear()
    m = bpy.data.materials.new('bake')
    use_nodes(m)
    low.data.materials.append(m)
    for poly in low.data.polygons:
        poly.material_index = 0
    if keep is None:
        select([low])
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=4.0 / tex)
        bpy.ops.object.mode_set(mode='OBJECT')
    return low, m


def bake(high, low, mat, show, size, tex):
    sc = bpy.context.scene
    select([high, low], low)
    tn = mat.node_tree.nodes.new('ShaderNodeTexImage')
    mat.node_tree.nodes.active = tn

    def one(kind, bake_type, samples, **kw):
        show(kind)
        img = bpy.data.images.new(kind, tex, tex, float_buffer=True)
        tn.image = img
        sc.cycles.samples = samples
        bpy.ops.object.bake(type=bake_type, use_selected_to_active=True, cage_extrusion=size * 0.025,
                            max_ray_distance=size * 0.08, margin=max(4, tex // 128), margin_type='EXTEND', **kw)
        a = image_array(img)
        bpy.data.images.remove(img)
        return a[..., :3]

    color = one('color', 'EMIT', 8)
    normal = one('normal', 'NORMAL', 4, normal_space='TANGENT')
    ao = one('ao', 'EMIT', 64)[..., :1]
    return color * (0.4 + 0.6 * ao), normal


def build(name, p):
    """Bake one prop. Leaves its light copy in the scene (named after the prop) and returns its colour and normal maps."""
    t0 = time.time()
    high, size = load_source(p)
    show = bake_shaders(high, p.get('snow', 0), size)
    low, mat = make_low(high, p['tris'], size, TILE)
    albedo, normal = bake(high, low, mat, show, size, TILE)
    bpy.data.objects.remove(high)
    low.name = name
    low.hide_render = True      # every prop sits at the origin: keep this one out of the next ones' occlusion
    log('props', f'{name}: {tri_count(low)} tris from {p["id"]}, {time.time() - t0:.0f}s')
    return albedo, normal


def into_tile(ob, i, cols, rows):
    """Squeeze the object's UVs (0..1) into tile i of the atlas, inset a little so mipmaps do not bleed across."""
    c, r = i % cols, i // cols
    k = 1 - 2 * INSET
    uv = ob.data.uv_layers.active.data
    a = np.empty(len(uv) * 2)
    uv.foreach_get('uv', a)
    a = a.reshape(-1, 2)
    a[:, 0] = (c + INSET + np.clip(a[:, 0], 0, 1) * k) / cols
    a[:, 1] = (r + INSET + np.clip(a[:, 1], 0, 1) * k) / rows
    uv.foreach_set('uv', a.ravel())


def main():
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    sc = setup_cycles(DEVICE, 'props')
    sc.render.bake.target = 'IMAGE_TEXTURES'
    names = list(PROPS)
    cols = 4
    rows = -(-len(names) // cols)
    albedo = np.zeros((rows * TILE, cols * TILE, 3), np.float32)
    normal = np.tile(np.array([0.5, 0.5, 1.0], np.float32), (rows * TILE, cols * TILE, 1))
    lows = []
    for i, name in enumerate(names):
        al, nm = build(name, PROPS[name])
        c, r = i % cols, i // cols
        # The tile's contents shrink by the inset like the UVs do.
        ys, xs = slice(r * TILE, (r + 1) * TILE), slice(c * TILE, (c + 1) * TILE)
        albedo[ys, xs] = inset_image(al)
        normal[ys, xs] = inset_image(nm)
        lows.append(bpy.data.objects[name])
    paths = {'': (os.path.join(BUILD, 'props.webp'), os.path.join(BUILD, 'props-normal.webp')),
             '-lo': (os.path.join(BUILD, 'props-lo.webp'), None)}
    save_webp(paths[''][0], albedo, quality=88)
    save_webp_raw(paths[''][1], normal, quality=86)
    save_webp(paths['-lo'][0], box_down(albedo), quality=86)
    for tag in ('', '-lo'):
        mat = gltf_material('props' + tag, *paths[tag])
        obs = []
        for i, (name, low) in enumerate(zip(names, lows)):
            ob = low.copy()
            ob.data = low.data.copy()
            ob.hide_render = False
            sc.collection.objects.link(ob)
            tris = PROPS[name]['tris' if not tag else 'trisLo']
            if tri_count(ob) > tris:
                d = ob.modifiers.new('dec', 'DECIMATE')
                d.ratio = tris / tri_count(ob)
            into_tile(ob, i, cols, rows)
            ob.data.materials.clear()
            ob.data.materials.append(mat)
            obs.append(ob)
        for low in lows:            # free the names for the copies
            low.name = low.name + '-src'
        for ob, name in zip(obs, names):
            ob.name = name
        export(os.path.join(OUT, f'props{tag}.glb'), obs, 'props')
        for ob in obs:
            bpy.data.objects.remove(ob)
        for low, name in zip(lows, names):
            low.name = name
    log('props', f'done in {time.time() - t0:.0f}s ->', OUT)


main()
