# Apple Native Development Skills

[![CI](https://github.com/ranxi2001/apple-native-development-skills/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ranxi2001/apple-native-development-skills/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/ranxi2001/apple-native-development-skills?display_name=tag)](https://github.com/ranxi2001/apple-native-development-skills/releases/latest) [![Licenses](https://img.shields.io/badge/licenses-MIT%20%2B%20Apache--2.0-blue)](THIRD_PARTY_NOTICES.md)

**Seven reusable Codex skills for Swift concurrency, SwiftUI, native macOS
testing, signing, StoreKit, and Mac App Store delivery.**

> [!IMPORTANT]
> **Beta scope:** SwiftUI guidance covers iOS and macOS implementation work,
> while the end-to-end delivery workflow is focused on native macOS apps in
> the Mac App Store. StoreKit lifecycle testing currently covers macOS
> non-consumable purchases.

## Quick start

Install the marketplace at a stable release tag, install the plugin, then
start a new Codex session:

```sh
codex plugin marketplace add ranxi2001/apple-native-development-skills --ref v0.1.0
codex plugin add apple-native-development-skills@apple-native-development
```

Invoke a skill directly:

```text
$macos-test-diagnoser diagnose this failing Xcode test result
```

For Codex, install plugins through the CLI or ChatGPT desktop app. The Codex
IDE extension does not support plugins. See the
[official plugin documentation](https://learn.chatgpt.com/docs/plugins).

## Choose a skill

### Swift implementation

- [`$swift-concurrency`](plugins/apple-native-development-skills/skills/swift-concurrency/SKILL.md) - Diagnose actors, `Sendable`, `@MainActor`, tasks, data races, async/await migrations, and Swift 6 isolation errors.
- [`$swiftui-expert-skill`](plugins/apple-native-development-skills/skills/swiftui-expert-skill/SKILL.md) - Build or review iOS and macOS SwiftUI state, navigation, identity, accessibility, localization, animation, current APIs, and Instruments traces.

### macOS verification and evidence

- [`$macos-test-diagnoser`](plugins/apple-native-development-skills/skills/macos-test-diagnoser/SKILL.md) - Run the smallest useful Xcode or SwiftPM test scope and distinguish product regressions from build, fixture, entitlement, host-app, crash, and flake failures.
- [`$macos-signing-inspector`](plugins/apple-native-development-skills/skills/macos-signing-inspector/SKILL.md) - Inspect signatures, entitlements, App Sandbox, hardened runtime, Gatekeeper, and trust failures. Packaging and notarization submission are outside its scope.
- [`$screenshot`](plugins/apple-native-development-skills/skills/screenshot/SKILL.md) - Capture the desktop or a region on macOS, Windows, and Linux. App-name, window-title, and window-list selection are macOS-only.

### Mac App Store delivery

- [`$macos-app-store-workflow`](plugins/apple-native-development-skills/skills/macos-app-store-workflow/SKILL.md) - Coordinate signing, TCC, Sandbox permissions, tests, archives, uploads, exact TestFlight candidate checks, and App Review evidence.
- [`$app-store-sandbox-macos`](plugins/apple-native-development-skills/skills/app-store-sandbox-macos/SKILL.md) - Prove a native macOS non-consumable across Xcode StoreKit, Apple Sandbox, TestFlight, and entitlement lifecycle gates.

### Example prompts

```text
$swift-concurrency diagnose these Swift 6 isolation errors
$swiftui-expert-skill review this macOS settings view
$macos-signing-inspector inspect ./Build/MyApp.app
$macos-test-diagnoser diagnose this failing Xcode test result
$screenshot capture the active app window to a temporary file
$macos-app-store-workflow prepare this macOS app for TestFlight
$app-store-sandbox-macos run the next non-consumable IAP gate
```

## Release path

```mermaid
flowchart TB
    A[Swift and SwiftUI] --> B[Focused tests]
    B --> C[Signing and Sandbox]
    C --> D[Archive and upload]
    D --> E[TestFlight verification]
    E --> F[App Review]
    G[Screenshots and evidence] -.-> B
    G -.-> E
```

The skills are composable, not a single opaque release script. Use the
narrowest skill that owns the current failure, and move to the broader App
Store workflow only when work crosses multiple release boundaries.

## StoreKit without false positives

The IAP skill records separate evidence for Xcode, Apple Sandbox, TestFlight,
and lifecycle behavior. The gates are ordered: Gate 2 export requires a current
Gate 1 pass, while Gate 4 consumes the exact passing Gate 2 package and
purchase.

> [!WARNING]
> A purchase dialog, localized price, receipt path, signature, or private
> TestFlight database is not transaction-environment proof. Only a verified
> IAP `Transaction.environment` proves `.xcode`, `.sandbox`, or `.production`.

Start with the
[generic configuration](plugins/apple-native-development-skills/skills/app-store-sandbox-macos/assets/iap-macos.example.json)
and add the
[release-safe evidence logger](plugins/apple-native-development-skills/skills/app-store-sandbox-macos/assets/StoreKitEvidenceLogger.swift)
before preparing a TestFlight candidate.

<details>
<summary><strong>See the four evidence gates</strong></summary>

| Gate | Proof required |
| --- | --- |
| 1. Xcode StoreKit | Test-only Bundle ID, named `.xcresult`, verified `.xcode` transactions, refund, and entitlement removal. |
| 2. Apple Sandbox | Active commercial preflight, Apple Development identity, real localized product, ordinary Run scheme with StoreKit Configuration set to `None`, no active Xcode StoreKit configuration for the production bundle identifier, and verified `.sandbox` purchase, finish, and current entitlement. |
| 3. TestFlight | Exact Team, Bundle, version, build, CDHash, signature, receipt, and same-process Sandbox app and IAP transaction evidence from the installed candidate. |
| 4. Lifecycle | Exact Gate 2 package and tester continuity across purchase, relaunch, restore, replacement, expected entitlement removal after manual history clear, and repurchase. |

Read the complete [gate contract](plugins/apple-native-development-skills/skills/app-store-sandbox-macos/references/gates.md) before running real account tests.

</details>

## Requirements

| Task | Requirement |
| --- | --- |
| Build, archive, signing, StoreKit, TestFlight, Instruments | macOS with full Xcode |
| Deterministic helper scripts | Python 3 |
| macOS screenshot helper | Screen Recording permission; the bundled permission and window-discovery preflight additionally needs Xcode Command Line Tools, including Swift |
| Windows screenshot helper | Windows PowerShell; supports virtual desktop, region, active-window, and window-handle capture |
| Linux screenshot helper | Python 3 plus `scrot`, `gnome-screenshot`, or ImageMagick `import`; coordinate regions require `scrot` or `import` |
| Paid apps and real IAP gates | Active Apple Developer membership, app records, Paid Apps Agreement, banking, and required tax forms |

Guidance skills can inspect source and explain commands from other operating
systems, but they never claim an Apple-only tool or release gate ran there.

## Trust model

- The plugin bundles no MCP server, connector, hooks, external account
  connection, or telemetry.
- App Store Connect agreements, pricing, tester actions, uploads, and final
  review submission remain user-controlled decisions.
- Credentials, receipts, signed JWS payloads, transaction identifiers, and
  unredacted account data do not belong in committed evidence.
- The StoreKit CLI does not clear purchase history, delete containers or
  receipts, reset Launch Services globally, or turn synthetic CI into a
  claimed Sandbox pass.
- Gate results become stale when source, artifact, process, or evidence
  identity changes.

## Install and develop locally

<details>
<summary><strong>Install from a local checkout</strong></summary>

```sh
codex plugin marketplace add /absolute/path/to/apple-native-development-skills
codex plugin add apple-native-development-skills@apple-native-development
```

Start a new session after installing or updating the plugin.

</details>

<details>
<summary><strong>Use one skill without the plugin</strong></summary>

Clients that support Agent Skills-compatible directories can copy one folder
from [`plugins/apple-native-development-skills/skills/`](plugins/apple-native-development-skills/skills/)
into their own skills directory. Keep the skill's bundled scripts, references,
assets, and license together.

</details>

<details>
<summary><strong>Validate a checkout</strong></summary>

```sh
python3 scripts/validate_repo.py
python3 scripts/check_python_syntax.py
python3 scripts/test_screenshot.py
find plugins -name '*.sh' -exec bash -n {} \;
```

GitHub Actions repeats repository checks on Linux, macOS, and Windows. The
macOS job runs the generic IAP classifier selftest; it does not simulate a
real Apple Sandbox or TestFlight pass.

</details>

## Provenance and license

This package contains five pinned vendored components and two locally
maintained skills. Exact upstream commits, local modifications, and licenses
are recorded in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); integrity
hashes are pinned in [third-party-lock.json](third-party-lock.json).

Original repository content is licensed under [MIT](LICENSE). Vendored
components retain their own MIT or Apache-2.0 licenses.

See [CONTRIBUTING.md](CONTRIBUTING.md) before changing skills or evidence
schemas. Report security issues through the process in
[SECURITY.md](SECURITY.md).

---

Apple, Swift, SwiftUI, Xcode, StoreKit, macOS, and App Store are trademarks of
Apple Inc. This independent community project is not affiliated with or
endorsed by Apple Inc. or OpenAI.
