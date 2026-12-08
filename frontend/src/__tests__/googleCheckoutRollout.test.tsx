import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';

type RenderedNode = {
  props: { children?: unknown; testID?: string; style?: { marginTop?: number; fontSize?: number } };
};

const mockStatus = jest.fn();
const mockCheckout = jest.fn();
const mockPurchase = jest.fn();
const mockRestore = jest.fn();
const mockBrowser = jest.fn();
const mockManagementPost = jest.fn();
const mockTierPurchase = jest.fn();
const mockTier = {
  options: [{id: 'silver_month', tier: 'silver', period: 'month', price: 'localized Silver price'}],
  busy: false, error: null,
  purchase: mockTierPurchase, restore: jest.fn(),
};
const mockGoogle = {
  enabled: true, error: null as string | null, plans: {
    month: { product: { priceString: 'store monthly' } },
    year: { product: { priceString: 'store annual' } },
  },
  purchase: mockPurchase, restore: mockRestore,
};
jest.mock('../api', () => ({
  getBillingStatus: () => mockStatus(), createCheckoutSession: (...args: unknown[]) => mockCheckout(...args),
  api: {
    get: async () => ({ data: await mockStatus() }),
    post: (...args: unknown[]) => mockManagementPost(...args),
  },
}));
jest.mock('../useGoogleBilling', () => ({ useGoogleBilling: () => mockGoogle }));
jest.mock('../useTierBilling', () => ({ useTierBilling: () => mockTier }));
jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: { id: 'synthetic-user' } }) }));
jest.mock('react-native', () => ({
  Platform: { OS: 'android' }, NativeModules: { RNPurchases: { setupPurchases: jest.fn() } },
  View: 'View', Text: 'Text', Image: 'Image', ScrollView: 'ScrollView', TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'Spinner', StyleSheet: { create: (x: any) => x },
  useWindowDimensions: () => ({ width: 420, height: 900, fontScale: 1, scale: 1 }),
  Linking: { openURL: jest.fn() }, Alert: { alert: jest.fn() },
}));
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn() }), useLocalSearchParams: () => ({}),
  Stack: { Screen: () => null },
}));
jest.mock('react-native-safe-area-context', () => ({ SafeAreaView: 'SafeAreaView' }));
jest.mock('expo-web-browser', () => ({ openAuthSessionAsync: (...args: unknown[]) => mockBrowser(...args) }));
jest.mock('../Icon', () => ({ Icon: 'Icon' }));
jest.mock('@expo/vector-icons/Ionicons', () => 'Icon');
jest.mock('../../assets/images/kinnship-logo-dark.png', () => 1);
import Upgrade from '../../app/upgrade';
import Manage from '../../app/manage-subscription';

let tree: ReturnType<typeof TestRenderer.create>;
beforeEach(() => {
  jest.clearAllMocks();
  mockGoogle.enabled = true;
  mockGoogle.error = null;
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'true';
  process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'true';
  mockStatus.mockResolvedValue({ plan: 'free', google_billing: { purchases_enabled: true } });
  mockCheckout.mockResolvedValue({ checkout_url: 'https://checkout.example.test/session' });
  mockBrowser.mockResolvedValue({ type: 'cancel' });
  mockPurchase.mockResolvedValue({ plan: 'family_plan' });
  mockRestore.mockResolvedValue({ plan: 'family_plan' });
});
afterEach(async () => {
  if (tree) await act(async () => { tree.unmount(); });
  delete process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED;
  delete process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED;
});
async function mount() { await act(async () => { tree = TestRenderer.create(<Upgrade />); }); }

