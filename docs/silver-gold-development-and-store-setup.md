# Silver/Gold: isolated development and store setup

## Release status

Development only. See `silver-gold-connected-increment.md` for the latest
authenticated route, worker, transactional admission and UI integration.
Those paths remain behind inactive rollout guards. Production configuration,
legacy provider settings and SOS implementation are unchanged. This is not a
completed billing release or a claim that real purchases/trials have passed.

The initial development increment provides:

- Immutable commercial policy: Silver $4.99/$49.99, 3 members; Gold
  $9.99/$99.99, 9 members. Capacity is inclusive of the holder.
- Account-based grandfather eligibility dry-run with an actual activation
  boundary, permanent-award validation and conservative ambiguous-date review.
  No timestamp or permanent award is written by this code.
- A candidate server-only RevenueCat projection that requires explicit
  product/entitlement mappings, original purchaser identity, correct app/store/
  environment, linked entitlements and bounded expiry.
- Candidate family capacity evaluation against an explicitly authorized,
  currently associated purchaser, without summing multiple tier capacities.
- Transaction-only population/growth checks and dependent creation using the
  existing family fence. Missing owner self profiles cannot make the holder
  disappear from the count. Failed and timed-out writes roll back.

None of this makes a feature-access decision or cancels an active emergency.
Capacity calculations are not permission to publish billing.

## Architecture and integration contract

1. Keep RevenueCat/store as the product and price authority. The policy's USD
   reference values document approved business rules; checkout must display
   the localized price and eligible offer returned by the store.
2. Verify store data server-side using the existing original-purchaser binding,
   lease/CAS and reconciliation boundaries. The new pure projector is a
   candidate, not a replacement already wired into that machinery.
3. Retain separate Google and Stripe grants. Existing `kinnship_pro` purchases
   keep their legitimate legacy rights; do not recategorize them as nine-member
   Gold or attach new Silver to the old unlimited entitlement.
4. Add explicit tier/period product mappings and additive status fields; keep
   legacy contracts and rollout restrictions until compatibility is reviewed.
   Production must not accept sandbox grants.
5. Before a capacity-increasing mutation, finish bounded provider refresh
   outside the structural transaction. Then use fresh transaction-local
   membership and grant state inside the existing family fence. A resolver
   inside the transaction may only perform database work, not SDK/REST calls.
6. Count family accounts and userless dependent profiles, deduplicating linked
   account/self profiles. The holder counts even if its self profile is missing.
7. Use the same transaction-local checks for invite acceptance, code join,
   dependent creation, moves and sponsorship/ownership changes. Existing
   endpoints are not yet integrated with the candidate helpers; do not enable
   a subset and claim capacity enforcement complete.
8. Preserve cancellation access through the verified end; do not infer renewal
   failure from a stale mirror. Existing expiration-boundary reconciliation,
   grace handling, webhook deduplication and provider error handling must be
   integrated and regression-tested before switching to the new projection.
9. Candidate projector deliberately does not invent a grace deadline from an
   expired paid period. Verified provider grace needs explicit integration with
   the existing bounded grace-reconciliation behavior, not silent loss of access.
10. Expired/downgraded over-capacity families retain people/history. Reject
    further growth, allow reductions/no-op retries and show a clear action
    message. No perpetual unlimited grant or automatic deletion.

### Decisions that gate affected integration/activation, not all development

- **Sponsorship — now approved:** initially the current family owner, with
  explicitly authorized handoff and fresh membership checks. Preserve valid
  non-owner legacy subscribers and flag migration review. See
  `silver-gold-sponsorship-and-expiration.md` for the next increment.
- **Expired feature transition:** specify what unsubscribed post-cutoff accounts
  can do after expiration, with protection for active SOS and a defined
  non-emergency transition. No hidden permanent all-feature grant, and no new
  safety-feature gating is implemented in this increment.
- **Store changes — preference approved:** immediate upgrades, next-renewal
  downgrades, store-managed adjustments only. Actual provider behavior still
  needs verification before enabling purchase switches.
