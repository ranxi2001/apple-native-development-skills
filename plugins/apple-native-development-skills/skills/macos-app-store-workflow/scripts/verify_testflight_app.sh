#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: verify_testflight_app.sh APP BUNDLE_ID VERSION BUILD TEAM_ID

Verifies that APP is the exact running macOS TestFlight candidate, not a local
development, archive, dist, Trash, or mounted-DMG copy.

Exit status 0 is reserved for the legacy TestFlight Beta Distribution chain.
Exit status 3 means modern Apple signing has static corroboration only. Use the
macOS IAP CLI to launch and verify the exact process.
EOF
}

if [[ $# -ne 5 ]]; then
  usage >&2
  exit 2
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "verify_testflight_app.sh requires macOS." >&2
  exit 1
fi

APP_PATH="$1"
EXPECTED_BUNDLE_ID="$2"
EXPECTED_VERSION="$3"
EXPECTED_BUILD="$4"
EXPECTED_TEAM_ID="$5"
PENDING_EXIT_CODE=3

if [[ ! "$EXPECTED_BUNDLE_ID" =~ ^[A-Za-z0-9.-]+$ ]] \
  || [[ ! "$EXPECTED_VERSION" =~ ^[A-Za-z0-9.-]+$ ]] \
  || [[ ! "$EXPECTED_BUILD" =~ ^[A-Za-z0-9.-]+$ ]]; then
  echo "Bundle ID, version, or build contains unsupported characters." >&2
  exit 2
fi

TEMPORARY_FILES=("")
cleanup() {
  for temporary_file in "${TEMPORARY_FILES[@]}"; do
    [[ -n "$temporary_file" ]] || continue
    unlink "$temporary_file" 2>/dev/null || true
  done
}
trap cleanup EXIT

if [[ ! -d "$APP_PATH" ]]; then
  echo "Application not found: $APP_PATH" >&2
  exit 1
fi

APP_PATH="$(cd "$APP_PATH" && pwd -P)"
case "$APP_PATH" in
  *'/DerivedData/'*|*'/.build/'*|*'.xcarchive/'*|*'/dist/'*|*'/.Trash/'*|/Volumes/*)
    echo "Refusing local or mounted candidate path: $APP_PATH" >&2
    exit 1
    ;;
esac

APP_INFO="$APP_PATH/Contents/Info.plist"
if [[ ! -f "$APP_INFO" ]]; then
  echo "Application Info.plist not found: $APP_INFO" >&2
  exit 1
fi

read_plist() {
  /usr/libexec/PlistBuddy -c "Print :$1" "$APP_INFO"
}

assert_equal() {
  local label="$1"
  local expected="$2"
  local actual="$3"
  if [[ "$actual" != "$expected" ]]; then
    echo "$label mismatch: expected '$expected', got '$actual'" >&2
    exit 1
  fi
}

BUNDLE_ID="$(read_plist CFBundleIdentifier)"
VERSION="$(read_plist CFBundleShortVersionString)"
BUILD="$(read_plist CFBundleVersion)"
EXECUTABLE_NAME="$(read_plist CFBundleExecutable)"
EXECUTABLE_PATH="$APP_PATH/Contents/MacOS/$EXECUTABLE_NAME"

assert_equal "Bundle ID" "$EXPECTED_BUNDLE_ID" "$BUNDLE_ID"
assert_equal "Version" "$EXPECTED_VERSION" "$VERSION"
assert_equal "Build" "$EXPECTED_BUILD" "$BUILD"

if [[ ! -x "$EXECUTABLE_PATH" ]]; then
  echo "Application executable is missing: $EXECUTABLE_PATH" >&2
  exit 1
fi

/usr/bin/codesign --verify --deep --strict --verbose=4 "$APP_PATH"
SIGNING_SUMMARY="$(/usr/bin/codesign -dvvv "$APP_PATH" 2>&1)"

SIGNATURE_KIND=""
if /usr/bin/grep -Fq 'Authority=TestFlight Beta Distribution' <<<"$SIGNING_SUMMARY"; then
  SIGNATURE_KIND="TestFlight Beta Distribution"
elif /usr/bin/grep -Fq 'Authority=Apple Mac OS Application Signing' <<<"$SIGNING_SUMMARY"; then
  SIGNATURE_KIND="Apple Mac OS Application Signing"
else
  echo "App does not have a recognized Apple TestFlight re-signing chain." >&2
  exit 1
fi

TEAM_ID="$(/usr/bin/sed -n 's/^TeamIdentifier=//p' <<<"$SIGNING_SUMMARY" | /usr/bin/head -n 1)"
assert_equal "Team ID" "$EXPECTED_TEAM_ID" "$TEAM_ID"

RECEIPT_PATH="$APP_PATH/Contents/_MASReceipt/receipt"
if [[ ! -f "$RECEIPT_PATH" ]]; then
  echo "TestFlight/App Store receipt is missing: $RECEIPT_PATH" >&2
  exit 1
fi

if find "$APP_PATH" -type f -name '*.storekit' -print -quit | /usr/bin/grep -q .; then
  echo "A local StoreKit configuration is embedded in the candidate." >&2
  exit 1
fi

if [[ "$SIGNATURE_KIND" == "Apple Mac OS Application Signing" ]]; then
  SPCTL_SUMMARY="$(/usr/sbin/spctl -a -vvv -t execute "$APP_PATH" 2>&1)"
  if ! /usr/bin/grep -Fq 'source=Mac App Store' <<<"$SPCTL_SUMMARY"; then
    echo "Apple-re-signed app did not validate as Mac App Store distribution." >&2
    echo "$SPCTL_SUMMARY" >&2
    exit 1
  fi

  METADATA_FILE="$(mktemp "${TMPDIR:-/tmp}/testflight-appstore-metadata.XXXXXX.plist")"
  TEMPORARY_FILES+=("$METADATA_FILE")
  if ! /usr/bin/xattr -px com.apple.appstore.metadata "$APP_PATH" \
      | /usr/bin/xxd -r -p >"$METADATA_FILE"; then
    echo "App Store metadata xattr is missing or invalid." >&2
    exit 1
  fi

  METADATA_BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :iTunesMetadata:softwareVersionBundleId' "$METADATA_FILE")"
  METADATA_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :iTunesMetadata:bundleShortVersionString' "$METADATA_FILE")"
  METADATA_BUILD="$(/usr/libexec/PlistBuddy -c 'Print :iTunesMetadata:bundleVersion' "$METADATA_FILE")"
  METADATA_APP_ID="$(/usr/libexec/PlistBuddy -c 'Print :iTunesMetadata:itemId' "$METADATA_FILE")"
  assert_equal "App Store metadata Bundle ID" "$EXPECTED_BUNDLE_ID" "$METADATA_BUNDLE_ID"
  assert_equal "App Store metadata version" "$EXPECTED_VERSION" "$METADATA_VERSION"
  assert_equal "App Store metadata build" "$EXPECTED_BUILD" "$METADATA_BUILD"

  TESTFLIGHT_DATABASE="$HOME/Library/Containers/com.apple.TestFlight/Data/Library/Application Support/TestFlight/TestFlight.sqlite"
  if [[ ! -f "$TESTFLIGHT_DATABASE" ]]; then
    echo "TestFlight database is unavailable for tester-build corroboration." >&2
    exit 1
  fi
  DATABASE_ROW="$(/usr/bin/sqlite3 -separator '|' "$TESTFLIGHT_DATABASE" \
    "PRAGMA query_only=ON; SELECT a.ZAPPID,a.ZISTESTER,b.ZBUNDLEID,b.ZSHORTVERSION,b.ZBUNDLEVERSION FROM ZTFAPPMODEL a JOIN ZTFAPPBUNDLEMODEL b ON b.ZAPP=a.Z_PK WHERE b.ZBUNDLEID='$EXPECTED_BUNDLE_ID' LIMIT 1;")"
  IFS='|' read -r DATABASE_APP_ID DATABASE_IS_TESTER DATABASE_BUNDLE_ID DATABASE_VERSION DATABASE_BUILD <<<"$DATABASE_ROW"
  assert_equal "TestFlight database App ID" "$METADATA_APP_ID" "$DATABASE_APP_ID"
  assert_equal "TestFlight tester flag" "1" "$DATABASE_IS_TESTER"
  assert_equal "TestFlight database Bundle ID" "$EXPECTED_BUNDLE_ID" "$DATABASE_BUNDLE_ID"
  assert_equal "TestFlight database version" "$EXPECTED_VERSION" "$DATABASE_VERSION"
  assert_equal "TestFlight database build" "$EXPECTED_BUILD" "$DATABASE_BUILD"

  echo "PENDING: Apple Mac OS Application Signing is shared by TestFlight and production Mac App Store apps." >&2
  echo "Matching spctl, App Store metadata, receipt, and TestFlight database records are corroboration only." >&2
  echo "This static-only branch has not established Launch Services or running-PID identity." >&2
  echo "Launch and collect exact-process evidence with the sibling app-store-sandbox-macos skill's bundled CLI:" >&2
  echo "  python3 <app-store-sandbox-macos-skill>/scripts/iap_macos.py 3 verify --seconds 120" >&2
  echo "If that session remains pending, keep it running and use:" >&2
  echo "  python3 <app-store-sandbox-macos-skill>/scripts/iap_macos.py 3 monitor --seconds 120" >&2
  exit "$PENDING_EXIT_CODE"
fi

LSREGISTER='/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister'
REGISTRY_DUMP="$(mktemp "${TMPDIR:-/tmp}/testflight-lsregister.XXXXXX")"
REGISTERED_APPS="$(mktemp "${TMPDIR:-/tmp}/testflight-registered-apps.XXXXXX")"
TEMPORARY_FILES+=("$REGISTRY_DUMP" "$REGISTERED_APPS")

"$LSREGISTER" -dump >"$REGISTRY_DUMP" 2>/dev/null
/usr/bin/awk -v expected="$BUNDLE_ID" '
  function emit() {
    if (identifier == expected && path ~ /\.app$/) print path
  }
  /^-+$/ {
    emit()
    path = ""
    identifier = ""
    next
  }
  /^[[:space:]]*path:/ {
    line = $0
    sub(/^[[:space:]]*path:[[:space:]]*/, "", line)
    sub(/[[:space:]]+\(0x[0-9a-fA-F]+\).*$/, "", line)
    path = line
  }
  /^[[:space:]]*identifier:/ {
    line = $0
    sub(/^[[:space:]]*identifier:[[:space:]]*/, "", line)
    identifier = line
  }
  END { emit() }
