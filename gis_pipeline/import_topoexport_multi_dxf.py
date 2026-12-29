"""
NPUST (屏科大) Multi-Tile TopoExport Binary DXF High-Precision Importer & Stitcher
Ingests ALL 6 TopoExport DXF tiles:
  10EB64, 19FA8F, 1FBD0E, 2A99F4, 6B2F1F, BFA284
Each containing:
  - topoexport_3D_modeling.dxf  (地政司 Taiwan DTM 2024 2,838-vertex TIN + 3D Buildings)
  - topoexport_2D_vectorial.dxf (Overture Maps 2026 Buildings + Heights + Meta/WRI 2026 Canopy Trees)

Registration pipeline:
  1. Coarse alignment: Hough-vote translation clustering between DXF Overture building footprints
     and real OSM building footprints (filtered by footprint area & aspect ratio), cross-scored with
     building match count + Taiwan DTM 2024 vs Copernicus/SRTM elevation consistency.
  2. Fine alignment: Iterative least-squares affine refinement (outlier-rejected) per tile into the
     BlenderGIS UTM Zone 51N local metric coordinate frame (+X East, -Z North).
  3. Seam verification: Checks pairwise overlap bounding boxes & DTM elevation differences.
  4. Fusion: Deduplicates buildings/trees across seams and interpolates a high-resolution DTM grid.

Outputs:
  - data/dxf_stitch_report.json
  - data/dxf_highres.json
"""

import json
import math
import re
import struct
from collections import defaultdict
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DXF_ROOT = ROOT / "data" / "dxf"
DATA_DIR = ROOT / "data"
GIS_PATH = DATA_DIR / "npust_gis_data.json"

TILE_IDS = ["10EB64", "19FA8F", "1FBD0E", "2A99F4", "6B2F1F", "BFA284"]


def read_binary_dxf(path: Path):
    data = path.read_bytes()
    if not data.startswith(b"AutoCAD Binary DXF\r\n\x1a\x00"):
        raise ValueError(f"Expected AutoCAD Binary DXF: {path}")
    pos = 22
    n = len(data)
    while pos + 2 <= n:
        code = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        if (
            (0 <= code <= 9)
            or (100 <= code <= 105)
            or (300 <= code <= 309)
            or (320 <= code <= 369)
            or (390 <= code <= 399)
            or (410 <= code <= 419)
            or (430 <= code <= 439)
            or (470 <= code <= 481)
            or code in (999, 1000, 1001, 1002, 1003, 1004, 1005)
        ):
            end = data.index(b"\x00", pos)
            val = data[pos:end].decode("utf-8", errors="replace")
            pos = end + 1
        elif (
            (10 <= code <= 59)
            or (110 <= code <= 149)
            or (210 <= code <= 239)
            or (460 <= code <= 469)
            or (1010 <= code <= 1059)
        ):
            val = struct.unpack_from("<d", data, pos)[0]
            pos += 8
        elif (
            (60 <= code <= 79)
            or (170 <= code <= 179)
            or (270 <= code <= 289)
            or (370 <= code <= 389)
            or (400 <= code <= 409)
            or (1060 <= code <= 1070)
        ):
            val = struct.unpack_from("<h", data, pos)[0]
            pos += 2
        elif (90 <= code <= 99) or (420 <= code <= 429) or (440 <= code <= 459) or code == 1071:
            val = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif 160 <= code <= 169:
            val = struct.unpack_from("<q", data, pos)[0]
            pos += 8
        elif 290 <= code <= 299:
            val = struct.unpack_from("<B", data, pos)[0]
            pos += 1
        elif 310 <= code <= 319:
            blen = data[pos]
            pos += 1
            val = data[pos : pos + blen]
            pos += blen
        else:
            raise ValueError(f"Unknown binary DXF code {code} at offset {pos - 2}")
        yield code, val


