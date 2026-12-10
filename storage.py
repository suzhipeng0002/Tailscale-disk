"""Device discovery (Tailscale) and disk capacity collection with APFS deduplication."""

from __future__ import annotations

import json
import os
import plistlib
import platform
import re
import shutil
import string
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DISCOVERED_REMOTE_ROOTS: dict[str, dict[str, str]] = {}


def get_discovered_remote_roots() -> dict[str, dict[str, str]]:
    return dict(_DISCOVERED_REMOTE_ROOTS)


# System-internal mount prefixes on macOS that should not be shown as user storage disks.
_IGNORED_MOUNT_PREFIXES = (
    "/dev",
    "/System/Volumes/VM",
    "/System/Volumes/Preboot",
    "/System/Volumes/Update",
    "/System/Volumes/xarts",
    "/System/Volumes/iSCPreboot",
    "/System/Volumes/Hardware",
    "/System/Volumes/Data/home",
    "/private/var/vm",
)

# Internal firmware/recovery APFS volume names that do not represent user storage pools.
_INTERNAL_APFS_NAMES = {"iSCPreboot", "xART", "Hardware", "Recovery", "Update"}


def _run_cmd(cmd: list[str], timeout: int = 5) -> tuple[int, bytes, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", errors="replace").strip()
    except FileNotFoundError:
        return 127, b"", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, b"", f"timeout after {timeout}s"
    except Exception as exc:
        return 1, b"", str(exc)


def parse_tailscale_status(
    raw: dict[str, Any],
    excluded_os: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse `tailscale status --json`, excluding mobile devices (iOS/Android)."""
    blocked = {o.lower() for o in (excluded_os or {"ios", "android"})}
    devices: list[dict[str, Any]] = []

    self_node = raw.get("Self")
    cert_domains = raw.get("CertDomains") or []
    if isinstance(self_node, dict):
        os_name = str(self_node.get("OS") or platform.system())
        if os_name.lower() not in blocked:
            ips = self_node.get("TailscaleIPs") or []
            ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
            dns_name = str(self_node.get("DNSName") or "").rstrip(".")
            https_ready = bool(dns_name and (dns_name in cert_domains or len(cert_domains) > 0))
            devices.append(
                {
                    "id": "local",
                    "name": self_node.get("HostName") or platform.node() or "MacBook",
                    "os": os_name,
                    "tailscale_ip": ipv4,
                    "dns_name": dns_name,
                    "https_ready": https_ready,
                    "is_self": True,
                    "online": True,
                    "connection": "local",
                    "connection_label": "本机服务",
                    "status": "online",
                    "error": None,
                }
            )

    peers = raw.get("Peer") or {}
    for peer_id, peer in peers.items():
        if not isinstance(peer, dict):
            continue
        os_name = str(peer.get("OS") or "unknown")
        if os_name.lower() in blocked:
            continue

        ips = peer.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
        online = bool(peer.get("Online", False))
        cur_addr = peer.get("CurAddr") or ""
        relay = peer.get("Relay") or ""

        if not online:
            conn = "offline"
            conn_label = "离线"
        elif cur_addr:
            conn = "direct"
            conn_label = "P2P 直连"
        elif relay:
            conn = "relay"
            conn_label = f"中继 ({relay})"
        else:
            conn = "online"
            conn_label = "在线"

        name = peer.get("HostName") or (peer.get("DNSName") or "").split(".")[0] or peer_id[:8]
        devices.append(
            {
                "id": f"peer-{ipv4 or peer_id[:8]}",
                "name": name,
                "os": os_name,
                "tailscale_ip": ipv4,
                "is_self": False,
                "online": online,
                "connection": conn,
                "connection_label": conn_label,
                "status": "online" if online else "offline",
                "error": None if online else "设备当前离线",
            }
        )

    return devices


def _tailscale_bin() -> str:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        "/opt/homebrew/bin/tailscale",
        "/usr/local/bin/tailscale",
    ):
        if Path(candidate).exists():
            return candidate
    return "tailscale"


def get_tailscale_status_raw() -> tuple[dict[str, Any] | None, str | None]:
    rc, out, err = _run_cmd([_tailscale_bin(), "status", "--json"], timeout=5)
    if rc != 0:
        return None, f"无法读取 Tailscale 状态: {err or '未知错误'}"
    try:
        return json.loads(out.decode("utf-8")), None
    except Exception as exc:
        return None, f"解析 Tailscale 状态失败: {exc}"


def get_tailscale_devices(excluded_os: list[str] | None = None) -> tuple[list[dict[str, Any]], str | None]:
    data, err = get_tailscale_status_raw()
    if data is None:
        fallback = [
            {
                "id": "local",
                "name": platform.node() or "MacBook",
                "os": platform.system(),
                "tailscale_ip": "",
                "is_self": True,
                "online": True,
                "connection": "local",
                "connection_label": "本机服务",
                "status": "online",
                "error": None,
            }
        ]
        return fallback, err
    return parse_tailscale_status(data, set(excluded_os or ["ios", "android"])), None


def _friendly_peer_name(peer: dict[str, Any], peer_id: str, remote_cfg: dict[str, Any] | None = None) -> str:
    if remote_cfg and remote_cfg.get("name"):
        return str(remote_cfg["name"])
    host = str(peer.get("HostName") or "").strip()
    dns_short = str(peer.get("DNSName") or "").strip().rstrip(".").split(".")[0]
    if host and host.lower() != "localhost":
        return host
    if dns_short:
        return dns_short
    return host or peer_id[:8]


def _disk_totals(disks: list[dict[str, Any]]) -> tuple[int, int, int, str | None]:
    total = used = free = 0
    default_root: str | None = None
    for dk in disks:
        if dk.get("status") == "ok" and dk.get("counted_in_total") and isinstance(dk.get("total_bytes"), int):
            total += dk["total_bytes"]
            used += dk.get("used_bytes") or 0
            free += dk.get("free_bytes") or 0
        if not default_root and dk.get("status") == "ok" and dk.get("root_id"):
            default_root = str(dk["root_id"])
    return total, used, free, default_root


def parse_tailscale_topology(
    raw: dict[str, Any] | None,
    devices: list[dict[str, Any]],
    remote_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Build full tailnet topology graph (including mobile clients, storage nodes, edges & DERP regions)."""
    dev_by_ip = {d.get("tailscale_ip"): d for d in devices if d.get("tailscale_ip")}
    self_dev = next((d for d in devices if d.get("is_self")), None)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    derp_regions: set[str] = set()

    self_node = (raw or {}).get("Self") if isinstance(raw, dict) else None
    if isinstance(self_node, dict):
        ips = self_node.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
        dns_name = str(self_node.get("DNSName") or "").rstrip(".")
        relay = str(self_node.get("Relay") or "")
        if relay:
            derp_regions.add(relay)
        disks = (self_dev or {}).get("disks") or []
        t_b, u_b, f_b, def_root = _disk_totals(disks)
        nodes.append(
            {
                "id": "local",
                "device_id": "local",
                "name": str(self_node.get("HostName") or platform.node() or "MacBook"),
                "hostname": str(self_node.get("HostName") or ""),
                "os": str(self_node.get("OS") or platform.system()),
                "role": "hub",
                "role_label": "本机中枢",
                "tailscale_ip": ipv4,
                "dns_name": dns_name,
                "online": True,
                "active": True,
                "connection": "local",
                "connection_label": "本机服务",
                "cur_addr": "",
                "relay": relay,
                "rx_bytes": int(self_node.get("RxBytes") or 0),
                "tx_bytes": int(self_node.get("TxBytes") or 0),
                "agent_enabled": True,
                "disk_count": len([dk for dk in disks if dk.get("status") == "ok"]),
                "total_bytes": t_b,
                "used_bytes": u_b,
                "free_bytes": f_b,
                "used_percent": round((u_b / t_b) * 100, 1) if t_b > 0 else 0.0,
                "default_root_id": def_root,
                "disks": disks,
            }
        )
    elif self_dev:
        disks = self_dev.get("disks") or []
        t_b, u_b, f_b, def_root = _disk_totals(disks)
        nodes.append(
            {
                "id": "local",
                "device_id": "local",
                "name": str(self_dev.get("name") or "MacBook"),
                "hostname": str(self_dev.get("name") or ""),
                "os": str(self_dev.get("os") or platform.system()),
                "role": "hub",
                "role_label": "本机中枢",
                "tailscale_ip": str(self_dev.get("tailscale_ip") or ""),
                "dns_name": str(self_dev.get("dns_name") or ""),
                "online": True,
                "active": True,
                "connection": "local",
                "connection_label": "本机服务",
                "cur_addr": "",
                "relay": "",
                "rx_bytes": 0,
                "tx_bytes": 0,
                "agent_enabled": True,
                "disk_count": len([dk for dk in disks if dk.get("status") == "ok"]),
                "total_bytes": t_b,
                "used_bytes": u_b,
                "free_bytes": f_b,
                "used_percent": round((u_b / t_b) * 100, 1) if t_b > 0 else 0.0,
                "default_root_id": def_root,
                "disks": disks,
            }
        )

    peers = (raw or {}).get("Peer") or {} if isinstance(raw, dict) else {}
    for peer_id, peer in peers.items():
        if not isinstance(peer, dict):
            continue
        os_name = str(peer.get("OS") or "unknown")
        os_low = os_name.lower()
        is_mobile = os_low in {"ios", "android"}
        ips = peer.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
        dns_name = str(peer.get("DNSName") or "").rstrip(".")
        online = bool(peer.get("Online", False))
        active = bool(peer.get("Active", False))
        cur_addr = str(peer.get("CurAddr") or "")
        relay = str(peer.get("Relay") or "")
        if relay:
            derp_regions.add(relay)

        rcfg = remote_map.get(ipv4) or remote_map.get(str(peer.get("HostName") or ""))
        matched_dev = dev_by_ip.get(ipv4)
        disks = (matched_dev or {}).get("disks") or []
        t_b, u_b, f_b, def_root = _disk_totals(disks)
        agent_enabled = bool(rcfg and rcfg.get("agent_url"))

        if not online:
            conn, conn_label = "offline", "离线"
        elif cur_addr:
            conn, conn_label = "direct", "P2P 直连"
        elif relay:
            conn, conn_label = "relay", f"中继 ({relay})"
        else:
            conn, conn_label = "online", "在线"

        if is_mobile:
            role, role_label = "client", "移动端访问"
        elif agent_enabled or def_root:
            role, role_label = "storage", "远程存储节点"
        else:
            role, role_label = "peer", "网络节点"

        nid = f"peer-{ipv4 or peer_id[:8]}"
        nodes.append(
            {
                "id": nid,
                "device_id": matched_dev["id"] if matched_dev else None,
                "name": _friendly_peer_name(peer, peer_id, rcfg),
                "hostname": str(peer.get("HostName") or ""),
                "os": os_name,
                "role": role,
                "role_label": role_label,
                "tailscale_ip": ipv4,
                "dns_name": dns_name,
                "online": online,
                "active": active,
                "connection": conn,
                "connection_label": conn_label,
                "cur_addr": cur_addr,
                "relay": relay,
                "rx_bytes": int(peer.get("RxBytes") or 0),
                "tx_bytes": int(peer.get("TxBytes") or 0),
                "agent_enabled": agent_enabled,
                "disk_count": len([dk for dk in disks if dk.get("status") == "ok"]),
                "total_bytes": t_b,
                "used_bytes": u_b,
                "free_bytes": f_b,
                "used_percent": round((u_b / t_b) * 100, 1) if t_b > 0 else 0.0,
                "default_root_id": def_root,
                "disks": disks,
            }
        )
        edges.append(
            {
                "id": f"local->{nid}",
                "source": "local",
                "target": nid,
                "connection": conn,
                "label": conn_label,
                "relay": relay,
                "cur_addr": cur_addr,
                "active": active,
                "online": online,
                "rx_bytes": int(peer.get("RxBytes") or 0),
                "tx_bytes": int(peer.get("TxBytes") or 0),
            }
        )

    return {
        "nodes": nodes,
        "edges": edges,
        "derp_regions": sorted(derp_regions),
    }


def _ping_single_peer(ip: str) -> tuple[str, dict[str, Any]]:
    rc, out, err = _run_cmd([_tailscale_bin(), "ping", "-c", "1", "--timeout=4s", ip], timeout=5)
    text = (out.decode("utf-8", errors="replace") + " " + err).strip()
    if rc != 0:
        return ip, {"ok": False, "latency_ms": None, "via": "offline", "detail": err or "超时"}
    m_ms = re.search(r"in\s+([0-9]+(?:\.[0-9]+)?)\s*ms", text)
    m_us = re.search(r"in\s+([0-9]+(?:\.[0-9]+)?)\s*(?:µs|us)", text)
    m_s = re.search(r"in\s+([0-9]+(?:\.[0-9]+)?)\s*s\b", text)
    latency_ms: float | None = None
    if m_ms:
        latency_ms = round(float(m_ms.group(1)), 1)
    elif m_us:
        latency_ms = round(float(m_us.group(1)) / 1000.0, 2)
    elif m_s:
        latency_ms = round(float(m_s.group(1)) * 1000.0, 1)
    m_derp = re.search(r"via\s+DERP\(([^)]+)\)", text)
    m_direct = re.search(r"via\s+([0-9a-fA-F.:\[\]]+:\d+)", text)
    if m_derp:
        via = "relay"
        detail = f"DERP ({m_derp.group(1)})"
    elif m_direct:
        via = "direct"
        detail = m_direct.group(1)
    else:
        via = "online"
        detail = "在线"
    return ip, {"ok": True, "latency_ms": latency_ms, "via": via, "detail": detail}


def ping_tailscale_peers(ips: list[str]) -> dict[str, dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor

    clean_ips = [ip for ip in ips if ip]
    if not clean_ips:
        return {}
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(clean_ips))) as pool:
        for ip, res in pool.map(_ping_single_peer, clean_ips):
            results[ip] = res
    return results


def _parse_df_k(df_text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    lines = [ln for ln in df_text.splitlines() if ln.strip()]
    for line in lines[1:]:
        parts = line.split()
        # Handle mount points with spaces by splitting first 8 columns (macOS df -k has 9 columns).
        if len(parts) < 6:
            continue
        fs = parts[0]
        if fs.startswith("map ") or fs == "devfs":
            continue
        try:
            total_kb = int(parts[1])
            used_kb = int(parts[2])
            avail_kb = int(parts[3])
        except ValueError:
            continue
        # On macOS `df -k`: Filesystem 1024-blocks Used Available Capacity iused ifree %iused Mounted on
        if len(parts) >= 9 and parts[4].endswith("%") and parts[7].endswith("%"):
            mount = " ".join(parts[8:])
        else:
            # POSIX `df -Pk`: Filesystem 1024-blocks Used Available Capacity Mounted on
            mount = " ".join(parts[5:])
        rows.append(
            {
                "filesystem": fs,
                "total_bytes": total_kb * 1024,
                "used_bytes": used_kb * 1024,
                "free_bytes": avail_kb * 1024,
                "mount": mount,
            }
        )
    return rows


def collect_macos_disks_from_data(
    apfs_plist: dict[str, Any] | None,
    df_text: str,
    home_dir: str = "",
) -> list[dict[str, Any]]:
    """Collect macOS disks while counting each APFS shared container pool exactly once."""
    disks: list[dict[str, Any]] = []
    apfs_volume_to_container: dict[str, dict[str, Any]] = {}

    if isinstance(apfs_plist, dict):
        for container in apfs_plist.get("Containers") or []:
            cref = container.get("ContainerReference")
            if not cref:
                continue
            volumes = container.get("Volumes") or []
            vol_names = [v.get("Name") for v in volumes if v.get("Name")]
            # Skip Apple Silicon internal firmware/recovery-only containers (e.g. disk1, disk2).
            if vol_names and all(n in _INTERNAL_APFS_NAMES for n in vol_names):
                continue
            total = container.get("CapacityCeiling")
            free = container.get("CapacityFree")
            if not isinstance(total, int) or not isinstance(free, int) or total <= 0:
                continue
            used = max(0, total - free)
            c_info = {
                "container": cref,
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
                "volume_names": [n for n in vol_names if n not in _INTERNAL_APFS_NAMES],
            }
            for v in volumes:
                dev_id = v.get("DeviceIdentifier")
                if dev_id:
                    apfs_volume_to_container[dev_id] = c_info

    seen_containers: set[str] = set()
    seen_mounts: set[str] = set()

    for row in _parse_df_k(df_text):
        mount = row["mount"]
        fs = row["filesystem"]
        if any(mount == p or mount.startswith(p + "/") for p in _IGNORED_MOUNT_PREFIXES):
            continue
        if mount in seen_mounts:
            continue

        # Normalize `/dev/disk3s1s1` -> `disk3s1` or `disk3s5` for APFS lookup.
        dev_short = fs.removeprefix("/dev/")
        c_info = apfs_volume_to_container.get(dev_short)
        if not c_info and dev_short.count("s") >= 2:
            # Snapshot device like disk3s1s1 -> disk3s1
            c_info = apfs_volume_to_container.get(dev_short.rsplit("s", 1)[0])

        if c_info:
            cref = c_info["container"]
            if cref in seen_containers:
                continue
            seen_containers.add(cref)
            seen_mounts.add(mount)
            is_root = mount in ("/", "/System/Volumes/Data")
            vol_label = "Macintosh HD" if is_root else (Path(mount).name or cref)
            browse_root_id = "home" if is_root else f"vol-{Path(mount).name}"
            browse_path = home_dir if is_root else mount
            disks.append(
                {
                    "id": f"apfs-{cref}",
                    "name": vol_label,
                    "mount": "/" if is_root else mount,
                    "filesystem": f"APFS 共享池 ({cref})",
                    "shared_pool": True,
                    "pool_id": cref,
                    "total_bytes": c_info["total_bytes"],
                    "used_bytes": c_info["used_bytes"],
                    "free_bytes": c_info["free_bytes"],
                    "status": "ok",
                    "error": None,
                    "counted_in_total": True,
                    "root_id": browse_root_id,
                    "browse_path": browse_path,
                }
            )
        else:
            # Non-APFS external or mounted volume (e.g. exFAT /Volumes/Data)
            if not (mount == "/" or mount.startswith("/Volumes/")):
                continue
            seen_mounts.add(mount)
            vol_name = Path(mount).name if mount != "/" else "系统盘"
            browse_root_id = "home" if mount == "/" else f"vol-{vol_name}"
            browse_path = home_dir if mount == "/" else mount
            disks.append(
                {
                    "id": f"vol-{vol_name}",
                    "name": vol_name,
                    "mount": mount,
                    "filesystem": fs,
                    "shared_pool": False,
                    "pool_id": None,
                    "total_bytes": row["total_bytes"],
                    "used_bytes": row["used_bytes"],
                    "free_bytes": row["free_bytes"],
                    "status": "ok",
                    "error": None,
                    "counted_in_total": True,
                    "root_id": browse_root_id,
                    "browse_path": browse_path,
                }
            )

    return disks


def collect_windows_local_disks() -> list[dict[str, Any]]:
    """Collect all mounted Windows drive letters (C:\\, D:\\, ...) via stdlib shutil.disk_usage."""
    disks: list[dict[str, Any]] = []
    for letter in string.ascii_uppercase:
        drive = Path(f"{letter}:\\")
        if not drive.exists():
            continue
        try:
            usage = shutil.disk_usage(str(drive))
            if usage.total <= 0:
                continue
            disks.append(
                {
                    "id": f"win-{letter.lower()}",
                    "name": f"本地磁盘 ({letter}:)",
                    "mount": f"{letter}:\\",
                    "filesystem": "NTFS/Windows",
                    "shared_pool": False,
                    "pool_id": None,
                    "total_bytes": usage.total,
                    "used_bytes": usage.used,
                    "free_bytes": usage.free,
                    "status": "ok",
                    "error": None,
                    "counted_in_total": True,
                    "root_id": f"drive-{letter.lower()}",
                    "browse_path": f"{letter}:\\",
                }
            )
        except OSError:
            continue
    return disks


def collect_local_disks(home_dir: str = "", default_root_id: str = "home") -> tuple[list[dict[str, Any]], str | None]:
    if not home_dir:
        home_dir = str(Path.home())
    if platform.system() == "Windows":
        return collect_windows_local_disks(), None
    if platform.system() != "Darwin":
        raw_disks = collect_agent_local_disks()
        if raw_disks:
            return [
                {
                    "id": f"local-{Path(d['mount']).name or 'root'}",
                    "name": d["name"],
                    "mount": d["mount"],
                    "filesystem": d["filesystem"],
                    "shared_pool": False,
                    "pool_id": None,
                    "total_bytes": d["total_bytes"],
                    "used_bytes": d["used_bytes"],
                    "free_bytes": d["free_bytes"],
                    "status": "ok",
                    "error": None,
                    "counted_in_total": True,
                    "root_id": default_root_id if d["mount"] == "/" else None,
                    "browse_path": home_dir if d["mount"] == "/" else d["mount"],
                }
                for d in raw_disks
            ], None
    rc_df, out_df, err_df = _run_cmd(["df", "-k"], timeout=5)
    if rc_df != 0:
        return [
            {
                "id": "local-error",
                "name": "本机磁盘",
                "mount": "/",
                "filesystem": "未知",
                "shared_pool": False,
                "pool_id": None,
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
                "status": "error",
                "error": f"读取本机磁盘失败: {err_df or 'df 执行错误'}",
                "counted_in_total": False,
                "root_id": None,
                "browse_path": None,
            }
        ], err_df

    apfs_plist: dict[str, Any] | None = None
    if platform.system() == "Darwin":
        rc_apfs, out_apfs, _ = _run_cmd(["diskutil", "apfs", "list", "-plist"], timeout=5)
        if rc_apfs == 0 and out_apfs:
            try:
                apfs_plist = plistlib.loads(out_apfs)
            except Exception:
                apfs_plist = None

    disks = collect_macos_disks_from_data(
        apfs_plist=apfs_plist,
        df_text=out_df.decode("utf-8", errors="replace"),
        home_dir=home_dir,
    )
    if not disks:
        try:
            usage = shutil.disk_usage(home_dir)
            disks.append(
                {
                    "id": "local-fallback",
                    "name": "主存储",
                    "mount": "/",
                    "filesystem": "Local",
                    "shared_pool": False,
                    "pool_id": None,
                    "total_bytes": usage.total,
                    "used_bytes": usage.used,
                    "free_bytes": usage.free,
                    "status": "ok",
                    "error": None,
                    "counted_in_total": True,
                    "root_id": "home",
                    "browse_path": home_dir,
                }
            )
        except Exception as exc:
            return [
                {
                    "id": "local-error",
                    "name": "本机磁盘",
                    "mount": "/",
                    "filesystem": "未知",
                    "shared_pool": False,
                    "pool_id": None,
                    "total_bytes": None,
                    "used_bytes": None,
                    "free_bytes": None,
                    "status": "error",
                    "error": f"无法读取磁盘容量: {exc}",
                    "counted_in_total": False,
                    "root_id": None,
                    "browse_path": None,
                }
            ], str(exc)

    return disks, None


def collect_remote_disks(device: dict[str, Any], remote_cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Collect disks from a remote non-mobile device over SSH if configured."""
    if not device.get("online"):
        return [
            {
                "id": f"{device['id']}-offline",
                "name": "远程存储",
                "mount": "-",
                "filesystem": "-",
                "shared_pool": False,
                "pool_id": None,
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
                "status": "offline",
                "error": "设备离线，容量未知（未计入合计）",
                "counted_in_total": False,
                "root_id": None,
                "browse_path": None,
            }
        ]

    if not remote_cfg:
        return [
            {
                "id": f"{device['id']}-unknown",
                "name": "未接入磁盘监控",
                "mount": "-",
                "filesystem": "-",
                "shared_pool": False,
                "pool_id": None,
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
                "status": "unknown",
                "error": "未配置 SSH 凭据，容量未知（未计入合计）",
                "counted_in_total": False,
                "root_id": None,
                "browse_path": None,
            }
        ]

    mount_roots: dict[str, dict[str, Any]] = {}
    agent_url = str(remote_cfg.get("agent_url") or "").strip().rstrip("/")
    if agent_url:
        for r in remote_cfg.get("roots") or []:
            if r.get("id"):
                mount_roots[str(r.get("mount") or "/")] = r
        try:
            from urllib.request import urlopen

            with urlopen(f"{agent_url}/api/disks", timeout=3) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            raw_disks = payload.get("disks") or []
            if raw_disks:
                disks: list[dict[str, Any]] = []
                dev_name = str(remote_cfg.get("name") or device.get("name") or "远程设备")
                ip_slug = re.sub(r"[^a-z0-9]+", "-", str(device.get("tailscale_ip") or device.get("id") or "peer").lower()).strip("-")
                for row in raw_disks:
                    mount = str(row.get("mount") or "/")
                    matched_root = mount_roots.get(mount)
                    remote_rid = str(row.get("root_id") or ("root" if mount == "/" else ""))
                    if matched_root:
                        eff_root_id = str(matched_root["id"])
                        eff_browse = str(matched_root.get("path") or mount)
                    elif remote_rid:
                        eff_root_id = f"remote-{ip_slug}-{remote_rid}"
                        eff_browse = str(row.get("browse_path") or mount)
                        _DISCOVERED_REMOTE_ROOTS[eff_root_id] = {
                            "id": eff_root_id,
                            "name": f"{dev_name} · {row.get('name') or mount}",
                            "path": eff_browse,
                            "remote_url": agent_url,
                            "remote_root_id": remote_rid,
                        }
                    else:
                        eff_root_id = None
                        eff_browse = None
                    disks.append(
                        {
                            "id": f"{device['id']}-{Path(mount).name or 'root'}",
                            "name": row.get("name") or Path(mount).name or "系统盘",
                            "mount": mount,
                            "filesystem": row.get("filesystem") or "-",
                            "shared_pool": bool(row.get("shared_pool", False)),
                            "pool_id": row.get("pool_id"),
                            "total_bytes": row.get("total_bytes"),
                            "used_bytes": row.get("used_bytes"),
                            "free_bytes": row.get("free_bytes"),
                            "status": "ok",
                            "error": None,
                            "counted_in_total": True,
                            "root_id": eff_root_id,
                            "browse_path": eff_browse,
                        }
                    )
                return disks
        except Exception:
            pass

    ssh_user = remote_cfg.get("ssh_user")
    ssh_host = remote_cfg.get("ssh_host") or device.get("tailscale_ip")
    ssh_port = str(remote_cfg.get("ssh_port", 22))
    target = f"{ssh_user}@{ssh_host}" if ssh_user else str(ssh_host)
    rc, out, err = _run_cmd(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=4",
            "-p",
            ssh_port,
            target,
            "df -Pk",
        ],
        timeout=6,
    )
    if rc != 0:
        return [
            {
                "id": f"{device['id']}-err",
                "name": "远程存储",
                "mount": "-",
                "filesystem": "-",
                "shared_pool": False,
                "pool_id": None,
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
                "status": "error",
                "error": f"读取失败: {err or 'SSH 连接失败'}（未计入合计）",
                "counted_in_total": False,
                "root_id": None,
                "browse_path": None,
            }
        ]

    disks: list[dict[str, Any]] = []
    seen_fs: set[str] = set()
    for row in _parse_df_k(out.decode("utf-8", errors="replace")):
        fs = row["filesystem"]
        mount = row["mount"]
        if not fs.startswith("/dev/") or fs in seen_fs:
            continue
        if mount.startswith(("/boot", "/snap", "/run", "/sys", "/proc")):
            continue
        seen_fs.add(fs)
        matched_root = mount_roots.get(mount)
        disks.append(
            {
                "id": f"{device['id']}-{Path(mount).name or 'root'}",
                "name": Path(mount).name or "系统盘",
                "mount": mount,
                "filesystem": fs,
                "shared_pool": False,
                "pool_id": None,
                "total_bytes": row["total_bytes"],
                "used_bytes": row["used_bytes"],
                "free_bytes": row["free_bytes"],
                "status": "ok",
                "error": None,
                "counted_in_total": True,
                "root_id": matched_root["id"] if matched_root else None,
                "browse_path": (matched_root.get("path") or mount) if matched_root else None,
            }
        )
    return disks


def collect_agent_local_disks() -> list[dict[str, Any]]:
    """Lightweight disk collector exposed by remote agents at /api/disks."""
    if platform.system() == "Windows":
        return collect_windows_local_disks()
    if platform.system() == "Darwin":
        disks, _ = collect_local_disks()
        return [d for d in disks if d.get("status") == "ok"]
    rc, out, _ = _run_cmd(["df", "-Pk"], timeout=4)
    if rc != 0:
        return []
    disks: list[dict[str, Any]] = []
    seen_fs: set[str] = set()
    for row in _parse_df_k(out.decode("utf-8", errors="replace")):
        fs = row["filesystem"]
        mount = row["mount"]
        if not fs.startswith("/dev/") or fs in seen_fs:
            continue
        if mount.startswith(("/boot", "/snap", "/run", "/sys", "/proc")):
            continue
        seen_fs.add(fs)
        disks.append(
            {
                "name": Path(mount).name or "系统盘",
                "mount": mount,
                "filesystem": fs,
                "total_bytes": row["total_bytes"],
                "used_bytes": row["used_bytes"],
                "free_bytes": row["free_bytes"],
            }
        )
    return disks


def aggregate_summary(devices: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum only valid, readable storage pools; unknown/offline/failed pools are excluded."""
    total_bytes = 0
    used_bytes = 0
    free_bytes = 0
    counted_disks = 0
    excluded_disks = 0
    online_devices = 0

    for dev in devices:
        if dev.get("online"):
            online_devices += 1
        for disk in dev.get("disks") or []:
            t = disk.get("total_bytes")
            u = disk.get("used_bytes")
            f = disk.get("free_bytes")
            if (
                disk.get("status") == "ok"
                and disk.get("counted_in_total")
                and isinstance(t, int)
                and isinstance(u, int)
                and isinstance(f, int)
                and t > 0
            ):
                total_bytes += t
                used_bytes += u
                free_bytes += f
                counted_disks += 1
            else:
                excluded_disks += 1

    return {
        "total_devices": len(devices),
        "online_devices": online_devices,
        "offline_devices": len(devices) - online_devices,
        "counted_disks": counted_disks,
        "excluded_disks": excluded_disks,
        "total_bytes": total_bytes,
        "used_bytes": used_bytes,
        "free_bytes": free_bytes,
        "used_percent": round((used_bytes / total_bytes) * 100, 1) if total_bytes > 0 else 0.0,
    }


def build_overview(config: dict[str, Any]) -> dict[str, Any]:
    excluded_os = config.get("excluded_os") or ["ios", "android"]
    raw_status, ts_error = get_tailscale_status_raw()
    if raw_status is None:
        devices = [
            {
                "id": "local",
                "name": platform.node() or "MacBook",
                "os": platform.system(),
                "tailscale_ip": "",
                "is_self": True,
                "online": True,
                "connection": "local",
                "connection_label": "本机服务",
                "status": "online",
                "error": None,
            }
        ]
    else:
        devices = parse_tailscale_status(raw_status, set(excluded_os))

    local_roots = config.get("local_roots") or []
    home_dir = local_roots[0]["path"] if local_roots else str(Path.home())
    default_root_id = local_roots[0]["id"] if local_roots else "home"

    active_tailnet = str(((raw_status or {}).get("CurrentTailnet") or {}).get("Name") or "")
    tmap = config.get("tailnet_devices")
    if isinstance(tmap, dict) and active_tailnet and active_tailnet in tmap:
        active_remote_list = tmap.get(active_tailnet) or []
    else:
        active_remote_list = config.get("remote_devices") or []

    remote_map: dict[str, dict[str, Any]] = {}
    for item in active_remote_list:
        key = item.get("tailscale_ip") or item.get("name")
        if key:
            remote_map[key] = item

    for dev in devices:
        if dev.get("is_self"):
            disks, disk_err = collect_local_disks(home_dir=home_dir, default_root_id=default_root_id)
            dev["disks"] = disks
            if disk_err:
                dev["error"] = disk_err
        else:
            rcfg = remote_map.get(dev.get("tailscale_ip")) or remote_map.get(dev.get("name"))
            dev["disks"] = collect_remote_disks(dev, rcfg)

    summary = aggregate_summary(devices)
    topology = parse_tailscale_topology(raw_status, devices, remote_map)
    self_dev = next((d for d in devices if d.get("is_self")), None)
    self_ip = (self_dev or {}).get("tailscale_ip") or ""
    self_dns = (self_dev or {}).get("dns_name") or ""
    https_ready = bool((self_dev or {}).get("https_ready"))
    port = int(config.get("port", 8765))

    if self_dns and https_ready:
        ts_url = f"https://{self_dns}"
    elif self_dns:
        ts_url = f"http://{self_dns}:{port}"
    elif self_ip:
        ts_url = f"http://{self_ip}:{port}"
    else:
        ts_url = None

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "refresh_interval_sec": int(config.get("refresh_interval_sec", 20)),
        "tailscale_error": ts_error,
        "access_urls": {
            "local": f"http://127.0.0.1:{port}",
            "tailscale": ts_url,
        },
        "summary": summary,
        "devices": devices,
        "topology": topology,
    }