test('explicit tier rollout renders store prices and routes checkout only to the tier purchase action', async () => {
  const state = {available: true, tier: 'grandfathered', member_count: 2, member_limit: 2,
    over_capacity: false, can_purchase: true, paid_through: null, cancel_at_period_end: false};
  mockStatus.mockResolvedValue({plan: 'free', google_billing: {purchases_enabled: true}, silver_gold: state});
  mockTierPurchase.mockResolvedValue({plan:'family_plan', google_billing: {purchases_enabled: true}, silver_gold:{
    ...state, can_purchase: false, tier:'silver', member_limit:3, financial_state:'verified_paid',
  }});
  await mount();
  expect(tree.root.findByProps({testID:'silver-gold-plans'})).toBeTruthy();
  expect(tree.root.findAllByProps({testID:'upgrade-cta-annual'})).toHaveLength(0);
  expect(JSON.stringify(tree.toJSON())).toContain('localized Silver price');
  await act(async () => { tree.root.findByProps({testID:'purchase-plan'}).props.onPress(); });
  expect(mockTierPurchase).toHaveBeenCalledWith('silver_month');
  expect(mockPurchase).not.toHaveBeenCalled();
  expect(mockCheckout).not.toHaveBeenCalled();
  expect(tree.root.findByProps({testID:'purchase-plan'}).props.disabled).toBe(true);
});

test('tier replacement stays disabled when the client purchase switch is off', async () => {
  process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'false';
  mockStatus.mockResolvedValue({
    plan:'family_plan', google_billing:{purchases_enabled:true},
    silver_gold:{available:true,tier:'silver',member_count:2,member_limit:3,
      can_purchase:false,can_replace:true},
  });
  await mount();
  expect(tree.root.findByProps({testID:'purchase-plan'}).props.disabled).toBe(true);
  await act(async () => { tree.root.findByProps({testID:'purchase-plan'}).props.onPress(); });
  expect(mockTierPurchase).not.toHaveBeenCalled();
  expect(mockPurchase).not.toHaveBeenCalled();
  expect(mockCheckout).not.toHaveBeenCalled();
});

test('tier management shows the actual plan and zero allowance without claiming unlimited access', async () => {
  mockStatus.mockResolvedValue({plan:'free', member_count:1, member_limit:0,
    silver_gold:{available:true,tier:'unsubscribed',member_limit:0}});
  await act(async () => { tree = TestRenderer.create(<Manage />); });
  const text = JSON.stringify(tree.toJSON());
  expect(text).toContain('No paid subscription');
  expect(text).toContain(' / 0');
  expect(text).not.toContain('(unlimited)');
});

test('tier review state preserves management and shows an explicit review message instead of enabling checkout', async () => {
  mockStatus.mockResolvedValue({plan:'free', silver_gold:{
    available:true,tier:'review_required',member_count:2,member_limit:2,
    over_capacity:false,can_purchase:false,requires_review:true,
  }});
  await mount();
  expect(JSON.stringify(tree.toJSON())).toContain('Billing ownership or account eligibility needs review');
  expect(tree.root.findByProps({testID:'purchase-plan'}).props.disabled).toBe(true);
  expect(tree.root.findByProps({testID:'manage-plan'})).toBeTruthy();
});

test.each(['integration', 'client-purchase', 'server-purchase'])(
  '%s disabled cannot restore Android Stripe offers or checkout', async flag => {
    if (flag === 'integration') process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'false';
    if (flag === 'client-purchase') process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'false';
    if (flag === 'server-purchase') mockStatus.mockResolvedValue({ plan: 'free', google_billing: { purchases_enabled: false } });
    await mount();
    expect(tree.root.findAllByProps({ testID: 'upgrade-cta-annual' })).toHaveLength(0);
    expect(tree.root.findAllByProps({ testID: 'upgrade-cta-monthly' })).toHaveLength(0);
    expect(tree.root.findAllByProps({ testID: 'android-stripe-retired' })).toHaveLength(1);
    expect(mockCheckout).not.toHaveBeenCalled();
    expect(mockBrowser).not.toHaveBeenCalled();
    expect(mockPurchase).not.toHaveBeenCalled();
  },
);

test('failed plan loading does not advertise fallback prices or Stripe checkout', async () => {
  mockStatus.mockRejectedValueOnce(new Error('Network disconnected'));
  await mount();
  expect(tree.root.findAllByProps({ testID: 'upgrade-load-error' })).toHaveLength(1);
  expect(tree.root.findAllByProps({ testID: 'android-stripe-retired' })).toHaveLength(1);
  const text = JSON.stringify(tree.toJSON());
  expect(text).not.toContain('$11.99');
  expect(text).not.toContain('$99.99');
  expect(text).not.toContain('Powered by Stripe');
  expect(mockCheckout).not.toHaveBeenCalled();
  expect(mockBrowser).not.toHaveBeenCalled();
});

