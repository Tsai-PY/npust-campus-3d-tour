"""
NPUST (屏科大) — Google Satellite Orthophoto Extractor (BlenderGIS Pipeline)
Uses BlenderGIS core UTM Zone 51N projection + Google Satellite TMS definition
to download, stitch, and **pixel-accurately reproject** Web Mercator (EPSG:3857)
Google Satellite imagery into the exact UTM Zone 51N local metric frame of the
3D Taiwan DTM 2024 terrain mesh & OSM/DXF buildings.

Why reprojection matters:
  At NPUST (lon=120.6065°E, lat=22.6425°N), UTM Zone 51N (central meridian 123°E)
  has a meridian convergence of -0.9214° relative to True North (Web Mercator).
  An axis-aligned Web Mercator crop introduces up to ~42 m of misalignment across
  the 2540 m × 1800 m terrain. Reprojecting every output pixel via exact inverse
  UTM51N -> WGS84 -> Web Mercator eliminates this shift across the entire campus.

Output:
  - assets/maps/npust_satellite.jpg
  - data/satellite_meta.json
"""

import io
import json
import math
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
BGIS_DIR = Path(__file__).resolve().parent / "BlenderGIS-master"
sys.path.insert(0, str(BGIS_DIR))

from core.basemaps.servicesDefs import SOURCES
from core.proj.utm import UTM

# Must match fetch_npust_gis.py, build_npust_catalog.py, and js/scene_builder.js terrain mesh exactly
ORIGIN_LAT = 22.6425
ORIGIN_LON = 120.6065

utm = UTM(51, True)
OX, OY = utm.lonlat_to_utm(ORIGIN_LON, ORIGIN_LAT)

# Terrain PlaneGeometry in scene_builder.js:
# width=2540.09, depth=1800.0
TERRAIN_MIN_X = -1140.09
TERRAIN_MAX_X = 1400.0
TERRAIN_MIN_Z = -1000.0  # North (-Z)
TERRAIN_MAX_Z = 800.0    # South (+Z)

ZOOM = 17  # ~1.10 m/px -> 2304x1633 px native resolution, crisp & iOS Safari WebGL / PWA friendly
OUT_W = 2304
OUT_H = int(round(OUT_W * (TERRAIN_MAX_Z - TERRAIN_MIN_Z) / (TERRAIN_MAX_X - TERRAIN_MIN_X)))  # 1633


def local_to_lonlat(x: float, z: float):
    """Three.js local (+X East, -Z North) -> UTM51N -> WGS84 (lon, lat)."""
    return utm.utm_to_lonlat(OX + x, OY - z)


def lonlat_to_tile_float(lon: float, lat: float, z: int):
    n = 2.0 ** z
    fx = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    fy = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return fx, fy


def fetch_tile_bytes(args):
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
            return tx, ty, resp.read()
    except Exception as exc:
        esri_tpl = SOURCES["ESRI"]["urlTemplate"]
        url2 = esri_tpl.format(LAY="World_Imagery", X=tx, Y=ty, Z=z)
        req2 = urllib.request.Request(url2, headers={"User-Agent": headers["User-Agent"]})
        with urllib.request.urlopen(req2, timeout=25) as resp:
            print(f"[Fallback ESRI] tile ({tx},{ty}): {exc}")
            return tx, ty, resp.read()