- **Campaign — tier approved:** Gold monthly; countries, dates, limits and live
  activation still require approval.
- **Grandfather review:** resolve ambiguous accounts before activation. No
  automatically selected cutoff, arbitrary exclusions or production backfill.

## Manual Google Play setup — instructions only

Do not execute these steps until the owner separately approves store changes.
Existing products and their customers must remain untouched.

1. Open the Kinnship app with package `app.kinnship.client` in Play Console.
   Navigate to **Monetize with Play → Products → Subscriptions**.
2. Review the proposed NEW identifiers `kinnship_silver` and `kinnship_gold`.
   Confirm availability before creating anything; these are proposals, not
   verified or activated product IDs.
3. For each subscription, prepare auto-renewing base plans `monthly` (P1M) and
   `annual` (P1Y), yielding the four proposed RevenueCat store identifiers:

   | Tier | Identifier | Reference US price |
   | --- | --- | --- |
   | Silver monthly | `kinnship_silver:monthly` | $4.99/month |
   | Silver annual | `kinnship_silver:annual` | $49.99/year |
   | Gold monthly | `kinnship_gold:monthly` | $9.99/month |
   | Gold annual | `kinnship_gold:annual` | $99.99/year |

4. Confirm selling countries, taxes, currency conversion and renewal terms.
   The above values are US reference prices, not a guarantee of every locale.
5. Prepare a 14-day free-trial acquisition offer for each applicable base plan.
   Use new-customer eligibility covering prior app subscriptions where
   supported, not a promise of another trial when changing tiers or periods.
   Inspect each actual Play offer's phase, eligibility and full-price renewal.
6. Keep existing `kinnship_monthly:monthly` and `kinnship_annual:annual`
   subscriptions, prices and subscriber rights unchanged.
7. Retain existing license testers and backend account/family purchase
   restrictions. New sandbox coverage needs separately approved test identities;
   no public expansion is implied by preparing products.
8. Capture screenshots/configuration evidence for review. Product/base-plan/
   offer activation is a separate authorization step, not part of this document.

## Manual RevenueCat setup — instructions only

1. Use the existing Kinnship project and Google app for `app.kinnship.client`.
   Do not rotate keys, recreate the app or edit customer records.
2. After approved Play setup, import the four verified new base-plan products.
   Record actual RevenueCat resource IDs, store identifiers and app association.
3. Prepare tier lookup keys `kinnship_silver` and `kinnship_gold`, after confirming
   availability. Link only the correct two products to each entitlement.
   Backend configuration uses actual entitlement resource IDs, not guessed IDs.
4. Leave `kinnship_pro` and all legacy product links intact. Do not give Silver
   an old unlimited entitlement as a convenience for legacy clients.
5. Prepare a separate, initially non-current offering `silver_gold_v1`, with
   custom packages `silver_monthly`, `silver_annual`, `gold_monthly`,
   `gold_annual`. Verify each package's product/base plan and store.
6. Leave the existing default/current offering unchanged until reviewed clients
   explicitly select the new offering and the compatibility rollout is approved.
7. Reconfirm original-purchaser-only restore/transfer behavior. Preserve existing
   sandbox webhook configuration while preparing the separately approved
   production event/environment/authentication setup. Never paste auth secrets
   into evidence, PRs or chat.
8. Review RTDN connectivity and actual event receipt; sandbox traffic, backend
   unit tests or a green API connection alone do not prove production renewal.
9. No production purchase allowance, webhook, backend environment, offering or
   entitlement-mapping changes are authorized by this development document.

## CHRIS30 recommendation

Recommend **Gold monthly**: up to nine members lets followers evaluate the full
family-capacity option without an annual commitment. Google would provide 30
days, followed by $9.99/month in the US; Apple one calendar month, then the
approved localized monthly price. This is NOT the $4.99 Silver offer, and the
capacity and renewal price must be prominent.

