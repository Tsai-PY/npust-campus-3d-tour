# 國立屏東科技大學（屏科大 NPUST）3D 立體校園導覽系統

以 **BlenderGIS UTM Zone 51N** 地理投影與 **Google 衛星正射影像 TMS 管線** 打造的網頁版 3D GIS 互動校園導覽系統，並完整支援 **iPhone / iPad 原生風格 PWA** 與 **筆電／iPad／手機三端響應式介面**。

## 核心資料來源與拼接精度

| 圖層 | 來源 | 規模 / 精度 |
|---|---|---|
| 高程地形 | 地政司 Taiwan DTM 2024（6 份 TopoExport DXF 拼接：`10EB64`、`19FA8F`、`1FBD0E`、`2A99F4`、`6B2F1F`、`BFA284`） | **13,632** 唯一 TIN 節點，海拔 **32.5–118.8 m**，重疊縫高程誤差平均 **0.00–0.47 m** |
| 衛星底圖 | Google Satellite Z=17 正射影像（BlenderGIS TMS + UTM 51N 精確裁切） | **2564 × 1600 px**（77 張圖磚拼接） |
| 建物量體 | OpenStreetMap 實測輪廓 ＋ TopoExport Overture Maps 2026 高度 | **422** 棟（校內 **208** 棟、具名 **100** 棟、周邊街廓 **214** 棟），仿射對位 RMSE **1.81–3.13 m** |
| 實測林木 | Meta & WRI Global Canopy Height Maps v2 2026 | **16,713** 株渲染（原始去重 **21,847** 株），以 2 次 GPU `InstancedMesh` Draw Call 繪製 |
| 路網設施 | OpenStreetMap (ODbL) | **219** 條道路、**6** 處水域（映霞湖／靜思湖等）、**25** 座球場、**18** 站 YouBike 2.0、**14** 處公車站 |
| 官方平面圖 | `assets/maps/npust_campus_map.jpg` | 燈箱對照與情人坡／植物園／果樹園／香草園／大門警衛室等標註融合 |

## 主要功能

- **多視角導覽模式**：空拍鳥瞰（Orbit）、第一人稱貼地漫步（1.8m）、校園單車騎行（2.3m）、20 處精選景點自動導覽。
- **Dijkstra 校園最短路徑規劃**：涵蓋 41 個校內節點與 62 條真實路網邊線，即時計算距離、步行／單車時間並繪製 3D 光帶動畫。
- **BlenderGIS 地形分析著色**：即時切換「Google 衛星正射影像」、「高程分帶（Elevation）」、「坡度分析（Slope）」、「坡向分析（Aspect）」，搭配 **DEM 垂直誇張倍數滑桿（0.0x–3.5x）**。
- **天候燈景切換**：日間、大武山夕陽、夜間校園燈景（窗燈、校門路燈與地標光環）。
- **GIS 圖層開關**：建物衛星屋頂與調和立面、校內／周邊建物、實測林木、DTM 2024 地形網格、湖泊水域、情人坡與運動場球場、3D 標籤、模擬車流（學府路與壽比路）、YouBike／公車站／停車場。
- **2D 衛星迷你導覽圖**：點擊即飛覽，並同步顯示規劃路徑與目前視角位置（桌機與 iPad）。
- **官方校園平面圖燈箱對照**：支援縮放檢視細節。
- **原生風格 PWA 離線快取**：含 `manifest.webmanifest`、iOS Meta、非透明 PNG 圖示（180／192／512／maskable）、Safe Area 安全區域與 `sw.js` App Shell 離線快取。

## 快速啟動

### 網頁版導覽
雙擊 **`start_server.bat`**，自動於 `http://localhost:8094/index.html` 開啟。

### 重新執行 GIS 管線（選用）
```bash
python gis_pipeline/fetch_npust_gis.py          # 抓取 OSM 與 Open-Meteo DEM（離線可加 --offline）
python gis_pipeline/import_topoexport_multi_dxf.py # 解析並拼接 6 份 DXF
python gis_pipeline/fetch_satellite_ortho.py    # 下載並拼接 Google 衛星影像
python gis_pipeline/build_npust_catalog.py      # 融合產出 data/npust_campus_bundle.js
```

### Blender / BlenderGIS 3D 場景建置
```bash
blender --background --python blender/build_npust_campus_blender.py
```
將產生 `blender/npust_campus.blend` 與 `blender/npust_campus.glb`。
