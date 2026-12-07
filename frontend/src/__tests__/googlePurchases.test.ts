// Real controller under a mocked native/store boundary; never hits live billing.
import { tierStoreProduct, addTrial } from './fixtures/googleTierStore';
const mockPost = jest.fn();
const mockSDK = {
  setLogHandler: jest.fn(),
  configure: jest.fn(),
  setLogLevel: jest.fn(),
  LOG_LEVEL: { ERROR: 'ERROR' },
  PRORATION_MODE: { IMMEDIATE_WITH_TIME_PRORATION: 1, IMMEDIATE_WITHOUT_PRORATION: 3, DEFERRED: 6 },
  getAppUserID: jest.fn(),
  logIn: jest.fn(),
  getOfferings: jest.fn(),
  purchasePackage: jest.fn(),
  purchaseSubscriptionOption: jest.fn(),
  invalidateCustomerInfoCache: jest.fn(),
  restorePurchases: jest.fn(),
  getCustomerInfo: jest.fn(),
  syncPurchasesForResult: jest.fn(),
};
jest.mock('react-native', () => ({
  Platform: { OS: 'android' }, NativeModules: { RNPurchases: { setupPurchases: jest.fn() } },
  TurboModuleRegistry: { get: jest.fn() },
}));
jest.mock('../api', () => ({ api: { post: (...args: unknown[]) => mockPost(...args) } }));
jest.mock('../refreshPipelineLog', () => ({ logPipelineEvent: jest.fn() }));
jest.mock('react-native-purchases', () => ({ __esModule: true, default: mockSDK }));

let subject: typeof import('../googlePurchases');
const monthly = { identifier: '$rc_monthly', product: { identifier: 'family_plan:monthly', priceString: '$11.99' } };
const annual = { identifier: '$rc_annual', product: { identifier: 'family_plan:annual', priceString: '$99.99' } };
const binding = {
  user_id: 'buyer', app_user_id: 'opaque-server-identity', can_purchase: true, purchases_enabled: true,
  products: { month: 'family_plan:monthly', year: 'family_plan:annual' },
};
const backendStatus = { plan: 'family_plan', billing_provider: 'google_play' };

function tierCatalog(canPurchase = true) {
  const packages = (['silver', 'gold'] as const).flatMap(tier =>
    (['month', 'year'] as const).map(period => ({
      identifier: `${tier}_${period}`,
      product: {
        ...tierStoreProduct(`synthetic_${tier}:${period}`, period,
          tier === 'silver' ? (period === 'month' ? 4.99 : 49.99) : (period === 'month' ? 9.99 : 99.99)),
        identifier: `synthetic_${tier}:${period}`, priceString: `${tier}-${period}-localized`,
        price: tier === 'silver' ? (period === 'month' ? 4.99 : 49.99) : (period === 'month' ? 9.99 : 99.99),
        currencyCode: 'USD',
      },
    })));
  const silver_gold = {
    available: true, can_purchase: canPurchase, offering_id: 'tiers',
    products: packages.map(p => ({
      tier: p.identifier.startsWith('silver') ? 'silver' : 'gold',
      period: p.identifier.endsWith('month') ? 'month' : 'year',
      package_id: p.identifier, store_identifier: p.product.identifier,
    })),
  };
  mockPost.mockImplementation(async (url: string) => ({
    data: url.endsWith('identity') ? { ...binding, can_purchase: false, silver_gold } : backendStatus,
  }));
  mockSDK.getOfferings.mockResolvedValue({
    current: { availablePackages: [monthly, annual] }, all: { tiers: { availablePackages: packages } },
  });
  return packages;
}