def poly_area_abs(pts):
    if len(pts) < 3:
        return 0.0
    s = 0.0
    m = len(pts)
    for i in range(m):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % m]
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def parse_tile_2d(path: Path):
    in_ent = False
    cur_type = cur_layer = None
    cur_pts = []
    cur_x = cur_tx = cur_ty = cur_txt = None

    buildings = []
    height_texts = []
    area_texts = []
    trees = []
    road_pts = []
    tree_re = re.compile(r"TR(\d+)_CR(\d+)")

    def flush():
        nonlocal cur_pts, cur_txt
        if cur_type == "LWPOLYLINE" and cur_layer == "TPX_BUILDINGS" and len(cur_pts) >= 3:
            pts = list(cur_pts)
            if pts[0] != pts[-1]:
                pts.append(pts[0])
            core = pts[:-1]
            xs = [p[0] for p in core]
            ys = [p[1] for p in core]
            buildings.append({
                "raw_poly": pts,
                "cx": sum(xs) / len(xs),
                "cy": sum(ys) / len(ys),
                "w": max(xs) - min(xs),
                "d": max(ys) - min(ys),
                "area": poly_area_abs(core),
            })
        elif cur_type == "LWPOLYLINE" and cur_layer == "TPX_ROADS_AXES" and len(cur_pts) >= 2:
            road_pts.extend(cur_pts)
        elif cur_type == "TEXT" and cur_txt is not None and cur_tx is not None:
            if cur_layer == "TPX_BUILDING_HEIGHTS_TEXT":
                m = re.search(r"([\d.]+)", cur_txt)
                if m:
                    height_texts.append((cur_tx, cur_ty, float(m.group(1))))
            elif cur_layer == "TPX_BUILDING_AREAS_TEXT":
                m = re.search(r"([\d.]+)", cur_txt)
                if m:
                    area_texts.append((cur_tx, cur_ty, float(m.group(1))))
        elif cur_type == "INSERT" and cur_layer == "TPX_VEGETATION_TREES_INDIVIDUAL" and cur_tx is not None:
            h_m = 6.5
            cr_r = 3.0
            if cur_txt:
                m = tree_re.search(cur_txt)
                if m:
                    h_m = max(3.0, min(22.0, float(int(m.group(1)))))
                    cr_r = max(1.6, min(7.5, int(m.group(2)) * 0.05))
            trees.append((cur_tx, cur_ty, round(h_m, 1), round(cr_r, 1)))
        cur_pts = []
        cur_txt = None

    for code, val in read_binary_dxf(path):
        if code == 2 and not in_ent and val == "ENTITIES":
            in_ent = True
        elif code == 0 and val == "ENDSEC" and in_ent:
            flush()
            in_ent = False
        elif in_ent:
            if code == 0:
                flush()
                cur_type = val
                cur_layer = "0"
                cur_x = cur_tx = cur_ty = None
            elif code == 8:
                cur_layer = val
            elif cur_type == "LWPOLYLINE":
                if code == 10:
                    cur_x = val
                elif code == 20 and cur_x is not None:
                    cur_pts.append((cur_x, val))
                    cur_x = None
            elif cur_type == "TEXT":
                if code == 10:
                    cur_tx = val
                elif code == 20:
                    cur_ty = val
                elif code == 1:
                    cur_txt = val
            elif cur_type == "INSERT":
                if code == 10:
                    cur_tx = val
                elif code == 20:
                    cur_ty = val
                elif code == 2:
                    cur_txt = val

    # Attach heights & areas in raw DXF frame
    for b in buildings:
        cx, cy = b["cx"], b["cy"]
        best_h, best_hd = 8.0, 45.0
        for tx, ty, hv in height_texts:
            d = math.hypot(tx - cx, ty - cy)
            if d < best_hd:
                best_hd = d
                best_h = hv
        best_a, best_ad = b["area"], 45.0
        for tx, ty, av in area_texts:
            d = math.hypot(tx - cx, ty - cy)
            if d < best_ad:
                best_ad = d
                best_a = av
        b["height"] = round(min(100.0, max(3.5, best_h)), 2)
        b["area_m2"] = round(best_a, 1)

    return buildings, trees, road_pts


