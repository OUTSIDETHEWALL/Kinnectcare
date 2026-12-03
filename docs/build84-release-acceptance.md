# Build 84 release configuration and acceptance

## Preparation only — no release authorization

This configuration PR is based on main
`7ad84b03e3624fb1b4c21a857a8727fcace5e308`.
It does not include or merge PR #223. Build 84 must NOT be built for release
until reviewed PR #223 is merged and its verified-email discovery and invitation
confirmation code is present in the exact approved main source.
The resulting merge SHA must be independently verified and approved.

No Railway deployment, EAS build, OTA, Play upload, purchase, production data
change, or modification of the separate locked-screen SOS audio issue is
authorized by this preparation. Charles performs all merges and Play uploads.

## Verified published Build 83 billing baseline

Verified on December 3, 2026 by fetching the Android production update manifest
and its launch bundle from Expo, validating the manifest asset hash, and inspecting
the actual Hermes functions and string table. This is not an inference from
paused native defaults or a successful checkout screenshot.

| Evidence | Value |
|---|---|
| Android update | `01a238b3-44f1-7f1b-a7f0-5ba2af6ce527` |
| Update group | `71894f0b-06f7-4266-88a6-1a1fa26bfac2` |
| Source | `1f202b1c2bf84cd799f1f82d15a640fd91cd1e8a` |
| Published | December 2, 2026, 21:40:02.417 UTC |
| Channel / runtime | `production` / `1.3.1-diagnostic83` |
| Served bundle SHA-256 | `bdfc4975ca2c422a870a8b9be808592aeba961574372466a5e0342b623a71ae1` |
| Public SDK key SHA-256 | `85d56a0567f3fdc5a7619304f027c141cce9a894280385c85deb3077abdd80fe` |

The compiled `googlePurchasesEnabled` function retains the native RNPurchases
availability check, rather than a disabled constant return. `usesGoogleCheckout`
retains the backend `google_billing.purchases_enabled === true` check and an
enabled client purchase gate. These match the publication's explicit
`EXPO_PUBLIC_GOOGLE_BILLING_ENABLED=true` and
`EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED=true` inputs.
Exactly one `goog_` public SDK key was found; Build 84 reuses that exact value.
It is a client-distributed public identifier, not a RevenueCat REST secret.
Reports and tests use its fingerprint rather than repeating it.

These are the currently published OTA inputs, NOT the original embedded binary
defaults. The original Build 83 AAB used source
`cdf9cd4039ca7703d0eb8be6aa7fe1f0ba148bfc` (EAS build
`69f0821d-7fc6-4020-9cba-21d75275e958`) and paused client billing flags.
Copying those paused defaults into Build 84 would regress current behavior.
Enabling the same client gates does not expand server eligibility: the existing
backend eligibility, tester-user AND tester-family restrictions, environment,
Stripe isolation and entitlement verification remain authoritative and unchanged.

## All proposed configuration differences

Only `frontend/eas.json` production build inputs change:

| Input | Checked-in Build 83 profile | Proposed Build 84 | Published Build 83 OTA |
|---|---|---|---|
| `KINNSHIP_DIAGNOSTIC_BUILD` | `83` | `84` | `83` |
| Android versionCode (derived) | `83` | `84` | Native binary remains `83` |
| Android runtime (derived) | `1.3.1-diagnostic83` | `1.3.1-diagnostic84` | `1.3.1-diagnostic83` |
| `EXPO_PUBLIC_GOOGLE_BILLING_ENABLED` | `false` | `true` | `true` |
| `EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED` | `false` | `true` | `true` |
| `EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY` | Not in profile | Exact verified public key | Same verified public key |

The existing selector already derives the runtime; no app-config rewrite is
needed. All other EAS settings are byte-for-byte structurally unchanged:
package `app.kinnship.client`, app version `1.3.1`, production channel, AAB,
`autoIncrement=false`, local version source, existing signing/credential
selection, backend URL, Maps configuration, native permissions, deep links,
update policy, and manual Internal testing upload. Profiles extending production
inherit its changed inputs unless they override them; none is built or released
by this PR, and no alternate profile is a release target.

No runtime-83 OTA matches runtime 84. Build 84 must embed the complete approved
JavaScript, including onboarding and existing billing/safety corrections.
Relative to the original AAB, main also includes PRs #214–#222: GPS freshness and
delivery, health presentation, Google billing/renewal, cosmetic subscription UI,
medication occurrence/recovery/routing, and family-removal timeout corrections.
PR #223 adds verified-email invitation discovery/confirmation and email/browser
presentation. These are source differences, not extra changes in this PR.
The new binary also compiles PR #217 native recovery-failure diagnostics that
Build 83 OTAs could not install. Its fixed diagnostic categories/numeric codes
must be checked during build validation; this is not a motion-detection fix.
No package/lockfile, native source, product, price or entitlement is changed here.

## Controlled release sequence

