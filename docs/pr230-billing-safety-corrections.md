# PR 230 — focused safety corrections

## Scope and authority

Development-only follow-up to reviewed commit
`a5b76c5131341c53ddc945c4f3691a427c343abb`. Keep the existing draft PR and
isolated branch. No merge, deployment, native build, upload, purchase, catalog
activation, webhook enabling, production settings or production-data changes.
The December 9 target remains conditional on safety and acceptance.

## Diagnosis, correction and confidence

1. **Critical — billing history concurrency.** An initial account read could
   precede another completed verification, yet its stale history was later
   projected and saved. Context now starts after lease acquisition, using the
   lease-winning account; paid/trial/restoration projection uses the fresh
   account inside the committing family transaction on every retry. The final
   lease-token/expiry guard remains mandatory. Provider I/O stays outside that
   transaction. Lost leases roll back history and purchase-owner reservations.
2. **High — repeated trial protection.** Missing-provider fallback ignored the
   already consumed trial window. Every trial fallback is now capped by the
   original confirmed trial expiration. An empty provider result cannot
   establish an unconfirmed unpaid-trial application window. Verified store
   access/grace is still honored. No full-access courtesy for unpaid trials;
   at most one seven-day SOS-only window per account/environment.
3. **High — routine welfare GPS.** Acknowledgment exemption also admitted an
   optional ordinary member-location update. The shared optional location
   writer now checks routine billing access, independently of acknowledgment.
   A billing-verification 503 skips optional GPS without failing the receipt.
   Existing consent/lifetime and coordinate predicates remain intact.
   Incident-bound location retains its separate authorization path.

**Confidence: high** for the automated server/transaction behavior. This is
not physical-phone, Google purchase, live webhook or public-release acceptance.

## Regression evidence

Before production-code changes, the added cases reproduced stale paid/trial
history loss, reopening a consumed trial window, and restricted welfare GPS.
A corrected restoration interleaving was additionally run with the reviewed
Google reconciler loaded from Git in memory: all three paid/trial/restoration
cases fail against the reviewed implementation. No production database was used.

- **Final focused backend: 104 passed.** Includes all 29 repaired consent/history
  cases, exact expiration boundaries, repeated/missing/delayed trial evidence,
  restoration, independent environment consumption, unchanged legacy Stripe,
  concurrent lock contention and real transaction rollback after lease loss.
- Real endpoint assertions verify welfare acknowledgments remain successful at
  days 7 and 14 without saving their routine GPS. The authorized subject's active
  SOS can still update GPS at both stages; another relative's SOS cannot unlock
  it, and sharing withdrawal is not overridden.
- **Broad backend: 941 passed, eight failed.** This run preceded one additional
  environment-isolation case, included in the final 104-pass focused run.
  All eight residual failures reproduce on unchanged reviewed source.
- **Frontend: 36 suites, 526 passed** across two non-overlapping selections.
  Billing, SDK purchases, approved screen, root/startup, onboarding/invitations,
  SOS/navigation, medication, GPS and tracing assertions passed.
- **TypeScript: zero diagnostics**, formerly ten. The production navigation
  annotation emits identical JavaScript to the reviewed source.
- **Tracing assertion repaired:** retain instrumentation-marker checks for
  instrumentation transforms, and assert both supported archive roots for the
  independent Hermes extraction transform. Idempotence checks remain.
- The initial broader frontend run exposed **50 missing-hook fixture failures**.
  Two safe-area mocks now expose the real hook used by the billing notice; no
  application behavior or assertion was removed. The final 526 cases pass.

### Eight residual baseline failures — not suppressed

| Test | Classification |
|---|---|
| `test_sos_history_transfer.py::test_resolution_change_during_transfer_retries_and_blocks` | Direct out-of-fence database mutation returns 200 rather than expected 409. |
| `test_sos_history_transfer.py::test_concurrent_dependent_insert_after_snapshot_must_block` | Direct dependent insert bypasses cooperative family fencing; expected 409 is not observed. |
| `test_family_member_removal.py::test_remove_account_then_reinvite_same_email` | Older fake database lacks `email_link_identities`. |
| `test_family_member_removal.py::test_solo_group_creation_fails_if_user_was_not_moved` | Older fake lacks transaction/client support. |
| `test_family_member_removal.py::test_family_administration_ignores_stale_user_role` | Older fake lacks transaction/client support. |
| `test_family_roles_reminder_permissions.py::test_reminder_administration_uses_authoritative_owner_and_family_scope` | Older fake lacks transaction/client support. |
| `test_family_roles_reminder_permissions.py::test_only_target_member_can_complete_reminder` | Older fake lacks transaction/client support. |
| `test_family_roles_reminder_permissions.py::test_member_mutation_routes_enforce_owner_or_self_over_http` | Older fake lacks transaction/client support. |

Both concurrency probes also fail on deployed-source commit
`bb6fb2050fd88724c597c5024536edc2c04d43ed`. They do not exercise the supported
fenced mutation endpoints. This correction neither fixes nor weakens those
probes. The six other fixtures still prevent their own safety assertions from
running; the broader gate is not described as wholly green. Existing real-Mongo
family/owner/consent/capacity and SOS regression coverage remains important.

## Compatibility and complete-PR recheck

Legacy Google renewal and legacy Stripe entitlement paths were not migrated
into Silver/Gold expiration. Existing subscriber/renewal/restoration regression
tests passed; production records were not used as writable fixtures. No
dependency, key, native plugin, runtime, package, signing, catalog or release
configuration changed in this correction. The navigation edit is type-only.
The preserved billing branch was not advanced.

Recheck the complete PR against main, not just this delta. Prior consolidated
changes remain: server-verified tier entitlement/capacity, grandfathering and
public/Sandbox separation, approved subscription UI, notifications/recovery,
and retirement of **new** Stripe checkout while management/renewals remain.
Flags-off deployment is therefore not a no-op for new purchases.

## Recommendation and next approval

**GO for final read-only pre-merge review and controlled backend preflight.**
The three identified correction blockers are covered and the requested 29
fixtures, ten typing diagnostics and tracing assertion are repaired. The eight
older failures remain explicitly reported, not silently accepted as passing.

**NO-GO for public billing activation or release acceptance today.** Separate
owner approval is still required for merge and exact-source backend deployment,
then a verified tier-capable rollback artifact/configuration before paid-tier
activation. Cohort environment routing, store/trial readiness and webhook
delivery require their own checks and authorization. Real Google license
purchases and physical safety/onboarding acceptance remain outstanding.

The new environment must use Production as its default and explicitly select
the approved account AND its current approved family for Sandbox. Public
purchases stay disabled during cohort testing. Preserve existing entitlements,
the production database, grandfather cutoff rules and active incidents.
Do not roll tier customers back onto the pre-tier backend.
