import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import TabsLayout, { getTabBarMetrics } from '../../app/(tabs)/_layout';
import BillingAccessBanner from '../BillingAccessBanner';
import { BillingBannerVisibilityProvider } from '../BillingBannerVisibilityContext';
import { api } from '../api';

let mockUser: { id: string } | null = { id: 'account' };
let mockPath = '/dashboard';
let mockInsets = { top: 0, bottom: 24, left: 0, right: 0 };
let mockPlatformOS: 'android' | 'ios' = 'android';
let mockTabsScreenOptions: any = null;
let mockTabScreens: Array<{ name: string; options: any }> = [];

jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../api', () => ({ api: { get: jest.fn() } }));
jest.mock('../KinnshipTabIcon', () => 'KinnshipTabIcon');
jest.mock('react-native-safe-area-context', () => ({
  useSafeAreaInsets: () => mockInsets,
}));
jest.mock('react-native', () => ({
  View: 'View',
  Text: 'Text',
  TouchableOpacity: 'TouchableOpacity',
  Platform: {
    get OS() {
      return mockPlatformOS;
    },
  },
  useWindowDimensions: () => ({ width: 412, height: 915, scale: 2.6, fontScale: 1 }),
  AppState: { currentState: 'active', addEventListener: () => ({ remove: jest.fn() }) },
}));
jest.mock('expo-router', () => {
  const React = require('react');
  const Tabs = ({ screenOptions, children }: any) => {
    mockTabsScreenOptions = screenOptions;
    mockTabScreens = [];
    return React.createElement('Tabs', { screenOptions }, children);
  };
  Tabs.Screen = ({ name, options }: any) => {
    mockTabScreens.push({ name, options });
    return React.createElement('TabsScreen', { name, options });
  };
  return {
    Tabs,
    usePathname: () => mockPath,
    useRouter: () => ({ push: jest.fn() }),
  };
});

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  mockUser = { id: 'account' };
  mockPath = '/dashboard';
  mockInsets = { top: 0, bottom: 24, left: 0, right: 0 };
  mockPlatformOS = 'android';
  mockTabsScreenOptions = null;
  mockTabScreens = [];
});

afterEach(() => {
  jest.useRealTimers();
});

describe('getTabBarMetrics', () => {
  test.each([0, 24, 48])(
    'Android with banner hidden preserves exact safe-area behavior for bottom inset %idp',
    bottomInset => {
      const metrics = getTabBarMetrics({
        platformOS: 'android',
        bottomInset,
        bannerVisible: false,
      });
      expect(metrics).toEqual({
        height: 68 + bottomInset,
        paddingTop: 8,
        paddingBottom: 10 + bottomInset,
      });
      expect(metrics.height).toBeGreaterThanOrEqual(48);
    },
  );

  test.each([0, 24, 48])(
    'Android with banner visible removes duplicate bottom safe-area inset for bottom inset %idp',
    bottomInset => {
      const metrics = getTabBarMetrics({
        platformOS: 'android',
        bottomInset,
        bannerVisible: true,
      });
      expect(metrics).toEqual({
        height: 62,
        paddingTop: 6,
        paddingBottom: 6,
      });
      expect(metrics.height).toBeGreaterThanOrEqual(48);
    },
  );

  test('iOS preserves existing safe-area behavior when hidden and avoids duplicate inset when visible', () => {
    expect(
      getTabBarMetrics({ platformOS: 'ios', bottomInset: 34, bannerVisible: false }),
    ).toEqual({
      height: 88 + 34,
      paddingTop: 8,
      paddingBottom: 28 + 34,
    });
    expect(
      getTabBarMetrics({ platformOS: 'ios', bottomInset: 34, bannerVisible: true }),
    ).toEqual({
      height: 64,
      paddingTop: 6,
      paddingBottom: 8,
    });
  });
});

