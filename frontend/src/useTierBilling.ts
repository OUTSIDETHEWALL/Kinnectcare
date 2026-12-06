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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useLayoutEffect(() => {
    current.current = user?.id;
    return () => { current.current = undefined; };
  }, [user?.id]);
  useLayoutEffect(() => {
    setOptions([]);
    setError(null);
    setLoadingPrices(false);
    if (!status?.available || !user?.id) return;
    if (!googlePurchasesEnabled()) {
      setError('Google Play billing is unavailable on this installation. Existing records and billing management remain available.');
      return;
    }
    setLoadingPrices(true);
    let alive = true;
    const id = user.id;
    void loadGoogleTierPlans(id, () => alive ? current.current : undefined).then(
      value => { if (alive) { setOptions(value); setLoadingPrices(false); } },
      reason => {
        if (alive) {
          setError(reason?.message || 'Google Play plans are temporarily unavailable.');
          setLoadingPrices(false);
        }
      },
    );
    return () => { alive = false; };
  }, [status?.available, status?.offering_id, status?.can_purchase, status?.can_replace,
    status?.replacement_source?.store_identifier, status?.replacement_source?.provider_status,
    status?.replacement_source?.current_period_end, user?.id]);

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
    options, loadingPrices, busy, error,
    purchase: (id: string) => run(account => purchaseGoogleTierPlan(
      id, account, () => current.current, options.find(option => option.id === id)?.checkoutQuote,
    )),
    restore: () => run(account => restoreGooglePurchases(account, () => current.current)),
  };
}
