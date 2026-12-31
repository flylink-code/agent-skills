#!/usr/bin/env python3
"""Unit tests for general-app-rules checkers (positive/negative, exemptions, encodings, zero-write)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
UNIFIED_CLI = SKILL_DIR / "scripts" / "check_app_rules.py"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(UNIFIED_CLI), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


class TestGeneralAppRules(unittest.TestCase):
    def test_self_scan_tests_dir_does_not_misparse_string_exemptions(self) -> None:
        res = run_cli(str(SKILL_DIR / "tests"), "--profile", "python", "--format", "json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_python_checks_bom_pep263_bad_bytes_and_zero_pycache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Valid UTF-8 BOM and PEP 263 Latin-1
            (d / "bom.py").write_bytes(b"\xef\xbb\xbfx = 1\n")
            (d / "pep263.py").write_bytes(b"# -*- coding: latin-1 -*-\ns = '\xe9'\n")
            # Target module that would explode if ever imported!
            (d / "exploding.py").write_text("raise RuntimeError('MUST NEVER BE IMPORTED')\n", encoding="utf-8")

            app_py = d / "worker.py"
            app_py.write_text(
                "\n".join(
                    [
                        "import os, sqlite3, subprocess",
                        "from contextlib import closing",
                        "",
                        "def bad_ops():",
                        "    # String literal fake exemption must NOT hide next call:",
                        "    msg = '# app-rules: allow PY-PROC-001 reason: inside string'",
                        "    subprocess.run(['echo', msg])",
                        "    # Inline exemption applies ONLY to its own line, NOT next line:",
                        "    subprocess.run(['echo', 'one'])  # app-rules: allow PY-PROC-001 reason: first only",
                        "    subprocess.run(['echo', 'two'])",
                        "    subprocess.Popen(['sleep', '1'])",
                        "    try:",
                        "        os.write(1, b'x')",
                        "    except Exception:",
                        "        pass",
                        "    with sqlite3.connect(':memory:') as conn:",
                        "        conn.execute('SELECT 1')",
                        "",
                        "def cleanup_close():",
                        "    try:",
                        "        pass",
                        "    except Exception:",
                        "        pass",
                        "",
                        "def good_ops():",
                        "    subprocess.run(['echo', 'ok'], timeout=5)",
                        "    with closing(sqlite3.connect(':memory:')) as conn, conn:",
                        "        conn.execute('SELECT 1')",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (d / "test_prod_leak.py").write_text("from app.config import DATA_DIR\n", encoding="utf-8")

            res = run_cli(str(d), "--profile", "python", "--format", "json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            findings = json.loads(res.stdout)["checkers"][0]["findings"]
            rules = [f["rule"] for f in findings]
            self.assertEqual(rules.count("PY-PROC-001"), 2)  # string fake didn't hide + inline didn't bleed to line 2
            self.assertEqual(rules.count("PY-EXC-001"), 1)
            self.assertEqual(rules.count("PY-DB-001"), 1)
            self.assertEqual(rules.count("IO-WRITE-001"), 1)
            self.assertEqual(rules.count("PY-TEST-001"), 1)
            self.assertEqual(list(d.rglob("__pycache__")), [])
            self.assertEqual(list((SKILL_DIR / "scripts").rglob("__pycache__")), [])

            # Invalid UTF-8 byte triggers PY-SYNTAX-001 BLOCK (exit 1)
            (d / "bad_utf8.py").write_bytes(b'x = "\xff"\n')
            res_bad = run_cli(str(d), "--profile", "python", "--format", "json")
            self.assertEqual(res_bad.returncode, 1)
            self.assertIn("PY-SYNTAX-001", {f["rule"] for f in json.loads(res_bad.stdout)["checkers"][0]["findings"]})

    def test_stale_and_invalid_exemptions_block_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "stale.py").write_text("# app-rules: allow PY-PROC-001 reason: no longer used\nx = 1\n", encoding="utf-8")
            res = run_cli(str(d), "--profile", "python", "--format", "json")
            self.assertEqual(res.returncode, 1)
            self.assertEqual(json.loads(res.stdout)["checkers"][0]["findings"][0]["rule"], "APP-EXEMPT-STALE")

            (d / "stale.py").unlink()
            (d / "invalid.py").write_text("# app-rules: allow UNKNOWN-999 reason: nope\nx = 1\n", encoding="utf-8")
            res2 = run_cli(str(d), "--profile", "python", "--format", "json")
            self.assertEqual(res2.returncode, 1)
            self.assertEqual(json.loads(res2.stdout)["checkers"][0]["findings"][0]["rule"], "APP-EXEMPT-INVALID")

    def test_qt_cpp_compile_db_validation_conditional_cmake_and_multiline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Fake compile_commands.json (non-JSON README) must exit 2
            fake_db = d / "README.md"
            fake_db.write_text("# not json\n", encoding="utf-8")
            res_db = run_cli(str(d), "--profile", "qt-cpp", "--compile-commands", str(fake_db))
            self.assertEqual(res_db.returncode, 2)

            # Conditional if(FALSE) Qt5 link & variable link -> REVIEW (not BLOCK); unknown CMake exemption -> BLOCK
            (d / "CMakeLists.txt").write_text(
                "if(FALSE)\n"
                "    target_link_libraries(app PRIVATE Qt5::Widgets)\n"
                "endif()\n"
                "set(LEGACY_QT Qt5::Core)\n"
                "target_link_libraries(app PRIVATE ${LEGACY_QT})\n",
                encoding="utf-8",
            )
            (d / "ui.cpp").write_text(
                "#include <QTimer>\n"
                "void f() {\n"
                "    QTimer::singleShot(0,\n"
                "        [this]() { update(); });\n"
                "}\n",
                encoding="utf-8",
            )
            res = run_cli(str(d), "--profile", "qt-cpp", "--qt6-only", "--format", "json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            checker = json.loads(res.stdout)["checkers"][0]
            self.assertEqual(checker["analysis_mode"], "heuristic-text")
            rules = [f["rule"] for f in checker["findings"]]
            self.assertEqual(rules.count("QT-LINK-001"), 2)  # both REVIEW, 0 BLOCK
            self.assertEqual(rules.count("QT-TIMER-001"), 1)  # multiline singleShot caught

            # Unconditional Core5Compat link -> BLOCK (exit 1)
            (d / "CMakeLists.txt").write_text("target_link_libraries(app PRIVATE Qt6::Core5Compat)\n", encoding="utf-8")
            self.assertEqual(run_cli(str(d), "--profile", "qt-cpp", "--qt6-only").returncode, 1)

    def test_repo_gitattributes_override_and_python_lockfile_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Later rule overrides earlier *.txt eol=lf with x.txt eol=crlf
            (d / ".gitattributes").write_text("*.txt text eol=lf\nx.txt text eol=crlf\n", encoding="utf-8")
            (d / "x.txt").write_bytes(b"hello\r\n")
            (d / "y.txt").write_bytes(b"hello\n")
            # Unrelated JS package-lock.json must NOT silence Python requirements.txt OPS-DEPS-001
            (d / "frontend").mkdir()
            (d / "frontend" / "package-lock.json").write_text("{}\n", encoding="utf-8")
            (d / "backend").mkdir()
            (d / "backend" / "requirements.txt").write_bytes(b"fastapi>=0.110.0\n")

            res = run_cli(str(d), "--profile", "repo", "--format", "json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            rules = [f["rule"] for f in json.loads(res.stdout)["checkers"][0]["findings"]]
            self.assertNotIn("REPO-EOL-001", rules)
            self.assertEqual(rules.count("OPS-DEPS-001"), 1)

    def test_zero_files_returns_na_and_missing_target_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "README.md").write_text("# doc\n", encoding="utf-8")
            res_na = run_cli(str(d), "--profile", "python", "--format", "json")
            self.assertEqual(res_na.returncode, 0)
            self.assertEqual(json.loads(res_na.stdout)["status"], "N/A")
        self.assertEqual(run_cli("/nonexistent/path/xyz123", "--profile", "all").returncode, 2)

    def test_v2_multiline_str_exemption_compile_db_types_cmake_comments_and_subproj_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # R5: Multiline string closing-line inline exemption must NOT bleed to next line!
            py_f = d / "ml.py"
            py_f.write_text(
                'x = """hello\n'
                'world"""  # app-rules: allow PY-PROC-001 reason: on closing line\n'
                "import subprocess\n"
                "subprocess.run([])\n",
                encoding="utf-8",
            )
            res_ml = run_cli(str(py_f), "--profile", "python", "--format", "json")
            self.assertEqual(res_ml.returncode, 1)  # stale exemption on closing line is BLOCK
            rules = [f["rule"] for f in json.loads(res_ml.stdout)["checkers"][0]["findings"]]
            self.assertIn("APP-EXEMPT-STALE", rules)
            self.assertIn("PY-PROC-001", rules)

            # R6: compile_commands.json with wrong field types exits 2
            bad_db = d / "compile_commands.json"
            bad_db.write_text('[{"file": null, "directory": [], "arguments": 42}]', encoding="utf-8")
            self.assertEqual(run_cli(str(d), "--profile", "qt-cpp", "--compile-commands", str(bad_db)).returncode, 2)

            # R7 + R12: CMake message string, #[[ ]] block comment, genex, multiline set, and C++14 1'000
            qt_d = d / "qt_case"
            qt_d.mkdir()
            (qt_d / "CMakeLists.txt").write_text(
                'message("target_link_libraries(app PRIVATE Qt5::Core)")\n'
                "#[[ target_link_libraries(app PRIVATE Qt5::Core) ]]\n"
                "target_link_libraries(app PRIVATE $<0:Qt5::Core>)\n"
                "set(MY_LIBS\n"
                "    Qt5::Core\n"
                ")\n"
                "target_link_libraries(app PRIVATE ${MY_LIBS})\n",
                encoding="utf-8",
            )
            (qt_d / "sep.cpp").write_text(
                "auto n = 1'000;\n"
                "auto c = Qt::BlockingQueuedConnection;\n",
                encoding="utf-8",
            )
            res_qt = run_cli(str(qt_d), "--profile", "qt-cpp", "--qt6-only", "--format", "json")
            self.assertEqual(res_qt.returncode, 0, res_qt.stdout + res_qt.stderr)  # 0 BLOCK!
            qt_rules = [f["rule"] for f in json.loads(res_qt.stdout)["checkers"][0]["findings"]]
            self.assertEqual(qt_rules.count("QT-LINK-001"), 2)  # genex + multiline var, both REVIEW
            self.assertEqual(qt_rules.count("QT-CONC-001"), 1)  # 1'000 did not swallow BlockingQueuedConnection

            # R14: Root uv.lock must NOT silence independent tool/ subproject with own pyproject.toml
            sub_d = d / "ws"
            (sub_d / "tool").mkdir(parents=True)
            (sub_d / "uv.lock").write_bytes(b"version = 1\n")
            (sub_d / "tool" / "pyproject.toml").write_bytes(b'[project]\nname = "tool"\n')
            (sub_d / "tool" / "requirements.txt").write_bytes(b"foo>=1.0\n")
            res_sub = run_cli(str(sub_d), "--profile", "repo", "--format", "json")
            self.assertEqual(res_sub.returncode, 0)
            self.assertIn("OPS-DEPS-001", [f["rule"] for f in json.loads(res_sub.stdout)["checkers"][0]["findings"]])

            # v3 P2-01: mixed valid command + invalid arguments (or vice versa) must exit 2
            for idx_db, content in enumerate(
                [
                    '[{"file": "b.cpp", "directory": ".", "command": "c++ b.cpp", "arguments": 42}]',
                    '[{"file": "b.cpp", "directory": ".", "command": 42, "arguments": ["c++", "b.cpp"]}]',
                ]
            ):
                db_p = d / f"mixed_{idx_db}.json"
                db_p.write_text(content, encoding="utf-8")
                self.assertEqual(run_cli(str(qt_d), "--profile", "qt-cpp", "--compile-commands", str(db_p)).returncode, 2)

            # v3 P1-04 + P2-02: debug/function/Qt5::${MOD} -> REVIEW (not BLOCK); L' '/u8R"tag(...)tag" preserve check
            qt_v3 = d / "qt_v3"
            qt_v3.mkdir()
            (qt_v3 / "CMakeLists.txt").write_text(
                "target_link_libraries(app PRIVATE debug Qt5::Core)\n"
                "target_link_libraries(app PRIVATE Qt5::${MOD})\n"
                "function(unused)\n"
                "    target_link_libraries(app PRIVATE Qt5::Core)\n"
                "endfunction()\n",
                encoding="utf-8",
            )
            (qt_v3 / "pref.cpp").write_text(
                "auto a = L' ';\n"
                "auto b = u'!';\n"
                'auto s = u8R"tag(x" y)tag";\n'
                "auto c = Qt::BlockingQueuedConnection;\n",
                encoding="utf-8",
            )
            res_v3 = run_cli(str(qt_v3), "--profile", "qt-cpp", "--qt6-only", "--format", "json")
            self.assertEqual(res_v3.returncode, 0, res_v3.stdout + res_v3.stderr)
            v3_rules = [f["rule"] for f in json.loads(res_v3.stdout)["checkers"][0]["findings"]]
            self.assertEqual(v3_rules.count("QT-LINK-001"), 3)
            self.assertEqual(v3_rules.count("QT-CONC-001"), 1)

            # v4/v5 P1-04 + P2-01: CMake unquoted list expansion, single-item debug qualifier, $ENV/$CACHE indirect vars, while(FALSE)
            qt_v4_rev = d / "qt_v4_rev"
            qt_v4_rev.mkdir()
            (qt_v4_rev / "CMakeLists.txt").write_text(
                "set(L_CACHE Qt5::Core CACHE STRING \"\")\n"
                "set(ENV{L_ENV} Qt5::Core)\n"
                "target_link_libraries(app PRIVATE debug;Qt5::Core)\n"
                "target_link_libraries(app PRIVATE Qt5::$ENV{MOD})\n"
                "target_link_libraries(app PRIVATE Qt5::$CACHE{MOD})\n"
                "target_link_libraries(app PRIVATE $CACHE{L_CACHE})\n"
                "target_link_libraries(app PRIVATE $ENV{L_ENV})\n"
                "while(FALSE)\n"
                "    target_link_libraries(app PRIVATE Qt5::Core)\n"
                "endwhile()\n",
                encoding="utf-8",
            )
            res_v4_rev = run_cli(str(qt_v4_rev), "--profile", "qt-cpp", "--qt6-only", "--format", "json")
            self.assertEqual(res_v4_rev.returncode, 0, res_v4_rev.stdout + res_v4_rev.stderr)
            rev_findings = json.loads(res_v4_rev.stdout)["checkers"][0]["findings"]
            self.assertEqual(len(rev_findings), 6)
            self.assertTrue(all(f["level"] == "REVIEW" for f in rev_findings))

            # Unconditional Qt5::Core after debug Qt6::Core;Qt5::Core AND single semicolon-arg target_link_libraries(app;PRIVATE;Qt5::Core) MUST BLOCK
            qt_v4_blk = d / "qt_v4_blk"
            qt_v4_blk.mkdir()
            (qt_v4_blk / "CMakeLists.txt").write_text(
                "target_link_libraries(app PRIVATE debug Qt6::Core;Qt5::Core)\n"
                "target_link_libraries(app;PRIVATE;Qt5::Core)\n",
                encoding="utf-8",
            )
            res_v4_blk = run_cli(str(qt_v4_blk), "--profile", "qt-cpp", "--qt6-only", "--format", "json")
            self.assertEqual(res_v4_blk.returncode, 1, res_v4_blk.stdout)
            blk_findings = json.loads(res_v4_blk.stdout)["checkers"][0]["findings"]
            self.assertEqual(
                [(f["rule"], f["level"]) for f in blk_findings],
                [("QT-LINK-001", "BLOCK"), ("QT-LINK-001", "BLOCK")],
            )

            # v4/v5 P2-02: Punctuation raw string delimiters, hex float digit sep, and identifier-minus-number (code-1'000)
            for idx_q, prefix_line in enumerate(
                (
                    'auto s = u8R"a-b(x"y)a-b";',
                    'auto s = LR"!(x"y)!";',
                    "auto n = 0x1p1'0;",
                    "auto n = 0x1.fp-1'0;",
                    "int code = 0; auto n = code-1'000;",
                    "int code = 0; auto n = code+0x1.fp-1'0;",
                )
            ):
                qt_lit = d / f"qt_lit_{idx_q}"
                qt_lit.mkdir()
                (qt_lit / "a.cpp").write_text(f"{prefix_line}\nauto c = Qt::BlockingQueuedConnection;\n", encoding="utf-8")
                r_lit = run_cli(str(qt_lit), "--profile", "qt-cpp", "--format", "json")
                self.assertEqual(r_lit.returncode, 0)
                lit_rules = [f["rule"] for f in json.loads(r_lit.stdout)["checkers"][0]["findings"]]
                self.assertEqual(lit_rules, ["QT-CONC-001"], f"failed for {prefix_line}")


if __name__ == "__main__":
    unittest.main()
