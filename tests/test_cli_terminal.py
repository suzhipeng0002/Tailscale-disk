import json
import tempfile
import threading
import time
import unittest
from urllib.request import Request, urlopen

import server


class TestCliTerminal(unittest.TestCase):
    def test_detect_cli_tools_shape(self):
        res = server.detect_cli_tools()
        self.assertIn("antigravity", res)
        self.assertIn("codex", res)
        for key in ("antigravity", "codex"):
            self.assertIn("installed", res[key])
            self.assertIn("command", res[key])
            self.assertIn("install_hint", res[key])

    def test_cli_detect_and_run_shell_task_via_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_roots": [{"id": "cliroot", "name": "CliRoot", "path": tmp}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = server.create_server(cfg)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/cli/detect?root=cliroot", timeout=5) as r:
                    det = json.loads(r.read().decode("utf-8"))
                self.assertIn("antigravity", det)
                self.assertIn("codex", det)

                req = Request(
                    f"http://127.0.0.1:{port}/api/cli/run",
                    data=json.dumps(
                        {"root": "cliroot", "project": "", "cli": "shell", "task": "echo cli-task-ok"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=5) as r:
                    run_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(run_res["ok"])
                sid = run_res["session_id"]

                collected = ""
                for _ in range(15):
                    with urlopen(f"http://127.0.0.1:{port}/api/term/poll?session_id={sid}", timeout=5) as r:
                        poll = json.loads(r.read().decode("utf-8"))
                    collected += poll.get("output") or ""
                    if "cli-task-ok" in collected or not poll.get("alive"):
                        break
                    time.sleep(0.15)
                self.assertIn("cli-task-ok", collected)
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
