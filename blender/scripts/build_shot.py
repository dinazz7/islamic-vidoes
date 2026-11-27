"""Blender shot builder.  Runs INSIDE Blender:

    blender -b --factory-startup --python blender/scripts/build_shot.py -- shot.json

shot.json keys:
  environment   desert_dusk | desert_night | courtyard | arches_corridor | ocean_dusk |
                mountains_dawn | geometric_abstract | mosque_skyline_night
  camera_move   push_in | pull_out | pan_left | pan_right | orbit | crane_up | drift | still
  duration_s, render_fps, width, height, samples, max_bounces, seed
  out_dir       PNG frames are written as out_dir/frame_0001.png ...
  still         true -> render one frame (thumbnail / preview) to out_dir/still.png
  blend_path    optional: save the built .blend for later editing
  assets_dir    path to blender/assets

Everything is procedural (no downloaded models). Sacred figures are never modelled:
environments are architecture, nature, light and geometry only. Mosques are generic,
never a specific real sacred site.
"""
import json
import math
import os
import random
import sys

import bpy
import bmesh
from mathutils import Vector, Euler

ARGS = json.load(open(sys.argv[sys.argv.index("--") + 1]))
random.seed(ARGS.get("seed", 7))
ASSETS = ARGS.get("assets_dir", "")

PAL = {
    "beige": (0.807, 0.716, 0.552), "sandstone": (0.584, 0.402, 0.205), "emerald": (0.008, 0.075, 0.042),
    "gold": (0.479, 0.296, 0.099), "midnight": (0.007, 0.013, 0.045), "soft_white": (0.930, 0.900, 0.825),
}

# ------------------------------------------------------------------ helpers

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


def mat(name, color=(0.8, 0.8, 0.8), rough=0.6, metal=0.0, emission=None, strength=0.0,
        image=None, height=None, scale=1.0, bump=0.15, alpha=1.0, transmission=0.0):
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    if transmission:
        b.inputs["Transmission Weight"].default_value = transmission
    if emission:
        b.inputs["Emission Color"].default_value = (*emission, 1)
        b.inputs["Emission Strength"].default_value = strength
    if image and os.path.exists(image):
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Scale"].default_value = (scale, scale, scale)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.load(image, check_existing=True)
        nt.links.new(tc.outputs["UV"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], tex.inputs["Vector"])
        nt.links.new(tex.outputs["Color"], b.inputs["Base Color"])
        if height and os.path.exists(height):
            ht = nt.nodes.new("ShaderNodeTexImage")
            ht.image = bpy.data.images.load(height, check_existing=True)
            ht.image.colorspace_settings.name = "Non-Color"
            nt.links.new(mp.outputs["Vector"], ht.inputs["Vector"])
            bn = nt.nodes.new("ShaderNodeBump")
            bn.inputs["Strength"].default_value = bump
            nt.links.new(ht.outputs["Color"], bn.inputs["Height"])
            nt.links.new(bn.outputs["Normal"], b.inputs["Normal"])
    else:
        # subtle procedural variation so flat colours do not look CG-plastic
        tc = nt.nodes.new("ShaderNodeTexCoord")
        nz = nt.nodes.new("ShaderNodeTexNoise")
        nz.inputs["Scale"].default_value = 6.0 * scale
        nz.inputs["Detail"].default_value = 8.0
        bn = nt.nodes.new("ShaderNodeBump")
        bn.inputs["Strength"].default_value = bump * 0.5
        nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
        nt.links.new(nz.outputs["Fac"], bn.inputs["Height"])
        nt.links.new(bn.outputs["Normal"], b.inputs["Normal"])
    return m


def pattern(name):
    return (os.path.join(ASSETS, "patterns", f"{name}_color.png"),
            os.path.join(ASSETS, "patterns", f"{name}_height.png"))


