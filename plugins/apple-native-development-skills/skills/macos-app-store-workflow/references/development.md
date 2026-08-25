# Native macOS Development Gates

Read this reference for implementation and local validation work. Prefer the
project's established architecture and generators over replacing them.

## Identity Before Features

- Use an explicit reverse-DNS Bundle ID owned by the developer.
- Set `DEVELOPMENT_TEAM` and automatic signing in the project source of truth,
  not only in generated Xcode files.
- Treat Bundle ID + Team + signing chain as part of the permission contract.
  A change can make macOS treat the same visible app as a new requester.
- Use monotonically increasing integer build numbers from the first candidate.

For generated Xcode projects, edit the generator input and regenerate. Verify
that the checked-in project contains the same Bundle ID, Team, deployment
target, version, build, resources, and test targets.

## Signing And TCC

Use Apple Development signing before testing permissions. Confirm with:

```sh
security find-identity -p codesigning -v
codesign -dvvv --entitlements :- /path/to/App.app
codesign --verify --deep --strict --verbose=4 /path/to/App.app
```

Do not repeatedly reset TCC to work around an unstable signature. First prove
that consecutive builds have the same Team Identifier, Bundle ID, authority,
and designated requirement.

For every privacy-sensitive capability the product actually uses, verify the
matching usage description, entitlement where required, and public framework
API. Request access from the user action that needs it. A `.notDetermined`
status must use the system request path; only a denied or restricted status
should offer a System Settings recovery action. Keep unrelated capabilities out
of the target.

## Sandbox And File Persistence

- Enable App Sandbox for the App Store target.
- Add only entitlements required by code paths.
- If access to a user-selected file or directory must persist, store and resolve
  a security-scoped bookmark, balance scoped-resource access, and test relaunch
  and replacement-install behavior. Do not make persistent file access a gate
  for apps that do not expose that workflow.

## StoreKit Design

- Use stable product IDs and `Product.products(for:)` for localized products.
- Derive access from verified `Transaction.currentEntitlements`; listen to
  transaction updates and finish verified purchases.
- Keep free functionality available when product loading is offline.
- If the product has a free-tier, trial, quota, or time limit, keep the policy
  deterministic and injectable, then test immediately before, at, and after its
  boundary. Verified paid access must follow the product's declared policy.
- Store long-running StoreKit tasks and cancel them on deinit. Avoid unbounded
  work in unit tests.
- Put `.storekit` configuration files in the test target and scheme only.
  Inspect the Release bundle to prove they were not copied.

App Store Connect metadata can take time to reach the sandbox. Separate
"product request returned no product" from purchase, receipt, and entitlement
failures.

## SwiftUI macOS Details

- Keep identity and lifecycle behavior explicit for every scene the product
  declares. Test restoration and reopening according to the app's actual
  window model rather than assuming every app has the same scene structure.
- For compact macOS sheets whose content has a known ideal width, apply
  `.presentationSizing(.fitted)` and a fixed/min/max frame. Default presentation
  sizing can reserve a titlebar safe area without increasing the content height,
  producing top whitespace and clipped bottom controls.
- Use Buttons for commands, system symbols for familiar actions, and localized
  text that can grow without fixed-width clipping.

## Test Layers

1. Pure policies and formatting.
2. Declared-permission ordering and denied-state decisions with injected adapters.
3. Persistence adapters, including security-scoped access when the product uses it.
4. StoreKit product configuration and deterministic entitlement providers.
5. Focused Xcode tests, followed by the full suite with a named `.xcresult`.
6. Stable-signed hardware smoke tests for declared protected capabilities.
7. TestFlight for the App Store receipt, candidate workflows, final permission
   behavior, and StoreKit product/purchase/restore when applicable.

SwiftPM success alone does not prove the Xcode App target, resources, signing,
host-app tests, StoreKit configuration, or archive behavior.

## Screenshot Automation

- Prefer a tool-integrated browser screenshot for websites and an OS/app-native
  capture for desktop apps.
- A Debug-only app-native capture hook is acceptable when ordinary automation
  cannot capture the required state. Keep it excluded from Release.
- Launch app bundles through Launch Services (`open -F -n`) when direct binary
  execution does not create a SwiftUI WindowGroup.
- Verify pixel dimensions, alpha, text visibility, and actual product state.