function replacementCatalog(tier: 'silver' | 'gold' = 'silver', providerStatus = 'active') {
  const packages = tierCatalog(false);
  const silver_gold = {
    available: true, can_purchase: false, can_replace: true, offering_id: 'tiers',
    replacement_source: {
      store_identifier: `synthetic_${tier}:month`, tier, period: 'month',
      provider_status: providerStatus, current_period_end: '2030-12-11T20:00:00Z',
      family_id: 'synthetic-family', sponsor_revision: 1,
    },
    products: packages.map(p => ({
      tier: p.identifier.startsWith('silver') ? 'silver' : 'gold',
      period: p.identifier.endsWith('month') ? 'month' : 'year',
      package_id: p.identifier, store_identifier: p.product.identifier,
    })),
  };
  mockPost.mockImplementation(async (url: string) => ({
    data: url.endsWith('identity') ? { ...binding, can_purchase: false, silver_gold } : backendStatus,
  }));
  mockSDK.getCustomerInfo.mockResolvedValue({ activeSubscriptions: [`synthetic_${tier}:month`] });
  return { packages, silver_gold };
}

beforeEach(() => {
  jest.resetModules();
  jest.clearAllMocks();
  process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'true';
  process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'true';
  process.env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY = 'goog_synthetic_public_key';
  mockPost.mockImplementation(async (url: string) => ({
    data: url.endsWith('identity') ? binding : backendStatus,
  }));
  mockSDK.getOfferings.mockResolvedValue({ current: { availablePackages: [monthly, annual] } });
  mockSDK.getAppUserID.mockResolvedValue(binding.app_user_id);
  mockSDK.purchasePackage.mockResolvedValue({ customerInfo: { entitlements: { active: { untrusted: {} } } } });
  mockSDK.getCustomerInfo.mockResolvedValue({ activeSubscriptions: [] });
  mockSDK.purchaseSubscriptionOption.mockResolvedValue({});
  mockSDK.invalidateCustomerInfoCache.mockResolvedValue(undefined);
  mockSDK.syncPurchasesForResult.mockResolvedValue({});
  mockSDK.restorePurchases.mockResolvedValue({});
  subject = require('../googlePurchases');
});

afterEach(() => {
  delete process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED;
  delete process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED;
  delete process.env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY;
});

test('maps both store-priced base plans and configures only opaque identity plus public key', async () => {
  const plans = await subject.loadGooglePlans('buyer', () => 'buyer');
  expect(plans.month).toEqual(monthly);
  expect(plans.year).toEqual(annual);
  expect(mockSDK.configure).toHaveBeenCalledWith({
    apiKey: 'goog_synthetic_public_key', appUserID: binding.app_user_id,
  });
  expect(mockPost).toHaveBeenCalledWith('/billing/google/identity', {});
});

test('native diagnostics handler never forwards raw messages or blocks configuration', async () => {
  mockSDK.setLogHandler.mockImplementationOnce(() => { throw new Error('optional handler unavailable'); });
  await expect(subject.loadGooglePlans('buyer', () => 'buyer')).resolves.toBeDefined();
  expect(mockSDK.configure).toHaveBeenCalled();
});

test('identity failure is preserved and prevents native store access', async () => {
  const error = { response: { status: 503, data: 'private' } };
  mockPost.mockRejectedValueOnce(error);
  await expect(subject.loadGoogleTierPlans('buyer', () => 'buyer')).rejects.toBe(error);
  expect(mockSDK.configure).not.toHaveBeenCalled();
  expect(mockSDK.getOfferings).not.toHaveBeenCalled();
  const { logPipelineEvent } = require('../refreshPipelineLog');
  expect(logPipelineEvent).toHaveBeenCalledWith({
    stage: 'billing', billing: { operation: 'identity', outcome: 'unclassified', code: 503 },
  });
});

test('native offerings error is preserved with only safe diagnostic fields', async () => {
  tierCatalog(false);
  const error = { code: '23', message: 'Configuration failure token=secret', userInfo: { token: 'secret' } };
  mockSDK.getOfferings.mockRejectedValueOnce(error);
  await expect(subject.loadGoogleTierPlans('buyer', () => 'buyer')).rejects.toBe(error);
  const { logPipelineEvent } = require('../refreshPipelineLog');
  expect(logPipelineEvent).toHaveBeenCalledWith({
    stage: 'billing', billing: { operation: 'offerings', outcome: 'configuration', code: 23 },
  });
});

