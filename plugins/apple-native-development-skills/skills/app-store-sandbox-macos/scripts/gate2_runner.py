#!/usr/bin/env python3
"""Portable Gate 2/4 evidence runner for macOS App Store Sandbox testing."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import pwd
import re
import signal
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from typing import Any


PREFIX = "IAP_EVIDENCE "


class RunnerError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(command))
    process = subprocess.run(command, text=True, capture_output=True)
    if check and process.returncode != 0:
        output = (process.stderr or process.stdout or "").strip()
        raise RunnerError(f"command failed ({process.returncode}): {' '.join(command)}\n{output}")
    return process


def info(app: Path) -> dict[str, str]:
    with (app / "Contents/Info.plist").open("rb") as stream:
        payload = plistlib.load(stream)
    return {
        "bundleID": str(payload["CFBundleIdentifier"]),
        "version": str(payload["CFBundleShortVersionString"]),
        "build": str(payload["CFBundleVersion"]),
        "executable": str(payload["CFBundleExecutable"]),
    }


def identity(app: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=4", str(app)])
    signing = run(["/usr/bin/codesign", "-dvvv", str(app)]).stderr
    authorities = re.findall(r"^Authority=(.+)$", signing, re.MULTILINE)
    team_match = re.search(r"^TeamIdentifier=(.+)$", signing, re.MULTILINE)
    cdhash_match = re.search(r"^CDHash=(.+)$", signing, re.MULTILINE)
    values = info(app)
    for key in ["bundleID", "version", "build"]:
        if values[key] != str(manifest[key]):
            raise RunnerError(f"{key} mismatch: expected {manifest[key]}, got {values[key]}")
    if team_match is None or team_match.group(1) != manifest["teamID"]:
        raise RunnerError("Team ID mismatch")
    if not any(authority.startswith("Apple Development:") for authority in authorities):
        raise RunnerError(f"Apple Development signature required: {authorities}")
    if cdhash_match is None or cdhash_match.group(1) != manifest["cdhash"]:
        raise RunnerError("CDHash mismatch")
    storekit_files = [str(path) for path in app.rglob("*.storekit")]
    if storekit_files:
        raise RunnerError(f"local StoreKit configuration embedded: {storekit_files}")
    executable_path = app / "Contents/MacOS" / values["executable"]
    uuid_output = run(["/usr/bin/dwarfdump", "--uuid", str(executable_path)]).stdout
    executable_uuids = sorted(
        {value.upper() for value in re.findall(r"UUID: ([0-9A-Fa-f-]{36})", uuid_output)}
    )
    if not executable_uuids:
        raise RunnerError("Mach-O UUID is unavailable")
    return {
        **values,
        "teamID": team_match.group(1),
        "cdhash": cdhash_match.group(1),
        "authorities": authorities,
        "executableUUIDs": executable_uuids,
    }


def running_pids(executable: Path) -> list[int]:
    process = subprocess.run(["/bin/ps", "-axo", "pid=,comm="], text=True, capture_output=True)
    expected = str(executable.resolve())
    found: list[int] = []
    for line in process.stdout.splitlines():
        match = re.match(r"\s*(\d+)\s+(.+)$", line)
        if not match:
            continue
        candidate = match.group(2).strip()
        try:
            candidate = str(Path(candidate).resolve())
        except OSError:
            continue
        if candidate == expected:
            found.append(int(match.group(1)))
    return found


def running_pid(executable: Path) -> int | None:
    pids = running_pids(executable)
    return pids[0] if pids else None


def stop_app(executable: Path, timeout: float) -> None:
    executable = executable.resolve()
    for pid in running_pids(executable):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not running_pids(executable):
            return
        time.sleep(0.1)
    remaining = running_pids(executable)
    if remaining:
        raise RunnerError(f"exact app did not terminate: {executable} (PID(s) {remaining})")


def start_log(bundle_id: str) -> subprocess.Popen[str]:
    predicate = f'subsystem == "{bundle_id}" AND category == "StoreKitEvidence"'
    return subprocess.Popen(
        ["/usr/bin/log", "stream", "--style", "ndjson", "--level", "info", "--predicate", predicate],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def finish_log(process: subprocess.Popen[str], seconds: float, shutdown_timeout: float) -> str:
    try:
        output, _error = process.communicate(timeout=max(1, seconds))
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            output, _error = process.communicate(timeout=shutdown_timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _error = process.communicate()
    return output


def stop_log(process: subprocess.Popen[str] | None, shutdown_timeout: float) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.communicate(timeout=shutdown_timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()


def parse_uuid(value: Any, label: str) -> str:
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as error:
        raise RunnerError(f"invalid {label}: {value!r}") from error
    if parsed.version != 4:
        raise RunnerError(f"{label} is not a version-4 UUID: {value!r}")
    return str(parsed)


def parse_events(
    output: str,
    nonce: str,
    pid: int,
    executable: Path,
    manifest: dict[str, Any],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    expected_executable = executable.resolve()
    uuid_output = run(["/usr/bin/dwarfdump", "--uuid", str(expected_executable)]).stdout
    expected_uuids = {
        value.upper() for value in re.findall(r"UUID: ([0-9A-Fa-f-]{36})", uuid_output)
    }
    if not expected_uuids:
        raise RunnerError("Mach-O UUID is unavailable while parsing evidence")
    expected_launch_id: str | None = None
    event_ids: set[str] = set()
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = str(record.get("eventMessage") or record.get("message") or "")
        index = message.find(PREFIX)
        if index < 0:
            continue
        try:
            evidence = json.loads(message[index + len(PREFIX) :])
        except json.JSONDecodeError as error:
            raise RunnerError("StoreKit evidence payload is not valid JSON") from error
        if evidence.get("sessionNonce") != nonce:
            continue

        if type(record.get("processID")) is not int or record["processID"] != pid:
            raise RunnerError("outer unified-log processID does not match the exact launched process")
        outer_path_value = record.get("processImagePath")
        if not isinstance(outer_path_value, str) or not outer_path_value:
            raise RunnerError("outer unified-log record has no processImagePath")
        outer_path_matches = Path(outer_path_value).resolve() == expected_executable
        outer_uuid = str(record.get("processImageUUID") or "").upper()
        if not outer_path_matches and outer_uuid not in expected_uuids:
            raise RunnerError(
                f"outer unified-log executable/UUID mismatch: expected {expected_executable}, got {outer_path_value}"
            )
        sender_path_value = record.get("senderImagePath")
        sender_matches = (
            sender_path_value is None
            or Path(str(sender_path_value)).resolve() == expected_executable
        )
        sender_uuid = str(record.get("senderImageUUID") or "").upper()
        if not sender_matches and sender_uuid not in expected_uuids:
            raise RunnerError(f"outer unified-log sender executable/UUID mismatch: {sender_path_value}")
        if record.get("userID") != os.getuid():
            raise RunnerError("outer unified-log userID does not match the runner account")
        if record.get("subsystem") != manifest["bundleID"] or record.get("category") != "StoreKitEvidence":
            raise RunnerError("outer unified-log subsystem/category mismatch")

        if type(evidence.get("schemaVersion")) is not int or evidence["schemaVersion"] != 1:
            raise RunnerError(f"unsupported StoreKit evidence schema: {evidence.get('schemaVersion')!r}")
        if type(evidence.get("processID")) is not int or evidence["processID"] != pid:
            raise RunnerError("StoreKit evidence processID does not match the outer log record")
        if evidence.get("bundleID") != manifest["bundleID"]:
            raise RunnerError("StoreKit evidence Bundle ID mismatch")
        if evidence.get("version") != manifest["version"] or evidence.get("build") != manifest["build"]:
            raise RunnerError("StoreKit evidence version/build mismatch")
        if evidence.get("productID") != manifest["productID"]:
            raise RunnerError("StoreKit evidence Product ID mismatch")

        launch_id = parse_uuid(evidence.get("launchID"), "launchID")
        if expected_launch_id is None:
            expected_launch_id = launch_id
        elif launch_id != expected_launch_id:
            raise RunnerError("StoreKit evidence mixes multiple app launches")
        event_id = parse_uuid(evidence.get("eventID"), "eventID")
        if event_id in event_ids:
            raise RunnerError(f"duplicate StoreKit evidence eventID: {event_id}")
        event_ids.add(event_id)

        uptime = evidence.get("systemUptime")
        if isinstance(uptime, bool) or not isinstance(uptime, (int, float)):
            raise RunnerError(f"invalid StoreKit evidence systemUptime: {uptime!r}")
        if not isinstance(evidence.get("timestamp"), str) or not evidence["timestamp"]:
            raise RunnerError("StoreKit evidence timestamp is missing")
        events.append(evidence)
    events.sort(key=lambda item: (item.get("systemUptime", 0), item.get("timestamp", "")))
    return events


def has_event(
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
        if environment is not None and str(item.get("environment", "")).lower() != environment:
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
        if environment is not None and str(item.get("environment", "")).lower() != environment:
            continue
        if entitlement is not None and item.get("entitlementActive") is not entitlement:
            continue
        return index
    return None


def iap_sandbox_only(events: list[dict[str, Any]]) -> bool:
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


def valid_product(events: list[dict[str, Any]]) -> bool:
    return any(
        item.get("event") == "product-loaded"
        and "nonconsumable" in str(item.get("productType", "")).lower().replace("-", "")
        and bool(str(item.get("displayPrice", "")).strip())
        for item in events
    )


def purchase_pass(events: list[dict[str, Any]]) -> bool:
    if not events or not one_launch(events) or not iap_sandbox_only(events):
        return False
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
    return (
        absent is not None
        and product is not None
        and valid_product([events[product]])
        and started is not None
        and purchased is not None
        and finished is not None
        and current is not None
    )


def classify(action: str, events: list[dict[str, Any]]) -> tuple[str, str]:
    if not events or not one_launch(events) or not iap_sandbox_only(events):
        return "fail", "events are missing, cross-launch, or contain a non-Sandbox environment"
    if action in {"purchase", "repurchase"}:
        return ("pass", "Sandbox purchase sequence verified") if purchase_pass(events) else (
            "pending",
            "purchase sequence incomplete",
        )
    if action in {"relaunch", "replacement"}:
        passed = event_index(
            events,
            "transaction-verified",
            source="current_entitlement",
            environment="sandbox",
            entitlement=True,
        ) is not None
        return ("pass", "Sandbox entitlement restored on launch") if passed else (
            "fail",
            "Sandbox entitlement missing after launch",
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
        return ("pass", "Restore produced a verified Sandbox entitlement") if current is not None else (
            "pending",
            "click Restore Purchases while evidence capture is running",
        )
    if action == "cleared":
        absent = event_index(events, "entitlement-absent", source="current_entitlement")
        product = event_index(events, "product-loaded", after=absent if absent is not None else -1)
        passed = absent is not None and product is not None and valid_product([events[product]])
        return ("pass", "cleared history removed entitlement and product remains available") if passed else (
            "fail",
            "entitlement remains after claimed history clear",
        )
    raise RunnerError(f"unsupported action: {action}")


def user_identity() -> dict[str, Any]:
    uid = os.getuid()
    if os.geteuid() != uid:
        raise RunnerError("runner real and effective user IDs do not match")
    try:
        account = pwd.getpwuid(uid)
    except KeyError as error:
        raise RunnerError(f"no local account exists for UID {uid}") from error

    user = account.pw_name
    canonical_home = Path(account.pw_dir).resolve()
    runtime_home = Path.home().resolve()
    environment_home = Path(os.environ.get("HOME", str(runtime_home))).resolve()
    if runtime_home != canonical_home or environment_home != canonical_home:
        raise RunnerError(
            f"runner home mismatch for UID {uid}: account={canonical_home}, "
            f"runtime={runtime_home}, environment={environment_home}"
        )

    directory_record = run(
        [
            "/usr/bin/dscl",
            ".",
            "-read",
            f"/Users/{user}",
            "GeneratedUID",
            "NFSHomeDirectory",
            "UniqueID",
        ],
        check=False,
    )
    if directory_record.returncode != 0:
        raise RunnerError(f"could not read directory identity for {user}")
    values: dict[str, str] = {}
    for line in directory_record.stdout.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            values[key.strip()] = value.strip()
    generated_uid = values.get("GeneratedUID", "")
    if not generated_uid:
        raise RunnerError(f"could not read GeneratedUID for {user}")
    try:
        uuid.UUID(generated_uid)
    except ValueError as error:
        raise RunnerError(f"invalid GeneratedUID for {user}: {generated_uid!r}") from error
    if values.get("UniqueID") != str(uid):
        raise RunnerError(f"directory UniqueID does not match runner UID {uid}")
    if Path(values.get("NFSHomeDirectory", "")).resolve() != canonical_home:
        raise RunnerError(f"directory home does not match account home for {user}")
    return {
        "uid": uid,
        "gid": os.getgid(),
        "user": user,
        "home": str(canonical_home),
        "generatedUID": generated_uid.upper(),
    }


def tester_alias_attestation(export_id: str, supplied_alias: str | None) -> dict[str, str]:
    print("The tester alias is local continuity metadata; it does not sign in to Apple.")
    entered_alias = supplied_alias
    if entered_alias is None:
        entered_alias = getpass("Opaque tester alias (hidden; never enter an email or credential): ")
    normalized_alias = entered_alias.strip().casefold()
    if (
        re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", normalized_alias) is None
        or "@" in normalized_alias
        or normalized_alias.startswith(".")
        or normalized_alias.endswith(".")
    ):
        raise RunnerError(
            "tester alias must be 2-64 opaque ASCII letters/digits/._- and must not be an email"
        )
    digest = hashlib.sha256(f"{export_id}\0{normalized_alias}".encode("utf-8")).hexdigest()
    del entered_alias
    del normalized_alias
    return {
        "method": "opaque-tester-alias-sha256-v1",
        "digest": digest,
        "confirmedAt": now(),
    }


def file_record(path: Path, *, include_hash: bool = True) -> dict[str, Any]:
    if path.is_symlink():
        raise RunnerError(f"evidence path must not be a symbolic link: {path}")
    details = path.stat()
    record: dict[str, Any] = {
        "path": str(path.resolve()),
        "ownerUID": details.st_uid,
        "ownerGID": details.st_gid,
        "mode": f"{stat.S_IMODE(details.st_mode):04o}",
    }
    if include_hash:
        if not path.is_file():
            raise RunnerError(f"expected a regular file: {path}")
        record["sha256"] = sha256(path)
    return record


def write_owned_file(path: Path, content: str, uid: int) -> dict[str, Any]:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o644)
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    record = file_record(path)
    if record["ownerUID"] != uid:
        raise RunnerError(f"evidence file owner does not match runner UID {uid}: {path}")
    return record


def cleanup_replacement(app: Path, executable: Path | None, terminate_timeout: float) -> list[str]:
    errors: list[str] = []
    stopped = True
    if executable is not None:
        try:
            stop_app(executable, terminate_timeout)
        except (RunnerError, OSError) as error:
            errors.append(str(error))
            stopped = False
    try:
        unregister = run(
            [
                "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister",
                "-u",
                str(app),
            ],
            check=False,
        )
        if unregister.returncode != 0:
            errors.append(f"could not unregister replacement app: {app}")
        garbage_collect = run(
            [
                "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister",
                "-gc",
            ],
            check=False,
        )
        if garbage_collect.returncode != 0:
            errors.append("could not garbage-collect Launch Services after replacement")
    except OSError as error:
        errors.append(f"could not update Launch Services for replacement app: {error}")
    if stopped:
        try:
            shutil.rmtree(app)
        except FileNotFoundError:
            pass
        except OSError as error:
            errors.append(f"could not remove replacement app {app}: {error}")
    else:
        errors.append(f"replacement app was retained because its exact process is still running: {app}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        nargs="?",
        choices=["purchase", "relaunch", "restore", "replacement", "cleared", "repurchase"],
        default="purchase",
    )
    parser.add_argument("--seconds", type=float)
    parser.add_argument(
        "--tester-alias",
        help="opaque local label such as TESTER-1; never pass an email, Apple Account, or credential",
    )
    parser.add_argument(
        "--history-cleared",
        action="store_true",
        help="attest that the exact Sandbox tester's purchase history was explicitly cleared",
    )
    args = parser.parse_args()
    if args.action == "cleared" and not args.history_cleared:
        raise RunnerError("the cleared action requires --history-cleared after clearing the exact Sandbox tester")
    if args.action != "cleared" and args.history_cleared:
        raise RunnerError("--history-cleared is valid only with the cleared action")

    runner_path = Path(__file__).resolve()
    root = runner_path.parent
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RunnerError(f"portable package manifest is missing or is a symbolic link: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if type(manifest.get("schemaVersion")) is not int or manifest["schemaVersion"] != 2:
        raise RunnerError(f"unsupported portable package schema: {manifest.get('schemaVersion')!r}")
    required_manifest_keys = {
        "exportID",
        "exporterIdentity",
        "artifacts",
        "sourceFingerprint",
        "appRelativePath",
        "bundleID",
        "teamID",
        "version",
        "build",
        "productID",
        "productType",
        "cdhash",
        "runnerTimeouts",
        "xcodeContainerKind",
    }
    missing_manifest_keys = required_manifest_keys - set(manifest)
    if missing_manifest_keys:
        raise RunnerError(f"portable package manifest is missing keys: {sorted(missing_manifest_keys)}")
    parse_uuid(manifest["exportID"], "exportID")
    if manifest["productType"] != "non-consumable":
        raise RunnerError(f"unsupported product type in portable package: {manifest['productType']!r}")
    if manifest["xcodeContainerKind"] not in {"project", "workspace"}:
        raise RunnerError("portable package Xcode container kind is invalid")
    runner_timeouts = manifest["runnerTimeouts"]
    if not isinstance(runner_timeouts, dict):
        raise RunnerError("portable package runnerTimeouts is invalid")
    required_timeouts = {"capture", "launch", "terminate", "logShutdown"}
    if set(runner_timeouts) != required_timeouts:
        raise RunnerError(f"portable package runnerTimeouts must contain {sorted(required_timeouts)}")
    for key, value in runner_timeouts.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 3600:
            raise RunnerError(f"portable package timeout {key} is invalid")
    capture_seconds = args.seconds if args.seconds is not None else float(runner_timeouts["capture"])
    if not 1 <= capture_seconds <= 3600:
        raise RunnerError("--seconds must be between 1 and 3600")
    xcode_configuration = (
        Path.home()
        / "Library/Caches/com.apple.storekitagent/Octane"
        / manifest["bundleID"]
        / "Configuration.storekit"
    )
    if xcode_configuration.is_file():
        raise RunnerError(
            "Apple Sandbox is blocked by an Xcode StoreKit configuration for this Bundle ID: "
            f"{xcode_configuration}"
        )
    source_app = (root / manifest["appRelativePath"]).resolve()
    if source_app.parent != root or not source_app.is_dir():
        raise RunnerError(f"manifest app path is outside the portable package: {source_app}")

    runner_account = user_identity()
    package_record = file_record(root, include_hash=False)
    runner_record = file_record(runner_path)
    manifest_record = file_record(manifest_path)
    source_app_record = file_record(source_app, include_hash=False)
    package_input_owners = {
        int(package_record["ownerUID"]),
        int(runner_record["ownerUID"]),
        int(manifest_record["ownerUID"]),
        int(source_app_record["ownerUID"]),
    }
    if len(package_input_owners) != 1:
        raise RunnerError("portable package, runner, manifest, and app ownership are inconsistent")
    package_owner_uid = next(iter(package_input_owners))
    exporter_identity = manifest["exporterIdentity"]
    if not isinstance(exporter_identity, dict) or type(exporter_identity.get("uid")) is not int:
        raise RunnerError("manifest exporterIdentity is invalid")
    if exporter_identity["uid"] != package_owner_uid:
        raise RunnerError(
            f"manifest exporter UID {exporter_identity['uid']} does not own package UID {package_owner_uid}"
        )
    exporter_generated_uid = str(exporter_identity.get("generatedUID", ""))
    try:
        uuid.UUID(exporter_generated_uid)
    except ValueError as error:
        raise RunnerError(f"manifest exporter GeneratedUID is invalid: {exporter_generated_uid!r}") from error

    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, dict):
        raise RunnerError("manifest artifacts section is invalid")
    if runner_record["sha256"] != artifacts.get("runnerSHA256"):
        raise RunnerError("portable runner SHA256 does not match the export manifest")
    source_values = info(source_app)
    source_executable = source_app / "Contents/MacOS" / source_values["executable"]
    if not source_executable.is_file():
        raise RunnerError(f"portable app executable is missing: {source_executable}")
    if sha256(source_executable) != artifacts.get("appExecutableSHA256"):
        raise RunnerError("portable app executable SHA256 does not match the export manifest")

    tester_attestation = tester_alias_attestation(manifest["exportID"], args.tester_alias)
    attempt_id = str(uuid.uuid4())
    action_stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-{attempt_id[:8]}"
    attempt_path = root / f"attempt-{args.action}-{action_stamp}.json"
    raw_path = root / f"evidence-{args.action}-{action_stamp}.ndjson"
    output_path = root / f"evidence-{args.action}-{action_stamp}.json"
    checksum_path = root / f"checksums-{args.action}-{action_stamp}.json"
    completion_path = root / f"completion-{args.action}-{action_stamp}.json"
    attempt_payload = {
        "schemaVersion": 1,
        "attemptID": attempt_id,
        "action": args.action,
        "startedAt": now(),
        "exportID": manifest["exportID"],
        "manifestFile": manifest_path.name,
        "manifestSHA256": manifest_record["sha256"],
        "runnerIdentity": runner_account,
        "runnerSHA256": runner_record["sha256"],
        "testerAliasAttestation": tester_attestation,
        "packageOwnerUID": package_owner_uid,
        "historyClearedAttestation": args.action == "cleared" and args.history_cleared,
        "attemptFile": attempt_path.name,
        "rawLogFile": raw_path.name,
        "evidenceFile": output_path.name,
        "checksumFile": checksum_path.name,
        "completionFile": completion_path.name,
    }
    attempt_record = write_owned_file(
        attempt_path,
        json.dumps(attempt_payload, indent=2, sort_keys=True) + "\n",
        runner_account["uid"],
    )

    app = source_app
    replacement_app: Path | None = None
    executable: Path | None = None
    log_process: subprocess.Popen[str] | None = None
    status: str | None = None
    summary: str | None = None
    raw_record: dict[str, Any] | None = None
    evidence_record: dict[str, Any] | None = None
    checksum_record: dict[str, Any] | None = None
    primary_error: BaseException | None = None
    cleanup_errors: list[str] = []
    try:
        if args.action == "replacement":
            replacement_app = root / f"{app.stem}-Replacement-{uuid.uuid4().hex[:8]}.app"
            run(["/usr/bin/ditto", str(app), str(replacement_app)])
            app = replacement_app

        app_identity = identity(app, manifest)
        current_executable = (app / "Contents/MacOS" / app_identity["executable"]).resolve()
        executable = current_executable
        stop_app(current_executable, float(runner_timeouts["terminate"]))
        nonce = uuid.uuid4().hex
        parse_uuid(nonce, "session nonce")
        log_process = start_log(manifest["bundleID"])
        time.sleep(0.2)
        launch_arguments = ["--iap-evidence-session", nonce]
        if args.action in {"purchase", "repurchase"}:
            launch_arguments.append("--iap-evidence-auto-purchase")
        run(["/usr/bin/open", "-F", "-n", str(app), "--args", *launch_arguments])
        deadline = time.monotonic() + float(runner_timeouts["launch"])
        pid = None
        while time.monotonic() < deadline and pid is None:
            pid = running_pid(current_executable)
            time.sleep(0.1)
        if pid is None:
            raise RunnerError("exact Sandbox app did not launch")
        print(f"PID {pid}; perform action '{args.action}' now. Capturing for {capture_seconds:g}s.")
        output = finish_log(log_process, capture_seconds, float(runner_timeouts["logShutdown"]))

        raw_record = write_owned_file(raw_path, output, runner_account["uid"])
        events = parse_events(output, nonce, pid, current_executable, manifest)
        status, summary = classify(args.action, events)

        evidence = {
            "schemaVersion": 1,
            "attemptID": attempt_id,
            "attemptFile": attempt_path.name,
            "attemptSHA256": attempt_record["sha256"],
            "completionFile": completion_path.name,
            "action": args.action,
            "status": status,
            "summary": summary,
            "createdAt": now(),
            "runnerIdentity": runner_account,
            "runnerUser": runner_account["user"],
            "exportID": manifest["exportID"],
            "exporterIdentity": exporter_identity,
            "nonce": nonce,
            "pid": pid,
            "manifestSHA256": manifest_record["sha256"],
            "runnerSHA256": runner_record["sha256"],
            "testerAliasAttestation": tester_attestation,
            "appIdentity": app_identity,
            "appPath": str(app),
            "packageOwnerUID": package_owner_uid,
            "rawLog": raw_path.name,
            "rawLogSHA256": raw_record["sha256"],
            "rawLogOwnerUID": raw_record["ownerUID"],
            "historyClearedAttestation": args.action == "cleared" and args.history_cleared,
            "checksumFile": checksum_path.name,
            "inputFiles": {
                "package": package_record,
                "runner": runner_record,
                "manifest": manifest_record,
                "sourceApp": source_app_record,
            },
            "events": events,
        }
        evidence_record = write_owned_file(
            output_path,
            json.dumps(evidence, indent=2, sort_keys=True) + "\n",
            runner_account["uid"],
        )
        checksum_payload = {
            "schemaVersion": 1,
            "attemptID": attempt_id,
            "attemptFile": attempt_path.name,
            "attemptSHA256": attempt_record["sha256"],
            "completionFile": completion_path.name,
            "action": args.action,
            "createdAt": now(),
            "exportID": manifest["exportID"],
            "runnerUID": runner_account["uid"],
            "runnerGeneratedUID": runner_account["generatedUID"],
            "runnerHome": runner_account["home"],
            "historyClearedAttestation": args.action == "cleared" and args.history_cleared,
            "evidenceFile": output_path.name,
            "evidenceSHA256": evidence_record["sha256"],
            "evidenceOwnerUID": evidence_record["ownerUID"],
            "rawLogFile": raw_path.name,
            "rawLogSHA256": raw_record["sha256"],
            "rawLogOwnerUID": raw_record["ownerUID"],
        }
        checksum_record = write_owned_file(
            checksum_path,
            json.dumps(checksum_payload, indent=2, sort_keys=True) + "\n",
            runner_account["uid"],
        )
    except BaseException as error:
        primary_error = error
    finally:
        try:
            stop_log(log_process, float(runner_timeouts["logShutdown"]))
        except (OSError, subprocess.SubprocessError) as error:
            cleanup_errors.append(f"could not stop unified-log process: {error}")
        if replacement_app is not None:
            cleanup_errors.extend(
                cleanup_replacement(
                    replacement_app,
                    executable,
                    float(runner_timeouts["terminate"]),
                )
            )

    if primary_error is not None:
        for cleanup_error in cleanup_errors:
            print(f"cleanup warning: {cleanup_error}", file=sys.stderr)
        raise primary_error
    if cleanup_errors:
        raise RunnerError("replacement/log cleanup failed:\n" + "\n".join(cleanup_errors))
    if (
        status is None
        or summary is None
        or raw_record is None
        or evidence_record is None
        or checksum_record is None
    ):
        raise RunnerError("action artifacts are incomplete; completion was not written")

    completion_payload = {
        "schemaVersion": 1,
        "attemptID": attempt_id,
        "action": args.action,
        "status": status,
        "completedAt": now(),
        "exportID": manifest["exportID"],
        "runnerIdentity": runner_account,
        "testerAliasAttestation": tester_attestation,
        "cleanupSucceeded": True,
        "attemptFile": attempt_path.name,
        "attemptSHA256": attempt_record["sha256"],
        "evidenceFile": output_path.name,
        "evidenceSHA256": evidence_record["sha256"],
        "checksumFile": checksum_path.name,
        "checksumSHA256": checksum_record["sha256"],
        "rawLogFile": raw_path.name,
        "rawLogSHA256": raw_record["sha256"],
        "completionFile": completion_path.name,
    }
    completion_record = write_owned_file(
        completion_path,
        json.dumps(completion_payload, indent=2, sort_keys=True) + "\n",
        runner_account["uid"],
    )
    print(f"{status.upper()}: {summary}")
    print(f"Attempt: {attempt_path} ({attempt_record['sha256']})")
    print(f"Evidence: {output_path} ({evidence_record['sha256']})")
    print(f"Raw log: {raw_path} ({raw_record['sha256']})")
    print(f"Checksums: {checksum_path} ({checksum_record['sha256']})")
    print(f"Completion: {completion_path} ({completion_record['sha256']})")
    if status == "fail":
        raise SystemExit(1)
    if status != "pass":
        raise SystemExit(2)


if __name__ == "__main__":
    try:
        main()
    except (RunnerError, OSError, json.JSONDecodeError, plistlib.InvalidFileException) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
