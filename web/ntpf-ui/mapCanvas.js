// ============================================================================
// mapCanvas.js — High-DPI Geospatial Tactical Map (WGS-84 / Web Mercator)
// ============================================================================

export const LAYER_COLORS = {
  CORE: '#f59e0b',
  CU: '#8b5cf6',
  DU: '#38bdf8',
  RU: '#14b8a6',
  UE: '#10b981',
};

export const STATE_COLORS = {
  ONLINE: '#10b981',
  UP: '#10b981',
  ACTIVE: '#10b981',
  DEGRADED: '#f59e0b',
  STALE: '#94a3b8',
  OFFLINE: '#f43f5e',
  DOWN: '#f43f5e',
};

export const INTERFACE_STYLES = {
  UU_BH_MCG: { color: '#22d3ee', label: 'BH-MCG', width: 2.6, animated: true, dash: [8, 5] },
  UU_BH_SCG: { color: '#e879f9', label: 'BH-SCG', width: 2.4, animated: true, dash: [8, 5] },
  UU_ACCESS: { color: '#10b981', label: 'Uu', width: 2.1, animated: true, dash: [6, 5] },
  F1_C: { color: '#60a5fa', label: 'F1-C', width: 1.7, animated: false, dash: [4, 3] },
  F1_U: { color: '#3b82f6', label: 'F1-U', width: 2.1, animated: false, dash: null },
  E1: { color: '#a78bfa', label: 'E1', width: 1.6, animated: false, dash: [4, 3] },
  XN_C: { color: '#c084fc', label: 'Xn-C', width: 1.8, animated: false, dash: [5, 4] },
  XN_U: { color: '#a855f7', label: 'Xn-U', width: 2.0, animated: false, dash: null },
  N2: { color: '#fbbf24', label: 'N2', width: 1.7, animated: false, dash: [4, 3] },
  N3: { color: '#f59e0b', label: 'N3', width: 2.2, animated: false, dash: null },
  N4: { color: '#d97706', label: 'N4', width: 1.6, animated: false, dash: [3, 3] },
  SBI: { color: '#b45309', label: 'SBI', width: 1.2, animated: false, dash: [2, 3] },
  O_FH: { color: '#2dd4bf', label: 'O-FH', width: 1.9, animated: false, dash: null },
  COLOCATED_IPC: { color: '#64748b', label: 'IPC', width: 1.3, animated: false, dash: [2, 3] },
};

export function inferLinkPlane(link) {
  if (link?.plane) {
    const p = String(link.plane).toUpperCase().replace(/[\s-]+/g, '_');
    if (['CONTROL', 'USER', 'RF_ACCESS', 'RF_BACKHAUL', 'FRONTHAUL', 'INTERNAL'].includes(p)) {
      return p;
    }
    if (p === 'CP' || p === 'CONTROL_PLANE') return 'CONTROL';
    if (p === 'UP' || p === 'USER_PLANE') return 'USER';
  }
  const it = String(link?.interface_type || '').toUpperCase();
  if (it === 'UU_ACCESS') return 'RF_ACCESS';
  if (it === 'UU_BH_MCG' || it === 'UU_BH_SCG') return 'RF_BACKHAUL';
  if (it === 'O_FH') return 'FRONTHAUL';
  if (it === 'COLOCATED_IPC') return 'INTERNAL';
  if (['N3', 'N4', 'F1_U', 'XN_U'].includes(it)) return 'USER';
  return 'CONTROL';
}

export function formatDistance(meters) {
  if (meters == null || Number.isNaN(Number(meters))) return '--';
  const m = Number(meters);
  if (m >= 1000) return `${(m / 1000).toFixed(2)} km`;
  return `${Math.round(m)} m`;
}

function clampLat(lat) {
  return Math.max(-85.05112878, Math.min(85.05112878, lat));
}

function latLonToWorld(lat, lon) {
  const cLat = clampLat(lat);
  const sin = Math.sin((cLat * Math.PI) / 180);
  const x = (lon + 180) / 360;
  const y = 0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI);
  return { x, y };
}

function worldToLatLon(x, y) {
  const lon = x * 360 - 180;
  const n = Math.PI - 2 * Math.PI * y;
  const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
  return { lat, lon };
}

function metersPerPixel(lat, zoom) {
  return (156543.03392 * Math.cos((clampLat(lat) * Math.PI) / 180)) / Math.pow(2, zoom);
}

function formatCoord(val, posHem, negHem) {
  const hem = val >= 0 ? posHem : negHem;
  return `${Math.abs(val).toFixed(5)}°${hem}`;
}

function distToQuadBezier(px, py, x0, y0, cx, cy, x1, y1) {
  let minD2 = Infinity;
  const steps = 14;
  let prevX = x0;
  let prevY = y0;
  for (let i = 1; i <= steps; i++) {
    const t = i / steps;
    const mt = 1 - t;
    const bx = mt * mt * x0 + 2 * mt * t * cx + t * t * x1;
    const by = mt * mt * y0 + 2 * mt * t * cy + t * t * y1;
    const d2 = distToSegmentSq(px, py, prevX, prevY, bx, by);
    if (d2 < minD2) minD2 = d2;
    prevX = bx;
    prevY = by;
  }
  return Math.sqrt(minD2);
}

function distToSegmentSq(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  if (dx === 0 && dy === 0) return (px - x1) ** 2 + (py - y1) ** 2;
  let t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy);
  t = Math.max(0, Math.min(1, t));
  const nx = x1 + t * dx;
  const ny = y1 + t * dy;
  return (px - nx) ** 2 + (py - ny) ** 2;
}

export class TacticalMapCanvas {
  constructor(canvas, callbacks = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.callbacks = callbacks;

    this.width = 800;
    this.height = 600;
    this.dpr = window.devicePixelRatio || 1;

    // Camera state (Web Mercator center + zoom)
    this.centerLat = 37.422;
    this.centerLon = -122.084;
    this.zoom = 14.5;
    this.minZoom = 3;
    this.maxZoom = 19.5;
    this.hasFittedOnce = false;

    // Data snapshot & UI state references
    this.data = {
      platforms: [],
      nodes: [],
      cells: [],
      links: [],
      geofences: [],
      trails: new Map(),
    };
    this.filters = {
      layers: new Set(['CORE', 'CU', 'DU', 'RU', 'UE']),
      planes: new Set(['CONTROL', 'USER', 'RF_ACCESS', 'RF_BACKHAUL', 'FRONTHAUL', 'INTERNAL']),
      showSectors: true,
      showTrails: true,
      showGeofences: true,
      showTiles: false,
    };
    this.selection = { type: null, id: null };
    this.highlight = { mode: 'none', nodeIds: new Set(), linkIds: new Set(), cellIds: new Set() };

    // Smooth visual position interpolation per node_id
    this.visualPos = new Map(); // node_id -> { lat, lon }
    this.renderedNodes = new Map(); // node_id -> { sx, sy, node, r }
    this.renderedLinks = []; // { link, x0, y0, cx, cy, x1, y1 }

    // Tile cache with air-gapped fallback
    this.tiles = new Map(); // "z/x/y" -> { img, status: 'loading'|'loaded'|'error' }
    this.tileConsecutiveErrors = 0;
    this.tilesOfflineUntil = 0;

    // Pointer interaction state
    this.hovered = null; // { type: 'node'|'link'|'geofence', item, sx, sy }
    this.panning = false;
    this.panStart = null;
    this.draggingEntity = null; // { node, entityType, entityId, startLat, startLon, curLat, curLon, alt_m }
    this.mousePos = { x: 0, y: 0 };

    this._rafId = null;
    this._startTime = performance.now();

    this._bindEvents();
    this._resizeObserver = new ResizeObserver(() => this.resize());
    this._resizeObserver.observe(this.canvas.parentElement || this.canvas);
    this.resize();
    this._startLoop();
  }