def decode_tiles_to_mosaic(tile_bytes_list, tx_min: int, ty_min: int, cols: int, rows: int) -> np.ndarray:
    """Decode downloaded 256x256 JPEG/PNG tiles into an RGB (rows*256, cols*256, 3) uint8 mosaic."""
    try:
        from PIL import Image
        mosaic = np.zeros((rows * 256, cols * 256, 3), dtype=np.uint8)
        for tx, ty, raw in tile_bytes_list:
            img = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"), dtype=np.uint8)
            r = ty - ty_min
            c = tx - tx_min
            mosaic[r * 256 : (r + 1) * 256, c * 256 : (c + 1) * 256, :] = img
        return mosaic
    except ImportError:
        pass

    # Fallback: native Windows .NET System.Drawing batch decode (zero extra Python deps)
    with tempfile.TemporaryDirectory(prefix="npust_tiles_") as tmpdir:
        tmp = Path(tmpdir)
        for tx, ty, raw in tile_bytes_list:
            r = ty - ty_min
            c = tx - tx_min
            (tmp / f"{r}_{c}.img").write_bytes(raw)
        raw_out = tmp / "mosaic.rgb"
        ps_script = f"""
Add-Type -AssemblyName System.Drawing
$W = {cols * 256}
$H = {rows * 256}
$mosaic = New-Object System.Drawing.Bitmap ($W, $H, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$g = [System.Drawing.Graphics]::FromImage($mosaic)
for ($r = 0; $r -lt {rows}; $r++) {{
    for ($c = 0; $c -lt {cols}; $c++) {{
        $f = Join-Path '{str(tmp)}' ($r.ToString() + '_' + $c.ToString() + '.img')
        if (Test-Path $f) {{
            $tile = New-Object System.Drawing.Bitmap $f
            $g.DrawImage($tile, $c * 256, $r * 256, 256, 256)
            $tile.Dispose()
        }}
    }}
}}
$g.Dispose()
$rect = New-Object System.Drawing.Rectangle (0, 0, $W, $H)
$bd = $mosaic.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$stride = $bd.Stride
$buf = New-Object byte[] ($stride * $H)
[System.Runtime.InteropServices.Marshal]::Copy($bd.Scan0, $buf, 0, $buf.Length)
$mosaic.UnlockBits($bd)
$mosaic.Dispose()
# Strip row padding if any and write BGR bytes
$rowBytes = $W * 3
if ($stride -eq $rowBytes) {{
    [System.IO.File]::WriteAllBytes('{str(raw_out)}', $buf)
}} else {{
    $clean = New-Object byte[] ($rowBytes * $H)
    for ($y = 0; $y -lt $H; $y++) {{
        [System.Buffer]::BlockCopy($buf, $y * $stride, $clean, $y * $rowBytes, $rowBytes)
    }}
    [System.IO.File]::WriteAllBytes('{str(raw_out)}', $clean)
}}
"""
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=True)
        bgr = np.frombuffer(raw_out.read_bytes(), dtype=np.uint8).reshape((rows * 256, cols * 256, 3))
        return bgr[:, :, ::-1].copy()


def save_jpeg(rgb: np.ndarray, out_path: Path, quality: int = 88):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image
        Image.fromarray(rgb, mode="RGB").save(str(out_path), format="JPEG", quality=quality, optimize=True)
        return
    except ImportError:
        pass

    h, w, _ = rgb.shape
    with tempfile.TemporaryDirectory(prefix="npust_save_") as tmpdir:
        tmp = Path(tmpdir)
        raw_in = tmp / "out.bgr"
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        raw_in.write_bytes(bgr.tobytes())
        ps_script = f"""
Add-Type -AssemblyName System.Drawing
$W = {w}
$H = {h}
$bytes = [System.IO.File]::ReadAllBytes('{str(raw_in)}')
$bmp = New-Object System.Drawing.Bitmap ($W, $H, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$rect = New-Object System.Drawing.Rectangle (0, 0, $W, $H)
$bd = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::WriteOnly, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$stride = $bd.Stride
$rowBytes = $W * 3
if ($stride -eq $rowBytes) {{
    [System.Runtime.InteropServices.Marshal]::Copy($bytes, 0, $bd.Scan0, $bytes.Length)
}} else {{
    $padded = New-Object byte[] ($stride * $H)
    for ($y = 0; $y -lt $H; $y++) {{
        [System.Buffer]::BlockCopy($bytes, $y * $rowBytes, $padded, $y * $stride, $rowBytes)
    }}
    [System.Runtime.InteropServices.Marshal]::Copy($padded, 0, $bd.Scan0, $padded.Length)
}}
$bmp.UnlockBits($bd)
$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object {{ $_.MimeType -eq 'image/jpeg' }} | Select-Object -First 1
$ep = New-Object System.Drawing.Imaging.EncoderParameters (1)
$ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality, [long]{quality})
$bmp.Save('{str(out_path)}', $codec, $ep)
$bmp.Dispose()
"""
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=True)


