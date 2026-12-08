// Native billing is loaded only after authenticated, capability-checked binding.
// Never import this native package at module scope: older OTA runtimes lack it.
import { NativeModules, Platform, TurboModuleRegistry } from 'react-native';
import { api, BillingStatus } from './api';
import type { PurchasesPackage } from 'react-native-purchases';
import type { TierBillingStatus } from './tierBilling';
import { googleTierTerms, requireSameTierQuote } from './googleTierTerms';
import type { TierCheckoutQuote } from './googleTierTerms';
import { googleTierReplacement } from './googleTierReplacement';
import { billingFailure, billingCatalog } from './billingDiagnostics';

type Binding = {
  user_id: string;
  app_user_id: string;
  can_purchase: boolean;
  purchases_enabled: boolean;
  products: { month: string; year: string };
  silver_gold?: TierBillingStatus;
};
type SDK = typeof import('react-native-purchases').default;
export type GooglePlans = Partial<Record<'month' | 'year', PurchasesPackage>>;

export function googlePurchasesEnabled() {
  if (Platform.OS !== 'android' || process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED !== 'true') return false;
  try {
    const native = NativeModules?.RNPurchases || TurboModuleRegistry?.get('RNPurchases');
    return typeof native?.setupPurchases === 'function';
  } catch {
    return false; // Build 81 / Expo Go / non-native runtime: never import the SDK.
  }
}

export function usesGoogleCheckout(status: BillingStatus | null) {
  return googlePurchasesEnabled()
    && process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED === 'true'
    && status?.google_billing?.purchases_enabled === true;
}

// Serializes native SDK identity changes across screens and rapid account switches.
let queue: Promise<unknown> = Promise.resolve();
let configured = false;
function exclusive<T>(action: (deadlineCheck: () => void) => Promise<T>, timeoutMs?: number): Promise<T> {
  let expired = false;
  const deadlineCheck = () => { if (expired) throw new Error('Google billing timed out. Please retry later.'); };
  const next = queue.catch(() => undefined).then(() => { deadlineCheck(); return action(deadlineCheck); });
  // Never unlock identity mutation on timeout. An outstanding native call can
  // finish late; subsequent expired jobs must skip before rebinding the SDK.
  queue = next;
  if (!timeoutMs) return next;
  let timer: ReturnType<typeof setTimeout>;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      expired = true;
      reject(new Error('Google billing timed out. Please retry later.'));
    }, timeoutMs);
  });
  return Promise.race([next, timeout]).finally(() => clearTimeout(timer));
}

async function bind(expectedUser: string, currentUser: () => string | undefined, deadlineCheck = () => {}) {
  if (!googlePurchasesEnabled()) throw new Error('Google Play billing is not enabled.');
  const apiKey = process.env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY;
  if (!apiKey?.startsWith('goog_')) throw new Error('Google Play billing is not configured.');
  const check = () => {
    deadlineCheck();
    if (!expectedUser || currentUser() !== expectedUser) throw new Error('Account changed. Reopen your plan screen.');
  };
  check();
  const { data: binding } = await api.post<Binding>('/billing/google/identity', {}).catch(error => {
    billingFailure('identity', error);
    throw error;
  });
  check();
  if (binding.user_id !== expectedUser) throw new Error('Billing account mismatch.');
  const Purchases: SDK = (await import('react-native-purchases')).default;
  check();
  if (!configured) {
    // Existing native API; keep ERROR level and never forward raw SDK messages.
    try {
      Purchases.setLogHandler((_level, message) => billingFailure('sdk', message));
    } catch { /* optional diagnostics must not prevent SDK configuration */ }
    await Purchases.setLogLevel(Purchases.LOG_LEVEL.ERROR);
    check();
    Purchases.configure({ apiKey, appUserID: binding.app_user_id });
    configured = true;
  } else if (await Purchases.getAppUserID() !== binding.app_user_id) {
    check();
    await Purchases.logIn(binding.app_user_id);
  }
  check();
  return { Purchases, binding, check };
}

