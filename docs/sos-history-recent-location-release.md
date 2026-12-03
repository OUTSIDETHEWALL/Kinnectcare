# SOS history: recent last-known evidence — review only

Severity: Critical safety/history acceptance failure. Confidence: high in the
diagnosis and automated repair coverage; physical acceptance remains unverified.

Base: `93afd27d7933ff48b780a34d3ef6c6b20e23ec1b`.
Branch: `fix/sos-recent-history-evidence`.

## Bug

A short stationary SOS had no creation coordinates. Its available subject GPS
was 11.248 seconds older than the SOS. The original snapshot path required a
post-creation fix, so no snapshot was submitted or stored before resolution.
Additionally, the member's absent legacy consent-generation field was treated
as zero by authorization but could not match the literal-zero update selector.

## Approved policy and repair

- Accept an otherwise authorized subject fix captured at most **60 seconds
  before creation**, inclusively. Post-creation evidence remains valid only
  through resolution. Future, undated, wrong-subject and unauthorized fixes
  remain invalid.
- Preserve actual capture timestamps. Resolved pre-SOS evidence says **Last
  known location** and shows the actual capture time, not an invented SOS time.
- Use the same window for frontend submission, backend save/automatic upload
  selection, response projection and resolved rendering.
- Schedule independent creation-time capture from existing server GPS so no
  detail-screen visit or newer GPS acquisition is necessary. It has a 500 ms
  total best-effort budget, no location acquisition, and never awaits on the
  SOS delivery path.
- Preserve all family/subject/consent checks and transactional fencing. For
  generation zero, compare-and-set the observed stored representation:
  absence matches absence, explicit zero matches zero. Concurrent consent or
  GPS changes still conflict/reject; missing consent is not treated as sharing.
- Resolved incidents remain immutable to capture attempts. No old incident is
  repaired using current GPS.

No changes to billing, notification payloads/channels/audio, native code,
dependencies, runtime, package, build settings, database schema, family
transfers or the existing 30-day resolved-SOS retention.

## Verification

All database tests used owned disposable loopback MongoDB replica sets and
synthetic records. No production database or app endpoints were used.

| Check | Unchanged base | This branch |
| --- | --- | --- |
| SOS snapshot, family fence, transfer-priority and history transaction suites | 109 passed, 2 failed | 119 passed, 2 failed |
| Actual detail-screen and SOS permission/delivery tests | 88 passed | 91 passed |
| TypeScript | 10 diagnostics | Same 10 diagnostics, byte-for-byte identical |

The two unchanged real-Mongo concurrency failures are:
- `test_resolution_change_during_transfer_retries_and_blocks`
- `test_concurrent_dependent_insert_after_snapshot_must_block`

They remain unresolved; no new failure appeared. These raw concurrent transfer
scenarios were reviewed separately before the prior release and are not
silently classified as mock-only.

Added coverage reproduces the 11.248-second-old point and absent generation,
resolution/reload/later movement, exact 60-second acceptance and rejection at
60.001 seconds, projection redaction, a late accepted pre-SOS upload,
concurrent legacy-generation withdrawal/replacement, no resolved backfill,
and the real SOS endpoint's response/push completion while snapshot work hangs.
Screen tests cover 11/60-second submission, original timestamp and honest label,
retention after later movement, and over-window submission/history rejection.

Local Android Hermes export succeeded. Runtime remains
`1.3.1-diagnostic84`, package `app.kinnship.client`, version code 84.
The compiled public RevenueCat key and the three inspected billing/SDK
configuration functions match the embedded Build 84 artifact. No native build
or OTA was submitted.

## Remaining risks

Snapshot capture is deliberately best effort. A stalled transaction, process
termination, changed authority, or resolution winning the transaction race may
leave history without coordinates. The active detail screen and accepted
uploads can retry only while the incident remains active. Do not fabricate
history to hide missing evidence, or delay emergency delivery for GPS.

The global test/typecheck baseline is not fully green. Passing these tests is
not physical acceptance and does not resolve the separate locked-screen SOS
audio issue.

## Future release and rollback gates — separate authorization

1. Owner reviews and manually merges; verify the resulting exact main SHA.
2. Recapture the then-healthy Railway artifact and disabled auto-deploy state.
   Deploy backend only with the explicit approved SHA; no migrations/settings.
3. Verify health, authorization and additive old-client compatibility before a
   separately authorized Android production OTA for runtime diagnostic84.
4. Verify the then-current compatible Build 84 OTA/embedded recovery baseline.
   The previously released group is `97f04c59-32c4-4007-9529-150ad78703bb`;
   never substitute a Build 83 group.
5. After both phones confirm the future OTA, separately authorize controlled
   physical acceptance of short stationary creation, saved capture time,
   Last known location label, resolution synchronization, later movement,
   and consent/family redaction.

If release verification fails, stop. Backend restoration uses the captured
healthy artifact; no data reset or snapshot deletion is required. With separate
authorization, OTA recovery uses the verified prior Build 84 update or the
supported Android-only rollback-to-embedded procedure targeting diagnostic84.
The prior OTA will not display new pre-SOS snapshots; stored history is retained.
Do not automatically publish a rollback or reconstruct old coordinates.