1. Review PR #223 and this configuration PR. Confirm merge-time Railway
   auto-deployment cannot bypass separate deployment approval; the prior
   unexpected merge-time deployment is not assumed resolved.
2. Charles approves/merges. Verify the exact resulting main commit and diff,
   onboarding presence, and release configuration. Capture the healthy backend
   artifact and current production OTA. Stop for exact-source release approval.
3. With separate authorization, deploy only the backend from approved main,
   using the established exact-SHA Railway operation. Verify receipt, health,
   old Build 83 authentication, reconciliation and Stripe preservation.
   No migration or manual member/billing changes.
4. With separate build authorization, use the existing production AAB workflow,
   with `KINNSHIP_DIAGNOSTIC_BUILD=84` for both local identity preflight and EAS.
   Do not run the wrapper during preparation: it starts a build.
   Stop if source/lockfile/env inputs differ or an unreviewed normalization
   would be required. Do not install or upgrade release tooling.
5. Verify the finished record and AAB: exact approved source, package, code 84,
   runtime 84, production/store AAB, signing continuity, embedded discovery/
   confirmation, exact SDK-key fingerprint, enabled billing gates, correct API,
   native diagnostics and absence of unintended native/dependency differences.
   Verify the embedded flow without relying on a downloaded OTA.
6. Give Charles the verified AAB link. Charles manually uploads to Play Internal
   testing. Verify actual Play signing/App Links and current Console requirements;
   repository submit settings do not establish Play approval.
7. Run only separately authorized device acceptance below. No automatic public
   promotion, EAS Submit, OTA, extra build or repeat purchase is implied.

## Device acceptance — record PASS / FAIL / NOT VERIFIED

Record device, Android version, installed versionCode/runtime, embedded-versus-OTA
identity, time, test identity/family and result. Use approved test identities.
Do not uninstall an active safety phone, remove real members, send invitations,
create test incidents or perform purchases without the relevant authorization.

- **Fresh Play install:** use a spare approved phone and genuinely fresh app
  storage. Tap the single invitation button while uninstalled, reach Play, install
  approved Build 84, then open once. Complete mailbox verification. Without
  retrieving the original invitation or restarting for an OTA, see the correct
  pending invitation BEFORE independent-family creation. Name entry and Join
  must be explicit. A separate secure sign-in email is expected and allowed.
- **Existing account on fresh install:** same test with an existing invited
  account; show its current-to-target family warning and require confirmation.
- **Upgrade from 83:** update in place through Play, without clearing storage.
  Existing sign-in, account identity, family members/roles, pending local work,
  consent, medication schedules/history and settings remain intact. No forced
  join or unintended duplicate membership. Verify sign-out/sign-in as authorized.
- **Invitation safety:** valid join once; repeated tap/retry after network loss;
  revoked/expired invitation; owner/family changed after preview; wrong verified
  mailbox; multiple pending invitations with none preselected; existing-user
  defer. No partial transfer, silent family change or automatic location consent.
- **Billing:** same account and plan status, Stripe paid-through/cancellation
  display preserved, eligible Google tester sees existing offerings and restore/
  management controls, non-eligible accounts remain blocked. Do not transact,
  restore/rebind a purchase, cancel, refund or grant access without separate
  authorization. Log any untested lifecycle action as NOT VERIFIED.
- **GPS:** verify explicit consent and fresh uploads with original capture times,
  newer live coordinates despite backlog, historical retention, background
  recovery and no cross-family exposure. Ordinary sharing OFF remains OFF.
- **SOS:** verify navigation/notification routing without sending an incident
  unless authorized. Locked-screen audible delivery after extended inactivity
  remains a separate unresolved blocker; a recently opened-app success is NOT
  acceptance. Never call emergency services for testing.
- **Medication:** existing schedules/history preserved, correct recipient/dose
  routing, occurrence-safe taken/missed handling, repeated tap/offline retry/
  clear-alert behavior; no duplicate missed notification for one occurrence.
- **Check-ins:** existing schedules/recipients remain intact; authorized normal
  check-in and reminder navigation work; sharing OFF does not publish location.

## Rollback and stop conditions

Before distributing Build 84, an authorized failed backend deployment can restore
the captured healthy artifact (audit baseline
`0d36c640-d6c8-4ec2-98f8-9a485b55f17b`, commit `7ad84b03…`);
recheck availability at release time. Never reverse legitimate family joins or
rewrite records. After Build 84 distribution, an old backend removes its discovery
contract: stop and obtain approval for compatible recovery before rollback.
A lower versionCode is not a normal Play in-place downgrade; a compatible runtime
84 OTA or higher-version corrective binary needs separate authorization.

BLOCK release on unknown/changed billing inputs, wrong source/runtime/signature,
failed first-install/upgrade acceptance, unsafe membership/consent behavior,
uncontrolled deployment triggers, or confirmed safety/billing regression.
Keep the independent locked-screen SOS audio blocker open.
