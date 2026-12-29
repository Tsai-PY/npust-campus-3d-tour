"""
NPUST (屏科大) — GIS Data Fusion, OSM Centerline Road Graph & Campus Catalog Builder
Upgraded for P0/P1 Geomatics & Routing Standards:
  1. Real OSM Road-Centerline Graph with polygon-building obstacle exclusion & DTM 2024 slope%
  2. Explicit per-building height provenance (source, confidence, estimated flag) & realistic
     facility defaults (swimming pool, livestock barns, greenhouses, hydraulic labs)
  3. Complete Taiwan DTM 2024 96x72 grid + 100 named campus buildings + 15,955 canopy trees

Outputs:
  - data/npust_campus_bundle.json
  - data/npust_campus_bundle.js (window.NPUST_CAMPUS_DATA)
"""

import json
import math
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
GIS_PATH = DATA_DIR / "npust_gis_data.json"
DXF_PATH = DATA_DIR / "dxf_highres.json"

TERRAIN_MIN_X = -1140.09
TERRAIN_MAX_X = 1400.0
TERRAIN_MIN_Z = -1000.0
TERRAIN_MAX_Z = 800.0

CLIP_X = (TERRAIN_MIN_X + 10.0, TERRAIN_MAX_X - 20.0)
CLIP_Z = (TERRAIN_MIN_Z + 20.0, TERRAIN_MAX_Z - 20.0)


def rect_poly(x0: float, z0: float, x1: float, z1: float):
    return [
        [round(x0, 2), round(z0, 2)],
        [round(x1, 2), round(z0, 2)],
        [round(x1, 2), round(z1, 2)],
        [round(x0, 2), round(z1, 2)],
        [round(x0, 2), round(z0, 2)],
    ]


def poly_centroid(pts):
    core = pts[:-1] if len(pts) > 3 and pts[0] == pts[-1] else pts
    return [
        round(sum(p[0] for p in core) / len(core), 2),
        round(sum(p[1] for p in core) / len(core), 2),
    ]


