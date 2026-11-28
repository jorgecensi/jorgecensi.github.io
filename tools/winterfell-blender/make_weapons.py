"""The first-person weapons and the player's hands, baked into one light game asset, headless:

    blender -b --factory-startup -P make_weapons.py -- build/polyhaven ../../winterfell/models/weapons [--device cpu]

weapons.json lists them. The longsword, the arakh and the dagger hilt come from Poly Haven (fetch_polyhaven.js
downloads them): each is imported, centred on the point where the hand closes, scaled and turned to fit the game, and
decimated, keeping its own UVs. The dagger's blade goes to a separate mesh, daggerBlade, which the game draws as
dragonglass. The spear, the torch and the bow are modelled here, with procedural ash, yew, iron, leather, rope, horn
and tarred cloth. The hands are gloved: four fingers and a thumb as jointed chains that wrap the grip, fused with the
palm into one surface, then a leather cuff, a strapped bracer and a wool sleeve up the forearm. There are two fists
(for thick and thin grips) and a drawing hand for the bow, two fingers hooked round the string either side of the arrow.

Cycles bakes each onto its light copy (colour times ambient occlusion, tangent normals, roughness and metalness) into
one 512 px square of a shared atlas. Writes weapons.glb (desktop: colour, normal and metal/roughness atlases) and
weapons-lo.glb (phones: decimated further, colour and metal/roughness at half size, no normal map). Every mesh is in
its weapon's own frame: metres, grip at the origin, the blade up (+y), the player behind (+z). The bow alone keeps
game.js's bow units (BOW_TIP), so its string still meets its tips. Sword and arakh carry `flames` in their glTF
extras: points along the blade, for the game's fire.
"""
import json
import math
import os
import re
import sys
import time

import bmesh
import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wf_common import (box_down, export, gltf_material, image_array, link, log, node, save_webp, save_webp_raw,  # noqa: E402
                       script_args, setup_cycles, tri_count, use_nodes)

HERE = os.path.dirname(os.path.abspath(__file__))
pos, opt = script_args()
SRC = os.path.abspath(pos[0] if pos else os.path.join(HERE, 'build', 'polyhaven'))
OUT = os.path.abspath(pos[1] if len(pos) > 1 else os.path.join(HERE, '..', '..', 'winterfell', 'models', 'weapons'))
DEVICE = opt.get('device', 'GPU')
BUILD = os.path.join(HERE, 'build', 'weapons')
ITEMS = json.load(open(os.path.join(HERE, 'weapons.json')))['weapons']
TILE = 512
INSET = 6 / TILE
COLS = 3
BOW_H, BOW_TZ = 0.58, 0.15        # game.js BOW_TIP: tip height and how far back the tips sit


def G(x, y, z):
    """A point in the game's frame (y up, +z towards the player) as Blender coordinates (z up, -y towards the player)."""
    return Vector((x, -z, y))


def select(objs, active=None):
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = active or (objs[0] if objs else None)


def apply_mods(ob):
    select([ob])
    for m in list(ob.modifiers):
        bpy.ops.object.modifier_apply(modifier=m.name)


def join(objs, name):
    select(objs)
    if len(objs) > 1:
        bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    return ob


def inset_image(a):
    m = round(INSET * TILE)
    n = TILE - 2 * m
    idx = np.clip((np.arange(n) + 0.5) * TILE / n, 0, TILE - 1).astype(int)
    return np.pad(a[idx][:, idx], ((m, m), (m, m), (0, 0)), mode='edge')


# ── Procedural materials. Each is a Principled BSDF, so the bake can read its colour, roughness, metalness and normal.

def material(name, color, rough, metal=0.0, height=None, bump=0.2, dist=0.0006):
    """color/rough: a value or a function (nt, coord) -> socket; height: a function returning a height socket."""
    m = bpy.data.materials.new(name)
    use_nodes(m)
    nt = m.node_tree
    nt.nodes.clear()
    out = node(nt, 'ShaderNodeOutputMaterial')
    bsdf = node(nt, 'ShaderNodeBsdfPrincipled')
    link(nt, (bsdf, 0), (out, 'Surface'))
    co = node(nt, 'ShaderNodeTexCoord').outputs['Object']
    for key, v in (('Base Color', color), ('Roughness', rough), ('Metallic', metal)):
        if callable(v):
            nt.links.new(v(nt, co), bsdf.inputs[key])
        else:
            bsdf.inputs[key].default_value = (*v, 1.0) if key == 'Base Color' else v
    if height:
        b = node(nt, 'ShaderNodeBump', Strength=bump, Distance=dist)
        nt.links.new(height(nt, co), b.inputs['Height'])
        link(nt, (b, 'Normal'), (bsdf, 'Normal'))
    return m


def mapped(nt, co, scale):
    mp = node(nt, 'ShaderNodeMapping')
    mp.inputs['Scale'].default_value = scale
    nt.links.new(co, mp.inputs['Vector'])
    return mp.outputs[0]


def noise(nt, co, scale=(1, 1, 1), detail=6.0, distortion=0.0, rough=0.55):
    n = node(nt, 'ShaderNodeTexNoise', Detail=detail, Distortion=distortion, Roughness=rough)
    n.inputs['Scale'].default_value = 1.0
    nt.links.new(mapped(nt, co, scale), n.inputs['Vector'])
    return n.outputs['Fac']


