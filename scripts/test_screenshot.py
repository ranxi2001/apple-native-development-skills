#!/usr/bin/env python3
"""Exercise the screenshot helper through its deterministic test mode."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HELPER = (
    ROOT
    / "plugins"
    / "apple-native-development-skills"
    / "skills"
    / "screenshot"
    / "scripts"
    / "take_screenshot.py"
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def run_helper(
    arguments: list[str],
    *,
    platform: str,
    temp_root: Path,
    expect_success: bool = True,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "CODEX_SCREENSHOT_TEST_MODE": "1",
            "CODEX_SCREENSHOT_TEST_PLATFORM": platform,
            "CODEX_SCREENSHOT_TEST_WINDOWS": "101,102",
            "CODEX_SCREENSHOT_TEST_DISPLAYS": "1,2",
            "TMPDIR": str(temp_root),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    result = subprocess.run(
        [sys.executable, str(HELPER), *arguments],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    if expect_success and result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    if not expect_success and result.returncode == 0:
        raise AssertionError(f"expected failure for arguments: {arguments}")
    return result


def output_paths(result: subprocess.CompletedProcess[str]) -> list[Path]:
    return [Path(line) for line in result.stdout.splitlines() if line.strip()]


def assert_png(path: Path) -> None:
    if not path.is_file():
        raise AssertionError(f"missing screenshot output: {path}")
    if not path.read_bytes().startswith(PNG_SIGNATURE):
        raise AssertionError(f"invalid PNG output: {path}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="screenshot-skill-test-") as directory:
        temp_root = Path(directory)

        displays = output_paths(
            run_helper(
                ["--path", str(temp_root / "displays.png")],
                platform="Darwin",
                temp_root=temp_root,
            )
        )
        if [path.name for path in displays] != ["displays-d1.png", "displays-d2.png"]:
            raise AssertionError(f"unexpected display outputs: {displays}")
        for path in displays:
            assert_png(path)

        windows = output_paths(
            run_helper(
                ["--path", str(temp_root / "windows.png"), "--app", "Example App"],
                platform="Darwin",
                temp_root=temp_root,
            )
        )
        if [path.name for path in windows] != ["windows-w101.png", "windows-w102.png"]:
            raise AssertionError(f"unexpected window outputs: {windows}")
        for path in windows:
            assert_png(path)

        active = output_paths(
            run_helper(
                ["--path", str(temp_root / "active.png"), "--active-window"],
                platform="Darwin",
                temp_root=temp_root,
            )
        )
        if len(active) != 1:
            raise AssertionError(f"expected one active-window output: {active}")
        assert_png(active[0])

        region = output_paths(
            run_helper(
                ["--path", str(temp_root / "region"), "--region", "10,20,30,40"],
                platform="Linux",
                temp_root=temp_root,
            )
        )
        if len(region) != 1 or region[0].suffix != ".png":
            raise AssertionError(f"unexpected region output: {region}")
        assert_png(region[0])

        temporary = output_paths(
            run_helper(
                ["--mode", "temp"],
                platform="Windows",
                temp_root=temp_root,
            )
        )
        if len(temporary) != 1 or temporary[0].parent != temp_root:
            raise AssertionError(f"unexpected temporary output: {temporary}")
        assert_png(temporary[0])

        listed = run_helper(
            ["--list-windows", "--app", "Example App"],
            platform="Darwin",
            temp_root=temp_root,
        ).stdout.splitlines()
        if len(listed) != 2 or not listed[0].startswith("101\tExample App\t"):
            raise AssertionError(f"unexpected window listing: {listed}")

        invalid = run_helper(
            ["--region", "0,0,10,10", "--active-window"],
            platform="Darwin",
            temp_root=temp_root,
            expect_success=False,
        )
        if "choose either --region or --active-window" not in invalid.stderr:
            raise AssertionError(f"unexpected validation error: {invalid.stderr}")

        unsupported = run_helper(
            ["--app", "Example App"],
            platform="Linux",
            temp_root=temp_root,
            expect_success=False,
        )
        if "supported on macOS only" not in unsupported.stderr:
            raise AssertionError(f"unexpected platform error: {unsupported.stderr}")

    print("screenshot helper tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
