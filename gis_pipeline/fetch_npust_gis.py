"""
National Pingtung University of Science and Technology (屏科大 NPUST) GIS Open Data Pipeline
Powered by BlenderGIS core projection modules (UTM Zone 51N) + OpenStreetMap API + Copernicus/SRTM DEM.

Outputs:
  - data/osm_raw.json        : Raw OSM / Overpass API response
  - data/dem_grid.json       : Real elevation grid (meters above sea level)
  - data/npust_gis_data.json : Projected local metric geometry (+X East, -Z North)
"""

import json
import math
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
BGIS_DIR = Path(__file__).resolve().parent / "BlenderGIS-master"
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(BGIS_DIR))
BGIS_UTM = None
try:
    from core.proj.utm import UTM
    BGIS_UTM = UTM
    print("[BlenderGIS] Loaded core.proj.utm.UTM successfully.")
except Exception as exc:
    print(f"[BlenderGIS] Notice: fallback to pure-Python WGS84->UTM math ({exc})")

# NPUST Geographic Center (WGS84) — Neipu Township, Pingtung County (No. 1 Shuefu Rd.)
ORIGIN_LAT = 22.6425
ORIGIN_LON = 120.6065

# Generous bounding box covering entire NPUST campus + all 6 TopoExport tiles
BBOX = {
    "south": 22.6280,
    "west": 120.5880,
    "north": 22.6560,
    "east": 120.6280,
}


class LocalProjector:
    """Projects WGS84 (lon, lat) to local metric (x_east, z_south) using BlenderGIS UTM Zone 51N."""

    def __init__(self, origin_lon: float, origin_lat: float):
        self.origin_lon = origin_lon
        self.origin_lat = origin_lat
        self.utm = None
        if BGIS_UTM is not None:
            try:
                self.utm = BGIS_UTM(51, True)
                self.ox, self.oy = self.utm.lonlat_to_utm(origin_lon, origin_lat)
                print(f"[BlenderGIS UTM51N] Origin ({origin_lat}, {origin_lon}) -> ({self.ox:.2f}, {self.oy:.2f})")
            except Exception as exc:
                print(f"[BlenderGIS UTM51N] Error: {exc}")
                self.utm = None
        if self.utm is None:
            self.meters_per_deg_lat = 110742.0
            self.meters_per_deg_lon = 111320.0 * math.cos(math.radians(origin_lat))

    def to_local(self, lon: float, lat: float):
        """Return (x_east_m, z_south_m) in Three.js convention (+X East, -Z North)."""
        if self.utm is not None:
            ux, uy = self.utm.lonlat_to_utm(lon, lat)
            east_m = ux - self.ox
            north_m = uy - self.oy
        else:
            east_m = (lon - self.origin_lon) * self.meters_per_deg_lon
            north_m = (lat - self.origin_lat) * self.meters_per_deg_lat
        return round(east_m, 2), round(-north_m, 2)


