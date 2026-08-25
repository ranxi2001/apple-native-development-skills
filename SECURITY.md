# Security Policy

## Supported Versions

Security fixes are applied to the latest release line.

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |
| Older | No |

## Reporting

Use GitHub Private Vulnerability Reporting for command injection, path
traversal, unsafe cleanup, credential exposure, evidence forgery, signing
misclassification, or StoreKit environment confusion.

Do not include real passwords, receipts, JWS payloads, provisioning profiles,
private keys, or unredacted account data in a report. Use synthetic identifiers
and the smallest reproducible fixture.

## Scope

The highest-risk code is the local automation under skill scripts directories.
Reports about Apple platform behavior should include the macOS and Xcode
versions and clearly separate documented behavior from inference.
