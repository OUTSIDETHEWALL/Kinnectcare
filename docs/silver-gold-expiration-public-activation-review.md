# Silver/Gold expiration and public activation — isolated development review

## Authority and boundaries

This increment is development only. No merge, backend deployment, build,
upload, webhook enabling, purchase, product activation or production setting
change is authorized. The requested availability target is December 9, 2026,
conditional on safety testing, owner approval and Google Play approval.

The owner explicitly selected **Silver/Gold only** for the new expiration
stages. Legacy Stripe and legacy Google keep their existing access rules.
Legacy Google renewal-boundary verification is a separate compatibility repair,
not a migration into the new expiration policy.

## Financial evidence

Only server-fetched RevenueCat evidence, bound to the original purchasing
account, Google app, store product, environment, family and sponsorship
revision can establish a tier grant or confirmed expiration. Auto-renewal
cancellation is not expiration. Paid-through dates and verified Google grace
remain authoritative.

Payment evidence and application courtesy are separate. A successful paid
period is retained as evidence; courtesy does not rewrite the store entitlement
or extend its dates. The original confirmed expiration anchors an immutable
episode. Duplicate/delayed observations cannot restart courtesy.

When verified provider grace ends but the provider omits its actual grace-end
timestamp, the first authoritative expired observation anchors the episode;
it is never backdated across verified grace or restarted on a later poll.

Provider failure/missing evidence is **verification pending**, not confirmed
expiration. Previously verified dates remain valid through their original end;
they are not extended indefinitely. After the last known coverage date,
routine services pause, with a bounded provisional new-SOS window of 14 days
from known paid coverage. An unpaid-trial application window requires confirmed
expiration and is limited to the original once-per-account/environment seven-day
window; an empty provider response cannot establish or restart it. Verified
provider coverage and grace remain honored. Records and existing active SOS
remain preserved. Verification-pending notices distinguish uncertainty from debt.
Verified recovery resumes forward-only occurrence processing.

## Feature matrix

| Feature | Paid/provider grace | Confirmed paid expiry days 0–7 | Days 7–14 | After day 14 |
|---|---|---|---|---|
| Account, family, medication and history records | Preserve | Preserve | Preserve | Preserve |
| Existing paid family capacity | Paid tier | Courtesy tier | No new over-limit growth | No new over-limit growth |
| Routine GPS uploads/refresh | Normal consent rules | Normal consent rules | Paused | Paused |
| Medication/routine automation | Normal | Normal | Paused, records retained | Paused, records retained |
| Check-in automation | Normal | Normal | Paused, records retained | Paused, records retained |
| New SOS | Available | Available | Available | Not available |
| Existing active SOS, incident-bound location and notifications | Protected | Protected | Protected | Protected |
| Read records, withdraw consent, leave family, manage/restore/resubscribe | Available | Available | Available | Available |

Intervals are half-open UTC intervals: day 7 starts SOS-only; day 14 starts
restricted access. No automatic family-member removal, schedule deletion or
incident resolution occurs. Account-based grandfathered two-person rights
continue independently when the family is within that allowance.

Incident GPS exceptions revalidate the exact linked subject and unresolved
family incident. The original handler still enforces authorization, affirmative
consent, consent generation, capture-time ordering and snapshot rules.
Ordinary reads use read-only snapshots, not structural family write fences;
only a restricted-stage incident GPS write serializes against SOS resolution.

Late routine push transport is bounded by coverage TTL. Local snoozes cannot
cross the supplied coverage boundary. Restoration does not replay paused
medication/check-in occurrences. Existing-record acknowledgments remain usable.

### Unpaid trials — owner-approved treatment

An unpaid expired trial receives **no full paid courtesy extension** and at
most one seven-day SOS-only application window per account/environment.
Rechecking, restoring or changing the trial subscription ID cannot restart
that application window. Verified store trials/grace are still honored; this
does not invent store eligibility or activate any offer. The owner approved
this treatment during final review. Live billing activation still requires
separate authorization.

## Public activation and grandfathering

Sandbox activation remains a different policy, namespace and clock, and cannot
establish the public cutoff. A Sandbox-designated family cannot silently fall
through into public admission if its Sandbox policy is absent.

The new public operator library has no HTTP route or startup activation hook.
Preview is read-only. Apply requires the exact preview digest, expected
revision, production-default isolation, tier code and the explicit public
purchase gate. Application must stop if readiness changes.

The public gate can be prepared while the public policy is absent: that alone
does not admit non-cohort purchases. The first approved public apply records
the actual cutoff and makes public admission visible together. All external
catalog/client-availability checks must have passed immediately before that
separately authorized apply; no preview timestamp is a cutoff.

Registration and activation share a transaction write clock. A registration
callback may retry if activation commits first. The final committed ordering,
including registrations in the same MongoDB millisecond, determines eligibility.
Pause/resume retains the first cutoff and clock ordinal. Existing permanent
awards are not rewritten. Ambiguous or legacy cutoff rows require review.

