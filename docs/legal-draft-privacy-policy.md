# DRAFT — Privacy Policy for https://privacy.kinnship.app/

> **STATUS: UNPUBLISHED DRAFT FOR OWNER & LEGAL REVIEW.**
> Do not publish to `https://privacy.kinnship.app/` until Charles approves and counsel reviews the flagged provisions below.

---

**Effective Date:** [Insert Launch Date — e.g., December 2026]  
**Operator:** KinnectCare LLC, an Arizona limited liability company, doing business as Kinnship ("Kinnship", "we", "us", or "our")  
**Contact:** support@kinnship.app

---

## 1. Who We Are
Kinnship is a family safety and senior wellness application operated by **KinnectCare LLC, an Arizona limited liability company, doing business as Kinnship**. This Privacy Policy explains how we collect, use, share, retain, and protect your information when you use the Kinnship mobile application and website (`kinnship.app`).

## 2. Information We Collect
- **Account Information:** Name, email address, and password (stored as a one-way hashed value).
- **Family Member Profiles:** Names, ages, roles, optional phone numbers, and optional daily check-in schedules you configure.
- **Health & Routine Data:** Medication titles, dosages, scheduled times, completion history, daily routine items, and check-in records.
- **Location Data:** When you grant location permission, we collect precise GPS coordinates, location accuracy, and timestamps to display current location on the family map and include location in SOS alerts. This may occur while the app is open, closed, or in the background, depending on your device permissions and in-app location-sharing toggle.
- **Subscription & Billing Metadata:** Subscription tier (e.g., Silver or Gold), subscription status, renewal or expiration dates, and store/processor transaction identifiers. We do **not** store full payment card numbers.
- **Device & Push Notification Data:** Expo push notification tokens, time zone, and limited diagnostic logs used for reliability and troubleshooting.
- **Public Marketing Website Analytics (`kinnship.app` Only):** When you visit our public marketing website (`kinnship.app`), we collect limited, non-personal website usage data—specifically page visits, referring websites, campaign parameters (such as UTM tags), and outbound clicks on app-store download buttons. We configure website analytics in cookieless mode (in-memory only, with no analytics cookies or browser storage identifiers), respect browser Do Not Track signals, and disable analytics IP address collection and geolocation lookup. Standard internet infrastructure (such as CDN and hosting servers) still transiently processes IP addresses to deliver web pages and transmit network requests. Website analytics operates **solely** on the public marketing website (`kinnship.app`) and is never installed in the Kinnship mobile application, backend, or user accounts; it never receives medication records, GPS coordinates, family profiles, or account information.

## 3. How We Use Your Information
We use your information to:
1. Deliver core Kinnship features (check-ins, medication and routine reminders, family dashboard, weekly compliance charts, consent-based family location sharing, and SOS alerts).
2. Send push notifications and transactional emails (such as login/verification links and billing access notices).
3. Verify subscription entitlements and enforce family capacity limits.
4. Maintain account security, prevent abuse, and diagnose reliability issues.

**We do not sell your personal data, and we do not use your health or location data for advertising.**

## 4. How We Share Information & Service Providers
We share information only as necessary to operate Kinnship:
- **Your Kinnship Family Group:** Precise location, check-in status, medication/routine status, and SOS alerts are shared with members of the Kinnship family group you join, according to your settings.
- **Infrastructure & Feature Service Providers:**
  - **MongoDB Atlas / Cloud Hosting (Railway):** Database and backend hosting.
  - **Google Maps Platform:** Map display and address/location geocoding.
  - **Expo / Firebase Cloud Messaging:** Push notification delivery.
  - **Transactional Email & SMS Providers (e.g., Resend / Twilio):** Authentication links and service alerts where applicable.
  - **Website Analytics (`kinnship.app` Marketing Site Only — HeyCatch / PostHog US Cloud):** Measures anonymous marketing-site visits, referral sources, campaign traffic, and app-store button clicks in cookieless mode with analytics IP collection disabled. Does not receive any mobile app, health, location, or family data.
