# Mac App Store Release Gates

Read this reference when work touches Apple account setup, App Store Connect,
archives, uploads, TestFlight, or review.

## Account And App Record

Before upload, confirm:

- Active Apple Developer Program membership and correct Team.
- Explicit Bundle ID registered in Certificates, Identifiers & Profiles.
- App Store Connect macOS app record with the exact Bundle ID.
- App name, primary language, SKU, and user access.
- Paid Apps Agreement, banking, and tax state before selling an IAP.

Create the App Store Connect app record before exporting with upload
destination. A successful authenticated request that returns zero apps for the
Bundle ID is a missing app record, not a certificate failure.

## In-App Purchase Ordering

For a non-consumable:

1. Create the product with its permanent Product ID.
2. Set availability, base price, regional overrides, tax category, family
   sharing decision, and at least one localization.
3. Upload a review screenshot showing the real in-app purchase UI and add useful
   review notes.
4. Add the item for review. The first item of each IAP type must be in the same
   draft submission as a new app version.

Use the base storefront for automatic Apple price equalization. A manually
overridden storefront will no longer receive automatic tax/exchange updates.

## Metadata And Screenshots

Keep a checked-in metadata draft for each localization:

- Subtitle, promotional text, description, keywords.
- Support and privacy URLs; marketing URL only when it is App Store-safe.
- Primary category aligned with `LSApplicationCategoryType`.
- Copyright as `YEAR Rights Holder`; App Store Connect adds the symbol.
- Privacy declaration, age rating, content rights, review contact/notes, and
  manual/automatic release choice.

Mac product and IAP review screenshots must be one of:

- `1280 x 800`
- `1440 x 900`
- `2560 x 1600`
- `2880 x 1800`

Use PNG or JPEG without alpha. An IAP promotional image is a different optional
asset with its own `1024 x 1024` requirement; do not confuse it with the review
screenshot.

## Archive Gate

Run focused tests, then the full suite. Archive a Release configuration:

```sh
xcodebuild archive \
  -project App.xcodeproj \
  -scheme App \
  -configuration Release \
  -destination 'generic/platform=macOS' \
  -archivePath /path/to/App.xcarchive \
  -allowProvisioningUpdates
```

Run the bundled verifier:

```sh
./scripts/verify_archive.sh \
  /path/to/App.xcarchive \
  com.example.app 1.0 42
```

Confirm the archive contains the intended architectures, Bundle ID,
version/build, Sandbox entitlements, usage descriptions, privacy manifest when
required, icon/resources, and no `.storekit`, mock, key, DMG, or update assets.

## Upload Gate

Use an ignored ExportOptions plist with values appropriate to the account:

```xml
<key>method</key><string>app-store-connect</string>
<key>destination</key><string>upload</string>
<key>signingStyle</key><string>automatic</string>
<key>teamID</key><string>TEAM_ID</string>
<key>manageAppVersionAndBuildNumber</key><false/>
```

Upload:

```sh
xcodebuild -exportArchive \
  -archivePath /path/to/App.xcarchive \
  -exportPath /path/to/upload-output \
  -exportOptionsPlist /path/to/ExportOptions.plist \
  -allowProvisioningUpdates
```

The archive may initially be Apple Development signed. During export, Xcode can
create managed Apple Distribution, Mac Installer Distribution, and Mac App
Store profiles and remotely sign the upload. Those managed identities may not
appear in the local keychain. Verify the distribution logs and final upload
result instead of assuming failure from `security find-identity` alone.

`Upload succeeded` means Apple accepted the package and started processing. It
does not mean the build is selectable, TestFlight-tested, or in review.

## TestFlight Gate

Before behavior testing, unregister conflicting local copies and install the
candidate through TestFlight. Do not trust the TestFlight **Open** button alone:
Launch Services may route it to another registered app with the same Bundle ID.
Run the bundled identity verifier against the running app:

```sh
./scripts/verify_testflight_app.sh \
  /Applications/App.app com.example.app 1.0 42 TEAM_ID
```

Exit status `0` proves the running executable path, legacy `TestFlight Beta
Distribution` identity, Team ID, Bundle ID, exact version/build, App Store
receipt, absence of `.storekit`, and clean Launch Services state. A modern macOS
candidate may use `Apple Mac OS Application Signing`, but production Mac App
Store apps use the same chain. Even when `spctl`, App Store metadata, receipt,
and the TestFlight tester record all match, the verifier exits `3` and leaves the
candidate `pending`; this modern branch is static-only. Locate the sibling
`app-store-sandbox-macos` skill from the available-skills catalog, then, from
the app repository root, run its bundled `scripts/iap_macos.py` with `3 verify
--seconds 120`. If that session remains pending, keep it running and run the
same bundled CLI with `3 monitor --seconds 120` to collect fresh nonce/PID-bound
`AppTransaction.environment == .sandbox`. Then verify:

- Version/build displayed by TestFlight and the app.
- Every declared protected capability's first-use and denied-state paths.
- At least one representative end-to-end workflow for the product's core value.
- Persisted state, relaunch, update/replacement, and interruption recovery where
  those behaviors are part of the product.
- Supported localizations, navigation, and state feedback relevant to that
  workflow.
- Real App Store product ID, type, localized price, purchase, entitlement update,
  relaunch persistence, and Restore Purchases.
- No website license key, external purchase, DMG update, or test UI.

Use pure automated tests for any quota, trial, or time boundary, then confirm
the TestFlight UI communicates the same product policy.

## Review Gate

Before final submission:

- Select the latest tested build, not an earlier processed build.
- Put the app version and first IAP in the same draft.
- Confirm all required fields, screenshots, category, copyright, privacy, age
  rating, content rights, agreements, review contact, notes, and release mode.
- Review the draft item list and build number one final time.

Only then click Submit for Review. Record the submission status separately from
the build upload and TestFlight status.
