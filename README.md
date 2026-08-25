# Apple Native Development Skills

Reusable agent skills for Swift, SwiftUI, native macOS engineering, StoreKit,
and Mac App Store delivery.

This repository is a Git-backed Codex marketplace containing one plugin with
seven skills. The plugin has no MCP server, external account connection, or
telemetry. It operates on local project files and invokes local development
tools only when a selected skill calls for them.

> Status: **0.1 beta**. Swift, SwiftUI, native macOS, Mac App Store delivery,
> and macOS non-consumable IAP are covered. This release does not claim complete
> iOS, iPadOS, watchOS, tvOS, visionOS, subscription-lifecycle, or Developer ID
> distribution coverage.

## Skills

| Skill | Purpose | Provenance |
| --- | --- | --- |
| swift-concurrency | Diagnose data races, actors, Sendable, async/await, and Swift 6 migration | Vendored, MIT |
| swiftui-expert-skill | Review and refactor SwiftUI state, layout, navigation, performance, localization, and current APIs | Vendored, MIT |
| macos-signing-inspector | Inspect signatures, entitlements, hardened runtime, App Sandbox, and Gatekeeper | Vendored, MIT |
| macos-test-diagnoser | Run focused Xcode/SwiftPM tests and classify build, assertion, crash, fixture, and host-app failures | Vendored, MIT |
| screenshot | Capture full-screen, app, window, active-window, or region screenshots on macOS, Windows, and Linux | Vendored and generalized, Apache-2.0 |
| macos-app-store-workflow | Coordinate native macOS development, archive, TestFlight, and App Review evidence gates | Locally maintained, MIT |
| app-store-sandbox-macos | Run evidence-gated Xcode StoreKit, Apple Sandbox, TestFlight, and non-consumable lifecycle tests | Locally maintained beta, MIT |

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for pinned upstream
revisions and license details.

## Install In Codex

Codex plugins are installed from configured marketplaces. Add this Git
marketplace at a stable tag, install the plugin, then start a new session:

~~~sh
codex plugin marketplace add ranxi2001/apple-native-development-skills --ref v0.1.0
codex plugin add apple-native-development-skills@apple-native-development
~~~

Plugins are currently available in the Codex CLI and ChatGPT desktop app, but
not in the Codex IDE extension.

For local development:

~~~sh
codex plugin marketplace add /absolute/path/to/apple-native-development-skills
codex plugin add apple-native-development-skills@apple-native-development
~~~

OpenAI's current plugin overview is available in the
[official documentation](https://learn.chatgpt.com/docs/plugins).

## Use Individual Skills

Invoke a skill explicitly when useful:

~~~text
$swift-concurrency diagnose these Swift 6 isolation errors
$swiftui-expert-skill review this macOS settings view
$macos-signing-inspector inspect ./Build/MyApp.app
$macos-test-diagnoser diagnose this failing Xcode test result
$screenshot capture the active app window to a temporary file
$macos-app-store-workflow prepare this macOS app for TestFlight
$app-store-sandbox-macos run the next non-consumable IAP gate
~~~

Clients that support Agent Skills-compatible directories can copy an
individual folder from plugins/apple-native-development-skills/skills/ into
their own skills directory. Follow that client's current installation
documentation.

## Requirements

- macOS and full Xcode for Apple-only build, signing, StoreKit, TestFlight, and
  App Store workflows.
- Python 3 for deterministic helper scripts.
- Xcode Command Line Tools (including Swift) for macOS screenshot permission
  checks.
- PowerShell for the screenshot helper on Windows.
- Linux screenshot tooling as described by the screenshot skill.

The guidance skills can still inspect source and explain required commands from
other operating systems, but they must not pretend Apple-only tools ran there.

## StoreKit Safety Boundary

The IAP skill is intentionally strict:

- Xcode StoreKit automation uses a test-only Bundle ID.
- Apple Sandbox proof comes from verified IAP
  Transaction.environment == sandbox.
- A production Bundle ID with an active Xcode Octane configuration blocks the
  Sandbox gate.
- No account password, receipt, JWS, or transaction identifier belongs in
  committed evidence.
- Real Sandbox, signing, TestFlight, and App Review gates remain macOS/manual
  release checks; CI does not simulate success.

Start from the generic configuration and Swift instrumentation templates inside
plugins/apple-native-development-skills/skills/app-store-sandbox-macos/assets/.

## Development

~~~sh
python3 scripts/validate_repo.py
python3 scripts/check_python_syntax.py
python3 scripts/test_screenshot.py
find plugins -name '*.sh' -exec bash -n {} \;
~~~

Runtime checks that require macOS are also run in GitHub Actions. See
[CONTRIBUTING.md](CONTRIBUTING.md) before changing vendored content or evidence
schemas.

## License

Original repository content is licensed under MIT. Vendored components retain
their own MIT or Apache-2.0 license files and notices.

This is an independent community project and is not affiliated with or endorsed
by Apple Inc. or OpenAI.
