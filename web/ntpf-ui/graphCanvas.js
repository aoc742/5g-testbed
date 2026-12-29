// ============================================================================
// graphCanvas.js — Logical 5G Architecture & Multi-Hop IAB Hierarchy Graph
// ============================================================================

import {
  LAYER_COLORS,
  STATE_COLORS,
  INTERFACE_STYLES,
  inferLinkPlane,
} from './mapCanvas.js';

const TIER_META = [
  { key: 'CORE', label: 'T0 // 5G CORE', accent: '#f59e0b' },
  { key: 'CU', label: 'T1 // CU', accent: '#8b5cf6' },
  { key: 'DU', label: 'T2 // DU & IAB', accent: '#38bdf8' },
  { key: 'RU', label: 'T3 // RU & CELLS', accent: '#14b8a6' },
  { key: 'UE', label: 'T4 // UE & MT', accent: '#10b981' },
];

const CORE_ORDER = ['NRF', 'AMF', 'SMF', 'UPF', 'LMF', 'NTPF', 'UDM', 'AUSF', 'PCF'];

function roundRectPath(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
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
    const dx = bx - prevX;
    const dy = by - prevY;
    let u = dx === 0 && dy === 0 ? 0 : ((px - prevX) * dx + (py - prevY) * dy) / (dx * dx + dy * dy);
    u = Math.max(0, Math.min(1, u));
    const nx = prevX + u * dx;
    const ny = prevY + u * dy;
    const d2 = (px - nx) ** 2 + (py - ny) ** 2;
    if (d2 < minD2) minD2 = d2;
    prevX = bx;
    prevY = by;
  }
  return Math.sqrt(minD2);
}

