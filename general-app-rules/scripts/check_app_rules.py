#!/usr/bin/env python3
"""Unified read-only entry point for general-app-rules static checks.

Exit codes:
  0: No BLOCK findings and no invalid/stale exemptions
  1: One or more BLOCK findings or invalid/stale exemptions
  2: Usage error, invalid compile_commands.json, or missing target path
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path
from typing import List

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_python import scan_python_target  # noqa: E402
from check_qt_cpp import scan_qt_cpp_target  # noqa: E402
from check_repo_app import scan_repo_target  # noqa: E402


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Unified read-only checker for general-app-rules.")
    parser.add_argument("target", type=Path, help="Target project directory or file")
    parser.add_argument("--profile", choices=["all", "qt-cpp", "python", "repo"], default="all")
    parser.add_argument("--qt6-only", action="store_true", help="Enable Qt6-only CMake link gate")
    parser.add_argument("--compile-commands", type=Path, help="Optional validated compile_commands.json for Qt/C++")
    parser.add_argument("--lf-path", action="append", default=[], help="Relative path prefixes requiring LF endings")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    results: List[dict] = []
    try:
        if args.profile in {"all", "python"}:
            results.append(scan_python_target(args.target))
        if args.profile in {"all", "qt-cpp"}:
            results.append(
                scan_qt_cpp_target(args.target, qt6_only=args.qt6_only, compile_commands=args.compile_commands)
            )
        if args.profile in {"all", "repo"}:
            results.append(scan_repo_target(args.target, lf_paths=args.lf_path))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    for r in results:
        r_blocks = sum(1 for f in r["findings"] if f["level"] == "BLOCK")
        r_reviews = sum(1 for f in r["findings"] if f["level"] == "REVIEW")
        if r["files_scanned"] == 0:
            r["status"] = "N/A"
        elif r_blocks:
            r["status"] = "FAIL"
        elif r_reviews:
            r["status"] = "REVIEW"
        else:
            r["status"] = "PASS"

    total_files = sum(r["files_scanned"] for r in results)
    all_findings = [f for r in results for f in r["findings"]]
    blocks = [f for f in all_findings if f["level"] == "BLOCK"]
    reviews = [f for f in all_findings if f["level"] == "REVIEW"]
    infos = [f for f in all_findings if f["level"] == "INFO"]

    if total_files == 0:
        status = "N/A"
    elif blocks:
        status = "FAIL"
    elif reviews:
        status = "REVIEW"
    else:
        status = "PASS"

    payload = {
        "status": status,
        "profile": args.profile,
        "summary": {
            "files_scanned": total_files,
            "block": len(blocks),
            "review": len(reviews),
            "info": len(infos),
        },
        "checkers": results,
    }

    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f"check_app_rules ({args.profile}): {status} "
            f"(files={total_files}, block={len(blocks)}, review={len(reviews)}, info={len(infos)})"
        )
        for r in results:
            print(f"  -- {r['checker']} [{r['status']}] ({r['analysis_mode']}, files={r['files_scanned']}) --")
            for f in r["findings"]:
                print(f"    [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")

    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
