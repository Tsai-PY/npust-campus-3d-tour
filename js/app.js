/* NPUST (國立屏東科技大學) 3D GIS Campus Tour — Interactive Controller
 * Modes: Orbit Aerial | First-Person Walk | Campus Bike | Auto Guided Tour (20 Stops)
 * Features: Dijkstra Shortest-Path Routing, BlenderGIS Terrain Analysis, Day/Sunset/Night,
 *           2D Satellite Mini-Map, Responsive Native iOS PWA Controls, Official Map Lightbox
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

  // Walk / Bike First-Person State (starts inside Shoubi Gate facing east along 學府路)
  const fpState = {
    x: -1020,
    z: 162,
    yaw: -Math.PI / 2,
    pitch: -0.02,
    bob: 0,
    keys: {},
    dragging: false,
    lastX: 0,
    lastY: 0,
  };

  // Auto-Tour Smooth Waypoints (20 NPUST highlights)
  const tourWaypoints = (DATA.highlights || []).map((h) => [h.x, h.z]);

  function getWalkSurfaceY(x, z) {
    return builder.getTerrainY(x, z);
  }

  // 4. Camera Fly-To & Quick Views
  function flyTo(tx, tz, dist = 260, elev = 190, duration = 900) {
    if (currentMode !== "orbit") setMode("orbit");
    stopAutoTour();
    const ty = builder.getTerrainY(tx, tz) + 10;
    new TWEEN.Tween(camera.position)
      .to({ x: tx + dist * 0.42, y: ty + elev, z: tz + dist * 0.88 }, duration)
      .easing(TWEEN.Easing.Cubic.InOut)
      .start();
    new TWEEN.Tween(controls.target)
      .to({ x: tx, y: ty, z: tz }, duration)
      .easing(TWEEN.Easing.Cubic.InOut)
      .start();
  }

  const QUICK_VIEWS = {
    overview: () => flyTo(110, -210, 960, 680),
    gate: () => flyTo(-760, 90, 420, 260),
    slope: () => flyTo(175, -135, 360, 210),
    yingxia: () => flyTo(-195, -560, 360, 240),
    sports: () => flyTo(845, -370, 430, 280),
    jingsih: () => flyTo(895, 425, 360, 220),
  };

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

  // 6. Day / Sunset / Night Lighting
  function setLighting(mode) {
    document.querySelectorAll(".lighting-btn").forEach((b) => {
      const active = b.dataset.light === mode;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    });
    if (mode === "day") {
      scene.background.setHex(0x87ceeb);
      scene.fog.color.setHex(0x9ec5e6);
      scene.fog.density = 0.00024;
      sunLight.color.setHex(0xfffbeb);
      sunLight.intensity = 1.25;
      sunLight.position.set(620, 880, 520);
      hemiLight.color.setHex(0xdbeafe);
      hemiLight.groundColor.setHex(0x3f6212);
      hemiLight.intensity = 0.78;
      builder.setNightTextures(false);
      if (builder.horizonSkirt) builder.horizonSkirt.material.color.setHex(0x3b5c49);
    } else if (mode === "sunset") {
      scene.background.setHex(0xf97316);
      scene.fog.color.setHex(0xfb923c);
      scene.fog.density = 0.00032;
      sunLight.color.setHex(0xfdba74);
      sunLight.intensity = 1.48;
      sunLight.position.set(-960, 220, 380);
      hemiLight.color.setHex(0xfed7aa);
      hemiLight.groundColor.setHex(0x431407);
      hemiLight.intensity = 0.62;
      builder.setNightTextures(false);
      if (builder.horizonSkirt) builder.horizonSkirt.material.color.setHex(0x523420);
    } else {
      scene.background.setHex(0x020617);
      scene.fog.color.setHex(0x0f172a);
      scene.fog.density = 0.00038;
      sunLight.color.setHex(0x60a5fa);
      sunLight.intensity = 0.45;
      sunLight.position.set(-320, 680, -340);
      hemiLight.color.setHex(0x1e3a8a);
      hemiLight.groundColor.setHex(0x020617);
      hemiLight.intensity = 0.36;
      builder.setNightTextures(true);
    }
  }

  // 7. Dijkstra Campus Shortest-Path Routing
  function buildGraph() {
    const adj = {};
    const nodes = DATA.routing.nodes;
    Object.keys(nodes).forEach((id) => (adj[id] = []));
    DATA.routing.edges.forEach(([a, b]) => {
      if (!nodes[a] || !nodes[b]) return;
      const w = Math.hypot(nodes[a].x - nodes[b].x, nodes[a].z - nodes[b].z);
      adj[a].push({ to: b, w });
      adj[b].push({ to: a, w });
    });
    return adj;
  }
  const graphAdj = buildGraph();

  function findShortestPath(startId, endId) {
    if (startId === endId) return { path: [startId], dist: 0 };
    const dist = {};
    const prev = {};
    const visited = new Set();
    Object.keys(graphAdj).forEach((k) => (dist[k] = Infinity));
    dist[startId] = 0;

    while (true) {
      let u = null;
      let best = Infinity;
      for (const k of Object.keys(dist)) {
        if (!visited.has(k) && dist[k] < best) { best = dist[k]; u = k; }
      }
      if (!u || u === endId) break;
      visited.add(u);
      for (const edge of graphAdj[u]) {
        const alt = dist[u] + edge.w;
        if (alt < dist[edge.to]) { dist[edge.to] = alt; prev[edge.to] = u; }
      }
    }
    if (dist[endId] === Infinity) return null;
    const path = [];
    let cur = endId;
    while (cur) { path.unshift(cur); cur = prev[cur]; }
    return { path, dist: dist[endId] };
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
  }

  function renderRoute(startId, endId, shouldFly = true) {
    clearRouteVisual();
    const res = findShortestPath(startId, endId);
    if (!res || res.path.length < 2) return;

    activeRoutePair = [startId, endId];
    const nodes = DATA.routing.nodes;
    activeRoutePoints = res.path.map((id) => [nodes[id].x, nodes[id].z]);
    const pts3 = res.path.map((id) => {
      const n = nodes[id];
      return new THREE.Vector3(n.x, getWalkSurfaceY(n.x, n.z) + 5.5, n.z);
    });

    const curve = new THREE.CatmullRomCurve3(pts3);
    const tubeGeo = new THREE.TubeGeometry(curve, res.path.length * 16, 3.2, 8, false);
    const tubeMat = new THREE.MeshStandardMaterial({
      color: 0x2dd4bf, emissive: 0x0d9488, emissiveIntensity: 0.9, roughness: 0.25,
    });
    builder.groups.route.add(new THREE.Mesh(tubeGeo, tubeMat));

    const makePin = (pos, color) => {
      const pin = new THREE.Mesh(
        new THREE.ConeGeometry(7.0, 18.0, 12),
        new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.45 })
      );
      pin.rotation.x = Math.PI;
      pin.position.set(pos.x, pos.y + 12, pos.z);
      builder.groups.route.add(pin);
    };
    makePin(pts3[0], 0x22c55e);
    makePin(pts3[pts3.length - 1], 0xf43f5e);

    routeBeacon = new THREE.Mesh(
      new THREE.SphereGeometry(5.6, 14, 14),
      new THREE.MeshBasicMaterial({ color: 0xfef08a })
    );
    builder.groups.route.add(routeBeacon);
    activeRouteCurve = curve;
    routeBeaconT = 0;

    const meters = Math.round(res.dist);
    const walkMin = Math.max(1, Math.ceil(meters / 75));
    const bikeMin = Math.max(1, Math.ceil(meters / 210));
    const summaryEl = document.getElementById("route-summary");
    summaryEl.hidden = false;
    summaryEl.innerHTML = `
      <div><strong>最短距離：</strong>${meters} 公尺</div>
      <div><strong>步行約 ${walkMin} 分鐘</strong> ・ <strong>單車約 ${bikeMin} 分鐘</strong></div>
      <div style="margin-top:4px;font-size:13px;color:#e2e8f0;"><strong>途經：</strong>${res.path.map((id) => nodes[id].name.split("（")[0]).join(" → ")}</div>
    `;

    if (shouldFly) {
      const mid = pts3[Math.floor(pts3.length / 2)];
      flyTo(mid.x, mid.z, Math.max(360, meters * 0.65), Math.max(240, meters * 0.46));
      closeSidebarIfCompact();
    }
  }

  // 8. Info Card & Raycasting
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
    const geo = builder.localToLatLon(x, z);
    const elev = builder.getRawElevation(x, z).toFixed(1);

    title.textContent = item.name;
    subtitle.textContent = item.en || item.zone_label || "屏科大校園景點";
    desc.textContent = item.desc || "國立屏東科技大學實測地理空間設施。";

    if (kind === "building") {
      specs.innerHTML = `
        <div class="spec-box"><span class="k">所屬分區</span><span class="v">${item.zone_label}</span></div>
        <div class="spec-box"><span class="k">樓層／高度</span><span class="v">${item.floors} (${item.height}m)</span></div>
        <div class="spec-box"><span class="k">WGS84 座標</span><span class="v">${geo.lat.toFixed(4)}°N, ${geo.lon.toFixed(4)}°E</span></div>
        <div class="spec-box"><span class="k">DTM 海拔 / 圖資</span><span class="v">${elev} m (${item.source || "OSM"})</span></div>
      `;
    } else {
      specs.innerHTML = `
        <div class="spec-box"><span class="k">設施類型</span><span class="v">${kind === "water" ? "校園湖泊水域" : kind === "court" ? "戶外運動球場" : kind === "zone" ? "景觀教學園區" : "精選必訪地標"}</span></div>
        <div class="spec-box"><span class="k">DTM 2024 海拔</span><span class="v">${elev} m</span></div>
        <div class="spec-box"><span class="k">緯度 (N)</span><span class="v">${geo.lat.toFixed(5)}°</span></div>
        <div class="spec-box"><span class="k">經度 (E)</span><span class="v">${geo.lon.toFixed(5)}°</span></div>
      `;
    }
    card.classList.add("visible");
  }

  function findNearestRoutingNode(x, z) {
    let bestId = "gate_main";
    let bestD = Infinity;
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
    const hits = raycaster.intersectObjects(builder.clickableMeshes, false);
    if (hits.length > 0) {
      const ud = hits[0].object.userData;
      showInfoCard(ud.kind, ud.data);
    }
  });

  // 9. Populate Sidebar Lists
  function renderBuildingList(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const listEl = document.getElementById("building-list");
    listEl.innerHTML = "";

    const groups = {
      gate_vet: [],
      eco_north: [],
      central_core: [],
      sports_dorm: [],
      south_lake: [],
    };
    const seen = new Set();
    DATA.buildings.forEach((b) => {
      if (!b.is_campus || !b.is_named || seen.has(b.name)) return;
      seen.add(b.name);
      const hay = `${b.name} ${b.code} ${b.en} ${b.desc} ${b.zone_label}`.toLowerCase();
      if (q && !hay.includes(q)) return;
      if (groups[b.zone]) groups[b.zone].push(b);
    });

    const addGroup = (title, items, fallback) => {
      if (!items.length) return;
      const h = document.createElement("div");
      h.className = "zone-heading";
      h.innerHTML = `<span>${title}</span><span>${items.length}</span>`;
      listEl.appendChild(h);
      items.forEach((b) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "list-item";
        btn.innerHTML = `
          <div class="item-dot" style="background:${b.color || fallback};">${(b.code || "館").slice(0, 2)}</div>
          <div class="item-meta">
            <div class="title">${b.name}</div>
            <div class="sub">${b.floors}・${b.en}</div>
          </div>
        `;
        btn.addEventListener("click", () => {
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

    // Lakes & Scenic Zones in search
    const extras = [
      ...DATA.waters.filter((w) => w.name === "映霞湖" || w.name === "靜思湖").map((w) => ({ kind: "water", item: w, dot: "湖", bg: "#0284c7" })),
      ...DATA.zones_overlay.map((z) => ({ kind: "zone", item: z, dot: "景", bg: "#16a34a" })),
    ].filter((e) => !q || `${e.item.name} ${e.item.en} ${e.item.desc}`.toLowerCase().includes(q));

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

    document.getElementById("btn-calc-route").addEventListener("click", () => {
      renderRoute(selFrom.value, selTo.value);
    });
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

  // 10. 2D Satellite Mini-Map
  const mmCanvas = document.getElementById("minimap-canvas");
  const mmCtx = mmCanvas.getContext("2d");
  const MM_BOUNDS = { minX: -1135, maxX: 1290, minZ: -920, maxZ: 600 };
  const mmSatImg = new Image();
  let mmSatLoaded = false;
  mmSatImg.onload = () => { mmSatLoaded = true; };
  mmSatImg.src = "assets/maps/npust_satellite.jpg?v=6";

  function worldToMM(x, z) {
    return [
      ((x - MM_BOUNDS.minX) / (MM_BOUNDS.maxX - MM_BOUNDS.minX)) * mmCanvas.width,
      ((z - MM_BOUNDS.minZ) / (MM_BOUNDS.maxZ - MM_BOUNDS.minZ)) * mmCanvas.height,
    ];
  }

  function drawMiniMap() {
    if (window.innerWidth <= 640) return;
    const w = mmCanvas.width;
    const h = mmCanvas.height;
    mmCtx.fillStyle = "#0f172a";
    mmCtx.fillRect(0, 0, w, h);

    if (mmSatLoaded) {
      const sx = ((MM_BOUNDS.minX - TB.min_x) / TB.width) * mmSatImg.width;
      const sy = ((MM_BOUNDS.minZ - TB.min_z) / TB.depth) * mmSatImg.height;
      const sw = ((MM_BOUNDS.maxX - MM_BOUNDS.minX) / TB.width) * mmSatImg.width;
      const sh = ((MM_BOUNDS.maxZ - MM_BOUNDS.minZ) / TB.depth) * mmSatImg.height;
      mmCtx.drawImage(mmSatImg, sx, sy, sw, sh, 0, 0, w, h);
    }

    // Named campus buildings
    DATA.buildings.forEach((b) => {
      if (!b.is_campus || !b.is_named) return;
      const [bx, by] = worldToMM(b.centroid[0], b.centroid[1]);
      mmCtx.fillStyle = b.color || "#fbbf24";
      mmCtx.fillRect(bx - 2, by - 2, 4, 4);
    });

    // Lakes
    DATA.waters.filter((wt) => wt.name === "映霞湖" || wt.name === "靜思湖").forEach((wt) => {
      const [lx, ly] = worldToMM(wt.centroid[0], wt.centroid[1]);
      mmCtx.fillStyle = "#38bdf8";
      mmCtx.beginPath(); mmCtx.arc(lx, ly, 4.5, 0, Math.PI * 2); mmCtx.fill();
    });

    // Active route
    if (activeRoutePoints && activeRoutePoints.length >= 2) {
      mmCtx.strokeStyle = "#5eead4";
      mmCtx.lineWidth = 2.5;
      mmCtx.beginPath();
      activeRoutePoints.forEach(([rx, rz], idx) => {
        const [mx, my] = worldToMM(rx, rz);
        if (idx === 0) mmCtx.moveTo(mx, my);
        else mmCtx.lineTo(mx, my);
      });
      mmCtx.stroke();
    }

    // Camera / Walker dot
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
    const wx = MM_BOUNDS.minX + u * (MM_BOUNDS.maxX - MM_BOUNDS.minX);
    const wz = MM_BOUNDS.minZ + v * (MM_BOUNDS.maxZ - MM_BOUNDS.minZ);
    flyTo(wx, wz, 340, 230);
  });

  // 11. Responsive Sidebar Open/Close State
  const sidebarEl = document.getElementById("sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const toggleSidebarBtn = document.getElementById("btn-toggle-sidebar");

  function setSidebarOpen(open) {
    sidebarEl.classList.toggle("collapsed", !open);
    toggleSidebarBtn.setAttribute("aria-expanded", String(open));
    if (window.innerWidth <= 640) {
      sidebarBackdrop.hidden = !open;
    } else {
      sidebarBackdrop.hidden = true;
    }
  }

  function closeSidebarIfCompact() {
    if (window.innerWidth <= 768) {
      setSidebarOpen(false);
    }
  }

  // Default state: collapsed on phone & iPad portrait, open on iPad landscape & laptop
  setSidebarOpen(window.innerWidth > 900);

  toggleSidebarBtn.addEventListener("click", () => {
    setSidebarOpen(sidebarEl.classList.contains("collapsed"));
  });
  document.getElementById("btn-close-sidebar-mobile").addEventListener("click", () => setSidebarOpen(false));
  sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.remove("active");
        b.setAttribute("aria-selected", "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  document.getElementById("building-search").addEventListener("input", (e) => renderBuildingList(e.target.value));

  // Light-dismiss dialog helper (Modern Web Guidance)
  function wireDialog(dialogEl, openBtn, closeBtns) {
    if (openBtn) openBtn.addEventListener("click", () => dialogEl.showModal());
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
  wireDialog(mapDialog, document.getElementById("btn-open-map"), [
    document.getElementById("btn-close-map-x"),
    document.getElementById("btn-close-map-footer"),
  ]);
  const mapImg = document.getElementById("official-map-img");
  const zoomBtn = document.getElementById("btn-map-zoom");
  zoomBtn.addEventListener("click", () => {
    const z = mapImg.classList.toggle("zoomed");
    zoomBtn.textContent = z ? "🔎 縮回全圖" : "🔍 放大檢視細節";
  });

  // QR Share (Laptop/iPad) vs Direct Share Button (Phone)
  const qrDialog = document.getElementById("qr-dialog");
  const qrImg = document.getElementById("qr-img");
  const qrUrlText = document.getElementById("qr-url-text");
  wireDialog(qrDialog, document.getElementById("btn-open-qr"), [
    document.getElementById("btn-close-qr-x"),
    document.getElementById("btn-close-qr-footer"),
  ]);
  document.getElementById("btn-open-qr").addEventListener("click", () => {
    const url = location.href;
    qrUrlText.textContent = url;
    if (navigator.onLine) {
      qrImg.style.display = "block";
      qrImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=${encodeURIComponent(url)}`;
      qrImg.onerror = () => { qrImg.style.display = "none"; };
    } else {
      qrImg.style.display = "none";
    }
  });
  document.getElementById("btn-share-mobile").addEventListener("click", async () => {
    const shareData = { title: "屏科大 NPUST 3D 立體校園導覽", text: "探索屏科大 3D 校園、情人坡、映霞湖與靜思湖！", url: location.href };
    try {
      if (navigator.share) await navigator.share(shareData);
      else if (navigator.clipboard) {
        await navigator.clipboard.writeText(location.href);
        alert("已複製導覽網址！");
      }
    } catch (e) {}
  });

  // Info Card Buttons
  document.getElementById("btn-close-info").addEventListener("click", () => {
    document.getElementById("info-card").classList.remove("visible");
  });
  document.getElementById("btn-info-fly").addEventListener("click", () => {
    if (!selectedItem) return;
    const it = selectedItem.item;
    const x = it.centroid ? it.centroid[0] : it.x;
    const z = it.centroid ? it.centroid[1] : it.z;
    flyTo(x, z, 200, 130);
  });
  document.getElementById("btn-info-route").addEventListener("click", () => {
    if (!selectedItem) return;
    const it = selectedItem.item;
    const x = it.centroid ? it.centroid[0] : it.x;
    const z = it.centroid ? it.centroid[1] : it.z;
    const destId = findNearestRoutingNode(x, z);
    document.getElementById("route-to").value = destId;
    document.querySelector('.tab-btn[data-tab="routing"]').click();
    renderRoute(document.getElementById("route-from").value, destId);
  });

  // Bottom Bar Mode & Quick Views
  document.querySelectorAll(".mode-btn[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  });
  document.querySelectorAll(".mode-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const fn = QUICK_VIEWS[btn.dataset.view];
      if (fn) fn();
    });
  });
  document.getElementById("btn-auto-tour").addEventListener("click", () => {
    if (autoTourActive) stopAutoTour();
    else startAutoTour();
  });
  document.getElementById("btn-start-auto-tour").addEventListener("click", startAutoTour);

  // Lighting, Terrain Analysis Mode & DEM Scale
  document.querySelectorAll(".lighting-btn").forEach((btn) => {
    btn.addEventListener("click", () => setLighting(btn.dataset.light));
  });
  document.getElementById("terrain-mode-select").addEventListener("change", (e) => {
    builder.setTerrainMode(e.target.value);
  });
  document.getElementById("lyr-bld-sat").addEventListener("change", (e) => {
    builder.setBuildingSatelliteTexture(e.target.checked);
  });
  document.getElementById("dem-scale-slider").addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    document.getElementById("dem-scale-val").textContent = `${val.toFixed(1)}x`;
    builder.updateDemScale(val);
    if (activeRoutePair) renderRoute(activeRoutePair[0], activeRoutePair[1], false);
  });

  const layerMap = {
    "lyr-campus": "campus",
    "lyr-context": "context",
    "lyr-trees": "trees",
    "lyr-contours": "contours",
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
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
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
    if (window.innerWidth > 640) sidebarBackdrop.hidden = true;
  });

  // Initialize UI Lists
  renderBuildingList();
  renderHighlightList();
  initRoutingUI();

  setTimeout(() => {
    document.getElementById("loading-screen").classList.add("hidden");
  }, 420);

  // Expose helper for programmatic inspection & testing
  window.npustApp = {
    flyTo, setMode, setLighting, renderRoute, clearRouteVisual, setSidebarOpen,
    setWalkPose: (x, z, yaw, pitch = -0.02) => {
      fpState.x = x; fpState.z = z; fpState.yaw = yaw; fpState.pitch = pitch;
    },
    setTerrainMode: (m) => { document.getElementById("terrain-mode-select").value = m; builder.setTerrainMode(m); },
    openMap: () => mapDialog.showModal(),
    closeMap: () => mapDialog.close(),
    showSampleBuilding: () => {
      const b = DATA.buildings.find((x) => x.name === "行政中心") || DATA.buildings[0];
      flyTo(b.centroid[0], b.centroid[1], 240, 150, 0);
      showInfoCard("building", b);
    },
    stats: DATA.meta.stats,
  };

  // 12. Main Render Loop
  const clock = new THREE.Clock();
  const telCoord = document.getElementById("tel-coord");
  const telElev = document.getElementById("tel-elev");

  function animate() {
    requestAnimationFrame(animate);
    const dt = Math.min(0.05, clock.getDelta());
    const elapsed = clock.getElapsedTime();

    TWEEN.update();
    builder.updateAnimations(dt, elapsed);

    if (activeRouteCurve && routeBeacon) {
      routeBeaconT = (routeBeaconT + dt * 0.14) % 1;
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

      const fwdX = -Math.sin(fpState.yaw);
      const fwdZ = -Math.cos(fpState.yaw);
      const rightX = Math.cos(fpState.yaw);
      const rightZ = -Math.sin(fpState.yaw);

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
    const ll = builder.localToLatLon(focusX, focusZ);
    telCoord.textContent = `${ll.lat.toFixed(4)}°N, ${ll.lon.toFixed(4)}°E`;
    telElev.textContent = `${builder.getRawElevation(focusX, focusZ).toFixed(1)} m`;

    drawMiniMap();
    renderer.render(scene, camera);
  }

  animate();
})();
