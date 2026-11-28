"""Model the godswood's weirwood and export it as glTF, headless:

    blender -b --factory-startup -P make_weirwood.py -- ../../winterfell/models [--device cpu] [--level 5]

Writes weirwood.glb (desktop: about 11k triangles, 1024 px bark textures) and weirwood-lo.glb (phones: decimated, 512 px),
each with two meshes: `trunk` (baked bark colour with ambient occlusion, and a tangent-space normal map) and `leaves`
(alpha-tested cards with a red leaf atlas, double-sided). The tree stands at the origin in glTF axes (y up) with its
face towards +z, the way game.js placed the old procedural one (GROVE.treeX/treeZ); its trunk stays inside the
collision box game.js gives it (+-1.9 m), and the canopy spans 8-11.5 m up like the old one.

How: a skeleton of trunk, roots, limbs and forks is turned into a surface by Blender's skin modifier and smoothed by
subdivision. A dense copy (subdivision --level, default 5) gets the carving in its geometry: fluted, twisting bark,
the face (eye hollows under a heavy brow, a nose ridge, a gaping mouth) and red sap weeping from eyes and mouth as vertex
colour. Cycles bakes that copy's colour, ambient occlusion and normals onto a light copy (subdivision 3 with the
flutes and the face carved in too, then decimated to about 11k triangles), which is what the game draws.
"""
import math
import os
import random
import sys
import time

import bpy
import bmesh
import numpy as np
from mathutils import Vector, noise

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wf_common import box_down, image_array, link, log, node, save_webp, save_webp_raw, script_args, setup_cycles, use_nodes  # noqa: E402

pos, opt = script_args()
OUT = os.path.abspath(pos[0] if pos else '../../winterfell/models')
DEVICE = opt.get('device', 'GPU')
LEVEL = int(opt.get('level', 5))
TEX = 1024
BUILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build', 'weirwood')

BONE = np.array([0.62, 0.6, 0.55])
GROOVE = np.array([0.3, 0.28, 0.26])
SAP = np.array([0.3, 0.028, 0.024])
SAP_DARK = np.array([0.1, 0.01, 0.01])
FACE_Z = 3.7          # height of the face's centre on the trunk (game.js: eyes at 4.1, mouth at 3.3)


def smooth(a, b_, x):
    t = min(max((x - a) / (b_ - a), 0.0), 1.0)
    return t * t * (3 - 2 * t)


def lerp(a, b_, t):
    return a + (b_ - a) * t


# ── Skeleton (Blender axes: z up, the face looks along -y, which is glTF/three.js +z) ──

def sway(z):
    return Vector((0.18 * math.sin(z * 0.55), 0.08 * math.sin(z * 0.4 + 1.0), z))


def trunk_radius(z):
    return lerp(1.2, 0.72, smooth(0, 7, z) ** 0.8) + 0.28 * math.exp(-z / 0.4)


