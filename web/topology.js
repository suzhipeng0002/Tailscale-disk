(() => {
  const topo = {
    data: null,
    accessUrls: {},
    selectedNodeId: "local",
    positions: {}, // nodeId -> { x, y } in canvas px
    hasCustomPos: new Set(),
    pings: {}, // ip -> { ok, latency_ms, via, detail }
    isPinging: false,
    dragging: null,
    resizeBound: false,
  };

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function fmtBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "未知";
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    let val = Number(bytes);
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return `${val.toFixed(idx === 0 ? 0 : val >= 100 ? 1 : 2)} ${units[idx]}`;
  }

  function getOsIcon(osName, role) {
    const low = (osName || "").toLowerCase();
    if (low.includes("ios") || low.includes("android") || role === "client") {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="6" y="2.5" width="12" height="19" rx="2.8"/><path d="M10.5 5.5h3"/><circle cx="12" cy="18.2" r="0.9" fill="currentColor" stroke="none"/></svg>`;
    }
    if (low.includes("mac")) {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M2 19.5h20"/></svg>`;
    }
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3.5" width="18" height="6.5" rx="1.6"/><rect x="3" y="14" width="18" height="6.5" rx="1.6"/><circle cx="7" cy="6.75" r="1" fill="currentColor" stroke="none"/><circle cx="7" cy="17.25" r="1" fill="currentColor" stroke="none"/><path d="M11 6.75h6M11 17.25h6"/></svg>`;
  }

  function copyText(text) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => {
        window.TailscaleDiskActions?.toast?.(`已复制 ${text}`);
      }).catch(() => {});
    }
  }

  function effectiveConn(nodeOrEdge, ip) {
    const ping = ip ? topo.pings[ip] : null;
    if (ping && ping.ok) {
      if (ping.via === "direct") return { mode: "direct", label: "P2P 直连", latency: ping.latency_ms, detail: ping.detail };
      if (ping.via === "relay") return { mode: "relay", label: ping.detail || "DERP 中继", latency: ping.latency_ms, detail: ping.detail };
      return { mode: "online", label: "在线", latency: ping.latency_ms, detail: ping.detail };
    }
    if (ping && !ping.ok && !nodeOrEdge.online) {
      return { mode: "offline", label: "离线", latency: null, detail: ping.detail };
    }
    const mode = nodeOrEdge.connection || (nodeOrEdge.online ? "online" : "offline");
    const label = nodeOrEdge.connection_label || nodeOrEdge.label || (mode === "direct" ? "P2P 直连" : mode === "offline" ? "离线" : "在线");
    return { mode, label, latency: null, detail: nodeOrEdge.cur_addr || (nodeOrEdge.relay ? `DERP (${nodeOrEdge.relay})` : "") };
  }

  function latencyClass(ms) {
    if (ms === null || ms === undefined) return "";
    if (ms < 60) return "good";
    if (ms < 150) return "mid";
    return "slow";
  }

  function computeAutoLayout(nodes, width, height) {
    const cx = Math.max(180, width / 2);
    const cy = Math.max(150, height / 2);
    const hub = nodes.find((n) => n.role === "hub") || nodes[0];
    const others = nodes.filter((n) => n !== hub);

    const next = {};
    if (hub) {
      next[hub.id] = { x: cx, y: cy };
    }
    const count = others.length;
    if (count === 1) {
      const dx = Math.min(260, width * 0.28);
      next[hub.id] = { x: cx - dx * 0.55, y: cy };
      next[others[0].id] = { x: cx + dx * 0.75, y: cy };
    } else if (count === 2) {
      const rx = Math.min(275, Math.max(180, width * 0.31));
      const ry = Math.min(115, Math.max(60, height * 0.2));
      next[hub.id] = { x: cx, y: cy };
      next[others[0].id] = { x: cx - rx, y: cy - ry * 0.35 };
      next[others[1].id] = { x: cx + rx, y: cy + ry * 0.35 };
    } else if (count > 2) {
      const rx = Math.min(280, Math.max(170, width * 0.33));
      const ry = Math.min(185, Math.max(125, height * 0.33));
      others.forEach((node, i) => {
        const angle = -Math.PI / 2 + (i * 2 * Math.PI) / count;
        next[node.id] = {
          x: cx + Math.cos(angle) * rx,
          y: cy + Math.sin(angle) * ry,
        };
      });
    }
    return next;
  }

  function getCanvasSize() {
    const stage = document.getElementById("topoStage");
    if (!stage) return { width: 760, height: 520 };
    const rect = stage.getBoundingClientRect();
    return {
      width: Math.max(360, rect.width || 760),
      height: Math.max(420, rect.height || 520),
    };
  }

  function ensurePositions(nodes, forceReset = false) {
    const { width, height } = getCanvasSize();
    const auto = computeAutoLayout(nodes, width, height);
    if (forceReset) {
      topo.hasCustomPos.clear();
      topo.positions = auto;
      return;
    }
    for (const n of nodes) {
      if (!topo.positions[n.id] || !topo.hasCustomPos.has(n.id)) {
        topo.positions[n.id] = auto[n.id] || { x: width / 2, y: height / 2 };
      } else {
        // Keep custom positions inside current viewport bounds.
        topo.positions[n.id].x = Math.min(Math.max(115, topo.positions[n.id].x), width - 115);
        topo.positions[n.id].y = Math.min(Math.max(78, topo.positions[n.id].y), height - 78);
      }
    }
  }

  function renderKpis(data) {
    const nodes = data.nodes || [];
    const edges = data.edges || [];
    const onlineNodes = nodes.filter((n) => n.online).length;
    const nodeById = Object.fromEntries(nodes.map((n) => [n.id, n]));

    let directCount = 0;
    let relayCount = 0;
    for (const e of edges) {
      const target = nodeById[e.target];
      const info = effectiveConn(e, target?.tailscale_ip);
      if (info.mode === "direct") directCount += 1;
      else if (info.mode === "relay") relayCount += 1;
    }

    const regions = data.derp_regions || [];
    const kpiNodes = document.getElementById("topoKpiNodes");
    const kpiLinks = document.getElementById("topoKpiLinks");
    const kpiDerp = document.getElementById("topoKpiDerp");
    if (kpiNodes) kpiNodes.textContent = `${onlineNodes} / ${nodes.length}`;
    if (kpiLinks) {
      kpiLinks.textContent = directCount > 0 ? `${directCount} 直连 · ${relayCount} 中继` : `${relayCount} 中继 · ${edges.length} 链路`;
    }
    if (kpiDerp) {
      kpiDerp.textContent = regions.length ? regions.map((r) => `DERP · ${r}`).join(" / ") : "无中继";
    }
  }

  function renderEdgesAndPills() {
    const svg = document.getElementById("topoSvg");
    const pillsLayer = document.getElementById("topoEdgePills");
    if (!svg || !pillsLayer || !topo.data) return;

    const { width, height } = getCanvasSize();
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("width", String(width));
    svg.setAttribute("height", String(height));

    const nodes = topo.data.nodes || [];
    const edges = topo.data.edges || [];
    const nodeById = Object.fromEntries(nodes.map((n) => [n.id, n]));

    const defs = `
      <defs>
        <filter id="topoGlow" x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="3.5" result="blur"/>
          <feMerge>
            <feMergeNode in="blur"/>
            <feMergeNode in="SourceGraphic"/>
          </feMerge>
        </filter>
        <linearGradient id="gradDirect" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#34d399"/>
          <stop offset="100%" stop-color="#38bdf8"/>
        </linearGradient>
        <linearGradient id="gradRelay" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#fbbf24"/>
          <stop offset="100%" stop-color="#fb923c"/>
        </linearGradient>
        <linearGradient id="gradOnline" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#60a5fa"/>
          <stop offset="100%" stop-color="#818cf8"/>
        </linearGradient>
      </defs>`;

    const edgePaths = [];
    const pillItems = [];

    edges.forEach((edge, idx) => {
      const p1 = topo.positions[edge.source];
      const p2 = topo.positions[edge.target];
      if (!p1 || !p2) return;

      const target = nodeById[edge.target];
      const info = effectiveConn(edge, target?.tailscale_ip);
      const isHighlighted = !topo.selectedNodeId || topo.selectedNodeId === edge.source || topo.selectedNodeId === edge.target;
      const dimCls = isHighlighted ? "" : "is-dim";

      const dx = p2.x - p1.x;
      const dy = p2.y - p1.y;
      const dist = Math.hypot(dx, dy) || 1;
      const bend = Math.min(48, dist * 0.14) * (idx % 2 === 0 ? -1 : 1);
      const mx = (p1.x + p2.x) / 2 - (dy / dist) * bend;
      const my = (p1.y + p2.y) / 2 + (dx / dist) * bend;
      const d = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;

      // Point on quadratic bezier at t=0.5
      const lx = 0.25 * p1.x + 0.5 * mx + 0.25 * p2.x;
      const ly = 0.25 * p1.y + 0.5 * my + 0.25 * p2.y;

      const strokeRef =
        info.mode === "direct"
          ? "url(#gradDirect)"
          : info.mode === "relay"
          ? "url(#gradRelay)"
          : info.mode === "online"
          ? "url(#gradOnline)"
          : "#475569";

      const isDashed = info.mode === "relay" || info.mode === "offline";
      edgePaths.push(`
        <g class="topo-edge mode-${info.mode} ${dimCls}">
          <path d="${d}" fill="none" stroke="${strokeRef}" stroke-width="${isHighlighted ? 2.6 : 1.8}"
            ${isDashed ? 'stroke-dasharray="7 6"' : ""}
            ${info.mode === "direct" ? 'filter="url(#topoGlow)"' : ""}
            opacity="${info.mode === "offline" ? 0.35 : 0.85}"/>
          ${
            info.mode !== "offline"
              ? `<path class="topo-flow-line" d="${d}" fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-dasharray="4 22" opacity="${isHighlighted ? 0.75 : 0.25}"/>`
              : ""
          }
        </g>`);

      const latHtml =
        info.latency !== null && info.latency !== undefined
          ? `<span class="topo-pill-lat ${latencyClass(info.latency)}">${info.latency} ms</span>`
          : "";

      pillItems.push(`
        <div class="topo-edge-pill mode-${info.mode} ${dimCls}" style="left:${lx.toFixed(1)}px;top:${ly.toFixed(1)}px;">
          <span class="topo-pill-dot"></span>
          <span>${esc(info.label)}</span>
          ${latHtml}
        </div>`);
    });

    svg.innerHTML = defs + edgePaths.join("");
    pillsLayer.innerHTML = pillItems.join("");
  }

  function renderNodes() {
    const layer = document.getElementById("topoNodes");
    if (!layer || !topo.data) return;
    const nodes = topo.data.nodes || [];

    layer.innerHTML = nodes
      .map((node) => {
        const pos = topo.positions[node.id] || { x: 240, y: 200 };
        const selected = topo.selectedNodeId === node.id;
        const info = node.role === "hub"
          ? { mode: "local", label: "本机服务", latency: null }
          : effectiveConn(node, node.tailscale_ip);

        const storageHtml =
          node.total_bytes > 0
            ? `
              <div class="topo-node-storage">
                <div class="topo-mini-bar"><div class="topo-mini-fill ${node.used_percent >= 85 ? "high" : ""}" style="width:${Math.min(100, node.used_percent || 0)}%"></div></div>
                <div class="topo-storage-meta">
                  <span>可用 ${fmtBytes(node.free_bytes)}</span>
                  <span>${node.disk_count || 1} 盘 · ${node.used_percent}%</span>
                </div>
              </div>`
            : node.role === "client"
            ? `<div class="topo-node-note">移动访问端 · 不计入存储统计</div>`
            : `<div class="topo-node-note">${node.online ? "未挂载远程存储" : "设备离线"}</div>`;

        const latBadge =
          info.latency !== null && info.latency !== undefined
            ? `<span class="topo-chip lat ${latencyClass(info.latency)}">${info.latency} ms</span>`
            : "";

        return `
          <div class="topo-node role-${esc(node.role)} ${node.online ? "is-online" : "is-offline"} ${selected ? "is-selected" : ""}"
               data-node-id="${esc(node.id)}"
               style="left:${pos.x.toFixed(1)}px;top:${pos.y.toFixed(1)}px;">
            ${node.role === "hub" ? '<span class="topo-hub-ring"></span>' : ""}
            <div class="topo-node-head">
              <div class="topo-node-ico role-${esc(node.role)}">${getOsIcon(node.os, node.role)}</div>
              <div class="topo-node-title-wrap">
                <div class="topo-node-name" title="${esc(node.name)}">${esc(node.name)}</div>
                <div class="topo-node-ip" data-copy-ip="${esc(node.tailscale_ip)}" title="点击复制 IP">
                  <span class="topo-status-dot ${node.online ? "online" : "offline"}"></span>
                  <span>${esc(node.tailscale_ip || "未知 IP")}</span>
                </div>
              </div>
            </div>
            ${storageHtml}
            <div class="topo-node-foot">
              <span class="topo-chip role-${esc(node.role)}">${esc(node.role_label)}</span>
              <span class="topo-chip conn-${esc(info.mode)}">${esc(info.label)}</span>
              ${latBadge}
            </div>
          </div>`;
      })
      .join("");

    layer.querySelectorAll("[data-copy-ip]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        copyText(el.getAttribute("data-copy-ip"));
      });
    });

    layer.querySelectorAll(".topo-node").forEach((card) => {
      card.addEventListener("pointerdown", (e) => {
        if (e.target.closest("[data-copy-ip]")) return;
        const nid = card.getAttribute("data-node-id");
        const stage = document.getElementById("topoStage");
        if (!stage || !nid) return;
        const stageRect = stage.getBoundingClientRect();
        const cur = topo.positions[nid] || { x: 200, y: 200 };
        topo.dragging = {
          nodeId: nid,
          card,
          pointerId: e.pointerId,
          startClientX: e.clientX,
          startClientY: e.clientY,
          origX: cur.x,
          origY: cur.y,
          moved: false,
          stageW: stageRect.width,
          stageH: stageRect.height,
        };
        card.setPointerCapture(e.pointerId);
      });

      card.addEventListener("pointermove", (e) => {
        if (!topo.dragging || topo.dragging.card !== card) return;
        const dx = e.clientX - topo.dragging.startClientX;
        const dy = e.clientY - topo.dragging.startClientY;
        if (!topo.dragging.moved && Math.hypot(dx, dy) > 5) {
          topo.dragging.moved = true;
          card.classList.add("is-dragging");
        }
        if (topo.dragging.moved) {
          const nx = Math.min(Math.max(115, topo.dragging.origX + dx), topo.dragging.stageW - 115);
          const ny = Math.min(Math.max(76, topo.dragging.origY + dy), topo.dragging.stageH - 76);
          topo.positions[topo.dragging.nodeId] = { x: nx, y: ny };
          topo.hasCustomPos.add(topo.dragging.nodeId);
          card.style.left = `${nx.toFixed(1)}px`;
          card.style.top = `${ny.toFixed(1)}px`;
          renderEdgesAndPills();
        }
      });

      const finishDrag = () => {
        if (!topo.dragging || topo.dragging.card !== card) return;
        const { nodeId, moved } = topo.dragging;
        card.classList.remove("is-dragging");
        topo.dragging = null;
        if (!moved) {
          topo.selectedNodeId = nodeId;
          renderNodes();
          renderEdgesAndPills();
          renderInspector();
        }
      };

      card.addEventListener("pointerup", finishDrag);
      card.addEventListener("pointercancel", finishDrag);
    });
  }

  function renderInspector() {
    const box = document.getElementById("topoInspector");
    if (!box || !topo.data) return;
    const nodes = topo.data.nodes || [];
    let node = nodes.find((n) => n.id === topo.selectedNodeId) || nodes[0];
    if (!node) {
      box.innerHTML = `<div class="empty">暂无节点数据</div>`;
      return;
    }
    topo.selectedNodeId = node.id;

    const info = node.role === "hub"
      ? { mode: "local", label: "本机服务", latency: null, detail: topo.accessUrls.tailscale || topo.accessUrls.local || "-" }
      : effectiveConn(node, node.tailscale_ip);

    const disksHtml = (node.disks || []).length
      ? `<div class="topo-ins-section">
          <div class="topo-ins-label">挂载磁盘</div>
          <div class="topo-ins-disks">
            ${(node.disks || [])
              .map((dk) => {
                const ok = dk.status === "ok" && dk.total_bytes > 0;
                const pct = ok ? Math.min(100, Math.round((dk.used_bytes / dk.total_bytes) * 1000) / 10) : 0;
                return `
                  <div class="topo-ins-disk">
                    <div class="topo-ins-disk-row">
                      <strong>${esc(dk.name)}</strong>
                      <span class="topo-ins-muted">${esc(dk.mount)}</span>
                    </div>
                    ${
                      ok
                        ? `<div class="topo-mini-bar"><div class="topo-mini-fill ${pct >= 85 ? "high" : ""}" style="width:${pct}%"></div></div>
                           <div class="topo-ins-disk-row small">
                             <span>已用 ${fmtBytes(dk.used_bytes)} (${pct}%)</span>
                             <span>可用 ${fmtBytes(dk.free_bytes)}</span>
                           </div>`
                        : `<div class="topo-ins-muted">${esc(dk.error || "状态未知")}</div>`
                    }
                  </div>`;
              })
              .join("")}
          </div>
        </div>`
      : "";

    const actions = [];
    if (node.default_root_id) {
      actions.push(`<button class="btn btn-primary btn-sm" type="button" id="topoBrowseBtn">浏览文件</button>`);
    }
    if (node.device_id) {
      actions.push(`<button class="btn btn-secondary btn-sm" type="button" id="topoDetailBtn">查看设备明细</button>`);
    }
    if (node.role !== "hub" && node.online) {
      actions.push(`<button class="btn btn-secondary btn-sm" type="button" id="topoSinglePingBtn">${topo.isPinging ? "测速中…" : "测试延迟"}</button>`);
    }

    box.innerHTML = `
      <div class="topo-ins-head">
        <div class="topo-node-ico role-${esc(node.role)}">${getOsIcon(node.os, node.role)}</div>
        <div style="min-width:0;flex:1;">
          <div class="topo-ins-title">${esc(node.name)}</div>
          <div class="topo-ins-sub">${esc(node.os || "unknown")} · ${esc(node.role_label)}</div>
        </div>
        <span class="badge ${node.online ? "badge-ok" : "badge-off"}">${node.online ? "在线" : "离线"}</span>
      </div>

      <div class="topo-ins-grid">
        <div class="topo-kv">
          <span>Tailscale IP</span>
          <strong class="topo-copyable" data-copy-val="${esc(node.tailscale_ip)}">${esc(node.tailscale_ip || "-")}</strong>
        </div>
        <div class="topo-kv">
          <span>链路状态</span>
          <strong>${esc(info.label)}</strong>
        </div>
        <div class="topo-kv">
          <span>实时延迟</span>
          <strong class="${info.latency !== null && info.latency !== undefined ? `topo-lat-text ${latencyClass(info.latency)}` : ""}">${
            node.role === "hub" ? "0 ms (本机)" : info.latency !== null && info.latency !== undefined ? `${info.latency} ms` : "点击测速"
          }</strong>
        </div>
        <div class="topo-kv">
          <span>端点 / 中继</span>
          <strong title="${esc(info.detail || node.relay || "-")}">${esc(info.detail || (node.relay ? `DERP (${node.relay})` : "-"))}</strong>
        </div>
        <div class="topo-kv full">
          <span>MagicDNS</span>
          <strong class="topo-copyable" data-copy-val="${esc(node.dns_name)}">${esc(node.dns_name || "-")}</strong>
        </div>
        ${
          node.role !== "hub"
            ? `<div class="topo-kv full">
                <span>会话流量</span>
                <strong>↓ ${fmtBytes(node.rx_bytes || 0)} &nbsp;/&nbsp; ↑ ${fmtBytes(node.tx_bytes || 0)}</strong>
              </div>`
            : ""
        }
      </div>

      ${disksHtml}

      ${actions.length ? `<div class="topo-ins-actions">${actions.join("")}</div>` : ""}
    `;

    box.querySelectorAll("[data-copy-val]").forEach((el) => {
      el.addEventListener("click", () => copyText(el.getAttribute("data-copy-val")));
    });

    document.getElementById("topoBrowseBtn")?.addEventListener("click", () => {
      window.TailscaleDiskActions?.openRoot?.(node.default_root_id, node.device_id || "__all__");
    });
    document.getElementById("topoDetailBtn")?.addEventListener("click", () => {
      window.TailscaleDiskActions?.selectDevice?.(node.device_id);
    });
    document.getElementById("topoSinglePingBtn")?.addEventListener("click", () => {
      runPingAll();
    });
  }

  async function runPingAll() {
    if (topo.isPinging) return;
    topo.isPinging = true;
    const btn = document.getElementById("topoPingBtn");
    if (btn) {
      btn.disabled = true;
      btn.classList.add("is-loading");
    }
    renderInspector();
    try {
      const res = await fetch("/api/topology/ping", { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      topo.pings = { ...topo.pings, ...(data.results || {}) };
      if (topo.data) {
        renderKpis(topo.data);
        renderNodes();
        renderEdgesAndPills();
        renderInspector();
      }
      window.TailscaleDiskActions?.toast?.("链路测速完成");
    } catch (err) {
      window.TailscaleDiskActions?.toast?.(`测速失败：${err.message}`);
    } finally {
      topo.isPinging = false;
      if (btn) {
        btn.disabled = false;
        btn.classList.remove("is-loading");
      }
      renderInspector();
    }
  }

  function render(topologyData, accessUrls = {}) {
    topo.data = topologyData || { nodes: [], edges: [], derp_regions: [] };
    topo.accessUrls = accessUrls || {};

    const panel = document.getElementById("topologyPanel");
    if (!panel || panel.classList.contains("hidden")) return;

    const nodes = topo.data.nodes || [];
    if (!nodes.some((n) => n.id === topo.selectedNodeId)) {
      topo.selectedNodeId = nodes[0]?.id || "local";
    }
    ensurePositions(nodes, false);
    renderKpis(topo.data);
    renderNodes();
    renderEdgesAndPills();
    renderInspector();

    if (!topo.resizeBound) {
      topo.resizeBound = true;
      window.addEventListener("resize", () => {
        const p = document.getElementById("topologyPanel");
        if (!p || p.classList.contains("hidden") || !topo.data) return;
        ensurePositions(topo.data.nodes || [], false);
        renderNodes();
        renderEdgesAndPills();
      });
    }
  }

  function resetLayout() {
    if (!topo.data) return;
    ensurePositions(topo.data.nodes || [], true);
    renderNodes();
    renderEdgesAndPills();
    window.TailscaleDiskActions?.toast?.("拓扑布局已重置");
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("topoPingBtn")?.addEventListener("click", runPingAll);
    document.getElementById("topoResetBtn")?.addEventListener("click", resetLayout);
  });

  window.TailscaleTopology = {
    render,
    runPingAll,
    resetLayout,
  };
})();
