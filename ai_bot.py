"""Built-in AI Assistant engine for Tailscale Disk (zero external dependencies).

Supports:
- OpenAI-compatible APIs (OpenAI, DeepSeek, OpenRouter, SiliconFlow, Ollama, LM Studio, etc.)
- Native Google Gemini REST API
- Automatic read-only tool calling across local and remote Tailscale nodes
- Safe human-in-the-loop confirmation for write / destructive / node-control actions
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

PROVIDER_PRESETS: list[dict[str, str]] = [
    {
        "id": "openai",
        "label": "OpenAI",
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    {
        "id": "gemini",
        "label": "Google Gemini",
        "provider": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-2.5-flash",
    },
    {
        "id": "ollama",
        "label": "本地 Ollama",
        "provider": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
    },
    {
        "id": "custom",
        "label": "自定义 OpenAI 兼容",
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
]

READ_TOOL_NAMES = frozenset(
    {
        "list_devices",
        "list_directory",
        "search_files",
        "read_file_content",
        "get_cache_stats",
    }
)

WRITE_TOOL_NAMES = frozenset(
    {
        "create_folder",
        "write_text_file",
        "rename_or_move",
        "delete_path",
        "clear_cache",
        "control_node_service",
    }
)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_devices",
        "description": "获取当前 Tailscale 局域网中所有存储设备、在线状态、磁盘容量及可用 root_id 列表。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "list_directory",
        "description": "列出指定磁盘 root_id 下某个相对目录的文件和文件夹（支持本机和远程节点）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id，可先通过 list_devices 获取"},
                "path": {"type": "string", "description": "相对目录路径，根目录为空字符串"},
                "show_hidden": {"type": "boolean", "description": "是否包含隐藏文件，默认 false"},
            },
            "required": ["root_id"],
        },
    },
    {
        "name": "search_files",
        "description": "在指定磁盘 root_id 中按关键词搜索文件或目录名称。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "query": {"type": "string", "description": "搜索关键词"},
            },
            "required": ["root_id", "query"],
        },
    },
    {
        "name": "read_file_content",
        "description": "读取指定磁盘 root_id 下某个文本/代码/日志/Markdown 文件的内容（自动限制长度）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "path": {"type": "string", "description": "文件相对路径"},
                "max_chars": {"type": "integer", "description": "最大读取字符数，默认 12000，上限 30000"},
            },
            "required": ["root_id", "path"],
        },
    },
    {
        "name": "get_cache_stats",
        "description": "查询本机视频转码、缩略图和文档预览缓存的当前占用与容量上限。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "create_folder",
        "description": "在指定磁盘目录下新建文件夹（敏感写操作，将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "path": {"type": "string", "description": "父目录相对路径，根目录为空字符串"},
                "name": {"type": "string", "description": "新建文件夹名称"},
            },
            "required": ["root_id", "name"],
        },
    },
    {
        "name": "write_text_file",
        "description": "在指定磁盘路径创建或覆盖写入文本/代码文件（敏感写操作，将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "path": {"type": "string", "description": "文件相对路径"},
                "content": {"type": "string", "description": "要写入的完整文本内容"},
            },
            "required": ["root_id", "path", "content"],
        },
    },
    {
        "name": "rename_or_move",
        "description": "重命名或移动指定磁盘下的文件/目录（敏感写操作，将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "path": {"type": "string", "description": "原文件/目录相对路径"},
                "new_name": {"type": "string", "description": "重命名后的新名称（仅重命名时填写）"},
                "target_dir": {"type": "string", "description": "移动目标目录相对路径（仅移动时填写）"},
            },
            "required": ["root_id", "path"],
        },
    },
    {
        "name": "delete_path",
        "description": "删除指定磁盘下的文件或目录（高危操作，将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string", "description": "磁盘 root_id"},
                "path": {"type": "string", "description": "要删除的相对路径"},
            },
            "required": ["root_id", "path"],
        },
    },
    {
        "name": "clear_cache",
        "description": "清空本机的视频转码与预览缓存（将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
    {
        "name": "control_node_service",
        "description": "启动或停止远程 Tailscale 节点的网盘后台服务（将向用户请求确认后执行）。",
        "parameters": {
            "type": "object",
            "properties": {
                "tailscale_ip": {"type": "string", "description": "目标节点的 Tailscale IP"},
                "action": {"type": "string", "enum": ["start", "stop"], "description": "start 启动或 stop 停止"},
                "name": {"type": "string", "description": "节点显示名称"},
                "ssh_user": {"type": "string", "description": "SSH 用户名，默认 root"},
            },
            "required": ["tailscale_ip", "action"],
        },
    },
]


def _mask_key(key: str) -> str:
    s = (key or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}…{s[-4:]}"


def get_ai_config(config: dict[str, Any]) -> dict[str, Any]:
    raw = config.get("ai_bot") if isinstance(config.get("ai_bot"), dict) else {}
    provider = str(raw.get("provider") or "openai").strip().lower()
    if provider not in ("openai", "gemini"):
        provider = "openai"
    default_url = (
        "https://generativelanguage.googleapis.com/v1beta"
        if provider == "gemini"
        else "https://api.openai.com/v1"
    )
    default_model = "gemini-2.5-flash" if provider == "gemini" else "gpt-4o-mini"
    return {
        "provider": provider,
        "base_url": str(raw.get("base_url") or default_url).strip().rstrip("/"),
        "api_key": str(raw.get("api_key") or "").strip(),
        "model": str(raw.get("model") or default_model).strip(),
        "allow_write_actions": bool(raw.get("allow_write_actions", True)),
        "system_prompt": str(raw.get("system_prompt") or "").strip(),
    }


def is_ai_configured(cfg: dict[str, Any]) -> bool:
    if not cfg.get("model") or not cfg.get("base_url"):
        return False
    base_url = cfg["base_url"].lower()
    is_local = any(h in base_url for h in ("127.0.0.1", "localhost", "::1", "100."))
    if is_local:
        return True
    return bool(cfg.get("api_key"))


def get_ai_public_config(config: dict[str, Any]) -> dict[str, Any]:
    cfg = get_ai_config(config)
    return {
        "provider": cfg["provider"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "has_api_key": bool(cfg["api_key"]),
        "api_key_masked": _mask_key(cfg["api_key"]),
        "allow_write_actions": cfg["allow_write_actions"],
        "system_prompt": cfg["system_prompt"],
        "configured": is_ai_configured(cfg),
        "presets": PROVIDER_PRESETS,
    }


def update_ai_config(config: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    cur = get_ai_config(config)
    provider = str(payload.get("provider") or cur["provider"]).strip().lower()
    if provider not in ("openai", "gemini"):
        raise ValueError("不支持的协议类型，仅支持 openai 或 gemini")
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("请填写 API Base URL")
    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ValueError("API Base URL 必须以 http:// 或 https:// 开头")
    model = str(payload.get("model") or "").strip()
    if not model:
        raise ValueError("请填写模型名称")

    if payload.get("clear_api_key"):
        api_key = ""
    elif "api_key" in payload and str(payload.get("api_key") or "").strip():
        api_key = str(payload.get("api_key")).strip()
    else:
        api_key = cur["api_key"]

    allow_write = (
        bool(payload["allow_write_actions"])
        if "allow_write_actions" in payload
        else cur["allow_write_actions"]
    )
    sys_prompt = (
        str(payload.get("system_prompt") or "").strip()[:2000]
        if "system_prompt" in payload
        else cur["system_prompt"]
    )

    config["ai_bot"] = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "allow_write_actions": allow_write,
        "system_prompt": sys_prompt,
    }
    return get_ai_public_config(config)


def _local_api_request(
    port: int,
    method: str,
    path: str,
    query: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[int, bytes, str]:
    url = f"http://127.0.0.1:{port}{path}"
    if query:
        encoded = urlencode({k: str(v) for k, v in query.items() if v is not None})
        if encoded:
            url = f"{url}?{encoded}"
    data = None
    headers = {"Accept": "application/json, text/plain, */*"}
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type") or ""
            return resp.status, resp.read(), ctype
    except HTTPError as exc:
        body = exc.read()
        return exc.code, body, exc.headers.get("Content-Type") or ""
    except URLError as exc:
        raise RuntimeError(f"本机网盘服务请求失败：{exc.reason}") from exc


def _local_api_json(
    port: int,
    method: str,
    path: str,
    query: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    status, raw, _ = _local_api_request(port, method, path, query=query, json_body=json_body, timeout=timeout)
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        parsed = {"raw": raw.decode("utf-8", errors="replace")[:500]}
    if status >= 400:
        err = parsed.get("error") if isinstance(parsed, dict) else str(parsed)
        raise RuntimeError(err or f"HTTP {status}")
    return parsed if isinstance(parsed, dict) else {"data": parsed}


def _execute_read_tool(name: str, args: dict[str, Any], port: int) -> dict[str, Any]:
    if name == "list_devices":
        data = _local_api_json(port, "GET", "/api/overview")
        devices = []
        for dev in data.get("devices") or []:
            disks = []
            for dk in dev.get("disks") or []:
                disks.append(
                    {
                        "name": dk.get("name"),
                        "root_id": dk.get("root_id"),
                        "status": dk.get("status"),
                        "total_bytes": dk.get("total_bytes"),
                        "free_bytes": dk.get("free_bytes"),
                    }
                )
            devices.append(
                {
                    "id": dev.get("id"),
                    "name": dev.get("name"),
                    "os": dev.get("os"),
                    "online": dev.get("online"),
                    "tailscale_ip": dev.get("tailscale_ip"),
                    "disks": disks,
                }
            )
        return {"devices": devices, "summary": data.get("summary") or {}}

    if name == "list_directory":
        root_id = str(args.get("root_id") or "").strip()
        if not root_id:
            return {"error": "缺少参数 root_id"}
        rel_path = str(args.get("path") or "").strip()
        show_hidden = "1" if args.get("show_hidden") else "0"
        data = _local_api_json(
            port,
            "GET",
            "/api/files",
            query={"root": root_id, "path": rel_path, "show_hidden": show_hidden},
        )
        items = data.get("items") or []
        compact = [
            {
                "name": it.get("name"),
                "path": it.get("path"),
                "is_dir": bool(it.get("is_dir")),
                "size": it.get("size"),
                "mtime": it.get("mtime"),
            }
            for it in items[:80]
        ]
        return {
            "root_id": root_id,
            "path": rel_path,
            "total": len(items),
            "truncated": len(items) > 80,
            "items": compact,
        }

    if name == "search_files":
        root_id = str(args.get("root_id") or "").strip()
        q = str(args.get("query") or "").strip()
        if not root_id or not q:
            return {"error": "缺少参数 root_id 或 query"}
        data = _local_api_json(port, "GET", "/api/search", query={"root": root_id, "q": q})
        items = data.get("items") or []
        compact = [
            {
                "name": it.get("name"),
                "path": it.get("path"),
                "is_dir": bool(it.get("is_dir")),
                "size": it.get("size"),
            }
            for it in items[:50]
        ]
        return {"root_id": root_id, "query": q, "total": len(items), "items": compact}

    if name == "read_file_content":
        root_id = str(args.get("root_id") or "").strip()
        rel_path = str(args.get("path") or "").strip()
        max_chars = min(30000, max(500, int(args.get("max_chars") or 12000)))
        if not root_id or not rel_path:
            return {"error": "缺少参数 root_id 或 path"}
        status, raw, ctype = _local_api_request(
            port,
            "GET",
            "/api/download",
            query={"root": root_id, "path": rel_path},
            timeout=25.0,
        )
        if status >= 400:
            try:
                err_obj = json.loads(raw.decode("utf-8", errors="replace"))
                return {"error": err_obj.get("error") or f"HTTP {status}"}
            except Exception:
                return {"error": f"读取失败 HTTP {status}"}
        sample = raw[:4096]
        if b"\x00" in sample:
            return {
                "error": f"该文件为二进制文件（{ctype or 'binary'}，大小 {len(raw)} 字节），不支持直接作为纯文本读取。"
            }
        text = raw[: max_chars * 4].decode("utf-8", errors="replace")
        truncated = len(text) > max_chars or len(raw) > max_chars * 4
        return {
            "root_id": root_id,
            "path": rel_path,
            "size_bytes": len(raw),
            "truncated": truncated,
            "content": text[:max_chars],
        }

    if name == "get_cache_stats":
        return _local_api_json(port, "GET", "/api/cache/stats")

    return {"error": f"未知只读工具：{name}"}


def _describe_pending_action(name: str, args: dict[str, Any]) -> tuple[str, str, str]:
    """Return (title, summary, risk_level) for a human-confirmable action."""
    if name == "create_folder":
        parent = str(args.get("path") or "").strip() or "/"
        folder = str(args.get("name") or "").strip()
        return ("新建文件夹", f"在 {args.get('root_id')} 的 {parent} 下创建文件夹「{folder}」", "normal")
    if name == "write_text_file":
        content = str(args.get("content") or "")
        return (
            "写入文本文件",
            f"写入 {args.get('root_id')} : {args.get('path')}（共 {len(content)} 字符）",
            "normal",
        )
    if name == "rename_or_move":
        if args.get("new_name"):
            return (
                "重命名文件/目录",
                f"将 {args.get('root_id')} : {args.get('path')} 重命名为「{args.get('new_name')}」",
                "normal",
            )
        return (
            "移动文件/目录",
            f"将 {args.get('root_id')} : {args.get('path')} 移动到「{args.get('target_dir') or '/'}」",
            "normal",
        )
    if name == "delete_path":
        return ("删除文件/目录", f"永久删除 {args.get('root_id')} : {args.get('path')}", "danger")
    if name == "clear_cache":
        return ("清理本机缓存", "清空本机视频转码、缩略图与文档预览缓存", "normal")
    if name == "control_node_service":
        act = "停止" if args.get("action") == "stop" else "启动"
        target = args.get("name") or args.get("tailscale_ip")
        risk = "danger" if args.get("action") == "stop" else "normal"
        return (f"{act}节点服务", f"{act}「{target}」({args.get('tailscale_ip')}) 的网盘后台服务", risk)
    return (name, json.dumps(args, ensure_ascii=False), "normal")


def execute_confirmed_action(name: str, args: dict[str, Any], port: int) -> dict[str, Any]:
    if name not in WRITE_TOOL_NAMES:
        raise ValueError(f"不允许执行该操作：{name}")
    if name == "create_folder":
        res = _local_api_json(
            port,
            "POST",
            "/api/mkdir",
            json_body={
                "root": str(args.get("root_id") or ""),
                "path": str(args.get("path") or ""),
                "name": str(args.get("name") or ""),
            },
        )
        return {"ok": True, "message": res.get("message") or f"已创建文件夹「{args.get('name')}」", "detail": res}

    if name == "write_text_file":
        res = _local_api_json(
            port,
            "POST",
            "/api/save",
            json_body={
                "root": str(args.get("root_id") or ""),
                "path": str(args.get("path") or ""),
                "content": str(args.get("content") or ""),
            },
        )
        return {"ok": True, "message": res.get("message") or f"已写入文件 {args.get('path')}", "detail": res}

    if name == "rename_or_move":
        root_id = str(args.get("root_id") or "")
        src_path = str(args.get("path") or "")
        new_name = str(args.get("new_name") or "").strip()
        target_dir = args.get("target_dir")
        if new_name:
            res = _local_api_json(
                port,
                "POST",
                "/api/rename",
                json_body={"root": root_id, "path": src_path, "new_name": new_name},
            )
            return {"ok": True, "message": res.get("message") or f"已重命名为「{new_name}」", "detail": res}
        res = _local_api_json(
            port,
            "POST",
            "/api/move",
            json_body={"root": root_id, "path": src_path, "target_dir": str(target_dir or "")},
        )
        return {"ok": True, "message": res.get("message") or f"已移动到「{target_dir or '/'}」", "detail": res}

    if name == "delete_path":
        res = _local_api_json(
            port,
            "POST",
            "/api/delete",
            json_body={"root": str(args.get("root_id") or ""), "path": str(args.get("path") or "")},
        )
        return {"ok": True, "message": res.get("message") or f"已删除 {args.get('path')}", "detail": res}

    if name == "clear_cache":
        res = _local_api_json(port, "POST", "/api/cache/clear", json_body={})
        return {"ok": True, "message": res.get("message") or "本机缓存已清理", "detail": res}

    if name == "control_node_service":
        res = _local_api_json(
            port,
            "POST",
            "/api/onboarding/service-control",
            json_body={
                "tailscale_ip": str(args.get("tailscale_ip") or ""),
                "action": str(args.get("action") or ""),
                "name": str(args.get("name") or ""),
                "ssh_user": str(args.get("ssh_user") or "root"),
            },
            timeout=40.0,
        )
        return {"ok": True, "message": res.get("message") or "节点服务操作已完成", "detail": res}

    raise ValueError(f"未实现的操作：{name}")


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float = 60.0) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_raw)
            msg = (
                (err_json.get("error") or {}).get("message")
                if isinstance(err_json.get("error"), dict)
                else err_json.get("error") or err_json.get("message")
            )
        except Exception:
            msg = err_raw[:300]
        raise RuntimeError(f"模型接口返回 HTTP {exc.code}：{msg or err_raw[:200]}") from exc
    except URLError as exc:
        raise RuntimeError(f"无法连接模型服务（{exc.reason}），请检查 Base URL 或网络代理") from exc
    except TimeoutError as exc:
        raise RuntimeError("模型响应超时，请稍后重试或切换更快的模型") from exc


def _call_openai_compat(
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    url = f"{cfg['base_url']}/chat/completions"
    headers: dict[str, str] = {}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": 0.3,
    }
    if tools:
        payload["tools"] = [{"type": "function", "function": t} for t in tools]
        payload["tool_choice"] = "auto"

    try:
        data = _http_post_json(url, payload, headers)
    except RuntimeError as exc:
        # Some local models (e.g., certain Ollama models) reject `tools` parameter; retry plain chat once.
        if tools and ("tool" in str(exc).lower() or "function" in str(exc).lower()):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
            data = _http_post_json(url, payload, headers)
        else:
            raise

    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("模型未返回有效结果")
    msg = choices[0].get("message") or {}
    content = msg.get("content") or ""
    raw_calls = msg.get("tool_calls") or []
    parsed_calls: list[dict[str, Any]] = []
    for tc in raw_calls:
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            args_obj = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except Exception:
            args_obj = {}
        parsed_calls.append(
            {
                "id": str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
                "name": str(fn.get("name") or ""),
                "arguments": args_obj if isinstance(args_obj, dict) else {},
            }
        )
    return {"content": content, "tool_calls": parsed_calls}


def _call_gemini_native(
    cfg: dict[str, Any],
    system_text: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    model_path = quote(cfg["model"], safe="")
    url = f"{cfg['base_url']}/models/{model_path}:generateContent"
    if cfg.get("api_key"):
        url = f"{url}?key={quote(cfg['api_key'], safe='')}"

    contents: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "user":
            contents.append({"role": "user", "parts": [{"text": str(m.get("content") or "")}]})
        elif role == "assistant":
            parts: list[dict[str, Any]] = []
            if m.get("content"):
                parts.append({"text": str(m["content"])})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                try:
                    args_obj = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                except Exception:
                    args_obj = {}
                parts.append({"functionCall": {"name": fn.get("name") or "", "args": args_obj}})
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            tname = str(m.get("name") or "tool")
            try:
                resp_obj = json.loads(str(m.get("content") or "{}"))
                if not isinstance(resp_obj, dict):
                    resp_obj = {"result": resp_obj}
            except Exception:
                resp_obj = {"result": str(m.get("content") or "")}
            contents.append(
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"name": tname, "response": resp_obj}}],
                }
            )

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"temperature": 0.3},
    }
    if system_text:
        payload["systemInstruction"] = {"parts": [{"text": system_text}]}
    if tools:
        payload["tools"] = [{"functionDeclarations": tools}]

    data = _http_post_json(url, payload, headers={})
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini 未返回候选回复")
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text_chunks: list[str] = []
    parsed_calls: list[dict[str, Any]] = []
    for part in parts:
        if "text" in part and part["text"]:
            text_chunks.append(str(part["text"]))
        if "functionCall" in part and isinstance(part["functionCall"], dict):
            fc = part["functionCall"]
            parsed_calls.append(
                {
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "name": str(fc.get("name") or ""),
                    "arguments": fc.get("args") if isinstance(fc.get("args"), dict) else {},
                }
            )
    return {"content": "\n".join(text_chunks).strip(), "tool_calls": parsed_calls}


def _build_system_prompt(cfg: dict[str, Any], ui_context: dict[str, Any] | None) -> str:
    lines = [
        "你是 Tailscale Disk 内置的私人网盘与跨设备代码工作区 AI 助手。请默认使用简洁、清晰的中文回答。",
        "你可以调用只读工具查询 Tailscale 节点状态、浏览目录、搜索文件、读取代码/文档和查看缓存。",
    ]
    if cfg.get("allow_write_actions"):
        lines.append(
            "当用户明确要求创建文件夹、写入文件、重命名/移动、删除文件、清理缓存或启停节点服务时，"
            "请调用对应的操作工具；系统会自动向用户弹出确认卡片，切勿假装已经执行完成。"
        )
    else:
        lines.append("当前处于只读模式，禁止调用任何修改文件或控制节点的工具。")

    if cfg.get("system_prompt"):
        lines.append(f"用户附加偏好：{cfg['system_prompt']}")

    if isinstance(ui_context, dict):
        ctx_parts = []
        if ui_context.get("device_name"):
            ctx_parts.append(f"当前视图/设备：{ui_context['device_name']}")
        if ui_context.get("root_id"):
            ctx_parts.append(f"当前磁盘 root_id：{ui_context['root_id']}")
        if ui_context.get("current_path") is not None:
            ctx_parts.append(f"当前目录：{ui_context['current_path'] or '/'}")
        if ui_context.get("active_file_path"):
            ctx_parts.append(f"当前打开文件：{ui_context['active_file_path']}")
        if ctx_parts:
            lines.append("【用户当前界面上下文】\n" + "\n".join(ctx_parts))
        if ui_context.get("active_file_snippet"):
            snippet = str(ui_context["active_file_snippet"])[:6000]
            lines.append(f"【当前打开文件内容节选】\n```\n{snippet}\n```")

    return "\n\n".join(lines)


def test_ai_connection(config: dict[str, Any], override: dict[str, Any] | None = None) -> dict[str, Any]:
    merged_cfg = dict(config)
    if override:
        merged_cfg = {"ai_bot": dict(config.get("ai_bot") or {})}
        update_ai_config(merged_cfg, override)
    cfg = get_ai_config(merged_cfg)
    if not is_ai_configured(cfg):
        raise ValueError("请先填写模型名称、Base URL 和 API Key（本地 Ollama 可不填 Key）")

    t0 = time.monotonic()
    test_msgs = [
        {"role": "system", "content": "Reply with 'OK' only."},
        {"role": "user", "content": "ping"},
    ]
    if cfg["provider"] == "gemini":
        res = _call_gemini_native(cfg, "Reply with 'OK' only.", test_msgs, tools=[])
    else:
        res = _call_openai_compat(cfg, test_msgs, tools=[])
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "latency_ms": elapsed_ms,
        "model": cfg["model"],
        "reply": (res.get("content") or "OK")[:120],
        "message": f"连接成功（{cfg['model']} · {elapsed_ms} ms）",
    }


def _fmt_size_human(num: Any) -> str:
    if num is None:
        return "-"
    try:
        n = float(num)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} TB"


def _run_local_fallback_chat(
    history: list[dict[str, Any]],
    ui_context: dict[str, Any] | None,
    port: int,
    allow_write: bool,
) -> dict[str, Any]:
    """Built-in zero-config command assistant when no LLM API key is configured."""
    last_user = ""
    for item in reversed(history or []):
        if item.get("role") == "user" and str(item.get("content") or "").strip():
            last_user = str(item["content"]).strip()
            break
    low = last_user.lower()
    ctx = ui_context if isinstance(ui_context, dict) else {}
    cur_root = str(ctx.get("root_id") or "").strip()
    cur_path = str(ctx.get("current_path") or "").strip()

    tool_trace: list[dict[str, Any]] = []
    pending_actions: list[dict[str, Any]] = []

    def trace_read(name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            out = _execute_read_tool(name, args, port)
            tool_trace.append({"name": name, "arguments": args, "ok": "error" not in out})
            return out
        except Exception as exc:
            tool_trace.append({"name": name, "arguments": args, "ok": False})
            return {"error": str(exc)}

    def ensure_root() -> str:
        if cur_root:
            return cur_root
        ov = trace_read("list_devices", {})
        for d in ov.get("devices") or []:
            if not d.get("online"):
                continue
            for dk in d.get("disks") or []:
                if dk.get("status") == "ok" and dk.get("root_id"):
                    return str(dk["root_id"])
        return ""

    # 1. Clear cache (requires confirmation)
    if any(k in low for k in ("清理缓存", "清空缓存", "清缓存", "/clean", "clear cache")):
        if not allow_write:
            return {
                "reply": "当前已关闭写操作权限，无法发起清理缓存操作。",
                "tool_trace": tool_trace,
                "pending_actions": [],
                "model": "内置快捷模式",
                "local_mode": True,
            }
        title, summary, risk = _describe_pending_action("clear_cache", {})
        pending_actions.append(
            {"id": f"local_{uuid.uuid4().hex[:8]}", "name": "clear_cache", "title": title, "summary": summary, "risk": risk, "arguments": {}}
        )
        return {
            "reply": "已为你准备好清理本机缓存的操作，请确认后执行：",
            "tool_trace": tool_trace,
            "pending_actions": pending_actions,
            "model": "内置快捷模式",
            "local_mode": True,
        }

    # 2. Create folder (requires confirmation)
    m_mkdir = re.match(r"^(?:/mkdir|新建文件夹|创建文件夹|新建目录|创建目录)\s+(.+)$", last_user, re.IGNORECASE)
    if m_mkdir:
        folder_name = m_mkdir.group(1).strip().strip("「」\"'")
        rid = ensure_root()
        if not rid:
            return {"reply": "未找到可用的在线磁盘，请先在左侧选择一个存储设备。", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        args = {"root_id": rid, "path": cur_path, "name": folder_name}
        title, summary, risk = _describe_pending_action("create_folder", args)
        pending_actions.append(
            {"id": f"local_{uuid.uuid4().hex[:8]}", "name": "create_folder", "title": title, "summary": summary, "risk": risk, "arguments": args}
        )
        return {
            "reply": f"将在 `{rid}` 的 `{cur_path or '/'}` 下新建文件夹 **{folder_name}**，请点击下方按钮确认：",
            "tool_trace": tool_trace,
            "pending_actions": pending_actions,
            "model": "内置快捷模式",
            "local_mode": True,
        }

    # 3. Cache stats
    if any(k in low for k in ("缓存", "/cache", "cache")):
        st = trace_read("get_cache_stats", {})
        if "error" in st:
            return {"reply": f"查询缓存失败：{st['error']}", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        total_b = _fmt_size_human(st.get("total_bytes", 0))
        max_b = _fmt_size_human(st.get("max_bytes", 0))
        vid_b = _fmt_size_human(st.get("video_bytes", 0))
        th_b = _fmt_size_human(st.get("thumb_bytes", 0))
        doc_b = _fmt_size_human(st.get("doc_bytes", 0))
        reply = (
            f"### 本机转码与预览缓存\n"
            f"- 总占用：**{total_b}** / 上限 {max_b}\n"
            f"- 视频转码缓存：{vid_b}\n"
            f"- 缩略图缓存：{th_b}\n"
            f"- 文档预览缓存：{doc_b}\n\n"
            f"如需清理，直接发送 `清理缓存` 即可。"
        )
        return {"reply": reply, "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}

    # 4. Start/Stop remote node service (requires confirmation)
    m_svc = re.match(r"^(启动|停止|开启|关闭)\s*(.+?)(?:服务|节点)?$", last_user)
    if m_svc and any(k in last_user for k in ("服务", "节点")) or re.match(r"^/(start|stop)\s+(.+)$", low):
        if low.startswith("/start") or low.startswith("/stop"):
            act = "start" if low.startswith("/start") else "stop"
            target_kw = last_user.split(None, 1)[1].strip()
        else:
            act = "start" if m_svc.group(1) in ("启动", "开启") else "stop"
            target_kw = m_svc.group(2).strip()
        ov = trace_read("list_devices", {})
        matched = None
        for d in ov.get("devices") or []:
            if target_kw.lower() in str(d.get("name") or "").lower() or target_kw == str(d.get("tailscale_ip") or ""):
                matched = d
                break
        if matched and matched.get("tailscale_ip"):
            args = {"tailscale_ip": matched["tailscale_ip"], "action": act, "name": matched.get("name") or matched["tailscale_ip"], "ssh_user": "root"}
            title, summary, risk = _describe_pending_action("control_node_service", args)
            pending_actions.append(
                {"id": f"local_{uuid.uuid4().hex[:8]}", "name": "control_node_service", "title": title, "summary": summary, "risk": risk, "arguments": args}
            )
            return {
                "reply": "已匹配目标节点，请核对后确认执行：",
                "tool_trace": tool_trace,
                "pending_actions": pending_actions,
                "model": "内置快捷模式",
                "local_mode": True,
            }

    # 5. Search files
    m_search = re.match(r"^(?:/find|/search|搜索|搜一下|查找|找一下|找文件|找)\s+(.+)$", last_user, re.IGNORECASE)
    if m_search:
        kw = m_search.group(1).strip().strip("「」\"'")
        rid = ensure_root()
        if not rid:
            return {"reply": "当前没有可用的在线磁盘。", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        out = trace_read("search_files", {"root_id": rid, "query": kw})
        if "error" in out:
            return {"reply": f"搜索失败：{out['error']}", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        items = out.get("items") or []
        if not items:
            return {"reply": f"在 `{rid}` 中未找到包含 **{kw}** 的文件或目录。", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        lines = [f"### 在 `{rid}` 中搜索「{kw}」（共 {out.get('total', len(items))} 项）"]
        for it in items[:15]:
            tag = "📁" if it.get("is_dir") else "📄"
            size_str = "" if it.get("is_dir") else f"（{_fmt_size_human(it.get('size'))}）"
            lines.append(f"- {tag} `{it.get('path')}`{size_str}")
        if len(items) > 15:
            lines.append(f"\n…其余 {len(items) - 15} 项已省略。")
        return {"reply": "\n".join(lines), "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}

    # 6. List current directory
    if any(k in low for k in ("当前目录", "列出目录", "列出当前", "目录结构", "有什么文件", "/ls", "ls")):
        rid = ensure_root()
        if not rid:
            return {"reply": "当前没有可用的在线磁盘，请先在左侧选择一个磁盘。", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        out = trace_read("list_directory", {"root_id": rid, "path": cur_path})
        if "error" in out:
            return {"reply": f"读取目录失败：{out['error']}", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        items = out.get("items") or []
        dirs = [i for i in items if i.get("is_dir")]
        files = [i for i in items if not i.get("is_dir")]
        lines = [f"### 目录 `{rid}:{cur_path or '/'}`（{len(dirs)} 个文件夹 · {len(files)} 个文件）"]
        for it in (dirs + files)[:20]:
            tag = "📁" if it.get("is_dir") else "📄"
            size_str = "" if it.get("is_dir") else f" · {_fmt_size_human(it.get('size'))}"
            lines.append(f"- {tag} **{it.get('name')}**{size_str}")
        if len(items) > 20:
            lines.append(f"\n…共 {out.get('total', len(items))} 项，仅展示前 20 项。")
        return {"reply": "\n".join(lines), "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}

    # 7. Active file quick overview
    if any(k in low for k in ("当前文件", "打开的文件", "总结", "分析文件")):
        fpath = str(ctx.get("active_file_path") or "").strip()
        snippet = str(ctx.get("active_file_snippet") or "")
        if fpath and snippet:
            line_cnt = len(snippet.splitlines())
            preview = "\n".join(snippet.splitlines()[:12])
            reply = (
                f"### 当前打开文件：`{fpath}`\n"
                f"- 已读取预览：{line_cnt} 行 · {len(snippet)} 字符\n\n"
                f"```\n{preview}\n```\n\n"
                f"提示：当前为**免配置快捷模式**，如需深度代码分析与语义总结，请点右上角「配置」接入任意大模型（或本地 Ollama）。"
            )
            return {"reply": reply, "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}

    # 8. Devices / Disks / Status
    if any(k in low for k in ("设备", "节点", "磁盘", "空间", "状态", "在线", "/status", "status")):
        ov = trace_read("list_devices", {})
        if "error" in ov:
            return {"reply": f"查询设备状态失败：{ov['error']}", "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}
        devices = ov.get("devices") or []
        lines = [f"### 全网设备与磁盘状态（共 {len(devices)} 台）"]
        for d in devices:
            st = "🟢 在线" if d.get("online") else "⚪ 离线"
            lines.append(f"- **{d.get('name')}**（{st} · `{d.get('tailscale_ip') or '-'}`）")
            for dk in d.get("disks") or []:
                if dk.get("status") == "ok":
                    lines.append(
                        f"  - 磁盘 `{dk.get('name')}`：可用 **{_fmt_size_human(dk.get('free_bytes'))}** / 总计 {_fmt_size_human(dk.get('total_bytes'))}"
                    )
        return {"reply": "\n".join(lines), "tool_trace": tool_trace, "pending_actions": [], "model": "内置快捷模式", "local_mode": True}

    # 9. Default help guide
    help_text = (
        "当前运行在 **内置快捷模式（免配置 API Key）**，可以直接发送以下常用指令：\n"
        "- **查状态**：`查看设备状态` / `/status`\n"
        "- **看目录**：`列出当前目录` / `/ls`\n"
        "- **搜文件**：`搜索 关键词` / `/find 关键词`\n"
        "- **管缓存**：`检查缓存` / `清理缓存`\n"
        "- **建目录**：`新建文件夹 名称`（会弹出确认卡片）\n"
        "- **控节点**：`启动 上海服务` / `停止 上海服务`\n\n"
        "如需自由自然语言对话、代码解读与文档总结，点击右上角 **「配置」** 填入 OpenAI / DeepSeek / Gemini 或本地 Ollama 即可。"
    )
    return {
        "reply": help_text,
        "tool_trace": tool_trace,
        "pending_actions": [],
        "model": "内置快捷模式",
        "local_mode": True,
    }


def run_ai_chat(
    config: dict[str, Any],
    history: list[dict[str, Any]],
    ui_context: dict[str, Any] | None,
    port: int,
) -> dict[str, Any]:
    cfg = get_ai_config(config)
    if not is_ai_configured(cfg):
        return _run_local_fallback_chat(history, ui_context, port=port, allow_write=cfg["allow_write_actions"])

    system_text = _build_system_prompt(cfg, ui_context)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_text}]
    for item in (history or [])[-24:]:
        role = str(item.get("role") or "")
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:12000]})

    allowed_tools = [
        t
        for t in TOOL_SCHEMAS
        if (t["name"] in READ_TOOL_NAMES) or (cfg["allow_write_actions"] and t["name"] in WRITE_TOOL_NAMES)
    ]

    tool_trace: list[dict[str, Any]] = []
    pending_actions: list[dict[str, Any]] = []

    for _step in range(5):
        if cfg["provider"] == "gemini":
            res = _call_gemini_native(cfg, system_text, messages, allowed_tools)
        else:
            res = _call_openai_compat(cfg, messages, allowed_tools)

        tool_calls = res.get("tool_calls") or []
        reply_text = (res.get("content") or "").strip()

        if not tool_calls:
            return {
                "reply": reply_text or "（模型未返回文本内容）",
                "tool_trace": tool_trace,
                "pending_actions": pending_actions,
                "model": cfg["model"],
            }

        read_calls = [tc for tc in tool_calls if tc["name"] in READ_TOOL_NAMES]
        write_calls = [tc for tc in tool_calls if tc["name"] in WRITE_TOOL_NAMES]

        # Record assistant message with tool_calls for multi-step read loops
        if read_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": reply_text,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                            },
                        }
                        for tc in read_calls
                    ],
                }
            )
            for tc in read_calls:
                try:
                    tool_out = _execute_read_tool(tc["name"], tc["arguments"], port)
                    ok = "error" not in tool_out
                except Exception as exc:
                    tool_out = {"error": str(exc)}
                    ok = False
                tool_trace.append(
                    {
                        "name": tc["name"],
                        "arguments": tc["arguments"],
                        "ok": ok,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": tc["name"],
                        "content": json.dumps(tool_out, ensure_ascii=False)[:14000],
                    }
                )

        if write_calls:
            for tc in write_calls:
                if not cfg["allow_write_actions"]:
                    continue
                title, summary, risk = _describe_pending_action(tc["name"], tc["arguments"])
                pending_actions.append(
                    {
                        "id": tc["id"],
                        "name": tc["name"],
                        "title": title,
                        "summary": summary,
                        "risk": risk,
                        "arguments": tc["arguments"],
                    }
                )
            fallback_msg = (
                reply_text
                if reply_text
                else f"我已准备好 {len(pending_actions)} 项待确认操作，请在下方核对后点击「确认执行」。"
            )
            return {
                "reply": fallback_msg,
                "tool_trace": tool_trace,
                "pending_actions": pending_actions,
                "model": cfg["model"],
            }

    return {
        "reply": "已达到单轮工具调用上限，请尝试把问题拆小后再试。",
        "tool_trace": tool_trace,
        "pending_actions": pending_actions,
        "model": cfg["model"],
    }
