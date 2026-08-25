#!/usr/bin/env python3
"""Compile repository Python sources in memory without creating caches."""

from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    paths = sorted(
        path
        for path in ROOT.rglob("*.py")
        if ".git" not in path.parts and "__pycache__" not in path.parts
    )
    for path in paths:
        source = path.read_bytes()
        compile(source, str(path.relative_to(ROOT)), "exec")
    print(f"compiled {len(paths)} Python files in memory")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
