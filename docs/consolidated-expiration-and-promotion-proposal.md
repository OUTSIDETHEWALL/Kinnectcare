# Expiration safety transition and 30-day promotion — PROPOSAL ONLY

These are decisions for owner review, not activated policy. No safety feature
restriction, application grace extension or promotional entitlement was enabled.
The existing isolated financial-state/capacity infrastructure is not evidence
that the whole release has passed real-store acceptance.

## Financial transitions

- **Active trial/paid:** honor independently verified Google/RevenueCat access.
- **Auto-renewal canceled:** remain active through the verified paid-through
  instant. Do not treat `will_not_renew` as immediate expiration.
- **Verified provider grace:** honor the actual store/RevenueCat grace state and
  its bounded, verified entitlement; do not invent an application grace period.
- **Paid-through reached/provider status uncertain:** refresh authoritative
  provider evidence; show verification pending. Do not label a customer
  definitively expired merely because a webhook is late. Do not renew a paid
  grant indefinitely from stale local state.
- **Verified expired/revoked:** end the paid grant, show restricted status and
  preserve all accounts, relationships, records and the approved grandfathered
  baseline. No unapproved seven-day extension.
- **Restored/renewed:** authenticated, original-purchaser-bound backend
  verification restores current rights; an SDK callback or typed promo code is
  not sufficient. Resume future work once, not a backlog of missed alerts.

Revocation/refund/account ownership cases must remain distinguishable from an
ordinary end-of-period cancellation.

## Feature-by-feature proposal requiring explicit approval before implementation

| Feature | Proposed verified-expiration behavior | Safety consequence / required gate |
|---|---|---|
| Active or unresolved SOS | Never expire, hide, resolve or stop delivery because payment ended. Keep incident authorization, location and acknowledgment/resolution behavior intact. | Losing a live emergency is unacceptable. All emergency exceptions remain incident/member/consent scoped. |
| New SOS | Preserve an emergency path and explicit SOS GPS acquisition for existing accounts even in restricted state; do not use it to reopen routine tracking or unrelated family access. | Do not prevent someone from requesting help because of a billing event. Test correct recipients and expired-family privacy explicitly. |
| Routine GPS sharing | After a separately approved transition notice, pause new non-emergency family tracking for accounts outside their remaining valid access. Preserve saved history and consent; never delete relationships to implement this. SOS-specific capture remains available. | A caregiver must not mistake paused updates for a live location. Explicit paused-status UI and stale-age indication are required before this restriction can ship. |
| Medication reminders | Preserve personal device reminders and history. Propose restricting new paid caregiver automation/setup after verified expiry, not canceling a current dose or already-reserved missed-dose escalation. Do not silently stop future server coverage without an acknowledged caregiver handoff. | A silent reminder/alert gap can cause harm. The exact future-occurrence cutoff, acknowledgment and paused-coverage notice require owner approval and race/retry testing. No cutoff has been enabled. |
| Daily check-ins | Complete an already-started occurrence and its existing safety escalation. Propose blocking new paid schedules/automation only after a clearly acknowledged coverage transition. Preserve personal check-in history. | An expected but missing missed-check-in alert is unsafe. The same explicit handoff/cutoff gate applies. |
| Family membership/access | Preserve the family and every membership record. Block growth beyond verified3/9 capacity or the permanent two-person grandfathered baseline. Any restriction on which existing members retain routine shared access must use explicit owner selection/consent, not automatic deletion or identity reassignment. | An over-capacity family must not lose records or access to an unresolved SOS. The selection and view-only recovery UI must be approved before enforcing member-specific access restrictions. |
| Restore/renewal and management | Keep restore, current-subscription management, account recovery and original-purchaser verification available while restricted. Resume future authorized work after server verification; never replay old care occurrences. | Otherwise customers cannot recover safely. Repeated restore, late webhook and account-switch scenarios must pass. |

The boundary is **not indefinite unrestricted paid access**: the financial grant
ends at the actual verified entitlement boundary, capacity growth stops, and
restricted status is explicit. However, safe limits on ongoing shared safety
services require the above transition UI and tests, not a hidden switch.
If these rules are not approved, implemented and accepted, broad activation of
new-tier expiration restrictions remains BLOCKED. Do not solve that blocker by
deleting family members or granting another seven days.

## 30-day promotion planning — not a primary-release blocker

Recommendation: for a single invited tester/customer, prefer a **one-time
Google Play subscription promo code** for Gold's approved monthly base plan,
with a30-day promotional trial, rather than a broadly reusable `CHRIS30` code.
`CHRIS30` remains inactive. Do not create or distribute any code yet.

Official Google guidance inspected December4,2026:
https://support.google.com/googleplay/android-developer/answer/6321495?hl=en

Confirmed:

- Subscription promotional trials may be3–90days;30days is supported.
- The product's **backwards-compatible base plan** is used. Explicitly verify
  Gold monthly is the intended plan; do not change that designation casually.
- The promo trial **replaces**, rather than stacks with, the normal offer trial.
- One-time codes can be redeemed by new/current/previous subscribers, subject
  to Google's actual redemption and subscription state rules.
- A custom code is limited to never-subscribed customers and requires
  2000–99999redemptions; it is a poor one-person control.
- Google requires in-app promotions handling for subscription promotions.
  Existing native billing capability alone does not prove redemption/restore
  works with our authenticated RevenueCat identity and backend binding.

Before a separately authorized promotion:

1. Verify live product/base-plan/offer configuration, eligible account/region,
   payment environment and actual post-trial renewal price.
2. Decide who may redeem, start/end dates, code count, cancellation terms and
   consented post-trial billing. Do not confuse store promotion with complimentary
   non-renewing access.
3. Test Play redemption, app return, authenticated sync/restore, RevenueCat
   mapping, backend verification and exact30-day expiry in the approved store
   testing environment. Do not grant rights for a locally accepted string.
4. Verify the normal14-day offer is replaced, not extended to44days; preserve
   existing subscribers and avoid creating a second subscription.
5. Obtain separate creation/activation/distribution approval. If the specific
   promo flow is not verified, defer it without delaying the primary release.
