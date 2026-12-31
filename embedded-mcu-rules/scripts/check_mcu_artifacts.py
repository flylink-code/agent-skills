#!/usr/bin/env python3
"""Deterministic ELF/Map/HEX/contract artifact checker for embedded-mcu-rules.

Exit codes:
  0: PASS (all requested checks produced valid evidence with zero FAIL findings)
  1: FAIL (one or more blocking artifact violations)
  2: ERROR / BLOCKED (invalid CLI arguments, malformed/unparseable input, or missing evidence)
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

MAX_RTAB_ENTRIES = 4096
ADDR32_LIMIT = 0x100000000


def parse_int(text: str) -> int:
    return int(text.strip(), 0)


def parse_range(spec: str) -> Tuple[int, int]:
    if ":" not in spec:
        raise ValueError(f"range must be ADDR:SIZE, got {spec!r}")
    addr_s, size_s = spec.split(":", 1)
    addr = parse_int(addr_s)
    size = parse_int(size_s)
    if addr < 0 or size <= 0 or (addr + size) > ADDR32_LIMIT:
        raise ValueError(f"invalid 32-bit range {spec!r}")
    return addr, addr + size


def ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def parse_intel_hex(path: Path) -> Dict[int, int]:
    memory: Dict[int, int] = {}
    upper = 0
    saw_eof = False
    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if saw_eof:
            raise ValueError(f"{path}:{lineno}: trailing data after Intel HEX EOF record")
        if not line.startswith(":"):
            raise ValueError(f"{path}:{lineno}: invalid Intel HEX line")
        try:
            data = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: invalid hex digits") from exc
        if len(data) < 5:
            raise ValueError(f"{path}:{lineno}: truncated HEX record")
        count = data[0]
        if len(data) != count + 5:
            raise ValueError(f"{path}:{lineno}: HEX byte count mismatch")
        if (sum(data) & 0xFF) != 0:
            raise ValueError(f"{path}:{lineno}: HEX checksum mismatch")
        addr = (data[1] << 8) | data[2]
        rectype = data[3]
        payload = data[4 : 4 + count]

        if rectype == 0x00:
            if count == 0:
                raise ValueError(f"{path}:{lineno}: zero-length type-00 data record is not valid image payload")
            base = upper + addr
            if base + count > ADDR32_LIMIT:
                raise ValueError(f"{path}:{lineno}: address exceeds 32-bit space")
            for idx, b in enumerate(payload):
                a = base + idx
                if a in memory and memory[a] != b:
                    raise ValueError(
                        f"{path}:{lineno}: conflicting duplicate byte at 0x{a:08X} "
                        f"(0x{memory[a]:02X} vs 0x{b:02X})"
                    )
                memory[a] = b
        elif rectype == 0x01:
            if count != 0 or addr != 0:
                raise ValueError(f"{path}:{lineno}: malformed EOF record (count={count}, addr=0x{addr:04X})")
            saw_eof = True
        elif rectype == 0x02:
            if count != 2 or addr != 0:
                raise ValueError(f"{path}:{lineno}: malformed type-02 Extended Segment Address record")
            upper = ((payload[0] << 8) | payload[1]) << 4
        elif rectype == 0x03:
            if count != 4 or addr != 0:
                raise ValueError(f"{path}:{lineno}: malformed type-03 Start Segment Address record")
        elif rectype == 0x04:
            if count != 2 or addr != 0:
                raise ValueError(f"{path}:{lineno}: malformed type-04 Extended Linear Address record")
            upper = ((payload[0] << 8) | payload[1]) << 16
        elif rectype == 0x05:
            if count != 4 or addr != 0:
                raise ValueError(f"{path}:{lineno}: malformed type-05 Start Linear Address record")
        else:
            raise ValueError(f"{path}:{lineno}: unsupported Intel HEX record type 0x{rectype:02X}")

    if not saw_eof:
        raise ValueError(f"{path}: missing Intel HEX EOF record (:00000001FF)")
    if not memory:
        raise ValueError(f"{path}: Intel HEX image contains zero payload bytes")
    return memory


def read_u32_from_mem(mem: Dict[int, int], addr: int) -> Optional[int]:
    buf = bytearray()
    for i in range(4):
        if (addr + i) not in mem:
            return None
        buf.append(mem[addr + i])
    return struct.unpack("<I", buf)[0]


IAR_HEX_RE = r"0x[0-9A-Fa-f]+(?:'[0-9A-Fa-f]+)*"
IAR_SYM_RE = r"[A-Za-z_.?$][A-Za-z0-9_.?$:]*"
IAR_OBJ_TAIL_RE = (
    r"(?:"
    r"-\s*Linker created\s*-"
    r"|command line/config(?:\s+\[\d+\])?"
    r"|\S+\.(?:o|obj|a)(?:\([^)\s]+\))?(?:\s+\[\d+\])?"
    r")\s*$"
)


IAR_TYPE_WORDS = ("Code", "Data", "Const", "Number", "Zero", "--")


def _is_iar_type_prefix(tok: str) -> bool:
    return bool(tok) and any(tw.startswith(tok) for tw in IAR_TYPE_WORDS)


_LD_EXPR_TOK_RE = re.compile(
    r"\s*(?:"
    r"(?P<HEX>0[xX][0-9A-Fa-f]+[KMGkmg]?(?![A-Za-z0-9_]))"
    r"|(?P<DEC>[0-9]+[KMGkmg]?(?![A-Za-z0-9_]))"
    r"|(?P<ID>[A-Za-z_.$][A-Za-z0-9_.$]*)"
    r"|(?P<OP><<|>>|<=|>=|==|!=|&&|\|\||[+\-*/%&|^!~<>?:(),])"
    r")"
)
_LD_BIN_OPS = {
    "||", "&&", "|", "^", "&", "==", "!=", "<", "<=", ">", ">=", "<<", ">>", "+", "-", "*", "/", "%",
}
_LD_UNARY_OPS = {"+", "-", "!", "~"}
_LD_BUILTIN_ARITIES: Dict[str, Tuple[int, int]] = {
    "ABSOLUTE": (1, 1),
    "ADDR": (1, 1),
    "ALIGN": (1, 2),
    "ALIGNOF": (1, 1),
    "BLOCK": (1, 1),
    "CONSTANT": (1, 1),
    "DATA_SEGMENT_ALIGN": (2, 2),
    "DATA_SEGMENT_END": (1, 1),
    "DATA_SEGMENT_RELRO_END": (2, 2),
    "DEFINED": (1, 1),
    "LENGTH": (1, 1),
    "LOADADDR": (1, 1),
    "LOG2CEIL": (1, 1),
    "MAX": (2, 2),
    "MIN": (2, 2),
    "NEXT": (1, 1),
    "ORIGIN": (1, 1),
    "SEGMENT_START": (2, 2),
    "SIZEOF": (1, 1),
}


def _is_valid_ld_expr(expr: str) -> bool:
    """Validate GNU LD assignment RHS expression syntax iteratively (recursion-safe, builtin-arity-checked)."""
    tokens: List[Tuple[str, str]] = []
    pos = 0
    n = len(expr)
    while pos < n:
        if expr[pos].isspace():
            pos += 1
            continue
        m = _LD_EXPR_TOK_RE.match(expr, pos)
        if not m:
            return False
        kind = m.lastgroup
        assert kind is not None
        tokens.append((kind, m.group(kind)))
        pos = m.end()
    if not tokens:
        return False

    frames: List[List[object]] = []
    expect_operand = True
    idx = 0
    ntok = len(tokens)
    while idx < ntok:
        kind, val = tokens[idx]
        if expect_operand:
            if kind in {"HEX", "DEC"}:
                expect_operand = False
                idx += 1
            elif kind == "OP" and val in _LD_UNARY_OPS:
                idx += 1
            elif kind == "OP" and val == "(":
                frames.append(["PAREN"])
                idx += 1
            elif kind == "ID":
                if idx + 1 < ntok and tokens[idx + 1] == ("OP", "("):
                    arity = _LD_BUILTIN_ARITIES.get(val)
                    if arity is None:
                        return False
                    frames.append(["CALL", arity[0], arity[1], 1])
                    idx += 2
                else:
                    expect_operand = False
                    idx += 1
            else:
                return False
        else:
            if kind == "OP" and val in _LD_BIN_OPS:
                expect_operand = True
                idx += 1
            elif kind == "OP" and val == "?":
                frames.append(["TERNARY"])
                expect_operand = True
                idx += 1
            elif kind == "OP" and val == ":":
                if not frames or frames[-1][0] != "TERNARY":
                    return False
                frames.pop()
                expect_operand = True
                idx += 1
            elif kind == "OP" and val == ",":
                if not frames or frames[-1][0] != "CALL":
                    return False
                frames[-1][3] = int(frames[-1][3]) + 1  # type: ignore[arg-type]
                expect_operand = True
                idx += 1
            elif kind == "OP" and val == ")":
                if not frames or frames[-1][0] not in {"PAREN", "CALL"}:
                    return False
                fr = frames.pop()
                if fr[0] == "CALL":
                    min_a, max_a, argc = int(fr[1]), int(fr[2]), int(fr[3])  # type: ignore[arg-type]
                    if not (min_a <= argc <= max_a):
                        return False
                idx += 1
            else:
                return False
    return (not expect_operand) and (not frames)


def find_symbol_addresses_in_map(map_text: str) -> Tuple[Dict[str, int], Set[str], Set[str], Dict[str, str]]:
    map_text = map_text.lstrip("\ufeff")
    lines = map_text.splitlines()
    symbols: Dict[str, int] = {}
    removed: Set[str] = set()
    conflict_syms: Set[str] = set()
    corrupt_syms: Dict[str, str] = {}

    iar_section_hdr_re = re.compile(r"^\s*\*{3}\s+(.*?)\s*$")
    iar_banner_re = re.compile(r"IAR ELF Linker")
    iar_entry_col_hdr_re = re.compile(r"^\s*Entry\s+Address\s+Size\s+Type\s+Object\s*$")
    iar_entry_table_hdr_re = re.compile(r"^\s*(?:Entry\s+Address\b|-{3,}\s+-{3,})")
    iar_single_re = re.compile(
        rf"^\s*({IAR_SYM_RE})(?:\s+\{{[^}}]+\}})?\s+({IAR_HEX_RE})\s+(?:{IAR_HEX_RE}\s+)?"
        rf"(?:(?:Code|Data|Const|Number|Zero)\s+(?:Gb|Lc|Wk)\s+{IAR_OBJ_TAIL_RE}|--\s+(?:Gb|Lc|Wk)\s+{IAR_OBJ_TAIL_RE})"
    )
    iar_bad_single_re = re.compile(rf"^\s*({IAR_SYM_RE})(?:\s+\{{[^}}]+\}})?\s+\S")
    iar_wrap_head_re = re.compile(rf"^\s*({IAR_SYM_RE})(?:\s+\{{[^}}]+\}})?\s*$")
    iar_wrap_body_re = re.compile(
        rf"^\s+({IAR_HEX_RE})\s+(?:{IAR_HEX_RE}\s+)?"
        rf"(?:(?:Code|Data|Const|Number|Zero)\s+(?:Gb|Lc|Wk)\s+{IAR_OBJ_TAIL_RE}|--\s+(?:Gb|Lc|Wk)\s+{IAR_OBJ_TAIL_RE})"
    )
    iar_wrap_like_body_re = re.compile(
        r"^\s+0(?:[xX][0-9A-Fa-f']*)?\s+(?:0[xX][0-9A-Fa-f']*\s+)?([A-Za-z]+|-+)(?:\s+.*)?$"
    )
    iar_indented_zero_re = re.compile(r"^\s+0(?:[xX]|\s|$)")
    keil_sym_re = re.compile(
        r"^\s*([A-Za-z_.$][A-Za-z0-9_.$]*)\s+(0x[0-9A-Fa-f]+)\s+(?:Thumb Code|ARM Code|Data|Number|Section)\s+\d+\s+\S"
    )
    gcc_not_provided_re = re.compile(
        r"^\s*\[!provide\]\s+PROVIDE(?:_HIDDEN)?\s*\(\s*([A-Za-z_.$][A-Za-z0-9_.$]*)\s*=(.*)\)\s*$"
    )
    gcc_assign_any_re = re.compile(
        r"^\s*(0\S*)\s+(?:(PROVIDE(?:_HIDDEN)?)\s*\(\s*)?([A-Za-z_.$][A-Za-z0-9_.$]*)\s*=(.*)$"
    )
    gcc_provide_any_re = re.compile(
        r"^\s*(\S+)\s+PROVIDE(?:_HIDDEN)?(?:\s*\(\s*|\s+)([A-Za-z_.$][A-Za-z0-9_.$]*)(.*)$"
    )
    gcc_bad_addr_sym_re = re.compile(
        r"^\s*(0(?:[xX]\S*)?)\s+([A-Za-z_.$][A-Za-z0-9_.$]*)\s*$"
    )
    gcc_sym_re = re.compile(r"^\s*(0x[0-9A-Fa-f]+)\s+([A-Za-z_.$][A-Za-z0-9_.$]*)\s*$")
    mem_cfg_re = re.compile(r"^\s*\S+\s+0x[0-9A-Fa-f]+\s+0x[0-9A-Fa-f]+\s+[rwxail!]+\s*$")
    sym_hex_bad_re = re.compile(rf"^\s*({IAR_SYM_RE})(?:\s+\{{[^}}]+\}})?\s+0[xX]\S*(?:\s+.*)?$")
    iar_attr_trunc_re = re.compile(rf"^\s*({IAR_SYM_RE})\s+\{{[^}}]+\}}\s+\S")
    iar_trunc_prefix_re = re.compile(
        rf"^\s*({IAR_SYM_RE})(?:\s+\{{[^}}]+\}})?\s+(?:0(?:\s+.*)?$|\{{[^}}]*$)"
    )
    iar_attr_wrap_head_re = re.compile(rf"^\s*{IAR_SYM_RE}\s+\{{[^}}]+\}}(?:\s+.*)?$")

    def parse_gcc_assign(line_str: str) -> Optional[Tuple[bool, str, int]]:
        """Parse a GNU LD assignment line. Returns (is_valid, sym, addr) or None if not an assignment."""
        m_a = gcc_assign_any_re.match(line_str)
        if not m_a:
            return None
        addr_s = m_a.group(1)
        provide_kw = m_a.group(2)
        sym_name = m_a.group(3)
        rhs = m_a.group(4).strip()
        if not re.fullmatch(r"0x[0-9A-Fa-f]+", addr_s):
            return (False, sym_name, 0)
        addr_val = int(addr_s, 16)
        if not rhs:
            return (False, sym_name, addr_val)
        if provide_kw:
            depth = 1
            closed_early = False
            for idx_c, ch in enumerate(rhs):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth < 0:
                        return (False, sym_name, addr_val)
                    if depth == 0 and idx_c != len(rhs) - 1:
                        closed_early = True
            if depth != 0 or closed_early:
                return (False, sym_name, addr_val)
            expr = rhs[:-1].strip()
        else:
            expr = rhs
        return (_is_valid_ld_expr(expr), sym_name, addr_val)

    # Order-independent format pre-scan so wrapped or truncated entries before the first valid line are handled identically
    has_iar_sig = any(
        iar_section_hdr_re.match(l)
        or iar_banner_re.search(l)
        or iar_entry_col_hdr_re.match(l)
        or iar_single_re.match(l)
        or iar_wrap_body_re.match(l)
        or iar_attr_wrap_head_re.match(l)
        for l in lines
    )
    has_gnu_sig = any(
        (parse_gcc_assign(l) is not None and parse_gcc_assign(l)[0])  # type: ignore[index]
        or re.match(r"^\.[A-Za-z0-9_.-]+\s+0x[0-9A-Fa-f]+", l)
        for l in lines
    )

    in_iar_entry_list = False
    pending_iar_sym: Optional[str] = None
    pending_iar_ln = 0
    pending_bare_sym: Optional[str] = None
    pending_bare_ln = 0
    pending_bare_saw_blank = False

    def record(sym: str, addr: int) -> None:
        if sym in symbols and symbols[sym] != addr:
            conflict_syms.add(sym)
        else:
            symbols[sym] = addr

    def flush_pending_corrupt(reason: str) -> None:
        nonlocal pending_iar_sym, pending_iar_ln
        if pending_iar_sym is not None:
            corrupt_syms.setdefault(pending_iar_sym, f"map:{pending_iar_ln}: {reason}")
            pending_iar_sym = None
            pending_iar_ln = 0

    def flush_bare_corrupt(reason: str) -> None:
        nonlocal pending_bare_sym, pending_bare_ln, pending_bare_saw_blank
        if pending_bare_sym is not None:
            if has_iar_sig:
                corrupt_syms.setdefault(pending_bare_sym, f"map:{pending_bare_ln}: {reason}")
            pending_bare_sym = None
            pending_bare_ln = 0
            pending_bare_saw_blank = False

    for lineno, line in enumerate(lines, 1):
        m_sec = iar_section_hdr_re.match(line)
        if m_sec:
            flush_pending_corrupt("truncated IAR wrapped entry before next section")
            flush_bare_corrupt("truncated IAR wrapped entry before next section")
            in_iar_entry_list = m_sec.group(1).upper().startswith("ENTRY LIST")
            continue

        if not in_iar_entry_list and iar_entry_col_hdr_re.match(line):
            flush_pending_corrupt("truncated IAR wrapped entry before entry list header")
            flush_bare_corrupt("truncated IAR wrapped entry before entry list header")
            in_iar_entry_list = True
            continue

        if in_iar_entry_list:
            if pending_iar_sym is not None:
                m_iwb = iar_wrap_body_re.match(line)
                if m_iwb:
                    record(pending_iar_sym, int(m_iwb.group(1).replace("'", ""), 16))
                    pending_iar_sym = None
                    pending_iar_ln = 0
                    continue
                if not line.strip():
                    flush_pending_corrupt("truncated IAR wrapped entry followed by blank line")
                    continue
                if re.match(r"^\s+0[xX]", line):
                    flush_pending_corrupt(f"malformed/truncated IAR wrapped entry body {line.strip()!r}")
                    continue
                flush_pending_corrupt("truncated IAR wrapped entry missing address line")

            if not line.strip() or iar_entry_table_hdr_re.match(line):
                continue
            if line.lstrip().startswith("["):
                in_iar_entry_list = False
                continue

            m_iar = iar_single_re.match(line)
            if m_iar:
                sym = m_iar.group(1)
                if re.search(r"[A-Za-z_]", sym):
                    record(sym, int(m_iar.group(2).replace("'", ""), 16))
                continue

            m_iwh = iar_wrap_head_re.match(line)
            if m_iwh:
                sym = m_iwh.group(1)
                if re.search(r"[A-Za-z_]", sym):
                    pending_iar_sym = sym
                    pending_iar_ln = lineno
                continue

            m_bad = iar_bad_single_re.match(line)
            if m_bad:
                sym = m_bad.group(1)
                if re.search(r"[A-Za-z_]", sym):
                    corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated IAR entry {line.strip()!r}")
                continue
            continue

        # Outside explicit *** ENTRY LIST / Entry table header: resolve any buffered bare symbol line first
        if pending_bare_sym is not None:
            if not line.strip():
                pending_bare_saw_blank = True
                continue
            m_iwb = iar_wrap_body_re.match(line)
            if m_iwb:
                if not pending_bare_saw_blank:
                    record(pending_bare_sym, int(m_iwb.group(1).replace("'", ""), 16))
                else:
                    corrupt_syms.setdefault(
                        pending_bare_sym,
                        f"map:{pending_bare_ln}: truncated IAR wrapped entry separated by blank line",
                    )
                pending_bare_sym = None
                pending_bare_ln = 0
                pending_bare_saw_blank = False
                continue
            if iar_indented_zero_re.match(line):
                # Only let explicit GNU LD assignment / PROVIDE / non-IAR-type bad-addr GNU symbol lines fall through
                m_bad_g = gcc_bad_addr_sym_re.match(line)
                is_gnu_bad_sym = (
                    m_bad_g is not None
                    and not re.fullmatch(r"0x[0-9A-Fa-f]+", m_bad_g.group(1))
                    and not _is_iar_type_prefix(m_bad_g.group(2))
                )
                if gcc_assign_any_re.match(line) or gcc_provide_any_re.match(line) or is_gnu_bad_sym:
                    flush_bare_corrupt("truncated IAR wrapped entry missing address line")
                else:
                    m_gs = gcc_sym_re.match(line)
                    m_like = iar_wrap_like_body_re.match(line)
                    is_iar_body_frag = (
                        (m_like is not None and _is_iar_type_prefix(m_like.group(1)))
                        or (m_gs is not None and (_is_iar_type_prefix(m_gs.group(2)) or has_iar_sig))
                        or (m_gs is None)
                    )
                    if is_iar_body_frag:
                        corrupt_syms.setdefault(
                            pending_bare_sym,
                            f"map:{pending_bare_ln}: malformed/truncated IAR wrapped entry body {line.strip()!r}",
                        )
                        pending_bare_sym = None
                        pending_bare_ln = 0
                        pending_bare_saw_blank = False
                        continue
                    flush_bare_corrupt("truncated IAR wrapped entry missing address line")
            else:
                flush_bare_corrupt("truncated IAR wrapped entry missing address line")

        if not line.strip():
            continue

        rem = re.search(r"Removing\s+\S+\(([^)]+)\)", line)
        if rem:
            sec = rem.group(1)
            for tok in re.split(r"[.\s]+", sec):
                if tok:
                    removed.add(tok)
            continue
        # IAR Entry List single-line excerpt (must precede Keil so 'Data/Number Gb' never falls through to Keil)
        m_iar = iar_single_re.match(line)
        if m_iar:
            sym = m_iar.group(1)
            if re.search(r"[A-Za-z_]", sym):
                record(sym, int(m_iar.group(2).replace("'", ""), 16))
            continue
        # Explicit IAR '{Attr}' followed by truncated/malformed tail is unconditionally corrupt (even alongside GNU lines)
        m_attr_trunc = iar_attr_trunc_re.match(line)
        if m_attr_trunc:
            sym = m_attr_trunc.group(1)
            if re.search(r"[A-Za-z_]", sym):
                corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated IAR attributed entry {line.strip()!r}")
            continue
        # Keil AC6 / ARMCC5 (strict: requires decimal size column + object column)
        m_keil = keil_sym_re.match(line)
        if m_keil:
            record(m_keil.group(1), int(m_keil.group(2), 16))
            continue
        # Linker memory configuration rows (e.g. 'Memory 0x1234 0x100 rw') are not symbol entries
        if mem_cfg_re.match(line):
            continue
        # Any remaining '<Sym> 0x...' line that failed valid IAR and valid Keil is a corrupted/truncated symbol record
        m_bad_hex = sym_hex_bad_re.match(line)
        if m_bad_hex:
            sym = m_bad_hex.group(1)
            if re.search(r"[A-Za-z_]", sym):
                corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated symbol entry {line.strip()!r}")
            continue
        # Unconditionally catch address prefix truncation ('stub 0') or unclosed attribute truncation ('stub {Abs')
        m_trunc_pref = iar_trunc_prefix_re.match(line)
        if m_trunc_pref:
            sym = m_trunc_pref.group(1)
            if re.search(r"[A-Za-z_]", sym):
                corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated IAR entry {line.strip()!r}")
            continue
        # Genuine GNU LD non-provided '[!provide] PROVIDE (sym = expr)' record is neither defined nor corrupt
        m_np = gcc_not_provided_re.match(line)
        if m_np and _is_valid_ld_expr(m_np.group(2).strip()):
            continue
        # GNU LD symbol or assignment (strictly validated via iterative RHS parser & full PROVIDE/address checks)
        gcc_assign = parse_gcc_assign(line)
        if gcc_assign is not None:
            is_ok, sym, addr_val = gcc_assign
            if sym != ".":
                if is_ok:
                    record(sym, addr_val)
                else:
                    corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated GNU LD assignment {line.strip()!r}")
            continue
        m_prov_any = gcc_provide_any_re.match(line)
        if m_prov_any:
            sym = m_prov_any.group(2)
            if sym != ".":
                corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated GNU LD PROVIDE {line.strip()!r}")
            continue
        if not (has_iar_sig and not has_gnu_sig):
            m_gcc_sym = gcc_sym_re.match(line)
            if m_gcc_sym:
                sym = m_gcc_sym.group(2)
                if sym != ".":
                    record(sym, int(m_gcc_sym.group(1), 16))
                continue
        m_bad_addr_sym = gcc_bad_addr_sym_re.match(line)
        if m_bad_addr_sym and not re.fullmatch(r"0x[0-9A-Fa-f]+", m_bad_addr_sym.group(1)):
            sym = m_bad_addr_sym.group(2)
            if sym != ".":
                corrupt_syms.setdefault(sym, f"map:{lineno}: malformed/truncated GNU LD address {line.strip()!r}")
            continue
        # Buffer bare symbol line (indented or unindented) so wrapped IAR entries work regardless of header/indentation
        if line.strip():
            m_iwh = iar_wrap_head_re.match(line)
            if m_iwh:
                sym = m_iwh.group(1)
                if re.search(r"[A-Za-z_]", sym):
                    pending_bare_sym = sym
                    pending_bare_ln = lineno
                    pending_bare_saw_blank = False
                continue

    flush_pending_corrupt("truncated IAR wrapped entry at EOF")
    flush_bare_corrupt("truncated IAR wrapped entry at EOF")
    return symbols, removed, conflict_syms, corrupt_syms


def intervals_cover_range(intervals: List[Tuple[int, int]], start: int, end: int) -> bool:
    """Return True iff the union of half-open intervals [a, b) completely covers [start, end)."""
    if start >= end:
        return True
    relevant = sorted((a, b) for a, b in intervals if b > start and a < end)
    cursor = start
    for a, b in relevant:
        if a > cursor:
            return False
        if b > cursor:
            cursor = b
        if cursor >= end:
            return True
    return cursor >= end


def check_map_reserved_ranges(
    map_text: str, reserved_ranges: List[Tuple[int, int]], findings: List[dict]
) -> dict:
    map_text = map_text.lstrip("\ufeff")
    # Detect IAR map signature FIRST (before generic regexes)
    if re.search(r"IAR ELF Linker|\*\*\* PLACEMENT SUMMARY|\*\*\* INIT TABLE", map_text):
        return {
            "toolchain": "iar",
            "parsed_records": 0,
            "supported": False,
            "reason": "IAR init-table reserved-RAM proof is not implemented (UNVERIFIED); inspect IAR INIT TABLE manually.",
        }

    keil_2col_re = re.compile(
        r"^\s*(0x[0-9A-Fa-f]+)\s+(0x[0-9A-Fa-f]+)\s+(Data|Code|Zero|PAD)\s+(RW|RO)\s+\d+\s+(\S+)\s+(.*)$"
    )
    keil_3col_re = re.compile(
        r"^\s*(0x[0-9A-Fa-f]+)\s+(0x[0-9A-Fa-f]+|-)\s+(0x[0-9A-Fa-f]+)\s+(Data|Code|Zero|PAD)\s+(RW|RO)\s+\d+\s+(\S+)\s+(.*)$"
    )
    keil_pad_re = re.compile(
        r"^\s*(0x[0-9A-Fa-f]+)\s+(?:(?:0x[0-9A-Fa-f]+|-)\s+)?(0x[0-9A-Fa-f]+)\s+PAD\s*$"
    )
    keil_exec_re = re.compile(
        r"^\s*Execution Region\s+(\S+)\s+\((?:Exec\s+)?[Bb]ase:\s*(0x[0-9A-Fa-f]+)(?:,\s*Load\s+base:\s*(0x[0-9A-Fa-f]+))?,\s*Size:\s*(0x[0-9A-Fa-f]+)((?:,\s*[^)]*)?)\)\s*$"
    )
    keil_exec_prefix_re = re.compile(r"^\s*Execution Region\b")
    keil_boundary_re = re.compile(r"^\s*(?:Load Region\b|Image component sizes\b|={5,})")
    keil_bad_sec_re = re.compile(r"^\s*0[xX]\S*(?:\s*$|\s+(?:0(?:\S*)?|-(?:\s|$)))")
    gcc_data_dir_re = re.compile(
        r"^\s+0x[0-9A-Fa-f]+\s+0x[0-9A-Fa-f]+\s+(?:BYTE|SHORT|LONG|QUAD|SQUAD)\s+0x[0-9A-Fa-f]+(?:\s+.*)?$"
    )
    gcc_sec_re = re.compile(
        r"^(\.[A-Za-z0-9_.-]+)\s+(0x[0-9A-Fa-f]+)\s+(0x[0-9A-Fa-f]+)(?:\s+load address\s+(0x[0-9A-Fa-f]+))?(?:\s+(.*))?$"
    )
    gcc_bad_sec_re = re.compile(r"^(\.[A-Za-z0-9_.-]+)\s+0(?:[xX]|\s|$)")
    gcc_wrap_name_re = re.compile(r"^(\.[A-Za-z0-9_.-]+)\s*$")
    gcc_wrap_body_re = re.compile(
        r"^\s+(0x[0-9A-Fa-f]+)\s+(0x[0-9A-Fa-f]+)(?:\s+load address\s+(0x[0-9A-Fa-f]+))?(?:\s+(.*))?$"
    )
    gcc_bad_wrap_body_re = re.compile(r"^\s+0(?:[xX]|\s|$)")
    gcc_indented_wrap_name_re = re.compile(r"^\s+(?:\.[A-Za-z0-9_.*-]+|COMMON|\*fill\*)\s*$")
    gcc_indented_wrap_body_re = re.compile(
        r"^\s+0x[0-9A-Fa-f]+\s+0x[0-9A-Fa-f]+\s+\S+\.(?:o|obj|a)(?:\([^)]+\))?\s*$"
    )

    def _is_balanced_parens(s: str) -> bool:
        depth = 0
        for ch in s:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
        return depth == 0

    def _is_valid_empty_gcc_script_line(line_str: str) -> bool:
        s = line_str.strip()
        if not s or not line_str[:1].isspace():
            return False
        if re.fullmatch(r"\*\([^()]+\)", s):
            return True
        if re.fullmatch(r"(?:KEEP|SORT(?:_BY_NAME|_BY_ALIGNMENT|_BY_INIT_PRIORITY|_NONE)?)\s*\(.+\)", s):
            return _is_balanced_parens(s)
        if re.fullmatch(r"FILL\s*\(\s*0x[0-9A-Fa-f]+\s*\)", s):
            return True
        m_pr = re.fullmatch(r"PROVIDE(?:_HIDDEN)?\s*\(\s*([A-Za-z_.$][A-Za-z0-9_.$]*)\s*=(.+)\)", s)
        if m_pr:
            return _is_valid_ld_expr(m_pr.group(2).strip())
        return False

    def _is_valid_gcc_sec_tail(load_addr_val: Optional[str], tail_str: str) -> bool:
        if not tail_str:
            return True
        if load_addr_val is None and re.fullmatch(r"\S+\.(?:o|obj|a)(?:\([^)]+\))?", tail_str):
            return True
        return False

    _KEIL_EXEC_FLAGS = {
        "ABSOLUTE", "UNINIT", "FIXED", "PI", "OVERLAY", "EMPTY", "ZEROPAD", "NOCOMPRESS", "PROTECTED",
    }

    def _parse_keil_exec_attrs(attr_tail_str: str) -> Optional[Set[str]]:
        if not attr_tail_str.strip():
            return set()
        if not attr_tail_str.lstrip().startswith(","):
            return None
        rest = attr_tail_str.lstrip()[1:]
        flags: Set[str] = set()
        for raw_part in rest.split(","):
            part = raw_part.strip()
            if not part:
                return None
            if part in _KEIL_EXEC_FLAGS:
                flags.add(part)
            elif re.fullmatch(r"Max:\s*0x[0-9A-Fa-f]+", part):
                continue
            elif re.fullmatch(r"COMPRESSED(?:\[0x[0-9A-Fa-f]+\])?", part):
                flags.add("COMPRESSED")
            elif re.fullmatch(r"(?:ALIGN|FILL)\s+(?:0x[0-9A-Fa-f]+|\d+)", part):
                continue
            else:
                return None
        return flags

    lines = map_text.splitlines()
    parsed_keil = 0
    parsed_gcc = 0
    pending_gcc_sec: Optional[Tuple[str, int]] = None
    prev_indented_gcc_sec = False
    in_uninit_exec_region = False
    cur_ambiguous_region: Optional[Tuple[str, int, int]] = None
    cur_region_covered: List[Tuple[int, int]] = []
    unexplained_overlap_regions: List[str] = []
    malformed_records: List[str] = []

    def flush_pending_gcc_sec(reason: str) -> None:
        nonlocal pending_gcc_sec
        if pending_gcc_sec is not None:
            sname, sln = pending_gcc_sec
            malformed_records.append(f"map:{sln}: {reason} ({sname!r})")
            pending_gcc_sec = None

    def finalize_ambiguous_region() -> None:
        nonlocal cur_ambiguous_region, cur_region_covered
        if cur_ambiguous_region is not None:
            rname, rbase, rend = cur_ambiguous_region
            for r_start, r_end in reserved_ranges:
                ov_start = max(rbase, r_start)
                ov_end = min(rend, r_end)
                if ov_start < ov_end and not intervals_cover_range(cur_region_covered, ov_start, ov_end):
                    unexplained_overlap_regions.append(
                        f"{rname} overlap [0x{ov_start:08X}..0x{ov_end:08X})"
                    )
        cur_ambiguous_region = None
        cur_region_covered = []

    for lineno, line in enumerate(lines, 1):
        was_indented_gcc_sec = prev_indented_gcc_sec
        prev_indented_gcc_sec = False

        if pending_gcc_sec is not None:
            m_gb = gcc_wrap_body_re.match(line)
            sec_name, sec_ln = pending_gcc_sec
            if m_gb:
                pending_gcc_sec = None
                tail = (m_gb.group(4) or "").strip()
                load_addr = m_gb.group(3)
                if not _is_valid_gcc_sec_tail(load_addr, tail):
                    malformed_records.append(
                        f"map:{lineno}: malformed/truncated GNU LD section tail for {sec_name} ({line.strip()!r})"
                    )
                    continue
                parsed_gcc += 1
                vma = int(m_gb.group(1), 16)
                size = int(m_gb.group(2), 16)
                if size > 0 and (load_addr is not None or sec_name in {".bss", ".data"}):
                    for r_start, r_end in reserved_ranges:
                        if ranges_overlap(vma, vma + size, r_start, r_end):
                            findings.append(
                                {
                                    "rule": "MCU-BOOT-HANDOFF-003",
                                    "severity": "P0",
                                    "status": "FAIL",
                                    "location": f"map:{lineno}",
                                    "message": (
                                        f"GNU LD initialized section {sec_name} [0x{vma:08X}..0x{vma+size:08X}) "
                                        f"overlaps reserved RAM [0x{r_start:08X}..0x{r_end:08X})."
                                    ),
                                }
                            )
                continue
            if gcc_bad_wrap_body_re.match(line):
                pending_gcc_sec = None
                malformed_records.append(
                    f"map:{lineno}: malformed/truncated GNU LD wrapped section body for {sec_name} ({line.strip()!r})"
                )
                continue
            if _is_valid_empty_gcc_script_line(line):
                # Genuine GNU LD empty output section (e.g. '.ARM.extab\n *(.ARM.extab*)')
                pending_gcc_sec = None
                continue
            if not line.strip():
                flush_pending_gcc_sec("truncated GNU LD wrapped section header followed by blank line")
                continue
            flush_pending_gcc_sec("truncated GNU LD wrapped section header missing address/size line")

        if keil_boundary_re.match(line):
            finalize_ambiguous_region()
            in_uninit_exec_region = False
            continue

        m_ke = keil_exec_re.match(line)
        ke_attrs = _parse_keil_exec_attrs(m_ke.group(5) or "") if m_ke else None
        if m_ke and ke_attrs is not None:
            finalize_ambiguous_region()
            parsed_keil += 1
            reg_name = m_ke.group(1)
            exec_base = int(m_ke.group(2), 16)
            load_base_s = m_ke.group(3)
            size = int(m_ke.group(4), 16)
            # Only inspect validated standalone attribute flags inside parentheses, never the region name or Max value!
            is_uninit = "UNINIT" in ke_attrs
            in_uninit_exec_region = is_uninit
            if size > 0 and not is_uninit:
                overlaps_reserved = any(
                    ranges_overlap(exec_base, exec_base + size, r_start, r_end)
                    for r_start, r_end in reserved_ranges
                )
                if overlaps_reserved and load_base_s is not None:
                    for r_start, r_end in reserved_ranges:
                        if ranges_overlap(exec_base, exec_base + size, r_start, r_end):
                            findings.append(
                                {
                                    "rule": "MCU-BOOT-HANDOFF-002",
                                    "severity": "P0",
                                    "status": "FAIL",
                                    "location": f"map:{lineno}",
                                    "message": (
                                        f"Execution Region {reg_name} [0x{exec_base:08X}..0x{exec_base+size:08X}) "
                                        f"has Load base {load_base_s} without UNINIT attribute and overlaps reserved RAM "
                                        f"[0x{r_start:08X}..0x{r_end:08X})."
                                    ),
                                }
                            )
                elif overlaps_reserved and load_base_s is None:
                    # Must have section-level proof inside this region; otherwise return BLOCKED
                    cur_ambiguous_region = (reg_name, exec_base, exec_base + size)
            continue

        if keil_exec_prefix_re.match(line):
            finalize_ambiguous_region()
            in_uninit_exec_region = False
            malformed_records.append(f"map:{lineno}: malformed/truncated Keil Execution Region header {line.strip()!r}")
            continue

        m_k3 = keil_3col_re.match(line)
        if m_k3:
            parsed_keil += 1
            base = int(m_k3.group(1), 16)
            size = int(m_k3.group(3), 16)
            sec_kind = m_k3.group(4)
            sec_name = m_k3.group(6)
            if size > 0:
                cur_region_covered.append((base, base + size))
            if size > 0 and (sec_kind in {"Data", "Code"} or (sec_kind == "Zero" and not in_uninit_exec_region)):
                for r_start, r_end in reserved_ranges:
                    if ranges_overlap(base, base + size, r_start, r_end):
                        findings.append(
                            {
                                "rule": "MCU-BOOT-HANDOFF-001",
                                "severity": "P0",
                                "status": "FAIL",
                                "location": f"map:{lineno}",
                                "message": (
                                    f"Startup-initialized {sec_kind} section {sec_name} "
                                    f"[0x{base:08X}..0x{base+size:08X}) overlaps reserved RAM "
                                    f"[0x{r_start:08X}..0x{r_end:08X})."
                                ),
                            }
                        )
            continue

        m_k2 = keil_2col_re.match(line)
        if m_k2:
            parsed_keil += 1
            base = int(m_k2.group(1), 16)
            size = int(m_k2.group(2), 16)
            sec_kind = m_k2.group(3)
            sec_name = m_k2.group(5)
            if size > 0:
                cur_region_covered.append((base, base + size))
            if size > 0 and (sec_kind in {"Data", "Code"} or (sec_kind == "Zero" and not in_uninit_exec_region)):
                for r_start, r_end in reserved_ranges:
                    if ranges_overlap(base, base + size, r_start, r_end):
                        findings.append(
                            {
                                "rule": "MCU-BOOT-HANDOFF-001",
                                "severity": "P0",
                                "status": "FAIL",
                                "location": f"map:{lineno}",
                                "message": (
                                    f"Startup-initialized {sec_kind} section {sec_name} "
                                    f"[0x{base:08X}..0x{base+size:08X}) overlaps reserved RAM "
                                    f"[0x{r_start:08X}..0x{r_end:08X})."
                                ),
                            }
                        )
            continue

        m_kpad = keil_pad_re.match(line)
        if m_kpad:
            parsed_keil += 1
            base = int(m_kpad.group(1), 16)
            size = int(m_kpad.group(2), 16)
            if size > 0:
                cur_region_covered.append((base, base + size))
            continue

        if was_indented_gcc_sec and gcc_indented_wrap_body_re.match(line):
            continue

        if gcc_data_dir_re.match(line):
            continue

        if keil_bad_sec_re.match(line):
            malformed_records.append(f"map:{lineno}: malformed/truncated Keil section record {line.strip()!r}")
            continue

        m_gc = gcc_sec_re.match(line)
        if m_gc:
            sec_name = m_gc.group(1)
            load_addr = m_gc.group(4)
            tail = (m_gc.group(5) or "").strip()
            if not _is_valid_gcc_sec_tail(load_addr, tail):
                malformed_records.append(
                    f"map:{lineno}: malformed/truncated GNU LD section tail for {sec_name} ({line.strip()!r})"
                )
                continue
            parsed_gcc += 1
            vma = int(m_gc.group(2), 16)
            size = int(m_gc.group(3), 16)
            if size > 0 and (load_addr is not None or sec_name in {".bss", ".data"}):
                for r_start, r_end in reserved_ranges:
                    if ranges_overlap(vma, vma + size, r_start, r_end):
                        findings.append(
                            {
                                "rule": "MCU-BOOT-HANDOFF-003",
                                "severity": "P0",
                                "status": "FAIL",
                                "location": f"map:{lineno}",
                                "message": (
                                    f"GNU LD initialized section {sec_name} [0x{vma:08X}..0x{vma+size:08X}) "
                                    f"overlaps reserved RAM [0x{r_start:08X}..0x{r_end:08X})."
                                ),
                            }
                        )
            continue

        if gcc_bad_sec_re.match(line):
            malformed_records.append(f"map:{lineno}: malformed/truncated GNU LD section record {line.strip()!r}")
            continue

        m_gw = gcc_wrap_name_re.match(line)
        if m_gw:
            pending_gcc_sec = (m_gw.group(1), lineno)
            continue

        if gcc_indented_wrap_name_re.match(line):
            prev_indented_gcc_sec = True

    flush_pending_gcc_sec("truncated GNU LD wrapped section header at EOF")
    finalize_ambiguous_region()
    if malformed_records:
        tc = "keil" if parsed_keil > 0 else ("gnu-ld" if parsed_gcc > 0 else "unknown")
        return {
            "toolchain": tc,
            "parsed_records": parsed_keil + parsed_gcc,
            "supported": False,
            "reason": "Malformed/truncated section or region record(s) in map: " + "; ".join(malformed_records[:5]),
        }
    if unexplained_overlap_regions:
        return {
            "toolchain": "keil",
            "parsed_records": parsed_keil,
            "supported": False,
            "reason": (
                "Overlapping Keil Execution Region(s) lack Load base, UNINIT attribute, and section-level records: "
                + ", ".join(unexplained_overlap_regions)
            ),
        }
    if parsed_keil > 0:
        return {"toolchain": "keil", "parsed_records": parsed_keil, "supported": True}
    if parsed_gcc > 0:
        return {
            "toolchain": "gnu-ld",
            "parsed_records": parsed_gcc,
            "supported": True,
            "note": "GNU LD startup zero-init outside standard .bss/.data should also be verified against startup assembly.",
        }
    return {
        "toolchain": "unknown",
        "parsed_records": 0,
        "supported": False,
        "reason": "No recognized Keil or GNU LD section records parsed from map file.",
    }


def check_hex_reserved_and_region_table(
    hex_mem: Dict[int, int],
    reserved_ranges: List[Tuple[int, int]],
    region_table_bounds: Optional[Tuple[int, int]],
    findings: List[dict],
) -> Optional[str]:
    for r_start, r_end in reserved_ranges:
        hit = [a for a in hex_mem.keys() if r_start <= a < r_end]
        if hit:
            findings.append(
                {
                    "rule": "MCU-BOOT-HEX-001",
                    "severity": "P0",
                    "status": "FAIL",
                    "location": f"hex:0x{min(hit):08X}",
                    "message": (
                        f"HEX image directly loads {len(hit)} byte(s) into reserved RAM "
                        f"[0x{r_start:08X}..0x{r_end:08X})."
                    ),
                }
            )

    if region_table_bounds is not None:
        tb_start, tb_end = region_table_bounds
        if (
            tb_start < 0
            or tb_end <= tb_start
            or tb_end > ADDR32_LIMIT
            or (tb_end - tb_start) % 16 != 0
            or ((tb_end - tb_start) // 16) > MAX_RTAB_ENTRIES
        ):
            return (
                f"Invalid Region$$Table bounds [0x{tb_start:08X}..0x{tb_end:08X}) "
                f"(must be positive 32-bit range, multiple of 16 bytes, <= {MAX_RTAB_ENTRIES} entries)."
            )
        for entry_addr in range(tb_start, tb_end, 16):
            src = read_u32_from_mem(hex_mem, entry_addr)
            dst = read_u32_from_mem(hex_mem, entry_addr + 4)
            length = read_u32_from_mem(hex_mem, entry_addr + 8)
            handler = read_u32_from_mem(hex_mem, entry_addr + 12)
            if src is None or dst is None or length is None or handler is None:
                return f"Region$$Table entry at 0x{entry_addr:08X} is incomplete in HEX."
            if length == 0:
                continue
            dst_end = dst + length
            if dst_end > ADDR32_LIMIT:
                return f"Region$$Table entry at 0x{entry_addr:08X} overflows 32-bit address space."
            for r_start, r_end in reserved_ranges:
                if ranges_overlap(dst, dst_end, r_start, r_end):
                    findings.append(
                        {
                            "rule": "MCU-BOOT-RTAB-002",
                            "severity": "P0",
                            "status": "FAIL",
                            "location": f"hex:0x{entry_addr:08X}",
                            "message": (
                                f"Region$$Table entry at 0x{entry_addr:08X} initializes "
                                f"dst=[0x{dst:08X}..0x{dst_end:08X}) (src=0x{src:08X}, "
                                f"handler_off=0x{handler:08X}), overlapping reserved RAM "
                                f"[0x{r_start:08X}..0x{r_end:08X})."
                            ),
                        }
                    )
    return None


def check_cortex_m_vector_table(
    mem: Dict[int, int],
    app_base: int,
    ram_start: int,
    ram_end: int,
    reserved_top: int,
    flash_end: int,
    vector_align: int,
    findings: List[dict],
) -> None:
    if (app_base % vector_align) != 0:
        findings.append(
            {
                "rule": "MCU-VEC-005",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base:08X}",
                "message": (
                    f"Cortex-M vector base 0x{app_base:08X} violates {vector_align}-byte VTOR alignment "
                    f"(remainder {app_base % vector_align})."
                ),
            }
        )
    msp = read_u32_from_mem(mem, app_base)
    reset_pc = read_u32_from_mem(mem, app_base + 4)
    if msp is None or reset_pc is None:
        findings.append(
            {
                "rule": "MCU-VEC-000",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base:08X}",
                "message": f"Missing vector table words at app_base=0x{app_base:08X}.",
            }
        )
        return
    if msp == 0xFFFFFFFF or reset_pc == 0xFFFFFFFF:
        findings.append(
            {
                "rule": "MCU-VEC-006",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base:08X}",
                "message": f"Erased Flash vector word detected (MSP=0x{msp:08X}, Reset_PC=0x{reset_pc:08X}).",
            }
        )
        return

    eff_ram_end = ram_end - reserved_top
    if (msp % 8) != 0:
        findings.append(
            {
                "rule": "MCU-VEC-001",
                "severity": "P1",
                "status": "FAIL",
                "location": f"image:0x{app_base:08X}",
                "message": f"Initial MSP 0x{msp:08X} is not 8-byte aligned.",
            }
        )
    if not (ram_start < msp <= eff_ram_end):
        findings.append(
            {
                "rule": "MCU-VEC-002",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base:08X}",
                "message": (
                    f"Initial MSP 0x{msp:08X} outside strict valid RAM range "
                    f"(0x{ram_start:08X}, 0x{eff_ram_end:08X}] (reserved_top=0x{reserved_top:X})."
                ),
            }
        )
    if (reset_pc & 1) == 0:
        findings.append(
            {
                "rule": "MCU-VEC-003",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base+4:08X}",
                "message": f"Reset_Handler 0x{reset_pc:08X} lacks Thumb bit (bit 0 == 0).",
            }
        )
    pc_addr = reset_pc & ~1
    if pc_addr < (app_base + 8) or pc_addr >= flash_end:
        findings.append(
            {
                "rule": "MCU-VEC-004",
                "severity": "P0",
                "status": "FAIL",
                "location": f"image:0x{app_base+4:08X}",
                "message": (
                    f"Reset_Handler 0x{pc_addr:08X} outside executable App code range "
                    f"[0x{app_base+8:08X}, 0x{flash_end:08X})."
                ),
            }
        )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Deterministic embedded MCU artifact gate (Map/HEX/Cortex-M vector/contracts)."
    )
    p.add_argument("--map", type=Path, help="Linker map file (Keil AC6/ARMCC5, GNU LD, or IAR)")
    p.add_argument("--hex", type=Path, help="Intel HEX image file")
    p.add_argument(
        "--reserved-range",
        action="append",
        default=[],
        help="Reserved RAM range ADDR:SIZE (e.g. 0x2001FFE0:0x20), repeatable",
    )
    p.add_argument(
        "--region-table-range",
        help="Optional explicit Region$$Table range START:END for HEX decoding (auto-read from --map if omitted)",
    )
    vec_grp = p.add_mutually_exclusive_group()
    vec_grp.add_argument("--vector-hex", type=Path, help="Cortex-M Intel HEX image for vector table validation")
    vec_grp.add_argument("--vector-bin", type=Path, help="Cortex-M raw binary image for vector table validation")
    p.add_argument("--app-base", help="Cortex-M App vector base address (e.g. 0x08010000)")
    p.add_argument("--ram-start", help="Valid RAM lower bound (exclusive for MSP)")
    p.add_argument("--ram-end", help="Valid RAM upper bound (inclusive before reserved-top)")
    p.add_argument("--reserved-top", default="0", help="Non-negative reserved bytes at RAM top (e.g. 0x20)")
    p.add_argument("--flash-end", help="Required App Flash upper bound (exclusive) for vector check")
    p.add_argument(
        "--vector-base-align",
        default="128",
        help="Required Cortex-M VTOR alignment in bytes (power of 2 >= 128, default: 128)",
    )
    p.add_argument(
        "--vector-align",
        action="append",
        default=[],
        help="Require symbol alignment in --map as SYMBOL=BYTES (e.g. _freertos_vector_table=32)",
    )
    p.add_argument(
        "--map-require-symbols",
        default="",
        help="Comma-separated symbols that must be present (not stripped) in --map",
    )
    p.add_argument(
        "--map-require-nonzero-symbols",
        default="",
        help="Comma-separated symbols that must be present and have non-zero address in --map (e.g. IAR SYS_STACK$$Limit)",
    )
    p.add_argument(
        "--map-forbid-symbols",
        default="",
        help="Comma-separated forbidden symbols (e.g. DEVKIT stubs) in --map",
    )
    p.add_argument(
        "--addr-bits",
        choices=["32", "64"],
        default="32",
        help="Target address width in bits for map symbol bounds validation (default: 32)",
    )
    p.add_argument(
        "--pair-file",
        action="append",
        default=[],
        help="Assert two contract files have identical SHA-256: FILE_A=FILE_B",
    )
    p.add_argument("--format", choices=["text", "json"], default="text")
    return p


def emit_error(msg: str, fmt: str) -> int:
    if fmt == "json":
        print(json.dumps({"status": "BLOCKED", "error": msg, "checks_run": 0, "findings": []}, ensure_ascii=False, indent=2))
    else:
        print(f"ERROR/BLOCKED: {msg}", file=sys.stderr)
    return 2


def main(argv: List[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    findings: List[dict] = []
    notes: List[str] = []
    checks_run = 0
    coverage: Dict[str, object] = {}

    try:
        reserved_ranges = [parse_range(r) for r in args.reserved_range]
    except ValueError as exc:
        return emit_error(str(exc), args.format)

    if reserved_ranges and not (args.map or args.hex):
        return emit_error("--reserved-range requires --map and/or --hex", args.format)

    map_text: Optional[str] = None
    symbols: Dict[str, int] = {}
    removed_syms: Set[str] = set()
    conflict_syms: Set[str] = set()
    corrupt_syms: Dict[str, str] = {}
    addr_limit = 1 << int(args.addr_bits)
    if args.map:
        if not args.map.is_file():
            return emit_error(f"map file not found: {args.map}", args.format)
        map_text = args.map.read_text(encoding="utf-8-sig", errors="replace")
        symbols, removed_syms, conflict_syms, corrupt_syms = find_symbol_addresses_in_map(map_text)

    if reserved_ranges and map_text is not None:
        cov = check_map_reserved_ranges(map_text, reserved_ranges, findings)
        coverage["map_reserved_ram"] = cov
        if not cov.get("supported"):
            return emit_error(str(cov.get("reason", "Unsupported or empty map file")), args.format)
        if cov.get("note"):
            notes.append(str(cov["note"]))
        checks_run += 1

    if args.hex:
        if not args.hex.is_file():
            return emit_error(f"hex file not found: {args.hex}", args.format)
        try:
            hex_mem = parse_intel_hex(args.hex)
        except ValueError as exc:
            return emit_error(str(exc), args.format)

        rtab_bounds: Optional[Tuple[int, int]] = None
        if args.region_table_range:
            try:
                if ":" not in args.region_table_range:
                    raise ValueError("missing ':'")
                s_str, e_str = args.region_table_range.split(":", 1)
                rtab_bounds = (parse_int(s_str), parse_int(e_str))
            except ValueError:
                return emit_error("--region-table-range must be START:END", args.format)
        elif map_text is not None:
            for rsym in ("Region$$Table$$Base", "Region$$Table$$Limit"):
                if rsym in corrupt_syms:
                    return emit_error(f"Corrupted {rsym} entry in map ({corrupt_syms[rsym]}).", args.format)
            has_base = "Region$$Table$$Base" in symbols
            has_limit = "Region$$Table$$Limit" in symbols
            if has_base != has_limit:
                return emit_error(
                    "Incomplete Region$$Table symbols in map (only one of Base/Limit present); cannot prove copy-table safety.",
                    args.format,
                )
            if has_base and has_limit:
                if "Region$$Table$$Base" in conflict_syms or "Region$$Table$$Limit" in conflict_syms:
                    return emit_error(
                        "Ambiguous duplicate Region$$Table$$Base/Limit symbol addresses in map.",
                        args.format,
                    )
                rtab_bounds = (symbols["Region$$Table$$Base"], symbols["Region$$Table$$Limit"])

        if reserved_ranges:
            err = check_hex_reserved_and_region_table(hex_mem, reserved_ranges, rtab_bounds, findings)
            if err:
                return emit_error(err, args.format)
            coverage["hex_reserved_ram"] = {"bytes": len(hex_mem), "region_table_checked": rtab_bounds is not None}
            checks_run += 1

    if args.vector_hex or args.vector_bin:
        if not (args.app_base and args.ram_start and args.ram_end and args.flash_end):
            return emit_error(
                "--vector-hex/--vector-bin requires --app-base, --ram-start, --ram-end, and --flash-end",
                args.format,
            )
        try:
            app_base = parse_int(args.app_base)
            ram_start = parse_int(args.ram_start)
            ram_end = parse_int(args.ram_end)
            reserved_top = parse_int(args.reserved_top)
            flash_end = parse_int(args.flash_end)
            vec_align = parse_int(args.vector_base_align)
        except ValueError as exc:
            return emit_error(f"invalid integer option: {exc}", args.format)

        if (
            app_base < 0
            or flash_end < (app_base + 8)
            or flash_end > ADDR32_LIMIT
            or ram_start < 0
            or ram_end <= ram_start
            or ram_end > ADDR32_LIMIT
            or reserved_top < 0
            or (ram_end - reserved_top) <= ram_start
            or vec_align < 128
            or (vec_align & (vec_align - 1)) != 0
        ):
            return emit_error(
                "invalid Cortex-M vector memory bounds (flash_end must be >= app_base + 8) or alignment parameter",
                args.format,
            )

        if args.vector_hex:
            if not args.vector_hex.is_file():
                return emit_error(f"vector-hex not found: {args.vector_hex}", args.format)
            try:
                vec_mem = parse_intel_hex(args.vector_hex)
            except ValueError as exc:
                return emit_error(str(exc), args.format)
        else:
            if not args.vector_bin.is_file():
                return emit_error(f"vector-bin not found: {args.vector_bin}", args.format)
            raw = args.vector_bin.read_bytes()
            if len(raw) < 8:
                return emit_error(f"vector-bin too small (<8 bytes): {args.vector_bin}", args.format)
            vec_mem = {app_base + i: b for i, b in enumerate(raw[:64])}
        checks_run += 1
        check_cortex_m_vector_table(vec_mem, app_base, ram_start, ram_end, reserved_top, flash_end, vec_align, findings)

    req_syms = [s.strip() for s in args.map_require_symbols.split(",") if s.strip()]
    req_nonzero_syms = [s.strip() for s in args.map_require_nonzero_symbols.split(",") if s.strip()]
    forb_syms = [s.strip() for s in args.map_forbid_symbols.split(",") if s.strip()]
    needs_symbols = bool(args.vector_align or req_syms or req_nonzero_syms or forb_syms)
    if needs_symbols:
        if map_text is None:
            return emit_error("symbol/alignment checks require --map", args.format)
        if not symbols:
            if corrupt_syms:
                first_sym = next(iter(corrupt_syms))
                return emit_error(
                    f"corrupted/truncated map entry ({first_sym!r}: {corrupt_syms[first_sym]}) and no valid linker symbols parsed",
                    args.format,
                )
            return emit_error("no valid linker symbols parsed from map; cannot evaluate symbol gates", args.format)
        coverage["map_symbols_parsed"] = len(symbols)
        coverage["addr_bits"] = int(args.addr_bits)

    def validate_symbol_evidence(sym: str, role: str) -> Optional[int]:
        if sym in corrupt_syms:
            return emit_error(f"corrupted/truncated map entry for {role} symbol {sym!r} ({corrupt_syms[sym]})", args.format)
        if sym in conflict_syms:
            return emit_error(f"ambiguous duplicate address for {role} symbol {sym!r} in map", args.format)
        if sym in symbols and symbols[sym] >= addr_limit:
            hint = " (pass --addr-bits 64 for 64-bit targets)" if args.addr_bits == "32" else ""
            return emit_error(
                f"address 0x{symbols[sym]:X} for {role} symbol {sym!r} exceeds {args.addr_bits}-bit target width{hint}",
                args.format,
            )
        return None

    for spec in args.vector_align:
        if "=" not in spec:
            return emit_error(f"--vector-align must be SYMBOL=BYTES, got {spec!r}", args.format)
        sym, align_s = spec.split("=", 1)
        try:
            align = parse_int(align_s)
        except ValueError:
            return emit_error(f"invalid alignment integer {align_s!r}", args.format)
        if align <= 0:
            return emit_error(f"alignment must be positive, got {align}", args.format)
        checks_run += 1
        err_rc = validate_symbol_evidence(sym, "alignment")
        if err_rc is not None:
            return err_rc
        if sym not in symbols:
            findings.append(
                {
                    "rule": "MCU-ALIGN-001",
                    "severity": "P0",
                    "status": "FAIL",
                    "location": str(args.map),
                    "message": f"Required alignment symbol {sym!r} not found in map.",
                }
            )
        elif (symbols[sym] % align) != 0:
            findings.append(
                {
                    "rule": "MCU-ALIGN-002",
                    "severity": "P0",
                    "status": "FAIL",
                    "location": f"map:{sym}",
                    "message": (
                        f"Symbol {sym} at 0x{symbols[sym]:08X} violates {align}-byte alignment "
                        f"(remainder {symbols[sym] % align})."
                    ),
                }
            )

    for sym in req_syms:
        checks_run += 1
        err_rc = validate_symbol_evidence(sym, "required")
        if err_rc is not None:
            return err_rc
        if sym not in symbols:
            extra = " (stripped as unused)" if sym in removed_syms else ""
            findings.append(
                {
                    "rule": "MCU-PROD-SYM-001",
                    "severity": "P1",
                    "status": "FAIL",
                    "location": str(args.map),
                    "message": f"Required production symbol {sym!r} missing in map{extra}.",
                }
            )
    for sym in req_nonzero_syms:
        checks_run += 1
        err_rc = validate_symbol_evidence(sym, "required-nonzero")
        if err_rc is not None:
            return err_rc
        if sym not in symbols:
            extra = " (stripped as unused)" if sym in removed_syms else ""
            findings.append(
                {
                    "rule": "MCU-PROD-SYM-001",
                    "severity": "P1",
                    "status": "FAIL",
                    "location": str(args.map),
                    "message": f"Required non-zero symbol {sym!r} missing in map{extra}.",
                }
            )
        elif symbols[sym] == 0:
            findings.append(
                {
                    "rule": "MCU-SYM-ZERO-001",
                    "severity": "P0",
                    "status": "FAIL",
                    "location": f"map:{sym}",
                    "message": f"Required non-zero symbol {sym!r} resolved to 0x00000000 (unallocated stack/section).",
                }
            )
    for sym in forb_syms:
        checks_run += 1
        err_rc = validate_symbol_evidence(sym, "forbidden")
        if err_rc is not None:
            return err_rc
        if sym in symbols:
            findings.append(
                {
                    "rule": "MCU-PROD-SYM-002",
                    "severity": "P1",
                    "status": "FAIL",
                    "location": str(args.map),
                    "message": f"Forbidden stub/debug symbol {sym!r} linked at 0x{symbols[sym]:08X}.",
                }
            )

    for pair in args.pair_file:
        if "=" not in pair:
            return emit_error(f"--pair-file must be FILE_A=FILE_B, got {pair!r}", args.format)
        a_s, b_s = pair.split("=", 1)
        pa, pb = Path(a_s), Path(b_s)
        if not pa.is_file() or not pb.is_file():
            return emit_error(f"pair file missing: {pa} / {pb}", args.format)
        checks_run += 1
        ha, hb = sha256_file(pa), sha256_file(pb)
        if ha != hb:
            findings.append(
                {
                    "rule": "MCU-CONTRACT-001",
                    "severity": "P0",
                    "status": "FAIL",
                    "location": f"{pa} <-> {pb}",
                    "message": f"Contract file SHA-256 mismatch: {ha[:16]} vs {hb[:16]}.",
                }
            )

    if checks_run == 0:
        return emit_error("no checks requested; pass at least one check option.", args.format)

    status = "FAIL" if findings else "PASS"
    if args.format == "json":
        print(
            json.dumps(
                {
                    "status": status,
                    "checks_run": checks_run,
                    "coverage": coverage,
                    "notes": notes,
                    "findings": findings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"check_mcu_artifacts: {status} (checks={checks_run}, findings={len(findings)})")
        for n in notes:
            print(f"  [NOTE] {n}")
        for f in findings:
            print(f"  [{f['status']}][{f['severity']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
