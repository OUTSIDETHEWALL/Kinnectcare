# Google Play billing renewal correction — review and rollout

Status: source correction only. No merge, deployment, configuration changes,
OTA, native build, purchase, cancellation or production data repair is authorized.
The installed Build 83 runtime remains `1.3.1-diagnostic83`; no client changes
or new Android permissions/native dependencies are required.

## Root cause and scope

The backend projected paid access through the last authoritative expiration,
but polled each RevenueCat identity only every five minutes. A renewal occurring
at that boundary could be active in RevenueCat while local access was expired.
This affects normal monthly/annual boundaries too, not just accelerated tests.

Changes:

* `backend/google_billing.py`: bounded authoritative expiration checks;
  per-process shared tasks plus existing Mongo lease across processes;
  negative-result/failure cooldown; total provider timeout; expiration-aware
  polling; strict raw-body HMAC validation and safe event-shape handling;
  duplicate inbox suppression and per-batch identity coalescing.
* `backend/billing.py`: async family limits and status resolve expired Google
  purchasers before an unpaid decision. Existing valid Stripe/Google family
  access short-circuits the provider. Sync helpers remain pure projections;
  no server endpoints call them directly. Stripe management and webhook
  behavior are unchanged.
* `backend/tests/test_google_billing_renewal_continuity.py`: targeted acceptance
  using synthetic RevenueCat and disposable loopback MongoDB, including actual
  billing-status and SOS handlers with delivery mocked.

No SOS, location, medication, check-in, onboarding, family membership, mobile
billing, or Stripe subscription mutation code was changed.

## Access and provider-outage policy

An already valid verified grant continues only until its recorded expiration.
A previously verified purchaser reaching expiration gets an authoritative
recheck, not an automatic extension or a client-asserted renewal.

* Provider snapshot: total five-second budget, including pagination/products.
* Access request: six-second response budget. Concurrent local callers share
  the same task; client disconnection does not cancel another caller's check.
* Cross-process callers join the existing Mongo reconciliation lease. The
  existing two-minute abandoned-lease expiry is retained; they return unavailable
  rather than claiming Free if that lease cannot resolve within the request budget.
* An authoritative negative result is cached for 15 seconds. A check made
  before expiry cannot suppress the first check after expiry.
* Failed verification preserves the mirror and stores a 15-second retry
  cooldown. An expired grant with unknown provider state yields HTTP 503,
  not an authoritative Free response and not paid access.
* A verified expired/refunded/revoked subscription does not grant access.
* SOS/authentication/location paths never await billing verification.

**No outage grace or automatic access extension was introduced.** This is the
safe default pending an explicit product decision. Event delivery and provider
responses can be delayed; a provider outage or stale authoritative response
cannot be reconciled into guaranteed uninterrupted access without a separately
approved bounded grace policy. Do not claim that limitation is eliminated.

Recommendation: use event-driven authoritative reconciliation, boundary-aware
polling, and on-demand recheck together. Retain fail-closed behavior during
unknown expired states for this release. If temporary continued access during
outages is desired later, specify an explicit maximum lease, eligible previously
verified purchasers, revocation exclusions and audit evidence before approval.

## Webhook verification

Official documentation reviewed November 29, 2026:

* <https://www.revenuecat.com/docs/integrations/webhooks>
* <https://www.revenuecat.com/docs/platform-resources/server-notifications/google-server-notifications>
* <https://developer.android.com/google/play/billing/lifecycle/subscriptions>

Current RevenueCat documentation describes HMAC signing compatible with this
backend. This supersedes the earlier general incompatibility concern; the actual
dashboard control and configured delivery still require verification.

Endpoint: `POST https://kinnectcare-production.up.railway.app/api/billing/google/webhook`

Required authentication:

* `Authorization` must exactly match `REVENUECAT_WEBHOOK_AUTH`.
  Recommended configured value format: `Bearer <cryptographically random secret>`.
  Keep the existing value unless separately authorizing a coordinated rotation.
* `X-RevenueCat-Webhook-Signature: t=<unix_seconds>,v1=<hex_digest>`
* HMAC-SHA256 of `<timestamp>.<raw_body>` using the signing secret; five-minute
  clock tolerance, constant-time comparison, no duplicate signature fields.
* Maximum request body 256 KiB. Validate event ID, purchaser, app and environment.
  No full webhook payload/subscriber attributes are stored.

Select the Kinnship Google Play app, initially Sandbox only. Enable subscription
events: INITIAL_PURCHASE, RENEWAL, CANCELLATION, UNCANCELLATION, EXPIRATION,
BILLING_ISSUE, PRODUCT_CHANGE, SUBSCRIPTION_PAUSED and SUBSCRIPTION_EXTENDED
where selectable. The adapter also accepts REFUND and
TEMPORARY_ENTITLEMENT_GRANT as hints if delivered. Irrelevant event types are
ignored; they cannot confer access. Transfers are not an access-grant mechanism.

