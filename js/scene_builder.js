/* NPUST (國立屏東科技大學) 3D GIS Scene Builder
 * BlenderGIS UTM Zone 51N local metric frame (+X East, -Z North)
 * Integrates:
 *   - 6 stitched TopoExport DXF tiles (地政司 Taiwan DTM 2024: 13,632 TIN pts, 32.5–118.8m)
 *   - Google Satellite Z17 orthophoto (2564x1600 px, pixel-accurate UTM51N crop)
 *   - Terrain Analysis Modes (Satellite | Elevation | Slope | Aspect) — BlenderGIS shader workflow
 *   - 422 extruded buildings (OSM 100 named + Overture 2026 heights) w/ harmonized satellite wall tones
 *   - 16,713 Meta/WRI 2026 canopy trees via 2 GPU InstancedMesh draw calls
 *   - 映霞湖 & 靜思湖 animated water, 運動場 400m track oval, 25 OSM sports courts, 情人坡
 *   - Curved road traffic on 學府路 & 壽比路, 18 YouBike 2.0, 14 bus stops, main gate arch
 */
(function () {
  "use strict";

  const DATA = window.NPUST_CAMPUS_DATA;
  const TB = DATA.meta.terrain_bounds;
  const TERRAIN_MIN_X = TB.min_x;   // -1400
  const TERRAIN_WIDTH = TB.width;   //  2800
  const TERRAIN_MIN_Z = TB.min_z;   // -1000
  const TERRAIN_DEPTH = TB.depth;   //  1800

  class NpustSceneBuilder {
    constructor(scene) {
      this.scene = scene;
      this.demScale = 1.0;
      this.bounds = DATA.dem.local_bounds;
      this.dem = DATA.dem;

      this.groups = {
        terrain: new THREE.Group(),
        contours: new THREE.Group(),
        campus: new THREE.Group(),
        context: new THREE.Group(),
        trees: new THREE.Group(),
        roads: new THREE.Group(),
        waters: new THREE.Group(),
        lawnsCourts: new THREE.Group(),
        highlights: new THREE.Group(),
        poi: new THREE.Group(),
        labels: new THREE.Group(),
        traffic: new THREE.Group(),
        route: new THREE.Group(),
      };
      this.groups.contours.visible = false;
      Object.values(this.groups).forEach((g) => this.scene.add(g));

      this.clickableMeshes = [];
      this.animatedCars = [];
      this.waterMeshes = [];
      this.pulseRings = [];
      this.nightLights = [];
      this.windowMaterials = [];
      this.windowTexCache = new Map();
      this.roofMatCache = new Map();
      this.contextWallMatCache = new Map();

      this.terrainMesh = null;
      this.contourMesh = null;
      this.terrainMode = "satellite"; // satellite | elevation | slope | aspect
      this.terrainMatSat = null;
      this.terrainMatAnalysis = null;
      this.satTexture = null;
      this.satRoofMat = null;
      this.buildingSatEnabled = true;
      this.isNightMode = false;

      this.treeTrunkInst = null;
      this.treeCrownInst = null;
      this.treeData = DATA.trees || [];

      this.buildingMeshEntries = [];
      this.demAnchoredObjects = [];
      this.roadOverlays = [];
      this.surfaceOverlays = [];

      // Curved traffic polylines built from real OSM road segments
      this.trafficPaths = [];
    }

    /** Bilinear Taiwan DTM 2024 elevation lookup (meters ASL) */
    getRawElevation(x, z) {
      const { cols, rows, elevations } = this.dem;
      const b = this.bounds;
      const u = Math.max(0, Math.min(1, (x - b.min_x) / Math.max(1, b.max_x - b.min_x)));
      const v = Math.max(0, Math.min(1, (z - b.min_z) / Math.max(1, b.max_z - b.min_z)));
      const fc = u * (cols - 1);
      const fr = v * (rows - 1);
      const c0 = Math.min(cols - 2, Math.floor(fc));
      const r0 = Math.min(rows - 2, Math.floor(fr));
      const dc = fc - c0;
      const dr = fr - r0;
      const e00 = elevations[r0 * cols + c0];
      const e10 = elevations[r0 * cols + c0 + 1];
      const e01 = elevations[(r0 + 1) * cols + c0];
      const e11 = elevations[(r0 + 1) * cols + c0 + 1];
      return (e00 * (1 - dc) + e10 * dc) * (1 - dr) + (e01 * (1 - dc) + e11 * dc) * dr;
    }

    getTerrainY(x, z) {
      return (this.getRawElevation(x, z) - this.dem.min_elevation) * this.demScale;
    }

    /** Approximate local (x, z) back to WGS84 (lat, lon) for live telemetry */
    localToLatLon(x, z) {
      const o = DATA.meta.origin;
      const lat = o.lat + (-z) / 110742.0;
      const lon = o.lon + x / (111320.0 * Math.cos((o.lat * Math.PI) / 180));
      return { lat, lon };
    }

    buildAll() {
      this.buildTerrain();
      this.buildRoads();
      this.buildWaters();
      this.buildZonesAndSports();
      this.buildBuildings();
      this.buildDxfTrees();
      this.buildHighlights();
      this.buildGatesAndPOIs();
      this.buildRoadTraffic();
    }

    buildTerrain() {
      const segX = 148;
      const segZ = 98;
      const geo = new THREE.PlaneGeometry(TERRAIN_WIDTH, TERRAIN_DEPTH, segX, segZ);
      geo.rotateX(-Math.PI / 2);

      const offsetX = TERRAIN_MIN_X + TERRAIN_WIDTH * 0.5; // 0
      const offsetZ = TERRAIN_MIN_Z + TERRAIN_DEPTH * 0.5; // -100
      geo.translate(offsetX, 0, offsetZ);

      const pos = geo.attributes.position;
      for (let i = 0; i < pos.count; i++) {
        pos.setY(i, this.getTerrainY(pos.getX(i), pos.getZ(i)));
      }
      geo.computeVertexNormals();

      const colors = new Float32Array(pos.count * 3);
      geo.setAttribute("color", new THREE.BufferAttribute(colors, 3));

      const satTex = new THREE.TextureLoader().load("assets/maps/npust_satellite.jpg", (loaded) => {
        this.applySatelliteWallTones(loaded.image);
      });
      satTex.anisotropy = 16;
      satTex.minFilter = THREE.LinearMipmapLinearFilter;
      satTex.magFilter = THREE.LinearFilter;
      this.satTexture = satTex;

      this.satRoofMat = new THREE.MeshStandardMaterial({
        map: satTex,
        color: 0xffffff,
        roughness: 0.72,
        metalness: 0.05,
      });

      this.terrainMatSat = new THREE.MeshStandardMaterial({
        map: satTex,
        color: 0xffffff,
        roughness: 0.92,
        metalness: 0.02,
      });

      this.terrainMatAnalysis = new THREE.MeshStandardMaterial({
        vertexColors: true,
        roughness: 0.88,
        metalness: 0.04,
      });

      this.terrainMesh = new THREE.Mesh(geo, this.terrainMatSat);
      this.terrainMesh.receiveShadow = true;
      this.groups.terrain.add(this.terrainMesh);

      // Compute initial elevation color buffer for instant mode switching
      this.updateTerrainAnalysisColors("elevation");

      // Toggleable Taiwan DTM 2024 TIN wireframe grid
      const contourMat = new THREE.MeshBasicMaterial({
        color: 0x5eead4,
        wireframe: true,
        transparent: true,
        opacity: 0.32,
      });
      this.contourMesh = new THREE.Mesh(geo, contourMat);
      this.contourMesh.position.y = 0.45;
      this.groups.contours.add(this.contourMesh);

      // Distant muted earth skirt blending terrain edge seamlessly into atmospheric fog
      const skirtGeo = new THREE.PlaneGeometry(12000, 12000);
      skirtGeo.rotateX(-Math.PI / 2);
      const skirtMat = new THREE.MeshBasicMaterial({ color: 0x3b5c49 });
      const skirt = new THREE.Mesh(skirtGeo, skirtMat);
      skirt.position.set(offsetX, -1.5, offsetZ);
      this.groups.terrain.add(skirt);
      this.horizonSkirt = skirt;
    }

    /** BlenderGIS-inspired terrain analysis shader coloring: Elevation | Slope | Aspect */
    updateTerrainAnalysisColors(mode) {
      if (!this.terrainMesh) return;
      const geo = this.terrainMesh.geometry;
      const pos = geo.attributes.position;
      const nrm = geo.attributes.normal;
      const col = geo.attributes.color;
      const elevSpan = Math.max(1.0, this.dem.max_elevation - this.dem.min_elevation);

      const c1 = new THREE.Color("#14532d");
      const c2 = new THREE.Color("#22c55e");
      const c3 = new THREE.Color("#eab308");
      const c4 = new THREE.Color("#ea580c");
      const c5 = new THREE.Color("#fef3c7");
      const tmp = new THREE.Color();

      for (let i = 0; i < pos.count; i++) {
        if (mode === "slope") {
          const ny = Math.max(-1, Math.min(1, nrm.getY(i)));
          const deg = (Math.acos(ny) * 180) / Math.PI;
          const t = Math.min(1, deg / 32.0);
          if (t < 0.33) tmp.copy(c1).lerp(c2, t / 0.33);
          else if (t < 0.66) tmp.copy(c2).lerp(c3, (t - 0.33) / 0.33);
          else tmp.copy(c3).lerp(c4, (t - 0.66) / 0.34);
        } else if (mode === "aspect") {
          const nx = nrm.getX(i);
          const nz = nrm.getZ(i);
          const len = Math.hypot(nx, nz);
          if (len < 0.04) {
            tmp.setHex(0x64748b); // Flat
          } else {
            let hue = (Math.atan2(nx, nz) + Math.PI) / (Math.PI * 2);
            tmp.setHSL(hue, 0.72, 0.52);
          }
        } else {
          // Elevation hypsometric ramp (32m -> 119m)
          const h = this.getRawElevation(pos.getX(i), pos.getZ(i));
          const t = Math.max(0, Math.min(1, (h - this.dem.min_elevation) / elevSpan));
          if (t < 0.25) tmp.copy(c1).lerp(c2, t / 0.25);
          else if (t < 0.52) tmp.copy(c2).lerp(c3, (t - 0.25) / 0.27);
          else if (t < 0.80) tmp.copy(c3).lerp(c4, (t - 0.52) / 0.28);
          else tmp.copy(c4).lerp(c5, (t - 0.80) / 0.20);
        }
        col.setXYZ(i, tmp.r, tmp.g, tmp.b);
      }
      col.needsUpdate = true;
    }

    setTerrainMode(mode) {
      this.terrainMode = mode;
      if (!this.terrainMesh) return;
      const isSat = mode === "satellite";
      if (isSat) {
        this.terrainMesh.material = this.terrainMatSat;
      } else {
        this.updateTerrainAnalysisColors(mode);
        this.terrainMesh.material = this.terrainMatAnalysis;
      }
      this.terrainMesh.material.needsUpdate = true;

      this.roadOverlays.forEach((m) => {
        if (m.material) {
          m.material.opacity = isSat ? 0.22 : 0.88;
          m.material.needsUpdate = true;
        }
      });
      this.surfaceOverlays.forEach((e) => {
        if (e.mesh && e.mesh.material) {
          e.mesh.material.opacity = isSat ? e.satOpacity : Math.min(0.86, e.satOpacity + 0.45);
          e.mesh.material.needsUpdate = true;
        }
      });
    }

    applySatelliteWallTones(img) {
      if (!img || !img.width || !img.height) return;
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0);

      this.buildingMeshEntries.forEach((entry) => {
        if (!entry.data.is_campus) return;
        const cx = entry.data.centroid[0];
        const cz = entry.data.centroid[1];
        const u = Math.max(0.01, Math.min(0.99, (cx - TERRAIN_MIN_X) / TERRAIN_WIDTH));
        const v = Math.max(0.01, Math.min(0.99, (cz - TERRAIN_MIN_Z) / TERRAIN_DEPTH));
        const px = Math.floor(u * img.width);
        const py = Math.floor(v * img.height);

        let r = 204, g = 200, b = 192;
        try {
          const patch = ctx.getImageData(Math.max(0, px - 3), Math.max(0, py - 3), 7, 7).data;
          let sr = 0, sg = 0, sb = 0, cnt = 0;
          for (let i = 0; i < patch.length; i += 4) {
            sr += patch[i];
            sg += patch[i + 1];
            sb += patch[i + 2];
            cnt++;
          }
          if (cnt > 0) {
            r = Math.min(242, Math.round((sr / cnt) * 0.56 + 224 * 0.44));
            g = Math.min(240, Math.round((sg / cnt) * 0.56 + 220 * 0.44));
            b = Math.min(238, Math.round((sb / cnt) * 0.56 + 212 * 0.44));
          }
        } catch (err) {
          // Ignore tainted canvas if opened via file://
        }
        const q = (v) => Math.min(240, Math.round(v / 24) * 24);
        const hex = `#${((1 << 24) + (q(r) << 16) + (q(g) << 8) + q(b)).toString(16).slice(1)}`;
        entry.satWallTexDay = this.createWindowTexture(hex, false);
        entry.satWallTexNight = this.createWindowTexture(hex, true);
        if (this.buildingSatEnabled) {
          entry.wallMat.userData.dayTex = entry.satWallTexDay;
          entry.wallMat.userData.nightTex = entry.satWallTexNight;
          entry.wallMat.map = this.isNightMode ? entry.satWallTexNight : entry.satWallTexDay;
          entry.wallMat.needsUpdate = true;
        }
      });
    }

    setBuildingSatelliteTexture(enabled) {
      this.buildingSatEnabled = enabled;
      this.buildingMeshEntries.forEach((entry) => {
        entry.mesh.material = [enabled ? this.satRoofMat : entry.colorRoofMat, entry.wallMat];
        const useSatWall = enabled && entry.satWallTexDay;
        const dayT = useSatWall ? entry.satWallTexDay : entry.colorWallTexDay;
        const nightT = useSatWall ? entry.satWallTexNight : entry.colorWallTexNight;
        entry.wallMat.userData.dayTex = dayT;
        entry.wallMat.userData.nightTex = nightT;
        entry.wallMat.map = this.isNightMode ? nightT : dayT;
        entry.wallMat.needsUpdate = true;
      });
    }

    updateDemScale(newScale) {
      this.demScale = newScale;
      if (this.terrainMesh) {
        const pos = this.terrainMesh.geometry.attributes.position;
        for (let i = 0; i < pos.count; i++) {
          pos.setY(i, this.getTerrainY(pos.getX(i), pos.getZ(i)));
        }
        pos.needsUpdate = true;
        this.terrainMesh.geometry.computeVertexNormals();
        if (this.terrainMode !== "satellite") {
          this.updateTerrainAnalysisColors(this.terrainMode);
        }
      }
      this.demAnchoredObjects.forEach((item) => {
        item.obj.position.y = this.getTerrainY(item.x, item.z) + item.yOffset;
      });
      // Rebuild road ribbon heights cleanly
      this.rebuildRoads();
      this.updateDxfTreesElevation();
    }

    createWindowTexture(baseHex, isNight = false) {
      const key = `${baseHex}|${isNight ? 1 : 0}`;
      if (this.windowTexCache.has(key)) return this.windowTexCache.get(key);

      const canvas = document.createElement("canvas");
      canvas.width = 128;
      canvas.height = 128;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = baseHex;
      ctx.fillRect(0, 0, 128, 128);

      ctx.fillStyle = "rgba(255,255,255,0.16)";
      for (let y = 0; y < 128; y += 24) ctx.fillRect(0, y, 128, 3);

      for (let y = 7; y < 124; y += 24) {
        for (let x = 8; x < 122; x += 20) {
          if (isNight) {
            ctx.fillStyle = (x * 7 + y * 13) % 5 !== 0 ? "#fef08a" : "#1e293b";
          } else {
            ctx.fillStyle = "rgba(20, 46, 78, 0.72)";
          }
          ctx.fillRect(x, y, 12, 13);
          ctx.fillStyle = "rgba(255,255,255,0.22)";
          ctx.fillRect(x, y, 12, 3);
        }
      }

      const tex = new THREE.CanvasTexture(canvas);
      tex.wrapS = THREE.RepeatWrapping;
      tex.wrapT = THREE.RepeatWrapping;
      tex.repeat.set(0.08, 0.08);
      this.windowTexCache.set(key, tex);
      return tex;
    }

    createGreenhouseGlassTexture(isNight = false) {
      const canvas = document.createElement("canvas");
      canvas.width = 128;
      canvas.height = 128;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = isNight ? "#0c4a6e" : "#bae6fd";
      ctx.fillRect(0, 0, 128, 128);
      ctx.strokeStyle = "#475569";
      ctx.lineWidth = 3;
      for (let i = 0; i <= 128; i += 32) {
        ctx.beginPath(); ctx.moveTo(i, 0); ctx.lineTo(i, 128); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(0, i); ctx.lineTo(128, i); ctx.stroke();
      }
      if (isNight) {
        ctx.fillStyle = "rgba(250,204,21,0.34)";
        ctx.fillRect(6, 6, 116, 116);
      }
      const tex = new THREE.CanvasTexture(canvas);
      tex.wrapS = THREE.RepeatWrapping;
      tex.wrapT = THREE.RepeatWrapping;
      tex.repeat.set(0.14, 0.14);
      return tex;
    }

    createLabelSprite(text, bgColor = "rgba(15,23,42,0.90)", borderColor = "#5eead4", scale = 1.0) {
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");
      ctx.font = "bold 28px 'Noto Sans TC', 'Microsoft JhengHei', sans-serif";
      const metrics = ctx.measureText(text);
      const padX = 22;
      canvas.width = Math.min(620, Math.max(140, Math.ceil(metrics.width + padX * 2)));
      canvas.height = 58;

      ctx.fillStyle = bgColor;
      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 4;
      const r = 14;
      const w = canvas.width - 6;
      const h = canvas.height - 6;
      ctx.beginPath();
      ctx.moveTo(3 + r, 3);
      ctx.lineTo(3 + w - r, 3);
      ctx.quadraticCurveTo(3 + w, 3, 3 + w, 3 + r);
      ctx.lineTo(3 + w, 3 + h - r);
      ctx.quadraticCurveTo(3 + w, 3 + h, 3 + w - r, 3 + h);
      ctx.lineTo(3 + r, 3 + h);
      ctx.quadraticCurveTo(3, 3 + h, 3, 3 + h - r);
      ctx.lineTo(3, 3 + r);
      ctx.quadraticCurveTo(3, 3, 3 + r, 3);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      ctx.font = "bold 26px 'Noto Sans TC', 'Microsoft JhengHei', sans-serif";
      ctx.fillStyle = "#f8fafc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(text, canvas.width / 2, canvas.height / 2 + 1);

      const tex = new THREE.CanvasTexture(canvas);
      const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false });
      const sprite = new THREE.Sprite(mat);
      sprite.scale.set((canvas.width / 12.0) * scale, (canvas.height / 12.0) * scale, 1);
      sprite.renderOrder = 20;
      return sprite;
    }

    buildBuildings() {
      const labeledNames = new Set();
      const keyLabelSet = new Set([
        "壽比路大門警衛室", "行政中心", "圖書與會展館（玉崗圖書館）", "資訊大樓／電算中心",
        "國際學院", "述耘堂（農機員陳列館）", "工學院", "農學院（熱帶農業研究中心）",
        "管理學院", "資源工程館", "人文暨社會科學學院／綜合大樓（達人學院）",
        "獸醫學院（獸醫學系）", "獸醫教學醫院", "孟祥體育館", "餐旅暨遊憩大樓",
        "保育類野生動物收容中心", "沙林生命教育館（沙林生態教育館）", "智慧農業中心",
        "科技農業大樓（農業科技大樓）", "工作犬訓練中心", "誠齋", "第一學生餐廳",
        "屏東科技大學第一學生餐廳", "屏東科技大學第二學生餐廳", "永續研發中心",
        "水產養殖系", "水產養殖保種中心", "無人載具基地",
      ]);

      const zoneBorders = {
        gate_vet: "#fbbf24",
        eco_north: "#34d399",
        central_core: "#38bdf8",
        sports_dorm: "#fb7185",
        south_lake: "#2dd4bf",
      };

      DATA.buildings.forEach((b) => {
        const pts = b.polygon;
        if (!pts || pts.length < 3) return;

        const shape = new THREE.Shape();
        shape.moveTo(pts[0][0], -pts[0][1]);
        for (let i = 1; i < pts.length; i++) shape.lineTo(pts[i][0], -pts[i][1]);
        shape.closePath();

        const height = b.height || 11.5;
        const cx = b.centroid[0];
        const cz = b.centroid[1];
        const baseY = this.getTerrainY(cx, cz) - 1.2;

        if (b.style === "greenhouse") {
          const geo = new THREE.ExtrudeGeometry(shape, { depth: height, bevelEnabled: false });
          geo.rotateX(-Math.PI / 2);
          const texDay = this.createGreenhouseGlassTexture(false);
          const texNight = this.createGreenhouseGlassTexture(true);
          const mat = new THREE.MeshStandardMaterial({
            map: texDay, color: 0xbae6fd, transparent: true, opacity: 0.66, roughness: 0.22, metalness: 0.2,
          });
          mat.userData = { dayTex: texDay, nightTex: texNight };
          this.windowMaterials.push(mat);

          const mesh = new THREE.Mesh(geo, mat);
          mesh.position.y = baseY;
          mesh.castShadow = true;
          mesh.receiveShadow = true;
          mesh.userData = { kind: "building", data: b };

          const edges = new THREE.EdgesGeometry(geo);
          mesh.add(new THREE.LineSegments(edges, new THREE.LineBasicMaterial({ color: 0xe0f2fe, transparent: true, opacity: 0.7 })));

          this.groups.campus.add(mesh);
          this.clickableMeshes.push(mesh);
          this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: -1.2 });
          return;
        }

        const geo = new THREE.ExtrudeGeometry(shape, {
          depth: height,
          bevelEnabled: b.is_campus && !b.is_dxf_detail,
          bevelThickness: 0.25,
          bevelSize: 0.2,
          bevelSegments: 1,
        });
        geo.rotateX(-Math.PI / 2);

        // Project exact satellite UVs onto roof faces (materialIndex === 0)
        const posAttr = geo.attributes.position;
        const uvAttr = geo.attributes.uv;
        if (geo.groups && uvAttr) {
          geo.groups.forEach((grp) => {
            if (grp.materialIndex === 0) {
              for (let i = grp.start; i < grp.start + grp.count; i++) {
                const u = (posAttr.getX(i) - TERRAIN_MIN_X) / TERRAIN_WIDTH;
                const v = 1.0 - (posAttr.getZ(i) - TERRAIN_MIN_Z) / TERRAIN_DEPTH;
                uvAttr.setXY(i, u, v);
              }
            }
          });
          uvAttr.needsUpdate = true;
        }

        const wallDay = this.createWindowTexture(b.color || "#cbd5e1", false);
        const wallNight = this.createWindowTexture(b.color || "#cbd5e1", true);

        let wallMat;
        if (!b.is_campus || b.is_dxf_detail) {
          const cKey = b.color || "#94a3b8";
          if (this.contextWallMatCache.has(cKey)) {
            wallMat = this.contextWallMatCache.get(cKey);
          } else {
            wallMat = new THREE.MeshStandardMaterial({ map: wallDay, roughness: 0.68, metalness: 0.08 });
            wallMat.userData = { dayTex: wallDay, nightTex: wallNight };
            this.windowMaterials.push(wallMat);
            this.contextWallMatCache.set(cKey, wallMat);
          }
        } else {
          wallMat = new THREE.MeshStandardMaterial({ map: wallDay, roughness: 0.62, metalness: 0.08 });
          wallMat.userData = { dayTex: wallDay, nightTex: wallNight };
          this.windowMaterials.push(wallMat);
        }

        const roofKey = b.roof_color || "#475569";
        let roofMat = this.roofMatCache.get(roofKey);
        if (!roofMat) {
          roofMat = new THREE.MeshStandardMaterial({ color: roofKey, roughness: 0.8, metalness: 0.05 });
          this.roofMatCache.set(roofKey, roofMat);
        }

        const mesh = new THREE.Mesh(geo, [this.buildingSatEnabled ? this.satRoofMat : roofMat, wallMat]);
        mesh.position.y = baseY;
        mesh.castShadow = b.is_campus;
        mesh.receiveShadow = true;
        mesh.userData = { kind: "building", data: b };

        if (b.is_campus && !b.is_dxf_detail) {
          const edges = new THREE.EdgesGeometry(geo, 30);
          mesh.add(new THREE.LineSegments(edges, new THREE.LineBasicMaterial({ color: 0xf8fafc, transparent: true, opacity: 0.24 })));
        }

        this.buildingMeshEntries.push({
          mesh, data: b, wallMat, colorRoofMat: roofMat,
          colorWallTexDay: wallDay, colorWallTexNight: wallNight,
          satWallTexDay: null, satWallTexNight: null,
        });

        const grp = b.is_campus ? this.groups.campus : this.groups.context;
        grp.add(mesh);
        this.clickableMeshes.push(mesh);
        this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: -1.2 });

        // Glowing ground beacons on top 4 iconic landmarks
        if (["壽比路大門警衛室", "行政中心", "圖書與會展館（玉崗圖書館）", "孟祥體育館"].includes(b.name)) {
          const rc = b.name.includes("大門") ? 0x10b981 : b.name.includes("體育") ? 0xf43f5e : 0xfbbf24;
          const ringGeo = new THREE.RingGeometry(24, 30, 32);
          ringGeo.rotateX(-Math.PI / 2);
          const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color: rc, side: THREE.DoubleSide, transparent: true, opacity: 0.78 }));
          ring.position.set(cx, baseY + 2.1, cz);
          this.groups.campus.add(ring);
          this.pulseRings.push(ring);
          this.demAnchoredObjects.push({ obj: ring, x: cx, z: cz, yOffset: 0.9 });
        }

        if (b.is_named && keyLabelSet.has(b.name) && !labeledNames.has(b.name)) {
          labeledNames.add(b.name);
          const labelTxt = b.name.replace("屏東科技大學", "").replace("（玉崗圖書館）", "").replace("（農機員陳列館）", "").replace("（沙林生態教育館）", "").replace("（農業科技大樓）", "").replace("（熱帶農業研究中心）", "").replace("／綜合大樓（達人學院）", "").replace("（獸醫學系）", "");
          const sp = this.createLabelSprite(labelTxt, "rgba(15,23,42,0.88)", zoneBorders[b.zone] || "#5eead4", 0.95);
          sp.position.set(cx, baseY + height + 18, cz);
          this.groups.labels.add(sp);
          this.demAnchoredObjects.push({ obj: sp, x: cx, z: cz, yOffset: height + 16.8 });
        }
      });
    }

    /** Render 16,713 Meta/WRI 2026 canopy trees in 2 GPU InstancedMesh draw calls */
    buildDxfTrees() {
      const trees = this.treeData;
      if (!trees.length || typeof THREE.InstancedMesh !== "function") return;

      const count = trees.length;
      const trunkGeo = new THREE.CylinderGeometry(0.24, 0.36, 1.0, 4, 1, true);
      const trunkMat = new THREE.MeshLambertMaterial({ color: 0x6b4f35 });
      const crownGeo = new THREE.IcosahedronGeometry(1.0, 0);
      const crownMat = new THREE.MeshLambertMaterial({ color: 0xffffff });

      const trunkInst = new THREE.InstancedMesh(trunkGeo, trunkMat, count);
      const crownInst = new THREE.InstancedMesh(crownGeo, crownMat, count);
      trunkInst.castShadow = false;
      trunkInst.receiveShadow = false;
      crownInst.castShadow = false;
      crownInst.receiveShadow = false;

      const palette = [
        new THREE.Color("#1b4332"),
        new THREE.Color("#2d6a4f"),
        new THREE.Color("#40916c"),
        new THREE.Color("#3a7d44"),
        new THREE.Color("#4d7c0f"),
      ];

      this.treeTrunkInst = trunkInst;
      this.treeCrownInst = crownInst;
      this.updateDxfTreesElevation();

      for (let i = 0; i < count; i++) {
        crownInst.setColorAt(i, palette[i % palette.length]);
      }
      if (crownInst.instanceColor) crownInst.instanceColor.needsUpdate = true;

      this.groups.trees.add(trunkInst, crownInst);
    }

    updateDxfTreesElevation() {
      if (!this.treeTrunkInst || !this.treeCrownInst || !this.treeData.length) return;
      const dummy = new THREE.Object3D();
      for (let i = 0; i < this.treeData.length; i++) {
        const [x, z, h, r] = this.treeData[i];
        const y = this.getTerrainY(x, z);
        const trunkH = Math.max(1.8, h * 0.42);
        const crownR = Math.max(2.0, Math.min(7.5, r * 0.92));

        dummy.position.set(x, y + trunkH * 0.5, z);
        dummy.scale.set(1, trunkH, 1);
        dummy.rotation.set(0, (i * 1.37) % (Math.PI * 2), 0);
        dummy.updateMatrix();
        this.treeTrunkInst.setMatrixAt(i, dummy.matrix);

        dummy.position.set(x, y + trunkH + crownR * 0.58, z);
        dummy.scale.set(crownR, crownR * 0.82, crownR);
        dummy.updateMatrix();
        this.treeCrownInst.setMatrixAt(i, dummy.matrix);
      }
      this.treeTrunkInst.instanceMatrix.needsUpdate = true;
      this.treeCrownInst.instanceMatrix.needsUpdate = true;
    }

    buildRoadRibbon(points, width, yLift, colorHex, opacity = 1.0) {
      if (points.length < 2) return;
      const positions = [];
      const indices = [];
      let vIdx = 0;
      for (let i = 0; i < points.length - 1; i++) {
        const [x0, z0] = points[i];
        const [x1, z1] = points[i + 1];
        const dx = x1 - x0;
        const dz = z1 - z0;
        const len = Math.hypot(dx, dz);
        if (len < 0.3) continue;
        const nx = (-dz / len) * (width * 0.5);
        const nz = (dx / len) * (width * 0.5);
        const y0 = this.getTerrainY(x0, z0) + yLift;
        const y1 = this.getTerrainY(x1, z1) + yLift;
        positions.push(
          x0 + nx, y0, z0 + nz, x0 - nx, y0, z0 - nz,
          x1 + nx, y1, z1 + nz, x1 - nx, y1, z1 - nz
        );
        indices.push(vIdx, vIdx + 1, vIdx + 2, vIdx + 1, vIdx + 3, vIdx + 2);
        vIdx += 4;
      }
      if (!positions.length) return;
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
      geo.setIndex(indices);
      geo.computeVertexNormals();
      const mat = new THREE.MeshStandardMaterial({
        color: colorHex, roughness: 0.88, metalness: 0.04, side: THREE.DoubleSide,
        transparent: true, opacity: this.terrainMode === "satellite" ? Math.min(opacity, 0.22) : opacity,
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.receiveShadow = true;
      this.groups.roads.add(mesh);
      this.roadOverlays.push(mesh);
    }

    buildRoads() {
      this.rebuildRoads();
      // Road Sign Labels
      const roadLabels = [
        ["🛣️ 學府路（迎賓大道）", -280, 108, "#fbbf24"],
        ["壽比路 (187線)", -1085, 340, "#93c5fd"],
      ];
      roadLabels.forEach(([txt, rx, rz, bc]) => {
        const sp = this.createLabelSprite(txt, "rgba(15,23,42,0.88)", bc, 0.86);
        sp.position.set(rx, this.getTerrainY(rx, rz) + 20, rz);
        this.groups.labels.add(sp);
        this.demAnchoredObjects.push({ obj: sp, x: rx, z: rz, yOffset: 20 });
      });
    }

    rebuildRoads() {
      while (this.groups.roads.children.length) {
        const ch = this.groups.roads.children[0];
        if (ch.geometry) ch.geometry.dispose();
        this.groups.roads.remove(ch);
      }
      this.roadOverlays = [];
      DATA.roads.forEach((r) => {
        const hw = r.highway;
        if (hw === "proposed" || hw === "construction") return;
        if (r.name === "學府路" || r.name === "壽比路" || hw === "primary" || hw === "secondary") {
          this.buildRoadRibbon(r.points, 12.0, 0.85, 0x334155);
          this.buildRoadRibbon(r.points, 0.8, 0.95, 0xfbbf24);
        } else if (hw === "tertiary" || hw === "unclassified" || hw === "residential") {
          this.buildRoadRibbon(r.points, 7.6, 0.75, 0x475569);
        } else if (hw === "service") {
          this.buildRoadRibbon(r.points, 5.2, 0.65, 0x64748b);
        } else if (hw === "footway" || hw === "path" || hw === "cycleway") {
          this.buildRoadRibbon(r.points, 2.8, 0.55, 0xd6c7a9);
        }
      });
    }

    buildWaters() {
      (DATA.waters || []).forEach((w) => {
        const pts = w.polygon;
        if (!pts || pts.length < 3) return;
        const shape = new THREE.Shape();
        shape.moveTo(pts[0][0], -pts[0][1]);
        for (let i = 1; i < pts.length; i++) shape.lineTo(pts[i][0], -pts[i][1]);
        shape.closePath();

        const geo = new THREE.ShapeGeometry(shape);
        geo.rotateX(-Math.PI / 2);
        const cx = w.centroid[0];
        const cz = w.centroid[1];
        const mat = new THREE.MeshStandardMaterial({
          color: w.name === "靜思湖" ? 0x0284c7 : 0x0ea5e9,
          roughness: 0.14,
          metalness: 0.42,
          transparent: true,
          opacity: 0.84,
        });
        const mesh = new THREE.Mesh(geo, mat);
        const y = this.getTerrainY(cx, cz) + 0.55;
        mesh.position.y = y;
        mesh.userData = { kind: "water", data: w };
        this.groups.waters.add(mesh);
        this.waterMeshes.push(mesh);
        this.clickableMeshes.push(mesh);
        this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: 0.55 });

        if (w.name === "映霞湖" || w.name === "靜思湖") {
          const sp = this.createLabelSprite(`💧 ${w.name}`, "rgba(12,74,110,0.92)", "#38bdf8", 1.15);
          sp.position.set(cx, y + 22, cz);
          this.groups.labels.add(sp);
          this.demAnchoredObjects.push({ obj: sp, x: cx, z: cz, yOffset: 22.55 });
        }
      });
    }

    buildZonesAndSports() {
      // 1. Scenic Zones (情人坡, 植物園, 果樹園, 香草園, 水保戶外教室)
      (DATA.zones_overlay || []).forEach((zn) => {
        const pts = zn.polygon;
        const shape = new THREE.Shape();
        shape.moveTo(pts[0][0], -pts[0][1]);
        for (let i = 1; i < pts.length; i++) shape.lineTo(pts[i][0], -pts[i][1]);
        shape.closePath();

        const geo = new THREE.ShapeGeometry(shape);
        geo.rotateX(-Math.PI / 2);
        const mat = new THREE.MeshStandardMaterial({
          color: zn.color, roughness: 0.9, transparent: true, opacity: zn.opacity,
        });
        const cx = zn.centroid[0];
        const cz = zn.centroid[1];
        const y = this.getTerrainY(cx, cz) + 0.5;
        const mesh = new THREE.Mesh(geo, mat);
        mesh.position.y = y;
        mesh.userData = { kind: "zone", data: zn };
        this.groups.lawnsCourts.add(mesh);
        this.clickableMeshes.push(mesh);
        this.surfaceOverlays.push({ mesh, satOpacity: zn.opacity });
        this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: 0.5 });

        const sp = this.createLabelSprite(zn.id === "lovers_slope" ? "💚 情人坡" : zn.name.split("・")[0], "rgba(6,78,59,0.88)", "#4ade80", zn.id === "lovers_slope" ? 1.18 : 0.95);
        sp.position.set(cx, y + 20, cz);
        this.groups.labels.add(sp);
        this.demAnchoredObjects.push({ obj: sp, x: cx, z: cz, yOffset: 20.5 });
      });

      // 2. Track & Field Stadium (運動場 400m Oval)
      const tk = DATA.track_oval;
      if (tk) {
        const g = new THREE.Group();
        const ty = this.getTerrainY(tk.cx, tk.cz) + 0.72;
        g.position.set(tk.cx, ty, tk.cz);

        const outerGeo = new THREE.CircleGeometry(1, 48);
        outerGeo.scale(tk.rx, tk.rz, 1);
        outerGeo.rotateX(-Math.PI / 2);
        const outer = new THREE.Mesh(outerGeo, new THREE.MeshStandardMaterial({ color: 0xb45309, roughness: 0.85, transparent: true, opacity: 0.55 }));
        const innerGeo = new THREE.CircleGeometry(1, 48);
        innerGeo.scale(tk.rx * 0.72, tk.rz * 0.78, 1);
        innerGeo.rotateX(-Math.PI / 2);
        const inner = new THREE.Mesh(innerGeo, new THREE.MeshStandardMaterial({ color: 0x16a34a, roughness: 0.9, transparent: true, opacity: 0.58 }));
        inner.position.y = 0.08;
        outer.userData = { kind: "zone", data: { name: tk.name, en: tk.en, desc: tk.desc, centroid: [tk.cx, tk.cz] } };
        g.add(outer, inner);
        this.groups.lawnsCourts.add(g);
        this.clickableMeshes.push(outer);
        this.surfaceOverlays.push({ mesh: outer, satOpacity: 0.55 });
        this.demAnchoredObjects.push({ obj: g, x: tk.cx, z: tk.cz, yOffset: 0.72 });

        const sp = this.createLabelSprite("🏃 運動場", "rgba(124,45,18,0.90)", "#fdba74", 0.92);
        sp.position.set(tk.cx, ty + 18, tk.cz);
        this.groups.labels.add(sp);
        this.demAnchoredObjects.push({ obj: sp, x: tk.cx, z: tk.cz, yOffset: 18.72 });
      }

      // 3. 25 Real OSM Sports Courts
      (DATA.courts || []).forEach((ct) => {
        const pts = ct.polygon;
        if (!pts || pts.length < 3) return;
        const shape = new THREE.Shape();
        shape.moveTo(pts[0][0], -pts[0][1]);
        for (let i = 1; i < pts.length; i++) shape.lineTo(pts[i][0], -pts[i][1]);
        shape.closePath();
        const geo = new THREE.ShapeGeometry(shape);
        geo.rotateX(-Math.PI / 2);
        const col = ct.sport === "tennis" ? 0xc26142 : ct.sport === "basketball" ? 0x0284c7 : ct.sport === "baseball" ? 0x854d0e : 0x0d9488;
        const mat = new THREE.MeshStandardMaterial({ color: col, roughness: 0.85, transparent: true, opacity: 0.42 });
        const mesh = new THREE.Mesh(geo, mat);
        const cx = ct.centroid[0];
        const cz = ct.centroid[1];
        mesh.position.y = this.getTerrainY(cx, cz) + 0.65;
        mesh.userData = { kind: "court", data: ct };
        this.groups.lawnsCourts.add(mesh);
        this.clickableMeshes.push(mesh);
        this.surfaceOverlays.push({ mesh, satOpacity: 0.42 });
        this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: 0.65 });
      });
    }

    buildHighlights() {
      (DATA.highlights || []).forEach((hl) => {
        const y = this.getTerrainY(hl.x, hl.z) + 1.0;
        const g = new THREE.Group();
        g.position.set(hl.x, y, hl.z);

        const pinColor = hl.type === "highlight" ? 0xf43f5e : hl.type === "sports" ? 0x38bdf8 : hl.type === "nature" ? 0x34d399 : 0xfbbf24;
        const pin = new THREE.Mesh(
          new THREE.OctahedronGeometry(4.5, 0),
          new THREE.MeshStandardMaterial({ color: pinColor, emissive: pinColor, emissiveIntensity: 0.42, roughness: 0.28 })
        );
        pin.position.y = 14;
        const pole = new THREE.Mesh(
          new THREE.CylinderGeometry(0.55, 0.55, 13, 6),
          new THREE.MeshStandardMaterial({ color: 0xf8fafc, roughness: 0.5 })
        );
        pole.position.y = 6.5;
        g.add(pole, pin);

        const hit = new THREE.Mesh(new THREE.SphereGeometry(14, 8, 8), new THREE.MeshBasicMaterial({ visible: false }));
        hit.position.y = 14;
        hit.userData = { kind: "highlight", data: hl };
        g.add(hit);
        this.clickableMeshes.push(hit);

        this.groups.highlights.add(g);
        this.demAnchoredObjects.push({ obj: g, x: hl.x, z: hl.z, yOffset: 1.0 });
      });
    }

    buildGatesAndPOIs() {
      // Main Gate Archway at 壽比路 × 學府路
      const gx = -1095, gz = 162;
      const gy = this.getTerrainY(gx, gz) + 0.5;
      const arch = new THREE.Group();
      arch.position.set(gx, gy, gz);
      arch.rotation.y = Math.PI * 0.5;
      const pMat = new THREE.MeshStandardMaterial({ color: 0xf1f5f9, roughness: 0.45 });
      const bMat = new THREE.MeshStandardMaterial({ color: 0x065f46, roughness: 0.4 });
      const pL = new THREE.Mesh(new THREE.BoxGeometry(2.4, 10.5, 2.4), pMat); pL.position.set(-13, 5.25, 0);
      const pR = new THREE.Mesh(new THREE.BoxGeometry(2.4, 10.5, 2.4), pMat); pR.position.set(13, 5.25, 0);
      const beam = new THREE.Mesh(new THREE.BoxGeometry(30, 2.4, 3.0), bMat); beam.position.set(0, 10.8, 0);
      arch.add(pL, pR, beam);

      const lamp = new THREE.PointLight(0xfde68a, 0, 90);
      lamp.position.set(0, 9, 0);
      arch.add(lamp);
      this.nightLights.push(lamp);

      this.groups.poi.add(arch);
      this.demAnchoredObjects.push({ obj: arch, x: gx, z: gz, yOffset: 0.5 });

      // Parking lots
      (DATA.parkings || []).forEach((pk) => {
        if (!pk.polygon || pk.polygon.length < 3) return;
        const shape = new THREE.Shape();
        shape.moveTo(pk.polygon[0][0], -pk.polygon[0][1]);
        for (let i = 1; i < pk.polygon.length; i++) shape.lineTo(pk.polygon[i][0], -pk.polygon[i][1]);
        shape.closePath();
        const geo = new THREE.ShapeGeometry(shape);
        geo.rotateX(-Math.PI / 2);
        const mesh = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0x334155, roughness: 0.9, transparent: true, opacity: 0.35 }));
        const cx = pk.centroid[0], cz = pk.centroid[1];
        mesh.position.y = this.getTerrainY(cx, cz) + 0.6;
        this.groups.poi.add(mesh);
        this.surfaceOverlays.push({ mesh, satOpacity: 0.35 });
        this.demAnchoredObjects.push({ obj: mesh, x: cx, z: cz, yOffset: 0.6 });
      });

      // YouBike 2.0 (18) & Bus Stops (14)
      (DATA.pois || []).forEach((poi) => {
        const t = poi.tags || {};
        const isBike = t.amenity === "bicycle_rental";
        const isBus = t.highway === "bus_stop";
        if (!isBike && !isBus) return;
        const y = this.getTerrainY(poi.x, poi.z) + 0.8;
        const col = isBike ? 0xfacc15 : 0x38bdf8;
        const marker = new THREE.Mesh(
          new THREE.CylinderGeometry(2.2, 2.2, 6.5, 10),
          new THREE.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: 0.3, roughness: 0.35 })
        );
        marker.position.set(poi.x, y + 3.25, poi.z);
        this.groups.poi.add(marker);
        this.demAnchoredObjects.push({ obj: marker, x: poi.x, z: poi.z, yOffset: 4.05 });
      });
    }

    buildRoadTraffic() {
      // Smooth traffic paths matching real 學府路 & 壽比路 road geometry
      const xuefuPts = [
        new THREE.Vector2(-1125, 163),
        new THREE.Vector2(-1085, 163),
        new THREE.Vector2(-820, 174),
        new THREE.Vector2(-560, 170),
        new THREE.Vector2(-290, 108),
        new THREE.Vector2(-10, 22),
        new THREE.Vector2(80, -8),
        new THREE.Vector2(400, -6),
        new THREE.Vector2(520, -16),
        new THREE.Vector2(760, -58),
        new THREE.Vector2(860, -105),
      ];
      const shoubiPts = [
        new THREE.Vector2(-1120, 740),
        new THREE.Vector2(-1100, 420),
        new THREE.Vector2(-1095, 162),
        new THREE.Vector2(-1030, -120),
        new THREE.Vector2(-980, -420),
      ];
      this.trafficPaths = [xuefuPts, shoubiPts];

      const carColors = [0xf8fafc, 0x059669, 0x3b82f6, 0xfbbf24, 0xef4444, 0xe2e8f0];
      for (let i = 0; i < 20; i++) {
        const pathIdx = i < 14 ? 0 : 1;
        const fwd = i % 2 === 0;
        const car = new THREE.Group();
        const body = new THREE.Mesh(
          new THREE.BoxGeometry(3.2, 2.0, 6.8),
          new THREE.MeshStandardMaterial({ color: carColors[i % carColors.length], roughness: 0.4, metalness: 0.3 })
        );
        body.position.y = 1.2;
        const head = new THREE.Mesh(new THREE.BoxGeometry(2.6, 0.45, 0.3), new THREE.MeshBasicMaterial({ color: 0xfef08a }));
        head.position.set(0, 1.0, 3.45);
        const tail = new THREE.Mesh(new THREE.BoxGeometry(2.6, 0.45, 0.3), new THREE.MeshBasicMaterial({ color: 0xef4444 }));
        tail.position.set(0, 1.0, -3.45);
        car.add(body, head, tail);
        this.groups.traffic.add(car);
        this.animatedCars.push({
          mesh: car, pathIdx, fwd,
          t: Math.random(),
          speed: 0.024 + Math.random() * 0.018,
          lane: fwd ? 3.5 : -3.5,
        });
      }
    }

    samplePolyline(pts, t) {
      const segs = pts.length - 1;
      const f = Math.max(0, Math.min(0.9999, t)) * segs;
      const i = Math.floor(f);
      const u = f - i;
      const p0 = pts[i];
      const p1 = pts[i + 1];
      return {
        x: p0.x + (p1.x - p0.x) * u,
        z: p0.y + (p1.y - p0.y) * u,
        dx: p1.x - p0.x,
        dz: p1.y - p0.y,
      };
    }

    updateAnimations(dt, elapsed) {
      if (this.groups.traffic.visible) {
        this.animatedCars.forEach((c) => {
          c.t += (c.fwd ? 1 : -1) * c.speed * dt;
          if (c.t > 1) c.t = 0;
          if (c.t < 0) c.t = 1;
          const pts = this.trafficPaths[c.pathIdx];
          const s = this.samplePolyline(pts, c.t);
          const len = Math.max(0.01, Math.hypot(s.dx, s.dz));
          const nx = -s.dz / len;
          const nz = s.dx / len;
          const x = s.x + nx * c.lane;
          const z = s.z + nz * c.lane;
          c.mesh.position.set(x, this.getTerrainY(x, z) + 0.9, z);
          const ang = Math.atan2(s.dx, s.dz);
          c.mesh.rotation.y = c.fwd ? ang : ang + Math.PI;
        });
      }

      if (this.groups.waters.visible) {
        this.waterMeshes.forEach((wm, idx) => {
          wm.material.roughness = 0.14 + Math.sin(elapsed * 2.1 + idx) * 0.06;
        });
      }

      this.pulseRings.forEach((ring, idx) => {
        const s = 1 + Math.sin(elapsed * 2.6 + idx) * 0.1;
        ring.scale.set(s, s, 1);
      });
    }

    setNightTextures(isNight) {
      this.isNightMode = isNight;
      this.windowMaterials.forEach((m) => {
        m.map = isNight ? m.userData.nightTex : m.userData.dayTex;
        m.emissive.setHex(isNight ? 0x332211 : 0x000000);
        m.needsUpdate = true;
      });
      this.nightLights.forEach((l) => {
        l.intensity = isNight ? 2.4 : 0;
      });
      if (this.horizonSkirt) {
        this.horizonSkirt.material.color.setHex(isNight ? 0x09131f : 0x3b5c49);
      }
    }
  }

  window.NpustSceneBuilder = NpustSceneBuilder;
})();