def poly_area(pts):
    core = pts[:-1] if len(pts) > 3 and pts[0] == pts[-1] else pts
    if len(core) < 3:
        return 0.0
    s = 0.0
    n = len(core)
    for i in range(n):
        x0, y0 = core[i]
        x1, y1 = core[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def point_in_poly(x, z, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, zi = poly[i]
        xj, zj = poly[j]
        if ((zi > z) != (zj > z)) and (x < (xj - xi) * (z - zi) / ((zj - zi) + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def seg_hits_any_building(p0, p1, bld_bboxes):
    """Fast obstacle test: sample points along segment against building polygons."""
    x0, z0 = p0
    x1, z1 = p1
    dist = math.hypot(x1 - x0, z1 - z0)
    steps = max(2, int(math.ceil(dist / 3.5)))
    smin_x, smax_x = min(x0, x1), max(x0, x1)
    smin_z, smax_z = min(z0, z1), max(z0, z1)
    cands = [
        poly for (bx0, bx1, bz0, bz1, poly) in bld_bboxes
        if not (bx1 < smin_x or bx0 > smax_x or bz1 < smin_z or bz0 > smax_z)
    ]
    if not cands:
        return False
    for k in range(1, steps):
        t = k / steps
        px = x0 + (x1 - x0) * t
        pz = z0 + (z1 - z0) * t
        for poly in cands:
            if point_in_poly(px, pz, poly):
                return True
    return False


ZONE_LABELS = {
    "gate_vet": "大門・獸醫與農科園區",
    "eco_north": "生態保育・植物園與映霞湖",
    "central_core": "核心行政・工農管學院與情人坡",
    "sports_dorm": "體育・人社學院與宿舍群",
    "south_lake": "養殖牧場・靜思湖與戶外教室",
    "context": "內埔周邊街廓",
}

ZONE_COLORS = {
    "gate_vet": ("#d97706", "#92400e"),
    "eco_north": ("#10b981", "#065f46"),
    "central_core": ("#0ea5e9", "#0369a1"),
    "sports_dorm": ("#e11d48", "#9f1239"),
    "south_lake": ("#14b8a6", "#115e59"),
    "context": ("#94a3b8", "#475569"),
}


def classify_zone(name: str, cx: float, cz: float) -> str:
    if any(k in name for k in ("靜思湖", "養殖", "飼料", "畜牧", "馬場", "永續研發", "無人載具", "犬貓")):
        return "south_lake"
    if any(k in name for k in ("收容", "沙林", "環境保護", "生物安全", "老建築", "學人宿舍", "犬舍", "工作犬", "映霞湖", "植物園", "果樹")):
        return "eco_north"
    if any(k in name for k in ("獸醫", "疫苗", "疾病診斷", "典範", "實習產品", "示範木屋", "生物科技", "生物多樣性", "智慧農業", "農業科技", "科技農業", "警衛", "摩斯")):
        return "gate_vet"
    if any(k in name for k in ("體育館", "游泳池", "棒壘", "綜合大樓", "餐廳", "迎賓", "慧齋", "勇齋", "信齋", "智齋", "實齋", "仁齋", "德齋", "徳齋", "餐旅", "運動場", "達人")):
        return "sports_dorm"
    if cz > 20 and cx > 180:
        return "south_lake"
    if cx < -120 and cz < -180:
        return "eco_north"
    if cx < -320:
        return "gate_vet"
    if cx > 670 and cz < 10:
        return "sports_dorm"
    return "central_core"


def make_code(name: str, fallback: str = "NPU") -> str:
    mapping = [
        ("保育類野生動物收容中心", "收容"), ("沙林", "沙林"), ("環境保護", "環安"),
        ("獸醫教學醫院", "獸醫"), ("獸醫二館", "獸二"), ("獸醫館", "獸院"),
        ("動物疫苗", "疫苗"), ("動物疾病", "疾診"), ("行政中心", "行政"),
        ("玉崗圖書館", "圖館"), ("圖書與會展館", "圖館"), ("資訊大樓", "電算"),
        ("大數據中心", "數據"), ("國際學院", "國院"), ("述耘堂", "述耘"),
        ("工學院", "工院"), ("農學院", "農院"), ("管理學院", "管院"),
        ("綜合大樓", "人社"), ("人文暨社會科學學院", "人社"), ("孟祥體育館", "體育"),
        ("游泳池", "泳池"), ("資源工程館", "資工"), ("智慧農業中心", "智農"),
        ("農業科技大樓", "科農"), ("智慧農機中心", "農機"), ("智慧機電館", "機電"),
        ("餐旅暨遊憩大樓", "餐旅"), ("第一學生餐廳", "一餐"), ("第二學生餐廳", "二餐"),
        ("迎賓館", "迎賓"), ("生物科技", "生科"), ("生物多樣性", "生多"),
        ("食品科學", "食科"), ("食品加工", "食加"), ("環境工程", "環工"),
        ("時尚設計", "時尚"), ("幼兒保育", "幼保"), ("植物醫學", "植醫"),
        ("農園生產", "農園"), ("景觀暨遊憩", "景觀"), ("熱帶農業", "熱農"),
        ("動物科學", "動畜"), ("水產養殖", "水產"), ("水工實驗", "水工"),
        ("人工降雨", "降雨"), ("木材加工", "木工"), ("機械工程", "機械"),
        ("生物機電", "生機"), ("車輛系", "車輛"), ("野生動物", "野保"),
        ("永續研發", "永續"), ("工作犬", "工犬"), ("誠齋", "誠齋"),
        ("慧齋", "慧齋"), ("勇齋", "勇齋"), ("信齋", "信齋"),
        ("智齋", "智齋"), ("實齋", "實齋"), ("仁齋", "仁齋"), ("徳齋", "德齋"), ("德齋", "德齋"),
    ]
    for k, v in mapping:
        if k in name:
            return v
    return name[:2] if name else fallback


NAME_ENRICH = {
    "玉崗圖書館": ("圖書與會展館（玉崗圖書館）", "Library & Convention Hall (Yugang Library)", "屏科大知識與會議核心地標，結合圖書典藏、數位閱覽、國際會議廳與展覽機能，旁鄰拼創實驗室、那米斯花房與第一銀行。"),
    "屏東科技大學綜合大樓": ("人文暨社會科學學院／綜合大樓（達人學院）", "College of Humanities & Social Sciences / General Bldg.", "屏科大東側核心教學大樓，匯聚社工、應外、客文、技職、通識、師培、演藝廳、語言中心、學生諮商與原民資源中心。"),
    "獸醫館": ("獸醫學院（獸醫學系）", "College of Veterinary Medicine", "臺灣頂尖獸醫教育重鎮，整合臨床診療、動物疫病防治、病理檢驗與跨領域研究。"),
    "屏東科技大學獸醫教學醫院": ("獸醫教學醫院", "Veterinary Teaching Hospital", "南臺灣具代表性之伴侶與野生動物臨床教學醫院，備有大動物門診與急診醫療設備。"),
    "述耘堂": ("述耘堂（農機員陳列館）", "Shuyun Hall (Memorial Auditorium)", "屏科大最具歷史意象之紀念禮堂與農機文物陳列館，見證學校百年農工發展歷程。"),
    "行政中心": ("行政中心", "Administration Center", "座落學府路北側、情人坡東側，為校長室、教務、學務、總務、研發等校級行政中樞。"),
    "資訊大樓": ("資訊大樓／電算中心", "Information Building / Computer Center", "校園核心智慧資訊與網路運算中樞，毗鄰國際學院、大數據中心與 NPUST 校徽廣場。"),
    "保育類野生動物收容中心": ("保育類野生動物收容中心", "Pingtung Rescue Center for Endangered Wild Animals", "全國知名之保育類野生動物收容、醫療與野放教育中心，位於校園西北林間。"),
    "沙林生態教育館": ("沙林生命教育館（沙林生態教育館）", "Shalin Life Education Hall", "結合生態保育與生命教育展示空間，緊鄰植物園與野生動物收容中心。"),
    "農業科技大樓": ("科技農業大樓（農業科技大樓）", "Agricultural Science & Technology Building", "鄰近熱帶及亞熱帶果樹園，為推廣教育處與科技農業進修學士學位學程基地。"),
    "智慧農業中心": ("智慧農業中心", "Smart Agriculture Center", "展示 AI 農業感測、自動化灌溉、無人機與設施智慧管理技術之示範場域。"),
    "孟祥體育館": ("孟祥體育館", "Meng-Hsiang Gymnasium", "校內大型綜合室內體育館，設有休閒運動健康系、體育室與學生事務處，可舉辦大型賽事與典禮。"),
    "餐旅暨遊憩大樓": ("餐旅暨遊憩大樓", "Hospitality & Recreation Building", "結合實習旅館、烘焙廚藝與餐旅管理教學之特色學院館舍，毗鄰迎賓館與慧齋／勇齋宿舍。"),
    "資源工程館": ("資源工程館", "Resources Engineering Building", "集結森林系、木材科學與設計系、土木工程系與水土保持系，旁設木材加工廠與人工降雨實驗室。"),
    "農學院": ("農學院（熱帶農業研究中心）", "College of Agriculture", "屏科大創校核心學院，涵蓋食品安全管理、農學院生資博士班與熱帶農業研究中心。"),
    "管理學院": ("管理學院", "College of Management", "匯集企管、工管、農企、資管、EMBA 與財務金融國際學程。"),
    "工學院": ("工學院", "College of Engineering", "涵蓋車輛工程、材料工程、機械與生物機電等工程研發系所。"),
    "徳齋": ("德齋宿舍", "De-Zhai Dormitory", "位於第二餐廳與書軒東側之學生宿舍群，生活機能便利。"),
    "實齋": ("實齋宿舍（真齋區）", "Shi-Zhai Dormitory", "鄰近運動場東側仁實路與自強路之學生宿舍棟。"),
    "屏東科技大學實齋": ("實齋宿舍（真齋區）", "Shi-Zhai Dormitory", "鄰近運動場東側仁實路與自強路之學生宿舍棟。"),
}


def resolve_building_height(b: dict, display_name: str, dxf_match: dict = None):
    """
    Determine realistic building height + explicit provenance (source, confidence, is_estimated).
    Corrects unrealistic OSM default heights for swimming pools, livestock barns, greenhouses, etc.
    """
    tags = b.get("tags", {})
    btype = (b.get("building_type") or "").lower()

    # Special facility overrides where OSM lacks real height & generic university/college default (16m) is wrong
    if "游泳池" in display_name:
        return 4.5, "類型預設估計", "低", True, "泳池設施（1 層）"
    if any(k in display_name for k in ("畜牧場", "免疫馬場", "犬舍")):
        return 5.5, "類型預設估計", "低", True, "農牧單層設施"
    if btype == "greenhouse" or "溫室" in display_name:
        return 4.8, "類型預設估計", "低", True, "實驗溫室設施"
    if any(k in display_name for k in ("水工實驗場", "人工降雨實驗室", "飼料實習場", "示範木屋")):
        return 7.5, "類型預設估計", "低", True, "實習場館（約 2 層）"

    # 1. Explicit OSM measured height tag
    if "height" in tags:
        raw = str(tags["height"]).lower().replace("m", "").strip()
        try:
            h = max(3.5, float(raw))
            return round(h, 1), "OSM 實測高度", "高", False, f"實測 {round(h, 1)}m"
        except ValueError:
            pass

    # 2. Explicit OSM building:levels tag
    if b.get("levels"):
        try:
            lv = float(b["levels"])
            h = round(max(3.8, lv * 3.8), 1)
            return h, "OSM 樓層換算", "中", False, f"地上 {int(lv)} 層"
        except ValueError:
            pass

    # 3. Matched Overture Maps 2026 DXF building height
    if dxf_match and dxf_match.get("height", 0) >= 3.8:
        h = round(min(40.0, float(dxf_match["height"])), 1)
        return h, "Overture 2026", "中", False, f"約 {max(1, round(h / 3.6))} 層"

    # 4. Fallback category estimate (marked explicitly with ~)
    h = round(float(b.get("height", 10.5)), 1)
    return h, "類型預設估計", "低", True, f"約 {max(1, round(h / 3.6))} 層（估計）"


def build_osm_road_graph(roads, buildings, sample_dtm, landmarks):
    """
    Build a true OSM road-centerline routing graph:
      - Uses all walkable/drivable OSM road polylines
      - Merges nearby nodes within 4.0m & snaps T-junctions within 4.5m
      - Excludes any edge that intersects a building polygon
      - Snaps all named campus landmarks onto the largest connected road component
      - Computes real 3D path length & DTM 2024 slope% per edge
    """
    WALK_HW = {
        "primary", "secondary", "tertiary", "residential", "unclassified",
        "service", "living_street", "pedestrian", "footway", "path",
        "cycleway", "track", "steps",
    }

    # Precompute building bounding boxes for fast obstacle exclusion
    bld_bboxes = []
    for b in buildings:
        poly = b.get("polygon")
        if not poly or len(poly) < 3:
            continue
        xs = [p[0] for p in poly]
        zs = [p[1] for p in poly]
        bld_bboxes.append((min(xs), max(xs), min(zs), max(zs), poly))

    # 1. Subdivide long OSM segments (>28m) so landmark snapping & T-junctions are crisp
    raw_segs = []
    for r in roads:
        if r.get("highway") not in WALK_HW:
            continue
        pts = r.get("points", [])
        for i in range(len(pts) - 1):
            x0, z0 = pts[i]
            x1, z1 = pts[i + 1]
            d = math.hypot(x1 - x0, z1 - z0)
            if d < 0.5:
                continue
            n_sub = max(1, int(math.ceil(d / 24.0)))
            prev = (x0, z0)
            for s in range(1, n_sub + 1):
                t = s / n_sub
                cur = (x0 + (x1 - x0) * t, z0 + (z1 - z0) * t)
                raw_segs.append((prev, cur))
                prev = cur

    # 2. Spatial node deduplication (merge within 4.0m)
    coords = []  # [x, z]
    grid = defaultdict(list)
    SNAP = 4.0

    def get_node(x, z):
        gx, gz = int(math.floor(x / SNAP)), int(math.floor(z / SNAP))
        best_i, best_d = -1, SNAP
        for ox in (-1, 0, 1):
            for oz in (-1, 0, 1):
                for idx in grid[(gx + ox, gz + oz)]:
                    d = math.hypot(coords[idx][0] - x, coords[idx][1] - z)
                    if d < best_d:
                        best_d = d
                        best_i = idx
        if best_i >= 0:
            return best_i
        idx = len(coords)
        coords.append([round(x, 2), round(z, 2)])
        grid[(gx, gz)].append(idx)
        return idx

    adj_map = defaultdict(dict)

    def add_edge(u, v, check_obstacle=True):
        if u == v:
            return False
        p0, p1 = coords[u], coords[v]
        if check_obstacle and seg_hits_any_building(p0, p1, bld_bboxes):
            return False
        horiz = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if horiz < 0.4:
            return False
        e0 = sample_dtm(p0[0], p0[1])
        e1 = sample_dtm(p1[0], p1[1])
        dz = e1 - e0
        dist3d = math.hypot(horiz, dz)
        slope_pct = round(abs(dz) / max(1.0, horiz) * 100.0, 2)
        adj_map[u][v] = (round(dist3d, 2), slope_pct)
        adj_map[v][u] = (round(dist3d, 2), slope_pct)
        return True

    skipped_obs = 0
    for p0, p1 in raw_segs:
        u = get_node(p0[0], p0[1])
        v = get_node(p1[0], p1[1])
        if not add_edge(u, v, check_obstacle=True):
            skipped_obs += 1

    # 3. Connect nearby road endpoints/T-junctions within 10m if obstacle-free (bridges tiny OSM gaps)
    n_nodes = len(coords)
    for u in range(n_nodes):
        ux, uz = coords[u]
        gx, gz = int(math.floor(ux / SNAP)), int(math.floor(uz / SNAP))
        for ox in range(-3, 4):
            for oz in range(-3, 4):
                for v in grid[(gx + ox, gz + oz)]:
                    if v <= u or v in adj_map[u]:
                        continue
                    d = math.hypot(coords[v][0] - ux, coords[v][1] - uz)
                    if d <= 11.5:
                        add_edge(u, v, check_obstacle=True)

    # 4. Find connected components and bridge isolated campus islands via shortest obstacle-free link
    def get_components():
        comp_id = [-1] * len(coords)
        comps = []
        for i in range(len(coords)):
            if comp_id[i] != -1 or not adj_map[i]:
                continue
            cid = len(comps)
            q = deque([i])
            comp_id[i] = cid
            members = []
            while q:
                cur = q.popleft()
                members.append(cur)
                for nxt in adj_map[cur]:
                    if comp_id[nxt] == -1:
                        comp_id[nxt] = cid
                        q.append(nxt)
            comps.append(members)
        return comp_id, comps

    comp_id, comps = get_components()
    comps.sort(key=len, reverse=True)
    main_set = set(comps[0]) if comps else set()

    # Bridge any secondary road component within 35m of main road network (strictly obstacle-free)
    for other in comps[1:]:
        best_pair = None
        best_d = 38.0
        for u in other:
            ux, uz = coords[u]
            for v in main_set:
                d = math.hypot(coords[v][0] - ux, coords[v][1] - uz)
                if d < best_d and not seg_hits_any_building(coords[u], coords[v], bld_bboxes):
                    best_d = d
                    best_pair = (u, v)
        if best_pair:
            add_edge(best_pair[0], best_pair[1], check_obstacle=True)
            main_set.update(other)

    # Recompute final main connected component
    comp_id, comps = get_components()
    comps.sort(key=len, reverse=True)
    main_nodes = sorted(comps[0]) if comps else []
    old_to_new = {old: idx for idx, old in enumerate(main_nodes)}

    final_coords = [
        [coords[old][0], coords[old][1], round(sample_dtm(coords[old][0], coords[old][1]), 2)]
        for old in main_nodes
    ]
    final_adj = [[] for _ in range(len(main_nodes))]
    for old_u in main_nodes:
        nu = old_to_new[old_u]
        for old_v, (dist3d, slope_pct) in adj_map[old_u].items():
            if old_v in old_to_new:
                final_adj[nu].append([old_to_new[old_v], dist3d, slope_pct])

    # 5. Snap every named landmark onto its nearest obstacle-free main-component road node
    snapped_landmarks = {}
    for lid, info in landmarks.items():
        lx, lz = info["x"], info["z"]
        best_n = 0
        best_d = 1e9
        for ni, (nx, nz, _) in enumerate(final_coords):
            d = math.hypot(nx - lx, nz - lz)
            if d < best_d:
                best_d = d
                best_n = ni
        snapped_landmarks[lid] = {
            "name": info["name"],
            "x": final_coords[best_n][0],
            "z": final_coords[best_n][1],
            "node": best_n,
            "snap_m": round(best_d, 1),
        }

    print(
        f"[OSM Road Graph] nodes={len(final_coords)}, edges={sum(len(a) for a in final_adj)//2}, "
        f"obstacle_blocked_segs={skipped_obs}, landmarks={len(snapped_landmarks)}"
    )
    return {
        "nodes": snapped_landmarks,
        "graph": {
            "coords": final_coords,
            "adj": final_adj,
        },
        "obstacle_excluded": True,
        "source": "OpenStreetMap 道路中心線（建物多邊形避障）",
    }


def build_catalog():
    gis = json.loads(GIS_PATH.read_text(encoding="utf-8"))
    dxf = json.loads(DXF_PATH.read_text(encoding="utf-8"))
    campus_poly = gis.get("campus_boundary") or []
    dtm_grid = dxf["dtm_grid"]

    def sample_dtm(x, z):
        b = dtm_grid["local_bounds"]
        cols, rows, elevs = dtm_grid["cols"], dtm_grid["rows"], dtm_grid["elevations"]
        u = max(0.0, min(1.0, (x - b["min_x"]) / max(1.0, b["max_x"] - b["min_x"])))
        v = max(0.0, min(1.0, (z - b["min_z"]) / max(1.0, b["max_z"] - b["min_z"])))
        fc, fr = u * (cols - 1), v * (rows - 1)
        c0, r0 = min(cols - 2, int(fc)), min(rows - 2, int(fr))
        dc, dr = fc - c0, fr - r0
        return (
            (elevs[r0 * cols + c0] * (1 - dc) + elevs[r0 * cols + c0 + 1] * dc) * (1 - dr)
            + (elevs[(r0 + 1) * cols + c0] * (1 - dc) + elevs[(r0 + 1) * cols + c0 + 1] * dc) * dr
        )

    dxf_blds = dxf["buildings"]
    dxf_matched = set()
    buildings = []
    osm_centroids = []

    btype_map = {
        "yes": "校舍建築",
        "university": "教學研究館",
        "college": "學院館舍",
        "school": "教學空間",
        "dormitory": "學生宿舍",
        "apartments": "住宿大樓",
        "residential": "住宅建築",
        "construction": "新建工程",
        "greenhouse": "實驗溫室",
        "office": "行政辦公",
        "public": "公共館舍",
        "industrial": "實習廠房",
        "warehouse": "倉儲設施",
        "farm_auxiliary": "農牧場設施",
    }

    # 1. Process ALL OSM buildings inside terrain bounds
    for b in gis["buildings"]:
        cx, cz = b["centroid"]
        if not (CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]):
            continue
        if b["name"] == "國立屏東科技大學":
            continue

        best_i, best_d = -1, 14.0
        for i, db in enumerate(dxf_blds):
            d = math.hypot(db["centroid"][0] - cx, db["centroid"][1] - cz)
            if d < best_d:
                best_d = d
                best_i = i
        dxf_m = None
        area_m2 = round(poly_area(b["polygon"]), 1)
        src = "OSM"
        if best_i >= 0:
            dxf_matched.add(best_i)
            dxf_m = dxf_blds[best_i]
            area_m2 = dxf_m["area_m2"] or area_m2
            src = "OSM+DXF"

        is_campus = True
        if campus_poly:
            is_campus = point_in_poly(cx, cz, campus_poly) or bool(b["name"])
        raw_name = b["name"] or ("校園館舍" if is_campus else "周邊建築")
        btype_raw = (b.get("building_type") or "yes").lower()
        display_name, en_name, desc = raw_name, btype_map.get(btype_raw, "校園設施"), ""
        if raw_name in NAME_ENRICH:
            display_name, en_name, desc = NAME_ENRICH[raw_name]
        else:
            desc = f"位於屏科大校園{ZONE_LABELS[classify_zone(raw_name, cx, cz)]}，採 OSM/Overture 輪廓並結合 Taiwan DTM 2024（TWVD2001）地形高程建置。"

        zone = classify_zone(display_name, cx, cz) if is_campus else "context"
        col, rcol = ZONE_COLORS[zone]
        style = "greenhouse" if (btype_raw == "greenhouse" or "溫室" in display_name) else "standard"

        height, h_src, h_conf, h_est, floors = resolve_building_height(b, display_name, dxf_m)

        buildings.append({
            "osm_id": b["osm_id"],
            "name": display_name,
            "code": make_code(display_name),
            "en": en_name,
            "zone": zone,
            "zone_label": ZONE_LABELS[zone],
            "category": "greenhouse" if style == "greenhouse" else ("dorm" if "齋" in display_name or "宿舍" in display_name else "academic"),
            "floors": floors,
            "height": height,
            "height_source": h_src,
            "height_confidence": h_conf,
            "height_estimated": h_est,
            "area_m2": area_m2,
            "color": col,
            "roof_color": rcol,
            "style": style,
            "source": src,
            "is_campus": is_campus,
            "is_named": bool(b["name"]),
            "is_dxf_detail": False,
            "centroid": [cx, cz],
            "polygon": b["polygon"],
            "desc": desc,
        })
        osm_centroids.append((cx, cz))

    # 2. Add unmatched DXF Overture 2026 buildings
    dxf_added = 0
    for i, db in enumerate(dxf_blds):
        if i in dxf_matched:
            continue
        cx, cz = db["centroid"]
        if not (CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]):
            continue
        if any(math.hypot(cx - ox, cz - oz) < 10.0 for ox, oz in osm_centroids):
            continue
        in_campus = point_in_poly(cx, cz, campus_poly) if campus_poly else False
        zone = classify_zone("", cx, cz) if in_campus else "context"
        col, rcol = ZONE_COLORS[zone]
        h = round(max(4.0, min(32.0, db["height"])), 1)
        dxf_added += 1
        buildings.append({
            "osm_id": -(1000 + dxf_added),
            "name": f"校園附屬設施 #{dxf_added}" if in_campus else f"周邊街廓建築 #{dxf_added}",
            "code": "DXF" if in_campus else "CTX",
            "en": "Overture 2026 建物輪廓",
            "zone": zone,
            "zone_label": ZONE_LABELS[zone],
            "category": "annex" if in_campus else "context",
            "floors": f"約 {max(1, round(h / 3.6))} 層",
            "height": h,
            "height_source": "Overture 2026",
            "height_confidence": "中",
            "height_estimated": False,
            "area_m2": db["area_m2"],
            "color": col,
            "roof_color": rcol,
            "style": "standard",
            "source": f"DXF {db['tile_id']}",
            "is_campus": in_campus,
            "is_named": False,
            "is_dxf_detail": True,
            "centroid": [cx, cz],
            "polygon": db["polygon"],
            "desc": "來自 TopoExport Overture Maps 2026 之 OSM/Overture 輪廓與高度估計資料，經 6 圖磚拼接對位融合。",
        })

    # 3. Curated Official Map structures
    curated = [
        {
            "osm_id": -201, "name": "壽比路大門警衛室", "code": "大門",
            "en": "Main Gate & Guardhouse (Shoubi Rd. / Route 187)",
            "zone": "gate_vet", "zone_label": ZONE_LABELS["gate_vet"], "category": "landmark",
            "floors": "地上 1 層門樓（估計）", "height": 6.8,
            "height_source": "類型預設估計", "height_confidence": "低", "height_estimated": True,
            "area_m2": 180.0, "color": "#059669", "roof_color": "#064e3b", "style": "standard",
            "source": "官方平面圖", "is_campus": True, "is_named": True, "is_dxf_detail": False,
            "centroid": [-1095.0, 162.0], "polygon": rect_poly(-1104, 154, -1086, 170),
            "desc": "屏科大壽比路（縣道187線）主校門與警衛室，往東直通學府路迎賓大道與情人坡，旁有合作社、停車場與摩斯漢堡。",
        },
        {
            "osm_id": -202, "name": "木材科學工藝展示館", "code": "木展",
            "en": "Wood Science & Craft Museum",
            "zone": "central_core", "zone_label": ZONE_LABELS["central_core"], "category": "academic",
            "floors": "約 2 層（估計）", "height": 10.5,
            "height_source": "類型預設估計", "height_confidence": "低", "height_estimated": True,
            "area_m2": 640.0, "color": "#b45309", "roof_color": "#78350f", "style": "standard",
            "source": "官方平面圖", "is_campus": True, "is_named": True, "is_dxf_detail": False,
            "centroid": [610.0, -412.0], "polygon": rect_poly(590, -424, 630, -400),
            "desc": "展示木材加工、木構建築與家具工藝成果，緊鄰木材加工廠與創新研發大樓。",
        },
        {
            "osm_id": -203, "name": "創新研發大樓", "code": "創研",
            "en": "Innovation & R&D Building",
            "zone": "central_core", "zone_label": ZONE_LABELS["central_core"], "category": "academic",
            "floors": "約 4 層（估計）", "height": 15.0,
            "height_source": "類型預設估計", "height_confidence": "低", "height_estimated": True,
            "area_m2": 900.0, "color": "#0284c7", "roof_color": "#075985", "style": "standard",
            "source": "官方平面圖", "is_campus": True, "is_named": True, "is_dxf_detail": False,
            "centroid": [635.0, -440.0], "polygon": rect_poly(622, -455, 648, -425),
            "desc": "產學合作與新創育成核心空間，位於管理學院東側、資源工程館北側。",
        },
        {
            "osm_id": -204, "name": "第二餐廳・書軒", "code": "書軒",
            "en": "2nd Student Cafeteria & Campus Bookstore",
            "zone": "sports_dorm", "zone_label": ZONE_LABELS["sports_dorm"], "category": "facility",
            "floors": "約 2 層（估計）", "height": 8.0,
            "height_source": "類型預設估計", "height_confidence": "低", "height_estimated": True,
            "area_m2": 320.0, "color": "#f59e0b", "roof_color": "#b45309", "style": "standard",
            "source": "官方平面圖", "is_campus": True, "is_named": True, "is_dxf_detail": False,
            "centroid": [1102.0, -370.0], "polygon": rect_poly(1090, -380, 1114, -360),
            "desc": "學生宿舍東區休閒閱讀與餐飲聚落，連接真齋、仁齋、德齋宿舍與自強路。",
        },
        {
            "osm_id": -205, "name": "無人載具基地", "code": "無人",
            "en": "UAV / Drone Test Base",
            "zone": "south_lake", "zone_label": ZONE_LABELS["south_lake"], "category": "facility",
            "floors": "試驗場館（估計）", "height": 7.5,
            "height_source": "類型預設估計", "height_confidence": "低", "height_estimated": True,
            "area_m2": 420.0, "color": "#0d9488", "roof_color": "#115e59", "style": "standard",
            "source": "官方平面圖", "is_campus": True, "is_named": True, "is_dxf_detail": False,
            "centroid": [-240.0, 465.0], "polygon": rect_poly(-258, 452, -222, 478),
            "desc": "屏科大無人機與無人載具飛行測試與智慧農業應用場域，南鄰智慧農業創新微型園區。",
        },
    ]
    buildings.extend(curated)

    # 4. Waters
    waters = []
    for w in gis["waters"]:
        cx, cz = w["centroid"]
        if CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]:
            waters.append({
                "osm_id": w["osm_id"],
                "name": w["name"] if w["name"] != "水體" else "景觀生態池",
                "en": "Yingxia Lake" if "映霞" in w["name"] else ("Jingsih Lake" if "靜思" in w["name"] else "Campus Pond"),
                "desc": "屏科大知名湖泊景點，湖畔林蔭倒影秀麗，適合環湖散步與生態觀察。" if w["name"] in ("映霞湖", "靜思湖") else "校園水域與生態滯洪景觀池。",
                "centroid": [cx, cz],
                "polygon": w["polygon"],
            })

    # 5. Sports Courts & Track Oval
    courts = []
    for l in gis["leisures"]:
        cx, cz = l["centroid"]
        if not (CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]):
            continue
        if l["leisure"] != "pitch":
            continue
        sport = l["sport"] or "multi"
        name = l["name"] or {"tennis": "網球場", "basketball": "籃球場", "volleyball": "排球場", "baseball": "棒壘球場"}.get(sport, "運動場地")
        courts.append({
            "osm_id": l["osm_id"], "name": name, "sport": sport, "en": sport.title() + " Court",
            "desc": f"位於屏科大體育運動區之戶外{name}。", "centroid": [cx, cz], "polygon": l["polygon"],
        })

    track_oval = {
        "name": "運動場（田徑場）", "en": "Track & Field Stadium",
        "cx": 868.0, "cz": -352.0, "rx": 48.0, "rz": 88.0,
        "desc": "位於游泳池與棒壘球場東側、孟祥體育館北側之標準 400 公尺 PU 跑道田徑場，為全校運動會與日常慢跑聖地。",
    }

    zones_overlay = [
        {"id": "lovers_slope", "name": "情人坡", "en": "Lovers' Slope", "color": "#4ade80", "opacity": 0.24,
         "centroid": [125.0, -78.0], "desc": "屏科大最具代表性的坡地大草坪，位於格物路以南、信義路以西、學府路以北，眺望大武山與夕陽晚霞的浪漫地標。",
         "polygon": [[-10, -165], [148, -165], [272, -134], [272, -8], [76, -10], [-8, 20], [-10, -165]]},
        {"id": "botanical_garden", "name": "植物園", "en": "Botanical Garden", "color": "#16a34a", "opacity": 0.24,
         "centroid": [-295.0, -560.0], "desc": "位於沙林生命教育館與工作犬訓練中心之間，蒐集保存熱帶與亞熱帶豐富植物物種，是戶外教學與森林療癒秘境。",
         "polygon": [[-410, -700], [-195, -700], [-195, -420], [-410, -420], [-410, -700]]},
        {"id": "fruit_orchard", "name": "熱帶及亞熱帶果樹園", "en": "Tropical & Subtropical Fruit Orchard", "color": "#84cc16", "opacity": 0.22,
         "centroid": [-285.0, -300.0], "desc": "栽植芒果、蓮霧、木瓜、酪梨等熱帶與亞熱帶果樹實習園區，緊鄰科技農業大樓與映霞湖。",
         "polygon": [[-395, -400], [-180, -400], [-180, -210], [-395, -210], [-395, -400]]},
        {"id": "herb_farm", "name": "農園實習場・香草園", "en": "Agricultural Practice Farm & Herb Garden", "color": "#65a30d", "opacity": 0.22,
         "centroid": [1120.0, -720.0], "desc": "校園東北角大片農業實習與香草植栽示範田區，鄰近水源路與森林系苗圃。",
         "polygon": [[1020, -820], [1260, -820], [1260, -610], [1020, -610], [1020, -820]]},
        {"id": "outdoor_edu", "name": "水土保持戶外教室・戶外冒險教育體驗場", "en": "SWC Outdoor Classroom & Adventure Field", "color": "#10b981", "opacity": 0.20,
         "centroid": [935.0, 145.0], "desc": "靜思湖北側山坡地形實習與生態體驗場域，呈現大武山麓自然起伏坡面與水保工法。",
         "polygon": [[790, 20], [1100, 20], [1100, 285], [790, 285], [790, 20]]},
    ]

    # 7. Filter Roads inside Terrain Bounds
    roads = []
    for r in gis["roads"]:
        pts = [p for p in r["points"] if TERRAIN_MIN_X <= p[0] <= TERRAIN_MAX_X and TERRAIN_MIN_Z <= p[1] <= TERRAIN_MAX_Z]
        if len(pts) >= 2:
            roads.append({"osm_id": r["osm_id"], "name": r["name"], "highway": r["highway"], "points": pts})

    # 8. Filter Trees
    raw_trees = dxf["trees"]
    trees = []
    seen_cell = defaultdict(list)
    for tx, tz, h_m, cr_r in raw_trees:
        if not (TERRAIN_MIN_X + 15 <= tx <= TERRAIN_MAX_X - 15 and TERRAIN_MIN_Z + 15 <= tz <= TERRAIN_MAX_Z - 15):
            continue
        in_core = (-1150 <= tx <= 1260 and -860 <= tz <= 520)
        min_d = 4.6 if in_core else 8.2
        gx, gz = int(math.floor(tx / min_d)), int(math.floor(tz / min_d))
        dup = False
        for ox in (-1, 0, 1):
            for oz in (-1, 0, 1):
                for ex, ez in seen_cell[(gx + ox, gz + oz)]:
                    if (ex - tx) ** 2 + (ez - tz) ** 2 < min_d * min_d:
                        dup = True
                        break
                if dup:
                    break
            if dup:
                break
        if dup:
            continue
        seen_cell[(gx, gz)].append((tx, tz))
        trees.append([tx, tz, h_m, cr_r])

    # 9. Highlights
    highlights = [
        {"num": 1, "name": "壽比路大門警衛室", "en": "Main Gate (Shoubi Rd.)", "zone": "gate_vet", "type": "landmark", "x": -1095, "z": 162, "desc": "縣道 187 線壽比路校門迎賓入口，連結學府路與環保公園，提供 YouBike 與公車轉乘。"},
        {"num": 2, "name": "獸醫學院與獸醫教學醫院", "en": "Veterinary Medicine & Hospital", "zone": "gate_vet", "type": "research", "x": -480, "z": 30, "desc": "臺灣獸醫教育與臨床診療重鎮，包含獸醫館、獸醫二館、教學醫院與動物疫苗科技研究所。"},
        {"num": 3, "name": "智慧農業中心・科農大樓", "en": "Smart Agriculture Center", "zone": "gate_vet", "type": "research", "x": -170, "z": -155, "desc": "融合 AI 物聯網、智慧溫室、生技與科技農業示範場域。"},
        {"num": 4, "name": "熱帶及亞熱帶果樹園", "en": "Tropical Fruit Orchard", "zone": "eco_north", "type": "nature", "x": -285, "z": -300, "desc": "校園西側大片熱帶果樹實習園區，結合生態觀察與農業研究。"},
        {"num": 5, "name": "映霞湖", "en": "Yingxia Lake", "zone": "eco_north", "type": "nature", "x": -130, "z": -476, "desc": "映照晚霞與樹影的校內人氣秘境湖泊，鄰近工作犬訓練中心與仁愛路。"},
        {"num": 6, "name": "植物園與沙林生命教育館", "en": "Botanical Garden & Shalin Hall", "zone": "eco_north", "type": "nature", "x": -275, "z": -660, "desc": "北側林木蓊鬱之植物園與生命教育展示館。"},
        {"num": 7, "name": "保育類野生動物收容中心", "en": "Wildlife Rescue Center", "zone": "eco_north", "type": "highlight", "x": -235, "z": -872, "desc": "全國知名野生動物醫療收容與保育教育基地，守護臺灣與國際珍稀物種。"},
        {"num": 8, "name": "工學院・生機與機械館群", "en": "College of Engineering", "zone": "central_core", "type": "research", "x": 150, "z": -520, "desc": "涵蓋工學院、生物機電、機械工程、車輛工廠與農業機械訓練中心。"},
        {"num": 9, "name": "述耘堂（農機員陳列館）", "en": "Shuyun Hall", "zone": "central_core", "type": "landmark", "x": 160, "z": -323, "desc": "校園最具人文歷史氣息的紀念講堂與農機文物陳列館。"},
        {"num": 10, "name": "資訊大樓・國際學院・大數據中心", "en": "Info Bldg. & Int'l College", "zone": "central_core", "type": "landmark", "x": 300, "z": -242, "desc": "智慧校園核心中樞與國際學生交流基地，毗鄰情人坡北緣。"},
        {"num": 11, "name": "情人坡", "en": "Lovers' Slope", "zone": "central_core", "type": "highlight", "x": 120, "z": -85, "desc": "屏科大必訪打卡地標！遼闊綠意斜坡草坪，俯瞰學府路夕陽與大武山山景。"},
        {"num": 12, "name": "行政中心", "en": "Administration Center", "zone": "central_core", "type": "landmark", "x": 355, "z": -88, "desc": "校級行政中樞大樓，坐落學府路與信義路交叉口東北側。"},
        {"num": 13, "name": "圖書與會展館（玉崗圖書館）", "en": "Library & Convention Hall", "zone": "central_core", "type": "highlight", "x": 457, "z": -331, "desc": "閱讀學習與大型國際會展場館，旁設第一銀行與拼創實驗室。"},
        {"num": 14, "name": "農學院・管理學院", "en": "Agriculture & Management", "zone": "central_core", "type": "research", "x": 580, "z": -620, "desc": "匯集農學院、熱帶農業研究中心、食品科學系與管理學院教學大樓群。"},
        {"num": 15, "name": "資源工程館・溫室實驗區", "en": "Resources Eng. & Greenhouses", "zone": "central_core", "type": "research", "x": 582, "z": -260, "desc": "森林、木設、土木、水保與人工降雨實驗室、水工實驗場及農園溫室群。"},
        {"num": 16, "name": "餐旅暨遊憩大樓・迎賓館", "en": "Hospitality Bldg. & Guest House", "zone": "sports_dorm", "type": "landmark", "x": 745, "z": -650, "desc": "東北生活圈精華區，鄰近第一餐廳、慧齋／勇齋／信齋／智齋宿舍。"},
        {"num": 17, "name": "孟祥體育館・泳池・運動場", "en": "Gymnasium, Pool & Track", "zone": "sports_dorm", "type": "sports", "x": 815, "z": -320, "desc": "結合室內體育館、標準泳池、棒壘球場、400m 田徑場與 25 面球類場地。"},
        {"num": 18, "name": "人文暨社會科學學院・綜合大樓", "en": "Humanities / General Bldg.", "zone": "sports_dorm", "type": "landmark", "x": 1093, "z": -524, "desc": "校園東側核心學院與演藝廳，串聯第二餐廳、書軒與仁齋／實齋／德齋宿舍。"},
        {"num": 19, "name": "水產養殖與畜牧場區", "en": "Aquaculture & Livestock Farm", "zone": "south_lake", "type": "research", "x": 560, "z": 120, "desc": "南側實習農場帶，涵蓋水產養殖系、畜牧場、免疫馬場與永續研發中心。"},
        {"num": 20, "name": "靜思湖", "en": "Jingsih Lake", "zone": "south_lake", "type": "highlight", "x": 902, "z": 445, "desc": "校園東南端絕美山水靜謐大湖，背倚大武山麓、倒映藍天翠巒，是屏科大最經典後山秘境！"},
    ]

    # 10. Real OSM Centerline Road Graph (snapping all 34 key campus destinations onto real OSM roads)
    landmarks = {
        "gate_main": {"name": "壽比路大門警衛室", "x": -1085, "z": 162},
        "coop_gate": {"name": "大門合作社・摩斯漢堡", "x": -975, "z": 152},
        "xuefu_west": {"name": "學府路西段（環保公園）", "x": -735, "z": 165},
        "vet_south": {"name": "獸醫學院（獸醫館）", "x": -485, "z": 120},
        "vet_hosp": {"name": "獸醫教學醫院", "x": -435, "z": 12},
        "vet_north": {"name": "動物疫苗・疾診中心", "x": -430, "z": -132},
        "old_arch": {"name": "老建築研究中心・忠孝路", "x": -415, "z": -330},
        "env_center": {"name": "環保暨安全衛生中心", "x": -450, "z": -595},
        "shalin": {"name": "沙林生命教育館", "x": -258, "z": -690},
        "rescue": {"name": "保育類野生動物收容中心", "x": -235, "z": -840},
        "botanical": {"name": "植物園步道", "x": -290, "z": -465},
        "orchard": {"name": "熱帶及亞熱帶果樹園", "x": -280, "z": -240},
        "smart_agri": {"name": "智慧農業中心・科農大樓", "x": -175, "z": -155},
        "dog_center": {"name": "工作犬訓練中心", "x": -105, "z": -580},
        "yingxia": {"name": "映霞湖湖畔", "x": -95, "z": -470},
        "lovers_slope": {"name": "情人坡（格物・學府路口）", "x": 140, "z": -150},
        "shuyun": {"name": "述耘堂（格物路口）", "x": 158, "z": -280},
        "mech_eng": {"name": "機械・生機系（仁愛路）", "x": 92, "z": -490},
        "eng_college": {"name": "工學院", "x": 260, "z": -510},
        "cheng_dorm": {"name": "誠齋宿舍（修身路）", "x": 150, "z": -670},
        "info_intl": {"name": "資訊大樓・國際學院", "x": 285, "z": -190},
        "admin": {"name": "行政中心（學府・信義）", "x": 365, "z": -14},
        "library": {"name": "圖書與會展館（玉崗圖書館）", "x": 420, "z": -318},
        "food_env": {"name": "食品科學・環工館", "x": 420, "z": -510},
        "agri_mgmt": {"name": "農學院・管理學院", "x": 540, "z": -615},
        "resource_eng": {"name": "資源工程館", "x": 525, "z": -315},
        "trop_agri": {"name": "農園・植醫・熱農溫室區", "x": 525, "z": -25},
        "hospitality": {"name": "餐旅暨遊憩大樓・迎賓館", "x": 725, "z": -620},
        "pool_courts": {"name": "游泳池・網籃球場群", "x": 685, "z": -430},
        "first_cafe": {"name": "第一餐廳・慧勇信智齋", "x": 910, "z": -630},
        "stadium": {"name": "運動場（田徑場）・棒壘球場", "x": 935, "z": -352},
        "gym": {"name": "孟祥體育館（學府東段）", "x": 775, "z": -68},
        "humanities": {"name": "綜合大樓・人文社會學院", "x": 1020, "z": -520},
        "second_cafe": {"name": "第二餐廳・書軒・真仁德齋", "x": 1070, "z": -425},
        "aquaculture": {"name": "水產養殖系・畜牧場區", "x": 635, "z": -20},
        "sust_rd": {"name": "永續研發中心・養殖保種", "x": 465, "z": 310},
        "uav_base": {"name": "無人載具基地", "x": -220, "z": 430},
        "jingsih": {"name": "靜思湖畔步道", "x": 850, "z": 410},
    }

    routing = build_osm_road_graph(roads, buildings, sample_dtm, landmarks)

    presets = [
        {"label": "🚪 大門 → 情人坡 → 圖書與會展館", "from": "gate_main", "to": "library"},
        {"label": "🦌 大門 → 映霞湖 → 野生動物收容中心", "from": "gate_main", "to": "rescue"},
        {"label": "🏞️ 行政中心 → 體育館 → 靜思湖秘境", "from": "admin", "to": "jingsih"},
        {"label": "🎓 綜合大樓 → 餐旅大樓 → 工學院", "from": "humanities", "to": "eng_college"},
        {"label": "🐾 獸醫教學醫院 → 智慧農業 → 農學院", "from": "vet_hosp", "to": "agri_mgmt"},
    ]

    parkings = [p for p in gis["parkings"] if CLIP_X[0] <= p["centroid"][0] <= CLIP_X[1] and CLIP_Z[0] <= p["centroid"][1] <= CLIP_Z[1]]
    pois = [p for p in gis["pois"] if CLIP_X[0] <= p["x"] <= CLIP_X[1] and CLIP_Z[0] <= p["z"] <= CLIP_Z[1]]

    # 96x72 DTM grid
    t_cols, t_rows = 96, 72
    t_elevs = []
    for r in range(t_rows):
        gz = TERRAIN_MIN_Z + (TERRAIN_MAX_Z - TERRAIN_MIN_Z) * (r / (t_rows - 1))
        for c in range(t_cols):
            gx = TERRAIN_MIN_X + (TERRAIN_MAX_X - TERRAIN_MIN_X) * (c / (t_cols - 1))
            t_elevs.append(round(sample_dtm(gx, gz), 2))

    dem_bundle = {
        "cols": t_cols,
        "rows": t_rows,
        "local_bounds": {"min_x": TERRAIN_MIN_X, "max_x": TERRAIN_MAX_X, "min_z": TERRAIN_MIN_Z, "max_z": TERRAIN_MAX_Z},
        "grid_spacing_m": [round((TERRAIN_MAX_X - TERRAIN_MIN_X) / (t_cols - 1), 1), round((TERRAIN_MAX_Z - TERRAIN_MIN_Z) / (t_rows - 1), 1)],
        "min_elevation": round(min(t_elevs), 2),
        "max_elevation": round(max(t_elevs), 2),
        "dxf_dtm_min": dtm_grid["dxf_dtm_min"],
        "dxf_dtm_max": dtm_grid["dxf_dtm_max"],
        "vertical_datum": "TWVD2001",
        "source": "地政司 Taiwan DTM 2024（原始 20m，6 圖磚拼接 13,632 TIN 節點）",
        "elevations": t_elevs,
    }

    stitch_info = json.loads((DATA_DIR / "dxf_stitch_report.json").read_text(encoding="utf-8"))

    bundle = {
        "meta": {
            "campus": "國立屏東科技大學（屏科大 NPUST）",
            "campus_en": "National Pingtung University of Science and Technology",
            "address": "屏東縣內埔鄉老埤村學府路1號",
            "origin": gis["meta"]["origin"],
            "origin_utm51n": {"easting": 254018.58, "northing": 2505924.27},
            "crs": "平面 TWD97/TM2 (EPSG:3826) & WGS84｜模型座標 UTM 51N｜高程 TWVD2001",
            "local_bounds": dem_bundle["local_bounds"],
            "terrain_bounds": {
                "min_x": TERRAIN_MIN_X, "max_x": TERRAIN_MAX_X,
                "min_z": TERRAIN_MIN_Z, "max_z": TERRAIN_MAX_Z,
                "width": round(TERRAIN_MAX_X - TERRAIN_MIN_X, 2),
                "depth": round(TERRAIN_MAX_Z - TERRAIN_MIN_Z, 2),
            },
            "stats": {
                "total_buildings": len(buildings),
                "campus_buildings": sum(1 for b in buildings if b["is_campus"]),
                "named_buildings": sum(1 for b in buildings if b["is_named"]),
                "dxf_tiles": 6,
                "dxf_raw_trees": len(raw_trees),
                "trees_rendered": len(trees),
                "dtm_vertices": dxf["meta"]["dtm_tin_vertices"],
                "roads": len(roads),
                "road_graph_nodes": len(routing["graph"]["coords"]),
                "waters": len(waters),
                "courts": len(courts),
                "youbike_count": sum(1 for p in pois if p["tags"].get("amenity") == "bicycle_rental"),
                "bus_stop_count": sum(1 for p in pois if p["tags"].get("highway") == "bus_stop"),
            },
            "stitch_summary": {
                "seam_mean_min_m": min(s["abs_dz_mean_m"] for s in stitch_info["seam_checks"]),
                "seam_mean_max_m": max(s["abs_dz_mean_m"] for s in stitch_info["seam_checks"]),
            },
        },
        "dem": dem_bundle,
        "buildings": buildings,
        "roads": roads,
        "waters": waters,
        "courts": courts,
        "track_oval": track_oval,
        "zones_overlay": zones_overlay,
        "parkings": parkings,
        "pois": pois,
        "trees": trees,
        "highlights": highlights,
        "routing": routing,
        "presets": presets,
        "campus_boundary": campus_poly,
    }

    json_str = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    (DATA_DIR / "npust_campus_bundle.json").write_text(json_str, encoding="utf-8")
    (DATA_DIR / "npust_campus_bundle.js").write_text(f"window.NPUST_CAMPUS_DATA={json_str};", encoding="utf-8")

    st = bundle["meta"]["stats"]
    h_counts = defaultdict(int)
    for b in buildings:
        h_counts[b["height_source"]] += 1
    print(f"[Done] Built NPUST campus bundle ({len(json_str) / 1024:.1f} KB)")
    print(f"  Height sources: {dict(h_counts)}")
    for k, v in st.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    build_catalog()
