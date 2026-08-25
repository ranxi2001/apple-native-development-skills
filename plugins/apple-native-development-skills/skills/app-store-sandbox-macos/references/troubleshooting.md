# macOS IAP Troubleshooting

| Symptom | Classification | Minimum correction |
| --- | --- | --- |
| Product and price load, but verified purchase says `Xcode` | The observed transaction came from Xcode StoreKit | Stop Gate 2; verify the exact binary and Run scheme, then inspect `~/Library/Caches/com.apple.storekitagent/Octane/<BUNDLE_ID>/Configuration.storekit`. A clean local user is optional diagnostic isolation, not an Apple requirement |
| No product event | App Store Connect product or commercial account is unavailable | Confirm active agreement/bank/tax, exact Product ID, localization, price, availability, and propagation |
| No account prompt | Not environment evidence | Make one purchase attempt, then check **App Store > Settings** for the Sandbox account sign-in; continue only if a new verified transaction reports `.sandbox` |
| Runner asks for an opaque tester alias | Manual continuity metadata only | Enter a non-sensitive alias such as `TESTER-1`; never enter an email, Apple Account, or credential. It does not sign in or prove the system account, and only an export-salted digest is stored |
| TestFlight **Open** launches DerivedData/archive/dist | Launch Services same-Bundle-ID collision | Stop app, unregister exact local paths, run `lsregister -gc`, recheck, then install/open TestFlight |
| TestFlight candidate has `Apple Mac OS Application Signing` | Expected modern Apple re-signing, but static artifacts can also describe production | Keep identity pending until that exact process emits verified `AppTransaction.environment == .sandbox`, then separately require Sandbox IAP transactions |
| Receipt contains `Production` | Receipt string is not IAP environment | Ignore it for environment classification; require verified transaction `.sandbox` |
| Gate 1 reports zero tests | Selector/project generation mismatch | Regenerate project, inspect `.xcresult`, and fail the gate |
| Gate 1 purchase UI hangs | Interactive `Product.purchase()` used in automation | Use `SKTestSession.buyProduct` locally; reserve actual purchase UI for Gate 2 |
| Gate 1 creates `Octane/<App Store Bundle ID>/Configuration.storekit` | Local tests used the production Bundle ID | Treat Gate 1 as unsafe, switch it to the configured test-only Bundle ID, and block Gate 2 until the exact Xcode configuration is no longer active |
| Refund disappears from current entitlements but UI remains Pro | Live refund update not delivered in local test | Explicitly refresh/relaunch and assert revoked/absent entitlement; verify real relaunch in Gate 4 |
| Clear history does not remove Pro | Wrong Sandbox tester or cached account attribution | Do not delete container/receipt/cache; verify exact tester, allow propagation, and relaunch |
| Older PASS exists after a later runner crash | Latest attempt is incomplete | Do not import the old PASS; rerun the same action until its completion marker is written |
| Gate 3 has identity but no evidence events | Candidate predates release-safe evidence logger | Keep behavior pending and upload a new build; do not infer from system logs or UI |

## Cleanup

Gate 2 no longer exposes same-user preparation or broad cleanup commands.
Portable packages below the configured `export_root` are user-owned test artifacts; remove an exact
package only after its evidence has been imported and the user requests cleanup.

Before moving or deleting any `.app`, unregister its exact path from Launch
Services. Never globally reset Launch Services, delete archives, clear TCC, or
modify StoreKit caches to force a pass.
