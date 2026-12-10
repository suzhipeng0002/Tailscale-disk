(() => {
  const state = {
    refreshIntervalSec: 20,
    countdown: 20,
    overviewData: null,
    selectedDeviceId: "__all__", // "__all__" or specific device id
    roots: [],
    currentRoot: "",
    currentPath: "",
    items: [],
    renamingPath: null, // Active inline edit state; never cleared by 20s polling.
    movingPath: null,
    viewMode: localStorage.getItem("td_view") || "list", // "list" | "grid"
    showHidden: localStorage.getItem("td_hidden") === "1",
    filterType: "all",
    sortField: localStorage.getItem("td_sort_field") || "name", // "name" | "mtime" | "size" | "type"
    sortDir: localStorage.getItem("td_sort_dir") || "asc", // "asc" | "desc"
    searchActive: false,
    searchQuery: "",
    searchTruncated: false,
    dirSizeGen: 0,
    isLoadingOverview: false,
  };

  const $ = (id) => document.getElementById(id);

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

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("zh-CN", { hour12: false });
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  function computeSummaryFor(devices) {
    let totalBytes = 0;
    let usedBytes = 0;
    let freeBytes = 0;
    let countedDisks = 0;
    let excludedDisks = 0;
    let onlineDevices = 0;
    for (const dev of devices) {
      if (dev.online) onlineDevices += 1;
      for (const dk of dev.disks || []) {
        if (dk.status === "ok" && dk.counted_in_total && dk.total_bytes > 0) {
          totalBytes += dk.total_bytes;
          usedBytes += dk.used_bytes;
          freeBytes += dk.free_bytes;
          countedDisks += 1;
        } else {
          excludedDisks += 1;
        }
      }
    }
    return {
      total_devices: devices.length,
      online_devices: onlineDevices,
      offline_devices: devices.length - onlineDevices,
      counted_disks: countedDisks,
      excluded_disks: excludedDisks,
      total_bytes: totalBytes,
      used_bytes: usedBytes,
      free_bytes: freeBytes,
      used_percent: totalBytes > 0 ? Math.round((usedBytes / totalBytes) * 1000) / 10 : 0,
    };
  }

  function renderSidebar(devices, topology) {
    $("navAllCount").textContent = String(devices.length);
    $("navAllDevices").classList.toggle("active", state.selectedDeviceId === "__all__");
    const topoNav = $("navTopology");
    if (topoNav) {
      topoNav.classList.toggle("active", state.selectedDeviceId === "__topology__");
      const topoCount = $("navTopoCount");
      if (topoCount) topoCount.textContent = String((topology?.nodes || devices).length);
    }
    const manageNav = $("navDeviceManage");
    if (manageNav) {
      manageNav.classList.toggle("active", state.selectedDeviceId === "__devices_manage__");
      const manageCount = $("navManageCount");
      if (manageCount) manageCount.textContent = String(devices.length);
    }

    const container = $("sidebarDevices");
    container.innerHTML = devices
      .map((dev) => {
        const isSelected = state.selectedDeviceId === dev.id;
        const dotCls = dev.online ? "online" : "offline";
        const devIcon =
          (dev.os || "").toLowerCase().includes("mac")
            ? `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M2 20h20"/></svg>`
            : `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="18" height="6" rx="1.5"/><circle cx="7" cy="7" r="1" fill="currentColor"/><circle cx="7" cy="17" r="1" fill="currentColor"/></svg>`;

        const subDisks = (dev.disks || [])
          .filter((dk) => dk.status === "ok" && dk.root_id)
          .map((dk) => {
            const activeDisk = state.currentRoot === dk.root_id && (state.selectedDeviceId === dev.id || state.selectedDeviceId === "__all__");
            return `
              <button class="nav-disk-item ${activeDisk ? "active" : ""}" type="button" data-sidebar-disk="${escapeHtml(dk.root_id)}" data-sidebar-dev="${escapeHtml(dev.id)}">
                <span class="nav-disk-name">
                  <svg class="ico" style="width:13px;height:13px" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M5 13 7.5 6.5A2 2 0 0 1 9.4 5h5.2a2 2 0 0 1 1.9 1.5L19 13"/></svg>
                  <span>${escapeHtml(dk.name)}</span>
                </span>
                <span class="nav-disk-free">${fmtBytes(dk.free_bytes)}</span>
              </button>`;
          })
          .join("");

        return `
          <div class="sidebar-device-group">
            <button class="nav-item ${isSelected ? "active" : ""}" type="button" data-select-device="${escapeHtml(dev.id)}">
              <span class="nav-dot ${dotCls}"></span>
              ${devIcon}
              <span class="nav-label" title="${escapeHtml(dev.name)}">${escapeHtml(dev.name)}</span>
            </button>
            ${subDisks ? `<div class="nav-sub-disks">${subDisks}</div>` : ""}
          </div>`;
      })
      .join("");

    container.querySelectorAll("[data-select-device]").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectDevice(btn.getAttribute("data-select-device"));
        closeMobileSidebar();
      });
    });

    container.querySelectorAll("[data-sidebar-disk]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const devId = btn.getAttribute("data-sidebar-dev");
        const rid = btn.getAttribute("data-sidebar-disk");
        state.selectedDeviceId = devId;
        if (state.overviewData) renderOverview(state.overviewData);
        selectRootAndLoad(rid, "");
        closeMobileSidebar();
        $("fileBrowserPanel").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  }

  function selectDevice(devId) {
    state.selectedDeviceId = devId || "__all__";
    if (state.overviewData) {
      renderOverview(state.overviewData);
      if (
        state.selectedDeviceId !== "__all__" &&
        state.selectedDeviceId !== "__topology__" &&
        state.selectedDeviceId !== "__devices_manage__"
      ) {
        const dev = (state.overviewData.devices || []).find((d) => d.id === state.selectedDeviceId);
        const firstDisk = (dev?.disks || []).find((dk) => dk.status === "ok" && dk.root_id);
        if (firstDisk && firstDisk.root_id !== state.currentRoot) {
          selectRootAndLoad(firstDisk.root_id, "");
        }
      }
    }
    if (state.selectedDeviceId === "__devices_manage__") {
      loadOnboardingStatus(Boolean(onboardingStatusCache));
    }
  }

  function openMobileSidebar() {
    $("sidebar").classList.add("open");
    $("sidebarBackdrop").classList.remove("hidden");
  }

  function closeMobileSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebarBackdrop").classList.add("hidden");
  }

  function renderOverview(data) {
    state.overviewData = data;
    const allDevices = data.devices || [];

    // If selected device disappeared, fall back to all devices view.
    if (
      state.selectedDeviceId !== "__all__" &&
      state.selectedDeviceId !== "__topology__" &&
      state.selectedDeviceId !== "__devices_manage__" &&
      !allDevices.some((d) => d.id === state.selectedDeviceId)
    ) {
      state.selectedDeviceId = "__all__";
    }

    renderSidebar(allDevices, data.topology);
    renderTailnetSwitcher(data.tailnet);

    const isTopo = state.selectedDeviceId === "__topology__";
    const isManage = state.selectedDeviceId === "__devices_manage__";
    const isSpecialView = isTopo || isManage;
    $("topologyPanel")?.classList.toggle("hidden", !isTopo);
    $("deviceManagePanel")?.classList.toggle("hidden", !isManage);
    $("summaryGrid")?.classList.toggle("hidden", isSpecialView);
    $("devicesPanel")?.classList.toggle("hidden", isSpecialView);
    $("fileBrowserPanel")?.classList.toggle("hidden", isSpecialView);

    const visibleDevices =
      state.selectedDeviceId === "__all__" || isSpecialView
        ? allDevices
        : allDevices.filter((d) => d.id === state.selectedDeviceId);

    const activeDev = state.selectedDeviceId === "__all__" || isSpecialView ? null : visibleDevices[0];
    const pageTitle = isTopo ? "网络拓扑" : isManage ? "设备管理" : activeDev ? activeDev.name : "全部设备总览";
    const pageSub = isTopo
      ? "Tailscale 私有网状互联 · 全网节点状态、直连/中继链路与存储分布"
      : isManage
      ? "管理当前局域网下的存储节点、主从角色、服务启停与批量更新"
      : activeDev
      ? `${activeDev.os || ""} · ${activeDev.connection_label || activeDev.connection}${activeDev.dns_name ? ` · ${activeDev.dns_name}` : ""}`
      : "所有非手机 Tailscale 存储节点与磁盘状态";
    $("mainPageTitle").textContent = pageTitle;
    $("mainPageSub").textContent = pageSub;
    $("mobileCurrentTitle").textContent = pageTitle;

    if (isTopo) {
      window.TailscaleTopology?.render?.(data.topology, data.access_urls);
    }

    const globalSummary = data.summary || computeSummaryFor(allDevices);
    const s = state.selectedDeviceId === "__all__" ? globalSummary : computeSummaryFor(visibleDevices);
    $("statDevices").textContent = `${globalSummary.online_devices ?? 0} / ${globalSummary.total_devices ?? 0}`;
    $("statDevicesSub").textContent =
      globalSummary.offline_devices > 0
        ? `${globalSummary.offline_devices} 台离线 · 手机不计入存储节点`
        : "全部存储节点在线 · 手机仅作访问端";

    $("statTotal").textContent = fmtBytes(s.total_bytes);
    $("statTotalSub").textContent = `已统计 ${s.counted_disks ?? 0} 个有效存储池（APFS 共享池仅计一次）`;
    $("statUsed").textContent = fmtBytes(s.used_bytes);
    $("statUsedSub").textContent = `总使用率 ${s.used_percent ?? 0}%`;
    $("statFree").textContent = fmtBytes(s.free_bytes);
    $("statExcludedSub").textContent =
      s.excluded_disks > 0
        ? `另有 ${s.excluded_disks} 项未知/离线/失败容量未计入合计`
        : "所有可见磁盘均已正常计入";

    const urls = data.access_urls || {};
    if (urls.tailscale) {
      $("accessHint").textContent = urls.tailscale.replace(/^https?:\/\//, "");
      $("accessHint").title = urls.tailscale;
    }

    const alertEl = $("globalAlert");
    if (data.tailscale_error) {
      alertEl.textContent = `提示：${data.tailscale_error}`;
      alertEl.classList.remove("hidden");
    } else {
      alertEl.classList.add("hidden");
    }

    const listEl = $("devicesList");
    const devices = visibleDevices;
    if (!devices.length) {
      listEl.innerHTML = `<div class="empty">暂无可用存储设备</div>`;
    } else {
      listEl.innerHTML = devices
        .map((dev) => {
          const onlineBadge = dev.online
            ? `<span class="badge badge-ok">在线</span>`
            : `<span class="badge badge-off">离线</span>`;
          const connBadge = `<span class="badge badge-info">${escapeHtml(dev.connection_label || dev.connection)}</span>`;

          const disksHtml = (dev.disks || [])
            .map((disk) => {
              const ok = disk.status === "ok" && disk.total_bytes > 0;
              const pct = ok ? Math.min(100, Math.round((disk.used_bytes / disk.total_bytes) * 1000) / 10) : 0;
              const statusBadge =
                disk.status === "ok"
                  ? disk.shared_pool
                    ? `<span class="badge badge-info">APFS 共享池</span>`
                    : `<span class="badge badge-ok">正常</span>`
                  : disk.status === "offline"
                  ? `<span class="badge badge-off">离线 · 未计入</span>`
                  : disk.status === "error"
                  ? `<span class="badge badge-err">读取失败 · 未计入</span>`
                  : `<span class="badge badge-warn">未知容量 · 未计入</span>`;

              const browseBtn =
                ok && disk.root_id
                  ? `<button class="btn btn-secondary btn-sm" type="button" data-browse-root="${escapeHtml(disk.root_id)}">浏览文件</button>`
                  : "";

              const bodyHtml = ok
                ? `
                  <div class="bar"><div class="bar-fill ${pct >= 85 ? "high" : ""}" style="width:${pct}%"></div></div>
                  <div class="disk-nums">
                    <span>已用 ${fmtBytes(disk.used_bytes)} (${pct}%)</span>
                    <span>可用 ${fmtBytes(disk.free_bytes)} / 总 ${fmtBytes(disk.total_bytes)}</span>
                  </div>`
                : `<div class="disk-err-msg">${escapeHtml(disk.error || "容量未知，未计入合计")}</div>`;

              return `
                <div class="disk-item ${disk.status === "error" ? "disk-error" : ""} ${disk.status === "offline" ? "disk-offline" : ""}">
                  <div class="disk-top">
                    <div>
                      <div class="disk-name">${escapeHtml(disk.name)}</div>
                      <div class="disk-sub">${escapeHtml(disk.mount)} · ${escapeHtml(disk.filesystem)}</div>
                    </div>
                    <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end;">
                      ${statusBadge}
                      ${browseBtn}
                    </div>
                  </div>
                  ${bodyHtml}
                </div>`;
            })
            .join("");

          return `
            <div class="device-card">
              <div class="device-head">
                <div class="device-title">
                  <span>${escapeHtml(dev.name)}</span>
                  ${onlineBadge}
                  ${connBadge}
                </div>
                <div class="device-meta">
                  ${escapeHtml(dev.os || "")}${dev.dns_name ? ` · ${escapeHtml(dev.dns_name)}` : dev.tailscale_ip ? ` · ${escapeHtml(dev.tailscale_ip)}` : ""}
                </div>
              </div>
              <div class="disks-grid">${disksHtml}</div>
            </div>`;
        })
        .join("");

      listEl.querySelectorAll("[data-browse-root]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rid = btn.getAttribute("data-browse-root");
          selectRootAndLoad(rid, "");
          $("fileBrowserPanel").scrollIntoView({ behavior: "smooth", block: "start" });
        });
      });
    }

    const roots = data.roots || [];
    state.roots = roots;
    const select = $("rootSelect");
    const prevVal = state.currentRoot || select.value;
    select.innerHTML = roots
      .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.path)})</option>`)
      .join("");
    if (prevVal && roots.some((r) => r.id === prevVal)) {
      select.value = prevVal;
    } else if (roots.length > 0 && !state.currentRoot) {
      select.value = roots[0].id;
      selectRootAndLoad(roots[0].id, "");
    }
  }

  async function fetchOverview(isManual = false) {
    if (state.isLoadingOverview) return;
    state.isLoadingOverview = true;
    const btn = $("manualRefreshBtn");
    if (isManual) btn.disabled = true;
    try {
      const res = await fetch("/api/overview", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.refreshIntervalSec = data.refresh_interval_sec || 20;
      state.countdown = state.refreshIntervalSec;
      renderOverview(data);
      updateRefreshMeta(data.updated_at);
      if (isManual) showToast("状态与存储已刷新");
    } catch (err) {
      $("globalAlert").textContent = `刷新失败：${err.message}`;
      $("globalAlert").classList.remove("hidden");
    } finally {
      state.isLoadingOverview = false;
      btn.disabled = false;
    }
  }

  let lastUpdatedText = "";
  function updateRefreshMeta(iso) {
    if (iso) {
      const d = new Date(iso);
      lastUpdatedText = d.toLocaleTimeString("zh-CN", { hour12: false });
    }
    const metaEl = $("refreshMeta");
    metaEl.textContent = `${lastUpdatedText || "-"} · ${state.countdown}s 后刷新`;
    metaEl.title = `上次更新 ${lastUpdatedText || "-"}，${state.countdown} 秒后自动刷新`;
  }

  function startAutoRefresh() {
    setInterval(() => {
      state.countdown -= 1;
      if (state.countdown <= 0) {
        state.countdown = state.refreshIntervalSec;
        fetchOverview(false);
      } else {
        updateRefreshMeta(null);
      }
    }, 1000);
  }

  function selectRootAndLoad(rootId, relPath) {
    state.currentRoot = rootId;
    state.currentPath = relPath || "";
    state.renamingPath = null;
    state.searchActive = false;
    state.searchQuery = "";
    $("searchInput").value = "";
    $("searchBanner").classList.add("hidden");
    $("rootSelect").value = rootId;
    if (state.overviewData) renderSidebar(state.overviewData.devices || [], state.overviewData.topology);
    loadFiles();
  }

  async function loadFiles() {
    if (!state.currentRoot) return;
    const listEl = $("fileList");
    listEl.innerHTML = `<div class="empty">正在读取目录…</div>`;
    try {
      const url = `/api/files?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(state.currentPath)}&show_hidden=${state.showHidden ? "1" : "0"}`;
      const res = await fetch(url, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      state.currentPath = data.path || "";
      state.items = data.items || [];
      renderBreadcrumbs(data.root);
      renderFiles();
      hydrateDirSizes();
    } catch (err) {
      const msg = String((err && err.message) || err || "未知错误");
      const isRefused = /connection refused|errno 61|errno 111/i.test(msg);
      const isRemoteConn = isRefused || /远程节点连接失败|timed out|unreachable|no route/i.test(msg);
      const title = isRefused
        ? "远程节点服务未启动"
        : isRemoteConn
        ? "无法连接到远程节点"
        : "目录读取失败";
      const desc = isRefused
        ? "目标设备上的 Tailscale Disk 后台服务当前已停止，启动服务后即可恢复文件浏览与终端访问。"
        : isRemoteConn
        ? "目标设备可能已离线、休眠或 Tailscale 连接暂时中断，请检查设备状态后重试。"
        : "无法读取当前目录内容，请确认磁盘已挂载且具备读取权限。";
      const iconSvg = isRefused
        ? `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/></svg>`
        : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>`;
      listEl.innerHTML = `
        <div class="remote-offline-card">
          <div class="remote-offline-icon ${isRemoteConn ? "" : "is-err"}">${iconSvg}</div>
          <h4 class="remote-offline-title">${escapeHtml(title)}</h4>
          <p class="remote-offline-desc">${escapeHtml(desc)}</p>
          <div class="remote-offline-actions">
            ${isRemoteConn ? `<button class="btn btn-primary btn-sm" type="button" id="fileErrManageBtn">前往设备管理</button>` : ""}
            <button class="btn btn-secondary btn-sm" type="button" id="fileErrRetryBtn">重试连接</button>
          </div>
          <div class="remote-offline-detail">${escapeHtml(msg)}</div>
        </div>`;
      $("fileErrManageBtn")?.addEventListener("click", openOnboardModal);
      $("fileErrRetryBtn")?.addEventListener("click", loadFiles);
    }
  }

  async function runRecursiveSearch() {
    const q = ($("searchInput").value || "").trim();
    if (!q && state.filterType === "all") {
      clearSearch();
      return;
    }
    if (!state.currentRoot) return;
    const scope = $("searchScope").value || "root";
    state.searchActive = true;
    state.searchQuery = q;
    state.renamingPath = null;
    $("fileList").innerHTML = `<div class="empty">正在递归搜索…</div>`;
    try {
      const url = `/api/search?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(state.currentPath)}&q=${encodeURIComponent(q)}&type=${encodeURIComponent(state.filterType)}&scope=${encodeURIComponent(scope)}&show_hidden=${state.showHidden ? "1" : "0"}`;
      const res = await fetch(url, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      state.items = data.items || [];
      state.searchTruncated = Boolean(data.truncated);
      const scopeLabel = scope === "root" ? "整个磁盘" : `当前目录 /${state.currentPath}`;
      $("searchBannerText").textContent = `在「${scopeLabel}」中搜索「${q || "全部"}」找到 ${state.items.length} 项${state.searchTruncated ? "（已截断前 200 项）" : ""}`;
      $("searchBanner").classList.remove("hidden");
      renderFiles();
      hydrateDirSizes();
    } catch (err) {
      $("fileList").innerHTML = `<div class="empty">搜索失败：${escapeHtml(err.message)}</div>`;
    }
  }

  function clearSearch() {
    state.searchActive = false;
    state.searchQuery = "";
    $("searchInput").value = "";
    $("searchBanner").classList.add("hidden");
    loadFiles();
  }

  const UI_ICONS = {
    playBtn: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="6 4 20 12 6 20 6 4"/></svg>`,
    editText: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M9 13h6M9 17h4"/></svg>`,
    download: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 4v12m0 0-4-4m4 4 4-4"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/></svg>`,
    info: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4m0-4h.01"/></svg>`,
    move: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="m10 13 4 0m0 0-2-2m2 2-2 2"/></svg>`,
    rename: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
    del: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m2 0v13a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V6"/></svg>`,
    locate: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/></svg>`,
    code: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m16 18 6-6-6-6M8 6l-6 6 6 6"/></svg>`,
    play: `<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.14v14l11-7-11-7Z"/></svg>`,
    home: `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m3 10.5 9-7.5 9 7.5"/><path d="M5 9.5V20h14V9.5"/></svg>`,
  };

  function getExt(name) {
    const idx = name.lastIndexOf(".");
    if (idx <= 0 || idx === name.length - 1) return "";
    return name.slice(idx + 1).toLowerCase();
  }

  function getFileSvg(item) {
    if (item.is_dir) {
      return `<svg viewBox="0 0 48 48" fill="none">
        <path d="M6 12a4 4 0 0 1 4-4h10.2a4 4 0 0 1 2.9 1.25L25.8 12H38a4 4 0 0 1 4 4v20a4 4 0 0 1-4 4H10a4 4 0 0 1-4-4V12Z" fill="#2563EB"/>
        <path d="M6 17a3 3 0 0 1 3-3h30a3 3 0 0 1 3 3v19a4 4 0 0 1-4 4H10a4 4 0 0 1-4-4V17Z" fill="#60A5FA"/>
        <path d="M6 17a3 3 0 0 1 3-3h30a3 3 0 0 1 3 3v2H6v-2Z" fill="#93C5FD" fill-opacity="0.55"/>
      </svg>`;
    }
    const ext = getExt(item.name);
    let accent = "#64748B";
    let label = ext.slice(0, 4).toUpperCase() || "FILE";
    if (item.category === "image") { accent = "#0EA5E9"; }
    else if (item.category === "video") { accent = "#8B5CF6"; }
    else if (item.category === "audio") { accent = "#EC4899"; }
    else if (ext === "pdf") { accent = "#EF4444"; }
    else if (["zip", "rar", "7z", "tar", "gz", "dmg"].includes(ext)) { accent = "#F59E0B"; }
    else if (["py", "js", "ts", "jsx", "tsx", "go", "rs", "swift", "html", "css", "json", "sh"].includes(ext)) { accent = "#10B981"; }
    else if (item.category === "doc") { accent = "#3B82F6"; }

    return `<svg viewBox="0 0 48 48" fill="none">
      <path d="M11 6h17l10 10v24a3 3 0 0 1-3 3H11a3 3 0 0 1-3-3V9a3 3 0 0 1 3-3Z" fill="#1E293B" stroke="#334155" stroke-width="1.5"/>
      <path d="M28 6v7a3 3 0 0 0 3 3h7L28 6Z" fill="#334155"/>
      <rect x="11" y="25" width="26" height="12" rx="3" fill="${accent}"/>
      <text x="24" y="34" text-anchor="middle" fill="#FFFFFF" font-size="8.5" font-weight="700" font-family="-apple-system,sans-serif">${escapeHtml(label)}</text>
    </svg>`;
  }

  function renderBreadcrumbs(root) {
    const bc = $("breadcrumbs");
    const parts = state.currentPath ? state.currentPath.split("/").filter(Boolean) : [];
    const html = [`<button class="crumb" type="button" data-path="">${UI_ICONS.home}<span>${escapeHtml(root?.name || state.currentRoot)}</span></button>`];
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      html.push(`<span class="crumb-sep">›</span><button class="crumb" type="button" data-path="${escapeHtml(acc)}">${escapeHtml(part)}</button>`);
    }
    bc.innerHTML = html.join("");
    bc.querySelectorAll(".crumb").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.searchActive = false;
        $("searchBanner").classList.add("hidden");
        state.currentPath = btn.getAttribute("data-path") || "";
        state.renamingPath = null;
        loadFiles();
      });
    });
  }

  function isEditableText(item) {
    if (!item || item.is_dir) return false;
    const ext = getExt(item.name);
    if (ext === "pdf") return false;
    if (item.mime && item.mime.startsWith("text/")) return true;
    return (
      /^(md|markdown|txt|log|csv|tsv|json|jsonc|yaml|yml|toml|ini|conf|cfg|env|xml|svg|html|htm|css|scss|less|js|mjs|cjs|jsx|ts|tsx|py|rb|go|rs|java|kt|swift|c|cc|cpp|h|hpp|sh|zsh|bash|fish|sql)$/i.test(ext) ||
      /^(Makefile|Dockerfile|README|LICENSE|\.gitignore|\.env)$/i.test(item.name)
    );
  }

  function isViewableDocOrMedia(item) {
    if (!item || item.is_dir) return false;
    const ext = getExt(item.name);
    if (["pdf", "docx", "doc", "rtf", "odt", "xlsx", "xls", "pptx", "ppt"].includes(ext)) return true;
    if (item.mime && (item.mime.startsWith("image/") || item.mime.startsWith("audio/"))) return true;
    return false;
  }

  function getIcon(item) {
    if (item.is_dir) return "📁";
    if (item.category === "image") return "🖼️";
    if (item.category === "video") return "🎬";
    if (item.category === "audio") return "🎵";
    if (item.category === "doc") return "📄";
    return "📦";
  }

  function thumbUrl(item) {
    return `/api/thumb?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(item.path)}`;
  }

  function getProcessedItems() {
    let list = [...state.items];
    if (!state.searchActive && state.filterType !== "all") {
      list = list.filter((i) => i.category === state.filterType);
    }
    const field = state.sortField;
    const mul = state.sortDir === "asc" ? 1 : -1;
    list.sort((a, b) => {
      if (a.is_dir !== b.is_dir && field !== "size" && field !== "mtime") {
        return a.is_dir ? -1 : 1;
      }
      let cmp = 0;
      if (field === "name") cmp = a.name.localeCompare(b.name, "zh-CN");
      else if (field === "mtime") cmp = (a.mtime || "").localeCompare(b.mtime || "");
      else if (field === "size") cmp = (a.size || 0) - (b.size || 0);
      else if (field === "type") cmp = (a.category || "").localeCompare(b.category || "") || a.name.localeCompare(b.name, "zh-CN");
      return cmp * mul;
    });
    return list;
  }

  function renderFiles() {
    const listEl = $("fileList");
    const visible = getProcessedItems();

    $("viewListBtn").classList.toggle("active", state.viewMode === "list");
    $("viewGridBtn").classList.toggle("active", state.viewMode === "grid");

    const dirCount = visible.filter((i) => i.is_dir).length;
    const fileCount = visible.length - dirCount;
    $("dirSummary").textContent = `共 ${visible.length} 项 · ${dirCount} 文件夹 / ${fileCount} 文件`;

    if (!visible.length) {
      listEl.className = "file-list";
      listEl.innerHTML = `<div class="empty">${state.searchActive ? "没有匹配的搜索结果" : "当前目录为空或无该类型文件"}</div>`;
      return;
    }

    if (state.viewMode === "grid") {
      listEl.className = "file-list file-grid";
      listEl.innerHTML = visible
        .map((item) => {
          const svgIcon = getFileSvg(item);
          const dlUrl = `/api/download?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(item.path)}`;
          const videoChip = item.category === "video" ? `<span class="video-play-chip">${UI_ICONS.play}</span>` : "";
          const mediaHtml = item.has_thumb
            ? `<img src="${thumbUrl(item)}" loading="lazy" alt="${escapeHtml(item.name)}" onerror="this.style.display='none';this.nextElementSibling.style.display='inline-flex';"><span class="grid-svg-icon" style="display:none">${svgIcon}</span>${videoChip}`
            : `<span class="grid-svg-icon">${svgIcon}</span>`;
          const parentDir = item.path.includes("/") ? item.path.slice(0, item.path.lastIndexOf("/")) : "";
          const hiddenCls = item.name.startsWith(".") ? "is-hidden-entry" : "";

          return `
            <div class="grid-card ${hiddenCls}">
              <div class="grid-thumb-box" data-open="${escapeHtml(item.path)}" data-isdir="${item.is_dir ? "1" : "0"}">
                ${mediaHtml}
              </div>
              <div class="grid-card-body">
                <div class="grid-card-name" data-open="${escapeHtml(item.path)}" data-isdir="${item.is_dir ? "1" : "0"}" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
                <div class="file-meta" data-dirsize-grid="${escapeHtml(item.path)}">${item.is_dir ? (item.size !== null && item.size !== undefined ? fmtBytes(item.size) : "计算中…") : fmtBytes(item.size)}${state.searchActive && parentDir ? ` · /${escapeHtml(parentDir)}` : ""}</div>
                <div class="grid-card-actions">
                  ${item.category === "video" ? `<button class="icon-btn primary" type="button" data-play-video="${escapeHtml(item.path)}" title="播放视频">${UI_ICONS.playBtn}</button>` : ""}
                  ${isEditableText(item) ? `<button class="icon-btn primary" type="button" data-edit-text="${escapeHtml(item.path)}" title="文本编辑器打开">${UI_ICONS.editText}</button>` : ""}
                  ${item.is_dir ? `<button class="icon-btn primary" type="button" data-ide-open="${escapeHtml(item.path)}" title="代码工作区打开">${UI_ICONS.code}</button>` : ""}
                  ${!item.is_dir ? `<a class="icon-btn primary" href="${dlUrl}" download="${escapeHtml(item.name)}" title="下载">${UI_ICONS.download}</a>` : ""}
                  <button class="icon-btn" type="button" data-info="${escapeHtml(item.path)}" title="显示简介">${UI_ICONS.info}</button>
                  <button class="icon-btn" type="button" data-move-start="${escapeHtml(item.path)}" title="移动到">${UI_ICONS.move}</button>
                  <button class="icon-btn" type="button" data-rename-start="${escapeHtml(item.path)}" title="重命名">${UI_ICONS.rename}</button>
                  <button class="icon-btn danger" type="button" data-delete="${escapeHtml(item.path)}" data-name="${escapeHtml(item.name)}" title="删除">${UI_ICONS.del}</button>
                </div>
              </div>
            </div>`;
        })
        .join("");
    } else {
      listEl.className = "file-list";
      const thArrow = (f) => (state.sortField === f ? (state.sortDir === "asc" ? "↑" : "↓") : "");
      const headerHtml = `
        <div class="file-table-head">
          <button class="th-sort ${state.sortField === "name" ? "active" : ""}" type="button" data-sort-col="name">名称 ${thArrow("name")}</button>
          <button class="th-sort ${state.sortField === "size" ? "active" : ""}" type="button" data-sort-col="size">大小 ${thArrow("size")}</button>
          <button class="th-sort ${state.sortField === "mtime" ? "active" : ""}" type="button" data-sort-col="mtime">修改时间 ${thArrow("mtime")}</button>
          <span style="text-align:right">操作</span>
        </div>`;

      const rowsHtml = visible
        .map((item) => {
          const svgIcon = getFileSvg(item);
          const dlUrl = `/api/download?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(item.path)}`;
          const isRenaming = state.renamingPath === item.path;

          if (isRenaming) {
            return `
              <div class="file-row" style="grid-template-columns:1fr">
                <div class="rename-inline">
                  <span class="file-badge-svg">${svgIcon}</span>
                  <input class="input" type="text" data-rename-input value="${escapeHtml(item.name)}">
                  <button class="btn btn-primary btn-sm" type="button" data-rename-save="${escapeHtml(item.path)}">保存</button>
                  <button class="btn btn-ghost btn-sm" type="button" data-rename-cancel>取消</button>
                </div>
              </div>`;
          }

          const videoChip = item.category === "video" ? `<span class="video-play-chip">${UI_ICONS.play}</span>` : "";
          const thumbHtml = item.has_thumb
            ? `<div class="thumb-wrap-sm"><img src="${thumbUrl(item)}" loading="lazy" alt="" onerror="this.parentElement.innerHTML=\`${svgIcon.replaceAll('"', '&quot;')}\`">${videoChip}</div>`
            : `<span class="file-badge-svg">${svgIcon}</span>`;

          const parentDir = item.path.includes("/") ? item.path.slice(0, item.path.lastIndexOf("/")) : "";
          const videoBtn =
            !item.is_dir && item.category === "video"
              ? `<button class="icon-btn primary" type="button" data-play-video="${escapeHtml(item.path)}" title="播放视频">${UI_ICONS.playBtn}</button>`
              : "";
          const textEditBtn =
            !item.is_dir && isEditableText(item)
              ? `<button class="icon-btn primary" type="button" data-edit-text="${escapeHtml(item.path)}" title="文本编辑器打开">${UI_ICONS.editText}</button>`
              : "";
          const downloadBtn = !item.is_dir
            ? `<a class="icon-btn primary" href="${dlUrl}" download="${escapeHtml(item.name)}" title="下载">${UI_ICONS.download}</a>`
            : "";
          const locateBtn = state.searchActive
            ? `<button class="icon-btn" type="button" data-locate="${escapeHtml(parentDir)}" title="定位到所在目录">${UI_ICONS.locate}</button>`
            : "";
          const hiddenCls = item.name.startsWith(".") ? "is-hidden-entry" : "";

          return `
            <div class="file-row ${hiddenCls}">
              <div class="file-main">
                ${thumbHtml}
                <div class="file-info">
                  <div class="file-name" data-open="${escapeHtml(item.path)}" data-isdir="${item.is_dir ? "1" : "0"}">${escapeHtml(item.name)}</div>
                  <div class="file-meta file-sub-mobile" data-dirsize-mobile="${escapeHtml(item.path)}">${item.is_dir ? (item.size !== null && item.size !== undefined ? fmtBytes(item.size) : "计算中…") : fmtBytes(item.size)} · ${fmtTime(item.mtime)}</div>
                  ${state.searchActive ? `<div class="file-meta">/${escapeHtml(parentDir)}</div>` : ""}
                </div>
              </div>
              <div class="file-col-size" data-dirsize-col="${escapeHtml(item.path)}">${item.is_dir ? (item.size !== null && item.size !== undefined ? fmtBytes(item.size) : "计算中…") : fmtBytes(item.size)}</div>
              <div class="file-col-mtime">${fmtTime(item.mtime)}</div>
              <div class="file-col-actions">
                ${locateBtn}
                ${videoBtn}
                ${textEditBtn}
                ${item.is_dir ? `<button class="icon-btn primary" type="button" data-ide-open="${escapeHtml(item.path)}" title="代码工作区打开">${UI_ICONS.code}</button>` : ""}
                ${downloadBtn}
                <button class="icon-btn" type="button" data-info="${escapeHtml(item.path)}" title="显示简介">${UI_ICONS.info}</button>
                <button class="icon-btn" type="button" data-move-start="${escapeHtml(item.path)}" title="移动到">${UI_ICONS.move}</button>
                <button class="icon-btn" type="button" data-rename-start="${escapeHtml(item.path)}" title="重命名">${UI_ICONS.rename}</button>
                <button class="icon-btn danger" type="button" data-delete="${escapeHtml(item.path)}" data-name="${escapeHtml(item.name)}" title="删除">${UI_ICONS.del}</button>
              </div>
            </div>`;
        })
        .join("");

      listEl.innerHTML = headerHtml + rowsHtml;
    }

    bindFileEvents(listEl);
  }

  function bindFileEvents(listEl) {
    listEl.querySelectorAll("[data-sort-col]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const col = btn.getAttribute("data-sort-col");
        if (state.sortField === col) {
          state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.sortField = col;
          state.sortDir = col === "name" ? "asc" : "desc";
        }
        saveAndSyncSort();
        renderFiles();
      });
    });

    listEl.querySelectorAll("[data-open]").forEach((el) => {
      el.addEventListener("click", () => {
        const p = el.getAttribute("data-open");
        const isDir = el.getAttribute("data-isdir") === "1";
        if (isDir) {
          state.searchActive = false;
          $("searchBanner").classList.add("hidden");
          state.currentPath = p;
          state.renamingPath = null;
          loadFiles();
        } else {
          const item = state.items.find((i) => i.path === p);
          if (item && item.category === "video") {
            openVideoItem(item);
          } else if (item && isEditableText(item)) {
            openTextItem(item);
          } else if (item && isViewableDocOrMedia(item)) {
            openDocItem(item);
          } else {
            const dlUrl = `/api/download?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(p)}`;
            startDownloadWithProgress(dlUrl, (item && item.name) || p.split("/").pop() || "download", item ? item.size : 0);
          }
        }
      });
    });

    listEl.querySelectorAll("[data-locate]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.searchActive = false;
        $("searchBanner").classList.add("hidden");
        state.currentPath = btn.getAttribute("data-locate") || "";
        loadFiles();
      });
    });

    listEl.querySelectorAll("[data-ide-open]").forEach((btn) => {
      btn.addEventListener("click", () => {
        openEmbeddedIde(btn.getAttribute("data-ide-open") || "");
      });
    });

    listEl.querySelectorAll("[data-play-video]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = state.items.find((i) => i.path === btn.getAttribute("data-play-video"));
        if (item) openVideoItem(item);
      });
    });

    listEl.querySelectorAll("[data-edit-text]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = state.items.find((i) => i.path === btn.getAttribute("data-edit-text"));
        if (item) openTextItem(item);
      });
    });

    listEl.querySelectorAll("[data-info]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = state.items.find((i) => i.path === btn.getAttribute("data-info"));
        if (item) openInfoModal(item);
      });
    });

    listEl.querySelectorAll("[data-move-start]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.movingPath = btn.getAttribute("data-move-start");
        $("moveLabel").textContent = `移动「${state.movingPath}」到：`;
        $("moveDestInput").value = state.currentPath;
        $("moveForm").classList.remove("hidden");
        $("moveDestInput").focus();
      });
    });

    listEl.querySelectorAll("[data-rename-start]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.renamingPath = btn.getAttribute("data-rename-start");
        renderFiles();
        const input = listEl.querySelector("[data-rename-input]");
        if (input) {
          input.focus();
          input.select();
        }
      });
    });

    listEl.querySelectorAll("[data-rename-cancel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.renamingPath = null;
        renderFiles();
      });
    });

    listEl.querySelectorAll("[data-rename-save]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const oldPath = btn.getAttribute("data-rename-save");
        const input = listEl.querySelector("[data-rename-input]");
        const newName = (input?.value || "").trim();
        if (!newName) return;
        await doRename(oldPath, newName);
      });
    });

    const renameInput = listEl.querySelector("[data-rename-input]");
    if (renameInput) {
      renameInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") listEl.querySelector("[data-rename-save]")?.click();
        else if (e.key === "Escape") {
          state.renamingPath = null;
          renderFiles();
        }
      });
    }

    listEl.querySelectorAll("[data-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const p = btn.getAttribute("data-delete");
        const name = btn.getAttribute("data-name");
        if (!confirm(`确定要永久删除「${name}」吗？`)) return;
        await doDelete(p);
      });
    });
  }

  async function hydrateDirSizes() {
    const gen = ++state.dirSizeGen;
    const rootId = state.currentRoot;
    const dirs = state.items.filter((i) => i.is_dir && (i.size === null || i.size === undefined));
    if (!dirs.length) return;

    let idx = 0;
    const concurrency = 3;
    async function worker() {
      while (idx < dirs.length) {
        if (gen !== state.dirSizeGen || rootId !== state.currentRoot) return;
        const item = dirs[idx++];
        try {
          const url = `/api/dirsize?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}`;
          const res = await fetch(url, { cache: "no-store" });
          if (!res.ok) continue;
          const data = await res.json();
          if (gen !== state.dirSizeGen) return;
          item.size = data.size;
          const label = data.size !== null && data.size !== undefined ? fmtBytes(data.size) : "-";
          const escPath = CSS.escape(item.path);
          const colEl = document.querySelector(`[data-dirsize-col="${escPath}"]`);
          if (colEl) colEl.textContent = label;
          const mobEl = document.querySelector(`[data-dirsize-mobile="${escPath}"]`);
          if (mobEl) mobEl.textContent = `${label} · ${fmtTime(item.mtime)}`;
          const gridEl = document.querySelector(`[data-dirsize-grid="${escPath}"]`);
          if (gridEl) {
            const parentDir = item.path.includes("/") ? item.path.slice(0, item.path.lastIndexOf("/")) : "";
            gridEl.textContent = `${label}${state.searchActive && parentDir ? ` · /${parentDir}` : ""}`;
          }
        } catch {
          // Ignore transient single-dir failures.
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(concurrency, dirs.length) }, () => worker()));
  }

  function openInfoModal(item) {
    const dlUrl = `/api/download?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(item.path)}`;
    $("previewTitle").textContent = `简介 · ${item.name}`;
    $("previewDownloadBtn").classList.toggle("hidden", item.is_dir);
    $("previewDownloadBtn").href = dlUrl;
    $("previewDownloadBtn").setAttribute("download", item.name);
    const sizeText =
      item.size !== null && item.size !== undefined
        ? `${fmtBytes(item.size)} (${item.size} 字节)`
        : "-";
    $("previewBody").innerHTML = `
      <table class="info-table">
        <tr><th>名称</th><td>${escapeHtml(item.name)}</td></tr>
        <tr><th>相对路径</th><td>/${escapeHtml(item.path)}</td></tr>
        <tr><th>类型</th><td>${item.is_dir ? "文件夹" : escapeHtml(item.mime)}</td></tr>
        <tr><th>大小</th><td>${sizeText}</td></tr>
        <tr><th>修改时间</th><td>${fmtTime(item.mtime)}</td></tr>
      </table>`;
    $("previewModal").classList.remove("hidden");
  }

  function openVideoItem(item) {
    if (!window.TailscaleMediaTools?.openVideo) return;
    const playlist = getProcessedItems().filter((i) => !i.is_dir && i.category === "video");
    window.TailscaleMediaTools.openVideo({
      rootId: state.currentRoot,
      item,
      playlist: playlist.length ? playlist : [item],
      helpers: { showToast },
    });
  }

  function openTextItem(item) {
    if (!window.TailscaleMediaTools?.openTextEditor) return;
    window.TailscaleMediaTools.openTextEditor({
      rootId: state.currentRoot,
      item,
      helpers: { showToast },
    });
  }

  function openDocItem(item) {
    if (!window.TailscaleMediaTools?.openDocViewer) return;
    window.TailscaleMediaTools.openDocViewer({
      rootId: state.currentRoot,
      item,
    });
  }

  async function openEmbeddedIde(relPath, isDirHint = true) {
    if (!state.currentRoot) return;
    const item = state.items.find((i) => i.path === relPath);
    const isDir = item ? item.is_dir : isDirHint;
    const projectPath = isDir
      ? relPath || ""
      : relPath.includes("/")
      ? relPath.slice(0, relPath.lastIndexOf("/"))
      : "";
    const initialFile = isDir ? "" : relPath;
    await window.TailscaleCodeWorkspace.open({
      rootId: state.currentRoot,
      projectPath,
      initialFile,
      showHidden: state.showHidden,
      helpers: { getFileSvg, showToast },
    });
  }

  function closePreview() {
    $("previewModal").classList.add("hidden");
    $("previewBody").innerHTML = "";
  }

  async function doRename(oldPath, newName) {
    try {
      const res = await fetch("/api/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: state.currentRoot, path: oldPath, new_name: newName }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      state.renamingPath = null;
      showToast("重命名成功");
      state.searchActive ? runRecursiveSearch() : loadFiles();
    } catch (err) {
      showToast(`重命名失败：${err.message}`);
    }
  }

  async function doMove() {
    if (!state.movingPath) return;
    const destDir = ($("moveDestInput").value || "").trim().replace(/^\/+/, "");
    try {
      const res = await fetch("/api/move", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: state.currentRoot, path: state.movingPath, dest_dir: destDir }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      state.movingPath = null;
      $("moveForm").classList.add("hidden");
      showToast("移动成功");
      state.searchActive ? runRecursiveSearch() : loadFiles();
    } catch (err) {
      showToast(`移动失败：${err.message}`);
    }
  }

  async function doDelete(relPath) {
    try {
      const res = await fetch("/api/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: state.currentRoot, path: relPath }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      showToast("已删除");
      state.searchActive ? runRecursiveSearch() : loadFiles();
      fetchOverview(false);
    } catch (err) {
      showToast(`删除失败：${err.message}`);
    }
  }

  async function doMkdir() {
    const name = ($("mkdirInput").value || "").trim();
    if (!name) return;
    try {
      const res = await fetch("/api/mkdir", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: state.currentRoot, path: state.currentPath, name }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      $("mkdirInput").value = "";
      $("mkdirForm").classList.add("hidden");
      showToast("文件夹已创建");
      loadFiles();
    } catch (err) {
      showToast(`创建失败：${err.message}`);
    }
  }

  // --- Floating Transfer Manager (Upload & Download Progress) ---
  const transferTasks = [];
  let transferSeq = 0;
  let transferCollapsed = false;
  let transferRenderRaf = 0;

  function fmtEta(sec) {
    if (!Number.isFinite(sec) || sec <= 0 || sec > 86400) return "";
    if (sec < 60) return `剩余 ${Math.ceil(sec)}s`;
    const m = Math.floor(sec / 60);
    const s = Math.ceil(sec % 60);
    return `剩余 ${m}m ${s}s`;
  }

  function scheduleTransferRender() {
    if (transferRenderRaf) return;
    transferRenderRaf = requestAnimationFrame(() => {
      transferRenderRaf = 0;
      renderTransferDock();
    });
  }

  function renderTransferDock() {
    const dock = $("transferDock");
    const listEl = $("transferDockList");
    const sumEl = $("transferDockSummary");
    const pulseEl = $("transferDockPulse");
    const toggleBtn = $("transferToggleBtn");
    if (!dock || !listEl) return;

    if (!transferTasks.length) {
      dock.classList.add("hidden");
      return;
    }
    dock.classList.remove("hidden");
    dock.classList.toggle("is-collapsed", transferCollapsed);
    if (toggleBtn) toggleBtn.textContent = transferCollapsed ? "▴" : "▾";

    const active = transferTasks.filter((t) => t.status === "running");
    const done = transferTasks.filter((t) => t.status === "done");
    const totalSpeed = active.reduce((acc, t) => acc + (t.speed || 0), 0);

    if (pulseEl) pulseEl.classList.toggle("is-active", active.length > 0);
    if (sumEl) {
      if (active.length > 0) {
        const spdTxt = totalSpeed > 0 ? ` · ${fmtBytes(totalSpeed)}/s` : "";
        sumEl.textContent = `传输中 (${active.length})${spdTxt}`;
      } else {
        sumEl.textContent = `传输列表 · 已完成 ${done.length}/${transferTasks.length}`;
      }
    }

    listEl.innerHTML = transferTasks
      .map((t) => {
        const isUp = t.type === "upload";
        const dirCls = isUp ? "is-up" : "is-down";
        const dirIco = isUp ? "↑" : "↓";
        const pct = t.total > 0 ? Math.min(100, Math.round((t.loaded / t.total) * 100)) : t.status === "done" ? 100 : 0;
        let pctTxt = `${pct}%`;
        let pctCls = "";
        let leftMeta = t.total > 0 ? `${fmtBytes(t.loaded)} / ${fmtBytes(t.total)}` : fmtBytes(t.loaded);
        let rightMeta = "";
        if (t.status === "running") {
          const spd = t.speed > 0 ? `${fmtBytes(t.speed)}/s` : "连接中…";
          const eta = t.speed > 0 && t.total > t.loaded ? fmtEta((t.total - t.loaded) / t.speed) : "";
          rightMeta = eta ? `${spd} · ${eta}` : spd;
        } else if (t.status === "done") {
          pctTxt = "已完成";
          pctCls = "is-done";
          leftMeta = t.note || (t.total > 0 ? fmtBytes(t.total) : fmtBytes(t.loaded));
          rightMeta = isUp ? "上传成功" : "已保存";
        } else if (t.status === "canceled") {
          pctTxt = "已取消";
          pctCls = "is-err";
          rightMeta = "任务已中断";
        } else {
          pctTxt = "失败";
          pctCls = "is-err";
          rightMeta = t.error || "传输错误";
        }
        const barCls = t.status === "error" || t.status === "canceled" ? "is-err" : dirCls;
        return `
          <div class="transfer-item">
            <div class="transfer-item-top">
              <span class="transfer-dir-badge ${dirCls}">${dirIco}</span>
              <span class="transfer-item-name" title="${escapeHtml(t.name)}">${escapeHtml(t.name)}</span>
              <span class="transfer-item-pct ${pctCls}">${escapeHtml(pctTxt)}</span>
              ${t.status === "running" ? `<button class="transfer-cancel-btn" type="button" data-cancel-transfer="${t.id}" title="取消任务">×</button>` : ""}
            </div>
            <div class="transfer-bar"><div class="transfer-bar-fill ${barCls}" style="width:${pct}%"></div></div>
            <div class="transfer-item-meta">
              <span>${escapeHtml(leftMeta)}</span>
              <span>${escapeHtml(rightMeta)}</span>
            </div>
          </div>`;
      })
      .join("");

    listEl.querySelectorAll("[data-cancel-transfer]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = Number(btn.getAttribute("data-cancel-transfer"));
        const task = transferTasks.find((x) => x.id === tid);
        if (task && task.status === "running" && typeof task.cancel === "function") {
          task.cancel();
        }
      });
    });
  }

  function createTransferTask({ type, name, total, cancel }) {
    transferSeq += 1;
    const now = performance.now();
    const task = {
      id: transferSeq,
      type,
      name,
      loaded: 0,
      total: Number(total) || 0,
      speed: 0,
      status: "running",
      error: "",
      note: "",
      _lastTs: now,
      _lastBytes: 0,
      cancel,
    };
    transferTasks.unshift(task);
    if (transferTasks.length > 30) transferTasks.pop();
    transferCollapsed = false;
    scheduleTransferRender();
    return task;
  }

  function updateTransferProgress(task, loaded, total) {
    const now = performance.now();
    task.loaded = loaded;
    if (total > 0) task.total = total;
    const dt = (now - task._lastTs) / 1000;
    if (dt >= 0.25) {
      const inst = Math.max(0, (loaded - task._lastBytes) / dt);
      task.speed = task.speed > 0 ? task.speed * 0.65 + inst * 0.35 : inst;
      task._lastTs = now;
      task._lastBytes = loaded;
    }
    scheduleTransferRender();
  }

  $("transferDockHead")?.addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    transferCollapsed = !transferCollapsed;
    renderTransferDock();
  });
  $("transferToggleBtn")?.addEventListener("click", () => {
    transferCollapsed = !transferCollapsed;
    renderTransferDock();
  });
  $("transferClearDoneBtn")?.addEventListener("click", () => {
    for (let i = transferTasks.length - 1; i >= 0; i -= 1) {
      if (transferTasks[i].status !== "running") transferTasks.splice(i, 1);
    }
    renderTransferDock();
  });
  $("transferCloseBtn")?.addEventListener("click", () => {
    const hasRunning = transferTasks.some((t) => t.status === "running");
    if (hasRunning) {
      transferCollapsed = true;
      renderTransferDock();
    } else {
      transferTasks.length = 0;
      renderTransferDock();
    }
  });

  async function startDownloadWithProgress(url, filename, knownSize = 0) {
    const MAX_MEM_DL = 512 * 1024 * 1024; // 512 MB guard for JS Blob downloads
    if (knownSize && knownSize > MAX_MEM_DL) {
      const task = createTransferTask({ type: "download", name: filename, total: knownSize, cancel: null });
      task.loaded = knownSize;
      task.status = "done";
      task.note = `${fmtBytes(knownSize)} · 已交由系统原生下载`;
      scheduleTransferRender();
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.dataset.nativeDownload = "1";
      document.body.appendChild(a);
      a.click();
      a.remove();
      return;
    }

    const controller = new AbortController();
    const task = createTransferTask({
      type: "download",
      name: filename,
      total: knownSize,
      cancel: () => {
        task.status = "canceled";
        controller.abort();
        scheduleTransferRender();
      },
    });

    try {
      const res = await fetch(url, { signal: controller.signal, cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const cl = Number(res.headers.get("Content-Length") || knownSize || 0);
      if (cl > 0) task.total = cl;

      if (!res.body || typeof res.body.getReader !== "function") {
        const blob = await res.blob();
        task.loaded = blob.size;
        task.total = blob.size;
        task.status = "done";
        scheduleTransferRender();
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = objUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 10000);
        return;
      }

      const reader = res.body.getReader();
      const chunks = [];
      let received = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        received += value.byteLength;
        updateTransferProgress(task, received, task.total);
      }
      if (task.status === "canceled") return;
      const blob = new Blob(chunks, { type: res.headers.get("Content-Type") || "application/octet-stream" });
      task.loaded = received;
      task.total = Math.max(task.total, received);
      task.status = "done";
      scheduleTransferRender();

      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(objUrl), 10000);
    } catch (err) {
      if (task.status === "canceled" || err.name === "AbortError") {
        task.status = "canceled";
      } else {
        task.status = "error";
        task.error = err.message || "下载失败";
        showToast(`下载 ${filename} 失败：${task.error}`);
      }
      scheduleTransferRender();
    }
  }

  // Intercept clicks on any `/api/download` link across list, grid, video player, and preview modals
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[href]");
    if (!link || link.dataset.nativeDownload === "1") return;
    const href = link.getAttribute("href") || "";
    if (!href.startsWith("/api/download?")) return;
    if (href.includes("inline=1")) return;
    e.preventDefault();
    const fname = link.getAttribute("download") || new URLSearchParams(href.split("?")[1] || "").get("path")?.split("/").pop() || "download";
    const matched = state.items.find((i) => i.name === fname);
    startDownloadWithProgress(href, fname, matched ? Number(matched.size || 0) : 0);
  });

  function uploadFile(file) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const url = `/api/upload?root=${encodeURIComponent(state.currentRoot)}&path=${encodeURIComponent(state.currentPath)}&name=${encodeURIComponent(file.name)}`;
      const task = createTransferTask({
        type: "upload",
        name: file.name,
        total: file.size,
        cancel: () => {
          task.status = "canceled";
          xhr.abort();
          scheduleTransferRender();
        },
      });
      xhr.open("POST", url);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          updateTransferProgress(task, e.loaded, e.total);
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          task.loaded = task.total || file.size;
          task.status = "done";
          scheduleTransferRender();
          resolve();
        } else {
          let errMsg = `HTTP ${xhr.status}`;
          try {
            errMsg = JSON.parse(xhr.responseText).error || errMsg;
          } catch {}
          task.status = "error";
          task.error = errMsg;
          scheduleTransferRender();
          reject(new Error(errMsg));
        }
      };
      xhr.onabort = () => {
        task.status = "canceled";
        scheduleTransferRender();
        reject(new Error("已取消"));
      };
      xhr.onerror = () => {
        task.status = "error";
        task.error = "网络错误";
        scheduleTransferRender();
        reject(new Error("网络错误"));
      };
      xhr.send(file);
    });
  }

  async function handleUploads(files) {
    if (!files || !files.length || !state.currentRoot) return;
    let okCount = 0;
    for (const file of files) {
      try {
        await uploadFile(file);
        okCount += 1;
      } catch (err) {
        if (err.message !== "已取消") {
          showToast(`上传 ${file.name} 失败：${err.message}`);
        }
      }
    }
    $("uploadInput").value = "";
    if (okCount > 0) {
      showToast(`成功上传 ${okCount} 个文件`);
      loadFiles();
      fetchOverview(false);
    }
  }

  // Bind UI events
  $("navAllDevices").addEventListener("click", () => {
    selectDevice("__all__");
    closeMobileSidebar();
  });
  $("navTopology")?.addEventListener("click", () => {
    selectDevice("__topology__");
    closeMobileSidebar();
  });
  $("navDeviceManage")?.addEventListener("click", () => {
    selectDevice("__devices_manage__");
    closeMobileSidebar();
  });

  // --- Multi-Tailnet Switcher & Account Onboarding Modal ---
  let onboardBusy = false;

  function renderTailnetSwitcher(tailnetInfo) {
    const sel = $("tailnetSelect");
    if (!sel) return;
    const profiles = (tailnetInfo && tailnetInfo.profiles) || [];
    if (!profiles.length) {
      sel.innerHTML = `<option value="">未检测到 Tailnet</option>`;
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = profiles
      .map((p) => `<option value="${escapeHtml(p.id)}" ${p.active ? "selected" : ""}>${escapeHtml(p.tailnet)}${p.active ? " (当前)" : ""}</option>`)
      .join("");
  }

  async function switchTailnetById(profileId) {
    if (!profileId || onboardBusy) return;
    onboardBusy = true;
    showToast("正在切换 Tailscale 局域网…");
    try {
      const res = await fetch("/api/tailnet/switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: profileId }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      showToast(data.message || "已切换局域网");
      const stayOnManage = state.selectedDeviceId === "__devices_manage__";
      state.selectedDeviceId = stayOnManage ? "__devices_manage__" : "__all__";
      state.currentRoot = "";
      state.currentPath = "";
      await fetchOverview(false);
      if (
        stayOnManage ||
        (!$("settingsModal")?.classList.contains("hidden") && activeSettingsTab === "tailnet")
      ) {
        await loadOnboardingStatus();
      }
    } catch (err) {
      showToast(`切换失败：${err.message}`);
      await fetchOverview(false);
    } finally {
      onboardBusy = false;
    }
  }

  $("tailnetSelect")?.addEventListener("change", (e) => {
    switchTailnetById(e.target.value);
  });
  $("tailnetManageBtn")?.addEventListener("click", () => openSettingsModal("tailnet"));

  let activeSettingsTab = "general";
  let onboardingStatusCache = null;

  function openOnboardModal() {
    closeSettingsModal();
    selectDevice("__devices_manage__");
    closeMobileSidebar();
  }

  function closeOnboardModal() {
    closeSettingsModal();
  }

  async function loadOnboardingStatus(silent = false) {
    const devBody = $("deviceManageBody");
    const lanBody = $("tailnetManageBody");
    const devVisible = state.selectedDeviceId === "__devices_manage__";
    const lanVisible = !$("settingsModal")?.classList.contains("hidden") && activeSettingsTab === "tailnet";
    if (!silent) {
      if (devVisible && devBody) {
        devBody.innerHTML = `<div class="empty">正在扫描当前 Tailscale 账号与在线节点…</div>`;
      }
      if (lanVisible && lanBody) {
        lanBody.innerHTML = `<div class="empty">正在读取 Tailscale 局域网信息…</div>`;
      }
    }
    try {
      const res = await fetch("/api/onboarding/status", { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      onboardingStatusCache = data;
      renderDeviceManage(data);
      renderTailnetManage(data);
    } catch (err) {
      if (!silent) {
        if (devVisible && devBody) devBody.innerHTML = `<div class="empty">扫描失败：${escapeHtml(err.message)}</div>`;
        if (lanVisible && lanBody) lanBody.innerHTML = `<div class="empty">读取失败：${escapeHtml(err.message)}</div>`;
      } else {
        showToast(`刷新状态失败：${err.message}`);
      }
    }
  }

  async function onboardPost(url, payload, loadingMsg, triggerBtn = null) {
    if (onboardBusy) {
      showToast("正在处理上一个操作，请稍候…");
      return;
    }
    onboardBusy = true;
    const origHtml = triggerBtn ? triggerBtn.innerHTML : null;
    if (triggerBtn) {
      triggerBtn.disabled = true;
      if (triggerBtn.classList.contains("onboard-icon-btn")) {
        triggerBtn.classList.add("is-loading");
        triggerBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>`;
      }
    }
    if (loadingMsg) showToast(loadingMsg);
    let ok = false;
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      ok = true;
      showToast(data.message || "操作成功");
      await loadOnboardingStatus(true);
    } catch (err) {
      showToast(`操作失败：${err.message}`);
      if (triggerBtn && origHtml !== null) {
        triggerBtn.classList.remove("is-loading");
        triggerBtn.disabled = false;
        triggerBtn.innerHTML = origHtml;
      }
    } finally {
      onboardBusy = false;
    }
    if (ok) {
      fetchOverview(false).catch(() => {});
      if (url === "/api/onboarding/service-control" && state.currentRoot) {
        loadFiles();
      }
    }
  }

  let onboardInstallMode = "agent"; // "agent" | "hub"
  let onboardCmdExpanded = false;
  let onboardShowAddForm = false;
  let onboardActionPanel = ""; // "" | "update" | "sync"
  let onboardScopePreset = "all"; // "all" | "hubs" | "agents" | "custom"
  let onboardSelectedIps = new Set();
  let onboardShowUpdateCfg = false;
  let updateStatusCache = null;
  let updateBannerDismissed = false;

  function renderUpdateBanner(info) {
    const banner = $("updateBanner");
    const badge = $("navSettingsBadge");
    if (badge) badge.classList.toggle("hidden", !(info && info.has_update));
    if (!banner) return;
    if (!info || !info.has_update || updateBannerDismissed) {
      banner.classList.add("hidden");
      return;
    }
    const label = $("updateBannerLabel");
    if (label) label.textContent = `发现新版本 v${info.latest_version}`;
    const btn = $("updateBannerApplyBtn");
    if (btn) btn.textContent = info.update_mode === "installer" ? "下载新版" : "立即更新";
    banner.classList.remove("hidden");
  }

  async function fetchUpdateStatus(force = false, silent = true) {
    try {
      const res = await fetch(`/api/update/status${force ? "?force=1" : ""}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      updateStatusCache = data;
      renderUpdateBanner(data);
      if (!silent) {
        if (data.error) showToast(data.error);
        else if (!data.configured) showToast("尚未配置 GitHub 仓库，请先点「仓库设置」填写 owner/repo");
        else if (data.has_update) {
          const actionHint = data.update_mode === "installer" ? "「下载新版」" : "「立即更新」";
          showToast(`发现新版本 v${data.latest_version}，可点击${actionHint}`);
        } else showToast(`当前已是最新版本 v${data.current_version}`);
      }
      return data;
    } catch (err) {
      if (!silent) showToast(`检查更新失败：${err.message}`);
      return null;
    }
  }

  async function triggerGithubUpdate(btn = null) {
    const info = updateStatusCache || {};
    const targetVer = info.latest_version ? `v${info.latest_version}` : "最新版本";
    if (info.update_mode === "installer") {
      const dlUrl = info.download_url || info.release_url;
      if (dlUrl) {
        window.open(dlUrl, "_blank", "noopener");
        showToast(`正在打开 ${targetVer} 安装包下载，覆盖安装即可（现有配置自动保留）`);
        return;
      }
    }
    const syncHint = info.sync_peers_after_update !== false ? "，并自动同步更新局域网全部在线节点" : "";
    if (!window.confirm(`确认更新本机至 ${targetVer}${syncHint}？\n更新完成后本机服务将自动平滑重启并刷新页面。`)) return;
    if (btn) btn.disabled = true;
    showToast(`正在从 GitHub 下载 ${targetVer} 并更新节点，请稍候…`);
    try {
      const res = await fetch("/api/update/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (data.update_mode === "installer" && data.download_url) {
        window.open(data.download_url, "_blank", "noopener");
        showToast(data.message || "正在下载新版安装包…");
        if (btn) btn.disabled = false;
        return;
      }
      showToast(data.message || "更新完成，正在重启…");
      if (data.restarting) {
        setTimeout(() => {
          const poll = setInterval(async () => {
            try {
              const ping = await fetch("/api/node/info", { cache: "no-store" });
              if (ping.ok) {
                clearInterval(poll);
                location.reload();
              }
            } catch (_) {}
          }, 1000);
        }, 1200);
      } else {
        await fetchUpdateStatus(true, true);
        if (!$("settingsModal")?.classList.contains("hidden")) {
          if (activeSettingsTab === "tailnet") await loadOnboardingStatus(true);
          else await loadSettingsModal();
        }
      }
    } catch (err) {
      showToast(`更新失败：${err.message}`);
      if (btn) btn.disabled = false;
    }
  }

  $("updateBannerApplyBtn")?.addEventListener("click", (e) => triggerGithubUpdate(e.currentTarget));
  $("updateBannerDismissBtn")?.addEventListener("click", () => {
    updateBannerDismissed = true;
    $("updateBanner")?.classList.add("hidden");
  });

  function renderTailnetManage(data) {
    const body = $("tailnetManageBody");
    if (!body) return;
    const acc = data.account || {};
    const peers = data.peers || [];
    const profiles = data.profiles || [];
    const activeLanName = acc.tailnet_name || acc.login_name || "当前局域网";

    if (!data.logged_in) {
      body.innerHTML = `
        <div class="onboard-account warn">
          <div>
            <div class="onboard-acc-title">
              <span class="badge badge-warn">未登录 Tailscale</span>
              <strong>${escapeHtml(data.error || "请先在本机登录你的 Tailscale 账号")}</strong>
            </div>
            <div class="onboard-acc-meta">在终端执行 <code>tailscale up</code> 完成登录后，点击右上角「重新扫描」。</div>
          </div>
        </div>`;
      return;
    }

    const profilesHtml = profiles.length
      ? profiles
          .map(
            (pf) => `
            <div class="tailnet-profile-row ${pf.active ? "is-active" : ""}">
              <div class="tailnet-profile-info">
                <span class="nav-dot ${pf.active ? "online" : "offline"}"></span>
                <div>
                  <div class="tailnet-profile-name">
                    <span>${escapeHtml(pf.tailnet)}</span>
                    ${pf.active ? `<span class="badge badge-ok">当前使用</span>` : ""}
                  </div>
                  ${pf.account && pf.account !== pf.tailnet ? `<div class="onboard-acc-meta">${escapeHtml(pf.account)}</div>` : ""}
                </div>
              </div>
              <div>
                ${
                  pf.active
                    ? `<button class="btn btn-secondary btn-sm" type="button" id="tailnetGoManageBtn">管理设备</button>`
                    : `<button class="btn btn-primary btn-sm" type="button" data-ob-switch="${escapeHtml(pf.id)}">切换至此局域网</button>`
                }
              </div>
            </div>`
          )
          .join("")
      : `<div class="tailnet-profile-row is-active">
          <div class="tailnet-profile-info">
            <span class="nav-dot online"></span>
            <div>
              <div class="tailnet-profile-name">
                <span>${escapeHtml(activeLanName)}</span>
                <span class="badge badge-ok">当前使用</span>
              </div>
              ${acc.magic_dns_suffix ? `<div class="onboard-acc-meta">Tailnet 域名：${escapeHtml(acc.magic_dns_suffix)}</div>` : ""}
            </div>
          </div>
          <div>
            <button class="btn btn-secondary btn-sm" type="button" id="tailnetGoManageBtn">管理设备</button>
          </div>
        </div>`;

    body.innerHTML = `
      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>当前 Tailscale 局域网</span>
            <span class="badge badge-ok">在线 · ${peers.length + 1} 台设备</span>
          </div>
        </div>
        <div class="settings-section-meta">
          账号：<strong>${escapeHtml(activeLanName)}</strong>${acc.magic_dns_suffix ? ` · Tailnet 域名：<code>${escapeHtml(acc.magic_dns_suffix)}</code>` : ""}
        </div>
      </div>

      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>已登录的局域网列表</span>
            <span class="badge badge-info">${Math.max(1, profiles.length)} 个</span>
          </div>
        </div>
        <div class="tailnet-profile-list">${profilesHtml}</div>
        <div class="onboard-lan-hint" style="margin-top:4px;">
          添加其他局域网：在终端运行 <code>tailscale login</code> 或在 Tailscale 客户端添加新账号后，点击右上角「重新扫描」。
        </div>
      </div>
    `;

    body.querySelectorAll("[data-ob-switch]").forEach((btn) => {
      btn.addEventListener("click", () => switchTailnetById(btn.getAttribute("data-ob-switch")));
    });
    $("tailnetGoManageBtn")?.addEventListener("click", () => {
      closeSettingsModal();
      selectDevice("__devices_manage__");
    });
  }

  function renderDeviceManage(data) {
    const body = $("deviceManageBody");
    if (!body) return;
    const acc = data.account || {};
    const hub = data.hub || {};
    const peers = data.peers || [];
    const remoteHubCount = peers.filter((p) => p.online && p.is_hub).length;
    const activeLanName = acc.tailnet_name || acc.login_name || "当前局域网";

    if (!data.logged_in) {
      body.innerHTML = `
        <div class="onboard-account warn">
          <div>
            <div class="onboard-acc-title">
              <span class="badge badge-warn">未登录 Tailscale</span>
              <strong>${escapeHtml(data.error || "请先在本机登录你的 Tailscale 账号")}</strong>
            </div>
            <div class="onboard-acc-meta">在终端执行 <code>tailscale up</code> 完成登录后，点击右侧「重新扫描」。</div>
          </div>
          <button class="btn btn-secondary btn-sm" id="devManageRescanBtn" type="button">重新扫描</button>
        </div>`;
      $("devManageRescanBtn")?.addEventListener("click", () => loadOnboardingStatus());
      return;
    }

    const powerIconSvg = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/></svg>`;
    const trashIconSvg = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`;
    const chevronSvg = `<svg class="dm-install-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>`;
    const osAvatarSvg = (osName) => {
      const s = (osName || "").toLowerCase();
      if (s.includes("mac") || s.includes("darwin")) {
        return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M2 20h20"/></svg>`;
      }
      if (s.includes("win")) {
        return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="8" height="8" rx="1"/><rect x="13" y="3" width="8" height="8" rx="1"/><rect x="3" y="13" width="8" height="8" rx="1"/><rect x="13" y="13" width="8" height="8" rx="1"/></svg>`;
      }
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="18" height="6" rx="1.5"/><circle cx="7" cy="7" r="1" fill="currentColor"/><circle cx="7" cy="17" r="1" fill="currentColor"/></svg>`;
    };

    const totalNodes = peers.length + 1;
    const runningNodes = 1 + peers.filter((p) => p.agent_reachable).length;
    const offlineNodes = Math.max(0, totalNodes - runningNodes);
    const hubCount = (hub.is_hub ? 1 : 0) + peers.filter((p) => p.is_hub).length;
    const agentCount = Math.max(0, runningNodes - hubCount);
    const onlineSubText = offlineNodes === 0 ? "全部节点服务运行正常" : `${offlineNodes} 台未启动或离线`;

    const localOs = hub.os ? `${escapeHtml(hub.os)} · ` : "";
    const localUrlHtml = hub.https_url
      ? ` · <a href="${escapeHtml(hub.https_url)}" target="_blank" rel="noopener" data-open-entry-url="${escapeHtml(hub.https_url)}" data-open-entry-name="${escapeHtml(hub.name || "本机")}" class="dm-entry-link">${escapeHtml(hub.https_url)}</a>`
      : "";
    const localMetaTitle = [hub.os, hub.tailscale_ip, hub.https_url].filter(Boolean).join(" · ");
    const localDeviceRow = `
      <div class="onboard-peer-row dm-peer-row is-self">
        <div class="dm-peer-main">
          <div class="dm-peer-avatar is-online">${osAvatarSvg(hub.os)}<span class="dm-avatar-dot"></span></div>
          <div class="onboard-peer-info">
            <div class="onboard-peer-name">
              <span>${escapeHtml(hub.name || "本机")}</span>
              <span class="badge badge-ok">服务运行中</span>
              ${hub.is_hub ? `<span class="badge badge-info">主节点 (Hub)</span>` : `<span class="badge badge-info">子节点 (Agent)</span>`}
              <span class="badge badge-ok">本机</span>
            </div>
            <div class="onboard-peer-meta" title="${escapeHtml(localMetaTitle)}">
              ${localOs}${escapeHtml(hub.tailscale_ip || "-")}${localUrlHtml}
            </div>
          </div>
        </div>
        <div class="onboard-peer-actions">
          ${hub.https_url ? `<a class="btn btn-secondary btn-sm" href="${escapeHtml(hub.https_url)}" target="_blank" rel="noopener" data-open-entry-url="${escapeHtml(hub.https_url)}" data-open-entry-name="${escapeHtml(hub.name || "本机")}">打开入口</a>` : ""}
          <button class="btn btn-secondary btn-sm" id="obToggleLocalHubBtn" type="button">
            ${hub.serve_enabled ? "降级子节点" : "设为主节点"}
          </button>
          <button class="onboard-icon-btn" type="button" disabled title="本机服务不可在此停止" aria-label="本机服务不可在此停止">${powerIconSvg}</button>
          <button class="onboard-icon-btn" type="button" disabled title="本机不可移除" aria-label="本机不可移除">${trashIconSvg}</button>
        </div>
      </div>`;

    const peersHtml = !peers.length
      ? `<div class="onboard-empty" style="padding:12px 4px;">该局域网下暂未发现其他电脑或服务器，可在目标设备登录同一 Tailscale 账号后点「重新扫描」。</div>`
      : peers
          .map((p) => {
            const isWin = (p.os || "").toLowerCase().includes("win");
            const svcPill = p.agent_reachable
              ? `<span class="badge badge-ok">服务运行中</span>`
              : p.online
              ? `<span class="badge badge-warn">服务未启动</span>`
              : `<span class="badge badge-off">设备离线</span>`;
            const rolePill = p.is_hub
              ? `<span class="badge badge-info">主节点 (Hub)</span>`
              : p.agent_reachable
              ? `<span class="badge badge-info">子节点 (Agent)</span>`
              : "";
            const statusPill = p.already_joined
              ? `<span class="badge badge-ok">已接入</span>`
              : p.agent_reachable
              ? `<span class="badge badge-info">可一键接入</span>`
              : "";

            const btns = [];
            if (p.is_hub && p.https_url) {
              btns.push(`<a class="btn btn-secondary btn-sm" href="${escapeHtml(p.https_url)}" target="_blank" rel="noopener" data-open-entry-url="${escapeHtml(p.https_url)}" data-open-entry-name="${escapeHtml(p.name || p.tailscale_ip)}">打开入口</a>`);
            }
            if (!p.already_joined && p.agent_reachable) {
              btns.push(`<button class="btn btn-primary btn-sm" type="button" data-ob-add="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-os="${escapeHtml(p.os)}">一键接入</button>`);
            }
            if (p.online && !isWin) {
              if (p.agent_reachable) {
                if (p.is_hub) {
                  btns.push(`<button class="btn btn-secondary btn-sm" type="button" data-ob-demote="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-user="${escapeHtml(p.ssh_user || "root")}">降级子节点</button>`);
                } else {
                  btns.push(`<button class="btn btn-primary btn-sm" type="button" data-ob-promote="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-user="${escapeHtml(p.ssh_user || "root")}">设为主节点</button>`);
                }
              } else {
                btns.push(`<button class="btn btn-secondary btn-sm" type="button" data-ob-promote="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-user="${escapeHtml(p.ssh_user || "root")}">设为主节点</button>`);
              }
            }
            if (!p.already_joined && p.online && !p.agent_reachable) {
              btns.push(`<button class="btn btn-secondary btn-sm" type="button" data-ob-add="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-os="${escapeHtml(p.os)}">手动接入</button>`);
            }

            if (p.online && !isWin) {
              if (p.agent_reachable) {
                btns.push(`<button class="onboard-icon-btn is-danger" type="button" title="停止服务" aria-label="停止服务" data-ob-svc-stop="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-user="${escapeHtml(p.ssh_user || "root")}">${powerIconSvg}</button>`);
              } else {
                btns.push(`<button class="onboard-icon-btn is-success" type="button" title="启动服务" aria-label="启动服务" data-ob-svc-start="${escapeHtml(p.tailscale_ip)}" data-ob-name="${escapeHtml(p.name)}" data-ob-user="${escapeHtml(p.ssh_user || "root")}">${powerIconSvg}</button>`);
              }
            } else {
              btns.push(`<button class="onboard-icon-btn" type="button" disabled title="${isWin ? "Windows 节点请在本机启停服务" : "设备离线，无法控制服务"}" aria-label="无法控制服务">${powerIconSvg}</button>`);
            }

            if (p.already_joined) {
              btns.push(`<button class="onboard-icon-btn is-danger" type="button" title="从网盘移除设备" aria-label="移除设备" data-ob-remove="${escapeHtml(p.tailscale_ip)}">${trashIconSvg}</button>`);
            } else {
              btns.push(`<button class="onboard-icon-btn" type="button" disabled title="尚未接入网盘" aria-label="尚未接入网盘">${trashIconSvg}</button>`);
            }

            const peerUrlHtml = p.https_url
              ? ` · <a href="${escapeHtml(p.https_url)}" target="_blank" rel="noopener" data-open-entry-url="${escapeHtml(p.https_url)}" data-open-entry-name="${escapeHtml(p.name || p.tailscale_ip)}" class="dm-entry-link">${escapeHtml(p.https_url)}</a>`
              : p.dns_name
              ? ` · ${escapeHtml(p.dns_name)}`
              : "";
            const peerMetaTitle = [p.os, p.tailscale_ip, p.https_url || p.dns_name].filter(Boolean).join(" · ");
            const avatarCls = p.agent_reachable ? "is-online" : p.online ? "is-warn" : "is-offline";
            return `
              <div class="onboard-peer-row dm-peer-row">
                <div class="dm-peer-main">
                  <div class="dm-peer-avatar ${avatarCls}">${osAvatarSvg(p.os)}<span class="dm-avatar-dot"></span></div>
                  <div class="onboard-peer-info">
                    <div class="onboard-peer-name">
                      <span>${escapeHtml(p.name)}</span>
                      ${svcPill}
                      ${rolePill}
                      ${statusPill}
                    </div>
                    <div class="onboard-peer-meta" title="${escapeHtml(peerMetaTitle)}">${escapeHtml(p.os)} · ${escapeHtml(p.tailscale_ip)}${peerUrlHtml}</div>
                  </div>
                </div>
                <div class="onboard-peer-actions">${btns.join("")}</div>
              </div>`;
          })
          .join("");

    const activeShCmd = onboardInstallMode === "hub" ? (data.install_cmd_hub || data.install_cmd) : data.install_cmd;
    const activeWinCmd = onboardInstallMode === "hub" ? (data.install_cmd_win_hub || data.install_cmd_win) : data.install_cmd_win;

    const cmdHtml = data.install_cmd
      ? `
        <section class="dm-install-card">
          <details class="dm-install-details" id="onboardCmdDetails" ${onboardCmdExpanded ? "open" : ""}>
            <summary class="dm-install-summary">
              <div class="dm-install-summary-left">
                ${chevronSvg}
                <div>
                  <div class="dm-install-title">免 SSH 一键安装命令</div>
                  <div class="dm-install-sub">目标设备未开启 SSH 或为 Windows 时，可直接在目标机终端粘贴运行</div>
                </div>
              </div>
              <span class="badge badge-info">Linux / macOS / Windows</span>
            </summary>
            <div class="dm-install-body">
              <div class="dm-install-toolbar">
                <div class="onboard-tip">选择安装角色：子节点仅共享磁盘，主节点额外提供独立 HTTPS 网盘入口。</div>
                <div class="filter-pills">
                  <button class="pill ${onboardInstallMode === "agent" ? "active" : ""}" type="button" data-ob-mode="agent">子节点 (Agent)</button>
                  <button class="pill ${onboardInstallMode === "hub" ? "active" : ""}" type="button" data-ob-mode="hub">主节点 (Hub)</button>
                </div>
              </div>
              <div class="dm-cmd-list">
                <div class="onboard-cmd-box dm-cmd-box">
                  <span class="badge badge-info">Linux / macOS</span>
                  <code id="onboardCmdCode">${escapeHtml(activeShCmd)}</code>
                  <button class="btn btn-secondary btn-sm" id="onboardCopyCmdBtn" type="button">复制</button>
                </div>
                ${
                  activeWinCmd
                    ? `<div class="onboard-cmd-box dm-cmd-box">
                        <span class="badge badge-info">Windows</span>
                        <code id="onboardCmdWinCode">${escapeHtml(activeWinCmd)}</code>
                        <button class="btn btn-secondary btn-sm" id="onboardCopyWinBtn" type="button">复制</button>
                      </div>`
                    : ""
                }
              </div>
            </div>
          </details>
        </section>`
      : "";

    const addFormHtml = onboardShowAddForm
      ? `
        <div class="onboard-add-form">
          <div class="onboard-form-grid">
            <label class="onboard-field">
              <span>Tailscale IP</span>
              <input id="obAddIp" class="input" type="text" placeholder="例如 100.64.0.10" autocomplete="off">
            </label>
            <label class="onboard-field">
              <span>设备名称</span>
              <input id="obAddName" class="input" type="text" placeholder="例如 办公室服务器" autocomplete="off">
            </label>
            <label class="onboard-field">
              <span>系统</span>
              <select id="obAddOs" class="select">
                <option value="linux">Linux</option>
                <option value="macos">macOS</option>
                <option value="windows">Windows</option>
              </select>
            </label>
            <label class="onboard-field">
              <span>端口</span>
              <input id="obAddPort" class="input" type="number" value="8765" min="1" max="65535">
            </label>
            <label class="onboard-field">
              <span>SSH 用户名（自动部署用）</span>
              <input id="obAddSshUser" class="input" type="text" value="root" autocomplete="off">
            </label>
          </div>
          <div class="onboard-form-actions">
            <button class="btn btn-primary btn-sm" id="obFormAddDirectBtn" type="button">直接接入</button>
            <button class="btn btn-secondary btn-sm" id="obFormDeployAgentBtn" type="button">SSH 部署子节点</button>
            <button class="btn btn-secondary btn-sm" id="obFormPromoteHubBtn" type="button">SSH 设为主节点</button>
            <button class="btn btn-secondary btn-sm" id="obFormCancelBtn" type="button" style="margin-left:auto;">取消</button>
          </div>
        </div>`
      : "";

    const buildScopePanelHtml = () => {
      if (!onboardActionPanel) return "";
      const isUpdate = onboardActionPanel === "update";
      const candidates = isUpdate
        ? peers.filter((p) => p.online && p.agent_reachable)
        : peers.filter((p) => p.online && p.is_hub);
      const validIps = new Set(candidates.map((p) => p.tailscale_ip));
      if (onboardScopePreset === "all") {
        onboardSelectedIps = new Set(candidates.map((p) => p.tailscale_ip));
      } else if (onboardScopePreset === "hubs") {
        onboardSelectedIps = new Set(candidates.filter((p) => p.is_hub).map((p) => p.tailscale_ip));
      } else if (onboardScopePreset === "agents") {
        onboardSelectedIps = new Set(candidates.filter((p) => !p.is_hub).map((p) => p.tailscale_ip));
      } else {
        onboardSelectedIps = new Set([...onboardSelectedIps].filter((ip) => validIps.has(ip)));
      }

      const title = isUpdate ? "推送版本更新到指定节点" : "同步设备清单配置到指定主节点";
      const desc = isUpdate
        ? "含义：将本机最新的后端服务与前端界面推送到所选节点，经 SHA-256 校验与语法预检后自动平滑重启（不修改对方 config.json）。"
        : "含义：将本机当前局域网的设备清单（含本机与已接入设备）同步给所选主节点，保证从不同主节点入口打开看到一致的设备列表。";
      const pillsHtml = isUpdate
        ? `<div class="filter-pills">
            <button class="pill ${onboardScopePreset === "all" ? "active" : ""}" type="button" data-scope-preset="all">全部在线节点</button>
            <button class="pill ${onboardScopePreset === "hubs" ? "active" : ""}" type="button" data-scope-preset="hubs">仅主节点</button>
            <button class="pill ${onboardScopePreset === "agents" ? "active" : ""}" type="button" data-scope-preset="agents">仅子节点</button>
          </div>`
        : `<div class="filter-pills">
            <button class="pill ${onboardScopePreset === "all" ? "active" : ""}" type="button" data-scope-preset="all">全部在线主节点</button>
          </div>`;
      const nodesHtml = !candidates.length
        ? `<div class="onboard-empty">${isUpdate ? "当前局域网暂无在线且运行中的其他节点可更新。" : "当前局域网暂无其他在线主节点可同步配置。"}</div>`
        : `<div class="onboard-scope-nodes">
            ${candidates
              .map((p) => {
                const checked = onboardSelectedIps.has(p.tailscale_ip);
                const roleTxt = p.is_hub ? "主节点" : "子节点";
                return `
                  <label class="onboard-scope-chip ${checked ? "is-checked" : ""}">
                    <input type="checkbox" data-scope-ip="${escapeHtml(p.tailscale_ip)}" ${checked ? "checked" : ""}>
                    <span>${escapeHtml(p.name)}</span>
                    <span class="badge badge-info">${roleTxt}</span>
                    <span class="onboard-scope-ip">${escapeHtml(p.tailscale_ip)}</span>
                  </label>`;
              })
              .join("")}
          </div>`;
      const selectedCount = onboardSelectedIps.size;
      const runLabel = isUpdate ? `立即推送更新 (${selectedCount} 台)` : `立即同步配置 (${selectedCount} 台)`;
      return `
        <div class="onboard-scope-panel">
          <div class="onboard-scope-head">
            <div>
              <div class="onboard-scope-title">${title}</div>
              <p class="onboard-scope-desc">${desc}</p>
            </div>
            ${pillsHtml}
          </div>
          ${nodesHtml}
          <div class="onboard-scope-foot">
            <span class="onboard-tip">勾选需要作用的节点，支持单台、按角色或全部在线节点执行。</span>
            <div style="display:flex;gap:6px;">
              <button class="btn btn-primary btn-sm" id="obScopeConfirmBtn" type="button" ${selectedCount ? "" : "disabled"}>${runLabel}</button>
              <button class="btn btn-secondary btn-sm" id="obScopeCancelBtn" type="button">取消</button>
            </div>
          </div>
        </div>`;
    };
    const scopePanelHtml = buildScopePanelHtml();

    body.innerHTML = `
      <section class="summary-grid dm-summary-grid">
        <div class="stat-card dm-stat-card is-lan">
          <div class="dm-stat-top">
            <span class="stat-label">当前局域网</span>
            <button class="dm-stat-link" id="dmSwitchLanBtn" type="button" title="在系统设置中管理或切换局域网">切换</button>
          </div>
          <div class="dm-stat-val-row">
            <span class="dm-stat-dot"></span>
            <strong class="dm-stat-text" title="${escapeHtml(activeLanName)}">${escapeHtml(activeLanName)}</strong>
          </div>
          <span class="stat-sub dm-stat-sub-mono">${acc.magic_dns_suffix ? escapeHtml(acc.magic_dns_suffix) : "Tailscale 私有网络"}</span>
        </div>
        <div class="stat-card dm-stat-card is-online">
          <div class="dm-stat-top">
            <span class="stat-label">在线服务</span>
            <span class="dm-stat-ico is-green" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>
            </span>
          </div>
          <div class="dm-stat-val-row">
            <strong class="dm-stat-num ${offlineNodes === 0 ? "is-green" : "is-warn"}">${runningNodes}</strong>
            <span class="dm-stat-unit">/ ${totalNodes} 台</span>
          </div>
          <span class="stat-sub">${onlineSubText}</span>
        </div>
        <div class="stat-card dm-stat-card is-hub">
          <div class="dm-stat-top">
            <span class="stat-label">主节点 · Hub</span>
            <span class="dm-stat-ico is-blue" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8"/><path d="M11.5 3a17 17 0 0 0 0 18M12.5 3a17 17 0 0 1 0 18"/></svg>
            </span>
          </div>
          <div class="dm-stat-val-row">
            <strong class="dm-stat-num is-blue">${hubCount}</strong>
            <span class="dm-stat-unit">台</span>
          </div>
          <span class="stat-sub">提供独立 HTTPS 网盘入口</span>
        </div>
        <div class="stat-card dm-stat-card is-agent">
          <div class="dm-stat-top">
            <span class="stat-label">子节点 · Agent</span>
            <span class="dm-stat-ico is-slate" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="18" height="6" rx="1.5"/><circle cx="7" cy="7" r="1" fill="currentColor"/><circle cx="7" cy="17" r="1" fill="currentColor"/></svg>
            </span>
          </div>
          <div class="dm-stat-val-row">
            <strong class="dm-stat-num">${agentCount}</strong>
            <span class="dm-stat-unit">台</span>
          </div>
          <span class="stat-sub">仅共享磁盘与远程终端</span>
        </div>
      </section>

      <section class="panel dm-panel">
        <div class="dm-panel-head">
          <div>
            <h3 class="dm-panel-title">存储节点</h3>
            <p class="dm-panel-sub">管理主从角色切换、远程服务启停与集群版本同步</p>
          </div>
          <div class="dm-toolbar-actions">
            <button class="btn btn-primary btn-sm" id="obShowAddFormBtn" type="button">+ 添加设备</button>
            <button class="btn ${onboardActionPanel === "update" ? "btn-primary" : "btn-secondary"} btn-sm" id="obUpdateAllBtn" type="button" title="将本机最新前后端版本推送到指定或全部在线节点并自动重启">
              推送版本更新
            </button>
            <button class="btn ${onboardActionPanel === "sync" ? "btn-primary" : "btn-secondary"} btn-sm" id="obSyncHubsBtn" type="button" title="将本机设备清单同步到指定或全部在线主节点">
              同步设备配置${remoteHubCount ? ` (${remoteHubCount})` : ""}
            </button>
            <button class="btn btn-secondary btn-sm" id="devManageRescanBtn" type="button">重新扫描</button>
          </div>
        </div>

        ${addFormHtml}
        ${scopePanelHtml}

        <div class="onboard-peer-list">
          ${localDeviceRow}
          ${peersHtml}
        </div>
      </section>

      ${cmdHtml}
    `;

    $("dmSwitchLanBtn")?.addEventListener("click", () => openSettingsModal("tailnet"));
    $("devManageRescanBtn")?.addEventListener("click", () => loadOnboardingStatus());
    $("obShowAddFormBtn")?.addEventListener("click", () => {
      onboardShowAddForm = !onboardShowAddForm;
      if (onboardShowAddForm) onboardActionPanel = "";
      renderDeviceManage(data);
      if (onboardShowAddForm) $("obAddIp")?.focus();
    });
    $("obFormCancelBtn")?.addEventListener("click", () => {
      onboardShowAddForm = false;
      renderDeviceManage(data);
    });
    const readAddForm = () => {
      const ip = ($("obAddIp")?.value || "").trim();
      if (!ip) {
        showToast("请输入目标设备的 Tailscale IP");
        $("obAddIp")?.focus();
        return null;
      }
      return {
        tailscale_ip: ip,
        name: ($("obAddName")?.value || "").trim() || ip,
        os: $("obAddOs")?.value || "linux",
        agent_port: Number($("obAddPort")?.value || 8765) || 8765,
        ssh_user: ($("obAddSshUser")?.value || "root").trim() || "root",
      };
    };
    $("obFormAddDirectBtn")?.addEventListener("click", async () => {
      const p = readAddForm();
      if (!p) return;
      onboardShowAddForm = false;
      await onboardPost("/api/onboarding/add-device", p, `正在接入 ${p.name}…`);
    });
    $("obFormDeployAgentBtn")?.addEventListener("click", async () => {
      const p = readAddForm();
      if (!p) return;
      onboardShowAddForm = false;
      await onboardPost("/api/onboarding/deploy-ssh", p, `正在通过 SSH 部署子节点到 ${p.name}…`);
    });
    $("obFormPromoteHubBtn")?.addEventListener("click", async () => {
      const p = readAddForm();
      if (!p) return;
      onboardShowAddForm = false;
      await onboardPost("/api/onboarding/promote-hub", p, `正在将 ${p.name} 部署为主节点…`);
    });

    $("obToggleLocalHubBtn")?.addEventListener("click", () => {
      const nextEnable = !hub.serve_enabled;
      if (!nextEnable && !window.confirm("确认将本机降级为子节点？（关闭 Tailscale HTTPS 入口，但保留本机服务与磁盘共享）")) return;
      onboardPost("/api/onboarding/toggle-local-hub", { enable: nextEnable }, nextEnable ? "正在将本机设为主节点…" : "正在将本机降级为子节点…");
    });
    $("obUpdateAllBtn")?.addEventListener("click", () => {
      onboardShowAddForm = false;
      onboardActionPanel = onboardActionPanel === "update" ? "" : "update";
      onboardScopePreset = "all";
      renderDeviceManage(data);
    });
    $("obSyncHubsBtn")?.addEventListener("click", () => {
      onboardShowAddForm = false;
      onboardActionPanel = onboardActionPanel === "sync" ? "" : "sync";
      onboardScopePreset = "all";
      renderDeviceManage(data);
    });
    $("obScopeCancelBtn")?.addEventListener("click", () => {
      onboardActionPanel = "";
      renderDeviceManage(data);
    });
    body.querySelectorAll("[data-scope-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        onboardScopePreset = btn.getAttribute("data-scope-preset") || "all";
        renderDeviceManage(data);
      });
    });
    body.querySelectorAll("[data-scope-ip]").forEach((chk) => {
      chk.addEventListener("change", () => {
        const ip = chk.getAttribute("data-scope-ip");
        onboardScopePreset = "custom";
        if (chk.checked) onboardSelectedIps.add(ip);
        else onboardSelectedIps.delete(ip);
        renderDeviceManage(data);
      });
    });
    $("obScopeConfirmBtn")?.addEventListener("click", async (e) => {
      const ips = [...onboardSelectedIps];
      if (!ips.length) return;
      const isUpdate = onboardActionPanel === "update";
      const confirmMsg = isUpdate
        ? `确认将本机最新版本推送到所选 ${ips.length} 台节点并自动平滑重启？`
        : `确认将本机设备清单同步到所选 ${ips.length} 台主节点？`;
      if (!window.confirm(confirmMsg)) return;
      const endpoint = isUpdate ? "/api/onboarding/update-all" : "/api/onboarding/sync-hubs";
      const loadingTxt = isUpdate
        ? `正在推送最新版本并重启所选 ${ips.length} 台节点，请稍候…`
        : `正在将设备清单同步到所选 ${ips.length} 台主节点…`;
      onboardActionPanel = "";
      await onboardPost(endpoint, { target_ips: ips }, loadingTxt, e.currentTarget);
    });
    $("onboardCmdDetails")?.addEventListener("toggle", (e) => {
      onboardCmdExpanded = Boolean(e.currentTarget.open);
    });

    body.querySelectorAll("[data-ob-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        onboardInstallMode = btn.getAttribute("data-ob-mode") || "agent";
        onboardCmdExpanded = true;
        const nextSh = onboardInstallMode === "hub" ? (data.install_cmd_hub || data.install_cmd) : data.install_cmd;
        const nextWin = onboardInstallMode === "hub" ? (data.install_cmd_win_hub || data.install_cmd_win) : data.install_cmd_win;
        const shEl = $("onboardCmdCode");
        if (shEl && nextSh) shEl.textContent = nextSh;
        const winEl = $("onboardCmdWinCode");
        if (winEl && nextWin) winEl.textContent = nextWin;
        body.querySelectorAll("[data-ob-mode]").forEach((b) => {
          b.classList.toggle("active", b.getAttribute("data-ob-mode") === onboardInstallMode);
        });
      });
    });

    const flashCopied = (btn) => {
      if (!btn) return;
      const orig = btn.textContent;
      btn.textContent = "已复制 ✓";
      setTimeout(() => {
        if (btn.textContent === "已复制 ✓") btn.textContent = orig;
      }, 1500);
    };
    $("onboardCopyCmdBtn")?.addEventListener("click", (e) => {
      const cmdText = $("onboardCmdCode")?.textContent || activeShCmd;
      if (navigator.clipboard?.writeText && cmdText) {
        navigator.clipboard.writeText(cmdText).then(() => {
          flashCopied(e.currentTarget);
          showToast("已复制 Linux/macOS 安装命令");
        });
      }
    });
    $("onboardCopyWinBtn")?.addEventListener("click", (e) => {
      const cmdText = $("onboardCmdWinCode")?.textContent || activeWinCmd;
      if (navigator.clipboard?.writeText && cmdText) {
        navigator.clipboard.writeText(cmdText).then(() => {
          flashCopied(e.currentTarget);
          showToast("已复制 Windows PowerShell 安装命令");
        });
      }
    });

    body.querySelectorAll("[data-ob-add]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-add");
        const defaultName = btn.getAttribute("data-ob-name") || ip;
        const peerOs = btn.getAttribute("data-ob-os") || "";
        const name = window.prompt("设备显示名称：", defaultName);
        if (name === null) return;
        onboardPost("/api/onboarding/add-device", { tailscale_ip: ip, name: name.trim() || defaultName, os: peerOs }, "正在接入设备…");
      });
    });

    body.querySelectorAll("[data-ob-deploy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-deploy");
        const defaultName = btn.getAttribute("data-ob-name") || ip;
        const defaultUser = btn.getAttribute("data-ob-user") || "root";
        const sshUser = window.prompt(`输入 ${defaultName} (${ip}) 的 SSH 用户名（需已配置 Tailscale SSH 或免密密钥）：`, defaultUser);
        if (!sshUser || !sshUser.trim()) return;
        onboardPost(
          "/api/onboarding/deploy-ssh",
          { tailscale_ip: ip, name: defaultName, ssh_user: sshUser.trim() },
          `正在通过 SSH 部署子节点到 ${defaultName}，请稍候…`
        );
      });
    });

    body.querySelectorAll("[data-ob-promote]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-promote");
        const defaultName = btn.getAttribute("data-ob-name") || ip;
        const defaultUser = btn.getAttribute("data-ob-user") || "root";
        if (!window.confirm(`确认将「${defaultName}」(${ip}) 设为主节点？\n将通过 SSH (${defaultUser}) 自动部署前端、开启 Tailscale HTTPS 并同步节点清单。`)) return;
        onboardPost(
          "/api/onboarding/promote-hub",
          { tailscale_ip: ip, name: defaultName, ssh_user: defaultUser },
          `正在将 ${defaultName} 升级为主节点，请稍候…`,
          btn
        );
      });
    });

    body.querySelectorAll("[data-ob-demote]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-demote");
        const defaultName = btn.getAttribute("data-ob-name") || ip;
        const defaultUser = btn.getAttribute("data-ob-user") || "root";
        if (!window.confirm(`确认将「${defaultName}」降级为子节点？（将关闭其独立 HTTPS 入口，保留文件/终端访问）`)) return;
        onboardPost(
          "/api/onboarding/demote-hub",
          { tailscale_ip: ip, name: defaultName, ssh_user: defaultUser },
          `正在降级 ${defaultName} 为子节点…`,
          btn
        );
      });
    });

    body.querySelectorAll("[data-open-entry-url]").forEach((link) => {
      link.addEventListener("click", (e) => {
        const entryUrl = link.getAttribute("data-open-entry-url");
        const entryName = link.getAttribute("data-open-entry-name") || "";
        if (!entryUrl) return;
        const macHandler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.tailscaleDisk;
        if (macHandler && typeof macHandler.postMessage === "function") {
          e.preventDefault();
          macHandler.postMessage({ action: "openEntry", url: entryUrl, title: entryName });
          closeOnboardModal();
          return;
        }
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.open_entry === "function") {
          e.preventDefault();
          window.pywebview.api.open_entry(entryUrl, entryName);
          closeOnboardModal();
        }
      });
    });

    body.querySelectorAll("[data-ob-svc-stop]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-svc-stop");
        const name = btn.getAttribute("data-ob-name") || ip;
        const user = btn.getAttribute("data-ob-user") || "root";
        if (!window.confirm(`确认停止「${name}」的网盘后台服务？\n停止后该节点的磁盘与入口将暂时不可访问，可随时再点「启动服务」恢复。`)) return;
        onboardPost(
          "/api/onboarding/service-control",
          { tailscale_ip: ip, name, ssh_user: user, action: "stop" },
          `正在停止 ${name} 的网盘服务…`,
          btn
        );
      });
    });

    body.querySelectorAll("[data-ob-svc-start]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-svc-start");
        const name = btn.getAttribute("data-ob-name") || ip;
        const user = btn.getAttribute("data-ob-user") || "root";
        onboardPost(
          "/api/onboarding/service-control",
          { tailscale_ip: ip, name, ssh_user: user, action: "start" },
          `正在启动 ${name} 的网盘服务…`,
          btn
        );
      });
    });

    body.querySelectorAll("[data-ob-remove]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ip = btn.getAttribute("data-ob-remove");
        if (window.confirm(`确认从网盘移除设备 ${ip}？（不会删除远端文件）`)) {
          onboardPost("/api/onboarding/remove-device", { tailscale_ip: ip }, "正在移除设备…");
        }
      });
    });
  }

  $("onboardRefreshBtn")?.addEventListener("click", () => loadOnboardingStatus());

  function switchSettingsTab(tab) {
    activeSettingsTab = tab === "tailnet" ? "tailnet" : tab === "ai" ? "ai" : "general";
    const isGeneral = activeSettingsTab === "general";
    const isTailnet = activeSettingsTab === "tailnet";
    const isAi = activeSettingsTab === "ai";
    $("settingsTabGeneral")?.classList.toggle("active", isGeneral);
    $("settingsTabTailnet")?.classList.toggle("active", isTailnet);
    $("settingsTabAi")?.classList.toggle("active", isAi);
    $("settingsBody")?.classList.toggle("hidden", !isGeneral);
    $("tailnetManageBody")?.classList.toggle("hidden", !isTailnet);
    $("aiSettingsBody")?.classList.toggle("hidden", !isAi);
    $("onboardRefreshBtn")?.classList.toggle("hidden", !isTailnet);
    if (isTailnet) {
      loadOnboardingStatus();
    } else if (isAi) {
      window.TailscaleAiBot?.loadAiSettingsTab?.();
    } else {
      loadSettingsModal();
    }
  }

  let settingsDragX = 0;
  let settingsDragY = 0;

  function resetSettingsModalPos() {
    settingsDragX = 0;
    settingsDragY = 0;
    const card = $("settingsModal")?.querySelector(".onboard-card");
    if (card) card.style.transform = "";
  }

  function initSettingsModalDrag() {
    const modal = $("settingsModal");
    const card = modal?.querySelector(".onboard-card");
    const head = card?.querySelector(".onboard-head");
    if (!card || !head || head.dataset.dragBound) return;
    head.dataset.dragBound = "1";
    head.classList.add("is-draggable");

    head.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || e.target.closest("button, a, input, select")) return;
      e.preventDefault();
      const startMouseX = e.clientX;
      const startMouseY = e.clientY;
      const baseX = settingsDragX;
      const baseY = settingsDragY;
      const rect = card.getBoundingClientRect();
      head.classList.add("is-dragging");

      const onMove = (ev) => {
        const dx = ev.clientX - startMouseX;
        const dy = ev.clientY - startMouseY;
        const maxLeft = -(rect.left - 24);
        const maxRight = window.innerWidth - rect.right - 24;
        const maxTop = -(rect.top - 12);
        const maxBottom = window.innerHeight - rect.top - 64;
        const clampedDx = Math.max(maxLeft, Math.min(maxRight, dx));
        const clampedDy = Math.max(maxTop, Math.min(maxBottom, dy));
        settingsDragX = baseX + clampedDx;
        settingsDragY = baseY + clampedDy;
        card.style.transform = `translate3d(${settingsDragX}px, ${settingsDragY}px, 0)`;
      };

      const onUp = () => {
        head.classList.remove("is-dragging");
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };

      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
  }

  function openSettingsModal(tab = "general") {
    resetSettingsModalPos();
    initSettingsModalDrag();
    $("settingsModal")?.classList.remove("hidden");
    closeMobileSidebar();
    switchSettingsTab(tab);
  }

  function closeSettingsModal() {
    $("settingsModal")?.classList.add("hidden");
  }

  async function loadSettingsModal() {
    const body = $("settingsBody");
    if (!body) return;
    body.innerHTML = `<div class="empty">正在读取设置…</div>`;
    const [upd, cacheRes, dlRes] = await Promise.all([
      fetchUpdateStatus(false, true),
      fetch("/api/cache/stats", { cache: "no-store" }).then((r) => r.json()).catch(() => null),
      fetch("/api/download/config", { cache: "no-store" }).then((r) => r.json()).catch(() => null),
    ]);
    renderSettingsModal(upd || updateStatusCache || {}, cacheRes || {}, dlRes || {});
  }

  function renderSettingsModal(u, cache, dlCfg) {
    const body = $("settingsBody");
    if (!body) return;
    const curVer = u.current_version || "1.0.0";
    const verBadge = u.has_update
      ? `<span class="badge badge-info">发现新版 v${escapeHtml(u.latest_version)}</span>`
      : `<span class="badge badge-ok">当前 v${escapeHtml(curVer)}</span>`;
    const modeLabel = u.update_mode === "installer" ? "独立安装包模式" : "源码热更新模式";
    const totalB = Number(cache.total_bytes || 0);
    const maxB = Math.max(1, Number(cache.max_bytes || 2048 * 1024 * 1024));
    const maxMb = Math.round(maxB / (1024 * 1024));
    const pct = Math.min(100, Math.round((totalB / maxB) * 100));
    const curDlDir = dlCfg.resolved_dir || dlCfg.download_dir || "";
    const hasNativePicker = Boolean(
      (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.tailscaleDisk) ||
      (window.pywebview && window.pywebview.api && typeof window.pywebview.api.pick_download_dir === "function")
    );

    body.innerHTML = `
      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>本地下载保存目录</span>
            ${dlCfg.is_default ? `<span class="badge badge-ok">系统默认</span>` : `<span class="badge badge-info">自定义</span>`}
          </div>
          ${!dlCfg.is_default ? `<button class="btn btn-secondary btn-sm" id="stResetDlDirBtn" type="button">恢复默认</button>` : ""}
        </div>
        <p class="settings-desc">在桌面端 App 下载文件时将自动保存到此目录（浏览器访问则遵循浏览器自身下载设置）。</p>
        <div class="settings-row">
          <input id="stDlDirInput" class="input" style="flex:1;min-width:220px;" type="text" placeholder="例如 ~/Downloads" value="${escapeHtml(curDlDir)}" autocomplete="off">
          ${hasNativePicker ? `<button class="btn btn-secondary btn-sm" id="stPickDlDirBtn" type="button">选择目录</button>` : ""}
          <button class="btn btn-primary btn-sm" id="stSaveDlDirBtn" type="button">保存路径</button>
        </div>
      </div>

      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>版本与自动更新</span>
            ${verBadge}
            <span class="badge badge-info">${modeLabel}</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            ${u.has_update ? `<button class="btn btn-primary btn-sm" id="stApplyGhUpdateBtn" type="button">${u.update_mode === "installer" ? `下载新版 v${escapeHtml(u.latest_version)}` : `立即更新至 v${escapeHtml(u.latest_version)}`}</button>` : ""}
            <button class="btn btn-secondary btn-sm" id="stCheckGhUpdateBtn" type="button">检查更新</button>
          </div>
        </div>
        <p class="settings-desc">定时检查 GitHub 公开仓库新版本并在侧边栏提醒（不自动打断播放或编辑）。更新本机后可自动同步局域网全部在线节点。</p>
        <div class="settings-row">
          <input id="stGhRepoInput" class="input" style="flex:1;min-width:210px;" type="text" placeholder="GitHub 仓库（格式 owner/repo）" value="${escapeHtml(u.github_repo || "")}" autocomplete="off">
          <label class="onboard-update-chk">
            <input id="stGhSyncPeersChk" type="checkbox" ${u.sync_peers_after_update !== false ? "checked" : ""}>
            <span>更新后自动同步全网节点</span>
          </label>
          <button class="btn btn-primary btn-sm" id="stSaveUpdateCfgBtn" type="button">保存</button>
        </div>
      </div>

      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>转码与预览缓存（LRU 自动淘汰）</span>
          </div>
          <button class="btn btn-secondary btn-sm" id="stClearCacheBtn" type="button">清理全部缓存</button>
        </div>
        <p class="settings-desc">
          已用 <strong style="color:#e2e8f0">${fmtBytes(totalB)}</strong> / 上限 ${fmtBytes(maxB)}（${pct}%）
          · 视频 ${fmtBytes(cache.video_bytes || 0)} · 缩略图 ${fmtBytes(cache.thumb_bytes || 0)} · 文档 ${fmtBytes(cache.doc_bytes || 0)}
        </p>
        <div class="settings-cache-bar"><div class="settings-cache-fill" style="width:${pct}%"></div></div>
        <div class="settings-row">
          <span style="font-size:12px;color:var(--muted);">缓存容量上限（MB）：</span>
          <input id="stCacheMaxMbInput" class="input" style="width:110px;" type="number" min="64" max="65536" step="256" value="${maxMb}">
          <button class="btn btn-secondary btn-sm" id="stSaveCacheCfgBtn" type="button">保存上限</button>
          <span style="font-size:11.5px;color:var(--muted);">超出上限时自动淘汰最久未访问的缓存（不影响原始文件）</span>
        </div>
      </div>
    `;

    const saveDownloadDir = async (dirPath) => {
      try {
        const res = await fetch("/api/download/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ download_dir: dirPath }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        const macHandler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.tailscaleDisk;
        if (macHandler && typeof macHandler.postMessage === "function") {
          macHandler.postMessage({ action: "setDownloadDir", path: out.resolved_dir || "" });
        }
        showToast(out.message || "下载目录已保存");
        renderSettingsModal(u, cache, out);
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      }
    };

    window.__onNativeDownloadDirPicked = (pickedPath) => {
      if (pickedPath) saveDownloadDir(pickedPath);
    };

    $("stSaveDlDirBtn")?.addEventListener("click", () => {
      saveDownloadDir(($("stDlDirInput")?.value || "").trim());
    });
    $("stResetDlDirBtn")?.addEventListener("click", () => saveDownloadDir(""));
    $("stPickDlDirBtn")?.addEventListener("click", async () => {
      const macHandler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.tailscaleDisk;
      if (macHandler && typeof macHandler.postMessage === "function") {
        macHandler.postMessage({ action: "pickDownloadDir" });
        return;
      }
      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.pick_download_dir === "function") {
        const picked = await window.pywebview.api.pick_download_dir();
        if (picked) saveDownloadDir(picked);
      }
    });

    $("stCheckGhUpdateBtn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const latest = await fetchUpdateStatus(true, false);
      btn.disabled = false;
      renderSettingsModal(latest || updateStatusCache || {}, cache, dlCfg);
    });
    $("stApplyGhUpdateBtn")?.addEventListener("click", (e) => triggerGithubUpdate(e.currentTarget));
    $("stSaveUpdateCfgBtn")?.addEventListener("click", async () => {
      const repo = ($("stGhRepoInput")?.value || "").trim();
      const syncPeers = Boolean($("stGhSyncPeersChk")?.checked);
      try {
        const res = await fetch("/api/update/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ github_repo: repo, sync_peers_after_update: syncPeers }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        showToast(out.message || "已保存");
        const latest = await fetchUpdateStatus(true, true);
        renderSettingsModal(latest || updateStatusCache || {}, cache, dlCfg);
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      }
    });
    $("stSaveCacheCfgBtn")?.addEventListener("click", async () => {
      const mb = Number($("stCacheMaxMbInput")?.value || 2048);
      try {
        const res = await fetch("/api/cache/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cache_max_mb: mb }),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        showToast(out.message || "已保存");
        renderSettingsModal(u, out.stats || cache, dlCfg);
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      }
    });
    $("stClearCacheBtn")?.addEventListener("click", async (e) => {
      if (!window.confirm("确认清理本机所有视频转码、缩略图与文档预览缓存？（不影响原始文件）")) return;
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await fetch("/api/cache/clear", { method: "POST" });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        showToast(`已清理 ${out.removed_count || 0} 项缓存，释放 ${fmtBytes(out.freed_bytes || 0)}`);
        const fresh = await fetch("/api/cache/stats", { cache: "no-store" }).then((r) => r.json()).catch(() => ({}));
        renderSettingsModal(u, fresh, dlCfg);
      } catch (err) {
        showToast(`清理失败：${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });
  }

  $("navSettingsBtn")?.addEventListener("click", () => openSettingsModal("general"));
  $("settingsTabGeneral")?.addEventListener("click", () => switchSettingsTab("general"));
  $("settingsTabTailnet")?.addEventListener("click", () => switchSettingsTab("tailnet"));
  $("settingsTabAi")?.addEventListener("click", () => switchSettingsTab("ai"));
  $("settingsCloseBtn")?.addEventListener("click", closeSettingsModal);
  $("settingsBackdrop")?.addEventListener("click", closeSettingsModal);

  window.TailscaleDiskActions = {
    openRoot(rootId, deviceId) {
      state.selectedDeviceId = deviceId || "__all__";
      if (state.overviewData) renderOverview(state.overviewData);
      selectRootAndLoad(rootId, "");
      $("fileBrowserPanel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    },
    selectDevice(deviceId) {
      selectDevice(deviceId || "__all__");
    },
    toast: showToast,
  };
  $("mobileSidebarBtn").addEventListener("click", openMobileSidebar);
  $("sidebarBackdrop").addEventListener("click", closeMobileSidebar);
  $("manualRefreshBtn").addEventListener("click", () => fetchOverview(true));
  $("rootSelect").addEventListener("change", (e) => selectRootAndLoad(e.target.value, ""));

  $("searchBtn").addEventListener("click", runRecursiveSearch);
  $("clearSearchBtn").addEventListener("click", clearSearch);
  $("searchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") runRecursiveSearch();
    else if (e.key === "Escape" && state.searchActive) clearSearch();
  });

  $("filterPills").querySelectorAll(".pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      $("filterPills").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.filterType = pill.getAttribute("data-filter") || "all";
      if (state.searchActive) runRecursiveSearch();
      else renderFiles();
    });
  });

  function saveAndSyncSort() {
    localStorage.setItem("td_sort_field", state.sortField);
    localStorage.setItem("td_sort_dir", state.sortDir);
    $("sortSelect").value = state.sortField;
    const dirBtn = $("sortDirBtn");
    dirBtn.classList.toggle("desc", state.sortDir === "desc");
    $("sortDirLabel").textContent = state.sortDir === "asc" ? "升序" : "降序";
  }

  $("sortSelect").addEventListener("change", (e) => {
    state.sortField = e.target.value;
    saveAndSyncSort();
    renderFiles();
  });

  $("sortDirBtn").addEventListener("click", () => {
    state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
    saveAndSyncSort();
    renderFiles();
  });
  saveAndSyncSort();

  function syncHiddenBtn() {
    const btn = $("toggleHiddenBtn");
    btn.classList.toggle("active", state.showHidden);
    const lbl = $("toggleHiddenLabel");
    if (lbl) lbl.textContent = state.showHidden ? "隐藏: 开" : "隐藏: 关";
  }

  function toggleHiddenFiles() {
    state.showHidden = !state.showHidden;
    localStorage.setItem("td_hidden", state.showHidden ? "1" : "0");
    syncHiddenBtn();
    showToast(state.showHidden ? "已显示隐藏文件" : "已隐藏 . 开头文件");
    state.searchActive ? runRecursiveSearch() : loadFiles();
  }

  $("toggleHiddenBtn").addEventListener("click", toggleHiddenFiles);
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key === ".") {
      e.preventDefault();
      toggleHiddenFiles();
    }
  });
  syncHiddenBtn();

  $("viewListBtn").addEventListener("click", () => {
    state.viewMode = "list";
    localStorage.setItem("td_view", "list");
    renderFiles();
  });
  $("viewGridBtn").addEventListener("click", () => {
    state.viewMode = "grid";
    localStorage.setItem("td_view", "grid");
    renderFiles();
  });

  $("newFolderBtn").addEventListener("click", () => {
    $("mkdirForm").classList.toggle("hidden");
    if (!$("mkdirForm").classList.contains("hidden")) $("mkdirInput").focus();
  });
  $("mkdirConfirmBtn").addEventListener("click", doMkdir);
  $("mkdirCancelBtn").addEventListener("click", () => $("mkdirForm").classList.add("hidden"));
  $("mkdirInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") doMkdir();
    if (e.key === "Escape") $("mkdirForm").classList.add("hidden");
  });

  $("moveConfirmBtn").addEventListener("click", doMove);
  $("moveCancelBtn").addEventListener("click", () => {
    state.movingPath = null;
    $("moveForm").classList.add("hidden");
  });
  $("moveDestInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") doMove();
    if (e.key === "Escape") {
      state.movingPath = null;
      $("moveForm").classList.add("hidden");
    }
  });

  $("openCurrentIdeBtn").addEventListener("click", () => openEmbeddedIde(state.currentPath, true));

  $("uploadInput").addEventListener("change", (e) => handleUploads(e.target.files));
  $("previewCloseBtn").addEventListener("click", closePreview);
  $("previewBackdrop").addEventListener("click", closePreview);

  window.TailscaleDiskApp = {
    showToast,
    openSettingsModal,
    closeSettingsModal,
    getAiContext() {
      const devices = state.overviewData?.devices || [];
      const activeDev = devices.find((d) => d.id === state.selectedDeviceId);
      const ideOpen = !$("ideOverlay")?.classList.contains("hidden");
      const activeFilePath = ideOpen ? ($("ideActiveFileLabel")?.textContent || "").trim() : "";
      const activeFileSnippet = ideOpen ? ($("ideEditor")?.value || "").slice(0, 6000) : "";
      return {
        device_name: activeDev ? activeDev.name : $("mainPageTitle")?.textContent || "全部设备总览",
        root_id: state.currentRoot || "",
        current_path: state.currentPath || "",
        active_file_path: activeFilePath && activeFilePath !== "-" ? activeFilePath : "",
        active_file_snippet: activeFileSnippet,
      };
    },
    refreshAfterAiAction(actionName) {
      if (actionName === "control_node_service") {
        fetchOverview(false).catch(() => {});
        if (state.selectedDeviceId === "__devices_manage__") loadOnboardingStatus(true);
      } else if (actionName === "clear_cache") {
        if (!$("settingsModal")?.classList.contains("hidden") && activeSettingsTab === "general") {
          loadSettingsModal();
        }
      } else if (state.currentRoot) {
        loadFiles();
      }
    },
    async openFromAi(cmd) {
      if (!cmd || !cmd.root_id) return;
      const rootId = String(cmd.root_id);
      const relPath = String(cmd.path || "").replace(/^\/+/, "");
      const mode = String(cmd.mode || "auto");
      const item = cmd.item || { name: relPath.split("/").pop() || rootId, path: relPath, is_dir: !relPath };
      const isDir = Boolean(item.is_dir);

      // Ensure file browser is visible (leave topology / device-manage view)
      if (state.selectedDeviceId === "__topology__" || state.selectedDeviceId === "__devices_manage__") {
        const ownerDev = (state.overviewData?.devices || []).find((d) =>
          (d.disks || []).some((dk) => dk.root_id === rootId)
        );
        state.selectedDeviceId = ownerDev ? ownerDev.id : "__all__";
        if (state.overviewData) renderOverview(state.overviewData);
      }

      if (mode === "ide") {
        state.currentRoot = rootId;
        await openEmbeddedIde(relPath, isDir);
        return;
      }

      if (isDir || mode === "folder") {
        const targetDir = isDir
          ? relPath
          : relPath.includes("/")
          ? relPath.slice(0, relPath.lastIndexOf("/"))
          : "";
        selectRootAndLoad(rootId, targetDir);
        $("fileBrowserPanel")?.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }

      const parentDir = relPath.includes("/") ? relPath.slice(0, relPath.lastIndexOf("/")) : "";
      if (state.currentRoot !== rootId || state.currentPath !== parentDir) {
        selectRootAndLoad(rootId, parentDir);
      }
      if (item.category === "video") {
        openVideoItem(item);
      } else if (isEditableText(item)) {
        openTextItem(item);
      } else if (isViewableDocOrMedia(item)) {
        openDocItem(item);
      } else {
        const dlUrl = `/api/download?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(relPath)}`;
        startDownloadWithProgress(dlUrl, item.name || relPath.split("/").pop() || "download", item.size || 0);
      }
    },
  };

  fetchOverview(false);
  startAutoRefresh();
  fetchUpdateStatus(false, true);
  setInterval(() => fetchUpdateStatus(false, true), 30 * 60 * 1000);
})();
