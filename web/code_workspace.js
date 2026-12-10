(() => {
  // Lightweight built-in Code Workspace: left expandable tree + right tabs, syntax highlight,
  // cross-file Cmd+Click definition jump, and Cmd+S editing — zero external IDE dependencies.
  const ws = {
    rootId: "",
    projectPath: "",
    showHidden: false,
    treeCache: new Map(), // dirPath -> items[]
    expanded: new Set(),
    tabs: [], // { path, name, ext, content, savedContent, isEdit, mdRendered, isImage, isPdf }
    activePath: "",
    highlightLine: 0,
    helpers: null,
    termOpen: false,
    terms: [], // { id, name, sessionId, cwd, shortDir, blocks, history, histIdx, alive }
    activeTermId: "",
    termSeq: 0,
    termPollTimer: null,
    sideTab: "files", // "files" | "git"
    gitStatus: null,
    gitBusy: false,
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  const KEYWORDS = new Set([
    "def", "class", "return", "import", "from", "as", "if", "elif", "else", "for", "while",
    "try", "except", "finally", "with", "pass", "break", "continue", "async", "await", "yield",
    "True", "False", "None", "lambda", "in", "not", "and", "or", "is", "global", "nonlocal",
    "function", "const", "let", "var", "export", "default", "new", "this", "typeof", "throw",
    "catch", "switch", "case", "true", "false", "null", "undefined", "interface", "type",
    "func", "struct", "enum", "protocol", "private", "public", "final", "override", "guard",
    "package", "go", "defer", "chan", "select", "range", "struct", "impl", "fn", "pub", "mut",
  ]);

  const HASH_COMMENT_EXTS = new Set(["py", "rb", "sh", "zsh", "bash", "yaml", "yml", "toml"]);

  function highlightCodeLine(line, ext) {
    // Language-aware single-pass tokenizer for comments, strings, numbers, keywords, and clickable identifiers.
    const tokens = [];
    const pat = HASH_COMMENT_EXTS.has(ext)
      ? /(#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g
      : ext === "sql"
      ? /(--.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g
      : /(\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;
    let last = 0;
    let m;
    while ((m = pat.exec(line)) !== null) {
      if (m.index > last) tokens.push(esc(line.slice(last, m.index)));
      const tok = m[0];
      if (
        (tok.startsWith("//") && !HASH_COMMENT_EXTS.has(ext) && ext !== "sql") ||
        (tok.startsWith("#") && HASH_COMMENT_EXTS.has(ext)) ||
        (tok.startsWith("--") && ext === "sql")
      ) {
        tokens.push(`<span class="tok-com">${esc(tok)}</span>`);
      } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith("`")) {
        tokens.push(`<span class="tok-str">${esc(tok)}</span>`);
      } else if (/^\d/.test(tok)) {
        tokens.push(`<span class="tok-num">${esc(tok)}</span>`);
      } else {
        const prefixMatch = line.slice(0, m.index).match(/((?:[A-Za-z_][A-Za-z0-9_]*(?:\?\.|\.|::|->))+)$/);
        const fullQual = prefixMatch ? prefixMatch[1] + tok : "";
        const qualAttr = fullQual ? ` data-qual="${esc(fullQual)}"` : "";
        if (KEYWORDS.has(tok) && !prefixMatch) {
          tokens.push(`<span class="tok-kw" data-sym="${esc(tok)}" title="⌘+点击查看 ${esc(tok)} 内置定义">${esc(tok)}</span>`);
        } else {
          const nextChar = line[pat.lastIndex];
          const cls = KEYWORDS.has(tok) ? "tok-kw" : nextChar === "(" ? "tok-fn" : "tok-id";
          tokens.push(`<span class="${cls}" data-sym="${esc(tok)}"${qualAttr} title="⌘+点击跳转到 ${esc(fullQual || tok)} 定义">${esc(tok)}</span>`);
        }
      }
      last = pat.lastIndex;
    }
    if (last < line.length) tokens.push(esc(line.slice(last)));
    return tokens.join("") || " ";
  }

  function renderInlineMd(raw) {
    let s = esc(raw);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img src="$2" alt="$1">');
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
    s = s.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
    return s;
  }

  function renderMarkdown(mdText) {
    const lines = String(mdText || "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block ```lang
      const fence = line.match(/^```(\w*)\s*$/);
      if (fence) {
        const lang = (fence[1] || "").toLowerCase();
        const codeLines = [];
        i += 1;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) {
          codeLines.push(lines[i]);
          i += 1;
        }
        i += 1;
        const highlighted = codeLines.map((ln) => highlightCodeLine(ln, lang)).join("\n");
        out.push(`<pre><code>${highlighted}</code></pre>`);
        continue;
      }

      // Headings
      const h = line.match(/^(#{1,4})\s+(.+)$/);
      if (h) {
        const lvl = h[1].length;
        out.push(`<h${lvl}>${renderInlineMd(h[2].trim())}</h${lvl}>`);
        i += 1;
        continue;
      }

      // Horizontal rule
      if (/^(\s*[-*_]\s*){3,}$/.test(line)) {
        out.push("<hr>");
        i += 1;
        continue;
      }

      // Blockquote
      if (/^>\s?/.test(line)) {
        const qLines = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^>\s?/, ""));
          i += 1;
        }
        out.push(`<blockquote>${qLines.map(renderInlineMd).join("<br>")}</blockquote>`);
        continue;
      }

      // Markdown table
      if (line.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        const splitRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        const headers = splitRow(line);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") {
          bodyRows.push(splitRow(lines[i]));
          i += 1;
        }
        const ths = headers.map((c) => `<th>${renderInlineMd(c)}</th>`).join("");
        const trs = bodyRows.map((r) => `<tr>${r.map((c) => `<td>${renderInlineMd(c)}</td>`).join("")}</tr>`).join("");
        out.push(`<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`);
        continue;
      }

      // Unordered list
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(`<li>${renderInlineMd(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
          i += 1;
        }
        out.push(`<ul>${items.join("")}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(`<li>${renderInlineMd(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
          i += 1;
        }
        out.push(`<ol>${items.join("")}</ol>`);
        continue;
      }

      if (!line.trim()) {
        i += 1;
        continue;
      }

      // Paragraph
      const pLines = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,4}\s|```|>\s?|\s*[-*+]\s+|\s*\d+\.\s+|(\s*[-*_]\s*){3,}$)/.test(lines[i])
      ) {
        pLines.push(renderInlineMd(lines[i]));
        i += 1;
      }
      out.push(`<p>${pLines.join("<br>")}</p>`);
    }

    return `<div class="md-preview">${out.join("")}</div>`;
  }

  async function fetchDir(relPath) {
    const url = `/api/files?root=${encodeURIComponent(ws.rootId)}&path=${encodeURIComponent(relPath)}&show_hidden=${ws.showHidden ? "1" : "0"}`;
    const res = await fetch(url, { cache: "no-store" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    ws.treeCache.set(relPath, data.items || []);
    return data.items || [];
  }

  function renderTree() {
    const treeEl = $("ideTree");
    const filter = ($("ideTreeFilter").value || "").trim().toLowerCase();
    const rows = [];

    function walk(dirPath, depth) {
      const items = ws.treeCache.get(dirPath) || [];
      for (const item of items) {
        const matches = !filter || item.name.toLowerCase().includes(filter);
        const isOpen = ws.expanded.has(item.path);
        if (matches || (item.is_dir && isOpen)) {
          const pad = 8 + depth * 14;
          const ico = ws.helpers?.getFileSvg ? ws.helpers.getFileSvg(item) : "";
          const caret = item.is_dir ? (isOpen ? "▾" : "▸") : "";
          const activeCls = ws.activePath === item.path ? "active" : "";
          rows.push(`
            <div class="tree-row ${activeCls}" style="padding-left:${pad}px" data-tree-path="${esc(item.path)}" data-tree-dir="${item.is_dir ? "1" : "0"}" title="${esc(item.path)}">
              <span class="tree-caret">${caret}</span>
              <span class="tree-ico">${ico}</span>
              <span>${esc(item.name)}</span>
            </div>`);
        }
        if (item.is_dir && isOpen) {
          walk(item.path, depth + 1);
        }
      }
    }

    walk(ws.projectPath, 0);
    treeEl.innerHTML = rows.length ? rows.join("") : `<div class="empty">目录为空</div>`;
    treeEl.querySelectorAll(".tree-row").forEach((row) => {
      row.addEventListener("click", async () => {
        const p = row.getAttribute("data-tree-path") || "";
        const isDir = row.getAttribute("data-tree-dir") === "1";
        if (isDir) {
          if (ws.expanded.has(p)) {
            ws.expanded.delete(p);
          } else {
            ws.expanded.add(p);
            if (!ws.treeCache.has(p)) {
              try { await fetchDir(p); } catch {}
            }
          }
          renderTree();
        } else {
          await openFileTab(p, 0);
        }
      });
    });
  }

  const VIDEO_EXTS = new Set(["mp4", "mov", "m4v", "webm", "mkv", "avi", "flv", "ts", "mts", "wmv"]);
  const OFFICE_EXTS = new Set(["docx", "doc", "rtf", "odt", "xlsx", "xls", "pptx", "ppt"]);
  const AUDIO_EXTS = new Set(["mp3", "wav", "m4a", "flac", "aac", "ogg"]);

  async function openFileTab(relPath, targetLine = 0) {
    const name = relPath.split("/").pop() || relPath;
    const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";

    if (VIDEO_EXTS.has(ext) && window.TailscaleMediaTools?.openVideo) {
      const parentDir = relPath.includes("/") ? relPath.slice(0, relPath.lastIndexOf("/")) : "";
      const siblings = (ws.treeCache.get(parentDir) || []).filter(
        (i) => !i.is_dir && VIDEO_EXTS.has((i.name.split(".").pop() || "").toLowerCase())
      );
      const item = siblings.find((i) => i.path === relPath) || { path: relPath, name, category: "video" };
      window.TailscaleMediaTools.openVideo({
        rootId: ws.rootId,
        item,
        playlist: siblings.length ? siblings : [item],
        helpers: ws.helpers,
      });
      return;
    }

    if ((OFFICE_EXTS.has(ext) || AUDIO_EXTS.has(ext)) && window.TailscaleMediaTools?.openDocViewer) {
      window.TailscaleMediaTools.openDocViewer({
        rootId: ws.rootId,
        item: { path: relPath, name, mime: AUDIO_EXTS.has(ext) ? `audio/${ext}` : "" },
      });
      return;
    }

    let tab = ws.tabs.find((t) => t.path === relPath);
    if (!tab) {
      const isImage = ["png", "jpg", "jpeg", "gif", "webp", "svg", "heic"].includes(ext);
      const isPdf = ext === "pdf";
      let content = "";
      if (!isImage && !isPdf) {
        const url = `/api/download?root=${encodeURIComponent(ws.rootId)}&path=${encodeURIComponent(relPath)}&inline=1`;
        const res = await fetch(url, { cache: "no-store" });
        if (!res.ok) {
          ws.helpers?.showToast(`打开失败: HTTP ${res.status}`);
          return;
        }
        content = await res.text();
        if (content.length > 400000) content = content.slice(0, 400000) + "\n// ... 文件过大，已截断显示";
      }
      const isMd = ext === "md" || ext === "markdown";
      tab = { path: relPath, name, ext, content, savedContent: content, isEdit: false, mdRendered: isMd, isImage, isPdf };
      ws.tabs.push(tab);
    }
    ws.activePath = tab.path;
    ws.highlightLine = targetLine;
    renderTree();
    renderTabs();
    renderEditor();
  }

  let dragTabPath = null;

  function renderTabs() {
    const el = $("ideTabs");
    el.innerHTML = ws.tabs
      .map((t) => {
        const dirty = !t.isImage && !t.isPdf && t.content !== t.savedContent;
        const fakeItem = {
          name: t.name,
          is_dir: false,
          category: t.isImage ? "image" : t.isPdf ? "doc" : "doc",
        };
        const ico = ws.helpers?.getFileSvg ? ws.helpers.getFileSvg(fakeItem) : "";
        return `
          <div class="ide-tab ${t.path === ws.activePath ? "active" : ""}" draggable="true" data-tab="${esc(t.path)}" title="${esc(t.path)}">
            <span class="ide-tab-ico">${ico}</span>
            <span>${esc(t.name)}</span>
            ${dirty ? `<span class="ide-tab-dirty" title="未保存"></span>` : ""}
            <button class="ide-tab-close" type="button" data-close-tab="${esc(t.path)}" title="关闭标签">×</button>
          </div>`;
      })
      .join("");

    const closeTab = (p) => {
      const idx = ws.tabs.findIndex((t) => t.path === p);
      if (idx >= 0) ws.tabs.splice(idx, 1);
      if (ws.activePath === p) {
        ws.activePath = ws.tabs[Math.max(0, idx - 1)]?.path || "";
      }
      renderTree();
      renderTabs();
      renderEditor();
    };

    el.querySelectorAll("[data-tab]").forEach((div) => {
      const tabPath = div.getAttribute("data-tab") || "";

      div.addEventListener("click", (e) => {
        if (e.target.closest("[data-close-tab]")) return;
        ws.activePath = tabPath;
        ws.highlightLine = 0;
        renderTree();
        renderTabs();
        renderEditor();
      });

      // Middle-click to close tab like VS Code / browsers
      div.addEventListener("auxclick", (e) => {
        if (e.button === 1) {
          e.preventDefault();
          closeTab(tabPath);
        }
      });

      // Drag-and-drop tab reordering
      div.addEventListener("dragstart", (e) => {
        dragTabPath = tabPath;
        div.classList.add("dragging");
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", tabPath);
      });

      div.addEventListener("dragend", () => {
        dragTabPath = null;
        el.querySelectorAll(".ide-tab").forEach((t) => t.classList.remove("dragging", "drop-before", "drop-after"));
      });

      div.addEventListener("dragover", (e) => {
        if (!dragTabPath || dragTabPath === tabPath) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        const rect = div.getBoundingClientRect();
        const isBefore = e.clientX < rect.left + rect.width / 2;
        div.classList.toggle("drop-before", isBefore);
        div.classList.toggle("drop-after", !isBefore);
      });

      div.addEventListener("dragleave", () => {
        div.classList.remove("drop-before", "drop-after");
      });

      div.addEventListener("drop", (e) => {
        e.preventDefault();
        const fromPath = dragTabPath || e.dataTransfer.getData("text/plain");
        if (!fromPath || fromPath === tabPath) return;
        const fromIdx = ws.tabs.findIndex((t) => t.path === fromPath);
        let toIdx = ws.tabs.findIndex((t) => t.path === tabPath);
        if (fromIdx < 0 || toIdx < 0) return;

        const rect = div.getBoundingClientRect();
        const insertAfter = e.clientX >= rect.left + rect.width / 2;
        const [moved] = ws.tabs.splice(fromIdx, 1);
        toIdx = ws.tabs.findIndex((t) => t.path === tabPath);
        ws.tabs.splice(insertAfter ? toIdx + 1 : toIdx, 0, moved);
        renderTabs();
      });
    });

    el.querySelectorAll("[data-close-tab]").forEach((btn) => {
      btn.addEventListener("click", () => closeTab(btn.getAttribute("data-close-tab")));
    });
  }

  function renderEditor() {
    const contentEl = $("ideContent");
    const mdBtn = $("ideMdToggleBtn");
    const editBtn = $("ideEditToggleBtn");
    const saveBtn = $("ideSaveBtn");
    const tab = ws.tabs.find((t) => t.path === ws.activePath);

    if (!tab) {
      mdBtn.classList.add("hidden");
      editBtn.classList.add("hidden");
      saveBtn.classList.add("hidden");
      contentEl.innerHTML = `<div class="empty">从左侧项目目录选择一个文件开始查看或编辑</div>`;
      return;
    }

    if (tab.isImage || tab.isPdf) {
      mdBtn.classList.add("hidden");
      editBtn.classList.add("hidden");
      saveBtn.classList.add("hidden");
      const url = `/api/download?root=${encodeURIComponent(ws.rootId)}&path=${encodeURIComponent(tab.path)}&inline=1`;
      contentEl.innerHTML = tab.isImage
        ? `<div style="padding:20px;text-align:center"><img src="${url}" style="max-width:100%;max-height:78vh;border-radius:8px"></div>`
        : `<iframe src="${url}" style="width:100%;height:100%;border:none;background:#fff"></iframe>`;
      return;
    }

    const isMd = tab.ext === "md" || tab.ext === "markdown";
    mdBtn.classList.toggle("hidden", !isMd || tab.isEdit || Boolean(tab.readOnly));
    if (isMd && !tab.isEdit) {
      mdBtn.textContent = tab.mdRendered ? "查看源码" : "渲染预览";
    }
    editBtn.classList.toggle("hidden", Boolean(tab.readOnly));
    editBtn.textContent = tab.isEdit ? "完成编辑" : "编辑";
    saveBtn.classList.toggle("hidden", Boolean(tab.readOnly) || (!tab.isEdit && tab.content === tab.savedContent));

    if (tab.isEdit) {
      const renderLiveHighlight = (text) => {
        const lines = text.split("\n");
        const gutter = lines.map((_, i) => i + 1).join("\n");
        const html = lines.map((ln) => highlightCodeLine(ln, tab.ext)).join("\n") + "\n";
        return { gutter, html };
      };
      const initial = renderLiveHighlight(tab.content);
      contentEl.innerHTML = `
        <div class="code-editor-wrap">
          <div class="code-gutter" id="ideGutter">${initial.gutter}</div>
          <div class="code-overlay-box">
            <pre class="code-highlight-layer" id="ideHighlightLayer">${initial.html}</pre>
            <textarea id="ideTextarea" class="ide-textarea" spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="off"></textarea>
          </div>
        </div>`;
      const ta = $("ideTextarea");
      const hl = $("ideHighlightLayer");
      const gutterEl = $("ideGutter");
      ta.value = tab.content;

      const syncOverlay = () => {
        tab.content = ta.value;
        const updated = renderLiveHighlight(tab.content);
        hl.innerHTML = updated.html;
        gutterEl.textContent = updated.gutter;
        saveBtn.classList.remove("hidden");
        renderTabs();
      };

      ta.addEventListener("input", syncOverlay);
      ta.addEventListener("keydown", (e) => {
        if (e.key === "Tab") {
          e.preventDefault();
          const s = ta.selectionStart;
          const end = ta.selectionEnd;
          ta.value = ta.value.slice(0, s) + "    " + ta.value.slice(end);
          ta.selectionStart = ta.selectionEnd = s + 4;
          syncOverlay();
        }
      });
      ta.setSelectionRange(0, 0);
      ta.focus({ preventScroll: true });
      return;
    }

    if (isMd && tab.mdRendered) {
      contentEl.innerHTML = renderMarkdown(tab.content);
      return;
    }

    if (tab.isDiff) {
      const diffLines = (tab.content || "").split("\n");
      const rows = diffLines
        .map((ln, idx) => {
          let cls = "diff-ctx";
          if (ln.startsWith("+++") || ln.startsWith("---") || ln.startsWith("diff --git") || ln.startsWith("index ")) cls = "diff-meta";
          else if (ln.startsWith("@@")) cls = "diff-hunk";
          else if (ln.startsWith("+")) cls = "diff-add";
          else if (ln.startsWith("-")) cls = "diff-del";
          return `<tr class="${cls}"><td class="code-ln">${idx + 1}</td><td class="code-src">${esc(ln) || " "}</td></tr>`;
        })
        .join("");
      const banner = `<div class="git-diff-banner"><span>Git Diff · 只读预览（${esc(tab.diffTitle || tab.name)}）</span><span style="color:#94a3b8">${tab.diffTruncated ? "内容过长已截断" : `${diffLines.length} 行`}</span></div>`;
      contentEl.innerHTML = `${banner}<table class="code-table diff-table"><tbody>${rows}</tbody></table>`;
      return;
    }

    const lines = tab.content.split("\n");
    const rowsHtml = lines
      .map((ln, i) => {
        const num = i + 1;
        const hl = num === ws.highlightLine ? "highlight-line" : "";
        return `<tr class="code-line ${hl}" id="code-ln-${num}"><td class="code-ln">${num}</td><td class="code-src">${highlightCodeLine(ln, tab.ext)}</td></tr>`;
      })
      .join("");
    const readonlyBanner = tab.readOnly
      ? `<div style="padding:7px 14px;font-size:12px;color:#93c5fd;background:rgba(59,130,246,0.12);border-bottom:1px solid rgba(96,165,250,0.22);display:flex;align-items:center;justify-content:space-between;"><span>内置定义 · 只读参考（${esc(tab.builtinCategory || "内置")}）</span><span style="color:#94a3b8;font-family:ui-monospace,monospace;">${esc(tab.path)}</span></div>`
      : "";
    contentEl.innerHTML = `${readonlyBanner}<table class="code-table"><tbody>${rowsHtml}</tbody></table>`;

    contentEl.querySelectorAll("[data-sym]").forEach((span) => {
      span.addEventListener("click", (e) => {
        if (e.metaKey || e.ctrlKey || e.detail === 2) {
          const sym = span.getAttribute("data-sym");
          const qual = span.getAttribute("data-qual") || "";
          const row = span.closest("tr");
          const curLine = row ? Number((row.id || "").replace("code-ln-", "")) || 0 : 0;
          if (sym) jumpToSymbol(sym, curLine, qual);
        }
      });
    });

    if (ws.highlightLine > 0) {
      const targetRow = document.getElementById(`code-ln-${ws.highlightLine}`);
      targetRow?.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  async function saveActiveTab() {
    const tab = ws.tabs.find((t) => t.path === ws.activePath);
    if (!tab || tab.isImage || tab.isPdf) return;
    if (tab.readOnly) {
      ws.helpers?.showToast("内置定义文件为只读");
      return;
    }
    try {
      const res = await fetch("/api/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: ws.rootId, path: tab.path, content: tab.content }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      tab.savedContent = tab.content;
      renderTabs();
      ws.helpers?.showToast(`已保存 ${tab.name}`);
      fetchGitStatus();
    } catch (err) {
      ws.helpers?.showToast(`保存失败：${err.message}`);
    }
  }

  const KIND_LABELS = {
    function: "函数",
    method: "方法",
    class: "类",
    type: "类型",
    variable: "变量",
    param: "参数",
    macro: "宏",
    enum: "枚举",
    builtin: "内置",
    definition: "定义",
  };

  function openBuiltinTab(match) {
    const bi = match.builtin;
    if (!bi) return;
    const existing = ws.tabs.find((t) => t.path === match.path);
    if (!existing) {
      ws.tabs.push({
        path: match.path,
        name: match.name || `${bi.symbol} (内置)`,
        ext: bi.ext || "txt",
        content: bi.stub || "",
        savedContent: bi.stub || "",
        isImage: false,
        isPdf: false,
        isEdit: false,
        mdRendered: false,
        readOnly: true,
        builtinCategory: bi.category || "内置",
      });
    }
    ws.activePath = match.path;
    ws.highlightLine = match.line || 0;
    renderTabs();
    renderEditor();
  }

  async function jumpToSymbol(sym, curLine = 0, qual = "") {
    const clean = (sym || "").trim();
    if (!clean) return;
    try {
      const qualParam = qual ? `&qual=${encodeURIComponent(qual)}` : "";
      const url = `/api/symbol?root=${encodeURIComponent(ws.rootId)}&project=${encodeURIComponent(ws.projectPath)}&sym=${encodeURIComponent(clean)}&file=${encodeURIComponent(ws.activePath || "")}&line=${curLine}${qualParam}`;
      const res = await fetch(url, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const matches = data.matches || [];
      if (!matches.length) {
        ws.helpers?.showToast(`未在项目中找到「${clean}」的定义`);
        return;
      }
      if (matches.length === 1) {
        $("ideJumpPopover").classList.add("hidden");
        if (matches[0].builtin) {
          openBuiltinTab(matches[0]);
        } else {
          await openFileTab(matches[0].path, matches[0].line);
        }
        return;
      }
      $("ideJumpTitle").textContent = `「${clean}」的 ${matches.length} 处定义`;
      $("ideJumpList").innerHTML = matches
        .map((m, idx) => {
          const kLabel = m.builtin ? (m.builtin.category || "内置") : (KIND_LABELS[m.kind] || "定义");
          return `
          <button class="ide-jump-item" type="button" data-jump-idx="${idx}">
            <span class="ide-jump-loc"><span class="ext-pill" style="margin:0 6px 0 0">${esc(kLabel)}</span>${esc(m.path)}:${m.line}</span>
            <span class="ide-jump-code">${esc(m.preview)}</span>
          </button>`;
        })
        .join("");
      $("ideJumpList").querySelectorAll(".ide-jump-item").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const idx = Number(btn.getAttribute("data-jump-idx") || 0);
          const m = matches[idx];
          $("ideJumpPopover").classList.add("hidden");
          if (!m) return;
          if (m.builtin) {
            openBuiltinTab(m);
          } else {
            await openFileTab(m.path, m.line);
          }
        });
      });
      $("ideJumpPopover").classList.remove("hidden");
    } catch (err) {
      ws.helpers?.showToast(`跳转失败：${err.message}`);
    }
  }

  async function openWorkspace({ rootId, projectPath, initialFile, showHidden, helpers }) {
    ws.helpers = helpers;
    ws.showHidden = Boolean(showHidden);
    const changedProject = ws.rootId !== rootId || ws.projectPath !== projectPath;
    ws.rootId = rootId;
    ws.projectPath = projectPath || "";
    if (changedProject) {
      ws.treeCache.clear();
      ws.expanded.clear();
      ws.tabs = [];
      ws.activePath = "";
      ws.highlightLine = 0;
      ws.gitStatus = null;
      await closeAllTermSessions();
    }

    $("idePathLabel").textContent = `/${ws.projectPath || rootId}`;
    $("ideJumpPopover").classList.add("hidden");
    $("ideOverlay").classList.remove("hidden");
    document.body.classList.add("no-scroll");

    await fetchDir(ws.projectPath);
    renderTree();
    renderTabs();
    renderEditor();
    fetchGitStatus();

    if (initialFile) {
      await openFileTab(initialFile, 0);
    }
  }

  // --- Built-in Git Source Control Panel ---
  function switchSideTab(tabName) {
    ws.sideTab = tabName === "git" ? "git" : "files";
    $("ideSideFilesBtn")?.classList.toggle("active", ws.sideTab === "files");
    $("ideSideGitBtn")?.classList.toggle("active", ws.sideTab === "git");
    $("ideGitToggleBtn")?.classList.toggle("active", ws.sideTab === "git");
    $("ideFilesPane")?.classList.toggle("hidden", ws.sideTab !== "files");
    $("ideGitPane")?.classList.toggle("hidden", ws.sideTab !== "git");
    if (ws.sideTab === "git") {
      fetchGitStatus();
    }
  }

  function updateGitBadges(st) {
    const total = st && st.is_repo ? (st.staged?.length || 0) + (st.unstaged?.length || 0) : 0;
    [$("ideGitCount"), $("ideGitTopBadge")].forEach((el) => {
      if (!el) return;
      el.textContent = String(total);
      el.classList.toggle("hidden", total === 0);
    });
  }

  async function fetchGitStatus() {
    if (!ws.rootId) return;
    try {
      const url = `/api/git/status?root=${encodeURIComponent(ws.rootId)}&project=${encodeURIComponent(ws.projectPath)}`;
      const res = await fetch(url, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      ws.gitStatus = data;
      updateGitBadges(data);
      if (ws.sideTab === "git") renderGitPanel();
    } catch (err) {
      if (ws.sideTab === "git") {
        const pane = $("ideGitPane");
        if (pane) pane.innerHTML = `<div class="git-empty">读取 Git 状态失败：${esc(err.message)}</div>`;
      }
    }
  }

  async function runGitAction(action, extra = {}) {
    if (ws.gitBusy) return;
    ws.gitBusy = true;
    renderGitPanel();
    try {
      const res = await fetch("/api/git/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: ws.rootId, project: ws.projectPath, action, ...extra }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      ws.helpers?.showToast(data.message || "操作成功");
      if (action === "discard" || action === "pull" || action === "checkout") {
        ws.treeCache.clear();
        await fetchDir(ws.projectPath);
        renderTree();
      }
      await fetchGitStatus();
    } catch (err) {
      ws.helpers?.showToast(`Git 失败：${err.message}`);
    } finally {
      ws.gitBusy = false;
      renderGitPanel();
    }
  }

  async function openGitDiffTab({ path = "", staged = false, commit = "" }) {
    try {
      const qs = new URLSearchParams({
        root: ws.rootId,
        project: ws.projectPath,
        path,
        staged: staged ? "1" : "0",
        commit,
      });
      const res = await fetch(`/api/git/diff?${qs.toString()}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const tabPath = commit ? `@git/commit/${commit}` : `@git/${staged ? "staged" : "work"}/${path}`;
      const tabName = commit ? `Diff ${commit}` : `Diff ${path.split("/").pop() || path}${staged ? " (暂存)" : ""}`;
      const diffText = data.diff || "(无差异变更)";
      const existing = ws.tabs.find((t) => t.path === tabPath);
      if (existing) {
        existing.content = diffText;
        existing.savedContent = diffText;
        existing.diffTitle = data.title || tabName;
        existing.diffTruncated = Boolean(data.truncated);
      } else {
        ws.tabs.push({
          path: tabPath,
          name: tabName,
          ext: "diff",
          content: diffText,
          savedContent: diffText,
          isImage: false,
          isPdf: false,
          isEdit: false,
          mdRendered: false,
          readOnly: true,
          isDiff: true,
          diffTitle: data.title || tabName,
          diffTruncated: Boolean(data.truncated),
        });
      }
      ws.activePath = tabPath;
      ws.highlightLine = 0;
      renderTabs();
      renderEditor();
    } catch (err) {
      ws.helpers?.showToast(`读取 Diff 失败：${err.message}`);
    }
  }

  function renderGitPanel() {
    const pane = $("ideGitPane");
    if (!pane) return;
    const st = ws.gitStatus;
    if (!st) {
      pane.innerHTML = `<div class="git-empty">正在读取 Git 状态…</div>`;
      return;
    }
    if (!st.is_repo) {
      pane.innerHTML = `
        <div class="git-empty">
          <div style="margin-bottom:10px;color:#cbd5e1;">当前目录尚未初始化 Git 仓库</div>
          <button class="btn btn-primary btn-sm" id="gitInitBtn" type="button" ${ws.gitBusy ? "disabled" : ""}>初始化 Git 仓库 (git init)</button>
        </div>`;
      $("gitInitBtn")?.addEventListener("click", () => runGitAction("init"));
      return;
    }

    const staged = st.staged || [];
    const unstaged = st.unstaged || [];
    const branches = st.branches || [];
    const commits = st.commits || [];
    const syncText = [st.ahead ? `↑${st.ahead}` : "", st.behind ? `↓${st.behind}` : ""].filter(Boolean).join(" ");

    const renderFileRows = (items, isStaged) => {
      if (!items.length) return `<div class="git-none">暂无</div>`;
      return items
        .map((it) => {
          const stCls = it.status === "?" ? "untracked" : it.status === "A" ? "added" : it.status === "D" ? "deleted" : "modified";
          const fname = it.path.split("/").pop() || it.path;
          const dirPart = it.path.includes("/") ? it.path.slice(0, it.path.lastIndexOf("/")) : "";
          return `
            <div class="git-file-row">
              <button class="git-file-main" type="button" data-git-diff="${esc(it.path)}" data-git-staged="${isStaged ? "1" : "0"}" title="查看 ${esc(it.path)} 的差异">
                <span class="git-st-pill ${stCls}">${esc(it.status)}</span>
                <span class="git-file-name">${esc(fname)}</span>
                ${dirPart ? `<span class="git-file-dir">${esc(dirPart)}</span>` : ""}
              </button>
              <div class="git-file-ops">
                ${
                  isStaged
                    ? `<button class="git-op-btn" type="button" data-git-unstage="${esc(it.path)}" title="取消暂存">−</button>`
                    : `<button class="git-op-btn" type="button" data-git-stage="${esc(it.path)}" title="暂存">+</button>
                       <button class="git-op-btn danger" type="button" data-git-discard="${esc(it.path)}" title="撤销更改">↺</button>`
                }
              </div>
            </div>`;
        })
        .join("");
    };

    const prevMsg = $("gitCommitMsg")?.value || "";
    pane.innerHTML = `
      <div class="git-panel">
        <div class="git-branch-bar">
          <select id="gitBranchSelect" class="select git-branch-select" ${ws.gitBusy ? "disabled" : ""}>
            ${branches.map((b) => `<option value="${esc(b)}" ${b === st.branch ? "selected" : ""}>${esc(b)}</option>`).join("")}
          </select>
          <button class="git-op-btn" id="gitNewBranchBtn" type="button" title="新建分支" ${ws.gitBusy ? "disabled" : ""}>+</button>
          <button class="git-op-btn" id="gitPullBtn" type="button" title="拉取 (git pull)" ${ws.gitBusy ? "disabled" : ""}>↓</button>
          <button class="git-op-btn" id="gitPushBtn" type="button" title="推送 (git push)" ${ws.gitBusy ? "disabled" : ""}>↑</button>
          <button class="git-op-btn" id="gitRefreshBtn" type="button" title="刷新状态" ${ws.gitBusy ? "disabled" : ""}>⟳</button>
        </div>
        ${syncText ? `<div class="git-sync-meta">与远端同步状态：${esc(syncText)} ${st.upstream ? `(${esc(st.upstream)})` : ""}</div>` : ""}

        <div class="git-commit-box">
          <textarea id="gitCommitMsg" class="git-commit-input" rows="2" placeholder="输入提交说明 (Commit message)…"></textarea>
          <div class="git-commit-actions">
            <button class="btn btn-primary btn-sm" id="gitCommitBtn" type="button" style="flex:1" ${ws.gitBusy ? "disabled" : ""}>
              ${ws.gitBusy ? "执行中…" : staged.length ? `提交 (${staged.length})` : "暂存全部并提交"}
            </button>
          </div>
        </div>

        <div class="git-section">
          <div class="git-sec-head">
            <span>已暂存 (${staged.length})</span>
            ${staged.length ? `<button class="git-sec-act" id="gitUnstageAllBtn" type="button" title="全部取消暂存">全部取消</button>` : ""}
          </div>
          <div class="git-file-list">${renderFileRows(staged, true)}</div>
        </div>

        <div class="git-section">
          <div class="git-sec-head">
            <span>未暂存更改 (${unstaged.length})</span>
            ${unstaged.length ? `<button class="git-sec-act" id="gitStageAllBtn" type="button" title="暂存全部">全部暂存</button>` : ""}
          </div>
          <div class="git-file-list">${renderFileRows(unstaged, false)}</div>
        </div>

        <div class="git-section">
          <div class="git-sec-head"><span>提交历史 (${commits.length})</span></div>
          <div class="git-commit-list">
            ${
              commits.length
                ? commits
                    .map(
                      (c) => `
                  <button class="git-commit-item" type="button" data-git-commit="${esc(c.hash)}" title="点击查看提交 Diff">
                    <div class="git-commit-subj">${esc(c.subject)}</div>
                    <div class="git-commit-meta"><code>${esc(c.hash)}</code> · ${esc(c.author)} · ${esc(c.time)}</div>
                  </button>`
                    )
                    .join("")
                : `<div class="git-none">暂无提交记录</div>`
            }
          </div>
        </div>
      </div>`;

    const msgEl = $("gitCommitMsg");
    if (msgEl) msgEl.value = prevMsg;

    $("gitBranchSelect")?.addEventListener("change", (e) => {
      const target = e.target.value;
      if (target && target !== st.branch) runGitAction("checkout", { branch: target, create: false });
    });
    $("gitNewBranchBtn")?.addEventListener("click", () => {
      const name = window.prompt("输入新分支名称：");
      if (name && name.trim()) runGitAction("checkout", { branch: name.trim(), create: true });
    });
    $("gitPullBtn")?.addEventListener("click", () => runGitAction("pull"));
    $("gitPushBtn")?.addEventListener("click", () => {
      if (window.confirm(`确认推送当前分支「${st.branch}」到远程仓库？`)) runGitAction("push");
    });
    $("gitRefreshBtn")?.addEventListener("click", () => fetchGitStatus());
    $("gitStageAllBtn")?.addEventListener("click", () => runGitAction("stage", { all: true }));
    $("gitUnstageAllBtn")?.addEventListener("click", () => runGitAction("unstage", { all: true }));
    $("gitCommitBtn")?.addEventListener("click", async () => {
      const msg = ($("gitCommitMsg")?.value || "").trim();
      if (!msg) {
        ws.helpers?.showToast("请先输入提交说明");
        $("gitCommitMsg")?.focus();
        return;
      }
      await runGitAction("commit", { message: msg, stage_all: staged.length === 0 });
      if ($("gitCommitMsg")) $("gitCommitMsg").value = "";
    });

    pane.querySelectorAll("[data-git-diff]").forEach((btn) => {
      btn.addEventListener("click", () => {
        openGitDiffTab({
          path: btn.getAttribute("data-git-diff") || "",
          staged: btn.getAttribute("data-git-staged") === "1",
        });
      });
    });
    pane.querySelectorAll("[data-git-stage]").forEach((btn) => {
      btn.addEventListener("click", () => runGitAction("stage", { path: btn.getAttribute("data-git-stage") }));
    });
    pane.querySelectorAll("[data-git-unstage]").forEach((btn) => {
      btn.addEventListener("click", () => runGitAction("unstage", { path: btn.getAttribute("data-git-unstage") }));
    });
    pane.querySelectorAll("[data-git-discard]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.getAttribute("data-git-discard") || "";
        if (window.confirm(`确认撤销「${p}」的未提交更改？此操作不可恢复。`)) {
          runGitAction("discard", { path: p });
        }
      });
    });
    pane.querySelectorAll("[data-git-commit]").forEach((btn) => {
      btn.addEventListener("click", () => openGitDiffTab({ commit: btn.getAttribute("data-git-commit") || "" }));
    });
  }

  // --- Multi-Terminal Manager (JetBrains / VS Code style) ---
  function getActiveTerm() {
    return ws.terms.find((t) => t.id === ws.activeTermId) || null;
  }

  function ansiToHtml(text) {
    const parts = text.split(/(\x1b\[[0-9;]*m)/g);
    let curClasses = [];
    let html = "";
    for (const part of parts) {
      const m = part.match(/^\x1b\[([0-9;]*)m$/);
      if (m) {
        const codes = (m[1] || "0").split(";").map(Number);
        for (const c of codes) {
          if (c === 0) curClasses = [];
          else if (c === 1) curClasses.push("ansi-1");
          else if ((c >= 30 && c <= 37) || (c >= 90 && c <= 96)) {
            curClasses = curClasses.filter((cls) => !/^ansi-[39]/.test(cls));
            curClasses.push(`ansi-${c}`);
          }
        }
      } else if (part) {
        html += curClasses.length ? `<span class="${curClasses.join(" ")}">${esc(part)}</span>` : esc(part);
      }
    }
    return html;
  }

  let dragTermId = null;

  function renderTermTabs() {
    const el = $("ideTermTabs");
    el.innerHTML = ws.terms
      .map(
        (t) => `
        <div class="term-subtab ${t.id === ws.activeTermId ? "active" : ""}" draggable="true" data-term-id="${esc(t.id)}">
          <span class="nav-dot ${t.alive ? "online" : "offline"}"></span>
          <span>${esc(t.name)}</span>
          <button class="term-subtab-close" type="button" data-close-term="${esc(t.id)}" title="关闭终端">×</button>
        </div>`
      )
      .join("");

    el.querySelectorAll("[data-term-id]").forEach((div) => {
      const tid = div.getAttribute("data-term-id") || "";

      div.addEventListener("click", (e) => {
        if (e.target.closest("[data-close-term]")) return;
        ws.activeTermId = tid;
        renderTermTabs();
        renderActiveTermBody();
        $("ideTermInput").focus();
      });

      div.addEventListener("auxclick", (e) => {
        if (e.button === 1) {
          e.preventDefault();
          closeSingleTerm(tid);
        }
      });

      div.addEventListener("dragstart", (e) => {
        dragTermId = tid;
        div.classList.add("dragging");
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", tid);
      });

      div.addEventListener("dragend", () => {
        dragTermId = null;
        el.querySelectorAll(".term-subtab").forEach((t) => t.classList.remove("dragging", "drop-before", "drop-after"));
      });

      div.addEventListener("dragover", (e) => {
        if (!dragTermId || dragTermId === tid) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        const rect = div.getBoundingClientRect();
        const isBefore = e.clientX < rect.left + rect.width / 2;
        div.classList.toggle("drop-before", isBefore);
        div.classList.toggle("drop-after", !isBefore);
      });

      div.addEventListener("dragleave", () => {
        div.classList.remove("drop-before", "drop-after");
      });

      div.addEventListener("drop", (e) => {
        e.preventDefault();
        const fromId = dragTermId || e.dataTransfer.getData("text/plain");
        if (!fromId || fromId === tid) return;
        const fromIdx = ws.terms.findIndex((t) => t.id === fromId);
        let toIdx = ws.terms.findIndex((t) => t.id === tid);
        if (fromIdx < 0 || toIdx < 0) return;
        const rect = div.getBoundingClientRect();
        const insertAfter = e.clientX >= rect.left + rect.width / 2;
        const [moved] = ws.terms.splice(fromIdx, 1);
        toIdx = ws.terms.findIndex((t) => t.id === tid);
        ws.terms.splice(insertAfter ? toIdx + 1 : toIdx, 0, moved);
        renderTermTabs();
      });
    });

    el.querySelectorAll("[data-close-term]").forEach((btn) => {
      btn.addEventListener("click", () => closeSingleTerm(btn.getAttribute("data-close-term")));
    });
  }

  function renderActiveTermBody() {
    const term = getActiveTerm();
    const outEl = $("ideTermOutput");
    if (!term) {
      $("ideTermCwd").textContent = "-";
      $("ideTermPromptDir").textContent = "~";
      outEl.innerHTML = "";
      return;
    }
    $("ideTermCwd").textContent = term.cwd;
    $("ideTermPromptDir").textContent = term.shortDir;
    outEl.innerHTML = term.blocks
      .map(
        (b) => `
        <div class="term-block">
          <div class="term-block-cmd">
            <div class="term-block-cmd-left">
              <span class="term-prompt-dir">${esc(b.dir)}</span>
              <span class="term-prompt-chevron">❯</span>
              <span class="term-block-text">${esc(b.cmd)}</span>
            </div>
            <span class="term-block-time">${esc(b.time)}</span>
          </div>
          <pre class="term-block-out">${b.html}</pre>
        </div>`
      )
      .join("");
    const body = $("ideTermBody");
    body.scrollTop = body.scrollHeight;
  }

  function appendOutputToTerm(term, text) {
    if (!text) return;
    if (!term.blocks.length) {
      term.blocks.push({
        cmd: "session",
        dir: term.shortDir,
        time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
        html: "",
      });
    }
    const last = term.blocks[term.blocks.length - 1];
    last.html += ansiToHtml(text);
    if (term.id === ws.activeTermId) {
      const container = $("ideTermOutput");
      const lastPre = container.lastElementChild?.querySelector(".term-block-out");
      if (lastPre) {
        lastPre.insertAdjacentHTML("beforeend", ansiToHtml(text));
        const body = $("ideTermBody");
        body.scrollTop = body.scrollHeight;
      } else {
        renderActiveTermBody();
      }
    }
  }

  async function createNewTerminal() {
    const res = await fetch("/api/term/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ root: ws.rootId, project: ws.projectPath }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    const usedNums = new Set(ws.terms.map((t) => t.num));
    let num = 1;
    while (usedNums.has(num)) num += 1;
    ws.termSeq += 1;
    const shortDir = data.cwd.split("/").filter(Boolean).pop() || "~";
    const term = {
      id: `term-${ws.termSeq}`,
      num,
      name: `zsh ${num}`,
      sessionId: data.session_id,
      cwd: data.cwd,
      shortDir,
      blocks: [],
      history: [],
      histIdx: -1,
      alive: true,
    };
    ws.terms.push(term);
    ws.activeTermId = term.id;
    renderTermTabs();
    renderActiveTermBody();
    startTermPolling();
    return term;
  }

  function stopTermPolling() {
    if (ws.termPollTimer) {
      clearTimeout(ws.termPollTimer);
      ws.termPollTimer = null;
    }
  }

  function startTermPolling() {
    if (ws.termPollTimer || !ws.termOpen) return;
    pollAllTermsLoop();
  }

  async function closeSingleTerm(termId) {
    const idx = ws.terms.findIndex((t) => t.id === termId);
    if (idx < 0) return;
    const [removed] = ws.terms.splice(idx, 1);
    if (removed.sessionId) {
      fetch("/api/term/close", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: removed.sessionId }),
      }).catch(() => {});
    }
    if (ws.activeTermId === termId) {
      ws.activeTermId = ws.terms[Math.max(0, idx - 1)]?.id || "";
    }
    if (!ws.terms.length) {
      ws.termOpen = false;
      stopTermPolling();
      $("ideTermPanel").classList.add("hidden");
      $("ideTermToggleBtn").classList.remove("active");
    }
    renderTermTabs();
    renderActiveTermBody();
  }

  async function closeAllTermSessions() {
    stopTermPolling();
    const list = ws.terms.splice(0, ws.terms.length);
    ws.activeTermId = "";
    ws.termSeq = 0;
    for (const t of list) {
      if (t.sessionId) {
        fetch("/api/term/close", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: t.sessionId }),
        }).catch(() => {});
      }
    }
    renderTermTabs();
    renderActiveTermBody();
  }

  async function pollAllTermsLoop() {
    if (!ws.termOpen || !ws.terms.length) {
      ws.termPollTimer = null;
      return;
    }
    const active = getActiveTerm();
    const targets = active ? [active, ...ws.terms.filter((t) => t.id !== active.id && t.alive)] : [];
    for (const term of targets) {
      if (!term.sessionId || !term.alive) continue;
      try {
        const res = await fetch(`/api/term/poll?session_id=${encodeURIComponent(term.sessionId)}`, { cache: "no-store" });
        if (res.ok) {
          const data = await res.json();
          if (data.output) appendOutputToTerm(term, data.output);
          if (!data.alive && term.alive) {
            term.alive = false;
            appendOutputToTerm(term, "\n[终端会话已结束，点击重启可重新打开]\n");
            renderTermTabs();
          }
        }
      } catch {
        // Ignore transient poll errors.
      }
    }
    if (ws.termOpen && ws.terms.length) {
      ws.termPollTimer = setTimeout(pollAllTermsLoop, 140);
    } else {
      ws.termPollTimer = null;
    }
  }

  async function sendTermData(dataStr) {
    let term = getActiveTerm();
    if (!term || !term.alive) {
      term = await createNewTerminal();
    }
    await fetch("/api/term/input", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: term.sessionId, data: dataStr }),
    });
  }

  async function toggleTerminal(forceOpen) {
    const next = typeof forceOpen === "boolean" ? forceOpen : !ws.termOpen;
    ws.termOpen = next;
    $("ideTermPanel").classList.toggle("hidden", !ws.termOpen);
    $("ideTermToggleBtn").classList.toggle("active", ws.termOpen);
    if (ws.termOpen) {
      try {
        if (!ws.terms.length) await createNewTerminal();
        else {
          renderTermTabs();
          renderActiveTermBody();
          startTermPolling();
        }
        $("ideTermInput").focus();
      } catch (err) {
        ws.helpers?.showToast(`终端启动失败：${err.message}`);
      }
    } else {
      stopTermPolling();
    }
  }

  // Drag resizer for terminal panel height
  (() => {
    const resizer = $("ideTermResizer");
    const panel = $("ideTermPanel");
    let dragging = false;
    let startY = 0;
    let startH = 270;
    resizer.addEventListener("mousedown", (e) => {
      dragging = true;
      startY = e.clientY;
      startH = panel.getBoundingClientRect().height;
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const nextH = Math.max(150, Math.min(window.innerHeight * 0.72, startH + (startY - e.clientY)));
      panel.style.height = `${nextH}px`;
    });
    window.addEventListener("mouseup", () => { dragging = false; });
  })();

  async function submitTermCommand() {
    const input = $("ideTermInput");
    const cmd = input.value;
    input.value = "";
    if (!cmd.trim()) return;
    let term = getActiveTerm();
    if (!term || !term.alive) {
      term = await createNewTerminal();
    }
    term.history.unshift(cmd);
    if (term.history.length > 50) term.history.pop();
    term.histIdx = -1;
    term.blocks.push({
      cmd,
      dir: term.shortDir,
      time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
      html: "",
    });
    if (term.blocks.length > 60) term.blocks.shift();
    renderActiveTermBody();
    try {
      await sendTermData(cmd + "\n");
    } catch (err) {
      ws.helpers?.showToast(`发送失败：${err.message}`);
    }
  }

  // Bind workspace controls
  $("ideBackBtn").addEventListener("click", () => {
    stopTermPolling();
    $("ideOverlay").classList.add("hidden");
    document.body.classList.remove("no-scroll");
  });
  $("ideMdToggleBtn").addEventListener("click", () => {
    const tab = ws.tabs.find((t) => t.path === ws.activePath);
    if (!tab) return;
    tab.mdRendered = !tab.mdRendered;
    renderEditor();
  });
  $("ideTermBody").addEventListener("click", () => {
    if (!window.getSelection()?.toString()) $("ideTermInput").focus();
  });
  $("ideSideFilesBtn")?.addEventListener("click", () => switchSideTab("files"));
  $("ideSideGitBtn")?.addEventListener("click", () => switchSideTab("git"));
  $("ideGitToggleBtn")?.addEventListener("click", () => switchSideTab(ws.sideTab === "git" ? "files" : "git"));
  $("ideTermToggleBtn").addEventListener("click", () => toggleTerminal());
  $("ideTermNewBtn").addEventListener("click", async () => {
    try {
      await createNewTerminal();
      $("ideTermInput").focus();
    } catch (err) {
      ws.helpers?.showToast(`新建终端失败：${err.message}`);
    }
  });
  $("ideTermCloseBtn").addEventListener("click", () => toggleTerminal(false));
  $("ideTermClearBtn").addEventListener("click", () => {
    const term = getActiveTerm();
    if (term) {
      term.blocks = [];
      renderActiveTermBody();
    }
  });
  $("ideTermCtrlCBtn").addEventListener("click", () => sendTermData("\x03").catch(() => {}));
  $("ideTermRestartBtn").addEventListener("click", async () => {
    const term = getActiveTerm();
    if (term) await closeSingleTerm(term.id);
    try {
      ws.termOpen = true;
      $("ideTermPanel").classList.remove("hidden");
      $("ideTermToggleBtn").classList.add("active");
      await createNewTerminal();
      $("ideTermInput").focus();
    } catch (err) {
      ws.helpers?.showToast(err.message);
    }
  });
  $("ideTermInput").addEventListener("keydown", (e) => {
    const term = getActiveTerm();
    if (e.key === "Enter") {
      e.preventDefault();
      submitTermCommand();
    } else if (e.key === "ArrowUp" && term) {
      if (term.histIdx + 1 < term.history.length) {
        e.preventDefault();
        term.histIdx += 1;
        $("ideTermInput").value = term.history[term.histIdx];
      }
    } else if (e.key === "ArrowDown" && term) {
      e.preventDefault();
      if (term.histIdx > 0) {
        term.histIdx -= 1;
        $("ideTermInput").value = term.history[term.histIdx];
      } else {
        term.histIdx = -1;
        $("ideTermInput").value = "";
      }
    } else if (e.ctrlKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      sendTermData("\x03").catch(() => {});
    }
  });
  $("ideTreeFilter").addEventListener("input", renderTree);
  $("ideJumpCloseBtn").addEventListener("click", () => $("ideJumpPopover").classList.add("hidden"));
  $("ideSymbolBtn").addEventListener("click", () => jumpToSymbol($("ideSymbolInput").value));
  $("ideSymbolInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") jumpToSymbol($("ideSymbolInput").value);
  });
  $("ideEditToggleBtn").addEventListener("click", () => {
    const tab = ws.tabs.find((t) => t.path === ws.activePath);
    if (!tab) return;
    const contentEl = $("ideContent");
    const prevTop = contentEl.scrollTop;
    const prevLeft = contentEl.scrollLeft;
    tab.isEdit = !tab.isEdit;
    renderEditor();
    contentEl.scrollTop = prevTop;
    contentEl.scrollLeft = prevLeft;
  });
  $("ideSaveBtn").addEventListener("click", saveActiveTab);

  document.addEventListener("keydown", (e) => {
    if ($("ideOverlay").classList.contains("hidden")) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      saveActiveTab();
    } else if (e.ctrlKey && e.key === "`") {
      e.preventDefault();
      toggleTerminal();
    }
  });

  window.TailscaleCodeWorkspace = { open: openWorkspace, renderMarkdown, highlightCodeLine };
})();
