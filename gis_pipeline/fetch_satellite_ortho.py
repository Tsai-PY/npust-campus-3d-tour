"""
NPUST (屏科大) — Google Satellite Orthophoto Extractor (BlenderGIS Pipeline)
Uses BlenderGIS core UTM Zone 51N projection + Google Satellite TMS definition + bundled imageio
to download, stitch, and pixel-accurately crop high-resolution Google Satellite imagery
matching the exact 3D DTM 2024 terrain mesh bounds.

Output:
  - assets/maps/npust_satellite.jpg
  - data/satellite_meta.json
"""

import io
import json
import math
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
BGIS_DIR = Path(__file__).resolve().parent / "BlenderGIS-master"
sys.path.insert(0, str(BGIS_DIR))

from core.basemaps.servicesDefs import SOURCES
from core.lib import imageio
from core.proj.utm import UTM

# Must match fetch_npust_gis.py and js/scene_builder.js terrain mesh exactly
ORIGIN_LAT = 22.6425
ORIGIN_LON = 120.6065

utm = UTM(51, True)
OX, OY = utm.lonlat_to_utm(ORIGIN_LON, ORIGIN_LAT)

# Terrain PlaneGeometry in scene_builder.js:
# width=2800, depth=1800, offsetX=0, offsetZ=-100
TERRAIN_MIN_X = -1400.0
TERRAIN_MAX_X = 1400.0
TERRAIN_MIN_Z = -1000.0  # North (-Z)
TERRAIN_MAX_Z = 800.0    # South (+Z)

ZOOM = 17  # ~1.10 m/px -> ~2540x1630 px, crisp & iOS Safari WebGL / PWA cache friendly


def local_to_lonlat(x: float, z: float):
    # Three.js local (+X East, -Z North) -> UTM51N -> WGS84 (lon, lat)
    return utm.utm_to_lonlat(OX + x, OY - z)


def lonlat_to_tile_float(lon: float, lat: float, z: int):
    n = 2.0 ** z
    fx = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    fy = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return fx, fy


def fetch_tile(args):
    tx, ty, z = args
    google_tpl = SOURCES["GOOGLE"]["urlTemplate"].replace("http://", "https://")
    url = google_tpl.format(LAY="s", X=tx, Y=ty, Z=z)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": SOURCES["GOOGLE"]["referer"],
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read()
        arr = imageio.imread(io.BytesIO(raw))
        return tx, ty, arr[:, :, :3]
    except Exception as exc:
        esri_tpl = SOURCES["ESRI"]["urlTemplate"]
        url2 = esri_tpl.format(LAY="World_Imagery", X=tx, Y=ty, Z=z)
        req2 = urllib.request.Request(url2, headers={"User-Agent": headers["User-Agent"]})
        with urllib.request.urlopen(req2, timeout=25) as resp:
            raw = resp.read()
        arr = imageio.imread(io.BytesIO(raw))
        print(f"[Fallback ESRI] tile ({tx},{ty}): {exc}")
        return tx, ty, arr[:, :, :3]


def main():
    west_lon, north_lat = local_to_lonlat(TERRAIN_MIN_X, TERRAIN_MIN_Z)
    east_lon, south_lat = local_to_lonlat(TERRAIN_MAX_X, TERRAIN_MAX_Z)

    print("[BlenderGIS UTM51N] Terrain WGS84 bounds:")
    print(f"  NW: ({north_lat:.6f}, {west_lon:.6f})")
    print(f"  SE: ({south_lat:.6f}, {east_lon:.6f})")

    fx0, fy0 = lonlat_to_tile_float(west_lon, north_lat, ZOOM)
    fx1, fy1 = lonlat_to_tile_float(east_lon, south_lat, ZOOM)

    tx_min, tx_max = int(math.floor(fx0)), int(math.floor(fx1))
    ty_min, ty_max = int(math.floor(fy0)), int(math.floor(fy1))

    cols = tx_max - tx_min + 1
    rows = ty_max - ty_min + 1
    print(f"[Satellite] Downloading {cols}x{rows} = {cols * rows} Google Satellite tiles at Z={ZOOM}...")

    tile_jobs = [(tx, ty, ZOOM) for ty in range(ty_min, ty_max + 1) for tx in range(tx_min, tx_max + 1)]
    mosaic = np.zeros((rows * 256, cols * 256, 3), dtype=np.uint8)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for tx, ty, img in pool.map(fetch_tile, tile_jobs):
            r = ty - ty_min
            c = tx - tx_min
            mosaic[r * 256 : (r + 1) * 256, c * 256 : (c + 1) * 256, :] = img

    px_left = int(round((fx0 - tx_min) * 256))
    px_right = int(round((fx1 - tx_min) * 256))
    px_top = int(round((fy0 - ty_min) * 256))
    px_bottom = int(round((fy1 - ty_min) * 256))

    cropped = mosaic[px_top:px_bottom, px_left:px_right, :]
    out_img = BASE_DIR / "assets" / "maps" / "npust_satellite.jpg"
    out_img.parent.mkdir(parents=True, exist_ok=True)
    imageio.imwrite(str(out_img), cropped, quality=86)

    meta = {
        "source": "Google Satellite (via BlenderGIS servicesDefs TMS & UTM Zone 51N)",
        "zoom": ZOOM,
        "width_px": int(cropped.shape[1]),
        "height_px": int(cropped.shape[0]),
        "origin_wgs84": {"lat": ORIGIN_LAT, "lon": ORIGIN_LON},
        "origin_utm51n": {"easting": round(OX, 2), "northing": round(OY, 2)},
        "terrain_bounds_m": {
            "min_x": TERRAIN_MIN_X,
            "max_x": TERRAIN_MAX_X,
            "min_z": TERRAIN_MIN_Z,
            "max_z": TERRAIN_MAX_Z,
        },
        "wgs84_bounds": {
            "north": round(north_lat, 6),
            "south": round(south_lat, 6),
            "west": round(west_lon, 6),
            "east": round(east_lon, 6),
        },
    }
    (BASE_DIR / "data" / "satellite_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[Done] Saved {out_img} ({cropped.shape[1]}x{cropped.shape[0]} px, {out_img.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