`SILVER_GOLD_PUBLIC_PURCHASES_ENABLED` defaults off. Turning it off stops new
public purchases, including approved test accounts in public mode, without
revoking verified grants, courtesy or saved grandfathering rights.

## Notification explainability

1. **Why:** a verified expiration stage, one-day warning, pending verification
   after known coverage, or verified recovery.
2. **Who:** current holder and current affected family accounts, not a list
   captured before a transfer.
3. **Visible/invisible:** a durable private notice is readable through the
   authenticated notices endpoint; transport availability/quiet hours may
   prevent a device push. Paid or grandfathered rights suppress obsolete
   restriction messages.
4. **When:** initial stage, one day before each confirmed reduction, the new
   stage, and recovery. Messages include exact coverage deadlines.
5. **Once:** a stable environment/family/episode/stage/recipient key deduplicates
   preparation; fresh membership/stage validation precedes a durable one-push-
   attempt reservation. Unknown transport results are not blindly resent.
   This does **not** claim exactly-once OS delivery; the in-app notice remains.

No SOS, medication or history documents are repurposed as billing locks.

## Validation and release gates

The accompanying tests cover real disposable Mongo transactions, renewal
boundaries (including non-owner legacy payers), rollback, expiration/trials,
restoration, stale sponsorship, read-only access snapshots, registration/
activation concurrency, public purchase locks, request authorization and
notice deduplication. Frontend tests cover coverage text, local snooze
boundaries and the real root startup/permissions/onboarding paths.

The optional authenticated dashboard notice uses a local read-only access
endpoint: no provider call, mirror mutation or navigation dependency. It
does not appear on authentication/onboarding/consent routes, does not accept
another account's response, and cannot grant access. Billing-notice taps use
only the approved plan route after current authentication/onboarding/PIN
gates clear; notification data cannot substitute an arbitrary route.
Existing clients receive
an application-access compatibility overlay during valid courtesy or known
coverage; the separate financial state and original provider dates remain
unchanged. Emergency notification types explicitly ignore routine billing
deadlines.

### Completed validation

- Broad backend selection: **553 passed, 23 failed**. The exact same 23
  check-in consent failures reproduce on unchanged parent `c324650` (511 passed,
  23 failed). Every failure is the pre-existing `MagicMock`/await mismatch in
  membership-fence mocks; **no new failing cases**. The increment adds 42
  passing cases to this selection.
- Separate check-in history/privacy selection: **32 passed, six failed** on
  both the changed and unchanged source. All six are the parameterizations of
  `test_current_daily_and_welfare_receipts_keep_event_time_source_confirmation`
  in `test_checkin_history_privacy.py`, with the same existing mock mismatch.
- Frontend billing, replacement, root recovery, usable startup, onboarding,
  post-OTA family startup and SOS permissions: **14 suites / 316 tests passed**.
  The root fixture was extended only to provide the real safe-area hook used
  by the new notice; its 81 recovery assertions remain intact.
- TypeScript: **10 pre-existing diagnostics**, identical to the clean parent
  after normalizing line positions. Two root tuple-index errors, six checkout
  test callback annotations, one renderer type and one tracing mock signature.
  This is not a clean typecheck.
- Python compilation and diff whitespace checks passed. No dependency,
  native/build/runtime/channel/package/signing configuration was changed.
- The existing public workspace preview rendered its disclosure page; it is
  **not** the isolated checkout and does not verify this increment's signed-in
  screen. Component tests passed; authenticated rendered/device acceptance,
  real store purchases and transport timing remain outstanding.

Do not call the complete release regression gate green while the 29
reproduced older test failures and TypeScript diagnostics remain unresolved
or explicitly assessed. No production data was used as writable test data.

Before public activation:

1. Review the full consolidated PR and this increment, including trial and
   verification-pending treatment. Resolve any new failing regressions.
2. Separately authorize backend deployment preflight/merge/deployment. Preserve
   the current healthy source; deploy with public purchases unadmitted.
3. Capture a **tier-aware** healthy rollback artifact. The old pre-tier backend
   is not an acceptable fallback after real Silver/Gold purchases.
4. Separately authorize isolated Sandbox policy/cohort configuration, catalog
   and trial activation where required for Play testing, and verified webhook
   delivery. Preserve production default and explicit Sandbox cohort selection.
5. Separately authorize the consolidated Android candidate/build and manual
   Internal Testing delivery. Test purchases, renewal/expiration, replacement,
   cancellation, restore, capacity and existing-member protection on the phone.
6. Physically test SOS, incident GPS, medications, check-ins and onboarding;
   test delayed delivery, app closed at cutoff, consent withdrawal, family
   transfer, queued uploads and renewal without replay.
7. Owner-approved Play submission/review, then verify public client/catalog
   availability and separately approve the exact public activation preview.

Do not use disabling all tier code as a paid-customer rollback. Prefer the
new-purchase lock or paused policy with rights preserved, followed by an
explicitly approved tier-aware rollback/roll-forward.