test('unpaid non-eligible Android management has no legacy purchase prompt', async () => {
  mockStatus.mockResolvedValue({ plan: 'free', google_billing: { purchases_enabled: false } });
  await act(async () => { tree = TestRenderer.create(<Manage />); });
  expect(tree.root.findAllByProps({ testID: 'subscription-upgrade-cta' })).toHaveLength(0);
  expect(tree.root.findAllByProps({ testID: 'subscription-purchases-unavailable' })).toHaveLength(1);
  expect(mockCheckout).not.toHaveBeenCalled();
});

test('explicit two-sided Google rollout uses store purchase and never Stripe', async () => {
  await mount();
  await act(async () => { await tree.root.findByProps({ testID: 'upgrade-google-buy-year' }).props.onPress(); });
  expect(mockPurchase).toHaveBeenCalledWith('year');
  expect(mockCheckout).not.toHaveBeenCalled();
});

test('a started or failed Google purchase never falls through to Stripe', async () => {
  mockPurchase.mockRejectedValueOnce(new Error('Verification pending'));
  await mount();
  await act(async () => { await tree.root.findByProps({ testID: 'upgrade-google-buy-year' }).props.onPress(); });
  expect(mockCheckout).not.toHaveBeenCalled();
});

test.each(['year', 'month'])('cosmetic changes retain the %s purchase button and original handler', async interval => {
  await mount();
  const button = tree.root.findByProps({ testID: `upgrade-google-buy-${interval}` });
  expect(button.props.disabled).toBe(false);
  const style = Object.assign({}, ...button.props.style.filter(Boolean));
  expect(style.height).toBeGreaterThanOrEqual(48);
  await act(async () => { await button.props.onPress(); });
  expect(mockPurchase).toHaveBeenCalledWith(interval);
  expect(mockCheckout).not.toHaveBeenCalled();
});

test('upgrade uses the approved logo with preserved proportions and an accessible label', async () => {
  await mount();
  const logo = tree.root.findByType('Image' as any);
  expect(logo.props.source).toBe(1);
  expect(logo.props.resizeMode).toBe('contain');
  expect(logo.props.accessible).toBe(true);
  expect(logo.props.accessibilityLabel).toBe('Kinnship shield and checkmark logo');
  expect(logo.props.style.width).toBe(56);
  expect(logo.props.style.height).toBe(56);
});

test.each([null, ''])('ready Google checkout does not reserve an empty notice above pricing (%s)', async error => {
  mockGoogle.error = error;
  await mount();
  const footers = tree.root.findAllByType('Text' as any)
    .filter((node: RenderedNode) => node.props.style?.marginTop === 24 && node.props.style?.fontSize === 12);
  // Only the actual billing disclosure remains; no blank footer adds a 24px gap.
  expect(footers).toHaveLength(1);
  expect(footers[0].props.children).toContain('billed by Google Play');
});

test('real Google errors remain visible above accessible annual and monthly options', async () => {
  mockGoogle.error = 'Could not load Google Play products.';
  await mount();
  expect(tree.root.findAllByType('Text' as any).some(
    (node: RenderedNode) => node.props.children === 'Could not load Google Play products.',
  )).toBe(true);
  const options = tree.root.findAllByType('View' as any)
    .filter((node: RenderedNode) => /^upgrade-google-(year|month)$/.test(node.props.testID || ''));
  expect(options.map((node: RenderedNode) => node.props.testID)).toEqual(['upgrade-google-year', 'upgrade-google-month']);
  expect(tree.root.findAllByType('ScrollView' as any)).toHaveLength(1);
});

test('the existing unavailable message is retained without altering rollout gating', async () => {
  mockGoogle.enabled = false;
  await mount();
  expect(tree.root.findAllByType('Text' as any).some(
    (node: RenderedNode) => node.props.children === 'Google Play subscriptions are not available in this version yet.',
  )).toBe(true);
  expect(mockPurchase).not.toHaveBeenCalled();
});

