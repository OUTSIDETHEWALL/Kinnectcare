# Consolidated development increment — December 4, 2026

**Development only. NOT ready for public activation or submission.**
No production merge, deployment, OTA, native build, store catalog write,
subscription transaction or listing save occurred.

## Source and isolated integration

- Development branch: `fix/silver-gold-billing`.
- Preserved previous billing work at `e3b639c`.
- Merged reviewed main `bb6fb2050fd88724c597c5024536edc2c04d43ed` INTO
  development, not the other way around.
- Local merge commit: `15387780fc729c50eeccd0637076eb16ce4d2315`.
- No conflicts. Reviewed main remains an ancestor.
- GitHub main remained `bb6fb2050fd88724c597c5024536edc2c04d43ed` when checked.
- Native config, dependencies, lockfile, native modules, root onboarding and
  reviewed SOS acquisition/detail/refresh source match that main source.
- Runtime/build selector remains84; no85 reservation, build or upload.

## Implemented in this increment

1. Adapted the existing subscription component to the approved reference:
   both store prices on each card, shared features, correct annual savings,
   billing choices, selected price, restore/manage and responsive stacking.
2. Added numeric SDK price/currency metadata for savings. Never parse localized
   price strings. Missing/incompatible/invalid metadata suppresses savings;
   missing options never become purchasable placeholder products.
3. Removed Android fallback Stripe purchase cards and outbound checkout when
   any Google rollout guard is off or status loading fails. Existing paid
   management/cancellation/resume behavior is retained.
4. Retired `/billing/checkout-session` with an authenticated410 and a plain
   detail string compatible with old clients. This applies to **every caller**,
   not a spoofable Android header. The narrow denial is mirrored in the
   alternate root entrypoint. Existing Stripe keys, provider helpers, status,
   renewals, portal, cancellation, resume and webhooks remain.
5. Added route tests for repeated/concurrent checkout attempts, claimed platform
   bypasses, both intervals, auth and immutable paid/grandfathered account state.
6. Prepared exact listing copy, expiration-safety and promotion proposals for
   review. None was entered, enabled or activated.

## Approved intended store catalog

These are approved DEVELOPMENT mappings, not observed live resources:

| Store identifier | Reference US price | Capacity |
|---|---|---|
| `kinnship_silver:monthly` | $4.99/month |3 total people |
| `kinnship_silver:annual` | $49.99/year |3 total people |
| `kinnship_gold:monthly` | $9.99/month |9 total people |
| `kinnship_gold:annual` | $99.99/year |9 total people |

RevenueCat offering `silver_gold_v1`; entitlements `kinnship_silver`,
`kinnship_gold`; packages `silver_monthly`, `silver_annual`, `gold_monthly`,
`gold_annual`. Verify actual provider availability/imports before writes.

The current RevenueCat read-only observation returned only the legacy Google
products, `kinnship_pro`, and current offering `default`; it did not establish
that new-tier catalog resources exist. Do not replace the old current offering
or attach new tiers to the old unlimited entitlement.

## Verification

- Backend: **396 passed**,43 warnings. Includes actual owned/disposable loopback
  Mongo transactions, tier policy/repository/routes/capacity, renewal, Stripe
  webhook reconciliation, invitation/removal deadline and SOS suites.
- Billing/UI frontend run: **87 passed** across6 suites.
- SOS/onboarding/purchase-adapter run: **123 passed** across12 suites.
  These runs overlap on the purchase adapter; do not sum them as unique tests.
- Full TypeScript check: **not clean**. The same10 diagnostics matched the
  saved unchanged-source baseline after normalizing shifted line numbers:
 2 root-layout tuple errors,6 existing rollout-test implicit-any errors, and
 2 existing GPS/tracing test typing errors. No new diagnostic was introduced.
- Older FakeDatabase limitations from the previous broader family unit-test
  report are not declared fixed by this selected passing transaction run.
- Screenshots inspected at412px and360px widths. These are real component
  renders with clearly labeled synthetic local data, **not live store prices,
  authenticated purchase success or physical Android acceptance**. The yellow
  fixture notice is not part of the production component.
- Short/full listing draft:61/2059 characters, within Google's published
 80/4000 limits.

## Remaining gates

1. **Console access:** one sign-in handoff returned a Google error; current
   authenticated listing fields, draft save/review separation, catalog/trials,
   version-code ceiling and Publishing overview are NOT VERIFIED.
2. **UI/text:** owner must approve implemented screenshots and exact listing
   drafts. Do not save any text before approval.
3. **Catalog/trial:** independently verify all four real prices, eligibility for
   the14-day trial, mappings, supported regions and preserved legacy products.
4. **Real store behavior:** purchase/restore, repeated taps, account switching,
   restart/reinstall, provider delays/grace, renewal/cancel/expiry and protected
   family/SOS behavior remain real-store acceptance gates. Synthetic server
   snapshots are not substitutes.
5. **Plan changes:** paid-tier replacement is deliberately disabled in current
   server/client policy until supported store timing/proration and duplicate-
   subscription protections are implemented and independently accepted.
6. **Expiration safety:** the feature-specific proposal is unimplemented;
   no medication/check-in/GPS/SOS restriction or seven-day grace was activated.
7. **Final binary:** prepare the next available version only after readiness;
  85 is acceptable if Console confirms availability. Embed completed JS and
   validate fresh install and existing-user upgrade before seeking production
   submission. Separate build, catalog and release authorization is required.
8. **Promotion:**30-day store promo planning is separate and nonblocking.
   `CHRIS30` remains inactive.

Companion drafts:

- `consolidated-store-listing-draft.md`
- `consolidated-expiration-and-promotion-proposal.md`

The older foundation/setup notes describe staged work. This status and the
connected-increment document supersede their historical “not wired” wording;
no historical test count is being reported as a fresh result.
