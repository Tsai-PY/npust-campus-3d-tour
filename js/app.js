/* NPUST (國立屏東科技大學) 3D GIS Campus Tour — Interactive Controller
 * Upgraded for P0/P1 Geomatics & 3-Device Standards:
 *  - Real OSM Centerline Dijkstra Routing (2,470 nodes, building-obstacle excluded, slope% & accessibility)
 *  - Live TWD97/TM2 (EPSG:3826) + WGS84 (6-dec) + TWVD2001 Elevation Telemetry
 *  - Building Height Provenance (source / confidence / ~ estimated)
 *  - Measure Tools (Point / Distance / Area / 48-sample Elevation Profile Canvas)
 *  - Live Compass, Dynamic Scale Bar, Zoom +/- & Reset View, Elevation/Slope/Aspect Legend
 */
(function () {
  "use strict";

  const DATA = window.NPUST_CAMPUS_DATA;
  const TB = DATA.meta.terrain_bounds;
  const container = document.getElementById("canvas-container");

  // 1. Core Three.js Setup
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x87ceeb);
  scene.fog = new THREE.FogExp2(0x9ec5e6, 0.00024);

  const camera = new THREE.PerspectiveCamera(50, window.innerWidth / window.innerHeight, 0.8, 7000);
  camera.position.set(160, 720, 920);

  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.06;
  container.appendChild(renderer.domElement);

  const controls = new THREE.OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.07;
  controls.maxPolarAngle = Math.PI / 2 - 0.04;
  controls.minDistance = 40;
  controls.maxDistance = 2600;
  controls.target.set(120, 18, -220);

  // 2. Lighting Rig
  const hemiLight = new THREE.HemisphereLight(0xdbeafe, 0x3f6212, 0.78);
  scene.add(hemiLight);

  const sunLight = new THREE.DirectionalLight(0xfffbeb, 1.25);
  sunLight.position.set(620, 880, 520);
  sunLight.castShadow = true;
  sunLight.shadow.mapSize.set(1024, 1024);
  sunLight.shadow.camera.near = 60;
  sunLight.shadow.camera.far = 2800;
  const sc = 1350;
  sunLight.shadow.camera.left = -sc;
  sunLight.shadow.camera.right = sc;
  sunLight.shadow.camera.top = sc;
  sunLight.shadow.camera.bottom = -sc;
  scene.add(sunLight);

  // 3. Build 3D GIS Scene
  const builder = new window.NpustSceneBuilder(scene);
  builder.buildAll();

  // State
  let currentMode = "orbit";
  let autoTourActive = false;
  let autoTourT = 0;
  let selectedItem = null;
  let activeRoutePair = null;
  let activeRouteCurve = null;
  let activeRoutePoints = null;
  let routeBeacon = null;
  let routeBeaconT = 0;

  // Measurement state
  let measureMode = null; // null | 'point' | 'distance' | 'area' | 'profile'
  let measurePts = [];

  const fpState = {
    x: -1020, z: 162, yaw: -Math.PI / 2, pitch: -0.02, bob: 0,
    keys: {}, dragging: false, lastX: 0, lastY: 0,
  };

  const tourWaypoints = (DATA.highlights || []).map((h) => [h.x, h.z]);

  /** Format TWVD2001 elevation to 0.5m resolution (commensurate with 20m DTM ±0.5–1.5m accuracy) */
  function fmtElev(val) {
    return (Math.round(val * 2) / 2).toFixed(1);
  }

  function getWalkSurfaceY(x, z) { return builder.getTerrainY(x, z); }

  // 4. Camera Fly-To & Quick Views
  function flyTo(tx, tz, dist = 260, elev = 190, duration = 900) {
    if (currentMode !== "orbit") setMode("orbit");
    stopAutoTour();
    const ty = builder.getTerrainY(tx, tz) + 10;
    if (duration <= 0) {
      camera.position.set(tx + dist * 0.42, ty + elev, tz + dist * 0.88);
      controls.target.set(tx, ty, tz);
      controls.update();
      return;
    }
    new TWEEN.Tween(camera.position)
      .to({ x: tx + dist * 0.42, y: ty + elev, z: tz + dist * 0.88 }, duration)
      .easing(TWEEN.Easing.Cubic.InOut).start();
    new TWEEN.Tween(controls.target)
      .to({ x: tx, y: ty, z: tz }, duration)
      .easing(TWEEN.Easing.Cubic.InOut).start();
  }

  const QUICK_VIEWS = {
    overview: () => flyTo(110, -210, 960, 680),
    gate: () => flyTo(-760, 90, 420, 260),
    slope: () => flyTo(175, -135, 360, 210),
    yingxia: () => flyTo(-195, -560, 360, 240),
    sports: () => flyTo(845, -370, 430, 280),
    jingsih: () => flyTo(895, 425, 360, 220),
  };

  // Zoom +/- & Compass North Reset
  function zoomCamera(factor) {
    if (currentMode !== "orbit") return;
    const offset = camera.position.clone().sub(controls.target);
    const newLen = Math.max(controls.minDistance, Math.min(controls.maxDistance, offset.length() * factor));
    offset.setLength(newLen);
    camera.position.copy(controls.target).add(offset);
    controls.update();
  }

  function alignNorth() {
    if (currentMode !== "orbit") { fpState.yaw = 0; return; }
    const offset = camera.position.clone().sub(controls.target);
    const horiz = Math.hypot(offset.x, offset.z);
    new TWEEN.Tween(camera.position)
      .to({ x: controls.target.x, y: camera.position.y, z: controls.target.z + Math.max(40, horiz) }, 500)
      .easing(TWEEN.Easing.Cubic.Out).start();
  }

  // 5. Mode Switching
  function setMode(mode) {
    currentMode = mode;
    document.querySelectorAll(".mode-btn[data-mode]").forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    const dpad = document.getElementById("dpad-overlay");
    const hint = document.getElementById("dpad-hint");
    if (mode === "orbit") {
      controls.enabled = true;
      dpad.classList.remove("visible");
      const ty = builder.getTerrainY(fpState.x, fpState.z);
      camera.position.set(fpState.x + 190, ty + 180, fpState.z + 240);
      controls.target.set(fpState.x, ty + 8, fpState.z);
    } else {
      stopAutoTour();
      controls.enabled = false;
      dpad.classList.add("visible");
      hint.textContent = mode === "bike"
        ? "校園單車騎行 (2.5x) — WASD / 按鈕移動・拖曳環視"
        : "第一人稱漫步 (1.8m) — WASD / 按鈕移動・拖曳環視";
      fpState.x = Math.max(-1115, Math.min(1320, controls.target.x));
      fpState.z = Math.max(-920, Math.min(720, controls.target.z));
    }
  }

  function startAutoTour() {
    setMode("orbit");
    autoTourActive = true;
    autoTourT = 0;
    const btn = document.getElementById("btn-auto-tour");
    btn.classList.add("active");
    btn.setAttribute("aria-pressed", "true");
    closeSidebarIfCompact();
  }

  function stopAutoTour() {
    autoTourActive = false;
    const btn = document.getElementById("btn-auto-tour");
    btn.classList.remove("active");
    btn.setAttribute("aria-pressed", "false");
  }

  // 6. Lighting Modes
  function setLighting(mode) {
    document.querySelectorAll(".lighting-btn").forEach((b) => {
      const active = b.dataset.light === mode;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    });
    if (mode === "day") {
      scene.background.setHex(0x87ceeb); scene.fog.color.setHex(0x9ec5e6); scene.fog.density = 0.00024;
      sunLight.color.setHex(0xfffbeb); sunLight.intensity = 1.25; sunLight.position.set(620, 880, 520);
      hemiLight.color.setHex(0xdbeafe); hemiLight.groundColor.setHex(0x3f6212); hemiLight.intensity = 0.78;
      builder.setNightTextures(false);
      if (builder.horizonSkirt) builder.horizonSkirt.material.color.setHex(0x3b5c49);
    } else if (mode === "sunset") {
      scene.background.setHex(0xf97316); scene.fog.color.setHex(0xfb923c); scene.fog.density = 0.00032;
      sunLight.color.setHex(0xfdba74); sunLight.intensity = 1.48; sunLight.position.set(-960, 220, 380);
      hemiLight.color.setHex(0xfed7aa); hemiLight.groundColor.setHex(0x431407); hemiLight.intensity = 0.62;
      builder.setNightTextures(false);
      if (builder.horizonSkirt) builder.horizonSkirt.material.color.setHex(0x523420);
    } else {
      scene.background.setHex(0x020617); scene.fog.color.setHex(0x0f172a); scene.fog.density = 0.00038;
      sunLight.color.setHex(0x60a5fa); sunLight.intensity = 0.45; sunLight.position.set(-320, 680, -340);
      hemiLight.color.setHex(0x1e3a8a); hemiLight.groundColor.setHex(0x020617); hemiLight.intensity = 0.36;
      builder.setNightTextures(true);
    }
  }

  // 7. Real OSM Centerline Dijkstra Shortest-Path Routing (2,470 nodes, obstacle-filtered)
  const roadGraph = DATA.routing.graph;

  function findShortestRoadPath(startNode, endNode) {
    if (startNode === endNode) return { path: [startNode], dist: 0, gain: 0, loss: 0, maxSlope: 0, avgSlope: 0 };
    const n = roadGraph.coords.length;
    const dist = new Float64Array(n).fill(Infinity);
    const prev = new Int32Array(n).fill(-1);
    const visited = new Uint8Array(n);
    dist[startNode] = 0;

    // Simple binary min-heap for fast 2,470-node Dijkstra (<2ms)
    const heap = [[0, startNode]];
    const push = (item) => {
      heap.push(item);
      let i = heap.length - 1;
      while (i > 0) {
        const p = (i - 1) >> 1;
        if (heap[p][0] <= heap[i][0]) break;
        [heap[p], heap[i]] = [heap[i], heap[p]];
        i = p;
      }
    };
    const pop = () => {
      const top = heap[0];
      const last = heap.pop();
      if (heap.length) {
        heap[0] = last;
        let i = 0;
        while (true) {
          let l = 2 * i + 1, r = 2 * i + 2, s = i;
          if (l < heap.length && heap[l][0] < heap[s][0]) s = l;
          if (r < heap.length && heap[r][0] < heap[s][0]) s = r;
          if (s === i) break;
          [heap[i], heap[s]] = [heap[s], heap[i]];
          i = s;
        }
      }
      return top;
    };

    while (heap.length) {
      const [d, u] = pop();
      if (visited[u]) continue;
      visited[u] = 1;
      if (u === endNode) break;
      const edges = roadGraph.adj[u];
      for (let i = 0; i < edges.length; i++) {
        const [v, w] = edges[i];
        if (!visited[v] && d + w < dist[v]) {
          dist[v] = d + w;
          prev[v] = u;
          push([dist[v], v]);
        }
      }
    }

    if (!isFinite(dist[endNode])) return null;
    const path = [];
    let cur = endNode;
    while (cur !== -1) { path.push(cur); cur = prev[cur]; }
    path.reverse();

    let gain = 0, loss = 0, maxSlope = 0, sumAbsDz = 0, horizSum = 0;
    for (let i = 0; i < path.length - 1; i++) {
      const a = roadGraph.coords[path[i]];
      const b = roadGraph.coords[path[i + 1]];
      const hDist = Math.hypot(b[0] - a[0], b[1] - a[1]);
      const dz = b[2] - a[2];
      if (dz > 0) gain += dz; else loss += -dz;
      sumAbsDz += Math.abs(dz);
      horizSum += hDist;
      if (hDist > 2.0) {
        const sl = (Math.abs(dz) / hDist) * 100;
        if (sl > maxSlope) maxSlope = sl;
      }
    }
    const avgSlope = horizSum > 1 ? (sumAbsDz / horizSum) * 100 : 0;
    return { path, dist: dist[endNode], gain, loss, maxSlope, avgSlope };
  }

  function clearRouteVisual() {
    while (builder.groups.route.children.length) {
      const ch = builder.groups.route.children[0];
      if (ch.geometry) ch.geometry.dispose();
      builder.groups.route.remove(ch);
    }
    activeRoutePair = null;
    activeRouteCurve = null;
    activeRoutePoints = null;
    routeBeacon = null;
    document.getElementById("route-summary").hidden = true;
    const floatBtn = document.getElementById("btn-float-clear-route");
    if (floatBtn) floatBtn.hidden = true;
  }

  function renderRoute(startId, endId, shouldFly = true) {
    clearRouteVisual();
    const nMap = DATA.routing.nodes;
    if (!nMap[startId] || !nMap[endId]) return;
    const res = findShortestRoadPath(nMap[startId].node, nMap[endId].node);
    if (!res || res.path.length < 2) return;

    activeRoutePair = [startId, endId];
    activeRoutePoints = res.path.map((idx) => [roadGraph.coords[idx][0], roadGraph.coords[idx][1]]);
    const pts3 = res.path.map((idx) => {
      const [x, z] = roadGraph.coords[idx];
      return new THREE.Vector3(x, getWalkSurfaceY(x, z) + 3.2, z);
    });

    // Strict piecewise-linear CurvePath along OSM road centerlines (zero corner overshoot into buildings!)
    const curvePath = new THREE.CurvePath();
    for (let i = 0; i < pts3.length - 1; i++) {
      curvePath.add(new THREE.LineCurve3(pts3[i], pts3[i + 1]));
    }
    const tubeGeo = new THREE.TubeGeometry(curvePath, Math.min(480, pts3.length * 4), 2.6, 8, false);
    const tubeMat = new THREE.MeshStandardMaterial({
      color: 0x2dd4bf, emissive: 0x0d9488, emissiveIntensity: 0.9, roughness: 0.25,
    });
    builder.groups.route.add(new THREE.Mesh(tubeGeo, tubeMat));

    const makePin = (pos, color) => {
      const pin = new THREE.Mesh(
        new THREE.ConeGeometry(6.5, 16.0, 12),
        new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.45 })
      );
      pin.rotation.x = Math.PI;
      pin.position.set(pos.x, pos.y + 11, pos.z);
      builder.groups.route.add(pin);
    };
    makePin(pts3[0], 0x22c55e);
    makePin(pts3[pts3.length - 1], 0xf43f5e);

    routeBeacon = new THREE.Mesh(
      new THREE.SphereGeometry(5.0, 14, 14),
      new THREE.MeshBasicMaterial({ color: 0xfef08a })
    );
    builder.groups.route.add(routeBeacon);
    activeRouteCurve = curvePath;
    routeBeaconT = 0;

    const meters = Math.round(res.dist);
    const walkMin = Math.max(1, Math.ceil((meters + res.gain * 6) / 72));
    const bikeMin = Math.max(1, Math.ceil((meters + res.gain * 4) / 200));

    let accClass = "acc-ok", accLabel = "♿ 無障礙友善路段（最大坡度 ≤ 5.0%）";
    if (res.maxSlope > 8.33) {
      accClass = "acc-steep";
      accLabel = `⛰️ 含陡坡路段（最大 ${res.maxSlope.toFixed(1)}%，非無障礙）`;
    } else if (res.maxSlope > 5.0) {
      accClass = "acc-warn";
      accLabel = `⚠️ 局部緩坡（最大 ${res.maxSlope.toFixed(1)}%，建議輔助）`;
    }

    const summaryEl = document.getElementById("route-summary");
    summaryEl.hidden = false;
    summaryEl.innerHTML = `
      <div><strong>路網估算距離：</strong>${meters.toLocaleString()} 公尺（OSM道路中心線，示意路線，非導航依據）</div>
      <div><strong>估算步行約 ${walkMin} 分鐘</strong> ・ <strong>單車約 ${bikeMin} 分鐘</strong></div>
      <div><strong>高程變化：</strong>爬升 +${fmtElev(res.gain)} m / 下降 -${fmtElev(res.loss)} m</div>
      <div><strong>估算坡度：</strong>平均 ${res.avgSlope.toFixed(1)}%・最大 ${res.maxSlope.toFixed(1)}%</div>
      <div class="acc-badge ${accClass}">${accLabel}</div>
      <div style="margin-top:6px;font-size:14px;color:#cbd5e1;">已排除建物多邊形障礙（${res.path.length} 道路節點），僅供導覽參考。</div>
    `;
    const floatBtn = document.getElementById("btn-float-clear-route");
    if (floatBtn) floatBtn.hidden = false;

    if (shouldFly) {
      const mid = pts3[Math.floor(pts3.length / 2)];
      flyTo(mid.x, mid.z, Math.max(340, meters * 0.55), Math.max(220, meters * 0.42));
      closeSidebarIfCompact();
    }
  }

  // 8. Interactive Measurement Tools (Point / Distance / Area / Elevation Profile)
  function clearMeasure() {
    measurePts = [];
    while (builder.groups.measure.children.length) {
      const ch = builder.groups.measure.children[0];
      if (ch.geometry) ch.geometry.dispose();
      builder.groups.measure.remove(ch);
    }
    document.getElementById("profile-wrap").hidden = true;
    document.getElementById("measure-output").textContent = measureMode
      ? "已清除，請點擊 3D 地表新增量測點。"
      : "尚未啟動量測工具。";
  }

  function setMeasureMode(mode) {
    measureMode = measureMode === mode ? null : mode;
    document.querySelectorAll(".measure-btn").forEach((b) => {
      const act = b.dataset.measure === measureMode;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", String(act));
    });
    clearMeasure();
    if (measureMode) {
      const hints = {
        point: "📍 點擊 3D 地表任一點，查詢 TWD97/TM2、WGS84 與 TWVD2001 高程及坡度。",
        distance: "📏 連續點擊 3D 地表 2 點以上，量測水平／3D 距離與高差。",
        area: "📐 連續點擊 3D 地表 3 點以上，計算多邊形面積（m²／公頃）與周長。",
        profile: "📈 點擊 3D 地表 2 點以上，即時繪製 Taiwan DTM 2024 高程剖面圖。",
      };
      document.getElementById("measure-output").textContent = hints[measureMode];
    }
  }

  function drawProfileCanvas(samples) {
    const wrap = document.getElementById("profile-wrap");
    const cv = document.getElementById("profile-canvas");
    if (!samples.length) { wrap.hidden = true; return; }
    wrap.hidden = false;
    const ctx = cv.getContext("2d");
    const W = cv.width, H = cv.height;
    ctx.fillStyle = "#020617";
    ctx.fillRect(0, 0, W, H);

    const minE = Math.min(...samples.map((s) => s.elev));
    const maxE = Math.max(...samples.map((s) => s.elev));
    const spanE = Math.max(2.0, maxE - minE);
    const totalD = samples[samples.length - 1].dist;

    const padL = 36, padR = 10, padT = 16, padB = 22;
    const pw = W - padL - padR, ph = H - padT - padB;

    // Grid & Y labels
    ctx.strokeStyle = "rgba(148,163,184,0.22)";
    ctx.fillStyle = "#cbd5e1";
    ctx.font = "11px sans-serif";
    for (let i = 0; i <= 2; i++) {
      const y = padT + (ph * i) / 2;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      const val = fmtElev(maxE - (spanE * i) / 2);
      ctx.fillText(val + "m", 2, y + 4);
    }

    // Area fill
    ctx.beginPath();
    samples.forEach((s, idx) => {
      const x = padL + (s.dist / totalD) * pw;
      const y = padT + (1 - (s.elev - minE) / spanE) * ph;
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.lineTo(padL + pw, padT + ph);
    ctx.lineTo(padL, padT + ph);
    ctx.closePath();
    ctx.fillStyle = "rgba(45, 212, 191, 0.28)";
    ctx.fill();

    // Line
    ctx.beginPath();
    samples.forEach((s, idx) => {
      const x = padL + (s.dist / totalD) * pw;
      const y = padT + (1 - (s.elev - minE) / spanE) * ph;
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#5eead4";
    ctx.lineWidth = 2.2;
    ctx.stroke();

    // X ticks
    ctx.fillStyle = "#cbd5e1";
    ctx.fillText("0m", padL, H - 5);
    ctx.fillText(`${Math.round(totalD)}m`, W - padR - 34, H - 5);
  }

  function handleMeasureClick(pt) {
    const x = pt.x, z = pt.z;
    if (measureMode === "point") {
      clearMeasure();
      measurePts = [[x, z]];
    } else {
      measurePts.push([x, z]);
    }

    // Rebuild 3D measure graphics
    while (builder.groups.measure.children.length) {
      const ch = builder.groups.measure.children[0];
      if (ch.geometry) ch.geometry.dispose();
      builder.groups.measure.remove(ch);
    }
    const pts3 = measurePts.map(([mx, mz]) => new THREE.Vector3(mx, builder.getTerrainY(mx, mz) + 2.5, mz));
    pts3.forEach((v) => {
      const m = new THREE.Mesh(
        new THREE.SphereGeometry(3.2, 12, 12),
        new THREE.MeshBasicMaterial({ color: 0xfbbf24 })
      );
      m.position.copy(v);
      builder.groups.measure.add(m);
    });

    if (pts3.length >= 2) {
      const linePts = measureMode === "area" && pts3.length >= 3 ? [...pts3, pts3[0]] : pts3;
      const lGeo = new THREE.BufferGeometry().setFromPoints(linePts);
      builder.groups.measure.add(new THREE.Line(lGeo, new THREE.LineBasicMaterial({ color: 0xf59e0b })));
    }

    const outEl = document.getElementById("measure-output");
    if (measureMode === "point") {
      const g = builder.localToGeo(x, z);
      outEl.innerHTML = `
        <div><strong>TWD97/TM2 (EPSG:3826)：</strong><br/>E ${g.tm2E.toLocaleString()} m, N ${g.tm2N.toLocaleString()} m</div>
        <div><strong>WGS84：</strong>${g.lat.toFixed(6)}°N, ${g.lon.toFixed(6)}°E</div>
        <div><strong>TWVD2001 高程：</strong>${fmtElev(g.elev)} m（±0.5–1.5m）</div>
        <div><strong>地表坡度：</strong>${g.slopeDeg.toFixed(1)}°（${g.slopePct.toFixed(1)}%）</div>
      `;
    } else if (measureMode === "distance") {
      let horiz = 0, dist3d = 0;
      for (let i = 1; i < measurePts.length; i++) {
        const dx = measurePts[i][0] - measurePts[i - 1][0];
        const dz = measurePts[i][1] - measurePts[i - 1][1];
        const h = Math.hypot(dx, dz);
        const de = builder.getRawElevation(measurePts[i][0], measurePts[i][1]) - builder.getRawElevation(measurePts[i - 1][0], measurePts[i - 1][1]);
        horiz += h;
        dist3d += Math.hypot(h, de);
      }
      const eStart = builder.getRawElevation(measurePts[0][0], measurePts[0][1]);
      const eEnd = builder.getRawElevation(measurePts[measurePts.length - 1][0], measurePts[measurePts.length - 1][1]);
      outEl.innerHTML = `
        <div><strong>點位數：</strong>${measurePts.length} 點</div>
        <div><strong>水平距離：</strong>${horiz.toFixed(1)} m</div>
        <div><strong>3D 表面距離：</strong>${dist3d.toFixed(1)} m</div>
        <div><strong>起訖高差：</strong>${(eEnd - eStart >= 0 ? "+" : "")}${fmtElev(eEnd - eStart)} m</div>
      `;
    } else if (measureMode === "area") {
      if (measurePts.length >= 3) {
        let area = 0, perim = 0;
        const m = measurePts.length;
        for (let i = 0; i < m; i++) {
          const [x0, z0] = measurePts[i];
          const [x1, z1] = measurePts[(i + 1) % m];
          area += x0 * z1 - x1 * z0;
          perim += Math.hypot(x1 - x0, z1 - z0);
        }
        area = Math.abs(area) * 0.5;
        // Translucent polygon fill
        const shape = new THREE.Shape();
        shape.moveTo(measurePts[0][0], -measurePts[0][1]);
        for (let i = 1; i < m; i++) shape.lineTo(measurePts[i][0], -measurePts[i][1]);
        shape.closePath();
        const sGeo = new THREE.ShapeGeometry(shape);
        sGeo.rotateX(-Math.PI / 2);
        const avgY = pts3.reduce((s, v) => s + v.y, 0) / pts3.length;
        const polyMesh = new THREE.Mesh(sGeo, new THREE.MeshBasicMaterial({ color: 0xf59e0b, transparent: true, opacity: 0.28, side: THREE.DoubleSide }));
        polyMesh.position.y = avgY;
        builder.groups.measure.add(polyMesh);

        outEl.innerHTML = `
          <div><strong>多邊形面積：</strong>${Math.round(area).toLocaleString()} m²</div>
          <div><strong>公頃換算：</strong>${(area / 10000).toFixed(3)} ha</div>
          <div><strong>周長：</strong>${perim.toFixed(1)} m（${m} 頂點）</div>
        `;
      } else {
        outEl.textContent = `已選 ${measurePts.length} 點，請再點擊至少 ${3 - measurePts.length} 點構成多邊形。`;
      }
    } else if (measureMode === "profile") {
      if (measurePts.length >= 2) {
        const samples = builder.sampleElevationProfile(measurePts, 48);
        drawProfileCanvas(samples);
        const minE = Math.min(...samples.map((s) => s.elev));
        const maxE = Math.max(...samples.map((s) => s.elev));
        const tot = samples[samples.length - 1].dist;
        outEl.innerHTML = `
          <div><strong>剖面總長：</strong>${tot.toFixed(1)} m（48 取樣點）</div>
          <div><strong>海拔範圍：</strong>${fmtElev(minE)} m ～ ${fmtElev(maxE)} m (TWVD2001)</div>
          <div><strong>最大高差：</strong>${fmtElev(maxE - minE)} m</div>
        `;
      } else {
        outEl.textContent = "已選起點，請再點擊終點（可多點）繪製高程剖面圖。";
      }
    }
  }

  // 9. Info Card & Raycasting
  const raycaster = new THREE.Raycaster();
  const mouse = new THREE.Vector2();

  function showInfoCard(kind, item) {
    selectedItem = { kind, item };
    const card = document.getElementById("info-card");
    const title = document.getElementById("info-title");
    const subtitle = document.getElementById("info-subtitle");
    const desc = document.getElementById("info-desc");
    const specs = document.getElementById("info-specs");

    const x = item.centroid ? item.centroid[0] : item.x !== undefined ? item.x : 0;
    const z = item.centroid ? item.centroid[1] : item.z !== undefined ? item.z : 0;
    const g = builder.localToGeo(x, z);

    title.textContent = item.name;
    subtitle.textContent = item.en || item.zone_label || "屏科大校園景點";
    desc.textContent = item.desc || "國立屏東科技大學 OSM/Overture 空間資料設施。";

    if (kind === "building") {
      const hPrefix = item.height_estimated ? "~" : "";
      const hSrc = item.height_source || "類型預設估計";
      const hConf = item.height_confidence || "低";
      specs.innerHTML = `
        <div class="spec-box"><span class="k">所屬分區</span><span class="v">${item.zone_label}</span></div>
        <div class="spec-box"><span class="k">建物高度／樓層</span><span class="v">${hPrefix}${item.height} m（${item.floors}）</span></div>
        <div class="spec-box full"><span class="k">高度來源／信心等級</span><span class="v">${hSrc}・信心：${hConf}${item.height_estimated ? "（估計值）" : ""}</span></div>
        <div class="spec-box full"><span class="k">TWD97 / TM2 (EPSG:3826)</span><span class="v">E ${g.tm2E.toLocaleString()} m, N ${g.tm2N.toLocaleString()} m</span></div>
        <div class="spec-box"><span class="k">WGS84 座標</span><span class="v">${g.lat.toFixed(6)}°N, ${g.lon.toFixed(6)}°E</span></div>
        <div class="spec-box"><span class="k">高程 (TWVD2001)</span><span class="v">${fmtElev(g.elev)} m</span></div>
      `;
    } else {
      specs.innerHTML = `
        <div class="spec-box"><span class="k">設施類型</span><span class="v">${kind === "water" ? "校園湖泊水域" : kind === "court" ? "戶外運動球場" : kind === "zone" ? "景觀教學園區" : "精選必訪地標"}</span></div>
        <div class="spec-box"><span class="k">高程 (TWVD2001)</span><span class="v">${fmtElev(g.elev)} m</span></div>
        <div class="spec-box full"><span class="k">TWD97 / TM2 (EPSG:3826)</span><span class="v">E ${g.tm2E.toLocaleString()} m, N ${g.tm2N.toLocaleString()} m</span></div>
        <div class="spec-box full"><span class="k">WGS84 座標</span><span class="v">${g.lat.toFixed(6)}°N, ${g.lon.toFixed(6)}°E</span></div>
      `;
    }
    card.classList.add("visible");
  }

  function findNearestLandmarkId(x, z) {
    let bestId = "gate_main", bestD = Infinity;
    Object.entries(DATA.routing.nodes).forEach(([id, n]) => {
      const d = Math.hypot(n.x - x, n.z - z);
      if (d < bestD) { bestD = d; bestId = id; }
    });
    return bestId;
  }

  let pointerDownPos = { x: 0, y: 0 };
  renderer.domElement.addEventListener("pointerdown", (e) => {
    pointerDownPos = { x: e.clientX, y: e.clientY };
    if (currentMode !== "orbit") {
      fpState.dragging = true;
      fpState.lastX = e.clientX;
      fpState.lastY = e.clientY;
    }
  });
  window.addEventListener("pointermove", (e) => {
    if (currentMode !== "orbit" && fpState.dragging) {
      const dx = e.clientX - fpState.lastX;
      const dy = e.clientY - fpState.lastY;
      fpState.lastX = e.clientX;
      fpState.lastY = e.clientY;
      fpState.yaw -= dx * 0.0045;
      fpState.pitch = Math.max(-0.55, Math.min(0.65, fpState.pitch - dy * 0.0035));
    }
  });
  window.addEventListener("pointerup", (e) => {
    fpState.dragging = false;
    if (Math.hypot(e.clientX - pointerDownPos.x, e.clientY - pointerDownPos.y) > 6) return;
    if (e.target !== renderer.domElement) return;
    mouse.x = (e.clientX / window.innerWidth) * 2 - 1;
    mouse.y = -(e.clientY / window.innerHeight) * 2 + 1;
    raycaster.setFromCamera(mouse, camera);

    if (measureMode && builder.terrainMesh) {
      const tHits = raycaster.intersectObject(builder.terrainMesh, false);
      if (tHits.length > 0) handleMeasureClick(tHits[0].point);
      return;
    }

    const hits = raycaster.intersectObjects(builder.clickableMeshes, false);
    if (hits.length > 0) {
      const ud = hits[0].object.userData;
      showInfoCard(ud.kind, ud.data);
    }
  });

  // 10. Populate Sidebar Lists + Empty Search State
  function renderBuildingList(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const listEl = document.getElementById("building-list");
    listEl.innerHTML = "";

    const groups = { gate_vet: [], eco_north: [], central_core: [], sports_dorm: [], south_lake: [] };
    const seen = new Set();
    let totalMatches = 0;

    DATA.buildings.forEach((b) => {
      if (!b.is_campus || !b.is_named || seen.has(b.name)) return;
      seen.add(b.name);
      const hay = `${b.name} ${b.code} ${b.en} ${b.desc} ${b.zone_label}`.toLowerCase();
      if (q && !hay.includes(q)) return;
      if (groups[b.zone]) { groups[b.zone].push(b); totalMatches++; }
    });

    const extras = [
      ...DATA.waters.filter((w) => w.name === "映霞湖" || w.name === "靜思湖").map((w) => ({ kind: "water", item: w, dot: "湖", bg: "#0284c7" })),
      ...DATA.zones_overlay.map((z) => ({ kind: "zone", item: z, dot: "景", bg: "#16a34a" })),
    ].filter((e) => !q || `${e.item.name} ${e.item.en} ${e.item.desc}`.toLowerCase().includes(q));
    totalMatches += extras.length;

    if (totalMatches === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-search";
      empty.innerHTML = `
        <p>查無符合「<strong>${filterText.replace(/</g, "&lt;")}</strong>」的館舍或景點。</p>
        <p style="font-size:14px;color:#cbd5e1;margin:6px 0 12px;">可試試：行政中心、情人坡、映霞湖、靜思湖、獸醫、體育館</p>
        <button type="button" class="secondary-btn" id="btn-clear-search-empty">清除搜尋條件</button>
      `;
      listEl.appendChild(empty);
      document.getElementById("btn-clear-search-empty").addEventListener("click", () => {
        document.getElementById("building-search").value = "";
        document.getElementById("top-search-input").value = "";
        renderBuildingList("");
      });
      return;
    }

    const addGroup = (title, items, fallback) => {
      if (!items.length) return;
      const h = document.createElement("div");
      h.className = "zone-heading";
      h.innerHTML = `<span>${title}</span><span>${items.length}</span>`;
      listEl.appendChild(h);
      items.forEach((b) => {
        const hPre = b.height_estimated ? "~" : "";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "list-item";
        btn.innerHTML = `
          <div class="item-dot" style="background:${b.color || fallback};">${(b.code || "館").slice(0, 2)}</div>
          <div class="item-meta">
            <div class="title">${b.name}</div>
            <div class="sub">${hPre}${b.height}m・${b.height_source}</div>
          </div>
        `;
        btn.addEventListener("click", () => {
          clearRouteVisual();
          flyTo(b.centroid[0], b.centroid[1], 240, 170);
          showInfoCard("building", b);
          closeSidebarIfCompact();
        });
        listEl.appendChild(btn);
      });
    };

    addGroup("大門・獸醫園區", groups.gate_vet, "#d97706");
    addGroup("生態・植物園與收容", groups.eco_north, "#10b981");
    addGroup("核心學院・情人坡", groups.central_core, "#0ea5e9");
    addGroup("體育・人社與宿舍", groups.sports_dorm, "#e11d48");
    addGroup("養殖・牧場與靜思湖", groups.south_lake, "#14b8a6");

    if (extras.length) {
      const h = document.createElement("div");
      h.className = "zone-heading";
      h.innerHTML = `<span>湖泊與特色園區</span><span>${extras.length}</span>`;
      listEl.appendChild(h);
      extras.forEach(({ kind, item, dot, bg }) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "list-item";
        btn.innerHTML = `
          <div class="item-dot" style="background:${bg};">${dot}</div>
          <div class="item-meta">
            <div class="title">${item.name}</div>
            <div class="sub">${item.en}</div>
          </div>
        `;
        btn.addEventListener("click", () => {
          flyTo(item.centroid[0], item.centroid[1], 320, 210);
          showInfoCard(kind, item);
          closeSidebarIfCompact();
        });
        listEl.appendChild(btn);
      });
    }
  }

  function renderHighlightList() {
    const el = document.getElementById("highlight-list");
    el.innerHTML = "";
    DATA.highlights.forEach((hl) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "list-item";
      const bg = hl.type === "highlight" ? "#e11d48" : hl.type === "sports" ? "#0284c7" : hl.type === "nature" ? "#059669" : "#d97706";
      btn.innerHTML = `
        <div class="item-dot" style="background:${bg};">${hl.num}</div>
        <div class="item-meta">
          <div class="title">${hl.name}</div>
          <div class="sub">${hl.en}</div>
        </div>
      `;
      btn.addEventListener("click", () => {
        flyTo(hl.x, hl.z, 260, 175);
        showInfoCard("highlight", hl);
        closeSidebarIfCompact();
      });
      el.appendChild(btn);
    });
  }

  function initRoutingUI() {
    const selFrom = document.getElementById("route-from");
    const selTo = document.getElementById("route-to");
    Object.entries(DATA.routing.nodes).forEach(([id, n]) => {
      selFrom.add(new Option(n.name, id));
      selTo.add(new Option(n.name, id));
    });
    selFrom.value = "gate_main";
    selTo.value = "library";

    document.getElementById("btn-calc-route").addEventListener("click", () => renderRoute(selFrom.value, selTo.value));
    document.getElementById("btn-clear-route").addEventListener("click", clearRouteVisual);

    const presetsEl = document.getElementById("route-presets");
    DATA.presets.forEach((pr) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "secondary-btn";
      btn.textContent = pr.label;
      btn.addEventListener("click", () => {
        selFrom.value = pr.from;
        selTo.value = pr.to;
        renderRoute(pr.from, pr.to);
      });
      presetsEl.appendChild(btn);
    });
  }

  // 11. 2D Satellite Mini-Map (Collapsible on all devices)
  const mmBox = document.getElementById("minimap-box");
  const mmToggle = document.getElementById("btn-toggle-minimap");
  const mmCanvas = document.getElementById("minimap-canvas");
  const mmCtx = mmCanvas.getContext("2d");
  const MM_BOUNDS = { minX: -1135, maxX: 1290, minZ: -920, maxZ: 600 };
  const mmSatImg = new Image();
  let mmSatLoaded = false;
  mmSatImg.onload = () => { mmSatLoaded = true; };
  mmSatImg.src = "assets/maps/npust_satellite.jpg?v=6";

  function setMiniMapOpen(open) {
    mmBox.classList.toggle("minimized", !open);
    mmToggle.textContent = open ? "－" : "＋";
    mmToggle.setAttribute("aria-expanded", String(open));
  }
  setMiniMapOpen(window.innerWidth > 640);
  mmToggle.addEventListener("click", () => setMiniMapOpen(mmBox.classList.contains("minimized")));

  function worldToMM(x, z) {
    return [
      ((x - MM_BOUNDS.minX) / (MM_BOUNDS.maxX - MM_BOUNDS.minX)) * mmCanvas.width,
      ((z - MM_BOUNDS.minZ) / (MM_BOUNDS.maxZ - MM_BOUNDS.minZ)) * mmCanvas.height,
    ];
  }

  function drawMiniMap() {
    if (mmBox.classList.contains("minimized")) return;
    const w = mmCanvas.width, h = mmCanvas.height;
    mmCtx.fillStyle = "#0f172a";
    mmCtx.fillRect(0, 0, w, h);
    if (mmSatLoaded) {
      const sx = ((MM_BOUNDS.minX - TB.min_x) / TB.width) * mmSatImg.width;
      const sy = ((MM_BOUNDS.minZ - TB.min_z) / TB.depth) * mmSatImg.height;
      const sw = ((MM_BOUNDS.maxX - MM_BOUNDS.minX) / TB.width) * mmSatImg.width;
      const sh = ((MM_BOUNDS.maxZ - MM_BOUNDS.minZ) / TB.depth) * mmSatImg.height;
      mmCtx.drawImage(mmSatImg, sx, sy, sw, sh, 0, 0, w, h);
    }
    DATA.buildings.forEach((b) => {
      if (!b.is_campus || !b.is_named) return;
      const [bx, by] = worldToMM(b.centroid[0], b.centroid[1]);
      mmCtx.fillStyle = b.color || "#fbbf24";
      mmCtx.fillRect(bx - 2, by - 2, 4, 4);
    });
    DATA.waters.filter((wt) => wt.name === "映霞湖" || wt.name === "靜思湖").forEach((wt) => {
      const [lx, ly] = worldToMM(wt.centroid[0], wt.centroid[1]);
      mmCtx.fillStyle = "#38bdf8";
      mmCtx.beginPath(); mmCtx.arc(lx, ly, 4.5, 0, Math.PI * 2); mmCtx.fill();
    });
    if (activeRoutePoints && activeRoutePoints.length >= 2) {
      mmCtx.strokeStyle = "#5eead4";
      mmCtx.lineWidth = 2.6;
      mmCtx.beginPath();
      activeRoutePoints.forEach(([rx, rz], idx) => {
        const [mx, my] = worldToMM(rx, rz);
        if (idx === 0) mmCtx.moveTo(mx, my); else mmCtx.lineTo(mx, my);
      });
      mmCtx.stroke();
    }
    const cx = currentMode === "orbit" ? controls.target.x : fpState.x;
    const cz = currentMode === "orbit" ? controls.target.z : fpState.z;
    const [mx, my] = worldToMM(cx, cz);
    mmCtx.fillStyle = "#fbbf24";
    mmCtx.beginPath(); mmCtx.arc(mx, my, 4.8, 0, Math.PI * 2); mmCtx.fill();
    mmCtx.strokeStyle = "#0f172a"; mmCtx.lineWidth = 1.6; mmCtx.stroke();
  }

  mmCanvas.addEventListener("click", (e) => {
    const rect = mmCanvas.getBoundingClientRect();
    const u = (e.clientX - rect.left) / rect.width;
    const v = (e.clientY - rect.top) / rect.height;
    flyTo(MM_BOUNDS.minX + u * (MM_BOUNDS.maxX - MM_BOUNDS.minX), MM_BOUNDS.minZ + v * (MM_BOUNDS.maxZ - MM_BOUNDS.minZ), 340, 230);
  });

  // 12. Terrain Analysis Legend & Dynamic Scale Bar
  function updateTerrainLegend(mode) {
    const box = document.getElementById("terrain-legend");
    if (mode === "satellite") { box.hidden = true; return; }
    box.hidden = false;
    const title = document.getElementById("legend-title");
    const bar = document.getElementById("legend-bar");
    const ticks = document.getElementById("legend-ticks");
    const meta = document.getElementById("legend-meta");
    const ex = builder.demScale.toFixed(1);
    if (mode === "elevation") {
      title.textContent = "高程分帶 (TWVD2001)";
      bar.style.background = "linear-gradient(90deg,#14532d,#22c55e,#eab308,#ea580c,#fef3c7)";
      const minE = fmtElev(DATA.dem.min_elevation);
      const midE = fmtElev((DATA.dem.min_elevation + DATA.dem.max_elevation) * 0.5);
      const maxE = fmtElev(DATA.dem.max_elevation);
      ticks.innerHTML = `<span>${minE} m</span><span>${midE} m</span><span>${maxE} m</span>`;
    } else if (mode === "slope") {
      title.textContent = "坡度分析 (Slope)";
      bar.style.background = "linear-gradient(90deg,#14532d,#22c55e,#eab308,#ea580c)";
      ticks.innerHTML = "<span>0° (平緩)</span><span>15°</span><span>≥32° (陡坡)</span>";
    } else {
      title.textContent = "坡向分析 (Aspect)";
      bar.style.background = "linear-gradient(90deg,#ef4444,#eab308,#22c55e,#38bdf8,#a855f7,#ef4444)";
      ticks.innerHTML = "<span>N 北</span><span>E 東</span><span>S 南</span><span>W 西</span>";
    }
    meta.textContent = `DTM 20m・等高距 5m/10m・誇張 ${ex}x`;
  }

  const scaleLabelEl = document.getElementById("scale-bar-label");
  const scaleLineEl = document.getElementById("scale-bar-line");
  const compassDialEl = document.getElementById("compass-dial");

  function updateScaleAndCompass() {
    // Dynamic Scale Bar at controls.target
    const dist = camera.position.distanceTo(controls.target);
    const vFovRad = (camera.fov * Math.PI) / 180;
    const visibleH = 2 * Math.tan(vFovRad / 2) * Math.max(10, dist);
    const metersPerPx = visibleH / Math.max(1, window.innerHeight);
    const targetM = metersPerPx * 96;
    const steps = [10, 20, 50, 100, 200, 500, 1000, 2000];
    let chosen = steps[0];
    for (const s of steps) { if (s <= targetM * 1.35) chosen = s; }
    const px = Math.max(46, Math.min(130, Math.round(chosen / metersPerPx)));
    scaleLineEl.style.width = `${px}px`;
    scaleLabelEl.textContent = chosen >= 1000 ? `${chosen / 1000} km` : `${chosen} m`;

    // Live Compass rotation (North = -Z)
    let azRad = 0;
    if (currentMode === "orbit") {
      azRad = Math.atan2(camera.position.x - controls.target.x, camera.position.z - controls.target.z);
    } else {
      azRad = -fpState.yaw;
    }
    compassDialEl.style.transform = `rotate(${(azRad * 180) / Math.PI}deg)`;
  }

  // 13. Responsive Sidebar / Bottom Drawer & Synced Top Search
  const sidebarEl = document.getElementById("sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const toggleSidebarBtn = document.getElementById("btn-toggle-sidebar");

  function setSidebarOpen(open) {
    sidebarEl.classList.toggle("collapsed", !open);
    if (toggleSidebarBtn) toggleSidebarBtn.setAttribute("aria-expanded", String(open));
    sidebarBackdrop.hidden = !(open && window.innerWidth <= 640);
  }
  function closeSidebarIfCompact() { if (window.innerWidth <= 768) setSidebarOpen(false); }
  setSidebarOpen(window.innerWidth > 900);

  toggleSidebarBtn.addEventListener("click", () => setSidebarOpen(sidebarEl.classList.contains("collapsed")));
  document.getElementById("btn-mobile-drawer").addEventListener("click", () => setSidebarOpen(sidebarEl.classList.contains("collapsed")));
  document.getElementById("btn-close-sidebar-mobile").addEventListener("click", () => setSidebarOpen(false));
  sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));

  // Sync top search input & sidebar search input
  const topSearch = document.getElementById("top-search-input");
  const sideSearch = document.getElementById("building-search");
  const onSearchInput = (val, fromTop) => {
    if (fromTop) sideSearch.value = val; else topSearch.value = val;
    document.querySelector('.tab-btn[data-tab="buildings"]').click();
    renderBuildingList(val);
    if (fromTop && val.trim().length > 0 && sidebarEl.classList.contains("collapsed")) {
      setSidebarOpen(true);
    }
  };
  topSearch.addEventListener("input", (e) => onSearchInput(e.target.value, true));
  sideSearch.addEventListener("input", (e) => onSearchInput(e.target.value, false));

  // Tabs — auto-clear active route when switching to buildings / measure / gis tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => { b.classList.remove("active"); b.setAttribute("aria-selected", "false"); });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      if (["buildings", "measure", "gis"].includes(btn.dataset.tab)) {
        clearRouteVisual();
      }
    });
  });

  document.getElementById("btn-float-clear-route").addEventListener("click", clearRouteVisual);

  // Measure buttons
  document.querySelectorAll(".measure-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      setMeasureMode(btn.dataset.measure);
      closeSidebarIfCompact();
    });
  });
  document.getElementById("btn-clear-measure").addEventListener("click", clearMeasure);

  // Map Controls
  document.getElementById("btn-compass").addEventListener("click", alignNorth);
  document.getElementById("btn-zoom-in").addEventListener("click", () => zoomCamera(0.75));
  document.getElementById("btn-zoom-out").addEventListener("click", () => zoomCamera(1.33));
  document.getElementById("btn-reset-view").addEventListener("click", () => QUICK_VIEWS.overview());

  // Dialogs
  function wireDialog(dialogEl, openBtns, closeBtns) {
    openBtns.forEach((b) => { if (b) b.addEventListener("click", () => dialogEl.showModal()); });
    closeBtns.forEach((b) => { if (b) b.addEventListener("click", () => dialogEl.close()); });
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e) => {
        const r = dialogEl.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOut = false;
      dialogEl.addEventListener("pointerdown", (e) => { pressedOut = outside(e); });
      dialogEl.addEventListener("pointerup", (e) => { if (pressedOut && outside(e)) dialogEl.close(); });
    }
  }

  const mapDialog = document.getElementById("map-dialog");
  wireDialog(mapDialog, [document.getElementById("btn-open-map"), document.getElementById("btn-mobile-map")], [
    document.getElementById("btn-close-map-x"), document.getElementById("btn-close-map-footer"),
  ]);
  const mapImg = document.getElementById("official-map-img");
  const zoomBtn = document.getElementById("btn-map-zoom");
  zoomBtn.addEventListener("click", () => {
    const z = mapImg.classList.toggle("zoomed");
    zoomBtn.textContent = z ? "🔎 縮回全圖" : "🔍 放大檢視細節";
  });

  const qrDialog = document.getElementById("qr-dialog");
  const qrImg = document.getElementById("qr-img");
  const qrUrlText = document.getElementById("qr-url-text");
  wireDialog(qrDialog, [document.getElementById("btn-open-qr")], [
    document.getElementById("btn-close-qr-x"), document.getElementById("btn-close-qr-footer"),
  ]);
  document.getElementById("btn-open-qr").addEventListener("click", () => {
    qrUrlText.textContent = location.href;
    if (navigator.onLine) {
      qrImg.style.display = "block";
      qrImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=${encodeURIComponent(location.href)}`;
      qrImg.onerror = () => { qrImg.style.display = "none"; };
    } else { qrImg.style.display = "none"; }
  });
  document.getElementById("btn-share-mobile").addEventListener("click", async () => {
    try {
      if (navigator.share) await navigator.share({ title: "屏科大 3D 立體校園導覽", url: location.href });
      else if (navigator.clipboard) { await navigator.clipboard.writeText(location.href); alert("已複製導覽網址！"); }
    } catch (e) {}
  });

  // Info Card
  document.getElementById("btn-close-info").addEventListener("click", () => document.getElementById("info-card").classList.remove("visible"));
  document.getElementById("btn-info-fly").addEventListener("click", () => {
    if (!selectedItem) return;
    const it = selectedItem.item;
    flyTo(it.centroid ? it.centroid[0] : it.x, it.centroid ? it.centroid[1] : it.z, 200, 130);
  });
  document.getElementById("btn-info-route").addEventListener("click", () => {
    if (!selectedItem) return;
    const it = selectedItem.item;
    const destId = findNearestLandmarkId(it.centroid ? it.centroid[0] : it.x, it.centroid ? it.centroid[1] : it.z);
    document.getElementById("route-to").value = destId;
    document.querySelector('.tab-btn[data-tab="routing"]').click();
    renderRoute(document.getElementById("route-from").value, destId);
  });

  // Bottom Bar & Lighting / GIS Controls
  document.querySelectorAll(".mode-btn[data-mode]").forEach((btn) => btn.addEventListener("click", () => setMode(btn.dataset.mode)));
  document.querySelectorAll(".mode-btn[data-view]").forEach((btn) => btn.addEventListener("click", () => { const fn = QUICK_VIEWS[btn.dataset.view]; if (fn) fn(); }));
  document.getElementById("btn-auto-tour").addEventListener("click", () => { if (autoTourActive) stopAutoTour(); else startAutoTour(); });
  document.getElementById("btn-start-auto-tour").addEventListener("click", startAutoTour);

  document.querySelectorAll(".lighting-btn").forEach((btn) => btn.addEventListener("click", () => setLighting(btn.dataset.light)));
  document.getElementById("terrain-mode-select").addEventListener("change", (e) => {
    builder.setTerrainMode(e.target.value);
    updateTerrainLegend(e.target.value);
  });
  document.getElementById("lyr-bld-sat").addEventListener("change", (e) => builder.setBuildingSatelliteTexture(e.target.checked));
  document.getElementById("dem-scale-slider").addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    document.getElementById("dem-scale-val").textContent = `${val.toFixed(1)}x`;
    const metaEx = document.getElementById("meta-exag");
    if (metaEx) metaEx.textContent = `${val.toFixed(1)}x`;
    builder.updateDemScale(val);
    updateTerrainLegend(builder.terrainMode);
    if (activeRoutePair) renderRoute(activeRoutePair[0], activeRoutePair[1], false);
  });

  const layerMap = {
    "lyr-contour-lines": "contourLines",
    "lyr-contours": "contours",
    "lyr-campus": "campus",
    "lyr-context": "context",
    "lyr-trees": "trees",
    "lyr-waters": "waters",
    "lyr-lawns": "lawnsCourts",
    "lyr-labels": "labels",
    "lyr-highlights": "highlights",
    "lyr-traffic": "traffic",
    "lyr-poi": "poi",
  };
  Object.entries(layerMap).forEach(([elId, grpKey]) => {
    const el = document.getElementById(elId);
    if (el) el.addEventListener("change", (e) => { builder.groups[grpKey].visible = e.target.checked; });
  });

  // PWA Service Worker & Offline Banner
  const offlineBanner = document.getElementById("offline-banner");
  const syncOnlineState = () => { if (offlineBanner) offlineBanner.hidden = navigator.onLine; };
  window.addEventListener("online", syncOnlineState);
  window.addEventListener("offline", syncOnlineState);
  syncOnlineState();
  if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost" || location.hostname === "127.0.0.1")) {
    window.addEventListener("load", () => { navigator.serviceWorker.register("./sw.js").catch(() => {}); });
  }

  // Keyboard & Virtual D-Pad
  window.addEventListener("keydown", (e) => { fpState.keys[e.code] = true; });
  window.addEventListener("keyup", (e) => { fpState.keys[e.code] = false; });
  document.querySelectorAll(".dpad-btn").forEach((btn) => {
    const dir = btn.dataset.dir;
    const setKey = (on) => {
      if (dir === "forward") fpState.keys.KeyW = on;
      if (dir === "backward") fpState.keys.KeyS = on;
      if (dir === "left") fpState.keys.ArrowLeft = on;
      if (dir === "right") fpState.keys.ArrowRight = on;
    };
    btn.addEventListener("pointerdown", () => setKey(true));
    btn.addEventListener("pointerup", () => setKey(false));
    btn.addEventListener("pointerleave", () => setKey(false));
  });

  window.addEventListener("resize", () => {
    camera.aspect = window.innerWidth / window.innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight);
    if (window.innerWidth > 640) {
      sidebarBackdrop.hidden = true;
    } else {
      setMiniMapOpen(false);
    }
  });

  // Initialize Lists
  renderBuildingList();
  renderHighlightList();
  initRoutingUI();
  setTimeout(() => document.getElementById("loading-screen").classList.add("hidden"), 400);

  // Verification / Debug API
  window.npustApp = {
    flyTo, setMode, setLighting, renderRoute, clearRouteVisual, setSidebarOpen, setMiniMapOpen, setMeasureMode,
    setWalkPose: (x, z, yaw, pitch = -0.02) => { fpState.x = x; fpState.z = z; fpState.yaw = yaw; fpState.pitch = pitch; },
    setTerrainMode: (m) => { document.getElementById("terrain-mode-select").value = m; builder.setTerrainMode(m); updateTerrainLegend(m); },
    openMap: () => mapDialog.showModal(),
    closeMap: () => mapDialog.close(),
    showSampleBuilding: (name = "行政中心") => {
      const b = DATA.buildings.find((x) => x.name === name) || DATA.buildings[0];
      flyTo(b.centroid[0], b.centroid[1], 240, 150, 0);
      showInfoCard("building", b);
    },
    runSampleProfile: () => {
      document.querySelector('.tab-btn[data-tab="measure"]').click();
      setMeasureMode("profile");
      handleMeasureClick({ x: -1085, z: 162 });
      handleMeasureClick({ x: 355, z: -88 });
      handleMeasureClick({ x: 902, z: 445 });
    },
    localToGeo: (x, z) => builder.localToGeo(x, z),
    stats: DATA.meta.stats,
  };

  // 14. Main Render Loop
  const clock = new THREE.Clock();
  const telTm2 = document.getElementById("tel-tm2");
  const telCoord = document.getElementById("tel-coord");
  const telElev = document.getElementById("tel-elev");

  function animate() {
    requestAnimationFrame(animate);
    const dt = Math.min(0.05, clock.getDelta());
    const elapsed = clock.getElapsedTime();

    TWEEN.update();
    builder.updateAnimations(dt, elapsed);

    if (activeRouteCurve && routeBeacon) {
      routeBeaconT = (routeBeaconT + dt * 0.12) % 1;
      routeBeacon.position.copy(activeRouteCurve.getPointAt(routeBeaconT));
    }

    if (autoTourActive && tourWaypoints.length > 1) {
      autoTourT = (autoTourT + dt * 0.018) % 1;
      const totalSeg = tourWaypoints.length - 1;
      const segF = autoTourT * totalSeg;
      const idx = Math.min(totalSeg - 1, Math.floor(segF));
      const frac = segF - idx;
      const [x0, z0] = tourWaypoints[idx];
      const [x1, z1] = tourWaypoints[idx + 1];
      const cx = x0 + (x1 - x0) * frac;
      const cz = z0 + (z1 - z0) * frac;
      const cy = getWalkSurfaceY(cx, cz);
      camera.position.lerp(new THREE.Vector3(cx + 125, cy + 105, cz + 150), 0.045);
      controls.target.lerp(new THREE.Vector3(cx, cy + 8, cz), 0.07);
      controls.update();
    } else if (currentMode === "orbit") {
      controls.update();
    } else {
      const baseSpeed = currentMode === "bike" ? 62 : 24;
      const speed = baseSpeed * (fpState.keys.ShiftLeft || fpState.keys.ShiftRight ? 1.8 : 1.0);
      const turnSpeed = 1.9;
      if (fpState.keys.ArrowLeft || fpState.keys.KeyQ) fpState.yaw += turnSpeed * dt;
      if (fpState.keys.ArrowRight || fpState.keys.KeyE) fpState.yaw -= turnSpeed * dt;

      const fwdX = -Math.sin(fpState.yaw), fwdZ = -Math.cos(fpState.yaw);
      const rightX = Math.cos(fpState.yaw), rightZ = -Math.sin(fpState.yaw);
      let moving = false;
      if (fpState.keys.KeyW || fpState.keys.ArrowUp) { fpState.x += fwdX * speed * dt; fpState.z += fwdZ * speed * dt; moving = true; }
      if (fpState.keys.KeyS || fpState.keys.ArrowDown) { fpState.x -= fwdX * speed * dt; fpState.z -= fwdZ * speed * dt; moving = true; }
      if (fpState.keys.KeyA) { fpState.x -= rightX * speed * 0.7 * dt; fpState.z -= rightZ * speed * 0.7 * dt; moving = true; }
      if (fpState.keys.KeyD) { fpState.x += rightX * speed * 0.7 * dt; fpState.z += rightZ * speed * 0.7 * dt; moving = true; }

      fpState.x = Math.max(-1125, Math.min(1350, fpState.x));
      fpState.z = Math.max(-950, Math.min(750, fpState.z));
      if (moving) fpState.bob += dt * (currentMode === "bike" ? 9 : 11);
      const eyeH = (currentMode === "bike" ? 2.3 : 1.8) + (moving ? Math.sin(fpState.bob) * 0.14 : 0);
      const surfY = getWalkSurfaceY(fpState.x, fpState.z);
      camera.position.set(fpState.x, surfY + eyeH, fpState.z);
      camera.lookAt(fpState.x + fwdX * 30, surfY + eyeH + Math.sin(fpState.pitch) * 30, fpState.z + fwdZ * 30);
    }

    const focusX = currentMode === "orbit" ? controls.target.x : fpState.x;
    const focusZ = currentMode === "orbit" ? controls.target.z : fpState.z;
    const geo = builder.localToGeo(focusX, focusZ);
    telTm2.textContent = `E ${geo.tm2E.toLocaleString()}, N ${geo.tm2N.toLocaleString()}`;
    telCoord.textContent = `${geo.lat.toFixed(6)}°N, ${geo.lon.toFixed(6)}°E`;
    telElev.textContent = `${fmtElev(geo.elev)} m`;

    updateScaleAndCompass();
    drawMiniMap();
    renderer.render(scene, camera);
  }

  animate();
})();