def parse_tile_3d_dtm(path: Path):
    in_ent = False
    cur_type = cur_layer = None
    xs, ys, zs = [], [], []
    for code, val in read_binary_dxf(path):
        if code == 2 and not in_ent and val == "ENTITIES":
            in_ent = True
        elif code == 0 and val == "ENDSEC" and in_ent:
            in_ent = False
        elif in_ent:
            if code == 0:
                cur_type = val
                cur_layer = "0"
            elif code == 8:
                cur_layer = val
            elif cur_type == "MESH" and cur_layer == "TPX_TERRAIN_TERRAIN_MESH":
                if code == 10:
                    xs.append(val)
                elif code == 20:
                    ys.append(val)
                elif code == 30:
                    zs.append(val)
    return list(zip(xs, ys, zs))


def make_dem_sampler(dem, bounds):
    cols, rows, elevs = dem["cols"], dem["rows"], dem["elevations"]
    min_x, max_x = bounds["min_x"], bounds["max_x"]
    min_z, max_z = bounds["min_z"], bounds["max_z"]

    def sample(x, z):
        u = max(0.0, min(1.0, (x - min_x) / max(1.0, max_x - min_x)))
        v = max(0.0, min(1.0, (z - min_z) / max(1.0, max_z - min_z)))
        fc = u * (cols - 1)
        fr = v * (rows - 1)
        c0 = min(cols - 2, int(fc))
        r0 = min(rows - 2, int(fr))
        dc, dr = fc - c0, fr - r0
        e00 = elevs[r0 * cols + c0]
        e10 = elevs[r0 * cols + c0 + 1]
        e01 = elevs[(r0 + 1) * cols + c0]
        e11 = elevs[(r0 + 1) * cols + c0 + 1]
        return (e00 * (1 - dc) + e10 * dc) * (1 - dr) + (e01 * (1 - dc) + e11 * dc) * dr

    return sample