def add_mesh(name, verts, faces, material=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    ob = link(bpy.data.objects.new(name, me))
    if material:
        ob.data.materials.append(material)
    return ob


def box(name, size, loc, material=None, rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc, rotation=rot)
    ob = bpy.context.object
    ob.name = name
    ob.scale = size
    bpy.ops.object.transform_apply(scale=True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.uv.cube_project(cube_size=1.0)
    bpy.ops.object.mode_set(mode="OBJECT")
    if material:
        ob.data.materials.append(material)
    return ob


def cylinder(name, r, depth, loc, material=None, verts=24, rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=r, depth=depth, location=loc, rotation=rot)
    ob = bpy.context.object
    ob.name = name
    bpy.ops.object.shade_smooth()
    if material:
        ob.data.materials.append(material)
    return ob


def plane(name, size, loc=(0, 0, 0), material=None, subdiv=0, uv_scale=1.0):
    bpy.ops.mesh.primitive_plane_add(size=size, location=loc)
    ob = bpy.context.object
    ob.name = name
    if uv_scale != 1.0:
        for d in ob.data.uv_layers.active.data:
            d.uv = d.uv * uv_scale
    if subdiv:
        mod = ob.modifiers.new("sub", "SUBSURF")
        mod.subdivision_type = "SIMPLE"
        mod.levels = mod.render_levels = subdiv
    if material:
        ob.data.materials.append(material)
    return ob


def arch_profile(opening_w, spring_h, segs=14):
    """Left half of an equilateral pointed arch: from springing point up to the apex."""
    R = opening_w
    cx = opening_w / 2
    pts = []
    for i in range(segs + 1):
        a = math.radians(180 - 60 * i / segs)
        pts.append((cx + R * math.cos(a), spring_h + R * math.sin(a)))
    return pts  # last point is (0, apex)


def arch_wall(name, width, height, thick, opening_w, spring_h, material, loc=(0, 0, 0), rot_z=0.0):
    """A wall panel with a pointed-arch opening, built as two simple polygons + solidify."""
    prof = arch_profile(opening_w, spring_h)
    left = [(-width / 2, 0), (-opening_w / 2, 0)] + prof + [(0, height), (-width / 2, height)]
    right = [(-x, z) for (x, z) in left][::-1]
    verts, faces = [], []
    for poly in (left, right):
        base = len(verts)
        verts += [(x, 0.0, z) for (x, z) in poly]
        faces.append(list(range(base, base + len(poly))))
    ob = add_mesh(name, verts, faces, material)
    sol = ob.modifiers.new("thick", "SOLIDIFY")
    sol.thickness = thick
    sol.offset = 0
    ob.location = loc
    ob.rotation_euler = (0, 0, rot_z)
    bpy.context.view_layer.objects.active = ob
    ob.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.cube_project(cube_size=2.0)
    bpy.ops.object.mode_set(mode="OBJECT")
    ob.select_set(False)
    # trim band along the arch edge
    return ob


def lantern(name, loc, glow=(1.0, 0.62, 0.28), strength=14.0, scale=1.0, hang=1.2, light=True):
    gold = mat("lantern_gold", PAL["gold"], rough=0.3, metal=1.0)
    glass = mat(f"lantern_glow", emission=glow, strength=strength, color=(1.0, 0.8, 0.55), rough=0.2)
    x, y, z = loc
    s = scale
    body = cylinder(f"{name}_glass", 0.12 * s, 0.28 * s, (x, y, z), glass, verts=8)
    cap = cylinder(f"{name}_cap", 0.15 * s, 0.05 * s, (x, y, z + 0.165 * s), gold, verts=8)
    bpy.ops.mesh.primitive_cone_add(vertices=8, radius1=0.15 * s, radius2=0.01, depth=0.18 * s,
                                    location=(x, y, z + 0.28 * s))
    dome = bpy.context.object
    dome.data.materials.append(gold)
    base = cylinder(f"{name}_base", 0.13 * s, 0.04 * s, (x, y, z - 0.16 * s), gold, verts=8)
    if hang > 0:
        cylinder(f"{name}_chain", 0.006, hang, (x, y, z + 0.37 * s + hang / 2), gold, verts=6)
    if not light:
        return body
    bpy.ops.object.light_add(type="POINT", location=(x, y, z))
    L = bpy.context.object
    L.data.energy = 25 * s
    L.data.color = glow
    L.data.shadow_soft_size = 0.1
    return body


def dome_building(name, loc, r=3.0, drum_h=1.6, base=(8, 8, 5), material=None, dome_mat=None):
    x, y, z = loc
    box(f"{name}_base", base, (x, y, z + base[2] / 2), material)
    cylinder(f"{name}_drum", r * 1.02, drum_h, (x, y, z + base[2] + drum_h / 2), material, verts=32)
    bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=r, location=(x, y, z + base[2] + drum_h))
    d = bpy.context.object
    d.scale.z = 1.25
    bpy.ops.object.shade_smooth()
    d.data.materials.append(dome_mat or material)
    bpy.ops.mesh.primitive_cone_add(vertices=12, radius1=0.12, radius2=0.0, depth=1.2,
                                    location=(x, y, z + base[2] + drum_h + r * 1.25 + 0.5))
    bpy.context.object.data.materials.append(mat("finial_gold", PAL["gold"], rough=0.25, metal=1.0))


def minaret(name, loc, h=16, r=0.7, material=None, cap_mat=None):
    x, y, z = loc
    cylinder(f"{name}_shaft", r, h, (x, y, z + h / 2), material, verts=16)
    cylinder(f"{name}_balcony", r * 1.45, 0.35, (x, y, z + h * 0.72), material, verts=16)
    cylinder(f"{name}_top", r * 0.8, h * 0.12, (x, y, z + h + h * 0.06), material, verts=16)
    bpy.ops.mesh.primitive_cone_add(vertices=16, radius1=r * 0.95, radius2=0.0, depth=r * 3.2,
                                    location=(x, y, z + h * 1.12 + r * 1.6))
    bpy.context.object.data.materials.append(cap_mat or material)


def crescent(loc, size=1.0, strength=6.0, facing=None):
    """A flat emissive crescent moon (disc minus an offset disc)."""
    mmat = mat("moon", emission=(1.0, 0.93, 0.78), strength=strength, color=(1, 1, 1))
    bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=size, depth=0.05, location=loc, rotation=(math.pi / 2, 0, 0))
    moon = bpy.context.object
    bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=size * 0.86, depth=0.5,
                                        location=(loc[0] + size * 0.42, loc[1], loc[2] + size * 0.18),
                                        rotation=(math.pi / 2, 0, 0))
    cut = bpy.context.object
    mod = moon.modifiers.new("cut", "BOOLEAN")
    mod.object = cut
    mod.operation = "DIFFERENCE"
    bpy.context.view_layer.objects.active = moon
    bpy.ops.object.modifier_apply(modifier="cut")
    bpy.data.objects.remove(cut)
    moon.data.materials.append(mmat)
    moon.visible_shadow = False
    if facing is not None:
        d = Vector(facing) - Vector(loc)
        moon.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    return moon


