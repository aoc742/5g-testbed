// ============================================================================
// app.js — NTPF 5G Network Topology & Position Mission-Control Application
// ============================================================================

import {
  TacticalMapCanvas,
  INTERFACE_STYLES,
  inferLinkPlane,
  formatDistance,
} from './mapCanvas.js';
import { TopologyGraphCanvas } from './graphCanvas.js';

// ----------------------------------------------------------------------------
// Utility Helpers
// ----------------------------------------------------------------------------

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtNum(val, decimals = 2, suffix = '') {
  if (val == null || Number.isNaN(Number(val))) return '--';
  return `${Number(val).toFixed(decimals)}${suffix}`;
}

function fmtCoord(val, decimals = 6) {
  if (val == null || Number.isNaN(Number(val))) return '--';
  return `${Number(val).toFixed(decimals)}°`;
}

function fmtTime(ts) {
  try {
    const d = ts ? new Date(ts) : new Date();
    if (Number.isNaN(d.getTime())) return String(ts || '--');
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const ss = String(d.getSeconds()).padStart(2, '0');
    const ms = String(d.getMilliseconds()).padStart(3, '0');
    return `${hh}:${mm}:${ss}.${ms}`;
  } catch {
    return '--';
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail || body.message || detail;
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  if (res.status === 204) return null;
  return res.json();
}

// ----------------------------------------------------------------------------
// Application State
// ----------------------------------------------------------------------------

const state = {
  revision: 0,
  snapshot: {
    revision: 0,
    generated_at: null,
    nf_instance_id: null,
    plmn: null,
    scenario: null,
    nrf_status: null,
    platforms: [],
    nodes: [],
    cells: [],
    links: [],
    iab_routes: [],
    geofences: [],
    summary: {},
  },
  nodesById: new Map(),
  platformsById: new Map(),
  cellsById: new Map(),
  linksById: new Map(),
  routesById: new Map(),
  geofencesById: new Map(),

  trails: new Map(), // node_id -> [{ lat, lon, alt_m, timestamp }]

  scenarios: [],
  activeScenario: '',
  simRunning: false,
  simSpeed: 1,

  filters: {
    layers: new Set(['CORE', 'CU', 'DU', 'RU', 'UE']),
    planes: new Set(['CONTROL', 'USER', 'RF_ACCESS', 'RF_BACKHAUL', 'FRONTHAUL', 'INTERNAL']),
    showSectors: true,
    showTrails: true,
    showGeofences: true,
    showTiles: false,
    search: '',
  },

  explorerTab: 'nodes',
  viewMode: 'split',

  selection: { type: null, id: null },
  highlight: {
    mode: 'none', // 'none' | 'path' | 'cell' | 'route'
    label: '',
    nodeIds: new Set(),
    linkIds: new Set(),
    cellIds: new Set(),
    routeIds: new Set(),
    details: null,
  },

  lastPathResult: null,
  lastCellDetails: null,
  lastRouteDetails: null,

  events: [],
  eventsPaused: false,
  ws: null,
  wsRetryMs: 1000,
  wsReconnectTimer: null,
  syncTimer: null,
  inspectorThrottleTimer: null,
};

// ----------------------------------------------------------------------------
// DOM References
// ----------------------------------------------------------------------------

const dom = {
  wsStatusPill: document.getElementById('wsStatusPill'),
  wsStatusText: document.getElementById('wsStatusText'),
  revPill: document.getElementById('revPill'),
  nrfStatusPill: document.getElementById('nrfStatusPill'),

  kpiOnline: document.getElementById('kpiOnline'),
  kpiCus: document.getElementById('kpiCus'),
  kpiDus: document.getElementById('kpiDus'),
  kpiRus: document.getElementById('kpiRus'),
  kpiCells: document.getElementById('kpiCells'),
  kpiUes: document.getElementById('kpiUes'),
  kpiRoutes: document.getElementById('kpiRoutes'),

  scenarioSelect: document.getElementById('scenarioSelect'),
  btnSimToggle: document.getElementById('btnSimToggle'),
  simToggleIcon: document.getElementById('simToggleIcon'),
  simToggleLabel: document.getElementById('simToggleLabel'),
  speedSelect: document.getElementById('speedSelect'),

  searchInput: document.getElementById('searchInput'),
  btnClearSearch: document.getElementById('btnClearSearch'),
  explorerList: document.getElementById('explorerList'),
  tabCountNodes: document.getElementById('tabCountNodes'),
  tabCountCells: document.getElementById('tabCountCells'),
  tabCountRoutes: document.getElementById('tabCountRoutes'),
  tabCountPlatforms: document.getElementById('tabCountPlatforms'),

  toggleSectors: document.getElementById('toggleSectors'),
  toggleTrails: document.getElementById('toggleTrails'),
  toggleGeofences: document.getElementById('toggleGeofences'),
  toggleTiles: document.getElementById('toggleTiles'),
  btnMapTilesQuick: document.getElementById('btnMapTilesQuick'),

  stageContainer: document.getElementById('stageContainer'),
  mapCanvas: document.getElementById('mapCanvas'),
  graphCanvas: document.getElementById('graphCanvas'),
  mapCursorCoords: document.getElementById('mapCursorCoords'),
  graphScenarioTag: document.getElementById('graphScenarioTag'),
  mapTooltip: document.getElementById('mapTooltip'),
  graphTooltip: document.getElementById('graphTooltip'),
  mapHighlightBanner: document.getElementById('mapHighlightBanner'),
  mapHighlightLabel: document.getElementById('mapHighlightLabel'),
  graphHighlightBanner: document.getElementById('graphHighlightBanner'),
  graphHighlightLabel: document.getElementById('graphHighlightLabel'),

  inspectorTypeBadge: document.getElementById('inspectorTypeBadge'),
  btnClearSelection: document.getElementById('btnClearSelection'),
  inspectorBody: document.getElementById('inspectorBody'),

  eventCountBadge: document.getElementById('eventCountBadge'),
  btnPauseEvents: document.getElementById('btnPauseEvents'),
  btnClearEvents: document.getElementById('btnClearEvents'),
  eventFeed: document.getElementById('eventFeed'),

  toastContainer: document.getElementById('toastContainer'),
};

// ----------------------------------------------------------------------------
// Toast Notifications
// ----------------------------------------------------------------------------

function showToast(message, variant = 'info', durationMs = 3000) {
  const el = document.createElement('div');
  el.className = `toast toast-${variant}`;
  el.textContent = message;
  dom.toastContainer.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.25s ease';
    setTimeout(() => el.remove(), 260);
  }, durationMs);
}

// ----------------------------------------------------------------------------
// Canvas Instances
// ----------------------------------------------------------------------------

const mapView = new TacticalMapCanvas(dom.mapCanvas, {
  onCursorMove: (lat, lon) => {
    const latH = lat >= 0 ? 'N' : 'S';
    const lonH = lon >= 0 ? 'E' : 'W';
    dom.mapCursorCoords.textContent = `WGS-84 ${Math.abs(lat).toFixed(5)}°${latH}, ${Math.abs(lon).toFixed(5)}°${lonH}`;
  },
  onHover: (hit, sx, sy) => renderTooltip(dom.mapTooltip, dom.mapCanvas, hit, sx, sy),
  onSelectNode: (nodeId) => selectEntity('node', nodeId),
  onSelectLink: (linkId) => selectEntity('link', linkId),
  onRepositionEntity: handleDragReposition,
});

const graphView = new TopologyGraphCanvas(dom.graphCanvas, {
  onHover: (hit, sx, sy) => renderTooltip(dom.graphTooltip, dom.graphCanvas, hit, sx, sy),
  onSelectNode: (nodeId) => selectEntity('node', nodeId),
  onSelectCell: (cellId) => selectEntity('cell', cellId),
  onSelectLink: (linkId) => selectEntity('link', linkId),
});

function renderTooltip(el, canvas, hit, sx, sy) {
  if (!hit) {
    el.classList.add('hidden');
    return;
  }

  let html = '';
  if (hit.type === 'node') {
    const n = hit.item;
    html = `
      <div class="tt-title">${escapeHtml(n.name || n.node_id)}</div>
      <div class="tt-row"><span>Type / Layer</span><span>${escapeHtml(n.node_type || '--')} (${escapeHtml(n.layer)})</span></div>
      <div class="tt-row"><span>State</span><span>${escapeHtml(n.state || '--')}</span></div>
      ${n.bap_address ? `<div class="tt-row"><span>BAP Addr</span><span>${escapeHtml(n.bap_address)}</span></div>` : ''}
      ${n.supi ? `<div class="tt-row"><span>SUPI</span><span>${escapeHtml(n.supi)}</span></div>` : ''}
      ${n.position ? `<div class="tt-row"><span>Pos</span><span>${fmtNum(n.position.lat, 5)}, ${fmtNum(n.position.lon, 5)}</span></div>` : ''}
      ${n.position?.alt_m != null ? `<div class="tt-row"><span>Alt</span><span>${fmtNum(n.position.alt_m, 1, ' m')}</span></div>` : ''}
      ${n.velocity?.speed_mps != null ? `<div class="tt-row"><span>Speed</span><span>${fmtNum(n.velocity.speed_mps, 1, ' m/s')}</span></div>` : ''}
    `;
  } else if (hit.type === 'link') {
    const l = hit.item;
    const style = INTERFACE_STYLES[l.interface_type] || { label: l.interface_type };
    html = `
      <div class="tt-title">${escapeHtml(style.label)} Link (${escapeHtml(l.state || 'UP')})</div>
      <div class="tt-row"><span>Endpoints</span><span>${escapeHtml(l.source_node_id)} ↔ ${escapeHtml(l.target_node_id)}</span></div>
      <div class="tt-row"><span>Plane</span><span>${escapeHtml(inferLinkPlane(l))}</span></div>
      ${l.distance_m != null ? `<div class="tt-row"><span>Distance</span><span>${formatDistance(l.distance_m)}</span></div>` : ''}
      ${l.latency_ms != null ? `<div class="tt-row"><span>Latency</span><span>${fmtNum(l.latency_ms, 2, ' ms')}</span></div>` : ''}
      ${l.rsrp_dbm != null ? `<div class="tt-row"><span>RSRP / SINR</span><span>${fmtNum(l.rsrp_dbm, 1, ' dBm')} / ${fmtNum(l.sinr_db, 1, ' dB')}</span></div>` : ''}
    `;
  } else if (hit.type === 'cell') {
    const c = hit.item;
    html = `
      <div class="tt-title">Cell ${escapeHtml(c.cell_id)} (PCI ${escapeHtml(c.pci)})</div>
      <div class="tt-row"><span>NR-CGI</span><span>${escapeHtml(c.nr_cgi || '--')}</span></div>
      <div class="tt-row"><span>Band / BW</span><span>${escapeHtml(c.band || '--')} · ${escapeHtml(c.bandwidth_mhz ?? '--')} MHz</span></div>
      <div class="tt-row"><span>Attached UEs</span><span>${(c.attached_ue_ids || []).length}</span></div>
    `;
  }

  el.innerHTML = html;
  el.classList.remove('hidden');

  const rect = canvas.getBoundingClientRect();
  const tw = el.offsetWidth || 220;
  const th = el.offsetHeight || 90;
  let left = sx + 14;
  let top = sy + 14;
  if (left + tw > rect.width - 8) left = Math.max(8, sx - tw - 14);
  if (top + th > rect.height - 8) top = Math.max(8, sy - th - 14);
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
}

