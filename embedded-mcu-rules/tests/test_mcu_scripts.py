#!/usr/bin/env python3
"""Unit tests for embedded-mcu-rules deterministic scripts."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
ARTIFACTS_CLI = SKILL_DIR / "scripts" / "check_mcu_artifacts.py"
HOTSPOTS_CLI = SKILL_DIR / "scripts" / "scan_mcu_hotspots.py"


def make_ihex_record(addr16: int, rectype: int, payload: bytes) -> str:
    body = bytes([len(payload), (addr16 >> 8) & 0xFF, addr16 & 0xFF, rectype]) + payload
    ck = (-sum(body)) & 0xFF
    return ":" + (body + bytes([ck])).hex().upper()


def build_hex(chunks: list[tuple[int, bytes]]) -> str:
    lines: list[str] = []
    cur_hi: int | None = None
    for base, data in chunks:
        hi = (base >> 16) & 0xFFFF
        if hi != cur_hi:
            lines.append(make_ihex_record(0, 0x04, struct.pack(">H", hi)))
            cur_hi = hi
        lines.append(make_ihex_record(base & 0xFFFF, 0x00, data))
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def run_py(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


class TestMcuArtifactChecks(unittest.TestCase):
    def test_unrecognized_empty_or_iar_map_is_blocked_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            readme = d / "README.md"
            readme.write_text("# not a map\n", encoding="utf-8")
            res = run_py(ARTIFACTS_CLI, "--map", str(readme), "--reserved-range", "0x2001FFE0:0x20", "--format", "json")
            self.assertEqual(res.returncode, 2)
            self.assertEqual(json.loads(res.stdout)["status"], "BLOCKED")

            iar_map = d / "iar.map"
            iar_map.write_text("IAR ELF Linker V9.30\n*** PLACEMENT SUMMARY\n", encoding="utf-8")
            res_iar = run_py(ARTIFACTS_CLI, "--map", str(iar_map), "--reserved-range", "0x2001FFE0:0x20", "--format", "json")
            self.assertEqual(res_iar.returncode, 2)
            self.assertEqual(json.loads(res_iar.stdout)["status"], "BLOCKED")

    def test_keil_3col_gnu_wrapped_and_incomplete_region_table(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Keil 3-col Exec/Load/Size
            k3 = d / "keil3.map"
            k3.write_text(
                "    Execution Region RW_HANDOFF (Exec base: 0x2001ffe0, Load base: 0x08005480, Size: 0x00000020, Max: 0x20, ABSOLUTE)\n"
                "    0x2001ffe0   0x08005480   0x00000020   Data   RW   12   .boot_handoff   bsp.o\n",
                encoding="utf-8",
            )
            res = run_py(ARTIFACTS_CLI, "--map", str(k3), "--reserved-range", "0x2001FFE0:0x20", "--format", "json")
            self.assertEqual(res.returncode, 1)

            # GNU LD wrapped section line
            gnu = d / "gnu.map"
            gnu.write_text(
                ".very_long_boot_handoff_section\n"
                "                0x2001ffe0       0x20 load address 0x08005480\n",
                encoding="utf-8",
            )
            res_g = run_py(ARTIFACTS_CLI, "--map", str(gnu), "--reserved-range", "0x2001FFE0:0x20", "--format", "json")
            self.assertEqual(res_g.returncode, 1)
            self.assertEqual(json.loads(res_g.stdout)["findings"][0]["rule"], "MCU-BOOT-HANDOFF-003")

            # Map with only Region$$Table$$Base (missing Limit) + HEX -> exit 2 BLOCKED
            half_map = d / "half.map"
            half_map.write_text(
                "    Region$$Table$$Base   0x08005450   Number   0   anon$$obj.o(Region$$Table)\n"
                "    Execution Region RW_IRAM1 (Base: 0x20000000, Size: 0x100, Max: 0x1000, ABSOLUTE)\n",
                encoding="utf-8",
            )
            hfile = d / "img.hex"
            hfile.write_text(build_hex([(0x08005450, struct.pack("<IIII", 0x08005480, 0x2001FFE0, 0x20, 0x10))]), encoding="utf-8")
            res_half = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(half_map),
                "--hex",
                str(hfile),
                "--reserved-range",
                "0x2001FFE0:0x20",
                "--format",
                "json",
            )
            self.assertEqual(res_half.returncode, 2)

    def test_ac6_region_table_clobber_caught_and_uninit_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            bad_map = d / "bl_bad.map"
            bad_map.write_text(
                "    Region$$Table$$Base   0x08005450   Number   0   anon$$obj.o(Region$$Table)\n"
                "    Region$$Table$$Limit  0x08005460   Number   0   anon$$obj.o(Region$$Table)\n"
                "    0x2001ffe0   0x00000020   Data   RW   12   .boot_handoff   bsp_handwheel.o\n",
                encoding="utf-8",
            )
            bad_hex = d / "bl_bad.hex"
            bad_hex.write_text(
                build_hex([(0x08005450, struct.pack("<IIII", 0x08005480, 0x2001FFE0, 0x20, 0x10))]),
                encoding="utf-8",
            )
            res = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(bad_map),
                "--hex",
                str(bad_hex),
                "--reserved-range",
                "0x2001FFE0:0x20",
                "--format",
                "json",
            )
            self.assertEqual(res.returncode, 1)
            rules = {f["rule"] for f in json.loads(res.stdout)["findings"]}
            self.assertIn("MCU-BOOT-HANDOFF-001", rules)
            self.assertIn("MCU-BOOT-RTAB-002", rules)

            good_map = d / "bl_good.map"
            good_map.write_text(
                "    Region$$Table$$Base   0x08005450   Number   0   anon$$obj.o(Region$$Table)\n"
                "    Region$$Table$$Limit  0x08005460   Number   0   anon$$obj.o(Region$$Table)\n"
                "    Execution Region RW_HANDOFF (Base: 0x2001ffe0, Size: 0x00000020, Max: 0x20, ABSOLUTE, UNINIT)\n"
                "    0x2001ffe0   0x00000020   Zero   RW   12   .bss.boot_handoff   bsp_handwheel.o\n",
                encoding="utf-8",
            )
            good_hex = d / "bl_good.hex"
            good_hex.write_text(
                build_hex([(0x08005450, struct.pack("<IIII", 0x08005480, 0x20000000, 0x40, 0x10))]),
                encoding="utf-8",
            )
            res_ok = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(good_map),
                "--hex",
                str(good_hex),
                "--reserved-range",
                "0x2001FFE0:0x20",
                "--format",
                "json",
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_strict_intel_hex_validation_exits_2(self) -> None:
        cases = {
            "empty.hex": "",
            "no_eof.hex": ":01000000AA55\n",
            "trailing.hex": ":01000000AA55\n:00000001FF\n:01000100BB43\n",
            "conflict.hex": ":01000000AA55\n:01000000BA45\n:00000001FF\n",
            "bad_04.hex": ":0100000400FB\n:01000000AA55\n:00000001FF\n",
        }
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name, content in cases.items():
                p = d / name
                p.write_text(content, encoding="utf-8")
                res = run_py(ARTIFACTS_CLI, "--hex", str(p), "--reserved-range", "0x2001FFE0:0x20")
                self.assertEqual(res.returncode, 2, f"{name} should exit 2, got {res.returncode}")

    def test_vector_table_bounds_alignment_erased_and_bad_args(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Erased reset PC and unaligned app-base
            erased = d / "erased.bin"
            erased.write_bytes(struct.pack("<II", 0x20020000, 0xFFFFFFFF))
            res = run_py(
                ARTIFACTS_CLI,
                "--vector-bin",
                str(erased),
                "--app-base",
                "0x08010004",
                "--ram-start",
                "0x20000000",
                "--ram-end",
                "0x20020000",
                "--flash-end",
                "0x08100000",
                "--format",
                "json",
            )
            self.assertEqual(res.returncode, 1)
            rules = {f["rule"] for f in json.loads(res.stdout)["findings"]}
            self.assertIn("MCU-VEC-005", rules)
            self.assertIn("MCU-VEC-006", rules)

            # Negative reserved-top or missing flash-end -> exit 2
            res_neg = run_py(
                ARTIFACTS_CLI,
                "--vector-bin",
                str(erased),
                "--app-base",
                "0x08010000",
                "--ram-start",
                "0x20000000",
                "--ram-end",
                "0x20020000",
                "--reserved-top",
                "-8",
                "--flash-end",
                "0x08100000",
            )
            self.assertEqual(res_neg.returncode, 2)

            # Invalid --vector-align integer exits 2 cleanly (no traceback)
            m = d / "m.map"
            m.write_text("  _vec  0x0010abf8  Code  Gb  v.o [1]\n", encoding="utf-8")
            res_bad = run_py(ARTIFACTS_CLI, "--map", str(m), "--vector-align", "_vec=bad")
            self.assertEqual(res_bad.returncode, 2)
            self.assertNotIn("Traceback", res_bad.stderr)

    def test_iar_vector_alignment_gnu_assign_and_prod_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            iar_map = d / "ps.map"
            iar_map.write_text(
                "  Memory  0x1234  0x100  rw\n"
                "  _freertos_vector_table  0x0010abf8  Code  Gb  FreeRTOS_asm_vectors.o [1]\n"
                "                0x08012000                bsp_ext_flash_stub = .\n"
                "  Removing hw_v3_app_adapter.o(i.hw_v3_app_register_flash), (24 bytes).\n",
                encoding="utf-8",
            )
            res = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(iar_map),
                "--vector-align",
                "_freertos_vector_table=32",
                "--map-require-symbols",
                "hw_v3_app_register_flash,Memory",
                "--map-forbid-symbols",
                "bsp_ext_flash_stub",
                "--format",
                "json",
            )
            self.assertEqual(res.returncode, 1)
            findings = json.loads(res.stdout)["findings"]
            rules = [f["rule"] for f in findings]
            self.assertIn("MCU-ALIGN-002", rules)
            self.assertIn("MCU-PROD-SYM-002", rules)
            self.assertEqual(rules.count("MCU-PROD-SYM-001"), 2)  # both stripped sym AND bogus "Memory" missing

    def test_iar_linker_created_and_wrapped_entry_list_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            iar_map = d / "iar_full.map"
            iar_map.write_text(
                "*** ENTRY LIST\n"
                "Entry                      Address     Size  Type      Object\n"
                "-----                      -------     ----  ----      ------\n"
                ".iar.init_table$$Base   0x0011b198            --   Gb  - Linker created -\n"
                "SYS_STACK$$Limit        0x00178be8            --   Gb  - Linker created -\n"
                "FUartPs_setClockDivisor\n"
                "                        0x00028b24     0xd8  Code  Gb  fmsh_uart.o [1]\n"
                "__ICFEDIT_region_RAM_end__ {Abs}\n"
                "                        0x0004ffff           Data  Gb  command line/config [2]\n"
                "VERY_LONG_STACK_BLOCK$$Limit\n"
                "                        0x0017'9000            --   Gb  - Linker created -\n",
                encoding="utf-8",
            )
            res = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(iar_map),
                "--map-require-symbols",
                "SYS_STACK$$Limit,FUartPs_setClockDivisor,__ICFEDIT_region_RAM_end__,VERY_LONG_STACK_BLOCK$$Limit,.iar.init_table$$Base",
                "--map-require-nonzero-symbols",
                "SYS_STACK$$Limit,VERY_LONG_STACK_BLOCK$$Limit",
                "--vector-align",
                "SYS_STACK$$Limit=8",
                "--vector-align",
                "VERY_LONG_STACK_BLOCK$$Limit=16",
                "--format",
                "json",
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(json.loads(res.stdout)["status"], "PASS")

            # Mutation killer (P2-04): wrapped address 0x00028b24 % 8 == 4 != 0 must FAIL (forcing wrapped addr to 0 would falsely PASS)
            res_wrap_align = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(iar_map),
                "--vector-align",
                "FUartPs_setClockDivisor=8",
                "--format",
                "json",
            )
            self.assertEqual(res_wrap_align.returncode, 1)
            self.assertEqual(json.loads(res_wrap_align.stdout)["findings"][0]["rule"], "MCU-ALIGN-002")

    def test_v011_iar_corruption_isolation_nonzero_and_addr_width(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-01: Corrupted wrapped IAR symbol record must exit 2 BLOCKED (never 0 PASS) for --map-forbid-symbols
            bad_wrap = d / "bad_wrap.map"
            bad_wrap.write_text(
                "*** ENTRY LIST\n"
                "live 0x1000 Code Gb x.o [1]\n"
                "stub\n"
                "    0x001G -- Gb - Linker created -\n",
                encoding="utf-8",
            )
            res_p101 = run_py(ARTIFACTS_CLI, "--map", str(bad_wrap), "--map-forbid-symbols", "stub", "--format", "json")
            self.assertEqual(res_p101.returncode, 2, res_p101.stdout + res_p101.stderr)
            self.assertEqual(json.loads(res_p101.stdout)["status"], "BLOCKED")

            # Same record with valid hex 0x0010 must exit 1 FAIL
            good_wrap = d / "good_wrap.map"
            good_wrap.write_text(
                "*** ENTRY LIST\n"
                "live 0x1000 Code Gb x.o [1]\n"
                "stub\n"
                "    0x0010 -- Gb - Linker created -\n",
                encoding="utf-8",
            )
            res_p101_valid = run_py(ARTIFACTS_CLI, "--map", str(good_wrap), "--map-forbid-symbols", "stub", "--format", "json")
            self.assertEqual(res_p101_valid.returncode, 1, res_p101_valid.stdout + res_p101_valid.stderr)

            # P1-02A: Truncated wrapped IAR record must NOT fall through to GNU regex and forge symbol 'Code'
            trunc_iar = d / "trunc_iar.map"
            trunc_iar.write_text(
                "*** ENTRY LIST\n"
                "stub\n"
                "    0x0010 Code\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc_iar), "--map-forbid-symbols", "stub").returncode, 2)
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc_iar), "--map-require-symbols", "Code").returncode, 2)

            # P1-02B: Non-map prose must NOT form valid symbol evidence
            prose = d / "prose.map"
            prose.write_text("Summary\n    0x20 -- Gb pending\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(prose), "--map-forbid-symbols", "stub").returncode, 2)

            # P2-03: Zero stack Limit caught by --map-require-nonzero-symbols; >32-bit addr blocked under default 32-bit width
            zero_map = d / "zero_and_64.map"
            zero_map.write_text(
                "*** ENTRY LIST\n"
                "SYS_STACK$$Limit\n"
                "    0x00000000 -- Gb - Linker created -\n"
                "HIGH_SYM\n"
                "    0x100000000 -- Gb - Linker created -\n",
                encoding="utf-8",
            )
            res_zero = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(zero_map),
                "--map-require-nonzero-symbols",
                "SYS_STACK$$Limit",
                "--format",
                "json",
            )
            self.assertEqual(res_zero.returncode, 1)
            self.assertEqual(json.loads(res_zero.stdout)["findings"][0]["rule"], "MCU-SYM-ZERO-001")

            res_32_oob = run_py(ARTIFACTS_CLI, "--map", str(zero_map), "--map-require-symbols", "HIGH_SYM", "--format", "json")
            self.assertEqual(res_32_oob.returncode, 2)
            self.assertIn("--addr-bits 64", json.loads(res_32_oob.stdout)["error"])
            res_64_ok = run_py(
                ARTIFACTS_CLI,
                "--map",
                str(zero_map),
                "--addr-bits",
                "64",
                "--map-require-nonzero-symbols",
                "HIGH_SYM",
            )
            self.assertEqual(res_64_ok.returncode, 0, res_64_ok.stdout + res_64_ok.stderr)

    def test_v011_isr_attributes_multiline_conditionals_and_mutation_killers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-03: GCC combined attributes, same-line prior statement, C++ template
            p103 = d / "p103.cpp"
            p103.write_text(
                "__attribute__((used, noinline)) void DMA_IRQHandler(void)\n"
                "{\n"
                "    HAL_Delay(1);\n"
                "}\n"
                "void f(void); void SPI_IRQHandler(void) { HAL_Delay(2); }\n"
                "template<typename T> void test_isr(T *ctx)\n"
                "{\n"
                "    HAL_Delay(3);\n"
                "}\n",
                encoding="utf-8",
            )
            res_103 = run_py(HOTSPOTS_CLI, str(p103), "--format", "json")
            self.assertEqual(res_103.returncode, 0)
            locs_103 = [f["location"] for f in json.loads(res_103.stdout)["findings"] if f["rule"] == "MCU-ISR-001"]
            self.assertEqual(locs_103, ["p103.cpp:3", "p103.cpp:5", "p103.cpp:8"])

            # P1-04: Cross-line ISR name / blocking API and exact line exemption binding
            p104 = d / "p104.c"
            p104.write_text(
                "void TIM1_IRQHandler\n"
                "(void)\n"
                "{\n"
                "    HAL_Delay(1);\n"
                "}\n"
                "void TIM2_IRQHandler(void)\n"
                "{\n"
                "    HAL_Delay\n"
                "        (1);\n"
                "}\n"
                "void TIM3_IRQHandler(void)\n"
                "{\n"
                "    // mcu-rules: allow MCU-ISR-001 reason: intentional test exemption\n"
                "    HAL_Delay\n"
                "        (1);\n"
                "}\n",
                encoding="utf-8",
            )
            res_104 = run_py(HOTSPOTS_CLI, str(p104), "--format", "json")
            self.assertEqual(res_104.returncode, 0)
            f_104 = json.loads(res_104.stdout)["findings"]
            self.assertEqual([(f["rule"], f["location"]) for f in f_104], [("MCU-ISR-001", "p104.c:4"), ("MCU-ISR-001", "p104.c:8")])

            # P2-01: Multi-line if/while conditions and statementless control macro must NOT false-positive
            p201 = d / "p201.c"
            p201.write_text(
                "#define GUARD_ISR(x) if(x)\n"
                "void normal(void)\n"
                "{\n"
                "    if (ready &&\n"
                "        check_isr(0)) {\n"
                "        HAL_Delay(1);\n"
                "    }\n"
                "    while (ready &&\n"
                "        check_isr(1)) {\n"
                "        HAL_Delay(1);\n"
                "    }\n"
                "    GUARD_ISR(1)\n"
                "    {\n"
                "        HAL_Delay(1);\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            res_201 = run_py(HOTSPOTS_CLI, str(p201), "--format", "json")
            self.assertEqual(res_201.returncode, 0)
            self.assertEqual(json.loads(res_201.stdout)["findings"], [])

            # P2-02: Conditional compilation unbalanced braces inside ISR must NOT leak into subsequent normal()
            p202 = d / "p202.c"
            p202.write_text(
                "void TIM1_IRQHandler(void) {\n"
                "#if A\n"
                "    if (x) {\n"
                "#else\n"
                "    if (y) {\n"
                "        vTaskDelay(1);\n"
                "#endif\n"
                "    }\n"
                "}\n"
                "void normal(void) { HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            res_202 = run_py(HOTSPOTS_CLI, str(p202), "--format", "json")
            self.assertEqual(res_202.returncode, 0)
            f_202 = json.loads(res_202.stdout)["findings"]
            self.assertEqual([(f["rule"], f["location"]) for f in f_202], [("MCU-ISR-001", "p202.c:6")])

            # P2-04 / P2-R2-02 Mutation killers: single-line macro & continued macro defining fake ISR with HAL_Delay must stay 0 findings
            mk1 = d / "mk_pp_single.h"
            mk1.write_text("#define FAKE_ISR(x) void fake_ISR(void) { HAL_Delay(1); }\n", encoding="utf-8")
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(mk1), "--format", "json").stdout)["findings"], [])

            mk2 = d / "mk_pp_cont.h"
            mk2.write_text(
                "#define WRAP_ISR(x) \\\n"
                "    void fake_wrap_ISR(void) { HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(mk2), "--format", "json").stdout)["findings"], [])

    def test_v011_r2_adversarial_map_bom_truncation_and_cpp_pp_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R2-01A: Truncated 'stub 0x' must return 2 BLOCKED (never 0 PASS)
            trunc0x = d / "trunc0x.map"
            trunc0x.write_text(
                "*** ENTRY LIST\n"
                "live 0x1000 Code Gb x.o [1]\n"
                "stub 0x\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc0x), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R2-01B: Adjacent corrupted wrapped header must NOT swallow valid following indented symbol record
            swallow = d / "swallow.map"
            swallow.write_text(
                "*** ENTRY LIST\n"
                "live 0x1000 Code Gb x.o [1]\n"
                "other\n"
                "  stub 0x200 Code Gb x.o [1]\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(swallow), "--map-forbid-symbols", "stub").returncode, 1)
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(swallow), "--map-forbid-symbols", "other").returncode, 2)

            # P1-R2-02: UTF-8 BOM before '*** ENTRY LIST' must preserve IAR isolation and wrapped parsing
            bom_forbid = d / "bom_forbid.map"
            bom_forbid.write_text(
                "\ufeff*** ENTRY LIST\n"
                "live 0x1000 Code Gb x.o [1]\n"
                "stub\n"
                "    0x20 -- Gb - Linker created -\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(bom_forbid), "--map-forbid-symbols", "stub").returncode, 1)

            bom_trunc = d / "bom_trunc.map"
            bom_trunc.write_text(
                "\ufeff*** ENTRY LIST\n"
                "stub\n"
                "    0x20 Code\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(bom_trunc), "--map-require-symbols", "Code").returncode, 2)

            # P1-R2-02: Loose non-map prose with fake object tails must NOT form valid symbol evidence
            for idx_p, text_p in enumerate(
                (
                    "Summary 0x20 -- Gb pending [1] in queue\n",
                    "Summary 0x20 -- Gb pending.o.txt status\n",
                )
            ):
                fp = d / f"spoof_{idx_p}.map"
                fp.write_text(text_p, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", "Summary").returncode, 2)
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P3-R2-01: 64-bit overflow error must NOT suggest passing --addr-bits 64
            ov64 = d / "ov64.map"
            ov64.write_text(
                "*** ENTRY LIST\n"
                "HUGE\n"
                "    0x10000000000000000 -- Gb - Linker created -\n",
                encoding="utf-8",
            )
            res_ov64 = run_py(ARTIFACTS_CLI, "--map", str(ov64), "--addr-bits", "64", "--map-require-symbols", "HUGE", "--format", "json")
            self.assertEqual(res_ov64.returncode, 2)
            self.assertNotIn("--addr-bits 64", json.loads(res_ov64.stdout)["error"])

            # P1-R2-03: C++ template with '<' comparison, qualified class template method, and explicit specialization
            tmpl = d / "tmpl.cpp"
            tmpl.write_text(
                "void HAL_Delay(int);\n"
                "template<int N, bool B = (N < 3)> struct T {};\n"
                "void UART_IRQHandler(void) { HAL_Delay(1); }\n"
                "void DMA_IRQHandler(void) { HAL_Delay(1); }\n"
                "template<class T>\n"
                "struct D { static void SPI_IRQHandler(); };\n"
                "template<class T>\n"
                "void D<T>::SPI_IRQHandler() { HAL_Delay(1); }\n"
                "template<typename T> void test_isr(T);\n"
                "template<>\n"
                "void test_isr<int>(int) { HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            res_tmpl = run_py(HOTSPOTS_CLI, str(tmpl), "--format", "json")
            self.assertEqual(res_tmpl.returncode, 0)
            self.assertEqual(
                [f["location"] for f in json.loads(res_tmpl.stdout)["findings"] if f["rule"] == "MCU-ISR-001"],
                ["tmpl.cpp:3", "tmpl.cpp:4", "tmpl.cpp:8", "tmpl.cpp:11"],
            )

            # P1-R2-04: Cross-line blocking API split across #if/#else/#endif
            split_call = d / "split_call.c"
            split_call.write_text(
                "void HAL_Delay(int);\n"
                "void log_event(int);\n"
                "void UART_IRQHandler(void) {\n"
                "#if A\n"
                "    HAL_Delay\n"
                "#else\n"
                "    log_event\n"
                "#endif\n"
                "    (1);\n"
                "}\n",
                encoding="utf-8",
            )
            res_sc = run_py(HOTSPOTS_CLI, str(split_call), "--format", "json")
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(res_sc.stdout)["findings"]],
                [("MCU-ISR-001", "split_call.c:5")],
            )

            # P1-R2-05: Split #if A braces inside ISR + C++ conditional noexcept suffix
            split_br = d / "split_br.cpp"
            split_br.write_text(
                "void HAL_Delay(int);\n"
                "void TIM_IRQHandler(void) {\n"
                "#if A\n"
                "    if (1) {\n"
                "#else\n"
                "    (void)0;\n"
                "#endif\n"
                "#if A\n"
                "    }\n"
                "#endif\n"
                "    HAL_Delay(1);\n"
                "}\n"
                "void UART_IRQHandler(void)\n"
                "#if A\n"
                "noexcept\n"
                "#else\n"
                "noexcept(false)\n"
                "#endif\n"
                "{ HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            res_sb = run_py(HOTSPOTS_CLI, str(split_br), "--format", "json")
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(res_sb.stdout)["findings"]],
                [("MCU-ISR-001", "split_br.cpp:11"), ("MCU-ISR-001", "split_br.cpp:19")],
            )

            # P2-R2-01: Split #if A braces inside normal() followed by GUARD_ISR(1) must NOT false-positive
            split_norm = d / "split_norm.c"
            split_norm.write_text(
                "#define GUARD_ISR(x) if(x)\n"
                "void HAL_Delay(int);\n"
                "void normal(void) {\n"
                "#if A\n"
                "    if (1) {\n"
                "#else\n"
                "    (void)0;\n"
                "#endif\n"
                "#if A\n"
                "    }\n"
                "#endif\n"
                "    GUARD_ISR(1) { HAL_Delay(1); }\n"
                "}\n",
                encoding="utf-8",
            )
            res_sn = run_py(HOTSPOTS_CLI, str(split_norm), "--format", "json")
            self.assertEqual(json.loads(res_sn.stdout)["findings"], [])

    def test_v011_r3_iar_keywords_headerless_pp_compound_and_mutation_killers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R3-01: Valid IAR symbols named Entry/Memory/Module/Section/Grand/Total/Kind/Initializer must NOT be filtered
            kw_map = d / "iar_kw.map"
            kw_map.write_text(
                "*** ENTRY LIST\n"
                "Entry                      Address     Size  Type      Object\n"
                "-----                      -------     ----  ----      ------\n"
                "live 0x100 Code Gb x.o [1]\n"
                "Entry 0x200 Code Gb a.o [1]\n"
                "Memory\n"
                "    0x210 Code Gb b.o [1]\n"
                "Module 0x220 Data Gb c.o [1]\n",
                encoding="utf-8",
            )
            for sym in ("Entry", "Memory", "Module"):
                self.assertEqual(
                    run_py(ARTIFACTS_CLI, "--map", str(kw_map), "--map-forbid-symbols", sym).returncode,
                    1,
                    f"forbidden valid IAR symbol {sym} must FAIL",
                )

            # P1-R3-02: Headerless IAR-binding lines with invalid tail or truncated 'stub 0x' must NOT pass via Keil regex
            for idx_b, bad_line in enumerate(
                (
                    "stub 0x20 Data Gb pending.o.txt status\n",
                    "stub 0x20 Number Gb pending.o.txt status\n",
                    "stub 0x20 Data Gb pending.o [1] trailing\n",
                )
            ):
                p_bad = d / f"hdrless_bad_{idx_b}.map"
                p_bad.write_text(bad_line, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(p_bad), "--map-require-symbols", "stub").returncode, 2)

            hdrless_trunc = d / "hdrless_trunc.map"
            hdrless_trunc.write_text("live 0x100 Code Gb x.o [1]\nstub 0x\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(hdrless_trunc), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R3-03 + P2-R3-03: Direct template ISR with unparenthesized '<', '<<', and parenthesized '(N > 3)'
            t_cmp = d / "t_cmp.cpp"
            t_cmp.write_text(
                "void HAL_Delay(int);\n"
                "template<int N, bool B = N < 3>\n"
                "void timer1_isr() { HAL_Delay(1); }\n"
                "template<int N, int M = 1 << N>\n"
                "void timer2_isr() { HAL_Delay(2); }\n"
                "template<int N, bool B = (N > 3)>\n"
                "void timer3_isr() { HAL_Delay(3); }\n",
                encoding="utf-8",
            )
            res_tcmp = run_py(HOTSPOTS_CLI, str(t_cmp), "--format", "json")
            self.assertEqual(
                [f["location"] for f in json.loads(res_tcmp.stdout)["findings"] if f["rule"] == "MCU-ISR-001"],
                ["t_cmp.cpp:3", "t_cmp.cpp:5", "t_cmp.cpp:7"],
            )

            # P1-R3-04: Compound '!A && B' must NOT be treated as negation of 'A && B'
            comp = d / "comp.cpp"
            comp.write_text(
                "#if !A && B\n"
                "void normal()\n"
                "#else\n"
                "void UART_IRQHandler()\n"
                "#endif\n"
                "{\n"
                "#if A && B\n"
                "    log_event\n"
                "#else\n"
                "    HAL_Delay\n"
                "#endif\n"
                "    (1);\n"
                "}\n",
                encoding="utf-8",
            )
            res_comp = run_py(HOTSPOTS_CLI, str(comp), "--format", "json")
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(res_comp.stdout)["findings"]],
                [("MCU-ISR-001", "comp.cpp:10")],
            )

            # P1-R3-05: Continued '#if 0 \\\n || A' and continued distinct compound conditions
            cont_pp = d / "cont_pp.cpp"
            cont_pp.write_text(
                "void UART_IRQHandler() {\n"
                "#if 0 \\\n"
                "    || A\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n"
                "#if FEATURE \\\n"
                "    && A\n"
                "void normal()\n"
                "#else\n"
                "void SPI_IRQHandler()\n"
                "#endif\n"
                "{\n"
                "#if FEATURE \\\n"
                "    && B\n"
                "    HAL_Delay(2);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            res_cpp = run_py(HOTSPOTS_CLI, str(cont_pp), "--format", "json")
            self.assertEqual(
                [f["location"] for f in json.loads(res_cpp.stdout)["findings"] if f["rule"] == "MCU-ISR-001"],
                ["cont_pp.cpp:4", "cont_pp.cpp:16"],
            )

            # P1-R3-06: #undef/#define invalidates stale assumptions
            redef = d / "redef.cpp"
            redef.write_text(
                "#if A\n"
                "void normal()\n"
                "#else\n"
                "void UART_IRQHandler()\n"
                "#endif\n"
                "{\n"
                "#undef A\n"
                "#define A 1\n"
                "#if A\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            res_redef = run_py(HOTSPOTS_CLI, str(redef), "--format", "json")
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(res_redef.stdout)["findings"]],
                [("MCU-ISR-001", "redef.cpp:10")],
            )

            # P1-R3-07: >32 #elif non-ISR branches + #else ISR must NOT drop ISR branch (nor trigger false cap loss)
            many_lines = ["#if MODE == 0", "void normal0()"]
            for k in range(1, 32):
                many_lines.extend([f"#elif MODE == {k}", f"void normal{k}()"])
            many_lines.extend(["#else", "void UART_IRQHandler()", "#endif", "{ HAL_Delay(1); }"])
            many_f = d / "many_elif.cpp"
            many_f.write_text("\n".join(many_lines) + "\n", encoding="utf-8")
            res_many = run_py(HOTSPOTS_CLI, str(many_f), "--format", "json")
            self.assertEqual(
                [f["rule"] for f in json.loads(res_many.stdout)["findings"]],
                ["MCU-ISR-001"],
            )

            # P2-R3-01: Nested #if B inside #else of #if A must preserve outer A=False assumption
            nested_g = d / "nested_guard.c"
            nested_g.write_text(
                "#define GUARD_ISR(x) if(x)\n"
                "void HAL_Delay(int);\n"
                "void normal(){\n"
                "#if A\n"
                "    if(1) {\n"
                "#else\n"
                "#if B\n"
                "    log_event(1);\n"
                "#endif\n"
                "#endif\n"
                "#if A\n"
                "    }\n"
                "#endif\n"
                "    GUARD_ISR(1) { HAL_Delay(1); }\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(nested_g), "--format", "json").stdout)["findings"], [])

            # P2-R3-02: Source UTF-8 BOM before #define and #if 0
            bom_def = d / "bom_def.h"
            bom_def.write_text("\ufeff#define FAKE_ISR(x) void fake_ISR(void) { HAL_Delay(1); }\n", encoding="utf-8")
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(bom_def), "--format", "json").stdout)["findings"], [])

            bom_if0 = d / "bom_if0.c"
            bom_if0.write_text("\ufeff#if 0\nvoid dead_IRQHandler(void) { HAL_Delay(1); }\n#endif\n", encoding="utf-8")
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(bom_if0), "--format", "json").stdout)["findings"], [])

            # P2-R3-03 Mutation killers: standalone noexcept(false) ISR + 3-branch distinct structural states
            noexc = d / "noexc.cpp"
            noexc.write_text("void standalone_IRQHandler(void) noexcept(false) { HAL_Delay(1); }\n", encoding="utf-8")
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(noexc), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "noexc.cpp:1")],
            )

            three_br = d / "three_br.c"
            three_br.write_text(
                "#if M == 0\n"
                "void normal_a(void) { if (x) {\n"
                "#elif M == 1\n"
                "void normal_b(void) { if (x) { if (y) {\n"
                "#else\n"
                "void third_IRQHandler(void) {\n"
                "#endif\n"
                "    HAL_Delay(1);\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(three_br), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "three_br.c:8")],
            )

    def test_v011_r4_headerless_iar_nested_templates_pp_splicing_indirect_and_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R4-01 + P2-R4-02: Headerless corrupted IAR records paired with valid foil symbol must ALL exit 2 BLOCKED
            for idx_b, bad_rec in enumerate(
                (
                    "stub 0x2Z",
                    "stub 0x20",
                    "stub 0x20 Code",
                    "stub 0x20 Data G",
                    "stub 0x20 0xG Data Gb x.o [1]",
                    "stub 0x20 Data Gb pending.o.txt status",
                )
            ):
                m_foil = d / f"r4_foil_{idx_b}.map"
                m_foil.write_text(f"live 0x100 Code Gb x.o [1]\n{bad_rec}\n", encoding="utf-8")
                self.assertEqual(
                    run_py(ARTIFACTS_CLI, "--map", str(m_foil), "--map-forbid-symbols", "stub").returncode,
                    2,
                    f"expected 2 BLOCKED for {bad_rec!r}",
                )

            # P1-R4-02: IAR table header without '*** ENTRY LIST' enables wrapped parsing and blocks GNU fallback
            hdr_wrap = d / "r4_hdr_wrap.map"
            hdr_wrap.write_text(
                "Entry  Address   Size  Type  Object\n"
                "-----  -------   ----  ----  ------\n"
                "live 0x100 Code Gb x.o [1]\n"
                "stub\n"
                "    0x20 Code Gb y.o [1]\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(hdr_wrap), "--map-forbid-symbols", "stub").returncode, 1)

            hdr_trunc = d / "r4_hdr_trunc.map"
            hdr_trunc.write_text(
                "Entry  Address   Size  Type  Object\n"
                "-----  -------   ----  ----  ------\n"
                "live 0x100 Code Gb x.o [1]\n"
                "stub\n"
                "    0x20 Code\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(hdr_trunc), "--map-require-symbols", "Code").returncode, 1)
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(hdr_trunc), "--map-forbid-symbols", "stub").returncode, 2)

            # Truncated-only table (no valid foil) must return 2 BLOCKED for --map-require-symbols Code
            hdr_trunc_only = d / "r4_hdr_trunc_only.map"
            hdr_trunc_only.write_text(
                "Entry  Address   Size  Type  Object\n"
                "-----  -------   ----  ----  ------\n"
                "stub\n"
                "    0x20 Code\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(hdr_trunc_only), "--map-require-symbols", "Code").returncode, 2)

            # P1-R4-03: Nested template comparison & dependent typename non-type param
            r4_tmpl = d / "r4_tmpl.cpp"
            r4_tmpl.write_text(
                "void HAL_Delay(int);\n"
                "template<bool V> struct Bool { static constexpr bool value = V; };\n"
                "template<int N, class T = Bool<N < 3>>\n"
                "void timer_isr() { HAL_Delay(1); }\n"
                "template<class T, typename T::type B = T::value < 3>\n"
                "void timer2_isr() { HAL_Delay(2); }\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(r4_tmpl), "--format", "json").stdout)["findings"]],
                ["r4_tmpl.cpp:4", "r4_tmpl.cpp:6"],
            )

            # P1-R4-04: Preprocessor char literals 'A' vs 'B' must NOT collide
            r4_char = d / "r4_char.c"
            r4_char.write_text(
                "#define MODE 'B'\n"
                "#if MODE == 'A'\n"
                "void normal(void)\n"
                "#else\n"
                "void UART_IRQHandler(void)\n"
                "#endif\n"
                "{\n"
                "#if MODE == 'B'\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(r4_char), "--format", "json").stdout)["findings"]],
                ["r4_char.c:9"],
            )

            # P1-R4-05: Backslash-newline splicing inside identifier (#define FEAT\\\nURE 1 & #ifdef FEAT\\\nURE)
            r4_splice = d / "r4_splice.c"
            r4_splice.write_text(
                "#ifdef FEATURE\n"
                "void normal(void)\n"
                "#else\n"
                "void DMA_IRQHandler(void)\n"
                "#endif\n"
                "{\n"
                "#define FEAT\\\n"
                "URE 1\n"
                "#ifdef FEAT\\\n"
                "URE\n"
                "    HAL_Delay(3);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(r4_splice), "--format", "json").stdout)["findings"]],
                ["r4_splice.c:11"],
            )

            # P1-R4-06: Indirect macro dependency (#define FLAG A; #undef A; #define A 1)
            r4_ind = d / "r4_ind.c"
            r4_ind.write_text(
                "#define FLAG A\n"
                "#define A 0\n"
                "#if FLAG\n"
                "void normal(void)\n"
                "#else\n"
                "void SPI_IRQHandler(void)\n"
                "#endif\n"
                "{\n"
                "#undef A\n"
                "#define A 1\n"
                "#if FLAG\n"
                "    HAL_Delay(2);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(r4_ind), "--format", "json").stdout)["findings"]],
                ["r4_ind.c:12"],
            )

            # P2-R4-02 Mutation killers: standalone #undef (no #define) and standalone #define (no #undef)
            only_undef = d / "only_undef.c"
            only_undef.write_text(
                "#ifdef A\n"
                "void UART_IRQHandler(void) {\n"
                "#undef A\n"
                "#ifndef A\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n"
                "#endif\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(only_undef), "--format", "json").stdout)["findings"]],
                ["only_undef.c:5"],
            )

            only_def = d / "only_def.c"
            only_def.write_text(
                "#ifndef A\n"
                "void UART_IRQHandler(void) {\n"
                "#define A 1\n"
                "#ifdef A\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n"
                "#endif\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f["location"] for f in json.loads(run_py(HOTSPOTS_CLI, str(only_def), "--format", "json").stdout)["findings"]],
                ["only_def.c:5"],
            )

            # P2-R4-01 + P2-R4-02: True >32 heterogeneous namespace-depth states + incomplete ISR header 'void timer_isr('
            ov_lines = ["void HAL_Delay(int);", "#if M == 0", "void f0() {"]
            for k in range(1, 33):
                ov_lines.extend([f"#elif M == {k}", "namespace n { " * k + f"void f{k}() {{"])
            ov_lines.extend(["#else", "void timer_isr(", "#endif", "void) { HAL_Delay(1); }"])
            ov_file = d / "r4_overflow.cpp"
            ov_file.write_text("\n".join(ov_lines) + "\n", encoding="utf-8")
            ov_findings = json.loads(run_py(HOTSPOTS_CLI, str(ov_file), "--format", "json").stdout)["findings"]
            ov_call_line = len(ov_lines)
            self.assertTrue(
                any(f["location"] == f"r4_overflow.cpp:{ov_call_line}" and "blocking" in f["message"] for f in ov_findings),
                f"expected incomplete ISR call preserved under overflow: {ov_findings}",
            )
            self.assertTrue(
                any(f["location"] == "r4_overflow.cpp:2" and "MAX_PP_STATES" in f["message"] for f in ov_findings),
                f"expected explicit MAX_PP_STATES overflow warning: {ov_findings}",
            )

    def test_v011_r5_order_independent_iar_phase2_splicing_pasting_and_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R5-01 + P2-R5-02: Wrapped IAR entry first, middle, last, alone, and truncated-first (no GNU forgery)
            wrap_first = d / "r5_wrap_first.map"
            wrap_first.write_text("stub\n    0x20 Code Gb y.o [1]\nlive 0x100 Code Gb x.o [1]\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(wrap_first), "--map-forbid-symbols", "stub").returncode, 1)

            wrap_after = d / "r5_wrap_after.map"
            wrap_after.write_text("live 0x100 Code Gb x.o [1]\nstub\n    0x20 Code Gb y.o [1]\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(wrap_after), "--map-forbid-symbols", "stub").returncode, 1)

            wrap_only = d / "r5_wrap_only.map"
            wrap_only.write_text("stub\n    0x20 Code Gb y.o [1]\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(wrap_only), "--map-forbid-symbols", "stub").returncode, 1)

            trunc_first = d / "r5_trunc_first.map"
            trunc_first.write_text("stub\n    0x20 Code\nlive 0x100 Code Gb x.o [1]\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc_first), "--map-forbid-symbols", "stub").returncode, 2)
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc_first), "--map-require-symbols", "Code").returncode, 1)

            trunc_alone = d / "r5_trunc_alone.map"
            trunc_alone.write_text("stub\n    0x20 Code\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(trunc_alone), "--map-require-symbols", "Code").returncode, 2)

            # P1-R5-02: Truncated 'stub 0' and 'stub {Abs' in either line order must return 2 BLOCKED
            for idx_t, content in enumerate(
                (
                    "live 0x100 Code Gb x.o [1]\nstub 0\n",
                    "stub 0\nlive 0x100 Code Gb x.o [1]\n",
                    "live 0x100 Code Gb x.o [1]\nstub {Abs\n",
                    "stub {Abs\nlive 0x100 Code Gb x.o [1]\n",
                )
            ):
                fp = d / f"r5_trunc_pref_{idx_t}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R5-03: Template brace-init expressions (int{3}, int{}, nested Bool<...>)
            brace_t = d / "r5_brace_tmpl.cpp"
            brace_t.write_text(
                "void HAL_Delay(int);\n"
                "template<bool V> struct Bool {};\n"
                "template<int N, class T = Bool<N < int{3}>>\n"
                "void timer1_isr() { HAL_Delay(1); }\n"
                "template<int N, class T = Bool<N < int{}>>\n"
                "void timer2_isr() { HAL_Delay(2); }\n",
                encoding="utf-8",
            )
            res_bt = json.loads(run_py(HOTSPOTS_CLI, str(brace_t), "--format", "json").stdout)["findings"]
            self.assertEqual([(f["rule"], f["level"], f["location"]) for f in res_bt], [
                ("MCU-ISR-001", "REVIEW", "r5_brace_tmpl.cpp:4"),
                ("MCU-ISR-001", "REVIEW", "r5_brace_tmpl.cpp:6"),
            ])

            # P1-R5-04: Char literals ' ' (U+0020) vs '\t' (U+0009) must NOT collide
            tab_c = d / "r5_tab_char.c"
            tab_c.write_text(
                "#define MODE '\t'\n"
                "#if MODE == ' '\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#if MODE == '\t'\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            res_tc = json.loads(run_py(HOTSPOTS_CLI, str(tab_c), "--format", "json").stdout)["findings"]
            self.assertEqual([(f["rule"], f["location"]) for f in res_tc], [("MCU-ISR-001", "r5_tab_char.c:9")])

            # P1-R5-05 + P2-R5-02: Phase 2 splicing before comments, inside fn/API names, and asymmetric #define splice
            p2_c = d / "r5_phase2.c"
            p2_c.write_text(
                "// guard \\\n"
                "#if 0\n"
                "void timer1_isr() { HAL_Delay(1); }\n"
                "// guard end \\\n"
                "#endif\n"
                "void timer2_i\\\n"
                "sr() { HAL_Delay(2); }\n"
                "void timer3_isr() { HAL_De\\\n"
                "lay(3); }\n"
                "#ifdef ASYM_FEAT\n"
                "void normal_asym(void)\n"
                "#else\n"
                "void timer4_isr(void)\n"
                "#endif\n"
                "{\n"
                "#define ASYM_FE\\\n"
                "AT 1\n"
                "#ifdef ASYM_FEAT\n"
                "    HAL_Delay(4);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            res_p2 = json.loads(run_py(HOTSPOTS_CLI, str(p2_c), "--format", "json").stdout)["findings"]
            self.assertEqual([(f["rule"], f["location"]) for f in res_p2], [
                ("MCU-ISR-001", "r5_phase2.c:3"),
                ("MCU-ISR-001", "r5_phase2.c:7"),
                ("MCU-ISR-001", "r5_phase2.c:8"),
                ("MCU-ISR-001", "r5_phase2.c:19"),
            ])

            # P1-R5-06: Direct '##' and function-like CAT(a,b) '##' token-pasting macro invalidation
            paste1 = d / "r5_paste1.c"
            paste1.write_text(
                "#define FEATURE_A 0\n"
                "#define FLAG FEATURE_ ## A\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#undef FEATURE_A\n"
                "#define FEATURE_A 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(paste1), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r5_paste1.c:12")],
            )

            paste2 = d / "r5_paste2.c"
            paste2.write_text(
                "#define CAT(a, b) a ## b\n"
                "#define FEATURE 0\n"
                "#define FLAG CAT(FEAT, URE)\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define FEATURE 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(paste2), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r5_paste2.c:12")],
            )

            # P2-R5-01: Mutating A must NOT invalidate defined(FLAG) existence check when FLAG -> A
            exist_f = d / "r5_defined_exist.c"
            exist_f.write_text(
                "#define FLAG A\n"
                "#ifdef FLAG\n"
                "void spi_isr() {\n"
                "#define A 1\n"
                "#ifndef FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n"
                "#endif\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(exist_f), "--format", "json").stdout)["findings"], [])

            # P2-R5-02 Mutation killer: 3-hop chain FLAG -> MID -> A (kills single-pass closure)
            chain3 = d / "r5_chain3.c"
            chain3.write_text(
                "#define FLAG MID\n"
                "#define MID A\n"
                "#define A 0\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define A 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(chain3), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r5_chain3.c:12")],
            )

            # P2-R5-02 Mutation killer: branch-merged macro_deps union (FLAG -> A vs FLAG -> B, mutate B)
            br_dep = d / "r5_br_dep.c"
            br_dep.write_text(
                "#if COND\n"
                "#define FLAG A\n"
                "#else\n"
                "#define FLAG B\n"
                "#endif\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define B 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(br_dep), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r5_br_dep.c:14")],
            )

            # P2-R5-02 Mutation killer: overflow priority retention for KEEP_CAND_IRQ ('template<> void timer_isr<')
            ov_spec = ["void HAL_Delay(int);", "#if M == 0", "void f0() {"]
            for k in range(1, 33):
                ov_spec.extend([f"#elif M == {k}", "namespace n { " * k + f"void f{k}() {{"])
            ov_spec.extend(["#else", "template<> void timer_isr<", "#endif", "int>(int) { HAL_Delay(1); }"])
            ov_spec_f = d / "r5_ov_spec.cpp"
            ov_spec_f.write_text("\n".join(ov_spec) + "\n", encoding="utf-8")
            ov_s_find = json.loads(run_py(HOTSPOTS_CLI, str(ov_spec_f), "--format", "json").stdout)["findings"]
            self.assertTrue(
                any(f["location"] == f"r5_ov_spec.cpp:{len(ov_spec)}" and "blocking" in f["message"] for f in ov_s_find),
                f"expected KEEP_CAND_IRQ call preserved under overflow: {ov_s_find}",
            )
            self.assertTrue(
                any(f["location"] == "r5_ov_spec.cpp:2" and "MAX_PP_STATES" in f["message"] for f in ov_s_find),
                f"expected MAX_PP_STATES warning: {ov_s_find}",
            )

    def test_v011_r6_indented_iar_sec_flush_pp_num_comment_raw_and_defined_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R6-01: Indented wrapped IAR header (valid & truncated) without table header
            ind_ok = d / "r6_ind_ok.map"
            ind_ok.write_text("live 0x100 Code Gb x.o [1]\n  stub\n    0x20 Code Gb y.o [1]\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(ind_ok), "--map-forbid-symbols", "stub").returncode, 1)

            ind_tr = d / "r6_ind_tr.map"
            ind_tr.write_text("live 0x100 Code Gb x.o [1]\n  stub\n    0x20 Code\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(ind_tr), "--map-forbid-symbols", "stub").returncode, 2)
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(ind_tr), "--map-require-symbols", "Code").returncode, 1)

            # P1-R6-02: Pending bare symbol followed by section/table header must flush to corrupt_syms (exit 2)
            for idx_s, content_s in enumerate(
                (
                    "live 0x100 Code Gb x.o [1]\nstub {Abs}\n*** MODULE SUMMARY\n",
                    "live 0x100 Code Gb x.o [1]\nstub\n*** MODULE SUMMARY\n",
                    "live 0x100 Code Gb x.o [1]\nstub\n*** ENTRY LIST\n",
                    "live 0x100 Code Gb x.o [1]\nstub\nEntry Address Size Type Object\n",
                )
            ):
                fp = d / f"r6_flush_{idx_s}.map"
                fp.write_text(content_s, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R6-03: Truncated 'stub {Abs} 0' in both orders & indented -> exit 2 BLOCKED
            for idx_a, content_a in enumerate(
                (
                    "live 0x100 Code Gb x.o [1]\nstub {Abs} 0\n",
                    "  stub {Abs} 0\nlive 0x100 Code Gb x.o [1]\n",
                )
            ):
                fp = d / f"r6_attr0_{idx_a}.map"
                fp.write_text(content_a, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R6-04: Wrapped-only excerpt with '{Abs}' and partially truncated type 'Cod'/'C' must NOT forge GNU symbol
            for idx_c, body_c in enumerate(("    0x20 Cod\n", "    0x20 C\n")):
                fp = d / f"r6_cod_{idx_c}.map"
                fp.write_text(f"stub {{Abs}}\n{body_c}", encoding="utf-8")
                tok = body_c.strip().split()[-1]
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", tok).returncode, 2)

            # P1-R6-05: C++14 digit separator 1'000 + char literals ' ' vs '\t' must NOT collide
            sep_tab = d / "r6_sep_tab.cpp"
            sep_tab.write_text(
                "void HAL_Delay(int);\n"
                "#define MODE '\t'\n"
                "#if 1'000 && MODE == ' '\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#if 1'000 && MODE == '\t'\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(sep_tab), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r6_sep_tab.cpp:10")],
            )

            # P1-R6-06: Pseudo raw-string marker R"( inside // or /* */ comment must NOT break later Phase-2 splicing
            cm_raw = d / "r6_cm_raw.cpp"
            cm_raw.write_text(
                "void HAL_Delay(int);\n"
                "// R\"(\n"
                "void timer1_isr(){ HAL_De\\\n"
                "lay(1); }\n"
                "/* R\"( */\n"
                "void timer2_i\\\n"
                "sr(){ HAL_Delay(2); }\n"
                "// R\"(\n"
                "// guard \\\n"
                "#if 0\n"
                "void timer3_isr(){ HAL_Delay(3); }\n"
                "// end \\\n"
                "#endif\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(cm_raw), "--format", "json").stdout)["findings"]],
                [
                    ("MCU-ISR-001", "r6_cm_raw.cpp:3"),
                    ("MCU-ISR-001", "r6_cm_raw.cpp:7"),
                    ("MCU-ISR-001", "r6_cm_raw.cpp:11"),
                ],
            )

            # P1-R6-07: Macro name starting with 'defined' (defined_flag / definedFLAG) must NOT be stripped as defined(...)
            def_pref = d / "r6_def_pref.c"
            def_pref.write_text(
                "void HAL_Delay(int);\n"
                "#define FEATURE_A 0\n"
                "#define defined_flag FEATURE_ ## A\n"
                "#if defined_flag\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#undef FEATURE_A\n"
                "#define FEATURE_A 1\n"
                "#if defined_flag\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(def_pref), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r6_def_pref.c:13")],
            )

            # P2-R6-01 + P2-R6-02: Static 'FEATURE_ ## A' + unrelated macro mutation must NOT false-positive
            static_paste_neg = d / "r6_static_paste_neg.c"
            static_paste_neg.write_text(
                "#define FEATURE_A 0\n"
                "#define FLAG FEATURE_ ## A\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define UNRELATED 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(static_paste_neg), "--format", "json").stdout)["findings"], [])

            # P2-R6-02 Mirror branch-merge mutation killer: mutate ONLY A (first branch)
            br_dep_a = d / "r6_br_dep_a.c"
            br_dep_a.write_text(
                "#if COND\n"
                "#define FLAG A\n"
                "#else\n"
                "#define FLAG B\n"
                "#endif\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define A 1\n"
                "#if FLAG\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(br_dep_a), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r6_br_dep_a.c:14")],
            )

            # P2-R6-03: Phase-2 spliced malloc / alloca detected at exact physical start line
            spliced_mem = d / "r6_spliced_mem.c"
            spliced_mem.write_text(
                "void f(void) {\n"
                "    mal\\\n"
                "loc(1);\n"
                "    allo\\\n"
                "ca(1);\n"
                "}\n",
                encoding="utf-8",
            )
            res_sm = json.loads(run_py(HOTSPOTS_CLI, str(spliced_mem), "--format", "json").stdout)["findings"]
            self.assertEqual(
                {(f["rule"], f["location"]) for f in res_sm},
                {("MCU-MEM-001", "r6_spliced_mem.c:2"), ("MCU-VLA-001", "r6_spliced_mem.c:4")},
            )

    def test_v011_r7_partial_type_blank_gap_spliced_num_char_parens_and_static_paste(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R7-01: Standalone wrapped excerpt without {Abs} with partial type ('Cod'/'C'/'Dat') and with IAR banner
            for idx_p, (prefix, tok) in enumerate(
                (("", "Cod"), ("", "C"), ("", "Dat"), ("IAR ELF Linker V9.30\n", "Cod"))
            ):
                fp = d / f"r7_part_{idx_p}.map"
                fp.write_text(f"{prefix}  stub\n    0x20 {tok}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", tok).returncode, 2)

            # P1-R7-02: 'stub {Abs} 0' with only GNU-style foil (both orders & indented) -> exit 2 BLOCKED
            for idx_g, content_g in enumerate(
                (
                    "    0x20 live\nstub {Abs} 0\n",
                    "stub {Abs} 0\n    0x20 live\n",
                    "    0x20 live\n  stub {Abs} 0\n",
                )
            ):
                fp = d / f"r7_gnu_foil_{idx_g}.map"
                fp.write_text(content_g, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R7-03: Blank or tab-only line between '{Abs}' header and truncated body must NOT forge GNU symbol
            for idx_bl, (foil, gap, tok) in enumerate(
                (
                    ("", "\n", "Code"),
                    ("", "\t\n", "Cod"),
                    ("", "\n", "C"),
                    ("live 0x100 Code Gb x.o [1]\n", "\n", "Data"),
                )
            ):
                fp = d / f"r7_gap_{idx_bl}.map"
                fp.write_text(f"{foil}stub {{Abs}}\n{gap}    0x20 {tok}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)
                expected_tok_rc = 1 if foil else 2
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", tok).returncode, expected_tok_rc)

            # P1-R7-04: Cross-line C++14 digit separator before block comment containing R"( must NOT break Phase 2
            sp_num = d / "r7_sp_num.cpp"
            sp_num.write_text(
                "void HAL_Delay(int);\n"
                "int n=1\\\n"
                "'000; /*\n"
                ' R"( */\n'
                "void timer_isr(){ HAL_De\\\n"
                "lay(1); }\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(sp_num), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r7_sp_num.cpp:5")],
            )

            # P1-R7-05: Parentheses inside char literals must NOT affect outer-paren stripping or '!' scope
            ch_par = d / "r7_ch_par.c"
            ch_par.write_text(
                "void HAL_Delay(int);\n"
                "#define MODE ')'\n"
                "#if (MODE == '(') && (MODE != ')')\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#if !(MODE == '(') && (MODE != ')')\n"
                "#else\n"
                "    HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(ch_par), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r7_ch_par.c:11")],
            )

            # P2-R7-01: Mutating pre-paste operand 'A' or 'FEATURE_' must NOT invalidate static 'FEATURE_ ## A'
            for idx_op, mut_mac in enumerate(("A", "FEATURE_")):
                fp = d / f"r7_static_op_{idx_op}.c"
                fp.write_text(
                    "void HAL_Delay(int);\n"
                    "#define FEATURE_A 0\n"
                    "#define FLAG FEATURE_ ## A\n"
                    "#if FLAG\n"
                    "void normal()\n"
                    "#else\n"
                    "void timer_isr()\n"
                    "#endif\n"
                    "{\n"
                    f"#undef {mut_mac}\n"
                    f"#define {mut_mac} 1\n"
                    "#if FLAG\n"
                    "    HAL_Delay(1);\n"
                    "#endif\n"
                    "}\n",
                    encoding="utf-8",
                )
                self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"], [])

    def test_v011_r8_adversarial_and_mutation_killers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R8-01: Unattributed IAR wrapped header + blank/tab/multi-blank line + partial/full type must NOT forge GNU symbol
            for idx_a, (gap, tok) in enumerate(
                (("\n", "Cod"), ("\t\n", "Code"), ("\n\n", "Dat"), ("\n", "C"), ("\n", "Zero"))
            ):
                fp = d / f"r8_bare_gap_{idx_a}.map"
                fp.write_text(f"stub\n{gap}    0x20 {tok}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", tok).returncode, 2)

            # P1-R8-02: Unattributed truncated IAR entries with ONLY GNU foil (both orders) -> exit 2 BLOCKED
            for idx_b, rec in enumerate(
                (
                    "stub 0",
                    "stub {Abs",
                    "stub\n    0x20",
                    "stub\n    0x20 0x2",
                    "stub\n    0x20 -",
                )
            ):
                for order_idx, content in enumerate((f"    0x40 live\n{rec}\n", f"{rec}\n    0x40 live\n")):
                    fp = d / f"r8_trunc_gnu_{idx_b}_{order_idx}.map"
                    fp.write_text(content, encoding="utf-8")
                    self.assertEqual(
                        run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode,
                        2,
                        f"failed for {rec!r} order={order_idx}",
                    )

            # P1-R8-03: GNU LD truncated assignments & unclosed PROVIDE -> exit 2 BLOCKED; valid control -> exit 0
            for idx_c, content in enumerate(
                (
                    "    0x20 stub = 0x\n",
                    "    0x20 PROVIDE (stub = .\n",
                    "    0x20 stub = . +\n",
                    "    0x20 PROVIDE (stub\n",
                )
            ):
                fp = d / f"r8_gnu_bad_req_{idx_c}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", "stub").returncode, 2)

            fp_empty_rhs = d / "r8_gnu_empty_rhs.map"
            fp_empty_rhs.write_text("    0x40 live\n    0x20 stub =\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_empty_rhs), "--map-forbid-symbols", "stub").returncode, 2)

            fp_valid_prov = d / "r8_gnu_valid_prov.map"
            fp_valid_prov.write_text("    0x20 PROVIDE (stub = .)\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_valid_prov), "--map-require-symbols", "stub").returncode, 0)

            # P1-R8-04: GNU LD truncated .bss / load address in reserved-RAM check -> exit 2 BLOCKED
            for idx_d, content in enumerate(
                (
                    ".text 0x8000 0x10\n.bss 0x2000 0x\n",
                    ".text 0x8000 0x10\n.mysec 0x2000 0x20 load address 0x\n",
                    ".text 0x8000 0x10\n.bss\n    0x2000 0x\n",
                )
            ):
                fp = d / f"r8_gnu_trunc_sec_{idx_d}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R8-05: Malformed Keil Execution Region header must NOT inherit prior UNINIT -> exit 2 BLOCKED
            fp_keil_trunc = d / "r8_keil_exec_trunc.map"
            fp_keil_trunc.write_text(
                "Execution Region A (Base: 0x1000, Size: 0x10, UNINIT)\n"
                "Execution Region B (Base: 0x2000, Size: 0x20\n"
                " 0x2000 0x20 Zero RW 1 .bss x.o\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_keil_trunc), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R8-06: Spliced u8 char literal prefix & spliced R"( raw string opener
            sp_u8 = d / "r8_sp_u8.cpp"
            sp_u8.write_text(
                "void HAL_Delay(int);\n"
                "auto c=u\\\n"
                "8'a'; /*\n"
                ' R"( */\n'
                "void timer_isr(){ HAL_De\\\n"
                "lay(1); }\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(sp_u8), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_sp_u8.cpp:5")],
            )

            sp_raw = d / "r8_sp_raw.cpp"
            sp_raw.write_text(
                "void HAL_Delay(int);\n"
                "const char *x=R\\\n"
                '"(a)\\\n'
                '"\n'
                "/*\n"
                ')";\n'
                "void timer_isr(){ HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(sp_raw), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_sp_raw.cpp:7")],
            )

            # P1-R8-07: Multi-line block comment inside #if and #define '##'
            pp_blk1 = d / "r8_pp_blk1.cpp"
            pp_blk1.write_text(
                "void HAL_Delay(int);\n"
                "#if 0 /*\n"
                "*/ || 1\n"
                "void timer_isr(){ HAL_Delay(1); }\n"
                "#endif\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(pp_blk1), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_pp_blk1.cpp:4")],
            )

            pp_blk2 = d / "r8_pp_blk2.cpp"
            pp_blk2.write_text(
                "void HAL_Delay(int);\n"
                "#define FEATURE_A 0\n"
                "#define FLAG FEATURE_ /*\n"
                "*/ ## A\n"
                "#if FLAG\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#undef FEATURE_A\n"
                "#define FEATURE_A 1\n"
                "#if FLAG\n"
                "HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(pp_blk2), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_pp_blk2.cpp:14")],
            )

            # P1-R8-08: Unparenthesized compound macro '!F' must NOT be treated as exact negation of 'F'; parenthesized '(1 && 0)' IS atomic
            comp_mac = d / "r8_comp_mac.cpp"
            comp_mac.write_text(
                "void HAL_Delay(int);\n"
                "#define F 1 && 0\n"
                "#if F\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#if !F\n"
                "#else\n"
                "HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(comp_mac), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_comp_mac.cpp:11")],
            )

            atom_mac = d / "r8_atom_mac.cpp"
            atom_mac.write_text(
                "void HAL_Delay(int);\n"
                "#define F (1 && 0)\n"
                "#if F\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#if !F\n"
                "#else\n"
                "HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(atom_mac), "--format", "json").stdout)["findings"], [])

            # P1-R8-09: Trailing decltype(...), parenthesized declarator (timer_isr), parenthesized call (HAL_Delay)(1), & if (HAL_Delay(1))
            for idx_e, line2 in enumerate(
                (
                    "template<int N> auto timer_isr() -> decltype(void()) { HAL_Delay(1); }",
                    "void (timer_isr)(void){ HAL_Delay(1); }",
                    "void timer_isr(){ (HAL_Delay)(1); }",
                    "void timer_isr(){ if (HAL_Delay(1)) {} }",
                    "void timer_isr(){ if ((HAL_Delay)(1)) {} }",
                )
            ):
                fp = d / f"r8_cpp_isr_{idx_e}.cpp"
                fp.write_text(f"void HAL_Delay(int);\n{line2}\n", encoding="utf-8")
                self.assertEqual(
                    [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"]],
                    [("MCU-ISR-001", f"r8_cpp_isr_{idx_e}.cpp:2")],
                )

            # P2-R8-01: Char literal 'A' in '#if FLAG && 'A'' must NOT trigger invalidation when '#define A 1'
            ch_lit_mac = d / "r8_ch_lit_mac.cpp"
            ch_lit_mac.write_text(
                "void HAL_Delay(int);\n"
                "#define FEATURE_A 0\n"
                "#define FLAG FEATURE_ ## A\n"
                "#if FLAG && 'A'\n"
                "void normal()\n"
                "#else\n"
                "void timer_isr()\n"
                "#endif\n"
                "{\n"
                "#define A 1\n"
                "#if FLAG && 'A'\n"
                "HAL_Delay(1);\n"
                "#endif\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(ch_lit_mac), "--format", "json").stdout)["findings"], [])

            # P2-R8-02: Local function prototype inside ISR must NOT trigger MCU-ISR-001
            loc_proto = d / "r8_loc_proto.cpp"
            loc_proto.write_text(
                "void HAL_Delay(int);\n"
                "void timer_isr(){ extern void HAL_Delay(int); void (HAL_Delay)(int); }\n",
                encoding="utf-8",
            )
            self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(loc_proto), "--format", "json").stdout)["findings"], [])

            # P2-R8-03: Targeted mutation killers for all 7 surviving Round 8 mutations
            # Killer 1 & 4: IAR banner + orphan '0x20 Code' must NOT fall back to GNU standalone symbol
            m_banner = d / "r8_mut_banner.map"
            m_banner.write_text("IAR ELF Linker V9.30\n    0x20 Code\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_banner), "--map-require-symbols", "Code").returncode, 2)

            # Killer 2: Standalone attributed truncation 'stub {Abs} X' with valid IAR foil -> exit 2 BLOCKED
            m_attr_x = d / "r8_mut_attr_x.map"
            m_attr_x.write_text("stub {Abs} X\nlive 0x40 Code Gb x.o\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_attr_x), "--map-forbid-symbols", "stub").returncode, 2)

            # Killer 3: Blank-gap protection with GNU assignment foil ('0x40 live = .') -> Code missing (exit 1, NOT 0)
            m_gap_gnu = d / "r8_mut_gap_gnu.map"
            m_gap_gnu.write_text("    0x40 live = .\nstub {Abs}\n\n    0x20 Code\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_gap_gnu), "--map-require-symbols", "Code").returncode, 1)

            # Killer 5: Digit separator followed by splice ("1'\\\n000")
            sp_after_sep = d / "r8_mut_after_sep.cpp"
            sp_after_sep.write_text(
                "void HAL_Delay(int);\n"
                "int n=1'\\\n"
                "000; /*\n"
                ' R"( */\n'
                "void timer_isr(){ HAL_De\\\n"
                "lay(1); }\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(sp_after_sep), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r8_mut_after_sep.cpp:5")],
            )

            # Killer 6: Keil non-UNINIT Zero check (both 2-col and 3-col without Load base header) -> exit 1 FAIL
            for idx_k, kline in enumerate(
                (
                    "    0x2000 0x20 Zero RW 1 .bss x.o\n",
                    "    0x2000 - 0x20 Zero RW 1 .bss x.o\n",
                )
            ):
                fp = d / f"r8_mut_keil_zero_{idx_k}.map"
                fp.write_text(kline, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 1)

            # Killer 7: GNU .bss/.data without load address (single-line and wrapped) -> exit 1 FAIL
            for idx_g, gcontent in enumerate(
                (
                    ".bss 0x2000 0x20\n",
                    ".data 0x2000 0x20\n",
                    ".bss\n    0x2000 0x20\n",
                    ".data\n    0x2000 0x20\n",
                )
            ):
                fp = d / f"r8_mut_gnu_sec_{idx_g}.map"
                fp.write_text(gcontent, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 1)

    def test_v011_r9_grammar_and_isr_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R9-01: Unattributed IAR wrapped entry with '0x Code'/'0x Cod' (with/without blank line, both orders)
            for idx_a, content in enumerate(
                (
                    "    0x40 live\nstub\n    0x Code\n",
                    "    0x40 live\nstub\n    0x Cod\n",
                    "    0x40 live\nstub\n\n    0x Code\n",
                    "stub\n    0x Code\n    0x40 live\n",
                )
            ):
                fp = d / f"r9_iar_0x_{idx_a}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R9-02: GNU broken PROVIDE without '=' and broken addresses ('0xGG', '0') -> exit 2 BLOCKED (both orders)
            for idx_b, bad_rec in enumerate(
                (
                    "    0x20 PROVIDE (stub)",
                    "    0xGG stub = .",
                    "    0 stub = .",
                    "    0xGG stub",
                    "    0 stub",
                )
            ):
                for order_idx, content in enumerate((f"    0x40 live\n{bad_rec}\n", f"{bad_rec}\n    0x40 live\n")):
                    fp = d / f"r9_gnu_bad_{idx_b}_{order_idx}.map"
                    fp.write_text(content, encoding="utf-8")
                    self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R9-03: GNU assignment RHS grammar validation (invalid RHS -> exit 2; valid ternary/builtins -> exit 0)
            for idx_c, bad_rhs in enumerate(
                (
                    "    0x20 stub = ~\n",
                    "    0x20 stub = . ? 1\n",
                    "    0x20 stub = ()\n",
                    "    0x20 stub = (0x20 <<)\n",
                    "    0x20 PROVIDE (stub = ~)\n",
                )
            ):
                fp = d / f"r9_gnu_rhs_bad_{idx_c}.map"
                fp.write_text(bad_rhs, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", "stub").returncode, 2)

            for idx_cv, good_rhs in enumerate(
                (
                    "    0x20 stub = . ? 1 : 2\n",
                    "    0x20 stub = ALIGN (0x10)\n",
                    "    0x20 PROVIDE (stub = (ORIGIN (RAM) + LENGTH (RAM)))\n",
                    "    0x20 stub = ~0x3 & (LOADADDR (.data) + 0x10)\n",
                )
            ):
                fp = d / f"r9_gnu_rhs_good_{idx_cv}.map"
                fp.write_text(good_rhs, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", "stub").returncode, 0)

            # P1-R9-04: GNU wrapped section header at EOF or before blank line -> exit 2 BLOCKED
            for idx_d, content in enumerate(
                (
                    ".text 0x8000 0x10\n.bss\n",
                    ".text 0x8000 0x10\n.data\n",
                    ".text 0x8000 0x10\n.bss\n\n    0x2000 0x20\n",
                )
            ):
                fp = d / f"r9_gnu_wrap_eof_{idx_d}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # Control: Genuine GNU LD empty output section (e.g. ARM GCC .ARM.extab followed by wildcard rule) must PASS
            fp_arm_extab = d / "r9_gnu_empty_extab.map"
            fp_arm_extab.write_text(
                ".text 0x8000 0x10\n.ARM.extab\n *(.ARM.extab* .gnu.linkonce.armextab.*)\n.bss 0x20001000 0x10\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_arm_extab), "--reserved-range", "0x2000:0x20").returncode, 0)

            # P1-R9-05: GNU truncated 'load address' keyword ('loa'/'l') -> exit 2 BLOCKED
            for idx_e, content in enumerate(
                (
                    ".mysec 0x2000 0x20 loa\n",
                    ".mysec\n    0x2000 0x20 loa\n",
                    ".mysec 0x2000 0x20 l\n",
                )
            ):
                fp = d / f"r9_gnu_loa_{idx_e}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R9-06: Keil Execution Region Size with illegal trailing hex char ('0x0Z', '0x20Z, UNINIT') -> exit 2 BLOCKED
            for idx_f, content in enumerate(
                (
                    "Execution Region B (Base: 0x2000, Size: 0x0Z)\n",
                    "Execution Region B (Base: 0x2000, Size: 0x20Z, UNINIT)\n",
                    "Execution Region B (Base: 0x2000, Size: 0x20, Max: 0x40Z, UNINIT)\n",
                )
            ):
                fp = d / f"r9_keil_sizez_{idx_f}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R9-07: Keil truncated section type/columns ('Zer', missing type) -> exit 2 BLOCKED; valid PAD still passes
            for idx_g, bad_sec in enumerate(
                (
                    " 0x2000 - 0x20 Zer\n",
                    " 0x2000 0x20 Zer\n",
                    " 0x2000 - 0x20\n",
                )
            ):
                fp = d / f"r9_keil_trunc_sec_{idx_g}.map"
                fp.write_text(" 0x1000 0x10 Code RO 1 .text x.o\n" + bad_sec, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            fp_kpad = d / "r9_keil_pad_ok.map"
            fp_kpad.write_text(
                " 0x1000 0x10 Code RO 1 .text x.o\n"
                " 0x1010 0x1010 0x04 PAD\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_kpad), "--reserved-range", "0x2000:0x20").returncode, 0)

            # P1-R9-08: Nested arg calls & namespace-qualified calls inside ISR must hit MCU-ISR-001
            for idx_h, src in enumerate(
                (
                    "int rt_mutex_take(int,int); void consume(int);\nvoid timer_isr(){ consume(rt_mutex_take(0,1)); }\n",
                    "int rt_mutex_take(int,int); void consume(int);\nvoid timer_isr(){ consume((rt_mutex_take)(0,1)); }\n",
                    "namespace os { void HAL_Delay(int); }\nvoid timer_isr(){ os::HAL_Delay(1); }\n",
                    "namespace os { void HAL_Delay(int); }\nvoid timer_isr(){ (os::HAL_Delay)(1); }\n",
                )
            ):
                fp = d / f"r9_isr_call_{idx_h}.cpp"
                fp.write_text(src, encoding="utf-8")
                self.assertEqual(
                    [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"]],
                    [("MCU-ISR-001", f"r9_isr_call_{idx_h}.cpp:2")],
                )

            # P2-R9-01: Encoding-prefixed char literals (L'A', u'A', U'A', u8'A') must NOT trigger macro invalidation
            for idx_p, (pref, mac) in enumerate((("L", "L"), ("u", "u"), ("U", "U"), ("u8", "u8"))):
                fp = d / f"r9_enc_char_{idx_p}.cpp"
                fp.write_text(
                    f"#if {pref}'A'\n"
                    "void timer_isr(){\n"
                    f"#define {mac} 1\n"
                    f"#if {pref}'A'\n"
                    "#else\n"
                    "HAL_Delay(1);\n"
                    "#endif\n"
                    "}\n"
                    "#endif\n",
                    encoding="utf-8",
                )
                self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"], [])

            # P2-R9-02: Attributed local function prototypes inside ISR must NOT false-positive, while real calls still hit
            for idx_q, proto in enumerate(
                (
                    "[[maybe_unused]] extern void HAL_Delay(int);",
                    "__attribute__((unused)) extern void HAL_Delay(int);",
                    "extern __attribute__((unused)) void HAL_Delay(int);",
                )
            ):
                fp = d / f"r9_attr_proto_{idx_q}.cpp"
                fp.write_text(
                    "void timer_isr(){\n"
                    f"    {proto}\n"
                    "    HAL_Delay(1);\n"
                    "}\n",
                    encoding="utf-8",
                )
                self.assertEqual(
                    [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"]],
                    [("MCU-ISR-001", f"r9_attr_proto_{idx_q}.cpp:3")],
                )

    def test_v011_r10_adversarial_and_mutation_killers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # P1-R10-01: IAR wrapped & single-line address truncated to '0' -> exit 2 BLOCKED
            for idx_a, content in enumerate(
                (
                    "    0x40 live\nstub\n    0 Code\n",
                    "    0x40 live\nstub\n    0 Cod\n",
                    "stub\n    0 Code\n    0x40 live\n",
                    "    0x40 live\nstub 0 Code Gb x.o [1]\n",
                )
            ):
                fp = d / f"r10_iar_zero_{idx_a}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R10-02: Unindented GNU records (corrupt -> exit 2, valid forbidden -> exit 1) in both orders
            for idx_b, bad_rec in enumerate(
                ("0xGG stub = .", "0 stub = .", "0xGG stub", "0 stub", "0x20 PROVIDE (stub)")
            ):
                for order_idx, content in enumerate((f"    0x40 live\n{bad_rec}\n", f"{bad_rec}\n    0x40 live\n")):
                    fp = d / f"r10_unind_bad_{idx_b}_{order_idx}.map"
                    fp.write_text(content, encoding="utf-8")
                    self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            fp_unind_ok = d / "r10_unind_forbid.map"
            fp_unind_ok.write_text("    0x40 live\n0x20 stub\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_unind_ok), "--map-forbid-symbols", "stub").returncode, 1)

            # P1-R10-03: Preceding bare symbol must NOT swallow subsequent corrupt GNU record; PROVIDE missing '(' -> exit 2
            for idx_c, content in enumerate(
                (
                    "    0x40 live\nfoo\n    0xGG stub\n",
                    "    0x40 live\nfoo\n    0x stub\n",
                    "foo\n    0xGG stub\n    0x40 live\n",
                    "    0x40 live\n    0x20 PROVIDE stub = .)\n",
                )
            ):
                fp = d / f"r10_bare_gnu_{idx_c}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-forbid-symbols", "stub").returncode, 2)

            # P1-R10-04 + P2-R10-05: GNU builtin arity & '.' non-callable & deep nesting (no RecursionError)
            for idx_d, bad_rhs in enumerate(
                (
                    "MIN(1)",
                    "ORIGIN(RAM,ROM)",
                    "ALIGN(1,2,3)",
                    ".(1)",
                    "(" * 250 + ".",
                )
            ):
                fp = d / f"r10_ld_expr_bad_{idx_d}.map"
                fp.write_text(f"    0x20 stub = {bad_rhs}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--map-require-symbols", "stub").returncode, 2)

            fp_deep_ok = d / "r10_ld_deep_ok.map"
            fp_deep_ok.write_text(f"    0x20 stub = {'(' * 250}.{')' * 250}\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_deep_ok), "--map-require-symbols", "stub").returncode, 0)

            # P1-R10-05: GNU truncated '.bss 0 0x20' & unclosed empty-section rule -> exit 2 BLOCKED
            for idx_e, content in enumerate(
                (
                    ".text 0x8000 0x10\n.bss 0 0x20\n",
                    ".text 0x8000 0x10\n.bss\n *(.bss*\n",
                    ".text 0x8000 0x10\n.bss\n *(\n",
                    ".text 0x8000 0x10\n.bss\n PROVIDE\n",
                )
            ):
                fp = d / f"r10_gnu_sec_bad_{idx_e}.map"
                fp.write_text(content, encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R10-06: Keil Execution Region malformed Max/attrs must NOT enable UNINIT -> exit 2 BLOCKED
            for idx_f, hdr in enumerate(
                (
                    "Execution Region B (Base: 0x2000, Size: 0x20, Max: UNINIT)",
                    "Execution Region B (Base: 0x2000, Size: 0x20, Max: 0x40!, UNINIT)",
                    "Execution Region B (Base: 0x2000, Size: 0x20, Max: , UNINIT)",
                )
            ):
                fp = d / f"r10_keil_attr_bad_{idx_f}.map"
                fp.write_text(hdr + "\n 0x2000 - 0x20 Zero RW 1 .bss x.o\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P1-R10-07: Keil 2-col further truncation ('0x2000 0', '0x2000', '0x2000 0 Zero ...') -> exit 2 BLOCKED
            for idx_g, bad_k in enumerate((" 0x2000 0", " 0x2000", " 0x2000 0 Zero RW 1 .bss x.o")):
                fp = d / f"r10_keil_2col_trunc_{idx_g}.map"
                fp.write_text(f" 0x1000 0x10 Code RO 1 .text x.o\n{bad_k}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 2)

            # P2-R10-01: Genuine GNU LD LONG / BYTE copy-table records must PASS
            for idx_h, dline in enumerate(
                (
                    "    0x8000 0x4 LONG 0x2000 ADDR (.data)",
                    "    0x8000 0x1 BYTE 0x00",
                )
            ):
                fp = d / f"r10_gnu_data_dir_{idx_h}.map"
                fp.write_text(f".copy.table 0x8000 0x4\n{dline}\n", encoding="utf-8")
                self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp), "--reserved-range", "0x2000:0x20").returncode, 0)

            # P2-R10-02: Genuine GNU LD '[!provide] PROVIDE (stub = .)' is neither defined nor corrupt
            fp_np1 = d / "r10_np_forbid.map"
            fp_np1.write_text("    0x40 live\n    [!provide] PROVIDE (stub = .)\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_np1), "--map-forbid-symbols", "stub").returncode, 0)

            fp_np2 = d / "r10_np_req.map"
            fp_np2.write_text("    0x20 stub = .\n    [!provide] PROVIDE (stub = .)\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_np2), "--map-require-symbols", "stub").returncode, 0)

            # P2-R10-06: Kill all 3 surviving Round 10 mutations (valid foil + corrupt record, and wrapped GNU input section)
            fp_m1 = d / "r10_mut_rhs_foil.map"
            fp_m1.write_text("    0x40 live\n    0x20 stub = ~\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_m1), "--map-forbid-symbols", "stub").returncode, 2)

            fp_m2 = d / "r10_mut_max_foil.map"
            fp_m2.write_text(
                " 0x1000 0x10 Code RO 1 .text x.o\n"
                "Execution Region B (Base: 0x2000, Size: 0x20, Max: 0x40Z, UNINIT)\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_m2), "--reserved-range", "0x2000:0x20").returncode, 2)

            fp_m3 = d / "r10_mut_gnu_wrap_in.map"
            fp_m3.write_text(
                ".text 0x8000 0x100\n"
                " .text.very_long_input_section_name\n"
                "                0x8000 0x20 foo.o\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(fp_m3), "--reserved-range", "0x2000:0x20").returncode, 0)

            # P1-R10-08: Explicit deref/addr-of calls & arithmetic expression calls inside ISR must hit MCU-ISR-001
            for idx_i, src in enumerate(
                (
                    "void HAL_Delay(int);\nvoid timer_isr(){ (*HAL_Delay)(1); }\n",
                    "void HAL_Delay(int);\nvoid timer_isr(){ (&HAL_Delay)(1); }\n",
                    "int rt_mutex_take(int,int); void consume(int);\nvoid timer_isr(){ consume((*rt_mutex_take)(0,1)); }\n",
                    "int rt_mutex_take(int,int); extern int x;\nvoid timer_isr(){ x - rt_mutex_take(0,1); }\n",
                    "int rt_mutex_take(int,int); extern int x;\nvoid timer_isr(){ x * rt_mutex_take(0,1); }\n",
                    "int rt_mutex_take(int,int); extern int x;\nvoid timer_isr(){ x / rt_mutex_take(0,1); }\n",
                )
            ):
                fp = d / f"r10_isr_expr_{idx_i}.cpp"
                fp.write_text(src, encoding="utf-8")
                self.assertEqual(
                    [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"]],
                    [("MCU-ISR-001", f"r10_isr_expr_{idx_i}.cpp:2")],
                )

            # P2-R10-03: Multi-declarator attributed local prototype must NOT false-positive, while real call hits
            fp_md = d / "r10_multi_decl.cpp"
            fp_md.write_text(
                "void timer_isr(){\n"
                "    [[maybe_unused]] extern void f(int), HAL_Delay(int);\n"
                "    HAL_Delay(1);\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [(f["rule"], f["location"]) for f in json.loads(run_py(HOTSPOTS_CLI, str(fp_md), "--format", "json").stdout)["findings"]],
                [("MCU-ISR-001", "r10_multi_decl.cpp:3")],
            )

            # P2-R10-04: Unevaluated sizeof(...) / decltype(...) operands must NOT false-positive
            for idx_u, stmt in enumerate(
                (
                    "(void)sizeof(rt_mutex_take(0,1));",
                    "decltype(rt_mutex_take(0,1)) v = 0; (void)v;",
                )
            ):
                fp = d / f"r10_uneval_{idx_u}.cpp"
                fp.write_text(f"int rt_mutex_take(int,int);\nvoid timer_isr(){{ {stmt} }}\n", encoding="utf-8")
                self.assertEqual(json.loads(run_py(HOTSPOTS_CLI, str(fp), "--format", "json").stdout)["findings"], [])

    def test_isr_scanner_ignores_macros_prototypes_and_calls_in_headers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            hdr = d / "task.h"
            hdr.write_text(
                "#define taskENTER_CRITICAL_FROM_ISR() portSET_INTERRUPT_MASK_FROM_ISR()\n"
                "#define MULTI_LINE_ISR(x) \\\n"
                "    do { foo_ISR(x); } while (0)\n"
                "void DMA_IRQHandler(\n"
                "    int ch\n"
                ") PRIVILEGED_FUNCTION;\n"
                "void vTaskDelay(int ticks) PRIVILEGED_FUNCTION;\n"
                "void normal_fn(void) {\n"
                "    if (check_isr(1)) { HAL_Delay(1); }\n"
                "    foo_isr(2);\n"
                "    vTaskDelay(10);\n"
                "}\n"
                "void TIM3_IRQHandler(void) {} HAL_Delay(1);\n"
                "DECLARE_ALIAS_ISR(foo)\n"
                "void normal_after_macro(void) {\n"
                "    HAL_Delay(1);\n"
                "}\n"
                "DECLARE_ALIAS_ISR(bar)\n"
                "static inline void EXTI_IRQHandler(\n"
                "    void\n"
                ") __attribute__((interrupt)) {\n"
                "    vTaskDelay(1);\n"
                "}\n",
                encoding="utf-8",
            )
            res = run_py(HOTSPOTS_CLI, str(hdr), "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)
            findings = json.loads(res.stdout)["findings"]
            self.assertEqual(len(findings), 1, findings)
            self.assertEqual(findings[0]["rule"], "MCU-ISR-001")
            self.assertEqual(findings[0]["location"], "task.h:22")


class TestMcuHotspotScanner(unittest.TestCase):
    def test_balanced_while_single_line_irq_guarded_underflow_and_exemptions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = d / "flash.c"
            src.write_text(
                "\n".join(
                    [
                        "int guarded_ok(unsigned addr, unsigned len) {",
                        "    if (addr >= END) return -1;",
                        "    if ((addr < START) || (len > (size_t)(END - addr))) return -1;",
                        "    return 0;",
                        "}",
                        "int unguarded(unsigned addr, unsigned len) {",
                        "    if ((addr < START)",
                        "        || (len > (size_t)(END - addr))) return -1;",
                        "    while (HAL_GET_FLAG(x));",
                        "    while (flag_get(x) == 0) {}",
                        "    SCB->CPACR = 0x00F00000U;",
                        "    __set_CONTROL(0);",
                        "    return 0;",
                        "}",
                        "void TIM1_IRQHandler(void) { HAL_Delay(1); }",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            res = run_py(HOTSPOTS_CLI, str(d), "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)  # heuristic hotspots are REVIEW, not BLOCK
            findings = json.loads(res.stdout)["findings"]
            rules = [f["rule"] for f in findings]
            self.assertEqual(rules.count("MCU-UNDERFLOW-001"), 1)  # guarded_ok skipped, multiline unguarded caught
            self.assertEqual(rules.count("MCU-WAIT-001"), 2)       # both nested-paren whiles caught
            self.assertEqual(rules.count("MCU-ISR-001"), 1)        # single-line IRQ caught
            self.assertNotIn("MCU-JMP-001", rules)                 # 0x00F00000 is not zero

            # Inline exemption must only apply to its own line, not adjacent line
            src.write_text(
                "void f(void) {\n"
                "    while (HAL_GET_FLAG(x)); // mcu-rules: allow MCU-WAIT-001 reason: one line only\n"
                "    while (HAL_GET_FLAG(y));\n"
                "}\n",
                encoding="utf-8",
            )
            res2 = run_py(HOTSPOTS_CLI, str(d), "--format", "json")
            self.assertEqual(res2.returncode, 0)
            self.assertEqual(len(json.loads(res2.stdout)["findings"]), 1)

            # Empty directory with no C files -> status N/A (not PASS)
            empty_dir = d / "docs_only"
            empty_dir.mkdir()
            (empty_dir / "README.md").write_text("# doc\n", encoding="utf-8")
            res_na = run_py(HOTSPOTS_CLI, str(empty_dir), "--format", "json")
            self.assertEqual(res_na.returncode, 0)
            self.assertEqual(json.loads(res_na.stdout)["status"], "N/A")

    def test_v2_edge_cases_uninit_name_zero_hex_conflict_rtab_and_cpp14_sep(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # R1: RW_UNINIT region name without UNINIT attribute must FAIL
            m_uninit = d / "rw_uninit.map"
            m_uninit.write_text(
                "    Execution Region RW_UNINIT (Exec base: 0x20000000, Load base: 0x08000000, Size: 0x20, Max: 0x20, ABSOLUTE)\n"
                "    0x20000000 - 0x20 Zero RW 1 .bss x.o\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_uninit), "--reserved-range", "0x20000000:32").returncode, 1)

            # R2: Map with zero valid symbols cannot PASS --map-forbid-symbols
            readme = d / "README.md"
            readme.write_text("# empty\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(readme), "--map-forbid-symbols", "stub").returncode, 2)

            # R2: Conflicting Region$$Table$$Limit exits 2
            m_conf = d / "conf.map"
            m_conf.write_text(
                "    Region$$Table$$Base   0x08005450   Number   0   a.o\n"
                "    Region$$Table$$Limit  0x08005460   Number   0   a.o\n"
                "    Region$$Table$$Limit  0x08005470   Number   0   b.o\n"
                "    Execution Region RW_IRAM1 (Base: 0x20000000, Size: 0x10, Max: 0x100, ABSOLUTE)\n",
                encoding="utf-8",
            )
            hfile = d / "img.hex"
            hfile.write_text(build_hex([(0x08005450, struct.pack("<IIII", 0x08005480, 0x20000000, 0x10, 0x10))]), encoding="utf-8")
            self.assertEqual(
                run_py(ARTIFACTS_CLI, "--map", str(m_conf), "--hex", str(hfile), "--reserved-range", "0x2001FFE0:0x20").returncode,
                2,
            )

            # R3: Zero-length type-00 HEX record exits 2
            zhex = d / "zero.hex"
            zhex.write_text(":0000000000\n:00000001FF\n", encoding="utf-8")
            self.assertEqual(run_py(ARTIFACTS_CLI, "--hex", str(zhex), "--reserved-range", "0x2001FFE0:0x20").returncode, 2)

            # R8: 1-byte flash range cannot pass Cortex-M vector check
            vbin = d / "v.bin"
            vbin.write_bytes(struct.pack("<II", 0x20020000, 0x08010001))
            self.assertEqual(
                run_py(
                    ARTIFACTS_CLI,
                    "--vector-bin",
                    str(vbin),
                    "--app-base",
                    "0x08010000",
                    "--ram-start",
                    "0x20000000",
                    "--ram-end",
                    "0x20020000",
                    "--flash-end",
                    "0x08010001",
                ).returncode,
                2,
            )

            # R11 + R12: exact line binding for underflow + last-line IRQ + C++14 digit separator
            cpp = d / "edge.cpp"
            cpp.write_text(
                "int x;\n"
                "if ((addr < START) || (len > (END - addr))) return; // mcu-rules: allow MCU-UNDERFLOW-001 reason: checked\n"
                "void UART_IRQHandler(void) {\n"
                "    auto n = 1'000;\n"
                "    HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            res_edge = run_py(HOTSPOTS_CLI, str(cpp), "--format", "json")
            self.assertEqual(res_edge.returncode, 0)
            rules = [f["rule"] for f in json.loads(res_edge.stdout)["findings"]]
            self.assertEqual(rules, ["MCU-ISR-001"])  # underflow exempted on exact line 2, 1'000 didn't swallow HAL_Delay!

            # v3 P1-01: Overlapping Keil Execution Region with only Base/Size (no Load base, no UNINIT, no child sections) -> exit 2
            m_ambig = d / "ambig.map"
            m_ambig.write_text(
                "Execution Region RW_OTHER (Base: 0x20000000, Size: 0x20, Max: 0x20, ABSOLUTE)\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_ambig), "--reserved-range", "0x20000000:32").returncode, 2)

            # v3 P1-02: GNU LD location counter `.` must NOT count as valid symbol evidence
            m_dot = d / "dot.map"
            m_dot.write_text(
                "                0x0000000008000000                . = ALIGN (0x4)\n"
                "                0x0000000008000004                . = ORIGIN (RAM)\n"
                "                0x0000000008000008                . = . + 0x4\n",
                encoding="utf-8",
            )
            self.assertEqual(run_py(ARTIFACTS_CLI, "--map", str(m_dot), "--map-forbid-symbols", "stub").returncode, 2)

            # v3 P2-02: Prefixed char literals (L' ', u'!') and raw strings (u8R"tag(...)tag") must NOT swallow ISR check
            pref = d / "prefixed.cpp"
            pref.write_text(
                "auto a = u'!';\n"
                "auto b = L' ';\n"
                'auto s = u8R"tag(x" y)tag";\n'
                "void TIM2_IRQHandler(void) { HAL_Delay(1); }\n",
                encoding="utf-8",
            )
            res_pref = run_py(HOTSPOTS_CLI, str(pref), "--format", "json")
            self.assertEqual(res_pref.returncode, 0)
            self.assertEqual([f["rule"] for f in json.loads(res_pref.stdout)["findings"]], ["MCU-ISR-001"])

            # v4 P1-01: Partial Keil child section outside reserved range leaves unexplained gap -> exit 2 BLOCKED
            m_partial = d / "partial_keil.map"
            m_partial.write_text(
                "Execution Region RW_RAM (Base: 0x20000000, Size: 0x20, Max: 0x20, ABSOLUTE)\n"
                "    0x20000000 0x10 Data RW 1 .data a.o\n",
                encoding="utf-8",
            )
            self.assertEqual(
                run_py(ARTIFACTS_CLI, "--map", str(m_partial), "--reserved-range", "0x20000010:0x10").returncode,
                2,
            )

            # v4 P2-01: Legitimate GNU LD symbol named END must be caught by --map-forbid-symbols END
            m_end = d / "end_sym.map"
            m_end.write_text(
                "                0x0000000000008080                END = 0x8080\n"
                "                0x0000000000008010                live = 0x8010\n",
                encoding="utf-8",
            )
            res_end = run_py(ARTIFACTS_CLI, "--map", str(m_end), "--map-forbid-symbols", "END", "--format", "json")
            self.assertEqual(res_end.returncode, 1)
            self.assertIn("MCU-PROD-SYM-002", [f["rule"] for f in json.loads(res_end.stdout)["findings"]])

            # v4/v5 P2-02: Punctuation raw string delimiters, hex float digit sep, and identifier-minus-number (code-1'000)
            for idx_cpp, prefix_line in enumerate(
                (
                    'auto s = u8R"a-b(x"y)a-b";',
                    'auto s = LR"!(x"y)!";',
                    "auto n = 0x1p1'0;",
                    "auto n = 0x1.fp-1'0;",
                    "int code = 0; auto n = code-1'000;",
                    "int code = 0; auto n = code+0x1.fp-1'0;",
                )
            ):
                p_cpp = d / f"v4_lit_{idx_cpp}.cpp"
                p_cpp.write_text(f"{prefix_line}\nvoid TIM2_IRQHandler(void) {{ HAL_Delay(1); }}\n", encoding="utf-8")
                r_cpp = run_py(HOTSPOTS_CLI, str(p_cpp), "--format", "json")
                self.assertEqual(r_cpp.returncode, 0)
                self.assertEqual(
                    [f["rule"] for f in json.loads(r_cpp.stdout)["findings"]],
                    ["MCU-ISR-001"],
                    f"failed for {prefix_line}",
                )


if __name__ == "__main__":
    unittest.main()
