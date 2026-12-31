#!/usr/bin/env python3
"""Unit tests for embedded-linux-rules deterministic scripts."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_CLI = SKILL_DIR / "scripts" / "check_linux_scripts.py"
UNITS_CLI = SKILL_DIR / "scripts" / "check_linux_units.py"
REPO_CLI = SKILL_DIR / "scripts" / "check_linux_repo.py"


def run_py(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


class TestLinuxScriptsChecker(unittest.TestCase):
    def test_shell_quotes_comments_heredoc_extensionless_and_python_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Good: quoted literal '*', comment containing fake glob, heredoc, UTF-8 BOM python
            good = d / "good_script"  # extensionless with shebang
            good.write_bytes(
                b"#!/bin/sh\n"
                b"set -eu\n"
                b'if [ "$x" = "*" ]; then echo ok; fi # [ "$x" = a* ]\n'
                b"cat <<EOF\n"
                b"exec 201>&- 2>/dev/null\n"
                b"EOF\n"
            )
            bom_py = d / "bom.py"
            bom_py.write_bytes(b"\xef\xbb\xbfx = 1\n")

            res_ok = run_py(SCRIPTS_CLI, str(d), "--format", "json")
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)
            self.assertEqual(json.loads(res_ok.stdout)["files_scanned"], 2)

            # Bad: invalid UTF-8 python byte, string fake exemption doesn't hide exec bug, comment mountpoint doesn't hide rm -rf
            bad_py = d / "bad_enc.py"
            bad_py.write_bytes(b'x = "\xff"\n')
            bad_sh = d / "bad.sh"
            bad_sh.write_bytes(
                b"#!/usr/bin/env bash\n"
                b"# mountpoint mentioned only in comment\n"
                b'echo "# linux-rules: allow LINUX-SH-EXEC-STDERR-001 reason: fake in string"\n'
                b"exec 201>&- 2>/dev/null\n"
                b"rm -rf /mnt/rootfs\n"
            )
            res_bad = run_py(SCRIPTS_CLI, str(d), "--format", "json")
            self.assertEqual(res_bad.returncode, 1)
            rules = {f["rule"] for f in json.loads(res_bad.stdout)["findings"]}
            self.assertIn("LINUX-PY-SYNTAX-001", rules)
            self.assertIn("LINUX-SH-EXEC-STDERR-001", rules)
            self.assertIn("LINUX-SH-RM-MOUNT-001", rules)

            # Docs-only dir -> N/A
            docs = d / "docs"
            docs.mkdir()
            (docs / "README.md").write_text("# doc\n", encoding="utf-8")
            self.assertEqual(json.loads(run_py(SCRIPTS_CLI, str(docs), "--format", "json").stdout)["status"], "N/A")


class TestLinuxUnitsChecker(unittest.TestCase):
    def test_cross_dir_dropin_startlimit_zero_and_tmpfiles_modifiers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Base unit in usr/lib, drop-in in etc (cross-directory!)
            (d / "usr" / "lib" / "systemd" / "system").mkdir(parents=True)
            (d / "etc" / "systemd" / "system" / "a.service.d").mkdir(parents=True)
            (d / "usr" / "lib" / "systemd" / "system" / "a.service").write_text(
                "[Unit]\nStartLimitIntervalSec=0\nStartLimitBurst=5\n"
                "[Service]\nExecStartPre=/bin/first\nExecStart=/bin/app\n",
                encoding="utf-8",
            )
            (d / "etc" / "systemd" / "system" / "a.service.d" / "10.conf").write_text(
                "[Service]\nExecStartPre=/bin/second\nRestart=always\n",
                encoding="utf-8",
            )
            # tmpfiles: `e /tmp - - - 10d` should PASS, `d! /run/lock 0777 root app -` should BLOCK
            (d / "etc" / "tmpfiles.d").mkdir(parents=True)
            (d / "etc" / "tmpfiles.d" / "clean.conf").write_text("e /tmp - - - 10d\n", encoding="utf-8")
            (d / "etc" / "tmpfiles.d" / "bad.conf").write_text("d! /run/lock 0777 root app -\n", encoding="utf-8")

            res = run_py(UNITS_CLI, str(d), "--format", "json")
            self.assertEqual(res.returncode, 1, res.stderr)
            findings = json.loads(res.stdout)["findings"]
            rules = [f["rule"] for f in findings]
            self.assertEqual(rules.count("LINUX-TMPFILES-001"), 1)
            self.assertIn("LINUX-UNIT-DROPIN-001", rules)
            self.assertIn("LINUX-UNIT-LIMIT-001", rules)


class TestLinuxRepoChecker(unittest.TestCase):
    def test_empty_require_path_strict_whitelist_nan_and_patch_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Legitimate patches/u-boot/ must NOT trigger full SDK BLOCK
            (d / "patches" / "u-boot").mkdir(parents=True)
            (d / "patches" / "u-boot" / "0001-fix.patch").write_text("diff\n", encoding="utf-8")
            res_patch = run_py(REPO_CLI, str(d), "--format", "json")
            self.assertEqual(res_patch.returncode, 0, res_patch.stdout + res_patch.stderr)

            # Empty --require-path SDK= must return BLOCKED (exit 2), NOT cwd PASS
            res_empty = run_py(REPO_CLI, str(d), "--require-path", "SDK=", "--format", "json")
            self.assertEqual(res_empty.returncode, 2)
            self.assertEqual(json.loads(res_empty.stdout)["status"], "BLOCKED")

            # Whitelist missing sha256 or empty sha256 -> exit 2 ERROR
            (d / "vendor.img").write_bytes(b"blob")
            bad_wl1 = d / "wl1.json"
            bad_wl1.write_text('[{"path": "vendor.img"}]', encoding="utf-8")
            self.assertEqual(run_py(REPO_CLI, str(d), "--whitelist", str(bad_wl1)).returncode, 2)
            bad_wl2 = d / "wl2.json"
            bad_wl2.write_text('{"vendor.img": ""}', encoding="utf-8")
            self.assertEqual(run_py(REPO_CLI, str(d), "--whitelist", str(bad_wl2)).returncode, 2)

            # Valid 64-hex SHA passes
            good_wl = d / "wl_ok.json"
            good_wl.write_text(
                json.dumps({"vendor.img": hashlib.sha256(b"blob").hexdigest()}),
                encoding="utf-8",
            )
            self.assertEqual(run_py(REPO_CLI, str(d), "--whitelist", str(good_wl)).returncode, 0)

            # --max-binary-mb nan or 1e308 -> exit 2 cleanly (no traceback)
            for bad_mb in ("nan", "1e308"):
                res_bad = run_py(REPO_CLI, str(d), "--max-binary-mb", bad_mb)
                self.assertEqual(res_bad.returncode, 2)
                self.assertNotIn("Traceback", res_bad.stderr)

            # Duplicate JSON object keys and path:null rejected with exit 2
            dup_wl = d / "dup.json"
            h_hex = hashlib.sha256(b"blob").hexdigest()
            dup_wl.write_text(f'{{"vendor.img": "{h_hex}", "vendor.img": "{h_hex}"}}', encoding="utf-8")
            self.assertEqual(run_py(REPO_CLI, str(d), "--whitelist", str(dup_wl)).returncode, 2)
            null_wl = d / "null.json"
            null_wl.write_text(f'[{{"path": null, "sha256": "{h_hex}"}}]', encoding="utf-8")
            self.assertEqual(run_py(REPO_CLI, str(d), "--whitelist", str(null_wl)).returncode, 2)

    def test_v2_shell_herestring_quoted_heredoc_multiline_and_systemd_alias_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            sh = d / "edge.sh"
            sh.write_bytes(
                b"#!/usr/bin/env bash\n"
                b'echo "<<EOF"\n'
                b"cat <<<foo\n"
                b'echo "[ x = a* ]"\n'
                b'echo "mountpoint"\n'
                b'echo "some\n'
                b'# linux-rules: allow LINUX-SH-EXEC-STDERR-001 reason: inside multiline string"\n'
                b"exec 201>&- 2>/dev/null\n"
                b"rm -rf /mnt/rootfs\n"
            )
            res = run_py(SCRIPTS_CLI, str(d), "--format", "json")
            self.assertEqual(res.returncode, 1)
            rules = [f["rule"] for f in json.loads(res.stdout)["findings"]]
            self.assertIn("LINUX-SH-EXEC-STDERR-001", rules)
            self.assertIn("LINUX-SH-RM-MOUNT-001", rules)
            self.assertNotIn("LINUX-SH-GLOB-001", rules)  # quoted echo "[ x = a* ]" must NOT block

            # R9: Old StartLimitInterval=10 overridden by drop-in StartLimitIntervalSec=0 must trigger REVIEW
            (d / "usr" / "lib" / "systemd" / "system").mkdir(parents=True)
            (d / "etc" / "systemd" / "system" / "s.service.d").mkdir(parents=True)
            (d / "usr" / "lib" / "systemd" / "system" / "s.service").write_text(
                "[Unit]\nStartLimitInterval=10\nStartLimitBurst=5\n[Service]\nRestart=always\n",
                encoding="utf-8",
            )
            (d / "etc" / "systemd" / "system" / "s.service.d" / "10.conf").write_text(
                "[Unit]\nStartLimitIntervalSec=0\n",
                encoding="utf-8",
            )
            res_u = run_py(UNITS_CLI, str(d), "--format", "json")
            self.assertEqual(res_u.returncode, 0)
            self.assertIn("LINUX-UNIT-LIMIT-001", [f["rule"] for f in json.loads(res_u.stdout)["findings"]])

            # v3 P1-03 + v4 P1-02/P1-03: arithmetic shift, mixed quotes, nested cmdsub heredoc, '#' in delim, empty delim
            for name, body in (
                ("arith.sh", b"#!/bin/bash\nmask=$((1 << 3))\nexec 201>&- 2>/dev/null\n"),
                ("mixed_hd.sh", b'#!/bin/bash\ncat <<E"OF"\ntext\nEOF\nexec 201>&- 2>/dev/null\n'),
                ("nested_sub.sh", b'#!/bin/bash\necho "$(echo "<<EOF")"\nexec 201>&- 2>/dev/null\n'),
                ("cmdsub_hd.sh", b"#!/bin/bash\nx=$(cat <<EOF\npayload\nEOF\n)\nexec 201>&- 2>/dev/null\n"),
                ("dq_cmdsub_hd.sh", b'#!/bin/bash\nx="$(cat <<EOF\n[ x = a* ]\nEOF\n)"\nexec 201>&- 2>/dev/null\n'),
                ("hash_delim.sh", b"#!/bin/bash\ncat <<EOF#end\ntext\nEOF#end\nexec 201>&- 2>/dev/null\n"),
                ("cont_delim.sh", b"#!/bin/bash\ncat <<EO\\\nF\ntext\nEOF\nexec 201>&- 2>/dev/null\n"),
                ("cont_end.sh", b"#!/bin/bash\ncat <<EOF\nEO\\\nF\nexec 201>&- 2>/dev/null\n"),
                ("cont_indent_delim.sh", b"#!/bin/bash\ncat <<\\\n    EOF\ntext\nEOF\nexec 201>&- 2>/dev/null\n"),
                ("cont_tab_end.sh", b"#!/bin/bash\ncat <<-EOF\n\\\n\tEOF\nexec 201>&- 2>/dev/null\n"),
                ("inline_cmdsub_exec.sh", b'#!/bin/bash\nx="$(exec 201>&- 2>/dev/null; echo ok)"\n'),
            ):
                p = d / name
                p.write_bytes(body)
                r = run_py(SCRIPTS_CLI, str(p), "--format", "json")
                self.assertEqual(r.returncode, 1, f"{name}: {r.stdout}")
                rules_i = [f["rule"] for f in json.loads(r.stdout)["findings"]]
                self.assertEqual(rules_i, ["LINUX-SH-EXEC-STDERR-001"], f"{name}: {rules_i}")

            # v5/v6 P1-02/P1-03/P1-04: real command in "$(...)", chained [ ] || [ ], partial-quote "$prefix"*, unquoted heredoc $(...)
            for name, body in (
                ("dq_after_hd.sh", b'#!/bin/bash\nx="$(cat <<EOF\ntext\nEOF\n[ x = a* ]\n)"\n'),
                ("chained_bracket.sh", b'#!/bin/bash\n[ "$x" = ok ] || [ "$x" = a* ]\n'),
                ("compound_bracket.sh", b'#!/bin/bash\n[ "$x" = a* -a "$y" = ok ]\n'),
                ("partial_quote_glob.sh", b'#!/bin/bash\n[ "$x" = "$prefix"* ]\n'),
                ("mid_quote_glob.sh", b'#!/bin/bash\n[ "$x" = "$a"*"$b" ]\n'),
                ("hd_unquoted_cmdsub.sh", b"#!/bin/bash\ncat <<EOF\n$([ x = a* ])\nEOF\n"),
                ("hd_multiline_cmdsub.sh", b"#!/bin/bash\ncat <<EOF\n$(\n[ x = a* ]\n)\nEOF\n"),
            ):
                p_g = d / name
                p_g.write_bytes(body)
                r_g = run_py(SCRIPTS_CLI, str(p_g), "--format", "json")
                self.assertEqual(r_g.returncode, 1, f"{name}: {r_g.stdout}")
                self.assertEqual([f["rule"] for f in json.loads(r_g.stdout)["findings"]], ["LINUX-SH-GLOB-001"], name)

            # Quoted heredoc with $([ x = a* ]) is literal text -> MUST PASS
            qhd_cmdsub = d / "hd_quoted_cmdsub.sh"
            qhd_cmdsub.write_bytes(b"#!/bin/bash\ncat <<'EOF'\n$([ x = a* ])\nEOF\n")
            r_qhd = run_py(SCRIPTS_CLI, str(qhd_cmdsub), "--format", "json")
            self.assertEqual(r_qhd.returncode, 0, r_qhd.stdout)
            self.assertEqual(json.loads(r_qhd.stdout)["findings"], [])

            # v7 P1-01: Backslash line continuation inside multi-line $(...) within unquoted heredoc must NOT poison EOF
            hd_cont_cmd = d / "hd_cont_cmdsub.sh"
            hd_cont_cmd.write_bytes(
                b"#!/bin/bash\n"
                b"cat <<EOF\n"
                b"version=$(printf '%s' \\\n"
                b"    ready)\n"
                b"EOF\n"
                b'[ "$os" = debian* ]\n'
                b"echo before >&2\n"
                b"exec 201>&- 2>/dev/null\n"
                b"echo after >&2\n"
                b"echo done\n"
            )
            r_hcc = run_py(SCRIPTS_CLI, str(hd_cont_cmd), "--format", "json")
            self.assertEqual(r_hcc.returncode, 1, r_hcc.stdout)
            self.assertEqual(
                [f["rule"] for f in json.loads(r_hcc.stdout)["findings"]],
                ["LINUX-SH-GLOB-001", "LINUX-SH-EXEC-STDERR-001"],
            )

            # v4 P1-03: Valid empty quoted heredoc delimiter (cat <<'') must NOT leak body into glob checker
            empty_hd = d / "empty_delim.sh"
            empty_hd.write_bytes(b"#!/bin/bash\ncat <<''\n[ x = a* ]\n\necho ok\n")
            r_ehd = run_py(SCRIPTS_CLI, str(empty_hd), "--format", "json")
            self.assertEqual(r_ehd.returncode, 0, r_ehd.stdout)
            self.assertEqual(json.loads(r_ehd.stdout)["findings"], [])


if __name__ == "__main__":
    unittest.main()
