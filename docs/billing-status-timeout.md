# Focused Build 85 billing-status timeout correction

## Bug, evidence and confidence

Severity: **High** — transient billing status failure disrupts purchase testing.

Production on December 6 logged `/api/billing/status` HTTP 503 and
`billing_family_transaction_timeout caller=tier_billing_runtime deadline_ms=2000`
at approximately 15:06:54 Arizona time. A concurrent status request returned 200;
later identity, status and reconciliation requests also succeeded.

The status-only path nevertheless called the structural family write fence.
That increments `family_groups.family_write_epoch`, so otherwise read-only
status polling competes with real family changes and other status requests.
This contradicts the fence's existing prohibition on polling use.

A scoped, read-only replay against the approved cohort completed in 1,075 ms:
11 find commands each took approximately 29 ms, plus a 32 ms read-transaction
commit. The resolve stage included cold Python imports and repeated sponsor
reads; those numbers are not a production query profiler or pure DB execution
times. No slow individual read was observed in this sample.

An owned loopback MongoDB reproduction holds the family epoch write open:
the old status call blocks before its read work can complete, while the new
snapshot read completes without queuing behind that writer. Confidence is
**high** in the reproduced contention defect and correction. The historical
log did not name a command/stage, so it cannot prove that acquisition, rather
than a later retry, was the precise point of the original production timeout.
No production write, explain-plan change, index change or provider call was
performed during the profiling replay.

## Smallest correction and why it is safe

- Default `persist=False` status uses the existing `billing_read_snapshot.run`.
  Actor, policy, sponsor, grants and population are read coherently in its
  snapshot transaction. The same two-second bound includes session/commit.
  The snapshot collection wrapper rejects writes.
- `persist=True` retains the existing family write fence and deadline.
  Grandfather awards, entitlement mutations, sponsorship and membership
  operations remain on their original guarded paths.
- No authorization result is cached. Provider verification remains outside
  the transaction; expiration, restoration, Sandbox isolation and active-SOS
  behavior are unchanged. No paid access or capacity is manufactured.
- Duplicate sponsor checks remain intact: the live read sample did not justify
  removing authorization checks or adding a cache/index.
- The plan screen explicitly tracks price loading and shows a neutral spinner
  and loading labels. Purchase actions stay disabled; stale account results
  cannot clear another account's loading state. Genuine failures still display.

## Verification

- Before correction: new MongoDB regression file **2 failed / 2 passed**,
  demonstrating write-fence contention and the absence of a read-only boundary.
- Focused backend suite: **136 passed**, including the first four new tests,
  tier integration, expiration, and legacy Google renewal compatibility.
- Additional fresh-membership regression: **1 passed**. Total distinct backend
  coverage is **137 passing tests**; unchanged suites were not redundantly rerun.
- Frontend: **78 passed** across loading, plans, native billing and trial-term
  tests. After a test-type-only correction, the two loading/plan suites passed
  again (**19 tests**); TypeScript passed.
- The timeout regression observes a real provisional grandfather award inside
  an owned MongoDB transaction, then forces the unchanged deadline to expire.
  Users, family fence, policy and unresolved SOS records equal their complete
  pre-transaction state afterward.

## Release and remaining risk

This is not device acceptance or a production performance claim. Physical
acceptance and the first licensed trial purchase remain outstanding.
The signed-in Android UI has automated render/hook coverage, not a fresh
physical-phone visual check.

Build 85 can be retained: no dependency, native module, package ID, runtime,
version code, billing mapping, offer or credential changes. After separate
approval, the backend correction requires a Railway deployment; loading UI
requires a compatible Android OTA for `1.3.1-diagnostic85`. No native rebuild.

Review and merge authorization are next. No merge, deployment, OTA, build,
product activation or purchase is included in this development increment.