// ----------------------------------------------------------------------------
// Snapshot & State Indexing
// ----------------------------------------------------------------------------

function rebuildIndexes() {
  state.nodesById = new Map((state.snapshot.nodes || []).map((n) => [n.node_id, n]));
  state.platformsById = new Map((state.snapshot.platforms || []).map((p) => [p.platform_id, p]));
  state.cellsById = new Map((state.snapshot.cells || []).map((c) => [c.cell_id, c]));
  state.linksById = new Map((state.snapshot.links || []).map((l) => [l.link_id, l]));
  state.routesById = new Map((state.snapshot.iab_routes || []).map((r) => [r.route_id, r]));
  state.geofencesById = new Map((state.snapshot.geofences || []).map((g) => [g.zone_id, g]));
}

function appendTrailPoint(nodeId, pos, timestamp) {
  if (!nodeId || !pos || !Number.isFinite(pos.lat) || !Number.isFinite(pos.lon)) return;
  let list = state.trails.get(nodeId);
  if (!list) {
    list = [];
    state.trails.set(nodeId, list);
  }
  const last = list[list.length - 1];
  if (last && Math.abs(last.lat - pos.lat) < 1e-7 && Math.abs(last.lon - pos.lon) < 1e-7) {
    return;
  }
  list.push({
    lat: pos.lat,
    lon: pos.lon,
    alt_m: pos.alt_m ?? 0,
    timestamp: timestamp || new Date().toISOString(),
  });
  if (list.length > 100) list.shift();
}

function applySnapshot(snap, { resetTrails = false, refit = false } = {}) {
  if (!snap) return;
  const scenarioChanged = Boolean(state.snapshot.scenario && snap.scenario && state.snapshot.scenario !== snap.scenario);

  state.snapshot = {
    revision: snap.revision ?? state.revision,
    generated_at: snap.generated_at || null,
    nf_instance_id: snap.nf_instance_id || null,
    plmn: snap.plmn || null,
    scenario: snap.scenario || state.activeScenario,
    nrf_status: snap.nrf_status ?? null,
    platforms: Array.isArray(snap.platforms) ? snap.platforms : [],
    nodes: Array.isArray(snap.nodes) ? snap.nodes : [],
    cells: Array.isArray(snap.cells) ? snap.cells : [],
    links: Array.isArray(snap.links) ? snap.links : [],
    iab_routes: Array.isArray(snap.iab_routes) ? snap.iab_routes : [],
    geofences: Array.isArray(snap.geofences) ? snap.geofences : [],
    summary: snap.summary || {},
  };
  state.revision = state.snapshot.revision;

  if (resetTrails || scenarioChanged) {
    state.trails.clear();
    clearHighlight(false);
    if (scenarioChanged) {
      state.selection = { type: null, id: null };
      state.lastPathResult = null;
    }
  }

  for (const n of state.snapshot.nodes) {
    if (n.position) appendTrailPoint(n.node_id, n.position, state.snapshot.generated_at);
  }

  rebuildIndexes();

  if (state.snapshot.scenario) {
    state.activeScenario = state.snapshot.scenario;
    syncScenarioSelectValue();
  }

  const shouldFit = refit || scenarioChanged;
  pushDataToCanvases({ snapPositions: shouldFit, refitGraph: shouldFit });
  if (shouldFit) {
    mapView.fitToContent();
    graphView.fitToContent();
  }

  updateHeaderTelemetry();
  renderExplorerList();
  renderInspector(false);
}

function pushDataToCanvases({ snapPositions = false, refitGraph = false } = {}) {
  mapView.setData(
    {
      platforms: state.snapshot.platforms,
      nodes: state.snapshot.nodes,
      cells: state.snapshot.cells,
      links: state.snapshot.links,
      geofences: state.snapshot.geofences,
      trails: state.trails,
    },
    snapPositions
  );
  graphView.setData(
    {
      nodes: state.snapshot.nodes,
      cells: state.snapshot.cells,
      links: state.snapshot.links,
      iab_routes: state.snapshot.iab_routes,
      platforms: state.snapshot.platforms,
    },
    refitGraph
  );
}

function scheduleSnapshotSync(delayMs = 280, opts = {}) {
  if (state.syncTimer) clearTimeout(state.syncTimer);
  state.syncTimer = setTimeout(async () => {
    state.syncTimer = null;
    await fetchSnapshot(opts);
  }, delayMs);
}

async function fetchSnapshot(opts = {}) {
  try {
    const snap = await apiJson('/nntpf-topology/v1/snapshot');
    applySnapshot(snap, opts);
  } catch (err) {
    showToast(`Snapshot sync failed: ${err.message}`, 'error');
  }
}

async function fetchScenarios() {
  try {
    const data = await apiJson('/nntpf-ops/v1/scenarios');
    if (!data) return;
    if (Array.isArray(data.scenarios) && data.scenarios.length > 0) {
      state.scenarios = data.scenarios;
      dom.scenarioSelect.innerHTML = data.scenarios
        .map((s) => `<option value="${escapeHtml(s.id)}" title="${escapeHtml(s.description || '')}">${escapeHtml(s.name || s.id)}</option>`)
        .join('');
    }
    if (data.active_scenario) {
      state.activeScenario = data.active_scenario;
      syncScenarioSelectValue();
    }
    if (typeof data.simulation_running === 'boolean') {
      state.simRunning = data.simulation_running;
    }
    if (data.simulation_speed != null) {
      state.simSpeed = Number(data.simulation_speed) || 1;
    }
    updateSimulationControlsUI();
  } catch {
    // Keep default options in dropdown if endpoint is momentarily unavailable
  }
}

function syncScenarioSelectValue() {
  if (!state.activeScenario) return;
  const exists = Array.from(dom.scenarioSelect.options).some((o) => o.value === state.activeScenario);
  if (!exists) {
    const opt = document.createElement('option');
    opt.value = state.activeScenario;
    opt.textContent = state.activeScenario;
    dom.scenarioSelect.appendChild(opt);
  }
  dom.scenarioSelect.value = state.activeScenario;
  dom.graphScenarioTag.textContent = `scenario: ${state.activeScenario}`;
}

function updateSimulationControlsUI() {
  dom.simToggleIcon.textContent = state.simRunning ? '⏸' : '▶';
  dom.simToggleLabel.textContent = state.simRunning ? 'Pause' : 'Play';
  dom.speedSelect.value = String(state.simSpeed);
}

// ----------------------------------------------------------------------------
// Header KPIs & Status Badges
// ----------------------------------------------------------------------------

function updateHeaderTelemetry() {
  dom.revPill.textContent = `rev #${state.revision}`;

  // NRF status pill
  const nrf = state.snapshot.nrf_status;
  let nrfRegistered = false;
  let nrfLabel = 'Standalone';
  if (typeof nrf === 'string') {
    const u = nrf.toUpperCase();
    nrfRegistered = u.includes('REGISTER') || u === 'CONNECTED' || u === 'ONLINE';
    nrfLabel = nrfRegistered ? 'NRF Registered' : nrf || 'Standalone';
  } else if (nrf && typeof nrf === 'object') {
    nrfRegistered = Boolean(nrf.registered || String(nrf.status || '').toUpperCase().includes('REGISTER'));
    nrfLabel = nrfRegistered ? 'NRF Registered' : (nrf.mode || nrf.status || 'Standalone');
  }
  dom.nrfStatusPill.textContent = nrfLabel;
  dom.nrfStatusPill.className = `pill ${nrfRegistered ? 'pill-ok' : 'pill-muted'}`;

  // KPIs
  const nodes = state.snapshot.nodes || [];
  const cells = state.snapshot.cells || [];
  const routes = state.snapshot.iab_routes || [];
  const platforms = state.snapshot.platforms || [];

  const onlineCount = nodes.filter((n) => n.state === 'ONLINE').length;
  const cuCount = nodes.filter((n) => n.layer === 'CU').length;
  const duCount = nodes.filter((n) => n.layer === 'DU').length;
  const ruCount = nodes.filter((n) => n.layer === 'RU').length;
  const ueCount = nodes.filter((n) => n.layer === 'UE').length;
  const activeCells = cells.filter((c) => !c.state || c.state === 'ACTIVE' || c.state === 'ONLINE' || c.state === 'UP').length;

  dom.kpiOnline.textContent = `${onlineCount}/${nodes.length}`;
  dom.kpiCus.textContent = String(cuCount);
  dom.kpiDus.textContent = String(duCount);
  dom.kpiRus.textContent = String(ruCount);
  dom.kpiCells.textContent = String(activeCells);
  dom.kpiUes.textContent = String(ueCount);
  dom.kpiRoutes.textContent = String(routes.length);

  dom.tabCountNodes.textContent = String(nodes.length);
  dom.tabCountCells.textContent = String(cells.length);
  dom.tabCountRoutes.textContent = String(routes.length);
  dom.tabCountPlatforms.textContent = String(platforms.length);

  dom.graphScenarioTag.textContent = `scenario: ${state.snapshot.scenario || state.activeScenario || '--'}`;
}

// ----------------------------------------------------------------------------
// WebSocket Live Stream (Nntpf_EventExposure)
// ----------------------------------------------------------------------------

