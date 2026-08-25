# StoreKit Evidence Instrumentation

Use [the logger asset](../assets/StoreKitEvidenceLogger.swift) as a starting
point and add it to the macOS app target. The logger is silent unless the app
is launched with `--iap-evidence-session NONCE`; normal customer launches do
not write evidence or automate a purchase.

## Required Call Sites

Instrument the same StoreKit path used by the shipping app:

| App behavior | Logger call |
| --- | --- |
| Product request returns the configured product | `productLoaded(_:)` |
| Initial entitlement scan finds a verified transaction | `verified(_:source: "current_entitlement")` |
| Initial entitlement scan finds no matching transaction | `entitlementAbsent(productID:)` |
| Purchase button starts `Product.purchase()` | `purchaseStarted(productID:)` |
| Purchase returns a verified transaction | `verified(_:source: "purchase")` |
| Immediately after `Transaction.finish()` | `transactionFinished(_:source: "purchase")` |
| Restore starts and finishes `AppStore.sync()` | `restoreStarted(productID:)`, then `restoreCompleted(productID:)` |
| Transaction update is verified and finished | use source `"update"` for `verified` and `transactionFinished` |
| StoreKit operation throws or returns unverified data | `failure(source:productID:error:)` |
| Store preparation begins | `await recordAppTransaction(productID:)` |

After `AppStore.sync()`, rescan `Transaction.currentEntitlements` so the logger
emits a fresh current-entitlement event. The purchase and update paths must
verify transactions before granting access, and must finish only the verified
transaction.

## Optional Runner Automation

The portable runner launches purchase and repurchase actions with
`--iap-evidence-auto-purchase`. If `automatesPurchase` is true after product
loading and the entitlement is absent, invoke the same purchase method as the
real purchase button exactly once. Keep this branch behind the logger property;
do not persist it as product state.

## Privacy Boundary

Do not add account identifiers, emails, tester aliases, transaction IDs,
original transaction IDs, JWS payloads, receipts, app-account tokens,
credentials, or user-entered text. The CLI accepts only the schema documented
in [evidence.md](evidence.md) and binds every event to the process, nonce,
Bundle ID, product, version/build, and unified-log origin.
