# Evidence Contract

## Statuses

- `pass`: all automated and required user-operated evidence is present.
- `fail`: evidence contradicts the gate, such as `.xcode` in Gate 2.
- `blocked`: a prerequisite outside the implementation is unavailable.
- `pending`: valid partial evidence exists but required actions remain.

`status` marks previous evidence stale when the source fingerprint changes. The
fingerprint includes the configuration, only the project-relative files and
directories listed in `source_paths`, and stable skill-relative hashes for the
CLI, portable runner, and gate/evidence contract. Missing project inputs,
absolute paths, `..`, and symbolic-link escape attempts are rejected.

## App-Produced Evidence

The app contains a behavior-neutral `OSLog.Logger` category named
`StoreKitEvidence`. It is silent unless launched with:

```sh
--iap-evidence-session NONCE
```

Each event is compact JSON prefixed by `IAP_EVIDENCE `. It contains only:

- schema, nonce, launch/event UUID, PID, timestamp, system uptime
- Bundle ID, version/build
- event/source
- Product ID/type/localized display price
- verified transaction environment, entitlement and revocation booleans
- sanitized error type

It must never contain Apple Account information, emails, transaction IDs,
receipts, JWS payloads, app-account tokens, passwords, or credentials.

The CLI starts a live log stream before launch and accepts only events matching
the new nonce, outer unified-log PID/user/subsystem/category, payload PID, one
launch UUID, unique event UUIDs, Bundle/version/build, and Product ID. It
verifies the live process executable directly. If unified log retains an older
path for an identical copied binary, the outer Mach-O UUID must match the
verified executable; a path mismatch without that UUID match is rejected.
Historical unified logs, purchase-sheet text, and mutable app files cannot pass
a gate.

## Source And Artifact Binding

Gate evidence records:

- SHA-256 source fingerprint over app/test/config inputs
- `.storekit` and `.xcresult` paths/hashes where applicable
- exact app/executable path
- Team/Bundle/version/build/CDHash
- code-signing authorities and entitlements
- raw and parsed evidence log paths/hashes
- manifest and portable runner evidence hashes
- exporter and runner UID, GeneratedUID, canonical home, and file ownership;
  these may identify the same macOS user
- opaque tester-alias method and export-salted digest; it is continuity
  metadata, not Apple authentication, rejects email syntax, and stores no alias,
  account identifier, email, or password
- raw NDJSON plus checksum sidecar; imports always reparse raw events and ignore
  an unverified claimed `pass`
- pre-launch attempt marker and post-cleanup completion marker; an interrupted
  or cleanup-failed run cannot leave an importable `pass`

Gate 3 corroborates TestFlight identity using public signature, `spctl`, receipt,
and App Store metadata. The local TestFlight SQLite row is disabled by default.
When configured, it is read-only supplemental evidence because its schema is
private; absence, schema drift, and stale rows cannot fail or pass the gate.

Receipt contents never classify IAP environment. Only verified IAP
`Transaction.environment` does. For modern Apple-signed TestFlight candidates,
verified same-process `AppTransaction.environment` only corroborates install
source; Gate 3 still requires verified Sandbox IAP transactions.