# ------------------------------------------------------------------ worlds

def world_sky(sun_elev_deg, sun_rot_deg, strength=1.0, dust=1.5, air=1.0):
    w = bpy.data.worlds.new("sky")
    bpy.context.scene.world = w
    w.use_nodes = True
    nt = w.node_tree
    sky = nt.nodes.new("ShaderNodeTexSky")
    sky.sky_type = "NISHITA"
    sky.sun_elevation = math.radians(sun_elev_deg)
    sky.sun_rotation = math.radians(sun_rot_deg)
    sky.dust_density = dust
    sky.air_density = air
    sky.sun_disc = True
    sky.sun_size = math.radians(1.2)
    bg = nt.nodes["Background"]
    bg.inputs["Strength"].default_value = strength
    nt.links.new(sky.outputs["Color"], bg.inputs["Color"])
    return w


def world_night(star_density=1.0, horizon=(0.030, 0.040, 0.085), zenith=(0.001, 0.002, 0.010), strength=1.0):
    w = bpy.data.worlds.new("night")
    bpy.context.scene.world = w
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Generated"], sep.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.48
    ramp.color_ramp.elements[0].color = (*horizon, 1)
    ramp.color_ramp.elements[1].position = 0.75
    ramp.color_ramp.elements[1].color = (*zenith, 1)
    nt.links.new(sep.outputs["Z"], ramp.inputs["Fac"])
    # stars: tiny voronoi cells, thresholded
    vor = nt.nodes.new("ShaderNodeTexVoronoi")
    vor.inputs["Scale"].default_value = 260.0 * star_density
    vor.inputs["Randomness"].default_value = 1.0
    nt.links.new(tc.outputs["Generated"], vor.inputs["Vector"])
    sr = nt.nodes.new("ShaderNodeValToRGB")
    sr.color_ramp.elements[0].position = 0.0
    sr.color_ramp.elements[0].color = (1, 1, 1, 1)
    sr.color_ramp.elements[1].position = 0.07
    sr.color_ramp.elements[1].color = (0, 0, 0, 1)
    nt.links.new(vor.outputs["Distance"], sr.inputs["Fac"])
    rnd = nt.nodes.new("ShaderNodeMath")
    rnd.operation = "GREATER_THAN"
    rnd.inputs[1].default_value = 0.72  # only a fraction of cells host a star
    nt.links.new(vor.outputs["Color"], rnd.inputs[0])
    m1 = nt.nodes.new("ShaderNodeMixRGB")
    m1.blend_type = "MULTIPLY"
    m1.inputs["Fac"].default_value = 1.0
    nt.links.new(sr.outputs["Color"], m1.inputs[1])
    nt.links.new(rnd.outputs[0], m1.inputs[2])
    # fade stars toward the horizon
    hz = nt.nodes.new("ShaderNodeMapRange")
    hz.inputs["From Min"].default_value = 0.5
    hz.inputs["From Max"].default_value = 0.65
    nt.links.new(sep.outputs["Z"], hz.inputs["Value"])
    m2 = nt.nodes.new("ShaderNodeMath")
    m2.operation = "MULTIPLY"
    nt.links.new(m1.outputs["Color"], m2.inputs[0])
    nt.links.new(hz.outputs["Result"], m2.inputs[1])
    m3 = nt.nodes.new("ShaderNodeMath")
    m3.operation = "MULTIPLY"
    m3.inputs[1].default_value = 6.0
    nt.links.new(m2.outputs[0], m3.inputs[0])
    add = nt.nodes.new("ShaderNodeMixRGB")
    add.blend_type = "ADD"
    add.inputs["Fac"].default_value = 1.0
    nt.links.new(ramp.outputs["Color"], add.inputs[1])
    nt.links.new(m3.outputs[0], add.inputs[2])
    nt.links.new(add.outputs["Color"], bg.inputs["Color"])
    bg.inputs["Strength"].default_value = strength
    return w