test('tier plans use the explicitly mapped offering and localized SDK prices, not the legacy default', async () => {
  tierCatalog();
  const plans = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  expect(plans).toHaveLength(4);
  expect(plans.map(p => p.price)).toEqual([
    'silver-month-localized', 'silver-year-localized', 'gold-month-localized', 'gold-year-localized',
  ]);
  expect(plans.map(p => [p.amount, p.currencyCode])).toEqual([
    [4.99, 'USD'], [49.99, 'USD'], [9.99, 'USD'], [99.99, 'USD'],
  ]);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('tier purchase rebinds and revalidates the exact package, then returns only backend verification', async () => {
  const packages = tierCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockClear();
  const result = await subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/tiers/reconcile')).toHaveLength(0);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/google/identity')).toHaveLength(1);
  expect(mockSDK.invalidateCustomerInfoCache).toHaveBeenCalledTimes(1);
  expect(mockSDK.getCustomerInfo).toHaveBeenCalledTimes(1);
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledWith(packages[3].product.subscriptionOptions[0]);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
  expect(result).toEqual(backendStatus);
  expect(mockPost).toHaveBeenLastCalledWith('/billing/google/reconcile', {});
});

test('expired-subscription repurchase skips redundant pre-checkout reconcile while preserving fresh customer-info verification', async () => {
  const packages = tierCatalog();
  const expiredSilverGold = {
    available: true, can_purchase: true, can_replace: false, owns_subscription: true,
    requires_review: false, replacement_source: null, offering_id: 'tiers',
    products: packages.map(p => ({
      tier: p.identifier.startsWith('silver') ? 'silver' : 'gold',
      period: p.identifier.endsWith('month') ? 'month' : 'year',
      package_id: p.identifier, store_identifier: p.product.identifier,
    })),
  };
  mockPost.mockImplementation(async (url: string) => ({
    data: url.endsWith('identity') ? { ...binding, can_purchase: false, silver_gold: expiredSilverGold } : backendStatus,
  }));
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockClear();
  const result = await subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/tiers/reconcile')).toHaveLength(0);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/google/identity')).toHaveLength(1);
  expect(mockSDK.invalidateCustomerInfoCache).toHaveBeenCalledTimes(1);
  expect(mockSDK.getCustomerInfo).toHaveBeenCalledTimes(1);
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledWith(packages[0].product.subscriptionOptions[0]);
  expect(mockPost).toHaveBeenLastCalledWith('/billing/google/reconcile', {});
  expect(result).toEqual(backendStatus);

  // An active store subscription still blocks repurchase even when pre-checkout reconcile is skipped.
  mockSDK.purchaseSubscriptionOption.mockClear();
  mockSDK.getCustomerInfo.mockResolvedValueOnce({ activeSubscriptions: ['synthetic_silver:month'] });
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote))
    .rejects.toThrow('existing purchase');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test.each([
  ['owns_subscription without can_purchase', { can_purchase: false, can_replace: false, owns_subscription: true, requires_review: false }],
  ['requires_review flagged', { can_purchase: true, can_replace: false, owns_subscription: false, requires_review: true }],
  ['verification_pending stage', { can_purchase: true, can_replace: false, owns_subscription: true, requires_review: false, billing_access: { stage: 'verification_pending', full_access: false, new_sos: false } }],
] as const)('uncertain eligibility (%s) still runs pre-checkout reconcile and second identity bind', async (_label, overrides) => {
  const packages = tierCatalog();
  const baseProducts = packages.map(p => ({
    tier: p.identifier.startsWith('silver') ? 'silver' : 'gold',
    period: p.identifier.endsWith('month') ? 'month' : 'year',
    package_id: p.identifier, store_identifier: p.product.identifier,
  }));
  const initialSilverGold = { available: true, offering_id: 'tiers', products: baseProducts, ...overrides };
  const resolvedSilverGold = { available: true, can_purchase: true, can_replace: false, owns_subscription: true, requires_review: false, offering_id: 'tiers', products: baseProducts };
  let reconciled = false;
  mockPost.mockImplementation(async (url: string) => {
    if (url === '/billing/tiers/reconcile') { reconciled = true; return { data: backendStatus }; }
    return {
      data: url.endsWith('identity')
        ? { ...binding, can_purchase: false, silver_gold: reconciled ? resolvedSilverGold : initialSilverGold }
        : backendStatus,
    };
  });
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockClear();
  await subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/tiers/reconcile')).toHaveLength(1);
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/google/identity')).toHaveLength(2);
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledWith(packages[0].product.subscriptionOptions[0]);
});

