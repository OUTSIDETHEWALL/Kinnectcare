# Saved inactive Google Play catalog

Verified by a read-only Console pass after creation. Console shows December 5,
2026 for the new records; this is the Console display date, not a release date.
Package: `app.kinnship.client`.

| Subscription | Display name | Base plan | Billing period | US recurring price | State |
| --- | --- | --- | --- | --- | --- |
| `kinnship_silver` | Kinnship Silver | `monthly` | Monthly, auto-renewing | USD 4.99 | Draft |
| `kinnship_silver` | Kinnship Silver | `annual` | Yearly, auto-renewing | USD 49.99 | Draft |
| `kinnship_gold` | Kinnship Gold | `monthly` | Monthly, auto-renewing | USD 9.99 | Draft |
| `kinnship_gold` | Kinnship Gold | `annual` | Yearly, auto-renewing | USD 99.99 | Draft |

Silver is intended for three total people and Gold for nine, including the
owner. Google catalog entries alone do not enforce family capacity; the reviewed
backend policy does.

## Offers and availability

- Exactly one `trial14d` under each base plan: four offers, all Draft.
- Every offer shows New customer acquisition → **Never had any subscription**
  (app-wide, not product-only).
- One Free trial phase of 14 days, then the ordinary base-plan price.
- Offers run indefinitely, rather than having a temporary campaign end date.
- New base-plan availability tables each show only United States; each offer
  shows 1 of 1 countries/regions. No exhaustive regional export was performed.
- Each new subscription shows exactly two Draft base plans and zero active base
  plans. No product or offer was activated.
- Monthly base plans and their offers carry Google's “Backwards compatible”
  marker. This does not replace either legacy subscription ID.
- Google's saved defaults: monthly grace 7 days / automatic account hold 53
  days; annual grace 14 days / automatic account hold 46 days.
  These provider billing-recovery settings are not an application-created
  seven-day access extension and are separate from the introductory trial.

## Preservation and observations

- Legacy `kinnship_monthly` and `kinnship_annual` still each show one active base
  plan and the previous November 24 update date in the subscriptions list.
  Their detail pages were not reopened in the final pass; no legacy edits were
  performed during creation or verification.
- Silver annual's first offer save stalled. After checking the product page
  showed no offer, the browser resumed creation. Final readback confirms exactly
  one annual `trial14d`, not duplicate rows.
- The previously waived November 20 generic critical payments notice remains
  unresolved. No new actual payments restriction was observed.
- A separate older November 5 notification says to declare trader status by
  February 1, 2027. Its current completion state was not investigated or changed.
- No RevenueCat changes, purchases, listing saves, financial/tax edits,
  activation, release submission, build, OTA or backend deployment occurred.

## Review links

- Silver:
  https://play.google.com/console/u/0/developers/8680283206740043871/app/4975967813648392308/subscriptions/s/kinnship_silver
- Gold:
  https://play.google.com/console/u/0/developers/8680283206740043871/app/4975967813648392308/subscriptions/s/kinnship_gold

## Next separate approvals

Review these inactive records, then approve the exact RevenueCat mapping/setup
scope. Verify whether the inactive plans can be imported, the non-current
offering/entitlement mappings, and Google notification delivery before approving
changes or test purchases. Activation must be a distinct approval: an Internal
Testing track or non-current offering is not an isolation boundary for an
activated Play product.

Resolve/understand account notices before live activation. Keep CHRIS30 inactive.
The store-listing draft remains ready and unsaved.