def skeleton():
    R = random.Random(701)
    verts, edges, radii = [], [], []

    def add(p, r, parent=None):
        verts.append(Vector(p))
        radii.append(r)
        i = len(verts) - 1
        if parent is not None:
            edges.append((parent, i))
        return i

    tz = [-0.25, 0.35, 0.9, 1.6, 2.4, 3.1, 3.8, 4.5, 5.2, 5.9, 6.5, 7.1]
    trunk = []
    for z in tz:
        trunk.append(add(sway(z), trunk_radius(max(z, 0)), trunk[-1] if trunk else None))
    # Roots: six, splayed and sinking into the ground; none straight in front, under the face.
    for k in range(6):
        a = (k / 6) * math.tau + 0.25 + R.uniform(-0.2, 0.2)
        d = Vector((math.cos(a), math.sin(a), 0))
        reach = R.uniform(2.0, 2.5)
        p = add(sway(0.35) + d * 0.9 + Vector((0, 0, 0.1)), 0.34, trunk[1])
        p = add(d * (reach * 0.62) + Vector((0, 0, -0.02)), 0.22, p)
        add(d * reach + Vector((0, 0, -0.32)), 0.1, p)
    # Limbs: six heavy branches twisting out and up from the crown, each with a fork; then a leader.
    tips = []
    crown = trunk[-3:]
    for k in range(6):
        a = (k / 6) * math.tau + R.uniform(-0.3, 0.3) + 0.4
        d = Vector((math.cos(a), math.sin(a), 0))
        side = Vector((-d.y, d.x, 0))
        reach, top = R.uniform(3.6, 5.0), R.uniform(8.6, 10.0)
        base_i = crown[k % 3]
        base = verts[base_i]
        prev = base_i
        pts = []
        NP = 5
        for i in range(1, NP + 1):
            t = i / NP
            r = reach * (1 - (1 - t) ** 1.6)
            wob = math.sin(t * 5 + k) * 0.35 * t
            p = base + d * r + side * wob
            p.z = lerp(base.z, top, t ** 0.75) + math.sin(t * 7 + k) * 0.2 * t
            prev = add(p, lerp(0.5, 0.07, t ** 0.8), prev)
            pts.append(prev)
        tips.append(verts[pts[-1]].copy())
        fb = pts[1]
        fa = a + (0.9 if k % 2 else -0.9)
        fd = Vector((math.cos(fa), math.sin(fa), 0))
        f = add(verts[fb] + fd * 0.9 + Vector((0, 0, 0.7)), 0.16, fb)
        f = add(verts[fb] + fd * 1.8 + Vector((0, 0, 1.2)), 0.09, f)
        add(verts[fb] + fd * 2.5 + Vector((0, 0, 1.6)), 0.04, f)
        tips.append(verts[fb] + fd * 2.5 + Vector((0, 0, 1.6)))
    p = add(sway(7.1) + Vector((0.2, 0.1, 1.4)), 0.4, trunk[-1])
    p = add(Vector((0.05, -0.15, 9.9)), 0.2, p)
    add(Vector((-0.1, 0.0, 11.0)), 0.05, p)
    tips.append(Vector((0, 0, 10.6)))
    return verts, edges, radii, tips


def skinned(verts, edges, radii, level, name):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], edges, [])
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    skin = ob.modifiers.new('skin', 'SKIN')
    skin.branch_smoothing = 0.6
    skin.use_smooth_shade = True
    for i, r in enumerate(radii):
        sv = me.skin_vertices[0].data[i]
        sv.radius = (r, r)
        sv.use_root = i == 0
    sub = ob.modifiers.new('sub', 'SUBSURF')
    sub.levels = sub.render_levels = level
    bpy.context.view_layer.objects.active = ob
    for o in bpy.context.scene.objects:
        o.select_set(o == ob)
    bpy.ops.object.convert(target='MESH')
    return ob


# ── Carving the dense copy ──

def face_height(u, v):
    """Relief of the face, metres outwards; u across the trunk (arc length, + to the tree's left), v up."""
    def g(cu, cv, ru, rv, a, rot=0.0):
        du, dv = u - cu, v - cv
        if rot:
            du, dv = du * math.cos(rot) - dv * math.sin(rot), du * math.sin(rot) + dv * math.cos(rot)
        return a * math.exp(-(du * du) / (ru * ru) - (dv * dv) / (rv * rv))
    h = 0.0
    for s in (-1, 1):
        h += g(s * 0.36, 4.08, 0.2, 0.09, -0.11, s * 0.28)        # eye hollows, slanting down to the nose: a scowl
        h += g(s * 0.38, 4.28, 0.3, 0.07, 0.06, -s * 0.3)         # the heavy brow over each
        h += g(s * 0.42, 3.62, 0.18, 0.2, 0.03)                    # cheeks
        h += g(s * 0.3, 3.18, 0.1, 0.12, -0.05)                    # mouth corners, pulled down
    h += g(0.0, 3.8, 0.075, 0.26, 0.08)                            # nose ridge
    h += g(0.0, 3.58, 0.13, 0.06, 0.05)                            # nostrils' bulb
    h += g(0.0, 3.26, 0.3, 0.12, -0.14)                            # the gaping mouth
    h += g(0.0, 3.08, 0.22, 0.05, 0.03)                            # lower lip
    return h * 1.5