def sun(rot_deg=(50, 0, 30), energy=3.0, color=(1.0, 0.85, 0.65), angle=1.5):
    bpy.ops.object.light_add(type="SUN", rotation=tuple(math.radians(a) for a in rot_deg))
    s = bpy.context.object
    s.data.energy = energy
    s.data.color = color
    s.data.angle = math.radians(angle)
    return s


# ------------------------------------------------------------------ terrain

def dunes(size=400, height=6.0, scale=38.0, material=None, seed=1):
    # a far ground plane carries the sand to the horizon behind the detailed dune field
    far = plane("ground_far", 12000, loc=(0, 0, -height * 0.55), material=material)
    gp = plane("dunes", size, material=material)
    sub = gp.modifiers.new("sub", "SUBSURF")
    sub.subdivision_type = "SIMPLE"
    sub.levels = sub.render_levels = 8
    tex = bpy.data.textures.new("dune_tex", "CLOUDS")
    tex.noise_scale = scale
    tex.noise_depth = 2
    tex.noise_basis = "BLENDER_ORIGINAL"
    disp = gp.modifiers.new("disp", "DISPLACE")
    disp.texture = tex
    disp.strength = height
    disp.texture_coords = "GLOBAL"
    tex2 = bpy.data.textures.new("ripple_tex", "MARBLE")
    tex2.noise_scale = 1.6
    tex2.turbulence = 2.0
    d2 = gp.modifiers.new("ripples", "DISPLACE")
    d2.texture = tex2
    d2.strength = 0.06
    d2.texture_coords = "GLOBAL"
    bpy.ops.object.shade_smooth()
    gp.location.z = -height * 0.5
    return gp


def mountains(size=600, height=60.0, scale=90.0, material=None, loc=(0, 0, 0), res=220):
    """Ridged-multifractal mountain range built directly as a mesh (fully controllable)."""
    from mathutils import noise
    verts, faces = [], []
    half = size / 2
    for j in range(res):
        for i in range(res):
            x = -half + size * i / (res - 1)
            y = -half + size * j / (res - 1)
            p = Vector((x / scale, y / scale, 0.37))
            h = noise.ridged_multi_fractal(p, 0.9, 2.1, 6, 1.0, 2.0, noise_basis="PERLIN_NEW")
            # fade edges to the ground so the range has a natural footprint
            edge = min(1.0, (half - abs(x)) / (size * 0.18), (half - abs(y)) / (size * 0.18))
            verts.append((x, y, max(0.0, h - 0.35) * height * max(0.0, edge)))
    for j in range(res - 1):
        for i in range(res - 1):
            a = j * res + i
            faces.append((a, a + 1, a + res + 1, a + res))
    ob = add_mesh("mountains", verts, faces, material)
    ob.location = loc
    for poly in ob.data.polygons:
        poly.use_smooth = True
    return ob


def haze_mat(name, color, haze=(0.55, 0.62, 0.72), dist=2600.0, rough=0.9):
    """Rock that fades toward a haze colour with camera distance (cheap aerial perspective)."""
    m = bpy.data.materials.get(name)
    if m:
        return m
    m = mat(name, color, rough=rough, scale=0.05, bump=0.8)
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    lp = nt.nodes.new("ShaderNodeLightPath")
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value = dist * 0.25
    mr.inputs["From Max"].default_value = dist
    nt.links.new(lp.outputs["Ray Length"], mr.inputs["Value"])
    # darker crevices: geometry pointiness-free variation via noise on object coords
    tc = nt.nodes.new("ShaderNodeTexCoord")
    nz = nt.nodes.new("ShaderNodeTexNoise")
    nz.inputs["Scale"].default_value = 0.02
    nz.inputs["Detail"].default_value = 6
    nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
    cr = nt.nodes.new("ShaderNodeValToRGB")
    cr.color_ramp.elements[0].color = (color[0] * 0.55, color[1] * 0.5, color[2] * 0.5, 1)
    cr.color_ramp.elements[1].color = (*color, 1)
    nt.links.new(nz.outputs["Fac"], cr.inputs["Fac"])
    mix = nt.nodes.new("ShaderNodeMixRGB")
    mix.inputs["Color2"].default_value = (*haze, 1)
    nt.links.new(mr.outputs["Result"], mix.inputs["Fac"])
    nt.links.new(cr.outputs["Color"], mix.inputs["Color1"])
    nt.links.new(mix.outputs["Color"], b.inputs["Base Color"])
    em = nt.nodes.new("ShaderNodeMath")
    em.operation = "MULTIPLY"
    em.inputs[1].default_value = 0.35
    nt.links.new(mr.outputs["Result"], em.inputs[0])
    b.inputs["Emission Color"].default_value = (*haze, 1)
    nt.links.new(em.outputs[0], b.inputs["Emission Strength"])
    return m


def sand_mat():
    m = mat("sand", PAL["beige"], rough=0.92, scale=12.0, bump=0.5)
    return m


def water_mat():
    m = bpy.data.materials.get("water") or bpy.data.materials.new("water")
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (0.01, 0.05, 0.07, 1)
    b.inputs["Roughness"].default_value = 0.06
    b.inputs["IOR"].default_value = 1.33
    b.inputs["Transmission Weight"].default_value = 0.0
    b.inputs["Coat Weight"].default_value = 0.3
    return m


