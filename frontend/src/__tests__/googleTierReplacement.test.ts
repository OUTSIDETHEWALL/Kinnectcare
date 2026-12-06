import { googleTierReplacement } from '../googleTierReplacement';
import { googleTierTerms, requireSameTierQuote } from '../googleTierTerms';
import { addTrial, tierStoreProduct } from './fixtures/googleTierStore';
import type { TierReplacementSource } from '../tierBilling';

const source: TierReplacementSource = {
  store_identifier: 'synthetic_silver:month', tier: 'silver', period: 'month',
  provider_status: 'active', current_period_end: '2030-12-11T20:00:00Z',
  family_id: 'synthetic-family', sponsor_revision: 1,
};

test.each(['month', 'year'] as const)('Silver to Gold %s upgrades immediately with time-value proration', period => {
  const result = googleTierReplacement(source, { tier: 'gold', period, store_identifier: `synthetic_gold:${period}` });
  expect(result.change?.mode).toBe('time_proration');
  expect(result.disclosure).toContain('immediately');
  expect(result.disclosure).toContain('time credit');
});

test.each(['month', 'year'] as const)('Gold to Silver %s preserves Gold until renewal', period => {
  const result = googleTierReplacement({ ...source, tier: 'gold', store_identifier: 'synthetic_gold:month' },
    { tier: 'silver', period, store_identifier: `synthetic_silver:${period}` });
  expect(result.change?.mode).toBe('deferred');
  expect(result.disclosure).toContain('family members and records are kept');
});

test.each(['silver', 'gold'] as const)('same-%s period change uses supported WITHOUT_PRORATION, not DEFERRED', tier => {
  const result = googleTierReplacement({ ...source, tier, store_identifier: `synthetic_${tier}:month` },
    { tier, period: 'year', store_identifier: `synthetic_${tier}:year` });
  expect(result.change?.mode).toBe('without_proration');
  expect(result.disclosure).toContain('without an immediate charge');
});

test('trial upgrade preserves the remaining original trial rather than requesting another', () => {
  const result = googleTierReplacement({ ...source, provider_status: 'trialing' },
    { tier: 'gold', period: 'month', store_identifier: 'synthetic_gold:month' });
  expect(result.change?.mode).toBe('without_proration');
  expect(result.disclosure).toContain('remainder of your existing trial');
  const product = tierStoreProduct('synthetic_gold:month');
  addTrial(product);
  expect(googleTierTerms(product as any, 'month', false).quote.trialDays).toBeNull();
});

test('the exact current plan is a no-op', () => {
  expect(googleTierReplacement(source, source).unavailableReason).toBe('Current plan');
});

test.each(['unknown', 'in_grace_period', 'expired', 'paused'])('status %s cannot authorize replacement', status => {
  expect(googleTierReplacement({ ...source, provider_status: status },
    { tier: 'gold', period: 'month', store_identifier: 'synthetic_gold:month' }).change).toBeUndefined();
});

test('family revision, current paid end and trial state are part of quote verification', () => {
  const target = { tier: 'gold', period: 'month', store_identifier: 'synthetic_gold:month' } as const;
  const quote = { ...googleTierTerms(tierStoreProduct() as any, 'month').quote,
    change: googleTierReplacement(source, target).change };
  expect(() => requireSameTierQuote(JSON.parse(JSON.stringify(quote)), quote)).not.toThrow();
  for (const change of [
    { ...quote.change!, sponsorRevision: 2 }, { ...quote.change!, familyId: 'other' },
    { ...quote.change!, currentPeriodEnd: '2031-01-01T00:00:00Z' },
    { ...quote.change!, providerStatus: 'trialing' },
  ]) expect(() => requireSameTierQuote({ ...quote, change }, quote)).toThrow('terms changed');
});

test('a timezone-less current expiry is rejected rather than interpreted as Arizona local time', () => {
  expect(() => googleTierReplacement({ ...source, current_period_end: '2030-12-11T20:00:00' },
    { tier: 'gold', period: 'year', store_identifier: 'synthetic_gold:year' })).toThrow('need verification');
});
