#!/usr/bin/env python3
"""Deterministic checker for embedded Linux shell/python/config scripts.

Checks:
  - LINUX-EOL-001 (BLOCK): CRLF in managed Linux scripts/configs
  - LINUX-SH-SYNTAX-001 (BLOCK): bash -n / sh -n syntax failure (if shell available)
  - LINUX-PY-SYNTAX-001 (BLOCK): in-memory compile(raw_bytes, ...) syntax/encoding error (zero .pyc)
  - LINUX-SH-EXEC-STDERR-001 (BLOCK): bare `exec <fd>&- 2>/dev/null` permanently silences stderr
  - LINUX-SH-GLOB-001 (BLOCK): `[ ... = foo* ]` unquoted wildcard in single-bracket test
  - LINUX-SH-LOCK-RM-001 (REVIEW): deleting active lock files under /run/lock
  - LINUX-SH-STTY-001 (REVIEW): calling stty on serial devices from scripts
  - LINUX-SH-RM-MOUNT-001 (REVIEW): `umount -lf` followed by `rm -rf` or chroot `rm -rf` without mount check

Inline exemption: `# linux-rules: allow <RULE_ID> reason: <why>`

Exit codes:
  0: No BLOCK findings and no invalid exemptions
  1: One or more BLOCK findings or invalid exemptions
  2: Usage error or missing target / required shell tool (BLOCKED)
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Set, Tuple

MANAGED_EXTS = {".sh", ".bash", ".py", ".service", ".timer", ".socket", ".rules", ".conf"}
SKIP_DIRS = {".git", "build", "dist", "node_modules", "__pycache__", ".venv", "venv"}

KNOWN_RULES = {
    "LINUX-EOL-001",
    "LINUX-SH-SYNTAX-001",
    "LINUX-PY-SYNTAX-001",
    "LINUX-SH-EXEC-STDERR-001",
    "LINUX-SH-GLOB-001",
    "LINUX-SH-LOCK-RM-001",
    "LINUX-SH-STTY-001",
    "LINUX-SH-RM-MOUNT-001",
}

ALLOW_RE = re.compile(r"#\s*linux-rules:\s*allow\s+([A-Z0-9-]+)(?:\s+reason:\s*(.*))?$")
EXEC_STDERR_RE = re.compile(r"(?:^|[\s;&|({])exec\s+\d+>&-\s+2>\s*/dev/null\b")
SINGLE_BRACKET_BLOCK_RE = re.compile(r"(?<!\[)\[\s+([^\]\n]+?)\s*\]")
SINGLE_BRACKET_EQ_RE = re.compile(r"(?:^|\s)(?:=|!=)\s+([^\s]+)")
LOCK_RM_RE = re.compile(r"\brm\s+(?:-[A-Za-z]+\s+)*[\"']?(?:/run/lock|/var/lock|\$\{?\w*LOCK\w*\}?)")
STTY_RE = re.compile(r"\bstty\s+.*(?:/dev/tty|/dev/wcs_|-F\s+)")


def has_unescaped_trailing_backslash(s: str) -> bool:
    """Return True if s ends with an odd number of backslashes."""
    count = 0
    k = len(s) - 1
    while k >= 0 and s[k] == "\\":
        count += 1
        k -= 1
    return (count % 2) == 1


def parse_heredoc_delimiter(
    line: str,
    pos: int,
    *,
    init_parts: Optional[List[str]] = None,
    init_quoted: bool = False,
    init_in_dq: bool = False,
) -> Tuple[Optional[str], int, bool, Optional[Tuple[List[str], bool, bool]]]:
    """Parse full shell heredoc delimiter word with POSIX quote-removal and line continuation.

    Returns (delim_or_none, end_pos, was_quoted, continuation_state_or_none).
    When continuation_state is not None, the delimiter ended with an unescaped trailing '\\'
    and continues on the next physical line.
    """
    n = len(line)
    parts: List[str] = list(init_parts) if init_parts is not None else []
    was_quoted = init_quoted
    in_dq = init_in_dq
    continuing = init_parts is not None
    if not continuing and (pos >= n or line[pos] in " \t;|&()<>#\r\n"):
        return None, pos, False, None

    i = pos
    while i < n:
        ch = line[i]
        if in_dq:
            if ch == "\\" and i + 1 == n:
                return None, n, was_quoted, (parts, was_quoted, True)
            if ch == "\\" and i + 1 < n and line[i + 1] in '"\\$`':
                parts.append(line[i + 1])
                i += 2
            elif ch == '"':
                in_dq = False
                i += 1
            else:
                parts.append(ch)
                i += 1
            continue

        # '#' only begins a comment at word start (checked above), never mid-word in POSIX shell.
        if ch in " \t;|&()<>\r\n":
            break
        if ch == "'":
            was_quoted = True
            i += 1
            while i < n and line[i] != "'":
                parts.append(line[i])
                i += 1
            if i < n:
                i += 1
        elif ch == '"':
            was_quoted = True
            in_dq = True
            i += 1
        elif ch == "\\" and i + 1 == n:
            # Unquoted trailing backslash is a POSIX line continuation (does NOT quote the delimiter)
            return None, n, was_quoted, (parts, was_quoted, False)
        elif ch == "\\" and i + 1 < n:
            was_quoted = True
            parts.append(line[i + 1])
            i += 2
        else:
            parts.append(ch)
            i += 1

    if not continuing and i == pos:
        return None, pos, False, None
    return "".join(parts), i, was_quoted, None


def lex_shell_lines(
    lines: List[str],
) -> Tuple[List[str], List[str], List[Tuple[int, str, str, bool]], List[Tuple[int, str, str]]]:
    """Multi-line Shell lexer tracking quotes, nested $(...) command substitutions, $((...)) arithmetic, and heredocs."""
    raw_code_lines: List[str] = []
    unquoted_code_lines: List[str] = []
    valid_exempts: List[Tuple[int, str, str, bool]] = []
    invalid_exempts: List[Tuple[int, str, str]] = []

    # Stack of active contexts: "sq", "dq", "cmdsub", "paren", "arith", "hd_body"
    stack: List[str] = []
    arith_paren_depth = 0
    # Active heredocs and continuation buffers keyed by owner stack depth
    heredocs_by_depth: Dict[int, List[Tuple[str, bool, bool]]] = {}  # depth -> [(delim, strip_tabs, was_quoted)]
    heredoc_cont_by_depth: Dict[int, str] = {}
    pending_delim: Optional[Tuple[List[str], bool, bool, bool, int]] = None  # (parts, strip_tabs, was_quoted, in_dq, owner_depth)
    line_continued = False

    for idx, line in enumerate(lines, 1):
        # POSIX shell starts heredoc body on the very next non-continued newline at the heredoc's owner depth.
        top_at_bol = stack[-1] if stack else "normal"
        cur_depth = len(stack)
        active_hd_queue = heredocs_by_depth.get(cur_depth)
        entered_hd_depth: Optional[int] = None
        if (
            pending_delim is None
            and active_hd_queue
            and not line_continued
            and top_at_bol in {"normal", "cmdsub", "paren"}
        ):
            delim, strip_tabs, was_quoted = active_hd_queue[0]
            if not was_quoted and has_unescaped_trailing_backslash(line):
                piece = line[:-1]
                if cur_depth not in heredoc_cont_by_depth:
                    heredoc_cont_by_depth[cur_depth] = piece.lstrip("\t") if strip_tabs else piece
                else:
                    heredoc_cont_by_depth[cur_depth] += piece
                # Still scan this unquoted heredoc line for executable $(...) expansions below
                stack.append("hd_body")
                entered_hd_depth = cur_depth
            else:
                if cur_depth in heredoc_cont_by_depth:
                    effective = heredoc_cont_by_depth.pop(cur_depth) + line
                    candidate = effective.lstrip("\t") if strip_tabs else effective
                else:
                    candidate = line.lstrip("\t") if strip_tabs else line
                if candidate == delim:
                    active_hd_queue.pop(0)
                    if not active_hd_queue:
                        heredocs_by_depth.pop(cur_depth, None)
                    raw_code_lines.append("")
                    unquoted_code_lines.append("")
                    continue
                if was_quoted:
                    raw_code_lines.append("")
                    unquoted_code_lines.append("")
                    continue
                # Unquoted heredoc body line (not terminator): scan for executable $(...) expansions
                stack.append("hd_body")
                entered_hd_depth = cur_depth
        line_continued = False

        raw_chars: List[str] = []
        unq_chars: List[str] = []
        comment = ""
        line_had_code = (bool(stack) and entered_hd_depth is None) or (pending_delim is not None)
        i = 0
        n = len(line)

        if pending_delim is not None:
            p_parts, p_strip, p_quoted, p_indq, p_depth = pending_delim
            pending_delim = None
            start_j = 0
            # If the delimiter word had not started yet (e.g. `cat <<\` followed by indented `    EOF`),
            # skip leading horizontal whitespace before parsing the delimiter word.
            if not p_parts and not p_quoted and not p_indq:
                while start_j < n and line[start_j] in " \t":
                    start_j += 1
            delim, end_j, final_quoted, cont_state = parse_heredoc_delimiter(
                line,
                start_j,
                init_parts=p_parts if (p_parts or p_quoted or p_indq) else None,
                init_quoted=p_quoted,
                init_in_dq=p_indq,
            )
            chunk = line[:end_j]
            raw_chars.append(chunk)
            unq_chars.append(chunk)
            i = end_j
            if cont_state is not None:
                c_parts, c_quoted, c_indq = cont_state
                pending_delim = (c_parts, p_strip, c_quoted, c_indq, p_depth)
            elif delim is not None:
                heredocs_by_depth.setdefault(p_depth, []).append((delim, p_strip, final_quoted))

        while i < n:
            ch = line[i]
            top = stack[-1] if stack else "normal"

            if top == "hd_body":
                if ch == "\\" and i + 1 < n:
                    raw_chars.append("  ")
                    unq_chars.append("  ")
                    i += 2
                    continue
                if ch == "$" and i + 2 < n and line[i + 1 : i + 3] == "((":
                    stack.append("arith")
                    arith_paren_depth = 0
                    raw_chars.append("   ")
                    unq_chars.append("   ")
                    i += 3
                    continue
                if ch == "$" and i + 1 < n and line[i + 1] == "(":
                    stack.append("cmdsub")
                    line_had_code = True
                    raw_chars.append("$(")
                    unq_chars.append("$(")
                    i += 2
                    continue
                raw_chars.append(" ")
                unq_chars.append(" ")
                i += 1
                continue

            if top == "sq":
                raw_chars.append(ch)
                if ch == "'":
                    stack.pop()
                    unq_chars.append("'")
                else:
                    # Keep quoted body non-whitespace so partially quoted tokens like "$prefix"* stay intact
                    unq_chars.append("_")
                i += 1
                continue

            if top == "dq":
                if ch == "\\" and i + 1 < n:
                    raw_chars.append(line[i : i + 2])
                    unq_chars.append("__")
                    i += 2
                    continue
                if ch == "\\" and i + 1 == n:
                    line_continued = True
                    raw_chars.append(ch)
                    unq_chars.append("_")
                    i += 1
                    continue
                if ch == "$" and i + 2 < n and line[i + 1 : i + 3] == "((":
                    stack.append("arith")
                    arith_paren_depth = 0
                    raw_chars.append("$((")
                    unq_chars.append("___")
                    i += 3
                    continue
                if ch == "$" and i + 1 < n and line[i + 1] == "(":
                    stack.append("cmdsub")
                    raw_chars.append("$(")
                    unq_chars.append("$(")
                    i += 2
                    continue
                raw_chars.append(ch)
                if ch == '"':
                    stack.pop()
                    unq_chars.append('"')
                else:
                    unq_chars.append("_")
                i += 1
                continue

            if top == "arith":
                raw_chars.append(ch)
                unq_chars.append(" ")
                if ch == "(":
                    arith_paren_depth += 1
                    i += 1
                elif ch == ")" and arith_paren_depth > 0:
                    arith_paren_depth -= 1
                    i += 1
                elif ch == ")" and i + 1 < n and line[i + 1] == ")":
                    raw_chars.append(")")
                    unq_chars.append(" ")
                    stack.pop()
                    i += 2
                else:
                    i += 1
                continue

            # normal, cmdsub, or paren state: each $(...) creates a fresh unquoted command scope!
            if ch == "\\" and i + 1 < n:
                raw_chars.append(line[i : i + 2])
                unq_chars.append(line[i : i + 2])
                line_had_code = True
                i += 2
                continue
            if ch == "\\" and i + 1 == n:
                line_continued = True
                raw_chars.append(ch)
                unq_chars.append(ch)
                line_had_code = True
                i += 1
                continue
            if ch == "'":
                stack.append("sq")
                line_had_code = True
                raw_chars.append("'")
                unq_chars.append("'")
                i += 1
                continue
            if ch == '"':
                stack.append("dq")
                line_had_code = True
                raw_chars.append('"')
                unq_chars.append('"')
                i += 1
                continue
            if ch == "$" and i + 2 < n and line[i + 1 : i + 3] == "((":
                stack.append("arith")
                arith_paren_depth = 0
                line_had_code = True
                raw_chars.append("$((")
                unq_chars.append("   ")
                i += 3
                continue
            if ch == "(" and i + 1 < n and line[i + 1] == "(" and (i == 0 or line[i - 1].isspace() or line[i - 1] in ";|&("):
                stack.append("arith")
                arith_paren_depth = 0
                line_had_code = True
                raw_chars.append("((")
                unq_chars.append("  ")
                i += 2
                continue
            if ch == "$" and i + 1 < n and line[i + 1] == "(":
                stack.append("cmdsub")
                line_had_code = True
                raw_chars.append("$(")
                unq_chars.append("$(")
                i += 2
                continue
            if ch == "(" and top in {"cmdsub", "paren"}:
                stack.append("paren")
                line_had_code = True
                raw_chars.append("(")
                unq_chars.append("(")
                i += 1
                continue
            if top in {"cmdsub", "paren"} and ch == ")":
                stack.pop()
                raw_chars.append(")")
                unq_chars.append(")")
                i += 1
                continue
            if ch == "#" and (i == 0 or line[i - 1].isspace() or line[i - 1] in ";|&()"):
                comment = line[i:]
                break
            # Real unquoted heredoc `<<` / `<<-` (not `<<<` here-string and not inside $((...)) arithmetic)
            if ch == "<" and i + 1 < n and line[i + 1] == "<":
                if i + 2 < n and line[i + 2] == "<":
                    raw_chars.append("<<<")
                    unq_chars.append("<<<")
                    line_had_code = True
                    i += 3
                    continue
                j = i + 2
                strip_tabs = False
                if j < n and line[j] == "-":
                    strip_tabs = True
                    j += 1
                while j < n and line[j] in " \t":
                    j += 1
                delim, end_j, was_quoted, cont_state = parse_heredoc_delimiter(line, j)
                if cont_state is not None:
                    c_parts, c_quoted, c_indq = cont_state
                    pending_delim = (c_parts, strip_tabs, c_quoted, c_indq, len(stack))
                    chunk = line[i:end_j]
                    raw_chars.append(chunk)
                    unq_chars.append(chunk)
                    line_had_code = True
                    i = end_j
                    continue
                if delim is not None:
                    heredocs_by_depth.setdefault(len(stack), []).append((delim, strip_tabs, was_quoted))
                    chunk = line[i:end_j]
                    raw_chars.append(chunk)
                    unq_chars.append(chunk)
                    line_had_code = True
                    i = end_j
                    continue
            if not ch.isspace():
                line_had_code = True
            raw_chars.append(ch)
            unq_chars.append(ch)
            i += 1

        # If an unquoted heredoc body line opened a multi-line $(...)/$((...)) that remains open at EOL,
        # its trailing '\' belonged to that inner expansion, NOT to the heredoc terminator continuation buffer.
        if entered_hd_depth is not None and (not stack or stack[-1] != "hd_body"):
            heredoc_cont_by_depth.pop(entered_hd_depth, None)

        # If we entered hd_body for this line (or returned to hd_body after closing an inner $(...)), pop hd_body at EOL
        if stack and stack[-1] == "hd_body":
            stack.pop()

        raw_code = "".join(raw_chars)
        unq_code = "".join(unq_chars)
        raw_code_lines.append(raw_code)
        unquoted_code_lines.append(unq_code)

        if comment:
            m = ALLOW_RE.search(comment)
            if m:
                rid = m.group(1)
                reason = (m.group(2) or "").strip()
                if rid not in KNOWN_RULES or not reason:
                    invalid_exempts.append((idx, rid, reason))
                else:
                    valid_exempts.append((idx, rid, reason, line_had_code))

    return raw_code_lines, unquoted_code_lines, valid_exempts, invalid_exempts


def bind_exemptions(
    code_lines: List[str], valid_exempts: List[Tuple[int, str, str, bool]]
) -> Dict[int, List[Tuple[int, str]]]:
    bound: Dict[int, List[Tuple[int, str]]] = {}
    total = len(code_lines)
    for ex_ln, rid, _reason, is_inline in valid_exempts:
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
    target_ln: int,
    rule_id: str,
    bound: Dict[int, List[Tuple[int, str]]],
    used: Set[Tuple[int, str]],
) -> bool:
    for ex_ln, rid in bound.get(target_ln, []):
        if rid == rule_id and (ex_ln, rid) not in used:
            used.add((ex_ln, rid))
            return True
    return False


def detect_file_kind(path: Path, first_line: str) -> str:
    suf = path.suffix.lower()
    if suf == ".py":
        return "python"
    if suf in {".sh", ".bash"}:
        if first_line.startswith("#!") and re.search(r"\b(?:sh|dash|ash)\b", first_line) and "bash" not in first_line:
            return "sh"
        return "bash" if (suf == ".bash" or "bash" in first_line) else "sh"
    if first_line.startswith("#!"):
        if "python" in first_line:
            return "python"
        if "bash" in first_line:
            return "bash"
        if re.search(r"\b(?:sh|dash|ash)\b", first_line):
            return "sh"
    return "config"


def check_shell_syntax(text: str, kind: str, require_shell: bool) -> Tuple[str, str]:
    exe = shutil.which(kind) or (shutil.which("bash") if kind == "sh" else None)
    if not exe:
        return ("MISSING" if require_shell else "SKIP"), f"{kind} not found in PATH"
    cmd = [exe, "-n"]
    if kind == "sh" and Path(exe).stem.lower() == "bash":
        cmd = [exe, "--posix", "-n"]
    lf_bytes = text.replace("\r\n", "\n").encode("utf-8")
    try:
        res = subprocess.run(cmd, input=lf_bytes, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ("MISSING" if require_shell else "SKIP"), f"failed to run {kind} -n: {exc}"
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).decode("utf-8", errors="replace").strip()
        return "FAIL", msg
    return "PASS", ""


def has_unquoted_wildcard(rhs: str) -> bool:
    in_sq = False
    in_dq = False
    i = 0
    while i < len(rhs):
        ch = rhs[i]
        if ch == "\\" and not in_sq and i + 1 < len(rhs):
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "*" and not in_sq and not in_dq:
            return True
        i += 1
    return False


def scan_file(path: Path, root: Path, require_shell: bool, findings: List[dict], notes: List[str]) -> bool:
    rel = path.relative_to(root).as_posix()
    raw_bytes = path.read_bytes()
    first_line = raw_bytes.splitlines()[0].decode("utf-8", errors="replace") if raw_bytes else ""
    kind = detect_file_kind(path, first_line)

    if kind == "python":
        if b"\r\n" in raw_bytes:
            findings.append(
                {
                    "rule": "LINUX-EOL-001",
                    "level": "BLOCK",
                    "location": f"{rel}:1",
                    "message": "CRLF line endings found in managed Linux Python file; must use LF.",
                }
            )
        try:
            compile(raw_bytes, rel, "exec", dont_inherit=True)
        except SyntaxError as exc:
            findings.append(
                {
                    "rule": "LINUX-PY-SYNTAX-001",
                    "level": "BLOCK",
                    "location": f"{rel}:{exc.lineno or 1}",
                    "message": f"Python syntax/encoding error: {exc.msg}",
                }
            )
        return True

    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    raw_code_lines, unq_code_lines, valid_exempts, invalid_exempts = lex_shell_lines(lines)
    bound = bind_exemptions(raw_code_lines, valid_exempts)
    used: Set[Tuple[int, str]] = set()

    for ln, rid, reason in invalid_exempts:
        findings.append(
            {
                "rule": "LINUX-EXEMPT-INVALID",
                "level": "BLOCK",
                "location": f"{rel}:{ln}",
                "message": f"Invalid linux-rules exemption (rule={rid!r}, reason={reason!r}).",
            }
        )

    if b"\r\n" in raw_bytes and not consume_exemption(1, "LINUX-EOL-001", bound, used):
        findings.append(
            {
                "rule": "LINUX-EOL-001",
                "level": "BLOCK",
                "location": f"{rel}:1",
                "message": "CRLF line endings found in managed Linux file; must use LF.",
            }
        )

    if kind in {"bash", "sh"}:
        syn_status, syn_msg = check_shell_syntax(text, kind, require_shell)
        if syn_status == "MISSING":
            notes.append(f"BLOCKED: {rel}: {syn_msg}")
            return False
        if syn_status == "SKIP":
            notes.append(f"SKIP syntax ({rel}): {syn_msg}")
        elif syn_status == "FAIL":
            findings.append(
                {
                    "rule": "LINUX-SH-SYNTAX-001",
                    "level": "BLOCK",
                    "location": f"{rel}:1",
                    "message": f"{kind} -n syntax error: {syn_msg}",
                }
            )

        unq_text = "\n".join(unq_code_lines)
        has_mount_guard = bool(re.search(r"\b(?:mountinfo|mountpoint|assert_no_active_mounts)\b|/proc/self/mountinfo", unq_text))
        has_lazy_umount = False

        for idx, (raw_code, unq_code) in enumerate(zip(raw_code_lines, unq_code_lines), 1):
            if not unq_code.strip():
                continue

            if EXEC_STDERR_RE.search(unq_code) and not consume_exemption(idx, "LINUX-SH-EXEC-STDERR-001", bound, used):
                findings.append(
                    {
                        "rule": "LINUX-SH-EXEC-STDERR-001",
                        "level": "BLOCK",
                        "location": f"{rel}:{idx}",
                        "message": "Bare `exec <fd>&- 2>/dev/null` permanently redirects stderr of current shell and exec'd child to /dev/null; use `{ exec <fd>&-; } 2>/dev/null || true`.",
                    }
                )

            # Check ALL single-bracket `[ ... ]` blocks and ALL `=`/`!=` comparisons inside them
            glob_hit = False
            for m_blk in SINGLE_BRACKET_BLOCK_RE.finditer(unq_code):
                body = m_blk.group(1)
                for m_eq in SINGLE_BRACKET_EQ_RE.finditer(body):
                    if has_unquoted_wildcard(m_eq.group(1)):
                        glob_hit = True
                        break
                if glob_hit:
                    break
            if glob_hit and not consume_exemption(idx, "LINUX-SH-GLOB-001", bound, used):
                findings.append(
                    {
                        "rule": "LINUX-SH-GLOB-001",
                        "level": "BLOCK",
                        "location": f"{rel}:{idx}",
                        "message": "Single-bracket `[ ... = * ]` does not match glob patterns; use POSIX `case` or Bash `[[ ... == * ]]`.",
                    }
                )

            if LOCK_RM_RE.search(raw_code) and not consume_exemption(idx, "LINUX-SH-LOCK-RM-001", bound, used):
                findings.append(
                    {
                        "rule": "LINUX-SH-LOCK-RM-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{idx}",
                        "message": "Removing lock file breaks flock inode stability; keep lock files persistent.",
                    }
                )

            if STTY_RE.search(raw_code) and not consume_exemption(idx, "LINUX-SH-STTY-001", bound, used):
                findings.append(
                    {
                        "rule": "LINUX-SH-STTY-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{idx}",
                        "message": "Script calls `stty` on serial device; business serial ports should be configured via termios in owning service.",
                    }
                )

            if re.search(r"\bumount\s+-[A-Za-z]*l", unq_code):
                has_lazy_umount = True
            if re.search(r"\brm\s+-[A-Za-z]*r[A-Za-z]*f|\brm\s+-[A-Za-z]*f[A-Za-z]*r", unq_code):
                if (has_lazy_umount or re.search(r"rootfs|binary|chroot", raw_code, re.I)) and not has_mount_guard:
                    if not consume_exemption(idx, "LINUX-SH-RM-MOUNT-001", bound, used):
                        findings.append(
                            {
                                "rule": "LINUX-SH-RM-MOUNT-001",
                                "level": "REVIEW",
                                "location": f"{rel}:{idx}",
                                "message": "Recursive `rm -rf` on rootfs/chroot path (or after `umount -lf`) without `/proc/self/mountinfo` active-mount assertion.",
                            }
                        )

    for ex_ln, rid, _reason, _inline in valid_exempts:
        if (ex_ln, rid) not in used:
            findings.append(
                {
                    "rule": "LINUX-EXEMPT-STALE",
                    "level": "REVIEW",
                    "location": f"{rel}:{ex_ln}",
                    "message": f"Unused/stale linux-rules exemption for {rid}; remove if no longer needed.",
                }
            )
    return True


def is_extensionless_script(path: Path) -> bool:
    if path.suffix != "":
        return False
    try:
        with path.open("rb") as f:
            head = f.read(64)
    except OSError:
        return False
    return head.startswith(b"#!") and any(k in head for k in (b"sh", b"bash", b"python"))


def collect_files(target: Path) -> List[Path]:
    if target.is_file():
        return [target] if (target.suffix.lower() in MANAGED_EXTS or is_extensionless_script(target)) else []
    out: List[Path] = []
    for p in sorted(target.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(target).parts[:-1]):
            continue
        if p.suffix.lower() in MANAGED_EXTS or is_extensionless_script(p):
            out.append(p)
    return out


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Deterministic embedded Linux script/config checker.")
    parser.add_argument("target", type=Path, help="Directory or file to scan")
    parser.add_argument("--require-shell", action="store_true", help="Fail with exit 2 (BLOCKED) if bash/sh is unavailable")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    root = args.target if args.target.is_dir() else args.target.parent
    files = collect_files(args.target)
    findings: List[dict] = []
    notes: List[str] = []
    blocked = False
    for f in files:
        if not scan_file(f, root, args.require_shell, findings, notes):
            blocked = True

    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    if blocked:
        status = "BLOCKED"
    elif not files:
        status = "N/A"
    elif blocks:
        status = "FAIL"
    elif reviews:
        status = "REVIEW"
    else:
        status = "PASS"

    if args.format == "json":
        print(
            json.dumps(
                {
                    "status": status,
                    "files_scanned": len(files),
                    "block_count": len(blocks),
                    "review_count": len(reviews),
                    "notes": notes,
                    "findings": findings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"check_linux_scripts: {status} (files={len(files)}, block={len(blocks)}, review={len(reviews)})")
        for n in notes:
            print(f"  [NOTE] {n}")
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    if blocked:
        return 2
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
