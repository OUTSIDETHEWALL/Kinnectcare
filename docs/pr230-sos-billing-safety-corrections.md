# PR 230 — emergency billing exceptions and safety fixture repairs

## Authority and scope

Isolated development after reviewed head
`a7dd1e8578d85454b6191858626b0756cbf728aa`.
No merge, backend deployment, OTA, native build, upload, purchase, catalog
activation, webhook enabling or production configuration/data changes.

Only two application files change: `backend/server.py` and
`backend/billing_expiration.py`. The remainder is regression coverage, the
obsolete safety fixtures, this report and a durable test-fixture lesson.
Legacy Google/Stripe subscription projection, prices, product mappings,
grandfathering and expiration schedules are not changed.

## Diagnosis and correction

### Critical: optional billing failure blocked authorized emergency GPS

The ordinary billing read happened before the incident exception, and the
shared service guard also read billing before honoring its validated argument.
An otherwise authorized emergency upload therefore failed on a billing 503.

When tier handling is enabled, a preliminary subject-specific active-incident
lookup selects the emergency write path before consulting billing. It is not
write authorization. That path acquires the existing family transaction fence,
freshly verifies the account/family and exact unresolved incident, and retains
the existing atomic consent-generation and GPS-ordering write predicates.
The service guard does not read billing for a server-validated incident.

If no incident is found, ordinary billing remains mandatory. A billing 503 can
only attempt that same independently authorized fenced path; it does not grant
routine tracking. Resolution, departure, unrelated incidents, revoked sharing,
changed consent generations and namespace-colliding profiles cannot authorize
an emergency upload.

The existing incident lookup has one no-incident query before billing for
tier-enabled self uploads. Legacy flag-off routine uploads do not add that
lookup or take a structural write fence.

### Critical: emergency location wake was treated as routine

The SOS companion `request_location_refresh` used the routine billing filter,
which drops routine GPS wakes in SOS-only/restricted stages.

The producer now attaches the saved incident ID and saved subject ID. Family
fanout defers only this emergency message's decision to per-recipient validation.
The server loads the exact unresolved SOS, validates its current actor/family,
resolves its explicit member/user subject or unambiguous legacy subject,
and requires the recipient to be that linked, currently consenting account.
Consent generations must agree; missing generations retain legacy-zero rules.
The payload cannot choose its real recipient or broaden family permissions.

Validation happens again under the family fence in the existing deletion-safe
delivery reservation. Routine wakes remain gated. Visible SOS fanout, audio,
SMS and provider configuration are unchanged. Self-triggered SOS still excludes
the initiating account from fanout; an on-behalf subject can receive its wake.

A push already submitted to the provider cannot be recalled. A late wake is
not location-write authorization: any resulting GPS still faces fresh consent,
membership and active-incident checks serialized against resolution.

## The six previously blocked fixture cases

Both fixture modules now reuse the existing rollback-capable session adapter
instead of bypassing production transaction/authorization code. The reminder
fixture supplies authoritative account rows with deliberately stale role hints.
The removal fixture exposes the identity collection through that adapter.

The failed-solo-movement test now injects failure at the actual user movement
write, after fresh authorization, rather than deleting the account before the
new earlier guard. Its original RuntimeError expectation and no-orphan-group
assertion remain; an unchanged-original-family assertion is added.

AST comparison confirms every original assertion in all six tests is retained.
These offline fixtures are not proof of real Mongo conflict semantics.

The expanded selection also exposed session-signature fallout in three derived
consent fixtures: self-member creation, startup consent repair and startup OFF
synchronization. Those adapters now accept the existing transaction `session`
keyword; their test bodies and assertions are unchanged. The prior failure was
`CreationHarness.find_member() got an unexpected keyword argument 'session'`,
before the intended assertion. All 80 cases in these three modules now execute
and pass. This is test-only; the associated application helpers are unchanged.

## Regression evidence and scope

Six new emergency cases failed on unchanged application source before repair:
both day-7/day-14 uploads, the prevalidated service guard, both restricted-stage
recipient fanouts, and the billing-outage wake.

