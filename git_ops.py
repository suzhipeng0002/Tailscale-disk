"""Zero-dependency Git operations for Tailscale Disk Code Workspace."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_HASH_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
_MAX_DIFF_BYTES = 512 * 1024


def _run_git(cwd: Path, args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONUTF8"] = "1"
    if os.name != "nt":
        env["LC_ALL"] = "C.UTF-8"
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        return proc.returncode, out, err
    except FileNotFoundError:
        return 127, "", "系统未安装 git"
    except subprocess.TimeoutExpired:
        return 124, "", f"git 命令超时 ({int(timeout)}s)"
    except Exception as exc:
        return 1, "", str(exc)


def _find_repo_root(proj_dir: Path) -> Path | None:
    rc, out, _ = _run_git(proj_dir, ["rev-parse", "--show-toplevel"], timeout=5.0)
    if rc != 0 or not out.strip():
        return None
    return Path(out.strip()).resolve()


def _safe_repo_rel(repo_root: Path, rel_path: str) -> str:
    cleaned = (rel_path or "").strip().lstrip("/")
    if not cleaned:
        raise ValueError("文件路径不能为空")
    target = (repo_root / cleaned).resolve()
    if target != repo_root and repo_root not in target.parents:
        raise PermissionError("禁止访问仓库根目录之外的路径")
    return target.relative_to(repo_root).as_posix()


def git_status(proj_dir: Path) -> dict[str, Any]:
    repo_root = _find_repo_root(proj_dir)
    if not repo_root:
        return {
            "is_repo": False,
            "branch": "",
            "upstream": "",
            "ahead": 0,
            "behind": 0,
            "staged": [],
            "unstaged": [],
            "branches": [],
            "commits": [],
        }

    rc, out, err = _run_git(repo_root, ["status", "--porcelain=v1", "-b", "-uall"], timeout=8.0)
    if rc != 0:
        raise RuntimeError(err or "读取 git status 失败")

    branch = "HEAD"
    upstream = ""
    ahead = 0
    behind = 0
    staged: list[dict[str, str]] = []
    unstaged: list[dict[str, str]] = []

    for line in out.splitlines():
        if line.startswith("## "):
            hdr = line[3:].strip()
            if hdr.startswith("No commits yet on "):
                branch = hdr.removeprefix("No commits yet on ").strip()
            else:
                m = re.match(r"^([^\s.]+)(?:\.\.\.([^\s\[]+))?(?:\s+\[(.+)\])?", hdr)
                if m:
                    branch = m.group(1) or "HEAD"
                    upstream = m.group(2) or ""
                    bracket = m.group(3) or ""
                    ma = re.search(r"ahead\s+(\d+)", bracket)
                    mb = re.search(r"behind\s+(\d+)", bracket)
                    ahead = int(ma.group(1)) if ma else 0
                    behind = int(mb.group(1)) if mb else 0
            continue

        if len(line) < 4:
            continue
        x, y = line[0], line[1]
        raw_path = line[3:].strip()
        # Handle quoted paths or rename "old -> new"
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        if raw_path.startswith('"') and raw_path.endswith('"'):
            raw_path = raw_path[1:-1]

        if x == "?" and y == "?":
            unstaged.append({"path": raw_path, "status": "?"})
            continue
        if x not in (" ", "?"):
            staged.append({"path": raw_path, "status": x})
        if y not in (" ", "?"):
            unstaged.append({"path": raw_path, "status": y})

    rc_b, out_b, _ = _run_git(repo_root, ["branch", "--format=%(refname:short)"], timeout=5.0)
    branches = [b.strip() for b in out_b.splitlines() if b.strip()] if rc_b == 0 else []
    if branch and branch != "HEAD" and branch not in branches:
        branches.insert(0, branch)

    rc_l, out_l, _ = _run_git(
        repo_root,
        ["log", "-n", "20", "--pretty=format:%h\x1f%s\x1f%an\x1f%ar"],
        timeout=5.0,
    )
    commits: list[dict[str, str]] = []
    if rc_l == 0:
        for ln in out_l.splitlines():
            parts = ln.split("\x1f")
            if len(parts) >= 4:
                commits.append(
                    {
                        "hash": parts[0],
                        "subject": parts[1],
                        "author": parts[2],
                        "time": parts[3],
                    }
                )

    return {
        "is_repo": True,
        "repo_root": str(repo_root),
        "branch": branch,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "staged": staged,
        "unstaged": unstaged,
        "branches": branches,
        "commits": commits,
    }


def git_diff(proj_dir: Path, rel_path: str = "", staged: bool = False, commit: str = "") -> dict[str, Any]:
    repo_root = _find_repo_root(proj_dir)
    if not repo_root:
        raise ValueError("当前目录不是 Git 仓库")

    if commit:
        c = commit.strip()
        if not _HASH_RE.match(c):
            raise ValueError("提交哈希格式无效")
        rc, out, err = _run_git(repo_root, ["show", "--stat", "-p", "--no-color", c], timeout=12.0)
        if rc != 0:
            raise RuntimeError(err or "读取提交 Diff 失败")
        text = out[:_MAX_DIFF_BYTES]
        return {"title": f"commit {c}", "diff": text, "truncated": len(out) > _MAX_DIFF_BYTES}

    safe_rel = _safe_repo_rel(repo_root, rel_path) if rel_path else ""
    if staged:
        args = ["diff", "--cached", "--no-color"]
        if safe_rel:
            args += ["--", safe_rel]
        rc, out, err = _run_git(repo_root, args, timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or "读取暂存区 Diff 失败")
        return {
            "title": f"{safe_rel or '暂存区'} (已暂存)",
            "diff": out[:_MAX_DIFF_BYTES],
            "truncated": len(out) > _MAX_DIFF_BYTES,
        }

    # Check if file is untracked; if so, render its contents as added lines.
    if safe_rel:
        rc_u, out_u, _ = _run_git(repo_root, ["ls-files", "--others", "--exclude-standard", "--", safe_rel], timeout=5.0)
        if rc_u == 0 and out_u.strip():
            fpath = repo_root / safe_rel
            if fpath.is_file():
                raw = fpath.read_bytes()[:256 * 1024]
                if b"\x00" in raw[:4096]:
                    return {"title": f"{safe_rel} (未跟踪)", "diff": f"--- /dev/null\n+++ b/{safe_rel}\n@@ -0,0 +1 @@\n+ [二进制文件，大小 {fpath.stat().st_size} 字节]\n", "truncated": False}
                lines = raw.decode("utf-8", errors="replace").splitlines()
                header = f"--- /dev/null\n+++ b/{safe_rel}\n@@ -0,0 +1,{len(lines)} @@\n"
                body = "\n".join(f"+{ln}" for ln in lines)
                return {"title": f"{safe_rel} (未跟踪)", "diff": header + body, "truncated": fpath.stat().st_size > 256 * 1024}

    args = ["diff", "--no-color"]
    if safe_rel:
        args += ["--", safe_rel]
    rc, out, err = _run_git(repo_root, args, timeout=10.0)
    if rc != 0:
        raise RuntimeError(err or "读取工作区 Diff 失败")
    return {
        "title": safe_rel or "工作区更改",
        "diff": out[:_MAX_DIFF_BYTES],
        "truncated": len(out) > _MAX_DIFF_BYTES,
    }


def git_action(proj_dir: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    act = (action or "").strip().lower()
    if act == "init":
        rc, out, err = _run_git(proj_dir, ["init"], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or "git init 失败")
        return {"ok": True, "message": out.strip() or "已初始化 Git 仓库"}

    repo_root = _find_repo_root(proj_dir)
    if not repo_root:
        raise ValueError("当前目录不是 Git 仓库")

    if act == "stage":
        if payload.get("all"):
            rc, _, err = _run_git(repo_root, ["add", "-A"], timeout=12.0)
        else:
            rel = _safe_repo_rel(repo_root, str(payload.get("path") or ""))
            rc, _, err = _run_git(repo_root, ["add", "--", rel], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or "暂存失败")
        return {"ok": True, "message": "已暂存更改"}

    if act == "unstage":
        if payload.get("all"):
            rc, _, err = _run_git(repo_root, ["reset", "HEAD"], timeout=10.0)
            if rc != 0:
                rc, _, err = _run_git(repo_root, ["rm", "-r", "--cached", "."], timeout=10.0)
        else:
            rel = _safe_repo_rel(repo_root, str(payload.get("path") or ""))
            rc, _, err = _run_git(repo_root, ["reset", "HEAD", "--", rel], timeout=10.0)
            if rc != 0:
                rc, _, err = _run_git(repo_root, ["rm", "--cached", "--", rel], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or "取消暂存失败")
        return {"ok": True, "message": "已取消暂存"}

    if act == "discard":
        rel = _safe_repo_rel(repo_root, str(payload.get("path") or ""))
        rc_u, out_u, _ = _run_git(repo_root, ["ls-files", "--others", "--exclude-standard", "--", rel], timeout=5.0)
        if rc_u == 0 and out_u.strip():
            target = repo_root / rel
            if target.is_file() or target.is_symlink():
                target.unlink()
            return {"ok": True, "message": f"已删除未跟踪文件 {rel}"}
        rc, _, err = _run_git(repo_root, ["checkout", "--", rel], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err or "撤销更改失败")
        return {"ok": True, "message": f"已撤销 {rel} 的修改"}

    if act == "commit":
        msg = str(payload.get("message") or "").strip()
        if not msg:
            raise ValueError("请输入提交说明")
        if payload.get("stage_all"):
            rc_a, _, err_a = _run_git(repo_root, ["add", "-A"], timeout=12.0)
            if rc_a != 0:
                raise RuntimeError(err_a or "暂存全部失败")
        rc, out, err = _run_git(repo_root, ["commit", "-m", msg], timeout=15.0)
        if rc != 0:
            raise RuntimeError(err or out.strip() or "提交失败（请确认已暂存更改）")
        return {"ok": True, "message": "提交成功", "output": out.strip()}

    if act == "pull":
        rc, out, err = _run_git(repo_root, ["pull"], timeout=30.0)
        if rc != 0:
            raise RuntimeError(err or out.strip() or "拉取失败")
        return {"ok": True, "message": "拉取完成", "output": (out.strip() or err)}

    if act == "push":
        rc, out, err = _run_git(repo_root, ["push"], timeout=30.0)
        if rc != 0:
            raise RuntimeError(err or out.strip() or "推送失败")
        return {"ok": True, "message": "推送成功", "output": (out.strip() or err)}

    if act == "checkout":
        branch = str(payload.get("branch") or "").strip()
        if not branch or ".." in branch or not _BRANCH_RE.match(branch):
            raise ValueError("分支名称不合法")
        create = bool(payload.get("create"))
        args = ["checkout", "-b", branch] if create else ["checkout", branch]
        rc, out, err = _run_git(repo_root, args, timeout=15.0)
        if rc != 0:
            raise RuntimeError(err or out.strip() or "切换分支失败")
        return {"ok": True, "message": f"已{'创建并' if create else ''}切换到分支 {branch}"}

    raise ValueError(f"不支持的 Git 操作: {act}")