function selectPlans(packages: PurchasesPackage[], products: Binding['products']): GooglePlans {
  const result: GooglePlans = {};
  for (const interval of ['month', 'year'] as const) {
    result[interval] = packages.find(p => p.product.identifier === products[interval]);
  }
  return result;
}

export function loadGooglePlans(userId: string, current: () => string | undefined) {
  return exclusive(async () => {
    const { Purchases, binding, check } = await bind(userId, current);
    const offerings = await Purchases.getOfferings();
    check();
    return selectPlans(offerings.current?.availablePackages || [], binding.products);
  });
}

export function purchaseGooglePlan(interval: 'month' | 'year', userId: string, current: () => string | undefined) {
  return exclusive(async () => {
    const { Purchases, binding, check } = await bind(userId, current);
    if (!usesGoogleCheckout({ google_billing: { purchases_enabled: binding.purchases_enabled } } as BillingStatus)) {
      throw new Error('New Google Play purchases are paused. No purchase was started.');
    }
    if (!binding.can_purchase) throw new Error('Your account or family already has an active subscription.');
    const offerings = await Purchases.getOfferings();
    check();
    const selected = selectPlans(offerings.current?.availablePackages || [], binding.products)[interval];
    if (!selected) throw new Error('This plan is not available from Google Play. Please try again later.');
    await Purchases.purchasePackage(selected);
    check();
    // A successful purchase callback is not authorization for family access.
    const response = await api.post<BillingStatus>('/billing/google/reconcile', {});
    check();
    return response.data;
  });
}

export function restoreGooglePurchases(userId: string, current: () => string | undefined) {
  return exclusive(async () => {
    const { Purchases, check } = await bind(userId, current);
    await Purchases.restorePurchases();
    check();
    const response = await api.post<BillingStatus>('/billing/google/reconcile', {});
    check();
    return response.data;
  });
}

export function reconcileGooglePurchases(userId: string, current: () => string | undefined) {
  return exclusive(async deadlineCheck => {
    const { Purchases, check } = await bind(userId, current, deadlineCheck);
    // Non-interactive, original-owner-only synchronization asks Play for pending
    // receipts. CustomerInfo caching alone does not prove receipt recovery.
    await Purchases.syncPurchasesForResult();
    check();
    const response = await api.post<BillingStatus>('/billing/google/reconcile', {});
    check();
    return response.data;
  }, 15_000);
}

function tierPackages(binding: Binding, offerings: Awaited<ReturnType<SDK['getOfferings']>>) {
  const state = binding.silver_gold;
  if (!state?.available) throw new Error('Silver and Gold billing is not active for this family.');
  const offering = offerings.all[state.offering_id];
  billingCatalog(Boolean(offering), offering?.availablePackages.length ?? 0);
  if (!offering) throw new Error('These plans are not available from Google Play. Please retry later.');
  return state.products.map(product => {
    const selected = offering.availablePackages.find(p =>
      p.identifier === product.package_id && p.product.identifier === product.store_identifier);
    if (!selected?.product.priceString) throw new Error('Google Play plan pricing is incomplete. No purchase was started.');
    return { ...product, selected };
  });
}

function tierTerms(product: ReturnType<typeof tierPackages>[number], binding: Binding):
ReturnType<typeof googleTierTerms> & { unavailableReason?: string } {
  const source = binding.silver_gold?.replacement_source;
  const terms = googleTierTerms(product.selected.product, product.period, !source);
  if (!source) return terms;
  const replacement = googleTierReplacement(source, product);
  return {
    ...terms, quote: { ...terms.quote, change: replacement.change },
    trialDisclosure: replacement.disclosure, unavailableReason: replacement.unavailableReason,
  };
}

