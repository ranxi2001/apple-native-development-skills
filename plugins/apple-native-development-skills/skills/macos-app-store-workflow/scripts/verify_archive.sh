#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: verify_archive.sh ARCHIVE BUNDLE_ID VERSION BUILD [DENIED_BASENAME ...]

Performs read-only Mac App Store archive checks. Additional denied basenames
are matched anywhere inside the archived app bundle.
EOF
}

if [[ $# -lt 4 ]]; then
  usage >&2
  exit 2
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "verify_archive.sh requires macOS." >&2
  exit 1
fi

ARCHIVE_PATH="$1"
EXPECTED_BUNDLE_ID="$2"
EXPECTED_VERSION="$3"
EXPECTED_BUILD="$4"
shift 4

ARCHIVE_INFO="$ARCHIVE_PATH/Info.plist"
if [[ ! -f "$ARCHIVE_INFO" ]]; then
  echo "Archive Info.plist not found: $ARCHIVE_INFO" >&2
  exit 1
fi

APPLICATION_PATH="$(/usr/libexec/PlistBuddy -c 'Print :ApplicationProperties:ApplicationPath' "$ARCHIVE_INFO")"
APP_PATH="$ARCHIVE_PATH/Products/$APPLICATION_PATH"
APP_INFO="$APP_PATH/Contents/Info.plist"

if [[ ! -f "$APP_INFO" ]]; then
  echo "Archived application Info.plist not found: $APP_INFO" >&2
  exit 1
fi

EXECUTABLE_NAME="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP_INFO")"
EXECUTABLE_PATH="$APP_PATH/Contents/MacOS/$EXECUTABLE_NAME"

if [[ ! -d "$APP_PATH" || ! -x "$EXECUTABLE_PATH" ]]; then
  echo "Archived application is incomplete: $APP_PATH" >&2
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

assert_equal "Bundle ID" "$EXPECTED_BUNDLE_ID" "$BUNDLE_ID"
assert_equal "Version" "$EXPECTED_VERSION" "$VERSION"
assert_equal "Build" "$EXPECTED_BUILD" "$BUILD"

/usr/bin/codesign --verify --deep --strict --verbose=4 "$APP_PATH"

ENTITLEMENTS_FILE="$(mktemp "${TMPDIR:-/tmp}/macos-archive-entitlements.XXXXXX.plist")"
trap 'unlink "$ENTITLEMENTS_FILE" 2>/dev/null || true' EXIT
/usr/bin/codesign -d --entitlements :- "$APP_PATH" >"$ENTITLEMENTS_FILE" 2>/dev/null

SANDBOX_VALUE="$(/usr/libexec/PlistBuddy -c 'Print :com.apple.security.app-sandbox' "$ENTITLEMENTS_FILE" 2>/dev/null || true)"
if [[ "$SANDBOX_VALUE" != "true" ]]; then
  echo "App Sandbox entitlement is missing or false." >&2
  exit 1
fi

if find "$APP_PATH" -type f -name '*.storekit' -print -quit | /usr/bin/grep -q .; then
  echo "A StoreKit test configuration is present in the Release app." >&2
  exit 1
fi

for denied_basename in "$@"; do
  if find "$APP_PATH" -type f -name "$denied_basename" -print -quit | /usr/bin/grep -q .; then
    echo "Denied Release resource found: $denied_basename" >&2
    exit 1
  fi
done

ARCHITECTURES="$(/usr/bin/lipo -archs "$EXECUTABLE_PATH")"
SIGNING_SUMMARY="$(/usr/bin/codesign -dv "$APP_PATH" 2>&1)"

if ! /usr/bin/grep -q 'flags=.*runtime' <<<"$SIGNING_SUMMARY"; then
  echo "Warning: Hardened Runtime flag was not found." >&2
fi

if ! find "$APP_PATH/Contents/Resources" -type f -name 'PrivacyInfo.xcprivacy' -print -quit | /usr/bin/grep -q .; then
  echo "Warning: PrivacyInfo.xcprivacy was not found; confirm whether the app requires one." >&2
fi

echo "Archive verified"
echo "  App: $APP_PATH"
echo "  Bundle ID: $BUNDLE_ID"
echo "  Version: $VERSION ($BUILD)"
echo "  Architectures: $ARCHITECTURES"
echo "  Sandbox: true"
