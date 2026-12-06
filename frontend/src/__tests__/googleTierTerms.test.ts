import { googleTierTerms, requireSameTierQuote } from '../googleTierTerms';
import { tierStoreProduct, addTrial } from './fixtures/googleTierStore';

const terms = (product: any, period: 'month' | 'year' = 'month') => googleTierTerms(product, period);

test.each(['P14D', 'P2W'])('selects the eligible reviewed trial expressed as %s', duration => {
  const product = tierStoreProduct();
  const trial = addTrial(product, duration);
  expect(terms(product).option).toBe(trial);
  expect(terms(product).quote.trialDays).toBe(14);
  expect(terms(product).trialDisclosure).toContain('14-day');
});

test('no Google-returned trial means a disclosed full-price base plan, not invented eligibility', () => {
  const result = terms(tierStoreProduct());
  expect(result.quote.trialDays).toBeNull();
  expect(result.trialDisclosure).toContain('No eligible standard trial');
});

test('a longer developer promotion is never automatically selected', () => {
  const product = tierStoreProduct();
  addTrial(product, 'P30D', 'chris30');
  const trial = addTrial(product);
  expect(terms(product).option).toBe(trial);
});

test('unapproved or explicitly ignored offers are not purchased', () => {
  const product = tierStoreProduct();
  addTrial(product, 'P30D', 'chris30');
  addTrial(product).tags = ['rc-ignore-offer'];
  expect(terms(product).option.isBasePlan).toBe(true);
});

test('separately decoded native phase objects compare by values, not reference identity', () => {
  const product = tierStoreProduct();
  addTrial(product);
  const decoded = JSON.parse(JSON.stringify(product));
  expect(terms(decoded).quote.trialDays).toBe(14);
});

test.each([
  ['wrong duration', (p: any) => { addTrial(p, 'P7D'); }],
  ['repeated trial phase', (p: any) => { addTrial(p).freePhase.billingCycleCount = 2; }],
  ['paid trial phase', (p: any) => { addTrial(p).freePhase.price.amountMicros = 100; }],
  ['currency mismatch', (p: any) => { p.subscriptionOptions[0].fullPricePhase.price.currencyCode = 'CAD'; }],
  ['wrong renewal period', (p: any) => { p.subscriptionOptions[0].fullPricePhase.billingPeriod.iso8601 = 'P1Y'; }],
  ['wrong price', (p: any) => { p.price = 99; }],
  ['missing metadata', (p: any) => { p.subscriptionOptions = null; }],
  ['foreign product', (p: any) => { p.subscriptionOptions[0].storeProductId = 'somebody_else:month'; }],
  ['duplicate base plan', (p: any) => { p.subscriptionOptions.push(p.subscriptionOptions[0]); }],
  ['duplicate trial', (p: any) => { addTrial(p); addTrial(p); }],
])('rejects %s without substituting a different paid option', (_label, change) => {
  const product = tierStoreProduct();
  change(product);
  expect(() => terms(product)).toThrow('incomplete or unexpected');
});

test('annual pricing/renewal remains store derived', () => {
  const product = tierStoreProduct('synthetic_gold:year', 'year', 99.99);
  expect(terms(product, 'year').quote).toMatchObject({ renewalMicros: 99990000, billingPeriod: 'P1Y' });
});

test('changed eligibility requires reviewing the new quote rather than silently charging', () => {
  const product = tierStoreProduct();
  addTrial(product);
  const displayed = terms(product).quote;
  product.subscriptionOptions.pop();
  expect(() => requireSameTierQuote(displayed, terms(product).quote)).toThrow('terms changed');
});

test('matching displayed terms pass; missing, price-changed and currency-changed quotes fail closed', () => {
  const quote = terms(tierStoreProduct()).quote;
  expect(() => requireSameTierQuote({ ...quote }, quote)).not.toThrow();
  for (const displayed of [undefined, { ...quote, renewalMicros: 1 }, { ...quote, currencyCode: 'CAD' }]) {
    expect(() => requireSameTierQuote(displayed, quote)).toThrow('terms changed');
  }
});
