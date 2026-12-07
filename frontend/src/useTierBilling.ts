import { useLayoutEffect, useRef, useState } from 'react';
import { useAuth } from './AuthContext';
import {
  googlePurchasesEnabled, loadGoogleTierPlans, purchaseGoogleTierPlan, restoreGooglePurchases,
} from './googlePurchases';
import type { TierBillingStatus } from './tierBilling';
import type { TierPlanOption } from './SilverGoldPlans';

export function useTierBilling(status?: TierBillingStatus) {
  const { user } = useAuth();
  const current = useRef(user?.id);
  const locked = useRef(false);
  const [options, setOptions] = useState<TierPlanOption[]>([]);
  const [loadingPrices, setLoadingPrices] = useState(true);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const purchasesAvailable = googlePurchasesEnabled();
  const requestKey = status?.available && user?.id && purchasesAvailable
    ? JSON.stringify([
      user.id, status.offering_id, status.can_purchase, status.can_replace,
      status.replacement_source?.store_identifier, status.replacement_source?.provider_status,
      status.replacement_source?.current_period_end,
    ])
    : null;
  useLayoutEffect(() => {
    current.current = user?.id;
    return () => { current.current = undefined; };
  }, [user?.id]);
  useLayoutEffect(() => {
    setOptions([]);
    setError(null);
    setLoadingPrices(false);
    setSettledKey(null);
    if (!status?.available || !user?.id) return;
    if (!purchasesAvailable) {
      setError('Google Play billing is unavailable on this installation. Existing records and billing management remain available.');
      return;
    }
    setLoadingPrices(true);
    let alive = true;
    const id = user.id;
    const key = requestKey;
    void loadGoogleTierPlans(id, () => alive ? current.current : undefined).then(
      value => { if (alive) { setOptions(value); setLoadingPrices(false); setSettledKey(key); } },
      reason => {
        if (alive) {
          setError(reason?.message || 'Google Play plans are temporarily unavailable.');
          setLoadingPrices(false);
          setSettledKey(key);
        }
      },
    );
    return () => { alive = false; };
  }, [status?.available, status?.offering_id, status?.can_purchase, status?.can_replace,
    status?.replacement_source?.store_identifier, status?.replacement_source?.provider_status,
    status?.replacement_source?.current_period_end, user?.id, purchasesAvailable, requestKey]);

  const effectiveLoadingPrices = Boolean(requestKey && (loadingPrices || settledKey !== requestKey));

  async function run<T>(action: (id: string) => Promise<T>) {
    if (!status?.available || !user?.id || locked.current) {
      throw new Error('Billing action unavailable or already in progress.');
    }
    locked.current = true;
    setBusy(true);
    setError(null);
    const id = user.id;
    try {
      return await action(id);
    } catch (reason: any) {
      if (current.current === id && !reason?.userCancelled) {
        setError(reason?.message || 'Billing could not be verified. Please retry later.');
      }
      throw reason;
    } finally {
      locked.current = false;
      if (current.current === id) setBusy(false);
    }
  }
  return {
    options, loadingPrices: effectiveLoadingPrices, busy, error,
    purchase: (id: string) => run(account => purchaseGoogleTierPlan(
      id, account, () => current.current, options.find(option => option.id === id)?.checkoutQuote,
    )),
    restore: () => run(account => restoreGooglePurchases(account, () => current.current)),
  };
}
