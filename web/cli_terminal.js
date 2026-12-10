(() => {
  const $ = (id) => document.getElementById(id);

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg) {
    if (window.TailscaleDiskApp?.showToast) {
      window.TailscaleDiskApp.showToast(msg);
    }
  }

  // Convert basic ANSI SGR colors to safe HTML spans and strip cursor/OSC control sequences.
  const ANSI_COLORS = {
    30: "#64748b",
    31: "#f87171",
    32: "#4ade80",
    33: "#fbbf24",
    34: "#60a5fa",
    35: "#c084fc",
    36: "#22d3ee",
    37: "#e2e8f0",
    90: "#94a3b8",
    91: "#fca5a5",
    92: "#86efac",
    93: "#fde047",
    94: "#93c5fd",
    95: "#d8b4fe",
    96: "#67e8f9",
    97: "#f8fafc",
  };

  function ansiToHtml(raw) {
    // Strip OSC sequences (\x1b]...BEL or \x1b\\) and non-SGR CSI sequences
    let cleaned = String(raw || "")
      .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
      .replace(/\x1b\[[0-9;?]*[A-HJ-Za-ln-z]/g, "")
      .replace(/\r\n/g, "\n")
      .replace(/\r/g, "\n");

    const parts = cleaned.split(/(\x1b\[[0-9;]*m)/g);
    let out = "";
    let openSpan = false;

    for (const part of parts) {
      const m = part.match(/^\x1b\[([0-9;]*)m$/);
      if (m) {
        const codes = (m[1] || "0").split(";").map((x) => parseInt(x || "0", 10));
        if (openSpan) {
          out += "</span>";
          openSpan = false;
        }
        let color = "";
        let bold = false;
        let dim = false;
        for (const c of codes) {
          if (c === 0) {
            color = "";
            bold = false;
            dim = false;
          } else if (c === 1) {
            bold = true;
          } else if (c === 2) {
            dim = true;
          } else if (ANSI_COLORS[c]) {
            color = ANSI_COLORS[c];
          }
        }
        if (color || bold || dim) {
          const styles = [];
          if (color) styles.push(`color:${color}`);
          if (bold) styles.push("font-weight:700");
          if (dim) styles.push("opacity:0.65");
          out += `<span style="${styles.join(";")}">`;
          openSpan = true;
        }
      } else if (part) {
        out += escapeHtml(part);
      }
    }
    if (openSpan) out += "</span>";
    return out;
  }

  const cliState = {
    open: false,
    maximized: false,
    rootId: "",
    path: "",
    deviceName: "",
    detected: null,
    selectedCli: "antigravity", // "antigravity" | "codex" | "shell"
    sessionId: "",
    running: false,
    pollTimer: null,
    agyTurnCount: 0,
    dragX: 0,
    dragY: 0,
  };

  function getCurrentContext() {
    if (window.TailscaleDiskApp?.getCliContext) {
      return window.TailscaleDiskApp.getCliContext();
    }
    return { rootId: "", path: "", deviceName: "" };
  }

  function appendOutputHtml(html) {
    const emptyEl = $("cliTermEmpty");
    const outEl = $("cliTermOutput");
    const screen = $("cliTermScreen");
    if (!outEl) return;
    if (emptyEl) emptyEl.classList.add("hidden");
    outEl.classList.remove("hidden");
    outEl.insertAdjacentHTML("beforeend", html);
    if (screen) screen.scrollTop = screen.scrollHeight;
  }

  function appendSystemBanner(title, sub = "") {
    appendOutputHtml(
      `<div class="cli-run-banner"><span class="cli-run-tag">${escapeHtml(title)}</span>${sub ? `<span class="cli-run-sub">${escapeHtml(sub)}</span>` : ""}</div>`
    );
  }

  function syncControls() {
    const running = Boolean(cliState.sessionId && cliState.running);
    if ($("cliTermCtrlCBtn")) $("cliTermCtrlCBtn").disabled = !running;
    if ($("cliTermStopBtn")) $("cliTermStopBtn").disabled = !cliState.sessionId;
    const lbl = $("cliActiveLabel");
    if (lbl) {
      const cliLabel =
        cliState.selectedCli === "antigravity"
          ? "Antigravity (agy)"
          : cliState.selectedCli === "codex"
          ? "Codex (codex)"
          : "Shell";
      if (running) {
        lbl.innerHTML = `<span class="cli-live-dot"></span>正在运行：<strong>${cliLabel}</strong>`;
      } else {
        lbl.innerHTML = `当前引擎：<strong>${cliLabel}</strong>`;
      }
    }
    const input = $("cliTermInput");
    if (input) {
      if (running) {
        input.placeholder = "向运行中的终端发送输入…（Enter 发送）";
      } else if (cliState.selectedCli === "antigravity") {
        input.placeholder = "输入要交给 Antigravity (agy) 执行的任务…（Enter 启动）";
      } else if (cliState.selectedCli === "codex") {
        input.placeholder = "输入要交给 Codex (codex exec) 执行的任务…（Enter 启动）";
      } else {
        input.placeholder = "输入要在当前目录执行的终端命令…（Enter 运行）";
      }
    }
  }

  function renderInstallGuide(cliKey) {
    const box = $("cliInstallGuide");
    if (!box) return;
    const info = cliState.detected?.[cliKey];
    if (!info || info.installed) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const hint = info.install_hint || "";
    const isCodex = cliKey === "codex";
    box.classList.remove("hidden");
    box.innerHTML = `
      <div class="cli-guide-inner">
        <div>
          <strong>当前节点（${escapeHtml(cliState.deviceName || "本机")}）尚未检测到 ${escapeHtml(info.label || cliKey)} CLI</strong>
          <div class="cli-guide-sub">${isCodex ? "可在目标节点终端执行以下命令安装 Codex CLI：" : escapeHtml(hint)}</div>
        </div>
        ${
          isCodex
            ? `<div class="cli-guide-cmd"><code>${escapeHtml(hint)}</code><button class="btn btn-secondary btn-sm" type="button" id="cliCopyInstallBtn">复制</button></div>`
            : ""
        }
      </div>
    `;
    $("cliCopyInstallBtn")?.addEventListener("click", () => {
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(hint).then(() => showToast("已复制安装命令"));
      }
    });
  }

  function renderCliChips() {
    const group = $("cliChipGroup");
    if (!group) return;
    const d = cliState.detected;
    if (!d) {
      group.innerHTML = `<div class="cli-chip is-loading">正在检测 Antigravity (agy) 与 Codex CLI…</div>`;
      return;
    }

    const items = [
      { key: "antigravity", label: "Antigravity", info: d.antigravity },
      { key: "codex", label: "Codex", info: d.codex },
      { key: "shell", label: "Shell", info: { installed: true, command: "shell", version: "系统终端", path: "" } },
    ];

    group.innerHTML = items
      .map(({ key, label, info }) => {
        const installed = Boolean(info && info.installed);
        const active = cliState.selectedCli === key;
        const ver = info?.version ? info.version.replace(/^codex-cli\s+/i, "v") : installed ? "已安装" : "未安装";
        const title = installed
          ? `${label} · ${info.path || info.command}${info.version ? ` (${info.version})` : ""}`
          : `${label} 未检测到，点击查看安装指引`;
        return `
          <button class="cli-chip ${active ? "active" : ""} ${installed ? "is-ready" : "is-missing"}"
                  type="button" data-cli-select="${key}" title="${escapeHtml(title)}">
            <span class="cli-chip-dot ${installed ? "ok" : "off"}"></span>
            <span class="cli-chip-name">${escapeHtml(label)}</span>
            <span class="cli-chip-ver">${escapeHtml(ver)}</span>
          </button>`;
      })
      .join("");

    group.querySelectorAll("[data-cli-select]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-cli-select") || "shell";
        cliState.selectedCli = key;
        renderCliChips();
        renderInstallGuide(key);
        syncControls();
        $("cliTermInput")?.focus();
      });
    });

    renderInstallGuide(cliState.selectedCli);
    syncControls();
  }

  async function detectClis(silent = false) {
    const ctx = getCurrentContext();
    cliState.rootId = ctx.rootId || "";
    cliState.path = ctx.path || "";
    cliState.deviceName = ctx.deviceName || "本机";

    if ($("cliTermLocationBadge")) {
      $("cliTermLocationBadge").textContent = cliState.deviceName || "本机";
    }
    if ($("cliTermCwdSub")) {
      const loc = cliState.rootId ? `${cliState.rootId} : /${cliState.path || ""}` : "本机主目录";
      $("cliTermCwdSub").textContent = `工作目录：${loc}`;
    }

    if (!silent) {
      cliState.detected = null;
      renderCliChips();
    }

    try {
      const qs = cliState.rootId ? `?root=${encodeURIComponent(cliState.rootId)}` : "";
      const res = await fetch(`/api/cli/detect${qs}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      cliState.detected = data;

      // Auto-pick an installed AI CLI if current selection isn't installed
      if (cliState.selectedCli === "antigravity" && !data.antigravity?.installed) {
        if (data.codex?.installed) cliState.selectedCli = "codex";
      } else if (cliState.selectedCli === "codex" && !data.codex?.installed) {
        if (data.antigravity?.installed) cliState.selectedCli = "antigravity";
      }
      renderCliChips();
    } catch (err) {
      if ($("cliChipGroup")) {
        $("cliChipGroup").innerHTML = `<div class="cli-chip is-missing">检测失败：${escapeHtml(err.message)}</div>`;
      }
    }
  }

  async function stopSession(silent = false) {
    if (cliState.pollTimer) {
      clearTimeout(cliState.pollTimer);
      cliState.pollTimer = null;
    }
    const sid = cliState.sessionId;
    cliState.sessionId = "";
    cliState.running = false;
    syncControls();
    if (!sid) return;
    try {
      await fetch("/api/term/close", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid }),
      });
    } catch (_) {}
    if (!silent) {
      appendSystemBanner("会话已结束");
    }
  }

  async function pollLoop(sid) {
    if (!cliState.open || cliState.sessionId !== sid) return;
    try {
      const res = await fetch(`/api/term/poll?session_id=${encodeURIComponent(sid)}`, { cache: "no-store" });
      const data = await res.json();
      if (data.output) {
        appendOutputHtml(ansiToHtml(data.output));
      }
      if (!data.alive) {
        cliState.running = false;
        cliState.sessionId = "";
        syncControls();
        appendSystemBanner("任务执行完成", "可继续输入下一条任务");
        window.TailscaleDiskApp?.refreshFilesIfOpen?.();
        return;
      }
    } catch (err) {
      cliState.running = false;
      cliState.sessionId = "";
      syncControls();
      appendSystemBanner("连接中断", err.message);
      return;
    }
    cliState.pollTimer = setTimeout(() => pollLoop(sid), 180);
  }

  async function sendToSession(rawText) {
    const sid = cliState.sessionId;
    if (!sid) return;
    try {
      const res = await fetch("/api/term/input", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid, data: rawText }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.error || `HTTP ${res.status}`);
      }
    } catch (err) {
      showToast(`发送失败：${err.message}`);
    }
  }

  async function handleSubmit() {
    const input = $("cliTermInput");
    const text = String(input?.value || "").trim();
    if (!text) return;

    if (cliState.sessionId && cliState.running) {
      input.value = "";
      input.style.height = "38px";
      appendOutputHtml(`<span class="cli-echo-line">&gt; ${escapeHtml(text)}\n</span>`);
      await sendToSession(text + "\n");
      return;
    }

    // Check CLI installed before launching
    if (cliState.selectedCli !== "shell") {
      const info = cliState.detected?.[cliState.selectedCli];
      if (info && !info.installed) {
        renderInstallGuide(cliState.selectedCli);
        showToast(`当前节点未安装 ${info.label || cliState.selectedCli} CLI`);
        return;
      }
    }

    input.value = "";
    input.style.height = "38px";
    const continueFlag = cliState.selectedCli === "antigravity" && cliState.agyTurnCount > 0;

    appendSystemBanner(
      cliState.selectedCli === "antigravity"
        ? "Antigravity"
        : cliState.selectedCli === "codex"
        ? "Codex"
        : "Shell",
      text
    );

    try {
      const res = await fetch("/api/cli/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          root: cliState.rootId,
          project: cliState.path,
          cli: cliState.selectedCli,
          task: text,
          continue_session: continueFlag,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (cliState.selectedCli === "antigravity") {
        cliState.agyTurnCount += 1;
      }
      cliState.sessionId = data.session_id;
      cliState.running = true;
      syncControls();
      pollLoop(data.session_id);
    } catch (err) {
      appendSystemBanner("启动失败", err.message);
      showToast(`启动失败：${err.message}`);
    }
  }

  function initDrag() {
    const card = $("cliTermCard");
    const head = $("cliTermHead");
    if (!card || !head || head.dataset.dragBound) return;
    head.dataset.dragBound = "1";
    head.addEventListener("mousedown", (e) => {
      if (cliState.maximized || e.button !== 0 || e.target.closest("button, a, input, select")) return;
      e.preventDefault();
      const sx = e.clientX;
      const sy = e.clientY;
      const bx = cliState.dragX;
      const by = cliState.dragY;
      const rect = card.getBoundingClientRect();
      head.classList.add("is-dragging");
      const onMove = (ev) => {
        const dx = Math.max(-(rect.left - 24), Math.min(window.innerWidth - rect.right - 24, ev.clientX - sx));
        const dy = Math.max(-(rect.top - 12), Math.min(window.innerHeight - rect.top - 64, ev.clientY - sy));
        cliState.dragX = bx + dx;
        cliState.dragY = by + dy;
        card.style.transform = `translate3d(${cliState.dragX}px, ${cliState.dragY}px, 0)`;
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

  function openModal() {
    cliState.open = true;
    cliState.dragX = 0;
    cliState.dragY = 0;
    const card = $("cliTermCard");
    if (card) card.style.transform = "";
    initDrag();
    $("cliTermModal")?.classList.remove("hidden");
    $("cliTermToggleBtn")?.classList.add("active");
    detectClis(false);
    setTimeout(() => $("cliTermInput")?.focus(), 80);
  }

  function closeModal() {
    cliState.open = false;
    $("cliTermModal")?.classList.add("hidden");
    $("cliTermToggleBtn")?.classList.remove("active");
    stopSession(true);
  }

  function init() {
    $("cliTermToggleBtn")?.addEventListener("click", () => (cliState.open ? closeModal() : openModal()));
    $("openCliTermBtn")?.addEventListener("click", openModal);
    $("cliTermCloseBtn")?.addEventListener("click", closeModal);
    $("cliTermBackdrop")?.addEventListener("click", closeModal);
    $("cliTermDetectBtn")?.addEventListener("click", () => detectClis(false));
    $("cliTermMaxBtn")?.addEventListener("click", () => {
      cliState.maximized = !cliState.maximized;
      const card = $("cliTermCard");
      if (card) {
        card.classList.toggle("is-maximized", cliState.maximized);
        if (cliState.maximized) card.style.transform = "";
      }
      if ($("cliTermMaxBtn")) $("cliTermMaxBtn").textContent = cliState.maximized ? "还原" : "全屏";
    });
    $("cliTermCtrlCBtn")?.addEventListener("click", () => {
      if (cliState.sessionId && cliState.running) {
        appendOutputHtml(`<span style="color:#fbbf24;">^C\n</span>`);
        sendToSession("\x03");
      }
    });
    $("cliTermStopBtn")?.addEventListener("click", () => stopSession(false));
    $("cliTermClearBtn")?.addEventListener("click", () => {
      const outEl = $("cliTermOutput");
      if (outEl) outEl.innerHTML = "";
      cliState.agyTurnCount = 0;
    });

    const input = $("cliTermInput");
    input?.addEventListener("input", () => {
      input.style.height = "38px";
      const nextH = Math.min(120, Math.max(38, input.scrollHeight));
      input.style.height = `${nextH}px`;
      input.style.overflowY = input.scrollHeight > 120 ? "auto" : "hidden";
    });
    input?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleSubmit();
      }
    });
    $("cliTermSendBtn")?.addEventListener("click", handleSubmit);

    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "j") {
        e.preventDefault();
        if (cliState.open) closeModal();
        else openModal();
      } else if (e.key === "Escape" && cliState.open) {
        closeModal();
      }
    });
  }

  window.TailscaleCliTerminal = { openModal, closeModal, detectClis };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
