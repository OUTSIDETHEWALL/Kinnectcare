import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import BillingAccessBanner, { accessMessage, validAccess } from '../BillingAccessBanner';
import { api } from '../api';

let mockUser: { id: string } | null = { id: 'account' };
let mockPath = '/dashboard';
let mockDimensions = { width: 412, height: 915, scale: 2.6, fontScale: 1 };
const mockPush = jest.fn();
jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../api', () => ({ api: { get: jest.fn() } }));
jest.mock('expo-router', () => ({
  usePathname: () => mockPath, useRouter: () => ({ push: mockPush }),
}));
jest.mock('react-native-safe-area-context', () => ({ useSafeAreaInsets: () => ({ top: 0, bottom: 0 }) }));
jest.mock('react-native', () => ({
  View: 'View', Text: 'Text', TouchableOpacity: 'TouchableOpacity',
  useWindowDimensions: () => mockDimensions,
  AppState: { currentState: 'active', addEventListener: () => ({ remove: jest.fn() }) },
}));
beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  mockUser = { id: 'account' };
  mockPath = '/dashboard';
  mockDimensions = { width: 412, height: 915, scale: 2.6, fontScale: 1 };
});
afterEach(() => { jest.useRealTimers(); });

test('malformed coverage cannot crash navigation or invent a banner', () => {
  for (const value of [null, {}, 'bad', { stage: 'courtesy', full_access: true, new_sos: true }]) {
    expect(validAccess(value)).toBe(false);
  }
  expect(validAccess({ stage: 'paid', full_access: true, new_sos: true })).toBe(true);
  expect(accessMessage({ stage: 'paid', full_access: true, new_sos: true })).toBeNull();
  expect(accessMessage({ stage: 'grandfathered', full_access: true, new_sos: true })).toBeNull();
});

test.each(['/welcome', '/permissions', '/join-family', '/upgrade'])(
  'does not fetch or intervene in onboarding/navigation on %s', async path => {
    mockPath = path;
    let tree: ReturnType<typeof TestRenderer.create>;
    await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
    expect(api.get).not.toHaveBeenCalled();
    expect(tree!.toJSON()).toBeNull();
    act(() => tree!.unmount());
  },
);

test('renders compact horizontal banner with right-aligned Review button and preserves navigation', async () => {
  (api.get as jest.Mock).mockResolvedValue({ data: {
    account_id: 'account', stage: 'restricted', full_access: false, new_sos: false,
  } });
  let tree: ReturnType<typeof TestRenderer.create>;
  await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
  const banner = tree!.root.findByProps({ testID: 'billing-access-banner' });
  expect(banner.props.style.flexDirection).toBe('row');
  expect(banner.props.style.alignItems).toBe('center');
  const button = tree!.root.findByProps({ testID: 'billing-access-review-plan' });
  expect(button.props.accessibilityRole).toBe('button');
  expect(button.props.accessibilityLabel).toBe('Review plan');
  expect(button.props.style.width).toBeGreaterThanOrEqual(110);
  expect(button.props.style.width).toBeLessThanOrEqual(125);
  expect(button.props.style.minHeight).toBeGreaterThanOrEqual(50);
  expect(button.props.style.minHeight).toBeLessThanOrEqual(52);
  expect(button.props.style.backgroundColor).toBe('#1B5E35');
  const label = button.findByType('Text');
  expect(label.props.children).toBe('Review');
  expect(label.props.style.color).toBe('#FFFFFF');
  expect(label.props.style.fontWeight).toBe('700');
  expect(label.props.style.fontSize).toBeGreaterThanOrEqual(16);
  expect(label.props.style.fontSize).toBeLessThanOrEqual(17);
  act(() => button.props.onPress());
  expect(mockPush).toHaveBeenCalledWith('/upgrade');
  act(() => tree!.unmount());
});

test('courtesy banner preserves courtesy dates, concise safety copy, and stacks for large fonts or narrow phones', async () => {
  const courtesyUntil = '2026-12-14T20:25:36.643Z';
  const sosUntil = '2026-12-21T20:25:36.643Z';
  (api.get as jest.Mock).mockResolvedValue({ data: {
    account_id: 'account', stage: 'courtesy', full_access: true, new_sos: true,
    courtesy_until: courtesyUntil, sos_until: sosUntil,
  } });
  let tree: ReturnType<typeof TestRenderer.create>;
  await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
  const banner = tree!.root.findByProps({ testID: 'billing-access-banner' });
  const rendered = JSON.stringify(tree!.toJSON());
  expect(rendered).toContain('Full courtesy access ends');
  expect(rendered).toContain('Safety-only protection follows');
  expect(rendered.toLowerCase()).not.toContain('permanent free');
  expect(banner.props.style.flexDirection).toBe('row');
  act(() => tree!.unmount());

  mockDimensions = { width: 412, height: 915, scale: 2.6, fontScale: 1.5 };
  await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
  const stackedBanner = tree!.root.findByProps({ testID: 'billing-access-banner' });
  const stackedButton = tree!.root.findByProps({ testID: 'billing-access-review-plan' });
  expect(stackedBanner.props.style.flexDirection).toBe('column');
  expect(stackedButton.props.style.width).toBe('100%');
  act(() => tree!.unmount());
});

test('hides banner completely when verified paid Silver/Gold or grandfathered coverage is active', async () => {
  for (const stage of ['paid', 'grandfathered']) {
    (api.get as jest.Mock).mockResolvedValue({ data: {
      account_id: 'account', stage, full_access: true, new_sos: true,
    } });
    let tree: ReturnType<typeof TestRenderer.create>;
    await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
    expect(tree!.toJSON()).toBeNull();
    act(() => tree!.unmount());
  }
});

test('never shows another authenticated account response', async () => {
  (api.get as jest.Mock).mockResolvedValue({ data: {
    account_id: 'other', stage: 'restricted', full_access: false, new_sos: false,
  } });
  let tree: ReturnType<typeof TestRenderer.create>;
  await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
  expect(tree!.toJSON()).toBeNull();
  act(() => tree!.unmount());
});
