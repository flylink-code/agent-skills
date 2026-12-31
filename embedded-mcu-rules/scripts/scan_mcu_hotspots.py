#!/usr/bin/env python3
"""Read-only MCU C/C++ hotspot scanner for embedded-mcu-rules.

All heuristic source patterns emit REVIEW (zero heuristic false-BLOCK);
invalid exemptions emit BLOCK (exit 1); stale exemptions emit REVIEW.
Inline exemption:
  // mcu-rules: allow <RULE_ID> reason: <why>

Exit codes:
  0: No BLOCK findings and no invalid exemptions
  1: One or more BLOCK findings (invalid exemptions)
  2: Usage or target path error
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Set, Tuple

C_EXTS = {".c", ".h", ".cpp", ".hpp", ".cc"}
SKIP_DIRS = {
    ".git",
    "build",
    "dist",
    "out",
    "third_party",
    "vendor",
    "node_modules",
    "__pycache__",
    "CMSIS",
    "HAL_Drivers",
    "STM32F4xx_HAL",
    "GD32H7xx_standard_peripheral",
}

KNOWN_RULES = {
    "MCU-UNDERFLOW-001",
    "MCU-WAIT-001",
    "MCU-VLA-001",
    "MCU-ISR-001",
    "MCU-JMP-001",
    "MCU-MEM-001",
}

ALLOW_RE = re.compile(r"mcu-rules:\s*allow\s+([A-Z0-9-]+)(?:\s+reason:\s*(.*))?$")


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


def splice_physical_lines(raw_text: str) -> Tuple[str, List[int], int]:
    """Perform C/C++ Translation Phase 2 backslash-newline splicing with exact 1-based physical line mapping.

    Tracks comments and normal string/char literals so `R"(` inside comments or strings never triggers raw-string mode,
    while preserving raw-string literal interiors verbatim per ISO [lex.phases].
    Returns (logical_text, char_phys_line, total_phys_lines).
    """
    text = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    out: List[str] = []
    phys_map: List[int] = []
    i = 0
    n = len(text)
    phys_ln = 1
    raw_delim: str | None = None
    in_line_comment = False
    in_block_comment = False
    in_str = ""

    def peek_logical_next(pos: int) -> Tuple[str, int]:
        """Return the next non-spliced character at or after `pos` and its index (skipping '\\\n' pairs)."""
        j = pos
        while j + 1 < n and text[j] == "\\" and text[j + 1] == "\n":
            j += 2
        return (text[j] if j < n else ""), j

    while i < n:
        ch = text[i]
        if raw_delim is not None:
            end_seq = ")" + raw_delim + '"'
            if text.startswith(end_seq, i):
                for c in end_seq:
                    out.append(c)
                    phys_map.append(phys_ln)
                i += len(end_seq)
                raw_delim = None
                continue
            out.append(ch)
            phys_map.append(phys_ln)
            if ch == "\n":
                phys_ln += 1
            i += 1
            continue

        # Phase 2: splice backslash-newline everywhere outside raw string literals (including inside comments/strings)
        if ch == "\\" and i + 1 < n and text[i + 1] == "\n":
            phys_ln += 1
            i += 2
            continue

        if in_line_comment:
            out.append(ch)
            phys_map.append(phys_ln)
            if ch == "\n":
                phys_ln += 1
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            out.append(ch)
            phys_map.append(phys_ln)
            if ch == "*":
                nxt_c, nxt_idx = peek_logical_next(i + 1)
                if nxt_c == "/":
                    # Advance across any spliced newlines between '*' and '/'
                    phys_ln += (nxt_idx - (i + 1)) // 2
                    out.append("/")
                    phys_map.append(phys_ln)
                    i = nxt_idx + 1
                    in_block_comment = False
                    continue
            if ch == "\n":
                phys_ln += 1
            i += 1
            continue

        if in_str:
            out.append(ch)
            phys_map.append(phys_ln)
            if ch == "\\":
                nxt_c, nxt_idx = peek_logical_next(i + 1)
                if nxt_c:
                    phys_ln += (nxt_idx - (i + 1)) // 2
                    out.append(nxt_c)
                    phys_map.append(phys_ln)
                    if nxt_c == "\n":
                        phys_ln += 1
                    i = nxt_idx + 1
                    continue
            elif ch == in_str:
                in_str = ""
            elif ch == "\n":
                phys_ln += 1
                in_str = ""
            i += 1
            continue

        # Normal code context: check comments, pp-numbers, raw strings, and normal strings/chars
        if ch == "/":
            nxt_c, nxt_idx = peek_logical_next(i + 1)
            if nxt_c == "/":
                out.append("/")
                phys_map.append(phys_ln)
                phys_ln += (nxt_idx - (i + 1)) // 2
                out.append("/")
                phys_map.append(phys_ln)
                i = nxt_idx + 1
                in_line_comment = True
                continue
            if nxt_c == "*":
                out.append("/")
                phys_map.append(phys_ln)
                phys_ln += (nxt_idx - (i + 1)) // 2
                out.append("*")
                phys_map.append(phys_ln)
                i = nxt_idx + 1
                in_block_comment = True
                continue

        prev_logical = out[-1] if out else ""
        if (not prev_logical or not (prev_logical.isalnum() or prev_logical == "_")) and ch in ("R", "L", "u", "U"):
            # Match ISO C++ raw string opener '(?:u8|u|U|L)?R"delim(' across Phase-2 backslash-newline splices
            raw_chars: List[Tuple[str, int]] = []
            cur_i = i
            cur_ln = phys_ln
            c_cur = ch
            raw_chars.append((c_cur, cur_ln))
            ok_raw = True
            if c_cur != "R":
                c_nxt, idx_nxt = peek_logical_next(cur_i + 1)
                cur_ln += (idx_nxt - (cur_i + 1)) // 2
                cur_i = idx_nxt
                if c_cur == "u" and c_nxt == "8":
                    raw_chars.append(("8", cur_ln))
                    c_nxt, idx_nxt = peek_logical_next(cur_i + 1)
                    cur_ln += (idx_nxt - (cur_i + 1)) // 2
                    cur_i = idx_nxt
                if c_nxt == "R":
                    raw_chars.append(("R", cur_ln))
                else:
                    ok_raw = False
            if ok_raw:
                c_q, idx_q = peek_logical_next(cur_i + 1)
                cur_ln += (idx_q - (cur_i + 1)) // 2
                cur_i = idx_q
                if c_q == '"':
                    raw_chars.append(('"', cur_ln))
                    delim_chars: List[str] = []
                    found_lparen = False
                    while len(delim_chars) <= 16:
                        c_d, idx_d = peek_logical_next(cur_i + 1)
                        cur_ln += (idx_d - (cur_i + 1)) // 2
                        cur_i = idx_d
                        if c_d == "(":
                            raw_chars.append(("(", cur_ln))
                            found_lparen = True
                            break
                        if not c_d or c_d.isspace() or c_d in (")", "\\") or len(delim_chars) == 16:
                            break
                        delim_chars.append(c_d)
                        raw_chars.append((c_d, cur_ln))
                    if found_lparen:
                        raw_delim = "".join(delim_chars)
                        for rc, rln in raw_chars:
                            out.append(rc)
                            phys_map.append(rln)
                        phys_ln = cur_ln
                        i = cur_i + 1
                        continue

        if (not prev_logical or not (prev_logical.isalnum() or prev_logical == "_")) and (
            ch.isdigit() or (ch == "." and peek_logical_next(i + 1)[0].isdigit())
        ):
            # Consume ISO C++17 pp-number across Phase-2 backslash-newline splices (e.g. 1\\\n'000)
            out.append(ch)
            phys_map.append(phys_ln)
            i += 1
            while i < n:
                c1, idx1 = peek_logical_next(i)
                if not c1:
                    break
                if c1 == "'":
                    c2, idx2 = peek_logical_next(idx1 + 1)
                    if c2 and (c2.isalnum() or c2 == "_"):
                        phys_ln += (idx1 - i) // 2
                        out.append("'")
                        phys_map.append(phys_ln)
                        phys_ln += (idx2 - (idx1 + 1)) // 2
                        out.append(c2)
                        phys_map.append(phys_ln)
                        i = idx2 + 1
                        continue
                    break
                if c1 in "eEpP":
                    c2, idx2 = peek_logical_next(idx1 + 1)
                    if c2 in "+-":
                        phys_ln += (idx1 - i) // 2
                        out.append(c1)
                        phys_map.append(phys_ln)
                        phys_ln += (idx2 - (idx1 + 1)) // 2
                        out.append(c2)
                        phys_map.append(phys_ln)
                        i = idx2 + 1
                        continue
                if c1.isalnum() or c1 in "_.":
                    phys_ln += (idx1 - i) // 2
                    out.append(c1)
                    phys_map.append(phys_ln)
                    i = idx1 + 1
                    continue
                break
            continue

        if ch in ('"', "'"):
            in_str = ch
            out.append(ch)
            phys_map.append(phys_ln)
            i += 1
            continue

        out.append(ch)
        phys_map.append(phys_ln)
        if ch == "\n":
            phys_ln += 1
        i += 1

    total_phys = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    if total_phys == 0 and text:
        total_phys = 1
    return "".join(out), phys_map, total_phys


def strip_c_comments_and_strings(
    raw_text: str,
) -> Tuple[str, str, List[int], List[str], List[Tuple[int, str, str, bool]], List[Tuple[int, str, str]]]:
    """Run Phase 2 splicing + Phase 3 comment/string stripping with exact physical line tracking.

    Returns:
      - logical_code: comments and string/char interiors blanked (same length as phys_map)
      - logical_nocomment: comments blanked, string/char interiors intact (same length as phys_map)
      - phys_map: 1-based physical line for each index in logical_code / logical_nocomment
      - phys_code_lines: per-physical-line code text (length == total_phys_lines) for line-based checks/exemptions
      - valid_exempts: (phys_line, rule, reason, is_inline)
      - invalid_exempts: (phys_line, rule, reason)
    """
    text, phys_map, total_phys = splice_physical_lines(raw_text)
    valid_exempts: List[Tuple[int, str, str, bool]] = []
    invalid_exempts: List[Tuple[int, str, str]] = []
    out: List[str] = []
    out_pp: List[str] = []
    phys_buckets: List[List[str]] = [[] for _ in range(max(total_phys, 1))]
    i = 0
    n = len(text)
    in_block = False
    in_str = ""
    raw_delim: str | None = None
    line_has_code_by_phys: Dict[int, bool] = {}

    def emit(ch_code: str, ch_pp: str, pos: int) -> None:
        out.append(ch_code)
        out_pp.append(ch_pp)
        if ch_code != "\n":
            pln = phys_map[pos]
            if 1 <= pln <= len(phys_buckets):
                phys_buckets[pln - 1].append(ch_code)

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        pln = phys_map[i]
        if raw_delim is not None:
            end_seq = ")" + raw_delim + '"'
            if text.startswith(end_seq, i):
                for k, c in enumerate(end_seq):
                    emit(" ", c, i + k)
                i += len(end_seq)
                raw_delim = None
            else:
                if ch == "\n":
                    emit("\n", "\n", i)
                else:
                    emit(" ", ch, i)
                i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                emit(" ", " ", i)
                emit(" ", " ", i + 1)
                i += 2
                in_block = False
            else:
                # Per ISO C/C++ Translation Phase 3, block comments (including multi-line ones) become whitespace, never newlines
                emit(" ", " ", i)
                i += 1
            continue
        if in_str:
            if ch == "\\" and i + 1 < n:
                if nxt == "\n":
                    emit(" ", "\\", i)
                    emit("\n", "\n", i + 1)
                else:
                    emit(" ", ch, i)
                    emit(" ", nxt, i + 1)
                i += 2
            elif ch == in_str:
                emit(ch, ch, i)
                in_str = ""
                i += 1
            else:
                if ch == "\n":
                    emit("\n", "\n", i)
                else:
                    emit(" ", ch, i)
                i += 1
            continue
        if ch == "/" and nxt == "/":
            end = text.find("\n", i)
            if end == -1:
                end = n
            comment = text[i + 2 : end].strip()
            m = ALLOW_RE.search(comment)
            if m:
                rid = m.group(1)
                reason = (m.group(2) or "").strip()
                if rid not in KNOWN_RULES or not reason:
                    invalid_exempts.append((pln, rid, reason))
                else:
                    valid_exempts.append((pln, rid, reason, line_has_code_by_phys.get(pln, False)))
            for k in range(i, end):
                emit(" ", " ", k)
            i = end
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            emit(" ", " ", i)
            emit(" ", " ", i + 1)
            i += 2
            continue
        if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and ch in ("R", "L", "u", "U"):
            m_raw = re.match(r'(?:u8|u|U|L)?R"([^\s()\\]{0,16})\(', text[i:])
            if m_raw:
                raw_delim = m_raw.group(1)
                line_has_code_by_phys[pln] = True
                for k in range(i, i + m_raw.end()):
                    emit(" ", text[k], k)
                i += m_raw.end()
                continue
        if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and (
            ch.isdigit() or (ch == "." and nxt.isdigit())
        ):
            end_num = consume_cpp_pp_number(text, i)
            line_has_code_by_phys[pln] = True
            for k in range(i, end_num):
                emit(text[k], text[k], k)
            i = end_num
            continue
        if ch in ('"', "'"):
            in_str = ch
            line_has_code_by_phys[pln] = True
            emit(ch, ch, i)
            i += 1
            continue
        if ch != "\n" and not ch.isspace():
            line_has_code_by_phys[pln] = True
        emit(ch, ch, i)
        i += 1

    phys_code_lines = ["".join(b) for b in phys_buckets] if total_phys > 0 else []
    return "".join(out), "".join(out_pp), phys_map, phys_code_lines, valid_exempts, invalid_exempts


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


UNDERFLOW_RE = re.compile(
    r"\(\s*([A-Za-z_]\w*)\s*<\s*[A-Za-z0-9_]+\s*\)\s*\|\|\s*\(\s*[A-Za-z_]\w*\s*>\s*(?:\(\s*size_t\s*\)\s*)?\(\s*([A-Za-z0-9_]+)\s*-\s*\1\s*\)",
    re.DOTALL,
)
HW_WAIT_COND_RE = re.compile(
    r"(?:->\s*(?:SR|ISR|STAT|CTL|CSR|FLAG)\b|_FLAG_|GET_FLAG|flag_get|IsActiveFlag)"
)
ALLOCA_RE = re.compile(r"\b(?:__builtin_)?alloca\s*\(")
MALLOC_RE = re.compile(r"\b(?:malloc|calloc|realloc|pvPortMalloc|rt_malloc)\s*\(")
ISR_BLOCKING_APIS = {"vTaskDelay", "vTaskDelayUntil", "rt_thread_mdelay", "rt_mutex_take", "HAL_Delay"}
IRQ_NAME_ID_RE = re.compile(r"^[A-Za-z_]\w*(?:_IRQHandler|_isr|_ISR)$")
IRQ_DECL_BAD_PUNC = {"=", ";", ",", "?", "<", ">", "<<", "<=", ">=", "!", "+", "-", "/", "&", "|", "^", "%", "~", ".", "->"}
IRQ_DECL_CTRL_KWS = {"if", "while", "for", "switch", "return", "case", "else", "sizeof", "typeof"}
IRQ_ATTR_KWS = {"__attribute__", "__declspec", "alignas"}
IRQ_POST_PARAM_ATTR_KWS = {"__attribute__", "__declspec", "noexcept", "throw", "alignas", "requires"}
ISR_UNEVAL_KWS = {"sizeof", "decltype", "alignof", "typeof", "__typeof__", "noexcept"}
ISR_DECL_SPEC_KWS = {
    "extern",
    "static",
    "inline",
    "void",
    "int",
    "char",
    "short",
    "long",
    "unsigned",
    "signed",
    "bool",
    "float",
    "double",
    "const",
    "volatile",
    "restrict",
    "struct",
    "union",
    "enum",
    "auto",
    "typename",
    "constexpr",
    "typedef",
}
ISR_EXPR_PREFIX_KWS = {
    "else",
    "do",
    "return",
    "throw",
    "co_return",
    "co_await",
    "case",
    "new",
    "delete",
    "if",
    "while",
    "for",
    "switch",
}
CONTAINER_KWS = {"namespace", "class", "struct", "union"}
DECL_KEEP_KWS = CONTAINER_KWS | {"extern"} | IRQ_DECL_CTRL_KWS
TOKEN_RE = re.compile(r"->|::|<<|<=|>=|[A-Za-z_]\w*|[{}()\[\];,=<>?!+&|^%~.:*/-]")
CPACR_ZERO_RE = re.compile(r"SCB\s*->\s*CPACR\s*=\s*(?:0[uUlL]*|0[xX]0+[uUlL]*)\s*;")
MAX_PP_STATES = 32


def _outer_parens_cover_all(expr: str) -> bool:
    """Return True iff expr starts with '(' and its matching ')' (ignoring literals/pp-numbers) is the last char."""
    if not (expr.startswith("(") and expr.endswith(")")):
        return False
    depth = 0
    i = 0
    n = len(expr)
    in_lit = ""
    while i < n:
        ch = expr[i]
        nxt = expr[i + 1] if i + 1 < n else ""
        if in_lit:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_lit:
                in_lit = ""
            i += 1
            continue
        if (i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] == "_")) and (
            ch.isdigit() or (ch == "." and nxt.isdigit())
        ):
            i = consume_cpp_pp_number(expr, i)
            continue
        if ch in ("'", '"'):
            in_lit = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i == n - 1
            if depth < 0:
                return False
        i += 1
    return False


def _strip_outer_parens(expr: str) -> str:
    expr = expr.strip()
    while _outer_parens_cover_all(expr):
        expr = expr[1:-1].strip()
    return expr


def _collapse_ws_outside_literals(text: str) -> str:
    """Collapse whitespace runs outside character/string literals without misreading C++14 digit separators."""
    out: List[str] = []
    i = 0
    n = len(text)
    in_lit = ""
    pending_space = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_lit:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_lit:
                in_lit = ""
            i += 1
            continue
        # Consume C++14/17 pp-numbers (including digit separators like 1'000) before checking quote chars
        if (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and (
            ch.isdigit() or (ch == "." and nxt.isdigit())
        ):
            if pending_space and out:
                out.append(" ")
            pending_space = False
            end_num = consume_cpp_pp_number(text, i)
            out.append(text[i:end_num])
            i = end_num
            continue
        if ch in ("'", '"'):
            if pending_space and out:
                out.append(" ")
            pending_space = False
            in_lit = ch
            out.append(ch)
            i += 1
            continue
        if ch.isspace():
            pending_space = True
            i += 1
            continue
        if pending_space and out:
            out.append(" ")
        pending_space = False
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_pp_literals(expr: str) -> str:
    """Replace character/string literals (including L/u/U/u8 encoding prefixes) with spaces while preserving pp-numbers."""
    out: List[str] = []
    i = 0
    n = len(expr)
    in_lit = ""
    while i < n:
        ch = expr[i]
        nxt = expr[i + 1] if i + 1 < n else ""
        if in_lit:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == in_lit:
                in_lit = ""
            out.append(" ")
            i += 1
            continue
        if (i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] == "_")) and (
            ch.isdigit() or (ch == "." and nxt.isdigit())
        ):
            end_num = consume_cpp_pp_number(expr, i)
            out.append(expr[i:end_num])
            i = end_num
            continue
        if (i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] == "_")) and ch in ("L", "u", "U"):
            m_enc = re.match(r"(?:u8|u|U|L)(?=['\"])", expr[i:])
            if m_enc:
                plen = m_enc.end()
                out.append(" " * (plen + 1))
                in_lit = expr[i + plen]
                i += plen + 1
                continue
        if ch in ("'", '"'):
            in_lit = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_pp_cond(kind: str, rest: str) -> Tuple[str, bool]:
    """Normalize a preprocessor condition into (key, want_true) preserving literal characters and operator precedence."""
    expr = _strip_outer_parens(_collapse_ws_outside_literals(rest.strip()))
    if kind == "ifdef":
        sym = expr.split(" ", 1)[0] if expr else ""
        return (f"defined({sym})", True) if sym else ("__UNKNOWN__", True)
    if kind == "ifndef":
        sym = expr.split(" ", 1)[0] if expr else ""
        return (f"defined({sym})", False) if sym else ("__UNKNOWN__", True)
    if re.fullmatch(r"0[uUlL]*|0[xX]0+[uUlL]*", expr):
        return ("__CONST__", False)
    if re.fullmatch(r"[1-9][0-9]*[uUlL]*|0[xX]0*[1-9A-Fa-f][0-9A-Fa-f]*[uUlL]*", expr):
        return ("__CONST__", True)
    # Only invert leading '!' when it governs the ENTIRE expression; defer bare '!ID' to macro atomicity check
    if expr.startswith("!"):
        rhs = expr[1:].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", rhs):
            return (f"__NOT_ID__:{rhs}", True)
        m_not_def = re.fullmatch(r"defined\s*\(\s*([A-Za-z_]\w*)\s*\)|defined\s+([A-Za-z_]\w*)", rhs)
        if m_not_def:
            sym = m_not_def.group(1) or m_not_def.group(2)
            return (f"defined({sym})", False)
        if re.fullmatch(r"0[uUlL]*|0[xX]0+[uUlL]*", rhs):
            return ("__CONST__", True)
        if re.fullmatch(r"[1-9][0-9]*[uUlL]*|0[xX]0*[1-9A-Fa-f][0-9A-Fa-f]*[uUlL]*", rhs):
            return ("__CONST__", False)
        if _outer_parens_cover_all(rhs):
            inner_key, inner_pol = normalize_pp_cond("if", rhs[1:-1])
            return (inner_key, not inner_pol)
    m_def = re.fullmatch(r"defined\s*\(\s*([A-Za-z_]\w*)\s*\)|defined\s+([A-Za-z_]\w*)", expr)
    if m_def:
        sym = m_def.group(1) or m_def.group(2)
        return (f"defined({sym})", True)
    return (expr if expr else "__UNKNOWN__", True)


def _classify_macro_atomicity(rhs: str, is_func_like: bool) -> Tuple[str, str]:
    """Classify whether '!M' is guaranteed to equal '!(M)' for a #define M rhs.

    Returns:
      - ('ALWAYS_ATOMIC', '') if '!M' is always safe regardless of inner macro redefinitions
      - ('ALIAS', target_id) if '!M' is safe iff target_id is atomic
      - ('NON_ATOMIC', '') otherwise (e.g. unparenthesized '1 && 0' or function-like macro)
    """
    if is_func_like:
        return ("NON_ATOMIC", "")
    s = rhs.strip()
    if not s:
        return ("NON_ATOMIC", "")
    if "##" in s:
        pasted = s
        while True:
            nxt = re.sub(r"([A-Za-z_]\w*)\s*##\s*([A-Za-z0-9_]+)", r"\1\2", pasted)
            if nxt == pasted:
                break
            pasted = nxt
        if "##" in pasted:
            return ("NON_ATOMIC", "")
        s = pasted.strip()
    if _outer_parens_cover_all(s):
        return ("ALWAYS_ATOMIC", "")
    if re.fullmatch(r"(?:0[xXbB][0-9A-Fa-f']+|0|[1-9][0-9']*)[uUlL]*", s):
        return ("ALWAYS_ATOMIC", "")
    if re.fullmatch(r"(?:u8|u|U|L)?'(?:\\.|[^'\\])+'", s):
        return ("ALWAYS_ATOMIC", "")
    if re.fullmatch(r"!?\s*(?:defined\s*\(\s*[A-Za-z_]\w*\s*\)|defined\s+[A-Za-z_]\w*)", s):
        return ("ALWAYS_ATOMIC", "")
    if re.fullmatch(r"[A-Za-z_]\w*", s):
        return ("ALIAS", s)
    return ("NON_ATOMIC", "")


def _extract_macro_rhs_deps(rhs: str, is_func_like: bool) -> frozenset[str]:
    """Extract referenced macro identifiers from a #define RHS (ignoring char/string literals).

    For completely resolved static object-like 'a ## b' pastes, extracts dependencies from the pasted token stream
    so mutating pre-paste operand names (e.g. 'A' in 'FEATURE_ ## A') does not cause false invalidation.
    Injects wildcard '*' only for function-like or unresolved dynamic token-pasting macros.
    """
    if "##" in rhs:
        pasted = rhs
        while True:
            nxt = re.sub(r"([A-Za-z_]\w*)\s*##\s*([A-Za-z0-9_]+)", r"\1\2", pasted)
            if nxt == pasted:
                break
            pasted = nxt
        if not is_func_like and "##" not in pasted:
            return frozenset(re.findall(r"\b[A-Za-z_]\w*\b", _strip_pp_literals(pasted)))
        deps: Set[str] = set(re.findall(r"\b[A-Za-z_]\w*\b", _strip_pp_literals(rhs)))
        deps.update(re.findall(r"\b[A-Za-z_]\w*\b", _strip_pp_literals(pasted)))
        deps.add("*")
        return frozenset(deps)
    return frozenset(re.findall(r"\b[A-Za-z_]\w*\b", _strip_pp_literals(rhs)))


def tokenize_c_code(
    logical_code: str, logical_nocomment: str, phys_map: List[int]
) -> List[Tuple[str, object, int]]:
    """Tokenize Phase-2 spliced & Phase-3 stripped logical text while mapping every token to its exact physical line."""
    tokens: List[Tuple[str, object, int]] = []
    n = len(logical_code)
    pos = 0
    while pos < n:
        nl = logical_code.find("\n", pos)
        end = n if nl == -1 else nl
        line_code = logical_code[pos:end]
        line_nc = logical_nocomment[pos:end]
        stripped_code = line_code.lstrip()
        if stripped_code.startswith("#"):
            hash_off = pos + (len(line_code) - len(stripped_code))
            pln = phys_map[hash_off] if hash_off < len(phys_map) else (phys_map[pos] if pos < len(phys_map) else 1)
            full_pp = line_nc.lstrip()
            m_pp = re.match(r"#\s*([A-Za-z_]\w*)(.*)$", full_pp)
            if m_pp:
                kw = m_pp.group(1)
                rest = m_pp.group(2).strip()
                if kw in {"if", "ifdef", "ifndef", "elif", "else", "endif"}:
                    cond = normalize_pp_cond(kw, rest) if kw in {"if", "ifdef", "ifndef", "elif"} else None
                    tokens.append(("PP", (kw, cond), pln))
                elif kw == "define":
                    m_mac = re.match(r"([A-Za-z_]\w*)(\([^)]*\))?(.*)$", rest)
                    if m_mac:
                        mac = m_mac.group(1)
                        is_func_like = m_mac.group(2) is not None
                        rhs_text = m_mac.group(3)
                        rhs_ids = _extract_macro_rhs_deps(rhs_text, is_func_like)
                        atom_info = _classify_macro_atomicity(rhs_text, is_func_like)
                        tokens.append(("PP_MUT", (mac, rhs_ids, atom_info), pln))
                elif kw == "undef":
                    m_mac = re.match(r"([A-Za-z_]\w*)", rest)
                    if m_mac:
                        tokens.append(("PP_MUT", (m_mac.group(1), None, ("NON_ATOMIC", "")), pln))
        else:
            for m in TOKEN_RE.finditer(line_code):
                tok = m.group(0)
                tok_off = pos + m.start()
                pln = phys_map[tok_off] if tok_off < len(phys_map) else 1
                if tok[0].isalpha() or tok[0] == "_":
                    tokens.append(("ID", tok, pln))
                else:
                    tokens.append(("PUNC", tok, pln))
        if nl == -1:
            break
        pos = nl + 1
    return tokens


def build_pp_ast(tokens: List[Tuple[str, object, int]]) -> List[object]:
    """Fold flat PP conditional directives into a nested tree of ('IF', branches, line) and token nodes."""
    root: List[object] = []
    stack: List[Tuple[List[Tuple[object, List[object]]], List[object], bool, int]] = []

    def cur_list() -> List[object]:
        return stack[-1][1] if stack else root

    for tok in tokens:
        if tok[0] == "PP":
            kw, cond = tok[1]  # type: ignore[misc]
            ln = tok[2]
            if kw in {"if", "ifdef", "ifndef"}:
                branch_nodes: List[object] = []
                branches: List[Tuple[object, List[object]]] = [(cond, branch_nodes)]
                stack.append((branches, branch_nodes, False, ln))
            elif kw == "elif":
                if stack:
                    branches, _prev, has_else, start_ln = stack[-1]
                    if not has_else:
                        new_nodes: List[object] = []
                        branches.append((cond, new_nodes))
                        stack[-1] = (branches, new_nodes, False, start_ln)
            elif kw == "else":
                if stack:
                    branches, _prev, has_else, start_ln = stack[-1]
                    if not has_else:
                        new_nodes = []
                        branches.append((None, new_nodes))
                        stack[-1] = (branches, new_nodes, True, start_ln)
            elif kw == "endif":
                if stack:
                    branches, _prev, has_else, start_ln = stack.pop()
                    if not has_else:
                        branches.append((None, []))
                    cur_list().append(("IF", branches, start_ln))
        else:
            cur_list().append(tok)

    while stack:
        branches, _prev, has_else, start_ln = stack.pop()
        if not has_else:
            branches.append((None, []))
        cur_list().append(("IF", branches, start_ln))

    return root


def _norm_decl_tok(kind: str, val: str) -> Tuple[str, str]:
    """Normalize non-keyword identifiers in decl_tokens so unrelated function names merge cleanly."""
    if kind == "ID" and val not in DECL_KEEP_KWS:
        return ("ID", "_ID")
    return (kind, val)


def is_valid_decl_prefix_tokens(prefix: Tuple[Tuple[str, str], ...]) -> bool:
    """Return True if declaration prefix tokens before `name(` are plausible for a C/C++ function definition."""
    depth = 0
    for kind, val in prefix:
        if kind == "PUNC":
            if val in IRQ_DECL_BAD_PUNC:
                return False
            if val == "(":
                depth += 1
            elif val == ")":
                depth -= 1
                if depth < 0:
                    return False
    if depth != 0:
        return False
    if prefix and prefix[-1][0] == "ID" and prefix[-1][1] in IRQ_DECL_CTRL_KWS:
        return False
    return True


def is_container_decl(decl_tokens: Tuple[Tuple[str, str], ...], saw_paren: bool) -> bool:
    ids = {val for kind, val in decl_tokens if kind == "ID"}
    if "namespace" in ids:
        return True
    if not saw_paren and ("extern" in ids or bool(ids & CONTAINER_KWS)):
        return True
    return False


class _IsrParseState:
    __slots__ = (
        "scope_stack",
        "decl_tokens",
        "saw_paren",
        "pending_irq_header",
        "in_trailing_ret",
        "post_param_tokens",
        "pending_blocking_api",
        "cand_irq_name",
        "pending_attr_kw",
        "pending_template_kw",
        "pending_lbracket",
        "mode",
        "skip_depth",
        "inner_paren_depth",
        "inner_brace_depth",
        "angle_param_is_type",
        "angle_in_default",
        "angle_at_param_start",
        "after_skip",
        "paren_decl_state",
        "isr_stmt_start",
        "isr_stmt_decl",
        "isr_stmt_has_decl_kw",
        "isr_seen_assign",
        "isr_pending_uneval_kw",
        "isr_prev_was_id",
        "isr_prev_was_scope",
        "isr_lparen_count",
        "isr_qual_lparen_count",
        "isr_paren_depth",
        "assumptions",
        "macro_deps",
        "atomic_macros",
        "always_atomic_macros",
    )

    def __init__(self) -> None:
        self.scope_stack: Tuple[str, ...] = ()
        self.decl_tokens: Tuple[Tuple[str, str], ...] = ()
        self.saw_paren: bool = False
        self.pending_irq_header: bool = False
        self.in_trailing_ret: bool = False
        self.post_param_tokens: Tuple[Tuple[str, str], ...] = ()
        self.pending_blocking_api: Tuple[str, int, int, bool] | None = None
        self.cand_irq_name: bool = False
        self.pending_attr_kw: bool = False
        self.pending_template_kw: bool = False
        self.pending_lbracket: bool = False
        self.mode: str = "NORMAL"  # NORMAL | SKIP_PAREN | SKIP_ANGLE | SKIP_ATTR_BRACKET
        self.skip_depth: int = 0
        self.inner_paren_depth: int = 0
        self.inner_brace_depth: int = 0
        self.angle_param_is_type: bool = False
        self.angle_in_default: bool = False
        self.angle_at_param_start: bool = True
        self.after_skip: str = ""  # "" | "IRQ_HEADER" | "KEEP_CAND_IRQ" | "POST_ATTR" | "MAYBE_PAREN_DECL" | "ISR_ATTR"
        self.paren_decl_state: str = ""
        self.isr_stmt_start: bool = True
        self.isr_stmt_decl: bool = False
        self.isr_stmt_has_decl_kw: bool = False
        self.isr_seen_assign: bool = False
        self.isr_pending_uneval_kw: bool = False
        self.isr_prev_was_id: bool = False
        self.isr_prev_was_scope: bool = False
        self.isr_lparen_count: int = 0
        self.isr_qual_lparen_count: int = 0
        self.isr_paren_depth: int = 0
        self.assumptions: Dict[str, bool] = {}
        self.macro_deps: Dict[str, frozenset[str]] = {}
        self.atomic_macros: Set[str] = set()
        self.always_atomic_macros: Set[str] = set()

    def clone(self) -> "_IsrParseState":
        s = _IsrParseState()
        s.scope_stack = self.scope_stack
        s.decl_tokens = self.decl_tokens
        s.saw_paren = self.saw_paren
        s.pending_irq_header = self.pending_irq_header
        s.in_trailing_ret = self.in_trailing_ret
        s.post_param_tokens = self.post_param_tokens
        s.pending_blocking_api = self.pending_blocking_api
        s.cand_irq_name = self.cand_irq_name
        s.pending_attr_kw = self.pending_attr_kw
        s.pending_template_kw = self.pending_template_kw
        s.pending_lbracket = self.pending_lbracket
        s.mode = self.mode
        s.skip_depth = self.skip_depth
        s.inner_paren_depth = self.inner_paren_depth
        s.inner_brace_depth = self.inner_brace_depth
        s.angle_param_is_type = self.angle_param_is_type
        s.angle_in_default = self.angle_in_default
        s.angle_at_param_start = self.angle_at_param_start
        s.after_skip = self.after_skip
        s.paren_decl_state = self.paren_decl_state
        s.isr_stmt_start = self.isr_stmt_start
        s.isr_stmt_decl = self.isr_stmt_decl
        s.isr_stmt_has_decl_kw = self.isr_stmt_has_decl_kw
        s.isr_seen_assign = self.isr_seen_assign
        s.isr_pending_uneval_kw = self.isr_pending_uneval_kw
        s.isr_prev_was_id = self.isr_prev_was_id
        s.isr_prev_was_scope = self.isr_prev_was_scope
        s.isr_lparen_count = self.isr_lparen_count
        s.isr_qual_lparen_count = self.isr_qual_lparen_count
        s.isr_paren_depth = self.isr_paren_depth
        s.assumptions = dict(self.assumptions)
        s.macro_deps = dict(self.macro_deps)
        s.atomic_macros = set(self.atomic_macros)
        s.always_atomic_macros = set(self.always_atomic_macros)
        return s

    def struct_key(self) -> Tuple[object, ...]:
        return (
            self.scope_stack,
            self.decl_tokens,
            self.saw_paren,
            self.pending_irq_header,
            self.in_trailing_ret,
            self.post_param_tokens,
            self.pending_blocking_api,
            self.cand_irq_name,
            self.pending_attr_kw,
            self.pending_template_kw,
            self.pending_lbracket,
            self.mode,
            self.skip_depth,
            self.inner_paren_depth,
            self.inner_brace_depth,
            self.angle_param_is_type,
            self.angle_in_default,
            self.angle_at_param_start,
            self.after_skip,
            self.paren_decl_state,
            self.isr_stmt_start,
            self.isr_stmt_decl,
            self.isr_stmt_has_decl_kw,
            self.isr_seen_assign,
            self.isr_pending_uneval_kw,
            self.isr_prev_was_id,
            self.isr_prev_was_scope,
            self.isr_lparen_count,
            self.isr_qual_lparen_count,
            self.isr_paren_depth,
        )

    def is_isr_relevant(self) -> bool:
        return (
            ("ISR_BODY" in self.scope_stack)
            or self.pending_irq_header
            or self.cand_irq_name
            or self.after_skip in {"IRQ_HEADER", "KEEP_CAND_IRQ", "MAYBE_PAREN_DECL"}
        )

    def reset_isr_stmt(self) -> None:
        self.pending_blocking_api = None
        self.pending_attr_kw = False
        self.pending_lbracket = False
        self.isr_stmt_start = True
        self.isr_stmt_decl = False
        self.isr_stmt_has_decl_kw = False
        self.isr_seen_assign = False
        self.isr_pending_uneval_kw = False
        self.isr_prev_was_id = False
        self.isr_prev_was_scope = False
        self.isr_lparen_count = 0
        self.isr_qual_lparen_count = 0
        self.isr_paren_depth = 0

    def reset_decl(self) -> None:
        self.decl_tokens = ()
        self.saw_paren = False
        self.pending_irq_header = False
        self.in_trailing_ret = False
        self.post_param_tokens = ()
        self.cand_irq_name = False
        self.pending_attr_kw = False
        self.pending_template_kw = False
        self.pending_lbracket = False
        self.paren_decl_state = ""

    def enter_skip_angle(self, after_skip: str) -> None:
        self.mode = "SKIP_ANGLE"
        self.skip_depth = 1
        self.inner_paren_depth = 0
        self.inner_brace_depth = 0
        self.angle_param_is_type = False
        self.angle_in_default = False
        self.angle_at_param_start = True
        self.after_skip = after_skip


def _merge_states(
    states: List[_IsrParseState],
    overflow_lines: List[int],
    ln: int,
    top_level: bool = False,
) -> List[_IsrParseState]:
    groups: Dict[Tuple[object, ...], List[_IsrParseState]] = {}
    order: List[Tuple[object, ...]] = []
    for st in states:
        k = st.struct_key()
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(st)
    merged: List[_IsrParseState] = []
    for k in order:
        grp = groups[k]
        rep = grp[0].clone()
        if len(grp) > 1:
            common = dict(grp[0].assumptions)
            merged_deps = dict(grp[0].macro_deps)
            common_atomic = set(grp[0].atomic_macros)
            common_always_atomic = set(grp[0].always_atomic_macros)
            for other in grp[1:]:
                common = {ck: cv for ck, cv in common.items() if other.assumptions.get(ck) == cv}
                for mk, mv in other.macro_deps.items():
                    merged_deps[mk] = merged_deps.get(mk, frozenset()) | mv
                common_atomic &= other.atomic_macros
                common_always_atomic &= other.always_atomic_macros
            rep.assumptions = common
            rep.macro_deps = merged_deps
            rep.atomic_macros = common_atomic
            rep.always_atomic_macros = common_always_atomic
        merged.append(rep)
    if (
        top_level
        and len(merged) == 1
        and not merged[0].scope_stack
        and not merged[0].pending_irq_header
        and not merged[0].decl_tokens
    ):
        merged[0].assumptions = {}
    elif len(merged) > MAX_PP_STATES:
        overflow_lines.append(ln)
        # Preserve ISR-relevant paths first so overflow never silently drops an ISR branch
        isr_states = [st for st in merged if st.is_isr_relevant()]
        other_states = [st for st in merged if not st.is_isr_relevant()]
        kept = (isr_states + other_states)[:MAX_PP_STATES]
        for st in kept:
            st.assumptions = {}
        merged = kept
    return merged


def _step_token(
    st: _IsrParseState,
    kind: str,
    val: str,
    ln: int,
    hits: Set[int],
) -> List[_IsrParseState]:
    """Advance one parser state by one token; returns 1 (or 2 on ambiguous template '<') resulting states."""
    if st.mode == "SKIP_PAREN":
        if st.after_skip == "MAYBE_PAREN_DECL":
            if kind == "PUNC" and val == "(":
                st.skip_depth += 1
                if st.paren_decl_state != "START":
                    st.paren_decl_state = "BAD"
            elif kind == "PUNC" and val == ")":
                st.skip_depth -= 1
                if st.skip_depth <= 0:
                    st.mode = "NORMAL"
                    st.skip_depth = 0
                    if st.paren_decl_state == "IRQ_MATCH":
                        st.cand_irq_name = True
                        st.saw_paren = False
                    st.after_skip = ""
                    st.paren_decl_state = ""
                elif st.paren_decl_state != "IRQ_MATCH":
                    st.paren_decl_state = "BAD"
            elif kind == "ID" and st.paren_decl_state in {"START", "QUAL"}:
                st.paren_decl_state = "IRQ_MATCH" if IRQ_NAME_ID_RE.match(val) else "QUAL_ID"
            elif kind == "PUNC" and val == "::" and st.paren_decl_state in {"START", "QUAL_ID"}:
                st.paren_decl_state = "QUAL"
            else:
                st.paren_decl_state = "BAD"
            return [st]
        if kind == "PUNC":
            if val == "(":
                st.skip_depth += 1
            elif val == ")":
                st.skip_depth -= 1
                if st.skip_depth <= 0:
                    st.mode = "NORMAL"
                    st.skip_depth = 0
                    if st.after_skip == "IRQ_HEADER":
                        st.pending_irq_header = True
                        st.in_trailing_ret = False
                        st.post_param_tokens = ()
                    elif st.after_skip == "ISR_UNEVAL":
                        st.isr_stmt_start = False
                        st.isr_stmt_decl = False
                        st.isr_prev_was_id = False
                        st.isr_prev_was_scope = False
                        st.isr_lparen_count = 0
                        st.isr_qual_lparen_count = 0
                    st.after_skip = ""
        return [st]

    if st.mode == "SKIP_ATTR_BRACKET":
        if kind == "PUNC":
            if val == "[":
                st.skip_depth += 1
            elif val == "]":
                st.skip_depth -= 1
                if st.skip_depth <= 0:
                    st.mode = "NORMAL"
                    st.skip_depth = 0
                    st.after_skip = ""
        return [st]

    if st.mode == "SKIP_ANGLE":
        if kind == "PUNC":
            if val in {"(", "["}:
                st.inner_paren_depth += 1
                return [st]
            if val in {")", "]"}:
                if st.inner_paren_depth > 0:
                    st.inner_paren_depth -= 1
                return [st]
            if val == "{":
                if st.inner_paren_depth > 0 or st.inner_brace_depth > 0:
                    st.inner_brace_depth += 1
                    return [st]
                # C++11 brace-init inside template arg/default (e.g. 'Bool<N < int{3}>>') vs unclosed '<' recovery
                brace_init_st = st.clone()
                brace_init_st.inner_brace_depth = 1
                st.mode = "NORMAL"
                st.skip_depth = 0
                st.inner_paren_depth = 0
                st.inner_brace_depth = 0
                st.after_skip = ""
                st.cand_irq_name = False
                return [brace_init_st] + _step_token(st, kind, val, ln, hits)
            if val == "}":
                if st.inner_brace_depth > 0:
                    st.inner_brace_depth -= 1
                return [st]
            if st.inner_paren_depth == 0 and st.inner_brace_depth == 0:
                if val == ";":
                    st.mode = "NORMAL"
                    st.skip_depth = 0
                    st.inner_paren_depth = 0
                    st.inner_brace_depth = 0
                    st.after_skip = ""
                    st.cand_irq_name = False
                    return _step_token(st, kind, val, ln, hits)
                if st.skip_depth == 1:
                    if val == ",":
                        st.angle_param_is_type = False
                        st.angle_in_default = False
                        st.angle_at_param_start = True
                        return [st]
                    if val == "=":
                        st.angle_in_default = True
                        st.angle_at_param_start = False
                        return [st]
                if val == "<":
                    # Any bare '<' inside SKIP_ANGLE may be either a nested template opener or a comparison
                    # (e.g. 'Bool<N < 3>>', 'typename T::type B = T::value < 3', 'bool B = N < 3'): fork conservatively
                    alt = st.clone()
                    st.skip_depth += 1
                    return [alt, st]
                if val == ">":
                    st.skip_depth -= 1
                    if st.skip_depth <= 0:
                        st.mode = "NORMAL"
                        st.skip_depth = 0
                        st.inner_paren_depth = 0
                        st.inner_brace_depth = 0
                        if st.after_skip == "KEEP_CAND_IRQ":
                            st.cand_irq_name = True
                        st.after_skip = ""
                    return [st]
        elif (
            kind == "ID"
            and st.inner_paren_depth == 0
            and st.inner_brace_depth == 0
            and st.skip_depth == 1
            and st.angle_at_param_start
        ):
            if val in {"typename", "class", "template"}:
                st.angle_param_is_type = True
            st.angle_at_param_start = False
        return [st]

    in_isr = "ISR_BODY" in st.scope_stack
    in_def_scope = (
        "FUNC_OR_BLOCK" not in st.scope_stack
        and "ISR_BODY" not in st.scope_stack
        and "BLOCK" not in st.scope_stack
    )

    if in_isr:
        if st.pending_lbracket:
            st.pending_lbracket = False
            if kind == "PUNC" and val == "[":
                st.mode = "SKIP_ATTR_BRACKET"
                st.skip_depth = 2
                st.after_skip = "ISR_ATTR"
                return [st]
            # Single '[' was array subscript, not C++11 '[[' attribute
            st.isr_stmt_start = False
            st.isr_stmt_decl = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = False
            st.isr_lparen_count = 0
            st.isr_qual_lparen_count = 0

        if st.pending_attr_kw:
            st.pending_attr_kw = False
            if kind == "PUNC" and val == "(":
                st.mode = "SKIP_PAREN"
                st.skip_depth = 1
                st.after_skip = "ISR_ATTR"
                return [st]

        if st.isr_pending_uneval_kw:
            st.isr_pending_uneval_kw = False
            if kind == "PUNC" and val == "(":
                st.mode = "SKIP_PAREN"
                st.skip_depth = 1
                st.after_skip = "ISR_UNEVAL"
                return [st]

        if st.pending_blocking_api is not None:
            api_name, api_ln, max_close, is_local_proto = st.pending_blocking_api
            if kind == "PUNC" and val == "(":
                if not (is_local_proto and st.isr_paren_depth == 0):
                    hits.add(api_ln)
                st.pending_blocking_api = None
                st.isr_paren_depth += 1
                st.isr_stmt_start = False
                if not (is_local_proto and st.isr_paren_depth == 1):
                    st.isr_stmt_decl = False
                st.isr_prev_was_id = False
                st.isr_prev_was_scope = False
                st.isr_lparen_count = 0
                st.isr_qual_lparen_count = 0
                return [st]
            if max_close > 0 and kind == "PUNC" and val == ")":
                st.pending_blocking_api = (api_name, api_ln, max_close - 1, is_local_proto)
                st.isr_paren_depth = max(0, st.isr_paren_depth - 1)
                st.isr_prev_was_id = False
                st.isr_prev_was_scope = False
                st.isr_stmt_start = False
                return [st]
            st.pending_blocking_api = None

        if kind == "PUNC" and val == "{":
            st.scope_stack = st.scope_stack + ("BLOCK",)
            st.reset_isr_stmt()
            return [st]
        if kind == "PUNC" and val == "}":
            st.scope_stack = st.scope_stack[:-1]
            st.reset_isr_stmt()
            if "ISR_BODY" not in st.scope_stack:
                st.reset_decl()
            return [st]
        if kind == "PUNC" and val in {";", ":"}:
            st.reset_isr_stmt()
            return [st]

        if kind == "PUNC" and val == "[":
            st.pending_lbracket = True
            return [st]
        if kind == "ID" and val in IRQ_ATTR_KWS:
            st.pending_attr_kw = True
            return [st]
        if kind == "ID" and val in ISR_UNEVAL_KWS:
            st.isr_pending_uneval_kw = True
            st.isr_stmt_start = False
            st.isr_stmt_decl = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = False
            st.isr_lparen_count = 0
            st.isr_qual_lparen_count = 0
            return [st]

        if kind == "PUNC" and val == "(":
            st.isr_paren_depth += 1
            if not st.isr_prev_was_id:
                st.isr_lparen_count += 1
            else:
                st.isr_lparen_count = 0
            st.isr_qual_lparen_count = 0
            st.isr_stmt_start = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = False
            return [st]

        if kind == "PUNC" and val == ")":
            st.isr_paren_depth = max(0, st.isr_paren_depth - 1)
            st.isr_lparen_count = 0
            st.isr_qual_lparen_count = 0
            st.isr_stmt_start = False
            if not (st.isr_paren_depth == 0 and st.isr_stmt_has_decl_kw and not st.isr_seen_assign):
                st.isr_stmt_decl = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = False
            return [st]

        if kind == "PUNC" and val == "::":
            if st.isr_qual_lparen_count > 0:
                st.isr_lparen_count = st.isr_qual_lparen_count
                st.isr_qual_lparen_count = 0
            st.isr_stmt_start = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = True
            return [st]

        if kind == "ID" and val in ISR_BLOCKING_APIS:
            is_local_proto = st.isr_stmt_decl and not st.isr_prev_was_scope
            st.pending_blocking_api = (val, ln, st.isr_lparen_count, is_local_proto)
            st.isr_lparen_count = 0
            st.isr_qual_lparen_count = 0
            st.isr_stmt_start = False
            st.isr_prev_was_id = True
            st.isr_prev_was_scope = False
            return [st]

        if kind == "PUNC" and val in {"*", "&"} and st.isr_lparen_count > 0:
            # Explicit dereference / address-of inside parenthesized callee: (*HAL_Delay)(1), (&HAL_Delay)(1)
            st.isr_stmt_start = False
            st.isr_prev_was_id = False
            st.isr_prev_was_scope = False
            if not st.isr_stmt_has_decl_kw or st.isr_paren_depth > 0:
                st.isr_stmt_decl = False
            return [st]

        prev_lparen = st.isr_lparen_count
        st.isr_lparen_count = 0
        st.isr_qual_lparen_count = 0
        st.isr_prev_was_scope = False
        if kind == "ID":
            if val in ISR_EXPR_PREFIX_KWS:
                st.isr_stmt_start = False
                st.isr_stmt_decl = False
                st.isr_prev_was_id = False
            else:
                if prev_lparen > 0:
                    st.isr_qual_lparen_count = prev_lparen
                if st.isr_paren_depth == 0 and val in ISR_DECL_SPEC_KWS and not st.isr_seen_assign:
                    st.isr_stmt_has_decl_kw = True
                if st.isr_stmt_start:
                    st.isr_stmt_decl = True
                st.isr_stmt_start = False
                st.isr_prev_was_id = True
        else:
            st.isr_stmt_start = False
            st.isr_prev_was_id = False
            if val == "=":
                st.isr_seen_assign = True
                st.isr_stmt_decl = False
            elif val == "*" and st.isr_stmt_has_decl_kw and not st.isr_seen_assign:
                pass
            elif val == "," and st.isr_paren_depth == 0 and st.isr_stmt_has_decl_kw and not st.isr_seen_assign:
                st.isr_stmt_decl = True
            else:
                st.isr_stmt_decl = False
        return [st]

    if not in_def_scope:
        st.pending_blocking_api = None
        if kind == "PUNC" and val == "{":
            st.scope_stack = st.scope_stack + ("BLOCK",)
        elif kind == "PUNC" and val == "}":
            st.scope_stack = st.scope_stack[:-1]
            if (
                "FUNC_OR_BLOCK" not in st.scope_stack
                and "ISR_BODY" not in st.scope_stack
                and "BLOCK" not in st.scope_stack
            ):
                st.reset_decl()
        return [st]

    # At file or container scope (extern "C" / namespace / class / struct / union)
    st.pending_blocking_api = None

    if st.pending_lbracket:
        st.pending_lbracket = False
        if kind == "PUNC" and val == "[":
            st.mode = "SKIP_ATTR_BRACKET"
            st.skip_depth = 2
            st.after_skip = ""
            return [st]
        if st.pending_irq_header:
            st.post_param_tokens = st.post_param_tokens + (("PUNC", "["),)
        else:
            st.decl_tokens = st.decl_tokens + (("PUNC", "["),)

    if st.pending_attr_kw:
        st.pending_attr_kw = False
        if kind == "PUNC" and val == "(":
            st.mode = "SKIP_PAREN"
            st.skip_depth = 1
            st.after_skip = "POST_ATTR" if st.pending_irq_header else ""
            return [st]

    if st.pending_template_kw:
        st.pending_template_kw = False
        if kind == "PUNC" and val == "<":
            st.enter_skip_angle("")
            return [st]

    if kind == "PUNC" and val == ";":
        st.reset_decl()
        return [st]

    if kind == "PUNC" and val == "}":
        if st.scope_stack:
            st.scope_stack = st.scope_stack[:-1]
        st.reset_decl()
        return [st]

    if kind == "PUNC" and val == "{":
        if st.pending_irq_header:
            st.scope_stack = st.scope_stack + ("ISR_BODY",)
            st.reset_isr_stmt()
        elif is_container_decl(st.decl_tokens, st.saw_paren):
            st.scope_stack = st.scope_stack + ("CONTAINER",)
        else:
            st.scope_stack = st.scope_stack + ("FUNC_OR_BLOCK",)
        st.reset_decl()
        return [st]

    if kind == "PUNC" and val == "[":
        st.pending_lbracket = True
        return [st]

    if kind == "ID" and val in IRQ_ATTR_KWS:
        st.pending_attr_kw = True
        return [st]

    if kind == "ID" and val == "template":
        st.pending_template_kw = True
        return [st]

    if st.pending_irq_header:
        if kind == "ID" and val in IRQ_POST_PARAM_ATTR_KWS:
            st.pending_attr_kw = True
            return [st]
        if kind == "PUNC" and val == "->":
            st.in_trailing_ret = True
            return [st]
        if kind == "PUNC" and val == "=":
            st.pending_irq_header = False
            st.in_trailing_ret = False
            st.decl_tokens = tuple(_norm_decl_tok(k, v) for k, v in st.post_param_tokens) + (("PUNC", "="),)
            st.post_param_tokens = ()
            st.cand_irq_name = False
            return [st]
        if st.in_trailing_ret:
            if kind == "PUNC" and val == "(":
                st.mode = "SKIP_PAREN"
                st.skip_depth = 1
                st.after_skip = "POST_ATTR"
                return [st]
            if kind == "PUNC" and val == "<":
                st.enter_skip_angle("")
                return [st]
            return [st]
        if kind == "PUNC" and val == "<" and st.post_param_tokens and st.post_param_tokens[-1][0] == "ID":
            keep_cand = bool(
                IRQ_NAME_ID_RE.match(st.post_param_tokens[-1][1])
                and is_valid_decl_prefix_tokens(st.post_param_tokens[:-1])
            )
            st.enter_skip_angle("KEEP_CAND_IRQ" if keep_cand else "")
            return [st]
        if kind == "PUNC" and val == "(":
            cand_name = st.post_param_tokens[-1] if st.post_param_tokens else None
            cand_prefix = st.post_param_tokens[:-1] if st.post_param_tokens else ()
            is_new_irq = bool(
                st.cand_irq_name
                or (
                    cand_name is not None
                    and cand_name[0] == "ID"
                    and IRQ_NAME_ID_RE.match(cand_name[1])
                    and is_valid_decl_prefix_tokens(cand_prefix)
                )
            )
            st.cand_irq_name = False
            st.mode = "SKIP_PAREN"
            st.skip_depth = 1
            if is_new_irq:
                st.pending_irq_header = False
                st.in_trailing_ret = False
                st.after_skip = "IRQ_HEADER"
            else:
                st.pending_irq_header = False
                st.in_trailing_ret = False
                st.decl_tokens = tuple(_norm_decl_tok(k, v) for k, v in st.post_param_tokens)
                st.saw_paren = True
                if is_valid_decl_prefix_tokens(st.decl_tokens):
                    st.after_skip = "MAYBE_PAREN_DECL"
                    st.paren_decl_state = "START"
                else:
                    st.after_skip = ""
            st.post_param_tokens = ()
            return [st]
        st.cand_irq_name = False
        # Keep only trailing declaration prefix tokens needed to detect a subsequent function signature
        if len(st.post_param_tokens) < 8:
            st.post_param_tokens = st.post_param_tokens + ((kind, val),)
        return [st]

    # Normal file/container declaration collection
    if st.cand_irq_name:
        if kind == "PUNC" and val == "<":
            st.cand_irq_name = False
            st.enter_skip_angle("KEEP_CAND_IRQ")
            return [st]
        if kind == "PUNC" and val == "(":
            st.cand_irq_name = False
            st.saw_paren = True
            st.mode = "SKIP_PAREN"
            st.skip_depth = 1
            st.after_skip = "IRQ_HEADER"
            return [st]
        st.cand_irq_name = False

    if kind == "PUNC" and val == "<" and st.decl_tokens and st.decl_tokens[-1][0] == "ID":
        st.enter_skip_angle("")
        return [st]

    if kind == "PUNC" and val == "(":
        can_be_paren_decl = (not st.saw_paren) and is_valid_decl_prefix_tokens(st.decl_tokens)
        st.saw_paren = True
        st.mode = "SKIP_PAREN"
        st.skip_depth = 1
        if can_be_paren_decl:
            st.after_skip = "MAYBE_PAREN_DECL"
            st.paren_decl_state = "START"
        else:
            st.after_skip = ""
        return [st]

    if kind == "ID" and IRQ_NAME_ID_RE.match(val) and is_valid_decl_prefix_tokens(st.decl_tokens):
        st.cand_irq_name = True
    # Normalize non-keyword identifiers so distinct non-ISR names merge in state deduplication
    norm_tok = _norm_decl_tok(kind, val)
    if len(st.decl_tokens) < 12:
        st.decl_tokens = st.decl_tokens + (norm_tok,)
    return [st]


def _eval_nodes(
    states: List[_IsrParseState],
    nodes: List[object],
    hits: Set[int],
    overflow_lines: List[int],
    top_level: bool = False,
) -> List[_IsrParseState]:
    cur = states
    for node in nodes:
        if node[0] == "IF":  # type: ignore[index]
            branches = node[1]  # type: ignore[index]
            if_ln = int(node[2])  # type: ignore[index]
            next_states: List[_IsrParseState] = []
            for st in cur:
                rem_assump = dict(st.assumptions)
                for cond, br_nodes in branches:
                    if cond is None:
                        b_st = st.clone()
                        b_st.assumptions = dict(rem_assump)
                        next_states.extend(_eval_nodes([b_st], br_nodes, hits, overflow_lines, top_level=False))
                        break
                    key, want_true = cond
                    if key.startswith("__NOT_ID__:"):
                        target_id = key[len("__NOT_ID__:") :]
                        if target_id in st.atomic_macros:
                            key = target_id
                            want_true = not want_true
                        else:
                            key = f"!{target_id}"
                    if key == "__CONST__":
                        if want_true:
                            b_st = st.clone()
                            b_st.assumptions = dict(rem_assump)
                            next_states.extend(_eval_nodes([b_st], br_nodes, hits, overflow_lines, top_level=False))
                            break
                        continue
                    if key != "__UNKNOWN__" and key in rem_assump:
                        if rem_assump[key] == want_true:
                            b_st = st.clone()
                            b_st.assumptions = dict(rem_assump)
                            next_states.extend(_eval_nodes([b_st], br_nodes, hits, overflow_lines, top_level=False))
                            break
                        continue
                    t_st = st.clone()
                    t_st.assumptions = dict(rem_assump)
                    if key != "__UNKNOWN__":
                        t_st.assumptions[key] = want_true
                    next_states.extend(_eval_nodes([t_st], br_nodes, hits, overflow_lines, top_level=False))
                    if key != "__UNKNOWN__":
                        rem_assump[key] = not want_true
            cur = _merge_states(next_states, overflow_lines, if_ln, top_level=top_level) if next_states else [_IsrParseState()]
        elif node[0] == "PP_MUT":  # type: ignore[index]
            mac_name, rhs_ids, atom_info = node[1]  # type: ignore[misc]
            atom_kind, atom_target = atom_info
            for st in cur:
                # Compute transitive reverse dependency closure for indirect value aliases (including dynamic '##' pastes '*')
                affected_val: Set[str] = {mac_name}
                changed = True
                while changed:
                    changed = False
                    for dep_mac, dep_refs in st.macro_deps.items():
                        if dep_mac not in affected_val and (("*" in dep_refs) or (dep_refs & affected_val)):
                            affected_val.add(dep_mac)
                            changed = True
                if rhs_ids is None:
                    st.macro_deps.pop(mac_name, None)
                else:
                    st.macro_deps[mac_name] = rhs_ids
                # Update macro atomicity safely: invalidate non-parenthesized dependents of mac_name
                for aff in affected_val:
                    if aff == mac_name or aff not in st.always_atomic_macros:
                        st.atomic_macros.discard(aff)
                st.always_atomic_macros.discard(mac_name)
                if atom_kind == "ALWAYS_ATOMIC":
                    st.atomic_macros.add(mac_name)
                    st.always_atomic_macros.add(mac_name)
                elif atom_kind == "ALIAS" and atom_target in st.atomic_macros:
                    st.atomic_macros.add(mac_name)
                if st.assumptions:
                    direct_re = re.compile(rf"\b{re.escape(mac_name)}\b")
                    indirect = affected_val - {mac_name}
                    ind_re = (
                        re.compile(r"\b(?:" + "|".join(re.escape(a) for a in indirect) + r")\b")
                        if indirect
                        else None
                    )
                    new_assump: Dict[str, bool] = {}
                    for k, v in st.assumptions.items():
                        k_clean = _strip_pp_literals(k)
                        # Direct mutation invalidates both defined(mac) and value uses (ignoring literals)
                        if direct_re.search(k_clean):
                            continue
                        # Indirect dependency mutation invalidates value uses, but NOT pure defined(ALIAS) existence checks
                        if ind_re is not None:
                            k_no_def = re.sub(r"\bdefined(?:\s*\(\s*[A-Za-z_]\w*\s*\)|\s+[A-Za-z_]\w*\b)", " ", k_clean)
                            if ind_re.search(k_no_def):
                                continue
                        new_assump[k] = v
                    st.assumptions = new_assump
        else:
            kind, val, ln = node  # type: ignore[misc]
            stepped: List[_IsrParseState] = []
            for st in cur:
                stepped.extend(_step_token(st, kind, val, ln, hits))
            cur = stepped
            if len(cur) > 1 and (len(cur) > MAX_PP_STATES or (kind == "PUNC" and val in {";", "}", ">"})):
                cur = _merge_states(cur, overflow_lines, ln, top_level=top_level)
    return cur


def find_isr_blocking_call_lines(
    logical_code: str, logical_nocomment: str, phys_map: List[int]
) -> Tuple[List[int], List[int]]:
    """Find line numbers of blocking RTOS/delay API calls inside real ISR bodies, plus any PP state-cap overflow lines."""
    tokens = tokenize_c_code(logical_code, logical_nocomment, phys_map)
    ast_nodes = build_pp_ast(tokens)
    hits: Set[int] = set()
    overflow_lines: List[int] = []
    _eval_nodes([_IsrParseState()], ast_nodes, hits, overflow_lines, top_level=True)
    return sorted(hits), sorted(set(overflow_lines))


def find_unbounded_hw_whiles(logical_code: str, phys_map: List[int]) -> List[int]:
    hits: List[int] = []
    for m in re.finditer(r"\bwhile\s*\(", logical_code):
        pos = m.end() - 1
        depth = 0
        i = pos
        n = len(logical_code)
        while i < n:
            if logical_code[i] == "(":
                depth += 1
            elif logical_code[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth != 0:
            continue
        cond = logical_code[pos + 1 : i]
        rest = logical_code[i + 1 :].lstrip()
        if not (rest.startswith(";") or re.match(r"^\{\s*\}", rest)):
            continue
        if HW_WAIT_COND_RE.search(cond):
            ln = phys_map[m.start()] if m.start() < len(phys_map) else 1
            hits.append(ln)
    return hits


def scan_file(path: Path, root: Path, findings: List[dict]) -> None:
    rel = path.relative_to(root).as_posix()
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    logical_code, logical_nocomment, phys_map, code_lines, valid_exempts, invalid_exempts = strip_c_comments_and_strings(raw)
    bound = bind_exemptions(code_lines, valid_exempts)
    used: Set[Tuple[int, str]] = set()

    for ln, rid, reason in invalid_exempts:
        findings.append(
            {
                "rule": "MCU-EXEMPT-INVALID",
                "level": "BLOCK",
                "location": f"{rel}:{ln}",
                "message": f"Invalid mcu-rules exemption (rule={rid!r}, reason={reason!r}).",
            }
        )

    for ln in find_unbounded_hw_whiles(logical_code, phys_map):
        if not consume_exemption(ln, "MCU-WAIT-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-WAIT-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{ln}",
                    "message": "Unbounded hardware status polling loop without visible timeout.",
                }
            )

    # Full-text multi-line underflow match mapped to exact physical start line
    for m_u in UNDERFLOW_RE.finditer(logical_code):
        match_ln = phys_map[m_u.start()] if m_u.start() < len(phys_map) else 1
        var, end_sym = m_u.group(1), m_u.group(2)
        prev_ctx = "\n".join(code_lines[max(0, match_ln - 5) : match_ln - 1])
        line_start_off = logical_code.rfind("\n", 0, m_u.start()) + 1
        same_line_prefix = logical_code[line_start_off : m_u.start()]
        guard_re = rf"\b{re.escape(var)}\s*(?:>=|>)\s*{re.escape(end_sym)}\b"
        if re.search(guard_re, prev_ctx) or re.search(guard_re, same_line_prefix):
            continue
        if not consume_exemption(match_ln, "MCU-UNDERFLOW-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-UNDERFLOW-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{match_ln}",
                    "message": "Range check computes (end - addr) before verifying addr < end (possible unsigned underflow bypass).",
                }
            )

    isr_hits, overflow_lines = find_isr_blocking_call_lines(logical_code, logical_nocomment, phys_map)
    for isr_ln in isr_hits:
        if not consume_exemption(isr_ln, "MCU-ISR-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-ISR-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{isr_ln}",
                    "message": "Potential blocking RTOS/delay call inside ISR handler.",
                }
            )
    for ov_ln in overflow_lines:
        if not consume_exemption(ov_ln, "MCU-ISR-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-ISR-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{ov_ln}",
                    "message": "Conditional-branch ISR analysis hit state cap (MAX_PP_STATES); review ISR paths manually.",
                }
            )

    alloca_seen: Set[int] = set()
    for m_a in ALLOCA_RE.finditer(logical_code):
        ln = phys_map[m_a.start()] if m_a.start() < len(phys_map) else 1
        if ln in alloca_seen:
            continue
        alloca_seen.add(ln)
        if not consume_exemption(ln, "MCU-VLA-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-VLA-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{ln}",
                    "message": "Stack dynamic allocation (alloca) breaks static stack analysis.",
                }
            )

    malloc_seen: Set[int] = set()
    for m_m in MALLOC_RE.finditer(logical_code):
        ln = phys_map[m_m.start()] if m_m.start() < len(phys_map) else 1
        if ln in malloc_seen:
            continue
        malloc_seen.add(ln)
        if not consume_exemption(ln, "MCU-MEM-001", bound, used):
            findings.append(
                {
                    "rule": "MCU-MEM-001",
                    "level": "REVIEW",
                    "location": f"{rel}:{ln}",
                    "message": "Dynamic memory allocation detected; verify init-only or OOM/leak safety.",
                }
            )

    cpacr_clear_ln = -1
    for idx, line in enumerate(code_lines, 1):
        if CPACR_ZERO_RE.search(line):
            cpacr_clear_ln = idx
        elif cpacr_clear_ln > 0 and (idx - cpacr_clear_ln) <= 15 and re.search(r"__set_CONTROL\s*\(\s*0", line):
            if not consume_exemption(idx, "MCU-JMP-001", bound, used):
                findings.append(
                    {
                        "rule": "MCU-JMP-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{idx}",
                        "message": "SCB->CPACR cleared to 0 before __set_CONTROL(0); clear CONTROL.FPCA before disabling FPU.",
                    }
                )
            cpacr_clear_ln = -1

    for ex_ln, rid, _reason, _inline in valid_exempts:
        if (ex_ln, rid) not in used:
            findings.append(
                {
                    "rule": "MCU-EXEMPT-STALE",
                    "level": "REVIEW",
                    "location": f"{rel}:{ex_ln}",
                    "message": f"Unused/stale mcu-rules exemption for {rid}; remove if no longer needed.",
                }
            )


def collect_files(target: Path, extra_skip: Set[str]) -> List[Path]:
    if target.is_file():
        return [target] if target.suffix.lower() in C_EXTS else []
    files: List[Path] = []
    skip = SKIP_DIRS | extra_skip
    for p in sorted(target.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in C_EXTS:
            continue
        if any(part in skip for part in p.relative_to(target).parts[:-1]):
            continue
        files.append(p)
    return files


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Read-only MCU C/C++ hotspot scanner.")
    parser.add_argument("target", type=Path, help="Source directory or C/C++ file")
    parser.add_argument("--exclude-dir", action="append", default=[], help="Extra directory names to skip")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    root = args.target if args.target.is_dir() else args.target.parent
    files = collect_files(args.target, set(args.exclude_dir))
    findings: List[dict] = []
    for f in files:
        scan_file(f, root, findings)

    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    if not files:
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
                    "findings": findings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"scan_mcu_hotspots: {status} (files={len(files)}, block={len(blocks)}, review={len(reviews)})")
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
