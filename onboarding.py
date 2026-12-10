"""Tailscale account discovery, one-click device onboarding, and remote agent provisioning."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from storage import _tailscale_bin, get_tailscale_status_raw

AGENT_FILES: tuple[str, ...] = (
    "VERSION",
    "server.py",
    "storage.py",
    "symbol_index.py",
    "builtin_symbols.py",
    "git_ops.py",
    "onboarding.py",
    "ai_bot.py",
)
WEB_FILES: tuple[str, ...] = (
    "index.html",
    "style.css",
    "app.js",
    "ai_bot.js",
    "code_workspace.js",
    "media_tools.js",
    "topology.js",
    "manifest.json",
    "sw.js",
    "icon-192.png",
    "icon-512.png",
    "apple-touch-icon.png",
)

_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_SSH_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$")
_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,120}$")


def parse_tailscale_profiles(output: str) -> list[dict[str, Any]]:
    """Parse `tailscale switch --list` table into structured profile objects."""
    profiles: list[dict[str, Any]] = []
    lines = [ln for ln in (output or "").splitlines() if ln.strip()]
    for ln in lines:
        parts = ln.split()
        if len(parts) < 3 or parts[0].upper() == "ID":
            continue
        pid = parts[0]
        tailnet = parts[1]
        raw_acc = parts[2]
        active = raw_acc.endswith("*")
        account = raw_acc.rstrip("*")
        profiles.append(
            {
                "id": pid,
                "tailnet": tailnet,
                "account": account,
                "active": active,
            }
        )
    return profiles


def list_tailscale_profiles() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            [_tailscale_bin(), "switch", "--list"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return []
        return parse_tailscale_profiles(proc.stdout.decode("utf-8", errors="replace"))
    except Exception:
        return []


def switch_tailscale_profile(profile_id: str) -> dict[str, Any]:
    pid = (profile_id or "").strip()
    if not _PROFILE_ID_RE.match(pid):
        raise ValueError("账号/局域网 ID 格式无效")
    proc = subprocess.run(
        [_tailscale_bin(), "switch", pid],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=12,
        check=False,
    )
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(err or out or "切换 Tailscale 局域网失败")
    profiles = list_tailscale_profiles()
    active = next((p for p in profiles if p.get("active")), None)
    return {
        "ok": True,
        "message": f"已切换到局域网「{active['tailnet']}」" if active else f"已切换到 {pid}",
        "active_tailnet": active["tailnet"] if active else "",
        "profiles": profiles,
    }


def get_active_remote_devices(config: dict[str, Any], tailnet_name: str = "") -> list[dict[str, Any]]:
    """Return remote_devices scoped to `tailnet_name` when configured, falling back to top-level remote_devices."""
    tmap = config.get("tailnet_devices")
    if isinstance(tmap, dict) and tailnet_name and tailnet_name in tmap:
        return list(tmap.get(tailnet_name) or [])
    if isinstance(tmap, dict) and tailnet_name and tmap and not config.get("remote_devices"):
        return []
    return list(config.get("remote_devices") or [])


def save_config(config: dict[str, Any], path: Path) -> None:
    """Atomically persist `config` to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _slugify(text: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:32] or fallback


def _get_serve_status() -> tuple[bool, str]:
    """Check whether `tailscale serve` is currently exposing HTTPS on this machine."""
    try:
        proc = subprocess.run(
            [_tailscale_bin(), "serve", "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=4,
            check=False,
        )
        out = proc.stdout.decode("utf-8", errors="replace")
        m = re.search(r"(https://[A-Za-z0-9._-]+\.ts\.net)", out)
        if m:
            return True, m.group(1)
    except Exception:
        pass
    return False, ""


def get_local_node_info(base_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
    """Return this node's Multi-Hub role metadata (exposed at /api/node/info)."""
    has_web = (base_dir / "web" / "index.html").is_file()
    serve_enabled, https_url = _get_serve_status()
    raw, _ = get_tailscale_status_raw()
    self_node = (raw or {}).get("Self") or {}
    ips = self_node.get("TailscaleIPs") or []
    ts_ip = next((ip for ip in ips if "." in ip), "")
    dns = str(self_node.get("DNSName") or "").rstrip(".")
    if not https_url and serve_enabled and dns:
        https_url = f"https://{dns}"
    return {
        "has_web": has_web,
        "serve_enabled": serve_enabled,
        "is_hub": bool(has_web and serve_enabled),
        "https_url": https_url,
        "tailscale_ip": ts_ip,
        "dns_name": dns,
        "port": int(config.get("port", 8765)),
        "version": get_app_version(base_dir),
    }


def _probe_agent(ip: str, port: int = 8765) -> tuple[str, dict[str, Any]]:
    info: dict[str, Any] = {"reachable": False, "is_hub": False, "https_url": "", "serve_enabled": False, "disks": []}
    try:
        with urlopen(f"http://{ip}:{port}/api/node/info", timeout=1.8) as resp:
            if resp.status == 200:
                nd = json.loads(resp.read().decode("utf-8"))
                info["reachable"] = True
                info["is_hub"] = bool(nd.get("is_hub"))
                info["serve_enabled"] = bool(nd.get("serve_enabled"))
                info["https_url"] = str(nd.get("https_url") or "")
    except Exception:
        pass
    try:
        with urlopen(f"http://{ip}:{port}/api/disks", timeout=1.8) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                info["reachable"] = True
                info["disks"] = data.get("disks") or []
    except Exception:
        pass
    return ip, info


def get_onboarding_status(config: dict[str, Any], base_dir: Path | None = None) -> dict[str, Any]:
    """Return current Tailscale account info and all discoverable non-mobile devices in the tailnet."""
    raw, err = get_tailscale_status_raw()
    port = int(config.get("port", 8765))
    excluded = {o.lower() for o in (config.get("excluded_os") or ["ios", "android"])}

    if raw is None:
        return {
            "logged_in": False,
            "backend_state": "Unavailable",
            "error": err or "未检测到运行中的 Tailscale",
            "account": {},
            "hub": {"name": "", "tailscale_ip": "", "port": port},
            "peers": [],
            "install_cmd": "",
        }

    backend_state = str(raw.get("BackendState") or "Unknown")
    logged_in = backend_state == "Running"
    self_node = raw.get("Self") or {}
    uid = str(self_node.get("UserID") or "")
    user_info = (raw.get("User") or {}).get(uid) or {}
    tailnet = raw.get("CurrentTailnet") or {}

    self_ips = self_node.get("TailscaleIPs") or []
    hub_ip = next((ip for ip in self_ips if "." in ip), "")
    hub_name = str(self_node.get("HostName") or "Hub")
    hub_url = f"http://{hub_ip}:{port}" if hub_ip else f"http://127.0.0.1:{port}"

    configured_by_ip: dict[str, dict[str, Any]] = {}
    active_tailnet = str(tailnet.get("Name") or "")
    for item in get_active_remote_devices(config, active_tailnet):
        ip = str(item.get("tailscale_ip") or "").strip()
        if ip:
            configured_by_ip[ip] = item

    raw_peers: list[dict[str, Any]] = []
    online_ips: list[str] = []
    for pid, peer in (raw.get("Peer") or {}).items():
        if not isinstance(peer, dict):
            continue
        os_name = str(peer.get("OS") or "unknown")
        if os_name.lower() in excluded:
            continue
        pips = peer.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in pips if "." in ip), "")
        if not ipv4:
            continue
        online = bool(peer.get("Online", False))
        host = str(peer.get("HostName") or "").strip()
        dns_name = str(peer.get("DNSName") or "").rstrip(".")
        dns_short = dns_name.split(".")[0] if dns_name else ""
        cfg_item = configured_by_ip.get(ipv4)
        display_name = (cfg_item or {}).get("name") or (host if host and host.lower() != "localhost" else dns_short or pid[:8])
        raw_peers.append(
            {
                "tailscale_ip": ipv4,
                "name": str(display_name),
                "hostname": host or dns_short,
                "dns_name": dns_name,
                "os": os_name,
                "online": online,
                "already_joined": bool(cfg_item and cfg_item.get("agent_url")),
                "agent_url": (cfg_item or {}).get("agent_url") or f"http://{ipv4}:{port}",
                "ssh_user": (cfg_item or {}).get("ssh_user") or "root",
                "agent_reachable": False,
                "disks": [],
            }
        )
        if online:
            online_ips.append(ipv4)

    if online_ips:
        with ThreadPoolExecutor(max_workers=min(8, len(online_ips))) as pool:
            probes = dict(pool.map(lambda ip: _probe_agent(ip, port), online_ips))
        for p in raw_peers:
            pr = probes.get(p["tailscale_ip"])
            if pr:
                p["agent_reachable"] = pr["reachable"]
                p["is_hub"] = pr["is_hub"]
                p["serve_enabled"] = pr["serve_enabled"]
                p["https_url"] = pr["https_url"] or (f"https://{p['dns_name']}" if pr["is_hub"] and p["dns_name"] else "")
                p["disks"] = pr["disks"]

    local_serve, local_https = _get_serve_status()
    local_has_web = bool(base_dir and (base_dir / "web" / "index.html").is_file())
    install_cmd = f"curl -fsSL {hub_url}/api/onboarding/install.sh | sudo bash" if hub_ip else ""
    install_cmd_hub = f"curl -fsSL '{hub_url}/api/onboarding/install.sh?mode=hub' | sudo bash" if hub_ip else ""
    install_cmd_win = f"irm {hub_url}/api/onboarding/install.ps1 | iex" if hub_ip else ""
    install_cmd_win_hub = f"irm '{hub_url}/api/onboarding/install.ps1?mode=hub' | iex" if hub_ip else ""

    return {
        "logged_in": logged_in,
        "backend_state": backend_state,
        "error": None if logged_in else f"Tailscale 当前状态为 {backend_state}，请先登录你的 Tailscale 账号",
        "account": {
            "login_name": str(user_info.get("LoginName") or tailnet.get("Name") or ""),
            "display_name": str(user_info.get("DisplayName") or ""),
            "tailnet_name": str(tailnet.get("Name") or ""),
            "magic_dns_suffix": str(tailnet.get("MagicDNSSuffix") or ""),
        },
        "hub": {
            "name": hub_name,
            "os": str(self_node.get("OS") or "").lower(),
            "tailscale_ip": hub_ip,
            "port": port,
            "url": hub_url,
            "has_web": local_has_web,
            "serve_enabled": local_serve,
            "is_hub": bool(local_has_web and local_serve),
            "https_url": local_https,
        },
        "peers": raw_peers,
        "profiles": list_tailscale_profiles(),
        "install_cmd": install_cmd,
        "install_cmd_hub": install_cmd_hub,
        "install_cmd_win": install_cmd_win,
        "install_cmd_win_hub": install_cmd_win_hub,
    }