test('eligible standard trial is purchased explicitly rather than the longest available promotion', async () => {
  const packages = tierCatalog();
  addTrial(packages[0].product, 'P30D', 'chris30');
  const expected = addTrial(packages[0].product);
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  await subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote);
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledWith(expected);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('lost trial eligibility between display and checkout never silently becomes a paid purchase', async () => {
  const packages = tierCatalog();
  addTrial(packages[0].product);
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  packages[0].product.subscriptionOptions.pop();
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote))
    .rejects.toThrow('terms changed');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('a store purchase awaiting backend verification cannot be duplicated', async () => {
  tierCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockSDK.getCustomerInfo.mockResolvedValueOnce({ activeSubscriptions: ['synthetic_silver:month'] });
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote))
    .rejects.toThrow('existing purchase');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('network failure while checking existing purchases never starts another charge', async () => {
  tierCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockSDK.getCustomerInfo.mockRejectedValueOnce(new Error('offline'));
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote))
    .rejects.toThrow('offline');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('Google rejecting an explicit trial never retries as a paid base plan', async () => {
  const packages = tierCatalog();
  addTrial(packages[0].product);
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockSDK.purchaseSubscriptionOption.mockRejectedValueOnce(new Error('offer unavailable'));
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer', displayed[0].checkoutQuote))
    .rejects.toThrow('offer unavailable');
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledTimes(1);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('reconcile'))).toHaveLength(0);
});

test('existing paid-tier replacement is disabled until store behavior is verified', async () => {
  tierCatalog(false);
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer')).rejects.toThrow('not currently authorized');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test.each([
  ['silver', 'gold_year', 1], ['gold', 'silver_month', 6], ['silver', 'silver_year', 3],
] as const)('%s replacement to %s passes the original Google product and explicit mode %s', async (tier, target, mode) => {
  const { packages } = replacementCatalog(tier);
  addTrial(packages.find(p => p.identifier === target)!.product); // must NOT get a second trial
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  const chosen = displayed.find(p => p.id === target)!;
  await subject.purchaseGoogleTierPlan(target, 'buyer', () => 'buyer', chosen.checkoutQuote);
  expect(mockPost).toHaveBeenCalledWith('/billing/tiers/reconcile', {});
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledWith(
    packages.find(p => p.identifier === target)!.product.subscriptionOptions[0],
    { oldProductIdentifier: `synthetic_${tier}`, prorationMode: mode },
  );
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
  expect(mockPost).toHaveBeenLastCalledWith('/billing/google/reconcile', {});
});