  destroy() {
    if (this._rafId) cancelAnimationFrame(this._rafId);
    if (this._resizeObserver) this._resizeObserver.disconnect();
  }

  resize() {
    const parent = this.canvas.parentElement;
    if (!parent) return;
    const rect = parent.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    this.width = rect.width;
    this.height = rect.height;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.canvas.width = Math.round(this.width * this.dpr);
    this.canvas.height = Math.round(this.height * this.dpr);
  }

  setData({ platforms, nodes, cells, links, geofences, trails }, snapPositions = false) {
    this.data = {
      platforms: platforms || [],
      nodes: nodes || [],
      cells: cells || [],
      links: links || [],
      geofences: geofences || [],
      trails: trails || new Map(),
    };

    const presentIds = new Set();
    for (const node of this.data.nodes) {
      presentIds.add(node.node_id);
      if (node.position && Number.isFinite(node.position.lat) && Number.isFinite(node.position.lon)) {
        if (snapPositions || !this.visualPos.has(node.node_id)) {
          this.visualPos.set(node.node_id, { lat: node.position.lat, lon: node.position.lon });
        }
      }
    }
    for (const id of this.visualPos.keys()) {
      if (!presentIds.has(id)) this.visualPos.delete(id);
    }

    if (!this.hasFittedOnce && this.data.nodes.length > 0) {
      this.fitToContent();
      this.hasFittedOnce = true;
    }
  }

  setFilters(filters) {
    this.filters = { ...this.filters, ...filters };
    if (filters.showTiles) {
      this.tileConsecutiveErrors = 0;
      this.tilesOfflineUntil = 0;
    }
  }

  setSelection(selection) {
    this.selection = selection || { type: null, id: null };
  }

  setHighlight(highlight) {
    this.highlight = highlight || { mode: 'none', nodeIds: new Set(), linkIds: new Set(), cellIds: new Set() };
  }

  focusPosition(lat, lon, targetZoom = null) {
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    this.centerLat = clampLat(lat);
    this.centerLon = lon;
    if (targetZoom != null) {
      this.zoom = Math.max(this.minZoom, Math.min(this.maxZoom, targetZoom));
    }
  }

  zoomIn() {
    this.zoom = Math.min(this.maxZoom, this.zoom + 0.85);
  }

  zoomOut() {
    this.zoom = Math.max(this.minZoom, this.zoom - 0.85);
  }

  fitToContent() {
    const pts = [];
    for (const n of this.data.nodes) {
      if (n.position && Number.isFinite(n.position.lat) && Number.isFinite(n.position.lon)) {
        pts.push({ lat: n.position.lat, lon: n.position.lon });
      }
    }
    for (const g of this.data.geofences) {
      if (Number.isFinite(g.center_lat) && Number.isFinite(g.center_lon)) {
        const dLat = (g.radius_m || 200) / 111132;
        const dLon = (g.radius_m || 200) / Math.max(10000, 111412 * Math.cos((g.center_lat * Math.PI) / 180));
        pts.push({ lat: g.center_lat - dLat, lon: g.center_lon - dLon });
        pts.push({ lat: g.center_lat + dLat, lon: g.center_lon + dLon });
      }
    }
    if (pts.length === 0) return;

    let minLat = Infinity, maxLat = -Infinity;
    let minLon = Infinity, maxLon = -Infinity;
    for (const p of pts) {
      if (p.lat < minLat) minLat = p.lat;
      if (p.lat > maxLat) maxLat = p.lat;
      if (p.lon < minLon) minLon = p.lon;
      if (p.lon > maxLon) maxLon = p.lon;
    }

    this.centerLat = clampLat((minLat + maxLat) / 2);
    this.centerLon = (minLon + maxLon) / 2;

    const wMin = latLonToWorld(maxLat, minLon);
    const wMax = latLonToWorld(minLat, maxLon);
    const spanX = Math.max(wMax.x - wMin.x, 1e-6);
    const spanY = Math.max(wMax.y - wMin.y, 1e-6);

    const padW = Math.max(this.width * 0.58, 120);
    const padH = Math.max(this.height * 0.58, 120);
    const zX = Math.log2(padW / (256 * spanX));
    const zY = Math.log2(padH / (256 * spanY));
    const z = Math.min(zX, zY, 16.0);
    this.zoom = Math.max(this.minZoom, Math.min(this.maxZoom, Number.isFinite(z) ? z : 14.5));
  }

  latLonToScreen(lat, lon) {
    const scale = 256 * Math.pow(2, this.zoom);
    const c = latLonToWorld(this.centerLat, this.centerLon);
    const p = latLonToWorld(lat, lon);
    return {
      x: this.width / 2 + (p.x - c.x) * scale,
      y: this.height / 2 + (p.y - c.y) * scale,
    };
  }

  screenToLatLon(sx, sy) {
    const scale = 256 * Math.pow(2, this.zoom);
    const c = latLonToWorld(this.centerLat, this.centerLon);
    const wx = c.x + (sx - this.width / 2) / scale;
    const wy = c.y + (sy - this.height / 2) / scale;
    return worldToLatLon(wx, wy);
  }

