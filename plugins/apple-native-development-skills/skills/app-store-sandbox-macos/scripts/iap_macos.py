#!/usr/bin/env python3
"""Evidence-gated macOS StoreKit testing for non-consumable products."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CONFIG_FILENAME = "iap-macos.json"
EVIDENCE_PREFIX = "IAP_EVIDENCE "
DEFAULT_TIMEOUTS: dict[str, float] = {
    "gate1": 300.0,
    "build": 600.0,
    "launch": 15.0,
    "capture": 120.0,
    "terminate": 5.0,
    "log_shutdown": 5.0,
}
_ACTIVE_CONFIG: dict[str, Any] | None = None
SKILL_ROOT = Path(__file__).resolve().parent.parent
SKILL_CONTRACT_PATHS = [
    "SKILL.md",
    "scripts/iap_macos.py",
    "scripts/gate2_runner.py",
    "references/evidence.md",
    "references/gates.md",
]
LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
REQUIRED_CONFIG_KEYS = {
    "app_name",
    "app_store_id",
    "build",
    "bundle_id",
    "configuration",
    "local_test_selector",
    "local_test_bundle_id",
    "minimum_local_tests",
    "product_id",
    "product_type",
    "required_local_tests",
    "scheme",
    "source_paths",
    "storekit_configuration",
    "team_id",
    "testflight_app",
    "version",
}


class CliError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def die(message: str, code: int = 1) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(code)


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
    echo: bool = True,
) -> subprocess.CompletedProcess[str]:
    if echo:
        print("+", " ".join(command))
    process = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
    )
    if check and process.returncode != 0:
        output = (process.stderr or process.stdout or "").strip()
        raise CliError(f"command failed ({process.returncode}): {' '.join(command)}\n{output}")
    return process


def require_macos() -> None:
    if sys.platform != "darwin":
        raise CliError("iap-macos requires macOS")


def developer_dir() -> Path:
    configured = os.environ.get("DEVELOPER_DIR", "").strip()
    if configured:
        path = Path(configured).expanduser().resolve()
    else:
        selected = run(["/usr/bin/xcode-select", "-p"], echo=False)
        path = Path(selected.stdout.strip()).resolve()
    if not (path / "usr/bin/xcodebuild").is_file():
        raise CliError(
            f"full Xcode is required at {path}; set DEVELOPER_DIR or select it with xcode-select"
        )
    return path


def xcode_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment["DEVELOPER_DIR"] = str(developer_dir())
    return environment


def project_relative_path(
    root: Path,
    value: Any,
    label: str,
    *,
    must_exist: bool = True,
) -> Path:
    root = root.resolve(strict=True)
    if not isinstance(value, str) or not value.strip():
        raise CliError(f"{label} must be a non-empty project-relative path")
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise CliError(f"{label} must stay inside the project root: {value!r}")
    candidate = root / relative
    try:
        resolved = candidate.resolve(strict=must_exist)
    except FileNotFoundError as error:
        raise CliError(f"{label} does not exist: {candidate}") from error
    if not resolved.is_relative_to(root):
        raise CliError(f"{label} escapes the project root: {value!r}")
    return resolved


def config_path(root: Path, value: str = CONFIG_FILENAME) -> Path:
    return project_relative_path(root, value, "configuration", must_exist=True)


def load_config(
    root: Path,
    configuration: str = CONFIG_FILENAME,
    *,
    validate_project_files: bool = True,
) -> dict[str, Any]:
    path = config_path(root, configuration)
    if not path.is_file():
        raise CliError(f"configuration not found: {path}")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise CliError(f"configuration must contain a JSON object: {path}")
    missing = REQUIRED_CONFIG_KEYS - set(config)
    if missing:
        raise CliError(f"missing configuration keys: {sorted(missing)}")
    for key in [
        "app_name",
        "app_store_id",
        "build",
        "bundle_id",
        "configuration",
        "local_test_bundle_id",
        "local_test_selector",
        "product_id",
        "scheme",
        "storekit_configuration",
        "team_id",
        "testflight_app",
        "version",
    ]:
        if not isinstance(config[key], str) or not config[key].strip():
            raise CliError(f"{key} must be a non-empty string")
    container_keys = [
        key
        for key in ["project", "workspace"]
        if key in config and config[key] is not None
    ]
    if len(container_keys) != 1:
        raise CliError("configure exactly one Xcode container: project or workspace")
    container_key = container_keys[0]
    if not isinstance(config[container_key], str) or not config[container_key].strip():
        raise CliError(f"{container_key} must be a non-empty project-relative path")
    expected_suffix = ".xcodeproj" if container_key == "project" else ".xcworkspace"
    if not config[container_key].endswith(expected_suffix):
        raise CliError(f"{container_key} must end with {expected_suffix}")
    if "/" in config["app_name"] or config["app_name"] in {".", ".."}:
        raise CliError("app_name must be an app bundle basename without path separators")
    identifier_pattern = r"[A-Za-z0-9][A-Za-z0-9.-]*"
    for key in ["bundle_id", "local_test_bundle_id", "product_id"]:
        if re.fullmatch(identifier_pattern, config[key]) is None or ".." in config[key]:
            raise CliError(f"{key} is not a safe StoreKit identifier: {config[key]!r}")
    if re.fullmatch(r"[A-Za-z0-9]+", config["team_id"]) is None:
        raise CliError("team_id must contain only ASCII letters and digits")
    if not config["app_store_id"].isdigit():
        raise CliError("app_store_id must contain only digits")
    required_tests = config["required_local_tests"]
    if (
        not isinstance(required_tests, list)
        or not required_tests
        or any(not isinstance(name, str) or not name for name in required_tests)
    ):
        raise CliError("required_local_tests must be a non-empty list of test names")
    minimum_tests = config["minimum_local_tests"]
    if isinstance(minimum_tests, bool) or not isinstance(minimum_tests, int) or minimum_tests < 1:
        raise CliError("minimum_local_tests must be a positive integer")
    if config["product_type"] != "non-consumable":
        raise CliError("this CLI supports non-consumable products only")
    if config["local_test_bundle_id"] == config["bundle_id"]:
        raise CliError("Gate 1 must use a test-only Bundle ID, not the App Store Bundle ID")
    source_paths = config["source_paths"]
    if not isinstance(source_paths, list) or not source_paths:
        raise CliError("source_paths must be a non-empty list of project-relative paths")
    for index, source_path in enumerate(source_paths):
        project_relative_path(root, source_path, f"source_paths[{index}]", must_exist=False)
    architecture = config.get("architecture", "arm64")
    if not isinstance(architecture, str) or re.fullmatch(r"[A-Za-z0-9_]+", architecture) is None:
        raise CliError(f"architecture is invalid: {architecture!r}")
    destination = config.get("destination", f"platform=macOS,arch={architecture}")
    if not isinstance(destination, str) or "platform=macOS" not in destination:
        raise CliError("destination must select platform=macOS")
    export_root = Path(str(config.get("export_root", "/Users/Shared"))).expanduser()
    if not export_root.is_absolute():
        raise CliError("export_root must be an absolute path")
    export_root = export_root.resolve(strict=False)
    if export_root == Path("/"):
        raise CliError("export_root must not be the filesystem root")
    supplied_timeouts = config.get("timeouts", {})
    if not isinstance(supplied_timeouts, dict):
        raise CliError("timeouts must be a JSON object")
    unknown_timeouts = set(supplied_timeouts) - set(DEFAULT_TIMEOUTS)
    if unknown_timeouts:
        raise CliError(f"unknown timeout keys: {sorted(unknown_timeouts)}")
    timeouts = dict(DEFAULT_TIMEOUTS)
    for key, value in supplied_timeouts.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 3600:
            raise CliError(f"timeouts.{key} must be between 1 and 3600 seconds")
        timeouts[key] = float(value)
    sqlite_corroboration = config.get("testflight_sqlite_corroboration", False)
    if not isinstance(sqlite_corroboration, bool):
        raise CliError("testflight_sqlite_corroboration must be true or false")
    if validate_project_files:
        project_relative_path(root, config[container_key], container_key)
        project_relative_path(root, config["storekit_configuration"], "storekit_configuration")
    config["architecture"] = architecture
    config["destination"] = destination
    config["export_root"] = str(export_root)
    config["timeouts"] = timeouts
    config["testflight_sqlite_corroboration"] = sqlite_corroboration
    config["_configuration_path"] = str(path)
    return config


def work_directory(root: Path) -> Path:
    path = root / ".build" / "iap-macos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path(root: Path) -> Path:
    return work_directory(root) / "state.json"


def load_state(root: Path) -> dict[str, Any]:
    path = state_path(root)
    if not path.is_file():
        return {"schemaVersion": 1, "gates": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(root: Path, state: dict[str, Any]) -> None:
    path = state_path(root)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def record_gate(
    root: Path,
    gate: str,
    status: str,
    summary: str,
    evidence: dict[str, Any] | None = None,
) -> None:
    if status not in {"pass", "fail", "blocked", "pending"}:
        raise CliError(f"invalid gate status: {status}")
    state = load_state(root)
    state.setdefault("gates", {})[gate] = {
        "status": status,
        "summary": summary,
        "updatedAt": now(),
        "sourceFingerprint": source_fingerprint(root),
        "evidence": evidence or {},
    }
    save_state(root, state)
    print(f"GATE {gate}: {status.upper()} - {summary}")


def source_fingerprint(root: Path, config: dict[str, Any] | None = None) -> str:
    root = root.resolve(strict=True)
    active = config or _ACTIVE_CONFIG
    if active is None:
        active = load_config(root)
    hasher = hashlib.sha256()
    candidates: list[Path] = []
    configured_paths = [
        *active["source_paths"],
        str(Path(active["_configuration_path"]).resolve(strict=True).relative_to(root)),
    ]
    for index, relative in enumerate(configured_paths):
        unresolved = root / Path(relative)
        if Path(relative) == Path("."):
            raise CliError("source_paths must name explicit project inputs, not the project root")
        cursor = root
        for component in Path(relative).parts:
            cursor /= component
            if cursor.is_symlink():
                raise CliError(f"fingerprint inputs must not traverse symbolic links: {unresolved}")
        path = project_relative_path(root, relative, f"fingerprint path {index}")
        if path.is_file():
            candidates.append(path)
        elif path.is_dir():
            for item in path.rglob("*"):
                if item.name == ".DS_Store" or "__pycache__" in item.parts:
                    continue
                if item.is_symlink():
                    resolved = item.resolve(strict=True)
                    if not resolved.is_relative_to(root):
                        raise CliError(f"fingerprint path escapes the project root through a symlink: {item}")
                    raise CliError(f"fingerprint inputs must not be symbolic links: {item}")
                if item.is_file():
                    resolved = item.resolve(strict=True)
                    if not resolved.is_relative_to(root):
                        raise CliError(f"fingerprint path escapes the project root: {item}")
                    candidates.append(resolved)
    unique_candidates = sorted(set(candidates))
    if not unique_candidates:
        raise CliError("source_paths selected no files")
    for path in unique_candidates:
        relative = path.relative_to(root).as_posix()
        hasher.update(relative.encode())
        hasher.update(b"\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\0")
    for relative in SKILL_CONTRACT_PATHS:
        path = (SKILL_ROOT / relative).resolve(strict=True)
        if not path.is_relative_to(SKILL_ROOT) or not path.is_file():
            raise CliError(f"skill contract input is invalid: {relative}")
        hasher.update(f"@skill/{relative}".encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def current_user_identity() -> dict[str, Any]:
    uid = os.getuid()
    user = os.environ.get("USER") or run(["/usr/bin/id", "-un"], echo=False).stdout.strip()
    home = str(Path.home().resolve())
    generated = run(
        ["/usr/bin/dscl", ".", "-read", f"/Users/{user}", "GeneratedUID"],
        check=False,
        echo=False,
    )
    generated_uid = generated.stdout.split()[-1] if generated.returncode == 0 and generated.stdout.split() else ""
    if not generated_uid:
        raise CliError(f"could not read GeneratedUID for macOS user {user}")
    return {
        "uid": uid,
        "gid": os.getgid(),
        "user": user,
        "home": home,
        "generatedUID": generated_uid.upper(),
    }


def sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def path_sha256(path: Path) -> str:
    path = path.resolve(strict=True)
    if path.is_file():
        return sha256(path)
    if not path.is_dir():
        raise CliError(f"cannot hash Xcode container: {path}")
    hasher = hashlib.sha256()
    files = sorted(item for item in path.rglob("*") if item.is_file() or item.is_symlink())
    if not files:
        raise CliError(f"Xcode container contains no files: {path}")
    for item in files:
        if item.is_symlink():
            raise CliError(f"Xcode container artifacts must not be symbolic links: {item}")
        hasher.update(item.relative_to(path).as_posix().encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(item.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def xcode_container(root: Path, config: dict[str, Any]) -> tuple[str, str, Path]:
    if "project" in config and config.get("project") is not None:
        kind = "project"
        flag = "-project"
    else:
        kind = "workspace"
        flag = "-workspace"
    return flag, kind, project_relative_path(root, config[kind], kind)


def xcode_storekit_configuration(bundle_id: str) -> Path:
    return (
        Path.home()
        / "Library/Caches/com.apple.storekitagent/Octane"
        / bundle_id
        / "Configuration.storekit"
    )


def file_fingerprint(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"exists": False}
    details = path.stat()
    return {
        "exists": True,
        "sha256": sha256(path),
        "mtimeNS": details.st_mtime_ns,
    }


def scheme_file(root: Path, config: dict[str, Any]) -> Path:
    _flag, _kind, container = xcode_container(root, config)
    path = container / "xcshareddata" / "xcschemes" / f"{config['scheme']}.xcscheme"
    if not path.is_file():
        raise CliError(f"shared scheme not found: {path}")
    return path


def scheme_has_storekit(root: Path, config: dict[str, Any]) -> bool:
    document = ET.parse(scheme_file(root, config))
    return document.getroot().find(".//StoreKitConfigurationFileReference") is not None


def validate_storekit_configuration(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    path = project_relative_path(
        root,
        config["storekit_configuration"],
        "storekit_configuration",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    products = [item for item in payload.get("products", []) if item.get("productID") == config["product_id"]]
    if len(products) != 1:
        raise CliError(f"expected one configured product {config['product_id']}, found {len(products)}")
    product = products[0]
    if product.get("type") != "NonConsumable":
        raise CliError(f"configured product type is {product.get('type')}, expected NonConsumable")
    return {
        "path": str(path),
        "sha256": sha256(path),
        "productID": product["productID"],
        "type": product["type"],
        "displayPrice": product.get("displayPrice"),
    }


def parse_info(app: Path) -> dict[str, str]:
    info_path = app / "Contents" / "Info.plist"
    if not info_path.is_file():
        raise CliError(f"Info.plist not found: {info_path}")
    with info_path.open("rb") as stream:
        payload = plistlib.load(stream)
    required = ["CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion", "CFBundleExecutable"]
    missing = [key for key in required if key not in payload]
    if missing:
        raise CliError(f"missing Info.plist keys in {app}: {missing}")
    return {key: str(payload[key]) for key in required}


def codesign_details(app: Path) -> dict[str, Any]:
    run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=4", str(app)])
    output = run(["/usr/bin/codesign", "-dvvv", str(app)]).stderr
    authorities = re.findall(r"^Authority=(.+)$", output, re.MULTILINE)
    details: dict[str, Any] = {"authorities": authorities}
    for key in ["Identifier", "TeamIdentifier", "CDHash"]:
        match = re.search(rf"^{key}=(.+)$", output, re.MULTILINE)
        details[key] = match.group(1) if match else ""
    return details


def entitlements(app: Path) -> dict[str, Any]:
    process = run(["/usr/bin/codesign", "-d", "--entitlements", ":-", str(app)])
    if not process.stdout.strip():
        raise CliError(f"codesign returned no entitlements for {app}")
    return plistlib.loads(process.stdout.encode("utf-8"))


def macho_uuids(executable: Path) -> list[str]:
    output = run(["/usr/bin/dwarfdump", "--uuid", str(executable)], echo=False).stdout
    values = re.findall(r"UUID: ([0-9A-Fa-f-]{36})", output)
    if not values:
        raise CliError(f"Mach-O UUID is unavailable: {executable}")
    return sorted({value.upper() for value in values})


def inspect_app(app: Path, config: dict[str, Any]) -> dict[str, Any]:
    app = app.resolve()
    info = parse_info(app)
    signing = codesign_details(app)
    expected = {
        "CFBundleIdentifier": config["bundle_id"],
        "CFBundleShortVersionString": config["version"],
        "CFBundleVersion": config["build"],
    }
    for key, value in expected.items():
        if info[key] != value:
            raise CliError(f"{key} mismatch: expected {value}, got {info[key]}")
    if signing["Identifier"] != config["bundle_id"]:
        raise CliError(f"code signature identifier mismatch: {signing['Identifier']}")
    if signing["TeamIdentifier"] != config["team_id"]:
        raise CliError(f"team mismatch: {signing['TeamIdentifier']}")
    embedded_storekit = [str(path) for path in app.rglob("*.storekit")]
    executable = app / "Contents" / "MacOS" / info["CFBundleExecutable"]
    return {
        "app": str(app),
        "executable": str(executable),
        "executableUUIDs": macho_uuids(executable),
        "bundleID": info["CFBundleIdentifier"],
        "version": info["CFBundleShortVersionString"],
        "build": info["CFBundleVersion"],
        "teamID": signing["TeamIdentifier"],
        "authorities": signing["authorities"],
        "cdhash": signing["CDHash"],
        "embeddedStoreKit": embedded_storekit,
        "entitlements": entitlements(app),
    }


def running_processes(executable_name: str) -> list[dict[str, Any]]:
    process = run(["/bin/ps", "-axo", "pid=,comm="], echo=False)
    suffix = f".app/Contents/MacOS/{executable_name}"
    found = []
    for line in process.stdout.splitlines():
        match = re.match(r"\s*(\d+)\s+(.+)$", line)
        if not match:
            continue
        executable = match.group(2).strip()
        if executable.endswith(suffix):
            found.append({"pid": int(match.group(1)), "executable": executable})
    return found


def exact_running_pid(executable: Path) -> int | None:
    expected = str(executable.resolve(strict=False))
    for process in running_processes(executable.name):
        if process["executable"] == expected:
            return process["pid"]
    return None


def stop_exact_process(executable: Path, timeout: float = 5) -> int | None:
    pid = exact_running_pid(executable)
    if pid is None:
        return None
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return pid
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if exact_running_pid(executable) is None:
            return pid
        time.sleep(0.1)
    raise CliError(f"app did not terminate at exact path: {executable}")


def refuse_other_running_apps(executable: Path) -> None:
    expected = str(executable.resolve(strict=False))
    conflicts = [item for item in running_processes(executable.name) if item["executable"] != expected]
    if conflicts:
        details = "\n".join(f"{item['pid']}  {item['executable']}" for item in conflicts)
        raise CliError(f"another same-named app is running; quit it before testing:\n{details}")


def require_no_running_apps(executable_name: str) -> None:
    processes = running_processes(executable_name)
    if processes:
        details = "\n".join(f"{item['pid']}  {item['executable']}" for item in processes)
        raise CliError(f"quit every running {executable_name} app before Gate 1:\n{details}")


def launch_services_apps(bundle_id: str) -> list[str]:
    output = run([str(LSREGISTER), "-dump"], echo=False).stdout
    paths: list[str] = []
    current_path: str | None = None
    current_identifier: str | None = None

    def emit() -> None:
        if current_identifier == bundle_id and current_path and current_path.endswith(".app"):
            paths.append(current_path)

    for line in output.splitlines():
        if re.fullmatch(r"-+", line):
            emit()
            current_path = None
            current_identifier = None
            continue
        path_match = re.match(r"\s*path:\s+(.+?)\s+\(0x[0-9a-fA-F]+\)", line)
        if path_match:
            current_path = path_match.group(1)
        identifier_match = re.match(r"\s*identifier:\s+(.+)$", line)
        if identifier_match:
            current_identifier = identifier_match.group(1).strip()
    emit()
    return sorted(set(paths))


def unregister_apps_under(directory: Path, bundle_id: str) -> None:
    if not directory.exists():
        return
    changed = False
    for app in directory.rglob("*.app"):
        try:
            if parse_info(app)["CFBundleIdentifier"] != bundle_id:
                continue
        except (CliError, OSError, plistlib.InvalidFileException):
            continue
        run([str(LSREGISTER), "-u", str(app)], check=False)
        changed = True
    if changed:
        run([str(LSREGISTER), "-gc"], check=False)


def wait_for_process(executable: Path, timeout: float = 10) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = exact_running_pid(executable)
        if pid is not None:
            return pid
        time.sleep(0.1)
    raise CliError(f"app did not launch at exact path: {executable}")


def capture_seconds(args: argparse.Namespace, config: dict[str, Any]) -> float:
    seconds = args.seconds if args.seconds is not None else config["timeouts"]["capture"]
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= 3600:
        raise CliError("--seconds must be between 1 and 3600")
    return float(seconds)


def start_log_stream(subsystem: str, pid: int | None = None) -> subprocess.Popen[str]:
    predicate = f'subsystem == "{subsystem}" AND category == "StoreKitEvidence"'
    command = ["/usr/bin/log", "stream", "--style", "ndjson", "--level", "info", "--predicate", predicate]
    if pid is not None:
        command.extend(["--process", str(pid)])
    return subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def finish_log_stream(
    process: subprocess.Popen[str],
    seconds: float,
    shutdown_timeout: float = 5,
) -> tuple[str, str]:
    try:
        stdout, stderr = process.communicate(timeout=max(1, seconds))
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=shutdown_timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
    return stdout, stderr


def require_uuid4(value: Any, label: str) -> str:
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise CliError(f"invalid {label}: {value!r}") from error
    if parsed.version != 4:
        raise CliError(f"{label} is not a version-4 UUID: {value!r}")
    return str(parsed)


def parse_evidence_log(
    output: str,
    *,
    nonce: str,
    pid: int,
    config: dict[str, Any],
    expected_executable: Path,
    expected_uid: int | None = None,
    expected_image_uuids: set[str] | None = None,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    event_ids: set[str] = set()
    expected_launch_id: str | None = None
    expected_path = str(expected_executable.resolve(strict=False))
    image_uuids = expected_image_uuids
    if image_uuids is None and expected_executable.is_file():
        image_uuids = set(macho_uuids(expected_executable))
    image_uuids = {value.upper() for value in (image_uuids or set())}
    uid = os.getuid() if expected_uid is None else expected_uid
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if type(record.get("processID")) is not int or record["processID"] != pid:
            continue
        process_image_path = str(record.get("processImagePath") or "")
        process_image_matches = str(Path(process_image_path).resolve(strict=False)) == expected_path
        process_image_uuid = str(record.get("processImageUUID") or "").upper()
        if not process_image_matches and process_image_uuid not in image_uuids:
            continue
        message = str(record.get("eventMessage") or record.get("message") or "")
        index = message.find(EVIDENCE_PREFIX)
        if index < 0:
            continue
        try:
            evidence = json.loads(message[index + len(EVIDENCE_PREFIX) :])
        except json.JSONDecodeError:
            continue
        if evidence.get("sessionNonce") != nonce:
            continue
        if record.get("userID") != uid:
            raise CliError("outer unified-log userID does not match the tested macOS user")
        if record.get("subsystem") != config["bundle_id"] or record.get("category") != "StoreKitEvidence":
            raise CliError("outer unified-log subsystem/category mismatch")
        sender = record.get("senderImagePath")
        sender_matches = sender is None or str(Path(str(sender)).resolve(strict=False)) == expected_path
        sender_uuid = str(record.get("senderImageUUID") or "").upper()
        if not sender_matches and sender_uuid not in image_uuids:
            raise CliError(f"outer unified-log sender executable/UUID mismatch: {sender}")
        if type(evidence.get("processID")) is not int or evidence["processID"] != pid:
            raise CliError("StoreKit evidence PID does not match its outer log record")
        if evidence.get("bundleID") != config["bundle_id"]:
            raise CliError("StoreKit evidence Bundle ID mismatch")
        if evidence.get("version") != config["version"] or evidence.get("build") != config["build"]:
            raise CliError("StoreKit evidence version/build mismatch")
        if evidence.get("productID") != config["product_id"]:
            raise CliError("StoreKit evidence product ID mismatch")
        if type(evidence.get("schemaVersion")) is not int or evidence["schemaVersion"] != 1:
            raise CliError(f"unsupported StoreKit evidence schema: {evidence.get('schemaVersion')!r}")
        launch_id = require_uuid4(evidence.get("launchID"), "launchID")
        if expected_launch_id is None:
            expected_launch_id = launch_id
        elif launch_id != expected_launch_id:
            raise CliError("StoreKit evidence mixes multiple app launches")
        event_id = require_uuid4(evidence.get("eventID"), "eventID")
        if event_id in event_ids:
            raise CliError("duplicate StoreKit evidence event ID")
        event_ids.add(event_id)
        uptime = evidence.get("systemUptime")
        if isinstance(uptime, bool) or not isinstance(uptime, (int, float)):
            raise CliError(f"invalid StoreKit evidence systemUptime: {uptime!r}")
        if not isinstance(evidence.get("timestamp"), str) or not evidence["timestamp"]:
            raise CliError("StoreKit evidence timestamp is missing")
        events.append(evidence)
    events.sort(key=lambda item: (item.get("systemUptime", 0), item.get("timestamp", "")))
    return events


def write_log_evidence(root: Path, name: str, output: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    directory = work_directory(root) / "evidence"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    raw_path = directory / f"{name}-{stamp}.ndjson"
    parsed_path = directory / f"{name}-{stamp}.json"
    raw_path.write_text(output, encoding="utf-8")
    parsed_path.write_text(json.dumps(events, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "rawLog": str(raw_path),
        "rawLogSHA256": sha256(raw_path),
        "parsedEvents": str(parsed_path),
        "parsedEventsSHA256": sha256(parsed_path),
        "eventCount": len(events),
        "events": events,
    }


def merge_events(existing: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {item.get("eventID"): item for item in existing if item.get("eventID")}
    for item in new:
        by_id[item.get("eventID")] = item
    merged = list(by_id.values())
    merged.sort(key=lambda item: (item.get("systemUptime", 0), item.get("timestamp", "")))
    return merged


def event_exists(
    events: list[dict[str, Any]],
    event: str,
    *,
    source: str | None = None,
    environment: str | None = None,
    entitlement: bool | None = None,
) -> bool:
    for item in events:
        if item.get("event") != event:
            continue
        if source is not None and item.get("source") != source:
            continue
        if environment is not None and item.get("environment", "").lower() != environment.lower():
            continue
        if entitlement is not None and item.get("entitlementActive") is not entitlement:
            continue
        return True
    return False


def event_index(
    events: list[dict[str, Any]],
    event: str,
    *,
    after: int = -1,
    source: str | None = None,
    environment: str | None = None,
    entitlement: bool | None = None,
) -> int | None:
    for index, item in enumerate(events):
        if index <= after or item.get("event") != event:
            continue
        if source is not None and item.get("source") != source:
            continue
        if environment is not None and str(item.get("environment", "")).lower() != environment.lower():
            continue
        if entitlement is not None and item.get("entitlementActive") is not entitlement:
            continue
        return index
    return None


def iap_environments_are_sandbox_only(events: list[dict[str, Any]]) -> bool:
    environments = [
        str(item.get("environment", "")).lower()
        for item in events
        if item.get("event") in {"transaction-verified", "transaction-finished"}
        and item.get("environment") is not None
    ]
    return all(environment == "sandbox" for environment in environments)


def one_launch(events: list[dict[str, Any]]) -> bool:
    launch_ids = {str(item.get("launchID", "")) for item in events}
    return len(launch_ids) == 1 and "" not in launch_ids


def xcodebuild_prefix(root: Path, config: dict[str, Any]) -> list[str]:
    flag, _kind, container = xcode_container(root, config)
    return [
        str(developer_dir() / "usr/bin/xcodebuild"),
        flag,
        str(container),
        "-scheme",
        config["scheme"],
    ]


def retain_failed_build_log(root: Path, source: Path) -> Path:
    directory = work_directory(root) / "gate2"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"xcodebuild-failed-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    shutil.copy2(source, destination)
    return destination


def build_gate2_app(root: Path, config: dict[str, Any]) -> tuple[Path, Path, dict[str, Any], Path]:
    temporary_root = Path(tempfile.mkdtemp(prefix=f"{config['app_name']}-IAP-Sandbox.", dir="/private/tmp"))
    derived = temporary_root / "DerivedData"
    log_path = temporary_root / "xcodebuild.log"
    command = xcodebuild_prefix(root, config) + [
        "-configuration",
        config["configuration"],
        "-destination",
        config["destination"],
        "-derivedDataPath",
        str(derived),
        "-allowProvisioningUpdates",
        f"ARCHS={config['architecture']}",
        "build",
    ]
    print("+", " ".join(command))
    try:
        process = subprocess.run(
            command,
            cwd=root,
            env=xcode_environment(),
            text=True,
            capture_output=True,
            timeout=config["timeouts"]["build"],
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", errors="replace") if isinstance(error.stdout, bytes) else error.stdout or ""
        stderr = error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else error.stderr or ""
        log_path.write_text(stdout + stderr, encoding="utf-8")
        retained_log = retain_failed_build_log(root, log_path)
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise CliError(
            f"xcodebuild timed out after {config['timeouts']['build']} seconds; retained log: {retained_log}"
        ) from error
    log_path.write_text(process.stdout + process.stderr, encoding="utf-8")
    if process.returncode != 0:
        retained_log = retain_failed_build_log(root, log_path)
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise CliError(f"xcodebuild failed; retained log: {retained_log}")
    app = derived / "Build" / "Products" / config["configuration"] / f"{config['app_name']}.app"
    if not app.is_dir():
        retained_log = retain_failed_build_log(root, log_path)
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise CliError(f"built app not found; retained log: {retained_log}")
    try:
        identity = inspect_app(app, config)
        if not any(authority.startswith("Apple Development:") for authority in identity["authorities"]):
            raise CliError(f"Gate 2 requires Apple Development signing: {identity['authorities']}")
        if identity["embeddedStoreKit"]:
            raise CliError(f"local StoreKit configuration embedded: {identity['embeddedStoreKit']}")
        if identity["entitlements"].get("com.apple.security.app-sandbox") is not True:
            raise CliError("App Sandbox entitlement is missing")
    except Exception:
        run([str(LSREGISTER), "-u", str(app)], check=False)
        retain_failed_build_log(root, log_path)
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise
    return temporary_root, app, identity, log_path


def read_xcresult_summary(path: Path) -> dict[str, Any]:
    command = [
        "/usr/bin/xcrun",
        "xcresulttool",
        "get",
        "test-results",
        "summary",
        "--path",
        str(path),
    ]
    process = run(command, env=xcode_environment())
    return json.loads(process.stdout)


def read_xcresult_tests(path: Path) -> dict[str, Any]:
    command = [
        "/usr/bin/xcrun",
        "xcresulttool",
        "get",
        "test-results",
        "tests",
        "--path",
        str(path),
    ]
    process = run(command, env=xcode_environment())
    return json.loads(process.stdout)


def test_case_results(payload: Any) -> dict[str, list[str]]:
    results: dict[str, list[str]] = {}

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("nodeType") == "Test Case" and isinstance(value.get("name"), str):
                results.setdefault(value["name"], []).append(str(value.get("result", "")))
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return results


def cleanup_derived_apps(derived: Path, bundle_id: str) -> None:
    if not derived.exists():
        return
    for app in derived.rglob("*.app"):
        try:
            info = parse_info(app)
        except (CliError, OSError, plistlib.InvalidFileException):
            continue
        if info["CFBundleIdentifier"] != bundle_id:
            continue
        executable = app / "Contents" / "MacOS" / info["CFBundleExecutable"]
        stop_exact_process(executable)
        run([str(LSREGISTER), "-u", str(app)], check=False)
    run([str(LSREGISTER), "-gc"], check=False)
    shutil.rmtree(derived, ignore_errors=True)


def gate1(root: Path, config: dict[str, Any], _args: argparse.Namespace) -> None:
    storekit = validate_storekit_configuration(root, config)
    require_no_running_apps(config["app_name"])
    app_store_xcode_configuration = xcode_storekit_configuration(config["bundle_id"])
    test_xcode_configuration = xcode_storekit_configuration(config["local_test_bundle_id"])
    app_store_cache_before = file_fingerprint(app_store_xcode_configuration)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = work_directory(root) / "gate1"
    directory.mkdir(parents=True, exist_ok=True)
    derived = directory / f"DerivedData-{stamp}"
    result = directory / f"StoreKit-{stamp}.xcresult"
    log_path = directory / f"xcodebuild-{stamp}.log"
    command = xcodebuild_prefix(root, config) + [
        "-configuration",
        "Debug",
        "-destination",
        config["destination"],
        "-derivedDataPath",
        str(derived),
        "-resultBundlePath",
        str(result),
        f"-only-testing:{config['local_test_selector']}",
        f"PRODUCT_BUNDLE_IDENTIFIER={config['local_test_bundle_id']}",
        f"ARCHS={config['architecture']}",
        "test",
    ]
    print("+", " ".join(command))
    try:
        process = subprocess.run(
            command,
            cwd=root,
            env=xcode_environment(),
            text=True,
            capture_output=True,
            timeout=config["timeouts"]["gate1"],
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode("utf-8", errors="replace") if isinstance(error.stdout, bytes) else error.stdout or ""
        stderr = error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else error.stderr or ""
        output = stdout + stderr
        log_path.write_text(output, encoding="utf-8")
        cleanup_derived_apps(derived, config["local_test_bundle_id"])
        record_gate(root, "1", "fail", f"focused StoreKit tests timed out; log: {log_path}")
        raise CliError(f"Gate 1 timed out after {config['timeouts']['gate1']} seconds") from error
    log_path.write_text(process.stdout + process.stderr, encoding="utf-8")
    if process.returncode != 0:
        cleanup_derived_apps(derived, config["local_test_bundle_id"])
        record_gate(root, "1", "fail", f"focused StoreKit tests failed; log: {log_path}")
        raise CliError(f"Gate 1 failed; log: {log_path}")
    summary = read_xcresult_summary(result)
    tests = test_case_results(read_xcresult_tests(result))
    app_store_cache_after = file_fingerprint(app_store_xcode_configuration)
    if app_store_cache_after != app_store_cache_before:
        cleanup_derived_apps(derived, config["local_test_bundle_id"])
        record_gate(
            root,
            "1",
            "fail",
            "Gate 1 modified Xcode StoreKit state for the App Store Bundle ID",
            {
                "path": str(app_store_xcode_configuration),
                "before": app_store_cache_before,
                "after": app_store_cache_after,
            },
        )
        raise CliError("Gate 1 contaminated the App Store Bundle ID")
    if not test_xcode_configuration.is_file():
        cleanup_derived_apps(derived, config["local_test_bundle_id"])
        record_gate(root, "1", "fail", "test-only Xcode StoreKit configuration was not created")
        raise CliError("Gate 1 did not bind StoreKit Test to the test-only Bundle ID")
    total = int(summary.get("totalTestCount", 0))
    passed = int(summary.get("passedTests", 0))
    failed = int(summary.get("failedTests", 0))
    skipped = int(summary.get("skippedTests", 0))
    required = list(config["required_local_tests"])
    missing_or_not_passed = [name for name in required if tests.get(name) != ["Passed"]]
    valid_summary = (
        summary.get("result") == "Passed"
        and total >= int(config["minimum_local_tests"])
        and passed == total
        and failed == 0
        and skipped == 0
        and not missing_or_not_passed
    )
    cleanup_derived_apps(derived, config["local_test_bundle_id"])
    if not valid_summary:
        detail = (
            f"result={summary.get('result')}, total={total}, passed={passed}, failed={failed}, "
            f"skipped={skipped}, requiredMissingOrNotPassed={missing_or_not_passed}"
        )
        record_gate(root, "1", "fail", f"unexpected test summary: {detail}")
        raise CliError("Gate 1 requires executed lifecycle tests with zero failures")
    record_gate(
        root,
        "1",
        "pass",
        f"{total} Xcode StoreKit tests passed",
        {
            "storeKit": storekit,
            "resultBundle": str(result),
            "resultBundlePath": str(result),
            "testCount": total,
            "passedTests": passed,
            "failedTests": failed,
            "skippedTests": skipped,
            "requiredTests": required,
            "testBundleID": config["local_test_bundle_id"],
            "appStoreBundleXcodeState": app_store_cache_after,
            "testBundleXcodeConfiguration": str(test_xcode_configuration),
            "testBundleXcodeConfigurationSHA256": sha256(test_xcode_configuration),
            "xcodebuildLog": str(log_path),
            "sourceFingerprint": source_fingerprint(root),
        },
    )


def gate2_event_indices(events: list[dict[str, Any]]) -> dict[str, int] | None:
    if not events or not one_launch(events) or not iap_environments_are_sandbox_only(events):
        return None
    absent = event_index(events, "entitlement-absent", source="current_entitlement")
    product = event_index(events, "product-loaded", after=absent if absent is not None else -1)
    started = event_index(events, "purchase-started", after=product if product is not None else -1)
    purchased = event_index(
        events,
        "transaction-verified",
        after=started if started is not None else -1,
        source="purchase",
        environment="sandbox",
        entitlement=True,
    )
    finished = event_index(
        events,
        "transaction-finished",
        after=purchased if purchased is not None else -1,
        source="purchase",
        environment="sandbox",
        entitlement=True,
    )
    current = event_index(
        events,
        "transaction-verified",
        after=finished if finished is not None else -1,
        source="current_entitlement",
        environment="sandbox",
        entitlement=True,
    )
    valid = (
        absent is not None
        and product is not None
        and product_event_valid([events[product]])
        and started is not None
        and purchased is not None
        and finished is not None
        and current is not None
    )
    if not valid:
        return None
    assert absent is not None
    assert product is not None
    assert started is not None
    assert purchased is not None
    assert finished is not None
    assert current is not None
    return {
        "absent": absent,
        "product": product,
        "started": started,
        "purchased": purchased,
        "finished": finished,
        "current": current,
    }


def gate2_events_pass(events: list[dict[str, Any]]) -> bool:
    return gate2_event_indices(events) is not None


def product_event_valid(events: list[dict[str, Any]]) -> bool:
    for item in events:
        if item.get("event") != "product-loaded":
            continue
        product_type = str(item.get("productType", "")).lower().replace("-", "")
        if "nonconsumable" in product_type and str(item.get("displayPrice", "")).strip():
            return True
    return False


def gate2_report_xcode(root: Path, _config: dict[str, Any], _args: argparse.Namespace) -> None:
    state = load_state(root)
    evidence = state.get("gates", {}).get("2", {}).get("evidence", {})
    evidence["manualObservation"] = {
        "environment": "Xcode",
        "provenance": "user-confirmed purchase sheet",
        "recordedAt": now(),
    }
    record_gate(
        root,
        "2",
        "fail",
        "purchase sheet reported Xcode; disable the scheme StoreKit configuration and retry",
        evidence,
    )


def gate2_export(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    state = load_state(root)
    gate1_state = state.get("gates", {}).get("1", {})
    if gate1_state.get("status") != "pass" or gate1_state.get("sourceFingerprint") != source_fingerprint(root):
        raise CliError("Gate 2 export requires a current passing Gate 1 result")
    if args.commercial_active:
        state["commercialPreflight"] = {"status": "active-confirmed-by-user", "updatedAt": now()}
        save_state(root, state)
    if state.get("commercialPreflight", {}).get("status") != "active-confirmed-by-user":
        raise CliError("confirm Paid Apps Agreement, bank, and tax with --commercial-active")
    if scheme_has_storekit(root, config):
        raise CliError("runnable scheme still references a local StoreKit configuration")
    xcode_configuration = xcode_storekit_configuration(config["bundle_id"])
    if xcode_configuration.is_file():
        record_gate(
            root,
            "2",
            "blocked",
            "Xcode StoreKit configuration remains active for the App Store Bundle ID",
            {
                "xcodeStoreKitConfiguration": str(xcode_configuration),
                "sha256": sha256(xcode_configuration),
            },
        )
        raise CliError(
            "Gate 2 cannot enter Apple Sandbox while this Xcode StoreKit configuration exists: "
            f"{xcode_configuration}"
        )

    temporary_root, app, identity, build_log = build_gate2_app(root, config)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    export_root = Path(config["export_root"]).resolve(strict=False)
    destination = Path(
        args.destination or export_root / f"{config['app_name']}-IAP-Sandbox-Test-{stamp}"
    ).expanduser().resolve(strict=False)
    if destination == export_root or not destination.is_relative_to(export_root):
        raise CliError(f"Gate 2 destination must be a child of export_root: {export_root}")
    if destination.exists():
        run([str(LSREGISTER), "-u", str(app)], check=False)
        run([str(LSREGISTER), "-gc"], check=False)
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise CliError(f"export destination already exists: {destination}")
    destination.mkdir(parents=True)
    destination.chmod(0o1777)
    copied_app = destination / f"{config['app_name']}.app"
    runner_source = Path(__file__).with_name("gate2_runner.py")
    runner_destination = destination / "gate2_runner.py"
    try:
        run(["/usr/bin/ditto", str(app), str(copied_app)])
        shutil.copy2(runner_source, runner_destination)
        runner_destination.chmod(0o755)
        exported_build_log = destination / "xcodebuild.log"
        shutil.copy2(build_log, exported_build_log)
        copied_identity = inspect_app(copied_app, config)
        exporter_identity = current_user_identity()
        export_id = uuid.uuid4().hex
        app_executable = Path(copied_identity["executable"])
        _container_flag, container_kind, container_path = xcode_container(root, config)
        manifest = {
            "schemaVersion": 2,
            "createdAt": now(),
            "exportID": export_id,
            "exporterIdentity": exporter_identity,
            "sourceFingerprint": source_fingerprint(root),
            "appRelativePath": copied_app.name,
            "bundleID": config["bundle_id"],
            "teamID": config["team_id"],
            "version": config["version"],
            "build": config["build"],
            "productID": config["product_id"],
            "productType": config["product_type"],
            "xcodeContainerKind": container_kind,
            "cdhash": copied_identity["cdhash"],
            "runnerTimeouts": {
                "capture": config["timeouts"]["capture"],
                "launch": config["timeouts"]["launch"],
                "terminate": config["timeouts"]["terminate"],
                "logShutdown": config["timeouts"]["log_shutdown"],
            },
            "artifacts": {
                "appExecutableSHA256": sha256(app_executable),
                "runnerSHA256": sha256(runner_destination),
                "cliSHA256": sha256(Path(__file__).resolve()),
                "xcodeContainerSHA256": path_sha256(container_path),
                "schemeSHA256": sha256(scheme_file(root, config)),
                "configurationSHA256": sha256(Path(config["_configuration_path"])),
            },
        }
        manifest_path = destination / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        manifest_path.chmod(0o444)
        exported_build_log.chmod(0o444)
        runner_destination.chmod(0o555)
        for item in [copied_app, runner_destination, manifest_path]:
            if not item.exists():
                raise CliError(f"exported item is missing: {item}")
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    finally:
        run([str(LSREGISTER), "-u", str(app)], check=False)
        run([str(LSREGISTER), "-gc"], check=False)
        shutil.rmtree(temporary_root, ignore_errors=True)

    run([str(LSREGISTER), "-u", str(copied_app)], check=False)
    run([str(LSREGISTER), "-gc"], check=False)
    evidence = {
        "package": str(destination),
        "manifest": str(destination / "manifest.json"),
        "manifestSHA256": sha256(destination / "manifest.json"),
        "exportID": export_id,
        "exporterIdentity": exporter_identity,
        "app": str(copied_app),
        "appIdentity": copied_identity,
        "artifacts": manifest["artifacts"],
        "buildLog": str(destination / "xcodebuild.log"),
        "buildLogSHA256": sha256(destination / "xcodebuild.log"),
    }
    record_gate(
        root,
        "2",
        "pending",
        "Sandbox package exported; run gate2_runner.py with the macOS user selected for testing",
        evidence,
    )
    print()
    print("Run in the selected macOS test user (a clean local user is optional isolation), then run:")
    print(
        f"  python3 '{runner_destination}' purchase --seconds "
        f"{config['timeouts']['capture']:g} --tester-alias TESTER-1"
    )


def normalized_user_identity(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CliError(f"{label} is missing")
    uid = value.get("uid")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid < 0:
        raise CliError(f"{label} UID is invalid: {uid!r}")
    user = value.get("user")
    home = value.get("home")
    generated_uid = value.get("generatedUID")
    if not isinstance(user, str) or not user:
        raise CliError(f"{label} user name is missing")
    if not isinstance(home, str) or not Path(home).is_absolute():
        raise CliError(f"{label} home is invalid: {home!r}")
    generated = require_uuid4(generated_uid, f"{label} GeneratedUID").upper()
    return {
        "uid": uid,
        "gid": value.get("gid"),
        "user": user,
        "home": str(Path(home).resolve(strict=False)),
        "generatedUID": generated,
    }


def validate_runner_export_identity(
    exporter: dict[str, Any],
    runner: dict[str, Any],
    *,
    package_owner_uid: int,
) -> None:
    if package_owner_uid != exporter["uid"]:
        raise CliError("portable package owner does not match the exporting macOS user")
    if not runner["user"] or not runner["home"] or not runner["generatedUID"]:
        raise CliError("runner macOS identity is incomplete")


def require_hash(path: Path, expected: Any, label: str) -> None:
    if not isinstance(expected, str) or sha256(path) != expected:
        raise CliError(f"{label} SHA256 mismatch")


def parse_timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise CliError(f"{label} timestamp is missing")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise CliError(f"{label} timestamp is invalid: {value!r}") from error


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def validate_tester_alias_attestation(value: Any, label: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise CliError(f"{label} tester alias attestation is missing")
    method = value.get("method")
    digest = value.get("digest")
    confirmed_at = value.get("confirmedAt")
    if method != "opaque-tester-alias-sha256-v1":
        raise CliError(f"{label} tester alias attestation method is invalid")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise CliError(f"{label} tester alias digest is invalid")
    parse_timestamp(confirmed_at, f"{label} tester alias confirmation")
    return {"method": method, "digest": digest, "confirmedAt": str(confirmed_at)}


def latest_runner_attempt(
    package: Path,
    action: str,
    *,
    runner_identity: dict[str, Any],
    manifest: dict[str, Any],
    runner_sha256: str,
) -> dict[str, Any]:
    selected: dict[str, Any] | None = None
    selected_key: tuple[datetime, str] | None = None
    manifest_hash = sha256(package / "manifest.json")
    for path in sorted(package.glob("attempt-*.json")):
        if path.is_symlink() or not path.is_file():
            raise CliError(f"runner attempt is missing or symbolic: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("action") != action:
            continue
        if path.stat().st_uid != runner_identity["uid"]:
            raise CliError("runner attempt owner differs from the recorded runner UID")
        if payload.get("schemaVersion") != 1:
            raise CliError("runner attempt schema is unsupported")
        require_uuid4(payload.get("attemptID"), "runner attempt ID")
        started_at = parse_timestamp(payload.get("startedAt"), "runner attempt")
        if (
            payload.get("attemptFile") != path.name
            or payload.get("exportID") != manifest.get("exportID")
            or payload.get("manifestFile") != "manifest.json"
            or payload.get("manifestSHA256") != manifest_hash
            or payload.get("runnerSHA256") != runner_sha256
            or payload.get("packageOwnerUID") != manifest.get("exporterIdentity", {}).get("uid")
            or canonical_json(payload.get("runnerIdentity")) != canonical_json(runner_identity)
        ):
            raise CliError("runner attempt does not match the export/runner identity")
        validate_tester_alias_attestation(payload.get("testerAliasAttestation"), "runner attempt")
        for key in ["attemptFile", "rawLogFile", "evidenceFile", "checksumFile", "completionFile"]:
            value = payload.get(key)
            if not isinstance(value, str) or Path(value).name != value:
                raise CliError(f"runner attempt {key} is invalid")
        if action == "cleared" and payload.get("historyClearedAttestation") is not True:
            raise CliError("cleared runner attempt lacks purchase-history-clear attestation")
        attempt_order = (started_at, path.name)
        if selected_key is None or attempt_order > selected_key:
            selected_key = attempt_order
            selected = {
                "path": str(path.resolve()),
                "sha256": sha256(path),
                "startedAt": payload["startedAt"],
                "payload": payload,
            }
    if selected is None:
        raise CliError(f"no runner attempt exists for action {action}")
    return selected


def validate_runner_evidence(
    evidence_path: Path,
    root: Path,
    config: dict[str, Any],
    *,
    require_latest_attempt: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    unresolved_evidence_path = evidence_path.absolute()
    if unresolved_evidence_path.is_symlink() or not unresolved_evidence_path.is_file():
        raise CliError(f"runner evidence is not a regular file: {unresolved_evidence_path}")
    evidence_path = unresolved_evidence_path.resolve()
    package = evidence_path.parent
    manifest_path = package / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise CliError("runner manifest is missing or symbolic")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if evidence.get("schemaVersion") != 1 or manifest.get("schemaVersion") != 2:
        raise CliError("unsupported runner evidence or manifest schema")

    state_gate = load_state(root).get("gates", {}).get("2", {})
    exported = state_gate.get("evidence", {})
    if Path(str(exported.get("package", ""))).resolve(strict=False) != package:
        raise CliError("runner evidence is not from the locally recorded export package")
    actual_manifest_hash = sha256(manifest_path)
    if exported.get("manifestSHA256") != actual_manifest_hash:
        raise CliError("runner manifest differs from the locally retained export hash")
    if evidence.get("manifestSHA256") != actual_manifest_hash:
        raise CliError("runner evidence manifest hash mismatch")
    if exported.get("exportID") != manifest.get("exportID"):
        raise CliError("runner package export ID mismatch")
    if manifest.get("sourceFingerprint") != source_fingerprint(root):
        raise CliError("runner package is stale for the current source fingerprint")

    _container_flag, container_kind, container_path = xcode_container(root, config)
    expected_manifest = {
        "bundleID": config["bundle_id"],
        "teamID": config["team_id"],
        "version": config["version"],
        "build": config["build"],
        "productID": config["product_id"],
        "productType": config["product_type"],
        "xcodeContainerKind": container_kind,
        "runnerTimeouts": {
            "capture": config["timeouts"]["capture"],
            "launch": config["timeouts"]["launch"],
            "terminate": config["timeouts"]["terminate"],
            "logShutdown": config["timeouts"]["log_shutdown"],
        },
    }
    for key, expected in expected_manifest.items():
        if manifest.get(key) != expected:
            raise CliError(f"runner manifest {key} mismatch: {manifest.get(key)!r}")

    exporter = normalized_user_identity(manifest.get("exporterIdentity"), "exporter identity")
    current_exporter = normalized_user_identity(current_user_identity(), "current CLI user")
    if exporter != current_exporter:
        raise CliError("import must run as the same macOS user that exported the package")
    if manifest_path.stat().st_uid != exporter["uid"]:
        raise CliError("manifest file owner does not match the exporter UID")
    runner_identity = normalized_user_identity(evidence.get("runnerIdentity"), "runner identity")
    package_owner_uid = evidence.get("packageOwnerUID")
    if isinstance(package_owner_uid, bool) or not isinstance(package_owner_uid, int):
        raise CliError("runner package owner UID is invalid")
    validate_runner_export_identity(exporter, runner_identity, package_owner_uid=package_owner_uid)
    if package.stat().st_uid != exporter["uid"]:
        raise CliError("portable package directory owner does not match the exporter UID")
    if evidence_path.stat().st_uid != runner_identity["uid"]:
        raise CliError("evidence file owner does not match the recorded runner UID")
    if canonical_json(evidence.get("exporterIdentity")) != canonical_json(manifest.get("exporterIdentity")):
        raise CliError("runner evidence exporter identity mismatch")
    if evidence.get("exportID") != manifest.get("exportID"):
        raise CliError("runner evidence export ID mismatch")

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        raise CliError("runner manifest artifact hashes are missing")
    runner_path = package / "gate2_runner.py"
    if runner_path.stat().st_uid != exporter["uid"]:
        raise CliError("portable runner owner does not match the exporter UID")
    require_hash(runner_path, artifacts.get("runnerSHA256"), "exported runner")
    require_hash(Path(__file__).resolve(), artifacts.get("cliSHA256"), "current CLI")
    if artifacts.get("xcodeContainerSHA256") != path_sha256(container_path):
        raise CliError("Xcode container SHA256 mismatch")
    require_hash(scheme_file(root, config), artifacts.get("schemeSHA256"), "shared scheme")
    require_hash(
        Path(config["_configuration_path"]),
        artifacts.get("configurationSHA256"),
        "IAP CLI configuration",
    )
    if evidence.get("runnerSHA256") != artifacts.get("runnerSHA256"):
        raise CliError("runner evidence script hash mismatch")

    unresolved_source_app = package / str(manifest.get("appRelativePath", ""))
    if unresolved_source_app.is_symlink():
        raise CliError("exported app must not be a symbolic link")
    source_app = unresolved_source_app.resolve(strict=False)
    if source_app.parent != package or not source_app.is_dir():
        raise CliError("exported app is missing or outside the package")
    if source_app.stat().st_uid != exporter["uid"]:
        raise CliError("exported app owner does not match the exporter UID")
    source_identity = inspect_app(source_app, config)
    if source_identity["cdhash"] != manifest.get("cdhash"):
        raise CliError("exported app CDHash changed after export")
    require_hash(
        Path(source_identity["executable"]),
        artifacts.get("appExecutableSHA256"),
        "exported app executable",
    )
    app_identity = evidence.get("appIdentity", {})
    if not isinstance(app_identity, dict) or app_identity.get("cdhash") != manifest.get("cdhash"):
        raise CliError("runner evidence CDHash mismatch")
    if set(app_identity.get("executableUUIDs", [])) != set(source_identity["executableUUIDs"]):
        raise CliError("runner evidence Mach-O UUID mismatch")

    action = evidence.get("action")
    if action not in {"purchase", "relaunch", "restore", "replacement", "cleared", "repurchase"}:
        raise CliError(f"unsupported runner action: {action!r}")
    tester_alias_attestation = validate_tester_alias_attestation(
        evidence.get("testerAliasAttestation"),
        "runner evidence",
    )
    attempt_id = require_uuid4(evidence.get("attemptID"), "runner evidence attempt ID")
    attempt_name = evidence.get("attemptFile")
    if not isinstance(attempt_name, str) or Path(attempt_name).name != attempt_name:
        raise CliError("runner attempt path is invalid")
    attempt_path = package / attempt_name
    if attempt_path.is_symlink() or not attempt_path.is_file():
        raise CliError("runner attempt is missing or symbolic")
    if attempt_path.stat().st_uid != runner_identity["uid"]:
        raise CliError("runner attempt owner does not match the recorded runner UID")
    require_hash(attempt_path, evidence.get("attemptSHA256"), "runner attempt")
    attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
    attempt_alias = validate_tester_alias_attestation(
        attempt.get("testerAliasAttestation"),
        "runner attempt",
    )
    if (
        attempt.get("schemaVersion") != 1
        or require_uuid4(attempt.get("attemptID"), "runner attempt ID") != attempt_id
        or attempt.get("action") != action
        or attempt.get("attemptFile") != attempt_path.name
        or attempt.get("exportID") != manifest.get("exportID")
        or attempt.get("manifestFile") != manifest_path.name
        or attempt.get("manifestSHA256") != actual_manifest_hash
        or attempt.get("runnerSHA256") != artifacts.get("runnerSHA256")
        or attempt.get("packageOwnerUID") != exporter["uid"]
        or canonical_json(attempt.get("runnerIdentity")) != canonical_json(evidence.get("runnerIdentity"))
        or canonical_json(attempt_alias) != canonical_json(tester_alias_attestation)
    ):
        raise CliError("runner attempt does not bind the imported evidence")
    attempt_started_at = parse_timestamp(attempt.get("startedAt"), "runner attempt")
    completion_name = evidence.get("completionFile")
    if not isinstance(completion_name, str) or Path(completion_name).name != completion_name:
        raise CliError("runner completion path is invalid")
    nonce = evidence.get("nonce")
    require_uuid4(nonce, "runner session nonce")
    pid = evidence.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise CliError("runner evidence PID is invalid")
    app_path = Path(str(evidence.get("appPath", ""))).resolve(strict=False)
    if app_path.parent != package or not app_path.name.endswith(".app"):
        raise CliError("runner app path is outside the portable package")
    executable_name = app_identity.get("executable")
    if not isinstance(executable_name, str) or "/" in executable_name:
        raise CliError("runner app executable name is invalid")
    expected_executable = app_path / "Contents" / "MacOS" / executable_name

    raw_name = evidence.get("rawLog")
    if not isinstance(raw_name, str) or Path(raw_name).name != raw_name:
        raise CliError("runner raw-log path is invalid")
    raw_path = package / raw_name
    if raw_path.is_symlink() or not raw_path.is_file():
        raise CliError("runner raw log is missing or symbolic")
    if raw_path.stat().st_uid != runner_identity["uid"]:
        raise CliError("raw log owner does not match the recorded runner UID")
    require_hash(raw_path, evidence.get("rawLogSHA256"), "runner raw log")
    parsed_events = parse_evidence_log(
        raw_path.read_text(encoding="utf-8"),
        nonce=str(nonce),
        pid=pid,
        config=config,
        expected_executable=expected_executable,
        expected_uid=runner_identity["uid"],
        expected_image_uuids=set(source_identity["executableUUIDs"]),
    )
    if canonical_json(parsed_events) != canonical_json(evidence.get("events")):
        raise CliError("serialized runner events do not match the raw unified log")

    checksum_name = evidence.get("checksumFile")
    if not isinstance(checksum_name, str) or Path(checksum_name).name != checksum_name:
        raise CliError("runner checksum path is invalid")
    checksum_path = package / checksum_name
    if checksum_path.is_symlink() or not checksum_path.is_file():
        raise CliError("runner checksum file is missing or symbolic")
    if checksum_path.stat().st_uid != runner_identity["uid"]:
        raise CliError("checksum owner does not match the recorded runner UID")
    checksum = json.loads(checksum_path.read_text(encoding="utf-8"))
    if (
        attempt.get("rawLogFile") != raw_path.name
        or attempt.get("evidenceFile") != evidence_path.name
        or attempt.get("checksumFile") != checksum_path.name
        or attempt.get("completionFile") != completion_name
        or checksum.get("attemptID") != attempt_id
        or checksum.get("attemptFile") != attempt_path.name
        or checksum.get("attemptSHA256") != sha256(attempt_path)
        or checksum.get("completionFile") != completion_name
        or checksum.get("schemaVersion") != 1
        or checksum.get("action") != action
        or checksum.get("evidenceFile") != evidence_path.name
        or checksum.get("evidenceSHA256") != sha256(evidence_path)
        or checksum.get("rawLogFile") != raw_path.name
        or checksum.get("rawLogSHA256") != sha256(raw_path)
        or checksum.get("runnerUID") != runner_identity["uid"]
        or checksum.get("exportID") != manifest.get("exportID")
        or checksum.get("historyClearedAttestation") != evidence.get("historyClearedAttestation")
    ):
        raise CliError("runner checksum file does not bind the imported evidence")

    completion_path = package / completion_name
    if completion_path.is_symlink() or not completion_path.is_file():
        raise CliError("runner completion marker is missing; cleanup did not complete")
    if completion_path.stat().st_uid != runner_identity["uid"]:
        raise CliError("completion marker owner does not match the recorded runner UID")
    completion = json.loads(completion_path.read_text(encoding="utf-8"))
    completion_alias = validate_tester_alias_attestation(
        completion.get("testerAliasAttestation"),
        "runner completion",
    )
    completed_at = parse_timestamp(completion.get("completedAt"), "runner completion")
    evidence_created_at = parse_timestamp(evidence.get("createdAt"), "runner evidence")
    if (
        completion.get("schemaVersion") != 1
        or completion.get("attemptID") != attempt_id
        or completion.get("action") != action
        or completion.get("exportID") != manifest.get("exportID")
        or completion.get("cleanupSucceeded") is not True
        or completion.get("attemptFile") != attempt_path.name
        or completion.get("attemptSHA256") != sha256(attempt_path)
        or completion.get("evidenceFile") != evidence_path.name
        or completion.get("evidenceSHA256") != sha256(evidence_path)
        or completion.get("checksumFile") != checksum_path.name
        or completion.get("checksumSHA256") != sha256(checksum_path)
        or completion.get("rawLogFile") != raw_path.name
        or completion.get("rawLogSHA256") != sha256(raw_path)
        or completion.get("completionFile") != completion_path.name
        or canonical_json(completion.get("runnerIdentity"))
        != canonical_json(evidence.get("runnerIdentity"))
        or canonical_json(completion_alias) != canonical_json(tester_alias_attestation)
        or not parse_timestamp(tester_alias_attestation["confirmedAt"], "tester alias confirmation")
        <= attempt_started_at
        or not attempt_started_at <= evidence_created_at <= completed_at
    ):
        raise CliError("runner completion marker does not prove a cleaned, complete action")

    computed_status, computed_summary = classify_runner_action(str(action), parsed_events)
    if action == "cleared" and evidence.get("historyClearedAttestation") is not True:
        raise CliError("cleared-history evidence lacks the runner's explicit history-clear attestation")
    if evidence.get("status") != computed_status:
        raise CliError(
            f"runner status disagrees with raw evidence: claimed={evidence.get('status')}, "
            f"computed={computed_status}"
        )
    if completion.get("status") != computed_status:
        raise CliError("runner completion status disagrees with raw evidence")
    if require_latest_attempt:
        latest = latest_runner_attempt(
            package,
            str(action),
            runner_identity=runner_identity,
            manifest=manifest,
            runner_sha256=str(artifacts["runnerSHA256"]),
        )
        if Path(latest["path"]) != attempt_path.resolve():
            raise CliError("a newer runner attempt exists; older evidence cannot pass the gate")
    evidence["events"] = parsed_events
    evidence["attemptStartedAt"] = attempt["startedAt"]
    evidence["testerAliasDigest"] = tester_alias_attestation["digest"]
    evidence["completion"] = {
        "path": str(completion_path.resolve()),
        "sha256": sha256(completion_path),
        "completedAt": completion["completedAt"],
    }
    evidence["computedStatus"] = computed_status
    evidence["computedSummary"] = computed_summary
    return evidence, manifest


def gate2_import(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    if not args.evidence:
        raise CliError("Gate 2 import requires --evidence PATH")
    evidence_path = Path(args.evidence)
    evidence, manifest = validate_runner_evidence(
        evidence_path,
        root,
        config,
        require_latest_attempt=True,
    )
    events = evidence.get("events", [])
    if (
        evidence.get("action") != "purchase"
        or evidence.get("computedStatus") != "pass"
        or not gate2_events_pass(events)
    ):
        exported = load_state(root).get("gates", {}).get("2", {}).get("evidence", {})
        exported["lastRunnerAttempt"] = {
            "path": str(evidence_path.resolve()),
            "sha256": sha256(evidence_path.resolve()),
            "status": evidence.get("computedStatus"),
            "summary": evidence.get("computedSummary"),
        }
        record_gate(root, "2", "fail", "Sandbox purchase evidence did not pass", exported)
        raise CliError("Gate 2 imported evidence is incomplete or failed")
    manifest_path = evidence_path.resolve().parent / "manifest.json"
    record_gate(
        root,
        "2",
        "pass",
        "real Sandbox non-consumable purchase verified",
        {
            "runnerEvidence": str(evidence_path.resolve()),
            "runnerEvidenceSHA256": sha256(evidence_path.resolve()),
            "package": str(evidence_path.resolve().parent),
            "manifestSHA256": sha256(manifest_path),
            "manifest": manifest,
            "exportID": manifest["exportID"],
            "exporterIdentity": manifest["exporterIdentity"],
            "artifacts": manifest["artifacts"],
            "runnerUser": evidence.get("runnerUser"),
            "runnerIdentity": evidence.get("runnerIdentity"),
            "testerAliasAttestation": evidence.get("testerAliasAttestation"),
            "testerAliasDigest": evidence.get("testerAliasDigest"),
            "events": events,
            "app": str(evidence_path.resolve().parent / manifest["appRelativePath"]),
            "appIdentity": evidence.get("appIdentity"),
        },
    )


def decode_app_store_metadata(app: Path) -> dict[str, Any]:
    process = run(["/usr/bin/xattr", "-px", "com.apple.appstore.metadata", str(app)], check=False)
    if process.returncode != 0 or not process.stdout.strip():
        raise CliError("App Store metadata xattr is missing")
    raw = bytes.fromhex("".join(process.stdout.split()))
    payload = plistlib.loads(raw)
    return dict(payload.get("iTunesMetadata") or {})


def testflight_database_row(config: dict[str, Any]) -> dict[str, Any]:
    database = (
        Path.home()
        / "Library/Containers/com.apple.TestFlight/Data/Library/Application Support/TestFlight/TestFlight.sqlite"
    )
    if not database.is_file():
        raise CliError("TestFlight database is unavailable")
    uri = f"file:{database}?mode=ro"
    query = """
        SELECT a.ZAPPID, a.ZISTESTER, b.ZBUNDLEID, b.ZSHORTVERSION,
               b.ZBUNDLEVERSION, b.ZBUILDID, b.ZPLATFORMRAW
        FROM ZTFAPPMODEL a
        JOIN ZTFAPPBUNDLEMODEL b ON b.ZAPP = a.Z_PK
        WHERE CAST(a.ZAPPID AS TEXT) = ?
          AND a.ZISTESTER = 1
          AND b.ZBUNDLEID = ?
          AND b.ZSHORTVERSION = ?
          AND b.ZBUNDLEVERSION = ?
          AND b.ZPLATFORMRAW = 3
    """
    try:
        with sqlite3.connect(uri, uri=True) as connection:
            rows = connection.execute(
                query,
                (
                    config["app_store_id"],
                    config["bundle_id"],
                    config["version"],
                    config["build"],
                ),
            ).fetchall()
    except sqlite3.DatabaseError as error:
        raise CliError(f"TestFlight database schema is unavailable: {error}") from error
    if len(rows) != 1:
        raise CliError(f"expected one exact TestFlight database row, found {len(rows)}")
    row = rows[0]
    return {
        "appStoreID": str(row[0]),
        "isTester": int(row[1]),
        "bundleID": str(row[2]),
        "version": str(row[3]),
        "build": str(row[4]),
        "testFlightBuildID": str(row[5]),
        "platform": int(row[6]),
    }


def verify_testflight_identity(
    app: Path,
    config: dict[str, Any],
    *,
    require_running: bool = True,
) -> dict[str, Any]:
    app = app.resolve()
    identity = inspect_app(app, config)
    if identity["embeddedStoreKit"]:
        raise CliError("TestFlight app embeds a local StoreKit configuration")
    receipt = app / "Contents" / "_MASReceipt" / "receipt"
    if not receipt.is_file():
        raise CliError("TestFlight/App Store receipt is missing")
    conflicts = [
        path
        for path in launch_services_apps(config["bundle_id"])
        if Path(path).resolve(strict=False) != app
    ]
    if conflicts:
        raise CliError("Launch Services conflicts remain:\n" + "\n".join(conflicts))
    authorities = identity["authorities"]
    legacy_testflight = "TestFlight Beta Distribution" in authorities
    apple_store_signed = "Apple Mac OS Application Signing" in authorities
    if not legacy_testflight and not apple_store_signed:
        raise CliError(f"unexpected candidate signing authorities: {authorities}")
    spctl = run(["/usr/sbin/spctl", "-a", "-vvv", "-t", "execute", str(app)], check=False)
    spctl_output = (spctl.stdout + spctl.stderr).strip()
    metadata: dict[str, Any] = {}
    database: dict[str, Any] = {
        "requested": config["testflight_sqlite_corroboration"],
        "available": False,
    }
    if apple_store_signed:
        if spctl.returncode != 0 or "source=Mac App Store" not in spctl_output:
            raise CliError(f"Apple-signed candidate did not validate as Mac App Store: {spctl_output}")
        full_metadata = decode_app_store_metadata(app)
        metadata = {
            key: full_metadata.get(key)
            for key in [
                "softwareVersionBundleId",
                "bundleShortVersionString",
                "bundleVersion",
                "itemId",
                "hasOrEverHasHadIAP",
                "storefrontCountryCode",
            ]
        }
        expected_metadata = {
            "softwareVersionBundleId": config["bundle_id"],
            "bundleShortVersionString": config["version"],
            "bundleVersion": config["build"],
            "itemId": int(config["app_store_id"]),
        }
        for key, value in expected_metadata.items():
            if metadata.get(key) != value:
                raise CliError(f"App Store metadata {key} mismatch: {metadata.get(key)!r}")
        if config["testflight_sqlite_corroboration"]:
            try:
                database = {
                    "requested": True,
                    "available": True,
                    "record": testflight_database_row(config),
                }
            except CliError as error:
                database = {
                    "requested": True,
                    "available": False,
                    "error": str(error),
                }
    executable = Path(identity["executable"])
    pid = exact_running_pid(executable)
    if require_running and pid is None:
        raise CliError(f"exact candidate is not running: {executable}")
    return {
        "appIdentity": identity,
        "candidateLinkage": (
            "legacy-testflight-signature"
            if legacy_testflight
            else "modern-apple-distribution-requires-app-transaction-sandbox"
        ),
        "receipt": str(receipt),
        "receiptSHA256": sha256(receipt),
        "spctl": spctl_output,
        "appStoreMetadata": metadata,
        "testFlightDatabase": database,
        "pid": pid,
        "launchServices": launch_services_apps(config["bundle_id"]),
    }


def make_gate3_capture(
    logs: dict[str, Any],
    *,
    nonce: str,
    pid: int,
    executable: Path,
) -> dict[str, Any]:
    return {
        "rawLog": logs["rawLog"],
        "rawLogSHA256": logs["rawLogSHA256"],
        "parsedEvents": logs["parsedEvents"],
        "parsedEventsSHA256": logs["parsedEventsSHA256"],
        "eventCount": logs["eventCount"],
        "nonce": nonce,
        "pid": pid,
        "executable": str(executable.resolve(strict=False)),
        "uid": os.getuid(),
    }


def reparse_gate3_captures(
    root: Path,
    config: dict[str, Any],
    evidence: dict[str, Any],
) -> list[dict[str, Any]]:
    captures = evidence.get("captures")
    if not isinstance(captures, list) or not captures:
        raise CliError("Gate 3 raw capture chain is missing; rerun Gate 3 verify")
    nonce = evidence.get("nonce")
    pid = evidence.get("pid")
    executable = Path(str(evidence.get("appIdentity", {}).get("executable", ""))).resolve(strict=False)
    require_uuid4(nonce, "Gate 3 session nonce")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise CliError("Gate 3 session PID is invalid")
    evidence_directory = (work_directory(root) / "evidence").resolve()
    events: list[dict[str, Any]] = []
    event_ids: set[str] = set()
    for capture in captures:
        if not isinstance(capture, dict):
            raise CliError("Gate 3 capture record is invalid")
        if (
            capture.get("nonce") != nonce
            or capture.get("pid") != pid
            or capture.get("uid") != os.getuid()
            or str(Path(str(capture.get("executable", ""))).resolve(strict=False)) != str(executable)
        ):
            raise CliError("Gate 3 capture chain changed nonce/PID/user/executable")
        unresolved_raw_path = Path(str(capture.get("rawLog", "")))
        unresolved_parsed_path = Path(str(capture.get("parsedEvents", "")))
        if unresolved_raw_path.is_symlink() or unresolved_parsed_path.is_symlink():
            raise CliError("Gate 3 capture files must not be symbolic links")
        raw_path = unresolved_raw_path.resolve(strict=False)
        parsed_path = unresolved_parsed_path.resolve(strict=False)
        if (
            raw_path.parent != evidence_directory
            or parsed_path.parent != evidence_directory
            or not raw_path.is_file()
            or not parsed_path.is_file()
        ):
            raise CliError("Gate 3 capture files are missing, symbolic, or outside the evidence directory")
        require_hash(raw_path, capture.get("rawLogSHA256"), "Gate 3 raw log")
        require_hash(parsed_path, capture.get("parsedEventsSHA256"), "Gate 3 parsed events")
        parsed = parse_evidence_log(
            raw_path.read_text(encoding="utf-8"),
            nonce=str(nonce),
            pid=pid,
            config=config,
            expected_executable=executable,
        )
        if len(parsed) != capture.get("eventCount"):
            raise CliError("Gate 3 capture event count changed")
        if canonical_json(parsed) != canonical_json(json.loads(parsed_path.read_text(encoding="utf-8"))):
            raise CliError("Gate 3 parsed event file does not match its raw unified log")
        for item in parsed:
            event_id = str(item["eventID"])
            if event_id in event_ids:
                raise CliError("Gate 3 capture chain contains duplicate event IDs")
            event_ids.add(event_id)
            events.append(item)
    events.sort(key=lambda item: (item.get("systemUptime", 0), item.get("timestamp", "")))
    return events


def gate3_verify(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    app = Path(args.app or config["testflight_app"]).expanduser()
    if not app.is_dir():
        record_gate(root, "3", "blocked", f"TestFlight app is not installed at {app}")
        raise CliError("install the exact candidate from TestFlight first")
    static_identity = verify_testflight_identity(app, config, require_running=False)
    executable = Path(static_identity["appIdentity"]["executable"])
    refuse_other_running_apps(executable)
    stop_exact_process(executable, config["timeouts"]["terminate"])
    nonce = uuid.uuid4().hex
    log_process = start_log_stream(config["bundle_id"])
    try:
        time.sleep(0.2)
        run(["/usr/bin/open", "-F", "-n", str(app), "--args", "--iap-evidence-session", nonce])
        pid = wait_for_process(executable, config["timeouts"]["launch"])
        seconds = capture_seconds(args, config)
        print(f"Exact candidate PID {pid}; exercise purchase and Restore now for {seconds:g}s.")
        output, _stderr = finish_log_stream(log_process, seconds, config["timeouts"]["log_shutdown"])
    except Exception:
        finish_log_stream(log_process, 1)
        raise
    identity = verify_testflight_identity(app, config)
    events = parse_evidence_log(
        output,
        nonce=nonce,
        pid=pid,
        config=config,
        expected_executable=executable,
    )
    logs = write_log_evidence(root, "gate3-verify", output, events)
    capture = make_gate3_capture(logs, nonce=nonce, pid=pid, executable=executable)
    evidence = {
        **identity,
        **logs,
        "nonce": nonce,
        "pid": pid,
        "sourceFingerprint": source_fingerprint(root),
        "captures": [capture],
        "events": events,
    }
    events = reparse_gate3_captures(root, config, evidence)
    evidence["events"] = events
    non_sandbox = [
        str(item.get("environment"))
        for item in events
        if item.get("environment") is not None
        and str(item.get("environment")).lower() != "sandbox"
    ]
    if non_sandbox:
        record_gate(root, "3", "fail", f"candidate emitted non-Sandbox environment(s): {non_sandbox}", evidence)
        raise CliError("Gate 3 observed Xcode or Production transaction evidence")
    if gate3_events_pass(events):
        record_gate(root, "3", "pass", "TestFlight identity and Sandbox transaction flow verified", evidence)
    else:
        record_gate(
            root,
            "3",
            "pending",
            "candidate identity corroborated; fresh Sandbox transaction evidence is incomplete",
            evidence,
        )


def gate3_events_pass(events: list[dict[str, Any]]) -> bool:
    flow = gate2_event_indices(events)
    if flow is None:
        return False
    app_transaction = event_index(
        events,
        "app-transaction-verified",
        source="app_transaction",
        environment="sandbox",
    )
    app_identity_matched = (
        app_transaction is not None
        and events[app_transaction].get("appTransactionIdentityMatched") is True
        and events[app_transaction].get("appTransactionBundleID")
        == events[app_transaction].get("bundleID")
        and events[app_transaction].get("appTransactionVersion")
        == events[app_transaction].get("version")
    )
    restore_started = event_index(events, "restore-started", after=flow["current"], source="restore")
    restore_completed = event_index(
        events,
        "restore-completed",
        after=restore_started if restore_started is not None else -1,
        source="restore",
    )
    restored = event_index(
        events,
        "transaction-verified",
        after=restore_completed if restore_completed is not None else -1,
        source="current_entitlement",
        environment="sandbox",
        entitlement=True,
    )
    return (
        app_identity_matched
        and restore_started is not None
        and restore_completed is not None
        and restored is not None
    )


def gate3_session_matches(
    gate: dict[str, Any],
    current_identity: dict[str, Any],
    fingerprint: str,
) -> bool:
    evidence = gate.get("evidence", {})
    stored_app = evidence.get("appIdentity", {})
    current_app = current_identity.get("appIdentity", {})
    nonce = evidence.get("nonce")
    pid = evidence.get("pid")
    stored_events = evidence.get("events", [])
    return (
        gate.get("sourceFingerprint") == fingerprint
        and evidence.get("sourceFingerprint") == fingerprint
        and isinstance(nonce, str)
        and pid == current_identity.get("pid")
        and stored_app.get("cdhash") == current_app.get("cdhash")
        and str(Path(str(stored_app.get("executable", ""))).resolve(strict=False))
        == str(Path(str(current_app.get("executable", ""))).resolve(strict=False))
        and isinstance(stored_events, list)
        and all(
            isinstance(item, dict)
            and item.get("processID") == pid
            and item.get("sessionNonce") == nonce
            for item in stored_events
        )
    )


def classify_runner_action(action: str, events: list[dict[str, Any]]) -> tuple[str, str]:
    if not events or not one_launch(events) or not iap_environments_are_sandbox_only(events):
        return "fail", "events are missing, cross-launch, or contain a non-Sandbox environment"
    if action in {"purchase", "repurchase"}:
        return ("pass", "ordered Sandbox purchase verified") if gate2_events_pass(events) else (
            "pending",
            "ordered Sandbox purchase sequence is incomplete",
        )
    if action in {"relaunch", "replacement"}:
        passed = event_index(
            events,
            "transaction-verified",
            source="current_entitlement",
            environment="sandbox",
            entitlement=True,
        ) is not None
        return ("pass", "Sandbox entitlement active on launch") if passed else (
            "fail",
            "Sandbox entitlement missing on launch",
        )
    if action == "restore":
        started = event_index(events, "restore-started", source="restore")
        completed = event_index(
            events,
            "restore-completed",
            after=started if started is not None else -1,
            source="restore",
        )
        current = event_index(
            events,
            "transaction-verified",
            after=completed if completed is not None else -1,
            source="current_entitlement",
            environment="sandbox",
            entitlement=True,
        )
        return ("pass", "Restore produced verified Sandbox entitlement") if current is not None else (
            "pending",
            "Restore sequence is incomplete or unordered",
        )
    if action == "cleared":
        absent = event_index(events, "entitlement-absent", source="current_entitlement")
        product = event_index(events, "product-loaded", after=absent if absent is not None else -1)
        passed = absent is not None and product is not None and product_event_valid([events[product]])
        return ("pass", "cleared history removed entitlement") if passed else (
            "fail",
            "cleared-history sequence is incomplete",
        )
    return "fail", f"unsupported lifecycle action {action}"


def gate3_monitor(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    app = Path(args.app or config["testflight_app"]).expanduser()
    identity = verify_testflight_identity(app, config)
    pid = identity["pid"]
    state = load_state(root)
    gate = state.get("gates", {}).get("3", {})
    evidence = gate.get("evidence", {})
    nonce = evidence.get("nonce")
    if not nonce:
        raise CliError("run Gate 3 verify first to launch with an evidence nonce")
    fingerprint = source_fingerprint(root)
    if not gate3_session_matches(gate, identity, fingerprint):
        raise CliError("Gate 3 app/PID/CDHash/source session changed; rerun Gate 3 verify")
    prior_events = reparse_gate3_captures(root, config, evidence)
    if canonical_json(prior_events) != canonical_json(evidence.get("events")):
        raise CliError("Gate 3 state events differ from the raw capture chain")
    log_process = start_log_stream(config["bundle_id"], pid)
    seconds = capture_seconds(args, config)
    print(f"Exercise TestFlight purchase and Restore now; collecting evidence for {seconds:g}s.")
    output, _stderr = finish_log_stream(log_process, seconds, config["timeouts"]["log_shutdown"])
    new_events = parse_evidence_log(
        output,
        nonce=nonce,
        pid=pid,
        config=config,
        expected_executable=Path(identity["appIdentity"]["executable"]),
    )
    if not new_events:
        raise CliError("no fresh StoreKit evidence was emitted; prior evidence was not promoted")
    logs = write_log_evidence(root, "gate3-monitor", output, new_events)
    capture = make_gate3_capture(
        logs,
        nonce=str(nonce),
        pid=pid,
        executable=Path(identity["appIdentity"]["executable"]),
    )
    evidence["captures"] = [*evidence["captures"], capture]
    events = reparse_gate3_captures(root, config, evidence)
    evidence["latestCapture"] = capture
    evidence["events"] = events
    evidence["freshEventCount"] = len(new_events)
    non_sandbox = [
        str(item.get("environment"))
        for item in events
        if item.get("environment") is not None
        and str(item.get("environment")).lower() != "sandbox"
    ]
    if non_sandbox:
        record_gate(root, "3", "fail", f"candidate emitted non-Sandbox environment(s): {non_sandbox}", evidence)
        raise CliError("Gate 3 observed Xcode or Production transaction evidence")
    if gate3_events_pass(events):
        record_gate(root, "3", "pass", "TestFlight identity and Sandbox transaction flow verified", evidence)
    else:
        record_gate(root, "3", "pending", "TestFlight transaction sequence is incomplete", evidence)


def gate3_conflicts(config: dict[str, Any], app: Path) -> list[str]:
    expected = app.resolve()
    return [
        path
        for path in launch_services_apps(config["bundle_id"])
        if Path(path).resolve(strict=False) != expected
    ]


def gate3_cleanup_plan(_root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    app = Path(args.app or config["testflight_app"]).expanduser()
    conflicts = gate3_conflicts(config, app)
    if not conflicts:
        print("No same-Bundle-ID Launch Services conflicts.")
        return
    print("Exact paths to unregister before Gate 3:")
    for path in conflicts:
        print(f"  {path}")


def gate3_unregister_local(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    if not args.confirm_unregister:
        raise CliError("rerun with --confirm-unregister after reviewing cleanup-plan")
    app = Path(args.app or config["testflight_app"]).expanduser()
    conflicts = gate3_conflicts(config, app)
    allowed_prefixes = [
        str(root.resolve()) + "/",
        str((Path.home() / "Library/Developer/Xcode/DerivedData").resolve()) + "/",
        "/private/tmp/",
        str(Path(config["export_root"]).resolve(strict=False)) + "/",
        str((Path.home() / ".Trash").resolve()) + "/",
        "/Volumes/",
    ]
    refused = [path for path in conflicts if not any(path.startswith(prefix) for prefix in allowed_prefixes)]
    if refused:
        raise CliError("refusing unrecognized Launch Services paths:\n" + "\n".join(refused))
    for path in conflicts:
        run([str(LSREGISTER), "-u", path], check=False)
    run([str(LSREGISTER), "-gc"], check=False)
    remaining = gate3_conflicts(config, app)
    if remaining:
        raise CliError(
            "conflicts remain or were rediscovered; move/empty the exact local apps, then retry:\n"
            + "\n".join(remaining)
        )
    print(f"Unregistered {len(conflicts)} exact local path(s); no conflict remains.")


def gate4_status(root: Path, _config: dict[str, Any], _args: argparse.Namespace) -> None:
    state = load_state(root)
    gate = state.get("gates", {}).get("4", {})
    print(f"gate 4: {gate.get('status', 'pending')} {gate.get('summary', '')}")
    print("required runner actions: purchase, relaunch, restore, replacement, cleared, repurchase")


def select_latest_lifecycle_records(
    records: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, datetime]]:
    selected: dict[str, dict[str, Any]] = {}
    selected_times: dict[str, datetime] = {}
    for record in records:
        evidence = record["evidence"]
        action = str(evidence["action"])
        created_at = parse_timestamp(
            evidence.get("attemptStartedAt") or evidence.get("createdAt"),
            f"{action} attempt",
        )
        current_key = (created_at, Path(record["path"]).name)
        previous_key = (selected_times[action], Path(selected[action]["path"]).name) if action in selected else None
        if previous_key is None or current_key > previous_key:
            selected_times[action] = created_at
            selected[action] = {
                **record,
                "status": evidence.get("computedStatus"),
                "summary": evidence.get("computedSummary"),
                "createdAt": evidence.get("createdAt"),
                "attemptStartedAt": evidence.get("attemptStartedAt"),
            }
    return selected, selected_times


def gate4_import(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    if not args.package:
        raise CliError("Gate 4 import requires --package PATH")
    if not args.same_sandbox_tester:
        raise CliError(
            "StoreKit does not expose the Sandbox account identity; rerun with --same-sandbox-tester "
            "only after confirming every action used the same tester"
        )
    package = Path(args.package).resolve()
    if not package.is_dir():
        raise CliError(f"package not found: {package}")
    required = ["purchase", "relaunch", "restore", "replacement", "cleared", "repurchase"]
    state = load_state(root)
    gate2 = state.get("gates", {}).get("2", {})
    gate2_evidence = gate2.get("evidence", {})
    if gate2.get("status") != "pass" or gate2.get("sourceFingerprint") != source_fingerprint(root):
        raise CliError("Gate 4 requires a current, passing Gate 2 import")
    if Path(str(gate2_evidence.get("package", ""))).resolve(strict=False) != package:
        raise CliError("Gate 4 package differs from the package that passed Gate 2")

    validated_records: list[dict[str, Any]] = []
    runner_identities: set[str] = set()
    tester_aliases: set[str] = set()
    cdhashes: set[str] = set()
    manifest_hashes: set[str] = set()
    for path in sorted(package.glob("evidence-*.json")):
        evidence, _manifest = validate_runner_evidence(path, root, config)
        action = evidence.get("action")
        if action not in required:
            continue
        validated_records.append({"path": str(path), "sha256": sha256(path), "evidence": evidence})
    selected, selected_times = select_latest_lifecycle_records(validated_records)
    missing = [action for action in required if action not in selected]
    if missing:
        record_gate(root, "4", "pending", f"Sandbox lifecycle evidence missing: {missing}")
        raise CliError(f"Gate 4 evidence missing: {missing}")

    not_passed = [action for action in required if selected[action]["status"] != "pass"]
    if not_passed:
        record_gate(root, "4", "fail", f"latest lifecycle evidence did not pass: {not_passed}")
        raise CliError(f"Gate 4 latest action evidence failed or remains pending: {not_passed}")
    for earlier, later in zip(required, required[1:]):
        if not selected_times[earlier] < selected_times[later]:
            raise CliError(f"Gate 4 action order is invalid: {earlier} must precede {later}")

    for action in required:
        evidence = selected[action]["evidence"]
        runner_identities.add(canonical_json(evidence.get("runnerIdentity")))
        tester_aliases.add(
            canonical_json(
                {
                    "method": evidence.get("testerAliasAttestation", {}).get("method"),
                    "digest": evidence.get("testerAliasDigest"),
                }
            )
        )
        cdhashes.add(str(evidence.get("appIdentity", {}).get("cdhash", "")))
        manifest_hashes.add(str(evidence.get("manifestSHA256", "")))
    if len(runner_identities) != 1:
        raise CliError("Gate 4 evidence must come from one exact macOS runner identity")
    if len(tester_aliases) != 1:
        raise CliError("Gate 4 actions do not use the same opaque tester alias")
    if len(cdhashes) != 1 or len(manifest_hashes) != 1:
        raise CliError("Gate 4 evidence mixes app builds or manifests")
    if next(iter(manifest_hashes)) != gate2_evidence.get("manifestSHA256"):
        raise CliError("Gate 4 manifest differs from the Gate 2 manifest")
    if next(iter(cdhashes)) != gate2_evidence.get("appIdentity", {}).get("cdhash"):
        raise CliError("Gate 4 CDHash differs from the Gate 2 app")
    if canonical_json(gate2_evidence.get("runnerIdentity")) != next(iter(runner_identities)):
        raise CliError("Gate 4 runner identity differs from the Gate 2 runner")
    gate2_alias = canonical_json(
        {
            "method": gate2_evidence.get("testerAliasAttestation", {}).get("method"),
            "digest": gate2_evidence.get("testerAliasDigest"),
        }
    )
    if gate2_alias != next(iter(tester_aliases)):
        raise CliError("Gate 4 tester alias digest differs from Gate 2")
    if selected["purchase"]["sha256"] != gate2_evidence.get("runnerEvidenceSHA256"):
        raise CliError("Gate 4 purchase evidence is not the exact file that passed Gate 2")
    if selected["cleared"]["evidence"].get("historyClearedAttestation") is not True:
        raise CliError("Gate 4 cleared action lacks explicit purchase-history-clear attestation")

    runner_identity = normalized_user_identity(
        selected["purchase"]["evidence"].get("runnerIdentity"),
        "Gate 4 runner identity",
    )
    manifest = gate2_evidence.get("manifest")
    artifacts = gate2_evidence.get("artifacts")
    if not isinstance(manifest, dict) or not isinstance(artifacts, dict):
        raise CliError("Gate 2 manifest/artifact binding is missing")
    for action in required:
        latest_attempt = latest_runner_attempt(
            package,
            action,
            runner_identity=runner_identity,
            manifest=manifest,
            runner_sha256=str(artifacts.get("runnerSHA256", "")),
        )
        selected_attempt = package / str(selected[action]["evidence"].get("attemptFile", ""))
        if Path(latest_attempt["path"]) != selected_attempt.resolve(strict=False):
            raise CliError(
                f"a newer incomplete or failed {action} attempt exists; rerun it before Gate 4 import"
            )

    tester_attestation = {
        "confirmed": True,
        "confirmedAt": now(),
        "confirmedByMacOSUser": current_user_identity(),
        "scope": "all six actions used the same opaque tester alias digest",
        "provenance": "manual; StoreKit does not expose Sandbox account identity",
        "testerAliasDigest": selected["purchase"]["evidence"]["testerAliasDigest"],
    }
    record_gate(
        root,
        "4",
        "pass",
        "non-consumable Sandbox lifecycle verified",
        {
            "package": str(package),
            "runnerIdentity": selected["purchase"]["evidence"]["runnerIdentity"],
            "cdhash": next(iter(cdhashes)),
            "manifestSHA256": next(iter(manifest_hashes)),
            "sameSandboxTesterAttestation": tester_attestation,
            "actions": selected,
        },
    )


def status(root: Path, config: dict[str, Any], args: argparse.Namespace) -> None:
    state = load_state(root)
    fingerprint = source_fingerprint(root)
    report = {
        "sourceFingerprint": fingerprint,
        "schemeStoreKitBound": scheme_has_storekit(root, config),
        "storeKitConfiguration": validate_storekit_configuration(root, config),
        "runningApps": running_processes(config["app_name"]),
        "launchServices": launch_services_apps(config["bundle_id"]),
        "gates": state.get("gates", {}),
        "lifecycle": state.get("lifecycle", {}),
        "commercialPreflight": state.get("commercialPreflight", {"status": "unconfirmed"}),
        "xcodeStoreKitConfiguration": str(xcode_storekit_configuration(config["bundle_id"])),
        "xcodeStoreKitConfigurationExists": xcode_storekit_configuration(config["bundle_id"]).is_file(),
    }
    for gate in report["gates"].values():
        if gate.get("sourceFingerprint") != fingerprint:
            gate["effectiveStatus"] = "stale"
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    print(f"source             {fingerprint}")
    print(f"run scheme StoreKit {'BOUND (Gate 2 blocked)' if report['schemeStoreKitBound'] else 'None'}")
    print(f"commercial         {report['commercialPreflight'].get('status')}")
    print(
        "Xcode StoreKit      "
        + (
            f"BLOCKING {report['xcodeStoreKitConfiguration']}"
            if report["xcodeStoreKitConfigurationExists"]
            else "none for App Store Bundle ID"
        )
    )
    for gate_number in ["1", "2", "3", "4"]:
        gate = report["gates"].get(gate_number, {})
        gate_status = gate.get("effectiveStatus") or gate.get("status", "pending")
        print(f"gate {gate_number:>1}             {gate_status:8} {gate.get('summary', '')}")
    print("running apps")
    for item in report["runningApps"]:
        print(f"  {item['pid']}  {item['executable']}")
    print("Launch Services")
    for path in report["launchServices"]:
        print(f"  {path}")


def selftest(_root: Path, config: dict[str, Any], _args: argparse.Namespace) -> None:
    session_nonce = uuid.uuid4().hex
    launch_id = str(uuid.uuid4())
    base = {
        "schemaVersion": 1,
        "sessionNonce": session_nonce,
        "launchID": launch_id,
        "processID": 42,
        "bundleID": config["bundle_id"],
        "version": config["version"],
        "build": config["build"],
        "productID": config["product_id"],
    }

    def make_event(index: int, event: str, **values: Any) -> dict[str, Any]:
        return {
            **base,
            "eventID": str(uuid.uuid4()),
            "event": event,
            "timestamp": now(),
            "systemUptime": index,
            **values,
        }

    events = [
        make_event(
            1,
            "app-transaction-verified",
            source="app_transaction",
            environment="Sandbox",
            appTransactionBundleID=config["bundle_id"],
            appTransactionVersion=config["version"],
            appTransactionIdentityMatched=True,
        ),
        make_event(2, "entitlement-absent", source="current_entitlement", entitlementActive=False),
        make_event(
            3,
            "product-loaded",
            source="load",
            productType="Non-Consumable",
            displayPrice="$1.99",
        ),
        make_event(4, "purchase-started", source="purchase"),
        {
            **make_event(5, "transaction-verified"),
            "source": "purchase", "environment": "Sandbox", "entitlementActive": True,
        },
        {
            **make_event(6, "transaction-finished"),
            "source": "purchase", "environment": "Sandbox", "entitlementActive": True,
        },
        {
            **make_event(7, "transaction-verified"),
            "source": "current_entitlement", "environment": "Sandbox", "entitlementActive": True,
        },
    ]
    assert gate2_events_pass(events)
    xcode_app_transaction = [{**events[0], "environment": "Xcode"}, *events[1:]]
    assert gate2_events_pass(xcode_app_transaction)
    assert not gate2_events_pass([item for item in events if item["event"] != "product-loaded"])
    assert not gate2_events_pass([item for item in events if item["event"] != "transaction-finished"])
    reversed_events = [events[0], events[1], events[3], events[2], *events[4:]]
    assert not gate2_events_pass(reversed_events)
    xcode_events = [*events, {**make_event(8, "transaction-verified"), "environment": "Xcode"}]
    assert not gate2_events_pass(xcode_events)
    cross_launch = [*events[:-1], {**events[-1], "launchID": str(uuid.uuid4())}]
    assert not gate2_events_pass(cross_launch)

    gate3_events = [
        *events,
        make_event(8, "restore-started", source="restore"),
        make_event(9, "restore-completed", source="restore"),
        make_event(
            10,
            "transaction-verified",
            source="current_entitlement",
            environment="Sandbox",
            entitlementActive=True,
        ),
    ]
    assert gate3_events_pass(gate3_events)
    assert not gate3_events_pass([item for item in gate3_events if item["event"] != "app-transaction-verified"])

    fake_executable = Path("/private/tmp/Selftest.app/Contents/MacOS/SampleApp")
    line = json.dumps(
        {
            "processID": 42,
            "processImagePath": str(fake_executable),
            "senderImagePath": str(fake_executable),
            "userID": os.getuid(),
            "subsystem": config["bundle_id"],
            "category": "StoreKitEvidence",
            "eventMessage": EVIDENCE_PREFIX + json.dumps(events[2]),
        }
    )
    parsed = parse_evidence_log(
        line,
        nonce=session_nonce,
        pid=42,
        config=config,
        expected_executable=fake_executable,
    )
    assert len(parsed) == 1 and parsed[0]["event"] == "product-loaded"
    current_executable = Path(sys.executable).resolve()
    current_uuid = macho_uuids(current_executable)[0]
    stale_path_line = json.dumps(
        {
            "processID": 42,
            "processImagePath": "/stale/SampleApp.app/Contents/MacOS/SampleApp",
            "processImageUUID": current_uuid,
            "senderImagePath": "/stale/SampleApp.app/Contents/MacOS/SampleApp",
            "senderImageUUID": current_uuid,
            "userID": os.getuid(),
            "subsystem": config["bundle_id"],
            "category": "StoreKitEvidence",
            "eventMessage": EVIDENCE_PREFIX + json.dumps(events[2]),
        }
    )
    parsed_by_uuid = parse_evidence_log(
        stale_path_line,
        nonce=session_nonce,
        pid=42,
        config=config,
        expected_executable=current_executable,
    )
    assert len(parsed_by_uuid) == 1 and parsed_by_uuid[0]["event"] == "product-loaded"

    identity = {
        "uid": 501,
        "user": "exporter",
        "home": "/Users/exporter",
        "generatedUID": str(uuid.uuid4()),
    }
    validate_runner_export_identity(
        normalized_user_identity(identity, "exporter"),
        normalized_user_identity(identity, "runner"),
        package_owner_uid=501,
    )
    try:
        validate_runner_export_identity(
            normalized_user_identity(identity, "exporter"),
            normalized_user_identity(identity, "runner"),
            package_owner_uid=502,
        )
    except CliError:
        pass
    else:
        raise AssertionError("package owner mismatch must be rejected")

    gate = {
        "sourceFingerprint": "fingerprint",
        "evidence": {
            "sourceFingerprint": "fingerprint",
            "nonce": session_nonce,
            "pid": 42,
            "appIdentity": {"cdhash": "hash", "executable": str(fake_executable)},
        },
    }
    current = {"pid": 42, "appIdentity": {"cdhash": "hash", "executable": str(fake_executable)}}
    assert gate3_session_matches(gate, current, "fingerprint")
    assert not gate3_session_matches(gate, {**current, "pid": 43}, "fingerprint")
    tampered_gate = json.loads(json.dumps(gate))
    tampered_gate["evidence"]["events"] = [
        {"processID": 999, "sessionNonce": session_nonce}
    ]
    assert not gate3_session_matches(tampered_gate, current, "fingerprint")

    selected, _times = select_latest_lifecycle_records(
        [
            {
                "path": "/tmp/evidence-purchase-old.json",
                "sha256": "old",
                "evidence": {
                    "action": "purchase",
                    "createdAt": "2026-08-25T01:00:00Z",
                    "computedStatus": "pass",
                },
            },
            {
                "path": "/tmp/evidence-purchase-new.json",
                "sha256": "new",
                "evidence": {
                    "action": "purchase",
                    "createdAt": "2026-08-25T02:00:00Z",
                    "computedStatus": "fail",
                },
            },
        ]
    )
    assert selected["purchase"]["status"] == "fail"

    with tempfile.TemporaryDirectory(prefix="iap-macos-selftest.") as temporary:
        test_file = Path(temporary) / "raw.ndjson"
        test_file.write_text("original", encoding="utf-8")
        expected_hash = sha256(test_file)
        test_file.write_text("changed", encoding="utf-8")
        try:
            require_hash(test_file, expected_hash, "selftest raw log")
        except CliError:
            pass
        else:
            raise AssertionError("raw log hash rollover must be rejected")
    for escaping_path in ["../outside", "/private/tmp/outside"]:
        try:
            project_relative_path(_root, escaping_path, "selftest source path", must_exist=False)
        except CliError:
            pass
        else:
            raise AssertionError(f"source path escape must be rejected: {escaping_path}")
    with tempfile.TemporaryDirectory(prefix="iap-macos-path-selftest.") as temporary:
        temporary_root = Path(temporary)
        project_root = temporary_root / "project"
        outside = temporary_root / "outside"
        project_root.mkdir()
        outside.mkdir()
        sources = project_root / "Sources"
        sources.mkdir()
        source_file = sources / "Feature.swift"
        source_file.write_text("let value = 1\n", encoding="utf-8")
        fingerprint_config_path = project_root / CONFIG_FILENAME
        fingerprint_config_path.write_text("{}\n", encoding="utf-8")
        fingerprint_config = {
            "source_paths": ["Sources"],
            "_configuration_path": str(fingerprint_config_path),
        }
        first_fingerprint = source_fingerprint(project_root, fingerprint_config)
        source_file.write_text("let value = 2\n", encoding="utf-8")
        assert source_fingerprint(project_root, fingerprint_config) != first_fingerprint
        project_container = project_root / "SampleApp.xcodeproj"
        project_container.mkdir()
        (project_container / "project.pbxproj").write_text("// project\n", encoding="utf-8")
        project_flag, project_kind, project_path = xcode_container(
            project_root,
            {"project": "SampleApp.xcodeproj"},
        )
        assert (project_flag, project_kind, project_path) == (
            "-project",
            "project",
            project_container.resolve(),
        )
        workspace_container = project_root / "SampleApp.xcworkspace"
        workspace_container.mkdir()
        (workspace_container / "contents.xcworkspacedata").write_text(
            "<Workspace version=\"1.0\"/>\n",
            encoding="utf-8",
        )
        workspace_flag, workspace_kind, workspace_path = xcode_container(
            project_root,
            {"workspace": "SampleApp.xcworkspace"},
        )
        assert (workspace_flag, workspace_kind, workspace_path) == (
            "-workspace",
            "workspace",
            workspace_container.resolve(),
        )
        (project_root / "linked-source").symlink_to(sources, target_is_directory=True)
        linked_config = {
            "source_paths": ["linked-source"],
            "_configuration_path": str(fingerprint_config_path),
        }
        try:
            source_fingerprint(project_root, linked_config)
        except CliError:
            pass
        else:
            raise AssertionError("source fingerprint must reject symbolic-link inputs")
        (outside / "source.swift").write_text("let outside = true\n", encoding="utf-8")
        (project_root / "escaped-source").symlink_to(outside, target_is_directory=True)
        try:
            project_relative_path(project_root, "escaped-source", "selftest symlink source")
        except CliError:
            pass
        else:
            raise AssertionError("source path symlink escape must be rejected")
    print("selftest ok")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="iap-macos")
    parser.add_argument("--root", default=".", help="project root containing the IAP configuration")
    parser.add_argument(
        "--config",
        default=CONFIG_FILENAME,
        help="project-relative configuration path (default: iap-macos.json)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    status_parser = commands.add_parser("status")
    status_parser.add_argument("--json", action="store_true")

    commands.add_parser("1")
    commands.add_parser("selftest")

    gate2 = commands.add_parser("2")
    gate2.add_argument(
        "action",
        nargs="?",
        choices=["export", "import", "report-xcode"],
        default="export",
    )
    gate2.add_argument("--commercial-active", action="store_true")
    gate2.add_argument("--destination")
    gate2.add_argument("--evidence")

    gate3 = commands.add_parser("3")
    gate3.add_argument(
        "action",
        nargs="?",
        choices=["verify", "monitor", "cleanup-plan", "unregister-local"],
        default="verify",
    )
    gate3.add_argument("--app")
    gate3.add_argument("--seconds", type=float)
    gate3.add_argument("--confirm-unregister", action="store_true")

    gate4 = commands.add_parser("4")
    gate4.add_argument(
        "action",
        nargs="?",
        choices=["status", "import"],
        default="status",
    )
    gate4.add_argument("--package")
    gate4.add_argument("--same-sandbox-tester", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> None:
    global _ACTIVE_CONFIG
    require_macos()
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        raise CliError(f"project root is not a directory: {root}")
    config = load_config(root, args.config, validate_project_files=args.command != "selftest")
    _ACTIVE_CONFIG = config
    if args.command == "status":
        status(root, config, args)
    elif args.command == "selftest":
        selftest(root, config, args)
    elif args.command == "1":
        gate1(root, config, args)
    elif args.command == "2":
        {
            "report-xcode": gate2_report_xcode,
            "export": gate2_export,
            "import": gate2_import,
        }[args.action](
            root, config, args
        )
    elif args.command == "3":
        {
            "verify": gate3_verify,
            "monitor": gate3_monitor,
            "cleanup-plan": gate3_cleanup_plan,
            "unregister-local": gate3_unregister_local,
        }[args.action](root, config, args)
    elif args.command == "4":
        {
            "status": gate4_status,
            "import": gate4_import,
        }[args.action](root, config, args)


if __name__ == "__main__":
    try:
        main()
    except (CliError, FileNotFoundError, json.JSONDecodeError, plistlib.InvalidFileException) as error:
        die(str(error))
