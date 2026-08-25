# Four macOS IAP Gates

Run the skill CLI with `--root PROJECT_ROOT status` before selecting a gate. The project configuration
must describe an explicit macOS Xcode project, shared scheme, Bundle ID, Team ID,
version/build, non-consumable Product ID, `.storekit` test fixture, focused test
selector, test-only Bundle ID, TestFlight installation path, fingerprint
`source_paths`, architecture/destination, export root, and timeouts. Use
[the example configuration](../assets/iap-macos.example.json) as the schema.
The example uses `project`; a workspace-based app replaces that key with
`"workspace": "ExampleApp.xcworkspace"` and lists the workspace contents,
referenced project build files, and
`ExampleApp.xcworkspace/xcshareddata/xcschemes/ExampleApp.xcscheme` in
`source_paths`. `project` and `workspace` are mutually exclusive.

## Gate 1: Xcode StoreKit

Run:

```sh
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 1
```

The CLI must:

- Parse the `.storekit` file with a structured JSON parser.
- Require the exact Product ID and `NonConsumable` type.
- Override the host app with a test-only Bundle ID that differs from the App
  Store Bundle ID. Never initialize `SKTestSession` under the production ID.
- Refuse to run while any same-name app process is active; never terminate an
  unrelated production or TestFlight copy by process name.
- Run the configured tests with a unique DerivedData and `.xcresult` path.
- Fail on build error, timeout, zero tests, fewer than the configured minimum,
  skipped lifecycle tests, or any failure.
- Unregister generated test-host apps from Launch Services after the run.

Required tests cover product metadata, external non-consumable purchase,
verified `.xcode` current entitlement, StoreManager entitlement refresh, refund,
revocation evidence, and removal from current entitlements.

Gate 1 must not attach `.storekit` to the ordinary Run scheme. It uses
`SKTestSession` inside the test target so Xcode-local testing is explicit.

## Gate 2: Real Apple Sandbox

Commercial prerequisites must be explicitly confirmed active:

- Paid Apps Agreement
- payout bank account
- every required tax form
- Apple Developer Program membership and current agreements
- real App Store Connect product metadata, price, localization, and availability

Export a portable package:

```sh
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 2 export --commercial-active
```

The export is a Release-configuration app signed with Apple Development. It
must match Team/Bundle/version/build, enable App Sandbox, contain no `.storekit`,
and preserve its code signature after copying below the configured `export_root`.

Before export, fail if StoreKit's Octane cache contains a
`Configuration.storekit` for the App Store Bundle ID. Its presence means the
same macOS user will still receive Xcode-signed transactions even when the Run
scheme is `None`.

Apple's supported macOS path does not require a separate local user. In the
macOS user selected for testing, ensure the Run scheme StoreKit Configuration
is `None`, then run:

```sh
python3 /path/to/package/gate2_runner.py purchase --tester-alias TESTER-1
```

The runner accepts a non-sensitive opaque tester alias. This is manual
continuity metadata, not an Apple sign-in or proof of the system account. It
rejects email syntax and never collects an email, Apple Account, or password;
evidence contains only a digest salted by the export ID. Omit
`--tester-alias` to enter the opaque alias through hidden input.

While capture runs, open Pro and purchase with the Sandbox Apple Account. The
runner passes only with this ordered evidence from its exact nonce/PID:

- no current entitlement before purchase
- localized non-consumable product loaded
- purchase started from the app UI
- verified purchase transaction with `environment == Sandbox`
- that transaction finished
- verified current entitlement with `environment == Sandbox`

Import the resulting PASS file from the development user:

```sh
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 2 import --evidence /path/to/package/evidence-purchase-TIME.json
```

An `.xcode` transaction is a hard failure, even when the product and price came
from App Store Connect. First verify the exact executable and that the Run
scheme StoreKit Configuration is `None`. A clean macOS local user may be used as
optional isolation for diagnosis; it is not required by Apple.

On macOS, make the first purchase attempt from this development-signed app.
The Sandbox account entry then appears under **App Store > Settings**; sign in
there with the Sandbox Apple Account. A real first sign-in purchase sheet shows
`[Environment: Sandbox]`. Do not sign this tester into iCloud. The CLI still
requires the verified `.sandbox` transaction, because a prompt or its absence
is not proof.

## Gate 3: TestFlight

First remove or unregister conflicting local apps with the same Bundle ID. Do
not trust TestFlight's **Open** button alone. Then run:

```sh
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 3 cleanup-plan
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 3 unregister-local --confirm-unregister
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 3 verify
```

The first command is read-only. The second unregisters only reviewed exact
paths under the repository, current user's DerivedData/Trash, `/private/tmp`,
the configured export root, or mounted volumes; it does not delete apps or reset Launch
Services globally.

The identity gate requires:

- exact running executable path
- expected Team/Bundle/version/build/CDHash
- strict code-signature validation
- TestFlight legacy signature, or Apple Mac OS Application Signing plus
  `spctl source=Mac App Store`
- App Store metadata matching Bundle/version/build/App Store ID
- optional read-only TestFlight database corroboration when explicitly enabled
- App Store receipt
- no embedded `.storekit`
- no other Launch Services registration for the Bundle ID

Identity is not purchase proof. Modern Apple signing remains pending until the
same process emits verified `AppTransaction.environment == .sandbox`. An
instrumented candidate must also emit fresh
nonce/PID-bound product, verified `.sandbox` transaction, finish, current
entitlement, and restore events. Any candidate without the release-safe
evidence logger remains pending for behavior; upload the instrumentation under
a new build number.

## Gate 4: Non-Consumable Lifecycle

This is not a subscription renewal timetable. In the Gate 2 runner user, run
all actions against the same package and manually confirmed Sandbox tester:

1. `purchase`: fresh purchase becomes a verified Sandbox entitlement.
2. `relaunch`: a new process reads the verified current entitlement.
3. `restore`: `AppStore.sync()` completes and is followed by a verified current
   Sandbox entitlement.
4. `replacement`: a fresh copy of the signed app reads the same entitlement.
5. `cleared --history-cleared`: after the user explicitly clears this tester's Sandbox purchase
   history, a new process has no entitlement but still loads the product.
6. `repurchase`: the same tester can buy again and recreate the entitlement.

Import all PASS files:

```sh
python3 "$SKILL_DIR/scripts/iap_macos.py" --root "$PROJECT_ROOT" 4 import --package /path/to/package --same-sandbox-tester
```

The importer requires a completed attempt/evidence/checksum/cleanup-marker
chain, reparses every hashed raw log, and requires one runner
UID/GeneratedUID/home, one manifest, one CDHash, the exact Gate 2 purchase,
one manually supplied opaque tester-alias digest, strict action chronology, the current
source fingerprint, and the latest attempt/result for every action. Because
StoreKit does not expose the signed-in account identity, `--same-sandbox-tester`
is a final manual continuity attestation, not Apple authentication. The alias
must never contain an account identifier. Never combine evidence from different
builds, environments, or accounts.

Official references:

- [Testing In-App Purchases with sandbox](https://developer.apple.com/documentation/storekit/testing-in-app-purchases-with-sandbox)
- [Disable StoreKit Testing in Xcode](https://developer.apple.com/documentation/xcode/setting-up-storekit-testing-in-xcode)