test('presentation keeps text scaling enabled and does not truncate text to shrink the screen', async () => {
  await mount();
  for (const node of tree.root.findAllByType('Text' as any)) {
    expect(node.props.allowFontScaling).not.toBe(false);
    expect(node.props.maxFontSizeMultiplier).toBeUndefined();
    expect(node.props.numberOfLines).toBeUndefined();
  }
  for (const id of ['upgrade-google-year', 'upgrade-google-month']) {
    const option = tree.root.findAllByType('View' as any).find((node: RenderedNode) => node.props.testID === id)!;
    const style = Object.assign({}, ...option.props.style.filter(Boolean));
    expect(style.height).toBeUndefined();
    expect(style.overflow).not.toBe('hidden');
  }
});

test('restore retains the original Google restore handler and never opens Stripe', async () => {
  await mount();
  const button = tree.root.findByProps({ testID: 'google-restore' });
  expect(button.props.disabled).toBe(false);
  await act(async () => { await button.props.onPress(); });
  expect(mockRestore).toHaveBeenCalledTimes(1);
  expect(mockCheckout).not.toHaveBeenCalled();
});

test.each(['cancel', 'resume'])('dual-provider %s UI explicitly manages Stripe without claiming Google was changed', async action => {
  const status = {
    plan: 'family_plan', billing_provider: 'stripe', billing_providers: ['stripe', 'google_play'],
    is_billing_owner: true, cancel_at_period_end: action === 'resume',
    current_period_end: '2027-01-01T00:00:00Z',
  };
  mockStatus.mockResolvedValue(status);
  mockManagementPost.mockResolvedValue({ data: { cancelled: true, resumed: true, immediate: false, billing_status: status } });
  await act(async () => { tree = TestRenderer.create(<Manage />); });
  const alerts = require('react-native').Alert.alert as jest.Mock;
  await act(async () => { await tree.root.findByProps({ testID: `subscription-${action}` }).props.onPress(); });
  if (action === 'cancel') {
    const [title, message, buttons] = alerts.mock.calls[alerts.mock.calls.length - 1];
    expect(title).toContain('Stripe');
    expect(message).toContain('Google Play subscription continues');
    await act(async () => { await buttons.find((b: any) => b.style === 'destructive').onPress(); });
  }
  expect(mockManagementPost).toHaveBeenCalledWith(`/billing/${action}`, { provider: 'stripe' });
  expect(alerts.mock.calls[alerts.mock.calls.length - 1][0]).toContain('Stripe');
});

const googleSubscriber = {
  plan: 'family_plan', billing_provider: 'google_play',
  billing_providers: ['google_play'], is_billing_owner: true,
  cancel_at_period_end: false, current_period_end: '2027-01-01T00:00:00Z',
};

async function mountManage(status: any) {
  mockStatus.mockResolvedValue(status);
  await act(async () => { tree = TestRenderer.create(<Manage />); });
}

function googleCancelDialog() {
  const alerts = require('react-native').Alert.alert as jest.Mock;
  return alerts.mock.calls[alerts.mock.calls.length - 1];
}

test('Google owner sees an accessible cancellation button below the existing management option', async () => {
  await mountManage(googleSubscriber);
  const buttons = tree.root.findAllByType('TouchableOpacity' as any);
  const portalIndex = buttons.findIndex((node: any) => node.props.testID === 'subscription-portal');
  const cancelIndex = buttons.findIndex((node: any) => node.props.testID === 'subscription-google-cancel');
  expect(cancelIndex).toBe(portalIndex + 1);
  expect(buttons[cancelIndex].props.accessibilityRole).toBe('button');
  expect(buttons[cancelIndex].props.accessibilityLabel).toBe('Cancel Subscription');
  expect(buttons[cancelIndex].props.disabled).toBe(false);
  expect(tree.root.findAllByProps({ testID: 'subscription-cancel' })).toHaveLength(0);
});

test('Google cancellation confirmation keeps the subscription unless the user continues', async () => {
  await mountManage(googleSubscriber);
  await act(async () => { tree.root.findByProps({ testID: 'subscription-google-cancel' }).props.onPress(); });
  const [title, message, buttons] = googleCancelDialog();
  expect(title).toBe('Cancel your subscription?');
  expect(message).toBe("You'll be taken to Google Play to cancel your subscription. Your subscription benefits will remain available until the end of your current paid period.");
  expect(buttons.map((b: any) => b.text)).toEqual(['Keep Subscription', 'Continue to Google Play']);
  expect(buttons[0]).toEqual({ text: 'Keep Subscription', style: 'cancel' });
  // Native Alert dismisses the cancel action without invoking any mutation.
  expect(require('react-native').Linking.openURL).not.toHaveBeenCalled();
  expect(mockManagementPost).not.toHaveBeenCalled();
  expect(mockPurchase).not.toHaveBeenCalled();
  expect(mockRestore).not.toHaveBeenCalled();
});

