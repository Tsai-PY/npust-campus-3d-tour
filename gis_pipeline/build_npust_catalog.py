"""
NPUST (屏科大) — GIS Data Fusion & Campus Catalog Builder
Fuses:
  1. Real OpenStreetMap (OSM) campus buildings (97 named!), roads (384), waters (映霞湖, 靜思湖, etc.),
     sports courts (16+ pitches + baseball field), parkings, YouBike 2.0 (18), Bus stops (14).
  2. 6 stitched TopoExport DXF tiles (Taiwan DTM 2024 128x96 grid, Overture 2026 building footprints/heights,
     Meta/WRI 2026 canopy trees).
  3. Official NPUST Campus Map (npust_campus_map.jpg) metadata & iconic zones (情人坡, 壽比路大門警衛室,
     運動場田徑場, 植物園, 熱帶及亞熱帶果樹園, 香草園, 農園實習場, 無人載具基地, 高爾夫練習場, etc.).

Outputs:
  - data/npust_campus_bundle.json
  - data/npust_campus_bundle.js (window.NPUST_CAMPUS_DATA for zero-CORS loading)
"""

import json
import math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
GIS_PATH = DATA_DIR / "npust_gis_data.json"
DXF_PATH = DATA_DIR / "dxf_highres.json"

# Must match fetch_satellite_ortho.py & js/scene_builder.js terrain mesh exactly
TERRAIN_MIN_X = -1400.0
TERRAIN_MAX_X = 1400.0
TERRAIN_MIN_Z = -1000.0
TERRAIN_MAX_Z = 800.0

CLIP_X = (TERRAIN_MIN_X + 20.0, TERRAIN_MAX_X - 20.0)
CLIP_Z = (TERRAIN_MIN_Z + 20.0, TERRAIN_MAX_Z - 20.0)


def rect_poly(x0: float, z0: float, x1: float, z1: float):
    return [[round(x0, 2), round(z0, 2)], [round(x1, 2), round(z0, 2)], [round(x1, 2), round(z1, 2)], [round(x0, 2), round(z1, 2)], [round(x0, 2), round(z0, 2)]]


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


# Rich descriptions & display upgrades for official map fidelity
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


