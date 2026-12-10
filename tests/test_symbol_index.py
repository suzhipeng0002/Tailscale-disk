"""Comprehensive unit tests for multi-language symbol definition jumping."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from symbol_index import find_symbol_definitions  # noqa: E402


class TestSymbolIndexAllLanguages(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        p = self.proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def _find(self, sym: str, current_file: str = "", current_line: int = 0) -> list[dict]:
        return find_symbol_definitions(
            self.proj, self.proj, sym, current_file=current_file, current_line=current_line
        )

    def test_python(self) -> None:
        self._write(
            "app.py",
            "\n".join(
                [
                    "# def fake_py(): pass",
                    "MAX_RETRY = 3",
                    "class StorageNode:",
                    "    async def fetch_data(self, node_id: str):",
                    "        total_count: int = 0",
                    "        for item_val in []:",
                    "            pass",
                    "        return total_count",
                ]
            ),
        )
        self.assertEqual(self._find("fake_py"), [])
        self.assertEqual(self._find("MAX_RETRY")[0]["line"], 2)
        self.assertEqual(self._find("StorageNode")[0]["kind"], "class")
        self.assertEqual(self._find("fetch_data")[0]["kind"], "function")
        self.assertEqual(self._find("node_id")[0]["kind"], "param")
        self.assertEqual(self._find("total_count")[0]["line"], 5)
        self.assertEqual(self._find("item_val")[0]["line"], 6)

    def test_js_and_ts(self) -> None:
        self._write(
            "service.ts",
            "\n".join(
                [
                    "// const fakeJs = 1;",
                    "export interface DiskInfo { id: string; }",
                    "export type RootId = string;",
                    "export class DriveClient {",
                    "  async loadFiles(rootId: RootId) {",
                    "    const { totalSize } = { totalSize: 0 };",
                    "    return totalSize;",
                    "  }",
                    "}",
                    "export const formatBytes = (num: number) => `${num}B`;",
                    "export function helperFn(flag: boolean) { return flag; }",
                ]
            ),
        )
        self.assertEqual(self._find("fakeJs"), [])
        self.assertEqual(self._find("DiskInfo")[0]["kind"], "class")
        self.assertEqual(self._find("RootId")[0]["kind"], "class")
        self.assertEqual(self._find("DriveClient")[0]["kind"], "class")
        self.assertEqual(self._find("loadFiles")[0]["kind"], "method")
        self.assertEqual(self._find("totalSize")[0]["line"], 6)
        self.assertEqual(self._find("formatBytes")[0]["kind"], "function")
        self.assertEqual(self._find("helperFn")[0]["kind"], "function")
        self.assertEqual(self._find("flag")[0]["kind"], "param")

    def test_c_and_cpp_and_proximity(self) -> None:
        self._write(
            "fp.h",
            "\n".join(
                [
                    "#define HIDDEN_BIT (1ULL << 52)",
                    "typedef struct {",
                    "    uint64_t frac;",
                    "    int exp;",
                    "} Fp;",
                ]
            ),
        )
        self._write(
            "fp.c",
            "\n".join(
                [
                    "// Fp fp;",
                    "static Fp build_fp(double d) {",
                    "    uint64_t bits = get_dbits(d);",
                    "    Fp fp;",
                    "    int shift = 64 - 52 - 1, extra = 0;",
                    "    fp.frac = bits;",
                    "    return fp;",
                    "}",
                    "static void normalize(Fp *fp) {",
                    "    fp->exp--;",
                    "}",
                ]
            ),
        )
        self._write(
            "vec.cpp",
            "\n".join(
                [
                    "using ByteVec = std::vector<uint8_t>;",
                    "void Buffer::flush_all(size_t count) {}",
                ]
            ),
        )
        self.assertEqual(self._find("HIDDEN_BIT")[0]["kind"], "macro")
        self.assertEqual(self._find("Fp")[0]["path"], "fp.h")
        self.assertEqual(self._find("build_fp")[0]["kind"], "function")
        self.assertEqual(self._find("bits")[0]["line"], 3)
        self.assertEqual(self._find("extra")[0]["line"], 5)
        self.assertEqual(self._find("ByteVec")[0]["kind"], "type")
        self.assertEqual(self._find("flush_all")[0]["kind"], "function")

        # Clicking `fp` on line 7 (`return fp;`) must rank line 4 (`Fp fp;`) first and never match line 1 or line 7
        fp_matches = self._find("fp", current_file="fp.c", current_line=7)
        lines = [m["line"] for m in fp_matches]
        self.assertEqual(lines[0], 4)
        self.assertIn(9, lines)
        self.assertNotIn(1, lines)
        self.assertNotIn(7, lines)

    def test_java_csharp_kotlin(self) -> None:
        self._write(
            "Main.java",
            "\n".join(
                [
                    "public class FileController {",
                    "    private final List<String> roots = new ArrayList<>();",
                    "    public String resolvePath(String rawPath) {",
                    "        int depth = 0;",
                    "        return rawPath;",
                    "    }",
                    "}",
                ]
            ),
        )
        self._write(
            "Model.cs",
            "\n".join(
                [
                    "public record DriveItem(string Name);",
                    "public class Scanner {",
                    "    public void ScanAll(string targetDir) {",
                    "        var count = 10;",
                    "    }",
                    "}",
                ]
            ),
        )
        self._write(
            "Repo.kt",
            "\n".join(
                [
                    "data class NodeInfo(val hostName: String)",
                    "suspend fun syncNodes(timeoutMs: Long) {",
                    "    val retryLimit = 5",
                    "}",
                ]
            ),
        )
        self.assertEqual(self._find("FileController")[0]["kind"], "class")
        self.assertEqual(self._find("roots")[0]["kind"], "variable")
        self.assertEqual(self._find("resolvePath")[0]["kind"], "function")
        self.assertEqual(self._find("depth")[0]["line"], 4)
        self.assertEqual(self._find("DriveItem")[0]["kind"], "class")
        self.assertEqual(self._find("ScanAll")[0]["kind"], "function")
        self.assertEqual(self._find("count")[0]["line"], 4)
        self.assertEqual(self._find("NodeInfo")[0]["kind"], "class")
        self.assertEqual(self._find("syncNodes")[0]["kind"], "function")
        self.assertEqual(self._find("retryLimit")[0]["kind"], "variable")
        self.assertEqual(self._find("timeoutMs")[0]["kind"], "param")

    def test_go_rust_swift(self) -> None:
        self._write(
            "server.go",
            "\n".join(
                [
                    "type DiskPool struct { Total int64 }",
                    "func (p *DiskPool) CalcFree(used int64) int64 {",
                    "    freeBytes := p.Total - used",
                    "    return freeBytes",
                    "}",
                ]
            ),
        )
        self._write(
            "lib.rs",
            "\n".join(
                [
                    "pub struct ChunkReader { size: usize }",
                    "macro_rules! log_err { () => {}; }",
                    "pub async fn read_chunk(offset: u64) {",
                    "    let mut buf_len = 0;",
                    "}",
                ]
            ),
        )
        self._write(
            "App.swift",
            "\n".join(
                [
                    "final class StatusBarController {",
                    "    var isOnline = true",
                    "    func refresh(force reloadAll: Bool) {}",
                    "}",
                ]
            ),
        )
        self.assertEqual(self._find("DiskPool")[0]["kind"], "type")
        self.assertEqual(self._find("CalcFree")[0]["kind"], "function")
        self.assertEqual(self._find("freeBytes")[0]["kind"], "variable")
        self.assertEqual(self._find("ChunkReader")[0]["kind"], "type")
        self.assertEqual(self._find("log_err")[0]["kind"], "macro")
        self.assertEqual(self._find("read_chunk")[0]["kind"], "function")
        self.assertEqual(self._find("buf_len")[0]["kind"], "variable")
        self.assertEqual(self._find("StatusBarController")[0]["kind"], "type")
        self.assertEqual(self._find("isOnline")[0]["kind"], "variable")
        self.assertEqual(self._find("refresh")[0]["kind"], "function")
        self.assertEqual(self._find("reloadAll")[0]["kind"], "param")

    def test_ruby_php_shell_sql(self) -> None:
        self._write(
            "worker.rb",
            "\n".join(
                [
                    "module TailDrive",
                    "  def self.run_sync(job_id)",
                    "    status_flag = :ok",
                    "  end",
                    "end",
                ]
            ),
        )
        self._write(
            "index.php",
            "\n".join(
                [
                    "class MediaController {",
                    "    public function streamVideo($videoPath) {",
                    "        $chunkSize = 4096;",
                    "    }",
                    "}",
                ]
            ),
        )
        self._write(
            "deploy.sh",
            "\n".join(
                [
                    "export APP_PORT=8765",
                    "start_daemon() {",
                    "  local pid_file=/tmp/td.pid",
                    "}",
                ]
            ),
        )
        self._write(
            "schema.sql",
            "CREATE TABLE IF NOT EXISTS drive_audit_log (id INT PRIMARY KEY);\n",
        )
        self.assertEqual(self._find("TailDrive")[0]["kind"], "class")
        self.assertEqual(self._find("run_sync")[0]["kind"], "function")
        self.assertEqual(self._find("status_flag")[0]["kind"], "variable")
        self.assertEqual(self._find("MediaController")[0]["kind"], "class")
        self.assertEqual(self._find("streamVideo")[0]["kind"], "function")
        self.assertEqual(self._find("chunkSize")[0]["kind"], "variable")
        self.assertEqual(self._find("videoPath")[0]["kind"], "param")
        self.assertEqual(self._find("APP_PORT")[0]["kind"], "variable")
        self.assertEqual(self._find("start_daemon")[0]["kind"], "function")
        self.assertEqual(self._find("pid_file")[0]["kind"], "variable")
        self.assertEqual(self._find("drive_audit_log")[0]["kind"], "type")

    def test_builtin_commands_across_languages(self) -> None:
        self._write("demo.py", "def custom_len(): pass\nprint(len([1, 2]))\n")
        self._write("demo.js", "async function go() { return await fetch('/api'); }\n")
        self._write("demo.c", "int main() { void *p = malloc(16); free(p); return 0; }\n")
        self._write("demo.go", "func main() { m := make(map[string]int); defer close(ch) }\n")
        self._write("demo.rs", "fn main() { println!(\"hi\"); let x: Option<i32> = Some(1); }\n")
        self._write("demo.sh", "export FOO=1\ngrep -rn foo .\n")
        self._write("demo.sql", "select count(*) from users;\n")

        # Python dynamic builtin + keyword
        m_print = self._find("print", current_file="demo.py")
        self.assertEqual(m_print[0]["kind"], "builtin")
        self.assertIn("def print", m_print[0]["builtin"]["stub"])
        m_async = self._find("async", current_file="demo.py")
        self.assertEqual(m_async[0]["kind"], "builtin")

        # JS / C / Go / Rust / Shell / SQL builtins
        for sym, fname in [
            ("fetch", "demo.js"),
            ("Promise", "demo.js"),
            ("malloc", "demo.c"),
            ("sizeof", "demo.c"),
            ("make", "demo.go"),
            ("defer", "demo.go"),
            ("println", "demo.rs"),
            ("Option", "demo.rs"),
            ("grep", "demo.sh"),
            ("export", "demo.sh"),
            ("select", "demo.sql"),
            ("count", "demo.sql"),
        ]:
            res = self._find(sym, current_file=fname)
            self.assertTrue(res, f"expected builtin match for {sym} in {fname}")
            self.assertEqual(res[-1]["kind"], "builtin")
            self.assertTrue(res[-1]["path"].startswith("@builtin/"))
            self.assertIn("stub", res[-1]["builtin"])

        # User-defined symbol still ranks ahead of builtin when shadowed
        self._write("shadow.py", "def open(path):\n    return path\n")
        m_open = self._find("open", current_file="shadow.py")
        self.assertGreaterEqual(len(m_open), 2)
        self.assertEqual(m_open[0]["kind"], "function")
        self.assertEqual(m_open[0]["name"], "shadow.py")
        self.assertEqual(m_open[-1]["kind"], "builtin")

        # Python qualified stdlib member (e.g. time.monotonic, os.path.join, aliased ET.fromstring, from-import)
        self._write(
            "stdlib_demo.py",
            "import time\nimport xml.etree.ElementTree as ET\nfrom http import HTTPStatus\nt = time.monotonic()\n",
        )
        m_mono = find_symbol_definitions(
            self.proj, self.proj, "monotonic", current_file="stdlib_demo.py", qual="time.monotonic"
        )
        self.assertEqual(m_mono[0]["kind"], "builtin")
        self.assertIn("time.monotonic", m_mono[0]["builtin"]["stub"])
        m_et = find_symbol_definitions(
            self.proj, self.proj, "fromstring", current_file="stdlib_demo.py", qual="ET.fromstring"
        )
        self.assertEqual(m_et[0]["kind"], "builtin")
        self.assertIn("xml.etree.ElementTree.fromstring", m_et[0]["builtin"]["stub"])
        m_http = self._find("HTTPStatus", current_file="stdlib_demo.py")
        self.assertEqual(m_http[0]["kind"], "builtin")
        self.assertIn("http.HTTPStatus", m_http[0]["builtin"]["stub"])

        # Python built-in type methods on local variables (e.g. os_name.lower(), items.append())
        m_lower = find_symbol_definitions(
            self.proj, self.proj, "lower", current_file="stdlib_demo.py", qual="os_name.lower"
        )
        self.assertEqual(m_lower[0]["kind"], "builtin")
        self.assertIn("str.lower", m_lower[0]["builtin"]["stub"])
        m_append = find_symbol_definitions(
            self.proj, self.proj, "append", current_file="stdlib_demo.py", qual="items.append"
        )
        self.assertEqual(m_append[0]["kind"], "builtin")
        self.assertIn("list.append", m_append[0]["builtin"]["stub"])
        m_js_low = find_symbol_definitions(
            self.proj, self.proj, "toLowerCase", current_file="demo.js", qual="name.toLowerCase"
        )
        self.assertEqual(m_js_low[0]["kind"], "builtin")

        # :: / ?. qualifiers, io/datetime/Popen methods, and polyglot same-language preference
        m_io = find_symbol_definitions(self.proj, self.proj, "isoformat", current_file="stdlib_demo.py", qual="dt.isoformat")
        self.assertEqual(m_io[0]["kind"], "builtin")
        self.assertIn("datetime.isoformat", m_io[0]["builtin"]["stub"])

        m_opt = find_symbol_definitions(self.proj, self.proj, "is_some", current_file="demo.rs", qual="Option::is_some")
        self.assertEqual(m_opt[0]["kind"], "builtin")

        m_js_opt = find_symbol_definitions(self.proj, self.proj, "includes", current_file="demo.js", qual="arr?.includes")
        self.assertEqual(m_js_opt[0]["kind"], "builtin")

        self._write("a_js.js", "function sharedHelper() {}\n")
        self._write("z_py.py", "def sharedHelper():\n    pass\n")
        m_poly = self._find("sharedHelper", current_file="demo.py")
        self.assertEqual(m_poly[0]["name"], "z_py.py")


if __name__ == "__main__":
    unittest.main()
