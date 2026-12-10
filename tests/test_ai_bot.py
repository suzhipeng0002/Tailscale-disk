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

    def test_zero_config_local_mode_works_without_api_key(self):
        cfg = {}  # No API key configured
        with patch.object(
            ai_bot,
            "_execute_read_tool",
            return_value={
                "devices": [
                    {
                        "name": "MacBook Pro",
                        "online": True,
                        "tailscale_ip": "100.112.233.111",
                        "disks": [{"name": "Macintosh HD", "status": "ok", "root_id": "mac_hd", "free_bytes": 100 * 1024**3, "total_bytes": 500 * 1024**3}],
                    }
                ]
            },
        ):
            out = ai_bot.run_ai_chat(cfg, [{"role": "user", "content": "查看设备状态"}], None, port=8765)
        self.assertTrue(out.get("local_mode"))
        self.assertEqual(out.get("model"), "内置快捷模式")
        self.assertIn("MacBook Pro", out.get("reply", ""))

        # Create folder in local mode should propose a pending confirmation action
        out_mkdir = ai_bot.run_ai_chat(
            cfg,
            [{"role": "user", "content": "新建文件夹 demo"}],
            {"root_id": "mac_hd", "current_path": "docs"},
            port=8765,
        )
        self.assertEqual(len(out_mkdir.get("pending_actions") or []), 1)
        self.assertEqual(out_mkdir["pending_actions"][0]["name"], "create_folder")


if __name__ == "__main__":
    unittest.main()
