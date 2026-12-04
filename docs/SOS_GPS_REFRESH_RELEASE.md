# SOS GPS refresh correction — development review

## Evidence and scope

The failed physical test had no saved snapshot: the subject's latest accepted
GPS fix was outside the existing 60-second pre-SOS window. Ordinary map-refresh
traffic occupied the five-minute refresh cooldown during the emergency.
Separately, SOS boost called the legacy service, whose intentional native-engine
exclusivity guard prevented that path from requesting native GPS.

This correction does not change snapshot capture, serialization, age limits,
resolution, retention, consent, membership, billing, onboarding or native code.
It cannot reconstruct missing historical evidence.

## Correction

* On a native-engine-capable installation, post-acceptance SOS boost requests the
  existing guarded native explicit acquisition/upload. It does not start the
  legacy service or wait for GPS before delivering the emergency.
* Active SOS detail requests include `sos_alert_id` on the existing refresh API.
  This is context, not authority: the server independently verifies active SOS,
  its actual subject, caller/owner/subject family membership, account/profile
  sharing and consent generation.
* A transactional, durable **30-second per-subject cooldown** is independent of
  the unchanged five-minute ordinary refresh cooldown. It spans caregivers,
  incidents, replicas and process restarts. Private member fields hold the
  cooldown/claim; no schema migration or historical backfill is needed.
* The sender rechecks tokens, subject, consent generation, current family,
  unresolved incident and unexpired claim before transport. Failure does not
  claim a successful wake. An external push already in flight cannot be recalled;
  existing native publication and snapshot authorization remain necessary.
* Snapshot saving still requires server-held subject coordinates, the original
  capture timestamp, the approved window and an unresolved incident. Provider
  acceptance is not proof of GPS acquisition or a saved snapshot.
  The existing active detail view submits a newly observed eligible fix; this
  correction does not extend background snapshot scheduling or save after
  resolution.

## Notification explanation

1. **Why:** an authenticated family viewer requested GPS for an active SOS.
2. **Who:** only that incident's verified linked subject, not an arbitrary member.
3. **Visibility:** unchanged high-priority, data-only refresh with empty title,
   body and sound; the existing sender removes notification fields.
4. **When:** on the detail view's existing single refresh attempt, after authority
   and the separate emergency cooldown are verified.
5. **Duplicates:** a family-fenced per-subject reservation permits at most one
   transport attempt per 30 seconds across concurrent callers/incident IDs.
   Existing handset request-ID deduplication remains unchanged. This is not an
   exactly-once network-delivery guarantee.

The existing SOS alert, visible notifications, audio and resolution fanout are
unchanged. No real emergency is created or resolved by a diagnostic or test.

## Verification

New tests reproduce missing native acquisition before the change. Offline
pre-correction investigation also reproduced all three ordinary-cooldown skips.
New backend integration tests use disposable loopback MongoDB, synthetic
identities and a stubbed relay. Frontend tests use native/API mocks.

Coverage includes native availability and failure, no legacy competition,
post-acceptance nonblocking behavior, explicit subject/incident context, ordinary
cooldown isolation, parallel caregivers, cross-incident/restart deduplication,
cooldown expiry, wrong subject, expired/resolved incident, consent withdrawal
and generation changes, membership/link changes before sending, and unchanged
snapshot/UTC/late-arrival protections.

The two previously identified raw-write family-transfer concurrency failures
must be reported separately; passing new tests does not repair those failures.
Unit/integration checks are not physical-phone acceptance.

Validated on the prepared source:

* Frontend: **204 passed**, eight focused suites including native publication,
  engine exclusivity, SOS screens, receipts and revocation.
* Backend: **173 passed, two pre-existing failures**. Both failures reproduce on
  unchanged parent `d6c992187dc1fdd4c4606070efc7aa842836de3c`:
  `test_resolution_change_during_transfer_retries_and_blocks` and
  `test_concurrent_dependent_insert_after_snapshot_must_block`.
* New emergency-refresh integration tests: **22 passed**.
* Before correction, the same authenticated HTTP query on the unchanged parent
  returned ordinary `skipped: throttled` instead of sending. Native boost tests
  also failed before correction and pass afterward.
* Frontend lint: **zero errors**, 30 warnings. Typecheck output matches the
  unchanged parent exactly (ten existing diagnostics, none in changed files).
* Python compilation and `git diff --check` passed.

## Separately authorized release sequence

1. Review the exact final diff/commit and test evidence; merge only after approval.
2. Verify the current healthy Railway artifact, source, configuration and recovery
   target. Deploy the separately approved exact backend merge SHA only, keeping
   automatic deployments disabled. No migration or billing activation.
3. Verify health, normal refresh compatibility, emergency authorization and logs
   without real SOS or production-record mutation.
4. Separately approve an Android production OTA from the reviewed source using
   the existing Build 84 runtime `1.3.1-diagnostic84` and release procedure.
   Verify installed OTA on both phones. No native rebuild is expected.
5. Only with separate physical-test authorization and family informed: exercise
   a short stationary self-SOS after an ordinary map refresh, verify the subject's
   capture/upload and snapshot before resolution, then reopen resolved history
   on both phones. Include early resolution/late-GPS rejection and unchanged
   emergency delivery. Never place an emergency-services call.
6. Build 84 stays in Internal Testing until physical SOS and onboarding
   acceptance pass. Do not backfill the earlier missing snapshot.

Before release, capture verified backend and OTA recovery baselines. Restore
only through separately authorized established procedures; private cooldown
fields are ignored by older code and require no destructive rollback.

## Remaining uncertainty

The original phone's initial GPS attempt and its preceding provider-accepted
refresh did not yield an eligible server-held fix. Without the event-time phone
Diagnostics, the precise native/OS/acquisition/upload outcome is unknown.
Existing native guard, intent admission and normal upload behavior are reused,
not replaced. A fresh request can still fail or arrive after a very short SOS;
missing evidence must remain missing rather than inventing a historical map.
