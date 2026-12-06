# Silver/Gold: approved decisions and next review gates

Status: isolated development only. Nothing here authorizes activation, provider
configuration, migrations, a production backfill or a release.

## Approved business decisions

- Silver: $4.99/month or $49.99/year; three people total.
- Gold: $9.99/month or $99.99/year; nine people total.
- Identical existing features. No Platinum.
- Initial designated sponsor: family owner.
- Explicitly authorized handoff for ownership/billing responsibility changes.
- No new entitlement from an unrelated purchaser or departed family member.
- Keep legitimate legacy non-owner subscriptions; flag for review.
- Keep all existing people, records, history and settings after expiry.
- Always preserve account management, billing recovery, existing-record access
  and an active SOS. Never automatically delete people to meet a smaller limit.
- Stop additional growth above permitted capacity.
- Prefer immediate upgrades and next-renewal downgrades, using store-managed
  adjustments only. Actual Google/RevenueCat behavior must be verified.
- CHRIS30: proposed Gold monthly, Google 30 days / Apple one month; no stacking
  with the ordinary 14-day trial. Not activated.

## Second increment: transaction-local storage

`tier_billing_repository.py` provides internal helpers, not registered endpoints:

1. Read the current owner/sponsor under the existing family fence.
2. Owner proposes a different current account as sponsor. Owner, current
   sponsor and target must all explicitly agree. When owner and current sponsor
   are the same account, the owner's proposal supplies their approval.
3. A proposal expires after 15 minutes, can be superseded, and is invalid after
   ownership, family membership or sponsor revision changes.
4. Completing the handoff changes only the family authorization record. It
   does not transfer a Google/Apple subscription or copy another purchaser's
   entitlements. The target needs their own verified purchase.
5. Store a server-projected access mirror only after rechecking the exact
   purchaser, current family, current sponsor revision and billing identity.
   Rejected/delayed responses cannot overwrite a newer observation.
6. Keep sandbox and production mirrors separate. A cancellation with unexpired
   access retains its grant; a later verified empty result removes only that
   environment's tier mirror, never people or legacy billing data.
7. Award permanent free-two eligibility on the account using an existing actual
   active-policy timestamp. Before activation, no permanent award is written.
   Missing/ambiguous registration dates remain review cases. Retrying or
   changing families/subscription status does not replace an existing award.

All helper writes must share the existing database transaction/family fence.
Provider calls happen outside transactions. No activation writer or background
backfill is included. These helpers are not yet connected to existing routes or
reconciliation workers, so they cannot change current production behavior.

### Deliberately conservative unresolved migration case

An existing explicit sponsor authorization whose owning account has changed,
or whose designated sponsor has left, requires review/re-authorization.
New tier grants must not flow through stale authorization. Integration must
preserve still-valid legitimate legacy rights independently while flagging
non-owner migration cases; this increment does not revoke or rewrite them.

No UI may claim that sponsorship handoff has canceled/transferred the old store
subscription. Avoid double payment: explain the two independent subscriptions
and their actual paid-through dates before any approved handoff purchase.

## Proposed expiration model — NOT APPROVED OR ENFORCED

This is a proposal for review, not a shipping policy or a verified store feature.

| State | Entry condition | Proposed behavior |
|---|---|---|
| Paid / eligible trial | Verified provider access | Normal current features and verified tier capacity. |
| Canceled, paid through | Auto-renew disabled, verified access unexpired | Same access through the verified end; show actual paid-through date. |
| Provider billing grace | Provider explicitly confirms access/grace | Honor the verified bounded provider deadline. Never assume a renewal happened. |
| Temporary provider outage | Verification failed | Keep existing bounded verified rights; do not invent cancellation or extend forever. Precise outage handling remains an integration gate. |
| Proposed transition grace | Confirmed expiration, no provider grace or other paid access | **Propose seven days**, anchored once to verified access end, with clear in-app renewal/reduction notices. Do not reset it on login, reinstall or repeated verification. Existing caregiving continues during this proposed period. Capacity falls to the verified remaining allowance; no over-capacity additions. |
| Proposed restricted state | Approved transition grace ended | Preserve people, all existing records, account/billing/recovery access and active SOS. Proposed restriction is no new non-emergency caregiving setup and no ongoing paid-only service outside separately approved safety exceptions. |

**Approval still needed before enforcement:** which existing medication/check-in
jobs continue or stop after the proposed seven days, precise GPS/background
sharing behavior, initiation of new SOS while restricted, caregiver notices,
and how an active SOS spans any deadline. These require an explicit service
matrix and physical safety acceptance, not a generic middleware paywall.
No timers, restricted-state gates or safety-service shutdowns are implemented.
The preserved-record/account/active-emergency protections are unconditional;
they are not permission for indefinite unrestricted paid service.

## Store-managed changes: verification still required

The preference is approved, but no Google Play/Apple replacement policy is
asserted as tested. Before implementing an enabled plan-change checkout:

1. Read the installed SDK's exact replacement/subscription-option API.
2. Confirm configured Google subscription groups/base plans and supported
   replacement modes; check monthly/yearly/tier transitions, trial eligibility,
   cancellation and an existing scheduled downgrade.
3. Verify immediate upgrade plus store-calculated adjustment, and deferred
   downgrade at actual renewal, in authorized license tests.
4. Reconcile provider evidence rather than the requested tier. A future
   downgrade must not lower capacity before its effective time.
5. Apple configuration/testing is separate and does not block Android work.
6. No local proration, double-trial promises, automatic old-subscription
   cancellation or live promo activation.

## Remaining implementation

Route/worker integration, migration-review reporting, all join/invitation/
transfer capacity writers, subscription UI, unpublished website pricing and
full end-to-end acceptance are still unfinished. The approved decisions remove
the earlier sponsorship design blocker; the precise safety transition and
actual store setup remain activation gates, not blockers to isolated work.

## Verification of this increment

The combined local regression command passed **280 tests**:

- 38 new disposable-replica repository tests.
- 58 policy/projection tests.
- 13 transactional capacity-helper tests.
- 171 existing Google billing, renewal-continuity, Stripe webhook and family
  write-fence tests.

Coverage includes required handoff consents, repeated confirmation, expired and
superseded proposals, changed ownership/membership, rollback, legacy migration
review without revocation, account-based award persistence across family and
subscription changes, invalid activation inputs, original account/family/billing
identity enforcement, late responses, environment separation, paid-through
cancellation, and expiry filtering without a webhook/worker.

There were 43 existing dependency/framework/test-loop deprecation warnings,
and no failures. Python compilation and whitespace validation passed.
These are internal helper/database tests, not real purchases, end-to-end route
acceptance, store plan-change verification or physical safety acceptance.
The two previously reported raw-write transfer concurrency failures were not
part of this command and are not claimed fixed.