def ramp(nt, fac, a, b_, lo=0.3, hi=0.7):
    r = node(nt, 'ShaderNodeValToRGB')
    r.color_ramp.elements[0].position, r.color_ramp.elements[1].position = lo, hi
    r.color_ramp.elements[0].color, r.color_ramp.elements[1].color = (*a, 1), (*b_, 1)
    nt.links.new(fac, r.inputs['Fac'])
    return r.outputs['Color']


def math_(nt, op, a, b_=None, c=None, clamp=False):
    n = node(nt, 'ShaderNodeMath', _operation=op, _use_clamp=clamp)
    for i, v in enumerate((a, b_, c)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def helix(nt, co, turns, grooves=1):
    """0..0.5 sawtooth wound round the object's z axis: a strap or cord wrapped turns times per metre."""
    sep = node(nt, 'ShaderNodeSeparateXYZ')
    nt.links.new(co, sep.inputs[0])
    ang = math_(nt, 'ARCTAN2', sep.outputs['Y'], sep.outputs['X'])
    u = math_(nt, 'ADD', math_(nt, 'MULTIPLY', sep.outputs['Z'], turns), math_(nt, 'MULTIPLY', ang, grooves / (2 * math.pi)))
    return math_(nt, 'PINGPONG', u, 0.5)


def wood(name, light, dark, grain=(70, 70, 5)):
    return material(name, lambda nt, co: ramp(nt, noise(nt, co, grain, 8, 2.5), dark, light, 0.32, 0.68),
                    lambda nt, co: math_(nt, 'MULTIPLY_ADD', noise(nt, co, (40, 40, 40), 3), 0.14, 0.58),
                    height=lambda nt, co: math_(nt, 'ADD', noise(nt, co, grain, 8, 2.5), math_(nt, 'MULTIPLY', noise(nt, co, (900, 900, 120), 2), 0.4)),
                    bump=0.25)


def leather(name, col, rough=0.62, wrinkle=90):
    dark = tuple(c * 0.62 for c in col)
    light = tuple(min(1, c * 1.2) for c in col)
    return material(name, lambda nt, co: ramp(nt, noise(nt, co, (35, 35, 35), 4), dark, light),
                    lambda nt, co: math_(nt, 'MULTIPLY_ADD', noise(nt, co, (60, 60, 60), 3), 0.18, rough - 0.09),
                    height=lambda nt, co: math_(nt, 'ADD', math_(nt, 'MULTIPLY', noise(nt, co, (wrinkle,) * 3, 4, 1.5), 0.6),
                                                noise(nt, co, (1400, 1400, 1400), 2)),
                    bump=0.3, dist=0.0004)


def wrap(name, col, turns, grooves=1):
    dark = tuple(c * 0.55 for c in col)
    return material(name, lambda nt, co: ramp(nt, helix(nt, co, turns, grooves), dark, col, 0.0, 0.25),
                    0.7, height=lambda nt, co: math_(nt, 'ADD', helix(nt, co, turns, grooves), math_(nt, 'MULTIPLY', noise(nt, co, (900,) * 3, 2), 0.15)),
                    bump=0.6, dist=0.0012)


def iron(name, col=(0.32, 0.32, 0.33), rough=0.4):
    dark = tuple(c * 0.55 for c in col)
    return material(name, lambda nt, co: ramp(nt, noise(nt, co, (14, 14, 14), 5), dark, col, 0.35, 0.65),
                    lambda nt, co: math_(nt, 'MULTIPLY_ADD', noise(nt, co, (30, 30, 30), 4), 0.3, rough - 0.15),
                    metal=1.0, height=lambda nt, co: noise(nt, co, (500, 500, 25), 3), bump=0.08)


def tarred_cloth(name, top):
    """Cloth soaked in pitch, wound round a torch head and charred above `top` (Blender z)."""
    def color(nt, co):
        base = ramp(nt, noise(nt, co, (60, 60, 60), 4), (0.018, 0.014, 0.011), (0.06, 0.045, 0.032))
        sep = node(nt, 'ShaderNodeSeparateXYZ')
        nt.links.new(co, sep.inputs[0])
        k = node(nt, 'ShaderNodeMapRange', **{'From Min': top - 0.06, 'From Max': top + 0.01})
        nt.links.new(sep.outputs['Z'], k.inputs['Value'])
        mix = node(nt, 'ShaderNodeMix', _data_type='RGBA')
        a, b_ = [s for s in mix.inputs if s.type == 'RGBA'][:2]
        b_.default_value = (0.008, 0.007, 0.006, 1)
        nt.links.new(k.outputs[0], mix.inputs[0])
        nt.links.new(base, a)
        return next(s for s in mix.outputs if s.type == 'RGBA')

    def height(nt, co):
        w = node(nt, 'ShaderNodeTexWave', _wave_type='BANDS', _bands_direction='Z', Scale=1.0, Distortion=6.0, Detail=3.0)
        nt.links.new(mapped(nt, co, (40, 40, 60)), w.inputs['Vector'])
        return math_(nt, 'ADD', w.outputs['Fac'], math_(nt, 'MULTIPLY', noise(nt, co, (300,) * 3, 3), 0.5))
    return material(name, color, 0.9, height=height, bump=0.5, dist=0.0015)


def plain(name, col, rough, scale=400, bump=0.2):
    return material(name, lambda nt, co: ramp(nt, noise(nt, co, (30, 30, 30), 3), tuple(c * 0.75 for c in col), col),
                    rough, height=lambda nt, co: noise(nt, co, (scale,) * 3, 3), bump=bump)


# ── Mesh helpers

def tube(name, pts, radii, mat, sides=12, caps=(True, True), seam_every=0, closed=False, side=None, jitter=0.0, seed=1):
    """A tube along `pts` (Blender space), elliptical: radii[i] = (r along the side axis, r across it). The side axis
    starts as `side` (default: any perpendicular) and is carried along the curve without twisting. Marks UV seams:
    one line along the tube, and a ring every `seam_every` rings."""
    rng = np.random.default_rng(seed)
    n = len(pts)
    bm = bmesh.new()
    rings = []
    nrm = None
    for i in range(n):
        if closed:
            t = (pts[(i + 1) % n] - pts[i - 1]).normalized()
        else:
            t = (pts[min(i + 1, n - 1)] - pts[max(i - 1, 0)]).normalized()
        if nrm is None:
            nrm = Vector(side) if side else (Vector((1, 0, 0)) if abs(t.x) < 0.9 else Vector((0, 1, 0)))
        nrm = (nrm - t * nrm.dot(t)).normalized()
        bi = t.cross(nrm)
        rx, ry = radii[i]
        ring = []
        for j in range(sides):
            a = 2 * math.pi * j / sides
            k = 1 + (rng.uniform(-jitter, jitter) if jitter else 0)
            ring.append(bm.verts.new(pts[i] + nrm * math.cos(a) * rx * k + bi * math.sin(a) * ry * k))
        rings.append(ring)
    pairs = list(zip(rings, rings[1:])) + ([(rings[-1], rings[0])] if closed else [])
    for r0, r1 in pairs:
        for j in range(sides):
            bm.faces.new((r0[j], r0[(j + 1) % sides], r1[(j + 1) % sides], r1[j]))
    if not closed:
        for ring, cap, flip in ((rings[0], caps[0], True), (rings[-1], caps[1], False)):
            if not cap:
                continue
            c = bm.verts.new(sum((v.co for v in ring), Vector()) / sides)
            for j in range(sides):
                f = (ring[j], ring[(j + 1) % sides], c)
                bm.faces.new(f[::-1] if flip else f)
    bm.edges.ensure_lookup_table()
    seam_rings = {0, n - 1} if not closed else {0}
    if seam_every:
        seam_rings |= set(range(0, n, seam_every))
    for i, ring in enumerate(rings):
        if i in seam_rings:
            for j in range(sides):
                e = bm.edges.get((ring[j], ring[(j + 1) % sides]))
                if e:
                    e.seam = True
        if i + 1 < n or closed:
            e = bm.edges.get((ring[0], rings[(i + 1) % n][0]))
            if e:
                e.seam = True
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    me.materials.append(mat)
    return ob


def lathe(name, profile, mat, sides=12, **kw):
    """A tube up the game's y axis: profile = [(y, r), ...]."""
    return tube(name, [G(0, y, 0) for y, _ in profile], [(r, r) for _, r in profile], mat, sides, **kw)


def cord(name, center, radius, thick, mat, segs=28):
    """A closed loop of cord round the game's y axis."""
    pts = [G(center[0] + radius * math.cos(2 * math.pi * i / segs), center[1], center[2] + radius * math.sin(2 * math.pi * i / segs)) for i in range(segs)]
    return tube(name, pts, [(thick, thick)] * segs, mat, 6, closed=True, seam_every=7, side=(0, 0, 1))


# ── The modelled weapons

def build_spear():
    ash = wood('ash', (0.24, 0.16, 0.09), (0.11, 0.07, 0.037))
    steel = iron('spear-iron', (0.36, 0.36, 0.37), 0.36)
    grip = wrap('spear-wrap', (0.09, 0.06, 0.04), 160)
    obs = [lathe('shaft', [(y, 0.0195 - max(0, y - 0.6) * 0.0025) for y in np.linspace(-0.45, 1.56, 25)], ash, 12, seam_every=4),
           lathe('wrap', [(-0.1, 0.0195), (-0.098, 0.0209)] + [(y, 0.0209) for y in np.linspace(-0.09, 0.45, 8)] + [(0.452, 0.0195)], grip, 14, seam_every=4),
           lathe('ferrule', [(-0.475, 0.012), (-0.47, 0.0185), (-0.43, 0.0205), (-0.41, 0.021), (-0.405, 0.0196)], steel, 12),
           lathe('socket', [(1.49, 0.0198), (1.495, 0.0235), (1.51, 0.0235), (1.515, 0.0215), (1.585, 0.0135), (1.6, 0.011)], steel, 12)]
    # A leaf blade: a flattened diamond in section, a ridge down the middle, widest a third of the way up.
    bm = bmesh.new()
    rings = []
    N = 18
    for i in range(N):
        t = i / (N - 1)
        y = 1.585 + t * 0.29
        w = 0.010 + 0.027 * math.sin(math.pi * min(1, t ** 0.78)) ** 0.85 if i < N - 1 else 0.0
        th = 0.0068 * (1 - t * 0.75)
        sec = [(w, 0), (w / 2, th / 2), (0, th), (-w / 2, th / 2), (-w, 0), (-w / 2, -th / 2), (0, -th), (w / 2, -th / 2)]
        rings.append([bm.verts.new(G(x, y, z)) for x, z in sec] if i < N - 1 else [bm.verts.new(G(0, y, 0))])
    for r0, r1 in zip(rings, rings[1:]):
        for j in range(8):
            if len(r1) == 1:
                bm.faces.new((r0[j], r0[(j + 1) % 8], r1[0]))
            else:
                bm.faces.new((r0[j], r0[(j + 1) % 8], r1[(j + 1) % 8], r1[j]))
    bm.faces.new(rings[0][::-1])
    bm.edges.ensure_lookup_table()
    for r0, r1 in zip(rings, rings[1:]):
        for j in (0, 4):            # cut along both edges: two halves, front and back
            e = bm.edges.get((r0[j], r1[j if len(r1) > 1 else 0]))
            if e:
                e.seam = True
    for j in range(8):
        e = bm.edges.get((rings[0][j], rings[0][(j + 1) % 8]))
        if e:
            e.seam = True
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new('blade')
    bm.to_mesh(me)
    bm.free()
    blade = bpy.data.objects.new('blade', me)
    bpy.context.scene.collection.objects.link(blade)
    me.materials.append(steel)
    obs.append(blade)
    return obs


def build_torch():
    oak = wood('torch-wood', (0.15, 0.095, 0.055), (0.06, 0.038, 0.02), grain=(50, 50, 4))
    cloth = tarred_cloth('torch-cloth', top=0.6)
    rope = wrap('torch-cord', (0.3, 0.23, 0.14), 900, 1)
    shaft = tube('shaft', [G(0.003 * math.sin(y * 9), y, 0.002 * math.cos(y * 7)) for y in np.linspace(-0.13, 0.47, 12)],
                 [(0.0205 + y * 0.002, 0.0198 + y * 0.002) for y in np.linspace(-0.13, 0.47, 12)], oak, 10, seam_every=4, jitter=0.04)
    head = lathe('head', [(0.42, 0.022), (0.43, 0.031), (0.45, 0.037), (0.48, 0.041), (0.51, 0.043), (0.54, 0.0445),
                          (0.57, 0.0455), (0.595, 0.0435), (0.61, 0.036), (0.62, 0.022), (0.625, 0.008)], cloth, 16, seam_every=5, jitter=0.07, seed=4)
    return [shaft, head, cord('cord1', (0, 0.452, 0), 0.0395, 0.0032, rope), cord('cord2', (0, 0.585, 0), 0.0468, 0.0032, rope)]


def build_bow():
    yew = wood('yew', (0.5, 0.27, 0.12), (0.26, 0.12, 0.05), grain=(90, 90, 6))
    grip = wrap('bow-grip', (0.1, 0.065, 0.042), 120)
    horn = plain('horn', (0.42, 0.33, 0.21), 0.38, 200, 0.1)
    N = 48
    pts, radii = [], []
    for i in range(N + 1):
        y = -BOW_H + 2 * BOW_H * i / N
        k = abs(y) / BOW_H
        z = BOW_TZ * (k * k * 0.75 + k ** 6 * 0.25)
        handle = max(0.0, 1 - max(0.0, abs(y) - 0.06) / 0.05)      # 1 on the handle, easing into the limbs
        rx = 0.0215 * handle + (1 - handle) * (0.019 - 0.011 * k)
        rz = 0.0215 * handle + (1 - handle) * (0.0115 - 0.006 * k)
        pts.append(G(0, y, z))
        radii.append((rx, rz))
    limbs = tube('limbs', pts, radii, yew, 10, seam_every=6, side=(1, 0, 0))
    wrapy = np.linspace(-0.068, 0.068, 9)
    obs = [limbs, tube('grip', [G(0, y, 0) for y in wrapy], [(0.0228, 0.0228)] * 9, grip, 14, seam_every=4)]
    for s in (-1, 1):
        nock = [(BOW_H - 0.04 + 0.04 * i / 4) for i in range(5)]
        ps = [G(0, s * y, BOW_TZ * ((y / BOW_H) ** 2 * 0.75 + (y / BOW_H) ** 6 * 0.25)) for y in nock]
        obs.append(tube('nock%d' % s, ps if s > 0 else ps[::-1], [(0.0095, 0.007), (0.0098, 0.0072), (0.0094, 0.0068), (0.008, 0.006), (0.004, 0.003)][:: 1 if s > 0 else -1],
                        horn, 8, side=(1, 0, 0)))
    return obs


# ── Hands

FINGER_L = [(0.046, 0.027, 0.021), (0.051, 0.031, 0.023), (0.048, 0.030, 0.022), (0.037, 0.022, 0.020)]
FINGER_R = [0.0106, 0.0109, 0.0103, 0.0093]


def rot(d, a):
    """Rotate a 2D (u, v) direction clockwise by a radians."""
    c, s = math.cos(a), math.sin(a)
    return np.array([d[0] * c + d[1] * s, -d[0] * s + d[1] * c])


def wrap_chain(p, d, lengths, rc, sign=1):
    """Joints of a finger closing round a grip of centre-line radius rc (centre at the origin of the u-v plane): each
    phalanx after the first lies tangent to the grip. sign 1 curls clockwise (fingers), -1 anticlockwise (the thumb)."""
    pts = [np.array(p, float)]
    p = pts[0] + d * lengths[0]
    pts.append(p)
    for L in lengths[1:]:
        w = -p
        D = np.linalg.norm(w)
        if D <= rc * 1.001:
            d = rot(d, sign * 0.6)
        else:
            b_ = math.asin(rc / D)
            nd = rot(w / D, -sign * b_)
            # never straighten a finger: keep at least the previous direction's curl
            if sign * (d[0] * nd[1] - d[1] * nd[0]) > 0:
                nd = d
            d = nd
        p = p + d * L
        pts.append(p)
    return pts


def flex_chain(p, flexes, lengths):
    d = np.array([0.0, -1.0])
    pts = [np.array(p, float)]
    for f, L in zip(flexes, lengths):
        d = rot(d, math.radians(f))
        pts.append(pts[-1] + d * L)
    return pts


def skin_chain(name, pts, radii):
    """A smooth limb through game-space points: a skin modifier, then subdivision."""
    me = bpy.data.meshes.new(name)
    me.from_pydata([G(*p) for p in pts], [(i, i + 1) for i in range(len(pts) - 1)], [])
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    ob.modifiers.new('skin', 'SKIN')
    if not me.skin_vertices:
        me.skin_vertices.new()
    for i, r in enumerate(radii):
        sv = me.skin_vertices[0].data[i]
        sv.radius = (r, r)
        sv.use_root = i == 0
    s = ob.modifiers.new('sub', 'SUBSURF')
    s.levels = 2
    apply_mods(ob)
    return ob


def build_hand(cfg):
    """A gloved right hand. Its frame: the grip runs up the y axis through the origin; the palm lies against it on the
    +x side, the fingers reach forward (-z) and curl round to the left, the thumb wraps over from the player's side,
    and the wrist and forearm come back towards the player (+z), down and to the right."""
    draw = cfg.get('pose') == 'draw'
    R = cfg.get('gripRadius', 0.018)
    glove = leather('glove', (0.042, 0.028, 0.019), 0.58)
    cuffm = leather('cuff', (0.03, 0.021, 0.015), 0.62, 60)
    strapm = leather('strap', (0.016, 0.011, 0.008), 0.5, 120)
    wool = plain('wool', (0.03, 0.031, 0.038), 0.95, 700, 0.35)
    Y = [0.0105, -0.0105, -0.0315, -0.0525] if draw else [0.0315, 0.0105, -0.0105, -0.0315]
    yc = sum(Y) / 4
    parts = []
    joints = {}
    for i in range(4):
        rf = FINGER_R[i]
        rc = R + rf + 0.0008
        mcp = (R + 0.012, -rc)
        if draw:
            flex = (28, 78, 42) if i < 2 else (85, 105, 62)
            uv = flex_chain(mcp, flex, FINGER_L[i])
        else:
            uv = wrap_chain(mcp, np.array([-1.0, 0.0]), FINGER_L[i], rc)
        rad = [rf * 1.12, rf * 1.0, rf * 0.92, rf * 0.8]
        # the knuckle sits inside the back of the palm
        pts = [(R + 0.016, Y[i], 0.0)] + [(u, Y[i], v) for u, v in uv]
        joints[i] = pts
        parts.append(skin_chain('finger%d' % i, pts, [rf * 1.2] + rad))
    rt = 0.0112
    if draw:
        tp = [(R + 0.014, yc + 0.036, 0.042), (R + 0.004, Y[0] + 0.017, 0.004), (R - 0.006, Y[0] + 0.016, -0.024), (R - 0.011, Y[0] + 0.013, -0.044)]
    else:
        rct = R + rt + 0.0008
        uv = wrap_chain((R + 0.004, rct + 0.002), np.array([-1.0, 0.0]), (0.03, 0.026), rct, -1)
        tp = [(R + 0.014, Y[0] - 0.004, 0.044)] + [(u, Y[0] + dy, v) for (u, v), dy in zip(uv, (0.009, 0.012, 0.011))]
    parts.append(skin_chain('thumb', tp, [rt * 1.5, rt * 1.12, rt, rt * 0.86]))
    # The palm: a box rounded by subdivision, against the grip, from the knuckles back to the wrist.
    u0, u1 = R - 0.002, R + 0.031
    v0, v1 = -(R + FINGER_R[1]) - 0.004, 0.072
    bm = bmesh.new()
    vs = {}
    for iu, u in enumerate((u0, u1)):
        for iv, v in enumerate((v0, v1)):
            hw = 0.046 if iv == 0 else 0.034
            for iy, s in enumerate((-1, 1)):
                vs[iu, iv, iy] = bm.verts.new(G(u + (0.004 if iu == 1 and iv == 0 else 0), yc + s * hw, v))
    for f in (((0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)), ((1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)),
              ((0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)), ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)),
              ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)), ((0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1))):
        bm.faces.new([vs[k] for k in f])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new('palm')
    bm.to_mesh(me)
    bm.free()
    palm = bpy.data.objects.new('palm', me)
    bpy.context.scene.collection.objects.link(palm)
    palm.modifiers.new('sub', 'SUBSURF').levels = 3
    apply_mods(palm)
    parts.append(palm)
    # The forearm, as a table of (distance from the wrist, centre, radius across the palm's thickness, radius along it).
    d = np.array([0.35, -0.05, 1.0] if draw else [0.28, -0.45, 1.0])
    d /= np.linalg.norm(d)
    wrist = np.array([R + 0.014, yc - 0.002, 0.075])
    arm = [(-0.04, wrist + np.array([0, 0.002, -0.04]), 0.0135, 0.034), (0.0, wrist, 0.0175, 0.026), (0.03, None, 0.019, 0.027),
           (0.08, None, 0.022, 0.03), (0.15, None, 0.027, 0.033), (0.22, None, 0.03, 0.035), (0.3, None, 0.032, 0.036), (0.36, None, 0.033, 0.037)]
    arm = [(s, c if c is not None else wrist + d * s, a, b_) for s, c, a, b_ in arm]

    def at(s, grow=0.0, k=1.0):
        for (s0, c0, a0, b0), (s1, c1, a1, b1) in zip(arm, arm[1:]):
            if s <= s1:
                t = (s - s0) / (s1 - s0)
                return G(*(c0 + (c1 - c0) * t)), ((a0 + (a1 - a0) * t) * k + grow, (b0 + (b1 - b0) * t) * k + grow)
        return G(*arm[-1][1]), (arm[-1][2] * k + grow, arm[-1][3] * k + grow)

    side = G(1, 0, 0)

    def piece(name, s0, s1, n, mat, grow=0.0, flare=0.0, sides=16):
        ss = np.linspace(s0, s1, n)
        pr = [at(s, grow, 1 + flare * (s - s0) / max(1e-6, s1 - s0)) for s in ss]
        return tube(name, [p for p, _ in pr], [r for _, r in pr], mat, sides, seam_every=3, side=side)

    parts.append(piece('wrist', -0.04, 0.05, 6, glove))
    glove_parts = parts
    for p in glove_parts:
        p.data.materials.clear()
        p.data.materials.append(glove)
    hand = join(glove_parts, 'glove')
    r = hand.modifiers.new('remesh', 'REMESH')
    r.mode = 'VOXEL'
    r.voxel_size = 0.0009
    sm = hand.modifiers.new('smooth', 'SMOOTH')
    sm.factor, sm.iterations = 0.6, 6
    apply_mods(hand)
    for p in hand.data.polygons:
        p.use_smooth = True
    obs = [hand]
    if draw:
        obs.append(piece('cuff', 0.0, 0.07, 5, cuffm, 0.003, 0.12))
    else:
        obs += [piece('cuff', 0.0, 0.075, 5, cuffm, 0.004, 0.32),
                piece('bracer', 0.07, 0.285, 8, cuffm, 0.0045),
                piece('strap1', 0.11, 0.122, 2, strapm, 0.0065), piece('strap2', 0.18, 0.192, 2, strapm, 0.0065),
                piece('strap3', 0.245, 0.257, 2, strapm, 0.0065),
                piece('sleeve', 0.27, 0.36, 5, wool, 0.011)]
    if draw:
        # Put the string, in the crook of the first two fingers' last joints, on the y axis.
        S = np.zeros(3)
        for i in (0, 1):
            pip, dip, tip = (np.array(p) for p in joints[i][2:5])
            inner = rot(((tip - dip) / np.linalg.norm(tip - dip))[[0, 2]], math.radians(90))
            S += dip + np.array([inner[0], 0, inner[1]]) * (FINGER_R[i] + 0.0012)
        S /= 2
        for o in obs:
            o.location = -G(S[0], 0, S[2])
            select([o])
            bpy.ops.object.transform_apply(location=True)
    return obs


