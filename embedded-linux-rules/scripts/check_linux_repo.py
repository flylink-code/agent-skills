#!/usr/bin/env python3
"""Repository binary hygiene and cross-repo path contract checker for embedded-linux-rules.

Exit codes:
  0: PASS (no BLOCK findings, all required cross-repo paths present)
  1: FAIL (disallowed binary/image/SDK artifact found)
  2: BLOCKED / ERROR (required cross-repo path missing, invalid whitelist, or invalid arguments)
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

FORBIDDEN_EXTS = {".img", ".iso", ".exe", ".dll", ".msi"}
ARCHIVE_IMG_SUFFIXES = (".tar.xz", ".tar.gz", ".tar.bz2", ".img.gz")
SDK_TREE_MARKERS = {
    "kernel": ("Kconfig", "MAINTAINERS"),
    "u-boot": ("Kconfig", "board"),
    "buildroot": ("Config.in", "package"),
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_BYTES_CEILING = 10**15  # 1 PB sanity cap


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_rel_path(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"whitelist path must be a non-empty string, got {type(raw).__name__}")
    rel = raw.strip().replace("\\", "/")
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise ValueError(f"whitelist path must be a relative path, got {raw!r}")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"whitelist path contains invalid traversal: {raw!r}")
    return "/".join(parts)


def strict_object_pairs_hook(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    obj: Dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate JSON key {k!r}")
        obj[k] = v
    return obj


def load_whitelist(path: Path) -> Dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=strict_object_pairs_hook)
    out: Dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            rel = normalize_rel_path(k)
            sha = v.strip().lower() if isinstance(v, str) else ""
            if not SHA256_RE.match(sha):
                raise ValueError(f"whitelist entry {k!r} must have a valid 64-hex SHA-256")
            if rel in out:
                raise ValueError(f"duplicate normalized whitelist path {rel!r}")
            out[rel] = sha
        return out
    if isinstance(data, list):
        for idx, item in enumerate(data):
            if not isinstance(item, dict) or "path" not in item or "sha256" not in item:
                raise ValueError(f"whitelist item #{idx} must be an object with 'path' and 'sha256'")
            rel = normalize_rel_path(item["path"])
            sha = item["sha256"].strip().lower() if isinstance(item["sha256"], str) else ""
            if not SHA256_RE.match(sha):
                raise ValueError(f"whitelist item #{idx} ({rel!r}) must have a valid 64-hex SHA-256")
            if rel in out:
                raise ValueError(f"duplicate normalized whitelist path {rel!r}")
            out[rel] = sha
        return out
    raise ValueError("whitelist JSON must be object {relpath: sha256} or list of {path, sha256}")


def list_repo_files(target: Path) -> Tuple[str, List[Path]]:
    if (target / ".git").exists():
        try:
            res = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(target), "ls-files", "-z"],
                capture_output=True,
                timeout=15,
            )
            if res.returncode == 0:
                files: List[Path] = []
                for entry in res.stdout.split(b"\0"):
                    if not entry:
                        continue
                    rel = entry.decode("utf-8", errors="replace")
                    p = target / rel
                    if p.is_file():
                        files.append(p)
                return "git-tracked", sorted(files)
        except (OSError, subprocess.TimeoutExpired):
            pass
    out = [
        p
        for p in sorted(target.rglob("*"))
        if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(target).parts[:-1])
    ]
    return "filesystem", out


def looks_like_full_sdk_dir(dir_rel: str, scan_mode: str, target: Path, tracked_entries: Set[str]) -> bool:
    name = Path(dir_rel).name.lower()
    if name.startswith("kernel-"):
        markers = SDK_TREE_MARKERS["kernel"]
    elif name == "u-boot":
        markers = SDK_TREE_MARKERS["u-boot"]
    elif name == "buildroot":
        markers = SDK_TREE_MARKERS["buildroot"]
    else:
        return False

    if scan_mode == "git-tracked":
        # Only inspect paths present in the tracked set (ignore untracked local worktree files)
        prefix = dir_rel + "/"
        return all(
            (prefix + m) in tracked_entries or any(e.startswith(prefix + m + "/") for e in tracked_entries)
            for m in markers
        )
    d = target / dir_rel
    return all((d / m).exists() for m in markers)


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Check embedded Linux repo binary hygiene and cross-repo paths.")
    parser.add_argument("target", type=Path, help="Repository root directory")
    parser.add_argument("--whitelist", type=Path, help="Optional JSON whitelist (strict 64-hex SHA-256 required)")
    parser.add_argument(
        "--max-binary-mb",
        type=float,
        default=10.0,
        help="Flag non-whitelisted files larger than this size in MiB (finite positive, default: 10.0)",
    )
    parser.add_argument(
        "--require-path",
        action="append",
        default=[],
        help="Cross-repo contract path NAME=PATH (or env var NAME); missing or empty path returns BLOCKED (exit 2)",
    )
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.is_dir():
        print(f"ERROR: directory not found: {args.target}", file=sys.stderr)
        return 2
    max_bytes_f = args.max_binary_mb * 1024 * 1024
    if not math.isfinite(args.max_binary_mb) or not math.isfinite(max_bytes_f) or args.max_binary_mb <= 0 or max_bytes_f > MAX_BYTES_CEILING:
        print(f"ERROR: --max-binary-mb out of valid range: {args.max_binary_mb!r}", file=sys.stderr)
        return 2
    max_bytes = int(max_bytes_f)

    whitelist: Dict[str, str] = {}
    if args.whitelist:
        if not args.whitelist.is_file():
            print(f"ERROR: whitelist not found: {args.whitelist}", file=sys.stderr)
            return 2
        try:
            whitelist = load_whitelist(args.whitelist)
        except Exception as exc:
            print(f"ERROR: invalid whitelist JSON: {exc}", file=sys.stderr)
            return 2

    blocked_paths: List[dict] = []
    for spec in args.require_path:
        resolved: Optional[Path] = None
        if "=" in spec:
            name, raw_p = spec.split("=", 1)
            name = name.strip()
            raw_p = raw_p.strip()
            if not name:
                print(f"ERROR: --require-path missing contract name: {spec!r}", file=sys.stderr)
                return 2
            resolved = Path(raw_p) if raw_p else None
        else:
            name = spec.strip()
            if not name:
                print(f"ERROR: --require-path empty contract name: {spec!r}", file=sys.stderr)
                return 2
            env_v = os.environ.get(name, "").strip()
            resolved = Path(env_v) if env_v else None
        if resolved is None or not resolved.exists():
            blocked_paths.append(
                {
                    "contract": name,
                    "path": str(resolved) if resolved else "(empty/unset)",
                    "message": f"Cross-repo path {name} is missing or empty; set CLI --require-path {name}=<path> or env {name}.",
                }
            )

    scan_mode, files = list_repo_files(args.target)
    tracked_entries = {p.relative_to(args.target).as_posix() for p in files}
    findings: List[dict] = []
    checked_sdk_dirs: Set[str] = set()

    for p in files:
        rel = p.relative_to(args.target).as_posix()
        cur = p.parent
        while cur != args.target and args.target in cur.parents:
            d_rel = cur.relative_to(args.target).as_posix()
            if d_rel not in checked_sdk_dirs:
                checked_sdk_dirs.add(d_rel)
                if looks_like_full_sdk_dir(d_rel, scan_mode, args.target, tracked_entries):
                    findings.append(
                        {
                            "rule": "LINUX-REPO-SDK-001",
                            "level": "BLOCK",
                            "location": d_rel,
                            "message": f"Full upstream SDK/kernel source tree {cur.name!r} committed; manage via patch/overlay.",
                        }
                    )
            cur = cur.parent

        lower_name = p.name.lower()
        if rel in whitelist:
            if sha256_file(p).lower() != whitelist[rel]:
                findings.append(
                    {
                        "rule": "LINUX-REPO-WHITELIST-001",
                        "level": "BLOCK",
                        "location": rel,
                        "message": "Whitelisted vendor binary SHA-256 mismatch.",
                    }
                )
            continue

        if p.suffix.lower() in FORBIDDEN_EXTS or any(lower_name.endswith(sfx) for sfx in ARCHIVE_IMG_SUFFIXES):
            findings.append(
                {
                    "rule": "LINUX-REPO-BIN-001",
                    "level": "BLOCK",
                    "location": rel,
                    "message": f"Disallowed generated image or foreign-platform binary ({p.name}); remove or explicitly whitelist with SHA-256.",
                }
            )
            continue

        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > max_bytes:
            findings.append(
                {
                    "rule": "LINUX-REPO-SIZE-001",
                    "level": "REVIEW",
                    "location": rel,
                    "message": f"Unlisted large file ({size / (1024 * 1024):.2f} MiB > {args.max_binary_mb} MiB).",
                }
            )

    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
    status = "BLOCKED" if blocked_paths else ("FAIL" if blocks else ("REVIEW" if reviews else "PASS"))

    if args.format == "json":
        print(
            json.dumps(
                {
                    "status": status,
                    "scan_mode": scan_mode,
                    "files_scanned": len(files),
                    "blocked_paths": blocked_paths,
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
            f"check_linux_repo: {status} (mode={scan_mode}, files={len(files)}, "
            f"blocked_paths={len(blocked_paths)}, block={len(blocks)}, review={len(reviews)})"
        )
        for b in blocked_paths:
            print(f"  [BLOCKED] {b['contract']}: {b['message']}")
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")

    if blocked_paths:
        return 2
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