' "$REGISTRY_DUMP" | /usr/bin/sort -u >"$REGISTERED_APPS"

CONFLICTS=""
while IFS= read -r registered_app; do
  [[ -n "$registered_app" ]] || continue
  if [[ "$registered_app" != "$APP_PATH" ]]; then
    CONFLICTS+="$registered_app"$'\n'
  fi
done <"$REGISTERED_APPS"

if [[ -n "$CONFLICTS" ]]; then
  echo "Launch Services has other apps registered for $BUNDLE_ID:" >&2
  /usr/bin/printf '%s' "$CONFLICTS" >&2
  echo "Unregister every exact conflicting path, run lsregister -gc, and retry." >&2
  exit 1
fi

RUNNING_PIDS="$(/bin/ps -axo pid=,command= | /usr/bin/awk -v executable="$EXECUTABLE_PATH" '
  {
    line = $0
    sub(/^[[:space:]]*/, "", line)
    split(line, fields, /[[:space:]]+/)
    pid = fields[1]
    sub(/^[^[:space:]]+[[:space:]]+/, "", line)
    if (line == executable || index(line, executable " ") == 1) print pid
  }
')"
if [[ -z "$RUNNING_PIDS" ]]; then
  echo "The verified TestFlight candidate is not currently running: $EXECUTABLE_PATH" >&2
  exit 1
fi

echo "TestFlight candidate verified"
echo "  App: $APP_PATH"
echo "  Executable: $EXECUTABLE_PATH"
echo "  Running PID(s): $(tr '\n' ' ' <<<"$RUNNING_PIDS" | /usr/bin/sed 's/[[:space:]]*$//')"
echo "  Bundle ID: $BUNDLE_ID"
echo "  Version: $VERSION ($BUILD)"
echo "  Team ID: $TEAM_ID"
echo "  Signature: $SIGNATURE_KIND"
echo "  Receipt: present"
echo "  Launch Services: no same-Bundle-ID conflict"