def sap_amount(u, v, R):
    """0..1 red sap: in the eyes and mouth, and in runnels weeping down from them."""
    s = 0.0
    for c in (-0.36, 0.36):
        du, dv = u - c, v - 4.06
        s = max(s, math.exp(-(du * du) / 0.02 - (dv * dv) / 0.004))
        # runnels: a few thin streaks below each eye, wavering, thinning out as they fall
        for k, off in enumerate((-0.07, 0.0, 0.06)):
            if 2.4 < v < 4.05:
                x = c + off + 0.02 * math.sin(v * 9 + k * 2 + c * 5)
                fall = (4.05 - v) / (1.0 + 0.5 * k)
                w = 0.022 * (1 - min(fall, 1)) + 0.006
                if fall < 1:
                    s = max(s, math.exp(-((u - x) ** 2) / (w * w)) * (1 - fall * 0.7))
    du, dv = u, v - 3.26
    s = max(s, math.exp(-(du * du) / 0.06 - (dv * dv) / 0.008))
    return min(s, 1.0)


def carve(ob, detailed=True):
    """Displace along the normals: flutes and the face always; with `detailed`, the fine bark too, and the colour."""
    me = ob.data
    n = len(me.vertices)
    co = np.empty(n * 3)
    me.vertices.foreach_get('co', co)
    co = co.reshape(-1, 3)
    me.calc_normals() if hasattr(me, 'calc_normals') else None
    nr = np.empty(n * 3)
    me.vertices.foreach_get('normal', nr)
    nr = nr.reshape(-1, 3)
    R = random.Random(702)
    disp = np.zeros(n)
    col = np.zeros((n, 3))
    for i in range(n):
        x, y, z = co[i]
        c = sway(min(max(z, 0), 7.2))
        dx, dy = x - c.x, y - c.y
        rr = math.hypot(dx, dy)
        on_trunk = z < 7.0 and rr < trunk_radius(max(z, 0)) * 1.6 + 0.3
        p = Vector((x, y, z))
        rough = noise.fractal(p * 2.2, 0.6, 2.0, 4) * 0.025 + noise.noise(p * 9.0) * 0.008 if detailed else 0.0
        if on_trunk:
            ang = math.atan2(dy, dx)
            tw = z * 0.35
            fl = (0.06 + 0.12 * math.exp(-max(z, 0) / 0.7)) * (0.75 * math.sin(7 * ang + tw) + 0.25 * math.sin(12 * ang + 1.3 - tw))
            # The face is on the -y side (ang = -pi/2), between 2.5 and 4.9 m; the flutes calm there.
            da = (ang + math.pi / 2 + math.pi) % math.tau - math.pi
            u = -da * rr
            v = z
            face_w = math.exp(-(u * u) / 0.45) * smooth(2.5, 3.0, v) * (1 - smooth(4.6, 5.1, v))
            d = fl * (1 - 0.85 * face_w) + rough * (1 - 0.6 * face_w) + face_height(u, v) * face_w ** 0.5
            sap = sap_amount(u, v, R) * face_w ** 0.3
        else:
            d = rough + (noise.ridged_multi_fractal(p * 1.6, 0.8, 2.0, 3, 0.0, 2.0) * 0.012 if detailed else 0.0)
            sap = 0.0
        disp[i] = d
        # Colour: grooves greyer, ridges bone; sap blood-red, darker where it pools.
        g = min(max(0.5 - d / 0.1, 0.0), 1.0) * 0.65 + R.uniform(-0.05, 0.05)
        base = BONE + (GROOVE - BONE) * g
        red = SAP_DARK + (SAP - SAP_DARK) * min(1.0, sap * 1.4)
        col[i] = base + (red - base) * min(1.0, sap * 1.6)
    co += nr * disp[:, None]
    me.vertices.foreach_set('co', co.ravel())
    me.update()
    if not detailed:
        return ob
    attr = me.color_attributes.new('Col', 'FLOAT_COLOR', 'POINT')
    rgba = np.ones((n, 4))
    rgba[:, :3] = col
    attr.data.foreach_set('color', rgba.ravel())
    return ob


# ── Leaves ──

