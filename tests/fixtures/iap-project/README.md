# Generic IAP Selftest Fixture

This fixture contains only synthetic identifiers and paths. It exists so the
macOS CI job can run the IAP classifier selftest without signing an app,
contacting App Store Connect, or using an Apple Account.

Run from the repository root:

~~~sh
python3 \
  plugins/apple-native-development-skills/skills/app-store-sandbox-macos/scripts/iap_macos.py \
  --root tests/fixtures/iap-project \
  selftest
~~~

The fixture does not represent a passing Sandbox, TestFlight, or App Review
gate. Those require real macOS evidence and remain manual release checks.
