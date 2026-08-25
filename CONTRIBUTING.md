# Contributing

Contributions are welcome when they keep the skills focused, evidence-based,
and reusable across projects.

## Ground Rules

- Do not commit credentials, Apple Account identifiers, receipts, signed JWS
  payloads, transaction IDs, Team IDs, real Bundle IDs, provisioning profiles,
  certificates, DerivedData, xcresult bundles, or captured user evidence.
- Distinguish Apple requirements from local recommendations and optional
  isolation techniques.
- Keep destructive actions explicit, exact-path scoped, and recoverable where
  possible.
- Do not claim an Apple-only gate passed from Linux CI or synthetic evidence.
- Preserve user changes and avoid project-specific assumptions in shared
  helpers.

## Third-Party Updates

Update vendored skills in a dedicated pull request. Include:

1. Upstream repository and commit.
2. License verification.
3. A concise summary of local modifications.
4. Updated third-party-lock.json and notices.
5. Validation output.

Never import code whose redistribution terms are missing or unclear.

## Validation

Run before opening a pull request:

~~~sh
python3 scripts/validate_repo.py
python3 scripts/check_python_syntax.py
python3 scripts/test_screenshot.py
find plugins -name '*.sh' -exec bash -n {} \;
~~~

On macOS, also run the IAP classifier selftest described in
tests/fixtures/iap-project/README.md.

## Release Changes

- Patch: documentation or compatible bug fixes.
- Minor: new skills, compatible config fields, or substantial vendored updates.
- Major: removed or renamed skills, or incompatible config/evidence schemas.

Keep the plugin manifest, CHANGELOG.md, Git tags, and release artifact versions
aligned.
