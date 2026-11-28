"""Render Winterfell's 360-degree night sky, headless:

    blender -b --factory-startup -P render_sky.py -- build/world.json ../../winterfell/sky [--width 4096] [--samples 64] [--device cpu]

An equirectangular panorama from the middle of the castle: a high, thin deck of volumetric cloud lit by the moon (Cycles),
over stars, the milky band and the moon itself, which are drawn here in numpy at the output resolution, crisp, rather
than rendered (the denoiser would wipe out stars a pixel wide). Cycles renders the deck twice: once lit, once as pure
transmittance (the background seen by camera rays only, no lights), and the stars show through by that transmittance.
The moon sits where the game's moonlight comes from (MOON_DIR, from world.json). Writes sky.webp (width x width/2) and
sky-lo.webp (half that).

The game samples it by view direction (three.js axes): u = 0.75 + atan2(z, x) / 2pi, v = 0.5 + asin(y) / pi, with v = 1
at the top of the image. Values are scene-linear and as dark as the game wants them; the sky shader brightens the moon
disc for the bloom and draws its own lower, drifting cloud deck over this one.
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
from wf_common import b, box_down, image_array, link, log, node, save_webp, script_args, setup_cycles, use_nodes  # noqa: E402

pos, opt = script_args()
WORLD = os.path.abspath(pos[0] if pos else 'build/world.json')
OUT = os.path.abspath(pos[1] if len(pos) > 1 else '../../winterfell/sky')
WIDTH = int(opt.get('width', 4096))
SAMPLES = int(opt.get('samples', 64))
DEVICE = opt.get('device', 'GPU')

MOON_RADIUS = math.radians(2.4)     # as the game draws it (the sky shader's moon brightening matches this size)
ZENITH = (0.0007, 0.0012, 0.0032)   # scene-linear, as dark as the game's painted sky was
HORIZON = (0.0024, 0.0036, 0.0085)
rng = np.random.default_rng(8501)


# ── Cycles: the cloud deck ──

def gradient_world(sc, camera_only_white=False):
    """The sky gradient as Cycles' world; or, for the transmittance pass, white seen by camera rays only."""
    w = bpy.data.worlds.new('sky')
    sc.world = w
    use_nodes(w)
    nt = w.node_tree
    nt.nodes.clear()
    out = node(nt, 'ShaderNodeOutputWorld')
    bg = node(nt, 'ShaderNodeBackground', Strength=1.0)
    link(nt, (bg, 0), (out, 'Surface'))
    if camera_only_white:
        lp = node(nt, 'ShaderNodeLightPath')
        link(nt, (lp, 'Is Camera Ray'), (bg, 'Strength'))
        bg.inputs['Color'].default_value = (1, 1, 1, 1)
        return
    coord = node(nt, 'ShaderNodeTexCoord')
    sep = node(nt, 'ShaderNodeSeparateXYZ')
    link(nt, (coord, 'Generated'), (sep, 0))
    el = node(nt, 'ShaderNodeMapRange', **{'From Min': 0.0, 'From Max': 0.6})
    link(nt, (sep, 'Z'), (el, 'Value'))
    grad = node(nt, 'ShaderNodeMix', _data_type='RGBA', A=(*HORIZON, 1), B=(*ZENITH, 1))
    link(nt, (el, 'Result'), (grad, 'Factor'))
    link(nt, (grad, 'Result'), (bg, 'Color'))