function setWsStatus(status) {
  if (status === 'connected') {
    dom.wsStatusPill.className = 'pill pill-ok';
    dom.wsStatusText.textContent = 'Connected';
  } else if (status === 'reconnecting') {
    dom.wsStatusPill.className = 'pill pill-warn';
    dom.wsStatusText.textContent = 'Reconnecting';
  } else {
    dom.wsStatusPill.className = 'pill pill-danger';
    dom.wsStatusText.textContent = 'Disconnected';
  }
}

function connectWebSocket() {
  if (state.wsReconnectTimer) {
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = null;
  }

  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${proto}//${window.location.host}/nntpf-events/v1/stream`;

  try {
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.onopen = () => {
      state.wsRetryMs = 1000;
      setWsStatus('connected');
    };

    ws.onmessage = (msg) => {
      try {
        const event = JSON.parse(msg.data);
        handleTopologyEvent(event);
      } catch {
        // ignore malformed frame
      }
    };

    ws.onclose = () => {
      if (state.ws === ws) state.ws = null;
      setWsStatus('reconnecting');
      const delay = state.wsRetryMs;
      state.wsRetryMs = Math.min(10000, Math.round(state.wsRetryMs * 1.7));
      state.wsReconnectTimer = setTimeout(connectWebSocket, delay);
    };

    ws.onerror = () => {
      setWsStatus('reconnecting');
    };
  } catch {
    setWsStatus('reconnecting');
    state.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
  }
}

function handleTopologyEvent(ev) {
  if (!ev || typeof ev !== 'object') return;
  const type = String(ev.event_type || '').toUpperCase();
  const payload = ev.payload || {};

  // Always record into event feed
  pushEventToFeed(ev);

  // Full snapshot frame
  if (type === 'SNAPSHOT' && payload && Array.isArray(payload.nodes)) {
    applySnapshot(payload, { refit: !mapView.hasFittedOnce });
    return;
  }

  // Revision continuity check
  const prevRev = state.revision;
  const nextRev = Number(ev.revision);
  const revisionSkipped = Number.isFinite(nextRev) && prevRev > 0 && nextRev > prevRev + 1;
  if (Number.isFinite(nextRev) && nextRev > state.revision) {
    state.revision = nextRev;
    state.snapshot.revision = nextRev;
  }

  let needsGraphRebuild = false;
  let needsInspectorRefresh = false;

  switch (type) {
    case 'SCENARIO_LOADED': {
      if (Array.isArray(payload.nodes)) {
        applySnapshot(payload, { resetTrails: true, refit: true });
      } else {
        scheduleSnapshotSync(60, { resetTrails: true, refit: true });
      }
      fetchScenarios();
      return;
    }

    case 'NODE_UPSERT': {
      const node = payload.node || (payload.node_id ? payload : null);
      if (node && node.node_id) {
        const idx = state.snapshot.nodes.findIndex((n) => n.node_id === node.node_id);
        if (idx >= 0) state.snapshot.nodes[idx] = { ...state.snapshot.nodes[idx], ...node };
        else state.snapshot.nodes.push(node);
        if (node.position) appendTrailPoint(node.node_id, node.position, ev.timestamp);
        rebuildIndexes();
        needsGraphRebuild = true;
        if (state.selection.type === 'node' && state.selection.id === node.node_id) needsInspectorRefresh = true;
      } else {
        scheduleSnapshotSync(200);
      }
      break;
    }

    case 'NODE_REMOVED': {
      const nodeId = ev.entity_id || payload.node_id;
      if (nodeId) {
        state.snapshot.nodes = state.snapshot.nodes.filter((n) => n.node_id !== nodeId);
        state.snapshot.links = state.snapshot.links.filter(
          (l) => l.source_node_id !== nodeId && l.target_node_id !== nodeId
        );
        state.trails.delete(nodeId);
        rebuildIndexes();
        needsGraphRebuild = true;
        if (state.selection.id === nodeId) clearSelection();
      }
      break;
    }

    case 'POSITION_UPDATED': {
      const entityId = ev.entity_id || payload.entity_id || payload.node_id || payload.platform_id;
      const entityType = String(payload.entity_type || '').toLowerCase();
      const pos = payload.position || (Number.isFinite(payload.lat) ? payload : null);
      const vel = payload.velocity || null;

      if (entityId && pos) {
        const isPlat = entityType === 'platform' || state.platformsById.has(entityId);
        if (isPlat && state.platformsById.has(entityId)) {
          const plat = state.platformsById.get(entityId);
          plat.position = { ...(plat.position || {}), ...pos };
          if (vel) plat.velocity = { ...(plat.velocity || {}), ...vel };
          if (payload.fix_source) plat.fix_source = payload.fix_source;
          // Propagate to nodes inheriting from this platform
          for (const n of state.snapshot.nodes) {
            if (n.platform_id === entityId && n.position_inherited_from_platform) {
              n.position = { ...(n.position || {}), ...pos };
              if (vel) n.velocity = { ...(n.velocity || {}), ...vel };
              if (payload.fix_source) n.fix_source = payload.fix_source;
              appendTrailPoint(n.node_id, n.position, ev.timestamp);
            }
          }
        }
        if (state.nodesById.has(entityId)) {
          const node = state.nodesById.get(entityId);
          node.position = { ...(node.position || {}), ...pos };
          if (vel) node.velocity = { ...(node.velocity || {}), ...vel };
          if (payload.uncertainty) node.uncertainty = payload.uncertainty;
          if (payload.fix_source) node.fix_source = payload.fix_source;
          appendTrailPoint(node.node_id, node.position, ev.timestamp);
        }
        if (
          (state.selection.type === 'node' && (state.selection.id === entityId || state.nodesById.get(state.selection.id)?.platform_id === entityId)) ||
          (state.selection.type === 'platform' && state.selection.id === entityId)
        ) {
          needsInspectorRefresh = true;
        }
      }
      // Keep live link metrics/distances fresh periodically without stutter
      if (revisionSkipped) scheduleSnapshotSync(350);
      break;
    }

    case 'LINK_UPSERT':
    case 'LINK_STATE_CHANGED': {
      const link = payload.link || (payload.link_id ? payload : null);
      const linkId = link?.link_id || ev.entity_id;
      if (link && link.link_id) {
        const idx = state.snapshot.links.findIndex((l) => l.link_id === link.link_id);
        if (idx >= 0) state.snapshot.links[idx] = { ...state.snapshot.links[idx], ...link };
        else state.snapshot.links.push(link);
        rebuildIndexes();
        needsGraphRebuild = true;
      } else if (linkId && state.linksById.has(linkId)) {
        const existing = state.linksById.get(linkId);
        if (payload.state || payload.new_state) existing.state = payload.state || payload.new_state;
        if (payload.distance_m != null) existing.distance_m = payload.distance_m;
        if (payload.rsrp_dbm != null) existing.rsrp_dbm = payload.rsrp_dbm;
        if (payload.sinr_db != null) existing.sinr_db = payload.sinr_db;
        needsGraphRebuild = true;
      } else {
        scheduleSnapshotSync(200);
      }
      if (state.selection.type === 'link' && state.selection.id === linkId) needsInspectorRefresh = true;
      break;
    }

    case 'IAB_ROUTE_UPDATED': {
      const route = payload.route || (payload.route_id ? payload : null);
      if (route && route.route_id) {
        const idx = state.snapshot.iab_routes.findIndex((r) => r.route_id === route.route_id);
        if (idx >= 0) state.snapshot.iab_routes[idx] = { ...state.snapshot.iab_routes[idx], ...route };
        else state.snapshot.iab_routes.push(route);
        rebuildIndexes();
        needsGraphRebuild = true;
        if (state.selection.type === 'route' && state.selection.id === route.route_id) needsInspectorRefresh = true;
      } else {
        scheduleSnapshotSync(200);
      }
      break;
    }

    case 'HANDOVER_EVENT': {
      const ueId = ev.entity_id || payload.ue_id || payload.node_id;
      const targetCellId = payload.target_cell_id || payload.new_cell_id;
      if (ueId && targetCellId && state.nodesById.has(ueId)) {
        state.nodesById.get(ueId).serving_cell_id = targetCellId;
      }
      // Sync snapshot to refresh UU_ACCESS links and cell.attached_ue_ids accurately
      scheduleSnapshotSync(180);
      break;
    }

    case 'GEOFENCE_ENTER':
    case 'GEOFENCE_EXIT': {
      const zoneId = payload.zone_id || ev.entity_id;
      const nodeId = payload.node_id;
      if (zoneId && nodeId && state.geofencesById.has(zoneId)) {
        const z = state.geofencesById.get(zoneId);
        const set = new Set(z.active_node_ids || []);
        if (type === 'GEOFENCE_ENTER') set.add(nodeId);
        else set.delete(nodeId);
        z.active_node_ids = [...set];
      } else {
        scheduleSnapshotSync(250);
      }
      break;
    }

    default: {
      if (revisionSkipped) scheduleSnapshotSync(300);
      break;
    }
  }

  if (revisionSkipped) {
    scheduleSnapshotSync(300);
  }

  // Push smooth updates to canvases
  mapView.setData({
    platforms: state.snapshot.platforms,
    nodes: state.snapshot.nodes,
    cells: state.snapshot.cells,
    links: state.snapshot.links,
    geofences: state.snapshot.geofences,
    trails: state.trails,
  });
  if (needsGraphRebuild) {
    graphView.setData({
      nodes: state.snapshot.nodes,
      cells: state.snapshot.cells,
      links: state.snapshot.links,
      iab_routes: state.snapshot.iab_routes,
      platforms: state.snapshot.platforms,
    });
  }

  updateHeaderTelemetry();
  if (needsGraphRebuild) renderExplorerList();

  if (needsInspectorRefresh) {
    throttledInspectorRefresh();
  }
}

function throttledInspectorRefresh() {
  if (state.inspectorThrottleTimer) return;
  state.inspectorThrottleTimer = setTimeout(() => {
    state.inspectorThrottleTimer = null;
    // Avoid clobbering user input while typing in position override fields
    const active = document.activeElement;
    if (active && dom.inspectorBody.contains(active) && active.tagName === 'INPUT') {
      updateInspectorLiveKinematicsOnly();
    } else {
      renderInspector(false);
    }
  }, 220);
}

// ----------------------------------------------------------------------------
// Live Event Feed
// ----------------------------------------------------------------------------

function pushEventToFeed(ev) {
  state.events.unshift(ev);
  if (state.events.length > 200) state.events.pop();
  dom.eventCountBadge.textContent = String(state.events.length);

  if (state.eventsPaused) return;
  renderEventFeed();
}