# ------------------------------------------------------------------ environments
# Each returns a framing dict: camera position, look-at target, lens (mm, landscape) and dof.

def env_desert_dusk():
    world_sky(sun_elev_deg=6.5, sun_rot_deg=200, strength=0.9, dust=0.8)
    sun((83.5, 0, 200 - 180), energy=4.0, color=(1.0, 0.62, 0.36), angle=1.0)
    dunes(size=700, material=sand_mat())
    return dict(cam=(0, -30, 4.5), target=(0, 40, 2.0), lens=40, fstop=8.0, exposure=-2.4)


def env_desert_night():
    world_night(star_density=1.0, strength=1.0)
    sun((70, 0, 160), energy=0.18, color=(0.55, 0.65, 1.0), angle=0.6)
    dunes(material=mat("night_sand", (0.55, 0.47, 0.36), rough=0.95, scale=12, bump=0.5))
    crescent((-18, 110, 106), size=5.5, strength=9.0, facing=(0, -30, 4))
    return dict(cam=(0, -30, 4.0), target=(-5, 60, 12.0), lens=35, fstop=8.0, exposure=0.3)


def env_mosque_skyline_night():
    world_night(star_density=1.1, horizon=(0.08, 0.08, 0.14))
    sun((72, 0, 150), energy=0.12, color=(0.55, 0.65, 1.0), angle=0.6)
    dunes(height=4.0, material=mat("night_sand", (0.55, 0.47, 0.36), rough=0.95, scale=12, bump=0.5))
    stone = mat("night_stone", (0.62, 0.54, 0.42), rough=0.85, scale=2)
    dome_mat = mat("dome_emerald", (0.02, 0.10, 0.07), rough=0.35, metal=0.2)
    dome_building("mosque", (0, 70, -1.0), r=6.0, drum_h=2.4, base=(18, 18, 9), material=stone, dome_mat=dome_mat)
    minaret("min_l", (-13, 66, -1.0), h=26, r=1.0, material=stone, cap_mat=dome_mat)
    minaret("min_r", (13, 66, -1.0), h=26, r=1.0, material=stone, cap_mat=dome_mat)
    win = mat("warm_window", emission=(1.0, 0.65, 0.3), strength=5.0)
    for i in (-2, -1, 1, 2):
        arch_wall(f"win{i}", 1.2, 3.4, 0.05, 0.7, 1.9, win, loc=(i * 3.0, 60.9, 2.0))
    arch_wall("door", 3.0, 6.0, 0.05, 2.2, 3.2, win, loc=(0, 60.9, -1.0))
    crescent((40, 140, 96), size=4.5, strength=9.0, facing=(0, -20, 4))
    return dict(cam=(0, -22, 3.0), target=(0, 70, 10.0), lens=45, fstop=11.0, exposure=0.4)