def cloud_deck(sc, moon):
    """A slab of heterogeneous volume 1.3-1.7 km up and 48 km across, lit by a sun lamp from the moon."""
    bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1500))
    ob = bpy.context.active_object
    ob.scale = (24000, 24000, 200)
    mat = bpy.data.materials.new('clouds')
    use_nodes(mat)
    nt = mat.node_tree
    nt.nodes.clear()
    out = node(nt, 'ShaderNodeOutputMaterial')
    coord = node(nt, 'ShaderNodeTexCoord')
    # Object coordinates run -1..1 on every axis of the slab; this makes one unit 1 km in all three.
    mp = node(nt, 'ShaderNodeMapping', Scale=(24.0, 24.0, 0.2))
    link(nt, (coord, 'Object'), (mp, 'Vector'))
    nz = node(nt, 'ShaderNodeTexNoise', Scale=0.9, Detail=10.0, Roughness=0.6, Distortion=0.3)
    nz.noise_dimensions = '3D'
    link(nt, (mp, 'Vector'), (nz, 'Vector'))
    # Streaks: the same noise sampled through a long stretch, for wind-drawn bands.
    mp2 = node(nt, 'ShaderNodeMapping', Scale=(6.0, 30.0, 0.2), Rotation=(0, 0, 0.6))
    link(nt, (coord, 'Object'), (mp2, 'Vector'))
    nz2 = node(nt, 'ShaderNodeTexNoise', Scale=0.7, Detail=6.0, Roughness=0.55)
    link(nt, (mp2, 'Vector'), (nz2, 'Vector'))
    mix = node(nt, 'ShaderNodeMath', _operation='MULTIPLY_ADD')
    mix.inputs[1].default_value = 0.6
    link(nt, (nz, 'Fac'), (mix, 0))
    m2 = node(nt, 'ShaderNodeMath', _operation='MULTIPLY')
    m2.inputs[1].default_value = 0.4
    link(nt, (nz2, 'Fac'), (m2, 0))
    link(nt, (m2, 0), (mix, 2))
    shape = node(nt, 'ShaderNodeMapRange', **{'From Min': 0.5, 'From Max': 0.66})
    link(nt, (mix, 0), (shape, 'Value'))
    sep = node(nt, 'ShaderNodeSeparateXYZ')
    link(nt, (coord, 'Object'), (sep, 0))
    ab = node(nt, 'ShaderNodeMath', _operation='ABSOLUTE')
    link(nt, (sep, 'Z'), (ab, 0))
    prof = node(nt, 'ShaderNodeMapRange', **{'From Min': 1.0, 'From Max': 0.25})
    link(nt, (ab, 0), (prof, 'Value'))
    dens = node(nt, 'ShaderNodeMath', _operation='MULTIPLY')
    link(nt, (shape, 'Result'), (dens, 0))
    link(nt, (prof, 'Result'), (dens, 1))
    dk = node(nt, 'ShaderNodeMath', _operation='MULTIPLY')
    dk.inputs[1].default_value = 0.004
    link(nt, (dens, 0), (dk, 0))
    vol = node(nt, 'ShaderNodeVolumePrincipled', Color=(0.85, 0.88, 0.95, 1), Anisotropy=0.6)
    link(nt, (dk, 0), (vol, 'Density'))
    link(nt, (vol, 0), (out, 'Volume'))
    ob.data.materials.append(mat)

    sun = bpy.data.objects.new('moon', bpy.data.lights.new('moon', 'SUN'))
    sun.data.color = (0.72, 0.8, 1.0)
    sun.data.energy = 0.3
    sun.data.angle = MOON_RADIUS * 2
    sun.rotation_euler = Vector(moon).to_track_quat('Z', 'Y').to_euler()
    sc.collection.objects.link(sun)
    return sun


def render(sc, path):
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)
    img = bpy.data.images.load(path, check_existing=False)
    a = image_array(img)[..., :3].astype(np.float64)
    bpy.data.images.remove(img)
    os.remove(path)
    return a


# ── numpy: stars, the milky band, the moon ──

def directions(w, h):
    """Unit view direction (three.js axes) of every pixel; row 0 is the bottom of the image."""
    u = (np.arange(w) + 0.5) / w
    v = (np.arange(h) + 0.5) / h
    th = (u - 0.75) * 2 * np.pi
    el = (v - 0.5) * np.pi
    TH, EL = np.meshgrid(th, el)
    return np.stack([np.cos(EL) * np.cos(TH), np.sin(EL), np.cos(EL) * np.sin(TH)], -1), EL


