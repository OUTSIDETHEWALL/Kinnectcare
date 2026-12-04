/** Numeric store metadata only: never parse a localized display-price string. */
type StorePrice = {
  amount?: number;
  currencyCode?: string;
};

export function annualSavingsPercent(
  monthly?: StorePrice,
  annual?: StorePrice,
): number | null {
  const month = monthly?.amount;
  const year = annual?.amount;
  if (
    typeof month !== 'number' || !Number.isFinite(month) || month <= 0
    || typeof year !== 'number' || !Number.isFinite(year) || year <= 0
    || !monthly?.currencyCode
    || monthly.currencyCode !== annual?.currencyCode
  ) return null;
  const yearlyMonthlyPrice = month * 12;
  if (!Number.isFinite(yearlyMonthlyPrice) || year >= yearlyMonthlyPrice) return null;
  return (1 - year / yearlyMonthlyPrice) * 100;
}