def fetch_json_url(url: str, data: bytes = None, timeout: int = 60):
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": "NPUST-Campus-3D-Tour-BlenderGIS/1.0 (Academic GIS Visualization)"
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_osm_overpass():
    """Fetch real OpenStreetMap Open Data via official OSM API & Overpass API."""
    s, w, n, e = BBOX["south"], BBOX["west"], BBOX["north"], BBOX["east"]

    osm_api_url = f"https://api.openstreetmap.org/api/0.6/map.json?bbox={w},{s},{e},{n}"
    try:
        print(f"[OSM] Querying Official OSM API: {osm_api_url}")
        data = fetch_json_url(osm_api_url, timeout=60)
        elements = data.get("elements", [])
        if elements:
            print(f"[OSM] Official OSM API returned {len(elements)} elements!")
            return data
    except Exception as exc:
        print(f"[OSM] Official OSM API failed: {exc}")

    query = f"""
    [out:json][timeout:60];
    (
      way["building"]({s},{w},{n},{e});
      relation["building"]({s},{w},{n},{e});
      way["highway"]({s},{w},{n},{e});
      way["natural"="water"]({s},{w},{n},{e});
      relation["natural"="water"]({s},{w},{n},{e});
      way["water"]({s},{w},{n},{e});
      way["waterway"]({s},{w},{n},{e});
      way["leisure"]({s},{w},{n},{e});
      relation["leisure"]({s},{w},{n},{e});
      way["amenity"]({s},{w},{n},{e});
      relation["amenity"]({s},{w},{n},{e});
      way["landuse"]({s},{w},{n},{e});
      way["natural"="wood"]({s},{w},{n},{e});
      way["natural"="grassland"]({s},{w},{n},{e});
      node["name"]({s},{w},{n},{e});
      node["amenity"]({s},{w},{n},{e});
      node["highway"="bus_stop"]({s},{w},{n},{e});
    );
    out body;
    >;
    out skel qt;
    """
    endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass.osm.ch/api/interpreter",
    ]
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    last_err = None
    for ep in endpoints:
        try:
            print(f"[OSM] Querying Overpass endpoint: {ep}")
            data = fetch_json_url(ep, data=payload, timeout=60)
            elements = data.get("elements", [])
            print(f"[OSM] Received {len(elements)} elements.")
            return data
        except Exception as exc:
            print(f"[OSM] Endpoint failed ({ep}): {exc}")
            last_err = exc
            time.sleep(1)
    raise RuntimeError(f"All OSM endpoints failed: {last_err}")


def fetch_dem_grid(cols: int = 36, rows: int = 28):
    """Fetch real Copernicus/SRTM DEM elevation grid via Open-Meteo Elevation API."""
    s, w, n, e = BBOX["south"], BBOX["west"], BBOX["north"], BBOX["east"]
    lats = []
    lons = []
    for r in range(rows):
        lat = n - (n - s) * (r / (rows - 1))
        for c in range(cols):
            lon = w + (e - w) * (c / (cols - 1))
            lats.append(round(lat, 6))
            lons.append(round(lon, 6))

    elevations = []
    batch_size = 90
    for i in range(0, len(lats), batch_size):
        lat_str = ",".join(str(v) for v in lats[i : i + batch_size])
        lon_str = ",".join(str(v) for v in lons[i : i + batch_size])
        url = f"https://api.open-meteo.com/v1/elevation?latitude={lat_str}&longitude={lon_str}"
        try:
            res = fetch_json_url(url, timeout=30)
            elevations.extend(res.get("elevation", []))
        except Exception as exc:
            print(f"[DEM] Batch {i} failed: {exc}")
            elevations.extend([50.0] * len(lats[i : i + batch_size]))
        time.sleep(0.15)

    if len(elevations) != rows * cols:
        elevations = [50.0] * (rows * cols)

    min_el = min(elevations)
    max_el = max(elevations)
    print(f"[DEM] Fetched {cols}x{rows} elevation grid: min={min_el:.1f}m, max={max_el:.1f}m")
    return {
        "cols": cols,
        "rows": rows,
        "bbox": BBOX,
        "min_elevation": round(min_el, 2),
        "max_elevation": round(max_el, 2),
        "elevations": [round(float(v), 2) for v in elevations],
    }


def parse_height(tags: dict) -> float:
    if "height" in tags:
        raw = str(tags["height"]).lower().replace("m", "").strip()
        try:
            return max(3.5, float(raw))
        except ValueError:
            pass
    if "building:levels" in tags:
        try:
            levels = float(tags["building:levels"])
            return max(4.0, levels * 3.8)
        except ValueError:
            pass
    btype = tags.get("building", "yes")
    if btype in ("university", "college", "school", "public", "office"):
        return 16.0
    if btype in ("dormitory", "apartments", "residential"):
        return 18.0
    if btype in ("sports_hall", "stadium", "grandstand"):
        return 14.0
    if btype in ("greenhouse",):
        return 5.5
    if btype in ("farm_auxiliary", "barn", "warehouse", "industrial"):
        return 8.5
    if btype in ("roof", "shed", "hut", "garage", "guardhouse"):
        return 4.5
    return 11.5


