#!/usr/bin/env python3
"""Merged systemd unit, tmpfiles.d, udev, and production security checker for embedded-linux-rules.

Supports cross-directory systemd unit + drop-in precedence:
  usr/lib/systemd/system < lib/systemd/system < run/systemd/system < etc/systemd/system

Checks:
  - LINUX-TMPFILES-001 (BLOCK): tmpfiles.d mutates mode/owner/recreates protected system dirs (/run/lock, /tmp, /var/tmp)
  - LINUX-UNIT-LIMIT-001 (REVIEW): restarting service lacks active StartLimitIntervalSec/StartLimitBurst (incl. =0 disabling)
  - LINUX-UNIT-DROPIN-001 (REVIEW): drop-in appends ExecStartPre without clearing first when base unit defines ExecStartPre
  - LINUX-UDEV-NEG-001 (REVIEW): fragile negative ATTR{name}!= match or console ttyFIQ binding in udev rules
  - LINUX-PROD-SEC-001 (REVIEW, --profile prod): weak default password, serial --autologin, or enabled TCP adbd

Exit codes:
  0: No BLOCK findings
  1: One or more BLOCK findings
  2: Usage or target path error
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Tuple

PROTECTED_TMPFILES_DIRS = {"/run/lock", "/var/lock", "/tmp", "/var/tmp"}
SYSTEMD_SEARCH_ORDER = [
    "usr/lib/systemd/system",
    "lib/systemd/system",
    "run/systemd/system",
    "etc/systemd/system",
]
KEY_ALIASES = {
    ("Unit", "StartLimitInterval"): ("Unit", "StartLimitIntervalSec"),
}


def parse_systemd_ini(path: Path) -> List[Tuple[str, str, str, int]]:
    entries: List[Tuple[str, str, str, int]] = []
    section = ""
    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            sec_k = KEY_ALIASES.get((section, k.strip()), (section, k.strip()))
            entries.append((sec_k[0], sec_k[1], v.strip(), lineno))
    return entries


def is_masked_unit(p: Path) -> bool:
    if p.is_symlink():
        try:
            target = os.readlink(p)
            return target == "/dev/null"
        except OSError:
            return False
    return False


def is_disabled_interval(val: str) -> bool:
    v = val.strip().lower()
    if not v or v in {"0", "0s", "0ms", "0us", "0min", "0h", "infinity"}:
        return True
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:s|sec|ms|us|min|h)?$", v)
    return bool(m and float(m.group(1)) == 0.0)


def is_disabled_burst(val: str) -> bool:
    v = val.strip()
    if not v:
        return True
    return v.isdigit() and int(v) == 0


def discover_unit_dirs(root: Path) -> List[Tuple[int, Path]]:
    """Return ordered (priority, dir_path) for systemd unit directories, ignoring *.wants/*.requires."""
    found: List[Tuple[int, Path]] = []
    for prio, rel in enumerate(SYSTEMD_SEARCH_ORDER):
        d = root / rel
        if d.is_dir():
            found.append((prio, d))
    if not found:
        # Flat directory fallback (e.g. direct unit folder without etc/systemd/system prefix)
        for p in sorted(root.iterdir()):
            if p.name.endswith(".service") or (p.is_dir() and p.name.endswith(".service.d")):
                found.append((0, root))
                break
    return found


def check_systemd_units(root: Path, findings: List[dict]) -> int:
    base_units: Dict[str, List[Tuple[int, Path]]] = {}
    dropins_by_unit: Dict[str, Dict[str, Tuple[int, Path]]] = {}

    for prio, udir in discover_unit_dirs(root):
        for entry in sorted(udir.iterdir()):
            if entry.name.endswith(".service"):
                if is_masked_unit(entry) or entry.is_file():
                    base_units.setdefault(entry.name, []).append((prio, entry))
            elif entry.is_dir() and entry.name.endswith(".service.d"):
                unit_name = entry.name[:-2]
                for conf in sorted(entry.glob("*.conf")):
                    if not conf.is_file():
                        continue
                    slot = dropins_by_unit.setdefault(unit_name, {})
                    prev = slot.get(conf.name)
                    if prev is None or prio >= prev[0]:
                        slot[conf.name] = (prio, conf)

    all_unit_names = sorted(set(base_units.keys()) | set(dropins_by_unit.keys()))
    checked = 0
    for unit_name in all_unit_names:
        candidates = sorted(base_units.get(unit_name, []), key=lambda x: (x[0], x[1].as_posix()))
        base_path = candidates[-1][1] if candidates else None
        if base_path is not None and is_masked_unit(base_path):
            checked += 1
            continue

        checked += 1
        base_rel = base_path.relative_to(root).as_posix() if base_path else f"<external>/{unit_name}"
        base_entries = parse_systemd_ini(base_path) if base_path else []
        base_has_exec_pre = any(sec == "Service" and k == "ExecStartPre" and v for sec, k, v, _ in base_entries)

        merged: Dict[Tuple[str, str], List[str]] = {}
        for sec, k, v, _ in base_entries:
            merged.setdefault((sec, k), []).append(v)

        ordered_dropins = [
            path for _name, (_p, path) in sorted(dropins_by_unit.get(unit_name, {}).items(), key=lambda kv: kv[0])
        ]
        cleared_exec_pre = False
        for dp in ordered_dropins:
            dp_rel = dp.relative_to(root).as_posix()
            for sec, k, v, ln in parse_systemd_ini(dp):
                if sec == "Service" and k == "ExecStartPre":
                    if v == "":
                        cleared_exec_pre = True
                        merged[(sec, k)] = []
                    else:
                        if base_has_exec_pre and not cleared_exec_pre:
                            findings.append(
                                {
                                    "rule": "LINUX-UNIT-DROPIN-001",
                                    "level": "REVIEW",
                                    "location": f"{dp_rel}:{ln}",
                                    "message": f"Drop-in appends ExecStartPre={v!r} after base unit ({base_rel}) ExecStartPre without clearing (`ExecStartPre=`); verify execution order.",
                                }
                            )
                        merged.setdefault((sec, k), []).append(v)
                else:
                    merged.setdefault((sec, k), []).append(v)

        restart_vals = [v.lower() for v in merged.get(("Service", "Restart"), []) if v]
        restarting = bool(restart_vals and restart_vals[-1] not in {"no", "none"})
        # Both StartLimitInterval and StartLimitIntervalSec are normalized in chronological order
        interval_vals = merged.get(("Unit", "StartLimitIntervalSec"), [])
        burst_vals = merged.get(("Unit", "StartLimitBurst"), [])
        eff_interval = interval_vals[-1] if interval_vals else ""
        eff_burst = burst_vals[-1] if burst_vals else ""

        if restarting:
            if not interval_vals or not burst_vals:
                findings.append(
                    {
                        "rule": "LINUX-UNIT-LIMIT-001",
                        "level": "REVIEW",
                        "location": base_rel,
                        "message": f"Service with Restart={restart_vals[-1]!r} lacks explicit StartLimitIntervalSec/StartLimitBurst in merged unit.",
                    }
                )
            elif is_disabled_interval(eff_interval) or is_disabled_burst(eff_burst):
                findings.append(
                    {
                        "rule": "LINUX-UNIT-LIMIT-001",
                        "level": "REVIEW",
                        "location": base_rel,
                        "message": f"Service with Restart={restart_vals[-1]!r} disables restart rate-limiting (StartLimitIntervalSec={eff_interval!r}, StartLimitBurst={eff_burst!r}).",
                    }
                )
    return checked


def check_tmpfiles(root: Path, findings: List[dict]) -> int:
    checked = 0
    for tf in sorted(root.rglob("*.conf")):
        if "tmpfiles.d" not in tf.parts:
            continue
        checked += 1
        rel = tf.relative_to(root).as_posix()
        for lineno, raw in enumerate(tf.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            raw_kind = parts[0]
            base_kind = re.sub(r"[!+~=-]+$", "", raw_kind)
            target_dir = parts[1].rstrip("/") or "/"
            mode = parts[2] if len(parts) > 2 else "-"
            user = parts[3] if len(parts) > 3 else "-"
            group = parts[4] if len(parts) > 4 else "-"
            mutates_attrs = any(x != "-" for x in (mode, user, group))

            if target_dir in PROTECTED_TMPFILES_DIRS:
                if base_kind == "D" or (base_kind in {"d", "z", "Z", "e"} and mutates_attrs):
                    findings.append(
                        {
                            "rule": "LINUX-TMPFILES-001",
                            "level": "BLOCK",
                            "location": f"{rel}:{lineno}",
                            "message": f"tmpfiles.d rule ({raw_kind} {target_dir} {mode} {user} {group}) mutates protected system directory; use a dedicated subdirectory like {target_dir}/<app>.",
                        }
                    )
    return checked


def check_udev_rules(root: Path, findings: List[dict]) -> int:
    checked = 0
    for uf in sorted(root.rglob("*.rules")):
        if any(part in {".git", "node_modules"} for part in uf.parts):
            continue
        checked += 1
        rel = uf.relative_to(root).as_posix()
        for lineno, raw in enumerate(uf.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if re.search(r'ATTR\{name\}\s*!=\s*"[^"]+"', line):
                findings.append(
                    {
                        "rule": "LINUX-UDEV-NEG-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{lineno}",
                        "message": "Negative ATTR{name}!= match is fragile against kernel sysfs suffixes (e.g. '<driver> <dev>'); prefer positive DRIVERS==/KERNELS== matching.",
                    }
                )
            if "ttyFIQ" in line and "SYMLINK" in line:
                findings.append(
                    {
                        "rule": "LINUX-UDEV-NEG-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{lineno}",
                        "message": "Debug console ttyFIQ referenced in SYMLINK udev rule; verify console isolation.",
                    }
                )
    return checked


def check_prod_security(root: Path, findings: List[dict]) -> int:
    checked = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in {".sh", ".service", ".conf"}:
            continue
        if any(part in {".git", "node_modules"} for part in p.parts):
            continue
        checked += 1
        rel = p.relative_to(root).as_posix()
        for lineno, raw in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "--autologin" in line:
                findings.append(
                    {
                        "rule": "LINUX-PROD-SEC-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{lineno}",
                        "message": "Production profile contains serial/tty --autologin; disable in production images.",
                    }
                )
            if re.search(r"chpasswd.*123456|:123456\b", line):
                findings.append(
                    {
                        "rule": "LINUX-PROD-SEC-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{lineno}",
                        "message": "Weak default password (123456) detected under production profile.",
                    }
                )
            if re.search(r"\badbd\.service\b", line) and re.search(r"enable|WantedBy", line):
                findings.append(
                    {
                        "rule": "LINUX-PROD-SEC-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{lineno}",
                        "message": "adbd.service enabled in production profile; verify network debug port policy.",
                    }
                )
    return checked


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Check merged systemd units, tmpfiles.d, udev, and prod baseline.")
    parser.add_argument("target", type=Path, help="Rootfs overlay or system config directory")
    parser.add_argument("--profile", choices=["dev", "prod"], default="dev")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.is_dir():
        print(f"ERROR: directory not found: {args.target}", file=sys.stderr)
        return 2

    findings: List[dict] = []
    n_units = check_systemd_units(args.target, findings)
    n_tmp = check_tmpfiles(args.target, findings)
    n_udev = check_udev_rules(args.target, findings)
    n_prod = check_prod_security(args.target, findings) if args.profile == "prod" else 0
    total_checked = n_units + n_tmp + n_udev + n_prod

    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    if total_checked == 0:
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
                    "profile": args.profile,
                    "checked": {"units": n_units, "tmpfiles": n_tmp, "udev": n_udev, "prod_files": n_prod},
                    "block_count": len(blocks),
                    "review_count": len(reviews),
                    "findings": findings,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(
            f"check_linux_units: {status} (units={n_units}, tmpfiles={n_tmp}, udev={n_udev}, "
            f"block={len(blocks)}, review={len(reviews)})"
        )
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
