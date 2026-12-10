import unittest
from unittest.mock import patch

import ai_bot


class TestAiBot(unittest.TestCase):
    def test_config_update_and_key_masking(self):
        cfg = {}
        pub = ai_bot.update_ai_config(
            cfg,
            {
                "provider": "openai",
                "base_url": "https://api.deepseek.com/v1/",
                "model": "deepseek-chat",
                "api_key": "sk-1234567890abcdef",
                "allow_write_actions": True,
            },
        )
        self.assertTrue(pub["configured"])
        self.assertTrue(pub["has_api_key"])
        self.assertEqual(pub["base_url"], "https://api.deepseek.com/v1")
        self.assertNotIn("1234567890", pub["api_key_masked"])

        # Updating without api_key preserves existing key
        pub2 = ai_bot.update_ai_config(
            cfg,
            {
                "provider": "openai",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-reasoner",
                "api_key": "",
            },
        )
        self.assertTrue(pub2["has_api_key"])
        self.assertEqual(cfg["ai_bot"]["api_key"], "sk-1234567890abcdef")

        # Local Ollama does not require API key
        cfg_local = {}
        pub_local = ai_bot.update_ai_config(
            cfg_local,
            {
                "provider": "openai",
                "base_url": "http://127.0.0.1:11434/v1",
                "model": "qwen2.5:7b",
                "api_key": "",
            },
        )
        self.assertTrue(pub_local["configured"])

    def test_read_tool_loop_and_pending_write_confirmation(self):
        cfg = {
            "ai_bot": {
                "provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "api_key": "sk-test-key",
                "model": "gpt-4o-mini",
                "allow_write_actions": True,
            }
        }
        calls = [
            {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "list_devices", "arguments": {}}],
            },
            {
                "content": "我准备帮你在 mac_home 下新建目录「notes」，请确认。",
                "tool_calls": [
                    {
                        "id": "c2",
                        "name": "create_folder",
                        "arguments": {"root_id": "mac_home", "path": "", "name": "notes"},
                    }
                ],
            },
        ]

        with patch.object(ai_bot, "_call_openai_compat", side_effect=calls), patch.object(
            ai_bot, "_execute_read_tool", return_value={"devices": [{"name": "Mac"}]}
        ) as mock_read, patch.object(ai_bot, "_local_api_json") as mock_write_api:
            out = ai_bot.run_ai_chat(cfg, [{"role": "user", "content": "建个 notes 目录"}], None, port=8765)

        mock_read.assert_called_once()
        mock_write_api.assert_not_called()  # Write action must NOT auto-execute
        self.assertEqual(len(out["tool_trace"]), 1)
        self.assertEqual(out["tool_trace"][0]["name"], "list_devices")
        self.assertEqual(len(out["pending_actions"]), 1)
        self.assertEqual(out["pending_actions"][0]["name"], "create_folder")

    def test_execute_confirmed_action_rejects_unknown_tool(self):
        with self.assertRaises(ValueError):
            ai_bot.execute_confirmed_action("run_arbitrary_shell", {}, port=8765)

    def test_unconfigured_ai_chat_raises_clear_error(self):
        with self.assertRaises(ValueError):
            ai_bot.run_ai_chat({}, [{"role": "user", "content": "你好"}], None, port=8765)

    def test_describe_pending_actions_with_previews(self):
        edit_meta = ai_bot._describe_pending_action(
            "edit_file",
            {"root_id": "mac", "path": "app.py", "old_text": "x = 1\n", "new_text": "x = 2\n"},
        )
        self.assertIn("-x = 1", edit_meta["preview_diff"])
        self.assertIn("+x = 2", edit_meta["preview_diff"])

        shell_meta = ai_bot._describe_pending_action(
            "run_shell",
            {"root_id": "mac", "path": "", "command": "pytest -q"},
        )
        self.assertEqual(shell_meta["risk"], "danger")
        self.assertEqual(shell_meta["preview_cmd"], "pytest -q")

        batch_meta = ai_bot._describe_pending_action(
            "batch_organize",
            {
                "root_id": "mac",
                "ops": [
                    {"type": "mkdir", "path": "", "name": "images"},
                    {"type": "move", "path": "a.png", "target_dir": "images"},
                ],
            },
        )
        self.assertEqual(len(batch_meta["preview_list"]), 2)

        copy_meta = ai_bot._describe_pending_action(
            "copy_path",
            {"src_root_id": "mac_hd", "src_path": "a.txt", "dst_root_id": "sh_root", "dst_path": "docs/a.txt"},
        )
        self.assertIn("跨设备复制", copy_meta["title"])

    def test_server_coding_and_file_endpoints_end_to_end(self):
        import json
        import tempfile
        import threading
        from pathlib import Path
        from urllib.request import Request, urlopen

        import server

        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp)
            (root_dir / "hello.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
            (root_dir / "note.txt").write_text("alpha\nbeta\n", encoding="utf-8")

            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "local_device_name": "TestMac",
                "local_roots": [{"id": "test_root", "name": "Test", "path": str(root_dir)}],
                "auto_mount_volumes": False,
                "remote_devices": [],
            }
            httpd = server.create_server(cfg)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                # 1. grep_code
                with urlopen(f"http://127.0.0.1:{port}/api/grep?root=test_root&q=greet", timeout=5) as r:
                    grep_res = json.loads(r.read().decode("utf-8"))
                self.assertEqual(len(grep_res["matches"]), 1)
                self.assertEqual(grep_res["matches"][0]["path"], "hello.py")
                self.assertEqual(grep_res["matches"][0]["line"], 1)

                # 2. edit_file
                req = Request(
                    f"http://127.0.0.1:{port}/api/edit",
                    data=json.dumps(
                        {"root": "test_root", "path": "hello.py", "old_text": "'hello'", "new_text": "'world'"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=5) as r:
                    edit_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(edit_res["ok"])
                self.assertIn("'world'", (root_dir / "hello.py").read_text(encoding="utf-8"))

                # 3. analyze_storage
                with urlopen(f"http://127.0.0.1:{port}/api/analyze?root=test_root&min_mb=0", timeout=5) as r:
                    ana_res = json.loads(r.read().decode("utf-8"))
                self.assertGreaterEqual(ana_res["total_files"], 2)

                # 4. batch_organize + copy + zip compress/extract
                req_batch = Request(
                    f"http://127.0.0.1:{port}/api/batch",
                    data=json.dumps(
                        {
                            "root": "test_root",
                            "ops": [
                                {"type": "mkdir", "path": "", "name": "docs"},
                                {"type": "move", "path": "note.txt", "target_dir": "docs"},
                            ],
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_batch, timeout=5) as r:
                    batch_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(batch_res["ok"])
                self.assertTrue((root_dir / "docs" / "note.txt").exists())

                req_zip = Request(
                    f"http://127.0.0.1:{port}/api/zip",
                    data=json.dumps(
                        {"root": "test_root", "action": "compress", "paths": ["docs", "hello.py"], "dest_zip": "pack.zip"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_zip, timeout=5) as r:
                    zip_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(zip_res["ok"])
                self.assertTrue((root_dir / "pack.zip").exists())

                req_unzip = Request(
                    f"http://127.0.0.1:{port}/api/zip",
                    data=json.dumps(
                        {"root": "test_root", "action": "extract", "zip_path": "pack.zip", "dest_dir": "unpacked"}
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_unzip, timeout=5) as r:
                    unzip_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(unzip_res["ok"])
                self.assertTrue((root_dir / "unpacked" / "hello.py").exists())

                # 5. shell command
                req_sh = Request(
                    f"http://127.0.0.1:{port}/api/shell",
                    data=json.dumps({"root": "test_root", "path": "", "command": "echo ok-shell"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_sh, timeout=5) as r:
                    sh_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(sh_res["ok"])
                self.assertIn("ok-shell", sh_res["stdout"])
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
