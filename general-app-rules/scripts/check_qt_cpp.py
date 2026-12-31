#!/usr/bin/env python3
"""Read-only Qt/C++ checker for general-app-rules.

Rules:
  - QT-LINK-001        (BLOCK for unconditional direct CMake link; REVIEW for conditional/variable/genex link when --qt6-only)
  - APP-EXEMPT-INVALID (BLOCK): malformed or unknown-rule exemption
  - APP-EXEMPT-STALE   (BLOCK): unused/stale exemption
  - QT-TIMER-001       (REVIEW): QTimer::singleShot(..., [this](...)) without receiver context
  - QT-CONC-001        (REVIEW): BlockingQueuedConnection or unbounded QWaitCondition::wait(&mutex)
  - QT-MOD-001         (INFO): Legacy SIGNAL()/SLOT() string-based connect macro

Inline exemption: `// app-rules: allow <RULE_ID> reason: <why>` (or `# app-rules: ...` in CMake)
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

CPP_EXTS = {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh"}
SKIP_DIRS = {".git", "build", "dist", "node_modules", "__pycache__", "third_party", "vendor", "cpm"}
KNOWN_RULES = {"QT-LINK-001", "QT-TIMER-001", "QT-CONC-001", "QT-MOD-001"}

ALLOW_RE = re.compile(r"(?://|#)\s*app-rules:\s*allow\s+([A-Z0-9-]+)(?:\s+reason:\s*(.*))?$")
SINGLESHOT_NO_CTX_RE = re.compile(r"QTimer::singleShot\s*\(\s*[^,]+,\s*\[[^\]]*\bthis\b[^\]]*\]")
BLOCKING_CONN_RE = re.compile(r"Qt::BlockingQueuedConnection")
WAITCOND_UNBOUNDED_RE = re.compile(r"\.wait\s*\(\s*&?\s*[A-Za-z_]\w*\s*\)")
LEGACY_SLOT_RE = re.compile(r"\b(?:SIGNAL|SLOT)\s*\(")
QT5_TOKEN_RE = re.compile(r"\bQt5::|\bQt6?::Core5Compat\b")


def load_compile_commands(path: Path) -> Set[Path]:
    """Strictly validate compile_commands.json schema & field types, returning resolved TU paths."""
    if not path.is_file():
        raise ValueError(f"compile_commands.json not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"invalid compile_commands.json JSON: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("compile_commands.json must be a non-empty JSON array")
    tu_files: Set[Path] = set()
    for idx, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ValueError(f"compile_commands.json entry #{idx} must be an object")
        f_val = entry.get("file")
        d_val = entry.get("directory")
        if not isinstance(f_val, str) or not f_val.strip():
            raise ValueError(f"compile_commands.json entry #{idx} 'file' must be a non-empty string")
        if not isinstance(d_val, str) or not d_val.strip():
            raise ValueError(f"compile_commands.json entry #{idx} 'directory' must be a non-empty string")
        has_cmd = "command" in entry
        has_args = "arguments" in entry
        if not (has_cmd or has_args):
            raise ValueError(
                f"compile_commands.json entry #{idx} must provide 'command' or 'arguments'"
            )
        if has_cmd:
            cmd_val = entry["command"]
            if not isinstance(cmd_val, str) or not cmd_val.strip():
                raise ValueError(f"compile_commands.json entry #{idx} 'command' must be a non-empty string")
        if has_args:
            args_val = entry["arguments"]
            if not (
                isinstance(args_val, list)
                and len(args_val) > 0
                and all(isinstance(a, str) and bool(a.strip()) for a in args_val)
            ):
                raise ValueError(
                    f"compile_commands.json entry #{idx} 'arguments' must be a non-empty list of non-empty strings"
                )
        p = Path(f_val.strip())
        if not p.is_absolute():
            p = Path(d_val.strip()) / p
        tu_files.add(p.resolve())
    return tu_files


def consume_cpp_pp_number(text: str, start: int) -> int:
    """Consume an ISO C++17 pp-number forward starting at `start` (digit or `.digit`), returning end index.

    Forward pp-number lexing handles all C++14/17 digit separators (1'000, 0x1p1'0, 0x1.fp-1'0, .5'0)
    without ever confusing identifiers or binary minus (`code-1'000`) or prefixed char literals (`u8'a'`).
    """
    n = len(text)
    i = start
    while i < n:
        c = text[i]
        if c == "'" and i + 1 < n and (text[i + 1].isalnum() or text[i + 1] == "_"):
            i += 2
        elif c in "eEpP" and i + 1 < n and text[i + 1] in "+-":
            i += 2
        elif c.isalnum() or c in "_.":
            i += 1
        else:
            break
    return i


def strip_cpp_comments_and_extract_exemptions(
    text: str,
) -> Tuple[List[str], List[Tuple[int, str, str, bool]], List[Tuple[int, str, str]]]:
    valid: List[Tuple[int, str, str, bool]] = []
    invalid: List[Tuple[int, str, str]] = []
    out: List[str] = []
    i = 0
    n = len(text)
    line = 1
    in_block = False
    in_str = ""
    raw_delim: Optional[str] = None
    line_has_code = False

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if raw_delim is not None:
            end_seq = ")" + raw_delim + '"'
            if text.startswith(end_seq, i):
                out.append(" " * len(end_seq))
                i += len(end_seq)
                raw_delim = None
            else:
                if ch == "\n":
                    out.append("\n")
                    line += 1
                    line_has_code = False
                else:
                    out.append(" ")
                i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                out.append("  ")
                i += 2
                in_block = False
            else:
                if ch == "\n":
                    out.append("\n")
                    line += 1
                    line_has_code = False
                else:
                    out.append(" ")
                i += 1
            continue
        if in_str:
            if ch == "\\" and i + 1 < n:
                if nxt == "\n":
                    out.append(" \n")
                    line += 1
                    line_has_code = False
                else:
                    out.append("  ")
                i += 2
            elif ch == in_str:
                out.append(ch)
                in_str = ""
                i += 1
            else:
                if ch == "\n":
                    out.append("\n")
                    line += 1
                    line_has_code = False
                else:
                    out.append(" ")
                i += 1
            continue
        if ch == "/" and nxt == "/":
            end = text.find("\n", i)
            if end == -1:
                end = n
            comment = text[i:end].strip()
            m = ALLOW_RE.search(comment)
            if m:
                rid, reason = m.group(1), (m.group(2) or "").strip()
                if rid not in KNOWN_RULES or not reason:
                    invalid.append((line, rid, reason))
                else:
                    valid.append((line, rid, reason, line_has_code))
            out.append(" " * (end - i))
            i = end
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            out.append("  ")
            i += 2
            continue
        # C++11/17 raw string literal with optional encoding prefix and any valid d-char-seq (ISO [lex.string])
        if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and ch in ("R", "L", "u", "U"):
            m_raw = re.match(r'(?:u8|u|U|L)?R"([^\s()\\]{0,16})\(', text[i:])
            if m_raw:
                raw_delim = m_raw.group(1)
                line_has_code = True
                out.append(" " * m_raw.end())
                i += m_raw.end()
                continue
        # ISO C++17 pp-number forward consumption (digit or '.digit' not preceded by identifier char)
        if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and (
            ch.isdigit() or (ch == "." and nxt.isdigit())
        ):
            end_num = consume_cpp_pp_number(text, i)
            line_has_code = True
            out.append(text[i:end_num])
            i = end_num
            continue
        if ch in ('"', "'"):
            in_str = ch
            line_has_code = True
            out.append(ch)
            i += 1
            continue
        if ch == "\n":
            line += 1
            line_has_code = False
        elif not ch.isspace():
            line_has_code = True
        out.append(ch)
        i += 1
    return "".join(out).splitlines(), valid, invalid


def bind_exemptions(
    code_lines: List[str], valid: List[Tuple[int, str, str, bool]]
) -> Dict[int, List[Tuple[int, str]]]:
    bound: Dict[int, List[Tuple[int, str]]] = {}
    total = len(code_lines)
    for ex_ln, rid, _reason, is_inline in valid:
        if is_inline:
            target = ex_ln
        else:
            target = ex_ln + 1
            while target <= total and not code_lines[target - 1].strip():
                target += 1
            if target > total:
                target = -1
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


def parse_cmake_commands(
    text: str,
) -> Tuple[List[Tuple[str, int, List[Tuple[str, int, bool]]]], List[Tuple[int, str, str, bool]], List[Tuple[int, str, str]], Set[int]]:
    """Lightweight CMake parser respecting #[[...]] bracket comments, # line comments, quoted & bracket args.

    Returns:
      commands: [(cmd_name_lower, start_line, [(arg_text, arg_line, was_quoted)])]
      valid_exempts, invalid_exempts, code_lines
    """
    valid_exempts: List[Tuple[int, str, str, bool]] = []
    invalid_exempts: List[Tuple[int, str, str]] = []
    commands: List[Tuple[str, int, List[Tuple[str, int, bool]]]] = []
    code_lines: Set[int] = set()

    i = 0
    n = len(text)
    line = 1
    line_has_code = False

    def skip_bracket(pos: int) -> Optional[Tuple[int, str, int]]:
        m = re.match(r"\[(=*)\[", text[pos:])
        if not m:
            return None
        eq = m.group(1)
        close = "]" + eq + "]"
        start_body = pos + m.end()
        end = text.find(close, start_body)
        if end == -1:
            end = n
            new_pos = n
        else:
            new_pos = end + len(close)
        chunk = text[pos:new_pos]
        return new_pos, text[start_body:end], chunk.count("\n")

    def skip_ws_and_comments(pos: int, cur_line: int, cur_has_code: bool) -> Tuple[int, int, bool]:
        while pos < n:
            ch = text[pos]
            if ch in " \t\r":
                pos += 1
            elif ch == "\n":
                cur_line += 1
                cur_has_code = False
                pos += 1
            elif ch == "#":
                # Check bracket comment #[[ ... ]]
                br = skip_bracket(pos + 1)
                if br is not None:
                    pos, _body, nl = br
                    if nl:
                        cur_line += nl
                        cur_has_code = False
                    continue
                end = text.find("\n", pos)
                if end == -1:
                    end = n
                comment = text[pos:end]
                m = ALLOW_RE.search(comment)
                if m:
                    rid, reason = m.group(1), (m.group(2) or "").strip()
                    if rid not in KNOWN_RULES or not reason:
                        invalid_exempts.append((cur_line, rid, reason))
                    else:
                        valid_exempts.append((cur_line, rid, reason, cur_has_code))
                pos = end
            else:
                break
        return pos, cur_line, cur_has_code

    while i < n:
        i, line, line_has_code = skip_ws_and_comments(i, line, line_has_code)
        if i >= n:
            break
        m_cmd = re.match(r"([A-Za-z_][A-Za-z0-9_]*)[ \t]*\(", text[i:])
        if not m_cmd:
            if text[i] == "\n":
                line += 1
                line_has_code = False
            i += 1
            continue
        cmd_name = m_cmd.group(1).lower()
        cmd_line = line
        code_lines.add(line)
        line_has_code = True
        i += m_cmd.end()
        args_out: List[Tuple[str, int, bool]] = []
        paren_depth = 1
        while i < n and paren_depth > 0:
            i, line, line_has_code = skip_ws_and_comments(i, line, line_has_code)
            if i >= n:
                break
            ch = text[i]
            if ch == ")":
                paren_depth -= 1
                code_lines.add(line)
                line_has_code = True
                i += 1
                continue
            if ch == "(":
                paren_depth += 1
                code_lines.add(line)
                line_has_code = True
                i += 1
                continue
            arg_line = line
            if ch == '"':
                j = i + 1
                buf: List[str] = []
                while j < n:
                    c2 = text[j]
                    if c2 == "\\" and j + 1 < n:
                        buf.append(text[j : j + 2])
                        if text[j + 1] == "\n":
                            line += 1
                        j += 2
                        continue
                    if c2 == '"':
                        j += 1
                        break
                    if c2 == "\n":
                        line += 1
                    buf.append(c2)
                    j += 1
                for ln_k in range(arg_line, line + 1):
                    code_lines.add(ln_k)
                line_has_code = True
                args_out.append(("".join(buf), arg_line, True))
                i = j
                continue
            br = skip_bracket(i)
            if br is not None:
                new_i, body, nl = br
                for ln_k in range(arg_line, arg_line + nl + 1):
                    code_lines.add(ln_k)
                line += nl
                line_has_code = True
                args_out.append((body, arg_line, True))
                i = new_i
                continue
            # Unquoted argument
            j = i
            while j < n and text[j] not in " \t\r\n()#\"":
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                else:
                    j += 1
            tok = text[i:j]
            code_lines.add(line)
            line_has_code = True
            if tok:
                args_out.append((tok, arg_line, False))
            i = j
        commands.append((cmd_name, cmd_line, args_out))

    return commands, valid_exempts, invalid_exempts, code_lines


def check_cmake_qt6_links(path: Path, root: Path, findings: List[dict]) -> None:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    commands, valid_exempts, invalid_exempts, code_lines = parse_cmake_commands(text)

    for ln, rid, reason in invalid_exempts:
        findings.append(
            {
                "rule": "APP-EXEMPT-INVALID",
                "level": "BLOCK",
                "location": f"{rel}:{ln}",
                "message": f"Invalid app-rules exemption in CMake (rule={rid!r}, reason={reason!r}).",
            }
        )

    sorted_code = sorted(code_lines)
    bound: Dict[int, List[Tuple[int, str]]] = {}
    for ex_ln, rid, _reason, is_inline in valid_exempts:
        target = ex_ln if is_inline else next((ln for ln in sorted_code if ln > ex_ln), -1)
        if target > 0:
            bound.setdefault(target, []).append((ex_ln, rid))
    used: Set[Tuple[int, str]] = set()

    qt5_vars: Set[str] = set()
    qt5_cache_vars: Set[str] = set()
    qt5_env_vars: Set[str] = set()
    if_depth = 0
    loop_depth = 0
    func_depth = 0
    cmake_var_ref_re = re.compile(r"\$(?:ENV|CACHE)?\{")
    env_lhs_re = re.compile(r"^ENV\{([^}]+)\}$")

    def expand_cmake_args(raw_args: List[Tuple[str, int, bool]]) -> List[Tuple[str, int]]:
        out_items: List[Tuple[str, int]] = []
        for arg_text, arg_line, was_quoted in raw_args:
            if was_quoted:
                out_items.append((arg_text, arg_line))
            else:
                for part in re.split(r"(?<!\\);", arg_text):
                    if part:
                        out_items.append((part, arg_line))
        return out_items

    for cmd, cmd_line, args_list in commands:
        if cmd == "if":
            if_depth += 1
            continue
        if cmd == "endif":
            if_depth = max(0, if_depth - 1)
            continue
        if cmd in {"while", "foreach"}:
            loop_depth += 1
            continue
        if cmd in {"endwhile", "endforeach"}:
            loop_depth = max(0, loop_depth - 1)
            continue
        if cmd in {"function", "macro"}:
            func_depth += 1
            continue
        if cmd in {"endfunction", "endmacro"}:
            func_depth = max(0, func_depth - 1)
            continue
        if cmd == "set":
            exp_set = expand_cmake_args(args_list)
            if len(exp_set) >= 2:
                var_name = exp_set[0][0]
                rhs_vals = [a for a, _ in exp_set[1:]]
                if any(QT5_TOKEN_RE.search(a) for a in rhs_vals):
                    m_env = env_lhs_re.match(var_name)
                    if m_env:
                        qt5_env_vars.add(m_env.group(1))
                    else:
                        qt5_vars.add(var_name)
                        if any(a == "CACHE" for a in rhs_vals):
                            qt5_cache_vars.add(var_name)
            continue
        if cmd == "target_link_libraries":
            # Expand ALL unquoted CMake arguments FIRST per CMake language rules (incl. target;PRIVATE;lib)
            expanded_items = expand_cmake_args(args_list)
            if len(expanded_items) < 2:
                continue

            prev_cfg_qualifier = False
            for item_text, arg_line in expanded_items[1:]:
                low = item_text.lower()
                if low in {"debug", "optimized"}:
                    prev_cfg_qualifier = True
                    continue
                if low in {"general", "private", "public", "interface"}:
                    prev_cfg_qualifier = False
                    continue
                is_cfg_qualified = prev_cfg_qualifier
                prev_cfg_qualifier = False
                is_genex = "$<" in item_text
                has_var_ref = bool(cmake_var_ref_re.search(item_text))
                if QT5_TOKEN_RE.search(item_text):
                    if is_genex or if_depth > 0 or loop_depth > 0 or func_depth > 0 or is_cfg_qualified or has_var_ref:
                        level = "REVIEW"
                        reason_s = (
                            "generator expression"
                            if is_genex
                            else "function/macro definition"
                            if func_depth > 0
                            else "configuration-qualified link (debug/optimized)"
                            if is_cfg_qualified
                            else "variable-interpolated target"
                            if has_var_ref
                            else "loop CMake branch"
                            if loop_depth > 0
                            else "conditional CMake branch"
                        )
                        msg = f"Qt5/Core5Compat inside {reason_s} in target_link_libraries; verify active build link artifacts."
                    else:
                        level = "BLOCK"
                        msg = "Unconditional Qt6-only target links Qt5:: or Core5Compat in target_link_libraries."
                    if not (
                        consume_exemption(arg_line, "QT-LINK-001", bound, used)
                        or consume_exemption(cmd_line, "QT-LINK-001", bound, used)
                    ):
                        findings.append({"rule": "QT-LINK-001", "level": level, "location": f"{rel}:{arg_line}", "message": msg})
                elif (
                    any(f"${{{v}}}" in item_text for v in qt5_vars)
                    or any(f"$CACHE{{{v}}}" in item_text for v in qt5_cache_vars)
                    or any(f"$ENV{{{v}}}" in item_text for v in qt5_env_vars)
                ):
                    if not (
                        consume_exemption(arg_line, "QT-LINK-001", bound, used)
                        or consume_exemption(cmd_line, "QT-LINK-001", bound, used)
                    ):
                        findings.append(
                            {
                                "rule": "QT-LINK-001",
                                "level": "REVIEW",
                                "location": f"{rel}:{arg_line}",
                                "message": "target_link_libraries expands variable containing Qt5:: or Core5Compat; verify resolved link libraries.",
                            }
                        )

    for ex_ln, rid, _reason, _inline in valid_exempts:
        if (ex_ln, rid) not in used:
            findings.append(
                {
                    "rule": "APP-EXEMPT-STALE",
                    "level": "BLOCK",
                    "location": f"{rel}:{ex_ln}",
                    "message": f"Unused/stale CMake exemption for {rid}; remove stale exemptions.",
                }
            )


def scan_qt_cpp_target(target: Path, qt6_only: bool = False, compile_commands: Optional[Path] = None) -> dict:
    root = target if target.is_dir() else target.parent
    findings: List[dict] = []
    files_scanned = 0
    matched_tu_files = 0
    tu_filter: Optional[Set[Path]] = None
    if compile_commands is not None:
        tu_filter = load_compile_commands(compile_commands)

    analysis_mode = "heuristic-text"

    paths: List[Path]
    if target.is_file():
        paths = [target]
    else:
        paths = [
            p
            for p in sorted(target.rglob("*"))
            if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(target).parts[:-1])
        ]

    for p in paths:
        if qt6_only and (p.name == "CMakeLists.txt" or p.suffix == ".cmake"):
            files_scanned += 1
            check_cmake_qt6_links(p, root, findings)
            continue

        if p.suffix.lower() not in CPP_EXTS:
            continue
        if tu_filter is not None and p.suffix.lower() in {".cpp", ".cc", ".cxx"}:
            if p.resolve() not in tu_filter:
                continue
            matched_tu_files += 1
        files_scanned += 1
        rel = p.relative_to(root).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        code_lines, valid_exempts, invalid_exempts = strip_cpp_comments_and_extract_exemptions(text)
        bound = bind_exemptions(code_lines, valid_exempts)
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

        uses_waitcond = "QWaitCondition" in text
        for ln, line in enumerate(code_lines, 1):
            window_2 = line + (" " + code_lines[ln] if ln < len(code_lines) else "")
            if SINGLESHOT_NO_CTX_RE.search(line) or (
                "QTimer::singleShot" in line and SINGLESHOT_NO_CTX_RE.search(window_2)
            ):
                if not consume_exemption(ln, "QT-TIMER-001", bound, used):
                    findings.append(
                        {
                            "rule": "QT-TIMER-001",
                            "level": "REVIEW",
                            "location": f"{rel}:{ln}",
                            "message": "QTimer::singleShot captures `this` without receiver context object (dangling `this` UAF risk).",
                        }
                    )
            if BLOCKING_CONN_RE.search(line):
                if not consume_exemption(ln, "QT-CONC-001", bound, used):
                    findings.append(
                        {
                            "rule": "QT-CONC-001",
                            "level": "REVIEW",
                            "location": f"{rel}:{ln}",
                            "message": "Qt::BlockingQueuedConnection found; verify exit wait-graph cannot deadlock main thread.",
                        }
                    )
            if uses_waitcond and WAITCOND_UNBOUNDED_RE.search(line):
                if not consume_exemption(ln, "QT-CONC-001", bound, used):
                    findings.append(
                        {
                            "rule": "QT-CONC-001",
                            "level": "REVIEW",
                            "location": f"{rel}:{ln}",
                            "message": "Unbounded QWaitCondition::wait(&mutex); verify predicate+stop flag share same mutex and exit has timeout.",
                        }
                    )
            if LEGACY_SLOT_RE.search(line):
                if not consume_exemption(ln, "QT-MOD-001", bound, used):
                    findings.append(
                        {
                            "rule": "QT-MOD-001",
                            "level": "INFO",
                            "location": f"{rel}:{ln}",
                            "message": "Legacy SIGNAL()/SLOT() macro; prefer compile-time pointer-to-member connect.",
                        }
                    )

        for ex_ln, rid, _reason, _inline in valid_exempts:
            if (ex_ln, rid) not in used:
                findings.append(
                    {
                        "rule": "APP-EXEMPT-STALE",
                        "level": "BLOCK",
                        "location": f"{rel}:{ex_ln}",
                        "message": f"Unused/stale C++ exemption for {rid}; remove stale exemptions.",
                    }
                )

    result: Dict[str, object] = {
        "checker": "qt-cpp",
        "analysis_mode": analysis_mode,
        "files_scanned": files_scanned,
        "findings": findings,
    }
    if tu_filter is not None:
        result["compile_db_entries"] = len(tu_filter)
        result["matched_tu_files"] = matched_tu_files
    return result


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Read-only Qt/C++ checker for general-app-rules.")
    parser.add_argument("target", type=Path, help="Source directory or file")
    parser.add_argument("--qt6-only", action="store_true", help="Check CMake target_link_libraries for Qt5/Core5Compat")
    parser.add_argument("--compile-commands", type=Path, help="Optional validated compile_commands.json TU filter")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    try:
        res = scan_qt_cpp_target(args.target, qt6_only=args.qt6_only, compile_commands=args.compile_commands)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    findings = res["findings"]
    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    infos = [f for f in findings if f["level"] == "INFO"]
    if res["files_scanned"] == 0:
        res["status"] = "N/A"
    elif blocks:
        res["status"] = "FAIL"
    elif reviews:
        res["status"] = "REVIEW"
    else:
        res["status"] = "PASS"

    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"check_qt_cpp: {res['status']} (mode={res['analysis_mode']}, files={res['files_scanned']}, "
            f"block={len(blocks)}, review={len(reviews)}, info={len(infos)})"
        )
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