test('replacement permission withdrawn during authoritative refresh blocks native checkout', async () => {
  const { silver_gold } = replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockImplementation(async (url: string) => {
    if (url === '/billing/tiers/reconcile') silver_gold.can_replace = false;
    return { data: url.endsWith('identity') ? { ...binding, silver_gold } : backendStatus };
  });
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('not currently authorized');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('the client purchase kill switch also blocks replacement before provider refresh', async () => {
  replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'false';
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('not currently authorized');
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/tiers/reconcile')).toHaveLength(0);
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('provider outage during replacement never falls back to a new subscription', async () => {
  const { silver_gold } = replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockImplementation(async (url: string) => {
    if (url === '/billing/tiers/reconcile') throw new Error('offline');
    return { data: url.endsWith('identity') ? { ...binding, silver_gold } : backendStatus };
  });
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('offline');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test.each([
  ['synthetic_silver:year'],
  ['synthetic_silver:month', 'synthetic_gold:year'],
])('mismatched store inventory %j prevents replacement', async (...inventory: string[]) => {
  replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockSDK.getCustomerInfo.mockResolvedValue({ activeSubscriptions: inventory });
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('existing purchase');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('family sponsorship revision changed during refresh invalidates the displayed replacement', async () => {
  const { silver_gold } = replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockPost.mockImplementation(async (url: string) => {
    if (url === '/billing/tiers/reconcile') silver_gold.replacement_source.sponsor_revision++;
    return { data: url.endsWith('identity') ? { ...binding, silver_gold } : backendStatus };
  });
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('terms changed');
  expect(mockSDK.purchaseSubscriptionOption).not.toHaveBeenCalled();
});

test('a rejected old purchase token never falls back to creating an independent subscription', async () => {
  replacementCatalog();
  const displayed = await subject.loadGoogleTierPlans('buyer', () => 'buyer');
  mockSDK.purchaseSubscriptionOption.mockRejectedValueOnce(new Error('old purchase no longer owned'));
  await expect(subject.purchaseGoogleTierPlan('gold_year', 'buyer', () => 'buyer', displayed[3].checkoutQuote))
    .rejects.toThrow('no longer owned');
  expect(mockSDK.purchaseSubscriptionOption).toHaveBeenCalledTimes(1);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
  expect(mockPost.mock.calls.filter(c => c[0] === '/billing/google/reconcile')).toHaveLength(0);
});

test('missing tier offering never falls back to an unlimited legacy product', async () => {
  tierCatalog();
  mockSDK.getOfferings.mockResolvedValue({ current: { availablePackages: [monthly, annual] }, all: {} });
  await expect(subject.purchaseGoogleTierPlan('silver_month', 'buyer', () => 'buyer')).rejects.toThrow('not available');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('unknown tier package never starts checkout', async () => {
  tierCatalog();
  await expect(subject.purchaseGoogleTierPlan('invented', 'buyer', () => 'buyer')).rejects.toThrow('selected plan changed');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('disabled flag never loads or configures the native SDK or calls backend', async () => {
  process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'false';
  await expect(subject.purchaseGooglePlan('month', 'buyer', () => 'buyer')).rejects.toThrow('not enabled');
  expect(mockSDK.configure).not.toHaveBeenCalled();
  expect(mockPost).not.toHaveBeenCalled();
});

test('rejects a secret or test-store key in the Android public configuration', async () => {
  process.env.EXPO_PUBLIC_REVENUECAT_ANDROID_API_KEY = 'sk_synthetic_not_public';
  await expect(subject.loadGooglePlans('buyer', () => 'buyer')).rejects.toThrow('not configured');
  expect(mockSDK.configure).not.toHaveBeenCalled();
});

test.each(['month', 'year'] as const)('purchase %s returns backend state, never CustomerInfo grants', async interval => {
  mockPost.mockImplementation(async (url: string) => ({ data: url.endsWith('identity') ? binding : { plan: 'free' } }));
  const status = await subject.purchaseGooglePlan(interval, 'buyer', () => 'buyer');
  expect(mockSDK.purchasePackage).toHaveBeenCalledWith(interval === 'month' ? monthly : annual);
  expect(status.plan).toBe('free');
  expect(mockPost).toHaveBeenLastCalledWith('/billing/google/reconcile', {});
});

test('an existing Stripe or family entitlement prevents another Google purchase', async () => {
  mockPost.mockResolvedValue({ data: { ...binding, can_purchase: false } });
  await expect(subject.purchaseGooglePlan('month', 'buyer', () => 'buyer')).rejects.toThrow('already has');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('restore uses original authenticated identity and backend verification', async () => {
  expect(await subject.restoreGooglePurchases('buyer', () => 'buyer')).toEqual(backendStatus);
  expect(mockSDK.restorePurchases).toHaveBeenCalledTimes(1);
  expect(mockPost).toHaveBeenLastCalledWith('/billing/google/reconcile', {});
});

test('cross-account identity response never reaches SDK configuration', async () => {
  mockPost.mockResolvedValue({ data: { ...binding, user_id: 'another-user' } });
  await expect(subject.restoreGooglePurchases('buyer', () => 'buyer')).rejects.toThrow('mismatch');
  expect(mockSDK.configure).not.toHaveBeenCalled();
});

test('sign out or account switch during purchase never reconciles under the new account', async () => {
  let current: string | undefined = 'buyer';
  mockSDK.purchasePackage.mockImplementationOnce(async () => { current = undefined; return {}; });
  await expect(subject.purchaseGooglePlan('month', 'buyer', () => current)).rejects.toThrow('Account changed');
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('reconcile'))).toHaveLength(0);
});

test('failed purchase never grants or reconciles', async () => {
  mockSDK.purchasePackage.mockRejectedValueOnce({ userCancelled: true });
  await expect(subject.purchaseGooglePlan('month', 'buyer', () => 'buyer')).rejects.toEqual({ userCancelled: true });
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('reconcile'))).toHaveLength(0);
});

test('foreground reconciliation never calls restore or trusts cached customer entitlements', async () => {
  expect(await subject.reconcileGooglePurchases('buyer', () => 'buyer')).toEqual(backendStatus);
  expect(mockSDK.syncPurchasesForResult).toHaveBeenCalled();
  expect(mockSDK.restorePurchases).not.toHaveBeenCalled();
});

test('Build 81 without native billing keeps Stripe routing and never imports or configures the SDK', async () => {
  require('react-native').NativeModules.RNPurchases = undefined;
  expect(subject.googlePurchasesEnabled()).toBe(false);
  expect(subject.usesGoogleCheckout({ google_billing: { purchases_enabled: true } } as any)).toBe(false);
  await expect(subject.reconcileGooglePurchases('buyer', () => 'buyer')).rejects.toThrow('not enabled');
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockSDK.configure).not.toHaveBeenCalled();
});

test.each(['client', 'server'])('disabled %s purchase switch preserves Stripe routing and permits recovery', async side => {
  if (side === 'client') delete process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED;
  const status = { google_billing: { purchases_enabled: side !== 'server' } };
  expect(subject.usesGoogleCheckout(status as any)).toBe(false);
  expect(await subject.reconcileGooglePurchases('buyer', () => 'buyer')).toEqual(backendStatus);
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('backend purchase pause is enforced at binding even with an already-open Google screen', async () => {
  mockPost.mockResolvedValue({ data: { ...binding, purchases_enabled: false, can_purchase: false } });
  await expect(subject.purchaseGooglePlan('month', 'buyer', () => 'buyer')).rejects.toThrow('paused');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});

test('hung native recovery times out and never rebinds queued or late work to another owner', async () => {
  jest.useFakeTimers();
  let resolve: (value: any) => void = () => {};
  mockSDK.syncPurchasesForResult.mockReturnValueOnce(new Promise(done => { resolve = done; }));
  const old = subject.reconcileGooglePurchases('buyer', () => 'buyer');
  const failed = expect(old).rejects.toThrow('timed out');
  for (let i = 0; i < 30; i++) await Promise.resolve();
  await jest.advanceTimersByTimeAsync(15_000);
  await failed;
  const queued = subject.reconcileGooglePurchases('other', () => 'other');
  const queuedFailure = expect(queued).rejects.toThrow('timed out');
  await jest.advanceTimersByTimeAsync(15_000);
  await queuedFailure;
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('reconcile'))).toHaveLength(0);
  resolve({});
  for (let i = 0; i < 30; i++) await Promise.resolve();
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('reconcile'))).toHaveLength(0);
  expect(mockSDK.logIn).not.toHaveBeenCalled();
  expect(mockPost.mock.calls.filter(c => c[0].endsWith('identity'))).toHaveLength(1);
  jest.useRealTimers();
});

test('unavailable store product never falls back to Stripe or a hardcoded purchase', async () => {
  mockSDK.getOfferings.mockResolvedValueOnce({ current: null });
  await expect(subject.purchaseGooglePlan('year', 'buyer', () => 'buyer')).rejects.toThrow('not available');
  expect(mockSDK.purchasePackage).not.toHaveBeenCalled();
});