def process_osm(osm_raw: dict, proj: LocalProjector):
    nodes = {}
    ways = {}
    for el in osm_raw.get("elements", []):
        if el.get("type") == "node":
            nodes[el["id"]] = (el["lon"], el["lat"], el.get("tags", {}))
        elif el.get("type") == "way":
            ways[el["id"]] = el

    buildings = []
    roads = []
    waters = []
    leisures = []
    parkings = []
    green_areas = []
    pois = []
    campus_boundary = []

    def way_to_coords(nds):
        coords = []
        latlons = []
        for nid in nds:
            if nid in nodes:
                lon, lat, _ = nodes[nid]
                x, z = proj.to_local(lon, lat)
                coords.append([x, z])
                latlons.append([round(lat, 6), round(lon, 6)])
        return coords, latlons

    for el in osm_raw.get("elements", []):
        etype = el.get("type")
        tags = el.get("tags", {})
        if etype == "node" and tags:
            name = tags.get("name") or tags.get("name:zh") or tags.get("name:en")
            if name or tags.get("tourism") or tags.get("amenity") or tags.get("highway") == "bus_stop":
                x, z = proj.to_local(el["lon"], el["lat"])
                pois.append({
                    "id": el["id"],
                    "name": name or tags.get("tourism") or tags.get("amenity") or "",
                    "lat": el["lat"],
                    "lon": el["lon"],
                    "x": x,
                    "z": z,
                    "tags": tags,
                })
            continue

        if etype == "relation" and "building" in tags:
            for m in el.get("members", []):
                if m.get("type") == "way" and m.get("role") == "outer" and m.get("ref") in ways:
                    w_el = ways[m["ref"]]
                    coords, latlons = way_to_coords(w_el.get("nodes", []))
                    if len(coords) >= 3:
                        cx = round(sum(p[0] for p in coords) / len(coords), 2)
                        cz = round(sum(p[1] for p in coords) / len(coords), 2)
                        clat = round(sum(p[0] for p in latlons) / len(latlons), 6)
                        clon = round(sum(p[1] for p in latlons) / len(latlons), 6)
                        buildings.append({
                            "osm_id": el["id"],
                            "name": tags.get("name") or tags.get("name:zh") or tags.get("name:en") or "",
                            "building_type": tags.get("building", "yes"),
                            "levels": tags.get("building:levels", ""),
                            "height": round(parse_height(tags), 2),
                            "centroid": [cx, cz],
                            "lat": clat,
                            "lon": clon,
                            "polygon": coords,
                            "tags": tags,
                        })
            continue

        if etype != "way":
            continue

        coords, latlons = way_to_coords(el.get("nodes", []))
        if len(coords) < 2:
            continue

        cx = round(sum(p[0] for p in coords) / len(coords), 2)
        cz = round(sum(p[1] for p in coords) / len(coords), 2)
        clat = round(sum(p[0] for p in latlons) / len(latlons), 6)
        clon = round(sum(p[1] for p in latlons) / len(latlons), 6)

        if tags.get("amenity") == "university" and "屏東科技大學" in (tags.get("name", "")):
            campus_boundary = coords

        if "building" in tags and len(coords) >= 3:
            buildings.append({
                "osm_id": el["id"],
                "name": tags.get("name") or tags.get("name:zh") or tags.get("name:en") or "",
                "building_type": tags.get("building", "yes"),
                "levels": tags.get("building:levels", ""),
                "height": round(parse_height(tags), 2),
                "centroid": [cx, cz],
                "lat": clat,
                "lon": clon,
                "polygon": coords,
                "tags": tags,
            })
        elif "highway" in tags:
            roads.append({
                "osm_id": el["id"],
                "name": tags.get("name", ""),
                "highway": tags.get("highway"),
                "bridge": tags.get("bridge", ""),
                "lanes": tags.get("lanes", ""),
                "points": coords,
            })
        elif tags.get("natural") == "water" or "water" in tags or tags.get("landuse") in ("basin", "reservoir", "aquaculture"):
            if len(coords) >= 3:
                waters.append({
                    "osm_id": el["id"],
                    "name": tags.get("name", "水體"),
                    "water": tags.get("water") or tags.get("landuse", "water"),
                    "centroid": [cx, cz],
                    "polygon": coords,
                })
        elif "leisure" in tags and len(coords) >= 3:
            leisures.append({
                "osm_id": el["id"],
                "name": tags.get("name", ""),
                "leisure": tags.get("leisure"),
                "sport": tags.get("sport", ""),
                "centroid": [cx, cz],
                "polygon": coords,
            })
        elif tags.get("amenity") == "parking" and len(coords) >= 3:
            parkings.append({
                "osm_id": el["id"],
                "name": tags.get("name", ""),
                "centroid": [cx, cz],
                "polygon": coords,
            })
        elif ("landuse" in tags or tags.get("natural") in ("wood", "grassland", "scrub")) and len(coords) >= 3:
            green_areas.append({
                "osm_id": el["id"],
                "name": tags.get("name", ""),
                "landuse": tags.get("landuse") or tags.get("natural", ""),
                "centroid": [cx, cz],
                "polygon": coords,
            })

    return {
        "buildings": buildings,
        "roads": roads,
        "waters": waters,
        "leisures": leisures,
        "parkings": parkings,
        "green_areas": green_areas,
        "pois": pois,
        "campus_boundary": campus_boundary,
    }