function renderEventFeed() {
  if (state.events.length === 0) {
    dom.eventFeed.innerHTML = '<div class="empty-placeholder">Awaiting Nntpf_EventExposure stream...</div>';
    return;
  }

  const html = state.events.slice(0, 80).map((ev) => {
    const type = String(ev.event_type || 'EVENT').toUpperCase();
    const entityId = ev.entity_id || '';
    const summary = ev.summary || (type === 'SNAPSHOT' ? `Synced rev #${ev.revision ?? 0}` : '');
    return `
      <div class="event-row ev-${escapeHtml(type)}">
        <div class="event-row-top">
          <span class="ev-type">${escapeHtml(type)}</span>
          <span class="ev-time">${escapeHtml(fmtTime(ev.timestamp))}</span>
        </div>
        ${summary ? `<div class="ev-summary">${escapeHtml(summary)}</div>` : ''}
        ${entityId ? `<span class="ev-entity" data-jump-entity="${escapeHtml(entityId)}">${escapeHtml(entityId)}</span>` : ''}
      </div>
    `;
  }).join('');
  dom.eventFeed.innerHTML = html;
}

// ----------------------------------------------------------------------------
// Left Sidebar Explorer Rendering
// ----------------------------------------------------------------------------

function renderExplorerList() {
  const q = state.filters.search.trim().toLowerCase();
  const tab = state.explorerTab;
  let html = '';

  if (tab === 'nodes') {
    const items = (state.snapshot.nodes || []).filter((n) => {
      if (!state.filters.layers.has(String(n.layer || 'UE').toUpperCase())) return false;
      if (!q) return true;
      const hay = `${n.node_id} ${n.name} ${n.node_type} ${n.layer} ${n.bap_address || ''} ${n.supi || ''} ${n.gnb_id || ''} ${(n.ip_addresses || []).join(' ')}`.toLowerCase();
      return hay.includes(q);
    });

    if (items.length === 0) {
      html = '<div class="empty-placeholder">No matching nodes.</div>';
    } else {
      html = items.map((n) => {
        const selected = state.selection.type === 'node' && state.selection.id === n.node_id;
        const metaRight = n.bap_address
          ? `BAP ${n.bap_address}`
          : n.supi
            ? `SUPI ..${String(n.supi).slice(-5)}`
            : n.velocity?.speed_mps > 0.2
              ? `${fmtNum(n.velocity.speed_mps, 1, ' m/s')}`
              : (n.node_type || '');
        return `
          <div class="explorer-item ${selected ? 'selected' : ''}" data-select-type="node" data-select-id="${escapeHtml(n.node_id)}" role="listitem">
            <div class="explorer-item-top">
              <div class="explorer-item-name">
                <span class="layer-tag layer-${escapeHtml(n.layer)}">${escapeHtml(n.layer)}</span>
                <span>${escapeHtml(n.name || n.node_id)}</span>
              </div>
              <span class="state-badge state-${escapeHtml(n.state || 'ONLINE')}">${escapeHtml(n.state || 'ONLINE')}</span>
            </div>
            <div class="explorer-item-sub">
              <span>${escapeHtml(n.node_id)}</span>
              <span>${escapeHtml(metaRight)}</span>
            </div>
          </div>
        `;
      }).join('');
    }
  } else if (tab === 'cells') {
    const items = (state.snapshot.cells || []).filter((c) => {
      if (!q) return true;
      const hay = `${c.cell_id} ${c.nr_cgi || ''} pci ${c.pci} ${c.band || ''} ${c.du_node_id || ''} ${c.ru_node_id || ''}`.toLowerCase();
      return hay.includes(q);
    });
    if (items.length === 0) {
      html = '<div class="empty-placeholder">No matching cells.</div>';
    } else {
      html = items.map((c) => {
        const selected = state.selection.type === 'cell' && state.selection.id === c.cell_id;
        const ues = (c.attached_ue_ids || []).length;
        return `
          <div class="explorer-item ${selected ? 'selected' : ''}" data-select-type="cell" data-select-id="${escapeHtml(c.cell_id)}" role="listitem">
            <div class="explorer-item-top">
              <div class="explorer-item-name">
                <span class="layer-tag layer-RU">PCI ${escapeHtml(c.pci ?? '?')}</span>
                <span>${escapeHtml(c.cell_id)}</span>
              </div>
              <span class="state-badge state-${escapeHtml(c.state || 'ACTIVE')}">${escapeHtml(c.state || 'ACTIVE')}</span>
            </div>
            <div class="explorer-item-sub">
              <span>${escapeHtml(c.band || 'n78')} · ${escapeHtml(c.bandwidth_mhz ?? '--')}MHz</span>
              <span>${ues} UE${ues === 1 ? '' : 's'}${c.mobile_iab_cell ? ' · mIAB' : c.iab_support ? ' · IAB' : ''}</span>
            </div>
          </div>
        `;
      }).join('');
    }
  } else if (tab === 'routes') {
    const items = (state.snapshot.iab_routes || []).filter((r) => {
      if (!q) return true;
      const hay = `${r.route_id} ${r.bap_routing_id || ''} ${r.source_bap_address || ''} ${r.dest_bap_address || ''} ${r.path_role || ''} ${(r.hop_node_ids || []).join(' ')}`.toLowerCase();
      return hay.includes(q);
    });
    if (items.length === 0) {
      html = '<div class="empty-placeholder">No IAB routes in this scenario.</div>';
    } else {
      html = items.map((r) => {
        const selected = state.selection.type === 'route' && state.selection.id === r.route_id;
        return `
          <div class="explorer-item ${selected ? 'selected' : ''}" data-select-type="route" data-select-id="${escapeHtml(r.route_id)}" role="listitem">
            <div class="explorer-item-top">
              <div class="explorer-item-name">
                <span>${escapeHtml(r.route_id)}</span>
              </div>
              <span class="state-badge state-${escapeHtml(r.path_role || 'MCG_PRIMARY')}">${escapeHtml(r.path_role || r.state || 'ROUTE')}</span>
            </div>
            <div class="explorer-item-sub">
              <span>${escapeHtml(r.source_bap_address || '?')} → ${escapeHtml(r.dest_bap_address || '?')}</span>
              <span>${escapeHtml(r.hop_count ?? (r.hop_node_ids || []).length)} hops · ${escapeHtml(r.direction || '')}</span>
            </div>
          </div>
        `;
      }).join('');
    }
  } else if (tab === 'platforms') {
    const items = (state.snapshot.platforms || []).filter((p) => {
      if (!q) return true;
      const hay = `${p.platform_id} ${p.name || ''} ${p.platform_type || ''}`.toLowerCase();
      return hay.includes(q);
    });
    if (items.length === 0) {
      html = '<div class="empty-placeholder">No platforms in this scenario.</div>';
    } else {
      html = items.map((p) => {
        const selected = state.selection.type === 'platform' && state.selection.id === p.platform_id;
        const hosted = (state.snapshot.nodes || []).filter((n) => n.platform_id === p.platform_id).length;
        return `
          <div class="explorer-item ${selected ? 'selected' : ''}" data-select-type="platform" data-select-id="${escapeHtml(p.platform_id)}" role="listitem">
            <div class="explorer-item-top">
              <div class="explorer-item-name">
                <span class="layer-tag layer-DU">${escapeHtml(p.platform_type || 'PLAT')}</span>
                <span>${escapeHtml(p.name || p.platform_id)}</span>
              </div>
              <span class="state-badge state-ONLINE">${hosted} mod</span>
            </div>
            <div class="explorer-item-sub">
              <span>${escapeHtml(p.platform_id)}</span>
              <span>${p.velocity?.speed_mps != null ? fmtNum(p.velocity.speed_mps, 1, ' m/s') : 'Static'}${p.position?.alt_m >= 5 ? ` · ${Math.round(p.position.alt_m)}m` : ''}</span>
            </div>
          </div>
        `;
      }).join('');
    }
  }

  dom.explorerList.innerHTML = html;
}

// ----------------------------------------------------------------------------
// Selection, Highlighting & Deep Queries (Path / Cell / IAB Route / History)
// ----------------------------------------------------------------------------

function applyHighlight(hl) {
  state.highlight = {
    mode: hl?.mode || 'none',
    label: hl?.label || '',
    nodeIds: new Set(hl?.nodeIds || []),
    linkIds: new Set(hl?.linkIds || []),
    cellIds: new Set(hl?.cellIds || []),
    routeIds: new Set(hl?.routeIds || []),
    details: hl?.details || null,
  };
  mapView.setHighlight(state.highlight);
  graphView.setHighlight(state.highlight);

  const active = state.highlight.mode !== 'none';
  dom.mapHighlightBanner.classList.toggle('hidden', !active);
  dom.graphHighlightBanner.classList.toggle('hidden', !active);
  dom.mapHighlightLabel.textContent = state.highlight.label;
  dom.graphHighlightLabel.textContent = state.highlight.label;
}

function clearHighlight(render = true) {
  state.lastPathResult = null;
  applyHighlight({ mode: 'none' });
  if (render) renderInspector(false);
}

function clearSelection() {
  state.selection = { type: null, id: null };
  state.lastCellDetails = null;
  state.lastRouteDetails = null;
  mapView.setSelection(state.selection);
  graphView.setSelection(state.selection);
  clearHighlight(false);
  renderExplorerList();
  renderInspector(false);
}

