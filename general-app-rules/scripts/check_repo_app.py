#!/usr/bin/env python3
"""Read-only repository-level checks for general-app-rules.

Rules:
  - REPO-EOL-001 (BLOCK): CRLF in paths configured as `eol=lf` (via git check-attr / ordered .gitattributes / --lf-path)
  - OPS-NET-001  (REVIEW): hardcoded public NTP / cloud endpoint or ACCESS_KEY literal in non-test code
  - OPS-DEPS-001 (REVIEW): floating `>=` dependency versions in requirements.txt without Python lockfile in subproject
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import fnmatch
import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SKIP_DIRS = {".git", "build", "dist", "node_modules", "__pycache__", ".venv", "venv", "third_party"}
CODE_EXTS = {".py", ".cpp", ".cc", ".h", ".hpp", ".c", ".cmake", ".txt"}
PYTHON_LOCKFILES = {"uv.lock", "poetry.lock", "requirements.lock", "pdm.lock", "pipfile.lock"}
PUBLIC_NET_RE = re.compile(
    r"(?:ntp\d*\.[a-z0-9.-]+\.[a-z]{2,}|pool\.ntp\.org|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com)",
    re.I,
)
HARDCODED_SECRET_RE = re.compile(
    r'(?:ACCESS_KEY|SECRET_KEY|API_TOKEN)\s*(?:=|\s)\s*["\'][A-Za-z0-9_\-]{12,}["\']'
)


def parse_gitattributes_rules(ga_path: Path) -> List[Tuple[str, Optional[str]]]:
    """Return ordered list of (pattern, eol_value_or_none) where later rules override earlier ones."""
    if not ga_path.is_file():
        return []
    rules: List[Tuple[str, Optional[str]]] = []
    for raw in ga_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pat = parts[0]
        eol: Optional[str] = None
        for tok in parts[1:]:
            if tok.startswith("eol="):
                eol = tok.split("=", 1)[1].lower()
            elif tok in {"-text", "binary", "-eol"}:
                eol = "unset"
        if eol is not None:
            rules.append((pat, eol))
    return rules


def resolve_eol_from_gitattributes(root: Path, rel_path: Path) -> Optional[str]:
    """Evaluate .gitattributes from root down to rel_path.parent; later rules override earlier ones."""
    effective: Optional[str] = None
    dirs = [root]
    cur = root
    for part in rel_path.parts[:-1]:
        cur = cur / part
        dirs.append(cur)

    for d in dirs:
        ga = d / ".gitattributes"
        if not ga.is_file():
            continue
        sub_rel = (root / rel_path).relative_to(d).as_posix()
        name = rel_path.name
        for pat, eol in parse_gitattributes_rules(ga):
            matched = fnmatch.fnmatch(sub_rel, pat) if "/" in pat else (fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(sub_rel, pat))
            if matched:
                effective = eol
    return effective


def resolve_eol_via_git(root: Path, rel_posix_list: List[str]) -> Optional[Dict[str, Optional[str]]]:
    if not (root / ".git").exists() or not rel_posix_list:
        return None
    try:
        res = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), "check-attr", "-z", "--stdin", "eol"],
            input=("\0".join(rel_posix_list) + "\0").encode("utf-8"),
            capture_output=True,
            timeout=15,
        )
        if res.returncode != 0:
            return None
        parts = res.stdout.split(b"\0")
        out: Dict[str, Optional[str]] = {}
        i = 0
        while i + 2 < len(parts):
            path_s = parts[i].decode("utf-8", errors="replace")
            val_s = parts[i + 2].decode("utf-8", errors="replace").lower()
            out[path_s] = None if val_s in {"unspecified", "unset"} else val_s
            i += 3
        return out
    except (OSError, subprocess.TimeoutExpired):
        return None


def has_python_lockfile_for(req_path: Path, root: Path) -> bool:
    req_dir = req_path.parent
    # Same directory lockfile always covers this requirements.txt
    if any(child.is_file() and child.name.lower() in PYTHON_LOCKFILES for child in req_dir.iterdir()):
        return True
    # Only inherit parent lockfile if req_dir is NOT an independent Python subproject (no own pyproject.toml/setup.py)
    has_own_proj = (req_dir / "pyproject.toml").is_file() or (req_dir / "setup.py").is_file()
    if not has_own_proj and req_dir != root and root in req_dir.parents:
        parent = req_dir.parent
        if any(child.is_file() and child.name.lower() in PYTHON_LOCKFILES for child in parent.iterdir()):
            return True
    return False


def scan_repo_target(target: Path, lf_paths: Optional[List[str]] = None) -> dict:
    root = target if target.is_dir() else target.parent
    lf_prefixes = [p.strip("/\\").replace("\\", "/") for p in (lf_paths or []) if p.strip()]
    findings: List[dict] = []
    files_scanned = 0

    all_files = (
        [target]
        if target.is_file()
        else [
            p
            for p in sorted(target.rglob("*"))
            if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(target).parts[:-1])
        ]
    )

    rel_list = [p.relative_to(root).as_posix() for p in all_files]
    git_eol_map = resolve_eol_via_git(root, rel_list)

    for p, rel in zip(all_files, rel_list):
        files_scanned += 1
        in_lf_prefix = any(rel == pref or rel.startswith(pref + "/") for pref in lf_prefixes)
        if git_eol_map is not None and rel in git_eol_map:
            eff_eol = git_eol_map[rel]
        else:
            eff_eol = resolve_eol_from_gitattributes(root, Path(rel))

        if in_lf_prefix or eff_eol == "lf":
            raw = p.read_bytes()
            if b"\x00" not in raw[:1024] and b"\r\n" in raw:
                findings.append(
                    {
                        "rule": "REPO-EOL-001",
                        "level": "BLOCK",
                        "location": f"{rel}:1",
                        "message": "CRLF line ending violates effective LF policy (.gitattributes or --lf-path).",
                    }
                )

        if p.name == "requirements.txt" and not has_python_lockfile_for(p, root):
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            floating = [
                ln
                for ln, raw in enumerate(lines, 1)
                if raw.strip() and not raw.strip().startswith("#") and ">=" in raw
            ]
            if floating:
                findings.append(
                    {
                        "rule": "OPS-DEPS-001",
                        "level": "REVIEW",
                        "location": f"{rel}:{floating[0]}",
                        "message": f"Floating `>=` requirement(s) ({len(floating)} line(s)) without Python lockfile; pin versions for reproducible offline builds.",
                    }
                )

        is_test_or_doc = any(part.lower() in {"tests", "test", "docs", "doc", "examples"} for part in Path(rel).parts)
        if not is_test_or_doc and (p.suffix.lower() in CODE_EXTS or p.name == "CMakeLists.txt"):
            text = p.read_text(encoding="utf-8", errors="replace")
            for ln, line in enumerate(text.splitlines(), 1):
                if PUBLIC_NET_RE.search(line):
                    findings.append(
                        {
                            "rule": "OPS-NET-001",
                            "level": "REVIEW",
                            "location": f"{rel}:{ln}",
                            "message": "Hardcoded public NTP/CDN host in offline application source; make configurable or disable offline.",
                        }
                    )
                if HARDCODED_SECRET_RE.search(line):
                    findings.append(
                        {
                            "rule": "OPS-NET-001",
                            "level": "REVIEW",
                            "location": f"{rel}:{ln}",
                            "message": "Potential hardcoded credential/access key in build or source file; inject via CI/env.",
                        }
                    )

    return {
        "checker": "repo",
        "analysis_mode": "git-check-attr" if git_eol_map is not None else "deterministic-fs",
        "files_scanned": files_scanned,
        "findings": findings,
    }


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Repository-level checks for general-app-rules.")
    parser.add_argument("target", type=Path, help="Repository root directory")
    parser.add_argument("--lf-path", action="append", default=[], help="Relative path prefix requiring LF endings")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"ERROR: target not found: {args.target}", file=sys.stderr)
        return 2

    res = scan_repo_target(args.target, lf_paths=args.lf_path)
    findings = res["findings"]
    blocks = [f for f in findings if f["level"] == "BLOCK"]
    reviews = [f for f in findings if f["level"] == "REVIEW"]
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
        print(f"check_repo_app: {res['status']} (files={res['files_scanned']}, block={len(blocks)}, review={len(reviews)})")
        for f in findings:
            print(f"  [{f['level']}][{f['rule']}] {f['location']}: {f['message']}")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
