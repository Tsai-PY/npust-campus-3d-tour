import json
from pathlib import Path

root = Path(r"C:\download\npust-campus-3d-tour\data")
d = json.loads((root / "npust_gis_data.json").read_text(encoding="utf-8"))
r = json.loads((root / "dxf_stitch_report.json").read_text(encoding="utf-8"))

print("=== TILE AFFINE ===")
for tid, info in r["tiles"].items():
    print(f"  {tid}: ax={info['affine_x']} az={info['affine_z']} matches={info['matched_pairs']} rmse={info['building_rmse_m']} bbox={info['bbox_three']}")

cb = d.get("campus_boundary", [])
if cb:
    print(f"\n=== CAMPUS BOUNDARY ({len(cb)} pts) ===")
    print(f"  X=[{min(p[0] for p in cb):.1f}, {max(p[0] for p in cb):.1f}] Z=[{min(p[1] for p in cb):.1f}, {max(p[1] for p in cb):.1f}]")

print(f"\n=== NAMED BUILDINGS ({sum(1 for b in d['buildings'] if b['name'])}) ===")
for b in sorted(d["buildings"], key=lambda x: (x["centroid"][1], x["centroid"][0])):
    if b["name"]:
        print(f"  {b['osm_id']}: {b['name']} @ {b['centroid']} h={b['height']} lv={b['levels']} t={b['building_type']}")

print(f"\n=== WATERS ({len(d['waters'])}) ===")
for w in d["waters"]:
    print(f"  {w['osm_id']}: {w['name']} ({w['water']}) @ {w['centroid']} pts={len(w['polygon'])}")

print(f"\n=== LEISURES ({len(d['leisures'])}) ===")
for l in d["leisures"]:
    print(f"  {l['osm_id']}: {l['name']} ({l['leisure']}/{l['sport']}) @ {l['centroid']}")

print(f"\n=== PARKINGS ({len(d['parkings'])}) ===")
for p in d["parkings"]:
    print(f"  {p['osm_id']}: {p['name']} @ {p['centroid']}")

print("\n=== ROAD NAMES ===")
print(sorted(set(x["name"] for x in d["roads"] if x["name"])))

print(f"\n=== KEY POIs ===")
for p in d["pois"]:
    t = p["tags"]
    if t.get("highway") == "bus_stop" or t.get("amenity") in ("bicycle_rental", "parking", "cafe", "restaurant", "fast_food") or "門" in p["name"] or "湖" in p["name"] or "坡" in p["name"] or "中心" in p["name"] or "館" in p["name"] or "宿舍" in p["name"] or "園" in p["name"]:
        print(f"  {p['id']}: {p['name']} @ [{p['x']},{p['z']}] { {k:v for k,v in t.items() if k in ('highway','amenity','tourism','shop','natural')} }")