async function selectEntity(type, id, { focusMap = false } = {}) {
  state.selection = { type, id };
  mapView.setSelection(state.selection);
  graphView.setSelection(state.selection);
  renderExplorerList();

  if (type === 'node') {
    state.lastCellDetails = null;
    state.lastRouteDetails = null;
    if (state.highlight.mode !== 'path' || state.lastPathResult?.start_node_id !== id) {
      clearHighlight(false);
    }
    const node = state.nodesById.get(id);
    if (focusMap && node?.position) {
      mapView.focusPosition(node.position.lat, node.position.lon);
    }
    renderInspector(true);
    // Quietly enrich motion trail history for this node
    loadNodeHistory(id, { silent: true });
  } else if (type === 'cell') {
    state.lastPathResult = null;
    state.lastRouteDetails = null;
    renderInspector(true);
    await loadCellHighlight(id, focusMap);
  } else if (type === 'route') {
    state.lastPathResult = null;
    state.lastCellDetails = null;
    renderInspector(true);
    await loadIabRouteHighlight(id);
  } else if (type === 'platform') {
    state.lastPathResult = null;
    state.lastCellDetails = null;
    state.lastRouteDetails = null;
    const hostedNodes = (state.snapshot.nodes || []).filter((n) => n.platform_id === id);
    const plat = state.platformsById.get(id);
    if (focusMap && plat?.position) {
      mapView.focusPosition(plat.position.lat, plat.position.lon);
    }
    applyHighlight({
      mode: 'cell',
      label: `Platform: ${plat?.name || id}`,
      nodeIds: hostedNodes.map((n) => n.node_id),
      linkIds: (state.snapshot.links || [])
        .filter((l) => hostedNodes.some((n) => n.node_id === l.source_node_id) && hostedNodes.some((n) => n.node_id === l.target_node_id))
        .map((l) => l.link_id),
    });
    renderInspector(true);
  } else if (type === 'link') {
    const link = state.linksById.get(id);
    if (link) {
      applyHighlight({
        mode: 'path',
        label: `Link: ${link.interface_type}`,
        nodeIds: [link.source_node_id, link.target_node_id],
        linkIds: [link.link_id],
      });
    }
    renderInspector(true);
  }
}

async function loadNodeHistory(nodeId, { silent = false } = {}) {
  try {
    const data = await apiJson(`/nntpf-position/v1/nodes/${encodeURIComponent(nodeId)}/history?limit=80`);
    if (data && Array.isArray(data.points) && data.points.length > 0) {
      state.trails.set(
        nodeId,
        data.points
          .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
          .map((p) => ({
            lat: p.lat,
            lon: p.lon,
            alt_m: p.alt_m ?? 0,
            timestamp: p.timestamp,
          }))
      );
      mapView.setData({
        platforms: state.snapshot.platforms,
        nodes: state.snapshot.nodes,
        cells: state.snapshot.cells,
        links: state.snapshot.links,
        geofences: state.snapshot.geofences,
        trails: state.trails,
      });
      if (!silent) showToast(`Loaded ${data.points.length} history points for ${nodeId}`, 'ok');
    } else if (!silent) {
      showToast(`No position history recorded yet for ${nodeId}`, 'warn');
    }
  } catch (err) {
    if (!silent) showToast(`History load failed: ${err.message}`, 'error');
  }
}

async function tracePathToUpf(nodeId) {
  try {
    const res = await apiJson(`/nntpf-topology/v1/path/${encodeURIComponent(nodeId)}`);
    state.lastPathResult = res;
    applyHighlight({
      mode: 'path',
      label: res.reachable
        ? `Path ${nodeId} → ${res.target_node_id || 'UPF'} (${res.hop_count} hops)`
        : `Unreachable: ${nodeId}`,
      nodeIds: res.node_ids || [nodeId],
      linkIds: res.link_ids || [],
      cellIds: res.cell_ids || [],
      routeIds: res.iab_route_ids || [],
      details: res,
    });
    renderInspector(false);
    if (res.reachable) {
      showToast(
        `Path traced: ${res.hop_count} hops · ${formatDistance(res.total_distance_m)} · ${fmtNum(res.estimated_latency_ms, 1, ' ms')}`,
        'ok'
      );
    } else {
      showToast(`Node ${nodeId} cannot reach UPF (broken backhaul or offline link)`, 'warn', 4000);
    }
  } catch (err) {
    showToast(`Path trace failed: ${err.message}`, 'error');
  }
}

async function loadCellHighlight(cellId, focusMap = false) {
  try {
    const res = await apiJson(`/nntpf-topology/v1/by-cell/${encodeURIComponent(cellId)}`);
    state.lastCellDetails = res;
    const nodeIds = [];
    if (res.du_node?.node_id) nodeIds.push(res.du_node.node_id);
    if (res.ru_node?.node_id) nodeIds.push(res.ru_node.node_id);
    if (res.cu_cp_node?.node_id) nodeIds.push(res.cu_cp_node.node_id);
    for (const u of res.attached_ues || []) {
      if (u?.node_id) nodeIds.push(u.node_id);
    }
    const linkIds = (res.links || []).map((l) => l.link_id);
    applyHighlight({
      mode: 'cell',
      label: `Cell ${cellId} (PCI ${res.cell?.pci ?? '?'})`,
      nodeIds,
      linkIds,
      cellIds: [cellId],
      details: res,
    });
    if (focusMap) {
      const host = res.ru_node || res.du_node;
      if (host?.position) mapView.focusPosition(host.position.lat, host.position.lon);
    }
    renderInspector(false);
  } catch {
    // Fallback to local snapshot data if endpoint fails
    const c = state.cellsById.get(cellId);
    if (c) {
      const nodeIds = [c.du_node_id, c.ru_node_id, c.cu_cp_node_id, ...(c.attached_ue_ids || [])].filter(Boolean);
      applyHighlight({ mode: 'cell', label: `Cell ${cellId}`, nodeIds, cellIds: [cellId] });
      renderInspector(false);
    }
  }
}

async function loadIabRouteHighlight(routeId) {
  try {
    const res = await apiJson(`/nntpf-topology/v1/by-iab-route/${encodeURIComponent(routeId)}`);
    state.lastRouteDetails = res;
    const nodeIds = (res.nodes || []).map((n) => n.node_id);
    const linkIds = (res.links || []).map((l) => l.link_id);
    applyHighlight({
      mode: 'route',
      label: `IAB Route ${routeId} (${res.route?.path_role || 'BAP'})`,
      nodeIds,
      linkIds,
      routeIds: [routeId],
      details: res,
    });
    renderInspector(false);
  } catch {
    const r = state.routesById.get(routeId);
    if (r) {
      applyHighlight({
        mode: 'route',
        label: `IAB Route ${routeId}`,
        nodeIds: r.hop_node_ids || [],
        routeIds: [routeId],
      });
      renderInspector(false);
    }
  }
}

// ----------------------------------------------------------------------------
// Position Reporting (Shift+Drag & Inline Override Form)
// ----------------------------------------------------------------------------

async function reportEntityPosition({ entityType, entityId, lat, lon, alt_m }) {
  try {
    await apiJson('/nntpf-position/v1/reports', {
      method: 'POST',
      body: JSON.stringify({
        entity_type: entityType,
        entity_id: entityId,
        position: { lat: Number(lat), lon: Number(lon), alt_m: Number(alt_m || 0) },
        fix_source: 'GNSS',
      }),
    });
    showToast(`Updated ${entityType} ${entityId} -> (${Number(lat).toFixed(5)}, ${Number(lon).toFixed(5)})`, 'ok');
    scheduleSnapshotSync(220);
  } catch (err) {
    showToast(`Position report failed: ${err.message}`, 'error');
  }
}

async function handleDragReposition(payload) {
  await reportEntityPosition(payload);
}

// ----------------------------------------------------------------------------
// Right Sidebar Inspector Rendering
// ----------------------------------------------------------------------------

function updateInspectorLiveKinematicsOnly() {
  const { type, id } = state.selection;
  const entity = type === 'node' ? state.nodesById.get(id) : type === 'platform' ? state.platformsById.get(id) : null;
  if (!entity) return;
  const setTxt = (sel, txt) => {
    const el = dom.inspectorBody.querySelector(sel);
    if (el) el.textContent = txt;
  };
  setTxt('[data-live="lat"]', fmtCoord(entity.position?.lat));
  setTxt('[data-live="lon"]', fmtCoord(entity.position?.lon));
  setTxt('[data-live="alt"]', fmtNum(entity.position?.alt_m, 1, ' m'));
  setTxt('[data-live="speed"]', fmtNum(entity.velocity?.speed_mps, 1, ' m/s'));
  setTxt('[data-live="heading"]', fmtNum(entity.velocity?.heading_deg, 1, '°'));
  setTxt('[data-live="vspeed"]', fmtNum(entity.velocity?.vertical_speed_mps, 1, ' m/s'));
}

function renderInspector(scrollTop = false) {
  const { type, id } = state.selection;
  if (!type || !id) {
    dom.inspectorTypeBadge.classList.add('hidden');
    dom.btnClearSelection.classList.add('hidden');
    dom.inspectorBody.innerHTML = `
      <div class="empty-inspector">
        <div class="empty-title">No Entity Selected</div>
        <p>Click any node, cell, IAB route, or platform on the map, graph, or explorer to inspect 3GPP identifiers, kinematics, and end-to-end forwarding paths.</p>
        <p class="empty-tip">Tip: Hold <strong>Shift + Drag</strong> on any node on the map to inject live position updates.</p>
      </div>
    `;
    return;
  }

  dom.inspectorTypeBadge.textContent = type.toUpperCase();
  dom.inspectorTypeBadge.classList.remove('hidden');
  dom.btnClearSelection.classList.remove('hidden');

  let html = '';
  if (type === 'node') html = buildNodeInspectorHtml(state.nodesById.get(id));
  else if (type === 'cell') html = buildCellInspectorHtml(state.cellsById.get(id), state.lastCellDetails);
  else if (type === 'route') html = buildRouteInspectorHtml(state.routesById.get(id), state.lastRouteDetails);
  else if (type === 'platform') html = buildPlatformInspectorHtml(state.platformsById.get(id));
  else if (type === 'link') html = buildLinkInspectorHtml(state.linksById.get(id));

  dom.inspectorBody.innerHTML = html || '<div class="empty-placeholder">Entity no longer exists in snapshot.</div>';
  if (scrollTop) dom.inspectorBody.scrollTop = 0;
}

