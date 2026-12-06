import { annualSavingsPercent } from '../tierPricing';

test.each([
  [4.99, 49.99, '16.5'],
  [9.99, 99.99, '16.6'],
])('derives accurate annual savings for %s/month and %s/year', (month, year, expected) => {
  const value = annualSavingsPercent(
    { amount: month, currencyCode: 'USD' },
    { amount: year, currencyCode: 'USD' },
  );
  expect(value?.toFixed(1)).toBe(expected);
});

test.each([
  [undefined, { amount: 49.99, currencyCode: 'USD' }],
  [{ amount: 4.99, currencyCode: 'USD' }, undefined],
  [{ amount: NaN, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'USD' }],
  [{ amount: Infinity, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'USD' }],
  [{ amount: 0, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'USD' }],
  [{ amount: -1, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'USD' }],
  [{ amount: 4.99 }, { amount: 49.99 }],
  [{ amount: 4.99, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'CAD' }],
  [{ amount: 4.99, currencyCode: 'USD' }, { amount: 59.88, currencyCode: 'USD' }],
  [{ amount: 4.99, currencyCode: 'USD' }, { amount: 69.99, currencyCode: 'USD' }],
  [{ amount: 4.99, currencyCode: 'USD' }, { amount: Infinity, currencyCode: 'USD' }],
  [{ amount: Number.MAX_VALUE, currencyCode: 'USD' }, { amount: 49.99, currencyCode: 'USD' }],
])('does not invent savings from missing, incompatible or invalid store prices', (month, year) => {
  expect(annualSavingsPercent(month, year)).toBeNull();
});
