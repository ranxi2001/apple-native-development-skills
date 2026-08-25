# Failure Patterns

Use this table to classify evidence before changing code or account state.

| Symptom | Likely cause | Best proof | Minimum correction |
| --- | --- | --- | --- |
| Permission prompts after every reinstall | Ad-hoc/changing signature or Bundle ID | Compare `codesign -dvvv` and designated requirements across builds | Use one Apple Development identity, Team, and Bundle ID from the first tested install |
| A protected capability opens Settings on first use or reports denied | `.notDetermined` treated like `.denied`, or its usage description/entitlement is missing | Log that capability's authorization status and inspect Info.plist/entitlements | Request through its public API on the user action; open Settings only after denial |
| One protected capability works while another fails | Separate permission domains were conflated | Inspect each relevant TCC status, usage description, and entitlement independently | Configure and request only the failing declared capability |
| A persisted user-selected resource fails after restart | A plain path was stored instead of durable sandbox authorization | Relaunch and resolve the persisted authorization | When this workflow exists, persist and resolve a security-scoped bookmark and balance scoped access |
| `missingApp(bundleId:)` during export | App Store Connect record does not exist | Distribution log shows app query 200 with an empty list | Create the macOS app record, then retry the same archive |
| Only Apple Development appears in Keychain | Managed distribution signing is remote | Provisioning/distribution log names managed certificates and upload succeeds | Do not create duplicate local certs; use automatic export evidence |
| Xcode cannot find a Store profile | App record/profile not yet created | Provisioning log and Developer portal | Allow provisioning repair after the app record exists |
| Product request returns no item | IAP missing metadata/availability or propagation delay | StoreKit log, exact Product ID, App Store Connect state | Complete product metadata and wait up to the documented propagation window |
| Local StoreKit works but TestFlight does not | `.storekit` simulation mistaken for App Store state | Use an identity-verified TestFlight build, or a development scheme with StoreKit configuration `None`, and inspect the verified transaction environment | Require `.sandbox`, then validate the real product, price, transaction, and entitlement |
| TestFlight **Open** launches an Xcode, archive, or `dist` build | Launch Services registered another local app with the same Bundle ID | Inspect the running executable path, `codesign -dvvv`, `_MASReceipt`, and exact version/build | Stop the app, unregister verified local copies, eject obsolete DMGs, restart TestFlight, and install the candidate |
| Static TestFlight checks match an `Apple Mac OS Application Signing` app | Production Mac App Store and modern TestFlight installs can share the signing, metadata, receipt, and a retained tester DB row | Fresh nonce/PID-bound `AppTransaction.environment` from the exact running process | Treat verifier exit `3` as static-only pending; run Gate 3 verify/monitor with the sibling `app-store-sandbox-macos` skill's bundled CLI and require `.sandbox` |
| A Sandbox purchase completes without a login prompt | macOS reused an existing App Store authentication context | Read the verified transaction environment | Do not use the login prompt as evidence; distinguish `.xcode`, `.sandbox`, and `.production` from StoreKit |
| Deleted local builds still intercept app launches | Stale Launch Services registrations remain after files moved or deleted | Inspect `lsregister -dump` for the Bundle ID and stale paths | Unregister local `.app` paths before cleanup and garbage-collect invalid registrations |
| A Trash copy reappears after exact Launch Services unregister | The `.app` still exists and macOS discovers it again; TCC may block automated Trash changes | Confirm the exact registered Trash path still exists | Have the user empty or relocate that item, then rerun `lsregister -gc` and the identity verifier; do not reset Launch Services globally |
| `.storekit` appears in Release Resources | Test config added to app resources | Inspect archived `Contents/Resources` | Move it to the test target/scheme and upload a new build |
| Mac or IAP screenshot reports invalid dimensions | Marketing/IAP asset type or platform size confused | Inspect pixels and alpha with `sips` | Use an accepted Mac 16:10 size and flatten alpha |
| macOS sheet has blank top and clipped bottom | Automatic presentation sizing reserves safe area without fitting content | Screenshot plus sheet/content frame inspection | Apply `.presentationSizing(.fitted)` and explicit width/bounds |
| A SwiftUI app launches without its expected scene in automation | Direct executable launch or restoration bypassed the declared scene lifecycle | Compare process windows after binary launch and `open -F -n` | Launch the app bundle through Launch Services and validate its actual scene model |
| Build is uploaded but not selectable | App Store Connect is still processing | Upload log succeeded; build absent in UI | Wait for processing/email; do not upload the same build again |
| Production UI changed after upload | Submitted binary is stale | Compare commit/build time to upload log | Increment build, archive, upload, and select the replacement |
| Xcode cannot overwrite old Debug resources | Generated bundle is owned by another user/root | `ls -ldeO` on the DerivedData app | Use a fresh DerivedData path; do not mutate source or installed TestFlight app |

## Avoid False Fixes

- Do not reset all TCC state before proving signature stability.
- Do not add invented entitlements because a permission prompt is missing.
- Do not create or revoke certificates while automatic managed signing is
  succeeding.
- Do not treat an upload retry as a fix for processing delay.
- Do not submit an older build because the fixed build is still processing.
- Do not use a manually composed UI image when a real app state can be captured.
- Do not claim TestFlight acceptance from unit tests or local StoreKit alone.
- Do not infer TestFlight identity from its **Open** button, app name, icon, or
  Bundle ID; same-ID local builds can be selected by Launch Services.
- Do not infer Sandbox from a sign-in prompt or from a lack of one.
