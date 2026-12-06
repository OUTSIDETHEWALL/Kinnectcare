# Catalog preparation and purchase safeguards increment

## Scope and current gate

Continue isolated work on `fix/silver-gold-billing` after `3ecb659`.
The owner authorized inactive Google catalog creation only after investigating
the payments notice. Its exact requirement/impact remains unresolved; no
Google products, base plans or offers were created in this phase.
The generic notice is not evidence of a confirmed publishing or billing block.
Production Build 83, the existing Build 84 artifact, billing configuration,
legacy subscribers, RevenueCat default and store listing were unchanged.

## Development changes

- Read actual Google `subscriptionOptions` rather than infer a trial from a
  generic introductory-price field or a hardcoded promise.
- Select only the reviewed `basePlanId:trial14d` offer when Google returns it
  with the expected single 14-day free phase and recurring plan price/period.
  Otherwise disclose the returned base plan without inventing trial eligibility.
- Explicitly purchase that subscription option. Do not let SDK default
  longest-trial selection apply CHRIS30 or another developer promotion.
- Validate product/base-plan identity, currency, price, recurring period and
  phase structure; reject unexpected metadata instead of silently substituting
  another paid offer.
- Compare phase values, not object identity: native decoding can produce
  separate objects for `freePhase`/`fullPricePhase` and `pricingPhases`.
- Carry the displayed quote to checkout. If returned terms, eligibility,
  price or currency changed, stop and require a refreshed plan screen.
- Before a new tier purchase, invalidate the SDK's customer-info cache and
  check existing active subscriptions. This is a **deny-only** guard against a
  purchase whose backend reconciliation failed; SDK data never grants access.
  A network error blocks another purchase rather than risking another charge.
- Keep fresh authenticated identity checks across asynchronous calls. Reconcile
  through the existing backend after store completion.
- No layout redesign, new native modules, dependencies or backend permission
  changes. Legacy purchase/restore/cancellation paths remain separate.

## Important limitations

This increment does **not** enable paid-tier replacement. The existing backend
still denies another new purchase for an existing paid tier. Positive
Silver-to-Gold and Gold-to-Silver replacement require original-purchaser
authorization, explicit old-product replacement information, selected
store-supported adjustment modes and real-store acceptance. Do not bypass that
guard to test the UI.

Google remains the eligibility authority. Returned metadata can be cached;
an explicit offer's final checkout can still fail. Never retry that failure
as a paid base plan. App-wide Google eligibility does not identify one person
across multiple Google accounts or encode previous Stripe history.

Play pending-payment handling, delayed webhook/reconciliation recovery and
cross-account restore still require actual store acceptance. No real or
sandbox purchase was performed. No physical-phone UI acceptance is claimed.

## Verification

- Frontend: **179 tests passed across 13 distinct suites**:
  76 in terms/controller/UI/pricing/recovery; 103 in legacy checkout,
  invitations/onboarding and SOS compatibility.
- Backend: **396 passed, 43 warnings**, using disposable local MongoDB:
  billing/Stripe retirement, tier capacity and persistence, invitations,
  removal rollback, SOS capture/history/refresh settlement.
- Full TypeScript check: **10 existing diagnostics**, exactly matching the
  prior normalized baseline. No new diagnostics. This is not a clean typecheck.
- Historical unselected FakeDatabase family-test failures were not corrected
  or claimed fixed by this selected run.
- Real Google purchase, upgrade/downgrade, trial eligibility, renewal/expiry,
  cancellation and restore acceptance remain pending.

## Unchanged external configuration

RevenueCat authenticated reads again returned only the two legacy Google
products, existing Test Store products, `kinnship_pro`, and current `default`.
No RevenueCat write call was made. Exact future setup instructions are in
`revenuecat-silver-gold-setup-checklist.md`.

Proposed short/full store descriptions remain ready for owner review in
`consolidated-store-listing-draft.md`. No text was entered, saved or submitted.
No merge, deployment, OTA, Android build, upload, live activation, grandfathering
cutoff/backfill, subscription transaction or production-data edit was performed.