def add_remote_device_to_config(
    config: dict[str, Any],
    payload: dict[str, Any],
    config_path: Path,
) -> dict[str, Any]:
    """Add or update a remote device entry in `config` and persist it immediately."""
    ip = str(payload.get("tailscale_ip") or "").strip()
    if not _IPV4_RE.match(ip):
        raise ValueError("Tailscale IP 格式无效")

    name = str(payload.get("name") or ip).strip() or ip
    port = int(payload.get("agent_port") or config.get("port") or 8765)
    if port < 1 or port > 65535:
        raise ValueError("端口号无效")
    agent_url = str(payload.get("agent_url") or f"http://{ip}:{port}").strip().rstrip("/")
    ssh_user = str(payload.get("ssh_user") or "root").strip() or "root"
    ssh_port = int(payload.get("ssh_port") or 22)
    peer_os = str(payload.get("os") or "").lower()
    is_win_peer = "win" in peer_os
    mount = str(payload.get("mount") or ("C:\\" if is_win_peer else "/")).strip() or ("C:\\" if is_win_peer else "/")
    root_path = str(payload.get("path") or mount).strip() or mount
    remote_root_id = str(payload.get("remote_root_id") or ("drive-c" if is_win_peer else "root"))

    slug = _slugify(name, ip.replace(".", "-"))
    root_id = str(payload.get("root_id") or f"remote-{slug}-root")

    entry = {
        "tailscale_ip": ip,
        "name": name,
        "ssh_user": ssh_user,
        "ssh_host": ip,
        "ssh_port": ssh_port,
        "agent_url": agent_url,
        "roots": [
            {
                "id": root_id,
                "remote_root_id": remote_root_id,
                "name": f"{name} {root_path}",
                "path": root_path,
                "mount": mount,
            }
        ],
    }

    raw_st, _ = get_tailscale_status_raw()
    active_tailnet = str(((raw_st or {}).get("CurrentTailnet") or {}).get("Name") or "")

    devices = get_active_remote_devices(config, active_tailnet)
    replaced = False
    for idx, existing in enumerate(devices):
        if str(existing.get("tailscale_ip") or "").strip() == ip:
            devices[idx] = entry
            replaced = True
            break
    if not replaced:
        devices.append(entry)
    config["remote_devices"] = devices
    if active_tailnet:
        tmap = dict(config.get("tailnet_devices") or {})
        tmap[active_tailnet] = devices
        config["tailnet_devices"] = tmap
    save_config(config, config_path)
    return {"ok": True, "device": entry, "message": f"已接入设备「{name}」"}


def remove_remote_device_from_config(
    config: dict[str, Any],
    tailscale_ip: str,
    config_path: Path,
) -> dict[str, Any]:
    ip = (tailscale_ip or "").strip()
    if not ip:
        raise ValueError("缺少 tailscale_ip")
    raw_st, _ = get_tailscale_status_raw()
    active_tailnet = str(((raw_st or {}).get("CurrentTailnet") or {}).get("Name") or "")
    devices = get_active_remote_devices(config, active_tailnet)
    new_devices = [d for d in devices if str(d.get("tailscale_ip") or "").strip() != ip]
    if len(new_devices) == len(devices):
        raise ValueError(f"未找到设备 {ip}")
    config["remote_devices"] = new_devices
    if active_tailnet:
        tmap = dict(config.get("tailnet_devices") or {})
        tmap[active_tailnet] = new_devices
        config["tailnet_devices"] = tmap
    save_config(config, config_path)
    return {"ok": True, "message": f"已移除设备 {ip}"}