describe('TabsLayout + BillingAccessBanner visibility coordination', () => {
  test.each([0, 24, 48])(
    'omits duplicate insets.bottom on Android (%idp) when courtesy banner is visible and preserves banner system clearance',
    async bottomInset => {
      mockPlatformOS = 'android';
      mockInsets = { top: 0, bottom: bottomInset, left: 0, right: 0 };
      (api.get as jest.Mock).mockResolvedValue({
        data: {
          account_id: 'account',
          stage: 'courtesy',
          full_access: true,
          new_sos: true,
          courtesy_until: '2026-12-14T20:25:36.643Z',
          sos_until: '2026-12-21T20:25:36.643Z',
        },
      });

      let tree: ReturnType<typeof TestRenderer.create>;
      await act(async () => {
        tree = TestRenderer.create(
          <BillingBannerVisibilityProvider>
            <TabsLayout />
            <BillingAccessBanner />
          </BillingBannerVisibilityProvider>,
        );
      });

      const banner = tree!.root.findByProps({ testID: 'billing-access-banner' });
      expect(banner.props.style.paddingBottom).toBe(Math.max(10, bottomInset));
      expect(mockTabsScreenOptions.tabBarStyle).toMatchObject({
        height: 62,
        paddingTop: 6,
        paddingBottom: 6,
      });
      expect(mockTabsScreenOptions.tabBarLabelStyle).toEqual({ fontSize: 12, fontWeight: '600' });
      expect(mockTabScreens.map(s => ({ name: s.name, title: s.options.title }))).toEqual([
        { name: 'dashboard', title: 'Family' },
        { name: 'me', title: 'Me' },
        { name: 'alerts', title: 'Alerts' },
      ]);
      act(() => tree!.unmount());
    },
  );

  test.each([0, 24, 48])(
    'preserves exact Android (%idp) tab-bar safe-area inset when billing access is paid and banner is hidden',
    async bottomInset => {
      mockPlatformOS = 'android';
      mockInsets = { top: 0, bottom: bottomInset, left: 0, right: 0 };
      (api.get as jest.Mock).mockResolvedValue({
        data: {
          account_id: 'account',
          stage: 'paid',
          full_access: true,
          new_sos: true,
        },
      });

      let tree: ReturnType<typeof TestRenderer.create>;
      await act(async () => {
        tree = TestRenderer.create(
          <BillingBannerVisibilityProvider>
            <TabsLayout />
            <BillingAccessBanner />
          </BillingBannerVisibilityProvider>,
        );
      });

      expect(tree!.root.findAllByProps({ testID: 'billing-access-banner' })).toHaveLength(0);
      expect(mockTabsScreenOptions.tabBarStyle).toMatchObject({
        height: 68 + bottomInset,
        paddingTop: 8,
        paddingBottom: 10 + bottomInset,
      });
      act(() => tree!.unmount());
    },
  );

  test('updates tab-bar spacing cleanly without stale state when billing access changes from courtesy to paid or route changes', async () => {
    mockPlatformOS = 'android';
    mockInsets = { top: 0, bottom: 48, left: 0, right: 0 };
    (api.get as jest.Mock).mockResolvedValueOnce({
      data: {
        account_id: 'account',
        stage: 'courtesy',
        full_access: true,
        new_sos: true,
        courtesy_until: '2026-12-14T20:25:36.643Z',
        sos_until: '2026-12-21T20:25:36.643Z',
      },
    });

    let tree: ReturnType<typeof TestRenderer.create>;
    await act(async () => {
      tree = TestRenderer.create(
        <BillingBannerVisibilityProvider>
          <TabsLayout />
          <BillingAccessBanner />
        </BillingBannerVisibilityProvider>,
      );
    });
    expect(mockTabsScreenOptions.tabBarStyle).toMatchObject({
      height: 62,
      paddingTop: 6,
      paddingBottom: 6,
    });

    // Navigating to /me hides the banner, so the tab bar restores Android 48dp inset immediately.
    mockPath = '/me';
    await act(async () => {
      tree!.update(
        <BillingBannerVisibilityProvider>
          <TabsLayout />
          <BillingAccessBanner />
        </BillingBannerVisibilityProvider>,
      );
    });
    expect(tree!.root.findAllByProps({ testID: 'billing-access-banner' })).toHaveLength(0);
    expect(mockTabsScreenOptions.tabBarStyle).toMatchObject({
      height: 116,
      paddingTop: 8,
      paddingBottom: 58,
    });

    // Returning to /dashboard after upgrading to paid keeps banner hidden and preserves 48dp inset.
    (api.get as jest.Mock).mockResolvedValueOnce({
      data: {
        account_id: 'account',
        stage: 'paid',
        full_access: true,
        new_sos: true,
      },
    });
    mockPath = '/dashboard';
    await act(async () => {
      tree!.update(
        <BillingBannerVisibilityProvider>
          <TabsLayout />
          <BillingAccessBanner />
        </BillingBannerVisibilityProvider>,
      );
    });
    expect(tree!.root.findAllByProps({ testID: 'billing-access-banner' })).toHaveLength(0);
    expect(mockTabsScreenOptions.tabBarStyle).toMatchObject({
      height: 116,
      paddingTop: 8,
      paddingBottom: 58,
    });
    act(() => tree!.unmount());
  });
});