# ── Sources from Poly Haven

def load_source(name, p):
    """Import the source, keep the meshes matching `part`, join them, and move them into the weapon's frame."""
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
    high = join(keep, name + '-high')
    co = np.empty(len(high.data.vertices) * 3)
    high.data.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3)
    g = p.get('grip', 0.0)
    near = co[np.abs(co[:, 2] - g) < 0.03]
    c = (near.min(0) + near.max(0)) / 2
    co -= np.array([c[0], c[1], g])
    co *= p.get('scale', 1.0)
    a = math.radians(p.get('turn', 0))
    x, y = co[:, 0].copy(), co[:, 1].copy()
    co[:, 0], co[:, 1] = x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)
    high.data.vertices.foreach_set('co', co.ravel())
    high.data.update()
    glass = None
    if 'glassAbove' in p:
        # Send the loose parts wholly above the guard (the blade) to their own object.
        cut = (p['glassAbove'] - g) * p.get('scale', 1.0)
        bm = bmesh.new()
        bm.from_mesh(high.data)
        bm.verts.ensure_lookup_table()
        seen, blade = set(), set()
        for v in bm.verts:
            if v.index in seen:
                continue
            comp, st = [], [v]
            seen.add(v.index)
            while st:
                a_ = st.pop()
                comp.append(a_)
                for e in a_.link_edges:
                    o = e.other_vert(a_)
                    if o.index not in seen:
                        seen.add(o.index)
                        st.append(o)
            if min(q.co.z for q in comp) >= cut - 1e-4:
                blade |= {q.index for q in comp}
        bm.free()
        me = high.data
        for v in me.vertices:
            v.select = v.index in blade
        for e in me.edges:
            e.select = all(i in blade for i in e.vertices)
        for poly in me.polygons:
            poly.select = all(i in blade for i in poly.vertices)
        select([high])
        bpy.context.tool_settings.mesh_select_mode = (False, False, True)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.separate(type='SELECTED')
        bpy.ops.object.mode_set(mode='OBJECT')
        glass = next(o for o in bpy.context.selected_objects if o is not high)
        glass.name = name + 'Blade'
    return high, glass


