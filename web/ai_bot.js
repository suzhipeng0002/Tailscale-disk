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
      return;
    }
    const el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(window.__aiToastTimer);
    window.__aiToastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  // Lightweight, XSS-safe markdown renderer for assistant replies.
  function renderMarkdown(md) {
    const src = String(md || "").replace(/\r\n/g, "\n");
    const codeBlocks = [];
    let text = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      const langTag = lang ? `<span class="ai-code-lang">${escapeHtml(lang)}</span>` : "";
      codeBlocks.push(
        `<pre class="ai-code-block">${langTag}<code>${escapeHtml(code.replace(/\n$/, ""))}</code></pre>`
      );
      return `\u0000CODEBLOCK_${idx}\u0000`;
    });

    text = escapeHtml(text);
    text = text.replace(/`([^`\n]+)`/g, '<code class="ai-inline-code">$1</code>');
    text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/^### (.+)$/gm, '<div class="ai-h3">$1</div>');
    text = text.replace(/^## (.+)$/gm, '<div class="ai-h2">$1</div>');
    text = text.replace(/^[-*] (.+)$/gm, '<div class="ai-li">• $1</div>');
    text = text.replace(/^\d+\. (.+)$/gm, '<div class="ai-li">$&</div>');
    text = text.replace(/\n{2,}/g, '<div class="ai-para-gap"></div>');
    text = text.replace(/\n/g, "<br>");

    text = text.replace(/\u0000CODEBLOCK_(\d+)\u0000/g, (_, idx) => codeBlocks[Number(idx)] || "");
    return text;
  }

  function renderDiffHtml(diffText) {
    const lines = String(diffText || "").split("\n");
    return `<pre class="ai-diff-box">${lines
      .map((ln) => {
        const esc = escapeHtml(ln);
        if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="ai-diff-add">${esc}</span>`;
        if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="ai-diff-del">${esc}</span>`;
        if (ln.startsWith("@@")) return `<span class="ai-diff-hunk">${esc}</span>`;
        return `<span class="ai-diff-ctx">${esc}</span>`;
      })
      .join("\n")}</pre>`;
  }

  const aiState = {
    open: false,
    busy: false,
    attachContext: true,
    config: null,
    pendingPresetId: "",
    messages: [],
  };

  function getUiContext() {
    if (!aiState.attachContext) return null;
    const bridge = window.TailscaleDiskApp;
    if (bridge && typeof bridge.getAiContext === "function") {
      return bridge.getAiContext();
    }
    return null;
  }

  function updateContextBadge() {
    const bar = $("aiContextSummary");
    if (!bar) return;
    if (!aiState.attachContext) {
      bar.textContent = "已关闭界面上下文";
      return;
    }
    const ctx = getUiContext();
    if (!ctx) {
      bar.textContent = "全网设备视图";
      return;
    }
    const parts = [];
    if (ctx.device_name) parts.push(ctx.device_name);
    if (ctx.active_file_path) {
      parts.push(`文件：${ctx.active_file_path}`);
    } else if (ctx.root_id) {
      parts.push(`${ctx.root_id}${ctx.current_path ? `/${ctx.current_path}` : "/"}`);
    }
    bar.textContent = parts.length ? parts.join(" · ") : "全网设备视图";
  }

  function updateModelBadge() {
    const el = $("aiDrawerModelBadge");
    const configured = Boolean(aiState.config?.configured);
    if (el) {
      if (configured) {
        el.textContent = aiState.config.model || "已配置";
        el.className = "badge badge-ok";
      } else {
        el.textContent = "未配置";
        el.className = "badge badge-off";
      }
    }
    $("aiContextBar")?.classList.toggle("hidden", !configured);
    $("aiComposer")?.classList.toggle("hidden", !configured);
    $("aiDrawerClearBtn")?.classList.toggle("hidden", !configured || !aiState.messages.length);
  }

  async function fetchAiConfig(silent = true) {
    try {
      const res = await fetch("/api/ai/config", { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      aiState.config = data;
      updateModelBadge();
      return data;
    } catch (err) {
      if (!silent) showToast(`读取 AI 配置失败：${err.message}`);
      return null;
    }
  }

  // --- Settings Tab ("AI 助手") ---
  async function loadAiSettingsTab() {
    const body = $("aiSettingsBody");
    if (!body) return;
    body.innerHTML = `<div class="empty">正在读取 AI 助手配置…</div>`;
    const cfg = await fetchAiConfig(false);
    if (!cfg) {
      body.innerHTML = `<div class="empty">读取配置失败，请重试。</div>`;
      return;
    }
    renderAiSettingsTab(cfg);
  }

  const MODEL_CATALOG = {
    openai: ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1", "o4-mini", "o3-mini"],
    deepseek: ["deepseek-chat", "deepseek-reasoner"],
    gemini: ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
    ollama: ["qwen2.5:7b", "qwen2.5:14b", "qwen2.5-coder:7b", "deepseek-r1:8b", "llama3.1:8b"],
    custom: ["gpt-4o-mini", "deepseek-chat", "gemini-2.5-flash", "qwen2.5:7b"],
  };

  function detectPresetId(cfg) {
    const url = String(cfg.base_url || "").toLowerCase();
    if (cfg.provider === "gemini" || url.includes("generativelanguage.googleapis.com")) return "gemini";
    if (url.includes("deepseek.com")) return "deepseek";
    if (url.includes("11434") || url.includes("ollama")) return "ollama";
    if (url.includes("api.openai.com")) return "openai";
    return "custom";
  }

  function renderAiSettingsTab(cfg) {
    const body = $("aiSettingsBody");
    if (!body) return;
    const presets = cfg.presets || [];
    const initialPresetId = detectPresetId(cfg);
    const presetHtml = presets
      .map(
        (p) => `
        <button class="pill ${p.id === initialPresetId ? "active" : ""}" type="button" data-ai-preset="${escapeHtml(p.id)}"
          data-ai-provider="${escapeHtml(p.provider)}"
          data-ai-url="${escapeHtml(p.base_url)}"
          data-ai-model="${escapeHtml(p.model)}">${escapeHtml(p.label)}</button>`
      )
      .join("");

    body.innerHTML = `
      <div class="settings-section">
        <div class="settings-section-head">
          <div class="settings-section-title">
            <span>AI 模型服务配置</span>
            ${cfg.configured ? `<span class="badge badge-ok">已就绪 · ${escapeHtml(cfg.model)}</span>` : `<span class="badge badge-warn">尚未配置</span>`}
          </div>
          <button class="btn btn-secondary btn-sm" id="aiSettingsOpenChatBtn" type="button">打开 AI 助手</button>
        </div>
        <p class="settings-desc">支持 OpenAI、DeepSeek、Google Gemini、本地 Ollama 及任意 OpenAI 兼容接口。API Key 仅保存在本机 <code>config.json</code> 中。</p>

        <div class="ai-preset-row">
          <span class="ai-preset-label">快速预设：</span>
          <div class="filter-pills">${presetHtml}</div>
        </div>

        <div class="onboard-form-grid" style="margin-top:4px;">
          <label class="onboard-field">
            <span>接口协议</span>
            <select id="aiCfgProvider" class="select">
              <option value="openai" ${cfg.provider === "openai" ? "selected" : ""}>OpenAI 兼容协议</option>
              <option value="gemini" ${cfg.provider === "gemini" ? "selected" : ""}>Google Gemini 原生协议</option>
            </select>
          </label>
          <label class="onboard-field">
            <span>模型名称</span>
            <select id="aiCfgModelSelect" class="select"></select>
            <input id="aiCfgModelCustom" class="input hidden" style="margin-top:6px;" type="text" placeholder="输入自定义模型名称，如 claude-3-5-sonnet" value="${escapeHtml(cfg.model || "")}" autocomplete="off">
          </label>
        </div>

        <label class="onboard-field">
          <span>API Base URL</span>
          <input id="aiCfgBaseUrl" class="input" type="text" placeholder="https://api.openai.com/v1" value="${escapeHtml(cfg.base_url || "")}" autocomplete="off">
        </label>

        <label class="onboard-field">
          <span>API Key ${cfg.has_api_key ? `（已保存：${escapeHtml(cfg.api_key_masked)}，留空保持不变）` : "（本地 Ollama 可留空）"}</span>
          <div class="settings-row">
            <input id="aiCfgApiKey" class="input" style="flex:1;" type="password" placeholder="${cfg.has_api_key ? "留空保持现有密钥不变，输入新密钥将覆盖" : "sk-... 或 Gemini API Key"}" autocomplete="new-password">
            ${cfg.has_api_key ? `<button class="btn btn-secondary btn-sm" id="aiCfgClearKeyBtn" type="button">清除密钥</button>` : ""}
          </div>
        </label>

        <label class="onboard-update-chk" style="margin-top:4px;">
          <input id="aiCfgAllowWrite" type="checkbox" ${cfg.allow_write_actions !== false ? "checked" : ""}>
          <span>允许 AI 提议文件写入、整理、清缓存与节点启停操作（所有敏感操作均会弹出确认卡片，由你手动点击后才执行）</span>
        </label>

        <label class="onboard-field">
          <span>自定义系统提示词（可选）</span>
          <textarea id="aiCfgSysPrompt" class="input ai-sys-textarea" rows="2" placeholder="例如：优先用简洁表格展示结果，重点关注上海服务器的磁盘空间">${escapeHtml(cfg.system_prompt || "")}</textarea>
        </label>

        <div class="settings-row" style="justify-content:space-between;margin-top:4px;">
          <span class="onboard-tip" id="aiCfgTestResult"></span>
          <div style="display:flex;gap:8px;">
            <button class="btn btn-secondary btn-sm" id="aiCfgTestBtn" type="button">测试连接</button>
            <button class="btn btn-primary btn-sm" id="aiCfgSaveBtn" type="button">保存配置</button>
          </div>
        </div>
      </div>
    `;

    const modelSel = $("aiCfgModelSelect");
    const modelCustom = $("aiCfgModelCustom");

    function populateModelOptions(presetId, preferredModel = "") {
      if (!modelSel || !modelCustom) return;
      const list = MODEL_CATALOG[presetId] || MODEL_CATALOG.custom;
      const target = String(preferredModel || "").trim();
      const opts = list
        .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
        .join("");
      modelSel.innerHTML = `${opts}<option value="__custom__">自定义模型名称…</option>`;
      if (target && list.includes(target)) {
        modelSel.value = target;
        modelCustom.classList.add("hidden");
        modelCustom.value = target;
      } else if (target) {
        modelSel.value = "__custom__";
        modelCustom.classList.remove("hidden");
        modelCustom.value = target;
      } else {
        modelSel.value = list[0] || "__custom__";
        modelCustom.classList.toggle("hidden", modelSel.value !== "__custom__");
        modelCustom.value = list[0] || "";
      }
    }

    populateModelOptions(initialPresetId, cfg.model || "");

    modelSel?.addEventListener("change", () => {
      if (!modelCustom) return;
      if (modelSel.value === "__custom__") {
        modelCustom.classList.remove("hidden");
        modelCustom.focus();
      } else {
        modelCustom.classList.add("hidden");
        modelCustom.value = modelSel.value;
      }
    });

    body.querySelectorAll("[data-ai-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const presetId = btn.getAttribute("data-ai-preset") || "custom";
        const provider = btn.getAttribute("data-ai-provider") || "openai";
        const url = btn.getAttribute("data-ai-url") || "";
        const model = btn.getAttribute("data-ai-model") || "";
        if ($("aiCfgProvider")) $("aiCfgProvider").value = provider;
        if ($("aiCfgBaseUrl")) $("aiCfgBaseUrl").value = url;
        populateModelOptions(presetId, model);
        body.querySelectorAll("[data-ai-preset]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
      });
    });

    if (aiState.pendingPresetId) {
      const targetPreset = body.querySelector(`[data-ai-preset="${CSS.escape(aiState.pendingPresetId)}"]`);
      aiState.pendingPresetId = "";
      if (targetPreset) targetPreset.click();
    }

    const collectPayload = (clearKey = false) => {
      const selectedModel =
        modelSel && modelSel.value !== "__custom__"
          ? modelSel.value
          : (modelCustom?.value || "").trim();
      return {
        provider: $("aiCfgProvider")?.value || "openai",
        base_url: ($("aiCfgBaseUrl")?.value || "").trim(),
        model: selectedModel.trim(),
        api_key: ($("aiCfgApiKey")?.value || "").trim(),
        clear_api_key: clearKey,
        allow_write_actions: Boolean($("aiCfgAllowWrite")?.checked),
        system_prompt: ($("aiCfgSysPrompt")?.value || "").trim(),
      };
    };

    $("aiCfgSaveBtn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await fetch("/api/ai/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(collectPayload(false)),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        aiState.config = out;
        updateModelBadge();
        showToast(out.message || "AI 助手配置已保存");
        renderAiSettingsTab(out);
      } catch (err) {
        showToast(`保存失败：${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });

    $("aiCfgClearKeyBtn")?.addEventListener("click", async () => {
      if (!window.confirm("确认清除已保存的 API Key？")) return;
      try {
        const res = await fetch("/api/ai/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(collectPayload(true)),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        aiState.config = out;
        updateModelBadge();
        showToast("已清除 API Key");
        renderAiSettingsTab(out);
      } catch (err) {
        showToast(`操作失败：${err.message}`);
      }
    });

    $("aiCfgTestBtn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("aiCfgTestResult");
      btn.disabled = true;
      if (resEl) resEl.textContent = "正在测试模型连接…";
      try {
        const res = await fetch("/api/ai/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(collectPayload(false)),
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
        if (resEl) resEl.innerHTML = `<span style="color:#4ade80;">✓ ${escapeHtml(out.message)}</span>`;
        showToast(out.message || "连接成功");
      } catch (err) {
        if (resEl) resEl.innerHTML = `<span style="color:#f87171;">✗ ${escapeHtml(err.message)}</span>`;
      } finally {
        btn.disabled = false;
      }
    });

    $("aiSettingsOpenChatBtn")?.addEventListener("click", () => {
      window.TailscaleDiskApp?.closeSettingsModal?.();
      openDrawer();
    });
  }

  // --- Chat Drawer ---
  function renderMessages() {
    const list = $("aiChatList");
    if (!list) return;
    updateModelBadge();

    if (!aiState.config || !aiState.config.configured) {
      const presets = (aiState.config && aiState.config.presets) || [
        { id: "openai", label: "OpenAI" },
        { id: "deepseek", label: "DeepSeek" },
        { id: "gemini", label: "Google Gemini" },
        { id: "ollama", label: "本地 Ollama" },
      ];
      const providerChips = presets
        .filter((p) => p.id !== "custom")
        .map(
          (p) =>
            `<button class="ai-setup-provider" type="button" data-ai-setup-preset="${escapeHtml(p.id)}">${escapeHtml(p.label)}</button>`
        )
        .join("");

      list.innerHTML = `
        <div class="ai-setup-view">
          <div class="ai-setup-hero">
            <div class="ai-empty-icon">✦</div>
            <div class="ai-setup-title">启用内置 AI 助手</div>
            <div class="ai-setup-sub">接入你的大模型 API 或本地 Ollama，即可在网盘内完成跨设备代码检索与局部修改、运行测试、大文件分析与批量整理。</div>
          </div>

          <div class="ai-setup-features">
            <div class="ai-setup-feat">
              <span class="ai-setup-feat-dot is-blue"></span>
              <div>
                <strong>完整编程闭环（Coding Agent）</strong>
                <span>Grep 代码搜索、分段读大文件、Git Diff 审查、红绿 Diff 局部改代码与命令执行</span>
              </div>
            </div>
            <div class="ai-setup-feat">
              <span class="ai-setup-feat-dot is-green"></span>
              <div>
                <strong>跨设备进阶文件管家</strong>
                <span>空间体积分析、批量归类重命名、跨节点复制传输与 ZIP 打包解压</span>
              </div>
            </div>
            <div class="ai-setup-feat">
              <span class="ai-setup-feat-dot is-purple"></span>
              <div>
                <strong>安全确认 · 隐私仅存本机</strong>
                <span>写文件、改代码、跑命令均需你点击确认；API Key 仅保存在本机</span>
              </div>
            </div>
          </div>

          <div class="ai-setup-providers-wrap">
            <div class="ai-setup-providers-label">选择模型快速开始</div>
            <div class="ai-setup-providers">${providerChips}</div>
          </div>

          <button class="btn btn-primary ai-setup-cta" id="aiEmptyGoConfigBtn" type="button">前往配置 API</button>
        </div>
      `;

      $("aiEmptyGoConfigBtn")?.addEventListener("click", () => {
        window.TailscaleDiskApp?.openSettingsModal?.("ai");
      });
      list.querySelectorAll("[data-ai-setup-preset]").forEach((btn) => {
        btn.addEventListener("click", () => {
          aiState.pendingPresetId = btn.getAttribute("data-ai-setup-preset") || "";
          window.TailscaleDiskApp?.openSettingsModal?.("ai");
        });
      });
      return;
    }

    if (!aiState.messages.length) {
      list.innerHTML = `
        <div class="ai-empty-state">
          <div class="ai-empty-icon">✦</div>
          <div class="ai-empty-title">有什么我可以帮你的？</div>
          <div class="ai-empty-sub">已连接 <strong>${escapeHtml(aiState.config.model || "AI 模型")}</strong>，支持自动读取当前浏览的设备、目录与打开的文件。</div>
          <div class="ai-quick-prompts">
            <button class="ai-prompt-chip" type="button" data-ai-prompt="查看当前项目的 Git 修改状态并帮我 review 一下改动">审查当前项目的 Git 改动</button>
            <button class="ai-prompt-chip" type="button" data-ai-prompt="分析当前目录的磁盘空间占用，找出体积最大的文件夹和大文件">分析当前目录体积与大文件</button>
            <button class="ai-prompt-chip" type="button" data-ai-prompt="查看所有节点的在线状态和剩余磁盘空间">查看全网节点状态与剩余空间</button>
            <button class="ai-prompt-chip" type="button" data-ai-prompt="总结一下我当前打开的文件的核心内容并指出可优化点">解读当前打开的代码/文件</button>
          </div>
        </div>
      `;
      list.querySelectorAll("[data-ai-prompt]").forEach((btn) => {
        btn.addEventListener("click", () => {
          sendMessage(btn.getAttribute("data-ai-prompt") || "");
        });
      });
      return;
    }

    const html = aiState.messages
      .map((msg, msgIdx) => {
        if (msg.role === "user") {
          return `
            <div class="ai-msg is-user">
              <div class="ai-bubble">${escapeHtml(msg.content).replace(/\n/g, "<br>")}</div>
            </div>`;
        }
        const traceHtml =
          msg.tool_trace && msg.tool_trace.length
            ? `<div class="ai-tool-trace">
                 ${msg.tool_trace
                   .map(
                     (t) =>
                       `<span class="ai-tool-pill ${t.ok ? "is-ok" : "is-err"}" title="${escapeHtml(JSON.stringify(t.arguments || {}))}">${t.ok ? "✓" : "!"} ${escapeHtml(t.name)}</span>`
                   )
                   .join("")}
               </div>`
            : "";

        const actionsHtml =
          msg.pending_actions && msg.pending_actions.length
            ? `<div class="ai-actions-wrap">
                 ${msg.pending_actions
                   .map((act, actIdx) => {
                     const status = act._status || "pending";
                     const previewHtml = [
                       act.preview_diff ? renderDiffHtml(act.preview_diff) : "",
                       act.preview_cmd
                         ? `<pre class="ai-cmd-preview"><code>$ ${escapeHtml(act.preview_cmd)}</code></pre>`
                         : "",
                       act.preview_list && act.preview_list.length
                         ? `<div class="ai-batch-preview">${act.preview_list.map((ln) => `<div>${escapeHtml(ln)}</div>`).join("")}</div>`
                         : "",
                     ].join("");

                     const outputHtml =
                       act._output
                         ? `<details class="ai-exec-output" ${act._status === "error" ? "open" : ""}>
                              <summary>查看执行输出</summary>
                              <pre><code>${escapeHtml(act._output)}</code></pre>
                            </details>`
                         : "";

                     const statusHtml =
                       status === "done"
                         ? `<div class="ai-action-done-row">
                              <span class="badge badge-ok">已执行 · ${escapeHtml(act._result || "完成")}</span>
                              ${!act._continued ? `<button class="btn btn-secondary btn-sm" type="button" data-ai-continue="${msgIdx}:${actIdx}">发给 AI 继续</button>` : ""}
                            </div>`
                         : status === "cancelled"
                         ? `<span class="badge badge-off">已取消</span>`
                         : status === "running"
                         ? `<span class="badge badge-info">执行中…</span>`
                         : status === "error"
                         ? `<div class="ai-action-done-row">
                              <span class="badge badge-warn">失败：${escapeHtml(act._result || "")}</span>
                              ${!act._continued ? `<button class="btn btn-primary btn-sm" type="button" data-ai-continue="${msgIdx}:${actIdx}">发给 AI 排查</button>` : ""}
                            </div>`
                         : `<div class="ai-action-btns">
                              <button class="btn ${act.risk === "danger" ? "btn-danger" : "btn-primary"} btn-sm" type="button" data-ai-exec="${msgIdx}:${actIdx}">确认执行</button>
                              <button class="btn btn-secondary btn-sm" type="button" data-ai-cancel="${msgIdx}:${actIdx}">取消</button>
                            </div>`;
                     return `
                       <div class="ai-action-card ${act.risk === "danger" ? "is-danger" : ""}">
                         <div class="ai-action-head">
                           <span class="ai-action-title">${escapeHtml(act.title || act.name)}</span>
                           ${act.risk === "danger" ? `<span class="badge badge-warn">高危确认</span>` : `<span class="badge badge-info">需确认</span>`}
                         </div>
                         <div class="ai-action-summary">${escapeHtml(act.summary || "")}</div>
                         ${previewHtml}
                         ${outputHtml}
                         <div class="ai-action-foot">${statusHtml}</div>
                       </div>`;
                   })
                   .join("")}
               </div>`
            : "";

        const uiCmdsHtml =
          msg.ui_commands && msg.ui_commands.length
            ? `<div class="ai-tool-trace" style="margin-top:8px;margin-bottom:0;">
                 ${msg.ui_commands
                   .map(
                     (c, cIdx) =>
                       `<button class="btn btn-secondary btn-sm" type="button" data-ai-uicmd="${msgIdx}:${cIdx}">打开 ${escapeHtml(c.item?.name || c.path || c.root_id)}</button>`
                   )
                   .join("")}
               </div>`
            : "";

        return `
          <div class="ai-msg is-assistant">
            <div class="ai-bubble">
              ${traceHtml}
              <div class="ai-md">${renderMarkdown(msg.content)}</div>
              ${uiCmdsHtml}
              ${actionsHtml}
            </div>
          </div>`;
      })
      .join("");

    const typingHtml = aiState.busy
      ? `<div class="ai-msg is-assistant"><div class="ai-bubble ai-typing"><span></span><span></span><span></span></div></div>`
      : "";

    list.innerHTML = html + typingHtml;
    list.scrollTop = list.scrollHeight;

    list.querySelectorAll("[data-ai-uicmd]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [mIdx, cIdx] = (btn.getAttribute("data-ai-uicmd") || "").split(":").map(Number);
        const cmd = aiState.messages[mIdx]?.ui_commands?.[cIdx];
        if (cmd) window.TailscaleDiskApp?.openFromAi?.(cmd);
      });
    });
    list.querySelectorAll("[data-ai-exec]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [mIdx, aIdx] = (btn.getAttribute("data-ai-exec") || "").split(":").map(Number);
        executePendingAction(mIdx, aIdx);
      });
    });
    list.querySelectorAll("[data-ai-cancel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [mIdx, aIdx] = (btn.getAttribute("data-ai-cancel") || "").split(":").map(Number);
        const act = aiState.messages[mIdx]?.pending_actions?.[aIdx];
        if (act) {
          act._status = "cancelled";
          renderMessages();
        }
      });
    });
    list.querySelectorAll("[data-ai-continue]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [mIdx, aIdx] = (btn.getAttribute("data-ai-continue") || "").split(":").map(Number);
        const act = aiState.messages[mIdx]?.pending_actions?.[aIdx];
        if (!act || aiState.busy) return;
        act._continued = true;
        const summary = `我已执行操作「${act.title || act.name}」，结果：${act._status === "done" ? "成功" : "失败"}（${act._result || ""}）` +
          (act._output ? `\n\n输出如下：\n\`\`\`\n${act._output.slice(0, 4000)}\n\`\`\`` : "") +
          "\n请根据上述结果继续。";
        sendMessage(summary);
      });
    });
  }

  async function executePendingAction(msgIdx, actIdx) {
    const act = aiState.messages[msgIdx]?.pending_actions?.[actIdx];
    if (!act || act._status === "running" || act._status === "done") return;
    act._status = "running";
    renderMessages();
    try {
      const res = await fetch("/api/ai/execute-action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: act.name, arguments: act.arguments || {} }),
      });
      const out = await res.json();
      if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
      const detail = out.detail || {};
      const outParts = [];
      if (detail.stdout) outParts.push(detail.stdout);
      if (detail.stderr) outParts.push(`[stderr]\n${detail.stderr}`);
      if (detail.errors && detail.errors.length) outParts.push(detail.errors.join("\n"));
      act._output = outParts.join("\n").trim();
      act._status = out.ok === false ? "error" : "done";
      act._result = out.message || (act._status === "done" ? "执行成功" : "执行失败");
      showToast(act._result);
      window.TailscaleDiskApp?.refreshAfterAiAction?.(act.name);
    } catch (err) {
      act._status = "error";
      act._result = err.message;
      showToast(`执行失败：${err.message}`);
    }
    renderMessages();
  }

  async function sendMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || aiState.busy) return;
    if (!aiState.config) await fetchAiConfig(true);
    if (!aiState.config || !aiState.config.configured) {
      showToast("请先配置 AI 模型 API");
      window.TailscaleDiskApp?.openSettingsModal?.("ai");
      return;
    }

    aiState.messages.push({ role: "user", content: text });
    aiState.busy = true;
    const input = $("aiChatInput");
    if (input) {
      input.value = "";
      input.style.height = "38px";
      input.style.overflowY = "hidden";
    }
    if ($("aiSendBtn")) $("aiSendBtn").disabled = true;
    renderMessages();

    try {
      const historyPayload = aiState.messages
        .filter((m) => m.role === "user" || m.role === "assistant")
        .map((m) => ({ role: m.role, content: m.content }));
      const res = await fetch("/api/ai/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          messages: historyPayload,
          context: getUiContext(),
        }),
      });
      const out = await res.json();
      if (!res.ok) throw new Error(out.error || `HTTP ${res.status}`);
      const uiCommands = out.ui_commands || [];
      aiState.messages.push({
        role: "assistant",
        content: out.reply || "",
        tool_trace: out.tool_trace || [],
        pending_actions: out.pending_actions || [],
        ui_commands: uiCommands,
        model: out.model || "",
      });
      for (const cmd of uiCommands) {
        window.TailscaleDiskApp?.openFromAi?.(cmd);
      }
    } catch (err) {
      aiState.messages.push({
        role: "assistant",
        content: `请求失败：${err.message}`,
      });
    } finally {
      aiState.busy = false;
      if ($("aiSendBtn")) $("aiSendBtn").disabled = false;
      renderMessages();
      $("aiChatInput")?.focus();
    }
  }

  function openDrawer() {
    aiState.open = true;
    $("aiDrawer")?.classList.remove("hidden");
    $("aiBotToggleBtn")?.classList.add("active");
    updateContextBadge();
    fetchAiConfig(true).then(() => renderMessages());
    setTimeout(() => $("aiChatInput")?.focus(), 80);
  }

  function closeDrawer() {
    aiState.open = false;
    $("aiDrawer")?.classList.add("hidden");
    $("aiBotToggleBtn")?.classList.remove("active");
  }

  function toggleDrawer() {
    if (aiState.open) closeDrawer();
    else openDrawer();
  }

  function init() {
    $("aiBotToggleBtn")?.addEventListener("click", toggleDrawer);
    $("aiDrawerCloseBtn")?.addEventListener("click", closeDrawer);
    $("aiDrawerConfigBtn")?.addEventListener("click", () => {
      window.TailscaleDiskApp?.openSettingsModal?.("ai");
    });
    $("aiDrawerClearBtn")?.addEventListener("click", () => {
      if (!aiState.messages.length) return;
      aiState.messages = [];
      renderMessages();
    });
    $("aiAttachCtxChk")?.addEventListener("change", (e) => {
      aiState.attachContext = Boolean(e.currentTarget.checked);
      updateContextBadge();
    });

    const input = $("aiChatInput");
    input?.addEventListener("input", () => {
      input.style.height = "38px";
      const nextH = Math.min(130, Math.max(38, input.scrollHeight));
      input.style.height = `${nextH}px`;
      input.style.overflowY = input.scrollHeight > 130 ? "auto" : "hidden";
    });
    input?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage(input.value);
      }
    });
    $("aiSendBtn")?.addEventListener("click", () => {
      sendMessage($("aiChatInput")?.value || "");
    });

    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "j") {
        e.preventDefault();
        toggleDrawer();
      } else if (e.key === "Escape" && aiState.open) {
        closeDrawer();
      }
    });

    fetchAiConfig(true);
  }

  window.TailscaleAiBot = {
    openDrawer,
    closeDrawer,
    toggleDrawer,
    loadAiSettingsTab,
    updateContextBadge,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
