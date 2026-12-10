"""Zero-dependency personal cloud drive HTTP server for macOS over Tailscale."""

from __future__ import annotations

import atexit
import base64
import difflib
import hashlib
import html as html_lib
import json
import mimetypes
import os
import posixpath
import queue
import re
import select
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import threading
import time
import uuid

IS_WINDOWS = os.name == "nt"
if not IS_WINDOWS:
    import fcntl
    import pty
else:
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from email.utils import formatdate
from http import HTTPStatus
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from ai_bot import (
    execute_confirmed_action,
    get_ai_public_config,
    run_ai_chat,
    test_ai_connection,
    update_ai_config,
)
from git_ops import git_action, git_diff, git_status
from onboarding import (
    AGENT_FILES,
    WEB_FILES,
    add_remote_device_to_config,
    apply_github_update,
    apply_self_update,
    apply_synced_peers,
    check_github_update,
    control_remote_service_via_ssh,
    demote_peer_from_hub,
    deploy_agent_via_ssh,
    get_active_remote_devices,
    get_local_node_info,
    get_onboarding_status,
    get_update_manifest,
    list_tailscale_profiles,
    promote_peer_to_hub,
    remove_remote_device_from_config,
    render_install_script,
    render_windows_install_script,
    save_auto_update_config,
    start_background_update_checker,
    switch_tailscale_profile,
    sync_all_hubs,
    toggle_local_hub,
    update_all_nodes,
)
from storage import build_overview, collect_agent_local_disks, get_discovered_remote_roots, get_tailscale_status_raw, ping_tailscale_peers
from symbol_index import CODE_TEXT_EXTS, find_symbol_definitions

def _default_config_path() -> Path:
    if getattr(sys, "frozen", False):
        if IS_WINDOWS:
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
            return base / "TailscaleDisk" / "config.json"
        return Path.home() / ".tailscale-disk" / "config.json"
    return Path(__file__).resolve().parent / "config.json"


BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WEB_DIR = BASE_DIR / "web"
CONFIG_PATH = _default_config_path()
THUMB_CACHE_DIR = Path(tempfile.gettempdir()) / "tailscale-disk-thumbs"
DOC_CACHE_DIR = Path(tempfile.gettempdir()) / "tailscale-disk-docs"
VIDEO_CACHE_DIR = Path(tempfile.gettempdir()) / "tailscale-disk-videos"
DEFAULT_CACHE_MAX_MB = 2048
_VIDEO_TRANSCODE_LOCKS: dict[str, threading.Lock] = {}
_VIDEO_LOCKS_GUARD = threading.Lock()
_HLS_PROCS_LOCK = threading.Lock()
_HLS_PROCS: dict[str, subprocess.Popen[Any]] = {}
_HLS_KEY_RE = re.compile(r"^[0-9a-f]{16,32}$")
_HLS_SEG_RE = re.compile(r"^seg_\d{5}\.ts$")
OFFICE_CONVERT_EXTS = {".docx", ".doc", ".rtf", ".odt", ".xlsx", ".xls", ".pptx", ".ppt"}


def _entry_size_and_mtime(path: Path) -> tuple[int, float]:
    try:
        if path.is_file():
            st = path.stat()
            return st.st_size, st.st_mtime
        if path.is_dir():
            total = 0
            latest = path.stat().st_mtime
            for root_p, _, files in os.walk(path):
                for fn in files:
                    fp = Path(root_p) / fn
                    try:
                        st = fp.stat()
                        total += st.st_size
                        if st.st_mtime > latest:
                            latest = st.st_mtime
                    except OSError:
                        pass
            return total, latest
    except OSError:
        pass
    return 0, 0.0


def _touch_cache_entry(path: Path) -> None:
    try:
        os.utime(path, None)
    except OSError:
        pass


def get_cache_max_bytes(config: dict[str, Any] | None = None) -> int:
    mb = DEFAULT_CACHE_MAX_MB
    if isinstance(config, dict) and config.get("cache_max_mb") is not None:
        try:
            mb = max(64, int(config["cache_max_mb"]))
        except (TypeError, ValueError):
            mb = DEFAULT_CACHE_MAX_MB
    return mb * 1024 * 1024


def get_cache_stats(config: dict[str, Any] | None = None) -> dict[str, Any]:
    buckets = {
        "video_bytes": VIDEO_CACHE_DIR,
        "thumb_bytes": THUMB_CACHE_DIR,
        "doc_bytes": DOC_CACHE_DIR,
    }
    res: dict[str, Any] = {"item_count": 0}
    total = 0
    for field, cdir in buckets.items():
        b_total = 0
        if cdir.is_dir():
            for child in cdir.iterdir():
                if child.name.startswith("."):
                    continue
                sz, _ = _entry_size_and_mtime(child)
                b_total += sz
                res["item_count"] += 1
        res[field] = b_total
        total += b_total
    res["total_bytes"] = total
    res["max_bytes"] = get_cache_max_bytes(config)
    return res


def enforce_cache_lru(max_bytes: int, protect_names: set[str] | None = None) -> dict[str, int]:
    """Evict least-recently-used cache files/directories when total size exceeds max_bytes."""
    protected = set(protect_names or set())
    with _HLS_PROCS_LOCK:
        for k, proc in list(_HLS_PROCS.items()):
            if proc.poll() is None:
                protected.add(f"hls_{k}")
            else:
                _HLS_PROCS.pop(k, None)

    entries: list[tuple[float, int, Path]] = []
    total = 0
    for cdir in (VIDEO_CACHE_DIR, THUMB_CACHE_DIR, DOC_CACHE_DIR):
        if not cdir.is_dir():
            continue
        for child in cdir.iterdir():
            if child.name.startswith("."):
                continue
            sz, mtime = _entry_size_and_mtime(child)
            total += sz
            if child.name not in protected:
                entries.append((mtime, sz, child))

    if total <= max_bytes:
        return {"evicted_count": 0, "freed_bytes": 0, "remaining_bytes": total}

    target_bytes = int(max_bytes * 0.85)
    entries.sort(key=lambda x: x[0])  # oldest first
    evicted = 0
    freed = 0
    for _, sz, child in entries:
        if total <= target_bytes:
            break
        try:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            total -= sz
            freed += sz
            evicted += 1
        except OSError:
            pass
    return {"evicted_count": evicted, "freed_bytes": freed, "remaining_bytes": max(0, total)}


def clear_all_caches() -> dict[str, Any]:
    """Terminate active HLS transcode jobs and purge video/thumb/doc cache directories."""
    with _HLS_PROCS_LOCK:
        for k, proc in list(_HLS_PROCS.items()):
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
            _HLS_PROCS.pop(k, None)

    freed = 0
    removed = 0
    for cdir in (VIDEO_CACHE_DIR, THUMB_CACHE_DIR, DOC_CACHE_DIR):
        if not cdir.is_dir():
            continue
        for child in cdir.iterdir():
            sz, _ = _entry_size_and_mtime(child)
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
                freed += sz
                removed += 1
            except OSError:
                pass
    _DIR_SIZE_CACHE.clear()
    return {"ok": True, "removed_count": removed, "freed_bytes": freed}

CHUNK_SIZE = 128 * 1024  # 128 KB streaming chunk
MAX_INLINE_RANGE = 1536 * 1024  # 1.5 MB per inline 206 slice for smooth mobile buffering & fast seeks
_DIR_SIZE_CACHE: dict[str, tuple[float, int]] = {}  # path -> (expires_at, bytes)
_DIR_SIZE_TTL = 60.0

# Strip non-color ANSI sequences (OSC/cursor/title) while keeping SGR color codes (\x1b[...m).
_ANSI_NON_COLOR_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-ln-~]|[@-Z\\-_])")
_TERM_LOCK = threading.Lock()
_TERM_SESSIONS: dict[str, dict[str, Any]] = {}
_REMOTE_TERM_SESSIONS: dict[str, str] = {}  # session_id -> remote agent_url


def _close_term_session(sid: str) -> None:
    with _TERM_LOCK:
        sess = _TERM_SESSIONS.pop(sid, None)
    if not sess:
        return
    fd = sess.get("fd")
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    proc = sess.get("proc")
    if proc and proc.poll() is None:
        try:
            if not IS_WINDOWS and hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                proc.terminate()
        except OSError:
            proc.terminate()


def _cleanup_all_terms() -> None:
    with _TERM_LOCK:
        sids = list(_TERM_SESSIONS.keys())
    for sid in sids:
        _close_term_session(sid)


atexit.register(_cleanup_all_terms)


def _create_term_session(cwd: Path) -> str:
    # Keep at most 8 active sessions to prevent resource leaks.
    with _TERM_LOCK:
        if len(_TERM_SESSIONS) >= 8:
            oldest = min(_TERM_SESSIONS.items(), key=lambda kv: kv[1]["last_used"])[0]
            _TERM_SESSIONS.pop(oldest, None)

    sid = uuid.uuid4().hex[:12]

    if IS_WINDOWS:
        shell = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or os.environ.get("COMSPEC", "cmd.exe")
        cmd = [shell, "-NoLogo", "-NoProfile"] if "powershell" in shell.lower() or "pwsh" in shell.lower() else [shell]
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        out_q: queue.Queue[bytes] = queue.Queue()

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    chunk = proc.stdout.read(4096)
                    if not chunk:
                        break
                    out_q.put(chunk)
            except OSError:
                pass

        threading.Thread(target=_reader, daemon=True).start()
        with _TERM_LOCK:
            _TERM_SESSIONS[sid] = {
                "mode": "pipe",
                "fd": None,
                "queue": out_q,
                "proc": proc,
                "cwd": str(cwd),
                "last_used": time.monotonic(),
            }
        return sid

    assert pty is not None and fcntl is not None
    master_fd, slave_fd = pty.openpty()
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    env = os.environ.copy()
    env.update({
        "TERM": "xterm-256color",
        "CLICOLOR": "1",
        "CLICOLOR_FORCE": "1",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "PROMPT": "",
        "RPROMPT": "",
        "PS1": "",
        "PROMPT_COMMAND": "",
    })
    if Path("/bin/zsh").exists():
        shell = "/bin/zsh"
        # Disable Zsh PROMPT_SP (`%` padding) and PTY echo so frontend renders clean JetBrains-style command blocks.
        cmd = [shell, "-f", "-i", "-o", "NO_PROMPT_SP", "-o", "NO_PROMPT_CR", "-o", "NO_ZLE"]
    elif Path("/bin/bash").exists():
        shell = "/bin/bash"
        cmd = [shell, "--norc", "--noprofile", "-i"]
    else:
        shell = "/bin/sh"
        cmd = [shell, "-i"]
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        start_new_session=True,
        close_fds=True,
    )
    os.close(slave_fd)
    # Turn off PTY echo so typed commands aren't duplicated in output.
    try:
        os.write(master_fd, b"stty -echo 2>/dev/null\n")
        time.sleep(0.08)
        while select.select([master_fd], [], [], 0.02)[0]:
            if not os.read(master_fd, 4096):
                break
    except OSError:
        pass

    with _TERM_LOCK:
        _TERM_SESSIONS[sid] = {
            "mode": "pty",
            "fd": master_fd,
            "proc": proc,
            "cwd": str(cwd),
            "last_used": time.monotonic(),
        }
    return sid


def _dir_size_python(target: Path, deadline: float) -> int | None:
    total = 0
    stack = [target]
    while stack:
        if time.monotonic() > deadline:
            return None
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def get_dir_size_bytes(target: Path, timeout: float = 3.0) -> int | None:
    """Compute directory size in bytes (native `du -sk` on POSIX, fast scandir on Windows)."""
    key = str(target)
    if key in ("/proc", "/sys", "/dev", "/run"):
        return None
    now = time.monotonic()
    cached = _DIR_SIZE_CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]
    if IS_WINDOWS:
        size_bytes = _dir_size_python(target, now + min(timeout, 2.5))
        if size_bytes is not None:
            _DIR_SIZE_CACHE[key] = (time.monotonic() + _DIR_SIZE_TTL, size_bytes)
        return size_bytes
    try:
        proc = subprocess.run(
            ["du", "-sk", key],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            first = proc.stdout.decode("utf-8", errors="replace").split()[0]
            size_bytes = int(first) * 1024
            _DIR_SIZE_CACHE[key] = (now + _DIR_SIZE_TTL, size_bytes)
            return size_bytes
    except Exception:
        pass
    return None

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".flv"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg"}
DOC_EXTS = {".pdf", ".txt", ".md", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".json", ".py", ".js", ".ts", ".html", ".css"}
THUMB_EXTS = IMAGE_EXTS | VIDEO_EXTS | {".pdf"}

SEARCH_SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".Spotlight-V100",
    ".Trashes",
    ".fseventsd",
    ".TemporaryItems",
    ".venv",
    "venv",
}


