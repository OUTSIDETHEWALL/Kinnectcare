# Silver/Gold connected development increment

## Release status

Development only on `fix/silver-gold-billing`. No merge, deploy, build, OTA,
provider configuration, trial/promotion activation, production-data write or
activation timestamp selection was performed.

This is NOT a release-ready billing activation. The approved safety transition,
reviewable activation tooling, real store setup and authorized device/store
acceptance remain mandatory gates.

## Connected implementation

- Existing authenticated Google identity/reconcile routes expose optional tier
  metadata only for an explicitly enabled cohort. Old clients' legacy purchase
  button is disabled for that cohort to avoid buying an unintended unlimited
  product. The legacy path is unchanged when the tier rollout is off.
- Tier status, reconciliation, grandfather persistence and explicit sponsorship
  proposal/confirmation routes use the existing authentication dependency.
  Bodies reject caller-controlled receipt/customer/entitlement claims.
- The existing RevenueCat server fetch, purchaser binding, purchase-chain
  ownership, verification lease, webhook authentication/inbox and periodic
  reconciliation worker are reused. There is no new worker or service.
- Provider I/O remains outside family transactions. The sponsor revision,
  purchaser identity, family, policy and rollout approval are revalidated
  before publishing tier mirrors and the legacy mirror in one transaction.
- Canceled subscriptions retain access through verified expiry. Provider grace
  requires the exact linked subscription's `gives_access` and grace state.
  Where its final deadline is unavailable, the existing maximum five-minute
  renewable verification lease is reused; each renewal requires fresh provider
  confirmation. No seven-day application extension exists.
- Paid-through dates and grace verification-lease deadlines are separate fields.
  Grace is labeled explicitly, not misrepresented as another paid period.
- Expired mirrors do not grant paid capacity. Status can verify a renewal
  outside the transaction. A capacity mutation awaiting provider confirmation
  returns a retryable error rather than granting unverified capacity or making
  a destructive family change. The worker can finish that verification.
- Existing dependent creation and verified/retained invitation and family-code
  join paths compare account/dependent population before and after the change
  inside the same family fence. Owner/self account rows count once. Placeholder
  linkage and no-growth repairs do not consume a second slot.
- Silver and Gold enforce three and nine total people. Expiration never removes
  people or rewrites medication/check-in/SOS records.
- Permanent awards are attached to individual accounts using an already active
  real cutoff; there is still no activation/backfill writer. Non-owner legacy
  subscribers retain valid rights and are flagged for migration review.
- Stale sponsorship cannot grant a tier but does not block the payer's Google
  management/recovery screen. Ownership-change re-authorization and ambiguous
  migration cases still require the controlled review/activation workflow.
- Upgrade UI uses the exact mapped RevenueCat offering and packages, localized
  SDK prices, original account-binding queue, native capability checks and
  backend verification. No fallback to a legacy product or invented price.
  Restore/manage remain available. Existing-user replacement purchases are
  blocked until supported store behavior is verified.
- Management UI identifies Silver/Gold, uses actual capacity including zero,
  preserves cancellation dates, and distinguishes provider grace.

## Inactive configuration contract

Do not execute configuration changes from this document.

The code requires BOTH:

1. A separately authorized `SILVER_GOLD_BILLING_ENABLED=true` server switch.
2. A reviewed `billing_policy_state` record named `silver_gold_v1`, state
   `active`, immutable actual `activation_at`, positive `revision`, correct
   `environment`, explicit nonempty `family_ids`, a RevenueCat offering lookup
   ID, and exactly four product mappings.

Each mapping contains `tier`, `period`, exact verified `store_identifier`,
RevenueCat `entitlement_id` and `package_id`. Permitted pairs are Silver/Gold
times month/year. Store and package identifiers must be distinct.

No record/switch was created or changed in production. All test activation
records, dates and identifiers were synthetic in disposable loopback Mongo.
Existing Google account/family purchase allowlists, sandbox restrictions,
environment checks and public key configuration remain authoritative.
CHRIS30 remains inactive.

### Required setup before any future activation authorization

Follow `silver-gold-development-and-store-setup.md` for the proposed manual
Google/RevenueCat catalog. Confirm exact IDs rather than copying synthetic
test identifiers. Preserve all legacy products, `kinnship_pro`, keys, existing
Stripe management/history and default offering compatibility.

1. Separately authorize store/catalog preparation and verify four real packages
   and their monthly/annual base plans, exact prices, taxes and eligible 14-day
   trial offers. No 30-day offer may silently become the ordinary trial.
2. Confirm RevenueCat exact entitlements, app IDs, offering lookup, packages,
   original purchaser restore, and current webhook environment/security scope.
3. Verify Google Play/RevenueCat lifecycle and store-managed immediate upgrades/
   deferred downgrades in authorized license tests. Do not enable replacements
   or calculate proration locally before this evidence.
