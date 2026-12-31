# Security status

**Checked:** 2026-12-31 (Eastern)

**Revision reviewed:** `main@922c86670b9dd6d2ccb1bf408778dee981b2c361`

Gitleaks, Semgrep and fresh Trivy source/exact-revision isolated-runtime scans completed; no new actionable application findings confirmed. Two new Alpine SQLite CVEs clear with the [pending runtime package refresh](https://github.com/ItsNoted/ComiCore/pull/1) in a tested isolated image; published tag access, three parsing diagnostics and upstream proxy findings remain gaps. No deployment.
