"""Language-aware cross-file symbol definition finder for Tailscale Disk."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from builtin_symbols import find_builtin_definition

CODE_TEXT_EXTS = {
    ".py",
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp",
    ".java", ".cs", ".kt", ".kts",
    ".go", ".rs", ".swift",
    ".rb", ".php", ".sh", ".zsh", ".bash", ".sql",
    ".css", ".scss", ".html", ".htm", ".json", ".yaml", ".yml", ".toml", ".md", ".txt",
}

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".nuxt", "target", ".idea", ".vscode", ".DS_Store",
}

_EXT_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "js", ".ts": "js", ".tsx": "js",
    ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".cxx": "c", ".hh": "c", ".hpp": "c",
    ".java": "java", ".cs": "csharp", ".kt": "kotlin", ".kts": "kotlin",
    ".go": "go",
    ".rs": "rust",
    ".swift": "swift",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell", ".zsh": "shell", ".bash": "shell",
    ".sql": "sql",
}

_C_NON_TYPES = (
    r"return|else|goto|case|sizeof|typeof|break|continue|if|while|for|switch|do|"
    r"delete|throw|new|yield|await|import|from|export|package|using|namespace|typedef|define|include"
)
_C_QUALS = (
    r"(?:(?:static|inline|extern|const|volatile|register|unsigned|signed|long|short|"
    r"struct|enum|union|auto|virtual|override|final|constexpr|mutable|"
    r"public|private|protected|internal|readonly|abstract|sealed|synchronized|transient|async)\s+)*"
)
_TYPE_TOKEN = r"[A-Za-z_][A-Za-z0-9_.:<>?\[\]*&]*"


def _strip_comment(line: str, lang: str) -> str:
    """Remove trailing line comments without breaking string literals."""
    if lang in {"python", "ruby", "shell"}:
        marker = "#"
    elif lang == "sql":
        marker = "--"
    elif lang == "php":
        # Handle both // and #
        line = _strip_comment(line, "js")
        marker = "#"
    else:
        marker = "//"

    in_quote = ""
    escaped = False
    mlen = len(marker)
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if in_quote:
            if ch == in_quote:
                in_quote = ""
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
            continue
        if line[i : i + mlen] == marker:
            return line[:i]
    return line


def _build_rules(lang: str, sym: str) -> list[tuple[str, int, re.Pattern[str]]]:
    """Return ordered (kind, base_priority, compiled_regex) rules for a language.

    Lower base_priority means higher confidence / more primary definition.
    """
    e = re.escape(sym)
    rules: list[tuple[str, int, str]] = []

    if lang == "python":
        rules = [
            ("class", 1, rf"^\s*class\s+{e}\b"),
            ("function", 1, rf"^\s*(?:async\s+)?def\s+{e}\b"),
            ("variable", 2, rf"^\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*,\s*)*{e}\s*(?::[^=]+)?=(?!=)"),
            ("variable", 3, rf"^\s*{e}\s*:\s*[A-Za-z_][A-Za-z0-9_\[\],.\s|]*$"),
            ("variable", 3, rf"\b(?:for|as)\s+{e}\b"),
            ("param", 3, rf"\bdef\s+[A-Za-z_][A-Za-z0-9_]*\s*\([^)]*(?:[(,]\s*\*{{0,2}}{e}\b)"),
        ]
    elif lang == "js":
        rules = [
            ("class", 1, rf"(?:^|\s)(?:export\s+(?:default\s+)?)?(?:abstract\s+)?(?:class|interface|type|enum|namespace)\s+{e}\b"),
            ("function", 1, rf"(?:^|\s)(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*{e}\b"),
            ("function", 2, rf"^\s*(?:export\s+)?(?:const|let|var)\s+{e}\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_][A-Za-z0-9_]*)\s*=>"),
            ("function", 2, rf"^\s*(?:export\s+)?(?:const|let|var)\s+{e}\s*(?::[^=]+)?=\s*(?:async\s+)?function\b"),
            ("method", 2, rf"^\s*(?:public|private|protected|static|async|get|set|readonly|\s)*{e}\s*\([^)]*\)\s*(?::\s*[^{{]+)?\{{"),
            ("variable", 2, rf"(?:^|\s)(?:export\s+)?(?:const|let|var)\s+{e}\b"),
            ("variable", 3, rf"(?:^|\s)(?:const|let|var)\s*[\{{\[][^\}}\]]*\b{e}\b[^\}}\]]*[\}}\]]\s*="),
            ("variable", 3, rf"^\s*(?:public|private|protected|static|readonly)\s+{e}\s*(?:[?:]|=)"),
            ("variable", 3, rf"^\s*{e}\s*:\s*(?:async\s+)?(?:\(|function\b)"),
            ("param", 4, rf"(?:function\b[^{{]*|=>)[^{{]*$"),  # placeholder avoided below
        ]
        # Clean JS/TS parameter rule (supports first & subsequent params, TS types, defaults, rest)
        rules[-1] = (
            "param",
            4,
            rf"(?:function\s*[A-Za-z0-9_$]*\s*|^\s*(?:public|private|protected|static|async|\s)*[A-Za-z_$][A-Za-z0-9_$]*\s*|=>|(?:\b(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*\s*=\s*(?:async\s+)?))(?=\()[^)]*[(,]\s*(?:\.\.\.)?{e}\s*(?:[?:=,)]|$)",
        )
    elif lang == "c":
        rules = [
            ("macro", 1, rf"^\s*#\s*define\s+{e}\b"),
            ("type", 1, rf"(?:^|\s)(?:typedef\s+)?(?:struct|enum|union|class|namespace)\s+{e}\b"),
            ("type", 1, rf"\btypedef\b.*\b{e}\s*;"),
            ("type", 1, rf"\}}\s*{e}\s*;"),
            ("type", 1, rf"^\s*using\s+{e}\s*="),
            ("function", 1, rf"^\s*{_C_QUALS}(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+[*&\s]*(?:[A-Za-z_][A-Za-z0-9_]*::)?{e}\s*\("),
            ("variable", 2, rf"^\s*{_C_QUALS}(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+[*&\s]*{e}\s*(?:\[[^\]]*\]\s*)?(?:=|;|,)"),
            ("variable", 3, rf"^\s*{_C_QUALS}(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+[^;]*,\s*[*&\s]*{e}\s*(?:\[[^\]]*\]\s*)?(?:=|;|,)"),
            ("param", 3, rf"[(,]\s*{_C_QUALS}(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+[*&\s]*{e}\s*(?:\[[^\]]*\]\s*)?(?=[,)])"),
            ("enum", 3, rf"^\s*{e}\s*(?:=[^,;]+)?,\s*$"),
        ]
    elif lang in {"java", "csharp"}:
        rules = [
            ("class", 1, rf"(?:^|\s)(?:class|interface|enum|record|struct|delegate)\s+{e}\b"),
            ("function", 1, rf"^\s*{_C_QUALS}(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+{e}\s*(?:<[^>]+>)?\s*\("),
            ("variable", 2, rf"^\s*{_C_QUALS}(?:var\s+|(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+){e}\s*(?:=|;|,)"),
            ("param", 3, rf"[(,]\s*(?:final\s+|ref\s+|out\s+|in\s+|params\s+)?(?!(?:{_C_NON_TYPES})\b){_TYPE_TOKEN}\s+{e}\s*(?:=[^,)]+)?(?=[,)])"),
        ]
    elif lang == "kotlin":
        rules = [
            ("class", 1, rf"(?:^|\s)(?:data\s+|sealed\s+|enum\s+|annotation\s+|inner\s+)?(?:class|interface|object|typealias)\s+{e}\b"),
            ("function", 1, rf"(?:^|\s)(?:suspend\s+|inline\s+|override\s+|private\s+|public\s+|internal\s+|protected\s+)*fun\s+(?:<[^>]+>\s+)?(?:[A-Za-z0-9_<>?.]+\.)?{e}\s*\("),
            ("variable", 2, rf"(?:^|\s)(?:val|var)\s+{e}\b"),
            ("param", 3, rf"[(,]\s*(?:val\s+|var\s+|vararg\s+)?{e}\s*:"),
        ]
    elif lang == "go":
        rules = [
            ("type", 1, rf"^\s*type\s+{e}\b"),
            ("function", 1, rf"^\s*func\s+(?:\([^)]+\)\s*)?{e}\s*(?:\[[^\]]+\])?\s*\("),
            ("variable", 2, rf"^\s*(?:const|var)\s+{e}\b"),
            ("variable", 2, rf"(?:^|[;\s])(?:[A-Za-z_][A-Za-z0-9_]*\s*,\s*)*{e}\s*(?:,\s*[A-Za-z_][A-Za-z0-9_]*)*\s*:="),
            ("param", 3, rf"[(,]\s*{e}\s+(?:\*|\[\]|map\[|func\(|chan\s|interface\{{|[A-Za-z_])"),
        ]
    elif lang == "rust":
        rules = [
            ("type", 1, rf"(?:^|\s)(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|union|mod)\s+{e}\b"),
            ("function", 1, rf"(?:^|\s)(?:pub(?:\([^)]*\))?\s+)?(?:async\s+|unsafe\s+|const\s+|extern\s+)*fn\s+{e}\b"),
            ("macro", 1, rf"^\s*macro_rules!\s+{e}\b"),
            ("variable", 2, rf"(?:^|\s)(?:pub(?:\([^)]*\))?\s+)?(?:const|static)\s+(?:mut\s+)?{e}\b"),
            ("variable", 2, rf"(?:^|\s)let\s+(?:mut\s+)?{e}\b"),
            ("param", 3, rf"[(,]\s*(?:mut\s+)?{e}\s*:"),
        ]
    elif lang == "swift":
        rules = [
            ("type", 1, rf"(?:^|\s)(?:final\s+|open\s+|public\s+|internal\s+|private\s+|fileprivate\s+)*(?:class|struct|enum|protocol|actor|typealias)\s+{e}\b"),
            ("function", 1, rf"(?:^|\s)(?:static\s+|class\s+|override\s+|mutating\s+|public\s+|private\s+|internal\s+|fileprivate\s+)*func\s+{e}\b"),
            ("variable", 2, rf"(?:^|\s)(?:let|var)\s+{e}\b"),
            ("param", 3, rf"[(,]\s*(?:[A-Za-z_][A-Za-z0-9_]*\s+)?{e}\s*:"),
        ]
    elif lang == "ruby":
        rules = [
            ("class", 1, rf"^\s*(?:class|module)\s+{e}\b"),
            ("function", 1, rf"^\s*def\s+(?:self\.)?{e}\b"),
            ("variable", 2, rf"^\s*{e}\s*=(?!=)"),
            ("param", 3, rf"^\s*def\s+[^(]+\([^)]*(?:[(,]\s*\*{{0,2}}{e}\b)"),
        ]
    elif lang == "php":
        rules = [
            ("class", 1, rf"(?:^|\s)(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+{e}\b"),
            ("function", 1, rf"(?:^|\s)function\s+&?\s*{e}\b"),
            ("variable", 2, rf"(?:^|\s)const\s+{e}\b"),
            ("variable", 2, rf"(?:^|\s)(?:public|private|protected|static|var|\s)*\${e}\s*(?:=|;)"),
            ("param", 3, rf"[(,]\s*(?:[A-Za-z_\\?][A-Za-z0-9_\\|]*\s+)?&?\${e}\b"),
        ]
    elif lang == "shell":
        rules = [
            ("function", 1, rf"^\s*(?:function\s+{e}\b|{e}\s*\(\s*\))"),
            ("variable", 2, rf"^\s*(?:export\s+|local\s+|readonly\s+|declare\s+(?:-[a-zA-Z]+\s+)?)?{e}="),
        ]
    elif lang == "sql":
        rules = [
            ("type", 1, rf"(?i)\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|VIEW|FUNCTION|PROCEDURE|INDEX|TYPE|TRIGGER)\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[A-Za-z0-9_`\"']+\.)?[`\"']?{e}[`\"']?\b"),
        ]
    else:
        rules = [
            ("definition", 2, rf"(?:^|\s)(?:def|class|function|func|struct|enum|interface|type|const|let|var)\s+{e}\b"),
        ]

    return [(kind, prio, re.compile(pat)) for kind, prio, pat in rules]


def find_symbol_definitions(
    root_dir: Path,
    proj_dir: Path,
    sym: str,
    current_file: str = "",
    current_line: int = 0,
    max_results: int = 30,
    timeout_sec: float = 2.5,
    qual: str = "",
) -> list[dict[str, Any]]:
    """Search `proj_dir` for symbol definitions across all supported high-level languages."""
    clean = sym.strip().lstrip("$")
    if not clean or not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$", clean):
        return []

    root_resolved = root_dir.resolve()
    proj_resolved = proj_dir.resolve()
    compiled_cache: dict[str, list[tuple[str, int, re.Pattern[str]]]] = {}
    matches: list[dict[str, Any]] = []
    deadline = time.monotonic() + timeout_sec

    for dirpath, dirnames, filenames in os.walk(proj_resolved):
        if time.monotonic() > deadline or len(matches) >= 120:
            break
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        cur = Path(dirpath)
        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext not in CODE_TEXT_EXTS:
                continue
            lang = _EXT_LANG.get(ext, "generic")
            rules = compiled_cache.get(lang)
            if rules is None:
                rules = _build_rules(lang, clean)
                compiled_cache[lang] = rules

            fpath = cur / fname
            try:
                if fpath.stat().st_size > 512 * 1024:
                    continue
                rel = fpath.relative_to(root_resolved).as_posix()
                with fpath.open("r", encoding="utf-8", errors="ignore") as f:
                    for lineno, raw_line in enumerate(f, start=1):
                        if clean not in raw_line:
                            continue
                        code_line = _strip_comment(raw_line, lang)
                        if clean not in code_line:
                            continue
                        for kind, prio, pat in rules:
                            if pat.search(code_line):
                                matches.append(
                                    {
                                        "path": rel,
                                        "name": fname,
                                        "line": lineno,
                                        "kind": kind,
                                        "preview": raw_line.strip()[:140],
                                        "_prio": prio,
                                        "_lang": lang,
                                    }
                                )
                                break
                        if len(matches) >= 120:
                            break
            except OSError:
                continue

    cur_lang = _EXT_LANG.get(Path(current_file).suffix.lower(), "generic") if current_file else "generic"

    def _sort_key(m: dict[str, Any]) -> tuple[int, int, int, int, str, int]:
        same_file = 0 if (current_file and m["path"] == current_file) else 1
        same_lang = 0 if (cur_lang != "generic" and m.get("_lang") == cur_lang) else 1
        # If in the same file and user clicked on current_line, prefer declarations above current_line
        if same_file == 0 and current_line > 0:
            if m["line"] <= current_line:
                dist_bucket = 0
                dist = current_line - m["line"]
            else:
                dist_bucket = 1
                dist = m["line"] - current_line
        else:
            dist_bucket = 0
            dist = m["line"]
        # Prefer headers (.h/.hpp) slightly over unrelated .c files when jumping across files
        header_bonus = 0 if m["name"].endswith((".h", ".hpp", ".hh", ".d.ts")) else 1
        return (same_file, same_lang, dist_bucket, m["_prio"] * 10 + header_bonus, m["path"], dist)

    matches.sort(key=_sort_key)
    results = [
        {k: v for k, v in m.items() if not k.startswith("_")}
        for m in matches[:max_results]
    ]
    if current_file and cur_lang != "generic":
            cur_fp = (root_resolved / current_file.lstrip("/")).resolve()
            if cur_fp != root_resolved and root_resolved not in cur_fp.parents:
                cur_fp = None
            builtin_match = find_builtin_definition(clean, cur_lang, qual=qual, current_file_path=cur_fp)
            if builtin_match:
                results.append(builtin_match)
    return results