- **Payment & Subscription Processors (Only Where Applicable):**
  - **Google Play Billing:** Processes payment, renewal, and cancellation for Android in-app subscriptions.
  - **RevenueCat:** Verifies Google Play subscription status and entitlements for Android subscriptions.
  - **Stripe:** Used **solely** for existing legacy web/Stripe subscribers (new Android subscriptions do not use Stripe).
- **Legal & Safety:** When required by law, legal process, or to protect the safety of a user or the public.
- **Business Transfers:** In connection with a merger, acquisition, or asset sale, with notice to affected users.

## 5. SOS & Emergency Data
When an SOS is triggered, Kinnship records the affected family member, available GPS coordinates, and timestamp, and sends priority push notifications to connected family members. Kinnship is not a replacement for emergency services—if you are in immediate danger, call 911 (or your local emergency number).

## 6. Data Retention, Account Deletion & Security
- **Resolved SOS Records:** Automatically eligible for deletion **30 days after resolution**, even while your account remains active. Automatic deletion may occur after that point rather than at an exact timestamp.
- **Active, Unresolved SOS Records:** Not subject to the 30-day automatic expiration.
- **Other Account Data:** Kept for as long as your account is active, subject to applicable retention requirements.
- **Account Deletion:** You may delete your account from within the app. Account deletion removes your verified personal account data, **not** other family members' information. It does **not** immediately erase resolved SOS history, which remains in its original family scope within the 30-day post-resolution window under existing access restrictions.
- **Safety Deletion Holds:** Active SOS incidents, dependent care obligations, family ownership, ambiguous records, or unresolved notification/email attempts can temporarily block account deletion pending resolution or review. Minimal hashed security records are retained to prevent reuse of old credentials, and notifications already authorized may still be delivered.
- **Security:** We use industry-standard safeguards including encryption in transit (TLS), one-way hashed passwords, and access controls. No system is completely secure, and we cannot guarantee absolute security.

## 7. Your Choices & Privacy Rights
You can update your profile, family members, reminders, and location-sharing toggle inside the app, and manage push notifications in your device settings. Depending on where you live, you may have rights under laws such as the CCPA/CPRA, GDPR, or other state privacy laws to access, correct, delete, or export your personal data. Contact `support@kinnship.app` to submit a request.

## 8. Children's Privacy
Kinnship is designed for adults caring for family members. We do not knowingly create accounts for, or collect personal information from, children under 13. If you believe a child under 13 has provided personal information, contact `support@kinnship.app` for removal.

## 9. Changes to This Policy
We may update this Privacy Policy from time to time by posting the revised version with a new effective date and, where appropriate, providing in-app notice.

## 10. Contact Us
KinnectCare LLC DBA Kinnship — Attn: Privacy — `support@kinnship.app`

---

## Provisions Flagged for Professional Legal Review
1. **Sensitive Data Disclosures (Health/Medication + Precise Background Location):** Verify whether state consumer health data laws (e.g., Washington My Health My Data Act, Nevada) or CCPA sensitive personal information rules require an explicit standalone health-data consent or notice link.
2. **Deletion Window Reconciliation:** Prior hosted `privacy.kinnship.app` stated personal data is "permanently removed within 30 days" unconditionally; this draft aligns it with the app's actual behavior (30-day resolved-SOS window + active-SOS/ownership deletion holds). Confirm wording with counsel and verify Google Play Data Safety form consistency.
3. **Third-Party Processor List:** Confirm whether you want individual vendor names (MongoDB, Railway, Google Maps, Expo, RevenueCat, Stripe, Resend, Twilio) named explicitly or grouped by category.
4. **In-App vs. Hosted Parity:** Once counsel signs off, keep `frontend/src/legal.ts` and `privacy.kinnship.app` synchronized so Google Play reviewers see identical disclosures in both places.
5. **Website Analytics & Regional Privacy Compliance (`kinnship.app`):** Even with cookieless mode (`persistence: 'memory'`) and analytics IP collection disabled (`collectIp: false`), confirm with counsel whether EU/UK GDPR (including transient network/CDN IP processing by `esm.sh`, Cloudflare, HeyCatch, and PostHog US Cloud, and international data transfer safeguards under HeyCatch's DPA) or US state privacy laws require any additional notice or consent mechanism if marketing expands outside the United States.