Accepted events enter a durable inbox; the existing 30-second worker processes
them. Every event-driven grant/revocation comes from a fresh RevenueCat REST
snapshot, never event ordering or a webhook's claimed entitlement. Duplicate IDs
are ignored, and a batch of events for one purchaser shares one reconciliation.
Failed processing is retried after 30 seconds without overwriting a grant.
The same periodic worker remains a fallback if events are missing.

## Required external configuration — do not perform without authorization

### Essential for this correction's deployment

1. Review/merge the exact PR revision manually, after test approval.
2. Keep all existing Stripe variables, customer records and webhook unchanged.
3. Keep Google purchases tester-scoped: existing exact user AND family allowlists,
   `GOOGLE_BILLING_ENVIRONMENT=sandbox`, and existing purchase-switch state.
   This PR does not authorize a public Google checkout rollout.
4. Retain `GOOGLE_BILLING_ENABLED=true`,
   `GOOGLE_BILLING_RECONCILIATION_ENABLED=true`,
   `GOOGLE_BILLING_ORIGINAL_OWNER_CONFIRMED=true`,
   `GOOGLE_BILLING_EMERGENCY_ACCESS_DISABLED=false`.
5. Retain existing RevenueCat project, Google app, entitlement, product mappings
   and REST secret. REST permissions remain read-only customer subscriptions,
   active customer entitlements and product reads; no extra write permission.
6. Authorize and deploy only the pinned reviewed backend commit.

No new environment variable is needed for expiration-aware access checks or
worker scheduling. No worker process/service is added.

### Needed to operate the event-driven protection

7. Keep the RevenueCat webhook Disabled while configuring/verifying it.
8. Verify the actual integration exposes **HMAC webhook signing**. Under separate
   configuration authorization, enable signing, securely copy its one-time
   generated secret to Railway `REVENUECAT_WEBHOOK_SIGNING_SECRET`. Never paste
   it into chat or commit it. Do not invent an unrelated local signing secret.
9. Ensure RevenueCat's authorization header exactly matches Railway's existing
   `REVENUECAT_WEBHOOK_AUTH`. Configure the endpoint/app/Sandbox event filter.
10. Apply the authorized Railway secret configuration deployment on the reviewed
    backend; confirm health before enabling webhook delivery.
11. With separate approval, enable delivery and send RevenueCat's non-purchase
    TEST event to verify authentication/HTTP response. An irrelevant TEST event
    is acknowledged/ignored and must not create a grant. A dashboard test proves
    transport/authentication, not subscription lifecycle acceptance.

REST boundary checks work without webhooks; enabling authenticated delivery is
recommended before declaring renewal-continuity rollout accepted.

### Strongly recommended upstream reliability configuration

Verify Google Play RTDN → RevenueCat separately. It is not the same as
RevenueCat → Kinnship webhook delivery. Configure the appropriate Google Cloud
Pub/Sub topic/service permissions and Play Monetization setup only with explicit
authorization, following RevenueCat's current instructions. A separately approved
Play test notification and fresh RevenueCat “Last received” timestamp establish
transport, without buying anything. RTDN is not required for the REST-only
correction to function, but materially reduces provider reporting delay.

## Database and operational checks

No production data migration or GPS/billing record backfill. Existing indexes:
unique sparse `users.google_billing_id`, `users.google_billing_next_check`,
`google_billing_events(done,next_attempt)` and Mongo `_id` uniqueness for
purchase-owner and event records. No additional index is required.
`google_billing_retry_after` is an optional failure-cooldown field, ignored by
older binaries. Existing grants, identities and purchase-owner records remain
compatible. Both current Build 83 clients and Stripe clients remain compatible.

The worker remains part of backend startup, with a 30-second cycle, 25-item
batches and normal five-minute polling shortened near verified expiration.
No new scheduler setting is required.

Use existing Railway logs and read-only records to monitor:

* Verification completions and deferred failures (exception class only).
* Billing-status HTTP 503s near expiration.
* Due users/inbox events that are not being processed, retry counts and
  `checked_at`/`next_check` advancement.
* Differences between verified provider expiry and the stored mirror.

Existing logs are available; an external alert rule is not automatically created.
Use current monitoring for the controlled rollout; dedicated automated alert
rules are an optional operational improvement, not a new code requirement.
Never log credentials, purchase tokens, raw webhook bodies or location data.

## Google acknowledgement — NOT VERIFIED

RevenueCat delegates purchase completion to its SDK, but this is not explicit
Google acknowledgement evidence. The available RevenueCat subscription record
does not expose `acknowledgementState`.

The workspace `PLAY_SERVICE_ACCOUNT_JSON` exists but could not be parsed as a
service-account JSON object (including checks for JSON-string/base64 wrapping).
No credential was displayed, edited or replaced; no Google acknowledgement
request was sent. This does not establish any problem with the separate service
credentials already configured inside RevenueCat.