def value_noise(w, h, cells, octaves, seed):
    """Tileable-in-x fractal value noise on the equirect grid, 0..1."""
    r = np.random.default_rng(seed)
    out = np.zeros((h, w))
    amp, tot = 1.0, 0.0
    for o in range(octaves):
        cx, cy = cells * 2 ** o, max(2, cells * 2 ** o // 2)
        g = r.random((cy + 1, cx))
        g = np.concatenate([g, g[:, :1]], 1)                    # wrap in x
        x = np.linspace(0, cx, w, endpoint=False)
        y = np.linspace(0, cy, h)
        x0 = np.floor(x).astype(int)
        y0 = np.minimum(np.floor(y).astype(int), cy - 1)
        fx = x - x0
        fy = y - y0
        fx = fx * fx * (3 - 2 * fx)
        fy = fy * fy * (3 - 2 * fy)
        a = g[y0][:, x0] * (1 - fx) + g[y0][:, x0 + 1] * fx
        c = g[y0 + 1][:, x0] * (1 - fx) + g[y0 + 1][:, x0 + 1] * fx
        out += amp * (a * (1 - fy[:, None]) + c * fy[:, None])
        tot += amp
        amp *= 0.55
    return out / tot


def splat_stars(img, n, bright, band_w, band_bias):
    """Point stars as small Gaussians, denser in the milky band; sizes in output pixels."""
    h, w, _ = img.shape
    # Uniform on the sphere above -5 degrees, then thinned outside the band.
    k = int(n * 2.5)
    y = rng.uniform(-0.09, 1, k)
    th = rng.uniform(0, 2 * np.pi, k)
    c = np.sqrt(1 - y * y)
    d = np.stack([c * np.cos(th), y, c * np.sin(th)], -1)
    keep = rng.random(k) < (1 - band_bias) + band_bias * band_w(d)
    d, y, th = d[keep][:n], y[keep][:n], th[keep][:n]
    m = len(d)
    lum = bright * rng.pareto(1.6, m).clip(0, 60) / 60 + bright * 0.004
    temp = rng.random(m)
    col = np.stack([0.75 + 0.35 * (1 - temp), 0.85 + 0.1 * (1 - abs(temp - 0.5)), 0.7 + 0.4 * temp], -1)
    el = np.arcsin(y)
    px = ((th / (2 * np.pi) + 0.75) % 1) * w - 0.5
    py = (el / np.pi + 0.5) * h - 0.5
    sx = 0.55 / np.maximum(np.cos(el), 0.05)
    for i in range(m):
        x0, y0 = int(round(px[i])), int(round(py[i]))
        rx = int(math.ceil(sx[i] * 2.5))
        xs = np.arange(x0 - rx, x0 + rx + 1)
        ys = np.arange(max(y0 - 2, 0), min(y0 + 3, h))
        if len(ys) == 0:
            continue
        gx = np.exp(-0.5 * ((xs - px[i]) / sx[i]) ** 2)
        gy = np.exp(-0.5 * ((ys - py[i]) / 0.55) ** 2)
        g = gy[:, None] * gx[None, :]
        g *= lum[i] / max(g.sum(), 1e-9) * (1 / np.maximum(np.cos(el[i]), 0.05))   # same flux whatever the stretch
        img[ys[:, None], xs[None, :] % w] += g[..., None] * col[i]


def stars_and_moon(w, h, moon):
    D, EL = directions(w, h)
    img = np.zeros((h, w, 3))
    axis = np.array([0.35, 0.76, 0.55])
    axis /= np.linalg.norm(axis)
    band_w = lambda d: np.exp(-((d @ axis) / 0.2) ** 2)       # noqa: E731
    # The milky band: a broad glow broken by dark lanes.
    glow = band_w(D)
    lanes = value_noise(w, h, 24, 6, 8602)
    clump = value_noise(w, h, 10, 5, 8603)
    milky = glow * np.clip((clump - 0.35) * 1.8, 0, 1) * (0.55 + 0.45 * np.clip((lanes - 0.42) * 4, 0, 1))
    img += milky[..., None] * np.array([0.0024, 0.0027, 0.0036])
    # Stars: a few bright, many faint, packed into the band.
    scale = w / 4096
    splat_stars(img, int(5200 * min(1, scale + 0.25)), 0.9, band_w, 0.0)
    splat_stars(img, int(9000 * min(1, scale + 0.25)), 0.08, band_w, 0.85)
    # The moon: a disc with limb darkening and soft maria, by local coordinates on the disc.
    mv = np.array(moon) / np.linalg.norm(moon)
    cosang = np.clip(D @ mv, -1, 1)
    ang = np.arccos(cosang)
    near = ang < MOON_RADIUS * 1.3
    e1 = np.cross(mv, [0, 1, 0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(e1, mv)
    lx = (D[near] @ e1) / math.sin(MOON_RADIUS)
    ly = (D[near] @ e2) / math.sin(MOON_RADIUS)
    r = np.sqrt(lx * lx + ly * ly)
    maria = np.zeros_like(r)
    for cx, cy, cr, a in [(-0.42, 0.02, 0.36, 0.9), (-0.2, 0.42, 0.26, 1), (0.14, 0.42, 0.17, 0.9), (0.3, 0.12, 0.2, 1),
                          (0.62, 0.24, 0.1, 0.8), (-0.12, -0.4, 0.17, 0.75), (0.5, -0.14, 0.12, 0.65), (-0.62, -0.3, 0.14, 0.6)]:
        maria += a * np.exp(-((lx - cx) ** 2 + (ly - cy) ** 2) / (cr * cr) * 1.3)
    mott = 0.5 * np.sin(lx * 23 + np.sin(ly * 17) * 2) * np.sin(ly * 19 + np.sin(lx * 13))
    tone = (1 - 0.32 * np.clip(maria, 0, 1)) * (1 + 0.04 * mott) * (0.74 + 0.26 * np.sqrt(np.clip(1 - r * r, 0, 1)))
    edge = np.clip((1 - r) / 0.04, 0, 1)
    disc = np.zeros(D.shape[:2])
    disc[near] = 0.92 * tone * edge
    # The disc replaces the stars behind it.
    img *= (1 - np.clip(disc / 0.5, 0, 1))[..., None]
    img += disc[..., None] * np.array([0.98, 0.99, 1.0])
    halo = 0.05 * np.exp(-ang / math.radians(2.5)) + 0.006 * np.exp(-ang / math.radians(14))
    return img, halo[..., None] * np.array([0.7, 0.8, 1.0]), D


def main():
    t0 = time.time()
    world = json.load(open(WORLD))
    moon3 = world['moon']['dir']
    sc = setup_cycles(DEVICE, 'sky')
    sc.cycles.samples = SAMPLES
    sc.cycles.use_denoising = True
    sc.cycles.max_bounces = 4
    sc.cycles.volume_bounces = 1
    h = WIDTH // 2
    sc.render.resolution_x, sc.render.resolution_y = WIDTH, h
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = 'OPEN_EXR'
    sc.render.image_settings.color_depth = '32'

    cam = bpy.data.objects.new('cam', bpy.data.cameras.new('cam'))
    sc.collection.objects.link(cam)
    sc.camera = cam
    cam.data.type = 'PANO'
    try:
        cam.data.panorama_type = 'EQUIRECTANGULAR'
    except (AttributeError, TypeError):
        cam.data.cycles.panorama_type = 'EQUIRECTANGULAR'
    cam.data.clip_end = 1e6          # the deck is kilometres away
    # Looking along Blender +Y (three.js -Z) puts three's -Z at u = 0.5, +X at 0.75, +Z at 0 (checked with a test render).
    cam.rotation_euler = (math.pi / 2, 0, 0)

    sun = cloud_deck(sc, b(moon3))
    os.makedirs(OUT, exist_ok=True)
    gradient_world(sc)
    lit = render(sc, os.path.join(OUT, '_lit.exr'))
    log('sky', f'clouds lit, {time.time() - t0:.0f}s')
    gradient_world(sc, camera_only_white=True)
    sun.hide_render = True
    trans = render(sc, os.path.join(OUT, '_trans.exr')).mean(-1, keepdims=True).clip(0, 1)
    log('sky', f'transmittance, {time.time() - t0:.0f}s, mean cover {1 - trans[h // 2:].mean():.2f}')

    pts, halo, _ = stars_and_moon(WIDTH, h, moon3)
    rgb = lit + trans * pts + halo * (0.5 + 0.5 * trans)
    # Below the horizon the game shows fog; keep the file cheap there.
    cut = h // 2 - h // 40
    rgb[:cut] = (lit + halo)[cut]       # the row without its stars, or they would smear into streaks
    save_webp(os.path.join(OUT, 'sky.webp'), rgb, quality=90)
    save_webp(os.path.join(OUT, 'sky-lo.webp'), box_down(rgb), quality=88)
    log('sky', f'{WIDTH}x{h}, {SAMPLES} samples, {time.time() - t0:.0f}s ->', OUT,
        'mean', f'{rgb[h // 2:].mean():.4f}', 'peak', f'{rgb.max():.2f}')


main()
