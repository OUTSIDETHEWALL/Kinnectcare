import type { PurchasesPackage } from 'react-native-purchases';
import type { TierCheckoutChange } from './tierBilling';

type Product = PurchasesPackage['product'];
type Option = NonNullable<Product['subscriptionOptions']>[number];

/** A displayed quote is not an entitlement or a promise of store eligibility. */
export type TierCheckoutQuote = {
  storeIdentifier: string;
  optionIdentifier: string;
  currencyCode: string;
  renewalMicros: number;
  billingPeriod: string;
  trialDays: 14 | null;
  change?: TierCheckoutChange;
};

function invalid(): never {
  throw new Error('Google Play plan terms are incomplete or unexpected. No purchase was started.');
}

function phaseKey(phase: Option['pricingPhases'][number]) {
  return [
    phase.billingPeriod.iso8601, phase.price.amountMicros, phase.price.currencyCode,
    phase.recurrenceMode, phase.billingCycleCount, phase.offerPaymentMode,
  ].join('|');
}

/** Select only the reviewed standard trial, never the SDK's longest-offer default. */
export function googleTierTerms(product: Product, period: 'month' | 'year', allowTrial = true) {
  const identifiers = product.identifier.split(':');
  if (identifiers.length !== 2 || identifiers.some(id => !id)) invalid();
  const [subscriptionId, basePlanId] = identifiers;
  const options = product.subscriptionOptions;
  if (!Array.isArray(options) || !options.length) invalid();
  const matches = (option: Option) =>
    option.storeProductId === product.identifier && option.productId === subscriptionId;
  const basePlans = options.filter(option => matches(option) && option.isBasePlan && option.id === basePlanId);
  if (basePlans.length !== 1) invalid();
  const trials = options.filter(option => allowTrial && matches(option) && !option.isBasePlan
    && option.id === `${basePlanId}:trial14d` && !option.tags?.includes('rc-ignore-offer'));
  if (trials.length > 1) invalid();
  const option = trials[0] || basePlans[0];
  const full = option.fullPricePhase;
  const billingPeriod = period === 'month' ? 'P1M' : 'P1Y';
  const renewalMicros = Math.round(product.price * 1_000_000);
  if (
    option.isPrepaid || option.installmentsInfo || !full
    || !Number.isSafeInteger(renewalMicros) || renewalMicros <= 0
    || !product.currencyCode || full.price.currencyCode !== product.currencyCode
    || full.price.amountMicros !== renewalMicros || full.recurrenceMode !== 1
    || full.billingPeriod.iso8601 !== billingPeriod
    || option.billingPeriod?.iso8601 !== billingPeriod
  ) invalid();
  if (trials.length) {
    const free = option.freePhase;
    if (
      !free || !['P14D', 'P2W'].includes(free.billingPeriod.iso8601)
      || free.price.amountMicros !== 0 || free.price.currencyCode !== product.currencyCode
      || free.billingCycleCount !== 1 || free.recurrenceMode !== 2
      || free.offerPaymentMode !== 'FREE_TRIAL'
      || option.pricingPhases.length !== 2
      || phaseKey(option.pricingPhases[0]) !== phaseKey(free)
      || phaseKey(option.pricingPhases[1]) !== phaseKey(full)
    ) invalid();
  } else if (option.freePhase || option.pricingPhases.length !== 1
    || phaseKey(option.pricingPhases[0]) !== phaseKey(full)) {
    invalid();
  }
  const quote: TierCheckoutQuote = {
    storeIdentifier: product.identifier, optionIdentifier: option.id,
    currencyCode: product.currencyCode, renewalMicros, billingPeriod,
    trialDays: trials.length ? 14 : null,
  };
  return {
    option, quote,
    trialDisclosure: trials.length
      ? 'Google Play currently offers a 14-day free trial for this account. Confirm eligibility and renewal terms in Google Play before purchasing.'
      : 'No eligible standard trial was returned by Google Play. Review the price and renewal terms before purchasing.',
  };
}

export function requireSameTierQuote(expected: TierCheckoutQuote | undefined, actual: TierCheckoutQuote) {
  const key = (quote: TierCheckoutQuote) => JSON.stringify([
    quote.storeIdentifier, quote.optionIdentifier, quote.currencyCode, quote.renewalMicros,
    quote.billingPeriod, quote.trialDays, quote.change?.oldStoreIdentifier, quote.change?.mode,
    quote.change?.familyId, quote.change?.sponsorRevision, quote.change?.currentPeriodEnd,
    quote.change?.providerStatus,
  ]);
  if (!expected || key(expected) !== key(actual)) {
    throw new Error('Google Play plan terms changed. Reopen your plan screen before purchasing.');
  }
}
