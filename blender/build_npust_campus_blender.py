"""
Blender / BlenderGIS 3D Campus Scene Generator for NPUST (國立屏東科技大學)

Usage inside Blender (or headless CLI):
  blender --background --python blender/build_npust_campus_blender.py

Consumes data/npust_campus_bundle.json produced by gis_pipeline/build_npust_catalog.py,
builds the georeferenced 3D campus (Taiwan DTM 2024 6-tile terrain + Google Satellite UV +
OSM & Overture 2026 3D buildings, greenhouses, lakes, sports courts, track & field stadium,
and sample canopy tree scatter), saves `npust_campus.blend`, and exports `npust_campus.glb`.
"""

import json
import math
from pathlib import Path

try:
    import bpy
    import bmesh
except ImportError:
    raise SystemExit(
        "This script must be run inside Blender:\n"
        "  blender --background --python blender/build_npust_campus_blender.py"
    )

ROOT = Path(__file__).resolve().parent.parent
BUNDLE_PATH = ROOT / "data" / "npust_campus_bundle.json"
OUT_BLEND = Path(__file__).resolve().parent / "npust_campus.blend"
OUT_GLB = Path(__file__).resolve().parent / "npust_campus.glb"

TERRAIN_MIN_X = -1140.09
TERRAIN_WIDTH = 2540.09
TERRAIN_MIN_Z = -1000.0
TERRAIN_DEPTH = 1800.0


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def get_or_create_collection(name: str):
    if name in bpy.data.collections:
        return bpy.data.collections[name]
    col = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(col)
    return col


def make_material(name: str, rgba, roughness: float = 0.65, metallic: float = 0.0):
    if name in bpy.data.materials:
        return bpy.data.materials[name]
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Metallic"].default_value = metallic
    return mat


def sample_dem(dem: dict, bounds: dict, x: float, z: float, exag: float = 1.0) -> float:
    cols = dem["cols"]
    rows = dem["rows"]
    elevs = dem["elevations"]
    min_el = dem["min_elevation"]
    u = max(0.0, min(1.0, (x - bounds["min_x"]) / max(1.0, bounds["max_x"] - bounds["min_x"])))
    v = max(0.0, min(1.0, (z - bounds["min_z"]) / max(1.0, bounds["max_z"] - bounds["min_z"])))
    fc = u * (cols - 1)
    fr = v * (rows - 1)
    c0 = min(cols - 2, int(fc))
    r0 = min(rows - 2, int(fr))
    dc = fc - c0
    dr = fr - r0
    e00 = elevs[r0 * cols + c0]
    e10 = elevs[r0 * cols + c0 + 1]
    e01 = elevs[(r0 + 1) * cols + c0]
    e11 = elevs[(r0 + 1) * cols + c0 + 1]
    e0 = e00 * (1 - dc) + e10 * dc
    e1 = e01 * (1 - dc) + e11 * dc
    return (e0 * (1 - dr) + e1 * dr - min_el) * exag


def build_dem_terrain(dem: dict, bounds: dict, col):
    cols = dem["cols"]
    rows = dem["rows"]
    elevs = dem["elevations"]
    min_el = dem["min_elevation"]

    mesh = bpy.data.meshes.new("NPUST_DTM_2024_Terrain")
    bm = bmesh.new()
    verts_grid = []
    for r in range(rows):
        row_v = []
        z_three = bounds["min_z"] + (bounds["max_z"] - bounds["min_z"]) * (r / (rows - 1))
        y_bl = -z_three
        for c in range(cols):
            x_bl = bounds["min_x"] + (bounds["max_x"] - bounds["min_x"]) * (c / (cols - 1))
            z_bl = (elevs[r * cols + c] - min_el) * 1.0
            row_v.append(bm.verts.new((x_bl, y_bl, z_bl)))
        verts_grid.append(row_v)

    for r in range(rows - 1):
        for c in range(cols - 1):
            bm.faces.new((
                verts_grid[r][c],
                verts_grid[r][c + 1],
                verts_grid[r + 1][c + 1],
                verts_grid[r + 1][c],
            ))
    uv_layer = bm.loops.layers.uv.new("UVMap")
    for face in bm.faces:
        for loop in face.loops:
            vx, vy = loop.vert.co.x, loop.vert.co.y
            u = (vx - TERRAIN_MIN_X) / TERRAIN_WIDTH
            v = 1.0 - ((-vy) - TERRAIN_MIN_Z) / TERRAIN_DEPTH
            loop[uv_layer].uv = (u, v)
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("NPUST_DTM_2024_Terrain", mesh)
    sat_path = ROOT / "assets" / "maps" / "npust_satellite.jpg"
    if sat_path.exists():
        mat = bpy.data.materials.new(name="Terrain_Google_Satellite")
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = nt.nodes.get("Principled BSDF")
        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.image = bpy.data.images.load(str(sat_path))
        nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 0.9
        obj.data.materials.append(mat)
    else:
        obj.data.materials.append(make_material("Terrain_Forest", (0.24, 0.48, 0.28, 1.0), 0.9))
    col.objects.link(obj)


