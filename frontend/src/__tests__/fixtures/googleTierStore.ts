/** Synthetic SDK boundary only: never a product catalog or a real purchase. */
export function tierStoreProduct(identifier = 'synthetic_silver:month', period = 'month', price = 4.99) {
  const billingPeriod = { iso8601: period === 'month' ? 'P1M' : 'P1Y' };
  const full = {
    billingPeriod, recurrenceMode: 1, billingCycleCount: null, offerPaymentMode: null,
    price: { amountMicros: Math.round(price * 1_000_000), currencyCode: 'USD', formatted: `$${price}` },
  };
  const base: any = {
    id: identifier.split(':')[1], storeProductId: identifier, productId: identifier.split(':')[0],
    isBasePlan: true, isPrepaid: false, installmentsInfo: null, tags: [],
    billingPeriod, fullPricePhase: full, freePhase: null, pricingPhases: [full],
  };
  return {
    identifier, price, priceString: `$${price}`, currencyCode: 'USD',
    subscriptionOptions: [base],
  };
}

export function addTrial(product: ReturnType<typeof tierStoreProduct>, duration = 'P14D', offerId = 'trial14d') {
  const base = product.subscriptionOptions[0];
  const free = {
    billingPeriod: { iso8601: duration }, recurrenceMode: 2, billingCycleCount: 1,
    offerPaymentMode: 'FREE_TRIAL',
    price: { amountMicros: 0, currencyCode: 'USD', formatted: '$0.00' },
  };
  const trial = {
    ...base, id: `${base.id}:${offerId}`, isBasePlan: false,
    freePhase: free, pricingPhases: [free, base.fullPricePhase],
  };
  product.subscriptionOptions.push(trial);
  return trial;
}