def classify_file(name: str, is_dir: bool) -> tuple[str, bool]:
    if is_dir:
        return "dir", False
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image", True
    if ext in VIDEO_EXTS:
        return "video", True
    if ext in AUDIO_EXTS:
        return "audio", False
    if ext in DOC_EXTS:
        return "doc", ext == ".pdf"
    return "other", False


def generate_thumbnail(target: Path) -> tuple[Path | None, str]:
    """Generate and cache a 320px thumbnail using native macOS tools (sips/ffmpeg/qlmanage)."""
    ext = target.suffix.lower()
    if ext not in THUMB_EXTS:
        return None, ""
    st = target.stat()
    key = hashlib.sha1(f"{target}:{st.st_mtime_ns}:{st.st_size}".encode("utf-8")).hexdigest()
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    jpg_cache = THUMB_CACHE_DIR / f"{key}.jpg"
    png_cache = THUMB_CACHE_DIR / f"{key}.png"
    if jpg_cache.exists() and jpg_cache.stat().st_size > 0:
        return jpg_cache, "image/jpeg"
    if png_cache.exists() and png_cache.stat().st_size > 0:
        return png_cache, "image/png"

    try:
        if ext in IMAGE_EXTS:
            if shutil.which("sips"):
                proc = subprocess.run(
                    ["sips", "-Z", "320", "-s", "format", "jpeg", "-s", "formatOptions", "75", str(target), "--out", str(jpg_cache)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            elif shutil.which("ffmpeg"):
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-i", str(target), "-vframes", "1", "-vf", "scale=320:-2", "-q:v", "5", str(jpg_cache)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            else:
                proc = None
            if proc and proc.returncode == 0 and jpg_cache.exists() and jpg_cache.stat().st_size > 0:
                return jpg_cache, "image/jpeg"
        elif ext in VIDEO_EXTS:
            # Try grabbing a frame at 1s, fallback to 0s for very short clips.
            for ts in ("00:00:01", "00:00:00"):
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-ss", ts, "-i", str(target), "-vframes", "1", "-vf", "scale=320:-2", "-q:v", "5", str(jpg_cache)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0 and jpg_cache.exists() and jpg_cache.stat().st_size > 0:
                    return jpg_cache, "image/jpeg"
        elif ext == ".pdf":
            with tempfile.TemporaryDirectory(dir=THUMB_CACHE_DIR) as tmp_out:
                proc = subprocess.run(
                    ["qlmanage", "-t", "-s", "320", "-o", tmp_out, str(target)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0:
                    generated = list(Path(tmp_out).glob("*.png"))
                    if generated:
                        generated[0].replace(png_cache)
                        return png_cache, "image/png"
    except Exception:
        pass
    return None, ""


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "host": "0.0.0.0",
        "port": 8765,
        "refresh_interval_sec": 20,
        "excluded_os": ["ios", "android"],
        "local_roots": [{"id": "home", "name": "MacBook 主目录", "path": str(Path.home())}],
        "auto_mount_volumes": True,
        "remote_devices": [],
    }


def get_allowed_roots(config: dict[str, Any], active_tailnet: str = "") -> dict[str, dict[str, str]]:
    roots: dict[str, dict[str, str]] = {}
    for item in config.get("local_roots") or []:
        p = Path(item["path"]).expanduser()
        if p.exists() and p.is_dir():
            roots[item["id"]] = {
                "id": item["id"],
                "name": item.get("name") or p.name,
                "path": str(p.resolve()),
            }

    if config.get("auto_mount_volumes", True):
        if IS_WINDOWS:
            for letter in string.ascii_uppercase:
                drive = Path(f"{letter}:\\")
                if drive.exists():
                    rid = f"drive-{letter.lower()}"
                    roots[rid] = {
                        "id": rid,
                        "name": f"本地磁盘 ({letter}:)",
                        "path": str(drive),
                    }
        else:
            volumes_dir = Path("/Volumes")
            if volumes_dir.exists():
                try:
                    for entry in sorted(volumes_dir.iterdir(), key=lambda e: e.name.lower()):
                        if entry.name.startswith(".") or entry.is_symlink():
                            continue
                        if entry.is_dir():
                            rid = f"vol-{entry.name}"
                            roots[rid] = {
                                "id": rid,
                                "name": entry.name,
                                "path": str(entry.resolve()),
                            }
                except PermissionError:
                    pass

    active_agent_urls: set[str] = set()
    for rdev in get_active_remote_devices(config, active_tailnet):
        agent_url = str(rdev.get("agent_url") or "").strip().rstrip("/")
        if not agent_url:
            continue
        active_agent_urls.add(agent_url)
        dev_name = str(rdev.get("name") or rdev.get("tailscale_ip") or "远程服务器")
        for item in rdev.get("roots") or []:
            rid = str(item.get("id") or "").strip()
            if not rid:
                continue
            rpath = str(item.get("path") or item.get("mount") or "/")
            roots[rid] = {
                "id": rid,
                "name": str(item.get("name") or f"{dev_name} {rpath}"),
                "path": rpath,
                "remote_url": agent_url,
                "remote_root_id": str(item.get("remote_root_id") or "root"),
            }

    for rid, rinfo in get_discovered_remote_roots().items():
        if rid not in roots and rinfo.get("remote_url") in active_agent_urls:
            roots[rid] = dict(rinfo)
    return roots


def resolve_safe_path(root_path: str, rel_path: str) -> Path:
    """Resolve `rel_path` strictly inside `root_path`, preventing path traversal."""
    root = Path(root_path).resolve()
    cleaned = (rel_path or "").lstrip("/")
    target = (root / cleaned).resolve()
    if target != root and root not in target.parents:
        raise PermissionError("禁止访问根目录之外的路径")
    return target


def sanitize_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in (".", ".."):
        raise ValueError("文件名不合法")
    return cleaned


class TailDriveHandler(BaseHTTPRequestHandler):
    server_version = "TailscaleDisk/1.0"

    @property
    def config(self) -> dict[str, Any]:
        return self.server.app_config  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Keep terminal output concise.
        sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {self.address_string()} {format % args}\n")

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json_body(self) -> dict[str, Any]:
        cached = getattr(self, "_cached_json_body", None)
        if cached is not None:
            return cached
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2 * 1024 * 1024:
            raise ValueError("请求体无效")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        self._cached_json_body = data
        return data

    def _proxy_to_remote(
        self,
        remote_url: str,
        method: str,
        target_path: str,
        body: bytes | None = None,
        stream_req_body: bool = False,
        record_term_session: bool = False,
    ) -> None:
        parsed_remote = urlparse(remote_url)
        host = parsed_remote.hostname or "127.0.0.1"
        port = parsed_remote.port or (443 if parsed_remote.scheme == "https" else 80)
        conn_cls = http.client.HTTPSConnection if parsed_remote.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=180)
        fwd_headers: dict[str, str] = {}
        for h in ("Range", "Content-Type", "User-Agent", "Accept", "If-Range", "If-Modified-Since"):
            val = self.headers.get(h)
            if val:
                fwd_headers[h] = val
        try:
            if stream_req_body:
                cl = int(self.headers.get("Content-Length") or 0)
                fwd_headers["Content-Length"] = str(cl)
                conn.putrequest(method, target_path)
                for k, v in fwd_headers.items():
                    conn.putheader(k, v)
                conn.endheaders()
                remaining = cl
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    conn.send(chunk)
                    remaining -= len(chunk)
            else:
                if body is not None:
                    fwd_headers["Content-Length"] = str(len(body))
                conn.request(method, target_path, body=body, headers=fwd_headers)

            resp = conn.getresponse()
            if record_term_session and resp.status == HTTPStatus.OK:
                resp_body = resp.read()
                try:
                    payload = json.loads(resp_body.decode("utf-8"))
                    sid = str(payload.get("session_id") or "")
                    if sid:
                        with _TERM_LOCK:
                            _REMOTE_TERM_SESSIONS[sid] = remote_url
                except Exception:
                    pass
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding", "connection", "keep-alive", "content-length"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(resp_body)
                return

            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in ("transfer-encoding", "connection", "keep-alive"):
                    self.send_header(k, v)
            self.end_headers()
            if method != "HEAD":
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, http.client.HTTPException) as exc:
            self._send_error_json(f"远程节点连接失败: {exc}", HTTPStatus.BAD_GATEWAY)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _maybe_proxy_get_head(self, method: str, path: str, qs: dict[str, list[str]]) -> bool:
        if path == "/api/term/poll":
            sid = (qs.get("session_id") or [""])[0]
            with _TERM_LOCK:
                if sid in _TERM_SESSIONS:
                    return False
                remote_url = _REMOTE_TERM_SESSIONS.get(sid)
            if remote_url:
                self._proxy_to_remote(remote_url, method, self.path)
                return True
            return False

        if path.startswith("/api/media/"):
            rest = path.removeprefix("/api/media/")
            if "/" in rest:
                root_enc, rel_enc = rest.split("/", 1)
                root_id = unquote(root_enc)
                root = get_allowed_roots(self.config).get(root_id)
                if root and root.get("remote_url"):
                    new_path = f"/api/media/{quote(root['remote_root_id'], safe='')}/{rel_enc}"
                    self._proxy_to_remote(root["remote_url"], method, new_path)
                    return True
            return False

        if path.startswith("/api/") and "root" in qs:
            root_id = (qs.get("root") or [""])[0]
            root = get_allowed_roots(self.config).get(root_id)
            if root and root.get("remote_url"):
                new_qs = dict(qs)
                new_qs["root"] = [root["remote_root_id"]]
                if path == "/api/video/hls/index.m3u8" and "orig_root" not in new_qs:
                    new_qs["orig_root"] = [root_id]
                target_path = f"{path}?{urlencode(new_qs, doseq=True)}"
                self._proxy_to_remote(root["remote_url"], method, target_path)
                return True
        return False

    def _maybe_proxy_post(self, path: str, qs: dict[str, list[str]]) -> bool:
        if path == "/api/upload":
            root_id = (qs.get("root") or [""])[0]
            root = get_allowed_roots(self.config).get(root_id)
            if root and root.get("remote_url"):
                new_qs = dict(qs)
                new_qs["root"] = [root["remote_root_id"]]
                target_path = f"{path}?{urlencode(new_qs, doseq=True)}"
                self._proxy_to_remote(root["remote_url"], "POST", target_path, stream_req_body=True)
                return True
            return False

        if path in ("/api/term/input", "/api/term/close"):
            try:
                data = self._read_json_body()
            except Exception:
                return False
            sid = str(data.get("session_id") or "")
            with _TERM_LOCK:
                if sid in _TERM_SESSIONS:
                    return False
                remote_url = _REMOTE_TERM_SESSIONS.pop(sid, None) if path == "/api/term/close" else _REMOTE_TERM_SESSIONS.get(sid)
            if remote_url:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self._proxy_to_remote(remote_url, "POST", path, body=body)
                return True
            return False

        if path in (
            "/api/save",
            "/api/mkdir",
            "/api/rename",
            "/api/move",
            "/api/delete",
            "/api/term/start",
            "/api/git/action",
            "/api/edit",
            "/api/shell",
            "/api/zip",
            "/api/batch",
            "/api/copy",
        ):
            try:
                data = self._read_json_body()
            except Exception:
                return False
            root_id = str(data.get("root") or "")
            root = get_allowed_roots(self.config).get(root_id)
            if root and root.get("remote_url"):
                new_data = dict(data)
                new_data["root"] = root["remote_root_id"]
                body = json.dumps(new_data, ensure_ascii=False).encode("utf-8")
                self._proxy_to_remote(
                    root["remote_url"],
                    "POST",
                    path,
                    body=body,
                    record_term_session=(path == "/api/term/start"),
                )
                return True
        return False

    def _serve_static(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(str(file_path))
        if file_path.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif file_path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif file_path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif file_path.suffix == ".json":
            ctype = "application/manifest+json; charset=utf-8"
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if self._maybe_proxy_get_head("HEAD", path, qs):
            return
        if path.startswith("/api/media/"):
            return self._handle_media_path(path, head_only=True)
        if path == "/api/download":
            return self._handle_download(qs, head_only=True)
        if path == "/api/video/stream":
            return self._handle_video_stream(qs, head_only=True)
        if path == "/api/video/hls/index.m3u8":
            return self._handle_video_hls_playlist(qs, head_only=True)
        if path == "/api/video/hls/seg":
            return self._handle_video_hls_segment(qs, head_only=True)
        self.send_response(HTTPStatus.OK)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            return self._serve_static(WEB_DIR / "index.html")
        if path in (
            "/style.css",
            "/app.js",
            "/ai_bot.js",
            "/code_workspace.js",
            "/media_tools.js",
            "/topology.js",
            "/manifest.json",
            "/sw.js",
            "/icon-192.png",
            "/icon-512.png",
            "/apple-touch-icon.png",
        ):
            return self._serve_static(WEB_DIR / path.lstrip("/"))

        if path == "/api/disks":
            return self._send_json({"disks": collect_agent_local_disks()})

        if path == "/api/overview":
            overview = build_overview(self.config)
            profiles = list_tailscale_profiles()
            active_tn = next((p["tailnet"] for p in profiles if p.get("active")), "")
            overview["tailnet"] = {"active": active_tn, "profiles": profiles}
            overview["roots"] = [
                {"id": r["id"], "name": r["name"], "path": r["path"]}
                for r in get_allowed_roots(self.config, active_tn).values()
            ]
            return self._send_json(overview)

        if path == "/api/tailnet/profiles":
            profiles = list_tailscale_profiles()
            active_tn = next((p["tailnet"] for p in profiles if p.get("active")), "")
            return self._send_json({"active_tailnet": active_tn, "profiles": profiles})

        if path == "/api/node/info":
            return self._send_json(get_local_node_info(BASE_DIR, self.config))

        if path == "/api/onboarding/status":
            return self._send_json(get_onboarding_status(self.config, base_dir=BASE_DIR))

        if path == "/api/onboarding/install.sh":
            st = get_onboarding_status(self.config, base_dir=BASE_DIR)
            hub = st.get("hub") or {}
            host_hdr = self.headers.get("Host") or ""
            hub_url = hub.get("url") or (f"http://{host_hdr}" if host_hdr else f"http://127.0.0.1:{self.config.get('port', 8765)}")
            mode = (qs.get("mode") or ["agent"])[0]
            script = render_install_script(hub_url, int(self.config.get("port", 8765)), mode=mode).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/x-shellscript; charset=utf-8")
            self.send_header("Content-Length", str(len(script)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(script)
            return

        if path == "/api/onboarding/install.ps1":
            st = get_onboarding_status(self.config, base_dir=BASE_DIR)
            hub = st.get("hub") or {}
            host_hdr = self.headers.get("Host") or ""
            hub_url = hub.get("url") or (f"http://{host_hdr}" if host_hdr else f"http://127.0.0.1:{self.config.get('port', 8765)}")
            mode = (qs.get("mode") or ["agent"])[0]
            script = render_windows_install_script(hub_url, int(self.config.get("port", 8765)), mode=mode).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(script)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(script)
            return

        if path == "/api/cache/stats":
            return self._send_json(get_cache_stats(self.config))

        if path == "/api/download/config":
            return self._send_json(self._get_download_dir_info())

        if path == "/api/ai/config":
            return self._send_json(get_ai_public_config(self.config))

        if path == "/api/update/status":
            force = (qs.get("force") or ["0"])[0] == "1"
            base = getattr(self.server, "app_base_dir", BASE_DIR)
            return self._send_json(check_github_update(base, self.config, force=force))

        if path == "/api/onboarding/update-manifest":
            return self._send_json(get_update_manifest(getattr(self.server, "app_base_dir", BASE_DIR)))

        if path.startswith("/api/onboarding/agent-file/"):
            fname = path.removeprefix("/api/onboarding/agent-file/")
            base = getattr(self.server, "app_base_dir", BASE_DIR)
            if fname in AGENT_FILES:
                return self._serve_static(base / fname)
            if fname.startswith("web/"):
                wname = fname.removeprefix("web/")
                if wname in WEB_FILES:
                    return self._serve_static(base / "web" / wname)
            return self._send_error_json("不允许下载该文件", HTTPStatus.FORBIDDEN)

        if path == "/api/topology/ping":
            raw, err = get_tailscale_status_raw()
            if raw is None:
                return self._send_error_json(err or "无法读取 Tailscale 状态", HTTPStatus.SERVICE_UNAVAILABLE)
            ips: list[str] = []
            for peer in (raw.get("Peer") or {}).values():
                if isinstance(peer, dict) and peer.get("Online"):
                    pips = peer.get("TailscaleIPs") or []
                    ipv4 = next((ip for ip in pips if "." in ip), "")
                    if ipv4:
                        ips.append(ipv4)
            return self._send_json({"results": ping_tailscale_peers(ips)})

        if self._maybe_proxy_get_head("GET", path, qs):
            return

        if path == "/api/files":
            return self._handle_list_files(qs)

        if path == "/api/search":
            return self._handle_search(qs)

        if path == "/api/grep":
            return self._handle_grep(qs)

        if path == "/api/analyze":
            return self._handle_analyze(qs)

        if path == "/api/thumb":
            return self._handle_thumb(qs)

        if path == "/api/dirsize":
            return self._handle_dirsize(qs)

        if path == "/api/symbol":
            return self._handle_symbol(qs)

        if path == "/api/git/status":
            return self._handle_git_status(qs)

        if path == "/api/git/diff":
            return self._handle_git_diff(qs)

        if path == "/api/term/poll":
            return self._handle_term_poll(qs)

        if path == "/api/video/stream":
            return self._handle_video_stream(qs)
        if path == "/api/video/hls/index.m3u8":
            return self._handle_video_hls_playlist(qs)
        if path == "/api/video/hls/seg":
            return self._handle_video_hls_segment(qs)

        if path == "/api/doc/view":
            return self._handle_doc_view(qs)

        if path.startswith("/api/media/"):
            return self._handle_media_path(path, head_only=False)

        if path == "/api/download":
            return self._handle_download(qs)

        self._send_error_json("接口不存在", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        self._cached_json_body = None
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if self._maybe_proxy_post(path, qs):
            return

        if path == "/api/upload":
            return self._handle_upload(qs)
        if path == "/api/save":
            return self._handle_save()
        if path == "/api/edit":
            return self._handle_edit()
        if path == "/api/shell":
            return self._handle_shell()
        if path == "/api/zip":
            return self._handle_zip()
        if path == "/api/batch":
            return self._handle_batch()
        if path == "/api/copy":
            return self._handle_copy()
        if path == "/api/term/start":
            return self._handle_term_start()
        if path == "/api/term/input":
            return self._handle_term_input()
        if path == "/api/term/close":
            return self._handle_term_close()
        if path == "/api/mkdir":
            return self._handle_mkdir()
        if path == "/api/rename":
            return self._handle_rename()
        if path == "/api/move":
            return self._handle_move()
        if path == "/api/delete":
            return self._handle_delete()
        if path == "/api/git/action":
            return self._handle_git_action()
        if path == "/api/onboarding/add-device":
            return self._handle_onboarding_add()
        if path == "/api/onboarding/remove-device":
            return self._handle_onboarding_remove()
        if path == "/api/onboarding/deploy-ssh":
            return self._handle_onboarding_deploy()
        if path == "/api/onboarding/promote-hub":
            return self._handle_onboarding_promote()
        if path == "/api/onboarding/demote-hub":
            return self._handle_onboarding_demote()
        if path == "/api/onboarding/service-control":
            return self._handle_onboarding_service_control()
        if path == "/api/onboarding/toggle-local-hub":
            return self._handle_onboarding_toggle_local()
        if path == "/api/onboarding/sync-hubs":
            return self._handle_onboarding_sync_hubs()
        if path == "/api/onboarding/sync-peers":
            return self._handle_onboarding_sync_peers()
        if path == "/api/onboarding/update-all":
            return self._handle_onboarding_update_all()
        if path == "/api/node/self-update":
            return self._handle_node_self_update()
        if path == "/api/update/config":
            return self._handle_update_config()
        if path == "/api/update/apply":
            return self._handle_update_apply()
        if path == "/api/cache/clear":
            return self._send_json(clear_all_caches())
        if path == "/api/cache/config":
            return self._handle_cache_config()
        if path == "/api/download/config":
            return self._handle_download_config()
        if path == "/api/ai/config":
            return self._handle_ai_config()
        if path == "/api/ai/test":
            return self._handle_ai_test()
        if path == "/api/ai/chat":
            return self._handle_ai_chat()
        if path == "/api/ai/execute-action":
            return self._handle_ai_execute_action()
        if path == "/api/tailnet/switch":
            return self._handle_tailnet_switch()

        self._send_error_json("接口不存在", HTTPStatus.NOT_FOUND)

    def _get_root_or_404(self, root_id: str) -> dict[str, str] | None:
        roots = get_allowed_roots(self.config)
        root = roots.get(root_id)
        if not root:
            self._send_error_json(f"存储根不存在或未挂载: {root_id}", HTTPStatus.NOT_FOUND)
            return None
        return root

    def _handle_list_files(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        show_hidden = (qs.get("show_hidden") or ["0"])[0] == "1"
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_dir():
                return self._send_error_json("目录不存在", HTTPStatus.NOT_FOUND)

            items: list[dict[str, Any]] = []
            with os.scandir(target) as it:
                for entry in it:
                    if entry.name in (".DS_Store", ".Spotlight-V100", ".Trashes", ".fseventsd"):
                        continue
                    if not show_hidden and entry.name.startswith("."):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        is_dir = entry.is_dir(follow_symlinks=False)
                        rel = (target / entry.name).relative_to(Path(root["path"]).resolve()).as_posix()
                        mime, _ = mimetypes.guess_type(entry.name)
                        category, has_thumb = classify_file(entry.name, is_dir)
                        cached_dir_size = None
                        if is_dir:
                            c = _DIR_SIZE_CACHE.get(str((target / entry.name).resolve()))
                            if c and c[0] > time.monotonic():
                                cached_dir_size = c[1]
                        items.append(
                            {
                                "name": entry.name,
                                "path": rel,
                                "is_dir": is_dir,
                                "size": cached_dir_size if is_dir else st.st_size,
                                "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                                "mime": mime or "application/octet-stream",
                                "category": category,
                                "has_thumb": has_thumb,
                            }
                        )
                    except OSError:
                        continue

            items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            cur_rel = "" if target == Path(root["path"]).resolve() else target.relative_to(Path(root["path"]).resolve()).as_posix()
            self._send_json({"root": root, "path": cur_rel, "items": items})
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"读取目录失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_search(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        query = (qs.get("q") or [""])[0].strip().lower()
        ftype = (qs.get("type") or ["all"])[0].lower()
        scope = (qs.get("scope") or ["root"])[0].lower()
        show_hidden = (qs.get("show_hidden") or ["0"])[0] == "1"
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            root_resolved = Path(root["path"]).resolve()
            start_dir = resolve_safe_path(root["path"], rel_path if scope == "dir" else "")
            if not start_dir.exists() or not start_dir.is_dir():
                return self._send_error_json("搜索目录不存在", HTTPStatus.NOT_FOUND)

            results: list[dict[str, Any]] = []
            max_results = 200
            deadline = time.monotonic() + 3.5
            truncated = False

            for dirpath, dirnames, filenames in os.walk(start_dir):
                if time.monotonic() > deadline:
                    truncated = True
                    break
                # Prune noisy system/dependency directories in-place.
                dirnames[:] = [
                    d for d in dirnames
                    if d not in SEARCH_SKIP_DIRS
                    and (show_hidden or not d.startswith("."))
                    and not (d == "Library" and Path(dirpath) == Path.home())
                    and not (dirpath == "/" and d in ("proc", "sys", "dev", "run"))
                ]
                cur = Path(dirpath)
                entries = [(d, True) for d in dirnames] + [(f, False) for f in filenames]
                for name, is_dir in entries:
                    if name in (".DS_Store", ".Spotlight-V100", ".Trashes", ".fseventsd"):
                        continue
                    if not show_hidden and name.startswith("."):
                        continue
                    if query and query not in name.lower():
                        continue
                    category, has_thumb = classify_file(name, is_dir)
                    if ftype != "all" and category != ftype:
                        continue
                    full = cur / name
                    try:
                        st = full.stat()
                        rel = full.relative_to(root_resolved).as_posix()
                        mime, _ = mimetypes.guess_type(name)
                        results.append(
                            {
                                "name": name,
                                "path": rel,
                                "is_dir": is_dir,
                                "size": 0 if is_dir else st.st_size,
                                "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                                "mime": mime or "application/octet-stream",
                                "category": category,
                                "has_thumb": has_thumb,
                            }
                        )
                    except OSError:
                        continue
                    if len(results) >= max_results:
                        truncated = True
                        break
                if truncated:
                    break

            results.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            self._send_json({"root": root, "query": query, "scope": scope, "truncated": truncated, "items": results})
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"搜索失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_symbol(self, qs: dict[str, list[str]]) -> None:
        """Language-aware cross-file definition finder inside a project folder."""
        root_id = (qs.get("root") or [""])[0]
        project_rel = (qs.get("project") or [""])[0]
        sym = (qs.get("sym") or [""])[0].strip()
        qual = (qs.get("qual") or [""])[0].strip()
        current_file = (qs.get("file") or [""])[0].strip()
        try:
            current_line = int((qs.get("line") or ["0"])[0] or "0")
        except ValueError:
            current_line = 0
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            proj_dir = resolve_safe_path(root["path"], project_rel)
            if not proj_dir.exists() or not proj_dir.is_dir():
                return self._send_error_json("项目目录不存在", HTTPStatus.NOT_FOUND)
            matches = find_symbol_definitions(
                root_dir=Path(root["path"]),
                proj_dir=proj_dir,
                sym=sym,
                current_file=current_file,
                current_line=current_line,
                qual=qual,
            )
            self._send_json({"symbol": sym, "matches": matches})
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"符号查找失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_git_status(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        project_rel = (qs.get("project") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            proj_dir = resolve_safe_path(root["path"], project_rel)
            if not proj_dir.exists() or not proj_dir.is_dir():
                return self._send_error_json("项目目录不存在", HTTPStatus.NOT_FOUND)
            self._send_json(git_status(proj_dir))
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"读取 Git 状态失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_git_diff(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        project_rel = (qs.get("project") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        staged = (qs.get("staged") or ["0"])[0] == "1"
        commit = (qs.get("commit") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            proj_dir = resolve_safe_path(root["path"], project_rel)
            if not proj_dir.exists() or not proj_dir.is_dir():
                return self._send_error_json("项目目录不存在", HTTPStatus.NOT_FOUND)
            self._send_json(git_diff(proj_dir, rel_path=rel_path, staged=staged, commit=commit))
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"读取 Diff 失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_git_action(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            project_rel = str(data.get("project") or "")
            proj_dir = resolve_safe_path(root["path"], project_rel)
            if not proj_dir.exists() or not proj_dir.is_dir():
                return self._send_error_json("项目目录不存在", HTTPStatus.NOT_FOUND)
            action = str(data.get("action") or "")
            res = git_action(proj_dir, action, data)
            self._send_json(res)
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"Git 操作失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _config_path(self) -> Path:
        return Path(getattr(self.server, "app_config_path", CONFIG_PATH))

    def _handle_onboarding_add(self) -> None:
        try:
            data = self._read_json_body()
            res = add_remote_device_to_config(self.config, data, self._config_path())
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"接入设备失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_tailnet_switch(self) -> None:
        try:
            data = self._read_json_body()
            res = switch_tailscale_profile(str(data.get("id") or ""))
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"切换局域网失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_remove(self) -> None:
        try:
            data = self._read_json_body()
            res = remove_remote_device_from_config(self.config, str(data.get("tailscale_ip") or ""), self._config_path())
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"移除设备失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_deploy(self) -> None:
        try:
            data = self._read_json_body()
            res = deploy_agent_via_ssh(BASE_DIR, self.config, data, self._config_path())
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_promote(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(promote_peer_to_hub(BASE_DIR, self.config, data, self._config_path()))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_demote(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(demote_peer_from_hub(self.config, data))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_service_control(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(control_remote_service_via_ssh(self.config, data))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_toggle_local(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(toggle_local_hub(self.config, bool(data.get("enable", True))))
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_sync_hubs(self) -> None:
        try:
            data = self._read_json_body() if int(self.headers.get("Content-Length") or 0) > 0 else {}
            target_ips = data.get("target_ips") if isinstance(data.get("target_ips"), list) else None
            self._send_json(sync_all_hubs(BASE_DIR, self.config, target_ips=target_ips))
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_sync_peers(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(apply_synced_peers(self.config, data, self._config_path()))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_onboarding_update_all(self) -> None:
        try:
            data = self._read_json_body() if int(self.headers.get("Content-Length") or 0) > 0 else {}
            target_ips = data.get("target_ips") if isinstance(data.get("target_ips"), list) else None
            self._send_json(update_all_nodes(getattr(self.server, "app_base_dir", BASE_DIR), self.config, target_ips=target_ips))
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_node_self_update(self) -> None:
        try:
            data = self._read_json_body()
            base = getattr(self.server, "app_base_dir", BASE_DIR)
            self._send_json(apply_self_update(base, data, httpd=self.server))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_update_config(self) -> None:
        try:
            data = self._read_json_body()
            self._send_json(save_auto_update_config(self.config, data, self._config_path()))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_update_apply(self) -> None:
        try:
            data = self._read_json_body()
            base = getattr(self.server, "app_base_dir", BASE_DIR)
            self._send_json(apply_github_update(base, self.config, data, httpd=self.server))
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_cache_config(self) -> None:
        try:
            data = self._read_json_body()
            mb = int(data.get("cache_max_mb") or DEFAULT_CACHE_MAX_MB)
            mb = max(64, min(65536, mb))
            self.config["cache_max_mb"] = mb
            from onboarding import save_config
            save_config(self.config, self._config_path())
            evicted = enforce_cache_lru(get_cache_max_bytes(self.config))
            stats = get_cache_stats(self.config)
            self._send_json({"ok": True, "cache_max_mb": mb, "stats": stats, "evicted": evicted, "message": f"缓存上限已保存为 {mb} MB"})
        except (TypeError, ValueError):
            self._send_error_json("缓存上限必须为有效数字（64–65536 MB）", HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _get_download_dir_info(self) -> dict[str, Any]:
        default_dir = str((Path.home() / "Downloads").resolve())
        raw_dir = str(self.config.get("download_dir") or "").strip()
        resolved = str(Path(raw_dir).expanduser().resolve()) if raw_dir else default_dir
        return {
            "ok": True,
            "download_dir": raw_dir or default_dir,
            "resolved_dir": resolved,
            "default_dir": default_dir,
            "is_default": not bool(raw_dir),
            "exists": Path(resolved).is_dir(),
        }

    def _handle_download_config(self) -> None:
        try:
            data = self._read_json_body()
            raw_dir = str(data.get("download_dir") or "").strip()
            if not raw_dir:
                self.config.pop("download_dir", None)
                from onboarding import save_config
                save_config(self.config, self._config_path())
                info = self._get_download_dir_info()
                info["message"] = "已恢复默认下载目录"
                return self._send_json(info)
            target = Path(raw_dir).expanduser().resolve()
            if target.exists() and not target.is_dir():
                return self._send_error_json("该路径不是文件夹", HTTPStatus.BAD_REQUEST)
            target.mkdir(parents=True, exist_ok=True)
            self.config["download_dir"] = str(target)
            from onboarding import save_config
            save_config(self.config, self._config_path())
            info = self._get_download_dir_info()
            info["message"] = f"下载目录已保存为 {target}"
            self._send_json(info)
        except OSError as exc:
            self._send_error_json(f"无法创建或访问该目录：{exc}", HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _local_server_port(self) -> int:
        try:
            return int(self.server.server_address[1])
        except Exception:
            return int(self.config.get("port", 8765))

    def _handle_ai_config(self) -> None:
        try:
            data = self._read_json_body()
            pub = update_ai_config(self.config, data)
            from onboarding import save_config
            save_config(self.config, self._config_path())
            pub["message"] = "AI 助手配置已保存"
            self._send_json(pub)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_ai_test(self) -> None:
        try:
            data = self._read_json_body()
            override = data if isinstance(data, dict) and (data.get("base_url") or data.get("model") or data.get("provider")) else None
            res = test_ai_connection(self.config, override=override)
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except RuntimeError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_ai_chat(self) -> None:
        try:
            data = self._read_json_body()
            history = data.get("messages") if isinstance(data.get("messages"), list) else []
            ui_context = data.get("context") if isinstance(data.get("context"), dict) else None
            res = run_ai_chat(self.config, history, ui_context, port=self._local_server_port())
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except RuntimeError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_ai_execute_action(self) -> None:
        try:
            data = self._read_json_body()
            name = str(data.get("name") or "").strip()
            arguments = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
            res = execute_confirmed_action(name, arguments, port=self._local_server_port())
            self._send_json(res)
        except ValueError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except RuntimeError as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_GATEWAY)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_grep(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        pattern = (qs.get("q") or [""])[0].strip()
        is_regex = (qs.get("regex") or ["0"])[0] == "1"
        case_sensitive = (qs.get("case") or ["0"])[0] == "1"
        if not pattern:
            return self._send_error_json("缺少搜索内容 q", HTTPStatus.BAD_REQUEST)
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            base_root = Path(root["path"]).resolve()
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists():
                return self._send_error_json("搜索路径不存在", HTTPStatus.NOT_FOUND)
            flags = 0 if case_sensitive else re.IGNORECASE
            rx = re.compile(pattern if is_regex else re.escape(pattern), flags)
        except re.error as exc:
            return self._send_error_json(f"正则表达式无效：{exc}", HTTPStatus.BAD_REQUEST)
        except PermissionError as exc:
            return self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)

        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".cache", "target"}
        matches: list[dict[str, Any]] = []
        files_scanned = 0
        max_matches = 80
        max_files = 1200

        def scan_file(fpath: Path) -> None:
            nonlocal files_scanned
            if files_scanned >= max_files or len(matches) >= max_matches:
                return
            try:
                st = fpath.stat()
                if st.st_size > 2 * 1024 * 1024:
                    return
                with fpath.open("rb") as fh:
                    head = fh.read(2048)
                    if b"\x00" in head:
                        return
                    rest = fh.read()
                text = (head + rest).decode("utf-8", errors="replace")
            except OSError:
                return
            files_scanned += 1
            rel = fpath.resolve().relative_to(base_root).as_posix()
            for lineno, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    matches.append({"path": rel, "line": lineno, "text": line[:260]})
                    if len(matches) >= max_matches:
                        break

        if target.is_file():
            scan_file(target)
        else:
            for cur_dir, dirnames, filenames in os.walk(target):
                dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
                for fn in filenames:
                    if fn.startswith("."):
                        continue
                    scan_file(Path(cur_dir) / fn)
                    if files_scanned >= max_files or len(matches) >= max_matches:
                        break
                if files_scanned >= max_files or len(matches) >= max_matches:
                    break

        self._send_json(
            {
                "root": root_id,
                "path": rel_path,
                "query": pattern,
                "files_scanned": files_scanned,
                "truncated": len(matches) >= max_matches or files_scanned >= max_files,
                "matches": matches,
            }
        )

    def _handle_analyze(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        min_mb = float((qs.get("min_mb") or ["0"])[0] or 0)
        min_bytes = int(max(0.0, min_mb) * 1024 * 1024)
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            base_root = Path(root["path"]).resolve()
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_dir():
                return self._send_error_json("目标目录不存在", HTTPStatus.NOT_FOUND)
        except PermissionError as exc:
            return self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)

        top_entries: list[dict[str, Any]] = []
        large_files: list[dict[str, Any]] = []
        total_files = 0
        total_bytes = 0
        max_walk_files = 15000
        truncated = False

        try:
            with os.scandir(target) as it:
                direct_children = list(it)
        except OSError as exc:
            return self._send_error_json(f"无法读取目录：{exc}", HTTPStatus.BAD_REQUEST)

        for entry in direct_children:
            if entry.name in (".DS_Store", ".Spotlight-V100", ".Trashes", ".fseventsd"):
                continue
            try:
                if entry.is_file(follow_symlinks=False):
                    sz = entry.stat(follow_symlinks=False).st_size
                    rel = (target / entry.name).resolve().relative_to(base_root).as_posix()
                    top_entries.append({"name": entry.name, "path": rel, "is_dir": False, "size": sz})
                    total_bytes += sz
                    total_files += 1
                    if sz >= min_bytes:
                        large_files.append({"path": rel, "size": sz})
                elif entry.is_dir(follow_symlinks=False):
                    dir_sz = 0
                    for cur_d, _dns, fns in os.walk(entry.path):
                        for fn in fns:
                            total_files += 1
                            if total_files > max_walk_files:
                                truncated = True
                                break
                            fp = Path(cur_d) / fn
                            try:
                                fsz = fp.stat(follow_symlinks=False).st_size
                                dir_sz += fsz
                                if fsz >= min_bytes:
                                    rel = fp.resolve().relative_to(base_root).as_posix()
                                    large_files.append({"path": rel, "size": fsz})
                            except OSError:
                                pass
                        if truncated:
                            break
                    rel = (target / entry.name).resolve().relative_to(base_root).as_posix()
                    top_entries.append({"name": entry.name, "path": rel, "is_dir": True, "size": dir_sz})
                    total_bytes += dir_sz
            except OSError:
                continue
            if truncated:
                break

        top_entries.sort(key=lambda x: x["size"], reverse=True)
        large_files.sort(key=lambda x: x["size"], reverse=True)
        self._send_json(
            {
                "root": root_id,
                "path": rel_path,
                "total_bytes": total_bytes,
                "total_files": total_files,
                "truncated": truncated,
                "top_entries": top_entries[:25],
                "large_files": large_files[:25],
            }
        )

    def _handle_edit(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            rel = str(data.get("path") or "").strip()
            old_text = data.get("old_text")
            new_text = data.get("new_text")
            replace_all = bool(data.get("replace_all", False))
            if not rel or not isinstance(old_text, str) or not old_text or not isinstance(new_text, str):
                return self._send_error_json("缺少必要参数 path / old_text / new_text", HTTPStatus.BAD_REQUEST)
            target = resolve_safe_path(root["path"], rel)
            if not target.exists() or not target.is_file():
                return self._send_error_json("目标文件不存在", HTTPStatus.NOT_FOUND)
            content = target.read_text(encoding="utf-8", errors="replace")
            occurrences = content.count(old_text)
            if occurrences == 0:
                return self._send_error_json("未在文件中找到匹配的原代码片段（请检查缩进与上下文）", HTTPStatus.BAD_REQUEST)
            if occurrences > 1 and not replace_all:
                return self._send_error_json(
                    f"原代码片段在文件中出现了 {occurrences} 次，请提供更多上下文或设置 replace_all=true",
                    HTTPStatus.BAD_REQUEST,
                )
            updated = content.replace(old_text, new_text) if replace_all else content.replace(old_text, new_text, 1)
            tmp = target.with_name(f".{target.name}.tmp.{uuid.uuid4().hex[:6]}")
            tmp.write_text(updated, encoding="utf-8")
            os.replace(tmp, target)
            diff_lines = list(
                difflib.unified_diff(
                    content.splitlines(),
                    updated.splitlines(),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                    lineterm="",
                    n=2,
                )
            )
            self._send_json(
                {
                    "ok": True,
                    "path": rel,
                    "replacements": occurrences if replace_all else 1,
                    "diff": "\n".join(diff_lines[:120]),
                    "message": f"已局部更新 {rel}（替换 {occurrences if replace_all else 1} 处）",
                }
            )
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_shell(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            rel = str(data.get("path") or "").strip()
            command = str(data.get("command") or "").strip()
            timeout = min(60, max(3, int(data.get("timeout") or 30)))
            if not command:
                return self._send_error_json("缺少要执行的命令 command", HTTPStatus.BAD_REQUEST)
            cwd = resolve_safe_path(root["path"], rel)
            if not cwd.exists() or not cwd.is_dir():
                return self._send_error_json("工作目录不存在", HTTPStatus.NOT_FOUND)
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            self._send_json(
                {
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "cwd": str(cwd),
                    "stdout": (proc.stdout or "")[:12000],
                    "stderr": (proc.stderr or "")[:8000],
                    "message": f"命令执行完成（退出码 {proc.returncode}）",
                }
            )
        except subprocess.TimeoutExpired as exc:
            self._send_json(
                {
                    "ok": False,
                    "returncode": -1,
                    "stdout": ((exc.stdout or "") if isinstance(exc.stdout, str) else "")[:6000],
                    "stderr": f"命令执行超时（超过 {exc.timeout}s）",
                    "message": f"命令执行超时（{exc.timeout}s）",
                }
            )
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_zip(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            action = str(data.get("action") or "").strip().lower()
            base_root = Path(root["path"]).resolve()
            if action == "compress":
                paths = data.get("paths") or []
                dest_zip = str(data.get("dest_zip") or "").strip()
                if not paths or not dest_zip:
                    return self._send_error_json("压缩需要 paths 列表与 dest_zip 路径", HTTPStatus.BAD_REQUEST)
                if not dest_zip.lower().endswith(".zip"):
                    dest_zip += ".zip"
                zip_target = resolve_safe_path(root["path"], dest_zip)
                zip_target.parent.mkdir(parents=True, exist_ok=True)
                count = 0
                with zipfile.ZipFile(zip_target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for rel_item in paths:
                        src = resolve_safe_path(root["path"], str(rel_item))
                        if not src.exists():
                            continue
                        if src.is_file():
                            zf.write(src, arcname=src.name)
                            count += 1
                        elif src.is_dir():
                            for cur_d, _dns, fns in os.walk(src):
                                for fn in fns:
                                    fp = Path(cur_d) / fn
                                    arc = Path(src.name) / fp.relative_to(src)
                                    zf.write(fp, arcname=arc.as_posix())
                                    count += 1
                self._send_json(
                    {
                        "ok": True,
                        "dest_zip": zip_target.resolve().relative_to(base_root).as_posix(),
                        "file_count": count,
                        "message": f"已打包 {count} 个文件到 {dest_zip}",
                    }
                )
                return

            if action == "extract":
                zip_rel = str(data.get("zip_path") or "").strip()
                dest_dir_rel = str(data.get("dest_dir") or "").strip()
                if not zip_rel:
                    return self._send_error_json("解压需要 zip_path", HTTPStatus.BAD_REQUEST)
                zip_src = resolve_safe_path(root["path"], zip_rel)
                if not zip_src.exists() or not zip_src.is_file():
                    return self._send_error_json("压缩包不存在", HTTPStatus.NOT_FOUND)
                dest_dir = resolve_safe_path(root["path"], dest_dir_rel or str(Path(zip_rel).parent))
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_resolved = dest_dir.resolve()
                extracted = 0
                with zipfile.ZipFile(zip_src, "r") as zf:
                    for info in zf.infolist():
                        out_path = (dest_resolved / info.filename).resolve()
                        if dest_resolved != out_path and dest_resolved not in out_path.parents:
                            raise PermissionError(f"压缩包包含非法路径：{info.filename}")
                        if info.is_dir():
                            out_path.mkdir(parents=True, exist_ok=True)
                        else:
                            out_path.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(info, "r") as src_f, out_path.open("wb") as dst_f:
                                shutil.copyfileobj(src_f, dst_f)
                            extracted += 1
                self._send_json(
                    {
                        "ok": True,
                        "dest_dir": dest_resolved.relative_to(base_root).as_posix() if dest_resolved != base_root else "",
                        "file_count": extracted,
                        "message": f"已解压 {extracted} 个文件到 {dest_dir_rel or '/'}",
                    }
                )
                return

            self._send_error_json("action 仅支持 compress 或 extract", HTTPStatus.BAD_REQUEST)
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except zipfile.BadZipFile:
            self._send_error_json("无效的 ZIP 压缩包文件", HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_batch(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            ops = data.get("ops") or []
            if not isinstance(ops, list) or not ops:
                return self._send_error_json("缺少批量操作列表 ops", HTTPStatus.BAD_REQUEST)
            if len(ops) > 200:
                return self._send_error_json("单次批量操作最多支持 200 项", HTTPStatus.BAD_REQUEST)
            done = 0
            errors: list[str] = []
            for op in ops:
                if not isinstance(op, dict):
                    continue
                otype = str(op.get("type") or "").strip().lower()
                try:
                    if otype == "mkdir":
                        parent = resolve_safe_path(root["path"], str(op.get("path") or ""))
                        name = str(op.get("name") or "").strip()
                        if not name or "/" in name or "\\" in name:
                            raise ValueError(f"非法文件夹名：{name}")
                        (parent / name).mkdir(parents=True, exist_ok=True)
                        done += 1
                    elif otype == "move":
                        src = resolve_safe_path(root["path"], str(op.get("path") or ""))
                        dst_dir = resolve_safe_path(root["path"], str(op.get("target_dir") or ""))
                        dst_dir.mkdir(parents=True, exist_ok=True)
                        dst = dst_dir / src.name
                        if dst.exists():
                            raise FileExistsError(f"目标已存在：{dst.name}")
                        shutil.move(str(src), str(dst))
                        done += 1
                    elif otype == "rename":
                        src = resolve_safe_path(root["path"], str(op.get("path") or ""))
                        new_name = str(op.get("new_name") or "").strip()
                        if not new_name or "/" in new_name or "\\" in new_name:
                            raise ValueError(f"非法文件名：{new_name}")
                        dst = src.parent / new_name
                        if dst.exists():
                            raise FileExistsError(f"目标已存在：{new_name}")
                        src.rename(dst)
                        done += 1
                    else:
                        errors.append(f"不支持的操作类型：{otype}")
                except Exception as exc:
                    errors.append(f"{op.get('path') or op.get('name')}: {exc}")
            self._send_json(
                {
                    "ok": len(errors) == 0,
                    "done": done,
                    "failed": len(errors),
                    "errors": errors[:20],
                    "message": f"批量操作完成：成功 {done} 项" + (f"，失败 {len(errors)} 项" if errors else ""),
                }
            )
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_copy(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            src_rel = str(data.get("path") or "").strip()
            dst_rel = str(data.get("dest_path") or "").strip()
            if not src_rel or not dst_rel:
                return self._send_error_json("缺少 path 或 dest_path", HTTPStatus.BAD_REQUEST)
            src = resolve_safe_path(root["path"], src_rel)
            dst = resolve_safe_path(root["path"], dst_rel)
            if not src.exists():
                return self._send_error_json("源文件/目录不存在", HTTPStatus.NOT_FOUND)
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            self._send_json({"ok": True, "message": f"已复制 {src_rel} → {dst_rel}"})
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_save(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            rel = str(data.get("path") or "")
            content = data.get("content")
            if not isinstance(content, str):
                return self._send_error_json("无效的文件内容", HTTPStatus.BAD_REQUEST)
            target = resolve_safe_path(root["path"], rel)
            if not target.exists() or not target.is_file():
                return self._send_error_json("目标文件不存在", HTTPStatus.NOT_FOUND)
            tmp = target.with_name(f".{target.name}.saving")
            tmp.write_text(content, encoding="utf-8")
            tmp.replace(target)
            self._send_json({"ok": True, "size": target.stat().st_size})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"保存失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    @staticmethod
    def _get_video_lock(key: str) -> threading.Lock:
        with _VIDEO_LOCKS_GUARD:
            lock = _VIDEO_TRANSCODE_LOCKS.get(key)
            if lock is None:
                lock = threading.Lock()
                _VIDEO_TRANSCODE_LOCKS[key] = lock
            return lock

    def _serve_file_with_range(self, target: Path, ctype: str, inline: bool, head_only: bool = False) -> None:
        st = target.stat()
        file_size = st.st_size
        encoded_name = quote(target.name)

        range_header = self.headers.get("Range")
        start = 0
        end = file_size - 1
        status = HTTPStatus.OK

        if range_header and range_header.startswith("bytes=") and file_size > 0:
            range_spec = range_header.removeprefix("bytes=").split(",")[0].strip()
            parts = range_spec.split("-")
            if len(parts) == 2:
                if parts[0]:
                    start = int(parts[0])
                    end = int(parts[1]) if parts[1] else file_size - 1
                else:
                    suffix = int(parts[1])
                    start = max(0, file_size - suffix)
                    end = file_size - 1
                # RFC 9110 §14.1.2: clamp end to last byte instead of failing with 416 (required by iOS Safari)
                end = min(end, file_size - 1)
                if inline and (end - start + 1) > MAX_INLINE_RANGE:
                    end = start + MAX_INLINE_RANGE - 1
                if start < 0 or start >= file_size or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT

        try:
            self.connection.setsockopt(6, 1, 1)  # IPPROTO_TCP=6, TCP_NODELAY=1
        except OSError:
            pass

        content_len = (end - start + 1) if file_size > 0 else 0
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_len))
        self.send_header("ETag", f'W/"{st.st_mtime_ns}-{file_size}"')
        self.send_header("Last-Modified", formatdate(st.st_mtime, usegmt=True))
        self.send_header("Cache-Control", "no-transform")
        if not inline:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{encoded_name}")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()

        if head_only or content_len == 0:
            return

        with target.open("rb") as f:
            f.seek(start)
            remaining = content_len
            while remaining > 0:
                chunk = f.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _handle_video_stream(self, qs: dict[str, list[str]], head_only: bool = False) -> None:
        """Transcode non-native or iOS-incompatible videos to H.264 yuv420p + AAC MP4 via ffmpeg."""
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_file():
                return self._send_error_json("视频文件不存在", HTTPStatus.NOT_FOUND)
            ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
            if not Path(ffmpeg_bin).exists():
                return self._send_error_json("未找到 ffmpeg，无法转码播放此格式", HTTPStatus.SERVICE_UNAVAILABLE)

            ua = (self.headers.get("User-Agent") or "").lower()
            needs_range_mp4 = (
                head_only
                or bool(self.headers.get("Range"))
                or any(k in ua for k in ("iphone", "ipad", "ipod", "mobile", "safari"))
            )

            if needs_range_mp4:
                quality = (qs.get("q") or ["1080p"])[0]
                use_hevc = any(k in ua for k in ("iphone", "ipad", "ipod", "safari", "macintosh")) and "chrome" not in ua and "firefox" not in ua
                codec_tag = "hevc" if use_hevc else "h264"
                st = target.stat()
                key = hashlib.sha256(f"{target}:{st.st_mtime_ns}:{st.st_size}:{quality}:{codec_tag}:v3".encode()).hexdigest()[:24]
                VIDEO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cached = VIDEO_CACHE_DIR / f"{key}.mp4"
                lock = self._get_video_lock(key)
                with lock:
                    if not (cached.exists() and cached.stat().st_size > 0):
                        tmp_out = VIDEO_CACHE_DIR / f".{key}.{uuid.uuid4().hex[:6]}.mp4"
                        if quality == "720p":
                            vf_args = ["-vf", "scale=-2:'min(720,ih)',fps=30"]
                            br_args = ["-b:v", "1400k", "-maxrate", "1800k", "-bufsize", "3600k"]
                            a_br = "96k"
                        else:  # 1080p default
                            vf_args = ["-vf", "scale=-2:'min(1080,ih)',fps=30"]
                            br_args = ["-b:v", "2200k", "-maxrate", "2800k", "-bufsize", "5600k"]
                            a_br = "128k"

                        encoders: list[list[str]] = []
                        if use_hevc:
                            encoders.append(["-c:v", "hevc_videotoolbox", "-tag:v", "hvc1", *br_args])
                        encoders.append(["-c:v", "h264_videotoolbox", *br_args])
                        encoders.append(["-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "main", "-level", "4.0", *br_args])

                        ok = False
                        for enc_args in encoders:
                            tmp_out.unlink(missing_ok=True)
                            cmd = [
                                ffmpeg_bin, "-y", "-i", str(target),
                                *vf_args,
                                *enc_args,
                                "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-b:a", a_br, "-ac", "2",
                                "-movflags", "+faststart",
                                str(tmp_out),
                            ]
                            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
                            if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
                                ok = True
                                break
                        if not ok:
                            tmp_out.unlink(missing_ok=True)
                            return self._send_error_json("视频转码失败", HTTPStatus.INTERNAL_SERVER_ERROR)
                        tmp_out.replace(cached)
                        threading.Thread(
                            target=enforce_cache_lru,
                            args=(get_cache_max_bytes(self.config), {cached.name}),
                            daemon=True,
                        ).start()
                _touch_cache_entry(cached)
                return self._serve_file_with_range(cached, "video/mp4", inline=True, head_only=head_only)

            proc = subprocess.Popen(
                [
                    ffmpeg_bin,
                    "-i",
                    str(target),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-pix_fmt",
                    "yuv420p",
                    "-crf",
                    "23",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    "-movflags",
                    "frag_keyframe+empty_moov+faststart",
                    "-f",
                    "mp4",
                    "pipe:1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                assert proc.stdout is not None
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if proc.poll() is None:
                    proc.terminate()
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"视频流错误: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _start_hls_transcode(self, ffmpeg_bin: str, target: Path, hls_dir: Path, key: str, quality: str) -> None:
        """Spawn a non-blocking ffmpeg process producing 4s HLS segments atomically."""
        if quality == "720p":
            vf_args = ["-vf", "scale=-2:'min(720,ih)',fps=30"]
            br_args = ["-b:v", "1400k", "-maxrate", "1800k", "-bufsize", "3600k"]
            a_br = "96k"
        else:
            vf_args = ["-vf", "scale=-2:'min(1080,ih)',fps=30"]
            br_args = ["-b:v", "2200k", "-maxrate", "2800k", "-bufsize", "5600k"]
            a_br = "128k"

        hls_dir.mkdir(parents=True, exist_ok=True)
        playlist_path = hls_dir / "index.m3u8"
        seg_pattern = str(hls_dir / "seg_%05d.ts")

        encoders: list[list[str]] = []
        if sys.platform == "darwin":
            encoders.append(["-c:v", "h264_videotoolbox", *br_args])
        encoders.append(["-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "main", "-level", "4.0", *br_args])

        def _launch(enc_args: list[str]) -> subprocess.Popen[Any]:
            cmd = [
                ffmpeg_bin,
                "-y",
                "-i", str(target),
                *vf_args,
                *enc_args,
                "-pix_fmt", "yuv420p",
                "-g", "60",
                "-sc_threshold", "0",
                "-c:a", "aac", "-b:a", a_br, "-ac", "2",
                "-f", "hls",
                "-hls_time", "4",
                "-hls_list_size", "0",
                "-hls_playlist_type", "event",
                "-hls_flags", "independent_segments+temp_file",
                "-hls_segment_filename", seg_pattern,
                str(playlist_path),
            ]
            return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        proc = _launch(encoders[0])
        # If hardware encoder fails immediately (within 0.8s), fall back to libx264.
        if len(encoders) > 1:
            deadline = time.time() + 0.8
            while time.time() < deadline:
                rc = proc.poll()
                if rc is not None:
                    if rc != 0:
                        proc = _launch(encoders[1])
                    break
                time.sleep(0.1)

        with _HLS_PROCS_LOCK:
            _HLS_PROCS[key] = proc

    def _handle_video_hls_playlist(self, qs: dict[str, list[str]], head_only: bool = False) -> None:
        """Return an HLS .m3u8 playlist with live progressive transcoding (2-3s startup)."""
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        quality = (qs.get("q") or ["1080p"])[0]
        if quality not in ("720p", "1080p"):
            quality = "1080p"
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_file():
                return self._send_error_json("视频文件不存在", HTTPStatus.NOT_FOUND)
            ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
            if not Path(ffmpeg_bin).exists():
                return self._send_error_json("未找到 ffmpeg，无法进行 HLS 转码", HTTPStatus.SERVICE_UNAVAILABLE)

            st = target.stat()
            key = hashlib.sha256(f"{target}:{st.st_mtime_ns}:{st.st_size}:{quality}:hls_v1".encode()).hexdigest()[:24]
            VIDEO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            hls_dir = VIDEO_CACHE_DIR / f"hls_{key}"
            playlist_path = hls_dir / "index.m3u8"

            lock = self._get_video_lock(f"hls:{key}")
            with lock:
                already_done = playlist_path.is_file() and "#EXT-X-ENDLIST" in playlist_path.read_text(encoding="utf-8", errors="replace")
                with _HLS_PROCS_LOCK:
                    existing_proc = _HLS_PROCS.get(key)
                    running = existing_proc is not None and existing_proc.poll() is None
                if not already_done and not running:
                    if hls_dir.exists():
                        shutil.rmtree(hls_dir, ignore_errors=True)
                    threading.Thread(
                        target=enforce_cache_lru,
                        args=(get_cache_max_bytes(self.config), {f"hls_{key}"}),
                        daemon=True,
                    ).start()
                    self._start_hls_transcode(ffmpeg_bin, target, hls_dir, key, quality)

            # Wait briefly for the first segment to appear (typically 1.5-2.5s)
            raw_m3u8 = ""
            deadline = time.time() + 12.0
            while time.time() < deadline:
                if playlist_path.is_file():
                    txt = playlist_path.read_text(encoding="utf-8", errors="replace")
                    if ".ts" in txt:
                        raw_m3u8 = txt
                        break
                with _HLS_PROCS_LOCK:
                    p = _HLS_PROCS.get(key)
                    if p is not None and p.poll() is not None and not playlist_path.is_file():
                        break
                time.sleep(0.2)

            if not raw_m3u8:
                return self._send_error_json("HLS 切片初始化超时或转码失败", HTTPStatus.INTERNAL_SERVER_ERROR)

            _touch_cache_entry(hls_dir)
            # Rewrite segment filenames to API URLs with original client root so remote proxies route cleanly.
            seg_root = (qs.get("orig_root") or [root_id])[0]
            rewritten_lines: list[str] = []
            for line in raw_m3u8.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and _HLS_SEG_RE.match(stripped):
                    rewritten_lines.append(
                        f"/api/video/hls/seg?root={quote(seg_root, safe='')}&key={key}&seg={stripped}"
                    )
                else:
                    rewritten_lines.append(line)
            body = ("\n".join(rewritten_lines) + "\n").encode("utf-8")

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"HLS 播放列表错误: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_video_hls_segment(self, qs: dict[str, list[str]], head_only: bool = False) -> None:
        """Serve an individual HLS .ts segment."""
        key = (qs.get("key") or [""])[0].strip()
        seg = (qs.get("seg") or [""])[0].strip()
        if not _HLS_KEY_RE.match(key) or not _HLS_SEG_RE.match(seg):
            return self._send_error_json("无效的分片参数", HTTPStatus.BAD_REQUEST)
        hls_dir = VIDEO_CACHE_DIR / f"hls_{key}"
        seg_path = hls_dir / seg
        deadline = time.time() + 6.0
        while not seg_path.is_file() and time.time() < deadline:
            time.sleep(0.15)
        if not seg_path.is_file():
            return self._send_error_json("视频分片不存在或尚未生成", HTTPStatus.NOT_FOUND)
        _touch_cache_entry(hls_dir)
        data = seg_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _send_html(self, body: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    @staticmethod
    def _col_letters_to_idx(ref: str) -> int:
        letters = "".join(ch for ch in ref if ch.isalpha()).upper()
        idx = 0
        for ch in letters:
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
        return max(0, idx - 1)

    @classmethod
    def _render_xlsx_html(cls, target: Path) -> str:
        with zipfile.ZipFile(target) as zf:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.findall(".//{*}si"):
                    shared.append("".join(t.text or "" for t in si.findall(".//{*}t")))

            rels: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in zf.namelist():
                rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rroot.findall(".//{*}Relationship"):
                    rid = rel.attrib.get("Id", "")
                    tgt = rel.attrib.get("Target", "").lstrip("/")
                    if rid and tgt:
                        rels[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"

            sheets: list[tuple[str, str]] = []
            if "xl/workbook.xml" in zf.namelist():
                wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                for idx, sh in enumerate(wroot.findall(".//{*}sheet"), start=1):
                    name = sh.attrib.get("name") or f"Sheet{idx}"
                    rid = ""
                    for k, v in sh.attrib.items():
                        if k.endswith("}id") or k == "r:id":
                            rid = v
                            break
                    spath = rels.get(rid, f"xl/worksheets/sheet{idx}.xml")
                    if spath in zf.namelist():
                        sheets.append((name, spath))
            if not sheets:
                for n in sorted(zf.namelist()):
                    if re.match(r"xl/worksheets/sheet\d+\.xml$", n):
                        sheets.append((Path(n).stem, n))

            tabs_html: list[str] = []
            panes_html: list[str] = []
            for s_idx, (sname, spath) in enumerate(sheets):
                sroot = ET.fromstring(zf.read(spath))
                rows_data: list[list[str]] = []
                max_cols = 0
                for row_el in sroot.findall(".//{*}sheetData/{*}row")[:2000]:
                    row_vals: dict[int, str] = {}
                    for c_el in row_el.findall("{*}c"):
                        ref = c_el.attrib.get("r", "")
                        col_i = cls._col_letters_to_idx(ref) if ref else len(row_vals)
                        ctype = c_el.attrib.get("t", "")
                        val = ""
                        if ctype == "s":
                            v_el = c_el.find("{*}v")
                            if v_el is not None and v_el.text and v_el.text.isdigit():
                                si = int(v_el.text)
                                val = shared[si] if si < len(shared) else ""
                        elif ctype == "inlineStr":
                            val = "".join(t.text or "" for t in c_el.findall(".//{*}t"))
                        elif ctype == "b":
                            v_el = c_el.find("{*}v")
                            val = "TRUE" if (v_el is not None and v_el.text == "1") else "FALSE"
                        else:
                            v_el = c_el.find("{*}v")
                            val = v_el.text or "" if v_el is not None else ""
                        row_vals[col_i] = val
                        if col_i + 1 > max_cols:
                            max_cols = col_i + 1
                    if row_vals:
                        rows_data.append([row_vals.get(i, "") for i in range(max_cols)])
                    else:
                        rows_data.append([])

                active_cls = " active" if s_idx == 0 else ""
                tabs_html.append(
                    f'<button class="tab{active_cls}" onclick="showSheet({s_idx})">{html_lib.escape(sname)}</button>'
                )
                tr_list: list[str] = []
                for r_i, r_vals in enumerate(rows_data):
                    padded = r_vals + [""] * (max_cols - len(r_vals))
                    tag = "th" if r_i == 0 else "td"
                    cells = "".join(f"<{tag}>{html_lib.escape(v)}</{tag}>" for v in padded)
                    tr_list.append(f"<tr><td class=\"rn\">{r_i + 1}</td>{cells}</tr>")
                table_html = (
                    f"<table><tbody>{''.join(tr_list)}</tbody></table>"
                    if tr_list
                    else '<div class="empty">此工作表为空</div>'
                )
                panes_html.append(f'<div class="pane{active_cls}" id="sheet-{s_idx}">{table_html}</div>')

        return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
body{{margin:0;background:#0b1120;color:#e2e8f0;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-size:13px;}}
.tabs{{position:sticky;top:0;z-index:5;display:flex;gap:6px;padding:10px 14px;background:#0f172a;border-bottom:1px solid #263247;overflow-x:auto;}}
.tab{{background:#1e293b;color:#cbd5e1;border:1px solid #334155;border-radius:6px;padding:5px 12px;cursor:pointer;font-size:12.5px;white-space:nowrap;}}
.tab.active{{background:#2563eb;border-color:#60a5fa;color:#fff;font-weight:600;}}
.pane{{display:none;padding:14px;overflow:auto;}}
.pane.active{{display:block;}}
table{{border-collapse:collapse;background:#111827;min-width:100%;}}
th,td{{border:1px solid #263247;padding:6px 10px;text-align:left;white-space:pre-wrap;max-width:420px;word-break:break-word;}}
th{{background:#1e293b;color:#f8fafc;font-weight:600;}}
tr:nth-child(even) td{{background:rgba(30,41,59,0.35);}}
td.rn{{background:#0f172a!important;color:#64748b;text-align:right;width:36px;user-select:none;font-family:ui-monospace,monospace;font-size:11.5px;}}
.empty{{padding:40px;text-align:center;color:#94a3b8;}}
</style></head><body>
<div class="tabs">{''.join(tabs_html)}</div>
{''.join(panes_html)}
<script>function showSheet(i){{document.querySelectorAll('.tab').forEach((b,idx)=>b.classList.toggle('active',idx===i));document.querySelectorAll('.pane').forEach((p,idx)=>p.classList.toggle('active',idx===i));}}</script>
</body></html>"""

    @staticmethod
    def _render_pptx_html(target: Path) -> str:
        img_mimes = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".svg": "image/svg+xml",
            ".bmp": "image/bmp",
        }
        slides_html: list[str] = []
        with zipfile.ZipFile(target) as zf:
            names_set = set(zf.namelist())
            slide_files = [
                n for n in names_set if re.match(r"ppt/slides/slide\d+\.xml$", n)
            ]
            slide_files.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]
            for idx, sfile in enumerate(slide_files, start=1):
                root = ET.fromstring(zf.read(sfile))
                paras: list[str] = []
                for p_el in root.findall(".//{*}p"):
                    txt = "".join(t.text or "" for t in p_el.findall(".//{*}t")).strip()
                    if txt:
                        paras.append(f"<p>{html_lib.escape(txt)}</p>")

                # Extract embedded slide images via slide _rels
                rels_path = f"ppt/slides/_rels/{posixpath.basename(sfile)}.rels"
                rid_map: dict[str, str] = {}
                if rels_path in names_set:
                    rroot = ET.fromstring(zf.read(rels_path))
                    for rel in rroot.findall(".//{*}Relationship"):
                        rid = rel.attrib.get("Id", "")
                        rtgt = rel.attrib.get("Target", "")
                        if rid and rtgt and not rtgt.startswith(("http://", "https://")):
                            norm = posixpath.normpath(posixpath.join("ppt/slides", rtgt)).lstrip("/")
                            rid_map[rid] = norm

                imgs_html: list[str] = []
                seen_imgs: set[str] = set()
                for blip in root.findall(".//{*}blip"):
                    rid = ""
                    for k, v in blip.attrib.items():
                        if k.endswith("}embed") or k == "r:embed":
                            rid = v
                            break
                    mpath = rid_map.get(rid, "")
                    if not mpath or mpath in seen_imgs or mpath not in names_set:
                        continue
                    seen_imgs.add(mpath)
                    mext = posixpath.splitext(mpath)[1].lower()
                    mime = img_mimes.get(mext)
                    if not mime:
                        continue
                    raw = zf.read(mpath)
                    if len(raw) > 8 * 1024 * 1024:
                        continue
                    b64 = base64.b64encode(raw).decode("ascii")
                    imgs_html.append(f'<img class="simg" src="data:{mime};base64,{b64}" loading="lazy" alt="">')

                img_block = f'<div class="simgs">{"".join(imgs_html)}</div>' if imgs_html else ""
                body = ("".join(paras) + img_block) or '<p class="muted">（空白幻灯片）</p>'
                slides_html.append(
                    f'<section class="slide"><div class="snum">第 {idx} 页</div>{body}</section>'
                )
        return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
body{{margin:0;padding:24px;background:#0b1120;color:#1e293b;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;}}
.slide{{max-width:920px;margin:0 auto 20px;background:#fff;border-radius:10px;padding:26px 34px;box-shadow:0 8px 24px rgba(0,0,0,0.35);line-height:1.7;}}
.snum{{font-size:12px;font-weight:700;color:#2563eb;margin-bottom:10px;border-bottom:1px solid #e2e8f0;padding-bottom:6px;}}
p{{margin:6px 0;font-size:14.5px;}} .muted{{color:#94a3b8;}}
.simgs{{display:flex;flex-wrap:wrap;gap:12px;margin-top:14px;align-items:flex-start;}}
.simg{{max-width:100%;max-height:520px;object-fit:contain;border-radius:6px;border:1px solid #e2e8f0;background:#f8fafc;}}
</style></head><body>{''.join(slides_html) or '<div class="slide">未解析到幻灯片内容</div>'}</body></html>"""

    @staticmethod
    def _find_soffice() -> str | None:
        found = shutil.which("soffice")
        if found:
            return found
        for candidate in (
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
            "/opt/homebrew/bin/soffice",
            "/usr/local/bin/soffice",
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(candidate).exists():
                return candidate
        return None

    @classmethod
    def _convert_office_to_pdf(cls, target: Path) -> Path | None:
        soffice = cls._find_soffice()
        if not soffice:
            return None
        st = target.stat()
        key = hashlib.sha256(f"{target}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:24]
        DOC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cached = DOC_CACHE_DIR / f"{key}.pdf"
        if cached.exists() and cached.stat().st_size > 0:
            return cached

        with tempfile.TemporaryDirectory(prefix="td-lo-") as tmpdir:
            tmp_path = Path(tmpdir)
            profile_dir = tmp_path / "profile"
            out_dir = tmp_path / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--nologo",
                    "--nofirststartwizard",
                    "--norestore",
                    f"-env:UserInstallation=file://{profile_dir}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(out_dir),
                    str(target),
                ],
                capture_output=True,
                timeout=45,
            )
            if proc.returncode != 0:
                return None
            pdfs = list(out_dir.glob("*.pdf"))
            if not pdfs:
                return None
            tmp_dest = DOC_CACHE_DIR / f".{key}.{uuid.uuid4().hex[:6]}.pdf"
            shutil.copy2(pdfs[0], tmp_dest)
            tmp_dest.replace(cached)
            return cached

    def _send_pdf_file(self, pdf_path: Path, display_name: str) -> None:
        data = pdf_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{quote(display_name + '.pdf')}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_doc_view(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_file():
                return self._send_html("<p style='color:#f87171;padding:24px'>文件不存在</p>", HTTPStatus.NOT_FOUND)
            ext = target.suffix.lower()

            # Prefer LibreOffice headless PDF conversion for 100% layout fidelity
            if ext in OFFICE_CONVERT_EXTS:
                pdf_path = self._convert_office_to_pdf(target)
                if pdf_path is not None:
                    return self._send_pdf_file(pdf_path, target.stem)

            if ext == ".xlsx":
                return self._send_html(self._render_xlsx_html(target))

            if ext == ".pptx":
                return self._send_html(self._render_pptx_html(target))

            if ext in {".docx", ".doc", ".rtf", ".odt"}:
                textutil_bin = shutil.which("textutil") or "/usr/bin/textutil"
                if Path(textutil_bin).exists():
                    proc = subprocess.run(
                        [textutil_bin, "-convert", "html", "-stdout", str(target)],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        cleaned = re.sub(r"(?is)<script.*?>.*?</script>", "", proc.stdout)
                        paper_css = (
                            "<style>"
                            "html{background:#0b1120;padding:20px 14px;}"
                            "body{max-width:860px;margin:0 auto;padding:34px 44px;background:#fff;color:#1e293b;"
                            "border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,0.4);line-height:1.72;"
                            "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;}"
                            "table{border-collapse:collapse;width:100%;margin:12px 0;}"
                            "td,th{border:1px solid #cbd5e1;padding:6px 10px;}"
                            "img{max-width:100%;height:auto;}"
                            "</style>"
                        )
                        if "</head>" in cleaned.lower():
                            cleaned = re.sub(r"(?i)</head>", paper_css + "</head>", cleaned, count=1)
                        else:
                            cleaned = paper_css + cleaned
                        return self._send_html(cleaned)

                return self._send_html(
                    "<p style='color:#f87171;padding:24px;font-family:sans-serif'>无法转换此文档，请点击右上角下载查看</p>",
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                )

            return self._send_html(
                "<p style='color:#94a3b8;padding:24px;font-family:sans-serif'>暂不支持在线打开此格式，请点击右上角下载</p>",
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )
        except PermissionError as exc:
            self._send_html(f"<p style='color:#f87171;padding:24px'>{html_lib.escape(str(exc))}</p>", HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_html(f"<p style='color:#f87171;padding:24px'>解析失败: {html_lib.escape(str(exc))}</p>", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_term_start(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            proj = str(data.get("project") or "")
            cwd = resolve_safe_path(root["path"], proj)
            if not cwd.exists() or not cwd.is_dir():
                cwd = Path(root["path"]).resolve()
            sid = _create_term_session(cwd)
            self._send_json({"ok": True, "session_id": sid, "cwd": str(cwd)})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"启动终端失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_term_input(self) -> None:
        try:
            data = self._read_json_body()
            sid = str(data.get("session_id") or "")
            text = str(data.get("data") or "")
            with _TERM_LOCK:
                sess = _TERM_SESSIONS.get(sid)
            if not sess:
                return self._send_error_json("终端会话已失效，请重新打开", HTTPStatus.NOT_FOUND)
            sess["last_used"] = time.monotonic()
            if sess.get("mode") == "pipe":
                stdin = sess["proc"].stdin
                if not stdin:
                    return self._send_error_json("终端输入管道已关闭", HTTPStatus.GONE)
                if text == "\x03":
                    sess["proc"].terminate()
                else:
                    stdin.write(text.encode("utf-8"))
                    stdin.flush()
            else:
                os.write(sess["fd"], text.encode("utf-8"))
            self._send_json({"ok": True})
        except OSError as exc:
            self._send_error_json(f"写入终端失败: {exc}", HTTPStatus.GONE)
        except Exception as exc:
            self._send_error_json(f"终端输入异常: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_term_poll(self, qs: dict[str, list[str]]) -> None:
        sid = (qs.get("session_id") or [""])[0]
        with _TERM_LOCK:
            sess = _TERM_SESSIONS.get(sid)
        if not sess:
            return self._send_json({"alive": False, "output": ""})
        sess["last_used"] = time.monotonic()
        chunks: list[bytes] = []
        if sess.get("mode") == "pipe":
            q_obj = sess["queue"]
            try:
                chunks.append(q_obj.get(timeout=0.25))
                while True:
                    chunks.append(q_obj.get_nowait())
            except queue.Empty:
                pass
        else:
            fd = sess["fd"]
            try:
                ready, _, _ = select.select([fd], [], [], 0.25)
                while ready:
                    try:
                        buf = os.read(fd, 16384)
                        if not buf:
                            break
                        chunks.append(buf)
                    except BlockingIOError:
                        break
                    ready, _, _ = select.select([fd], [], [], 0.02)
            except OSError:
                pass
        raw_text = b"".join(chunks).decode("utf-8", errors="replace")
        clean_text = _ANSI_NON_COLOR_RE.sub("", raw_text).replace("\r\n", "\n").replace("\r", "")
        alive = sess["proc"].poll() is None
        self._send_json({"alive": alive, "output": clean_text})

    def _handle_term_close(self) -> None:
        try:
            data = self._read_json_body()
            sid = str(data.get("session_id") or "")
            if sid:
                _close_term_session(sid)
            self._send_json({"ok": True})
        except Exception:
            self._send_json({"ok": True})

    def _handle_dirsize(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_dir():
                return self._send_error_json("目录不存在", HTTPStatus.NOT_FOUND)
            size_bytes = get_dir_size_bytes(target, timeout=3.0)
            self._send_json({"path": rel_path, "size": size_bytes})
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"计算目录大小失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_thumb(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            thumb_path, ctype = generate_thumbnail(target)
            if not thumb_path or not thumb_path.exists():
                self.send_error(HTTPStatus.NOT_FOUND, "No thumbnail")
                return
            data = thumb_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            return
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception:
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "Thumbnail error")

    def _handle_move(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            src = resolve_safe_path(root["path"], str(data.get("path") or ""))
            dest_dir = resolve_safe_path(root["path"], str(data.get("dest_dir") or ""))
            root_resolved = Path(root["path"]).resolve()
            if src == root_resolved:
                return self._send_error_json("禁止移动根目录", HTTPStatus.FORBIDDEN)
            if not src.exists():
                return self._send_error_json("源文件不存在", HTTPStatus.NOT_FOUND)
            if not dest_dir.exists() or not dest_dir.is_dir():
                return self._send_error_json("目标目录不存在", HTTPStatus.NOT_FOUND)
            if src.is_dir() and (dest_dir == src or src in dest_dir.parents):
                return self._send_error_json("不能将文件夹移动到自身内部", HTTPStatus.BAD_REQUEST)
            dst = dest_dir / src.name
            if dst == src:
                return self._send_json({"ok": True, "path": dst.relative_to(root_resolved).as_posix()})
            if dst.exists():
                return self._send_error_json("目标目录已存在同名项", HTTPStatus.CONFLICT)
            shutil.move(str(src), str(dst))
            self._send_json({"ok": True, "path": dst.relative_to(root_resolved).as_posix()})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"移动失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_media_path(self, req_path: str, head_only: bool = False) -> None:
        """Serve inline media at /api/media/<root>/<rel_path> so URL ends with real extension (.mp4/.mov) for iOS AVFoundation."""
        rest = req_path.removeprefix("/api/media/")
        if "/" not in rest:
            return self._send_error_json("无效媒体路径", HTTPStatus.BAD_REQUEST)
        root_id, rel_enc = rest.split("/", 1)
        root_id = unquote(root_id)
        rel_path = unquote(rel_enc)
        try:
            with (Path(tempfile.gettempdir()) / "tailscale-disk-video.log").open("a", encoding="utf-8") as lf:
                lf.write(
                    f"[{datetime.now().strftime('%H:%M:%S')}] {self.command} root={root_id} path={rel_path} "
                    f"Range={self.headers.get('Range')} UA={(self.headers.get('User-Agent') or '')[:60]}\n"
                )
        except OSError:
            pass
        self._handle_download({"root": [root_id], "path": [rel_path], "inline": ["1"]}, head_only=head_only)

    def _handle_download(self, qs: dict[str, list[str]], head_only: bool = False) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_path = (qs.get("path") or [""])[0]
        inline = (qs.get("inline") or ["0"])[0] == "1"
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            target = resolve_safe_path(root["path"], rel_path)
            if not target.exists() or not target.is_file():
                return self._send_error_json("文件不存在", HTTPStatus.NOT_FOUND)

            ext = target.suffix.lower()
            ctype, _ = mimetypes.guess_type(str(target))
            if ext in {".mp4", ".m4v"}:
                ctype = "video/mp4"
            elif ext == ".mov":
                ctype = "video/quicktime"
            elif ext == ".webm":
                ctype = "video/webm"
            ctype = ctype or "application/octet-stream"
            self._serve_file_with_range(target, ctype, inline=inline, head_only=head_only)
        except (BrokenPipeError, ConnectionResetError):
            # Client cancelled download or scrubbed video seek bar.
            return
        except PermissionError as exc:
            self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self._send_error_json(f"下载失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_upload(self, qs: dict[str, list[str]]) -> None:
        root_id = (qs.get("root") or [""])[0]
        rel_dir = (qs.get("path") or [""])[0]
        filename = (qs.get("name") or [""])[0]
        root = self._get_root_or_404(root_id)
        if not root:
            return
        try:
            safe_name = sanitize_name(filename)
            dest_dir = resolve_safe_path(root["path"], rel_dir)
            if not dest_dir.exists() or not dest_dir.is_dir():
                return self._send_error_json("目标目录不存在", HTTPStatus.NOT_FOUND)

            dest_file = resolve_safe_path(root["path"], str(Path(rel_dir) / safe_name))
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0:
                return self._send_error_json("无效的内容长度", HTTPStatus.BAD_REQUEST)

            # Write to temp file first so interrupted uploads never corrupt existing files.
            tmp_file = dest_file.with_name(f".{dest_file.name}.uploading")
            written = 0
            try:
                with tmp_file.open("wb") as out:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        written += len(chunk)
                        remaining -= len(chunk)
                tmp_file.replace(dest_file)
            except Exception:
                if tmp_file.exists():
                    tmp_file.unlink(missing_ok=True)
                raise

            self._send_json({"ok": True, "name": safe_name, "size": written})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"上传失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_mkdir(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            name = sanitize_name(str(data.get("name") or ""))
            parent = resolve_safe_path(root["path"], str(data.get("path") or ""))
            new_dir = resolve_safe_path(root["path"], str(Path(data.get("path") or "") / name))
            if new_dir.exists():
                return self._send_error_json("同名文件或文件夹已存在", HTTPStatus.CONFLICT)
            if not parent.exists():
                return self._send_error_json("父目录不存在", HTTPStatus.NOT_FOUND)
            new_dir.mkdir(parents=False, exist_ok=False)
            self._send_json({"ok": True, "name": name})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"创建文件夹失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_rename(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            old_rel = str(data.get("path") or "")
            new_name = sanitize_name(str(data.get("new_name") or ""))
            src = resolve_safe_path(root["path"], old_rel)
            if src == Path(root["path"]).resolve():
                return self._send_error_json("禁止重命名根目录", HTTPStatus.FORBIDDEN)
            if not src.exists():
                return self._send_error_json("源文件不存在", HTTPStatus.NOT_FOUND)
            dst = src.with_name(new_name)
            resolve_safe_path(root["path"], str(dst.relative_to(Path(root["path"]).resolve())))
            if dst.exists():
                return self._send_error_json("目标名称已存在", HTTPStatus.CONFLICT)
            src.rename(dst)
            self._send_json({"ok": True, "name": new_name})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"重命名失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_delete(self) -> None:
        try:
            data = self._read_json_body()
            root = self._get_root_or_404(str(data.get("root") or ""))
            if not root:
                return
            rel = str(data.get("path") or "")
            target = resolve_safe_path(root["path"], rel)
            if target == Path(root["path"]).resolve():
                return self._send_error_json("禁止删除根目录", HTTPStatus.FORBIDDEN)
            if not target.exists():
                return self._send_error_json("目标不存在", HTTPStatus.NOT_FOUND)
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
            self._send_json({"ok": True})
        except (ValueError, PermissionError) as exc:
            self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_error_json(f"删除失败: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)


def create_server(config: dict[str, Any] | None = None) -> ThreadingHTTPServer:
    cfg = config or load_config()
    host = str(cfg.get("host", "0.0.0.0"))
    port = int(cfg.get("port", 8765))
    httpd = ThreadingHTTPServer((host, port), TailDriveHandler)
    httpd.app_config = cfg  # type: ignore[attr-defined]
    return httpd


def main() -> None:
    cfg = load_config()
    httpd = create_server(cfg)
    start_background_update_checker(BASE_DIR, cfg)
    overview = build_overview(cfg)
    urls = overview.get("access_urls") or {}
    print("Tailscale-disk 已启动:")
    print(f"  本机访问:      {urls.get('local')}")
    if urls.get("tailscale"):
        print(f"  Tailscale 访问: {urls.get('tailscale')}  (iPhone Safari 直接打开)")
    print("按 Ctrl+C 停止服务。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
