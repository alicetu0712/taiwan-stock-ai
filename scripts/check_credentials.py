#!/usr/bin/env python3
"""
check_credentials.py — Scan staged/committed files for hardcoded credentials.

Detects:
  - Neon password tokens:  npg_[A-Za-z0-9]{8,}
  - Real postgresql:// DSNs with passwords ≥12 chars pointing to neon.tech
  - GitHub personal access tokens: ghp_[A-Za-z0-9]{36,}
  - Anthropic API keys: sk-ant-api

Intentional synthetic test URLs (e.g. 'postgresql://user:pass@ep-xyz.neon.tech/db')
are NOT flagged because their passwords are <12 characters. Guard-pattern strings
like '"neon.tech"' in source code are also not flagged (no postgresql:// prefix).

Usage:
  python3 scripts/check_credentials.py [file ...]   # scan specific files
  python3 scripts/check_credentials.py              # scan git-tracked changes

Exit code: 0 = clean, 1 = credentials found.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("NEON_PASSWORD (npg_...)", re.compile(r"npg_[A-Za-z0-9]{8,}")),
    (
        "NEON_DSN with real password (postgresql://...@*.neon.tech with password ≥12 chars)",
        re.compile(r"postgresql://[^:@\s]+:[^@\s]{12,}@[^\s]*neon\.tech"),
    ),
    ("GITHUB_TOKEN (ghp_...)", re.compile(r"ghp_[A-Za-z0-9]{36,}")),
    ("ANTHROPIC_KEY (sk-ant-api...)", re.compile(r"sk-ant-api[0-9A-Za-z\-]+")),
]

SKIP_EXTENSIONS = {
    ".pyc",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".db",
    ".sqlite",
}


def scan_file(path: Path) -> list[tuple[int, str, str]]:
    if path.suffix in SKIP_EXTENSIONS:
        return []
    try:
        text = path.read_text(errors="replace")
    except (OSError, PermissionError):
        return []
    findings = []
    for label, pattern in PATTERNS:
        for m in pattern.finditer(text):
            line_no = text[: m.start()].count("\n") + 1
            findings.append((line_no, label, path.as_posix()))
    return findings


def get_files_to_scan(explicit: list[str]) -> list[Path]:
    if explicit:
        return [Path(f) for f in explicit if Path(f).exists()]
    # Default: all tracked files in the repo
    result = subprocess.run(
        ["git", "ls-files"],
        capture_output=True,
        text=True,
    )
    return [Path(f) for f in result.stdout.splitlines() if f.strip()]


def main() -> int:
    files = get_files_to_scan(sys.argv[1:])
    all_findings: list[tuple[int, str, str]] = []
    for f in files:
        all_findings.extend(scan_file(f))

    if all_findings:
        print("CREDENTIAL SCAN FAILED — hardcoded credentials detected:\n")
        for line_no, label, path in sorted(all_findings, key=lambda x: x[2]):
            print(f"  {path}:{line_no}  [{label}]")
        print(
            "\nFix: use environment variables (os.getenv / .env) instead of hardcoded values."
        )
        return 1

    print("Credential scan PASSED — no hardcoded credentials detected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
