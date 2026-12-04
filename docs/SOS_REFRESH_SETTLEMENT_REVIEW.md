# PR228 follow-up: proved-unsent settlement and truthful attempt counts

Base: merged PR228, `7304fcfa636203e11ecfc307505e02cfb642dc95`.
That base is NOT authorized for deployment. This follow-up is preparation only.

## Defects and correction

### High: durable account-deletion blocker before transport

PR228 added throwing/timed authorization work inside the deletion-sensitive
provider operation. The barrier first commits an active reservation. A recheck
exception then escaped without starting transport or completing the reservation.
That deliberately non-expiring active row blocked account deletion.

The emergency operation now converts failures ONLY within its pre-transport
revalidation block into a normal no-send return. This includes the real bounded
timeout and cancellation before provider invocation. The unchanged delivery
barrier then completes its own reservation normally.

The catch does not surround the provider await. Exceptions/cancellation escaping
an invoked provider operation still leave the reservation active. No `finally`
settlement, TTL, lease-based cleanup, replay or deletion override was introduced.
Existing behavior for a provider operation that returns normally is unchanged;
completion proves the application operation ended, not that a notification
cannot arrive later. Process death and failed settlement remain fail-closed.

### Medium: intended tokens reported as actual attempts

The old response used the token count read before revalidation. Losing all tokens
could therefore report one send; replacing one token with two could report one.

The existing rich Expo result now includes an additive `attempted_token_count`,
initialized to zero and set immediately before the HTTP POST invocation.
Invalid/empty tokens and client-setup failure before POST remain zero. Emergency
responses and private recovery evidence use this count, not intended recipients.
Ordinary-refresh response compatibility and the legacy dead-token-list wrapper
are preserved. Payloads, priority, channels, sound and network behavior are unchanged.

An HTTP submission attempt is NOT an accepted Expo ticket or a confirmed handset
receipt. Existing transport status, tickets and receipt fields keep those claims
separate. An interrupted provider operation reported as `emergency_unavailable`
is not proof of no transport; its active deletion barrier remains authoritative.

## Regression evidence

All storage tests use owned disposable loopback MongoDB. All non-loopback sockets
are blocked by the offline runner; relay calls use a synthetic HTTP client.
No production account, family, incident, token or configuration is changed.

* Before application changes, the initial 19 regression cases produced **13
  failures and six passes**, reproducing active orphan reservations, incorrect
  zero/replaced-token counts and false attempts before HTTP setup.
* A preliminary harness run had 16 failures/three passes, including ten path
  normalization assertions. Those harness assertions were fixed before the
  meaningful before-correction run; they are not product-failure evidence.
* After correction: **20 new lifecycle/count tests plus 22 existing emergency
  refresh tests passed**.
* New checks inspect REAL delivery records and run the actual account-deletion
  handler after resolving a synthetic SOS. The existing test-only handoff
  attestation is not production deletion enablement.
* Authorization/membership/consent/generation/resolution changes, actual
  five-second timeout, read/validation exceptions and actual pre-transport task
  cancellation settle proved-unsent work. Interrupted provider exceptions,
  timeout and cancellation retain the barrier and reject deletion.
* Parallel caregivers still create only one emergency delivery reservation,
  proved-unsent settlement does not reset the 30-second cooldown, and clearing
  process-local ordinary state does not bypass the durable emergency gate.
* Actual sender filtering/POST construction verifies zero, invalid, partial and
  replaced tokens. Rejected tickets remain rejected even when attempts are
  correctly counted. Payload assertions preserve strictly data-only recovery.

Expanded verification:

* Eight unchanged frontend suites: **204 passed**.
* Expanded backend run: **307 passed, 11 failed** across 318 cases. A separate
  spawn-safe rerun of those 11 cases produced **one pass and ten failures**,
  identically on this correction and untouched parent `7304fcf`.
  Thus **308 distinct cases passed across runs**; the full suite is NOT green.
* The old offline launcher reentered pytest in its spawned child. The ignored
  local verification launcher now guards its entry point while preserving
  loopback-only socket restrictions in both processes. The real process-death
  barrier test passes with that launcher on BOTH revisions.
* Ten baseline failures: the two known raw-write SOS transfer races; two older
  extracted SOS tests missing `EmergencyLocation`; four medication fake-database
  cases missing `deletion_deliveries`; an older provider-wait timeout; and a
  manual-medication test calling the current helper without `now`.
  No application or unrelated test changes were made to repair those cases.
* The first combined collection also encountered an existing non-normalized
  scheduler-path assertion. Loading the canonical backend fixtures first
  resolved collection without changing that assertion or application code.
* Python compilation and whitespace checks passed. Frontend/runtime/dependency
  configuration is unchanged; the previously reported TypeScript diagnostics
  are not corrected by this backend-only follow-up.

## Unexpected merge: available GitHub evidence

Read-only repository API observations:

* PR228 merged at `2026-12-04T19:18:32Z` (12:18:32 Arizona), actor
  `OUTSIDETHEWALL`; merge `7304fcfa636203e11ecfc307505e02cfb642dc95`.
* Its parents are the reviewed PR head and previous main. GitHub's signed
  `web-flow` merge commit matches the reviewed tree.
* There were **zero submitted PR reviews**. The complete retrieved timeline
  contains the owner's merge event and no recorded auto-merge enablement.
* Protection currently requires one approval, but administrator enforcement is
  **off**, and the connected owner's permission is administrator. These settings
  permit an administrator to merge without that approval. The API observations
  are not a historical protection-settings audit.
* Repository auto-merge is disabled; the PR's auto-merge field is null. The
  repository reports zero Actions runs and zero repository webhooks.
* The merge event's `performed_via_github_app` is null. These API records do NOT
  distinguish a browser merge from an API/client using the owner's credentials.
  `web-flow` is not proof that a human clicked Merge. External credential-based
  automation cannot be ruled out. The account is a User-owned repository, not
  an organization with an organization audit log.
* The reviewing session performed read-only GitHub calls, not a merge.

### Recommended safeguard — not applied

Open this correction as a DRAFT PR until independent review succeeds. GitHub
does not permit ordinary merging of a draft without first marking it ready.
That is not a substitute for enforced review, and an authorized actor can still
change draft status.

Separately authorize including administrators in the existing required-review
rule and restricting bypass permissions, after identifying a separate authorized
reviewer. An author cannot satisfy their own required approval; enabling this
without a reviewer would block legitimate releases too.

No repository permissions, protections or automation settings were changed.

## Release boundary

Billing, onboarding, native acquisition, GPS behavior, emergency cooldown,
snapshot age/UTC/privacy/retention and historical incidents are unchanged.
The generic deletion barrier and account-deletion implementation are unchanged.

Keep production on deployment `45e5f34c-44ef-41cd-a604-b3bcf15903ae`, source
`d6c992187dc1fdd4c4606070efc7aa842836de3c`, with automatic deployment disabled.
Keep billing at `e3b639c` and Build 84 in Internal Testing.

This follow-up requires independent release review before any merge or rollout.
No merge, Railway deployment, OTA, native build, Google Play promotion, live SOS
test or production-data modification is authorized. The combined fixes still
require separately authorized backend-first verification, a Build84-compatible
OTA and subsequent physical-phone SOS acceptance.
