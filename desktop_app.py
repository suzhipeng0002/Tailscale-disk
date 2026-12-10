"""Cross-platform native desktop app launcher for Tailscale Disk (Windows / macOS / Linux)."""

from __future__ import annotations

import argparse
import os
import threading
import time
import webbrowser
from urllib.parse import urlparse
from urllib.request import urlopen

from server import CONFIG_PATH, create_server, load_config


def _is_local_running(port: int) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/node/info", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Tailscale Disk Desktop Client")
    parser.add_argument(
        "--url",
        default="",
        help="Directly connect to a remote Tailscale Disk Hub URL without starting a local server",
    )
    parser.add_argument("--title", default="", help="Optional window title")
    args = parser.parse_args()

    remote_url = (args.url or "").strip()
    httpd = None
    if remote_url:
        url = remote_url
        host = (urlparse(url).hostname or "").split(".")[0]
        window_title = args.title.strip() or (f"Tailscale Disk · {host}" if host else "Tailscale Disk")
    else:
        cfg = load_config(CONFIG_PATH)
        port = int(cfg.get("port", 8765))
        url = f"http://127.0.0.1:{port}"
        window_title = args.title.strip() or "Tailscale Disk"

        if not _is_local_running(port):
            httpd = create_server(cfg)
            httpd.app_config_path = CONFIG_PATH  # type: ignore[attr-defined]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            # Wait briefly for HTTP listener readiness.
            for _ in range(20):
                if _is_local_running(port):
                    break
                time.sleep(0.1)

    try:
        import webview  # type: ignore[import-not-found]
    except ImportError:
        webbrowser.open(url)
        print(f"Tailscale Disk 已在浏览器打开: {url} (未安装 pywebview，按 Ctrl+C 退出)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            if httpd:
                httpd.shutdown()
                httpd.server_close()
        return

    window_ref: list[object] = []

    class _DesktopBridge:
        def open_entry(self, entry_url: str, title: str = "") -> bool:
            target = (entry_url or "").strip()
            if not target:
                return False
            parsed = urlparse(target)
            if parsed.scheme not in ("http", "https"):
                return False
            label = (title or "").strip() or (parsed.hostname or "远程节点").split(".")[0]
            if window_ref:
                win = window_ref[0]
                win.set_title(f"Tailscale Disk · {label}")  # type: ignore[attr-defined]
                win.load_url(target)  # type: ignore[attr-defined]
                return True
            return False

        def pick_download_dir(self) -> str:
            if not window_ref:
                return ""
            try:
                res = window_ref[0].create_file_dialog(webview.FOLDER_DIALOG)  # type: ignore[attr-defined]
                if res and len(res) > 0:
                    return str(res[0])
            except Exception:
                pass
            return ""

    bridge = _DesktopBridge()
    window = webview.create_window(
        window_title,
        url,
        width=1280,
        height=840,
        min_size=(920, 620),
        text_select=True,
        js_api=bridge,
    )
    window_ref.append(window)

    def _on_closed() -> None:
        if httpd:
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    window.events.closed += _on_closed
    gui = "edgechromium" if os.name == "nt" else None
    webview.start(gui=gui)

    if httpd:
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
