// Static legal content for KinnectCare LLC DBA Kinnship. Synchronized with
// https://privacy.kinnship.app and https://terms.kinnship.app (Effective December 8, 2026).

export const COMPANY_NAME = 'KinnectCare LLC';
export const COMPANY_LEGAL_IDENTITY = 'KinnectCare LLC, an Arizona limited liability company, doing business as Kinnship';
export const APP_NAME = 'Kinnship';
export const CONTACT_EMAIL = 'support@kinnship.app';
export const LEGAL_EFFECTIVE_DATE = 'December 8, 2026';

export type LegalSection = {
  heading: string;
  body: string;
};

export const PRIVACY_POLICY: LegalSection[] = [
  {
    heading: '1. Who We Are',
    body:
      `${APP_NAME} is a family safety and senior wellness application operated by ${COMPANY_LEGAL_IDENTITY} ` +
      `("Kinnship", "we", "us", or "our"), based in Bullhead City, Arizona. This Privacy Policy explains ` +
      `how we collect, use, share, retain, and protect your information when you use the ${APP_NAME} ` +
      `mobile application and website (kinnship.app). By using ${APP_NAME}, you agree to the collection ` +
      `and use of information as described in this Privacy Policy.`,
  },
  {
    heading: '2. Information We Collect',
    body:
      `Account information: name, email address, and authentication credentials (such as one-way hashed ` +
      `passwords and short-lived email sign-in links or verification codes). ` +
      `Family member profiles: names, ages, roles, optional phone numbers, optional gender, emergency ` +
      `contact details, and optional daily check-in schedules you configure. ` +
      `Health & routine data: medication titles, dosages, scheduled times, completion history, daily ` +
      `routine items, and check-in records. ` +
      `Location data: when you grant location permission, we collect precise GPS coordinates, location ` +
      `accuracy, and timestamps to display current location on the family map and include location in ` +
      `SOS alerts. Depending on your device permissions and in-app location-sharing toggle, location ` +
      `updates may occur while the app is open, closed, or running in the background. ` +
      `Subscription & billing metadata: subscription tier (such as Silver or Gold), subscription status, ` +
      `renewal or expiration dates, and store or processor transaction identifiers (we do not store full ` +
      `payment card numbers). ` +
      `Device & push notification data: device type, operating system, time zone, Expo push notification ` +
      `tokens, and limited diagnostic logs used for reliability and troubleshooting.`,
  },
  {
    heading: '3. How We Use Your Information',
    body:
      `We use your information to: (a) provide and operate core ${APP_NAME} features (check-ins, ` +
      `medication and routine reminders, escalation alerts, family dashboard, weekly compliance charts, ` +
      `consent-based family location sharing, and SOS alerts); (b) send push notifications and ` +
      `transactional emails (such as sign-in links, verification codes, and billing access notices); ` +
      `(c) verify subscription entitlements, enforce family capacity limits, and process or verify ` +
      `subscription billing through the applicable billing provider; and (d) maintain account security, ` +
      `prevent abuse, respond to support requests, and diagnose reliability issues. We do not sell your ` +
      `personal data, and we do not use your health or location data for advertising.`,
  },
  {
    heading: '4. How We Share Information & Third-Party Service Providers',
    body:
      `We share information only as necessary to operate ${APP_NAME}: ` +
      `(a) Your Kinnship Family Group: precise location, check-in status, medication and routine status, ` +
      `and SOS alerts are shared with authorized members of the Kinnship family group you join, according ` +
      `to your settings. ` +
      `(b) Payment & Subscription Providers (only where applicable): Google Play Billing processes payment, ` +
      `renewal, and cancellation for Android in-app subscriptions; RevenueCat verifies Google Play ` +
      `subscription status and entitlements for Android subscriptions; and Stripe solely for existing legacy ` +
      `web/Stripe subscribers (new Android subscriptions do not use Stripe). ` +
      `(c) Infrastructure & Feature Service Providers: MongoDB Atlas (cloud database hosting), Railway ` +
      `(cloud backend application hosting), Google Maps Platform (map display and address/location geocoding, ` +
      `policies.google.com/privacy), Expo, Firebase Cloud Messaging (FCM), and Apple Push Notification ` +
      `service (APNs) for push notification delivery, and Resend for transactional emails (such as sign-in ` +
      `links, verification codes, and billing notices). ` +
      `(d) Legal & Safety: when required by law, legal process, or to protect the safety of a user or the ` +
      `public. ` +
      `(e) Business Transfers: in connection with a merger, acquisition, or sale of assets, with notice to ` +
      `affected users. Each third-party service provider processes data under its own privacy policy and terms.`,
  },
  {
    heading: '5. Location Data & SOS Emergency Records',
    body:
      `${APP_NAME} uses GPS location to display family member locations on a map and to include location ` +
      `in emergency SOS alerts. Location data is shared only with authorized members of your Kinnship ` +
      `family group. You may turn off location sharing in the app or disable location permissions at any ` +
      `time in your device settings, though doing so limits location-based safety features. When an SOS is ` +
      `triggered, ${APP_NAME} records the affected family member, available GPS coordinates, and a ` +
      `timestamp, and sends priority push notifications to connected family members. ${APP_NAME} is not a ` +
      `replacement for emergency services — if you are in immediate danger, call 911 (or your local ` +
      `emergency number).`,
  },
  {
    heading: '6. Biometric Authentication',
    body:
      `${APP_NAME} supports optional biometric authentication (such as Fingerprint, Face Unlock, Face ID, ` +
      `or Touch ID) on supported devices as a convenience unlock option alongside your app PIN lock. ` +
      `Biometric data is never collected, stored, transmitted, or processed by ${APP_NAME}. Biometric ` +
      `authentication is performed entirely by your device’s operating system (Android or Apple iOS). ` +
      `${APP_NAME} receives only a confirmation of whether authentication succeeded or failed, and stores ` +
      `only a local on-device preference indicating whether you opted in.`,
  },
  {
    heading: '7. Data Retention, Account Deletion & Security',
    body:
      `Resolved SOS records are automatically eligible for deletion 30 days after they are resolved, ` +
      `even while your account is active. Automatic expiration runs via background cleanup and may occur ` +
      `shortly after 30 days rather than at an exact time. Active, unresolved SOS records are not subject ` +
      `to this 30-day expiration. ` +
      `Operational retention windows: recent GPS quality/location history is automatically retained for ` +
      `7 days; medication notification history for 30 days; check-in records for 90 days; short-lived ` +
      `diagnostic logs for 24 hours; and sign-in links or verification codes for 10 to 15 minutes. ` +
      `Other account data is kept for as long as your account is active, subject to applicable retention ` +
      `requirements. ` +
      `Account deletion: you may request account deletion inside the app (Me → Delete Account) or by ` +
      `contacting ${CONTACT_EMAIL}. Account deletion removes your verified personal account data, not ` +
      `other family members’ information. It does not immediately erase resolved SOS history, which ` +
      `remains in its original family scope within the 30-day post-resolution window under existing ` +
      `access restrictions. ` +
      `Safety deletion holds: active SOS incidents, dependent care obligations, family ownership, ` +
      `ambiguous records, or unresolved notification or email attempts can block account deletion pending ` +
      `resolution or review. Minimal hashed security records are retained to prevent reuse of old ` +
      `credentials, and notifications already authorized may still be delivered. ` +
      `Security: we use industry-standard safeguards including encryption in transit (TLS), JWT session ` +
      `authentication, one-way hashed passwords, and access controls. No method of transmission or storage ` +
      `is 100% secure, and we cannot guarantee absolute security.`,
  },
  {
    heading: '8. Your Choices & Privacy Rights',
    body:
      `You can review and update your profile, family members, reminders, and location-sharing toggle ` +
      `inside the app, and manage push notifications in your device settings. Depending on where you live, ` +
      `you may have rights under applicable privacy laws (such as the CCPA/CPRA, GDPR, or other state ` +
      `privacy laws) to access, correct, delete, or request a copy of your personal data. To exercise these ` +
      `rights, contact us at ${CONTACT_EMAIL}.`,
  },
  {
    heading: '9. Children’s Privacy',
    body:
      `${APP_NAME} is designed for adults caring for family members and is not intended for children under ` +
      `the age of 13. We do not knowingly create accounts for, or collect personal information from, ` +
      `children under 13. If you believe a child under 13 has provided personal information to us, please ` +
      `contact ${CONTACT_EMAIL} so we can remove it.`,
  },
  {
    heading: '10. Changes to This Policy',
    body:
      `We may update this Privacy Policy from time to time by posting the revised version with a new ` +
      `effective date at the top of this screen and, where appropriate, providing in-app notice. Continued ` +
      `use of ${APP_NAME} after changes take effect constitutes acceptance of the updated policy.`,
  },
  {
    heading: '11. Contact Us',
    body:
      `Questions or requests regarding this Privacy Policy? Contact ${COMPANY_NAME} DBA ${APP_NAME}, ` +
      `Attn: Privacy, Bullhead City, Arizona, at ${CONTACT_EMAIL} or kinnship.app.`,
  },
];