def register_tile(tile_id, buildings, dtm_pts, osm_blds, sample_srtm, bounds):
    """Find best translation + optional least-squares affine from raw DXF (x, y) -> Three.js (x, z)."""
    # Subsample DTM for fast DEM elevation verification
    step = max(1, len(dtm_pts) // 90)
    dtm_sub = dtm_pts[::step]

    def dem_rmse(tx, tz):
        diffs = []
        for dx, dy, dz in dtm_sub:
            gx, gz = dx + tx, -dy + tz
            if not (bounds["min_x"] <= gx <= bounds["max_x"] and bounds["min_z"] <= gz <= bounds["max_z"]):
                return 999.0
            diffs.append(dz - sample_srtm(gx, gz))
        arr = np.array(diffs)
        # Allow a small datum offset (~0-5m) between Taiwan DTM 2024 and SRTM, measure std + abs mean
        return float(np.sqrt(np.mean(arr ** 2))), float(np.std(arr))

    # 1. Hough-vote translation bins (bin size 6m) using compatible buildings (area >= 40 m2)
    osm_big = [b for b in osm_blds if b["area"] >= 35.0]
    dxf_big = [b for b in buildings if b["area"] >= 35.0]

    bins = defaultdict(float)
    BIN = 6.0
    for db in dxf_big:
        da, dw, dd = db["area"], db["w"], db["d"]
        for ob in osm_big:
            ratio_a = da / max(1.0, ob["area"])
            if not (0.5 <= ratio_a <= 2.0):
                continue
            rw = dw / max(1.0, ob["w"])
            rd = dd / max(1.0, ob["d"])
            if not (0.55 <= rw <= 1.8 and 0.55 <= rd <= 1.8):
                continue
            tx = ob["cx"] - db["cx"]
            tz = ob["cz"] + db["cy"]
            bx, bz = int(round(tx / BIN)), int(round(tz / BIN))
            # Prefer larger landmark buildings slightly
            w = 1.0 + min(2.0, da / 800.0)
            for ox in (-1, 0, 1):
                for oz in (-1, 0, 1):
                    bins[(bx + ox, bz + oz)] += w if (ox == 0 and oz == 0) else w * 0.45

    top_bins = sorted(bins.items(), key=lambda kv: -kv[1])[:25]
    osm_arr = np.array([[b["cx"], b["cz"]] for b in osm_blds], dtype=np.float64)
    osm_areas = np.array([b["area"] for b in osm_blds], dtype=np.float64)

    def count_matches(tx, tz, thresh=10.0):
        hits = 0
        dists = []
        for db in buildings:
            gx, gz = db["cx"] + tx, -db["cy"] + tz
            dd = np.hypot(osm_arr[:, 0] - gx, osm_arr[:, 1] - gz)
            idx = int(np.argmin(dd))
            if dd[idx] <= thresh:
                hits += 1
                dists.append(dd[idx])
        rmse = float(np.sqrt(np.mean(np.array(dists) ** 2))) if dists else 999.0
        return hits, rmse

    best_cand = None
    best_score = -1e9
    for (bx, bz), votes in top_bins:
        tx0, tz0 = bx * BIN, bz * BIN
        if tx0 + 1064 < bounds["min_x"] - 100 or tx0 > bounds["max_x"] + 100:
            continue
        if tz0 < bounds["min_z"] - 100 or tz0 - 921 > bounds["max_z"] + 100:
            continue
        hits, m_rmse = count_matches(tx0, tz0, thresh=12.0)
        d_rmse, d_std = dem_rmse(tx0, tz0)
        if d_rmse > 35.0:
            continue
        # Joint score: strong reward for matched building footprints + low DEM relief error (and bonus for high DTM consistency)
        score = hits * 10.0 + votes * 1.2 - d_std * 2.5 - d_rmse * 1.4 - m_rmse * 0.3
        if score > best_score:
            best_score = score
            best_cand = (tx0, tz0, votes, hits, d_rmse, d_std)

    if best_cand is None:
        # Relax DEM cutoff only if needed
        for (bx, bz), votes in top_bins:
            tx0, tz0 = bx * BIN, bz * BIN
            hits, m_rmse = count_matches(tx0, tz0, thresh=12.0)
            d_rmse, d_std = dem_rmse(tx0, tz0)
            score = hits * 10.0 - d_std * 2.5 - d_rmse * 1.4 - m_rmse * 0.3
            if score > best_score:
                best_score = score
                best_cand = (tx0, tz0, votes, hits, d_rmse, d_std)

    tx0, tz0, votes, hits0, d_rmse0, d_std0 = best_cand

    # 2. Iterative Affine Refinement (fallback to rigid translation if < 6 well-spread matches)
    ax = np.array([1.0, 0.0, tx0], dtype=np.float64)
    az = np.array([0.0, -1.0, tz0], dtype=np.float64)
    matched_pairs = []

    for thresh in (14.0, 9.0, 6.0):
        pairs = []
        for db in buildings:
            gx = ax[0] * db["cx"] + ax[1] * db["cy"] + ax[2]
            gz = az[0] * db["cx"] + az[1] * db["cy"] + az[2]
            dd = np.hypot(osm_arr[:, 0] - gx, osm_arr[:, 1] - gz)
            idx = int(np.argmin(dd))
            if dd[idx] <= thresh:
                # Check area compatibility within 3x
                ra = db["area"] / max(1.0, osm_areas[idx])
                if 0.3 <= ra <= 3.3:
                    pairs.append((db["cx"], db["cy"], osm_arr[idx, 0], osm_arr[idx, 1]))
        matched_pairs = pairs
        if len(pairs) >= 6:
            A = np.array([[p[0], p[1], 1.0] for p in pairs], dtype=np.float64)
            bx_v = np.array([p[2] for p in pairs], dtype=np.float64)
            bz_v = np.array([p[3] for p in pairs], dtype=np.float64)
            cand_ax, *_ = np.linalg.lstsq(A, bx_v, rcond=None)
            cand_az, *_ = np.linalg.lstsq(A, bz_v, rcond=None)
            # Sanity guard: keep scale ~1.00 +- 0.03 and rotation tiny
            sx = math.hypot(cand_ax[0], cand_az[0])
            sy = math.hypot(cand_ax[1], cand_az[1])
            if 0.97 <= sx <= 1.03 and 0.97 <= sy <= 1.03 and abs(cand_ax[1]) < 0.03 and abs(cand_az[0]) < 0.03:
                ax, az = cand_ax, cand_az
            else:
                # Pure translation fit
                dtx = float(np.median(bx_v - A[:, 0]))
                dtz = float(np.median(bz_v + A[:, 1]))
                ax = np.array([1.0, 0.0, dtx])
                az = np.array([0.0, -1.0, dtz])
        elif len(pairs) >= 2:
            dtx = float(np.median([p[2] - p[0] for p in pairs]))
            dtz = float(np.median([p[3] + p[1] for p in pairs]))
            ax = np.array([1.0, 0.0, dtx])
            az = np.array([0.0, -1.0, dtz])

    # Compute final building RMSE
    if matched_pairs:
        errs = [
            math.hypot(ax[0] * p[0] + ax[1] * p[1] + ax[2] - p[2], az[0] * p[0] + az[1] * p[1] + az[2] - p[3])
            for p in matched_pairs
        ]
        rmse = float(np.sqrt(np.mean(np.array(errs) ** 2)))
    else:
        rmse = 999.0

    # Also compute final DTM elevation stats vs SRTM
    final_tx = float(ax[2])
    final_tz = float(az[2])
    d_rmse, d_std = dem_rmse(final_tx, final_tz)
    d_diffs = [dz - sample_srtm(dx + final_tx, -dy + final_tz) for dx, dy, dz in dtm_sub]
    d_mean = float(np.mean(d_diffs))

    return {
        "tile_id": tile_id,
        "affine_x": [round(float(v), 6) for v in ax],
        "affine_z": [round(float(v), 6) for v in az],
        "matched_pairs": len(matched_pairs),
        "building_rmse_m": round(rmse, 3),
        "srtm_diff_mean_m": round(d_mean, 2),
        "srtm_diff_std_m": round(d_std, 2),
        "srtm_rmse_m": round(d_rmse, 2),
        "bbox_three": {
            "min_x": round(final_tx, 1),
            "max_x": round(ax[0] * 1064.2 + final_tx, 1),
            "min_z": round(az[1] * 921.0 + final_tz, 1),
            "max_z": round(final_tz, 1),
        },
    }


def main():
    gis = json.loads(GIS_PATH.read_text(encoding="utf-8"))
    bounds = gis["meta"]["local_bounds"]
    base_dem = gis["dem"]
    sample_srtm = make_dem_sampler(base_dem, bounds)

    # Prepare OSM buildings with areas and dimensions
    osm_blds = []
    for b in gis["buildings"]:
        pts = b["polygon"]
        core = pts[:-1] if len(pts) > 3 and pts[0] == pts[-1] else pts
        xs = [p[0] for p in core]
        zs = [p[1] for p in core]
        osm_blds.append({
            "cx": b["centroid"][0],
            "cz": b["centroid"][1],
            "w": max(xs) - min(xs),
            "d": max(zs) - min(zs),
            "area": poly_area_abs(core),
            "name": b.get("name", ""),
        })

    print(f"[Multi-DXF] Loaded {len(osm_blds)} OSM buildings for cross-matching.")
    tile_regs = {}
    all_raw = {}

    for tid in TILE_IDS:
        tdir = DXF_ROOT / tid
        p2d = tdir / "topoexport_2D_vectorial.dxf"
        p3d = tdir / "topoexport_3D_modeling.dxf"
        print(f"\n[Tile {tid}] Parsing 2D & 3D DXF ...")
        blds, trees, _ = parse_tile_2d(p2d)
        dtm_pts = parse_tile_3d_dtm(p3d)
        reg = register_tile(tid, blds, dtm_pts, osm_blds, sample_srtm, bounds)
        tile_regs[tid] = reg
        all_raw[tid] = (blds, trees, dtm_pts)
        print(
            f"  -> BBox X=[{reg['bbox_three']['min_x']}, {reg['bbox_three']['max_x']}], "
            f"Z=[{reg['bbox_three']['min_z']}, {reg['bbox_three']['max_z']}] | "
            f"matches={reg['matched_pairs']} RMSE={reg['building_rmse_m']}m | "
            f"DTM-SRTM mean={reg['srtm_diff_mean_m']}m std={reg['srtm_diff_std_m']}m | "
            f"blds={len(blds)} trees={len(trees)} dtm={len(dtm_pts)}"
        )

    # Check pairwise overlap DTM consistency
    print("\n[Seam Check] Pairwise overlap DTM elevation difference:")
    seam_checks = []
    t_dtm_world = {}
    for tid in TILE_IDS:
        ax, az = tile_regs[tid]["affine_x"], tile_regs[tid]["affine_z"]
        _, _, dtm_pts = all_raw[tid]
        arr = np.array([[ax[0] * x + ax[1] * y + ax[2], az[0] * x + az[1] * y + az[2], z] for x, y, z in dtm_pts])
        t_dtm_world[tid] = arr

    for i in range(len(TILE_IDS)):
        for j in range(i + 1, len(TILE_IDS)):
            t1, t2 = TILE_IDS[i], TILE_IDS[j]
            b1, b2 = tile_regs[t1]["bbox_three"], tile_regs[t2]["bbox_three"]
            ox0, ox1 = max(b1["min_x"], b2["min_x"]), min(b1["max_x"], b2["max_x"])
            oz0, oz1 = max(b1["min_z"], b2["min_z"]), min(b1["max_z"], b2["max_z"])
            if ox1 - ox0 > 5 and oz1 - oz0 > 5:
                a1 = t_dtm_world[t1]
                a2 = t_dtm_world[t2]
                m1 = (a1[:, 0] >= ox0) & (a1[:, 0] <= ox1) & (a1[:, 1] >= oz0) & (a1[:, 1] <= oz1)
                m2 = (a2[:, 0] >= ox0) & (a2[:, 0] <= ox1) & (a2[:, 1] >= oz0) & (a2[:, 1] <= oz1)
                p1, p2 = a1[m1], a2[m2]
                if len(p1) > 0 and len(p2) > 0:
                    diffs = []
                    for pt in p1[::max(1, len(p1) // 40)]:
                        dd = (p2[:, 0] - pt[0]) ** 2 + (p2[:, 1] - pt[1]) ** 2
                        idx = int(np.argmin(dd))
                        if dd[idx] < 400:  # within 20m DTM cell
                            diffs.append(abs(pt[2] - p2[idx, 2]))
                    if diffs:
                        mean_d = float(np.mean(diffs))
                        max_d = float(np.max(diffs))
                        print(f"  {t1} <-> {t2}: overlap ({ox1-ox0:.0f}m x {oz1-oz0:.0f}m), |dZ| mean={mean_d:.2f}m max={max_d:.2f}m")
                        seam_checks.append({
                            "pair": [t1, t2],
                            "overlap_w_m": round(ox1 - ox0, 1),
                            "overlap_h_m": round(oz1 - oz0, 1),
                            "abs_dz_mean_m": round(mean_d, 2),
                            "abs_dz_max_m": round(max_d, 2),
                        })

    # Transform & deduplicate buildings across tile seams (within 4m centroid & similar area)
    fused_blds = []
    bld_grid = defaultdict(list)
    CELL_B = 12.0
    for tid in TILE_IDS:
        ax, az = tile_regs[tid]["affine_x"], tile_regs[tid]["affine_z"]
        blds, _, _ = all_raw[tid]
        for b in blds:
            tpts = [[round(ax[0] * x + ax[1] * y + ax[2], 2), round(az[0] * x + az[1] * y + az[2], 2)] for x, y in b["raw_poly"]]
            core = tpts[:-1]
            xs = [p[0] for p in core]
            zs = [p[1] for p in core]
            cx, cz = round(sum(xs) / len(xs), 2), round(sum(zs) / len(zs), 2)
            # Check duplicate
            dup = False
            bx, bz = int(cx // CELL_B), int(cz // CELL_B)
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for ex in bld_grid[(bx + dx, bz + dz)]:
                        if math.hypot(ex["centroid"][0] - cx, ex["centroid"][1] - cz) < 4.5:
                            ra = b["area_m2"] / max(1.0, ex["area_m2"])
                            if 0.6 <= ra <= 1.65:
                                dup = True
                                break
                    if dup:
                        break
                if dup:
                    break
            if dup:
                continue
            item = {
                "tile_id": tid,
                "polygon": tpts,
                "centroid": [cx, cz],
                "width": round(max(xs) - min(xs), 2),
                "depth": round(max(zs) - min(zs), 2),
                "height": b["height"],
                "area_m2": b["area_m2"],
            }
            fused_blds.append(item)
            bld_grid[(bx, bz)].append(item)

    # Transform & deduplicate trees (within 2.6m)
    fused_trees = []
    tree_grid = defaultdict(list)
    CELL_T = 3.0
    for tid in TILE_IDS:
        ax, az = tile_regs[tid]["affine_x"], tile_regs[tid]["affine_z"]
        _, trees, _ = all_raw[tid]
        for tx_r, ty_r, h_m, cr_r in trees:
            tx = ax[0] * tx_r + ax[1] * ty_r + ax[2]
            tz = az[0] * tx_r + az[1] * ty_r + az[2]
            gx, gz = int(math.floor(tx / CELL_T)), int(math.floor(tz / CELL_T))
            dup = False
            for ox in (-1, 0, 1):
                for oz in (-1, 0, 1):
                    for ex, ez in tree_grid[(gx + ox, gz + oz)]:
                        if (ex - tx) ** 2 + (ez - tz) ** 2 < 6.76:  # 2.6m
                            dup = True
                            break
                    if dup:
                        break
                if dup:
                    break
            if dup:
                continue
            fused_trees.append([round(tx, 1), round(tz, 1), h_m, cr_r])
            tree_grid[(gx, gz)].append((tx, tz))

    # Concatenate & deduplicate DTM vertices (rounding to 2m grid bin)
    all_dtm = np.vstack([t_dtm_world[tid] for tid in TILE_IDS])
    dtm_min_x, dtm_max_x = float(all_dtm[:, 0].min()), float(all_dtm[:, 0].max())
    dtm_min_z, dtm_max_z = float(all_dtm[:, 1].min()), float(all_dtm[:, 1].max())
    print(f"\n[Mosaic Coverage] X=[{dtm_min_x:.1f}, {dtm_max_x:.1f}]m ({dtm_max_x-dtm_min_x:.0f}m wide), Z=[{dtm_min_z:.1f}, {dtm_max_z:.1f}]m ({dtm_max_z-dtm_min_z:.0f}m deep)")
    print(f"[Fused Counts] Buildings: {len(fused_blds)} | Trees: {len(fused_trees)} | Raw DTM pts: {len(all_dtm)}")

    # Subsample DTM slightly if dense duplicates exist
    px_bin = np.round(all_dtm[:, 0] / 8.0).astype(np.int64)
    pz_bin = np.round(all_dtm[:, 1] / 8.0).astype(np.int64)
    keys = px_bin * 100000 + pz_bin
    _, uniq_idx = np.unique(keys, return_index=True)
    dtm_u = all_dtm[uniq_idx]
    print(f"[DTM Dedup] {len(dtm_u)} unique TIN vertices (elev {dtm_u[:,2].min():.2f}m .. {dtm_u[:,2].max():.2f}m)")

    # Build fused high-precision DTM grid covering terrain bounds (use union of DXF mosaic + slight margin, clipped within OSM bounds)
    grid_min_x = max(bounds["min_x"], math.floor((dtm_min_x - 80) / 50) * 50)
    grid_max_x = min(bounds["max_x"], math.ceil((dtm_max_x + 80) / 50) * 50)
    grid_min_z = max(bounds["min_z"], math.floor((dtm_min_z - 80) / 50) * 50)
    grid_max_z = min(bounds["max_z"], math.ceil((dtm_max_z + 80) / 50) * 50)

    cols, rows = 128, 96
    print(f"[DTM Grid] Interpolating {cols}x{rows} over X=[{grid_min_x}, {grid_max_x}], Z=[{grid_min_z}, {grid_max_z}] ...")
    gxs = np.linspace(grid_min_x, grid_max_x, cols)
    gzs = np.linspace(grid_min_z, grid_max_z, rows)
    px, pz, py = dtm_u[:, 0], dtm_u[:, 1], dtm_u[:, 2]

    # Precompute tile bbox masks for edge feathering
    tile_boxes = [tile_regs[tid]["bbox_three"] for tid in TILE_IDS]

    elevations = []
    for r in range(rows):
        gz = float(gzs[r])
        dz2 = (pz - gz) ** 2
        for c in range(cols):
            gx = float(gxs[c])
            d2 = (px - gx) ** 2 + dz2
            idx6 = np.argpartition(d2, 6)[:6]
            ds = np.sqrt(d2[idx6])
            if ds.min() < 0.05:
                dtm_val = float(py[idx6[int(np.argmin(ds))]])
            else:
                w = 1.0 / (ds ** 2 + 1e-6)
                dtm_val = float(np.sum(w * py[idx6]) / np.sum(w))
            # Min distance to any covered tile rectangle
            d_tile = min(
                math.hypot(max(0.0, b["min_x"] - gx, gx - b["max_x"]), max(0.0, b["min_z"] - gz, gz - b["max_z"]))
                for b in tile_boxes
            )
            if d_tile <= 5.0:
                val = dtm_val
            elif d_tile >= 100.0:
                base_v = sample_srtm(gx, gz)
                val = dtm_val * 0.55 + base_v * 0.45
            else:
                t = (d_tile - 5.0) / 95.0
                base_v = sample_srtm(gx, gz)
                val = dtm_val * (1.0 - 0.45 * t) + base_v * (0.45 * t)
            elevations.append(round(val, 2))

    dtm_grid = {
        "cols": cols,
        "rows": rows,
        "local_bounds": {
            "min_x": float(grid_min_x),
            "max_x": float(grid_max_x),
            "min_z": float(grid_min_z),
            "max_z": float(grid_max_z),
        },
        "min_elevation": round(min(elevations), 2),
        "max_elevation": round(max(elevations), 2),
        "dxf_dtm_min": round(float(dtm_u[:, 2].min()), 2),
        "dxf_dtm_max": round(float(dtm_u[:, 2].max()), 2),
        "source": "地政司 Taiwan DTM 2024 (6 圖磚拼接) + Copernicus/SRTM DEM",
        "elevations": elevations,
    }

    report = {
        "tiles": tile_regs,
        "seam_checks": seam_checks,
        "mosaic_bounds_m": dtm_grid["local_bounds"],
        "fused_counts": {
            "buildings": len(fused_blds),
            "trees": len(fused_trees),
            "unique_dtm_vertices": int(len(dtm_u)),
        },
    }
    (DATA_DIR / "dxf_stitch_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    out = {
        "meta": {
            "sources": [
                "地政司 - Taiwan DTM 2024 (6 圖磚 10EB64/19FA8F/1FBD0E/2A99F4/6B2F1F/BFA284 拼接)",
                "Overture Maps Foundation - Buildings 2026 (ODbL)",
                "Meta & WRI - Global Canopy Height Maps v2 2026 (CC BY 4.0)",
            ],
            "tiles": tile_regs,
            "seam_checks": seam_checks,
            "dtm_tin_vertices": int(len(dtm_u)),
        },
        "dtm_grid": dtm_grid,
        "buildings": fused_blds,
        "trees": fused_trees,
    }
    out_path = DATA_DIR / "dxf_highres.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"[Done] Saved {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
