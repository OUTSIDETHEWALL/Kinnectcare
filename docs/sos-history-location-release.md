# SOS history location correction — development review

Base: `cda1dedd7884145345983d057f62702ef8c620c3`.
Runtime: `1.3.1-diagnostic84`. No release is authorized by this document.

## Bug and repair

The detail hook discarded all location authorization and coordinates as soon as
an SOS became resolved. Separately, the active map could show a linked member's
live GPS without saving that fix on the emergency. Resolution did not delete an
existing latitude/longitude pair.

Resolved details now show only authorized, incident-specific evidence: a newly
saved snapshot, or the incident's existing attached coordinates. They never use
the member's current coordinates. Legacy coordinates without a capture timestamp
remain explicitly undated. Missing historical evidence remains missing.

After normal GPS admission, the backend can save the server-held fix for one
unambiguous active SOS for that subject. The active detail screen can also name
an exact incident, member, consent generation and capture time. That endpoint
copies only a matching server-held fix, never coordinates claimed by a client.
Both paths reject pre-incident, future, mismatched, revoked or relinked fixes.
If multiple active incidents match, automatic capture skips them rather than
guessing; the exact-incident screen path remains available.

The snapshot transaction shares the existing resolution/family fence and makes
a conditional member-row write so concurrent consent/GPS changes conflict and
retry safely. Normal GPS writers remain outside the structural family fence.
Optional upload enrichment has a 500 ms total budget; failure cannot reject the
already accepted GPS upload. The foreground detail screen retries failed saves
on its existing read cycle. A resolved incident never accepts a later backfill.

The new private snapshot lives inside the SOS document. Its public projection
revalidates subject identity, family and sharing generation. Withdrawal hides
the location without deleting legitimate incident history. Resolved screens
perform permission/visibility rechecks, not GPS refresh requests, and stop those
checks while backgrounded.

## Scope

- `backend/server.py`: optional response schema, authenticated snapshot endpoint,
  accepted-upload enrichment and authorized resolve response.
- `backend/sos_location_snapshot.py`: incident association, atomic persistence,
  current-consent projection and bounded upload capture.
- `backend/sos_history.py`: project snapshots before final membership checks.
- `backend/tests/test_sos_location_snapshot.py`: real local transaction/HTTP tests.
- `backend/tests/test_family_write_fence_mongo.py`: include the nested response
  model when compiling the existing real SOS endpoint test harness.
- `frontend/src/api.ts`: optional snapshot response types.
- `frontend/src/sosDetailLocation.ts`: history-only selection, permission checks
  and exact-incident late-fix save/retry.
- `frontend/app/alert/[id].tsx`: truthful saved-location label.
- `frontend/src/__tests__/alertDetailReturnButton.test.tsx`: corrected resolution
  expectation and history/late-fix regressions.
- This release note.

No billing, notification payload, channel/audio configuration, native source,
dependency, build configuration, migration or retention-index change.

## Verification

All database integration tests used disposable loopback MongoDB, not production.

- Detail screen: **52 passed**, including ten added regressions.
- SOS snapshot, family fence and transfer priority transaction suites:
  **69 passed**, including **24 new snapshot tests**. The existing endpoint
  extraction harness was updated for the nested model; no delivery behavior
  changed.
- Wider backend regression selection: equivalent final coverage is **204 passed,
  28 failed** across 232 cases. The initial 230-case run found six additional
  model-extraction harness failures; those were corrected and their full suites
  rerun successfully with the two additional snapshot tests.
- All 28 remaining failures were reproduced individually on unchanged base
  source: two concurrent transfer scenarios, three family-removal fake-database
  cases, and 23 check-in consent fake-session cases. The two concurrency failures
  must not be dismissed as mock-only issues.
- Full frontend run: **1,438 passed, 10 failed** across 120 suites. The same ten
  failures reproduced on unchanged base: passive tracing, native source
  contracts, presence-label contract and legacy-artifact audit.
- TypeScript: **10 existing diagnostics**, byte-for-byte identical to unchanged
  base output; no diagnostics in the changed screen, hook, API types or tests.
- Existing Build 84 configuration, SOS navigation/routing, permissions and
  30-day retention frontend tests passed in that run.

This is not a completely green repository. No physical-phone acceptance,
notification sound test or production acceptance was performed.

## Deployment requirements and order — separate approval required

1. Review this PR and the pre-existing failures; owner approves any merge.
2. Verify the exact merged SHA and current healthy Railway rollback artifact.
3. Separately authorize and deploy the backend only, root `backend`, preserving
   variables and disabled automatic deployments. No migration/new service.
4. Verify exact commit receipt, startup/health, snapshot authorization and
   continued old-client compatibility. Existing clients ignore optional fields.
5. Separately approve one Android production OTA for runtime
   `1.3.1-diagnostic84`, preserving current production billing inputs.
6. Confirm installation on both phones before separately authorized acceptance:
   late GPS while active, resolve on either phone, reopen saved history, move the
   subject and verify history stays fixed, then confirm privacy/family boundaries.

No native rebuild is required: all frontend changes use existing JS/API/native
capabilities and the package, runtime, dependencies and native configuration are
unchanged. Do not publish this as a Build 83 runtime update.

## Recovery

Before any deployment capture and verify the then-current healthy artifact and
prior Build 84 update/embedded state. A serious backend regression is recovered
using that verified Railway artifact, with billing/source/variables unchanged.
No data restoration, migration or deletion is needed: snapshot fields are
additive and old backend code ignores them.

If the OTA fails acceptance, stop. With separate owner authorization, use the
verified prior compatible Build 84 update or supported rollback-to-embedded
procedure. Do not assume a Build 83 update is compatible, improvise update IDs,
or publish another OTA automatically.

## Remaining risks / confidence

Confidence is high in the diagnosed display/persistence repair, supported by
real-screen tests and real transactions. Release confidence remains conditional
on review of existing regression failures and physical acceptance.

No old incident without saved evidence can be reconstructed. If capture loses
the race to resolution, authorization changes or its bounded budget expires,
the app must remain honest about unavailable history. A second simultaneous SOS
requires explicit incident association rather than automatic guessing. Existing
locked-screen SOS audio concerns remain separate and unresolved by this fix.