Precise read-only procedure with a valid authorized service account:

1. Obtain an OAuth token using the Android Publisher scope, in memory only.
   Confirm existing Play permissions permit order and subscription reads.
2. Use the verified Google order identifier already recorded by RevenueCat:
   `GET https://androidpublisher.googleapis.com/androidpublisher/v3/applications/app.kinnship.client/orders/{orderId}`.
3. Read `purchaseToken` from that response in memory only; do not log or persist it.
   If test-order lookup is unavailable, use authorized raw transaction evidence
   or the existing SDK/RevenueCat purchase record's secure token access instead.
4. `GET https://androidpublisher.googleapis.com/androidpublisher/v3/applications/app.kinnship.client/purchases/subscriptionsv2/tokens/{purchaseToken}`.
5. Inspect `acknowledgementState`:
   `ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED` = PASS.
   Pending state is explicit non-acknowledgement at observation time; assess
   purchase age before declaring a failure. A timely post-purchase pending
   response alone is not a failed acknowledgement.
6. Retain only the redacted result, observation time, test flag, product and
   expiration. Never POST to an acknowledge endpoint to “verify” it.

For a future separately authorized test, perform this read soon after purchase
and normal SDK completion, before cancellation/expiration limits evidence
availability. No new purchase or credential request is authorized by this PR.

Google reference:
<https://developers.google.com/android-publisher/api-ref/rest/v3/purchases.subscriptionsv2>
and <https://developers.google.com/android-publisher/api-ref/rest/v3/orders>.

## Controlled deployment and rollback (approval required)

1. Record the then-current healthy Railway deployment ID, source SHA and safe
   configuration fingerprint. Do not assume a previously recorded artifact is
   still current. The last verified artifact during this work was
   `c17a490d-d28c-4949-b44e-884c067d1251`,
   source `e1d1b431b6feac4848d4ab0973def2907e491487`.
2. Confirm production database and Google/Stripe configuration unchanged.
3. After owner merge/approval, authorize the exact new backend SHA separately.
   Use the established official one-off exact-SHA deployment method, root
   `backend`; verify Railway receipt `meta.commitHash` equals that SHA. Do not
   edit persistent source pins or enable automatic deployments.
4. Verify startup, HTTP 200 health and worker/index initialization.
5. Read-only verification: Stripe subscription/family intact, expired isolated
   tester remains Free, no new entitlement/identity transfer, worker advancing.
6. Configure/test webhook transport only under the separate authorization
   described above. No OTA/native build is needed.
7. A new controlled purchase/renewal test requires separate authorization.
   Inspect actual paid → renewed → cancelled-with-paid-time → expired states;
   do not accept mocked tests as physical Play renewal acceptance.

If startup, commit receipt, Stripe access or ownership verification fails, stop
and restore the exact previously captured healthy Railway artifact. No database
rollback, owner-record deletion, Stripe edits or manual grants are required.
If webhook delivery had been activated, coordinate an explicitly authorized
disable before restoring a backend unable to process that configuration safely;
preserve its inbox and all purchase-owner records.

## Validation and release gates

Run only the four focused billing/SOS test files identified in this PR.
Tests prohibit non-loopback socket connections before collection, mock billing
providers, and opt in to disposable local MongoDB. No live purchase or push
delivery is performed.

Final focused run: **128 passed, 0 failed, 0 skipped**, with zero external socket
connection attempts. The 43 warnings are existing FastAPI lifecycle, multipart,
crypt and event-loop deprecation warnings. Files:

* `backend/tests/test_google_billing.py`
* `backend/tests/test_google_billing_renewal_continuity.py`
* `backend/tests/test_billing_webhook_reconciliation.py`
* `backend/tests/test_sos_optional_location.py`

The initial run had 119 passes and five failures in new test fixtures:
comparisons used pre-BSON microsecond timestamps, and per-purchaser request
counts included an unrelated fixture account's scheduled poll. Fixtures were
corrected to compare persisted BSON records and isolate that unrelated poll;
production safeguards and acceptance assertions were not weakened. The
intermediate run passed all 124 then-present tests. Four additional endpoint,
isolation, malformed-provider and cancellation tests passed in the final run.

Acceptance coverage includes all requested categories: purchase, pre/post-expiry
renewal, 100 simultaneous checks, cross-process lease joining, missing/duplicate/
out-of-order webhooks, bad signatures/replays/malformed events, provider timeouts,
outage recovery, cancellation with paid time, final expiration, refunds/revocation,
wrong purchaser/family, cross-account isolation, Stripe preservation, actual SOS
handler independence and bounded per-purchaser API traffic.

Source review/test completion is not production authorization. Launch remains
conditional on approved backend rollout, renewal-continuity acceptance,
explicit acknowledgement evidence, and separately approved public billing
configuration. The independent locked-screen audible SOS launch blocker remains
unresolved and is not tested or changed by this correction.
