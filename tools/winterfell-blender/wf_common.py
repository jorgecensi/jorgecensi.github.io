"""Helpers shared by the Winterfell Blender scripts (imported from the script's own folder)."""
import math
import os
import sys

import bpy
import numpy as np


def script_args():
    """Positional arguments and --key value options after Blender's own `--`."""
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    pos, opt, i = [], {}, 0
    while i < len(argv):
        if argv[i].startswith('--') and i + 1 < len(argv):
            opt[argv[i][2:]] = argv[i + 1]
            i += 2
        else:
            pos.append(argv[i])
            i += 1
    return pos, opt


def log(tag, *a):
    print(f'[{tag}]', *a, flush=True)


def srgb_to_linear(c):
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def b(v):
    """three.js coordinates (y up) to Blender's (z up)."""
    return (v[0], -v[2], v[1])


def use_nodes(idblock):
    # Blender 5 always uses nodes and deprecates the switch.
    try:
        idblock.use_nodes = True
    except (AttributeError, TypeError):
        pass


def setup_cycles(device='GPU', tag='blender'):
    """A clean scene rendering with Cycles on the first GPU backend that has a device (or the CPU)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = 'CYCLES'
    prefs = bpy.context.preferences.addons['cycles'].preferences
    for kind in (('OPTIX', 'CUDA', 'HIP', 'ONEAPI', 'METAL') if device.upper() == 'GPU' else ()):
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.get_devices()
        gpus = [d for d in prefs.devices if d.type == kind]
        if gpus:
            for d in prefs.devices:
                d.use = d.type == kind
            sc.cycles.device = 'GPU'
            log(tag, 'device', kind, ', '.join(d.name for d in gpus))
            break
    else:
        log(tag, 'device CPU')
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    return sc


def save_webp(path, rgb, quality=88, alpha=None):
    """Save scene-linear RGB (h x w x 3, row 0 at the bottom, as Blender stores images) as sRGB WebP."""
    h, w, _ = rgb.shape
    im = bpy.data.images.new(os.path.basename(path), w, h, alpha=alpha is not None)
    im.colorspace_settings.name = 'Non-Color'      # the bytes are sRGB-encoded here; store them as they are
    px = np.ones((h, w, 4), np.float32)
    px[..., :3] = linear_to_srgb(rgb)
    if alpha is not None:
        px[..., 3] = alpha
    im.pixels.foreach_set(px.ravel())
    im.file_format = 'WEBP'
    im.filepath_raw = path
    try:
        im.save(filepath=path, quality=quality)
    except TypeError:
        im.save()
    bpy.data.images.remove(im)


def save_webp_raw(path, data, quality=90):
    """Save values already in 0..1 (normal maps, masks) without any colour transform."""
    h, w, c = data.shape
    im = bpy.data.images.new(os.path.basename(path), w, h, alpha=c == 4)
    im.colorspace_settings.name = 'Non-Color'
    px = np.ones((h, w, 4), np.float32)
    px[..., :c] = np.clip(data, 0, 1)
    im.pixels.foreach_set(px.ravel())
    im.file_format = 'WEBP'
    im.filepath_raw = path
    try:
        im.save(filepath=path, quality=quality)
    except TypeError:
        im.save()
    bpy.data.images.remove(im)


def image_array(img):
    a = np.empty(img.size[0] * img.size[1] * 4, np.float32)
    img.pixels.foreach_get(a)
    return a.reshape(img.size[1], img.size[0], 4)


def box_down(a, f=2):
    h, w = a.shape[:2]
    return a.reshape(h // f, f, w // f, f, *a.shape[2:]).mean(axis=(1, 3))


def node(nt, kind, **inputs):
    """Add a node and set its inputs by name (or index), and plain attributes with a leading underscore."""
    n = nt.nodes.new(kind)
    for k, v in inputs.items():
        if k.startswith('_'):
            setattr(n, k[1:], v)
        else:
            n.inputs[k].default_value = v
    return n


def link(nt, a, b_):
    """link(nt, (node, output), (node, input)); outputs and inputs by name or index."""
    nt.links.new(a[0].outputs[a[1]], b_[0].inputs[b_[1]])


def gltf_material(name, base_path, normal_path=None, alpha=False, orm_path=None):
    """A plain glTF material: a base colour texture, an optional tangent-space normal map, alpha-tested if asked. With
    orm_path, roughness (green) and metalness (blue) come from that texture, as glTF packs them."""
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
    if orm_path:
        orm = node(nt, 'ShaderNodeTexImage')
        orm.image = bpy.data.images.load(orm_path)
        orm.image.colorspace_settings.name = 'Non-Color'
        sep = node(nt, 'ShaderNodeSeparateColor')
        link(nt, (orm, 'Color'), (sep, 0))
        link(nt, (sep, 1), (bsdf, 'Roughness'))
        link(nt, (sep, 2), (bsdf, 'Metallic'))
    return m


def export(path, objs, tag='blender', extras=False):
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', use_selection=True, export_image_format='WEBP',
                              export_yup=True, export_apply=True, export_texcoords=True, export_normals=True,
                              export_tangents=False, export_materials='EXPORT', export_animations=False,
                              export_extras=extras)
    log(tag, os.path.basename(path), f'{os.path.getsize(path) / 1024:.0f} KB')


def tri_count(ob):
    return sum(len(p.vertices) - 2 for p in ob.data.polygons)
