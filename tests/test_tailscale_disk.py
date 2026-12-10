import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import create_server, resolve_safe_path
from storage import (
    aggregate_summary,
    build_overview,
    collect_macos_disks_from_data,
    parse_tailscale_status,
    parse_tailscale_topology,
)


class TestTailscaleDisk(unittest.TestCase):
    def test_excludes_mobile_devices(self) -> None:
        sample = {
            "Self": {
                "HostName": "my-macbook",
                "OS": "macOS",
                "TailscaleIPs": ["100.64.0.1"],
            },
            "Peer": {
                "p1": {
                    "HostName": "iphone-11-pro-max",
                    "OS": "iOS",
                    "Online": True,
                    "TailscaleIPs": ["100.96.147.107"],
                },
                "p2": {
                    "HostName": "pixel-phone",
                    "OS": "android",
                    "Online": True,
                    "TailscaleIPs": ["100.96.147.108"],
                },
                "p3": {
                    "HostName": "dev-linux",
                    "OS": "linux",
                    "Online": True,
                    "CurAddr": "192.168.1.9:41641",
                    "TailscaleIPs": ["100.88.1.2"],
                },
                "p4": {
                    "HostName": "backup-box",
                    "OS": "linux",
                    "Online": False,
                    "TailscaleIPs": ["100.88.1.3"],
                },
            },
        }
        devices = parse_tailscale_status(sample, {"ios", "android"})
        names = [d["name"] for d in devices]
        self.assertEqual(names, ["my-macbook", "dev-linux", "backup-box"])
        self.assertEqual(devices[1]["connection"], "direct")
        self.assertEqual(devices[2]["status"], "offline")

    def test_apfs_shared_pool_counted_once(self) -> None:
        apfs_plist = {
            "Containers": [
                {
                    "ContainerReference": "disk1",
                    "CapacityCeiling": 524288000,
                    "CapacityFree": 503918592,
                    "Volumes": [
                        {"DeviceIdentifier": "disk1s1", "Name": "iSCPreboot"},
                        {"DeviceIdentifier": "disk1s2", "Name": "xART"},
                    ],
                },
                {
                    "ContainerReference": "disk3",
                    "CapacityCeiling": 494384795648,
                    "CapacityFree": 141330522112,
                    "Volumes": [
                        {"DeviceIdentifier": "disk3s1", "Name": "Macintosh HD"},
                        {"DeviceIdentifier": "disk3s5", "Name": "Data"},
                        {"DeviceIdentifier": "disk3s6", "Name": "VM"},
                    ],
                },
            ]
        }
        df_text = """Filesystem     1024-blocks      Used Available Capacity iused ifree %iused Mounted on
/dev/disk3s1s1   482797652  12217152 138018088     9%  1 1 0% /
/dev/disk3s6     482797652   3145820 138018088     3%  1 1 0% /System/Volumes/VM
/dev/disk3s5     482797652 312546096 138018088    70%  1 1 0% /System/Volumes/Data
/dev/disk1s1        512000      5740    492108     2%  1 1 0% /System/Volumes/iSCPreboot
/dev/disk4s2     976556028 676537336 300018692    70%  1 1 0% /Volumes/Data
"""
        disks = collect_macos_disks_from_data(apfs_plist, df_text, home_dir="/Users/alice")
        self.assertEqual(len(disks), 2)
        self.assertEqual(disks[0]["pool_id"], "disk3")
        self.assertTrue(disks[0]["shared_pool"])
        self.assertEqual(disks[0]["total_bytes"], 494384795648)
        self.assertEqual(disks[1]["name"], "Data")
        self.assertEqual(disks[1]["total_bytes"], 976556028 * 1024)

    def test_unknown_and_offline_excluded_from_summary(self) -> None:
        devices = [
            {
                "id": "local",
                "online": True,
                "disks": [
                    {
                        "status": "ok",
                        "counted_in_total": True,
                        "total_bytes": 1000,
                        "used_bytes": 400,
                        "free_bytes": 600,
                    },
                    {
                        "status": "error",
                        "counted_in_total": False,
                        "total_bytes": None,
                        "used_bytes": None,
                        "free_bytes": None,
                    },
                ],
            },
            {
                "id": "peer-1",
                "online": False,
                "disks": [
                    {
                        "status": "offline",
                        "counted_in_total": False,
                        "total_bytes": None,
                        "used_bytes": None,
                        "free_bytes": None,
                    }
                ],
            },
        ]
        summary = aggregate_summary(devices)
        self.assertEqual(summary["total_bytes"], 1000)
        self.assertEqual(summary["used_bytes"], 400)
        self.assertEqual(summary["free_bytes"], 600)
        self.assertEqual(summary["counted_disks"], 1)
        self.assertEqual(summary["excluded_disks"], 2)
        self.assertEqual(summary["online_devices"], 1)
        self.assertEqual(summary["offline_devices"], 1)

    def test_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PermissionError):
                resolve_safe_path(tmp, "../../etc/passwd")

    def test_http_crud_and_range_download(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "refresh_interval_sec": 20,
                "excluded_os": ["ios", "android"],
                "local_roots": [{"id": "testroot", "name": "Test", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = create_server(cfg)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. mkdir
                req = Request(
                    f"{base}/api/mkdir",
                    data=json.dumps({"root": "testroot", "path": "", "name": "docs"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                # 2. upload
                payload = b"0123456789abcdefghij"
                req = Request(
                    f"{base}/api/upload?root=testroot&path=docs&name=demo.txt",
                    data=payload,
                    headers={"Content-Length": str(len(payload))},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                # 3. Range download (Safari streaming/resume)
                req = Request(
                    f"{base}/api/download?root=testroot&path=docs/demo.txt",
                    headers={"Range": "bytes=4-9"},
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.read(), b"456789")

                # 4. rename
                req = Request(
                    f"{base}/api/rename",
                    data=json.dumps({"root": "testroot", "path": "docs/demo.txt", "new_name": "renamed.txt"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                # 5. traversal rejected
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/api/files?root=testroot&path=../../")
                self.assertEqual(ctx.exception.code, 403)

                # 6. recursive search
                with urlopen(f"{base}/api/search?root=testroot&q=renamed&scope=root") as resp:
                    self.assertEqual(resp.status, 200)
                    sdata = json.loads(resp.read().decode())
                    self.assertEqual(len(sdata["items"]), 1)
                    self.assertEqual(sdata["items"][0]["path"], "docs/renamed.txt")

                # 7. move file to root
                req = Request(
                    f"{base}/api/move",
                    data=json.dumps({"root": "testroot", "path": "docs/renamed.txt", "dest_dir": ""}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                    mdata = json.loads(resp.read().decode())
                    self.assertEqual(mdata["path"], "renamed.txt")

                # 8. thumbnail generation for a real 1x1 PNG
                png_1x1 = (
                    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
                    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
                )
                req = Request(
                    f"{base}/api/upload?root=testroot&path=&name=tiny.png",
                    data=png_1x1,
                    headers={"Content-Length": str(len(png_1x1))},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                if shutil.which("sips") or shutil.which("ffmpeg"):
                    with urlopen(f"{base}/api/thumb?root=testroot&path=tiny.png") as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("Content-Type"), "image/jpeg")
                        self.assertGreater(len(resp.read()), 50)

                # 8b. hidden files toggle (default hidden, shown when show_hidden=1)
                (Path(tmp) / ".secret_env").write_text("KEY=1", encoding="utf-8")
                with urlopen(f"{base}/api/files?root=testroot&path=&show_hidden=0") as resp:
                    names_default = [i["name"] for i in json.loads(resp.read().decode())["items"]]
                    self.assertNotIn(".secret_env", names_default)
                with urlopen(f"{base}/api/files?root=testroot&path=&show_hidden=1") as resp:
                    names_shown = [i["name"] for i in json.loads(resp.read().decode())["items"]]
                    self.assertIn(".secret_env", names_shown)

                # 8c. directory size endpoint
                with urlopen(f"{base}/api/dirsize?root=testroot&path=docs") as resp:
                    self.assertEqual(resp.status, 200)
                    ddata = json.loads(resp.read().decode())
                    self.assertIsInstance(ddata["size"], int)

                # 8d. save & cross-file symbol definition jump
                py_file = Path(tmp) / "docs" / "sample.py"
                py_file.write_text("def hello_world():\n    return 42\n", encoding="utf-8")
                with urlopen(f"{base}/api/symbol?root=testroot&project=docs&sym=hello_world") as resp:
                    self.assertEqual(resp.status, 200)
                    sym_data = json.loads(resp.read().decode())
                    self.assertEqual(len(sym_data["matches"]), 1)
                    self.assertEqual(sym_data["matches"][0]["line"], 1)
                req = Request(
                    f"{base}/api/save",
                    data=json.dumps({"root": "testroot", "path": "docs/sample.py", "content": "def hello_world():\n    return 99\n"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertIn("return 99", py_file.read_text(encoding="utf-8"))

                # 8e. interactive PTY terminal start -> input -> poll -> close
                req = Request(
                    f"{base}/api/term/start",
                    data=json.dumps({"root": "testroot", "project": "docs"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                    sid = json.loads(resp.read().decode())["session_id"]
                eol = "\r\n" if os.name == "nt" else "\n"
                req = Request(
                    f"{base}/api/term/input",
                    data=json.dumps({"session_id": sid, "data": f"echo HELLO_TAIL_TERM{eol}"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                collected = ""
                for _ in range(15):
                    with urlopen(f"{base}/api/term/poll?session_id={sid}") as resp:
                        collected += json.loads(resp.read().decode()).get("output", "")
                    if "HELLO_TAIL_TERM" in collected:
                        break
                    time.sleep(0.1)
                self.assertIn("HELLO_TAIL_TERM", collected)
                req = Request(
                    f"{base}/api/term/close",
                    data=json.dumps({"session_id": sid}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                # 9. delete
                req = Request(
                    f"{base}/api/delete",
                    data=json.dumps({"root": "testroot", "path": "renamed.txt"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
            finally:
                httpd.shutdown()
                httpd.server_close()

    @unittest.skipUnless(
        sys.platform == "darwin" and bool(shutil.which("tailscale")),
        "requires macOS with Tailscale CLI",
    )
    def test_live_overview_on_this_mac(self) -> None:
        overview = build_overview({"port": 8765, "excluded_os": ["ios", "android"], "local_roots": [{"id": "home", "name": "Home", "path": str(Path.home())}]})
        # Ensure iOS/Android phone is not listed
        for dev in overview["devices"]:
            self.assertNotIn(dev["os"].lower(), {"ios", "android"})
        # Ensure APFS disk3 appears at most once
        local = next(d for d in overview["devices"] if d["is_self"])
        disk3_entries = [dk for dk in local["disks"] if dk.get("pool_id") == "disk3"]
        self.assertLessEqual(len(disk3_entries), 1)

    def test_remote_agent_proxy_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as remote_dir, tempfile.TemporaryDirectory() as local_dir:
            agent_cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "root", "name": "远程服务器 /", "path": remote_dir}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            agent_httpd = create_server(agent_cfg)
            agent_port = agent_httpd.server_address[1]
            threading.Thread(target=agent_httpd.serve_forever, daemon=True).start()

            hub_cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "local", "name": "Local", "path": local_dir}],
                "auto_mount_volumes": False,
                "remote_devices": [
                    {
                        "tailscale_ip": "100.64.0.10",
                        "name": "远程开发服务器",
                        "agent_url": f"http://127.0.0.1:{agent_port}",
                        "roots": [
                            {
                                "id": "remote-shanghai-root",
                                "remote_root_id": "root",
                                "name": "远程服务器 /",
                                "path": "/",
                                "mount": "/",
                            }
                        ],
                    }
                ],
            }
            hub_httpd = create_server(hub_cfg)
            hub_port = hub_httpd.server_address[1]
            threading.Thread(target=hub_httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{hub_port}"
            try:
                # 1. mkdir on remote via hub
                req = Request(
                    f"{base}/api/mkdir",
                    data=json.dumps({"root": "remote-shanghai-root", "path": "", "name": "app"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertTrue((Path(remote_dir) / "app").is_dir())

                # 2. upload streaming to remote via hub
                payload = b"0123456789REMOTE_DATA"
                req = Request(
                    f"{base}/api/upload?root=remote-shanghai-root&path=app&name=hello.txt",
                    data=payload,
                    headers={"Content-Length": str(len(payload))},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertEqual((Path(remote_dir) / "app" / "hello.txt").read_bytes(), payload)

                # 3. list remote directory via hub
                with urlopen(f"{base}/api/files?root=remote-shanghai-root&path=app") as resp:
                    listing = json.loads(resp.read().decode())
                    self.assertEqual([i["name"] for i in listing["items"]], ["hello.txt"])

                # 4. Range download via /api/media/<remote_root>/...
                req = Request(
                    f"{base}/api/media/remote-shanghai-root/app/hello.txt",
                    headers={"Range": "bytes=10-15"},
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.read(), b"REMOTE")

                # 5. save text file on remote via hub
                req = Request(
                    f"{base}/api/save",
                    data=json.dumps({"root": "remote-shanghai-root", "path": "app/hello.txt", "content": "updated"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertEqual((Path(remote_dir) / "app" / "hello.txt").read_text(encoding="utf-8"), "updated")

                # 6. remote PTY terminal start -> input -> poll -> close
                req = Request(
                    f"{base}/api/term/start",
                    data=json.dumps({"root": "remote-shanghai-root", "project": "app"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                    sid = json.loads(resp.read().decode())["session_id"]
                eol = "\r\n" if os.name == "nt" else "\n"
                req = Request(
                    f"{base}/api/term/input",
                    data=json.dumps({"session_id": sid, "data": f"echo REMOTE_TERM_OK{eol}"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                collected = ""
                for _ in range(15):
                    with urlopen(f"{base}/api/term/poll?session_id={sid}") as resp:
                        collected += json.loads(resp.read().decode()).get("output", "")
                    if "REMOTE_TERM_OK" in collected:
                        break
                    time.sleep(0.1)
                self.assertIn("REMOTE_TERM_OK", collected)
                req = Request(
                    f"{base}/api/term/close",
                    data=json.dumps({"session_id": sid}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                # 7. delete remote file via hub
                req = Request(
                    f"{base}/api/delete",
                    data=json.dumps({"root": "remote-shanghai-root", "path": "app/hello.txt"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertFalse((Path(remote_dir) / "app" / "hello.txt").exists())
            finally:
                hub_httpd.shutdown()
                hub_httpd.server_close()
                agent_httpd.shutdown()
                agent_httpd.server_close()

    def test_parse_tailscale_topology_includes_mobile_and_roles(self) -> None:
        raw = {
            "Self": {
                "HostName": "macbook-pro",
                "OS": "macOS",
                "TailscaleIPs": ["100.64.0.1"],
                "DNSName": "macbook-pro.example.ts.net.",
                "Relay": "hkg",
            },
            "Peer": {
                "p1": {
                    "HostName": "localhost",
                    "OS": "iOS",
                    "Online": True,
                    "Relay": "hkg",
                    "TailscaleIPs": ["100.64.0.2"],
                    "DNSName": "iphone.example.ts.net.",
                },
                "p2": {
                    "HostName": "ubuntu-dev",
                    "OS": "linux",
                    "Online": True,
                    "CurAddr": "203.0.113.10:41641",
                    "Relay": "hkg",
                    "TailscaleIPs": ["100.64.0.10"],
                    "DNSName": "ubuntu-dev.example.ts.net.",
                },
            },
        }
        devices = [
            {"id": "local", "is_self": True, "tailscale_ip": "100.64.0.1", "disks": []},
            {"id": "peer-100.64.0.10", "is_self": False, "tailscale_ip": "100.64.0.10", "disks": []},
        ]
        remote_map = {
            "100.64.0.10": {"name": "远程开发服务器", "agent_url": "http://100.64.0.10:8765"},
        }
        topo = parse_tailscale_topology(raw, devices, remote_map)
        self.assertEqual(len(topo["nodes"]), 3)
        self.assertEqual(len(topo["edges"]), 2)
        self.assertEqual(topo["derp_regions"], ["hkg"])
        by_ip = {n["tailscale_ip"]: n for n in topo["nodes"]}
        self.assertEqual(by_ip["100.64.0.1"]["role"], "hub")
        self.assertEqual(by_ip["100.64.0.10"]["name"], "远程开发服务器")
        self.assertEqual(by_ip["100.64.0.10"]["role"], "storage")
        self.assertEqual(by_ip["100.64.0.2"]["name"], "iphone")
        self.assertEqual(by_ip["100.64.0.2"]["role"], "client")

    def test_builtin_git_workflow_via_http(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "repo", "name": "Repo", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = create_server(cfg)
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                def get_json(path: str) -> dict:
                    with urlopen(f"{base}{path}") as r:
                        return json.loads(r.read().decode())

                def post_json(path: str, payload: dict) -> dict:
                    req = Request(
                        f"{base}{path}",
                        data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req) as r:
                        return json.loads(r.read().decode())

                # 1. Not a repo yet
                st0 = get_json("/api/git/status?root=repo&project=")
                self.assertFalse(st0["is_repo"])

                # 2. git init + set local user identity for commit
                post_json("/api/git/action", {"root": "repo", "project": "", "action": "init"})
                subprocess.run(["git", "-C", tmp, "config", "user.email", "test@example.com"], check=True)
                subprocess.run(["git", "-C", tmp, "config", "user.name", "Test"], check=True)

                # 3. Create untracked file -> status & diff
                (Path(tmp) / "hello.py").write_text("print('v1')\n", encoding="utf-8")
                st1 = get_json("/api/git/status?root=repo&project=")
                self.assertTrue(st1["is_repo"])
                self.assertEqual([i["path"] for i in st1["unstaged"]], ["hello.py"])
                d1 = get_json("/api/git/diff?root=repo&project=&path=hello.py&staged=0")
                self.assertIn("+print('v1')", d1["diff"])

                # 4. Stage -> commit -> log & commit diff
                post_json("/api/git/action", {"root": "repo", "project": "", "action": "stage", "path": "hello.py"})
                st2 = get_json("/api/git/status?root=repo&project=")
                self.assertEqual([i["path"] for i in st2["staged"]], ["hello.py"])
                post_json("/api/git/action", {"root": "repo", "project": "", "action": "commit", "message": "init hello"})
                st3 = get_json("/api/git/status?root=repo&project=")
                self.assertEqual(len(st3["commits"]), 1)
                self.assertEqual(st3["commits"][0]["subject"], "init hello")
                chash = st3["commits"][0]["hash"]
                dc = get_json(f"/api/git/diff?root=repo&project=&commit={chash}")
                self.assertIn("print('v1')", dc["diff"])

                # 5. Modify -> discard restores original
                (Path(tmp) / "hello.py").write_text("print('dirty')\n", encoding="utf-8")
                post_json("/api/git/action", {"root": "repo", "project": "", "action": "discard", "path": "hello.py"})
                self.assertEqual((Path(tmp) / "hello.py").read_text(encoding="utf-8"), "print('v1')\n")

                # 6. Create & switch branch
                post_json("/api/git/action", {"root": "repo", "project": "", "action": "checkout", "branch": "feat-git", "create": True})
                st4 = get_json("/api/git/status?root=repo&project=")
                self.assertEqual(st4["branch"], "feat-git")
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_onboarding_add_remove_and_agent_file_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "home", "name": "Home", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = create_server(cfg)
            httpd.app_config_path = cfg_path  # type: ignore[attr-defined]
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Add device persists to config.json and hot-reloads app_config
                req = Request(
                    f"{base}/api/onboarding/add-device",
                    data=json.dumps({"tailscale_ip": "100.64.0.22", "name": "HomeLab"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as r:
                    self.assertEqual(r.status, 200)
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(len(saved["remote_devices"]), 1)
                self.assertEqual(saved["remote_devices"][0]["tailscale_ip"], "100.64.0.22")

                # 2. install.sh & install.ps1 render cleanly & agent-file blocks non-allowlisted files
                with urlopen(f"{base}/api/onboarding/install.sh") as r:
                    script = r.read().decode()
                    self.assertIn("tailscale ip -4", script)
                    self.assertIn("tailscale-disk-agent.service", script)
                with urlopen(f"{base}/api/onboarding/install.ps1") as r:
                    ps_script = r.read().decode()
                    self.assertIn("Invoke-WebRequest", ps_script)
                    self.assertIn("tailscale.exe", ps_script)
                with urlopen(f"{base}/api/onboarding/agent-file/server.py") as r:
                    self.assertEqual(r.status, 200)
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/api/onboarding/agent-file/config.json")
                self.assertEqual(ctx.exception.code, 403)

                # 2b. Adding a Windows peer auto-maps C:\ -> drive-c
                req_win = Request(
                    f"{base}/api/onboarding/add-device",
                    data=json.dumps({"tailscale_ip": "100.64.0.33", "name": "WinPC", "os": "windows"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_win) as r:
                    win_res = json.loads(r.read().decode())
                    self.assertEqual(win_res["device"]["roots"][0]["remote_root_id"], "drive-c")
                    self.assertEqual(win_res["device"]["roots"][0]["mount"], "C:\\")

                # 3. Remove device updates config.json
                req = Request(
                    f"{base}/api/onboarding/remove-device",
                    data=json.dumps({"tailscale_ip": "100.64.0.22"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as r:
                    self.assertEqual(r.status, 200)
                saved2 = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual([d["tailscale_ip"] for d in saved2["remote_devices"]], ["100.64.0.33"])
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_multi_tailnet_profile_parsing_and_device_isolation(self) -> None:
        from onboarding import get_active_remote_devices, parse_tailscale_profiles

        sample = (
            "ID    Tailnet                Account\n"
            "a1b2  personal@example.com   personal@example.com*\n"
            "c3d4  work-org.github        alice@work.com\n"
        )
        profiles = parse_tailscale_profiles(sample)
        self.assertEqual(len(profiles), 2)
        self.assertTrue(profiles[0]["active"])
        self.assertEqual(profiles[0]["account"], "personal@example.com")
        self.assertFalse(profiles[1]["active"])
        self.assertEqual(profiles[1]["tailnet"], "work-org.github")

        cfg = {
            "remote_devices": [{"tailscale_ip": "100.64.0.10"}],
            "tailnet_devices": {
                "personal@example.com": [{"tailscale_ip": "100.64.0.10"}],
                "work-org.github": [{"tailscale_ip": "100.64.0.99"}],
            },
        }
        self.assertEqual([d["tailscale_ip"] for d in get_active_remote_devices(cfg, "personal@example.com")], ["100.64.0.10"])
        self.assertEqual([d["tailscale_ip"] for d in get_active_remote_devices(cfg, "work-org.github")], ["100.64.0.99"])

    def test_multihub_node_info_hub_installer_and_sync_peers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "home", "name": "Home", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = create_server(cfg)
            httpd.app_config_path = cfg_path  # type: ignore[attr-defined]
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urlopen(f"{base}/api/node/info") as r:
                    info = json.loads(r.read().decode())
                    self.assertTrue(info["has_web"])

                with urlopen(f"{base}/api/onboarding/install.sh?mode=hub") as r:
                    sh = r.read().decode()
                    self.assertIn("agent-file/web/$wf", sh)
                    self.assertIn("tailscale serve --bg", sh)

                with urlopen(f"{base}/api/onboarding/install.ps1?mode=hub") as r:
                    ps = r.read().decode()
                    self.assertIn("agent-file/web/$wf", ps)
                    self.assertIn("serve --bg", ps)

                with urlopen(f"{base}/api/onboarding/agent-file/web/index.html") as r:
                    self.assertEqual(r.status, 200)

                req = Request(
                    f"{base}/api/onboarding/sync-peers",
                    data=json.dumps(
                        {
                            "tailnet": "test-net",
                            "devices": [{"tailscale_ip": "100.64.0.55", "name": "PeerNode", "agent_url": "http://100.64.0.55:8765"}],
                        }
                    ).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as r:
                    res = json.loads(r.read().decode())
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["total"], 1)
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["tailnet_devices"]["test-net"][0]["tailscale_ip"], "100.64.0.55")
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_self_update_manifest_security_and_incremental_pull(self) -> None:
        from urllib.error import HTTPError

        with tempfile.TemporaryDirectory() as src_tmp, tempfile.TemporaryDirectory() as dst_tmp:
            src_dir = Path(src_tmp)
            dst_dir = Path(dst_tmp)
            (src_dir / "web").mkdir()
            (src_dir / "server.py").write_text("VERSION = 2\n", encoding="utf-8")
            (src_dir / "onboarding.py").write_text("FLAG = True\n", encoding="utf-8")
            (src_dir / "web" / "app.js").write_text("console.log('v2');\n", encoding="utf-8")
            (src_dir / "config.json").write_text('{"secret": "never-expose"}', encoding="utf-8")

            (dst_dir / "server.py").write_text("VERSION = 1\n", encoding="utf-8")

            base_cfg = {"host": "127.0.0.1", "port": 0, "local_roots": [], "auto_mount_volumes": False, "remote_devices": []}
            src_srv = create_server(dict(base_cfg))
            src_srv.app_base_dir = src_dir  # type: ignore[attr-defined]
            dst_srv = create_server(dict(base_cfg))
            dst_srv.app_base_dir = dst_dir  # type: ignore[attr-defined]
            src_base = f"http://127.0.0.1:{src_srv.server_address[1]}"
            dst_base = f"http://127.0.0.1:{dst_srv.server_address[1]}"
            threading.Thread(target=src_srv.serve_forever, daemon=True).start()
            threading.Thread(target=dst_srv.serve_forever, daemon=True).start()
            try:
                # 1. Manifest only exposes whitelisted files, never config.json
                with urlopen(f"{src_base}/api/onboarding/update-manifest") as r:
                    manifest = json.loads(r.read().decode())
                    paths = {f["path"] for f in manifest["files"]}
                    self.assertEqual(paths, {"server.py", "onboarding.py", "web/app.js"})
                    self.assertNotIn("config.json", paths)

                # 2. Direct download of non-whitelisted config.json is forbidden
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{src_base}/api/onboarding/agent-file/config.json")
                self.assertEqual(ctx.exception.code, 403)

                # 3. Untrusted external source_url is rejected with 400
                bad_req = Request(
                    f"{dst_base}/api/node/self-update",
                    data=json.dumps({"source_url": "https://evil.example.com", "restart": False}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(bad_req)
                self.assertEqual(ctx.exception.code, 400)

                # 4. Valid pull updates all 3 files atomically
                ok_req = Request(
                    f"{dst_base}/api/node/self-update",
                    data=json.dumps({"source_url": src_base, "include_web": True, "restart": False}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(ok_req) as r:
                    res = json.loads(r.read().decode())
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["updated_count"], 3)
                    self.assertFalse(res["restarting"])
                self.assertEqual((dst_dir / "server.py").read_text(encoding="utf-8"), "VERSION = 2\n")
                self.assertEqual((dst_dir / "web" / "app.js").read_text(encoding="utf-8"), "console.log('v2');\n")

                # 5. Second pull skips all unchanged files via SHA-256
                with urlopen(ok_req) as r:
                    res2 = json.loads(r.read().decode())
                    self.assertTrue(res2["ok"])
                    self.assertEqual(res2["updated_count"], 0)
                    self.assertEqual(res2["skipped_count"], 3)
            finally:
                src_srv.shutdown()
                src_srv.server_close()
                dst_srv.shutdown()
                dst_srv.server_close()

    def test_self_update_rejects_broken_python_syntax(self) -> None:
        from urllib.error import HTTPError

        with tempfile.TemporaryDirectory() as src_tmp, tempfile.TemporaryDirectory() as dst_tmp:
            src_dir = Path(src_tmp)
            dst_dir = Path(dst_tmp)
            (src_dir / "server.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            (dst_dir / "server.py").write_text("HEALTHY = True\n", encoding="utf-8")

            base_cfg = {"host": "127.0.0.1", "port": 0, "local_roots": [], "auto_mount_volumes": False, "remote_devices": []}
            src_srv = create_server(dict(base_cfg))
            src_srv.app_base_dir = src_dir  # type: ignore[attr-defined]
            dst_srv = create_server(dict(base_cfg))
            dst_srv.app_base_dir = dst_dir  # type: ignore[attr-defined]
            src_base = f"http://127.0.0.1:{src_srv.server_address[1]}"
            dst_base = f"http://127.0.0.1:{dst_srv.server_address[1]}"
            threading.Thread(target=src_srv.serve_forever, daemon=True).start()
            threading.Thread(target=dst_srv.serve_forever, daemon=True).start()
            try:
                req = Request(
                    f"{dst_base}/api/node/self-update",
                    data=json.dumps({"source_url": src_base, "include_web": False, "restart": False}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req)
                self.assertEqual(ctx.exception.code, 500)
                # Original healthy file remains completely untouched
                self.assertEqual((dst_dir / "server.py").read_text(encoding="utf-8"), "HEALTHY = True\n")
            finally:
                src_srv.shutdown()
                src_srv.server_close()
                dst_srv.shutdown()
                dst_srv.server_close()

    def test_github_auto_update_check_config_and_apply(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.error import HTTPError
        from onboarding import check_github_update

        mock_files = {
            "VERSION": b"1.2.0\n",
            "server.py": b"SERVER_VER = '1.2.0'\n",
            "storage.py": b"STORAGE_VER = '1.2.0'\n",
            "onboarding.py": b"ONBOARD_VER = '1.2.0'\n",
            "web/index.html": b"<html>v1.2.0</html>\n",
            "web/app.js": b"window.VER = '1.2.0';\n",
        }

        class MockGitHubHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/repos/demo/tsdisk/releases/latest":
                    body = json.dumps({
                        "tag_name": "v1.2.0",
                        "body": "Release 1.2.0 notes",
                        "html_url": "https://github.com/demo/tsdisk/releases/tag/v1.2.0",
                        "assets": [
                            {"name": "TailscaleDisk-Windows-x64.exe", "browser_download_url": "https://github.com/demo/tsdisk/releases/download/v1.2.0/TailscaleDisk-Windows-x64.exe"},
                            {"name": "TailscaleDisk-macOS-arm64.zip", "browser_download_url": "https://github.com/demo/tsdisk/releases/download/v1.2.0/TailscaleDisk-macOS-arm64.zip"},
                            {"name": "TailscaleDisk-Linux-x64.tar.gz", "browser_download_url": "https://github.com/demo/tsdisk/releases/download/v1.2.0/TailscaleDisk-Linux-x64.tar.gz"},
                        ],
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                prefix = "/demo/tsdisk/v1.2.0/"
                if self.path.startswith(prefix):
                    rel = self.path.removeprefix(prefix)
                    if rel in mock_files:
                        body = mock_files[rel]
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                self.send_response(404)
                self.end_headers()

        gh_srv = HTTPServer(("127.0.0.1", 0), MockGitHubHandler)
        gh_base = f"http://127.0.0.1:{gh_srv.server_address[1]}"
        threading.Thread(target=gh_srv.serve_forever, daemon=True).start()

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "web").mkdir()
            (app_dir / "VERSION").write_text("1.0.0\n", encoding="utf-8")
            (app_dir / "server.py").write_text("SERVER_VER = '1.0.0'\n", encoding="utf-8")
            cfg_path = app_dir / "config.json"
            cfg = {"host": "127.0.0.1", "port": 0, "local_roots": [], "auto_mount_volumes": False, "remote_devices": []}
            app_srv = create_server(cfg)
            app_srv.app_base_dir = app_dir  # type: ignore[attr-defined]
            app_srv.app_config_path = cfg_path  # type: ignore[attr-defined]
            app_base = f"http://127.0.0.1:{app_srv.server_address[1]}"
            threading.Thread(target=app_srv.serve_forever, daemon=True).start()
            try:
                # 1. Invalid repo format rejected with 400
                bad_cfg_req = Request(
                    f"{app_base}/api/update/config",
                    data=json.dumps({"github_repo": "not a repo"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(bad_cfg_req)
                self.assertEqual(ctx.exception.code, 400)

                # 2. Save valid repo config
                good_cfg_req = Request(
                    f"{app_base}/api/update/config",
                    data=json.dumps({"github_repo": "https://github.com/demo/tsdisk.git", "sync_peers_after_update": True}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(good_cfg_req) as r:
                    res = json.loads(r.read().decode())
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["auto_update"]["github_repo"], "demo/tsdisk")

                # 3. Check update detects v1.2.0 > 1.0.0 and matches current platform asset
                chk = check_github_update(app_dir, cfg, force=True, api_base_url=gh_base, raw_base_url=gh_base)
                self.assertTrue(chk["has_update"])
                self.assertEqual(chk["latest_version"], "1.2.0")
                self.assertEqual(chk["latest_ref"], "v1.2.0")
                self.assertIn("releases/download/v1.2.0/TailscaleDisk-", chk["download_url"])

                # 3b. Frozen desktop app mode returns installer download_url without mutating files
                frozen_req = Request(
                    f"{app_base}/api/update/apply",
                    data=json.dumps({
                        "api_base_url": gh_base,
                        "raw_base_url": gh_base,
                        "force_frozen": True,
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(frozen_req) as r:
                    fres = json.loads(r.read().decode())
                    self.assertTrue(fres["ok"])
                    self.assertEqual(fres["update_mode"], "installer")
                    self.assertFalse(fres["restarting"])
                    self.assertIn("releases/download/v1.2.0/TailscaleDisk-", fres["download_url"])
                self.assertEqual((app_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.0.0")

                # 4. Apply update from mock GitHub atomically
                apply_req = Request(
                    f"{app_base}/api/update/apply",
                    data=json.dumps({
                        "api_base_url": gh_base,
                        "raw_base_url": gh_base,
                        "sync_peers": False,
                        "restart": False,
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(apply_req) as r:
                    applied = json.loads(r.read().decode())
                    self.assertTrue(applied["ok"])
                    self.assertEqual(applied["version"], "1.2.0")
                    self.assertEqual(applied["updated_count"], 6)
                self.assertEqual((app_dir / "VERSION").read_text(encoding="utf-8").strip(), "1.2.0")
                self.assertEqual((app_dir / "web" / "app.js").read_text(encoding="utf-8"), "window.VER = '1.2.0';\n")

                # 5. Re-checking after update reports up-to-date
                chk2 = check_github_update(app_dir, cfg, force=True, api_base_url=gh_base, raw_base_url=gh_base)
                self.assertFalse(chk2["has_update"])
                self.assertEqual(chk2["current_version"], "1.2.0")
            finally:
                app_srv.shutdown()
                app_srv.server_close()
                gh_srv.shutdown()
                gh_srv.server_close()

    def test_lru_cache_eviction_stats_and_clear_api(self) -> None:
        import server as srv_mod

        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "videos"
            tdir = Path(tmp) / "thumbs"
            ddir = Path(tmp) / "docs"
            vdir.mkdir()
            tdir.mkdir()
            ddir.mkdir()

            old_vid = vdir / "old.mp4"
            mid_dir = vdir / "hls_aaaaaaaaaaaaaaaaaaaaaaaa"
            mid_dir.mkdir()
            mid_seg = mid_dir / "seg_00000.ts"
            new_thumb = tdir / "fresh.jpg"
            old_vid.write_bytes(b"a" * 600)
            mid_seg.write_bytes(b"b" * 600)
            new_thumb.write_bytes(b"c" * 400)

            now = time.time()
            os.utime(old_vid, (now - 300, now - 300))
            os.utime(mid_seg, (now - 100, now - 100))
            os.utime(mid_dir, (now - 100, now - 100))
            os.utime(new_thumb, (now, now))

            orig_dirs = (srv_mod.VIDEO_CACHE_DIR, srv_mod.THUMB_CACHE_DIR, srv_mod.DOC_CACHE_DIR)
            srv_mod.VIDEO_CACHE_DIR, srv_mod.THUMB_CACHE_DIR, srv_mod.DOC_CACHE_DIR = vdir, tdir, ddir
            cfg = {"host": "127.0.0.1", "port": 0, "local_roots": [], "auto_mount_volumes": False, "remote_devices": [], "cache_max_mb": 128}
            httpd = create_server(cfg)
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                # 1. Evict oldest when total (1600B) > max_bytes (1100B), protecting newest
                res = srv_mod.enforce_cache_lru(1100, protect_names={"fresh.jpg"})
                self.assertGreaterEqual(res["evicted_count"], 1)
                self.assertFalse(old_vid.exists())
                self.assertTrue(new_thumb.exists())

                # 2. GET /api/cache/stats reflects current usage
                with urlopen(f"{base}/api/cache/stats") as r:
                    st = json.loads(r.read().decode())
                    self.assertEqual(st["thumb_bytes"], 400)
                    self.assertEqual(st["max_bytes"], 128 * 1024 * 1024)

                # 3. POST /api/cache/clear purges everything cleanly
                req = Request(f"{base}/api/cache/clear", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(req) as r:
                    cl = json.loads(r.read().decode())
                    self.assertTrue(cl["ok"])
                    self.assertGreaterEqual(cl["freed_bytes"], 400)
                with urlopen(f"{base}/api/cache/stats") as r:
                    st2 = json.loads(r.read().decode())
                    self.assertEqual(st2["total_bytes"], 0)
            finally:
                httpd.shutdown()
                httpd.server_close()
                srv_mod.VIDEO_CACHE_DIR, srv_mod.THUMB_CACHE_DIR, srv_mod.DOC_CACHE_DIR = orig_dirs

    def test_hls_live_transcoding_and_segment_security(self) -> None:
        import subprocess
        import server as srv_mod

        with tempfile.TemporaryDirectory() as tmp:
            vcache = Path(tmp) / "vcache"
            orig_vcache = srv_mod.VIDEO_CACHE_DIR
            srv_mod.VIDEO_CACHE_DIR = vcache
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "vid", "name": "Vid", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = create_server(cfg)
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                # 1. Invalid key / path traversal rejected with 400
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/api/video/hls/seg?root=vid&key=../../etc&seg=seg_00000.ts")
                self.assertEqual(ctx.exception.code, 400)

                ffmpeg_bin = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
                if Path(ffmpeg_bin).exists():
                    clip = Path(tmp) / "clip.mp4"
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2",
                            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip),
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=True,
                        timeout=20,
                    )
                    with urlopen(f"{base}/api/video/hls/index.m3u8?root=vid&path=clip.mp4&q=720p", timeout=20) as r:
                        self.assertEqual(r.status, 200)
                        self.assertIn("mpegurl", (r.headers.get("Content-Type") or "").lower())
                        m3u8 = r.read().decode("utf-8")
                    seg_urls = [ln.strip() for ln in m3u8.splitlines() if ln.strip().startswith("/api/video/hls/seg?")]
                    self.assertGreaterEqual(len(seg_urls), 1)
                    self.assertIn("root=vid", seg_urls[0])
                    with urlopen(f"{base}{seg_urls[0]}", timeout=10) as sr:
                        self.assertEqual(sr.status, 200)
                        self.assertEqual(sr.headers.get("Content-Type"), "video/mp2t")
                        self.assertGreater(len(sr.read()), 1000)
            finally:
                srv_mod.clear_all_caches()
                httpd.shutdown()
                httpd.server_close()
                srv_mod.VIDEO_CACHE_DIR = orig_vcache

    def test_download_dir_config_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            custom_dl = Path(tmp) / "my_downloads"
            cfg = {"host": "127.0.0.1", "port": 0, "local_roots": [], "auto_mount_volumes": False, "remote_devices": []}
            httpd = create_server(cfg)
            httpd.app_config_path = cfg_path  # type: ignore[attr-defined]
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with urlopen(f"{base}/api/download/config") as r:
                    info = json.loads(r.read().decode())
                    self.assertTrue(info["ok"])
                    self.assertTrue(info["is_default"])

                req = Request(
                    f"{base}/api/download/config",
                    data=json.dumps({"download_dir": str(custom_dl)}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as r:
                    saved = json.loads(r.read().decode())
                    self.assertTrue(saved["ok"])
                    self.assertFalse(saved["is_default"])
                    self.assertTrue(custom_dl.is_dir())

                # Reset to default
                req2 = Request(
                    f"{base}/api/download/config",
                    data=json.dumps({"download_dir": ""}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req2) as r:
                    reset = json.loads(r.read().decode())
                    self.assertTrue(reset["is_default"])
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