def env_courtyard():
    world_sky(sun_elev_deg=9.0, sun_rot_deg=230, strength=0.8, dust=2.0)
    sun((81, 0, 230 - 180), energy=4.5, color=(1.0, 0.70, 0.45), angle=1.2)
    c, h = pattern("sand_star")
    floor = plane("floor", 60, material=mat("tile_floor", image=c, height=h, scale=1.0, rough=0.45, bump=0.25),
                  uv_scale=20)
    plaster = mat("plaster", PAL["beige"], rough=0.8, scale=3, bump=0.3)
    trim = mat("trim_sandstone", PAL["sandstone"], rough=0.7, scale=3)
    # two arcades facing each other + a back wall with a grand arch
    for side in (-1, 1):
        for i in range(7):
            y = -6 + i * 4.0
            arch_wall(f"arc_{side}_{i}", 4.0, 7.0, 0.7, 2.6, 3.6, plaster, loc=(side * 7.0, y, 0), rot_z=math.pi / 2)
            cylinder(f"col_{side}_{i}", 0.32, 3.6, (side * 7.0, y - 2.0, 1.8), trim, verts=16)
        box(f"roof_{side}", (3.5, 30, 0.6), (side * 8.6, 6, 7.3), plaster)
        box(f"back_{side}", (0.4, 30, 7.3), (side * 10.2, 6, 3.65), plaster)
    arch_wall("grand_arch", 16.0, 13.0, 1.2, 6.0, 5.5, plaster, loc=(0, 22.5, 0))
    pc, ph = pattern("emerald_star")
    panel = box("pattern_panel", (5.8, 0.2, 10.5), (0, 23.4, 5.25),
                mat("panel_emerald", image=pc, height=ph, scale=1.0, rough=0.5, bump=0.4))
    for d in panel.data.uv_layers.active.data:
        d.uv = d.uv * 3
    box("frieze", (16.0, 1.3, 0.8), (0, 22.5, 13.4), trim)
    # octagonal fountain
    basin = cylinder("basin", 2.2, 0.6, (0, 9, 0.3), trim, verts=8)
    cylinder("water", 2.0, 0.05, (0, 9, 0.58), water_mat(), verts=8)
    cylinder("spout", 0.25, 1.2, (0, 9, 0.9), trim, verts=8)
    for i in range(6):
        lantern(f"lan_{i}", ((-1) ** i * 6.2, -4 + (i // 2) * 8.0, 4.8), scale=1.3, hang=1.6, light=i % 2 == 0)
    return dict(cam=(0, -14, 1.7), target=(0, 18, 4.0), lens=26, fstop=5.6, exposure=-2.7)


def env_arches_corridor():
    world_sky(sun_elev_deg=14.0, sun_rot_deg=110, strength=0.7)
    sun((76, 0, 290), energy=5.0, color=(1.0, 0.78, 0.55), angle=0.8)
    c, h = pattern("plaster_relief")
    marble = mat("marble", PAL["soft_white"], rough=0.18, scale=2, bump=0.05)
    plane("floor", 80, material=marble)
    plaster = mat("plaster", PAL["beige"], rough=0.8, scale=3, bump=0.3)
    relief = mat("relief", image=c, height=h, scale=1.0, rough=0.8, bump=0.6)
    for i in range(12):
        y = i * 4.2
        arch_wall(f"arch_{i}", 9.0, 8.0, 0.8, 4.4, 4.2, plaster, loc=(0, y, 0))
        for sx in (-1, 1):
            cylinder(f"col_{i}_{sx}", 0.35, 4.2, (sx * 2.2, y, 2.1), mat("col_stone", PAL["sandstone"], rough=0.6), 16)
    wall = box("left_wall", (0.4, 52, 8), (-4.5, 23, 4), relief)
    for d in wall.data.uv_layers.active.data:
        d.uv = d.uv * 6
    # right side open with windows letting in light shafts: series of pillars
    box("ceiling", (9, 52, 0.4), (0, 23, 8.2), plaster)
    mc, mh = pattern("emerald_star")
    for i in range(10):
        m = box(f"mat_{i}", (1.1, 2.0, 0.02), (-1.6 if i % 2 else 1.6, 2 + i * 4.2, 0.01),
                mat("prayer_mat", image=mc, height=mh, scale=1.0, rough=0.9, bump=0.2))
    for i in range(8):
        lantern(f"lan_{i}", (0, 2 + i * 5.0, 6.0), scale=1.0, hang=1.6, light=i % 2 == 0)
    return dict(cam=(0.0, -6, 1.6), target=(0, 30, 2.6), lens=28, fstop=4.0, exposure=-3.0)


def env_ocean_dusk():
    world_sky(sun_elev_deg=6.0, sun_rot_deg=180, strength=0.9, dust=0.8)
    sun((84, 0, 0), energy=3.5, color=(1.0, 0.55, 0.32), angle=1.0)
    bpy.ops.mesh.primitive_plane_add(size=2)
    oc = bpy.context.object
    oc.name = "ocean"
    mod = oc.modifiers.new("ocean", "OCEAN")
    mod.geometry_mode = "GENERATE"
    mod.resolution = 12
    mod.spatial_size = 60
    mod.repeat_x = mod.repeat_y = 8
    mod.wave_scale = 0.8
    mod.choppiness = 1.2
    mod.wind_velocity = 6.0
    oc.location = (-240, -60, 0)
    oc.data.materials.append(water_mat())
    bpy.ops.object.shade_smooth()
    # distant headland
    mountains(size=900, height=60, scale=200, material=haze_mat("sea_rock", (0.18, 0.12, 0.08), haze=(0.6, 0.55, 0.52), dist=2400),
              loc=(-500, 1100, -8), res=120)
    plane("sea_far", 12000, loc=(0, 0, -1.2), material=water_mat())
    oc["animate_ocean"] = True
    return dict(cam=(0, -20, 3.2), target=(0, 60, 2.0), lens=35, fstop=11.0, exposure=-2.2)


def env_mountains_dawn():
    world_sky(sun_elev_deg=7.0, sun_rot_deg=150, strength=0.9, dust=0.7, air=1.4)
    sun((83, 0, 330), energy=4.0, color=(1.0, 0.70, 0.48), angle=1.0)
    rock = haze_mat("rock_haze", (0.26, 0.17, 0.11), haze=(0.62, 0.55, 0.50), dist=3200)
    mountains(size=3000, height=200, scale=520, material=rock, loc=(0, 2300, -10))
    dunes(size=400, height=3.0, scale=30, material=sand_mat())
    return dict(cam=(0, -20, 3.5), target=(0, 900, 55.0), lens=40, fstop=11.0, exposure=-2.3)


def env_geometric_abstract():
    w = bpy.data.worlds.new("dark")
    bpy.context.scene.world = w
    w.use_nodes = True
    w.node_tree.nodes["Background"].inputs["Color"].default_value = (*PAL["midnight"], 1)
    w.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.4
    c, h = pattern("emerald_star")
    relief = mat("relief_emerald", image=c, height=h, scale=1.0, rough=0.45, bump=1.0)
    p = plane("pattern_wall", 40, loc=(0, 6, 0), material=relief, uv_scale=8)
    p.rotation_euler = (math.pi / 2, 0, 0)
    sub = p.modifiers.new("sub", "SUBSURF")
    sub.subdivision_type = "SIMPLE"
    sub.levels = sub.render_levels = 6
    # gold 8-point star medallion floating in front
    gold = mat("gold_relief", PAL["gold"], rough=0.25, metal=1.0)
    verts = []
    for i in range(16):
        r = 2.2 if i % 2 == 0 else 2.2 * math.cos(math.pi / 4) / math.cos(math.pi / 8)
        a = math.pi * i / 8 + math.pi / 8
        verts.append((r * math.cos(a), 0, r * math.sin(a)))
    star = add_mesh("medallion", verts, [list(range(16))], gold)
    s = star.modifiers.new("solid", "SOLIDIFY")
    s.thickness = 0.25
    bev = star.modifiers.new("bev", "BEVEL")
    bev.width = 0.04
    bev.segments = 3
    star.location = (0, 4.6, 1.4)
    star["spin"] = True
    bpy.ops.object.light_add(type="AREA", location=(-4, -2, 6))
    a = bpy.context.object
    a.data.energy = 900
    a.data.size = 4
    a.data.color = (1.0, 0.82, 0.6)
    a.rotation_euler = Euler((math.radians(50), 0, math.radians(-35)))
    bpy.ops.object.light_add(type="AREA", location=(5, -1, -2))
    b = bpy.context.object
    b.data.energy = 250
    b.data.size = 6
    b.data.color = (0.5, 0.75, 0.9)
    b.rotation_euler = Euler((math.radians(110), 0, math.radians(40)))
    return dict(cam=(0, -8, 1.4), target=(0, 4.6, 1.4), lens=38, fstop=2.8, exposure=-0.3)


ENVIRONMENTS = {
    "desert_dusk": env_desert_dusk, "desert_night": env_desert_night, "courtyard": env_courtyard,
    "arches_corridor": env_arches_corridor, "ocean_dusk": env_ocean_dusk, "mountains_dawn": env_mountains_dawn,
    "geometric_abstract": env_geometric_abstract, "mosque_skyline_night": env_mosque_skyline_night,
}


# ------------------------------------------------------------------ camera

def setup_camera(framing, move, frames, portrait, square):
    scn = bpy.context.scene
    cam_pos, target = Vector(framing["cam"]), Vector(framing["target"])
    bpy.ops.object.empty_add(location=target)
    tgt = bpy.context.object
    tgt.name = "cam_target"
    bpy.ops.object.camera_add(location=cam_pos)
    cam = bpy.context.object
    scn.camera = cam
    lens = framing.get("lens", 35)
    cam.data.lens = lens * (0.62 if portrait else 0.82 if square else 1.0)
    cam.data.sensor_fit = "AUTO"
    cam.data.dof.use_dof = True
    cam.data.dof.focus_object = tgt
    cam.data.dof.aperture_fstop = framing.get("fstop", 5.6)
    cam.data.clip_end = 20000
    con = cam.constraints.new("TRACK_TO")
    con.target = tgt
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"

    loop = bool(ARGS.get("loop"))
    # loop mode: move out to the half-way frame and back, so the last frame equals the first
    f0, f1 = 1, (max(2, frames // 2) if loop else max(2, frames))
    fwd = (target - cam_pos).normalized()
    right = fwd.cross(Vector((0, 0, 1))).normalized()
    dist = (target - cam_pos).length
    # longer shots travel further so the camera never appears to stop
    amt = framing.get("move_amount", 1.0) * min(2.2, max(1.0, ARGS.get("duration_s", 8) / 8.0))

    def key(obj, frame, loc):
        obj.location = loc
        obj.keyframe_insert("location", frame=frame)

    if move == "push_in":
        key(cam, f0, cam_pos)
        key(cam, f1, cam_pos + fwd * min(dist * 0.18, 6.0) * amt)
    elif move == "pull_out":
        key(cam, f0, cam_pos + fwd * min(dist * 0.18, 6.0) * amt)
        key(cam, f1, cam_pos)
    elif move in ("pan_left", "pan_right"):
        sgn = -1 if move == "pan_left" else 1
        key(tgt, f0, target - right * dist * 0.12 * sgn * amt)
        key(tgt, f1, target + right * dist * 0.12 * sgn * amt)
    elif move == "orbit":
        for i, f in enumerate((f0, (f0 + f1) // 2, f1)):
            ang = math.radians(-8 + 8 * i) * amt
            off = cam_pos - target
            rot = Vector((off.x * math.cos(ang) - off.y * math.sin(ang), off.x * math.sin(ang) + off.y * math.cos(ang), off.z))
            key(cam, f, target + rot)
    elif move == "crane_up":
        key(cam, f0, cam_pos)
        key(cam, f1, cam_pos + Vector((0, 0, max(1.5, dist * 0.06))) * amt)
        key(tgt, f0, target)
        key(tgt, f1, target + Vector((0, 0, max(0.8, dist * 0.03))) * amt)
    elif move == "drift":
        key(cam, f0, cam_pos - right * 1.2 * amt)
        key(cam, f1, cam_pos + right * 1.2 * amt)
    # "still": no keys
    for ob in (cam, tgt):
        if ob.animation_data and ob.animation_data.action:
            if loop:
                for fc in ob.animation_data.action.fcurves:
                    first = fc.keyframe_points[0].co[1]
                    fc.keyframe_points.insert(frames, first)
            for fc in ob.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    # constant speed: shot starts/ends are hidden by crossfades, and an
                    # eased move would look frozen near its ends on long shots.
                    # Loops ease in/out so the turnarounds are smooth and the seam invisible.
                    kp.interpolation = "SINE" if loop else "LINEAR"
                    kp.easing = "EASE_IN_OUT"
    return cam


def animate_props(frames):
    for ob in bpy.data.objects:
        if ob.get("spin"):
            ob.rotation_euler = (0, 0, 0)
            ob.keyframe_insert("rotation_euler", frame=1)
            ob.rotation_euler = (0, math.radians(18), 0)
            ob.keyframe_insert("rotation_euler", frame=max(2, frames))
            for fc in ob.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = "SINE"
        if ob.get("animate_ocean"):
            mod = ob.modifiers["ocean"]
            mod.time = 1.0
            mod.keyframe_insert("time", frame=1)
            mod.time = 1.0 + frames / max(1, ARGS["render_fps"])
            mod.keyframe_insert("time", frame=max(2, frames))
            for fc in ob.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = "LINEAR"


# ------------------------------------------------------------------ main

def main():
    reset()
    scn = bpy.context.scene
    env = ARGS["environment"]
    if env not in ENVIRONMENTS:
        raise SystemExit(f"Unknown environment {env}")
    framing = ENVIRONMENTS[env]()
    framing.update(ARGS.get("framing_override") or {})
    w, h = int(ARGS["width"]), int(ARGS["height"])
    portrait, square = h > w, h == w
    frames = 1 if ARGS.get("still") else max(2, round(ARGS["duration_s"] * ARGS["render_fps"]) + 1)
    setup_camera(framing, ARGS.get("camera_move", "push_in"), frames, portrait, square)
    animate_props(frames)

    scn.frame_start, scn.frame_end = 1, frames
    if ARGS.get("still"):
        scn.frame_set(max(1, int(ARGS.get("still_frame", 1))))
    scn.render.engine = "CYCLES"
    scn.cycles.device = ARGS.get("device", "CPU")
    scn.cycles.samples = int(ARGS["samples"])
    scn.cycles.use_adaptive_sampling = True
    scn.cycles.adaptive_threshold = 0.05
    scn.cycles.use_denoising = True
    scn.cycles.denoiser = "OPENIMAGEDENOISE"
    scn.cycles.max_bounces = int(ARGS["max_bounces"])
    scn.cycles.diffuse_bounces = min(3, int(ARGS["max_bounces"]))
    scn.cycles.glossy_bounces = min(3, int(ARGS["max_bounces"]))
    scn.cycles.transmission_bounces = int(ARGS["max_bounces"])
    scn.cycles.caustics_reflective = scn.cycles.caustics_refractive = False
    scn.cycles.blur_glossy = 1.0
    scn.cycles.seed = int(ARGS.get("seed", 7))
    scn.render.use_persistent_data = True
    if ARGS.get("threads"):
        scn.render.threads_mode = "FIXED"
        scn.render.threads = int(ARGS["threads"])
    scn.render.resolution_x, scn.render.resolution_y = w, h
    scn.render.resolution_percentage = 100
    scn.render.film_transparent = False
    scn.view_settings.view_transform = "AgX"
    try:
        scn.view_settings.look = framing.get("look", "AgX - Medium High Contrast")
    except TypeError:
        pass
    scn.view_settings.exposure = framing.get("exposure", 0.0)
    scn.render.image_settings.file_format = "PNG"
    scn.render.image_settings.color_mode = "RGB"
    scn.render.image_settings.compression = 15
    # resumable: frames already on disk (from an interrupted run of the same shot) are skipped
    scn.render.use_overwrite = not ARGS.get("resume", False)
    scn.render.use_placeholder = False

    out = ARGS["out_dir"]
    os.makedirs(out, exist_ok=True)
    if ARGS.get("blend_path"):
        bpy.ops.wm.save_as_mainfile(filepath=ARGS["blend_path"], compress=True)
    if ARGS.get("still"):
        scn.render.filepath = os.path.join(out, ARGS.get("still_name", "still.png"))
        bpy.ops.render.render(write_still=True)
    else:
        scn.render.filepath = os.path.join(out, "frame_")
        bpy.ops.render.render(animation=True)
    print("SHOT_DONE", frames)


main()
