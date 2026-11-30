# Medication occurrence / outage correction

## Bug and evidence

The November 30 investigation found that member-detail medication controls sent
only `status`, bypassing the existing exact-occurrence missed-dose path. The
legacy path could append another history entry and recreate a cleared alert.
Legacy caregiver pushes also lacked the metadata required to distinguish them
from self-dose prompts. A caregiver consequently reached a self-only action and
received a legitimate authorization rejection.

Severity: critical medication-history/state integrity defect.
Confidence: high for these identified paths and this correction; the original
production 503 cause and physical-device recovery timing remain unproven.

## Small correction

- Resolve legacy medication misses with the existing owner-timezone,
  most-recent-slot rule and exact-occurrence terminal/delivery safeguards.
  Reject medication misses without a resolvable scheduled occurrence.
- Return a read-time action identity so the updated member screen submits a
  fixed member/slot/date/occurrence, even when the response or tap is delayed.
- Disable both dose buttons during submission, suppress repeated taps, reload
  authoritative state after uncertain responses, and ignore older screen loads.
- Route caregiver/ambiguous medication pushes to Alerts. Explicit self-due
  prompts retain their existing route and permission checks.
- Fence ordinary alert reads across acknowledgment/clearing. Preserve new or
  reopened SOS incidents rather than discarding their delayed responses.
- Retry a failed, focused, foreground Alerts inbox at most every 15 seconds,
  without overlapping recovery reads; refresh on foreground return.

No historical data cleanup, permission relaxation, native/configuration change,
billing change, or notification delivery retry policy change is included.
Uncertain push sends remain non-retriable under the existing safety policy.

## Focused verification

- **121 frontend tests passed, nine suites.** Real member screen and root
  notification routing; exact payloads, repeated taps, lost responses, reconnect
  refresh, delayed-response ordering, ordinary acknowledgments, SOS arrival /
  reopening during clearing, local dismissal/account isolation, cache behavior,
  self-only permissions, medication acknowledgment and check-in return routing.
- **55 backend tests passed.** Existing occurrence arbitration plus new
  status-only compatibility, concurrent misses, clear/retry, distinct doses,
  taken/missed conflicts, caregiver rejection, missing schedule, read-only
  action identities, and HTTP 503 / committed-but-lost-response recovery.
  Existing missed-dose summary and optional-location SOS regressions included.
- **9 real loopback MongoDB integration checks passed.** Real HTTP routes,
  unique indexes and family-fenced transactions; concurrent misses, committed
  request replay, clear/retry and scheduler restart without another alert/push,
  preserved active SOS and unrelated-family records, caregiver rejection,
  midnight medication coordination and check-in completion/delivery arbitration.
  Only synthetic disposable databases and mocked push delivery were used.
  No production database or external delivery was contacted.
- Development web preview starts and renders the unsigned important-notice
  screen. Authenticated native UI was not visually verified.
- `git diff --check` passed.

### Existing validation limitations

- The full TypeScript check reports eight errors in three unchanged test files:
  `googleCheckoutRollout`, `gpsFreshnessBoundary`, and `schedulingTracing`.
  No errors remain in files changed by this correction.
- `test_checkin_location_consent.py`: 23 failures / two passes. The same 23
  failures were independently reproduced against unchanged main backend
  `b9312b214e595098e9b4dcc32802511e8512ecee`; existing mocks cannot satisfy
  the family transaction fence (`MagicMock` cannot be awaited). These are not
  claimed as passing. Real Mongo check-in regression checks above did pass.
- Jest used `--forceExit` for the repository's known retained-handle issue.
  FastAPI lifecycle and React renderer deprecation warnings remain.

## Review / future release boundary

This is a development PR only. No merge, deployment, OTA, production build,
production configuration change, or production data modification was performed.
No new dependency, database migration, worker service or native binary is needed.

If approved later, backend deployment must precede the compatible Build 83 OTA:
the updated UI requires the backend's action identity and fails closed without it.
The backend supports the existing status-only client during that interval, but
old clients cannot freeze an occurrence across a dose boundary as the new UI can.
Use the established exact-commit release procedures, under separate authorization.

Existing duplicate production history is intentionally untouched. Do not claim
this PR repairs past rows, establishes physical offline/online acceptance, or
identifies the historical 503 cause. Locked-screen audible SOS delivery remains
a separate unresolved launch blocker; no real SOS test was performed.