export function loadGoogleTierPlans(userId: string, current: () => string | undefined) {
  return exclusive(async () => {
    const { Purchases, binding, check } = await bind(userId, current);
    const offerings = await Purchases.getOfferings().catch(error => {
      billingFailure('offerings', error);
      throw error;
    });
    check();
    return tierPackages(binding, offerings).map(p => {
      const terms = tierTerms(p, binding);
      return {
        id: p.package_id, tier: p.tier, period: p.period,
        price: p.selected.product.priceString,
        amount: p.selected.product.price,
        currencyCode: p.selected.product.currencyCode,
        checkoutQuote: terms.quote, trialDisclosure: terms.trialDisclosure,
        unavailableReason: terms.unavailableReason,
      };
    });
  });
}

function needsPreCheckoutTierReconcile(status: TierBillingStatus | undefined): boolean {
  if (!status) return false;
  if (status.can_replace || status.replacement_source) return true;
  if (status.requires_review || status.billing_access?.stage === 'verification_pending') return true;
  return Boolean(status.owns_subscription && !status.can_purchase);
}

export function purchaseGoogleTierPlan(
  packageId: string, userId: string, current: () => string | undefined,
  displayedQuote?: TierCheckoutQuote,
) {
  return exclusive(async () => {
    let context = await bind(userId, current);
    if (!usesGoogleCheckout({
      google_billing: { purchases_enabled: context.binding.purchases_enabled },
    } as BillingStatus)) {
      throw new Error('This purchase is not currently authorized. No purchase was started.');
    }
    if (needsPreCheckoutTierReconcile(context.binding.silver_gold)) {
      // Manual plan changes or uncertain subscription states require a fresh
      // authoritative provider observation before opening native checkout.
      // Never put this call in authentication, SOS or location tracking.
      await api.post('/billing/tiers/reconcile', {});
      context.check();
      context = await bind(userId, current);
    }
    const { Purchases, binding, check } = context;
    if (!usesGoogleCheckout({ google_billing: { purchases_enabled: binding.purchases_enabled } } as BillingStatus)
        || !(binding.silver_gold?.can_purchase || binding.silver_gold?.can_replace)) {
      throw new Error('This purchase is not currently authorized. No purchase was started.');
    }
    const offerings = await Purchases.getOfferings();
    check();
    const selected = tierPackages(binding, offerings).find(p => p.package_id === packageId);
    if (!selected) throw new Error('The selected plan changed. Reopen your plan screen.');
    const terms = tierTerms(selected, binding);
    if (terms.unavailableReason) throw new Error(terms.unavailableReason);
    requireSameTierQuote(displayedQuote, terms.quote);
    // This SDK signal can only DENY a new purchase, never grant family access.
    // It covers an approved store purchase whose backend reconciliation failed.
    await Purchases.invalidateCustomerInfoCache();
    check();
    const customer = await Purchases.getCustomerInfo();
    check();
    const change = terms.quote.change;
    const inventoryMatches = Array.isArray(customer.activeSubscriptions) && (change
      ? customer.activeSubscriptions.length === 1
        && customer.activeSubscriptions[0] === change.oldStoreIdentifier
      : customer.activeSubscriptions.length === 0);
    if (!inventoryMatches) {
      throw new Error('An existing purchase needs verification. Restore or refresh your subscription before purchasing again.');
    }
    // Explicit offer tokens prevent an unrelated longer promotion being selected
    // automatically. Play remains authoritative; never retry as a paid base plan.
    if (change) {
      const mode = {
        time_proration: Purchases.PRORATION_MODE.IMMEDIATE_WITH_TIME_PRORATION,
        without_proration: Purchases.PRORATION_MODE.IMMEDIATE_WITHOUT_PRORATION,
        deferred: Purchases.PRORATION_MODE.DEFERRED,
      }[change.mode];
      await Purchases.purchaseSubscriptionOption(terms.option, {
        oldProductIdentifier: change.oldStoreIdentifier.split(':')[0], prorationMode: mode,
      });
    } else {
      await Purchases.purchaseSubscriptionOption(terms.option);
    }
    check();
    const response = await api.post<BillingStatus>('/billing/google/reconcile', {});
    check();
    return response.data;
  });
}
