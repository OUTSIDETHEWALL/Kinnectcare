import type { TierCheckoutChange, TierProduct, TierReplacementSource } from './tierBilling';

/** No grants, local date arithmetic, prices, or new trials are manufactured here. */
export function googleTierReplacement(
  source: TierReplacementSource, target: Pick<TierProduct, 'store_identifier' | 'tier' | 'period'>,
): { change?: TierCheckoutChange; disclosure: string; unavailableReason?: string } {
  if (source.store_identifier === target.store_identifier) {
    return { disclosure: 'This is your current plan. No purchase is needed.', unavailableReason: 'Current plan' };
  }
  if (!['active', 'trialing'].includes(source.provider_status)) {
    return { disclosure: 'Restore or manage your subscription before changing plans.', unavailableReason: 'Verification required' };
  }
  if (
    source.store_identifier.split(':').length !== 2
    || source.store_identifier.split(':').some(id => !id)
    || !source.family_id || !Number.isInteger(source.sponsor_revision) || source.sponsor_revision < 0
    || !['silver', 'gold'].includes(source.tier) || !['month', 'year'].includes(source.period)
    || !/(Z|[+-]\d\d:\d\d)$/.test(source.current_period_end)
    || !Number.isFinite(Date.parse(source.current_period_end))
  ) throw new Error('Current subscription details need verification before a plan change.');
  const periodEnd = new Date(source.current_period_end).toISOString();
  const date = new Date(periodEnd).toLocaleString();
  let mode: TierCheckoutChange['mode'];
  let disclosure: string;
  if (source.tier === target.tier) {
    if (source.period === target.period) throw new Error('Conflicting current plan mapping.');
    // DEFERRED is not supported for these same-subscription base-plan changes.
    mode = 'without_proration';
    disclosure = `Change billing period without an immediate charge. Your remaining paid or trial period through ${date} is preserved. Google Play confirms the next charge and billing schedule. No new trial is requested.`;
  } else if (source.tier === 'gold') {
    mode = 'deferred';
    disclosure = `Keep Gold through ${date}; Silver takes effect at renewal. Existing family members and records are kept, even if the family exceeds Silver's limit. Google Play confirms the next charge. No new trial is requested.`;
  } else if (source.provider_status === 'trialing') {
    mode = 'without_proration';
    disclosure = `Upgrade to Gold now and keep the remainder of your existing trial through ${date}. Google Play confirms the renewal charge. No second trial is requested.`;
  } else {
    mode = 'time_proration';
    disclosure = 'Upgrade to Gold immediately. Google Play converts your remaining paid value into time credit and adjusts the renewal date. Review the final Google Play terms. No new trial is requested.';
  }
  return {
    change: {
      oldStoreIdentifier: source.store_identifier, mode, familyId: source.family_id,
      sponsorRevision: source.sponsor_revision, currentPeriodEnd: periodEnd,
      providerStatus: source.provider_status,
    },
    disclosure,
  };
}
