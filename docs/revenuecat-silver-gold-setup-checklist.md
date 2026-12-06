# RevenueCat Silver/Gold setup — instructions only

No imports, entitlements, packages, offerings or customer records were changed.
The connected API is sufficient for authenticated reads, but its product scope
does not authorize product creation/import. Obtain separate authorization and
owner-assisted dashboard access before making the changes below. Neither a
working connector nor this checklist authorizes setup.

## Preserve the verified baseline

- Kinnship project; Google app package `app.kinnship.client`.
- Google legacy products `kinnship_monthly:monthly` and
  `kinnship_annual:annual`.
- Legacy entitlement `kinnship_pro`.
- Current offering `default`, including its existing `$rc_monthly`,
  `$rc_annual` and Test Store package mappings.
- Existing Google and Stripe rights, customers, restoration ownership and
  subscription history. Do not migrate or narrow unlimited legacy rights into
  Gold's nine-person capacity.
- Permanent grandfathering is account-based and uses actual future billing
  activation, not the date draft products are created.

## Future authorized dashboard sequence

1. Sign in securely to the existing RevenueCat dashboard. Select Kinnship and
   verify the Google app package before any edit. Never paste SDK/service keys
   into chat, scripts, comments or screenshots.
2. In the product catalog's Products area, use the existing Google Play app's
   import flow to import precisely the four product/base-plan identifiers below.
   Do not import Test Store substitutes. If inactive Google plans are not listed,
   stop; do not activate Google plans or invent IDs merely to make an import work.
   Exact labels may vary; stop if the selected app or action differs.
3. Create entitlements with lookup keys `kinnship_silver` and `kinnship_gold`.
   Attach only the corresponding two new products to each. Leave `kinnship_pro`
   and all its legacy mappings unchanged.
4. Create offering `silver_gold_v1`. Keep it **non-current**.
5. Add four **custom** packages with these exact mappings:

| Package identifier | Google product/base plan | Entitlement |
| --- | --- | --- |
| `silver_monthly` | `kinnship_silver:monthly` | `kinnship_silver` |
| `silver_annual` | `kinnship_silver:annual` | `kinnship_silver` |
| `gold_monthly` | `kinnship_gold:monthly` | `kinnship_gold` |
| `gold_annual` | `kinnship_gold:annual` | `kinnship_gold` |

6. Do not assign a new current offering, targeting rule, paywall, placement,
   promotional entitlement or subscriber grant. The development client selects
   the backend-configured offering from `offerings.all`.
7. Read back all four Google app/product associations, both entitlement mappings
   and all four package relationships. Confirm `default` remains current and
   legacy mappings/customer records are unchanged.
8. Independently verify original-purchaser restoration behavior, Google store
   credentials/notification health and provider reconciliation before authorized
   purchase tests. Catalog API access alone does not establish these.

## Separate activation and test gates

- Google inactive drafts cannot support actual new purchases. Activation needs
  separate approval; it is not private to the Internal Testing track and is not
  held by listing Managed publishing.
- A non-current offering is not an access-control boundary: clients can receive
  all offerings. Preserve legacy selectors and enforce the approved app-account
  and family purchase cohort.
- The reviewed standard offer ID is `trial14d`, under each base plan, with one
  P14D/P2W free phase and app-wide “Never had any subscription in this app”
  eligibility. Verify actual Google metadata before activation.
- Do not activate CHRIS30. The client must not silently select a longer,
  developer-determined promotion instead of the standard offer.
- Use the existing `FriendsofKinnship` internal/license tester list, currently
  two users; confirm each phone's selected Google account and opt-in separately.
  Use approved dedicated Kinnship test families for new purchases.
- Test instrument only, no real charges. Turn OFF Billing Lab's repeat-trial
  override when accepting natural eligibility/no-repeat behavior.
- No RevenueCat Test Store or mock can certify real Google offer eligibility,
  subscription replacement, renewal, cancellation or restoration.

## Still required before purchasing

Resolve the payments-account notice's actual requirement or obtain a definitive
owner/account finding; approve Google activation and RevenueCat mutations;
complete original-purchaser replacement handling and its authorization;
authorize controlled backend/test-cohort setup; approve/build/upload the final
candidate; then run the real-store acceptance matrix. No such action is
authorized by this document.