export class TopologyGraphCanvas {
  constructor(canvas, callbacks = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.callbacks = callbacks;

    this.width = 800;
    this.height = 600;
    this.dpr = window.devicePixelRatio || 1;

    // World-space camera transform
    this.camX = 0;
    this.camY = 0;
    this.scale = 1;
    this.minScale = 0.25;
    this.maxScale = 2.6;
    this.hasFittedOnce = false;

    this.data = {
      nodes: [],
      cells: [],
      links: [],
      iab_routes: [],
      platforms: [],
    };
    this.filters = {
      layers: new Set(['CORE', 'CU', 'DU', 'RU', 'UE']),
      planes: new Set(['CONTROL', 'USER', 'RF_ACCESS', 'RF_BACKHAUL', 'FRONTHAUL', 'INTERNAL']),
    };
    this.selection = { type: null, id: null };
    this.highlight = { mode: 'none', nodeIds: new Set(), linkIds: new Set(), cellIds: new Set() };

    // Layout structures (in world coordinates)
    this.layoutNodes = new Map(); // node_id -> { node, x, y, w, h, hopDepth, cells[] }
    this.tierBands = []; // { label, accent, yTop, yBottom, subLabels: [{ y, text }] }
    this.bounds = { minX: -400, maxX: 400, minY: 0, maxY: 600 };

    // Screen-space hit-test caches updated per render
    this.renderedCellBadges = []; // { cell, sx, sy, sw, sh }
    this.renderedLinks = []; // { link, x0, y0, cx, cy, x1, y1 }

    // Pointer state
    this.hovered = null;
    this.panning = false;
    this.panStart = null;

    this._rafId = null;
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

  setData({ nodes, cells, links, iab_routes, platforms }, refit = false) {
    this.data = {
      nodes: nodes || [],
      cells: cells || [],
      links: links || [],
      iab_routes: iab_routes || [],
      platforms: platforms || [],
    };
    this._computeLayout();
    if (refit || (!this.hasFittedOnce && this.data.nodes.length > 0)) {
      this.fitToContent();
      this.hasFittedOnce = true;
    }
  }

  setFilters(filters) {
    this.filters = { ...this.filters, ...filters };
    this._computeLayout();
  }

  setSelection(selection) {
    this.selection = selection || { type: null, id: null };
  }

  setHighlight(highlight) {
    this.highlight = highlight || { mode: 'none', nodeIds: new Set(), linkIds: new Set(), cellIds: new Set() };
  }

  zoomIn() {
    this.scale = Math.min(this.maxScale, this.scale * 1.2);
  }

  zoomOut() {
    this.scale = Math.max(this.minScale, this.scale / 1.2);
  }

  fitToContent() {
    const w = Math.max(this.bounds.maxX - this.bounds.minX, 240);
    const h = Math.max(this.bounds.maxY - this.bounds.minY, 240);
    const padX = 56;
    const padY = 44;
    const sx = (this.width - padX) / w;
    const sy = (this.height - padY) / h;
    this.scale = Math.max(this.minScale, Math.min(1.15, Math.min(sx, sy)));
    this.camX = (this.bounds.minX + this.bounds.maxX) / 2;
    this.camY = (this.bounds.minY + this.bounds.maxY) / 2;
  }

  worldToScreen(wx, wy) {
    return {
      x: this.width / 2 + (wx - this.camX) * this.scale,
      y: this.height / 2 + (wy - this.camY) * this.scale,
    };
  }

  screenToWorld(sx, sy) {
    return {
      x: this.camX + (sx - this.width / 2) / this.scale,
      y: this.camY + (sy - this.height / 2) / this.scale,
    };
  }

  _isNodeVisible(node) {
    if (this.highlight.mode !== 'none' && this.highlight.nodeIds.has(node.node_id)) return true;
    const layer = String(node.layer || 'UE').toUpperCase();
    return this.filters.layers.has(layer);
  }

  _computeDuHopDepths(nodes, links, cells) {
    const nodeById = new Map(nodes.map((n) => [n.node_id, n]));
    const duNodes = nodes.filter((n) => String(n.layer).toUpperCase() === 'DU');

    // Map RU -> DU
    const ruToDu = new Map();
    for (const c of cells) {
      if (c.ru_node_id && c.du_node_id) ruToDu.set(c.ru_node_id, c.du_node_id);
    }
    for (const l of links) {
      if (l.interface_type === 'O_FH') {
        const a = nodeById.get(l.source_node_id);
        const b = nodeById.get(l.target_node_id);
        if (a?.layer === 'DU' && b?.layer === 'RU') ruToDu.set(b.node_id, a.node_id);
        if (b?.layer === 'DU' && a?.layer === 'RU') ruToDu.set(a.node_id, b.node_id);
      }
    }
    for (const n of nodes) {
      if (n.layer === 'RU' && !ruToDu.has(n.node_id) && n.platform_id) {
        const coDu = duNodes.find((d) => d.platform_id === n.platform_id);
        if (coDu) ruToDu.set(n.node_id, coDu.node_id);
      }
    }

    // Map IAB-MT -> co-located IAB-DU
    const mtToDu = new Map();
    for (const l of links) {
      if (l.interface_type === 'COLOCATED_IPC') {
        const a = nodeById.get(l.source_node_id);
        const b = nodeById.get(l.target_node_id);
        if (a?.layer === 'UE' && b?.layer === 'DU') mtToDu.set(a.node_id, b.node_id);
        if (b?.layer === 'UE' && a?.layer === 'DU') mtToDu.set(b.node_id, a.node_id);
      }
    }
    for (const n of nodes) {
      if (n.layer === 'UE' && n.platform_id && !mtToDu.has(n.node_id)) {
        const coDu = duNodes.find((d) => d.platform_id === n.platform_id);
        if (coDu) mtToDu.set(n.node_id, coDu.node_id);
      }
    }

    // Build parentDU -> childDU edges from BH links
    const parentDusOf = new Map(); // childDuId -> Set<parentDuId>
    const childDusOf = new Map(); // parentDuId -> Set<childDuId>
    for (const l of links) {
      if (l.interface_type !== 'UU_BH_MCG' && l.interface_type !== 'UU_BH_SCG') continue;
      const a = nodeById.get(l.source_node_id);
      const b = nodeById.get(l.target_node_id);
      if (!a || !b) continue;

      let mtNode = null;
      let parentNode = null;
      if (mtToDu.has(a.node_id)) {
        mtNode = a;
        parentNode = b;
      } else if (mtToDu.has(b.node_id)) {
        mtNode = b;
        parentNode = a;
      }
      if (!mtNode || !parentNode) continue;

      const childDuId = mtToDu.get(mtNode.node_id);
      const parentDuId = parentNode.layer === 'DU'
        ? parentNode.node_id
        : ruToDu.get(parentNode.node_id);
      if (!childDuId || !parentDuId || childDuId === parentDuId) continue;

      if (!parentDusOf.has(childDuId)) parentDusOf.set(childDuId, new Set());
      parentDusOf.get(childDuId).add(parentDuId);
      if (!childDusOf.has(parentDuId)) childDusOf.set(parentDuId, new Set());
      childDusOf.get(parentDuId).add(childDuId);
    }

    // BFS from donor DUs (no parent DU)
    const depth = new Map();
    const queue = [];
    for (const du of duNodes) {
      const explicitHop = du.metadata?.hop ?? du.metadata?.iab_hop ?? du.metadata?.hop_depth;
      if (Number.isInteger(explicitHop)) {
        depth.set(du.node_id, Math.max(0, explicitHop));
      } else if (!parentDusOf.has(du.node_id)) {
        const typeStr = String(du.node_type || '').toUpperCase();
        const isDonor = typeStr.includes('DONOR') || !typeStr.includes('IAB');
        depth.set(du.node_id, isDonor ? 0 : 1);
      }
      if (depth.has(du.node_id)) queue.push(du.node_id);
    }

    while (queue.length > 0) {
      const cur = queue.shift();
      const curD = depth.get(cur);
      const children = childDusOf.get(cur);
      if (!children) continue;
      for (const ch of children) {
        const cand = curD + 1;
        if (!depth.has(ch) || cand < depth.get(ch)) {
          depth.set(ch, cand);
          queue.push(ch);
        }
      }
    }

    for (const du of duNodes) {
      if (!depth.has(du.node_id)) depth.set(du.node_id, 0);
    }

    return { depth, parentDusOf, ruToDu, mtToDu };
  }

  _computeLayout() {
    this.layoutNodes.clear();
    this.tierBands = [];

    const visibleNodes = this.data.nodes.filter((n) => this._isNodeVisible(n));
    if (visibleNodes.length === 0) {
      this.bounds = { minX: -300, maxX: 300, minY: 0, maxY: 400 };
      return;
    }

    const byLayer = { CORE: [], CU: [], DU: [], RU: [], UE: [] };
    for (const n of visibleNodes) {
      const l = String(n.layer || 'UE').toUpperCase();
      if (byLayer[l]) byLayer[l].push(n);
      else byLayer.UE.push(n);
    }

    // Sort CORE nodes cleanly (NRF, AMF, SMF, UPF, LMF, NTPF)
    byLayer.CORE.sort((a, b) => {
      const ta = String(a.node_type || a.name || '').toUpperCase();
      const tb = String(b.node_type || b.name || '').toUpperCase();
      const ia = CORE_ORDER.findIndex((k) => ta.includes(k));
      const ib = CORE_ORDER.findIndex((k) => tb.includes(k));
      const ra = ia === -1 ? 99 : ia;
      const rb = ib === -1 ? 99 : ib;
      return ra !== rb ? ra - rb : a.node_id.localeCompare(b.node_id);
    });

    // Sort CU nodes grouped by gnb_id / donor name
    byLayer.CU.sort((a, b) => {
      const ga = String(a.gnb_id || a.platform_id || '');
      const gb = String(b.gnb_id || b.platform_id || '');
      if (ga !== gb) return ga.localeCompare(gb);
      return a.node_id.localeCompare(b.node_id);
    });

    const { depth: duDepthMap, parentDusOf, ruToDu, mtToDu } = this._computeDuHopDepths(
      this.data.nodes,
      this.data.links,
      this.data.cells
    );

    // Map cells to RU (or DU if no separate RU is visible)
    const visibleIds = new Set(visibleNodes.map((n) => n.node_id));
    const cellsByHostNode = new Map();
    for (const cell of this.data.cells) {
      const hostId = (cell.ru_node_id && visibleIds.has(cell.ru_node_id))
        ? cell.ru_node_id
        : (cell.du_node_id && visibleIds.has(cell.du_node_id) ? cell.du_node_id : null);
      if (!hostId) continue;
      if (!cellsByHostNode.has(hostId)) cellsByHostNode.set(hostId, []);
      cellsByHostNode.get(hostId).push(cell);
    }

    const cardW = 144;
    const cardH = 44;
    const colGap = 22;
    const rowGap = 114;
    let cursorY = 64;

    const placeRow = (items, y, preferredXFn = null) => {
      if (items.length === 0) return;
      const ordered = [...items];
      if (preferredXFn) {
        ordered.sort((a, b) => {
          const xa = preferredXFn(a);
          const xb = preferredXFn(b);
          if (xa !== xb) return xa - xb;
          return a.node_id.localeCompare(b.node_id);
        });
      }
      const totalW = ordered.length * cardW + (ordered.length - 1) * colGap;
      const startX = -totalW / 2 + cardW / 2;
      ordered.forEach((node, idx) => {
        const hostCells = cellsByHostNode.get(node.node_id) || [];
        const extraH = hostCells.length > 0 ? 18 : 0;
        this.layoutNodes.set(node.node_id, {
          node,
          x: startX + idx * (cardW + colGap),
          y,
          w: cardW,
          h: cardH + extraH,
          hopDepth: duDepthMap.get(node.node_id) ?? 0,
          cells: hostCells,
        });
      });
    };

    // Tier 0: CORE
    if (byLayer.CORE.length > 0) {
      const yTop = cursorY - 48;
      placeRow(byLayer.CORE, cursorY);
      this.tierBands.push({
        label: TIER_META[0].label,
        accent: TIER_META[0].accent,
        yTop,
        yBottom: cursorY + 38,
        subLabels: [],
      });
      cursorY += rowGap;
    }

    // Tier 1: CU
    if (byLayer.CU.length > 0) {
      const yTop = cursorY - 48;
      placeRow(byLayer.CU, cursorY);
      this.tierBands.push({
        label: TIER_META[1].label,
        accent: TIER_META[1].accent,
        yTop,
        yBottom: cursorY + 38,
        subLabels: [],
      });
      cursorY += rowGap;
    }

    // Tier 2: DU & Multi-Hop IAB (staggered sub-rows by hop depth)
    if (byLayer.DU.length > 0) {
      const hopGroups = new Map();
      for (const du of byLayer.DU) {
        const d = duDepthMap.get(du.node_id) ?? 0;
        if (!hopGroups.has(d)) hopGroups.set(d, []);
        hopGroups.get(d).push(du);
      }
      const sortedDepths = [...hopGroups.keys()].sort((a, b) => a - b);
      const yTop = cursorY - 48;
      const subLabels = [];

      for (const d of sortedDepths) {
        const group = hopGroups.get(d);
        subLabels.push({
          y: cursorY,
          text: d === 0 ? 'DONOR DU' : `HOP-${d} IAB`,
        });

        // Order by average X of connected CU (hop 0) or parent DU (hop >= 1)
        placeRow(group, cursorY, (du) => {
          if (d === 0) {
            const cuLink = this.data.links.find(
              (l) =>
                (l.source_node_id === du.node_id || l.target_node_id === du.node_id) &&
                (l.interface_type === 'F1_C' || l.interface_type === 'F1_U')
            );
            if (cuLink) {
              const otherId = cuLink.source_node_id === du.node_id ? cuLink.target_node_id : cuLink.source_node_id;
              const otherPos = this.layoutNodes.get(otherId);
              if (otherPos) return otherPos.x;
            }
            return 0;
          }
          const parents = parentDusOf.get(du.node_id);
          if (parents && parents.size > 0) {
            let sum = 0;
            let cnt = 0;
            for (const pId of parents) {
              const pos = this.layoutNodes.get(pId);
              if (pos) {
                sum += pos.x;
                cnt += 1;
              }
            }
            if (cnt > 0) return sum / cnt;
          }
          return 0;
        });

        cursorY += 86;
      }

      this.tierBands.push({
        label: TIER_META[2].label,
        accent: TIER_META[2].accent,
        yTop,
        yBottom: cursorY - 86 + 44,
        subLabels,
      });
      cursorY += 14;
    }

    // Tier 3: RU & Cells
    if (byLayer.RU.length > 0) {
      const yTop = cursorY - 48;
      placeRow(byLayer.RU, cursorY, (ru) => {
        const duId = ruToDu.get(ru.node_id);
        const duPos = duId ? this.layoutNodes.get(duId) : null;
        return duPos ? duPos.x : 0;
      });
      this.tierBands.push({
        label: TIER_META[3].label,
        accent: TIER_META[3].accent,
        yTop,
        yBottom: cursorY + 48,
        subLabels: [],
      });
      cursorY += rowGap + 10;
    }

    // Tier 4: UE & IAB-MT
    if (byLayer.UE.length > 0) {
      const yTop = cursorY - 48;
      const cellMap = new Map(this.data.cells.map((c) => [c.cell_id, c]));
      placeRow(byLayer.UE, cursorY, (ue) => {
        // Prefer X of serving cell's RU/DU or co-located DU
        if (ue.serving_cell_id) {
          const c = cellMap.get(ue.serving_cell_id);
          const hostPos = this.layoutNodes.get(c?.ru_node_id) || this.layoutNodes.get(c?.du_node_id);
          if (hostPos) return hostPos.x;
        }
        const coDuId = mtToDu.get(ue.node_id);
        if (coDuId && this.layoutNodes.has(coDuId)) {
          return this.layoutNodes.get(coDuId).x;
        }
        const rfLink = this.data.links.find(
          (l) =>
            (l.source_node_id === ue.node_id || l.target_node_id === ue.node_id) &&
            (l.interface_type === 'UU_ACCESS' || l.interface_type === 'UU_BH_MCG' || l.interface_type === 'UU_BH_SCG')
        );
        if (rfLink) {
          const otherId = rfLink.source_node_id === ue.node_id ? rfLink.target_node_id : rfLink.source_node_id;
          const otherPos = this.layoutNodes.get(otherId);
          if (otherPos) return otherPos.x;
        }
        return 0;
      });
      this.tierBands.push({
        label: TIER_META[4].label,
        accent: TIER_META[4].accent,
        yTop,
        yBottom: cursorY + 40,
        subLabels: [],
      });
      cursorY += rowGap;
    }

    // Compute layout bounds
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const ln of this.layoutNodes.values()) {
      if (ln.x - ln.w / 2 < minX) minX = ln.x - ln.w / 2;
      if (ln.x + ln.w / 2 > maxX) maxX = ln.x + ln.w / 2;
      if (ln.y - ln.h / 2 < minY) minY = ln.y - ln.h / 2;
      if (ln.y + ln.h / 2 > maxY) maxY = ln.y + ln.h / 2;
    }
    this.bounds = {
      minX: (Number.isFinite(minX) ? minX : -300) - 240, // dedicated left gutter for tier labels
      maxX: (Number.isFinite(maxX) ? maxX : 300) + 48,
      minY: (Number.isFinite(minY) ? minY : 0) - 52,
      maxY: (Number.isFinite(maxY) ? maxY : 400) + 46,
    };
  }