# ── Baking

def bake_shaders(highs, ao_dist):
    """Give every material three emission outputs (colour, metalness, ambient occlusion) besides its BSDF, which the
    normal and roughness bakes read."""
    outs = []
    for m in {m for h in highs for m in h.data.materials}:
        nt = m.node_tree
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        out = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')

        def source(key):
            s = bsdf.inputs[key]
            if s.links:
                return s.links[0].from_socket
            rgb = node(nt, 'ShaderNodeRGB')
            v = s.default_value
            rgb.outputs[0].default_value = tuple(v) if key == 'Base Color' else (v, v, v, 1.0)
            return rgb.outputs[0]
        ems = {}
        for kind, key in (('color', 'Base Color'), ('metal', 'Metallic')):
            em = node(nt, 'ShaderNodeEmission', Strength=1.0)
            nt.links.new(source(key), em.inputs['Color'])
            ems[kind] = em.outputs[0]
        ao = node(nt, 'ShaderNodeAmbientOcclusion', Distance=ao_dist, _samples=16)
        em = node(nt, 'ShaderNodeEmission', Strength=1.0)
        link(nt, (ao, 'AO'), (em, 'Color'))
        ems['ao'] = em.outputs[0]
        ems['bsdf'] = bsdf.outputs[0]
        outs.append((nt, out, ems))

    def show(kind):
        for nt, out, o in outs:
            nt.links.new(o[kind], out.inputs['Surface'])
    return show


