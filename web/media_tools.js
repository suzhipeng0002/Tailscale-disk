(() => {
  const $ = (id) => document.getElementById(id);
  const IS_IOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const NATIVE_VIDEO_EXTS = IS_IOS ? new Set(["mp4", "mov", "m4v"]) : new Set(["mp4", "mov", "m4v", "webm"]);

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function fmtDur(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "00:00";
    const s = Math.floor(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
  }

  // =========================================================================
  // 1. Full-Featured Video Player
  // =========================================================================
  const vp = {
    rootId: "",
    playlist: [], // [{ name, path, size }]
    index: -1,
    helpers: null,
    saveTimer: 0,
    hls: null,
  };

  let hlsLibPromise = null;
  function ensureHlsLib() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (hlsLibPromise) return hlsLibPromise;
    hlsLibPromise = new Promise((resolve) => {
      const s = document.createElement("script");
      s.src = "https://cdn.jsdelivr.net/npm/hls.js@1.5.18/dist/hls.min.js";
      s.async = true;
      s.onload = () => resolve(window.Hls || null);
      s.onerror = () => resolve(null);
      document.head.appendChild(s);
    });
    return hlsLibPromise;
  }

  function destroyVpHls() {
    if (vp.hls) {
      try { vp.hls.destroy(); } catch (_) {}
      vp.hls = null;
    }
  }

  function vpProgressKey(rootId, path) {
    return `td_vp_${rootId}:${path}`;
  }

  function renderPlaylist() {
    const el = $("vpPlaylist");
    el.innerHTML = vp.playlist
      .map(
        (item, idx) => `
        <button class="vp-pl-item ${idx === vp.index ? "active" : ""}" type="button" data-vp-idx="${idx}" title="${esc(item.name)}">
          <span class="vp-pl-num">${idx + 1}</span>
          <span class="vp-pl-name">${esc(item.name)}</span>
        </button>`
      )
      .join("");
    el.querySelectorAll("[data-vp-idx]").forEach((btn) => {
      btn.addEventListener("click", () => loadVideoAt(Number(btn.getAttribute("data-vp-idx"))));
    });
  }

  function encodeMediaUrl(rootId, relPath) {
    const encodedPath = relPath.split("/").map((seg) => encodeURIComponent(seg)).join("/");
    return `/api/media/${encodeURIComponent(rootId)}/${encodedPath}`;
  }

  function loadVideoAt(idx, quality = "orig", resumeAt = null) {
    if (idx < 0 || idx >= vp.playlist.length) return;
    destroyVpHls();
    vp.index = idx;
    const item = vp.playlist[idx];
    const ext = item.name.includes(".") ? item.name.split(".").pop().toLowerCase() : "";
    const effectiveQ = quality === "orig" && !NATIVE_VIDEO_EXTS.has(ext) ? "1080p" : quality;
    const isNative = effectiveQ === "orig";
    const fallbackStreamUrl = `/api/video/stream?root=${encodeURIComponent(vp.rootId)}&path=${encodeURIComponent(item.path)}&q=${encodeURIComponent(effectiveQ)}`;
    const hlsUrl = `/api/video/hls/index.m3u8?root=${encodeURIComponent(vp.rootId)}&path=${encodeURIComponent(item.path)}&q=${encodeURIComponent(effectiveQ)}`;
    const srcUrl = isNative ? encodeMediaUrl(vp.rootId, item.path) : hlsUrl;
    const dlUrl = `/api/download?root=${encodeURIComponent(vp.rootId)}&path=${encodeURIComponent(item.path)}`;

    vp.quality = effectiveQ;
    if ($("vpQualitySelect")) $("vpQualitySelect").value = effectiveQ;
    const readyLabel = isNative ? `${ext.toUpperCase()} 原画` : effectiveQ === "1080p" ? "高清 1080p · HLS" : "流畅 720p · HLS";
    $("vpTitle").textContent = item.name;
    $("vpModeBadge").textContent = isNative ? "加载中…" : `${readyLabel} 切片中…`;
    $("vpDownloadBtn").href = dlUrl;
    $("vpDownloadBtn").setAttribute("download", item.name);
    $("vpPrevBtn").disabled = idx <= 0;
    $("vpNextBtn").disabled = idx >= vp.playlist.length - 1;

    if (vp.stallTimer) clearTimeout(vp.stallTimer);
    const video = $("vpVideo");
    const saved = resumeAt !== null ? resumeAt : Number(localStorage.getItem(vpProgressKey(vp.rootId, item.path)) || 0);
    const loadToken = `${Date.now()}_${idx}`;
    vp._loadToken = loadToken;

    const onLoaded = () => {
      video.removeEventListener("loadedmetadata", onLoaded);
      if (vp._loadToken !== loadToken) return;
      if (vp.stallTimer) { clearTimeout(vp.stallTimer); vp.stallTimer = 0; }
      $("vpModeBadge").textContent = readyLabel;
      if (saved > 1 && video.duration && Number.isFinite(video.duration) && saved < video.duration - 2) {
        video.currentTime = saved;
        if (resumeAt === null) vp.helpers?.showToast(`已续播至 ${fmtDur(saved)}`);
      }
      if (!IS_IOS || resumeAt !== null) video.play().catch(() => {});
    };
    video.addEventListener("loadedmetadata", onLoaded);

    const mountDirect = (url) => {
      video.src = url;
      video.load();
      video.playbackRate = Number($("vpSpeedSelect").value || 1);
    };

    if (isNative || video.canPlayType("application/vnd.apple.mpegurl")) {
      mountDirect(srcUrl);
    } else {
      ensureHlsLib().then((HlsCtor) => {
        if (vp._loadToken !== loadToken) return;
        if (HlsCtor && HlsCtor.isSupported()) {
          const hls = new HlsCtor({ lowLatencyMode: false, maxBufferLength: 24 });
          vp.hls = hls;
          hls.loadSource(hlsUrl);
          hls.attachMedia(video);
          hls.on(HlsCtor.Events.MANIFEST_PARSED, () => {
            video.playbackRate = Number($("vpSpeedSelect").value || 1);
            video.play().catch(() => {});
          });
          hls.on(HlsCtor.Events.ERROR, (_, errData) => {
            if (errData && errData.fatal && vp._loadToken === loadToken) {
              destroyVpHls();
              mountDirect(fallbackStreamUrl);
            }
          });
        } else {
          mountDirect(fallbackStreamUrl);
        }
      });
    }
    renderPlaylist();

    vp.stallTimer = setTimeout(() => {
      if (!$("vpOverlay").classList.contains("hidden") && video.readyState < 3) {
        if (vp.quality === "orig") {
          vp.helpers?.showToast("原画码率高于当前网速，可在右上角切换「高清 1080p」");
        } else {
          vp.helpers?.showToast(`正在实时切片转码 ${readyLabel}，马上起播…`);
        }
      }
    }, 5000);
  }

  function openVideoPlayer({ rootId, item, playlist, helpers }) {
    vp.rootId = rootId;
    vp.helpers = helpers;
    vp.playlist = playlist && playlist.length ? playlist : [item];
    const startIdx = Math.max(0, vp.playlist.findIndex((x) => x.path === item.path));
    // Collapse playlist sidebar by default on narrow mobile screens
    $("vpSidebar").classList.toggle("hidden", window.innerWidth <= 820);
    $("vpOverlay").classList.remove("hidden");
    document.body.classList.add("no-scroll");
    loadVideoAt(startIdx, "orig");
  }

  function syncBodyScrollLock() {
    const anyOpen = ["ideOverlay", "vpOverlay", "teOverlay", "dvOverlay"].some((id) => {
      const el = $(id);
      return el && !el.classList.contains("hidden");
    });
    document.body.classList.toggle("no-scroll", anyOpen);
  }

  function closeVideoPlayer() {
    destroyVpHls();
    const video = $("vpVideo");
    video.pause();
    video.removeAttribute("src");
    video.load();
    $("vpOverlay").classList.add("hidden");
    syncBodyScrollLock();
  }

  function syncVideoControls() {
    const video = $("vpVideo");
    const cur = video.currentTime || 0;
    const dur = video.duration || 0;
    $("vpTimeLabel").textContent = `${fmtDur(cur)} / ${fmtDur(dur)}`;
    if (dur > 0 && Number.isFinite(dur)) {
      $("vpSeekBar").value = String(Math.round((cur / dur) * 1000));
    }
    $("vpPlayBtn").textContent = video.paused ? "▶ 播放" : "❚❚ 暂停";
    $("vpMuteBtn").textContent = video.muted || video.volume === 0 ? "🔇" : "🔊";
    $("vpVolBar").value = String(video.muted ? 0 : Math.round(video.volume * 100));

    // Persist playback position every ~2s
    const item = vp.playlist[vp.index];
    if (item && cur > 2 && Date.now() - vp.saveTimer > 2000) {
      vp.saveTimer = Date.now();
      localStorage.setItem(vpProgressKey(vp.rootId, item.path), String(Math.floor(cur)));
    }
  }

  function captureVideoFrame() {
    const video = $("vpVideo");
    if (!video.videoWidth || !video.videoHeight) {
      vp.helpers?.showToast("视频尚未加载画面");
      return;
    }
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
    const a = document.createElement("a");
    const base = (vp.playlist[vp.index]?.name || "frame").replace(/\.[^.]+$/, "");
    a.download = `${base}_${fmtDur(video.currentTime).replaceAll(":", "-")}.png`;
    a.href = canvas.toDataURL("image/png");
    a.click();
    vp.helpers?.showToast("已保存当前帧截图");
  }

  // Bind Video Player controls
  const vpVideo = $("vpVideo");
  vpVideo.addEventListener("timeupdate", syncVideoControls);
  vpVideo.addEventListener("play", syncVideoControls);
  vpVideo.addEventListener("pause", syncVideoControls);
  vpVideo.addEventListener("volumechange", syncVideoControls);
  vpVideo.addEventListener("ended", () => {
    if (vp.index + 1 < vp.playlist.length) loadVideoAt(vp.index + 1);
  });
  vpVideo.addEventListener("error", () => {
    if ($("vpOverlay").classList.contains("hidden")) return;
    if (vp.quality === "orig" && vp.index >= 0) {
      vp.helpers?.showToast("当前编码浏览器不兼容，正在自动切换「高清 1080p」转码…");
      loadVideoAt(vp.index, "1080p", vpVideo.currentTime || 0);
    } else {
      vp.helpers?.showToast("视频加载失败，可点击右上角下载观看");
    }
  });
  vpVideo.addEventListener("click", () => {
    vpVideo.paused ? vpVideo.play().catch(() => {}) : vpVideo.pause();
  });

  $("vpCloseBtn").addEventListener("click", closeVideoPlayer);
  $("vpPlayBtn").addEventListener("click", () => (vpVideo.paused ? vpVideo.play().catch(() => {}) : vpVideo.pause()));
  $("vpBack10Btn").addEventListener("click", () => { vpVideo.currentTime = Math.max(0, vpVideo.currentTime - 10); });
  $("vpFwd10Btn").addEventListener("click", () => { vpVideo.currentTime = Math.min(vpVideo.duration || vpVideo.currentTime + 10, vpVideo.currentTime + 10); });
  $("vpPrevBtn").addEventListener("click", () => loadVideoAt(vp.index - 1));
  $("vpNextBtn").addEventListener("click", () => loadVideoAt(vp.index + 1));
  $("vpSeekBar").addEventListener("input", (e) => {
    const dur = vpVideo.duration || 0;
    if (dur > 0 && Number.isFinite(dur)) {
      vpVideo.currentTime = (Number(e.target.value) / 1000) * dur;
    }
  });
  $("vpSpeedSelect").addEventListener("change", (e) => { vpVideo.playbackRate = Number(e.target.value); });
  $("vpMuteBtn").addEventListener("click", () => { vpVideo.muted = !vpVideo.muted; });
  $("vpVolBar").addEventListener("input", (e) => {
    const v = Number(e.target.value) / 100;
    vpVideo.volume = v;
    vpVideo.muted = v === 0;
  });
  $("vpShotBtn").addEventListener("click", captureVideoFrame);

  function isVideoFullscreen() {
    return Boolean(document.fullscreenElement || document.webkitFullscreenElement || $("vpOverlay").classList.contains("vp-theater"));
  }

  function syncFullscreenUi() {
    const active = isVideoFullscreen();
    $("vpFullBtn").textContent = active ? "退出全屏" : "全屏";
  }

  async function toggleVideoFullscreen() {
    const stage = $("vpStage");
    const overlay = $("vpOverlay");
    const nativeFs = document.fullscreenElement || document.webkitFullscreenElement;
    if (nativeFs) {
      if (document.exitFullscreen) await document.exitFullscreen().catch(() => {});
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      overlay.classList.remove("vp-theater");
      syncFullscreenUi();
      return;
    }
    if (overlay.classList.contains("vp-theater")) {
      overlay.classList.remove("vp-theater");
      syncFullscreenUi();
      return;
    }
    try {
      if (stage.requestFullscreen) {
        await stage.requestFullscreen();
      } else if (stage.webkitRequestFullscreen) {
        stage.webkitRequestFullscreen();
      } else if (vpVideo.webkitEnterFullscreen) {
        vpVideo.webkitEnterFullscreen();
      } else {
        overlay.classList.add("vp-theater");
      }
    } catch {
      overlay.classList.add("vp-theater");
    }
    syncFullscreenUi();
  }

  $("vpFullBtn").addEventListener("click", toggleVideoFullscreen);
  vpVideo.addEventListener("dblclick", toggleVideoFullscreen);
  document.addEventListener("fullscreenchange", syncFullscreenUi);
  document.addEventListener("webkitfullscreenchange", syncFullscreenUi);

  $("vpQualitySelect").addEventListener("change", (e) => {
    if (vp.index >= 0) {
      const q = e.target.value;
      const cur = vpVideo.currentTime || 0;
      const label = q === "orig" ? "原画" : q === "1080p" ? "高清 1080p" : "流畅 720p";
      vp.helpers?.showToast(`正在切换至${label}…`);
      loadVideoAt(vp.index, q, cur);
    }
  });
  $("vpToggleListBtn").addEventListener("click", () => {
    $("vpSidebar").classList.toggle("hidden");
  });

  // =========================================================================
  // 2. Full-Featured Text Editor
  // =========================================================================
  const te = {
    rootId: "",
    path: "",
    name: "",
    ext: "",
    content: "",
    savedContent: "",
    fontSize: Number(localStorage.getItem("td_te_font") || 13.5),
    wordWrap: localStorage.getItem("td_te_wrap") === "1",
    mdSplit: false,
    helpers: null,
  };

  function teSyncHighlight() {
    const ta = $("teTextarea");
    const hl = $("teHighlight");
    const gutter = $("teGutter");
    te.content = ta.value;

    const lines = te.content.split("\n");
    gutter.textContent = lines.map((_, i) => i + 1).join("\n");
    const hiFn = window.TailscaleCodeWorkspace?.highlightCodeLine;
    hl.innerHTML = hiFn
      ? lines.map((ln) => hiFn(ln, te.ext)).join("\n") + "\n"
      : esc(te.content) + "\n";

    if (te.mdSplit && window.TailscaleCodeWorkspace?.renderMarkdown) {
      $("teMdPreview").innerHTML = window.TailscaleCodeWorkspace.renderMarkdown(te.content);
    }

    const dirty = te.content !== te.savedContent;
    $("teDirtyBadge").classList.toggle("hidden", !dirty);
    teUpdateStatus();
  }

  function teUpdateStatus() {
    const ta = $("teTextarea");
    const pos = ta.selectionStart || 0;
    const before = ta.value.slice(0, pos);
    const linesBefore = before.split("\n");
    const ln = linesBefore.length;
    const col = linesBefore[linesBefore.length - 1].length + 1;
    const totalLines = ta.value.split("\n").length;
    const chars = ta.value.length;
    $("teStatusLeft").textContent = `行 ${ln}, 列 ${col}  ·  共 ${totalLines} 行  ·  ${chars} 字符`;
    $("teStatusRight").textContent = `${(te.ext || "TXT").toUpperCase()}  ·  UTF-8  ·  字号 ${te.fontSize}px`;
  }

  function teApplyPrefs() {
    const wrap = $("teEditorWrap");
    wrap.style.fontSize = `${te.fontSize}px`;
    wrap.classList.toggle("word-wrap", te.wordWrap);
    $("teWrapBtn").classList.toggle("active", te.wordWrap);
    $("teMdSplitBtn").classList.toggle("active", te.mdSplit);
    $("teMdPane").classList.toggle("hidden", !te.mdSplit);
    if (te.mdSplit && window.TailscaleCodeWorkspace?.renderMarkdown) {
      $("teMdPreview").innerHTML = window.TailscaleCodeWorkspace.renderMarkdown(te.content);
    }
    teUpdateStatus();
  }

  async function openTextEditor({ rootId, item, helpers }) {
    te.rootId = rootId;
    te.path = item.path;
    te.name = item.name;
    te.ext = item.name.includes(".") ? item.name.split(".").pop().toLowerCase() : "txt";
    te.helpers = helpers;

    const url = `/api/download?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}&inline=1`;
    const dlUrl = `/api/download?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}`;
    try {
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      let text = await res.text();
      if (text.length > 500000) {
        helpers?.showToast("文件超过 500KB，已截断前 500KB 显示");
        text = text.slice(0, 500000);
      }
      te.content = text;
      te.savedContent = text;
    } catch (err) {
      helpers?.showToast(`打开文件失败：${err.message}`);
      return;
    }

    const isMd = te.ext === "md" || te.ext === "markdown";
    te.mdSplit = isMd;
    $("teTitle").textContent = te.name;
    $("tePath").textContent = `/${te.path}`;
    $("teDownloadBtn").href = dlUrl;
    $("teDownloadBtn").setAttribute("download", te.name);
    $("teMdSplitBtn").classList.toggle("hidden", !isMd);
    $("teFindBar").classList.add("hidden");

    const ta = $("teTextarea");
    ta.value = te.content;
    $("teOverlay").classList.remove("hidden");
    document.body.classList.add("no-scroll");

    teApplyPrefs();
    teSyncHighlight();
    ta.setSelectionRange(0, 0);
    ta.focus({ preventScroll: true });
    $("teScrollArea").scrollTop = 0;
  }

  function closeTextEditor() {
    if (te.content !== te.savedContent && !confirm("文件有未保存的修改，确定要关闭吗？")) {
      return;
    }
    $("teOverlay").classList.add("hidden");
    syncBodyScrollLock();
  }

  async function saveTextEditor() {
    try {
      const res = await fetch("/api/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ root: te.rootId, path: te.path, content: te.content }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      te.savedContent = te.content;
      $("teDirtyBadge").classList.add("hidden");
      te.helpers?.showToast(`已保存 ${te.name}`);
    } catch (err) {
      te.helpers?.showToast(`保存失败：${err.message}`);
    }
  }

  // Find & Replace
  function teFindNext(reverse = false) {
    const q = $("teFindInput").value;
    if (!q) {
      $("teFindCount").textContent = "";
      return;
    }
    const ta = $("teTextarea");
    const hay = ta.value;
    const total = hay.split(q).length - 1;
    $("teFindCount").textContent = total ? `共 ${total} 处` : "无匹配";
    if (!total) return;

    let idx = reverse
      ? hay.lastIndexOf(q, Math.max(0, ta.selectionStart - 1))
      : hay.indexOf(q, ta.selectionEnd);
    if (idx < 0) {
      idx = reverse ? hay.lastIndexOf(q) : hay.indexOf(q);
    }
    if (idx >= 0) {
      ta.focus();
      ta.setSelectionRange(idx, idx + q.length);
      teUpdateStatus();
    }
  }

  function teReplaceOne() {
    const q = $("teFindInput").value;
    if (!q) return;
    const rep = $("teReplaceInput").value;
    const ta = $("teTextarea");
    const sel = ta.value.slice(ta.selectionStart, ta.selectionEnd);
    if (sel === q) {
      const start = ta.selectionStart;
      ta.value = ta.value.slice(0, start) + rep + ta.value.slice(ta.selectionEnd);
      ta.setSelectionRange(start, start + rep.length);
      teSyncHighlight();
    }
    teFindNext(false);
  }

  function teReplaceAll() {
    const q = $("teFindInput").value;
    if (!q) return;
    const rep = $("teReplaceInput").value;
    const ta = $("teTextarea");
    const count = ta.value.split(q).length - 1;
    if (!count) return;
    ta.value = ta.value.split(q).join(rep);
    teSyncHighlight();
    $("teFindCount").textContent = `已替换 ${count} 处`;
    te.helpers?.showToast(`已全部替换 ${count} 处`);
  }

  // Bind Text Editor controls
  const teTextarea = $("teTextarea");
  teTextarea.addEventListener("input", teSyncHighlight);
  teTextarea.addEventListener("click", teUpdateStatus);
  teTextarea.addEventListener("keyup", teUpdateStatus);
  teTextarea.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault();
      const s = teTextarea.selectionStart;
      const end = teTextarea.selectionEnd;
      teTextarea.value = teTextarea.value.slice(0, s) + "    " + teTextarea.value.slice(end);
      teTextarea.selectionStart = teTextarea.selectionEnd = s + 4;
      teSyncHighlight();
    }
  });

  $("teCloseBtn").addEventListener("click", closeTextEditor);
  $("teSaveBtn").addEventListener("click", saveTextEditor);
  $("teFindToggleBtn").addEventListener("click", () => {
    $("teFindBar").classList.toggle("hidden");
    if (!$("teFindBar").classList.contains("hidden")) $("teFindInput").focus();
  });
  $("teFindCloseBtn").addEventListener("click", () => $("teFindBar").classList.add("hidden"));
  $("teFindNextBtn").addEventListener("click", () => teFindNext(false));
  $("teFindPrevBtn").addEventListener("click", () => teFindNext(true));
  $("teReplaceOneBtn").addEventListener("click", teReplaceOne);
  $("teReplaceAllBtn").addEventListener("click", teReplaceAll);
  $("teFindInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); teFindNext(e.shiftKey); }
  });
  $("teWrapBtn").addEventListener("click", () => {
    te.wordWrap = !te.wordWrap;
    localStorage.setItem("td_te_wrap", te.wordWrap ? "1" : "0");
    teApplyPrefs();
  });
  $("teMdSplitBtn").addEventListener("click", () => {
    te.mdSplit = !te.mdSplit;
    teApplyPrefs();
  });
  $("teFontDecBtn").addEventListener("click", () => {
    te.fontSize = Math.max(11, te.fontSize - 1);
    localStorage.setItem("td_te_font", String(te.fontSize));
    teApplyPrefs();
  });
  $("teFontIncBtn").addEventListener("click", () => {
    te.fontSize = Math.min(22, te.fontSize + 1);
    localStorage.setItem("td_te_font", String(te.fontSize));
    teApplyPrefs();
  });

  // Global keyboard shortcuts when overlays are active
  document.addEventListener("keydown", (e) => {
    if (!$("vpOverlay").classList.contains("hidden")) {
      if (e.key === "Escape") {
        if (isVideoFullscreen()) { toggleVideoFullscreen(); return; }
        closeVideoPlayer();
        return;
      }
      if (e.key === " ") { e.preventDefault(); vpVideo.paused ? vpVideo.play().catch(() => {}) : vpVideo.pause(); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); vpVideo.currentTime = Math.max(0, vpVideo.currentTime - 10); }
      else if (e.key === "ArrowRight") { e.preventDefault(); vpVideo.currentTime = Math.min(vpVideo.duration || vpVideo.currentTime + 10, vpVideo.currentTime + 10); }
      else if (e.key === "ArrowUp") { e.preventDefault(); vpVideo.volume = Math.min(1, vpVideo.volume + 0.1); vpVideo.muted = false; }
      else if (e.key === "ArrowDown") { e.preventDefault(); vpVideo.volume = Math.max(0, vpVideo.volume - 0.1); }
      else if (e.key.toLowerCase() === "m") { vpVideo.muted = !vpVideo.muted; }
      else if (e.key.toLowerCase() === "f") { $("vpFullBtn").click(); }
      return;
    }

    if (!$("teOverlay").classList.contains("hidden")) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveTextEditor();
      } else if ((e.metaKey || e.ctrlKey) && (e.key.toLowerCase() === "f" || e.key.toLowerCase() === "h")) {
        e.preventDefault();
        $("teFindBar").classList.remove("hidden");
        $("teFindInput").focus();
        $("teFindInput").select();
      } else if (e.key === "Escape" && !$("teFindBar").classList.contains("hidden")) {
        $("teFindBar").classList.add("hidden");
      }
    }
  });

  // =========================================================================
  // 3. Built-in Document & Media Viewer (PDF / Office / Image / Audio)
  // =========================================================================
  const dv = { zoom: 1, rotate: 0 };

  function applyDvImgTransform() {
    const img = $("dvBody").querySelector(".dv-image");
    if (img) img.style.transform = `scale(${dv.zoom}) rotate(${dv.rotate}deg)`;
  }

  function openDocViewer({ rootId, item }) {
    const ext = item.name.includes(".") ? item.name.split(".").pop().toLowerCase() : "";
    const inlineUrl = `/api/download?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}&inline=1`;
    const dlUrl = `/api/download?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}`;
    const docUrl = `/api/doc/view?root=${encodeURIComponent(rootId)}&path=${encodeURIComponent(item.path)}`;

    $("dvTitle").textContent = item.name;
    $("dvTypeBadge").textContent = (ext || "FILE").toUpperCase();
    $("dvDownloadBtn").href = dlUrl;
    $("dvDownloadBtn").setAttribute("download", item.name);

    const isImg = item.mime && item.mime.startsWith("image/");
    const isAudio = item.mime && item.mime.startsWith("audio/");
    const isPdf = ext === "pdf" || item.mime === "application/pdf";
    const pdfTargetUrl = isPdf ? inlineUrl : docUrl;

    // iOS Safari only renders page 1 of a PDF inside an <iframe>.
    // Open PDF/Office documents directly in iOS's native full-page viewer so all pages scroll & zoom smoothly.
    if (IS_IOS && !isImg && !isAudio) {
      const win = window.open(pdfTargetUrl, "_blank");
      if (win) return;
    }

    $("dvImgTools").classList.toggle("hidden", !isImg);
    const openTabBtn = $("dvOpenTabBtn");
    if (openTabBtn) {
      openTabBtn.classList.toggle("hidden", isImg || isAudio);
      openTabBtn.href = pdfTargetUrl;
    }
    dv.zoom = 1;
    dv.rotate = 0;

    const body = $("dvBody");
    if (isImg) {
      body.innerHTML = `<div class="dv-img-stage"><img class="dv-image" src="${inlineUrl}" alt="${esc(item.name)}"></div>`;
    } else if (isAudio) {
      body.innerHTML = `<div class="dv-audio-stage"><div class="dv-audio-card"><div class="dv-audio-name">${esc(item.name)}</div><audio src="${inlineUrl}" controls autoplay></audio></div></div>`;
    } else if (IS_IOS) {
      body.innerHTML = `<div class="dv-audio-stage"><div class="dv-audio-card"><div class="dv-audio-name">${esc(item.name)}</div><div style="color:#94a3b8;font-size:13px;line-height:1.6">iOS Safari 限制内嵌框只显示 PDF 第 1 页，请点击下方按钮用系统原生阅读器查看全部页面：</div><a class="btn btn-primary" href="${pdfTargetUrl}" target="_blank" rel="noopener">打开全部页面</a></div></div>`;
    } else if (isPdf) {
      body.innerHTML = `<iframe class="dv-iframe" src="${inlineUrl}"></iframe>`;
    } else {
      body.innerHTML = `<div class="dv-loading" id="dvLoading">正在渲染原版排版，请稍候…</div><iframe class="dv-iframe" id="dvFrame" src="${docUrl}"></iframe>`;
      const frame = $("dvFrame");
      const loading = $("dvLoading");
      if (frame && loading) {
        frame.addEventListener("load", () => loading.remove(), { once: true });
      }
    }

    $("dvOverlay").classList.remove("hidden");
    document.body.classList.add("no-scroll");
  }

  function closeDocViewer() {
    $("dvOverlay").classList.add("hidden");
    $("dvBody").innerHTML = "";
    syncBodyScrollLock();
  }

  $("dvCloseBtn").addEventListener("click", closeDocViewer);
  $("dvZoomInBtn").addEventListener("click", () => { dv.zoom = Math.min(4, +(dv.zoom + 0.25).toFixed(2)); applyDvImgTransform(); });
  $("dvZoomOutBtn").addEventListener("click", () => { dv.zoom = Math.max(0.25, +(dv.zoom - 0.25).toFixed(2)); applyDvImgTransform(); });
  $("dvZoomResetBtn").addEventListener("click", () => { dv.zoom = 1; dv.rotate = 0; applyDvImgTransform(); });
  $("dvRotateBtn").addEventListener("click", () => { dv.rotate = (dv.rotate + 90) % 360; applyDvImgTransform(); });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("dvOverlay").classList.contains("hidden")) {
      closeDocViewer();
    }
  });

  window.TailscaleMediaTools = {
    openVideo: openVideoPlayer,
    openTextEditor,
    openDocViewer,
  };
})();
