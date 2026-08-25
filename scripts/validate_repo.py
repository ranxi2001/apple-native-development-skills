#!/usr/bin/env python3
"""Validate the public plugin repository without third-party dependencies."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "apple-native-development-skills"
SKILLS = PLUGIN / "skills"
MARKETPLACE = ROOT / ".agents" / "plugins" / "marketplace.json"
PLUGIN_MANIFEST = PLUGIN / ".codex-plugin" / "plugin.json"
LOCKFILE = ROOT / "third-party-lock.json"

EXPECTED_SKILLS = {
    "app-store-sandbox-macos",
    "macos-app-store-workflow",
    "macos-signing-inspector",
    "macos-test-diagnoser",
    "screenshot",
    "swift-concurrency",
    "swiftui-expert-skill",
}

THIRD_PARTY_LICENSES = {
    "macos-signing-inspector": "LICENSE",
    "macos-test-diagnoser": "LICENSE",
    "screenshot": "LICENSE.txt",
    "swift-concurrency": "LICENSE",
    "swiftui-expert-skill": "LICENSE",
}

LOCAL_LICENSE_SKILLS = {
    "app-store-sandbox-macos",
    "macos-app-store-workflow",
}

FORBIDDEN_PATTERNS = {
    "personal workspace path": re.compile(
        r"/(?:Users|home)/[A-Za-z0-9._-]+/"
        r"(?:Desktop|Documents|Downloads|Projects?|workspace)(?:/|\b)",
        re.IGNORECASE,
    ),
    "email address": re.compile(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+[.][A-Z]{2,}\b",
        re.IGNORECASE,
    ),
    "concrete Apple team identifier": re.compile(
        r"(?:DEVELOPMENT_TEAM|team[_ -]?id)[^\n]{0,20}\b"
        r"(?!ABCDE12345\b)[A-Z0-9]{10}\b",
        re.IGNORECASE,
    ),
    "concrete App Store identifier": re.compile(
        r"(?:app(?:le)?[_ -]?(?:id|identifier)|itunes[_ -]?id)"
        r"[^\n]{0,20}\b[0-9]{9,10}\b",
        re.IGNORECASE,
    ),
    "private key material": re.compile(r"BEGIN (?:RSA |EC )?PRIVATE KEY"),
}

IGNORED_SCAN_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".icns",
    ".car",
    ".trace",
}


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def read_json(path: Path, errors: list[str]) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(errors, f"{path.relative_to(ROOT)}: invalid JSON: {error}")
        return {}
    if not isinstance(value, dict):
        fail(errors, f"{path.relative_to(ROOT)}: expected a JSON object")
        return {}
    return value


def tree_sha256(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(directory).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def validate_plugin(errors: list[str], expected_tag: str | None) -> None:
    manifest = read_json(PLUGIN_MANIFEST, errors)
    if manifest.get("name") != "apple-native-development-skills":
        fail(errors, "plugin name must be apple-native-development-skills")
    version = manifest.get("version")
    if not isinstance(version, str) or re.fullmatch(r"\d+[.]\d+[.]\d+", version) is None:
        fail(errors, "plugin version must use strict semver")
    if expected_tag is not None and expected_tag != f"v{version}":
        fail(errors, f"tag {expected_tag!r} does not match plugin version v{version}")
    if isinstance(version, str):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        if f"--ref v{version}" not in readme:
            fail(errors, f"README install tag must match plugin version v{version}")
        if f"## [{version}]" not in changelog:
            fail(errors, f"CHANGELOG has no release section for {version}")
    if manifest.get("skills") != "./skills/":
        fail(errors, "plugin skills path must be ./skills/")
    interface = manifest.get("interface")
    if not isinstance(interface, dict):
        fail(errors, "plugin interface object is missing")
    else:
        for field in (
            "displayName",
            "shortDescription",
            "longDescription",
            "developerName",
            "category",
            "defaultPrompt",
        ):
            if not interface.get(field):
                fail(errors, f"plugin interface field {field} is missing")


def validate_marketplace(errors: list[str]) -> None:
    marketplace = read_json(MARKETPLACE, errors)
    if marketplace.get("name") != "apple-native-development":
        fail(errors, "marketplace name must be apple-native-development")
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list) or len(plugins) != 1:
        fail(errors, "marketplace must contain exactly one plugin")
        return
    entry = plugins[0]
    if not isinstance(entry, dict):
        fail(errors, "marketplace plugin entry must be an object")
        return
    if entry.get("name") != "apple-native-development-skills":
        fail(errors, "marketplace plugin name mismatch")
    source = entry.get("source")
    if source != {
        "source": "local",
        "path": "./plugins/apple-native-development-skills",
    }:
        fail(errors, "marketplace plugin source mismatch")
    policy = entry.get("policy")
    if policy != {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}:
        fail(errors, "marketplace policy mismatch")


def frontmatter_name(text: str) -> str | None:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end < 0:
        return None
    match = re.search(r"^name:\s*[\"']?([^\"'\n]+)", text[4:end], re.MULTILINE)
    return match.group(1).strip() if match else None


def validate_markdown_links(path: Path, text: str, errors: list[str]) -> None:
    for raw in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
        target = raw.strip().split("#", 1)[0]
        if not target or target.startswith(("https://", "http://", "mailto:", "#")):
            continue
        resolved = (path.parent / target).resolve()
        if not resolved.is_relative_to(ROOT.resolve()) or not resolved.exists():
            fail(
                errors,
                f"{path.relative_to(ROOT)}: broken relative link {raw!r}",
            )


def validate_skills(errors: list[str]) -> None:
    actual = {path.name for path in SKILLS.iterdir() if path.is_dir()}
    if actual != EXPECTED_SKILLS:
        fail(errors, f"skill set mismatch: expected {sorted(EXPECTED_SKILLS)}, got {sorted(actual)}")
    for name in sorted(EXPECTED_SKILLS & actual):
        root = SKILLS / name
        skill_file = root / "SKILL.md"
        agent_file = root / "agents" / "openai.yaml"
        if not skill_file.is_file():
            fail(errors, f"{name}: SKILL.md is missing")
            continue
        text = skill_file.read_text(encoding="utf-8")
        if frontmatter_name(text) != name:
            fail(errors, f"{name}: frontmatter name does not match directory")
        if "description:" not in text.split("\n---\n", 1)[0]:
            fail(errors, f"{name}: frontmatter description is missing")
        validate_markdown_links(skill_file, text, errors)
        if not agent_file.is_file():
            fail(errors, f"{name}: agents/openai.yaml is missing")
        else:
            agent_text = agent_file.read_text(encoding="utf-8")
            if "default_prompt:" not in agent_text:
                fail(errors, f"{name}: agents/openai.yaml has no default_prompt")
            if "$" + name not in agent_text:
                fail(errors, f"{name}: default_prompt must mention $" + name)
        license_name = THIRD_PARTY_LICENSES.get(name)
        if license_name and not (root / license_name).is_file():
            fail(errors, f"{name}: required third-party license is missing")
        if name in LOCAL_LICENSE_SKILLS and not (root / "LICENSE").is_file():
            fail(errors, f"{name}: standalone MIT license is missing")
        for markdown in root.rglob("*.md"):
            validate_markdown_links(markdown, markdown.read_text(encoding="utf-8"), errors)


def validate_lock(errors: list[str]) -> None:
    payload = read_json(LOCKFILE, errors)
    components = payload.get("components")
    if not isinstance(components, list):
        fail(errors, "third-party-lock.json components must be an array")
        return
    by_name = {
        item.get("name"): item
        for item in components
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if set(by_name) != set(THIRD_PARTY_LICENSES):
        fail(errors, "third-party lock component set does not match vendored skills")
        return
    for name, license_name in THIRD_PARTY_LICENSES.items():
        item = by_name[name]
        for field in ("source", "commit", "license", "treeSHA256"):
            if not isinstance(item.get(field), str) or not item[field]:
                fail(errors, f"{name}: lock field {field} is missing")
        expected_hash = item.get("treeSHA256")
        if expected_hash and tree_sha256(SKILLS / name) != expected_hash:
            fail(errors, f"{name}: vendored tree hash mismatch")
        if not (SKILLS / name / license_name).is_file():
            fail(errors, f"{name}: lock references missing license")
        for notice in (
            ROOT / "THIRD_PARTY_NOTICES.md",
            PLUGIN / "THIRD_PARTY_NOTICES.md",
        ):
            notice_text = notice.read_text(encoding="utf-8")
            if name not in notice_text or item["commit"] not in notice_text:
                fail(errors, f"{notice.relative_to(ROOT)} omits locked component {name}")


def validate_files(errors: list[str]) -> None:
    for required in (
        ROOT / "LICENSE",
        ROOT / "README.md",
        ROOT / "THIRD_PARTY_NOTICES.md",
        PLUGIN / "LICENSE",
        PLUGIN / "THIRD_PARTY_NOTICES.md",
    ):
        if not required.is_file():
            fail(errors, f"{required.relative_to(ROOT)} is missing")
    for path in ROOT.rglob("*"):
        if ".git" in path.parts:
            continue
        if path.is_symlink():
            fail(errors, f"symbolic links are not allowed: {path.relative_to(ROOT)}")
        if path.is_dir() and path.name in {
            "__pycache__",
            "DerivedData",
            ".mypy_cache",
            ".pytest_cache",
        }:
            fail(errors, f"generated directory is committed: {path.relative_to(ROOT)}")
        if not path.is_file():
            continue
        if path.suffix in {".pyc", ".xcresult"} or path.name == ".DS_Store":
            fail(errors, f"generated artifact is committed: {path.relative_to(ROOT)}")
        if path.suffix.lower() in IGNORED_SCAN_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "[" + "TODO:" in text:
            fail(errors, f"unfinished placeholder in {path.relative_to(ROOT)}")
        for label, pattern in FORBIDDEN_PATTERNS.items():
            if pattern.search(text):
                fail(errors, f"{label} found in {path.relative_to(ROOT)}")


def validate_executables(errors: list[str]) -> None:
    required = [
        SKILLS / "app-store-sandbox-macos" / "scripts" / "iap_macos.py",
        SKILLS / "macos-app-store-workflow" / "scripts" / "verify_archive.sh",
        SKILLS / "macos-app-store-workflow" / "scripts" / "verify_testflight_app.sh",
        SKILLS / "screenshot" / "scripts" / "take_screenshot.py",
    ]
    if os.name != "nt":
        for path in required:
            if not path.is_file() or not os.access(path, os.X_OK):
                fail(errors, f"required executable bit is missing: {path.relative_to(ROOT)}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag")
    args = parser.parse_args()
    errors: list[str] = []
    validate_plugin(errors, args.tag)
    validate_marketplace(errors)
    validate_skills(errors)
    validate_lock(errors)
    validate_files(errors)
    validate_executables(errors)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    version = read_json(PLUGIN_MANIFEST, []).get("version")
    print(f"validated {len(EXPECTED_SKILLS)} skills and plugin version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
