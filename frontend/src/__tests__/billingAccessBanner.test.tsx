import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import BillingAccessBanner, { accessMessage, validAccess } from '../BillingAccessBanner';
import { api } from '../api';

let mockUser: { id: string } | null = { id: 'account' };
let mockPath = '/dashboard';
const mockPush = jest.fn();
jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../api', () => ({ api: { get: jest.fn() } }));
jest.mock('expo-router', () => ({
  usePathname: () => mockPath, useRouter: () => ({ push: mockPush }),
}));
jest.mock('react-native-safe-area-context', () => ({ useSafeAreaInsets: () => ({ top: 0, bottom: 0 }) }));
jest.mock('react-native', () => ({
  View: 'View', Text: 'Text', TouchableOpacity: 'TouchableOpacity',
  AppState: { currentState: 'active', addEventListener: () => ({ remove: jest.fn() }) },
}));
beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  mockUser = { id: 'account' };
  mockPath = '/dashboard';
});
afterEach(() => { jest.useRealTimers(); });

test('malformed coverage cannot crash navigation or invent a banner', () => {
  for (const value of [null, {}, 'bad', { stage: 'courtesy', full_access: true, new_sos: true }]) {
    expect(validAccess(value)).toBe(false);
  }
  expect(validAccess({ stage: 'paid', full_access: true, new_sos: true })).toBe(true);
  expect(accessMessage({ stage: 'paid', full_access: true, new_sos: true })).toBeNull();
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

test('shows a protected-route notice and a review path without blocking the app', async () => {
  (api.get as jest.Mock).mockResolvedValue({ data: {
    account_id: 'account', stage: 'restricted', full_access: false, new_sos: false,
  } });
  let tree: ReturnType<typeof TestRenderer.create>;
  await act(async () => { tree = TestRenderer.create(<BillingAccessBanner />); });
  expect(tree!.root.findByProps({ testID: 'billing-access-banner' })).toBeTruthy();
  act(() => tree!.root.findByProps({ accessibilityRole: 'button' }).props.onPress());
  expect(mockPush).toHaveBeenCalledWith('/upgrade');
  act(() => tree!.unmount());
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