The final focused run passed all **135 cases**, including **40 new emergency
cases**, the original six repaired permission/membership cases, 80 additional
consent/startup cases and nine existing billing-safety regressions.
An authenticated HTTP regression passed through the real app/router,
JWT authentication and billing authorization: missing credentials are rejected,
an authorized emergency upload succeeds during a billing 503, and a subsequent
upload is rejected after resolution without changing the saved coordinates.
The 36 selected frontend suites passed all 526 tests, and TypeScript reported
zero errors. Changed Python files compile and `git diff --check` passes.
The new suite
covers billing HTTP 503/timeouts/other billing-only errors, exactly scoped
member/user and legacy subject wakes, expiry stages, wrong recipients,
cross-family incidents, departed actors/subjects, sharing withdrawal and
generation replacement, revalidation before delivery reservation, explicit
member/user namespace collisions, and both orders of the location/resolution
race against disposable Mongo.

External sockets are blocked before backend collection. Real integration tests
use only the owned loopback replica and disposable databases, with synthetic
provider inputs and captured push calls. No production app startup/worker,
real provider send, live webhook TEST or purchase is run.

### Complete result accounting

- Broad backend selection: **1,168 passed, four failed**, no errors/skips
  (1,172 cases; 379.84 seconds).
- Two of those failures were welfare/SOS fixtures that enabled the profile
  mirror but omitted affirmative account-level sharing. Their valid-consent
  setup now includes both account and profile consent at generation zero.
  Existing snapshot/explicit-refresh consent rules were not weakened.
  A new missing-account-consent case explicitly verifies denial.
- The final **135/135** focused rerun includes that entire billing-safety
  module, all affected fixtures and all 40 new emergency cases, including
  the additional HTTP and missing-consent cases.
- Merging the two JUnit result sets by class/case identity yields **1,172
  distinct passed cases and two known failed probes**, 1,174 distinct cases.
  This is combined verification, not a claim of one completely green run.
- AST comparison preserved every original assertion in the repaired fixtures;
  the solo-movement test adds an unchanged-membership assertion.
- Frontend: **36 suites / 526 tests passed**; TypeScript **zero errors**.
  Jest retains its previously required `--forceExit` workaround.

## Exact increment files

- `backend/billing_expiration.py`
- `backend/server.py`
- `backend/tests/test_sos_billing_exceptions.py`
- `backend/tests/test_billing_safety_regressions.py`
- `backend/tests/test_family_member_removal.py`
- `backend/tests/test_family_roles_reminder_permissions.py`
- `backend/tests/test_self_member_consent_creation.py`
- `backend/tests/test_startup_repair_consent_race.py`
- `backend/tests/test_startup_sync_consent_race.py`
- `docs/pr230-sos-billing-safety-corrections.md`
- `.agents/memory/python-test-loop-isolation.md`

## Remaining baseline probes and release limits

The two known `test_sos_history_transfer.py` probes are not changed:

- `test_resolution_change_during_transfer_retries_and_blocks`
- `test_concurrent_dependent_insert_after_snapshot_must_block`

They directly mutate/insert outside the cooperative application family fence,
expecting 409 while Mongo snapshot isolation permits the transfer. Earlier
review reproduced both on main and the reviewed candidate. Supported fenced
writer and real resolution/transfer tests remain separate safety evidence.
Do not describe these two failures as fixed or silently suppress them.

High confidence applies to the automated behavior, not physical phones or real
Google purchases. The next step after successful validation is final review of
the exact new commit. Merge and exact-SHA deployment still need approval.

Production-default isolation, explicitly approved account/current-family cohort,
store/trial readiness, authorized webhook delivery, physical acceptance and a
healthy tier-compatible rollback artifact/configuration are still release gates.
Retiring new Stripe checkout is still unconditional and must not be mistaken
for a flags-off deployment no-op. The pre-tier backend is not a safe rollback
after tier entitlements are issued.

**Recommendation:** GO for final review of the exact updated PR head and
read-only deployment preflight. No new blocking application defect was found.
This is not merge/deployment authorization, nor a GO for public billing:
environment/cohort approval, controlled deployment, tier-compatible recovery,
physical Google Play acceptance and release approval remain necessary.