Tradeoff: the renewal charge is higher than Silver. A family needing at most
three members may prefer Silver; never silently enroll it in Gold or promise
a fresh standard trial on downgrade.

- Google custom codes target one subscription's backwards-compatible base plan;
  select Gold monthly deliberately. They are new-subscriber-only, redeemed
  during in-app checkout, unique per app/campaign and require a redemption
  limit from 2,000 to 99,999. The promo trial replaces the existing trial.
- `CHRIS30` cannot select any tier/period. If a second monthly campaign is
  approved, propose `CHRISSILVER30` for Silver monthly.
- Annual variants cannot simply be added as more codes for the same Google
  subscription when its backwards-compatible base plan is monthly. Separate
  product architecture or another supported offer mechanism would need review;
  do not change base-plan compatibility or add products silently.
- Apple uses an offer on the specific Gold monthly subscription. Select new
  subscriber eligibility in the intended subscription group, free one-month
  duration, normal-price auto-renewal, and **No** for combining with the
  introductory offer. Use a redemption URL or supported StoreKit sheet.
- Store country/date/redemption controls remain external configurable inputs.
  No local `CHRIS30` text check grants entitlement or overrides store eligibility.
- Reconcile receipt/entitlement after redemption, including account-switch,
  cancellation and recovery paths. Native SDK presence does not prove this
  actual campaign has been accepted by Play.
- Apple setup/redemption tests wait for the iOS app and must not block Android.

Official references:
- https://support.google.com/googleplay/android-developer/answer/6321495?hl=en
- https://developer.apple.com/help/app-store-connect/manage-subscriptions/set-up-subscription-offer-codes

## Grandfather activation preparation

No cutoff has been selected or persisted. Before separately authorized
activation:

1. Review registration-date evidence and ambiguous-account report.
2. Establish an immutable server-side activation record at the actual activation
   boundary; coordinate signup races using the same server authority.
3. Record account-based permanent awards idempotently from that boundary.
   A retry must not move the cutoff or attach an award to a different account.
4. Preserve existing ambiguous free-two-member access while explicitly blocking
   activation until the review is resolved; do not convert ambiguity to paid
   rights or silently drop it to zero.
5. Verify customers created during development, immediately before the boundary,
   exactly at it and immediately after it. Subscriptions, reinstallations,
   family moves and device changes must not rewrite eligibility.

## Test/release boundaries

Policy and candidate-helper tests use synthetic evidence and an owned disposable
loopback MongoDB replica. They do not create purchases, contact stores, activate
offers or modify production. Candidate transaction coverage does not prove the
existing invite/join endpoints have been converted.

Still required: full route integration, durable grandfather persistence/
activation tooling, actual tier reconciliation and renewal/grace handling,
subscription UI, actual Google trial/promo and plan-switch sandbox acceptance,
website preparation, and shared safety regressions.

No native dependency change is identified for core Android tiers/trials with
SDK 9.12.0. The exact campaign path still needs installed-device validation
before claiming no native rebuild is necessary for the entire release.

### Initial foundation verification

- Combined backend run: **242 passed**, including **58 new policy/projection
  cases**, **13 new real-MongoDB candidate-capacity cases**, and 171 existing
  billing/renewal/webhook/family-fence regressions.
- Real-MongoDB cases covered competing additions into the final 2/3/9-member
  slot, missing owner profile, repeat identity, fresh owner authorization,
  post-insert rollback, transaction timeout, resolver failure, over-capacity
  denial without changing a stored active SOS, and fence misuse rejection.
- Following the final pre-activation status-label correction, all 58 affected
  policy cases passed again. Python compilation and whitespace checks passed.
- The combined run reported 43 dependency/framework/test-loop deprecation
  warnings and no test failures. The separately known raw-transfer concurrency
  failures were not included in this selection; no claim is made that they
  have been resolved.
- No frontend UI, real purchase, trial/promotion redemption, production
  reconciliation, full route integration or physical-device acceptance was
  tested in this increment.