def bake(highs, low, show, cage, tex=TILE):
    sc = bpy.context.scene
    mat = low.data.materials[0]
    select(highs + [low], low)
    tn = mat.node_tree.nodes.new('ShaderNodeTexImage')
    mat.node_tree.nodes.active = tn

    def one(kind, bake_type, samples, **kw):
        show(kind)
        img = bpy.data.images.new(kind + bake_type, tex, tex, float_buffer=True)
        tn.image = img
        sc.cycles.samples = samples
        bpy.ops.object.bake(type=bake_type, use_selected_to_active=True, cage_extrusion=cage, max_ray_distance=cage * 2,
                            margin=max(4, tex // 64), margin_type='EXTEND', **kw)
        a = image_array(img)
        bpy.data.images.remove(img)
        return a[..., :3]

    color = one('color', 'EMIT', 8)
    metal = one('metal', 'EMIT', 4)[..., :1]
    ao = one('ao', 'EMIT', 64)[..., :1]
    normal = one('bsdf', 'NORMAL', 4, normal_space='TANGENT')
    rough = one('bsdf', 'ROUGHNESS', 4)[..., :1]
    orm = np.concatenate([ao, rough, metal], axis=2)
    return color * (0.45 + 0.55 * ao), normal, orm


def make_low(highs, tris, unwrap):
    """A light copy of the high pieces, with one bake material. Sources keep their UVs; modelled pieces are unwrapped
    along the seams their tubes marked; hands get a smart projection."""
    copies = []
    for h in highs:
        c = h.copy()
        c.data = h.data.copy()
        bpy.context.scene.collection.objects.link(c)
        copies.append(c)
    low = join(copies, 'low')
    n = tri_count(low)
    if n > tris:
        dm = low.modifiers.new('dec', 'DECIMATE')
        dm.ratio = tris / n
        apply_mods(low)
    uvs = low.data.uv_layers
    if unwrap == 'keep':
        keep = uvs.active.name
        for nm in [u.name for u in uvs if u.name != keep]:
            uvs.remove(uvs[nm])
        uv = uvs[keep].data
        a = np.empty(len(uv) * 2)
        uv.foreach_get('uv', a)
        a = a.reshape(-1, 2)
        lo_, hi_ = a.min(0), a.max(0)
        uv.foreach_set('uv', ((a - lo_) / np.maximum(hi_ - lo_, 1e-6)).ravel())
    else:
        for nm in [u.name for u in uvs]:
            uvs.remove(uvs[nm])
        uvs.new(name='UVMap')
        select([low])
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        if unwrap == 'seams':
            bpy.ops.uv.unwrap(method='ANGLE_BASED', margin=4.0 / TILE)
        else:
            bpy.ops.uv.smart_project(angle_limit=math.radians(60), island_margin=4.0 / TILE)
        bpy.ops.uv.pack_islands(margin=4.0 / TILE, rotate=True)
        bpy.ops.object.mode_set(mode='OBJECT')
    low.data.materials.clear()
    m = bpy.data.materials.new('bake-' + low.name)
    use_nodes(m)
    low.data.materials.append(m)
    for poly in low.data.polygons:
        poly.material_index = 0
        poly.use_smooth = True
    return low


def flames(ob, spec):
    """Points down the middle of the blade from spec[0] to spec[1] metres above the grip, in the game's frame."""
    co = np.array([v.co for v in ob.data.vertices])
    out = []
    lo, hi, n = spec
    for z in np.linspace(lo, hi, n):
        # the vertices nearest that height (a long blade has few rings)
        s = co[np.argsort(np.abs(co[:, 2] - z))[:12]]
        c = (s.min(0) + s.max(0)) / 2
        out += [round(float(c[0]), 4), round(float(z), 4), round(float(-c[1]), 4)]
    return out


def build(name, cfg):
    t0 = time.time()
    glass = None
    if 'id' in cfg:
        high, glass = load_source(name, cfg)
        highs, unwrap, cage, ao = [high], 'keep', 0.004, 0.05
    else:
        highs = {'spear': build_spear, 'torch': build_torch, 'bow': build_bow}[cfg['model']]() if cfg['model'] != 'hand' else build_hand(cfg)
        hand = cfg['model'] == 'hand'
        unwrap, cage, ao = ('smart', 0.0025, 0.02) if hand else ('seams', 0.003, 0.04)
    show = bake_shaders(highs, ao)
    low = make_low(highs, cfg['tris'], unwrap if not ('id' in cfg) else 'keep')
    albedo, normal, orm = bake(highs, low, show, cage)
    if 'flames' in cfg:
        low['flames'] = flames(low, cfg['flames'])
    for h in highs:
        bpy.data.objects.remove(h)
    low.name = name
    low.hide_render = True
    if glass:
        glass.hide_render = True
    log('weapons', f'{name}: {tri_count(low)} tris, {time.time() - t0:.0f}s')
    return low, glass, albedo, normal, orm


def into_tile(ob, i, rows):
    c, r = i % COLS, i // COLS
    k = 1 - 2 * INSET
    uv = ob.data.uv_layers.active.data
    a = np.empty(len(uv) * 2)
    uv.foreach_get('uv', a)
    a = a.reshape(-1, 2)
    a[:, 0] = (c + INSET + np.clip(a[:, 0], 0, 1) * k) / COLS
    a[:, 1] = (r + INSET + np.clip(a[:, 1], 0, 1) * k) / rows
    uv.foreach_set('uv', a.ravel())


def main():
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    sc = setup_cycles(DEVICE, 'weapons')
    sc.render.bake.target = 'IMAGE_TEXTURES'
    names = list(ITEMS)
    rows = -(-len(names) // COLS)
    albedo = np.zeros((rows * TILE, COLS * TILE, 3), np.float32)
    normal = np.tile(np.array([0.5, 0.5, 1.0], np.float32), (rows * TILE, COLS * TILE, 1))
    orm = np.tile(np.array([1.0, 0.8, 0.0], np.float32), (rows * TILE, COLS * TILE, 1))
    lows, glasses = [], []
    for i, name in enumerate(names):
        low, glass, al, nm, om = build(name, ITEMS[name])
        c, r = i % COLS, i // COLS
        ys, xs = slice(r * TILE, (r + 1) * TILE), slice(c * TILE, (c + 1) * TILE)
        albedo[ys, xs], normal[ys, xs], orm[ys, xs] = inset_image(al), inset_image(nm), inset_image(om)
        lows.append(low)
        if glass:
            glasses.append(glass)
    P = lambda f: os.path.join(BUILD, f)  # noqa: E731
    save_webp(P('weapons.webp'), albedo, quality=90)
    save_webp_raw(P('weapons-normal.webp'), normal, quality=88)
    save_webp_raw(P('weapons-orm.webp'), orm, quality=88)
    save_webp(P('weapons-lo.webp'), box_down(albedo), quality=88)
    save_webp_raw(P('weapons-orm-lo.webp'), box_down(orm), quality=86)
    glassmat = bpy.data.materials.new('dragonglass')
    for tag in ('', '-lo'):
        mat = gltf_material('weapons' + tag, P(f'weapons{tag}.webp'), None if tag else P('weapons-normal.webp'),
                            orm_path=P('weapons-orm.webp' if not tag else 'weapons-orm-lo.webp'))
        obs = []
        for i, (name, low) in enumerate(zip(names, lows)):
            ob = low.copy()
            ob.data = low.data.copy()
            ob.hide_render = False
            sc.collection.objects.link(ob)
            tris = ITEMS[name]['tris' if not tag else 'trisLo']
            if tri_count(ob) > tris:
                dm = ob.modifiers.new('dec', 'DECIMATE')
                dm.ratio = tris / tri_count(ob)
            into_tile(ob, i, rows)
            ob.data.materials.clear()
            ob.data.materials.append(mat)
            obs.append(ob)
        for g in glasses:
            ob = g.copy()
            ob.data = g.data.copy()
            ob.hide_render = False
            sc.collection.objects.link(ob)
            ob.data.materials.clear()
            ob.data.materials.append(glassmat)
            for uvl in list(ob.data.uv_layers):
                ob.data.uv_layers.remove(uvl)
            obs.append(ob)
        srcs = lows + glasses
        for s in srcs:
            s.name = s.name + '-src'
        for ob, s in zip(obs, srcs):
            ob.name = s.name[:-4]
        export(os.path.join(OUT, f'weapons{tag}.glb'), obs, 'weapons', extras=True)
        for ob in obs:
            bpy.data.objects.remove(ob)
        for s in srcs:
            s.name = s.name[:-4]
    log('weapons', f'done in {time.time() - t0:.0f}s ->', OUT)


main()