def deploy_agent_via_ssh(
    base_dir: Path,
    config: dict[str, Any],
    payload: dict[str, Any],
    config_path: Path,
) -> dict[str, Any]:
    """Push agent files over SSH, start systemd service bound to the peer's Tailscale IP, and register it."""
    ip = str(payload.get("tailscale_ip") or "").strip()
    if not _IPV4_RE.match(ip):
        raise ValueError("Tailscale IP 格式无效")

    ssh_user = str(payload.get("ssh_user") or "root").strip()
    if not _SSH_USER_RE.match(ssh_user):
        raise ValueError("SSH 用户名格式无效")

    ssh_port = int(payload.get("ssh_port") or 22)
    agent_port = int(payload.get("agent_port") or config.get("port") or 8765)
    name = str(payload.get("name") or ip).strip() or ip
    target = f"{ssh_user}@{ip}"

    remote_cfg = {
        "host": ip,
        "port": agent_port,
        "refresh_interval_sec": 20,
        "excluded_os": ["ios", "android"],
        "local_roots": [{"id": "root", "name": f"{name} /", "path": "/"}],
        "auto_mount_volumes": False,
        "remote_devices": [],
    }
    service_unit = (
        "[Unit]\n"
        "Description=Tailscale Disk Remote Agent\n"
        "After=network-online.target tailscaled.service\n"
        "Wants=network-online.target tailscaled.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        "WorkingDirectory=/opt/tailscale-disk\n"
        "ExecStart=/usr/bin/python3 /opt/tailscale-disk/server.py\n"
        "Restart=always\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )

    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cfg_file = tmp_dir / "config.json"
        svc_file = tmp_dir / "tailscale-disk-agent.service"
        cfg_file.write_text(json.dumps(remote_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        svc_file.write_text(service_unit, encoding="utf-8")

        mkdir_proc = subprocess.run(
            ["ssh", *ssh_opts, "-p", str(ssh_port), target, "mkdir -p /opt/tailscale-disk"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=12,
            check=False,
        )
        if mkdir_proc.returncode != 0:
            err = mkdir_proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH 连接失败（可改用一键安装命令在目标机运行）：{err or '无法免密登录'}")

        src_files = [str(base_dir / f) for f in AGENT_FILES if (base_dir / f).exists()]
        src_files += [str(cfg_file), str(svc_file)]
        scp_proc = subprocess.run(
            ["scp", *ssh_opts, "-P", str(ssh_port), *src_files, f"{target}:/opt/tailscale-disk/"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if scp_proc.returncode != 0:
            err = scp_proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"上传节点文件失败：{err}")

        start_cmd = (
            "if command -v systemctl >/dev/null 2>&1; then "
            "mv /opt/tailscale-disk/tailscale-disk-agent.service /etc/systemd/system/tailscale-disk-agent.service && "
            "systemctl daemon-reload && systemctl enable --now tailscale-disk-agent.service && "
            "systemctl restart tailscale-disk-agent.service && sleep 1 && systemctl is-active tailscale-disk-agent.service; "
            "else nohup python3 /opt/tailscale-disk/server.py >/tmp/tailscale-disk-agent.log 2>&1 </dev/null & sleep 1; fi"
        )
        start_proc = subprocess.run(
            ["ssh", *ssh_opts, "-p", str(ssh_port), target, start_cmd],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
        if start_proc.returncode != 0:
            err = start_proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"启动远程节点服务失败：{err}")

    return add_remote_device_to_config(
        config,
        {
            "tailscale_ip": ip,
            "name": name,
            "ssh_user": ssh_user,
            "ssh_port": ssh_port,
            "agent_port": agent_port,
        },
        config_path,
    )


def toggle_local_hub(config: dict[str, Any], enable: bool) -> dict[str, Any]:
    """Enable or disable `tailscale serve` HTTPS entry on this machine."""
    port = int(config.get("port", 8765))
    host = str(config.get("host") or "127.0.0.1").strip()
    target_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    cmd = (
        [_tailscale_bin(), "serve", "--bg", f"http://{target_host}:{port}"]
        if enable
        else [_tailscale_bin(), "serve", "--https=443", "off"]
    )
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(err or out or "切换本机 HTTPS 入口失败")
    serve_on, https_url = _get_serve_status()
    return {
        "ok": True,
        "serve_enabled": serve_on,
        "https_url": https_url,
        "message": f"已开启本机主节点 HTTPS 入口 {https_url}" if enable else "已关闭本机 HTTPS 入口（仍可通过本机 127.0.0.1 或其他主节点访问）",
    }


def _build_self_peer_entry(config: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any] | None:
    self_node = (raw or {}).get("Self") or {}
    ips = self_node.get("TailscaleIPs") or []
    ts_ip = next((ip for ip in ips if "." in ip), "")
    if not ts_ip:
        return None
    port = int(config.get("port", 8765))
    name = str(self_node.get("HostName") or "Hub")
    local_roots = config.get("local_roots") or []
    roots_out: list[dict[str, Any]] = []
    if local_roots:
        r0 = local_roots[0]
        roots_out.append(
            {
                "id": f"remote-{_slugify(name, 'hub')}-{r0.get('id', 'root')}",
                "remote_root_id": str(r0.get("id") or "home"),
                "name": f"{name} {r0.get('name') or '/'}",
                "path": str(r0.get("path") or "/"),
                "mount": "/",
            }
        )
    else:
        roots_out.append(
            {
                "id": f"remote-{_slugify(name, 'hub')}-root",
                "remote_root_id": "home",
                "name": f"{name} /",
                "path": "/",
                "mount": "/",
            }
        )
    return {
        "tailscale_ip": ts_ip,
        "name": name,
        "agent_url": f"http://{ts_ip}:{port}",
        "roots": roots_out,
    }


def promote_peer_to_hub(
    base_dir: Path,
    config: dict[str, Any],
    payload: dict[str, Any],
    config_path: Path,
) -> dict[str, Any]:
    """Promote a remote peer to a full Multi-Hub node (deploy web/, sync peers, enable tailscale serve)."""
    ip = str(payload.get("tailscale_ip") or "").strip()
    if not _IPV4_RE.match(ip):
        raise ValueError("Tailscale IP 格式无效")
    ssh_user = str(payload.get("ssh_user") or "root").strip()
    if not _SSH_USER_RE.match(ssh_user):
        raise ValueError("SSH 用户名格式无效")
    ssh_port = int(payload.get("ssh_port") or 22)
    agent_port = int(payload.get("agent_port") or config.get("port") or 8765)
    name = str(payload.get("name") or ip).strip() or ip
    target = f"{ssh_user}@{ip}"

    raw_st, _ = get_tailscale_status_raw()
    active_tailnet = str(((raw_st or {}).get("CurrentTailnet") or {}).get("Name") or "")
    peer_remotes = [
        d for d in get_active_remote_devices(config, active_tailnet)
        if str(d.get("tailscale_ip") or "").strip() != ip
    ]
    self_entry = _build_self_peer_entry(config, raw_st)
    if self_entry and self_entry["tailscale_ip"] != ip:
        peer_remotes.insert(0, self_entry)

    remote_cfg = {
        "host": ip,
        "port": agent_port,
        "refresh_interval_sec": 20,
        "excluded_os": ["ios", "android"],
        "local_roots": [{"id": "root", "name": f"{name} /", "path": "/"}],
        "auto_mount_volumes": False,
        "remote_devices": peer_remotes,
    }
    service_unit = (
        "[Unit]\n"
        "Description=Tailscale Disk Hub\n"
        "After=network-online.target tailscaled.service\n"
        "Wants=network-online.target tailscaled.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        "WorkingDirectory=/opt/tailscale-disk\n"
        "ExecStart=/usr/bin/python3 /opt/tailscale-disk/server.py\n"
        "Restart=always\n"
        "RestartSec=3\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )

    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cfg_file = tmp_dir / "config.json"
        svc_file = tmp_dir / "tailscale-disk-agent.service"
        cfg_file.write_text(json.dumps(remote_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        svc_file.write_text(service_unit, encoding="utf-8")

        mkdir_proc = subprocess.run(
            ["ssh", *ssh_opts, "-p", str(ssh_port), target, "mkdir -p /opt/tailscale-disk/web"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=12,
            check=False,
        )
        if mkdir_proc.returncode != 0:
            err = mkdir_proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH 连接失败（可改用主节点版一键安装命令）：{err or '无法免密登录'}")

        src_files = [str(base_dir / f) for f in AGENT_FILES if (base_dir / f).exists()]
        src_files += [str(cfg_file), str(svc_file)]
        scp1 = subprocess.run(
            ["scp", *ssh_opts, "-P", str(ssh_port), *src_files, f"{target}:/opt/tailscale-disk/"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if scp1.returncode != 0:
            raise RuntimeError(f"上传服务端文件失败：{scp1.stderr.decode('utf-8', errors='replace').strip()}")

        web_files = [str(base_dir / "web" / f) for f in WEB_FILES if (base_dir / "web" / f).exists()]
        if web_files:
            scp2 = subprocess.run(
                ["scp", *ssh_opts, "-P", str(ssh_port), *web_files, f"{target}:/opt/tailscale-disk/web/"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                check=False,
            )
            if scp2.returncode != 0:
                raise RuntimeError(f"上传前端文件失败：{scp2.stderr.decode('utf-8', errors='replace').strip()}")

        start_cmd = (
            "if command -v systemctl >/dev/null 2>&1; then "
            "mv /opt/tailscale-disk/tailscale-disk-agent.service /etc/systemd/system/tailscale-disk-agent.service && "
            "systemctl daemon-reload && systemctl enable --now tailscale-disk-agent.service && "
            "systemctl restart tailscale-disk-agent.service && sleep 1; "
            "else pkill -f '/opt/tailscale-disk/server.py' 2>/dev/null || true; "
            "nohup python3 /opt/tailscale-disk/server.py >/tmp/tailscale-disk-agent.log 2>&1 </dev/null & sleep 1; fi && "
            f"tailscale serve --bg http://{ip}:{agent_port} && tailscale serve status"
        )
        start_proc = subprocess.run(
            ["ssh", *ssh_opts, "-p", str(ssh_port), target, start_cmd],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=25,
            check=False,
        )
        if start_proc.returncode != 0:
            err = start_proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"启用远程主节点失败：{err}")
        out_txt = start_proc.stdout.decode("utf-8", errors="replace")
        m_url = re.search(r"(https://[A-Za-z0-9._-]+\.ts\.net)", out_txt)
        https_url = m_url.group(1) if m_url else ""

    add_remote_device_to_config(
        config,
        {"tailscale_ip": ip, "name": name, "ssh_user": ssh_user, "ssh_port": ssh_port, "agent_port": agent_port},
        config_path,
    )
    return {
        "ok": True,
        "https_url": https_url,
        "message": f"已将「{name}」设为主节点" + (f" ({https_url})" if https_url else ""),
    }


def demote_peer_from_hub(config: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Turn off `tailscale serve` HTTPS on a remote Hub while keeping its Agent running."""
    ip = str(payload.get("tailscale_ip") or "").strip()
    if not _IPV4_RE.match(ip):
        raise ValueError("Tailscale IP 格式无效")
    ssh_user = str(payload.get("ssh_user") or "root").strip()
    if not _SSH_USER_RE.match(ssh_user):
        raise ValueError("SSH 用户名格式无效")
    ssh_port = int(payload.get("ssh_port") or 22)
    name = str(payload.get("name") or ip).strip() or ip
    target = f"{ssh_user}@{ip}"
    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new"]
    proc = subprocess.run(
        ["ssh", *ssh_opts, "-p", str(ssh_port), target, "tailscale serve --https=443 off"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"降级子节点失败：{err or 'SSH 连接失败'}")
    return {"ok": True, "message": f"已将「{name}」降级为纯子节点（保留文件与终端访问）"}


def control_remote_service_via_ssh(config: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Start or stop the Tailscale Disk agent service on a remote Linux/macOS peer over SSH."""
    ip = str(payload.get("tailscale_ip") or "").strip()
    if not _IPV4_RE.match(ip):
        raise ValueError("Tailscale IP 格式无效")
    ssh_user = str(payload.get("ssh_user") or "root").strip()
    if not _SSH_USER_RE.match(ssh_user):
        raise ValueError("SSH 用户名格式无效")
    action = str(payload.get("action") or "").strip().lower()
    if action not in ("start", "stop"):
        raise ValueError("action 必须为 start 或 stop")
    ssh_port = int(payload.get("ssh_port") or 22)
    agent_port = int(payload.get("agent_port") or config.get("port") or 8765)
    name = str(payload.get("name") or ip).strip() or ip
    target = f"{ssh_user}@{ip}"
    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new"]

    if action == "stop":
        remote_cmd = (
            "if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files 2>/dev/null | grep -q tailscale-disk-agent.service; then "
            "systemctl stop tailscale-disk-agent.service; "
            "else "
            "pkill -f '[t]ailscale-disk/server.py' 2>/dev/null || true; "
            "fi"
        )
    else:
        remote_cmd = (
            "if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files 2>/dev/null | grep -q tailscale-disk-agent.service; then "
            "systemctl start tailscale-disk-agent.service; "
            "elif [ -f /opt/tailscale-disk/server.py ]; then "
            "nohup python3 /opt/tailscale-disk/server.py >/tmp/tailscale-disk.log 2>&1 </dev/null & "
            "elif [ -f \"$HOME/tailscale-disk/server.py\" ]; then "
            "nohup python3 \"$HOME/tailscale-disk/server.py\" >/tmp/tailscale-disk.log 2>&1 </dev/null & "
            "else "
            "echo __NOT_INSTALLED__ >&2; exit 42; "
            "fi"
        )

    proc = subprocess.run(
        ["ssh", *ssh_opts, "-p", str(ssh_port), target, remote_cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=18,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        if proc.returncode == 42 or "__NOT_INSTALLED__" in err:
            raise RuntimeError(f"「{name}」尚未部署网盘服务，请先点击「部署子节点」或「设为主节点」")
        act_label = "启动" if action == "start" else "停止"
        raise RuntimeError(f"{act_label}服务失败：{err or 'SSH 连接失败'}")

    if action == "start":
        running = False
        for _ in range(6):
            time.sleep(0.5)
            _, probe = _probe_agent(ip, agent_port)
            if probe.get("reachable"):
                running = True
                break
        if not running:
            raise RuntimeError(f"已发送启动命令，但「{name}」的 {agent_port} 端口暂未响应，请稍后刷新查看")
        return {"ok": True, "service_running": True, "message": f"已启动「{name}」的网盘服务"}

    time.sleep(0.6)
    return {"ok": True, "service_running": False, "message": f"已停止「{name}」的网盘服务"}


def apply_synced_peers(config: dict[str, Any], payload: dict[str, Any], config_path: Path) -> dict[str, Any]:
    """Merge peer entries pushed from another Hub in the same tailnet, excluding self."""
    incoming = payload.get("devices")
    if not isinstance(incoming, list):
        raise ValueError("缺少有效 devices 列表")
    raw_st, _ = get_tailscale_status_raw()
    self_ips = set(((raw_st or {}).get("Self") or {}).get("TailscaleIPs") or [])
    active_tailnet = str(payload.get("tailnet") or ((raw_st or {}).get("CurrentTailnet") or {}).get("Name") or "")

    cur = {str(d.get("tailscale_ip") or "").strip(): d for d in get_active_remote_devices(config, active_tailnet) if d.get("tailscale_ip")}
    added = 0
    for item in incoming:
        if not isinstance(item, dict):
            continue
        ip = str(item.get("tailscale_ip") or "").strip()
        if not _IPV4_RE.match(ip) or ip in self_ips:
            continue
        if ip not in cur:
            added += 1
        cur[ip] = item
    merged = list(cur.values())
    config["remote_devices"] = merged
    if active_tailnet:
        tmap = dict(config.get("tailnet_devices") or {})
        tmap[active_tailnet] = merged
        config["tailnet_devices"] = tmap
    save_config(config, config_path)
    return {"ok": True, "total": len(merged), "added": added}


def sync_all_hubs(base_dir: Path, config: dict[str, Any], target_ips: list[str] | None = None) -> dict[str, Any]:
    """Push current tailnet's peer list (including self) to selected (or all) online Hubs over Tailscale HTTP."""
    from urllib.request import Request

    status = get_onboarding_status(config, base_dir=base_dir)
    active_tailnet = str((status.get("account") or {}).get("tailnet_name") or "")
    raw_st, _ = get_tailscale_status_raw()
    all_entries = list(get_active_remote_devices(config, active_tailnet))
    self_entry = _build_self_peer_entry(config, raw_st)
    if self_entry:
        all_entries.append(self_entry)

    hubs = [p for p in (status.get("peers") or []) if p.get("online") and p.get("is_hub")]
    if target_ips is not None:
        wanted = {str(ip).strip() for ip in target_ips if str(ip).strip()}
        hubs = [h for h in hubs if str(h.get("tailscale_ip") or "").strip() in wanted]
    if not hubs:
        return {"ok": True, "synced": 0, "message": "所选范围内暂无其他在线主节点需要同步"}

    synced = 0
    errors: list[str] = []
    body = json.dumps({"tailnet": active_tailnet, "devices": all_entries}, ensure_ascii=False).encode("utf-8")
    for h in hubs:
        url = f"{str(h.get('agent_url') or '').rstrip('/')}/api/onboarding/sync-peers"
        try:
            req = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    synced += 1
        except Exception as exc:
            errors.append(f"{h.get('name')}: {exc}")
    msg = f"已同步设备清单到 {synced}/{len(hubs)} 台主节点"
    if errors:
        msg += f"（失败: {'; '.join(errors)}）"
    return {"ok": synced > 0 or not errors, "synced": synced, "errors": errors, "message": msg}


def _allowed_update_paths(include_web: bool = True) -> set[str]:
    allowed = set(AGENT_FILES)
    if include_web:
        allowed.update(f"web/{w}" for w in WEB_FILES)
    return allowed


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def get_update_manifest(base_dir: Path) -> dict[str, Any]:
    """Return whitelisted distributable files with SHA-256 digests and sizes."""
    entries: list[dict[str, Any]] = []
    for rel in list(AGENT_FILES) + [f"web/{w}" for w in WEB_FILES]:
        fp = base_dir / rel
        if not fp.is_file():
            continue
        raw = fp.read_bytes()
        entries.append({"path": rel, "sha256": _sha256_bytes(raw), "size": len(raw)})
    return {"ok": True, "files": entries}


def _is_allowed_update_source(source_url: str) -> bool:
    try:
        parsed = urlparse(source_url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in ("127.0.0.1", "localhost") or host.endswith(".ts.net"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr in ipaddress.ip_network("100.64.0.0/10") or addr.is_loopback
    except ValueError:
        return False


def _schedule_self_restart(base_dir: Path, httpd: Any = None) -> None:
    """Gracefully restart the current node service after returning the HTTP response."""
    def _restart_worker() -> None:
        time.sleep(0.5)
        # Prefer systemd on Linux when managed by tailscale-disk-agent.service.
        if sys.platform.startswith("linux"):
            try:
                chk = subprocess.run(
                    ["systemctl", "list-unit-files", "tailscale-disk-agent.service"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=3,
                    check=False,
                )
                if chk.returncode == 0 and b"tailscale-disk-agent.service" in chk.stdout:
                    subprocess.Popen(
                        ["systemctl", "restart", "tailscale-disk-agent.service"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
            except Exception:
                pass

        # Cross-platform fallback (macOS / Windows / manual Linux): spawn delayed launcher, close port, exit.
        server_py = str((base_dir / "server.py").resolve())
        helper_code = (
            "import subprocess, sys, time; "
            "time.sleep(0.8); "
            "subprocess.Popen([sys.executable, sys.argv[1]], cwd=sys.argv[2], "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
        )
        popen_kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            subprocess.Popen([sys.executable, "-c", helper_code, server_py, str(base_dir.resolve())], **popen_kwargs)
        except Exception:
            return
        if httpd is not None:
            try:
                httpd.server_close()
            except Exception:
                pass
        os._exit(0)

    threading.Thread(target=_restart_worker, daemon=True).start()


def apply_self_update(base_dir: Path, payload: dict[str, Any], httpd: Any = None) -> dict[str, Any]:
    """Pull whitelisted files from a trusted Tailscale Hub, verify SHA-256 & syntax, atomically apply, and restart."""
    source_url = str(payload.get("source_url") or "").strip().rstrip("/")
    if not _is_allowed_update_source(source_url):
        raise ValueError("更新源地址不受信任，仅允许 Tailscale 内网或本机主节点")

    include_web = bool(payload.get("include_web", True))
    want_restart = bool(payload.get("restart", True))
    allowed = _allowed_update_paths(include_web=include_web)

    with urlopen(f"{source_url}/api/onboarding/update-manifest", timeout=8) as resp:
        if resp.status != 200:
            raise RuntimeError(f"无法获取更新清单 (HTTP {resp.status})")
        manifest = json.loads(resp.read().decode("utf-8"))

    files = manifest.get("files") or []
    if not isinstance(files, list) or not files:
        raise RuntimeError("更新源返回的清单为空")

    staged: list[tuple[str, Path, bytes]] = []
    skipped: list[str] = []

    for item in files:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "").strip()
        expected_hash = str(item.get("sha256") or "").strip().lower()
        if rel not in allowed or not expected_hash:
            continue
        dest = (base_dir / rel).resolve()
        if base_dir.resolve() not in dest.parents:
            raise ValueError(f"非法目标路径: {rel}")
        if dest.is_file() and _sha256_bytes(dest.read_bytes()) == expected_hash:
            skipped.append(rel)
            continue

        with urlopen(f"{source_url}/api/onboarding/agent-file/{rel}", timeout=15) as fresp:
            if fresp.status != 200:
                raise RuntimeError(f"下载 {rel} 失败 (HTTP {fresp.status})")
            raw = fresp.read()

        actual_hash = _sha256_bytes(raw)
        if actual_hash != expected_hash:
            raise RuntimeError(f"文件 {rel} 校验失败 (SHA-256 不匹配)")

        if rel.endswith(".py"):
            try:
                compile(raw.decode("utf-8"), rel, "exec")
            except SyntaxError as exc:
                raise RuntimeError(f"Python 语法预检失败 ({rel}): {exc}") from exc

        staged.append((rel, dest, raw))

    updated: list[str] = []
    for rel, dest, raw in staged:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.update.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, dest)
        updated.append(rel)

    restarting = bool(updated and want_restart)
    if restarting:
        _schedule_self_restart(base_dir, httpd=httpd)

    return {
        "ok": True,
        "updated": updated,
        "skipped": skipped,
        "updated_count": len(updated),
        "skipped_count": len(skipped),
        "restarting": restarting,
        "message": (
            f"已更新 {len(updated)} 个文件并正在重启服务"
            if restarting
            else f"已更新 {len(updated)} 个文件"
            if updated
            else "已是最新版本，无需更新"
        ),
    }


def update_all_nodes(base_dir: Path, config: dict[str, Any], target_ips: list[str] | None = None) -> dict[str, Any]:
    """Trigger self-update on selected (or all) online reachable peers over Tailscale HTTP and verify restart readiness."""
    status = get_onboarding_status(config, base_dir=base_dir)
    hub = status.get("hub") or {}
    source_url = str(hub.get("url") or "").rstrip("/")
    if not source_url:
        raise RuntimeError("当前主节点未获取到 Tailscale IP，无法作为更新源")

    targets = [p for p in (status.get("peers") or []) if p.get("online") and p.get("agent_reachable")]
    if target_ips is not None:
        wanted = {str(ip).strip() for ip in target_ips if str(ip).strip()}
        targets = [p for p in targets if str(p.get("tailscale_ip") or "").strip() in wanted]
    if not targets:
        return {
            "ok": True,
            "updated_nodes": 0,
            "up_to_date_nodes": 0,
            "failed_nodes": 0,
            "details": [],
            "message": "所选范围内暂无在线且运行中的目标节点",
        }

    port = int(config.get("port") or 8765)

    def _update_one(peer: dict[str, Any]) -> dict[str, Any]:
        name = str(peer.get("name") or peer.get("tailscale_ip") or "")
        ip = str(peer.get("tailscale_ip") or "")
        agent_url = str(peer.get("agent_url") or f"http://{ip}:{port}").rstrip("/")
        body = json.dumps({"source_url": source_url, "include_web": True, "restart": True}, ensure_ascii=False).encode("utf-8")
        try:
            req = Request(f"{agent_url}/api/node/self-update", data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return {"name": name, "ip": ip, "ok": False, "status": "failed", "error": str(exc)}

        if not data.get("ok"):
            return {"name": name, "ip": ip, "ok": False, "status": "failed", "error": str(data.get("error") or "更新失败")}

        updated_count = int(data.get("updated_count") or 0)
        restarting = bool(data.get("restarting"))
        if restarting:
            recovered = False
            time.sleep(1.0)
            for _ in range(10):
                _, probe = _probe_agent(ip, port)
                if probe.get("reachable"):
                    recovered = True
                    break
                time.sleep(0.6)
            return {
                "name": name,
                "ip": ip,
                "ok": recovered,
                "status": "updated" if recovered else "restarting",
                "updated_count": updated_count,
                "recovered": recovered,
                "error": "" if recovered else "已触发重启但暂未检测到恢复，请稍后刷新",
            }
        return {"name": name, "ip": ip, "ok": True, "status": "up_to_date" if updated_count == 0 else "updated", "updated_count": updated_count}

    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
        details = list(pool.map(_update_one, targets))

    updated_nodes = sum(1 for d in details if d.get("status") == "updated")
    up_to_date_nodes = sum(1 for d in details if d.get("status") == "up_to_date")
    failed = [d for d in details if not d.get("ok")]

    parts: list[str] = []
    if updated_nodes:
        parts.append(f"已更新并重启 {updated_nodes} 台")
    if up_to_date_nodes:
        parts.append(f"{up_to_date_nodes} 台已是最新")
    if failed:
        err_txt = "; ".join(f"{d['name']}: {d.get('error') or '失败'}" for d in failed)
        parts.append(f"失败 {len(failed)} 台（{err_txt}）")

    return {
        "ok": len(failed) == 0,
        "updated_nodes": updated_nodes,
        "up_to_date_nodes": up_to_date_nodes,
        "failed_nodes": len(failed),
        "details": details,
        "message": "，".join(parts) or "更新检查完成",
    }


_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_UPDATE_CHECK_LOCK = threading.Lock()
_UPDATE_CHECK_CACHE: dict[str, Any] = {}


def get_app_version(base_dir: Path) -> str:
    vf = base_dir / "VERSION"
    if vf.is_file():
        txt = vf.read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            return txt.lstrip("vV")
    return "1.0.0"


def _parse_semver(ver: str) -> tuple[int, ...]:
    cleaned = ver.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    nums: list[int] = []
    for part in cleaned.split("."):
        m = re.match(r"(\d+)", part)
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _is_newer_version(latest: str, current: str) -> bool:
    if not latest:
        return False
    return _parse_semver(latest) > _parse_semver(current)


def _detect_github_repo(base_dir: Path, config: dict[str, Any]) -> str:
    au = config.get("auto_update") if isinstance(config.get("auto_update"), dict) else {}
    configured = str(au.get("github_repo") or "").strip().removesuffix(".git")
    if configured and _GITHUB_REPO_RE.match(configured):
        return configured
    git_cfg = base_dir / ".git" / "config"
    if git_cfg.is_file():
        try:
            txt = git_cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?\s*$", txt, re.M)
            if m and _GITHUB_REPO_RE.match(m.group(1)):
                return m.group(1)
        except Exception:
            pass
    return ""


def get_auto_update_config(base_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
    au = config.get("auto_update") if isinstance(config.get("auto_update"), dict) else {}
    return {
        "enabled": bool(au.get("enabled", True)),
        "github_repo": _detect_github_repo(base_dir, config),
        "branch": str(au.get("branch") or "main").strip() or "main",
        "check_interval_minutes": max(5, min(1440, int(au.get("check_interval_minutes") or 60))),
        "sync_peers_after_update": bool(au.get("sync_peers_after_update", True)),
    }


def save_auto_update_config(config: dict[str, Any], payload: dict[str, Any], config_path: Path) -> dict[str, Any]:
    au = dict(config.get("auto_update") or {}) if isinstance(config.get("auto_update"), dict) else {}
    if "github_repo" in payload:
        repo = str(payload.get("github_repo") or "").strip().removesuffix(".git").strip("/")
        if repo.startswith("https://github.com/"):
            repo = repo.removeprefix("https://github.com/").strip("/")
        if repo and not _GITHUB_REPO_RE.match(repo):
            raise ValueError("GitHub 仓库格式应为 owner/repo（例如 user/Tailscale-disk）")
        au["github_repo"] = repo
    if "enabled" in payload:
        au["enabled"] = bool(payload.get("enabled"))
    if "branch" in payload:
        branch = str(payload.get("branch") or "main").strip()
        if not re.match(r"^[A-Za-z0-9._/-]{1,80}$", branch):
            raise ValueError("分支名称格式无效")
        au["branch"] = branch
    if "check_interval_minutes" in payload:
        au["check_interval_minutes"] = max(5, min(1440, int(payload.get("check_interval_minutes") or 60)))
    if "sync_peers_after_update" in payload:
        au["sync_peers_after_update"] = bool(payload.get("sync_peers_after_update"))
    config["auto_update"] = au
    save_config(config, config_path)
    with _UPDATE_CHECK_LOCK:
        _UPDATE_CHECK_CACHE.clear()
    return {"ok": True, "auto_update": au, "message": "自动更新设置已保存"}


def _match_release_asset(assets: list[Any], platform_name: str = "") -> tuple[str, str]:
    """Pick the best matching GitHub Release asset (name, browser_download_url) for current OS."""
    plat = (platform_name or ("windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux")).lower()
    keywords = {
        "windows": ("windows", ".exe", "win64"),
        "macos": ("macos", "darwin", ".dmg", ".zip"),
        "linux": ("linux", ".tar.gz", ".appimage"),
    }.get(plat, (plat,))
    for item in assets or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        url = str(item.get("browser_download_url") or "")
        low = name.lower()
        if url and any(k in low for k in keywords):
            return name, url
    return "", ""


def check_github_update(
    base_dir: Path,
    config: dict[str, Any],
    force: bool = False,
    api_base_url: str = "",
    raw_base_url: str = "",
) -> dict[str, Any]:
    """Check GitHub Releases (fallback to raw VERSION) for a newer release without restarting."""
    settings = get_auto_update_config(base_dir, config)
    current_version = get_app_version(base_dir)
    repo = settings["github_repo"]
    interval_sec = settings["check_interval_minutes"] * 60
    cache_key = f"{repo}|{settings['branch']}|{api_base_url}|{raw_base_url}"
    is_frozen = bool(getattr(sys, "frozen", False))
    plat_name = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"

    base_res: dict[str, Any] = {
        "ok": True,
        "configured": bool(repo),
        "enabled": settings["enabled"],
        "github_repo": repo,
        "branch": settings["branch"],
        "check_interval_minutes": settings["check_interval_minutes"],
        "sync_peers_after_update": settings["sync_peers_after_update"],
        "current_version": current_version,
        "latest_version": current_version,
        "latest_ref": settings["branch"],
        "has_update": False,
        "is_frozen": is_frozen,
        "update_mode": "installer" if is_frozen else "hot",
        "platform": plat_name,
        "asset_name": "",
        "download_url": f"https://github.com/{repo}/releases/latest" if repo else "",
        "release_notes": "",
        "release_url": f"https://github.com/{repo}" if repo else "",
        "last_checked_at": None,
        "error": None,
    }

    if not repo:
        return base_res

    now = time.time()
    if not force:
        with _UPDATE_CHECK_LOCK:
            cached = _UPDATE_CHECK_CACHE.get(cache_key)
            if cached and (now - float(cached.get("_ts") or 0)) < interval_sec:
                out = {k: v for k, v in cached.items() if k != "_ts"}
                out["current_version"] = current_version
                out["has_update"] = _is_newer_version(str(out.get("latest_version") or ""), current_version)
                return out

    api_base = (api_base_url or "https://api.github.com").rstrip("/")
    raw_base = (raw_base_url or "https://raw.githubusercontent.com").rstrip("/")
    headers = {"User-Agent": f"Tailscale-Disk/{current_version}", "Accept": "application/vnd.github+json"}

    latest_version = ""
    latest_ref = settings["branch"]
    release_notes = ""
    release_url = f"https://github.com/{repo}"
    asset_name = ""
    download_url = f"https://github.com/{repo}/releases/latest"
    err_msg: str | None = None

    try:
        req = Request(f"{api_base}/repos/{repo}/releases/latest", headers=headers)
        with urlopen(req, timeout=8) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
            tag = str(rel.get("tag_name") or "").strip()
            if tag:
                latest_version = tag.lstrip("vV")
                latest_ref = tag
                release_notes = str(rel.get("body") or "").strip()[:600]
                release_url = str(rel.get("html_url") or release_url)
                asset_name, matched_url = _match_release_asset(rel.get("assets") or [], plat_name)
                download_url = matched_url or release_url
    except Exception as exc:
        try:
            req = Request(f"{raw_base}/{repo}/{settings['branch']}/VERSION", headers={"User-Agent": headers["User-Agent"]})
            with urlopen(req, timeout=8) as resp:
                vtxt = resp.read().decode("utf-8", errors="replace").strip()
                if vtxt:
                    latest_version = vtxt.lstrip("vV")
                    latest_ref = settings["branch"]
        except Exception as exc2:
            err_msg = f"无法连接 GitHub 检查更新：{exc2 or exc}"

    result = dict(base_res)
    result["last_checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if latest_version:
        result["latest_version"] = latest_version
        result["latest_ref"] = latest_ref
        result["has_update"] = _is_newer_version(latest_version, current_version)
        result["release_notes"] = release_notes
        result["release_url"] = release_url
        result["asset_name"] = asset_name
        result["download_url"] = download_url
    if err_msg:
        result["error"] = err_msg

    with _UPDATE_CHECK_LOCK:
        _UPDATE_CHECK_CACHE[cache_key] = {**result, "_ts": now}
    return result


def apply_github_update(
    base_dir: Path,
    config: dict[str, Any],
    payload: dict[str, Any],
    httpd: Any = None,
) -> dict[str, Any]:
    """Download latest whitelisted files from GitHub, validate syntax, apply atomically, sync peers, then restart."""
    settings = get_auto_update_config(base_dir, config)
    repo = str(payload.get("github_repo") or settings["github_repo"]).strip().removesuffix(".git")
    if not repo or not _GITHUB_REPO_RE.match(repo):
        raise ValueError("尚未配置有效的 GitHub 仓库（格式 owner/repo）")

    ref = str(payload.get("ref") or "").strip()
    raw_base = str(payload.get("raw_base_url") or "https://raw.githubusercontent.com").rstrip("/")
    api_base = str(payload.get("api_base_url") or "https://api.github.com").rstrip("/")
    is_frozen = bool(getattr(sys, "frozen", False) or payload.get("force_frozen"))

    if is_frozen:
        chk = check_github_update(base_dir, config, force=True, api_base_url=api_base, raw_base_url=raw_base)
        dl_url = str(chk.get("download_url") or chk.get("release_url") or f"https://github.com/{repo}/releases/latest")
        asset = str(chk.get("asset_name") or "")
        return {
            "ok": True,
            "update_mode": "installer",
            "version": str(chk.get("latest_version") or get_app_version(base_dir)),
            "asset_name": asset,
            "download_url": dl_url,
            "updated_count": 0,
            "restarting": False,
            "message": f"独立桌面客户端请下载新版安装包{f' ({asset})' if asset else ''}覆盖安装，现有配置会自动保留",
        }
    if not ref:
        chk = check_github_update(base_dir, config, force=True, api_base_url=api_base, raw_base_url=raw_base)
        ref = str(chk.get("latest_ref") or settings["branch"])

    want_sync = bool(payload.get("sync_peers", settings["sync_peers_after_update"]))
    want_restart = bool(payload.get("restart", True))
    required_files = {"server.py", "storage.py", "onboarding.py", "web/index.html", "web/app.js"}
    all_targets = list(AGENT_FILES) + [f"web/{w}" for w in WEB_FILES]
    ua = {"User-Agent": f"Tailscale-Disk/{get_app_version(base_dir)}"}

    staged: list[tuple[str, Path, bytes]] = []
    skipped: list[str] = []

    for rel in all_targets:
        url = f"{raw_base}/{repo}/{ref}/{rel}"
        try:
            with urlopen(Request(url, headers=ua), timeout=15) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                raw = resp.read()
        except Exception as exc:
            if rel in required_files:
                raise RuntimeError(f"从 GitHub 下载核心文件 {rel} 失败：{exc}") from exc
            continue

        dest = (base_dir / rel).resolve()
        if base_dir.resolve() not in dest.parents:
            raise ValueError(f"非法目标路径: {rel}")

        if dest.is_file() and _sha256_bytes(dest.read_bytes()) == _sha256_bytes(raw):
            skipped.append(rel)
            continue

        if rel.endswith(".py"):
            try:
                compile(raw.decode("utf-8"), rel, "exec")
            except SyntaxError as exc:
                raise RuntimeError(f"Python 语法预检失败 ({rel}): {exc}") from exc

        staged.append((rel, dest, raw))

    updated: list[str] = []
    for rel, dest, raw in staged:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.ghupdate.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, dest)
        updated.append(rel)

    with _UPDATE_CHECK_LOCK:
        _UPDATE_CHECK_CACHE.clear()

    peer_sync_result: dict[str, Any] | None = None
    if want_sync and updated:
        try:
            peer_sync_result = update_all_nodes(base_dir, config)
        except Exception as exc:
            peer_sync_result = {"ok": False, "message": f"同步局域网节点失败: {exc}"}

    restarting = bool(updated and want_restart)
    if restarting:
        _schedule_self_restart(base_dir, httpd=httpd)

    new_ver = get_app_version(base_dir)
    msg = f"本机已更新至 v{new_ver}（{len(updated)} 个文件）" if updated else f"本机已是最新版本 v{new_ver}"
    if peer_sync_result and peer_sync_result.get("message"):
        msg += f"；局域网节点：{peer_sync_result['message']}"
    if restarting:
        msg += "，正在重启本机服务…"

    return {
        "ok": True,
        "version": new_ver,
        "ref": ref,
        "updated": updated,
        "updated_count": len(updated),
        "skipped_count": len(skipped),
        "peer_sync": peer_sync_result,
        "restarting": restarting,
        "message": msg,
    }


def start_background_update_checker(base_dir: Path, config: dict[str, Any]) -> None:
    """Start a daemon thread that periodically checks GitHub for updates (notify-only, never auto-restarts)."""
    def _loop() -> None:
        time.sleep(15)
        while True:
            try:
                settings = get_auto_update_config(base_dir, config)
                if settings["enabled"] and settings["github_repo"]:
                    check_github_update(base_dir, config, force=True)
                sleep_sec = max(300, settings["check_interval_minutes"] * 60)
            except Exception:
                sleep_sec = 3600
            time.sleep(sleep_sec)

    threading.Thread(target=_loop, name="tsdisk-update-checker", daemon=True).start()


def render_install_script(hub_url: str, port: int = 8765, mode: str = "agent") -> str:
    """Generate a one-line installer script (mode='agent' or mode='hub')."""
    files_list = " ".join(AGENT_FILES)
    web_list = " ".join(WEB_FILES)
    is_hub = mode == "hub"
    web_block = (
        f"""
mkdir -p "$INSTALL_DIR/web"
for wf in {web_list}; do
  echo "  -> 下载 web/$wf"
  curl -fsSL "$HUB_URL/api/onboarding/agent-file/web/$wf" -o "$INSTALL_DIR/web/$wf"
done
"""
        if is_hub
        else ""
    )
    serve_block = (
        '  tailscale serve --bg "http://$TS_IP:$AGENT_PORT" || true\n  echo "[Tailscale Disk] 已开启主节点 HTTPS 入口"\n'
        if is_hub
        else ""
    )
    return f"""#!/usr/bin/env bash
set -euo pipefail

HUB_URL="{hub_url.rstrip('/')}"
AGENT_PORT="{port}"
INSTALL_DIR="/opt/tailscale-disk"

echo "[Tailscale Disk] 正在检测本机 Tailscale IP..."
TS_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
if [ -z "$TS_IP" ]; then
  echo "错误：未检测到 Tailscale IPv4，请先安装并运行 tailscale up 登录你的账号。" >&2
  exit 1
fi
HOST_NAME="$(hostname -s 2>/dev/null || hostname || echo node)"

echo "[Tailscale Disk] 安装目录: $INSTALL_DIR | 模式: {'主节点 (Hub)' if is_hub else '子节点 (Agent)'} | 绑定地址: $TS_IP:$AGENT_PORT"
mkdir -p "$INSTALL_DIR"
for f in {files_list}; do
  echo "  -> 下载 $f"
  curl -fsSL "$HUB_URL/api/onboarding/agent-file/$f" -o "$INSTALL_DIR/$f"
done
{web_block}
cat > "$INSTALL_DIR/config.json" <<EOF
{{
  "host": "$TS_IP",
  "port": $AGENT_PORT,
  "refresh_interval_sec": 20,
  "excluded_os": ["ios", "android"],
  "local_roots": [
    {{
      "id": "root",
      "name": "$HOST_NAME /",
      "path": "/"
    }}
  ],
  "auto_mount_volumes": false,
  "remote_devices": []
}}
EOF

if command -v systemctl >/dev/null 2>&1; then
  cat > /etc/systemd/system/tailscale-disk-agent.service <<'UNIT'
[Unit]
Description=Tailscale Disk Node
After=network-online.target tailscaled.service
Wants=network-online.target tailscaled.service

[Service]
Type=simple
WorkingDirectory=/opt/tailscale-disk
ExecStart=/usr/bin/python3 /opt/tailscale-disk/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --now tailscale-disk-agent.service
  systemctl restart tailscale-disk-agent.service
{serve_block}  echo "[Tailscale Disk] 服务已启动（systemd），仅监听 $TS_IP:$AGENT_PORT"
else
  pkill -f "$INSTALL_DIR/server.py" 2>/dev/null || true
  nohup python3 "$INSTALL_DIR/server.py" >/tmp/tailscale-disk-agent.log 2>&1 </dev/null &
{serve_block}  echo "[Tailscale Disk] 服务已后台启动，仅监听 $TS_IP:$AGENT_PORT"
fi
echo "[Tailscale Disk] 完成！回到主节点「Tailscale 局域网和设备管理」点击「一键接入」即可使用。"
"""


def render_windows_install_script(hub_url: str, port: int = 8765, mode: str = "agent") -> str:
    """Generate a PowerShell one-line installer for Windows nodes (mode='agent' or mode='hub')."""
    files_ps = ", ".join(f'"{f}"' for f in AGENT_FILES)
    web_ps = ", ".join(f'"{f}"' for f in WEB_FILES)
    is_hub = mode == "hub"
    web_block = (
        f"""
$WebDir = Join-Path $InstallDir "web"
New-Item -ItemType Directory -Force -Path $WebDir | Out-Null
foreach ($wf in @({web_ps})) {{
  Write-Host "  -> 下载 web/$wf"
  Invoke-WebRequest -UseBasicParsing "$HubUrl/api/onboarding/agent-file/web/$wf" -OutFile (Join-Path $WebDir $wf)
}}
"""
        if is_hub
        else ""
    )
    serve_block = '& $TsBin serve --bg "http://$TsIp`:$AgentPort"\n' if is_hub else ""
    return f"""$ErrorActionPreference = "Stop"
$HubUrl = "{hub_url.rstrip('/')}"
$AgentPort = {port}
$InstallDir = Join-Path $env:LOCALAPPDATA "TailscaleDisk"

Write-Host "[Tailscale Disk] 正在检测本机 Tailscale IP..."
$TsBin = (Get-Command tailscale -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
if (-not $TsBin -and (Test-Path "C:\\Program Files\\Tailscale\\tailscale.exe")) {{ $TsBin = "C:\\Program Files\\Tailscale\\tailscale.exe" }}
if (-not $TsBin) {{ throw "未找到 tailscale.exe，请先安装并登录 Tailscale。" }}
$TsIp = (& $TsBin ip -4 | Select-Object -First 1).Trim()
if (-not $TsIp) {{ throw "未检测到 Tailscale IPv4，请先登录你的 Tailscale 账号。" }}

Write-Host "[Tailscale Disk] 安装目录: $InstallDir | 绑定地址: $TsIp`:$AgentPort"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
foreach ($f in @({files_ps})) {{
  Write-Host "  -> 下载 $f"
  Invoke-WebRequest -UseBasicParsing "$HubUrl/api/onboarding/agent-file/$f" -OutFile (Join-Path $InstallDir $f)
}}
{web_block}
$Cfg = @{{
  host = $TsIp
  port = $AgentPort
  refresh_interval_sec = 20
  excluded_os = @("ios", "android")
  local_roots = @(@{{ id = "home"; name = "$env:COMPUTERNAME 主目录"; path = $env:USERPROFILE }})
  auto_mount_volumes = $true
  remote_devices = @()
}} | ConvertTo-Json -Depth 4
Set-Content -Path (Join-Path $InstallDir "config.json") -Value $Cfg -Encoding UTF8

$PyBin = (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
if (-not $PyBin) {{ throw "未找到 python，请先安装 Python 3.10+。" }}
Start-Process -FilePath $PyBin -ArgumentList (Join-Path $InstallDir "server.py") -WorkingDirectory $InstallDir -WindowStyle Hidden
{serve_block}Write-Host "[Tailscale Disk] Windows 节点已在后台启动，仅监听 $TsIp`:$AgentPort"
Write-Host "[Tailscale Disk] 完成！回到主节点「Tailscale 局域网和设备管理」点击「一键接入」即可使用。"
"""