  _bindEvents() {
    this.canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = this.canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const before = this.screenToLatLon(mx, my);
      const delta = -e.deltaY * 0.0018;
      this.zoom = Math.max(this.minZoom, Math.min(this.maxZoom, this.zoom + delta));
      const after = this.screenToLatLon(mx, my);
      this.centerLat = clampLat(this.centerLat + (before.lat - after.lat));
      this.centerLon += before.lon - after.lon;
    }, { passive: false });

    this.canvas.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      const rect = this.canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;

      // Shift+Drag repositions node or its parent platform live
      if (e.shiftKey) {
        const hit = this._hitTestNode(mx, my);
        if (hit) {
          const node = hit.node;
          const movePlatform = Boolean(node.position_inherited_from_platform && node.platform_id && !e.altKey);
          const pos = this.visualPos.get(node.node_id) || node.position || { lat: this.centerLat, lon: this.centerLon };
          this.draggingEntity = {
            node,
            entityType: movePlatform ? 'platform' : 'node',
            entityId: movePlatform ? node.platform_id : node.node_id,
            startLat: pos.lat,
            startLon: pos.lon,
            curLat: pos.lat,
            curLon: pos.lon,
            alt_m: node.position?.alt_m ?? 0,
          };
          this.canvas.style.cursor = 'move';
          return;
        }
      }

      this.panning = true;
      this.panStart = {
        x: mx,
        y: my,
        moved: false,
        centerWorld: latLonToWorld(this.centerLat, this.centerLon),
      };
    });

    window.addEventListener('mousemove', (e) => {
      const rect = this.canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const inside = mx >= 0 && my >= 0 && mx <= this.width && my <= this.height;
      this.mousePos = { x: mx, y: my };

      if (this.draggingEntity) {
        const ll = this.screenToLatLon(mx, my);
        this.draggingEntity.curLat = ll.lat;
        this.draggingEntity.curLon = ll.lon;
        if (this.callbacks.onCursorMove) {
          this.callbacks.onCursorMove(ll.lat, ll.lon);
        }
        return;
      }

      if (this.panning && this.panStart) {
        const dx = mx - this.panStart.x;
        const dy = my - this.panStart.y;
        if (Math.abs(dx) > 3 || Math.abs(dy) > 3) this.panStart.moved = true;
        const scale = 256 * Math.pow(2, this.zoom);
        const ll = worldToLatLon(
          this.panStart.centerWorld.x - dx / scale,
          this.panStart.centerWorld.y - dy / scale
        );
        this.centerLat = clampLat(ll.lat);
        this.centerLon = ll.lon;
        return;
      }

      if (inside) {
        const ll = this.screenToLatLon(mx, my);
        if (this.callbacks.onCursorMove) {
          this.callbacks.onCursorMove(ll.lat, ll.lon);
        }
        const hit = this._hitTest(mx, my);
        this.hovered = hit;
        this.canvas.style.cursor = hit
          ? (e.shiftKey && hit.type === 'node' ? 'move' : 'pointer')
          : 'grab';
        if (this.callbacks.onHover) {
          this.callbacks.onHover(hit, mx, my);
        }
      } else if (this.hovered) {
        this.hovered = null;
        if (this.callbacks.onHover) this.callbacks.onHover(null, 0, 0);
      }
    });

    window.addEventListener('mouseup', (e) => {
      if (this.draggingEntity) {
        const drag = this.draggingEntity;
        this.draggingEntity = null;
        this.canvas.style.cursor = 'grab';
        if (this.callbacks.onRepositionEntity) {
          this.callbacks.onRepositionEntity({
            entityType: drag.entityType,
            entityId: drag.entityId,
            lat: Number(drag.curLat.toFixed(6)),
            lon: Number(drag.curLon.toFixed(6)),
            alt_m: Number(drag.alt_m || 0),
          });
        }
        return;
      }

      if (this.panning) {
        const wasMoved = this.panStart?.moved;
        this.panning = false;
        this.panStart = null;
        if (!wasMoved) {
          const rect = this.canvas.getBoundingClientRect();
          const mx = e.clientX - rect.left;
          const my = e.clientY - rect.top;
          if (mx >= 0 && my >= 0 && mx <= this.width && my <= this.height) {
            const hit = this._hitTest(mx, my);
            if (hit?.type === 'node' && this.callbacks.onSelectNode) {
              this.callbacks.onSelectNode(hit.item.node_id);
            } else if (hit?.type === 'link' && this.callbacks.onSelectLink) {
              this.callbacks.onSelectLink(hit.item.link_id);
            }
          }
        }
      }
    });

    this.canvas.addEventListener('mouseleave', () => {
      if (!this.panning && !this.draggingEntity) {
        this.hovered = null;
        if (this.callbacks.onHover) this.callbacks.onHover(null, 0, 0);
      }
    });
  }

  _hitTestNode(mx, my) {
    let best = null;
    let bestDist = 18;
    for (const entry of this.renderedNodes.values()) {
      const d = Math.hypot(mx - entry.sx, my - entry.sy);
      if (d <= Math.max(entry.r + 6, 14) && d < bestDist) {
        bestDist = d;
        best = entry;
      }
    }
    return best;
  }

  _hitTest(mx, my) {
    const nodeHit = this._hitTestNode(mx, my);
    if (nodeHit) {
      return { type: 'node', item: nodeHit.node, sx: nodeHit.sx, sy: nodeHit.sy };
    }

    let bestLink = null;
    let bestDist = 9;
    for (const rl of this.renderedLinks) {
      const d = distToQuadBezier(mx, my, rl.x0, rl.y0, rl.cx, rl.cy, rl.x1, rl.y1);
      if (d < bestDist) {
        bestDist = d;
        bestLink = rl;
      }
    }
    if (bestLink) {
      return { type: 'link', item: bestLink.link, sx: mx, sy: my };
    }

    return null;
  }

  _startLoop() {
    const tick = (now) => {
      this._stepInterpolation();
      this._render(now);
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  _stepInterpolation() {
    const alpha = 0.22;
    for (const node of this.data.nodes) {
      if (!node.position || !Number.isFinite(node.position.lat) || !Number.isFinite(node.position.lon)) continue;
      const cur = this.visualPos.get(node.node_id);
      if (!cur) {
        this.visualPos.set(node.node_id, { lat: node.position.lat, lon: node.position.lon });
      } else {
        const dLat = node.position.lat - cur.lat;
        const dLon = node.position.lon - cur.lon;
        if (Math.abs(dLat) > 0.05 || Math.abs(dLon) > 0.05) {
          cur.lat = node.position.lat;
          cur.lon = node.position.lon;
        } else {
          cur.lat += dLat * alpha;
          cur.lon += dLon * alpha;
        }
      }
    }
  }

  _getNodeVisualLatLon(node) {
    if (this.draggingEntity) {
      if (this.draggingEntity.entityType === 'node' && this.draggingEntity.entityId === node.node_id) {
        return { lat: this.draggingEntity.curLat, lon: this.draggingEntity.curLon };
      }
      if (
        this.draggingEntity.entityType === 'platform' &&
        node.platform_id === this.draggingEntity.entityId &&
        node.position_inherited_from_platform
      ) {
        return { lat: this.draggingEntity.curLat, lon: this.draggingEntity.curLon };
      }
    }
    const v = this.visualPos.get(node.node_id);
    if (v) return v;
    if (node.position && Number.isFinite(node.position.lat) && Number.isFinite(node.position.lon)) {
      return { lat: node.position.lat, lon: node.position.lon };
    }
    return null;
  }

  _isNodeVisible(node) {
    if (!node.position || !Number.isFinite(node.position.lat)) return false;
    if (this.highlight.mode !== 'none' && this.highlight.nodeIds.has(node.node_id)) return true;
    const layer = String(node.layer || 'UE').toUpperCase();
    return this.filters.layers.has(layer);
  }

  _render(now) {
    const ctx = this.ctx;
    ctx.save();
    ctx.scale(this.dpr, this.dpr);

    // 1. Void backdrop
    ctx.fillStyle = '#070b14';
    ctx.fillRect(0, 0, this.width, this.height);

    // 2. Optional dark raster tiles (with silent air-gapped fallback)
    if (this.filters.showTiles && Date.now() >= this.tilesOfflineUntil) {
      this._drawTiles(ctx);
    }

    // 3. WGS-84 Tactical Graticule
    this._drawGraticule(ctx);

    // 4. Precompute visible node screen positions with co-located platform micro-spreading
    const { visibleNodes, platformGroups } = this._computeNodePositions();

    // 5. Geofence Zones
    if (this.filters.showGeofences) {
      this._drawGeofences(ctx, now);
    }

    // 6. Cell RF Coverage Sectors
    if (this.filters.showSectors) {
      this._drawCellSectors(ctx, visibleNodes);
    }

    // 7. Platform Grouping Halos
    this._drawPlatformHalos(ctx, platformGroups);

    // 8. Breadcrumb Motion Trails
    if (this.filters.showTrails) {
      this._drawTrails(ctx);
    }

    // 9. Topology Links
    this._drawLinks(ctx, now);

    // 10. Network Nodes
    this._drawNodes(ctx, visibleNodes, now);

    // 11. Active Shift+Drag Ghost HUD
    if (this.draggingEntity) {
      this._drawDragOverlay(ctx);
    }

    // 12. Bottom-left Scale Bar & Zoom HUD
    this._drawScaleBar(ctx);

    ctx.restore();
  }

  _drawTiles(ctx) {
    const z = Math.max(2, Math.min(18, Math.floor(this.zoom)));
    const tileScale = Math.pow(2, z);
    const screenTileSize = 256 * Math.pow(2, this.zoom - z);
    const cWorld = latLonToWorld(this.centerLat, this.centerLon);
    const cTileX = cWorld.x * tileScale;
    const cTileY = cWorld.y * tileScale;

    const halfTilesX = Math.ceil(this.width / (2 * screenTileSize)) + 1;
    const halfTilesY = Math.ceil(this.height / (2 * screenTileSize)) + 1;
    const minTx = Math.floor(cTileX - halfTilesX);
    const maxTx = Math.floor(cTileX + halfTilesX);
    const minTy = Math.max(0, Math.floor(cTileY - halfTilesY));
    const maxTy = Math.min(tileScale - 1, Math.floor(cTileY + halfTilesY));

    ctx.save();
    ctx.globalAlpha = 0.62;
    for (let ty = minTy; ty <= maxTy; ty++) {
      for (let tx = minTx; tx <= maxTx; tx++) {
        const wrappedTx = ((tx % tileScale) + tileScale) % tileScale;
        const key = `${z}/${wrappedTx}/${ty}`;
        let rec = this.tiles.get(key);
        if (!rec) {
          if (this.tiles.size > 220) {
            const firstKey = this.tiles.keys().next().value;
            this.tiles.delete(firstKey);
          }
          const img = new Image();
          img.crossOrigin = 'anonymous';
          rec = { img, status: 'loading' };
          this.tiles.set(key, rec);
          const sub = ['a', 'b', 'c', 'd'][(wrappedTx + ty) & 3];
          img.onload = () => {
            rec.status = 'loaded';
            this.tileConsecutiveErrors = 0;
          };
          img.onerror = () => {
            rec.status = 'error';
            this.tileConsecutiveErrors += 1;
            if (this.tileConsecutiveErrors >= 6) {
              // Back off for 30s in air-gapped networks
              this.tilesOfflineUntil = Date.now() + 30000;
            }
          };
          img.src = `https://tile.openstreetmap.org/${z}/${wrappedTx}/${ty}.png`;
        }
        if (rec.status === 'loaded') {
          const sx = this.width / 2 + (tx - cTileX) * screenTileSize;
          const sy = this.height / 2 + (ty - cTileY) * screenTileSize;
          ctx.filter = 'invert(1) hue-rotate(180deg) brightness(0.72) contrast(1.08) saturate(0.35)';
          ctx.drawImage(rec.img, sx, sy, screenTileSize + 0.6, screenTileSize + 0.6);
          ctx.filter = 'none';
        }
      }
    }
    ctx.restore();
  }

  _drawGraticule(ctx) {
    const tl = this.screenToLatLon(0, 0);
    const br = this.screenToLatLon(this.width, this.height);
    const lonSpan = Math.abs(br.lon - tl.lon);
    const rawStep = lonSpan / 6;
    const niceSteps = [0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20];
    let step = niceSteps[niceSteps.length - 1];
    for (const s of niceSteps) {
      if (s >= rawStep) {
        step = s;
        break;
      }
    }

    const startLon = Math.floor(Math.min(tl.lon, br.lon) / step) * step;
    const endLon = Math.ceil(Math.max(tl.lon, br.lon) / step) * step;
    const startLat = Math.floor(Math.min(tl.lat, br.lat) / step) * step;
    const endLat = Math.ceil(Math.max(tl.lat, br.lat) / step) * step;

    ctx.save();
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.09)';
    ctx.lineWidth = 1;
    ctx.font = '10px "JetBrains Mono", ui-monospace, monospace';
    ctx.fillStyle = 'rgba(148, 163, 184, 0.45)';

    for (let lon = startLon; lon <= endLon + step * 0.5; lon += step) {
      const p = this.latLonToScreen(this.centerLat, lon);
      if (p.x < 0 || p.x > this.width) continue;
      ctx.beginPath();
      ctx.moveTo(p.x, 0);
      ctx.lineTo(p.x, this.height);
      ctx.stroke();
      ctx.fillText(`${Math.abs(lon).toFixed(step < 0.01 ? 4 : 3)}°${lon >= 0 ? 'E' : 'W'}`, p.x + 4, 13);
    }

    for (let lat = startLat; lat <= endLat + step * 0.5; lat += step) {
      const p = this.latLonToScreen(lat, this.centerLon);
      if (p.y < 16 || p.y > this.height - 24) continue;
      ctx.beginPath();
      ctx.moveTo(0, p.y);
      ctx.lineTo(this.width, p.y);
      ctx.stroke();
      ctx.fillText(`${Math.abs(lat).toFixed(step < 0.01 ? 4 : 3)}°${lat >= 0 ? 'N' : 'S'}`, 6, p.y - 3);
    }
    ctx.restore();
  }

  _computeNodePositions() {
    this.renderedNodes.clear();
    const visibleNodes = [];
    const colocationGroups = new Map();
    const platformGroups = new Map();

    for (const node of this.data.nodes) {
      if (!this._isNodeVisible(node)) continue;
      const ll = this._getNodeVisualLatLon(node);
      if (!ll) continue;
      const base = this.latLonToScreen(ll.lat, ll.lon);
      visibleNodes.push({ node, ll, baseSx: base.x, baseSy: base.y });

      // Group co-located nodes (same platform or within ~1 meter)
      const colKey = node.platform_id
        ? `plat:${node.platform_id}`
        : `pos:${ll.lat.toFixed(5)},${ll.lon.toFixed(5)}`;
      if (!colocationGroups.has(colKey)) colocationGroups.set(colKey, []);
      colocationGroups.get(colKey).push(node.node_id);

      if (node.platform_id) {
        if (!platformGroups.has(node.platform_id)) platformGroups.set(node.platform_id, []);
        platformGroups.get(node.platform_id).push(node.node_id);
      }
    }

    // Assign deterministic micro-offsets for stacked nodes so every module is clickable
    const offsets = new Map();
    for (const [key, ids] of colocationGroups.entries()) {
      if (ids.length <= 1) continue;
      const sorted = [...ids].sort();
      const radius = ids.length <= 3 ? 16 : 20;
      sorted.forEach((id, idx) => {
        const angle = -Math.PI / 2 + (idx * 2 * Math.PI) / sorted.length;
        offsets.set(id, { dx: Math.cos(angle) * radius, dy: Math.sin(angle) * radius });
      });
    }

    for (const entry of visibleNodes) {
      const off = offsets.get(entry.node.node_id) || { dx: 0, dy: 0 };
      entry.sx = entry.baseSx + off.dx;
      entry.sy = entry.baseSy + off.dy;
      entry.r = entry.node.layer === 'CORE' ? 10 : entry.node.layer === 'CU' ? 9.5 : 8.5;
      this.renderedNodes.set(entry.node.node_id, entry);
    }

    return { visibleNodes, platformGroups };
  }

  _drawGeofences(ctx, now) {
    const dashOffset = -(now * 0.015) % 24;
    for (const zone of this.data.geofences) {
      if (!Number.isFinite(zone.center_lat) || !Number.isFinite(zone.center_lon)) continue;
      const pt = this.latLonToScreen(zone.center_lat, zone.center_lon);
      const mpp = metersPerPixel(zone.center_lat, this.zoom);
      const rPx = Math.max(12, (zone.radius_m || 200) / mpp);
      const isAlert = String(zone.zone_type || '').toUpperCase().includes('RESTRICT') ||
        String(zone.zone_type || '').toUpperCase().includes('ALERT') ||
        String(zone.zone_type || '').toUpperCase().includes('NO_FLY');
      const strokeColor = isAlert ? 'rgba(244, 63, 94, 0.72)' : 'rgba(245, 158, 11, 0.65)';
      const fillColor = isAlert ? 'rgba(244, 63, 94, 0.07)' : 'rgba(245, 158, 11, 0.06)';

      ctx.save();
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, rPx, 0, Math.PI * 2);
      ctx.fillStyle = fillColor;
      ctx.fill();
      ctx.setLineDash([7, 5]);
      ctx.lineDashOffset = dashOffset;
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.setLineDash([]);

      // Zone label
      const activeCount = Array.isArray(zone.active_node_ids) ? zone.active_node_ids.length : 0;
      const label = `${zone.name || zone.zone_id}${activeCount > 0 ? ` (${activeCount})` : ''}`;
      ctx.font = '600 10px "JetBrains Mono", ui-monospace, monospace';
      const tw = ctx.measureText(label).width;
      const lx = pt.x - tw / 2 - 5;
      const ly = pt.y - rPx - 18;
      ctx.fillStyle = 'rgba(7, 11, 20, 0.8)';
      ctx.fillRect(lx, ly, tw + 10, 15);
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = 0.8;
      ctx.strokeRect(lx, ly, tw + 10, 15);
      ctx.fillStyle = isAlert ? '#fda4af' : '#fcd34d';
      ctx.fillText(label, lx + 5, ly + 11);
      ctx.restore();
    }
  }

  _drawCellSectors(ctx, visibleNodes) {
    const nodeMap = new Map(this.data.nodes.map((n) => [n.node_id, n]));
    const hlActive = this.highlight.mode !== 'none';

    for (const cell of this.data.cells) {
      const hostNode = nodeMap.get(cell.ru_node_id) || nodeMap.get(cell.du_node_id);
      if (!hostNode) continue;
      const ll = this._getNodeVisualLatLon(hostNode);
      if (!ll) continue;

      const isHl = this.highlight.cellIds.has(cell.cell_id) ||
        (this.selection.type === 'cell' && this.selection.id === cell.cell_id);
      const dimmed = hlActive && !isHl;

      const center = this.latLonToScreen(ll.lat, ll.lon);
      const mpp = metersPerPixel(ll.lat, this.zoom);
      const sec = cell.sector || {};
      const rangeM = sec.range_m || 450;
      const rPx = Math.max(18, Math.min(rangeM / mpp, 600));

      const isMobile = Boolean(cell.mobile_iab_cell || cell.mobile_iab_support);
      const baseRgb = isMobile ? '34, 211, 238' : '20, 184, 166';
      const fillAlpha = isHl ? 0.24 : dimmed ? 0.03 : 0.11;
      const strokeAlpha = isHl ? 0.85 : dimmed ? 0.12 : 0.42;

      ctx.save();
      ctx.beginPath();
      if (sec.omni || !sec.beamwidth_deg || sec.beamwidth_deg >= 355) {
        ctx.arc(center.x, center.y, rPx, 0, Math.PI * 2);
      } else {
        const az = ((sec.azimuth_deg ?? 0) - 90) * (Math.PI / 180);
        const halfBw = ((sec.beamwidth_deg || 120) / 2) * (Math.PI / 180);
        ctx.moveTo(center.x, center.y);
        ctx.arc(center.x, center.y, rPx, az - halfBw, az + halfBw);
        ctx.closePath();
      }

      const grad = ctx.createRadialGradient(center.x, center.y, 4, center.x, center.y, rPx);
      grad.addColorStop(0, `rgba(${baseRgb}, ${fillAlpha * 1.4})`);
      grad.addColorStop(1, `rgba(${baseRgb}, ${fillAlpha * 0.25})`);
      ctx.fillStyle = grad;
      ctx.fill();
      ctx.strokeStyle = `rgba(${baseRgb}, ${strokeAlpha})`;
      ctx.lineWidth = isHl ? 2 : 1;
      ctx.stroke();

      // PCI & Band label at sector edge if large enough
      if (rPx > 34 && !dimmed) {
        const azRad = ((sec.azimuth_deg ?? 45) - 90) * (Math.PI / 180);
        const labelR = sec.omni ? rPx * 0.72 : rPx * 0.68;
        const lx = center.x + Math.cos(azRad) * labelR;
        const ly = center.y + Math.sin(azRad) * labelR;
        const text = `PCI ${cell.pci ?? '?'} ${cell.band || ''}`.trim();
        ctx.font = '600 9.5px "JetBrains Mono", ui-monospace, monospace';
        ctx.fillStyle = isHl ? '#67e8f9' : 'rgba(94, 234, 212, 0.78)';
        ctx.textAlign = 'center';
        ctx.fillText(text, lx, ly);
      }
      ctx.restore();
    }
  }

  _drawPlatformHalos(ctx, platformGroups) {
    const platMap = new Map(this.data.platforms.map((p) => [p.platform_id, p]));
    for (const [platId, nodeIds] of platformGroups.entries()) {
      const entries = nodeIds.map((id) => this.renderedNodes.get(id)).filter(Boolean);
      if (entries.length === 0) continue;
      const plat = platMap.get(platId);
      const isSelected = this.selection.type === 'platform' && this.selection.id === platId;

      // Compute centroid & bounding radius
      let cx = 0, cy = 0;
      for (const e of entries) {
        cx += e.baseSx;
        cy += e.baseSy;
      }
      cx /= entries.length;
      cy /= entries.length;

      let maxR = 22;
      for (const e of entries) {
        const d = Math.hypot(e.sx - cx, e.sy - cy) + e.r + 9;
        if (d > maxR) maxR = d;
      }

      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, maxR, 0, Math.PI * 2);
      ctx.fillStyle = isSelected ? 'rgba(56, 189, 248, 0.12)' : 'rgba(56, 189, 248, 0.045)';
      ctx.fill();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = isSelected ? 'rgba(56, 189, 248, 0.85)' : 'rgba(148, 163, 184, 0.34)';
      ctx.lineWidth = isSelected ? 1.8 : 1.1;
      ctx.stroke();
      ctx.setLineDash([]);

      // Leader lines from platform anchor to micro-offset modules
      if (entries.length > 1) {
        ctx.strokeStyle = 'rgba(148, 163, 184, 0.25)';
        ctx.lineWidth = 1;
        for (const e of entries) {
          ctx.beginPath();
          ctx.moveTo(cx, cy);
          ctx.lineTo(e.sx, e.sy);
          ctx.stroke();
        }
        ctx.fillStyle = 'rgba(148, 163, 184, 0.55)';
        ctx.beginPath();
        ctx.arc(cx, cy, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }

      // Platform tag above halo
      if (plat) {
        const tag = `${plat.name || platId}`;
        ctx.font = '600 9.5px "JetBrains Mono", ui-monospace, monospace';
        ctx.fillStyle = isSelected ? '#7dd3fc' : 'rgba(148, 163, 184, 0.72)';
        ctx.textAlign = 'center';
        ctx.fillText(tag, cx, cy - maxR - 5);
      }
      ctx.restore();
    }
  }

  _drawTrails(ctx) {
    if (!this.data.trails) return;
    const nodeMap = new Map(this.data.nodes.map((n) => [n.node_id, n]));

    for (const [id, pts] of this.data.trails.entries()) {
      if (!pts || pts.length < 2) continue;
      const node = nodeMap.get(id);
      if (node && !this._isNodeVisible(node)) continue;
      const baseColor = node ? (LAYER_COLORS[node.layer] || '#22d3ee') : '#38bdf8';

      ctx.save();
      ctx.lineCap = 'round';
      for (let i = 1; i < pts.length; i++) {
        const p0 = this.latLonToScreen(pts[i - 1].lat, pts[i - 1].lon);
        const p1 = this.latLonToScreen(pts[i].lat, pts[i].lon);
        const alpha = (i / pts.length) * 0.55;
        ctx.strokeStyle = baseColor;
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(p0.x, p0.y);
        ctx.lineTo(p1.x, p1.y);
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  _drawLinks(ctx, now) {
    this.renderedLinks = [];
    const hlActive = this.highlight.mode !== 'none';

    // Group parallel links between same unordered endpoint pair
    const pairBuckets = new Map();
    const visibleLinks = [];
    for (const link of this.data.links) {
      const a = this.renderedNodes.get(link.source_node_id);
      const b = this.renderedNodes.get(link.target_node_id);
      if (!a || !b) continue;
      const isHl = this.highlight.linkIds.has(link.link_id);
      const plane = inferLinkPlane(link);
      if (!isHl && !this.filters.planes.has(plane)) continue;
      // Skip tiny intra-platform IPC lines on the map unless highlighted or hovered
      if (!isHl && link.interface_type === 'COLOCATED_IPC' && Math.hypot(a.sx - b.sx, a.sy - b.sy) < 35) {
        continue;
      }
      const key = a.node.node_id < b.node.node_id
        ? `${a.node.node_id}|${b.node.node_id}`
        : `${b.node.node_id}|${a.node.node_id}`;
      if (!pairBuckets.has(key)) pairBuckets.set(key, []);
      pairBuckets.get(key).push(link.link_id);
      visibleLinks.push({ link, a, b, key, isHl });
    }

    const animPhase = (now * 0.04) % 40;

    for (const item of visibleLinks) {
      const { link, a, b, key, isHl } = item;
      const bucket = pairBuckets.get(key);
      const idx = bucket.indexOf(link.link_id);
      const count = bucket.length;
      const curveSpread = count > 1 ? (idx - (count - 1) / 2) * 24 : 0;

      const mx = (a.sx + b.sx) / 2;
      const my = (a.sy + b.sy) / 2;
      const dx = b.sx - a.sx;
      const dy = b.sy - a.sy;
      const len = Math.hypot(dx, dy) || 1;
      const nx = -dy / len;
      const ny = dx / len;
      const cx = mx + nx * curveSpread;
      const cy = my + ny * curveSpread;

      this.renderedLinks.push({ link, x0: a.sx, y0: a.sy, cx, cy, x1: b.sx, y1: b.sy });

      const style = INTERFACE_STYLES[link.interface_type] || {
        color: '#94a3b8',
        label: link.interface_type || 'LINK',
        width: 1.5,
        animated: false,
        dash: null,
      };
      const isDown = link.state === 'DOWN';
      const isDegraded = link.state === 'DEGRADED';
      const isHovered = this.hovered?.type === 'link' && this.hovered.item.link_id === link.link_id;
      const isSelected = this.selection.type === 'link' && this.selection.id === link.link_id;
      const dimmed = hlActive && !isHl && !isHovered && !isSelected;

      const strokeColor = isDown ? '#f43f5e' : isDegraded ? '#f59e0b' : style.color;

      ctx.save();
      ctx.globalAlpha = dimmed ? 0.14 : isHl || isHovered || isSelected ? 1 : 0.84;

      // Glow under highlighted or selected link
      if (isHl || isHovered || isSelected) {
        ctx.beginPath();
        ctx.moveTo(a.sx, a.sy);
        ctx.quadraticCurveTo(cx, cy, b.sx, b.sy);
        ctx.strokeStyle = strokeColor;
        ctx.lineWidth = style.width + 5;
        ctx.globalAlpha = 0.25;
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      ctx.beginPath();
      ctx.moveTo(a.sx, a.sy);
      ctx.quadraticCurveTo(cx, cy, b.sx, b.sy);
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = isHl || isHovered || isSelected ? style.width + 1.1 : style.width;

      if (isDown) {
        ctx.setLineDash([6, 6]);
      } else if (isDegraded) {
        ctx.setLineDash([5, 4]);
      } else if (style.dash) {
        ctx.setLineDash(style.dash);
        if (style.animated || isHl) {
          ctx.lineDashOffset = -animPhase;
        }
      } else if (isHl) {
        ctx.setLineDash([10, 4]);
        ctx.lineDashOffset = -animPhase * 1.2;
      }

      ctx.stroke();
      ctx.setLineDash([]);

      // Distance & interface pill on hovered, selected, or highlighted links
      if ((isHovered || isSelected || isHl) && len > 28) {
        const lx = 0.25 * a.sx + 0.5 * cx + 0.25 * b.sx;
        const ly = 0.25 * a.sy + 0.5 * cy + 0.25 * b.sy;
        const distPart = link.distance_m != null ? ` ${formatDistance(link.distance_m)}` : '';
        const text = `${style.label}${distPart}${isDown ? ' [DOWN]' : ''}`;
        ctx.font = '600 9.5px "JetBrains Mono", ui-monospace, monospace';
        const tw = ctx.measureText(text).width;
        ctx.fillStyle = 'rgba(7, 11, 20, 0.9)';
        ctx.fillRect(lx - tw / 2 - 4, ly - 8, tw + 8, 15);
        ctx.strokeStyle = strokeColor;
        ctx.lineWidth = 0.9;
        ctx.strokeRect(lx - tw / 2 - 4, ly - 8, tw + 8, 15);
        ctx.fillStyle = '#f8fafc';
        ctx.textAlign = 'center';
        ctx.fillText(text, lx, ly + 3);
      }

      ctx.restore();
    }
  }

  _drawNodes(ctx, visibleNodes, now) {
    const hlActive = this.highlight.mode !== 'none';
    const pulse = 0.5 + 0.5 * Math.sin(now * 0.006);

    // Count visible nodes per platform so co-located modules don't overlap labels when zoomed out
    const platformCounts = new Map();
    for (const e of visibleNodes) {
      if (e.node.platform_id) {
        platformCounts.set(e.node.platform_id, (platformCounts.get(e.node.platform_id) || 0) + 1);
      }
    }

    for (const entry of visibleNodes) {
      const { node, ll, sx, sy, r } = entry;
      const isSelected = this.selection.type === 'node' && this.selection.id === node.node_id;
      const isHovered = this.hovered?.type === 'node' && this.hovered.item.node_id === node.node_id;
      const isHl = this.highlight.nodeIds.has(node.node_id);
      const dimmed = hlActive && !isHl && !isSelected && !isHovered;
      const isCrowdedCoLocated = node.platform_id && (platformCounts.get(node.platform_id) || 0) > 1 && this.zoom < 16.5;

      const color = LAYER_COLORS[node.layer] || '#94a3b8';
      const stateColor = STATE_COLORS[node.state] || '#10b981';

      ctx.save();
      ctx.globalAlpha = dimmed ? 0.22 : 1;

      // 1. Positional uncertainty ring (horizontal_m)
      if (node.uncertainty?.horizontal_m > 0 && (isSelected || isHovered || this.zoom >= 15)) {
        const mpp = metersPerPixel(ll.lat, this.zoom);
        const uPx = node.uncertainty.horizontal_m / mpp;
        if (uPx >= r + 3 && uPx < 220) {
          ctx.beginPath();
          ctx.arc(sx, sy, uPx, 0, Math.PI * 2);
          ctx.fillStyle = 'rgba(56, 189, 248, 0.06)';
          ctx.fill();
          ctx.setLineDash([3, 3]);
          ctx.strokeStyle = 'rgba(56, 189, 248, 0.42)';
          ctx.lineWidth = 1;
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }

      // 2. Selection / Highlight glow ring
      if (isSelected || isHl || isHovered) {
        ctx.beginPath();
        ctx.arc(sx, sy, r + 6 + (isSelected ? pulse * 3 : 0), 0, Math.PI * 2);
        ctx.strokeStyle = isSelected ? '#22d3ee' : isHl ? '#38bdf8' : 'rgba(226, 232, 240, 0.6)';
        ctx.lineWidth = isSelected ? 2.2 : 1.6;
        ctx.stroke();
      }

      // 3. Heading velocity vector arrow
      const speed = node.velocity?.speed_mps ?? 0;
      const heading = node.velocity?.heading_deg;
      if (speed > 0.2 && Number.isFinite(heading)) {
        const hRad = ((heading - 90) * Math.PI) / 180;
        const vecLen = r + Math.min(26, 10 + speed * 0.6);
        const ex = sx + Math.cos(hRad) * vecLen;
        const ey = sy + Math.sin(hRad) * vecLen;
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.lineTo(ex, ey);
        ctx.strokeStyle = '#67e8f9';
        ctx.lineWidth = 1.6;
        ctx.stroke();
        // Arrowhead
        const ah = 5;
        ctx.beginPath();
        ctx.moveTo(ex, ey);
        ctx.lineTo(ex - ah * Math.cos(hRad - 0.5), ey - ah * Math.sin(hRad - 0.5));
        ctx.lineTo(ex - ah * Math.cos(hRad + 0.5), ey - ah * Math.sin(hRad + 0.5));
        ctx.closePath();
        ctx.fillStyle = '#67e8f9';
        ctx.fill();
      }

      // 4. Distinct geometric icon per 5G layer
      ctx.fillStyle = '#0b1222';
      ctx.strokeStyle = color;
      ctx.lineWidth = isSelected || isHovered ? 2.5 : 2;
      this._traceLayerShape(ctx, node.layer, sx, sy, r);
      ctx.fill();
      ctx.stroke();

      // Inner colored core fill
      ctx.fillStyle = color;
      ctx.globalAlpha = dimmed ? 0.22 : 0.35;
      this._traceLayerShape(ctx, node.layer, sx, sy, r * 0.62);
      ctx.fill();
      ctx.globalAlpha = dimmed ? 0.22 : 1;

      // Double-ring indicator for IAB-MT
      if (String(node.node_type || '').toUpperCase().includes('IAB_MT') ||
          String(node.node_type || '').toUpperCase().includes('IAB-MT')) {
        ctx.beginPath();
        ctx.arc(sx, sy, r + 2.6, 0, Math.PI * 2);
        ctx.strokeStyle = '#22d3ee';
        ctx.lineWidth = 1;
        ctx.stroke();
      }

      // 5. State status dot (top-right)
      ctx.beginPath();
      ctx.arc(sx + r * 0.72, sy - r * 0.72, 3.1, 0, Math.PI * 2);
      ctx.fillStyle = stateColor;
      ctx.fill();
      ctx.strokeStyle = '#070b14';
      ctx.lineWidth = 1;
      ctx.stroke();

      // 6. Altitude badge (e.g. 120m for UAV) — avoid spamming identical altitude on every co-located module
      const alt = node.position?.alt_m ?? 0;
      const showAlt = alt >= 25 && !dimmed && (!isCrowdedCoLocated || node.layer === 'DU' || isSelected || isHovered);
      if (showAlt) {
        const altTxt = `${Math.round(alt)}m`;
        ctx.font = '700 9px "JetBrains Mono", ui-monospace, monospace';
        const aw = ctx.measureText(altTxt).width;
        const bx = sx + r + 4;
        const by = sy - r - 6;
        ctx.fillStyle = 'rgba(14, 116, 144, 0.9)';
        ctx.fillRect(bx, by, aw + 6, 12);
        ctx.fillStyle = '#ecfeff';
        ctx.textAlign = 'left';
        ctx.fillText(altTxt, bx + 3, by + 9);
      }

      // 7. Node label underneath (hide crowded co-located module labels unless selected/hovered/zoomed in; platform halo shows group title)
      const showNodeLabel = isSelected || isHovered || (!dimmed && !isCrowdedCoLocated);
      if (showNodeLabel) {
        const label = node.name || node.node_id;
        ctx.font = `${isSelected ? '700' : '600'} 10px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
        ctx.textAlign = 'center';
        const tw = ctx.measureText(label).width;
        ctx.fillStyle = 'rgba(7, 11, 20, 0.78)';
        ctx.fillRect(sx - tw / 2 - 3, sy + r + 3, tw + 6, 13);
        ctx.fillStyle = isSelected ? '#67e8f9' : '#e2e8f0';
        ctx.fillText(label, sx, sy + r + 13);
      }

      ctx.restore();
    }
  }

  _traceLayerShape(ctx, layer, x, y, r) {
    ctx.beginPath();
    switch (String(layer || 'UE').toUpperCase()) {
      case 'CORE': {
        // Hexagon
        for (let i = 0; i < 6; i++) {
          const a = (Math.PI / 3) * i - Math.PI / 6;
          const px = x + r * Math.cos(a);
          const py = y + r * Math.sin(a);
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.closePath();
        break;
      }
      case 'CU': {
        // Rounded Square
        const s = r * 0.9;
        const rad = 3;
        ctx.moveTo(x - s + rad, y - s);
        ctx.lineTo(x + s - rad, y - s);
        ctx.quadraticCurveTo(x + s, y - s, x + s, y - s + rad);
        ctx.lineTo(x + s, y + s - rad);
        ctx.quadraticCurveTo(x + s, y + s, x + s - rad, y + s);
        ctx.lineTo(x - s + rad, y + s);
        ctx.quadraticCurveTo(x - s, y + s, x - s, y + s - rad);
        ctx.lineTo(x - s, y - s + rad);
        ctx.quadraticCurveTo(x - s, y - s, x - s + rad, y - s);
        ctx.closePath();
        break;
      }
      case 'DU': {
        // Diamond
        const d = r * 1.15;
        ctx.moveTo(x, y - d);
        ctx.lineTo(x + d, y);
        ctx.lineTo(x, y + d);
        ctx.lineTo(x - d, y);
        ctx.closePath();
        break;
      }
      case 'RU': {
        // Upward Triangle
        const t = r * 1.15;
        ctx.moveTo(x, y - t);
        ctx.lineTo(x + t * 0.95, y + t * 0.78);
        ctx.lineTo(x - t * 0.95, y + t * 0.78);
        ctx.closePath();
        break;
      }
      default: {
        // Circle (UE / IAB-MT)
        ctx.arc(x, y, r, 0, Math.PI * 2);
        break;
      }
    }
  }

  _drawDragOverlay(ctx) {
    const d = this.draggingEntity;
    const pStart = this.latLonToScreen(d.startLat, d.startLon);
    const pCur = this.latLonToScreen(d.curLat, d.curLon);

    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(pStart.x, pStart.y);
    ctx.lineTo(pCur.x, pCur.y);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.beginPath();
    ctx.arc(pCur.x, pCur.y, 13, 0, Math.PI * 2);
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 2;
    ctx.stroke();

    const text = `Move ${d.entityType}: ${d.entityId} -> ${formatCoord(d.curLat, 'N', 'S')}, ${formatCoord(d.curLon, 'E', 'W')}`;
    ctx.font = '600 10.5px "JetBrains Mono", ui-monospace, monospace';
    const tw = ctx.measureText(text).width;
    const bx = Math.min(this.width - tw - 20, Math.max(10, pCur.x + 16));
    const by = Math.max(14, pCur.y - 26);
    ctx.fillStyle = 'rgba(7, 11, 20, 0.92)';
    ctx.fillRect(bx, by, tw + 12, 20);
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 1;
    ctx.strokeRect(bx, by, tw + 12, 20);
    ctx.fillStyle = '#67e8f9';
    ctx.fillText(text, bx + 6, by + 14);
    ctx.restore();
  }

  _drawScaleBar(ctx) {
    const mpp = metersPerPixel(this.centerLat, this.zoom);
    const targetMeters = mpp * 100;
    const steps = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000, 25000, 50000, 100000];
    let distM = steps[0];
    for (const s of steps) {
      if (s <= targetMeters * 1.4) distM = s;
    }
    const barPx = distM / mpp;
    const label = distM >= 1000 ? `${distM / 1000} km` : `${distM} m`;

    const x = 14;
    const y = this.height - 16;

    ctx.save();
    ctx.fillStyle = 'rgba(7, 11, 20, 0.8)';
    ctx.fillRect(x - 6, y - 20, Math.max(barPx, 70) + 52, 28);
    ctx.strokeStyle = '#1c2a46';
    ctx.lineWidth = 1;
    ctx.strokeRect(x - 6, y - 20, Math.max(barPx, 70) + 52, 28);

    ctx.strokeStyle = '#cbd5e1';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(x, y - 5);
    ctx.lineTo(x, y);
    ctx.lineTo(x + barPx, y);
    ctx.lineTo(x + barPx, y - 5);
    ctx.stroke();

    ctx.font = '600 10px "JetBrains Mono", ui-monospace, monospace';
    ctx.fillStyle = '#e2e8f0';
    ctx.fillText(label, x + 2, y - 8);
    ctx.fillStyle = '#64748b';
    ctx.fillText(`Z${this.zoom.toFixed(1)}`, x + Math.max(barPx, 48) + 8, y - 1);
    ctx.restore();
  }
}
