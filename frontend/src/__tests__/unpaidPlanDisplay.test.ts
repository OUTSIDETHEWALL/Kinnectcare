import { unpaidPlanDisplay, type TierBillingStatus } from '../tierBilling';

const baseTiers: TierBillingStatus = {
  available: true,
  tier: 'none',
  member_count: 1,
  member_limit: 0,
  over_capacity: false,
  requires_review: false,
  is_sponsor: true,
  can_purchase: true,
  offering_id: 'tiers',
  products: [],
  financial_state: 'none',
  paid_through: null,
  current_period_end: null,
  cancel_at_period_end: false,
  application_grace_enabled: false,
  safety_restrictions_enabled: true,
};

test('courtesy accounts show Courtesy access rather than Free Plan', () => {
  const result = unpaidPlanDisplay({
    ...baseTiers,
    billing_access: { stage: 'courtesy', full_access: true, new_sos: true },
  });
  expect(result.title).toBe('Courtesy access');
  expect(result.badge).toBe('Courtesy');
});

test('safety-only accounts show Safety-only access rather than Free Plan', () => {
  const result = unpaidPlanDisplay({
    ...baseTiers,
    billing_access: { stage: 'sos_only', full_access: false, new_sos: true },
  });
  expect(result.title).toBe('Safety-only access');
  expect(result.badge).toBe('Safety-only');
});

test('restricted and post-activation unpaid accounts show No active subscription', () => {
  expect(unpaidPlanDisplay({
    ...baseTiers,
    billing_access: { stage: 'restricted', full_access: false, new_sos: false },
  })).toMatchObject({ title: 'No active subscription', badge: 'Restricted' });

  expect(unpaidPlanDisplay(baseTiers)).toMatchObject({
    title: 'No active subscription',
    badge: 'No plan',
  });
});

test('verification pending accounts show Payment verification pending', () => {
  expect(unpaidPlanDisplay({
    ...baseTiers,
    billing_access: { stage: 'verification_pending', full_access: false, new_sos: true },
  })).toMatchObject({ title: 'Payment verification pending', badge: 'Pending' });
});

test('genuinely grandfathered accounts preserve truthful Grandfathered Plan label', () => {
  expect(unpaidPlanDisplay({
    ...baseTiers,
    tier: 'grandfathered',
    member_limit: 2,
    billing_access: { stage: 'grandfathered', full_access: true, new_sos: true },
  })).toMatchObject({ title: 'Grandfathered Plan', badge: 'Grandfathered' });
});

test('pre-activation legacy accounts without Silver/Gold keep Free Plan label', () => {
  expect(unpaidPlanDisplay(undefined)).toMatchObject({ title: 'Free Plan', badge: 'Free Tier' });
  expect(unpaidPlanDisplay({
    ...baseTiers,
    available: false,
    tier: 'legacy_free',
    member_limit: 2,
    billing_access: { stage: 'legacy', full_access: true, new_sos: true },
  })).toMatchObject({ title: 'Free Plan', badge: 'Free Tier' });
});