export const TERMS_OF_SERVICE: LegalSection[] = [
  {
    heading: '1. Acceptance of Terms',
    body:
      `These Terms of Service ("Terms") are a binding agreement between you and ${COMPANY_LEGAL_IDENTITY} ` +
      `("Kinnship", "we", "us", or "our"). By creating an account, accessing, or using the ${APP_NAME} ` +
      `mobile application or website (kinnship.app), you agree to these Terms and our Privacy Policy ` +
      `(https://privacy.kinnship.app/). If you do not agree, do not use the service.`,
  },
  {
    heading: '2. The Service',
    body:
      `${APP_NAME} is a family safety and senior wellness application that provides a shared family ` +
      `dashboard, medication and routine reminders, daily check-ins, weekly medication compliance charts, ` +
      `consent-based family GPS location sharing, and an SOS alert feature that notifies connected family ` +
      `members and provides access to your device’s emergency dialer. Features may evolve over time as we ` +
      `improve the product.`,
  },
  {
    heading: '3. Not a Medical or Emergency Service',
    body:
      `${APP_NAME} is provided for informational and family coordination purposes only. It is not a ` +
      `medical device and does not diagnose, treat, cure, or prevent any medical condition, nor does it ` +
      `provide medical advice. Reminders and compliance charts support — and do not replace — guidance ` +
      `from licensed healthcare professionals. ${APP_NAME} is not an emergency response or dispatch service ` +
      `and cannot guarantee delivery of any alert or GPS location. In an emergency, call 911 (or your local ` +
      `emergency number) immediately.`,
  },
  {
    heading: '4. Eligibility & Accounts',
    body:
      `You must be at least 18 years old, or the age of majority in your jurisdiction, to create an ` +
      `account. You agree to provide accurate, current information, keep your credentials secure, and ` +
      `accept responsibility for activity under your account. Notify ${CONTACT_EMAIL} promptly if you ` +
      `suspect unauthorized access.`,
  },
  {
    heading: '5. Subscriptions, Trials, Billing & Cancellation',
    body:
      `Plans & Family Capacity: All paid plans include the same safety and caregiving features, sized by ` +
      `the total number of people in your family group (including the account holder): ` +
      `Silver (up to 3 people total — $4.99/month or $49.99/year, US pricing) and ` +
      `Gold (up to 9 people total — $9.99/month or $99.99/year, US pricing). ` +
      `No Permanent Free Plan for New Registrations: New post-activation registrations do not receive a ` +
      `permanent free plan. ` +
      `Introductory Free Trial: Eligible new Android subscribers may receive a 14-day introductory free ` +
      `trial through Google Play. Trial eligibility, local pricing, applicable taxes, and renewal terms ` +
      `are displayed by Google Play before you confirm purchase. Unless you cancel before the trial ends, ` +
      `your subscription automatically converts to a paid recurring subscription at the disclosed rate. ` +
      `Billing & Auto-Renewal (Google Play): New Android subscriptions are billed through Google Play ` +
      `Billing (with subscription status and entitlement verification handled via RevenueCat). Subscriptions ` +
      `automatically renew at the end of each billing period unless canceled in Google Play before the ` +
      `renewal date. ` +
      `Cancellation & Refunds: You can manage or cancel your Android subscription at any time in Google ` +
      `Play (Payments & subscriptions). Canceling auto-renewal preserves access through the end of your ` +
      `current paid period. Refunds for Google Play purchases are governed by Google Play’s refund policies. ` +
      `Expiration Transition (Courtesy & Safety-Only Access): If a paid subscription expires without ` +
      `renewal, ${APP_NAME} may provide a temporary courtesy period and/or limited safety-only transition ` +
      `window as displayed in the app so families are not abruptly cut off from emergency access. ` +
      `Grandfathered Accounts & Legacy Stripe Subscribers: Eligible pre-existing grandfathered accounts ` +
      `retain their grandfathered benefits. Existing legacy Stripe subscribers retain their current terms ` +
      `and can continue managing payment methods, invoices, and cancellation through Manage Subscription; ` +
      `legacy Stripe subscriptions remain separate from Google Play Billing. ` +
      `Pricing Changes: We may adjust subscription pricing or plan offerings in the future with advance ` +
      `notice as required by applicable law and Google Play policies.`,
  },
  {
    heading: '6. Family Members & Consent',
    body:
      `If you add another person’s information (name, age, phone number, location preferences, medications, ` +
      `etc.), you represent that you have authority and any required consent to do so, and that you will ` +
      `keep their information accurate and remove it if they withdraw consent.`,
  },
  {
    heading: '7. Acceptable Use',
    body:
      `You agree not to: (a) misuse the SOS feature for non-emergencies or pranks; (b) reverse engineer, ` +
      `decompile, or interfere with the service; (c) attempt to access another user’s data without ` +
      `permission; (d) use the service to harass, stalk, threaten, or harm anyone; or (e) violate applicable ` +
      `law. We may suspend or terminate accounts that violate these rules.`,
  },
  {
    heading: '8. Intellectual Property',
    body:
      `${APP_NAME}, the Kinnship name and logo, and all related software and content (other than user ` +
      `content) are owned by ${COMPANY_NAME} or its licensors. We grant you a limited, non-exclusive, ` +
      `non-transferable, revocable license to use the service for personal, non-commercial use consistent ` +
      `with these Terms.`,
  },
  {
    heading: '9. Your Content',
    body:
      `You retain ownership of the data you submit. You grant ${COMPANY_NAME} a worldwide, royalty-free ` +
      `license to host, store, and process that data solely to operate, maintain, and improve ${APP_NAME}.`,
  },
  {
    heading: '10. Disclaimers',
    body:
      `${APP_NAME} is provided "as is" and "as available," without warranties of any kind, express, ` +
      `implied, or statutory. We do not warrant uninterrupted, timely, secure, or error-free operation, ` +
      `or guaranteed delivery of any alert, reminder, or location update.`,
  },
  {
    heading: '11. Limitation of Liability',
    body:
      `To the maximum extent permitted by law, ${COMPANY_NAME} and its affiliates will not be liable ` +
      `for any indirect, incidental, special, consequential, or punitive damages, or loss of profits, ` +
      `revenue, data, or goodwill, including damages related to emergency response outcomes. Our total ` +
      `liability for any claim related to the service is limited to the greater of (a) the amount you paid ` +
      `us in the 12 months before the claim, or (b) USD $50.`,
  },
  {
    heading: '12. Indemnification',
    body:
      `You agree to defend, indemnify, and hold harmless ${COMPANY_NAME}, its officers, directors, ` +
      `employees, and agents from claims, damages, or expenses (including reasonable attorneys’ fees) ` +
      `arising from your use of ${APP_NAME}, your content, your breach of these Terms, or your violation ` +
      `of another person’s rights.`,
  },
  {
    heading: '13. Termination',
    body:
      `You may stop using ${APP_NAME} and delete your account from within the app (subject to the safety ` +
      `retention and deletion rules in our Privacy Policy). We may suspend or terminate accounts that ` +
      `violate these Terms or where required by law.`,
  },
  {
    heading: '14. Governing Law',
    body:
      `These Terms are governed by the laws of the State of Arizona, United States, without regard to ` +
      `conflict-of-laws principles, and disputes will be resolved in state or federal courts located in ` +
      `Arizona, except where applicable law entitles you to bring a claim in your local jurisdiction.`,
  },
  {
    heading: '15. Changes to These Terms',
    body:
      `We may update these Terms from time to time by posting the revised version with an updated ` +
      `effective date and, where appropriate, providing in-app notice. Continued use after changes take ` +
      `effect constitutes acceptance.`,
  },
  {
    heading: '16. Contact',
    body:
      `${COMPANY_NAME} DBA ${APP_NAME} — Attn: Legal — ${CONTACT_EMAIL}.`,
  },
];