4. Resolve migration and ambiguous-date inventory. Finish activation tooling
   that pins the actual cutoff, protects in-flight family admissions using the
   existing family fences, persists awards idempotently and supports rollback.
   **Do not manually flip a live policy row as a shortcut.**
5. Obtain approval for the feature-by-feature expiration proposal below and
   implement/test its exact permitted transitions before public activation.
6. Review Google notification/RevenueCat production event delivery separately;
   do not expand the existing sandbox webhook configuration implicitly.
7. Independently authorize any merge, deployment, activation or device test.

## Safety-service expiration proposal — FOR APPROVAL ONLY

There is **no proposed automatic seven-day extension in the implementation**.
The new financial state can become `no_verified_paid_access` at expiry without
stopping existing safety services. That is unfinished transition infrastructure,
not permission to launch an indefinite unrestricted expired-paid plan.

Common states:

- **Verified paid/trial:** retain normal existing features and verified capacity.
- **Canceled, paid through:** exactly the same access until actual verified end.
- **Provider-confirmed grace:** honor the verified bounded provider state.
- **Verification unknown/outage:** preserve the last still-valid bounded mirror;
  never assume a renewal, cancellation or seven-day extension. Surface a
  retryable verification issue, and reconcile outside structural transactions.
- **Confirmed expired:** financial paid access ends. Preserve existing people,
  records and applicable free-two rights; reject excess family growth. The
  following service restrictions are only proposals, not implemented gates.

| Feature | Proposed expired-state transition | Safety consequence / required approval |
|---|---|---|
| Account, billing recovery, exports and existing history | Always remain accessible, independent of tier or excess population. | Prevents lockout and enables recovery/migration. |
| Adding people | Permit only within independently verified remaining capacity. Never remove anyone automatically. | Already enforced transactionally in the enabled cohort. |
| Medication reminders | Propose blocking new paid-only schedule setup first. Existing scheduled doses need a separately approved handoff deadline, clear caregiver notice and confirmation before any pause. | Abrupt stopping can cause missed medication. No pause, new deadline or timer is implemented. |
| Check-ins | Existing outstanding requests/responses should finish. Propose restricting creation of new paid-only recurring requests only after an explicitly approved notice/transition rule. | A stopped recurring check-in can be mistaken for a person's failure to respond. Exact behavior/timing still needs approval. |
| Normal GPS/background sharing | Propose a clearly labeled restricted-sharing state only after an approved caregiver notice/transition rule. Never imply that an old coordinate is current. | Loss of location may remove caregiver visibility. No GPS collection/upload/access restriction is implemented. |
| Active SOS | Continue the entire active incident: availability, notifications, authorized location and resolution, even across expiry. Never delete it because of billing. | Interrupting an unresolved emergency is unsafe. |
| Starting a new SOS while expired | Recommend an explicit free emergency exception for review, not silent inheritance of every paid service. | A generic billing paywall must not accidentally block an emergency. This product decision is not implemented. |
| Upgrade/renewal after restriction | Restore only after fresh server verification, retain history, and reconcile jobs without duplicate notifications. | No client checkout callback alone may grant access or replay care jobs. |

The caregiver notice mechanism, handoff deadlines, acknowledgment requirements,
new-SOS exception and exact resumed-job behavior must be approved and tested.
No new duration has been selected. These are public-activation blockers, not
reasons to stop independent development.

## Verification evidence

The broader backend run covered billing, renewal, webhooks, policy/repository,
actual authenticated-dependency routes, real Mongo admission transactions,
email-link invitations and family removal deadlines:

- **389 passed**, **3 failed**. All three failures were reproduced on unchanged
  `c525c5e` and are old `FakeDatabase` test-harness gaps:
  `test_remove_account_then_reinvite_same_email`,
  `test_solo_group_creation_fails_if_user_was_not_moved`,
  `test_family_administration_ignores_stale_user_role`.
  Missing mock session/client and email-identity collection support are not
  evidence of a new production removal regression.
- After the final management/review display corrections, all **22 affected
  route/integration tests passed**. All **68 frontend tests passed** across
  five suites, including legacy Google checkout/recovery, mapped tier checkout,
  plan selection and management. The frontend runner used its existing
  `--forceExit` workaround; clean test-process shutdown remains separate debt.
  Synthetic RevenueCat snapshots were used; no real purchase occurred.
- Full TypeScript check has ten errors, reproduced on unchanged `c525c5e`:
  two root-layout tuple errors and eight existing test typing errors. Compare
  diagnostics ignoring shifted line numbers; no new diagnostic category/path
  was introduced by these changes.
- Python compilation and whitespace validation passed.
- The real plan component was rendered at phone width in a local visual fixture
  with clearly labeled synthetic prices. This is not authenticated app or
  physical Android/store acceptance. No app auth bypass or fixture route was
  added to application source.
- Existing raw-write SOS transfer concurrency findings were not changed or
  claimed fixed. SOS Build 84 acceptance remains separate.