def build_catalog():
    gis = json.loads(GIS_PATH.read_text(encoding="utf-8"))
    dxf = json.loads(DXF_PATH.read_text(encoding="utf-8"))
    campus_poly = gis.get("campus_boundary") or []
    dtm_grid = dxf["dtm_grid"]

    # Helper to sample DTM grid elevation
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

    # Spatial index for DXF Overture 2026 buildings
    dxf_blds = dxf["buildings"]
    dxf_matched = set()

    buildings = []
    osm_centroids = []

    # 1. Process ALL OSM buildings inside terrain bounds
    for b in gis["buildings"]:
        cx, cz = b["centroid"]
        if not (CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]):
            continue
        if b["name"] == "國立屏東科技大學":
            continue  # Skip erroneous tiny polygon tagged as whole uni name unless gate

        # Try matching height & area from DXF Overture 2026
        best_i, best_d = -1, 14.0
        for i, db in enumerate(dxf_blds):
            d = math.hypot(db["centroid"][0] - cx, db["centroid"][1] - cz)
            if d < best_d:
                best_d = d
                best_i = i
        height = b["height"]
        area_m2 = round(poly_area(b["polygon"]), 1)
        src = "OSM"
        if best_i >= 0:
            dxf_matched.add(best_i)
            db = dxf_blds[best_i]
            if not b.get("levels") and "height" not in b.get("tags", {}):
                height = max(height * 0.6, db["height"]) if db["height"] > 4.0 else height
            area_m2 = db["area_m2"] or area_m2
            src = "OSM+DXF"

        is_campus = True
        if campus_poly:
            is_campus = point_in_poly(cx, cz, campus_poly) or bool(b["name"])
        raw_name = b["name"] or ""
        if not raw_name:
            if not is_campus:
                raw_name = "周邊建築"
            else:
                raw_name = "校園館舍"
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
        btype_raw = b.get("building_type", "yes").lower()
        display_name, en_name, desc = raw_name, btype_map.get(btype_raw, "校園設施"), ""
        if raw_name in NAME_ENRICH:
            display_name, en_name, desc = NAME_ENRICH[raw_name]
        else:
            desc = f"位於屏科大校園{ZONE_LABELS[classify_zone(raw_name, cx, cz)]}，採 OSM 實測輪廓並結合 Overture 2026 建物高度與 Taiwan DTM 2024 高程建模。"

        zone = classify_zone(display_name, cx, cz) if is_campus else "context"
        col, rcol = ZONE_COLORS[zone]
        btype = b.get("building_type", "")
        style = "greenhouse" if (btype == "greenhouse" or "溫室" in display_name) else "standard"
        if style == "greenhouse":
            height = min(height, 6.2)

        lv = b.get("levels")
        floors = f"地上 {lv} 層" if lv else f"約 {max(1, round(height / 3.6))} 層"
        if style == "greenhouse":
            floors = "溫室設施"

        buildings.append({
            "osm_id": b["osm_id"],
            "name": display_name,
            "code": make_code(display_name),
            "en": en_name,
            "zone": zone,
            "zone_label": ZONE_LABELS[zone],
            "category": "greenhouse" if style == "greenhouse" else ("dorm" if "齋" in display_name or "宿舍" in display_name else "academic"),
            "floors": floors,
            "height": round(height, 1),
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

    # 2. Add unmatched DXF Overture 2026 buildings (campus annexes & surrounding context)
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
            "en": "Overture 2026 DXF Building",
            "zone": zone,
            "zone_label": ZONE_LABELS[zone],
            "category": "annex" if in_campus else "context",
            "floors": f"約 {max(1, round(h / 3.6))} 層",
            "height": h,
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
            "desc": "來自 TopoExport Overture Maps 2026 實測 3D 建物輪廓與高度資料，經 6 圖磚拼接對位融合。",
        })

    # 3. Add iconic Official Map structures not individually mapped in OSM
    curated = [
        {
            "osm_id": -201,
            "name": "壽比路大門警衛室",
            "code": "大門",
            "en": "Main Gate & Guardhouse (Shoubi Rd. / Route 187)",
            "zone": "gate_vet",
            "zone_label": ZONE_LABELS["gate_vet"],
            "category": "landmark",
            "floors": "地上 1 層門樓",
            "height": 6.8,
            "area_m2": 180.0,
            "color": "#059669",
            "roof_color": "#064e3b",
            "style": "standard",
            "source": "官方平面圖",
            "is_campus": True,
            "is_named": True,
            "is_dxf_detail": False,
            "centroid": [-1095.0, 162.0],
            "polygon": rect_poly(-1104, 154, -1086, 170),
            "desc": "屏科大最具代表性之壽比路（縣道187線）主校門與警衛室，往東直通學府路迎賓林蔭大道與情人坡，旁有合作社、停車場與摩斯漢堡。",
        },
        {
            "osm_id": -202,
            "name": "木材科學工藝展示館",
            "code": "木展",
            "en": "Wood Science & Craft Museum",
            "zone": "central_core",
            "zone_label": ZONE_LABELS["central_core"],
            "category": "academic",
            "floors": "地上 2 層",
            "height": 10.5,
            "area_m2": 640.0,
            "color": "#b45309",
            "roof_color": "#78350f",
            "style": "standard",
            "source": "官方平面圖",
            "is_campus": True,
            "is_named": True,
            "is_dxf_detail": False,
            "centroid": [610.0, -412.0],
            "polygon": rect_poly(590, -424, 630, -400),
            "desc": "展示木材加工、木構建築與家具工藝成果，緊鄰木材加工廠與創新研發大樓。",
        },
        {
            "osm_id": -203,
            "name": "創新研發大樓",
            "code": "創研",
            "en": "Innovation & R&D Building",
            "zone": "central_core",
            "zone_label": ZONE_LABELS["central_core"],
            "category": "academic",
            "floors": "地上 4 層",
            "height": 15.0,
            "area_m2": 900.0,
            "color": "#0284c7",
            "roof_color": "#075985",
            "style": "standard",
            "source": "官方平面圖",
            "is_campus": True,
            "is_named": True,
            "is_dxf_detail": False,
            "centroid": [635.0, -440.0],
            "polygon": rect_poly(622, -455, 648, -425),
            "desc": "產學合作與新創育成核心空間，位於管理學院東側、資源工程館北側。",
        },
        {
            "osm_id": -204,
            "name": "第二餐廳・書軒",
            "code": "書軒",
            "en": "2nd Student Cafeteria & Campus Bookstore",
            "zone": "sports_dorm",
            "zone_label": ZONE_LABELS["sports_dorm"],
            "category": "facility",
            "floors": "地上 2 層",
            "height": 8.0,
            "area_m2": 320.0,
            "color": "#f59e0b",
            "roof_color": "#b45309",
            "style": "standard",
            "source": "官方平面圖",
            "is_campus": True,
            "is_named": True,
            "is_dxf_detail": False,
            "centroid": [1102.0, -370.0],
            "polygon": rect_poly(1090, -380, 1114, -360),
            "desc": "學生宿舍東區休閒閱讀與餐飲聚落，連接真齋、仁齋、德齋宿舍與自強路。",
        },
        {
            "osm_id": -205,
            "name": "無人載具基地",
            "code": "無人",
            "en": "UAV / Drone Test Base",
            "zone": "south_lake",
            "zone_label": ZONE_LABELS["south_lake"],
            "category": "facility",
            "floors": "試驗場館",
            "height": 7.5,
            "area_m2": 420.0,
            "color": "#0d9488",
            "roof_color": "#115e59",
            "style": "standard",
            "source": "官方平面圖",
            "is_campus": True,
            "is_named": True,
            "is_dxf_detail": False,
            "centroid": [-240.0, 465.0],
            "polygon": rect_poly(-258, 452, -222, 478),
            "desc": "屏科大無人機與無人載具飛行測試與智慧農業應用場域，南鄰智慧農業創新微型園區。",
        },
    ]
    buildings.extend(curated)

    # 4. Waters (Real OSM lakes: 映霞湖, 靜思湖, aquaculture ponds)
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

    # 5. Sports Courts & Track & Field Stadium (運動場)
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
            "osm_id": l["osm_id"],
            "name": name,
            "sport": sport,
            "en": sport.title() + " Court",
            "desc": f"位於屏科大體育運動區之戶外{name}。",
            "centroid": [cx, cz],
            "polygon": l["polygon"],
        })

    # Check if Track & Field stadium exists in OSM green_areas/leisures; if not, place iconic oval near [865, -350]
    track_oval = {
        "name": "運動場（田徑場）",
        "en": "Track & Field Stadium",
        "cx": 868.0,
        "cz": -352.0,
        "rx": 48.0,
        "rz": 88.0,
        "desc": "位於游泳池與棒壘球場東側、孟祥體育館北側之標準 400 公尺PU跑道田徑場，為全校運動會與日常慢跑聖地。",
    }

    # 6. Iconic Natural / Agricultural / Scenic Zones (official map polygons)
    zones_overlay = [
        {
            "id": "lovers_slope",
            "name": "情人坡",
            "en": "Lovers' Slope",
            "color": "#4ade80",
            "opacity": 0.24,
            "centroid": [125.0, -78.0],
            "desc": "屏科大最具代表性的坡地大草坪，位於格物路以南、信義路以西、學府路以北，眺望大武山與夕陽晚霞的浪漫地標。",
            "polygon": [[-10, -165], [148, -165], [272, -134], [272, -8], [76, -10], [-8, 20], [-10, -165]],
        },
        {
            "id": "botanical_garden",
            "name": "植物園",
            "en": "Botanical Garden",
            "color": "#16a34a",
            "opacity": 0.24,
            "centroid": [-295.0, -560.0],
            "desc": "位於沙林生命教育館與工作犬訓練中心之間，蒐集保存熱帶與亞熱帶豐富植物物種，是戶外教學與森林療癒秘境。",
            "polygon": [[-410, -700], [-195, -700], [-195, -420], [-410, -420], [-410, -700]],
        },
        {
            "id": "fruit_orchard",
            "name": "熱帶及亞熱帶果樹園",
            "en": "Tropical & Subtropical Fruit Orchard",
            "color": "#84cc16",
            "opacity": 0.22,
            "centroid": [-285.0, -300.0],
            "desc": "栽植芒果、蓮霧、木瓜、酪梨等熱帶與亞熱帶果樹實習園區，緊鄰科技農業大樓與映霞湖。",
            "polygon": [[-395, -400], [-180, -400], [-180, -210], [-395, -210], [-395, -400]],
        },
        {
            "id": "herb_farm",
            "name": "農園實習場・香草園",
            "en": "Agricultural Practice Farm & Herb Garden",
            "color": "#65a30d",
            "opacity": 0.22,
            "centroid": [1120.0, -720.0],
            "desc": "校園東北角大片農業實習與香草植栽示範田區，鄰近水源路與森林系苗圃。",
            "polygon": [[1020, -820], [1260, -820], [1260, -610], [1020, -610], [1020, -820]],
        },
        {
            "id": "outdoor_edu",
            "name": "水土保持戶外教室・戶外冒險教育體驗場",
            "en": "SWC Outdoor Classroom & Adventure Field",
            "color": "#10b981",
            "opacity": 0.20,
            "centroid": [935.0, 145.0],
            "desc": "靜思湖北側山坡地形實習與生態體驗場域，呈現大武山麓自然起伏坡面與水保工法。",
            "polygon": [[790, 20], [1100, 20], [1100, 285], [790, 285], [790, 20]],
        },
    ]

    # 7. Filter Roads inside Terrain Bounds
    roads = []
    for r in gis["roads"]:
        pts = [p for p in r["points"] if CLIP_X[0] - 80 <= p[0] <= CLIP_X[1] + 80 and CLIP_Z[0] - 80 <= p[1] <= CLIP_Z[1] + 80]
        if len(pts) >= 2:
            roads.append({
                "osm_id": r["osm_id"],
                "name": r["name"],
                "highway": r["highway"],
                "points": pts,
            })

    # 8. Filter Trees (Meta/WRI 2026) — spatially balanced for 60 FPS on iPhone/iPad + Desktop!
    raw_trees = dxf["trees"]
    trees = []
    # Min spacing 4.2m inside core campus, 7.2m in outer margins -> lush canopy with crisp FPS
    seen_cell = defaultdict(list)
    for tx, tz, h_m, cr_r in raw_trees:
        if not (TERRAIN_MIN_X + 15 <= tx <= TERRAIN_MAX_X - 15 and TERRAIN_MIN_Z + 15 <= tz <= TERRAIN_MAX_Z - 15):
            continue
        in_core = (-1150 <= tx <= 1260 and -860 <= tz <= 520)
        min_d = 4.6 if in_core else 8.2
        cs = min_d
        gx, gz = int(math.floor(tx / cs)), int(math.floor(tz / cs))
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

    # 9. Curated 18 Campus Highlights (matching prompt & official map!)
    highlights = [
        {"num": 1, "name": "壽比路大門警衛室", "en": "Main Gate (Shoubi Rd.)", "zone": "gate_vet", "type": "landmark", "x": -1095, "z": 152, "desc": "縣道 187 線壽比路校門迎賓入口，連結學府路與環保公園，提供 YouBike 與公車轉乘。"},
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
        {"num": 17, "name": "孟祥體育館・泳池・運動場", "en": "Gymnasium, Pool & Track", "zone": "sports_dorm", "type": "sports", "x": 815, "z": -320, "desc": "結合室內體育館、標準泳池、棒壘球場、400m 田徑場與 16+ 面球類場地。"},
        {"num": 18, "name": "人文暨社會科學學院・綜合大樓", "en": "Humanities / General Bldg.", "zone": "sports_dorm", "type": "landmark", "x": 1093, "z": -524, "desc": "校園東側核心學院與演藝廳，串聯第二餐廳、書軒與仁齋／實齋／德齋宿舍。"},
        {"num": 19, "name": "水產養殖與畜牧場區", "en": "Aquaculture & Livestock Farm", "zone": "south_lake", "type": "research", "x": 560, "z": 120, "desc": "南側實習農場帶，涵蓋水產養殖系、畜牧場、免疫馬場與永續研發中心。"},
        {"num": 20, "name": "靜思湖", "en": "Jingsih Lake", "zone": "south_lake", "type": "highlight", "x": 902, "z": 445, "desc": "校園東南端絕美山水靜謐大湖，背倚大武山麓、倒映藍天翠巒，是屏科大最經典後山秘境！"},
    ]

    # 10. Dijkstra Campus Routing Graph (following real roads!)
    routing_nodes = {
        "gate_main": {"name": "壽比路大門警衛室", "x": -1085, "z": 152},
        "coop_gate": {"name": "大門合作社・摩斯漢堡", "x": -975, "z": 132},
        "xuefu_west": {"name": "學府路西段（環保公園）", "x": -735, "z": 105},
        "vet_south": {"name": "獸醫學院（獸醫館）", "x": -485, "z": 68},
        "vet_hosp": {"name": "獸醫教學醫院", "x": -455, "z": 8},
        "vet_north": {"name": "動物疫苗・疾診中心", "x": -440, "z": -132},
        "old_arch": {"name": "老建築研究中心・忠孝路", "x": -420, "z": -330},
        "env_center": {"name": "環保暨安全衛生中心", "x": -465, "z": -595},
        "shalin": {"name": "沙林生命教育館", "x": -258, "z": -710},
        "rescue": {"name": "保育類野生動物收容中心", "x": -235, "z": -855},
        "botanical": {"name": "植物園中心步道", "x": -290, "z": -550},
        "orchard": {"name": "熱帶及亞熱帶果樹園", "x": -280, "z": -300},
        "smart_agri": {"name": "智慧農業中心・科農大樓", "x": -175, "z": -155},
        "dog_center": {"name": "工作犬訓練中心", "x": -115, "z": -580},
        "yingxia": {"name": "映霞湖湖畔", "x": -130, "z": -455},
        "xuefu_slope": {"name": "學府路（情人坡南側）", "x": 60, "z": -12},
        "lovers_slope": {"name": "情人坡中央草坪", "x": 115, "z": -92},
        "shuyun": {"name": "述耘堂（格物路口）", "x": 158, "z": -310},
        "mech_eng": {"name": "機械・生機系（仁愛路）", "x": 92, "z": -490},
        "eng_college": {"name": "工學院", "x": 260, "z": -540},
        "cheng_dorm": {"name": "誠齋宿舍（修身路）", "x": 150, "z": -720},
        "info_intl": {"name": "資訊大樓・國際學院", "x": 300, "z": -192},
        "admin": {"name": "行政中心（信義・學府）", "x": 365, "z": -14},
        "library": {"name": "圖書與會展館（玉崗圖書館）", "x": 455, "z": -318},
        "food_env": {"name": "食品科學・環工館", "x": 440, "z": -510},
        "agri_mgmt": {"name": "農學院・管理學院", "x": 572, "z": -615},
        "resource_eng": {"name": "資源工程館", "x": 580, "z": -315},
        "trop_agri": {"name": "農園・植醫・熱農溫室區", "x": 575, "z": -18},
        "hospitality": {"name": "餐旅暨遊憩大樓・迎賓館", "x": 748, "z": -645},
        "pool_courts": {"name": "游泳池・網籃球場群", "x": 745, "z": -430},
        "first_cafe": {"name": "第一餐廳・慧勇信智齋", "x": 925, "z": -650},
        "stadium": {"name": "運動場（田徑場）・棒壘球場", "x": 865, "z": -352},
        "gym": {"name": "孟祥體育館（學府東段）", "x": 775, "z": -68},
        "humanities": {"name": "綜合大樓・人文社會學院", "x": 1085, "z": -520},
        "second_cafe": {"name": "第二餐廳・書軒・真仁德齋", "x": 1095, "z": -395},
        "farm_ne": {"name": "農園實習場・香草園", "x": 1110, "z": -690},
        "aquaculture": {"name": "水產養殖系・畜牧場區", "x": 635, "z": 18},
        "sust_rd": {"name": "永續研發中心・養殖保種", "x": 450, "z": 355},
        "uav_base": {"name": "無人載具基地", "x": -240, "z": 450},
        "outdoor_edu": {"name": "水保戶外教室・敬業路", "x": 890, "z": 140},
        "jingsih": {"name": "靜思湖畔步道", "x": 895, "z": 415},
    }

    routing_edges = [
        ["gate_main", "coop_gate"],
        ["coop_gate", "xuefu_west"],
        ["xuefu_west", "vet_south"],
        ["vet_south", "vet_hosp"],
        ["vet_hosp", "vet_north"],
        ["vet_north", "old_arch"],
        ["old_arch", "env_center"],
        ["env_center", "botanical"],
        ["botanical", "shalin"],
        ["shalin", "rescue"],
        ["botanical", "yingxia"],
        ["botanical", "orchard"],
        ["old_arch", "orchard"],
        ["orchard", "smart_agri"],
        ["vet_north", "smart_agri"],
        ["vet_south", "xuefu_slope"],
        ["smart_agri", "xuefu_slope"],
        ["smart_agri", "yingxia"],
        ["yingxia", "dog_center"],
        ["dog_center", "shalin"],
        ["yingxia", "mech_eng"],
        ["mech_eng", "cheng_dorm"],
        ["mech_eng", "eng_college"],
        ["cheng_dorm", "eng_college"],
        ["mech_eng", "shuyun"],
        ["smart_agri", "shuyun"],
        ["shuyun", "info_intl"],
        ["lovers_slope", "info_intl"],
        ["lovers_slope", "xuefu_slope"],
        ["lovers_slope", "admin"],
        ["xuefu_slope", "admin"],
        ["info_intl", "library"],
        ["eng_college", "food_env"],
        ["eng_college", "library"],
        ["food_env", "agri_mgmt"],
        ["food_env", "library"],
        ["library", "resource_eng"],
        ["library", "admin"],
        ["admin", "trop_agri"],
        ["resource_eng", "trop_agri"],
        ["trop_agri", "gym"],
        ["resource_eng", "pool_courts"],
        ["agri_mgmt", "hospitality"],
        ["hospitality", "first_cafe"],
        ["hospitality", "pool_courts"],
        ["first_cafe", "farm_ne"],
        ["first_cafe", "humanities"],
        ["farm_ne", "humanities"],
        ["pool_courts", "stadium"],
        ["first_cafe", "stadium"],
        ["stadium", "gym"],
        ["stadium", "second_cafe"],
        ["humanities", "second_cafe"],
        ["admin", "aquaculture"],
        ["gym", "aquaculture"],
        ["gym", "outdoor_edu"],
        ["second_cafe", "outdoor_edu"],
        ["aquaculture", "sust_rd"],
        ["xuefu_slope", "uav_base"],
        ["sust_rd", "uav_base"],
        ["sust_rd", "jingsih"],
        ["outdoor_edu", "jingsih"],
    ]

    presets = [
        {"label": "🚪 大門 → 情人坡 → 圖書與會展館", "from": "gate_main", "to": "library"},
        {"label": "🦌 大門 → 映霞湖 → 野生動物收容中心", "from": "gate_main", "to": "rescue"},
        {"label": "🏞️ 行政中心 → 體育館 → 靜思湖秘境", "from": "admin", "to": "jingsih"},
        {"label": "🎓 綜合大樓 → 餐旅大樓 → 工學院", "from": "humanities", "to": "eng_college"},
        {"label": "🐾 獸醫教學醫院 → 智慧農業 → 農學院", "from": "vet_hosp", "to": "agri_mgmt"},
    ]

    # 11. Filter Parkings & POIs
    parkings = []
    for p in gis["parkings"]:
        cx, cz = p["centroid"]
        if CLIP_X[0] <= cx <= CLIP_X[1] and CLIP_Z[0] <= cz <= CLIP_Z[1]:
            parkings.append(p)

    pois = []
    for p in gis["pois"]:
        if CLIP_X[0] <= p["x"] <= CLIP_X[1] and CLIP_Z[0] <= p["z"] <= CLIP_Z[1]:
            pois.append(p)

    # Re-sample DTM to clean 96x72 bundle grid covering exact terrain bounds for lightweight fast JS loading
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
        "local_bounds": {
            "min_x": TERRAIN_MIN_X,
            "max_x": TERRAIN_MAX_X,
            "min_z": TERRAIN_MIN_Z,
            "max_z": TERRAIN_MAX_Z,
        },
        "min_elevation": round(min(t_elevs), 2),
        "max_elevation": round(max(t_elevs), 2),
        "dxf_dtm_min": dtm_grid["dxf_dtm_min"],
        "dxf_dtm_max": dtm_grid["dxf_dtm_max"],
        "source": "地政司 Taiwan DTM 2024（6 圖磚拼接 13,632 TIN 節點）",
        "elevations": t_elevs,
    }

    stitch_info = json.loads((DATA_DIR / "dxf_stitch_report.json").read_text(encoding="utf-8"))

    bundle = {
        "meta": {
            "campus": "國立屏東科技大學（屏科大 NPUST）",
            "campus_en": "National Pingtung University of Science and Technology",
            "address": "屏東縣內埔鄉老埤村學府路1號",
            "origin": gis["meta"]["origin"],
            "crs": gis["meta"]["crs"],
            "local_bounds": dem_bundle["local_bounds"],
            "terrain_bounds": {
                "min_x": TERRAIN_MIN_X,
                "max_x": TERRAIN_MAX_X,
                "min_z": TERRAIN_MIN_Z,
                "max_z": TERRAIN_MAX_Z,
                "width": TERRAIN_MAX_X - TERRAIN_MIN_X,
                "depth": TERRAIN_MAX_Z - TERRAIN_MIN_Z,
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
                "waters": len(waters),
                "courts": len(courts),
                "youbike_count": sum(1 for p in pois if p["tags"].get("amenity") == "bicycle_rental"),
                "bus_stop_count": sum(1 for p in pois if p["tags"].get("highway") == "bus_stop"),
            },
            "stitch_summary": {
                "seam_mean_min_m": min(s["abs_dz_mean_m"] for s in stitch_info["seam_checks"]),
                "seam_mean_max_m": max(s["abs_dz_mean_m"] for s in stitch_info["seam_checks"]),
                "tiles": stitch_info["tiles"],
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
        "routing": {"nodes": routing_nodes, "edges": routing_edges},
        "presets": presets,
        "campus_boundary": campus_poly,
    }

    json_str = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    (DATA_DIR / "npust_campus_bundle.json").write_text(json_str, encoding="utf-8")
    (DATA_DIR / "npust_campus_bundle.js").write_text(f"window.NPUST_CAMPUS_DATA={json_str};", encoding="utf-8")

    st = bundle["meta"]["stats"]
    print(f"[Done] Built NPUST campus bundle ({len(json_str) / 1024:.1f} KB)")
    for k, v in st.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    build_catalog()
