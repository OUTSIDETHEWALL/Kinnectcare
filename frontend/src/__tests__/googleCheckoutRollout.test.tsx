import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';

const mockStatus = jest.fn();
const mockCheckout = jest.fn();
const mockPurchase = jest.fn();
const mockRestore = jest.fn();
const mockBrowser = jest.fn();
const mockManagementPost = jest.fn();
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
jest.mock('react-native', () => ({
  Platform: { OS: 'android' }, NativeModules: { RNPurchases: { setupPurchases: jest.fn() } },
  View: 'View', Text: 'Text', Image: 'Image', ScrollView: 'ScrollView', TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'Spinner', StyleSheet: { create: (x: any) => x },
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

test.each(['integration', 'client-purchase', 'server-purchase'])(
  '%s disabled preserves the existing Android Stripe checkout end to end', async flag => {
    if (flag === 'integration') process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'false';
    if (flag === 'client-purchase') process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'false';
    if (flag === 'server-purchase') mockStatus.mockResolvedValue({ plan: 'free', google_billing: { purchases_enabled: false } });
    await mount();
    const button = tree.root.findByProps({ testID: 'upgrade-cta-annual' });
    await act(async () => { await button.props.onPress(); });
    expect(mockCheckout).toHaveBeenCalledWith('kinnship://upgrade', 'year');
    expect(mockBrowser).toHaveBeenCalledWith('https://checkout.example.test/session', 'kinnship://upgrade');
    expect(mockPurchase).not.toHaveBeenCalled();
  },
);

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
    .filter(node => node.props.style?.marginTop === 24 && node.props.style?.fontSize === 12);
  // Only the actual billing disclosure remains; no blank footer adds a 24px gap.
  expect(footers).toHaveLength(1);
  expect(footers[0].props.children).toContain('billed by Google Play');
});

test('real Google errors remain visible above accessible annual and monthly options', async () => {
  mockGoogle.error = 'Could not load Google Play products.';
  await mount();
  expect(tree.root.findAllByType('Text' as any).some(
    node => node.props.children === 'Could not load Google Play products.',
  )).toBe(true);
  const options = tree.root.findAllByType('View' as any)
    .filter(node => /^upgrade-google-(year|month)$/.test(node.props.testID || ''));
  expect(options.map(node => node.props.testID)).toEqual(['upgrade-google-year', 'upgrade-google-month']);
  expect(tree.root.findAllByType('ScrollView' as any)).toHaveLength(1);
});

test('the existing unavailable message is retained without altering rollout gating', async () => {
  mockGoogle.enabled = false;
  await mount();
  expect(tree.root.findAllByType('Text' as any).some(
    node => node.props.children === 'Google Play subscriptions are not available in this version yet.',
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
    const option = tree.root.findAllByType('View' as any).find(node => node.props.testID === id)!;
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