def main():
    proj = LocalProjector(ORIGIN_LON, ORIGIN_LAT)
    sw_x, sw_z = proj.to_local(BBOX["west"], BBOX["south"])
    ne_x, ne_z = proj.to_local(BBOX["east"], BBOX["north"])
    print(f"[Proj] Local extent: X=[{sw_x}, {ne_x}]m, Z=[{ne_z}, {sw_z}]m")

    osm_raw_path = DATA_DIR / "osm_raw.json"
    dem_path = DATA_DIR / "dem_grid.json"
    if "--offline" in sys.argv and osm_raw_path.exists() and dem_path.exists():
        print("[Offline] Re-projecting cached osm_raw.json with BlenderGIS UTM Zone 51N ...")
        osm_raw = json.loads(osm_raw_path.read_text(encoding="utf-8"))
        dem = json.loads(dem_path.read_text(encoding="utf-8"))
    else:
        osm_raw = fetch_osm_overpass()
        osm_raw_path.write_text(json.dumps(osm_raw, ensure_ascii=False), encoding="utf-8")

        dem = fetch_dem_grid(cols=36, rows=28)
        dem_path.write_text(json.dumps(dem, ensure_ascii=False, indent=2), encoding="utf-8")

    parsed = process_osm(osm_raw, proj)
    output = {
        "meta": {
            "campus": "國立屏東科技大學（屏科大 NPUST）",
            "campus_en": "National Pingtung University of Science and Technology (NPUST)",
            "address": "屏東縣內埔鄉老埤村學府路1號",
            "origin": {"lat": ORIGIN_LAT, "lon": ORIGIN_LON},
            "bbox": BBOX,
            "local_bounds": {"min_x": sw_x, "max_x": ne_x, "min_z": ne_z, "max_z": sw_z},
            "crs": "UTM Zone 51N (EPSG:32651) -> Local Metric (BlenderGIS)",
            "sources": [
                "OpenStreetMap API (ODbL)",
                "Open-Meteo Copernicus/SRTM DEM",
                "Google Satellite TMS (via BlenderGIS)",
                "國立屏東科技大學官方校園平面圖",
            ],
        },
        "dem": dem,
        **parsed,
    }
    out_path = DATA_DIR / "npust_gis_data.json"
    out_path.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    print(
        f"[Done] Saved {out_path}\n"
        f"  Buildings : {len(parsed['buildings'])}\n"
        f"  Roads     : {len(parsed['roads'])}\n"
        f"  Waters    : {len(parsed['waters'])}\n"
        f"  Leisures  : {len(parsed['leisures'])}\n"
        f"  Parkings  : {len(parsed['parkings'])}\n"
        f"  GreenAreas: {len(parsed['green_areas'])}\n"
        f"  POIs      : {len(parsed['pois'])}"
    )
    named_b = [b for b in parsed["buildings"] if b["name"]]
    print(f"  Named Buildings: {len(named_b)}")
    for b in named_b[:40]:
        print(f"    OSM {b['osm_id']}: {b['name']} @ {b['centroid']} ({b['height']}m)")


if __name__ == "__main__":
    main()
