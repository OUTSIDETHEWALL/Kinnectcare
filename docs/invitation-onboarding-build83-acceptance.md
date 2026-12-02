# Build 83 invitation onboarding: release and acceptance

## Scope and compatibility

Backend verified-email discovery, explicit joining confirmation, one invitation
email CTA, and the existing Android landing-page fallback only.
Android package `app.kinnship.client`, production channel,
runtime `1.3.1-diagnostic83`. No native module, dependency, schema migration,
new worker, billing flag, app-link domain or production setting change.

Authentication can still require a separate secure sign-in email. The recipient
never needs to retrieve the original invitation again after signing in.
Discovery is performed only after the existing device-bound mailbox proof passes.
The new OTA opts in with `discover_invitations: true`; older OTAs retain the
previous authentication contract. Deploy and verify the backend BEFORE the OTA.

The new flow retains the unconsumed, expiring authentication credential while
showing choices. New accounts and family membership are created only after the
person explicitly confirms their selected invitation and supplies a name.
Existing accounts can continue without joining. Joining uses the existing
transactional membership/ownership/care-record checks and 10-second family-transfer
budget. It does not enable location sharing.

## Automated checks

Run the offline email-link, invitation-discovery, resend and presentation tests,
and the opt-in loopback MongoDB email-link and invitation-removal integration
suites. These use synthetic data, never a production URI.

Run the frontend email callback, email-link proof, invitation sign-in, terminal
navigation, install-referrer, consumed/pending invitation, permission-recovery
and invitation-delivery suites. Run targeted ESLint and repository TypeScript.
Report existing baseline failures separately; do not fix unrelated code.

## Physical acceptance: not yet performed

Use explicitly authorized test identities and a spare test phone for reinstall
checks. Do not uninstall the app from an active caregiver/senior phone or remove
real family members merely to run these checks.

1. **Installed, signed in:** send one invitation to the signed-in recipient.
   Check one prominent "Join [Inviter]'s Family" email button. Tap it, confirm
   invitation presentation, and verify no membership changes before Join.
2. **Installed, signed out:** open that invitation, complete secure sign-in on
   the same phone, and confirm the invitation is presented without reopening the
   original invitation email. Joining must be explicit.
3. **Not installed, existing account:** on the spare test phone, tap the original
   invitation button in Gmail. Verify Android/Chrome reaches Play or shows usable
   manual Open/Google Play actions if automatic navigation is blocked.
   Install the approved production Build 83 binary from Play. Open normally;
   sign in using the invited email, without revisiting the original invitation.
   The correct invitation and current-to-target family change must be shown.
4. **Not installed, genuinely new account:** repeat with a new approved mailbox.
   No invitation context needs to arrive locally. After mailbox verification,
   enter the person's name and confirm the family. Do not offer independent
   family creation while a valid incoming invitation is available.
5. **Wrong account:** a different verified mailbox must not see or accept that
   invitation. Never silently switch the signed-in identity.
6. **Multiple invitations:** show all valid choices, preselect none, and join
   only the expressly selected family.
7. **Revoked/expired/changed family:** revoke/expire an invitation or change its
   owner in an isolated test environment between preview and confirmation.
   Joining must fail without account/member/history partial writes.
8. **Interruption:** background/reopen during confirmation, interrupt networking,
   then retry. No silent join, duplicate membership or lost original-email
   dependency. If the one-time sign-in link was consumed but its response lost,
   request a fresh sign-in link; current membership is authoritative.
9. **Consent and protected navigation:** location sharing remains off for newly
   joined accounts until explicit consent. Do not redirect medication or SOS
   navigation into an invitation. No real SOS test is part of this acceptance.
10. **Browser fallback:** verify Chrome automatic intent, blocked automatic intent,
    and Samsung Internet manual fallback. Email scanners/GET requests must not
    accept or consume either invitation or sign-in credentials.

Do not claim fresh-install routing is accepted from unit tests, compiled
manifest declarations or the domain association response alone.

## Controlled release sequence: separate authorization required

1. Review PR and all relevant checks; Charles approves any merge.
2. Resolve the previously observed unexpected merge-time Railway deployment
   trigger before merging; do not assume merges cannot release.
3. After merge, verify exact main SHA/backend-tree parity; capture healthy Railway
   artifact and the current Build 83 production OTA group/Android update IDs.
4. Obtain exact-SHA backend deployment authorization. Preserve all settings and
   data; use the established exact-commit Railway method and verify the receipt.
5. Verify health and backward compatibility with the previously installed OTA.
   No synthetic production memberships, purchases or SOS alerts.
6. Obtain separate approval for one Android-only production OTA, pinned to the
   reviewed main commit/tree/runtime. Preserve published billing configuration.
7. Verify update receipt and installation, then perform approved phone acceptance.

## Rollback

There is no data migration or manual record rewrite to reverse. A completed,
legitimate family join must NOT be undone by rollback.

Before OTA publication, a backend regression can be rolled back to the captured
healthy artifact using the authorized Railway rollback procedure.
After the new OTA is installed, restoring the older backend first would remove
the discovery contract and could return new users to the old joining behavior.
Stop and obtain approval for the safest compatible OTA recovery FIRST, verify it,
then restore the backend if still necessary. Never automatically roll back,
publish another update or repair production membership.

## Launch gate

GO for code review if focused automated checks pass and the diff remains scoped.
NO-GO for claiming this onboarding improvement launch-accepted until both the
existing-account and genuinely new-account physical Play-install cases pass.
Build 83 checks for updates on load but uses a zero cache-fallback wait. A fresh
Play installation can therefore execute its embedded older JavaScript on first
launch while downloading the OTA. Installing Build 83 alone is NOT proof that
this new opt-in flow is running. Record the actual OTA update ID during acceptance.
If a second launch is required, report that as a failure of the requested
continuous first-install experience, not a successful one-link acceptance.
This PR does not change native update policy or introduce an updater.
The separate locked-screen SOS audio blocker is not resolved by this change.