  _bindEvents() {
    this.canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = this.canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const before = this.screenToWorld(mx, my);
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      this.scale = Math.max(this.minScale, Math.min(this.maxScale, this.scale * factor));
      const after = this.screenToWorld(mx, my);
      this.camX += before.x - after.x;
      this.camY += before.y - after.y;
    }, { passive: false });

    this.canvas.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      const rect = this.canvas.getBoundingClientRect();
      this.panning = true;
      this.panStart = {
        x: e.clientX - rect.left,
        y: e.clientY - rect.top,
        camX: this.camX,
        camY: this.camY,
        moved: false,
      };
    });

    window.addEventListener('mousemove', (e) => {
      const rect = this.canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const inside = mx >= 0 && my >= 0 && mx <= this.width && my <= this.height;

      if (this.panning && this.panStart) {
        const dx = mx - this.panStart.x;
        const dy = my - this.panStart.y;
        if (Math.abs(dx) > 3 || Math.abs(dy) > 3) this.panStart.moved = true;
        this.camX = this.panStart.camX - dx / this.scale;
        this.camY = this.panStart.camY - dy / this.scale;
        return;
      }

      if (inside) {
        const hit = this._hitTest(mx, my);
        this.hovered = hit;
        this.canvas.style.cursor = hit ? 'pointer' : 'grab';
        if (this.callbacks.onHover) this.callbacks.onHover(hit, mx, my);
      } else if (this.hovered) {
        this.hovered = null;
        if (this.callbacks.onHover) this.callbacks.onHover(null, 0, 0);
      }
    });

    window.addEventListener('mouseup', (e) => {
      if (!this.panning) return;
      const wasMoved = this.panStart?.moved;
      this.panning = false;
      this.panStart = null;
      if (!wasMoved) {
        const rect = this.canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        if (mx >= 0 && my >= 0 && mx <= this.width && my <= this.height) {
          const hit = this._hitTest(mx, my);
          if (hit?.type === 'cell' && this.callbacks.onSelectCell) {
            this.callbacks.onSelectCell(hit.item.cell_id);
          } else if (hit?.type === 'node' && this.callbacks.onSelectNode) {
            this.callbacks.onSelectNode(hit.item.node_id);
          } else if (hit?.type === 'link' && this.callbacks.onSelectLink) {
            this.callbacks.onSelectLink(hit.item.link_id);
          }
        }
      }
    });

    this.canvas.addEventListener('mouseleave', () => {
      if (!this.panning) {
        this.hovered = null;
        if (this.callbacks.onHover) this.callbacks.onHover(null, 0, 0);
      }
    });
  }

  _hitTest(mx, my) {
    // 1. Cell PCI badges first
    for (const cb of this.renderedCellBadges) {
      if (mx >= cb.sx && mx <= cb.sx + cb.sw && my >= cb.sy && my <= cb.sy + cb.sh) {
        return { type: 'cell', item: cb.cell, sx: mx, sy: my };
      }
    }

    // 2. Node cards
    const w = this.screenToWorld(mx, my);
    for (const ln of this.layoutNodes.values()) {
      if (
        w.x >= ln.x - ln.w / 2 &&
        w.x <= ln.x + ln.w / 2 &&
        w.y >= ln.y - ln.h / 2 &&
        w.y <= ln.y + ln.h / 2
      ) {
        return { type: 'node', item: ln.node, sx: mx, sy: my };
      }
    }

    // 3. Links
    let bestLink = null;
    let bestDist = 8;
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
      this._render(now);
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  _render(now) {
    const ctx = this.ctx;
    ctx.save();
    ctx.scale(this.dpr, this.dpr);

    // Background + subtle tactical dot matrix
    ctx.fillStyle = '#070b14';
    ctx.fillRect(0, 0, this.width, this.height);
    this._drawDotGrid(ctx);

    // Tier horizontal bands (world space -> screen space)
    this._drawTierBands(ctx);

    // Curved protocol links
    this._drawEdges(ctx, now);

    // Node cards & Cell PCI badges
    this._drawNodeCards(ctx, now);

    ctx.restore();
  }

  _drawDotGrid(ctx) {
    const spacing = Math.max(18, 28 * this.scale);
    const ox = ((this.width / 2 - this.camX * this.scale) % spacing + spacing) % spacing;
    const oy = ((this.height / 2 - this.camY * this.scale) % spacing + spacing) % spacing;
    ctx.fillStyle = 'rgba(56, 189, 248, 0.08)';
    for (let x = ox; x < this.width; x += spacing) {
      for (let y = oy; y < this.height; y += spacing) {
        ctx.fillRect(x, y, 1.2, 1.2);
      }
    }
  }

  _drawTierBands(ctx) {
    const bandLeftW = this.bounds.minX;
    const bandRightW = this.bounds.maxX;

    for (let i = 0; i < this.tierBands.length; i++) {
      const band = this.tierBands[i];
      const tl = this.worldToScreen(bandLeftW, band.yTop);
      const br = this.worldToScreen(bandRightW, band.yBottom);
      const bh = br.y - tl.y;

      ctx.save();
      ctx.fillStyle = i % 2 === 0 ? 'rgba(15, 23, 42, 0.34)' : 'rgba(11, 17, 32, 0.2)';
      ctx.fillRect(0, tl.y, this.width, bh);

      // Top divider line
      ctx.strokeStyle = 'rgba(28, 42, 70, 0.65)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, tl.y);
      ctx.lineTo(this.width, tl.y);
      ctx.stroke();

      // Left accent bar
      ctx.fillStyle = band.accent;
      ctx.globalAlpha = 0.7;
      ctx.fillRect(0, tl.y + 1, 3, bh - 2);
      ctx.globalAlpha = 1;

      // Tier title pinned cleanly inside left gutter
      ctx.font = '700 9px "JetBrains Mono", ui-monospace, monospace';
      ctx.fillStyle = band.accent;
      ctx.globalAlpha = 0.88;
      ctx.fillText(band.label, 8, tl.y + 12);
      ctx.globalAlpha = 1;

      // Hop depth sub-row labels in Tier 2 (offset below tier header so they never collide)
      for (const sub of band.subLabels) {
        const sp = this.worldToScreen(bandLeftW + 10, sub.y);
        if (sp.y < tl.y + 22) continue;
        ctx.font = '600 8.5px "JetBrains Mono", ui-monospace, monospace';
        ctx.fillStyle = 'rgba(125, 211, 252, 0.55)';
        ctx.fillText(sub.text, 8, sp.y + 3);
      }
      ctx.restore();
    }
  }

  _drawEdges(ctx, now) {
    this.renderedLinks = [];
    const hlActive = this.highlight.mode !== 'none';
    const animPhase = (now * 0.045) % 40;

    // Group parallel links between same node pair
    const pairBuckets = new Map();
    const visibleLinks = [];
    for (const link of this.data.links) {
      const a = this.layoutNodes.get(link.source_node_id);
      const b = this.layoutNodes.get(link.target_node_id);
      if (!a || !b) continue;
      const isHl = this.highlight.linkIds.has(link.link_id);
      const plane = inferLinkPlane(link);
      if (!isHl && !this.filters.planes.has(plane)) continue;

      const key = link.source_node_id < link.target_node_id
        ? `${link.source_node_id}|${link.target_node_id}`
        : `${link.target_node_id}|${link.source_node_id}`;
      if (!pairBuckets.has(key)) pairBuckets.set(key, []);
      pairBuckets.get(key).push(link.link_id);
      visibleLinks.push({ link, a, b, key, isHl });
    }

    for (const item of visibleLinks) {
      const { link, a, b, key, isHl } = item;
      const bucket = pairBuckets.get(key);
      const idx = bucket.indexOf(link.link_id);
      const count = bucket.length;

      // Determine anchor points (bottom -> top for inter-tier, side/arc for same-tier)
      let ax = a.x, ay = a.y, bx = b.x, by = b.y;
      const sameRow = Math.abs(a.y - b.y) < 12;
      if (sameRow) {
        ax = a.x < b.x ? a.x + a.w / 2 : a.x - a.w / 2;
        bx = a.x < b.x ? b.x - b.w / 2 : b.x + b.w / 2;
      } else if (a.y < b.y) {
        ay = a.y + a.h / 2;
        by = b.y - b.h / 2;
      } else {
        ay = a.y - a.h / 2;
        by = b.y + b.h / 2;
      }

      const p0 = this.worldToScreen(ax, ay);
      const p1 = this.worldToScreen(bx, by);
      const dx = p1.x - p0.x;
      const dy = p1.y - p0.y;
      const len = Math.hypot(dx, dy) || 1;

      // Control point for clean curve + parallel link separation
      let spread = count > 1 ? (idx - (count - 1) / 2) * 26 * this.scale : 0;
      if (sameRow) {
        spread += (idx % 2 === 0 ? -1 : 1) * Math.min(36, len * 0.22);
      } else if (count === 1 && Math.abs(dx) < 10 && Math.abs(dy) > 130 * this.scale) {
        // Gentle bow for multi-tier spanning vertical links (e.g. F1-C over intermediate rows)
        spread = 28 * this.scale;
      }
      const nx = -dy / len;
      const ny = dx / len;
      const cx = (p0.x + p1.x) / 2 + nx * spread;
      const cy = (p0.y + p1.y) / 2 + ny * spread;

      this.renderedLinks.push({ link, x0: p0.x, y0: p0.y, cx, cy, x1: p1.x, y1: p1.y });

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
      ctx.globalAlpha = dimmed ? 0.13 : isHl || isHovered || isSelected ? 1 : 0.82;

      if (isHl || isHovered || isSelected) {
        ctx.beginPath();
        ctx.moveTo(p0.x, p0.y);
        ctx.quadraticCurveTo(cx, cy, p1.x, p1.y);
        ctx.strokeStyle = strokeColor;
        ctx.lineWidth = (style.width + 4.5) * Math.min(1.2, Math.max(0.7, this.scale));
        ctx.globalAlpha = 0.24;
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      ctx.beginPath();
      ctx.moveTo(p0.x, p0.y);
      ctx.quadraticCurveTo(cx, cy, p1.x, p1.y);
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = isHl || isHovered || isSelected ? style.width + 0.9 : style.width;

      if (isDown) {
        ctx.setLineDash([5, 5]);
      } else if (isDegraded) {
        ctx.setLineDash([4, 4]);
      } else if (style.dash) {
        ctx.setLineDash(style.dash);
        if (style.animated || isHl) ctx.lineDashOffset = -animPhase;
      } else if (isHl) {
        ctx.setLineDash([9, 4]);
        ctx.lineDashOffset = -animPhase * 1.1;
      }

      ctx.stroke();
      ctx.setLineDash([]);

      // Edge interface label pill
      const showLabel = isHl || isHovered || isSelected || (this.scale >= 0.65 && len > 42 && !dimmed);
      if (showLabel) {
        const lx = 0.25 * p0.x + 0.5 * cx + 0.25 * p1.x;
        const ly = 0.25 * p0.y + 0.5 * cy + 0.25 * p1.y;
        const txt = isDown ? `${style.label} ✕` : style.label;
        const fs = Math.max(8, Math.min(10, 9.5 * this.scale));
        ctx.font = `700 ${fs}px "JetBrains Mono", ui-monospace, monospace`;
        const tw = ctx.measureText(txt).width;
        const ph = fs + 5;
        ctx.fillStyle = 'rgba(7, 11, 20, 0.9)';
        ctx.fillRect(lx - tw / 2 - 4, ly - ph / 2, tw + 8, ph);
        ctx.strokeStyle = isHl || isHovered || isSelected ? strokeColor : 'rgba(44, 65, 107, 0.8)';
        ctx.lineWidth = 0.8;
        ctx.strokeRect(lx - tw / 2 - 4, ly - ph / 2, tw + 8, ph);
        ctx.fillStyle = isDown ? '#fda4af' : strokeColor;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(txt, lx, ly + 0.5);
      }

      ctx.restore();
    }
  }

  _drawNodeCards(ctx, now) {
    this.renderedCellBadges = [];
    const hlActive = this.highlight.mode !== 'none';
    const pulse = 0.5 + 0.5 * Math.sin(now * 0.006);

    for (const ln of this.layoutNodes.values()) {
      const { node, x, y, w, h, cells } = ln;
      const topLeft = this.worldToScreen(x - w / 2, y - h / 2);
      const sw = w * this.scale;
      const sh = h * this.scale;
      const sx = topLeft.x;
      const sy = topLeft.y;

      const isSelected = this.selection.type === 'node' && this.selection.id === node.node_id;
      const isHovered = this.hovered?.type === 'node' && this.hovered.item.node_id === node.node_id;
      const isHl = this.highlight.nodeIds.has(node.node_id);
      const dimmed = hlActive && !isHl && !isSelected && !isHovered;

      const layerColor = LAYER_COLORS[node.layer] || '#94a3b8';
      const stateColor = STATE_COLORS[node.state] || '#10b981';
      const rad = Math.max(3, 6 * this.scale);

      ctx.save();
      ctx.globalAlpha = dimmed ? 0.2 : 1;

      // Selection / Highlight outer halo
      if (isSelected || isHl) {
        roundRectPath(ctx, sx - 3, sy - 3, sw + 6, sh + 6, rad + 2);
        ctx.strokeStyle = isSelected ? '#22d3ee' : '#38bdf8';
        ctx.lineWidth = isSelected ? 2 + pulse : 1.8;
        ctx.stroke();
      }

      // Card body
      roundRectPath(ctx, sx, sy, sw, sh, rad);
      ctx.fillStyle = isSelected ? '#122642' : isHovered ? '#162544' : '#0f172a';
      ctx.fill();
      ctx.strokeStyle = isSelected ? '#22d3ee' : isHl ? layerColor : isHovered ? '#475569' : '#243554';
      ctx.lineWidth = isSelected || isHl ? 1.6 : 1;
      ctx.stroke();

      // Colored left accent stripe
      ctx.fillStyle = layerColor;
      roundRectPath(ctx, sx + 1, sy + 1, Math.max(3, 4 * this.scale), sh - 2, rad * 0.5);
      ctx.fill();

      // State indicator dot (top-right)
      const dotR = Math.max(2.5, 3.6 * this.scale);
      ctx.beginPath();
      ctx.arc(sx + sw - 8 * this.scale, sy + 9 * this.scale, dotR, 0, Math.PI * 2);
      ctx.fillStyle = stateColor;
      ctx.fill();

      // Node Title (compact smart label so cards stay crisp at Split-View scale)
      const shortName = this._compactCardName(node);
      const titleFs = Math.max(9.5, Math.min(12.5, 11.5 * this.scale));
      ctx.font = `700 ${titleFs}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
      ctx.fillStyle = '#f8fafc';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      const title = this._truncateText(ctx, shortName, sw - 20 * this.scale);
      ctx.fillText(title, sx + 9 * this.scale, sy + 6 * this.scale);

      // Subtitle (3GPP ID / BAP / SUPI / Node Type)
      const subParts = [];
      if (node.bap_address) subParts.push(`BAP ${node.bap_address}`);
      else if (node.supi) subParts.push(`...${String(node.supi).slice(-5)}`);
      else if (node.gnb_du_id != null) subParts.push(`DU#${node.gnb_du_id}`);
      else if (node.gnb_id) subParts.push(`gNB ${node.gnb_id}`);
      else if (node.node_type) subParts.push(node.node_type);

      const subFs = Math.max(7, Math.min(10, 9 * this.scale));
      ctx.font = `500 ${subFs}px "JetBrains Mono", ui-monospace, monospace`;
      ctx.fillStyle = '#94a3b8';
      const sub = this._truncateText(ctx, subParts.join(' · ') || node.layer, sw - 16 * this.scale);
      ctx.fillText(sub, sx + 9 * this.scale, sy + 21 * this.scale);

      // Attached Cell PCI badges (inside bottom of RU/DU card)
      if (cells && cells.length > 0 && this.scale >= 0.45) {
        const badgeH = Math.max(11, 14 * this.scale);
        const by = sy + sh - badgeH - 4 * this.scale;
        let bx = sx + 8 * this.scale;
        const badgeFs = Math.max(7, Math.min(9.5, 8.5 * this.scale));
        ctx.font = `700 ${badgeFs}px "JetBrains Mono", ui-monospace, monospace`;

        for (const cell of cells.slice(0, 2)) {
          const isCellHl = this.highlight.cellIds.has(cell.cell_id) ||
            (this.selection.type === 'cell' && this.selection.id === cell.cell_id);
          const lbl = `PCI ${cell.pci ?? '?'}${cell.band ? ' ' + cell.band : ''}`;
          const bw = Math.min(ctx.measureText(lbl).width + 8 * this.scale, sw - 16 * this.scale);

          roundRectPath(ctx, bx, by, bw, badgeH, 3);
          ctx.fillStyle = isCellHl ? 'rgba(34, 211, 238, 0.28)' : 'rgba(20, 184, 166, 0.16)';
          ctx.fill();
          ctx.strokeStyle = isCellHl ? '#22d3ee' : 'rgba(45, 212, 191, 0.5)';
          ctx.lineWidth = 0.9;
          ctx.stroke();

          ctx.fillStyle = isCellHl ? '#ecfeff' : '#5eead4';
          ctx.textBaseline = 'middle';
          ctx.fillText(lbl, bx + 4 * this.scale, by + badgeH / 2 + 0.5);

          this.renderedCellBadges.push({ cell, sx: bx, sy: by, sw: bw, sh: badgeH });
          bx += bw + 4 * this.scale;
        }
      }

      ctx.restore();
    }
  }

  _compactCardName(node) {
    const raw = String(node.name || node.node_id || '');
    return raw
      .replace(/^Open5GS\s+/i, '')
      .replace(/^OCUDU\s+/i, '')
      .replace(/^5GC\s+/i, '')
      .replace(/\s*\(open5gs-ntpf0\)/i, '')
      .replace(/\s*\(n78\)/i, '')
      .replace(/\s*\(0x[0-9a-f]+\)/i, '')
      .replace(/\s*\(BAP\s+0x[0-9a-f]+\)/i, '')
      .replace(/^Forward Recon\s+/i, '')
      .replace(/^Convoy Medic\s+/i, '')
      .replace(/^Scout Drone\s+/i, '')
      .trim() || raw;
  }

  _truncateText(ctx, text, maxW) {
    const s = String(text || '');
    if (maxW <= 12) return '';
    if (ctx.measureText(s).width <= maxW) return s;
    let out = s;
    while (out.length > 1 && ctx.measureText(`${out}…`).width > maxW) {
      out = out.slice(0, -1);
    }
    return `${out}…`;
  }
}