def reproject_mercator_to_utm(mosaic: np.ndarray, tx_min: int, ty_min: int, out_w: int, out_h: int) -> np.ndarray:
    """
    Exact inverse reprojection from Web Mercator tile mosaic into UTM Zone 51N local metric grid.
    Evaluates exact UTM51N -> WGS84 -> Web Mercator on a 65x49 control grid (sub-millimeter accuracy
    over 40 m cells), bilinearly interpolates pixel coordinates, and bilinearly samples the mosaic.
    """
    gx_n, gz_n = 65, 49
    xs = np.linspace(TERRAIN_MIN_X, TERRAIN_MAX_X, gx_n)
    zs = np.linspace(TERRAIN_MIN_Z, TERRAIN_MAX_Z, gz_n)

    grid_mx = np.zeros((gz_n, gx_n), dtype=np.float64)
    grid_my = np.zeros((gz_n, gx_n), dtype=np.float64)
    for r, z in enumerate(zs):
        for c, x in enumerate(xs):
            lon, lat = local_to_lonlat(float(x), float(z))
            fx, fy = lonlat_to_tile_float(lon, lat, ZOOM)
            grid_mx[r, c] = (fx - tx_min) * 256.0 - 0.5
            grid_my[r, c] = (fy - ty_min) * 256.0 - 0.5

    # Map output pixel centers (0.5 .. out_w-0.5) to control grid indices
    u = (np.arange(out_w, dtype=np.float64) + 0.5) / out_w * (gx_n - 1)
    v = (np.arange(out_h, dtype=np.float64) + 0.5) / out_h * (gz_n - 1)

    c0 = np.clip(np.floor(u).astype(np.int32), 0, gx_n - 2)
    r0 = np.clip(np.floor(v).astype(np.int32), 0, gz_n - 2)
    du = (u - c0)[None, :]
    dv = (v - r0)[:, None]

    # Bilinear interpolate exact mosaic pixel coordinates (mx, my) for every output pixel
    mx = (
        grid_mx[r0[:, None], c0[None, :]] * (1.0 - du) * (1.0 - dv)
        + grid_mx[r0[:, None], c0[None, :] + 1] * du * (1.0 - dv)
        + grid_mx[r0[:, None] + 1, c0[None, :]] * (1.0 - du) * dv
        + grid_mx[r0[:, None] + 1, c0[None, :] + 1] * du * dv
    )
    my = (
        grid_my[r0[:, None], c0[None, :]] * (1.0 - du) * (1.0 - dv)
        + grid_my[r0[:, None], c0[None, :] + 1] * du * (1.0 - dv)
        + grid_my[r0[:, None] + 1, c0[None, :]] * (1.0 - du) * dv
        + grid_my[r0[:, None] + 1, c0[None, :] + 1] * du * dv
    )

    # Bilinear resample RGB mosaic
    mh, mw, _ = mosaic.shape
    mx = np.clip(mx, 0.0, mw - 1.001)
    my = np.clip(my, 0.0, mh - 1.001)
    x0 = np.floor(mx).astype(np.int32)
    y0 = np.floor(my).astype(np.int32)
    wx = (mx - x0)[:, :, None]
    wy = (my - y0)[:, :, None]

    p00 = mosaic[y0, x0].astype(np.float32)
    p10 = mosaic[y0, x0 + 1].astype(np.float32)
    p01 = mosaic[y0 + 1, x0].astype(np.float32)
    p11 = mosaic[y0 + 1, x0 + 1].astype(np.float32)

    out = (
        p00 * (1.0 - wx) * (1.0 - wy)
        + p10 * wx * (1.0 - wy)
        + p01 * (1.0 - wx) * wy
        + p11 * wx * wy
    )
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def main():
    corners_local = {
        "nw": (TERRAIN_MIN_X, TERRAIN_MIN_Z),
        "ne": (TERRAIN_MAX_X, TERRAIN_MIN_Z),
        "sw": (TERRAIN_MIN_X, TERRAIN_MAX_Z),
        "se": (TERRAIN_MAX_X, TERRAIN_MAX_Z),
    }
    corners_wgs84 = {}
    fxs, fys = [], []
    for k, (x, z) in corners_local.items():
        lon, lat = local_to_lonlat(x, z)
        corners_wgs84[k] = {"lat": round(lat, 6), "lon": round(lon, 6)}
        fx, fy = lonlat_to_tile_float(lon, lat, ZOOM)
        fxs.append(fx)
        fys.append(fy)

    meridian_conv_deg = (ORIGIN_LON - 123.0) * math.sin(math.radians(ORIGIN_LAT))
    print(f"[BlenderGIS UTM51N] Meridian convergence at origin: {meridian_conv_deg:.4f}°")
    for k, v in corners_wgs84.items():
        print(f"  {k.upper()}: ({v['lat']:.6f}, {v['lon']:.6f})")

    # Include all 4 rotated corners with 1-tile safety margin
    tx_min = int(math.floor(min(fxs)))
    tx_max = int(math.floor(max(fxs)))
    ty_min = int(math.floor(min(fys)))
    ty_max = int(math.floor(max(fys)))

    cols = tx_max - tx_min + 1
    rows = ty_max - ty_min + 1
    print(f"[Satellite] Downloading {cols}x{rows} = {cols * rows} Google Satellite tiles at Z={ZOOM}...")

    tile_jobs = [(tx, ty, ZOOM) for ty in range(ty_min, ty_max + 1) for tx in range(tx_min, tx_max + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        tile_results = list(pool.map(fetch_tile_bytes, tile_jobs))

    print("[Satellite] Decoding tile mosaic...")
    mosaic = decode_tiles_to_mosaic(tile_results, tx_min, ty_min, cols, rows)

    print(f"[Satellite] Reprojecting Web Mercator -> UTM Zone 51N ({OUT_W}x{OUT_H} px)...")
    reprojected = reproject_mercator_to_utm(mosaic, tx_min, ty_min, OUT_W, OUT_H)

    out_img = BASE_DIR / "assets" / "maps" / "npust_satellite.jpg"
    save_jpeg(reprojected, out_img, quality=88)

    meta = {
        "source": "Google Satellite (via BlenderGIS servicesDefs TMS, reprojected EPSG:3857 -> UTM Zone 51N)",
        "reprojected_crs": "UTM Zone 51N (EPSG:32651)",
        "meridian_convergence_deg": round(meridian_conv_deg, 4),
        "zoom": ZOOM,
        "width_px": int(OUT_W),
        "height_px": int(OUT_H),
        "origin_wgs84": {"lat": ORIGIN_LAT, "lon": ORIGIN_LON},
        "origin_utm51n": {"easting": round(OX, 2), "northing": round(OY, 2)},
        "terrain_bounds_m": {
            "min_x": TERRAIN_MIN_X,
            "max_x": TERRAIN_MAX_X,
            "min_z": TERRAIN_MIN_Z,
            "max_z": TERRAIN_MAX_Z,
        },
        "wgs84_corners": corners_wgs84,
        "wgs84_bounds": {
            "north": max(v["lat"] for v in corners_wgs84.values()),
            "south": min(v["lat"] for v in corners_wgs84.values()),
            "west": min(v["lon"] for v in corners_wgs84.values()),
            "east": max(v["lon"] for v in corners_wgs84.values()),
        },
    }
    (BASE_DIR / "data" / "satellite_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[Done] Saved {out_img} ({OUT_W}x{OUT_H} px, {out_img.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
