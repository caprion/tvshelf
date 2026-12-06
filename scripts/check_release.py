#!/usr/bin/env python3
"""Refuse to publish anything that carries private detail.

This runs in CI and before any release. It fails on

* private and carrier-grade IP addresses (the RFC 1918 and RFC 6598 ranges, plus
  100.64.0.0/10, which is what a tailnet hands out),
* tailnet hostnames and MagicDNS domains,
* anything that looks like a credential: API keys, JWTs, private keys, bearer tokens,
* the names of people, hosts or projects that belong to one installation,
* database files, which are household data and never belong in a repository.

Usage: python3 scripts/check_release.py [path]
"""

from __future__ import annotations

import ipaddress
import re
import sys
from pathlib import Path

TEXT_SUFFIXES = {".py", ".md", ".sh", ".json", ".service", ".timer", ".toml", ".cfg", ".txt", ".yaml", ".yml"}

# Names that must never appear in a published tree: the hostnames, project names and
# people of one installation. They are not hard-coded here — a public repository
# should not carry one installation's vocabulary. Keep your own list in
# scripts/forbidden-words.local.txt (git-ignored); see
# examples/forbidden-words.example.txt for the format.
LOCAL_WORD_LIST = Path(__file__).resolve().parent / "forbidden-words.local.txt"


def forbidden_words() -> list[str]:
    words: list[str] = []
    if LOCAL_WORD_LIST.is_file():
        for line in LOCAL_WORD_LIST.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                words.append(line.lower())
    return words

FORBIDDEN_PATTERNS = [
    (re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"), "private IPv4 address"),
    (re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"), "private IPv4 address"),
    (re.compile(r"\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"), "private IPv4 address"),
    (re.compile(r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"), "tailnet IPv4 address"),
    (re.compile(r"\b[a-z0-9-]+\.ts\.net\b"), "tailnet hostname"),
    (re.compile(r"\b[a-z0-9-]+\.tailscale\.(?:net|com)\b"), "tailnet hostname"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\."), "JSON web token"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "API key"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "API key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"), "bearer token"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "UUID"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\.[A-Za-z]{2,}"), "email address"),
]

ALLOWED_SAMPLE_IPS = {"192.0.2.0", "198.51.100.0", "203.0.113.0"}
# Placeholders are fine: they are not a real address, they are a shape.
PLACEHOLDER_MARKERS = ("your", "example", "placeholder", "name", "host", "device", "tailnet", "sample")


def tracked_files(root: Path) -> set[str] | None:
    """Files git already tracks, so ignored local data is not a problem."""
    try:
        import subprocess
        out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, timeout=20)
        if out.returncode == 0:
            return {line.strip() for line in out.stdout.splitlines() if line.strip()}
    except Exception:
        pass
    return None


def iter_files(root: Path):
    tracked = tracked_files(root)
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if ".git/" in str(path) or "/__pycache__/" in str(path):
            continue
        if path.name in (Path(__file__).name, LOCAL_WORD_LIST.name):
            continue  # this file, and the local word list, name the things they look for
        if path.suffix in {".db", ".sqlite", ".sqlite3"}:
            relative = str(path.relative_to(root))
            if tracked is None or relative in tracked:
                yield path, "database file"
            continue
        if path.suffix not in TEXT_SUFFIXES and path.name not in {"Dockerfile", "Makefile", ".env.example"}:
            continue
        yield path, None


def check(root: Path) -> list[str]:
    problems: list[str] = []
    for path, kind in iter_files(root):
        relative = path.relative_to(root)
        if kind:
            problems.append(f"{relative}: {kind} (household data)")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lowered = text.lower()
        for word in forbidden_words():
            if word in lowered:
                problems.append(f"{relative}: mentions '{word}'")
        for pattern, description in FORBIDDEN_PATTERNS:
            for match in pattern.findall(text):
                value = match if isinstance(match, str) else match[0]
                if value in ALLOWED_SAMPLE_IPS:
                    continue
                if any(marker in value.lower() for marker in PLACEHOLDER_MARKERS):
                    continue
                problems.append(f"{relative}: {description} ({value[:60]})")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    problems = check(root)
    if problems:
        print("Release check failed:")
        for problem in sorted(set(problems)):
            print(f"  - {problem}")
        return 1
    print(f"Release check passed: {root} carries no private detail")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