test('Continue reuses the working Google management destination without changing paid status', async () => {
  const linking = require('react-native').Linking.openURL as jest.Mock;
  linking.mockResolvedValue(undefined);
  await mountManage(googleSubscriber);
  await act(async () => { tree.root.findByProps({ testID: 'subscription-google-cancel' }).props.onPress(); });
  const [, , buttons] = googleCancelDialog();
  await act(async () => { buttons[1].onPress(); });
  expect(linking).toHaveBeenCalledWith('https://play.google.com/store/account/subscriptions');
  const destination = linking.mock.calls[0][0];
  await act(async () => { await tree.root.findByProps({ testID: 'subscription-portal' }).props.onPress(); });
  expect(linking.mock.calls[1][0]).toBe(destination);
  expect(mockManagementPost).not.toHaveBeenCalled();
  expect(mockStatus).toHaveBeenCalledTimes(1);
  expect(tree.root.findAllByProps({ testID: 'subscription-upgrade-cta' })).toHaveLength(0);
  expect(tree.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(1);
  expect(require('react-native').Alert.alert).toHaveBeenCalledTimes(1);
});

test('a Google management launch failure offers a manual fallback and preserves access', async () => {
  const linking = require('react-native').Linking.openURL as jest.Mock;
  linking.mockRejectedValueOnce(new Error('No browser available'));
  await mountManage(googleSubscriber);
  await act(async () => { tree.root.findByProps({ testID: 'subscription-google-cancel' }).props.onPress(); });
  const [, , buttons] = googleCancelDialog();
  await act(async () => { buttons[1].onPress(); });
  expect(require('react-native').Alert.alert).toHaveBeenLastCalledWith(
    'Could not open Google Play', 'Open Play Store and choose Payments & subscriptions.',
  );
  expect(mockManagementPost).not.toHaveBeenCalled();
  expect(tree.root.findAllByProps({ testID: 'subscription-upgrade-cta' })).toHaveLength(0);
});

test.each([
  ['free', { plan: 'free' }],
  ['expired Google subscription', { ...googleSubscriber, plan: 'free' }],
  ['Stripe subscriber', { ...googleSubscriber, billing_provider: 'stripe', billing_providers: ['stripe'] }],
  ['family beneficiary', { ...googleSubscriber, is_billing_owner: false }],
  ['already stopping renewal', { ...googleSubscriber, cancel_at_period_end: true }],
  ['unknown billing status', null],
])('%s does not see a Google cancellation action', async (_label, status) => {
  await mountManage(status);
  expect(tree.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(0);
});

test('Stripe subscribers retain their existing billing portal and explicit Stripe cancellation', async () => {
  const status = { ...googleSubscriber, billing_provider: 'stripe', billing_providers: ['stripe'],
    stripe_manage_url: 'https://billing.stripe.test/portal' };
  require('react-native').Linking.canOpenURL = jest.fn().mockResolvedValue(true);
  await mountManage(status);
  await act(async () => { await tree.root.findByProps({ testID: 'subscription-portal' }).props.onPress(); });
  expect(require('react-native').Linking.openURL).toHaveBeenCalledWith(status.stripe_manage_url);
  expect(tree.root.findAllByProps({ testID: 'subscription-cancel' })).toHaveLength(1);
  expect(mockManagementPost).not.toHaveBeenCalled();
});

test('Google restore keeps its original handler on Manage Subscription', async () => {
  mockRestore.mockResolvedValueOnce(googleSubscriber);
  await mountManage(googleSubscriber);
  await act(async () => { await tree.root.findByProps({ testID: 'subscription-google-restore' }).props.onPress(); });
  expect(mockRestore).toHaveBeenCalledTimes(1);
  expect(mockPurchase).not.toHaveBeenCalled();
  expect(mockManagementPost).not.toHaveBeenCalled();
});
