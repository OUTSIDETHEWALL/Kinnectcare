# Google subscription replacement increment

Isolated development after `9b66b52`; no merge, deployment, OTA, build, purchase,
RevenueCat mutation or live product activation.

## Implemented behavior

| Existing subscription | Requested change | Installed SDK mode | Customer-facing behavior |
| --- | --- | --- | --- |
| Paid Silver | Gold, monthly or annual | `IMMEDIATE_WITH_TIME_PRORATION` | Gold immediately; Google credits unused paid value as time and adjusts the next renewal date. |
| Trial Silver | Gold | `IMMEDIATE_WITHOUT_PRORATION` | Gold immediately; retain the original trial end, not another trial. |
| Gold | Silver, monthly or annual | `DEFERRED` | Keep Gold until the current period ends; then change to Silver. |
| Same tier | Monthly ↔ annual | `IMMEDIATE_WITHOUT_PRORATION` | No immediate charge requested; preserve the remaining paid/trial period and let Google confirm the next charge and schedule. |
| Exact same product/base plan | No actual change | No purchase | Show “Current plan” and disable checkout. |

Time-value proration was chosen for paid upgrades rather than charging an
app-calculated price difference. Google, not Kinnship, calculates credit and
renewal timing. The Google sheet remains the final confirmation.

Google's same-subscription rules allow `WITHOUT_PRORATION` or
`CHARGE_FULL_PRICE` for these auto-renewing base-plan changes. Do not copy a
generic recommendation to use `DEFERRED` for monthly/annual changes within the
same subscription. Cross-subscription Gold-to-Silver deferral is different.

## Authorization and duplicate-charge safeguards

- Replacements require an explicit `replacements_enabled: true` in the reviewed
  server policy. It defaults OFF. No production flag or policy was changed.
- Require the current original-purchaser sponsor, one verified active/trial
  grant, approved checkout cohort and no pending change/payment/provider grace
  or unresolved legacy review.
- Legacy clients still receive `can_purchase: false` when the tier policy
  applies. New-purchase and replacement permissions are separate.
- Old grant rows lacking new provider-status metadata keep their legitimate
  capacity but do not authorize replacement until reconciliation refreshes them.
- Before replacement, recheck provider evidence through the authenticated tier
  reconciliation endpoint, then reread the binding and family/sponsor state.
- The displayed quote includes source product, period end, trial status, family
  and sponsor revision. Changes invalidate the quote before native checkout.
- The SDK inventory must contain exactly the expected old product/base plan.
  Ambiguous inventory, changed accounts and network failures stop the action.
- Pass the original Google subscription product ID (without base-plan suffix)
  plus an explicit replacement mode. Never retry a rejected replacement as an
  independent subscription.
- Always choose the target paid base-plan option for replacement, even if
  Google's testing override returns another trial. No repeat/stacked trial.
- Successful SDK callbacks still do not grant family access. Reconcile through
  the existing server-side entitlement/ownership/family checks.

## Capacity and safety

Pending/future replacement products do not become current paid capacity.
Deferred Gold remains valid until its verified period ends. At actual Silver
activation, capacity becomes three without deleting family members, accounts,
medication occurrences, historical records or active SOS incidents.
Only the already-approved excess-growth restrictions apply; no new GPS,
medication, check-in or SOS restrictions were introduced.

The screen explains the chosen replacement, selects the existing billing period
initially, distinguishes a trial end from a paid-through date, and shows a
pending billing-change notice while preserving Manage/Restore.

## Verification and remaining gates

- Selected regression coverage: 206 unique frontend tests across 14 suites;
  404 backend tests using disposable local MongoDB (43 existing warnings).
  The final frontend run passed all 14 suites; the last backend status-only
  change was additionally checked with the 30-test tier integration suite.
- Full TypeScript check remains at the same 10 existing diagnostics, with no
  added diagnostic after normalizing line numbers.
- No real or sandbox store purchase, physical-device billing acceptance or
  final signed-in native UI verification is claimed.
- Before enabling replacements, verify Google real-time developer notifications
  to RevenueCat: RevenueCat documents them as required for deferred changes.
- Finish the controlled real-store matrix: trial eligibility without testing
  overrides, all four initial purchases, proration, deferred and same-tier
  changes, cancellation/expiry, acknowledgment, delayed reconciliation,
  restart/reconnect, restoration/original ownership and capacity preservation.
- Pending destination/reversal management remains with Google Play's Manage
  plan; the app deliberately blocks another replacement while one is pending.
- This does not resolve the separate payments-account notice, the existing
  baseline TypeScript errors, or unselected historical FakeDatabase failures.
- Complete independent review and separate backend/catalog/RevenueCat/build/
  test-cohort/release authorizations. Do not infer live activation from isolated
  implementation or passing mocks.

## Sources

- Google replacement modes and same-subscription limitations:
  https://developer.android.com/google/play/billing/subscriptions
- RevenueCat management and deferred-notification requirement:
  https://www.revenuecat.com/docs/subscription-guidance/managing-subscriptions
- RevenueCat Android old-product ID and time-proration guidance:
  https://www.revenuecat.com/guides/revenuecat-android-sdk/subscription-upgrades-and-downgrades
- Provider status and pending-change schema:
  https://www.revenuecat.com/docs/api-v2/subscription-data-model
