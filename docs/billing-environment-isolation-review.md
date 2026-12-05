# Billing environment isolation and controlled cohort activation

## Status and scope

Development only. Nothing in this increment authorizes a merge, deployment,
configuration write, product activation, lifecycle webhook delivery, purchase,
AAB/OTA, upload or Play submission.

The implementation starts from preserved billing commit
`783f4e80f80812442b39ab3f5d1b67f61ebc8026`. The original
`fix/silver-gold-billing` branch remains at that commit. This increment is on
`fix/billing-environment-isolation`.

The PR targets main as required by repository policy, so its complete diff also
contains the previously unmerged consolidated billing implementation. Review
this increment separately against the preserved billing commit; do not mistake
the full PR for a nine-file-only change or authorization to release earlier work.

## Diagnosis, severity and confidence

The previous adapter selected one global environment for identity, verification
and worker processing. Its single legacy Google mirror, verification lock and
retry fields could not independently represent production and Sandbox evidence.
The existing tier policy also used the public activation timestamp.

Severity: Critical billing-authority/data-integrity release safeguard. This is
not evidence that any production subscriber was harmed.

Confidence: high for the covered server behavior and transactions; physical
Google license purchases and live lifecycle delivery remain NOT VERIFIED.

## Implementation

### Routing and storage

- `GOOGLE_BILLING_ISOLATED_SANDBOX_ENABLED=true` is a new opt-in control, absent
  by default. Enabling it REQUIRES `GOOGLE_BILLING_ENVIRONMENT=production`.
  An incompatible global Sandbox default fails closed; code never flips it.
- Only a matching approved account AND its current approved family select
  Sandbox. Non-test accounts continue selecting production. Client request
  bodies cannot select an environment.
- The internal worker can explicitly reconcile each environment. It reads
  provider-verified subscriptions in that environment, not client entitlements
  or a webhook's claimed paid access.
- Results use `google_subscriptions_v1.<environment>` and verification
  lock/cooldown/scheduling use `google_billing_state_v1.<environment>`.
  Sandbox never overwrites the root production `google_subscription`.
  Production also maintains that root mirror for older readers.
- Sandbox legacy grants include account/family binding. They cannot follow an
  account move or removal from the approved cohort, even if isolation is later
  disabled. Production access and Stripe mirrors are not revoked by test controls.
- Tier mirrors and purchase-chain ownership remain environment-namespaced.
  Signed lifecycle inbox IDs additionally include app/environment. Duplicate
  events are idempotent within, not across, environments.
- Webhook Authorization and timestamped HMAC requirements are unchanged.
  Authenticated TEST events remain no-database no-ops. Real Sandbox lifecycle
  events require a known, currently approved account/family before insertion.
- Old inbox rows lacking an environment are retained for explicit review in
  isolated mode. They are NOT guessed, relabeled or silently discarded. Periodic
  authoritative reconciliation continues separately in both environments.
- Provider reads remain outside family transactions. Final membership, cohort,
  configuration and policy are revalidated before transactional claims/mirrors.

### Controlled activation

`tier_billing_activation.preview()` is read-only: no family-fence epoch changes,
indexes, provider calls, customer updates or awards. Its digest includes the exact
proposal, prior policy, public policy, relevant account/member/owner/sponsor
state and the approved cohort.

`apply()` requires that reviewed digest, then checks again under the existing
family transaction fences. A stale revision, membership change, scope change,
mapping change or concurrent policy activation fails instead of broadening scope.
Repeated confirmed application returns the existing receipt, not a new revision.
That receipt records the prior application, not fresh permission to run purchases.

Only `silver_gold_sandbox_v1` can be written. It stores a server-generated
`sandbox_activated_at`, NOT a public `activation_at`. Sandbox resolution and
verification do not issue permanent grandfather awards. Existing awards and the
public activation record are preserved.

The activator requires a bounded explicit account/family cohort and its current
approved owners, exactly four distinct Silver/Gold mappings, and a reviewed
offering. It refuses existing legacy paid families and families with recorded
production tier purchases. Use dedicated test families, not the owner's Stripe
family. Replacements remain off after activation. Pausing requires another
reviewed revision: it blocks new checkout/replacements while continuing verified
tier capacity, reconciliation and restoration. It does not delete grants, people
or care records.

The supplied `prepare_billing_cohort.py` CLI intentionally accepts ONLY
credential-free loopback MongoDB and `disposable_` database names. Default action
is preview; applying additionally requires `--apply --confirm DIGEST`. It cannot
connect to Railway or a production database. A production invocation of the
operator module requires a separately reviewed and authorized operational step;
there is no public activation HTTP endpoint or startup activation.

## Verification results

All provider input was synthetic. Mongo integration used the existing owned,
credential-free loopback replica fixture and disposable databases. No production
connection, credentials, purchases or webhook requests were used.

1. **333 distinct billing/backend cases passed**, including 36 new environment/activation tests,
   legacy Google verification/renewal, Stripe webhook reconciliation, tier
   policy/repository/routes, real family capacity transactions and invitations.
   The broad run passed 332 cases; after adding one extra safety-record/award
   preservation case, all 36 focused cases passed again. These counts do not
   double-count the repeated focused tests.
2. **141 additional backend safety/compatibility tests passed**: SOS snapshot,
   UTC serialization, emergency refresh/delivery settlement, medication occurrence
   reliability, family removal deadlines and new Stripe checkout retirement.
3. **136 frontend tests passed across seven suites**: Google purchases, rollout,
   recovery, replacement terms, plan selection and pricing. No frontend source
   changed in this increment. The existing `--forceExit` workaround was used;
   Jest open-handle debt is not claimed fixed.
4. Python compilation and whitespace validation passed.

Covered failure paths include stale dry runs, concurrent activation, transaction
failure and timeout rollback, both provider environments concurrently, independent
cooldowns, delayed responses after account moves/cohort revocation/policy pause,
wrong-app/bad-auth/bad-signature rejection and no-database TEST handling.

The first isolated invocation exposed a new test import-order mistake selecting
the duplicate root billing module; the test now explicitly selects backend source,
as existing tests do. The final runs above passed. No pre-existing failure was
observed in these selected suites. Historical unrelated full-TypeScript/raw-write
SOS concurrency findings were not rerun or claimed corrected.

## Remaining risks and next approvals

- Do not enable isolation against an unchecked existing global Sandbox setting.
  Securely review actual configuration and the legacy inbox before rollout.
  Inventory legacy unlabelled events and establish the reviewed reconciliation
  disposition; no automatic backfill is included.
- A pre-tier backend is not automatically a safe rollback once tier purchases
  exist. Pin a compatible source/configuration recovery baseline before activation.
  Namespaced Sandbox results are not copied back into legacy storage on disable.
- Store activation is not private to Internal Testing. Recheck old-client
  discovery, real Play/RevenueCat mappings, account notices, RTDN and provider
  delivery before separately authorizing the four plans/offers.
- Real trials, renewals, replacement modes, cancellations and restorations still
  require authorized physical license tests. Automated tests cannot certify them.
- The expired-state safety proposal/public grandfather cutoff remain separate
  approvals. No medication, GPS, check-in or SOS restriction or new grace was added.
- No native configuration, dependency, package, signing, price, key, offering,
  subscription record or production setting was changed.

Recommended next step: review this PR and the exact future configuration/cohort
manifest. Separately authorize any merge and controlled backend deployment after
preflight; then authorize an embedded, distinct-runtime Internal Testing AAB.
No build or purchase is necessary to review this increment.