function buildNodeInspectorHtml(node) {
  if (!node) return '';
  const connectedLinks = (state.snapshot.links || []).filter(
    (l) => l.source_node_id === node.node_id || l.target_node_id === node.node_id
  );
  const canTrace = ['UE', 'DU', 'RU', 'CU'].includes(String(node.layer || '').toUpperCase());
  const pos = node.position || {};
  const vel = node.velocity || {};
  const unc = node.uncertainty || {};
  const path = state.lastPathResult && state.lastPathResult.start_node_id === node.node_id
    ? state.lastPathResult
    : null;

  const metaEntries = node.metadata && typeof node.metadata === 'object'
    ? Object.entries(node.metadata)
    : [];

  return `
    <div class="insp-card insp-hero">
      <div class="insp-hero-top">
        <div>
          <div class="insp-name">${escapeHtml(node.name || node.node_id)}</div>
          <div class="insp-id">${escapeHtml(node.node_id)}</div>
        </div>
        <span class="state-badge state-${escapeHtml(node.state || 'ONLINE')}">${escapeHtml(node.state || 'ONLINE')}</span>
      </div>
      <div class="insp-badges">
        <span class="layer-tag layer-${escapeHtml(node.layer)}">${escapeHtml(node.layer)}</span>
        <span class="mini-badge">${escapeHtml(node.node_type || 'NODE')}</span>
        ${node.position_inherited_from_platform ? '<span class="mini-badge">Inherited Pos</span>' : ''}
      </div>
      <div class="insp-actions">
        ${canTrace ? `<button class="insp-btn insp-btn-primary" type="button" data-trace-node="${escapeHtml(node.node_id)}">Trace Path to UPF</button>` : ''}
        <button class="insp-btn" type="button" data-focus-node="${escapeHtml(node.node_id)}">Focus Map</button>
        <button class="insp-btn" type="button" data-history-node="${escapeHtml(node.node_id)}">Load Trail</button>
      </div>
    </div>

    ${path ? buildPathBreakdownHtml(path) : ''}

    <div class="insp-card">
      <div class="insp-section-title">3GPP Identifiers</div>
      <div class="kv-grid">
        <div class="kv-item"><span class="kv-label">PLMN / TAC</span><span class="kv-val">${escapeHtml(node.plmn || '--')} / ${escapeHtml(node.tac ?? '--')}</span></div>
        <div class="kv-item"><span class="kv-label">gNB-ID</span><span class="kv-val">${escapeHtml(node.gnb_id ?? '--')}</span></div>
        <div class="kv-item"><span class="kv-label">gNB-DU-ID</span><span class="kv-val">${escapeHtml(node.gnb_du_id ?? '--')}</span></div>
        <div class="kv-item"><span class="kv-label">BAP Address</span><span class="kv-val">${escapeHtml(node.bap_address || '--')}</span></div>
        <div class="kv-item full"><span class="kv-label">SUPI</span><span class="kv-val">${escapeHtml(node.supi || '--')}</span></div>
        <div class="kv-item">
          <span class="kv-label">Serving Cell</span>
          <span class="kv-val">${node.serving_cell_id ? `<span class="kv-link" data-select-type="cell" data-select-id="${escapeHtml(node.serving_cell_id)}">${escapeHtml(node.serving_cell_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item">
          <span class="kv-label">Platform</span>
          <span class="kv-val">${node.platform_id ? `<span class="kv-link" data-select-type="platform" data-select-id="${escapeHtml(node.platform_id)}">${escapeHtml(node.platform_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item full"><span class="kv-label">IP Addresses</span><span class="kv-val wrap">${escapeHtml((node.ip_addresses || []).join(', ') || '--')}</span></div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Live Kinematics &amp; Uncertainty</div>
      <div class="kv-grid">
        <div class="kv-item"><span class="kv-label">Latitude</span><span class="kv-val" data-live="lat">${fmtCoord(pos.lat)}</span></div>
        <div class="kv-item"><span class="kv-label">Longitude</span><span class="kv-val" data-live="lon">${fmtCoord(pos.lon)}</span></div>
        <div class="kv-item"><span class="kv-label">Altitude</span><span class="kv-val" data-live="alt">${fmtNum(pos.alt_m, 1, ' m')}</span></div>
        <div class="kv-item"><span class="kv-label">Speed</span><span class="kv-val" data-live="speed">${fmtNum(vel.speed_mps, 1, ' m/s')}</span></div>
        <div class="kv-item"><span class="kv-label">Heading</span><span class="kv-val" data-live="heading">${fmtNum(vel.heading_deg, 1, '°')}</span></div>
        <div class="kv-item"><span class="kv-label">Vert Speed</span><span class="kv-val" data-live="vspeed">${fmtNum(vel.vertical_speed_mps, 1, ' m/s')}</span></div>
        <div class="kv-item"><span class="kv-label">Fix Source</span><span class="kv-val">${escapeHtml(node.fix_source || '--')}</span></div>
        <div class="kv-item"><span class="kv-label">Inherited</span><span class="kv-val">${node.position_inherited_from_platform ? 'Yes (Platform)' : 'No (Direct)'}</span></div>
        <div class="kv-item"><span class="kv-label">Horiz / Vert Unc</span><span class="kv-val">${fmtNum(unc.horizontal_m, 1, 'm')} / ${fmtNum(unc.vertical_m, 1, 'm')}</span></div>
        <div class="kv-item"><span class="kv-label">Confidence / GAD</span><span class="kv-val">${unc.confidence_pct != null ? `${unc.confidence_pct}%` : '--'} · ${escapeHtml(unc.gad_shape || '--')}</span></div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Override Position (POST /nntpf-position/v1/reports)</div>
      <form class="pos-form" data-pos-form="node" data-entity-id="${escapeHtml(node.node_id)}">
        <div class="pos-field">
          <label>Lat</label>
          <input type="number" step="0.00001" name="lat" value="${pos.lat != null ? Number(pos.lat).toFixed(6) : ''}" required />
        </div>
        <div class="pos-field">
          <label>Lon</label>
          <input type="number" step="0.00001" name="lon" value="${pos.lon != null ? Number(pos.lon).toFixed(6) : ''}" required />
        </div>
        <div class="pos-field">
          <label>Alt (m)</label>
          <input type="number" step="0.5" name="alt_m" value="${pos.alt_m != null ? Number(pos.alt_m).toFixed(1) : '0'}" required />
        </div>
        <div class="pos-form-actions">
          <button type="submit" class="insp-btn insp-btn-primary">Apply Position</button>
        </div>
      </form>
    </div>

    ${connectedLinks.length > 0 ? `
      <div class="insp-card">
        <div class="insp-section-title">Connected Links (${connectedLinks.length})</div>
        <div class="hop-list">
          ${connectedLinks.map((l) => {
            const peer = l.source_node_id === node.node_id ? l.target_node_id : l.source_node_id;
            const style = INTERFACE_STYLES[l.interface_type] || { label: l.interface_type };
            return `
              <div class="hop-row" data-select-type="link" data-select-id="${escapeHtml(l.link_id)}">
                <span class="hop-idx">${escapeHtml(style.label)}</span>
                <span class="hop-main">→ ${escapeHtml(peer)}</span>
                <span class="hop-meta">${l.distance_m != null ? formatDistance(l.distance_m) : escapeHtml(l.state)}</span>
              </div>
            `;
          }).join('')}
        </div>
      </div>
    ` : ''}

    ${metaEntries.length > 0 ? `
      <div class="insp-card">
        <div class="insp-section-title">Metadata</div>
        <div class="kv-grid">
          ${metaEntries.map(([k, v]) => `
            <div class="kv-item">
              <span class="kv-label">${escapeHtml(k)}</span>
              <span class="kv-val wrap">${escapeHtml(typeof v === 'object' ? JSON.stringify(v) : v)}</span>
            </div>
          `).join('')}
        </div>
      </div>
    ` : ''}
  `;
}

function buildPathBreakdownHtml(path) {
  const hops = Array.isArray(path.hops) ? path.hops : [];
  return `
    <div class="insp-card">
      <div class="insp-section-title">End-to-End Path Trace → ${escapeHtml(path.target_node_id || 'UPF')}</div>
      <div class="path-summary-bar">
        <span class="state-badge state-${path.reachable ? 'ONLINE' : 'DOWN'}">${path.reachable ? 'REACHABLE' : 'UNREACHABLE'}</span>
        <span>${escapeHtml(path.hop_count ?? hops.length)} hops</span>
        <span>${formatDistance(path.total_distance_m)}</span>
        <span>${fmtNum(path.estimated_latency_ms, 1, ' ms')}</span>
      </div>
      ${hops.length > 0 ? `
        <div class="hop-list">
          ${hops.map((h, i) => {
            const fromId = h.from_node_id || h.source_node_id || (path.node_ids || [])[i] || '';
            const toId = h.to_node_id || h.target_node_id || (path.node_ids || [])[i + 1] || '';
            const iface = h.interface_type || h.link_type || 'HOP';
            return `
              <div class="hop-row" data-select-type="node" data-select-id="${escapeHtml(toId || fromId)}">
                <span class="hop-idx">#${i + 1}</span>
                <span class="hop-main">${escapeHtml(fromId)} → ${escapeHtml(toId)}</span>
                <span class="hop-meta">${escapeHtml(iface)}${h.latency_ms != null ? ` · ${fmtNum(h.latency_ms, 1, 'ms')}` : ''}</span>
              </div>
            `;
          }).join('')}
        </div>
      ` : (path.node_ids?.length > 0 ? `
        <div class="chip-list">
          ${path.node_ids.map((nid) => `<span class="entity-chip" data-select-type="node" data-select-id="${escapeHtml(nid)}">${escapeHtml(nid)}</span>`).join('')}
        </div>
      ` : '')}
    </div>
  `;
}

function buildCellInspectorHtml(cell, details) {
  const c = details?.cell || cell;
  if (!c) return '';
  const sec = c.sector || {};
  const attachedUes = details?.attached_ues
    ? details.attached_ues.map((u) => u.node_id)
    : (c.attached_ue_ids || []);

  return `
    <div class="insp-card insp-hero">
      <div class="insp-hero-top">
        <div>
          <div class="insp-name">${escapeHtml(c.cell_id)}</div>
          <div class="insp-id">NR-CGI: ${escapeHtml(c.nr_cgi || '--')}</div>
        </div>
        <span class="state-badge state-${escapeHtml(c.state || 'ACTIVE')}">${escapeHtml(c.state || 'ACTIVE')}</span>
      </div>
      <div class="insp-badges">
        <span class="layer-tag layer-RU">PCI ${escapeHtml(c.pci ?? '?')}</span>
        <span class="mini-badge">${escapeHtml(c.band || 'n78')}</span>
        ${c.iab_support ? '<span class="mini-badge">IAB</span>' : ''}
        ${c.mobile_iab_support || c.mobile_iab_cell ? '<span class="mini-badge">mIAB</span>' : ''}
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">RF &amp; 3GPP Cell Configuration</div>
      <div class="kv-grid">
        <div class="kv-item"><span class="kv-label">PLMN / TAC</span><span class="kv-val">${escapeHtml(c.plmn || '--')} / ${escapeHtml(c.tac ?? '--')}</span></div>
        <div class="kv-item"><span class="kv-label">DL ARFCN</span><span class="kv-val">${escapeHtml(c.dl_arfcn ?? '--')}</span></div>
        <div class="kv-item"><span class="kv-label">BW / SCS</span><span class="kv-val">${escapeHtml(c.bandwidth_mhz ?? '--')} MHz / ${escapeHtml(c.scs_khz ?? '--')} kHz</span></div>
        <div class="kv-item"><span class="kv-label">Tx Power</span><span class="kv-val">${fmtNum(sec.tx_power_dbm, 1, ' dBm')}</span></div>
        <div class="kv-item"><span class="kv-label">Sector</span><span class="kv-val">${sec.omni ? 'Omni 360°' : `Az ${fmtNum(sec.azimuth_deg, 0, '°')} / BW ${fmtNum(sec.beamwidth_deg, 0, '°')}`}</span></div>
        <div class="kv-item"><span class="kv-label">Range</span><span class="kv-val">${formatDistance(sec.range_m)}</span></div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Serving RAN Elements</div>
      <div class="kv-grid">
        <div class="kv-item">
          <span class="kv-label">CU-CP Node</span>
          <span class="kv-val">${c.cu_cp_node_id ? `<span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(c.cu_cp_node_id)}">${escapeHtml(c.cu_cp_node_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item">
          <span class="kv-label">DU Node</span>
          <span class="kv-val">${c.du_node_id ? `<span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(c.du_node_id)}">${escapeHtml(c.du_node_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item full">
          <span class="kv-label">RU Node</span>
          <span class="kv-val">${c.ru_node_id ? `<span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(c.ru_node_id)}">${escapeHtml(c.ru_node_id)}</span>` : '--'}</span>
        </div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Attached UEs / IAB-MTs (${attachedUes.length})</div>
      ${attachedUes.length > 0 ? `
        <div class="chip-list">
          ${attachedUes.map((uid) => `<span class="entity-chip" data-select-type="node" data-select-id="${escapeHtml(uid)}">${escapeHtml(uid)}</span>`).join('')}
        </div>
      ` : '<div class="kv-label">No UEs currently attached.</div>'}
    </div>
  `;
}

function buildRouteInspectorHtml(route, details) {
  const r = details?.route || route;
  if (!r) return '';
  const hopNodeIds = r.hop_node_ids || (details?.nodes || []).map((n) => n.node_id);
  const hopBaps = r.hop_bap_addresses || [];

  return `
    <div class="insp-card insp-hero">
      <div class="insp-hero-top">
        <div>
          <div class="insp-name">${escapeHtml(r.route_id)}</div>
          <div class="insp-id">BAP Routing ID: ${escapeHtml(r.bap_routing_id || '--')}</div>
        </div>
        <span class="state-badge state-${escapeHtml(r.state || 'ACTIVE')}">${escapeHtml(r.state || 'ACTIVE')}</span>
      </div>
      <div class="insp-badges">
        <span class="state-badge state-${escapeHtml(r.path_role || 'MCG_PRIMARY')}">${escapeHtml(r.path_role || 'MCG_PRIMARY')}</span>
        <span class="mini-badge">${escapeHtml(r.direction || 'BIDIR')}</span>
        <span class="mini-badge">Path #${escapeHtml(r.path_id ?? '--')}</span>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">BAP Routing Parameters</div>
      <div class="kv-grid">
        <div class="kv-item"><span class="kv-label">Source BAP</span><span class="kv-val">${escapeHtml(r.source_bap_address || '--')}</span></div>
        <div class="kv-item"><span class="kv-label">Dest BAP</span><span class="kv-val">${escapeHtml(r.dest_bap_address || '--')}</span></div>
        <div class="kv-item"><span class="kv-label">Hop Count</span><span class="kv-val">${escapeHtml(r.hop_count ?? hopNodeIds.length)}</span></div>
        <div class="kv-item"><span class="kv-label">Total Dist</span><span class="kv-val">${formatDistance(details?.total_distance_m)}</span></div>
        <div class="kv-item">
          <span class="kv-label">F1-Term CU</span>
          <span class="kv-val">${r.f1_terminating_cu_id ? `<span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(r.f1_terminating_cu_id)}">${escapeHtml(r.f1_terminating_cu_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item">
          <span class="kv-label">Non-F1 CU</span>
          <span class="kv-val">${r.non_f1_terminating_cu_id ? `<span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(r.non_f1_terminating_cu_id)}">${escapeHtml(r.non_f1_terminating_cu_id)}</span>` : '--'}</span>
        </div>
        <div class="kv-item full"><span class="kv-label">DSCPs</span><span class="kv-val wrap">${escapeHtml((r.dscp_list || []).join(', ') || '--')}</span></div>
        <div class="kv-item full"><span class="kv-label">TNL IPv4 Addrs</span><span class="kv-val wrap">${escapeHtml((r.tnl_ipv4_addrs || []).join(', ') || '--')}</span></div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Hop Chain (${hopNodeIds.length} nodes)</div>
      <div class="hop-list">
        ${hopNodeIds.map((nid, idx) => `
          <div class="hop-row" data-select-type="node" data-select-id="${escapeHtml(nid)}">
            <span class="hop-idx">H${idx}</span>
            <span class="hop-main">${escapeHtml(nid)}</span>
            <span class="hop-meta">${escapeHtml(hopBaps[idx] || '')}</span>
          </div>
        `).join('')}
      </div>
    </div>
  `;
}

function buildPlatformInspectorHtml(plat) {
  if (!plat) return '';
  const hosted = (state.snapshot.nodes || []).filter((n) => n.platform_id === plat.platform_id);
  const pos = plat.position || {};
  const vel = plat.velocity || {};

  return `
    <div class="insp-card insp-hero">
      <div class="insp-hero-top">
        <div>
          <div class="insp-name">${escapeHtml(plat.name || plat.platform_id)}</div>
          <div class="insp-id">${escapeHtml(plat.platform_id)}</div>
        </div>
        <span class="layer-tag layer-DU">${escapeHtml(plat.platform_type || 'PLATFORM')}</span>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Platform Kinematics</div>
      <div class="kv-grid">
        <div class="kv-item"><span class="kv-label">Latitude</span><span class="kv-val" data-live="lat">${fmtCoord(pos.lat)}</span></div>
        <div class="kv-item"><span class="kv-label">Longitude</span><span class="kv-val" data-live="lon">${fmtCoord(pos.lon)}</span></div>
        <div class="kv-item"><span class="kv-label">Altitude</span><span class="kv-val" data-live="alt">${fmtNum(pos.alt_m, 1, ' m')}</span></div>
        <div class="kv-item"><span class="kv-label">Speed</span><span class="kv-val" data-live="speed">${fmtNum(vel.speed_mps, 1, ' m/s')}</span></div>
        <div class="kv-item"><span class="kv-label">Heading</span><span class="kv-val" data-live="heading">${fmtNum(vel.heading_deg, 1, '°')}</span></div>
        <div class="kv-item"><span class="kv-label">Fix Source</span><span class="kv-val">${escapeHtml(plat.fix_source || '--')}</span></div>
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Co-Located Modules (${hosted.length})</div>
      <div class="chip-list">
        ${hosted.map((n) => `<span class="entity-chip" data-select-type="node" data-select-id="${escapeHtml(n.node_id)}">${escapeHtml(n.name || n.node_id)} (${escapeHtml(n.layer)})</span>`).join('')}
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Override Platform Position</div>
      <form class="pos-form" data-pos-form="platform" data-entity-id="${escapeHtml(plat.platform_id)}">
        <div class="pos-field">
          <label>Lat</label>
          <input type="number" step="0.00001" name="lat" value="${pos.lat != null ? Number(pos.lat).toFixed(6) : ''}" required />
        </div>
        <div class="pos-field">
          <label>Lon</label>
          <input type="number" step="0.00001" name="lon" value="${pos.lon != null ? Number(pos.lon).toFixed(6) : ''}" required />
        </div>
        <div class="pos-field">
          <label>Alt (m)</label>
          <input type="number" step="0.5" name="alt_m" value="${pos.alt_m != null ? Number(pos.alt_m).toFixed(1) : '0'}" required />
        </div>
        <div class="pos-form-actions">
          <button type="submit" class="insp-btn insp-btn-primary">Move Platform</button>
        </div>
      </form>
    </div>
  `;
}

function buildLinkInspectorHtml(link) {
  if (!link) return '';
  return `
    <div class="insp-card insp-hero">
      <div class="insp-hero-top">
        <div>
          <div class="insp-name">${escapeHtml(link.interface_type)} Link</div>
          <div class="insp-id">${escapeHtml(link.link_id)}</div>
        </div>
        <span class="state-badge state-${escapeHtml(link.state || 'UP')}">${escapeHtml(link.state || 'UP')}</span>
      </div>
      <div class="insp-badges">
        <span class="mini-badge">${escapeHtml(inferLinkPlane(link))}</span>
        ${link.bap_rlc_channel_id != null ? `<span class="mini-badge">BH RLC CH ${escapeHtml(link.bap_rlc_channel_id)}</span>` : ''}
      </div>
    </div>

    <div class="insp-card">
      <div class="insp-section-title">Endpoints &amp; Telemetry</div>
      <div class="kv-grid">
        <div class="kv-item">
          <span class="kv-label">Source</span>
          <span class="kv-val"><span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(link.source_node_id)}">${escapeHtml(link.source_node_id)}</span></span>
        </div>
        <div class="kv-item">
          <span class="kv-label">Target</span>
          <span class="kv-val"><span class="kv-link" data-select-type="node" data-select-id="${escapeHtml(link.target_node_id)}">${escapeHtml(link.target_node_id)}</span></span>
        </div>
        <div class="kv-item"><span class="kv-label">Distance</span><span class="kv-val">${formatDistance(link.distance_m)}</span></div>
        <div class="kv-item"><span class="kv-label">Latency</span><span class="kv-val">${fmtNum(link.latency_ms, 2, ' ms')}</span></div>
        <div class="kv-item"><span class="kv-label">RSRP</span><span class="kv-val">${fmtNum(link.rsrp_dbm, 1, ' dBm')}</span></div>
        <div class="kv-item"><span class="kv-label">SINR</span><span class="kv-val">${fmtNum(link.sinr_db, 1, ' dB')}</span></div>
        <div class="kv-item"><span class="kv-label">Attenuation</span><span class="kv-val">${fmtNum(link.atten_db, 1, ' dB')}</span></div>
        <div class="kv-item"><span class="kv-label">Metric</span><span class="kv-val">${escapeHtml(link.metric ?? '--')}</span></div>
        ${link.cell_id ? `
          <div class="kv-item full">
            <span class="kv-label">Cell</span>
            <span class="kv-val"><span class="kv-link" data-select-type="cell" data-select-id="${escapeHtml(link.cell_id)}">${escapeHtml(link.cell_id)}</span></span>
          </div>
        ` : ''}
      </div>
    </div>
  `;
}

// ----------------------------------------------------------------------------
// UI Event Bindings
// ----------------------------------------------------------------------------

function bindUIControls() {
  // Scenario selector
  dom.scenarioSelect.addEventListener('change', async () => {
    const scenarioId = dom.scenarioSelect.value;
    if (!scenarioId) return;
    try {
      await apiJson(`/nntpf-ops/v1/scenarios/${encodeURIComponent(scenarioId)}/load`, { method: 'POST' });
      state.activeScenario = scenarioId;
      showToast(`Loaded scenario: ${scenarioId}`, 'ok');
      await fetchSnapshot({ resetTrails: true, refit: true });
      await fetchScenarios();
    } catch (err) {
      showToast(`Failed to load scenario: ${err.message}`, 'error');
    }
  });

  // Simulation Play/Pause
  dom.btnSimToggle.addEventListener('click', async () => {
    const nextRunning = !state.simRunning;
    try {
      const res = await apiJson('/nntpf-ops/v1/simulation/control', {
        method: 'POST',
        body: JSON.stringify({ running: nextRunning }),
      });
      state.simRunning = typeof res?.simulation_running === 'boolean'
        ? res.simulation_running
        : (typeof res?.running === 'boolean' ? res.running : nextRunning);
      updateSimulationControlsUI();
      showToast(state.simRunning ? 'Mobility simulation running' : 'Mobility simulation paused', 'info');
    } catch (err) {
      showToast(`Simulation control failed: ${err.message}`, 'error');
    }
  });

  // Simulation Speed
  dom.speedSelect.addEventListener('change', async () => {
    const speed = Number(dom.speedSelect.value);
    try {
      await apiJson('/nntpf-ops/v1/simulation/control', {
        method: 'POST',
        body: JSON.stringify({ speed }),
      });
      state.simSpeed = speed;
      showToast(`Simulation speed set to ${speed}x`, 'info');
    } catch (err) {
      showToast(`Speed change failed: ${err.message}`, 'error');
    }
  });

  // Quick Operational Actions
  document.querySelectorAll('[data-action]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const action = btn.getAttribute('data-action');
      try {
        const res = await apiJson('/nntpf-ops/v1/simulation/action', {
          method: 'POST',
          body: JSON.stringify({ action }),
        });
        showToast(res?.message || res?.summary || `Executed action: ${action}`, 'ok');
        scheduleSnapshotSync(200);
      } catch (err) {
        showToast(`Action ${action} failed: ${err.message}`, 'error');
      }
    });
  });

  // View Switcher (Split / Map / Topology)
  document.querySelectorAll('.seg-btn[data-view]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.getAttribute('data-view');
      state.viewMode = mode;
      dom.stageContainer.setAttribute('data-view', mode);
      document.querySelectorAll('.seg-btn[data-view]').forEach((b) => {
        b.classList.toggle('active', b === btn);
      });
      requestAnimationFrame(() => {
        mapView.resize();
        graphView.resize();
      });
    });
  });

  // Map & Graph Canvas Toolbar Buttons
  document.getElementById('btnMapZoomIn').addEventListener('click', () => mapView.zoomIn());
  document.getElementById('btnMapZoomOut').addEventListener('click', () => mapView.zoomOut());
  document.getElementById('btnMapFit').addEventListener('click', () => mapView.fitToContent());
  document.getElementById('btnGraphZoomIn').addEventListener('click', () => graphView.zoomIn());
  document.getElementById('btnGraphZoomOut').addEventListener('click', () => graphView.zoomOut());
  document.getElementById('btnGraphFit').addEventListener('click', () => graphView.fitToContent());

  const setTilesEnabled = (enabled) => {
    state.filters.showTiles = enabled;
    dom.toggleTiles.checked = enabled;
    dom.btnMapTilesQuick.classList.toggle('active', enabled);
    mapView.setFilters({ showTiles: enabled });
  };
  dom.toggleTiles.addEventListener('change', () => setTilesEnabled(dom.toggleTiles.checked));
  dom.btnMapTilesQuick.addEventListener('click', () => setTilesEnabled(!state.filters.showTiles));

  // Overlay toggles
  dom.toggleSectors.addEventListener('change', () => {
    state.filters.showSectors = dom.toggleSectors.checked;
    mapView.setFilters({ showSectors: state.filters.showSectors });
  });
  dom.toggleTrails.addEventListener('change', () => {
    state.filters.showTrails = dom.toggleTrails.checked;
    mapView.setFilters({ showTrails: state.filters.showTrails });
  });
  dom.toggleGeofences.addEventListener('change', () => {
    state.filters.showGeofences = dom.toggleGeofences.checked;
    mapView.setFilters({ showGeofences: state.filters.showGeofences });
  });

  // Layer Filter Checkboxes
  document.querySelectorAll('input[data-filter-layer]').forEach((cb) => {
    cb.addEventListener('change', () => {
      const layer = cb.getAttribute('data-filter-layer');
      if (cb.checked) state.filters.layers.add(layer);
      else state.filters.layers.delete(layer);
      mapView.setFilters({ layers: state.filters.layers });
      graphView.setFilters({ layers: state.filters.layers });
      renderExplorerList();
    });
  });

  // Interface Plane Filter Checkboxes
  document.querySelectorAll('input[data-filter-plane]').forEach((cb) => {
    cb.addEventListener('change', () => {
      const plane = cb.getAttribute('data-filter-plane');
      if (cb.checked) state.filters.planes.add(plane);
      else state.filters.planes.delete(plane);
      mapView.setFilters({ planes: state.filters.planes });
      graphView.setFilters({ planes: state.filters.planes });
    });
  });

  // Search Input
  dom.searchInput.addEventListener('input', () => {
    state.filters.search = dom.searchInput.value;
    dom.btnClearSearch.classList.toggle('hidden', !state.filters.search);
    renderExplorerList();
  });
  dom.btnClearSearch.addEventListener('click', () => {
    dom.searchInput.value = '';
    state.filters.search = '';
    dom.btnClearSearch.classList.add('hidden');
    renderExplorerList();
  });

  // Explorer Tabs
  document.querySelectorAll('.tab-btn[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.explorerTab = btn.getAttribute('data-tab');
      document.querySelectorAll('.tab-btn[data-tab]').forEach((b) => b.classList.toggle('active', b === btn));
      renderExplorerList();
    });
  });

  // Explorer Item Clicks (delegated)
  dom.explorerList.addEventListener('click', (e) => {
    const row = e.target.closest('[data-select-type]');
    if (!row) return;
    selectEntity(row.getAttribute('data-select-type'), row.getAttribute('data-select-id'), { focusMap: true });
  });

  // Inspector Interactive Actions (delegated)
  dom.inspectorBody.addEventListener('click', (e) => {
    const traceBtn = e.target.closest('[data-trace-node]');
    if (traceBtn) {
      tracePathToUpf(traceBtn.getAttribute('data-trace-node'));
      return;
    }

    const focusBtn = e.target.closest('[data-focus-node]');
    if (focusBtn) {
      const n = state.nodesById.get(focusBtn.getAttribute('data-focus-node'));
      if (n?.position) mapView.focusPosition(n.position.lat, n.position.lon, Math.max(mapView.zoom, 15.5));
      return;
    }

    const histBtn = e.target.closest('[data-history-node]');
    if (histBtn) {
      loadNodeHistory(histBtn.getAttribute('data-history-node'), { silent: false });
      return;
    }

    const selEl = e.target.closest('[data-select-type]');
    if (selEl) {
      selectEntity(selEl.getAttribute('data-select-type'), selEl.getAttribute('data-select-id'), { focusMap: true });
    }
  });

  // Inspector Position Override Form Submit (delegated)
  dom.inspectorBody.addEventListener('submit', async (e) => {
    const form = e.target.closest('form[data-pos-form]');
    if (!form) return;
    e.preventDefault();
    const entityType = form.getAttribute('data-pos-form');
    const entityId = form.getAttribute('data-entity-id');
    const fd = new FormData(form);
    const lat = Number(fd.get('lat'));
    const lon = Number(fd.get('lon'));
    const alt_m = Number(fd.get('alt_m') || 0);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
      showToast('Invalid latitude or longitude', 'error');
      return;
    }
    await reportEntityPosition({ entityType, entityId, lat, lon, alt_m });
  });

  // Clear Selection & Clear Highlight
  dom.btnClearSelection.addEventListener('click', clearSelection);
  document.getElementById('btnClearHighlightMap').addEventListener('click', () => clearHighlight(true));
  document.getElementById('btnClearHighlightGraph').addEventListener('click', () => clearHighlight(true));

  // Event Feed Controls & Entity Jump
  dom.btnPauseEvents.addEventListener('click', () => {
    state.eventsPaused = !state.eventsPaused;
    dom.btnPauseEvents.textContent = state.eventsPaused ? 'Resume' : 'Pause';
    dom.btnPauseEvents.classList.toggle('active', state.eventsPaused);
    if (!state.eventsPaused) renderEventFeed();
  });

  dom.btnClearEvents.addEventListener('click', () => {
    state.events = [];
    dom.eventCountBadge.textContent = '0';
    renderEventFeed();
  });

  dom.eventFeed.addEventListener('click', (e) => {
    const el = e.target.closest('[data-jump-entity]');
    if (!el) return;
    const id = el.getAttribute('data-jump-entity');
    if (state.nodesById.has(id)) selectEntity('node', id, { focusMap: true });
    else if (state.cellsById.has(id)) selectEntity('cell', id, { focusMap: true });
    else if (state.routesById.has(id)) selectEntity('route', id);
    else if (state.platformsById.has(id)) selectEntity('platform', id, { focusMap: true });
    else if (state.linksById.has(id)) selectEntity('link', id);
  });
}

// ----------------------------------------------------------------------------
// Bootstrap
// ----------------------------------------------------------------------------

async function init() {
  bindUIControls();
  await Promise.all([fetchScenarios(), fetchSnapshot({ refit: true })]);
  connectWebSocket();
}

init();