def leaf_atlas(size=512):
    """Four clusters of red five-lobed leaves on transparency, one per quadrant (RGBA, linear, row 0 at the bottom)."""
    R = np.random.default_rng(703)
    img = np.zeros((size, size, 4))
    half = size // 2
    yy, xx = np.mgrid[0:half, 0:half] + 0.5
    for q in range(4):
        tile = np.zeros((half, half, 4))
        for _ in range(34):
            cx, cy = R.uniform(0.14, 0.86, 2) * half
            s = R.uniform(0.065, 0.11) * half
            rot = R.uniform(0, math.tau)
            lx = ((xx - cx) * math.cos(rot) + (yy - cy) * math.sin(rot)) / s
            ly = (-(xx - cx) * math.sin(rot) + (yy - cy) * math.cos(rot)) / s
            rho = np.hypot(lx, ly)
            phi = np.arctan2(lx, ly)          # 0 = towards the leaf's tip
            reach = np.zeros_like(rho)
            for la, ll in ((0, 1.0), (1.2, 0.85), (-1.2, 0.85), (2.3, 0.5), (-2.3, 0.5)):
                c = np.clip(np.cos(phi - la), 0, 1) ** 6
                reach = np.maximum(reach, ll * c)
            edge = (0.36 + 0.64 * reach) * (1 + 0.035 * np.sin(phi * 34))
            inside = np.clip((edge - rho) * s * 0.9, 0, 1)
            stem = np.clip(1 - np.abs(lx) * s / 1.2, 0, 1) * (ly < 0) * (ly > -1.3) * (rho > 0.2)
            a = np.maximum(inside, stem * 0.9)
            # veins from the centre towards each lobe, darker; leaf colour varies leaf to leaf
            vein = 0.0
            for la in (0, 1.2, -1.2, 2.3, -2.3):
                dv = np.abs(np.sin(phi - la)) * rho
                vein = np.maximum(vein, np.clip(1 - dv * s / 0.9, 0, 1) * (np.cos(phi - la) > 0))
            base = np.array([R.uniform(0.26, 0.52), R.uniform(0.02, 0.06), R.uniform(0.015, 0.035)])
            shade = 1 - 0.25 * rho - 0.25 * vein
            rgb = base * shade[..., None]
            over = a[..., None]
            tile[..., :3] = tile[..., :3] * (1 - over) + rgb * over
            tile[..., 3] = np.maximum(tile[..., 3], a)
        oy, ox = (q // 2) * half, (q % 2) * half
        img[oy:oy + half, ox:ox + half] = tile
    return img


def leaf_cards(tips, count, R):
    """Cards round the crown and the branch tips, each showing one quadrant of the atlas."""
    centres = [(Vector((0, 0, 9.9)), 3.0, 1.6)]
    for t in tips:
        centres.append((Vector((t.x * 0.9, t.y * 0.9, min(max(t.z, 9.0), 10.2))), R.uniform(1.8, 2.3), R.uniform(1.2, 1.5)))
    verts, faces, uvs = [], [], []
    for i in range(count):
        c, r, ry = centres[i % len(centres)]
        # a point in the cluster's ellipsoid, biased to its outer shell
        while True:
            d = Vector((R.uniform(-1, 1), R.uniform(-1, 1), R.uniform(-1, 1)))
            if 0.35 < d.length <= 1:
                break
        d *= R.uniform(0.55, 1.0) ** 0.5 / d.length
        p = c + Vector((d.x * r, d.y * r, d.z * ry))
        out = (p - Vector((0, 0, 8.0))).normalized()
        nrm = (out + Vector((R.uniform(-0.8, 0.8), R.uniform(-0.8, 0.8), R.uniform(-0.2, 1.0)))).normalized()
        t1 = nrm.cross(Vector((0, 0, 1)))
        if t1.length < 1e-3:
            t1 = Vector((1, 0, 0))
        t1.normalize()
        t2 = nrm.cross(t1)
        spin = R.uniform(0, math.tau)
        a, b_ = t1 * math.cos(spin) + t2 * math.sin(spin), -t1 * math.sin(spin) + t2 * math.cos(spin)
        s = R.uniform(0.5, 0.75)
        base = len(verts)
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            verts.append(p + a * sx * s + b_ * sy * s)
        faces.append((base, base + 1, base + 2, base + 3))
        q = R.randrange(4)
        u0, v0 = (q % 2) * 0.5, (q // 2) * 0.5
        uvs += [(u0, v0), (u0 + 0.5, v0), (u0 + 0.5, v0 + 0.5), (u0, v0 + 0.5)]
    me = bpy.data.meshes.new('leaves')
    me.from_pydata([tuple(v) for v in verts], [], faces)
    uv = me.uv_layers.new(name='UVMap')
    for li, loop in enumerate(me.loops):
        uv.data[li].uv = uvs[loop.vertex_index]
    ob = bpy.data.objects.new('leaves', me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


# ── Baking and export ──

def bake_trunk(high, low, size):
    """Colour (with ambient occlusion) and tangent-space normals from the carved copy onto the light one."""
    sc = bpy.context.scene
    hm = bpy.data.materials.new('high')
    use_nodes(hm)
    nt = hm.node_tree
    nt.nodes.clear()
    attr = node(nt, 'ShaderNodeVertexColor', _layer_name='Col')
    em = node(nt, 'ShaderNodeEmission', Strength=1.0)
    out = node(nt, 'ShaderNodeOutputMaterial')
    link(nt, (attr, 'Color'), (em, 'Color'))
    link(nt, (em, 0), (out, 'Surface'))
    high.data.materials.append(hm)

    lm = bpy.data.materials.new('trunk')
    use_nodes(lm)
    low.data.materials.append(lm)
    bpy.context.view_layer.objects.active = low
    for o in sc.objects:
        o.select_set(o in (high, low))
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(angle_limit=math.radians(55), island_margin=4.0 / size)
    bpy.ops.object.mode_set(mode='OBJECT')
    for o in sc.objects:
        o.select_set(o in (high, low))
    bpy.context.view_layer.objects.active = low

    def bake(kind, samples, **kw):
        img = bpy.data.images.new(kind, size, size, float_buffer=True)
        tn = lm.node_tree.nodes.get('bake') or lm.node_tree.nodes.new('ShaderNodeTexImage')
        tn.name = 'bake'
        tn.image = img
        lm.node_tree.nodes.active = tn
        sc.cycles.samples = samples
        t = time.time()
        bpy.ops.object.bake(type=kind, use_selected_to_active=True, cage_extrusion=0.12, max_ray_distance=0.35,
                            margin=8, margin_type='EXTEND', **kw)
        log('weirwood', 'baked', kind, f'{time.time() - t:.0f}s')
        a = image_array(img)
        bpy.data.images.remove(img)
        return a

    color = bake('EMIT', 4)[..., :3]
    normal = bake('NORMAL', 4, normal_space='TANGENT')[..., :3]
    # Ambient occlusion of the carved copy itself, onto the light copy: the hollows of the face, the root crotches.
    hm2 = bpy.data.materials.new('ao')
    use_nodes(hm2)
    nt = hm2.node_tree
    nt.nodes.clear()
    ao = node(nt, 'ShaderNodeAmbientOcclusion', Distance=0.6, _samples=16)
    em = node(nt, 'ShaderNodeEmission', Strength=1.0)
    out = node(nt, 'ShaderNodeOutputMaterial')
    link(nt, (ao, 'AO'), (em, 'Color'))
    link(nt, (em, 0), (out, 'Surface'))
    high.data.materials[0] = hm2
    occl = bake('EMIT', 64)[..., :1]
    albedo = color * (0.45 + 0.55 * occl)
    return albedo, normal


def gltf_material(name, base_path, normal_path=None, alpha=False):
    m = bpy.data.materials.new(name)
    use_nodes(m)
    nt = m.node_tree
    nt.nodes.clear()
    out = node(nt, 'ShaderNodeOutputMaterial')
    bsdf = node(nt, 'ShaderNodeBsdfPrincipled', Roughness=0.85 if not alpha else 0.7)
    bsdf.inputs['Metallic'].default_value = 0.0
    link(nt, (bsdf, 0), (out, 'Surface'))
    tex = node(nt, 'ShaderNodeTexImage')
    tex.image = bpy.data.images.load(base_path)
    link(nt, (tex, 'Color'), (bsdf, 'Base Color'))
    if alpha:
        link(nt, (tex, 'Alpha'), (bsdf, 'Alpha'))
        try:
            m.blend_method = 'CLIP'      # the game alpha-tests the leaves whatever the exporter writes
        except (AttributeError, TypeError):
            pass
    if normal_path:
        nt_img = node(nt, 'ShaderNodeTexImage')
        nt_img.image = bpy.data.images.load(normal_path)
        nt_img.image.colorspace_settings.name = 'Non-Color'
        nm = node(nt, 'ShaderNodeNormalMap')
        link(nt, (nt_img, 'Color'), (nm, 'Color'))
        link(nt, (nm, 'Normal'), (bsdf, 'Normal'))
    return m


def export(path, objs):
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', use_selection=True, export_image_format='WEBP',
                              export_yup=True, export_apply=True, export_texcoords=True, export_normals=True,
                              export_tangents=False, export_materials='EXPORT', export_animations=False)
    log('weirwood', os.path.basename(path), f'{os.path.getsize(path) / 1024:.0f} KB')


def tri_count(ob):
    return sum(len(p.vertices) - 2 for p in ob.data.polygons)


def main():
    t0 = time.time()
    sc = setup_cycles(DEVICE, 'weirwood')
    sc.render.bake.target = 'IMAGE_TEXTURES'
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(BUILD, exist_ok=True)
    verts, edges, radii, tips = skeleton()
    low = skinned(verts, edges, radii, 3, 'trunk-src')
    carve(low, detailed=False)
    dec = low.modifiers.new('dec', 'DECIMATE')
    dec.ratio = 0.1
    bpy.context.view_layer.objects.active = low
    for o in sc.objects:
        o.select_set(o == low)
    bpy.ops.object.convert(target='MESH')
    high = skinned(verts, edges, radii, LEVEL, 'trunk-high')
    log('weirwood', f'skinned: low {tri_count(low)} tris, high {len(high.data.vertices)} verts, {time.time() - t0:.0f}s')
    carve(high)
    log('weirwood', f'carved, {time.time() - t0:.0f}s')

    albedo, normal = bake_trunk(high, low, TEX)
    paths = {}
    for tag, size in (('', TEX), ('-lo', TEX // 2)):
        a = albedo if size == TEX else box_down(albedo)
        n = normal if size == TEX else box_down(normal)
        paths[tag] = (os.path.join(BUILD, f'bark{tag}.webp'), os.path.join(BUILD, f'bark-normal{tag}.webp'))
        save_webp(paths[tag][0], a, quality=90)
        save_webp_raw(paths[tag][1], n, quality=92)
    atlas = leaf_atlas(512)
    for tag, im in (('', atlas), ('-lo', box_down(atlas))):
        save_webp(os.path.join(BUILD, f'leaves{tag}.webp'), im[..., :3], quality=90, alpha=im[..., 3])
    bpy.data.objects.remove(high)

    R = random.Random(704)
    for tag in ('', '-lo'):
        tr = low.copy()
        tr.data = low.data.copy()
        tr.name = 'trunk'
        sc.collection.objects.link(tr)
        if tag:
            dec = tr.modifiers.new('dec', 'DECIMATE')
            dec.ratio = 0.45     # about 5k triangles for phones
        tr.data.materials.clear()
        tr.data.materials.append(gltf_material('bark' + tag, *paths[tag]))
        lv = leaf_cards(tips, 520 if not tag else 300, R)
        lv.name = 'leaves'
        lv.data.materials.append(gltf_material('leaves' + tag, os.path.join(BUILD, f'leaves{tag}.webp'), alpha=True))
        export(os.path.join(OUT, f'weirwood{tag}.glb'), [tr, lv])
        bpy.data.objects.remove(tr)
        bpy.data.objects.remove(lv)
    log('weirwood', f'done in {time.time() - t0:.0f}s ->', OUT)


main()
