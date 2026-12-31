#!/usr/bin/env python3
"""Read-only Python AST & syntax checker for general-app-rules (zero .pyc, zero target imports).

Rules:
  - PY-SYNTAX-001      (BLOCK): syntax/encoding error via in-memory compile(raw_bytes, ...)
  - APP-EXEMPT-INVALID (BLOCK): malformed or unknown-rule exemption
  - APP-EXEMPT-STALE   (BLOCK): unused/stale exemption
  - PY-PROC-001        (REVIEW): subprocess.run/call/check_call/check_output missing timeout or timeout=None
  - PY-EXC-001         (REVIEW): bare `except:` or `except Exception: pass` outside finally/cleanup helpers
  - PY-DB-001          (REVIEW): `with sqlite3.connect(...)` without closing() or explicit close()
  - PY-TEST-001        (REVIEW): test file directly importing app config before env/dir redirection
  - IO-WRITE-001       (REVIEW): discarded os.write() return value

Inline exemption: `# app-rules: allow <RULE_ID> reason: <why>`
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import ast
import io
import json
import re
import tokenize
from pathlib import Path
from typing import Dict, List, Set, Tuple

SKIP_DIRS = {".git", "build", "dist", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache"}
KNOWN_RULES = {
    "PY-SYNTAX-001",
    "PY-PROC-001",
    "PY-EXC-001",
    "PY-DB-001",
    "PY-TEST-001",
    "IO-WRITE-001",
}
SUBPROCESS_SYNC_FUNCS = {"run", "call", "check_call", "check_output"}
CLEANUP_FUNC_RE = re.compile(r"close|cleanup|teardown|shutdown|stop|dispose|release|disconnect", re.I)
ALLOW_RE = re.compile(r"#\s*app-rules:\s*allow\s+([A-Z0-9-]+)(?:\s+reason:\s*(.*))?$")


def extract_comment_exemptions(
    raw_bytes: bytes,
) -> Tuple[List[Tuple[int, str, str, bool]], List[Tuple[int, str, str]], Set[int]]:
    """Use tokenize to read ONLY real COMMENT tokens (never string literals)."""
    valid: List[Tuple[int, str, str, bool]] = []
    invalid: List[Tuple[int, str, str]] = []
    code_lines: Set[int] = set()
    comments: List[Tuple[int, str]] = []
    try:
        for tok in tokenize.tokenize(io.BytesIO(raw_bytes).readline):
            if tok.type == tokenize.COMMENT:
                comments.append((tok.start[0], tok.string))
            elif tok.type not in {
                tokenize.ENCODING,
                tokenize.NL,
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.ENDMARKER,
            }:
                code_lines.update(range(tok.start[0], tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError, SyntaxError, UnicodeDecodeError):
        return [], [], set()

    for ln, ctext in comments:
        m = ALLOW_RE.search(ctext)
        if not m:
            continue
        rid = m.group(1)
        reason = (m.group(2) or "").strip()
        if rid not in KNOWN_RULES or not reason:
            invalid.append((ln, rid, reason))
        else:
            valid.append((ln, rid, reason, ln in code_lines))
    return valid, invalid, code_lines


def bind_exemptions(
    valid: List[Tuple[int, str, str, bool]], code_lines: Set[int]
) -> Dict[int, List[Tuple[int, str]]]:
    sorted_code = sorted(code_lines)
    bound: Dict[int, List[Tuple[int, str]]] = {}
    for ex_ln, rid, _reason, is_inline in valid:
        if is_inline:
            target = ex_ln
        else:
            target = next((ln for ln in sorted_code if ln > ex_ln), -1)
        if target > 0:
            bound.setdefault(target, []).append((ex_ln, rid))
    return bound


def consume_exemption(
    lineno: int,
    rule_id: str,
    bound: Dict[int, List[Tuple[int, str]]],
    used: Set[Tuple[int, str]],
) -> bool:
    for ex_ln, rid in bound.get(lineno, []):
        if rid == rule_id and (ex_ln, rid) not in used:
            used.add((ex_ln, rid))
            return True
    return False


def call_name_parts(node: ast.AST) -> List[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return call_name_parts(node.value) + [node.attr]
    return []


def is_silent_body(body: List[ast.stmt]) -> bool:
    if not body:
        return True
    if len(body) == 1:
        stmt = body[0]
        if isinstance(stmt, ast.Pass):
            return True
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            return True
    return False


def analyze_python_file(path: Path, root: Path, check_stale_exemptions: bool = True) -> List[dict]:
    rel = path.relative_to(root).as_posix()
    raw_bytes = path.read_bytes()
    findings: List[dict] = []

    try:
        compile(raw_bytes, rel, "exec", dont_inherit=True)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw_bytes).readline)
        text = raw_bytes.decode(encoding)
        tree = ast.parse(raw_bytes, filename=rel)
    except (SyntaxError, UnicodeDecodeError, LookupError) as exc:
        lineno = getattr(exc, "lineno", 1) or 1
        msg = getattr(exc, "msg", None) or str(exc)
        findings.append(
            {
                "rule": "PY-SYNTAX-001",
                "level": "BLOCK",
                "location": f"{rel}:{lineno}",
                "message": f"Python syntax/encoding error: {msg}",
            }
        )
        return findings

    valid_exempts, invalid_exempts, code_lines = extract_comment_exemptions(raw_bytes)
    bound = bind_exemptions(valid_exempts, code_lines)
    used: Set[Tuple[int, str]] = set()

    for ln, rid, reason in invalid_exempts:
        findings.append(
            {
                "rule": "APP-EXEMPT-INVALID",
                "level": "BLOCK",
                "location": f"{rel}:{ln}",
                "message": f"Invalid app-rules exemption (rule={rid!r}, reason={reason!r}).",
            }
        )

    sp_aliases: Set[str] = {"subprocess"}
    sp_direct_funcs: Dict[str, str] = {}
    sqlite_aliases: Set[str] = {"sqlite3"}
    sqlite_connect_names: Set[str] = set()
    os_aliases: Set[str] = {"os"}
    os_write_names: Set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                asname = alias.asname or alias.name
                if alias.name == "subprocess":
                    sp_aliases.add(asname)
                elif alias.name == "sqlite3":
                    sqlite_aliases.add(asname)
                elif alias.name == "os":
                    os_aliases.add(asname)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                asname = alias.asname or alias.name
                if mod == "subprocess" and alias.name in SUBPROCESS_SYNC_FUNCS:
                    sp_direct_funcs[asname] = alias.name
                elif mod == "sqlite3" and alias.name == "connect":
                    sqlite_connect_names.add(asname)
                elif mod == "os" and alias.name == "write":
                    os_write_names.add(asname)

    def emit(rule: str, level: str, lineno: int, message: str) -> None:
        if consume_exemption(lineno, rule, bound, used):
            return
        findings.append({"rule": rule, "level": level, "location": f"{rel}:{lineno}", "message": message})

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.func_stack: List[str] = []
            self.in_finally = 0

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.func_stack.append(node.name)
            self.generic_visit(node)
            self.func_stack.pop()

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.func_stack.append(node.name)
            self.generic_visit(node)
            self.func_stack.pop()

        def visit_Try(self, node: ast.Try) -> None:
            for s in node.body:
                self.visit(s)
            for h in node.handlers:
                self.visit_ExceptHandler(h)
            for s in node.orelse:
                self.visit(s)
            self.in_finally += 1
            for s in node.finalbody:
                self.visit(s)
            self.in_finally -= 1

        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            cur_fn = self.func_stack[-1] if self.func_stack else ""
            in_cleanup = self.in_finally > 0 or bool(CLEANUP_FUNC_RE.search(cur_fn))
            if not in_cleanup:
                if node.type is None:
                    emit(
                        "PY-EXC-001",
                        "REVIEW",
                        node.lineno,
                        "Bare `except:` swallows KeyboardInterrupt/SystemExit and business errors.",
                    )
                elif (
                    isinstance(node.type, ast.Name)
                    and node.type.id in {"Exception", "BaseException"}
                    and is_silent_body(node.body)
                ):
                    emit(
                        "PY-EXC-001",
                        "REVIEW",
                        node.lineno,
                        f"`except {node.type.id}: pass` silently drops failures outside cleanup path.",
                    )
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            parts = call_name_parts(node.func)
            is_sp_sync = False
            if len(parts) == 2 and parts[0] in sp_aliases and parts[1] in SUBPROCESS_SYNC_FUNCS:
                is_sp_sync = True
            elif len(parts) == 1 and parts[0] in sp_direct_funcs:
                is_sp_sync = True

            if is_sp_sync:
                has_star_kwargs = any(kw.arg is None for kw in node.keywords)
                timeout_kw = next((kw for kw in node.keywords if kw.arg == "timeout"), None)
                if timeout_kw is None:
                    if not has_star_kwargs:
                        emit(
                            "PY-PROC-001",
                            "REVIEW",
                            node.lineno,
                            f"`{'.'.join(parts)}()` called without explicit `timeout=`.",
                        )
                elif isinstance(timeout_kw.value, ast.Constant) and timeout_kw.value.value is None:
                    emit(
                        "PY-PROC-001",
                        "REVIEW",
                        node.lineno,
                        f"`{'.'.join(parts)}()` called with `timeout=None`.",
                    )
            self.generic_visit(node)

        def visit_With(self, node: ast.With) -> None:
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call):
                    parts = call_name_parts(ctx.func)
                    if (len(parts) == 2 and parts[0] in sqlite_aliases and parts[1] == "connect") or (
                        len(parts) == 1 and parts[0] in sqlite_connect_names
                    ):
                        emit(
                            "PY-DB-001",
                            "REVIEW",
                            node.lineno,
                            "`with sqlite3.connect(...)` commits/rolls back transaction but does NOT close connection; wrap with `contextlib.closing(...)`.",
                        )
            self.generic_visit(node)

        def visit_Expr(self, node: ast.Expr) -> None:
            if isinstance(node.value, ast.Call):
                parts = call_name_parts(node.value.func)
                if (len(parts) == 2 and parts[0] in os_aliases and parts[1] == "write") or (
                    len(parts) == 1 and parts[0] in os_write_names
                ):
                    emit(
                        "IO-WRITE-001",
                        "REVIEW",
                        node.lineno,
                        "Return value of `os.write()` discarded; check written byte count for short writes.",
                    )
            self.generic_visit(node)

    Visitor().visit(tree)

    if path.name.startswith("test_") or path.name.endswith("_test.py"):
        saw_env_override = False
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module and re.search(r"(?:^|\.)config$", node.module):
                if not saw_env_override:
                    emit(
                        "PY-TEST-001",
                        "REVIEW",
                        node.lineno,
                        f"Test imports `{node.module}` at module top without prior env/data-directory redirection.",
                    )
            else:
                seg = ast.get_source_segment(text, node) or ""
                if re.search(r"os\.environ\s*\[|os\.environ\.setdefault|monkeypatch\.setenv", seg):
                    saw_env_override = True

    if check_stale_exemptions:
        for ex_ln, rid, _reason, _inline in valid_exempts:
            if (ex_ln, rid) not in used:
                findings.append(
                    {
                        "rule": "APP-EXEMPT-STALE",
                        "level": "BLOCK",
                        "location": f"{rel}:{ex_ln}",
                        "message": f"Unused/stale exemption for {rid}; remove stale exemptions.",
                    }
                )

    return findings


def collect_py_files(target: Path) -> List[Path]:
    if target.is_file():
        return [target] if target.suffix == ".py" else []
    out: List[Path] = []
    for p in sorted(target.rglob("*.py")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(target).parts[:-1]):
            continue
        out.append(p)
    return out


def scan_python_target(target: Path) -> dict:
    root = target if target.is_dir() else target.parent
    files = collect_py_files(target)
    findings: List[dict] = []
    for f in files:
        findings.extend(analyze_python_file(f, root))
    return {
        "checker": "python",
        "analysis_mode": "ast-in-memory",
        "files_scanned": len(files),
        "findings": findings,
    }


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Zero-write Python AST checker for general-app-rules.")
    parser.add_argument("target", type=Path, help="Python file or directory")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    res = scan_python_target(args.target)
    findings = res["findings"]
    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    if res["files_scanned"] == 0:
        status = "N/A"
    elif blocks:
        status = "FAIL"
    elif reviews:
        status = "REVIEW"
    else:
        status = "PASS"
    res["status"] = status

    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"check_python: {status} (files={res['files_scanned']}, block={len(blocks)}, review={len(reviews)})")
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