def build_extruded_polygon(name: str, polygon, base_z: float, height: float, mat, col, roof_mat=None):
    if len(polygon) < 3:
        return
    pts = polygon[:-1] if polygon[0] == polygon[-1] else polygon
    if len(pts) < 3:
        return
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bottom_verts = [bm.verts.new((p[0], -p[1], base_z)) for p in pts]
    try:
        face = bm.faces.new(bottom_verts)
        bmesh.ops.recalc_face_normals(bm, faces=[face])
        extruded = bmesh.ops.extrude_face_region(bm, geom=[face])
        top_verts = [g for g in extruded["geom"] if isinstance(g, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, verts=top_verts, vec=(0.0, 0.0, height))
    except Exception:
        bm.free()
        return
    uv_layer = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        if roof_mat is not None and f.normal.z > 0.5:
            f.material_index = 1
        for loop in f.loops:
            vx, vy = loop.vert.co.x, loop.vert.co.y
            u = (vx - TERRAIN_MIN_X) / TERRAIN_WIDTH
            v = 1.0 - ((-vy) - TERRAIN_MIN_Z) / TERRAIN_DEPTH
            loop[uv_layer].uv = (u, v)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.data.materials.append(mat)
    if roof_mat is not None:
        obj.data.materials.append(roof_mat)
    col.objects.link(obj)


def main():
    if not BUNDLE_PATH.exists():
        raise FileNotFoundError(f"Run gis_pipeline/build_npust_catalog.py first: {BUNDLE_PATH}")

    bundle = json.loads(BUNDLE_PATH.read_text(encoding="utf-8"))
    clear_scene()

    col_terrain = get_or_create_collection("DTM_2024_Terrain")
    col_campus = get_or_create_collection("NPUST_Campus_Buildings")
    col_context = get_or_create_collection("Neipu_Context")
    col_water = get_or_create_collection("Lakes_and_Ponds")
    col_courts = get_or_create_collection("Sports_Courts")

    bounds = bundle["meta"]["local_bounds"]
    dem = bundle["dem"]
    build_dem_terrain(dem, bounds, col_terrain)

    mat_campus = make_material("Building_NPUST_Campus", (0.85, 0.88, 0.86, 1.0), 0.65)
    mat_gh = make_material("Greenhouse_Glass", (0.68, 0.88, 0.98, 1.0), 0.2, 0.1)
    mat_ctx = make_material("Context_Urban", (0.62, 0.66, 0.72, 1.0), 0.75)
    mat_water = make_material("Lake_Water", (0.08, 0.48, 0.68, 1.0), 0.12, 0.25)
    mat_court = make_material("Court_Surface", (0.14, 0.56, 0.42, 1.0), 0.85)
    mat_roof_gray = make_material("Roof_OffWhite_Gray", (0.89, 0.90, 0.92, 1.0), 0.78)

    for idx, b in enumerate(bundle.get("buildings", [])):
        cx, cz = b["centroid"]
        base_z = sample_dem(dem, bounds, cx, cz) - 0.8
        name = f"{b.get('code', 'BLD')}_{b.get('name', idx)}"
        if not b.get("is_campus"):
            mat, col = mat_ctx, col_context
        elif b.get("style") == "greenhouse":
            mat, col = mat_gh, col_campus
        else:
            mat, col = mat_campus, col_campus
        build_extruded_polygon(name, b["polygon"], base_z, b.get("height", 11.5), mat, col, roof_mat=mat_roof_gray)

    for w in bundle.get("waters", []):
        cx, cz = w["centroid"]
        base_z = sample_dem(dem, bounds, cx, cz) + 0.15
        build_extruded_polygon(w["name"], w["polygon"], base_z, 0.3, mat_water, col_water)

    for ct in bundle.get("courts", []):
        cx, cz = ct["centroid"]
        base_z = sample_dem(dem, bounds, cx, cz) + 0.2
        build_extruded_polygon(ct["name"], ct["polygon"], base_z, 0.15, mat_court, col_courts)

    # Set scene georeference custom properties (BlenderGIS convention)
    origin = bundle["meta"]["origin"]
    bpy.context.scene["crs"] = "EPSG:32651"
    bpy.context.scene["origin_lat"] = origin["lat"]
    bpy.context.scene["origin_lon"] = origin["lon"]

    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))
    bpy.ops.export_scene.gltf(filepath=str(OUT_GLB), export_format="GLB")
    print(f"[BlenderGIS] Exported {OUT_BLEND} and {OUT_GLB}")


if __name__ == "__main__":
    main()
