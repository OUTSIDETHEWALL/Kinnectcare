/* eslint-disable @typescript-eslint/no-require-imports */
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';

// Mount the real RootLayout/RootNav with real permission, exclusivity, ownership
// and location-engine code. Only platform APIs, unrelated UI/services and the
// authenticated HTTP boundary are mocked. Never contact a live service.
describe('RootNav location recovery independent of notification onboarding', () => {
  let tree: ReturnType<typeof TestRenderer.create> | undefined;
  let Root: any;
  let sdk: any;
  let auth: any;
  let token: string | null;
  let members: any[];
  let sharing: boolean;
  let grants: { foreground: string; background: string };
  let data: Map<string, string>;
  let notifications: any;
  let location: any;
  let enabled: boolean;
  let stateListeners: Set<(state: string) => void>;
  let memberListeners: Set<() => void>;
  let router: any;
  let realPermissionScreen: boolean;
  let segments: string[];
  let memberStoreApi: any;
  let pendingInvite: { token: string; savedAt: string } | null;
  let consumedInvites: Set<string>;
  const originalFetch = global.fetch;
  const originalBase = process.env.EXPO_PUBLIC_BACKEND_URL;
  const base = 'https://example.test';

  beforeEach(() => {
    jest.resetModules();
    jest.useFakeTimers();
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    jest.doMock('react', () => React);
    process.env.EXPO_PUBLIC_BACKEND_URL = base;
    global.fetch = jest.fn(async () => { throw new Error('Live network prohibited'); });
    auth = { user: { id: 'owner', family_group_id: 'family' }, loading: false };
    token = 'verified-session';
    members = [{ id: 'member', user_id: 'owner', family_group_id: 'family' }];
    sharing = true;
    grants = { foreground: 'granted', background: 'granted' };
    enabled = false;
    data = new Map([
      ['@kinnship/permissions_handled_v1', 'true'],
      ['@kinnship/permission_decision_v2', JSON.stringify({
        foreground: 'granted', background: 'granted', notifications: 'granted',
      })],
      ['@kinnship/background_location_disclosure_shown_v1', 'true'],
      ['kc_battery_opt_prompted_v1', 'true'],
    ]);
    stateListeners = new Set();
    memberListeners = new Set();
    realPermissionScreen = false;
    pendingInvite = null;
    consumedInvites = new Set();
    segments = ['(tabs)', 'dashboard'];
    router = { replace: jest.fn((path: string) => {
      if (!realPermissionScreen) return;
      const next = path === '/(tabs)/dashboard' ? ['(tabs)', 'dashboard']
        : path === '/(auth)/permissions' ? ['(auth)', 'permissions']
        : path.startsWith('/invite/') ? ['invite', '[token]'] : ['index'];
      if (next.join('/') === segments.join('/')) return;
      segments = next;
      tree?.update(<Root />);
    }), push: jest.fn() };
    const Stack = Object.assign(({ children }: any) => (
      <>{children}{realPermissionScreen && segments[1] === 'permissions'
        ? React.createElement(require('../../app/(auth)/permissions').default) : null}</>
    ), { Screen: () => null });
    jest.doMock('expo-router', () => ({
      Stack, useRouter: () => router, useSegments: () => segments,
      usePathname: () => '/dashboard',
    }));
    jest.doMock('react-native-safe-area-context', () => ({
      SafeAreaProvider: ({ children }: any) => children,
      SafeAreaView: 'SafeAreaView',
      useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
    }));
    jest.doMock('expo-status-bar', () => ({ StatusBar: () => null }));
    jest.doMock('react-native', () => ({
      Platform: { OS: 'android' }, View: 'View', ActivityIndicator: 'ActivityIndicator',
      Text: 'Text', TouchableOpacity: 'TouchableOpacity',
      StyleSheet: { create: (value: any) => value },
      Alert: { alert: jest.fn() },
      Linking: {
        getInitialURL: jest.fn(async () => null),
        addEventListener: jest.fn(() => ({ remove: jest.fn() })),
      },
      AppState: {
        currentState: 'active',
        addEventListener: jest.fn((_name, callback) => {
          stateListeners.add(callback);
          return { remove: () => stateListeners.delete(callback) };
        }),
      },
    }));
    jest.doMock('@react-native-async-storage/async-storage', () => ({
      getItem: jest.fn(async key => data.get(key) ?? null),
      setItem: jest.fn(async (key, value) => { data.set(key, value); }),
      removeItem: jest.fn(async key => { data.delete(key); }),
    }));
    location = {
      getForegroundPermissionsAsync: jest.fn(async () => ({ status: grants.foreground })),
      getBackgroundPermissionsAsync: jest.fn(async () => ({ status: grants.background })),
      requestForegroundPermissionsAsync: jest.fn(async () => ({ status: grants.foreground })),
      requestBackgroundPermissionsAsync: jest.fn(async () => ({ status: grants.background })),
    };
    notifications = {
      getPermissionsAsync: jest.fn(async () => ({ status: 'granted' })),
      requestPermissionsAsync: jest.fn(async () => ({ status: 'granted' })),
      getLastNotificationResponseAsync: jest.fn(async () => null),
    };
    jest.doMock('expo-location', () => location);
    jest.doMock('expo-notifications', () => notifications);
    jest.doMock('expo-constants', () => ({ default: { expoConfig: {
      version: '1.3.0', android: { versionCode: 68 }, ios: { buildNumber: '68' },
    } } }));
    jest.doMock('expo-updates', () => ({ runtimeVersion: '1.3.0' }));
    jest.doMock('../AuthContext', () => ({
      AuthProvider: ({ children }: any) => children, useAuth: () => auth,
    }));
    jest.doMock('../api', () => ({
      getCurrentToken: jest.fn(async () => token),
      subscribeToTokenChanges: jest.fn(() => () => {}),
      api: {
        get: jest.fn(async path => ({ data: path === '/members' ? members
          : path === '/auth/me' ? auth.user : path === '/me/preferences'
            ? { location_sharing_enabled: sharing } : [] })),
        put: jest.fn(async () => ({})), post: jest.fn(async () => ({})),
      },
    }));
    memberStoreApi = {
      fetchAll: jest.fn(async () => members),
      getMyMember: (userId: string) => members.find(member => member.user_id === userId),
      subscribeMember: (callback: () => void) => {
        memberListeners.add(callback); return () => memberListeners.delete(callback);
      },
      upsertOne: jest.fn(),
    };
    jest.doMock('../store/memberStore', () => memberStoreApi);
    sdk = {
      registerHeadlessTask: jest.fn(), removeListeners: jest.fn(),
      ready: jest.fn(async () => ({ enabled, trackingMode: 1 })),
      setConfig: jest.fn(async () => {}),
      getState: jest.fn(async () => ({
        enabled, trackingMode: 1, url: `${base}/api/members/member/location`,
        authorization: { accessToken: token },
        stopOnTerminate: false, startOnBoot: true, enableHeadless: true,
      })),
      start: jest.fn(async () => { enabled = true; return { enabled }; }),
      stop: jest.fn(async () => { enabled = false; }),
    };
    for (const name of ['onLocation', 'onMotionChange', 'onActivityChange', 'onHeartbeat',
      'onProviderChange', 'onHttp', 'onEnabledChange', 'onPowerSaveChange']) {
      sdk[name] = jest.fn(() => ({ remove: jest.fn() }));
    }
    jest.doMock('react-native-background-geolocation', () => ({ default: sdk }));
    jest.doMock('expo-battery', () => ({
      addBatteryLevelListener: jest.fn(), addBatteryStateListener: jest.fn(),
    }));
    jest.doMock('expo-task-manager', () => ({
      defineTask: jest.fn(), isTaskDefined: () => true,
    }));
    jest.doMock('../push', () => ({
      setupNotificationsForOS: jest.fn(() => require('../permissionCoordinator').notificationPermission(false)),
      registerForPushNotifications: jest.fn(() => require('../permissionCoordinator').notificationPermission(false)),
      refreshPushTokenIfStale: jest.fn(async () => {}),
      dismissStaleAreYouOkNotifs: jest.fn(async () => {}),
      setAppReadyForDeepLink: jest.fn(), useNotificationListeners: jest.fn(),
    }));
    jest.doMock('../onboardingStore', () => ({
      isOnboardingDone: jest.fn(async () => true), markOnboardingDone: jest.fn(async () => {}),
    }));
    jest.doMock('../pinAuth', () => ({ hasPinForUser: jest.fn(async () => false), isUnlockedNow: () => true }));
    jest.doMock('../appLock', () => ({
      isAppLockEnabled: jest.fn(async () => false),
      needsAppLockUnlock: jest.fn(async () => false),
      shouldShowAppLockMigrationNotice: jest.fn(async () => false),
      markAppLockMigrationNoticeShown: jest.fn(async () => {}),
    }));
    jest.doMock('../backgroundLocation', () => ({
      stopBackgroundLocation: jest.fn(async () => true), startBackgroundLocation: jest.fn(async () => true),
      setLocationSharingEnabled: jest.fn(async (next: boolean) => {
        sharing = next;
        await jest.requireActual('../backgroundLocation').setLocationSharingEnabled(next);
      }),
    }));
    jest.doMock('../batteryTask', () => ({
      configureBatteryTask: jest.fn(async () => {}), BATTERY_OPT_PROMPTED_KEY: 'kc_battery_opt_prompted_v1',
    }));
    jest.doMock('../locationRefresh', () => ({
      refreshLocationIfStale: jest.fn(async () => {}),
      setMyMemberId: jest.fn(async () => {}), setMyUserId: jest.fn(async () => {}),
    }));
    jest.doMock('../leonidas', () => ({ start: jest.fn(), stop: jest.fn() }));
    jest.doMock('../disclaimerStore', () => ({
      loadDisclaimerAck: jest.fn(async () => true), getDisclaimerAckSync: () => true,
      subscribeDisclaimerAck: jest.fn(() => () => {}),
    }));
    jest.doMock('../pendingInvite', () => ({
      getPendingInvite: jest.fn(async () => pendingInvite), setPendingInvite: jest.fn(async () => {}),
      isInviteConsumed: jest.fn(async (token: string) => consumedInvites.has(token)),
    }));
    jest.doMock('../resumeDiagnostics', () => ({ logResumeDecision: jest.fn(), isAlertDismissed: jest.fn(async () => false) }));
    jest.doMock('../activeEmergency', () => ({ setActiveEmergency: jest.fn() }));
    jest.doMock('../refreshPipelineLog', () => ({ logPipelineEvent: jest.fn() }));
    jest.doMock('../startupDiagnostics', () => ({
      logStartupEvent: jest.fn(), markStartupMilestone: jest.fn(),
    }));
    jest.doMock('../nativeStartupRecorder', () => ({ recordNativeStartupCheckpoint: jest.fn() }));
    Root = require('../../app/_layout').default;
  });

  afterEach(async () => {
    if (tree) await act(async () => { tree!.unmount(); });
    tree = undefined;
    jest.clearAllTimers();
    jest.useRealTimers();
    global.fetch = originalFetch;
    if (originalBase === undefined) delete process.env.EXPO_PUBLIC_BACKEND_URL;
    else process.env.EXPO_PUBLIC_BACKEND_URL = originalBase;
  });
  async function flush() {
    for (let i = 0; i < 8; i++) await act(async () => {
      for (let n = 0; n < 1000; n++) await Promise.resolve();
    });
  }
  async function mount() {
    await act(async () => { tree = TestRenderer.create(<Root />); });
    await flush();
  }
  function notificationBehavior(behavior: string) {
    if (behavior === 'reject') notifications.getPermissionsAsync.mockRejectedValue(new Error('query failed'));
    else if (behavior === 'never') notifications.getPermissionsAsync.mockImplementation(() => new Promise(() => {}));
    else notifications.getPermissionsAsync.mockResolvedValue({ status: behavior });
  }
  async function resume() {
    await act(async () => {
      for (const state of ['background', 'active']) for (const callback of stateListeners) callback(state);
    });
    await flush();
  }
  const behaviors = ['granted', 'denied', 'reject', 'never'];
  it('the real authenticated root starts billing recovery without delaying tracking or requiring a billing route', async () => {
    const billing = require('../googlePurchases');
    jest.spyOn(billing, 'googlePurchasesEnabled').mockReturnValue(true);
    const recovery = jest.spyOn(billing, 'reconcileGooglePurchases')
      .mockImplementation(() => new Promise(() => {}));
    await mount();
    expect(segments).toEqual(['(tabs)', 'dashboard']);
    expect(sdk.start).toHaveBeenCalled();
    expect(recovery).not.toHaveBeenCalled();
    await act(async () => { jest.advanceTimersByTime(1500); });
    await flush();
    expect(recovery).toHaveBeenCalledWith('owner', expect.any(Function));
    expect((recovery.mock.calls[0][1] as () => string)()).toBe('owner');
    expect(enabled).toBe(true);
  });
  it('billing notice taps use the approved plan route only after current authentication gates clear', async () => {
    await mount();
    const callback = () => require('../push').useNotificationListeners.mock.calls.at(-1)[0];
    callback()({ type: 'billing_access', screen: 'https://untrusted.invalid' });
    expect(router.replace).toHaveBeenCalledWith('/upgrade');
    router.replace.mockClear();
    auth.user = null;
    await act(async () => { tree!.update(React.createElement(Root)); });
    await flush();
    expect(() => callback()({ type: 'billing_access' })).toThrow('waiting for authenticated navigation');
    expect(router.replace).not.toHaveBeenCalledWith('/upgrade');
  });
  it.each(behaviors)('actual RootNav repairs a disabled tracker with notification query %s', async behavior => {
    notificationBehavior(behavior);
    await mount();
    expect(notifications.getPermissionsAsync).toHaveBeenCalled();
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(enabled).toBe(true);
    expect(router.replace).not.toHaveBeenCalledWith('/(auth)/permissions');
    expect(location.requestBackgroundPermissionsAsync).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
  });
  it.each(behaviors.flatMap(behavior => ['foreground', 'background'].map(permission => [behavior, permission])))(
    '%s notification query cannot bypass absent %s location permission', async (behavior, permission) => {
      notificationBehavior(behavior);
      grants[permission as keyof typeof grants] = 'denied';
      enabled = true;
      await mount();
      expect(sdk.start).not.toHaveBeenCalled();
      expect(sdk.stop).toHaveBeenCalled();
      expect(enabled).toBe(false);
    },
  );
  it.each(behaviors.flatMap(behavior => ['revoked', 'opt-out', 'signout', 'invalid-owner', 'no-disclosure']
    .map(boundary => [behavior, boundary])))(
    '%s notification query cannot bypass %s', async (behavior, boundary) => {
      notificationBehavior(behavior);
      if (boundary === 'revoked') await require('../androidTrackingRecovery').revokeTrackingIntent('consent');
      if (boundary === 'opt-out') sharing = false;
      if (boundary === 'signout') { auth = { user: null, loading: false }; token = null; }
      if (boundary === 'invalid-owner') members = [{ id: 'member', user_id: 'another-owner' }];
      if (boundary === 'no-disclosure') data.delete('@kinnship/background_location_disclosure_shown_v1');
      await mount();
      if (boundary === 'invalid-owner') {
        await act(async () => { jest.advanceTimersByTime(90_000); });
        await flush();
      }
      expect(sdk.start).not.toHaveBeenCalled();
      expect(enabled).toBe(false);
      if (boundary !== 'signout') {
        expect(require('../batteryTask').configureBatteryTask).toHaveBeenCalled();
      }
    },
  );
  it.each(behaviors)('RootNav observes permission withdrawal on resume despite notification %s', async behavior => {
    notificationBehavior(behavior);
    await mount();
    expect(enabled).toBe(true);
    grants.background = 'denied';
    await resume();
    expect(enabled).toBe(false);
    expect(sdk.start).toHaveBeenCalledTimes(1);
    grants.background = 'granted';
    await resume();
    expect(enabled).toBe(true);
    expect(sdk.start).toHaveBeenCalledTimes(2);
  });
  it.each(behaviors.flatMap(behavior => ['signout', 'consent', 'member-loss'].map(boundary => [behavior, boundary])))(
    'an already-running RootNav stops for %s notification state / %s', async (behavior, boundary) => {
      notificationBehavior(behavior);
      await mount();
      expect(enabled).toBe(true);
      if (boundary === 'signout') {
        await act(async () => { await require('../locationEngine').stop('signout'); });
        auth = { user: null, loading: false }; token = null;
        await act(async () => { tree!.update(<Root />); });
      }
      if (boundary === 'consent') {
        await act(async () => {
          await jest.requireActual('../backgroundLocation').setLocationSharingEnabled(false);
        });
      }
      if (boundary === 'member-loss') {
        members = [{ id: 'member', user_id: 'another-owner' }];
        await act(async () => { for (const callback of memberListeners) callback(); });
        await act(async () => { jest.advanceTimersByTime(90_000); });
      }
      await flush();
      expect(enabled).toBe(false);
      expect(sdk.start).toHaveBeenCalledTimes(1);
    },
  );
  it('location onboarding completion unblocks RootNav before a lost notification query completes', async () => {
    data.delete('@kinnship/permissions_handled_v1');
    data.delete('@kinnship/background_location_disclosure_shown_v1');
    grants.background = 'denied';
    notificationBehavior('never');
    await mount();
    expect(sdk.start).not.toHaveBeenCalled();
    data.set('@kinnship/background_location_disclosure_shown_v1', 'true');
    grants.background = 'granted';
    await act(async () => { await require('../permissionCoordinator').requestOnboardingLocation(); });
    await flush();
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(enabled).toBe(true);
    // Overall notification/setup UI is still independent of native readiness.
    expect(data.get('@kinnship/permissions_handled_v1')).toBeUndefined();
  });
  it('coalesces a permission-change event received during a pending reconciliation', async () => {
    notificationBehavior('never');
    await mount();
    let resolveOld!: (value: any) => void;
    location.getBackgroundPermissionsAsync.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
    await resume();
    grants.background = 'denied';
    await resume();
    await act(async () => { resolveOld({ status: 'granted' }); });
    await flush();
    expect(enabled).toBe(false);
    expect(sdk.start).toHaveBeenCalledTimes(1);
  });
  it.each(behaviors)('saving an explicit setup decision never awaits notification %s', async behavior => {
    notificationBehavior(behavior);
    data.delete('@kinnship/permissions_handled_v1');
    await mount();
    await act(async () => { await require('../permissionsStore').markPermissionsHandled(); });
    expect(data.get('@kinnship/permissions_handled_v1')).toBe('true');
    expect(await require('../permissionsStore').isPermissionsHandled()).toBe(true);
    expect(enabled).toBe(true);
  });

  describe('real permissions screen → RootNav → native recovery', () => {
    it('reproduces the legacy Close flicker: welcome plus an uncleared invite returns to the invitation', async () => {
      realPermissionScreen = true;
      segments = ['invite', '[token]'];
      pendingInvite = { token: 'INV-INACTIVE', savedAt: new Date().toISOString() };
      await mount();
      await act(async () => { router.replace('/'); });
      await flush();
      expect(router.replace).toHaveBeenCalledWith('/invite/INV-INACTIVE');
      expect(segments).toEqual(['invite', '[token]']);
    });

    it('keeps repeated authenticated exits on the dashboard instead of reopening a pending invitation', async () => {
      realPermissionScreen = true;
      segments = ['invite', '[token]'];
      pendingInvite = { token: 'INV-INACTIVE', savedAt: new Date().toISOString() };
      await mount();
      // Model repeated taps from the real screen: clear pending then replace
      // directly with the normal family dashboard, never the welcome route.
      pendingInvite = null;
      for (let tap = 0; tap < 3; tap++) {
        await act(async () => { router.replace('/(tabs)/dashboard'); });
        await flush();
      }
      expect(segments).toEqual(['(tabs)', 'dashboard']);
      expect(router.replace).not.toHaveBeenCalledWith('/invite/INV-INACTIVE');
    });

    it('does not restore a dismissed cold-start invite when the signed-out user returns to Kinnship', async () => {
      auth.user = null;
      token = null;
      realPermissionScreen = true;
      segments = ['invite', '[token]'];
      require('react-native').Linking.getInitialURL.mockResolvedValue('kinnship://invite/INV-DISMISSED');
      require('../pendingInvite').setPendingInvite.mockImplementation(async (value: string) => {
        pendingInvite = { token: value, savedAt: new Date().toISOString() };
      });
      await mount();
      expect(pendingInvite?.token).toBe('INV-DISMISSED');
      pendingInvite = null; // the real invite screen's exit clears storage
      router.replace.mockClear();
      await act(async () => { router.replace('/'); });
      await flush();
      expect(router.replace).not.toHaveBeenCalledWith('/invite/INV-DISMISSED');
      expect(segments).toEqual(['index']);
      expect(sdk.start).not.toHaveBeenCalled();
    });

    it('resumes an existing-account invitation after the actual first-install permission screens', async () => {
      pendingInvite = { token: 'INV-ONBOARDING', savedAt: new Date().toISOString() };
      auth.user.family_group_id = 'separate-solo-family';
      await beginNotificationRequest();
      notifications.requestPermissionsAsync.mockResolvedValue({ status: 'granted' });
      await clickContinue();
      expect(data.get('@kinnship/permissions_handled_v1')).toBe('true');
      expect(router.replace).toHaveBeenCalledWith('/invite/INV-ONBOARDING');
      expect(segments).toEqual(['invite', '[token]']);
      expect(pendingInvite?.token).toBe('INV-ONBOARDING');
    });

    it('does not replay an accepted invitation when a new member finishes permissions', async () => {
      pendingInvite = { token: 'INV-ACCEPTED', savedAt: new Date().toISOString() };
      consumedInvites.add(pendingInvite.token);
      await beginNotificationRequest();
      notifications.requestPermissionsAsync.mockResolvedValue({ status: 'granted' });
      await clickContinue();
      expect(segments).toEqual(['(tabs)', 'dashboard']);
      expect(router.replace).not.toHaveBeenCalledWith('/invite/INV-ACCEPTED');
    });

    it.each([['sos-sending'], ['(modals)', 'acknowledge'], ['(tabs)', 'alerts']])(
      'does not redirect an active protected action to a saved invitation: %s',
      async (...route) => {
        pendingInvite = { token: 'INV-LATER', savedAt: new Date().toISOString() };
        segments = route;
        await mount();
        expect(router.replace).not.toHaveBeenCalledWith('/invite/INV-LATER');
      },
    );

    it.each([['sos-sending'], ['(modals)', 'acknowledge'], ['(tabs)', 'alerts']])(
      'does not reopen a saved invitation when returning from %s to Dashboard',
      async (...route) => {
        pendingInvite = { token: 'INV-LATER', savedAt: new Date().toISOString() };
        segments = route;
        await mount();
        router.replace.mockClear();
        segments = ['(tabs)', 'dashboard'];
        await act(async () => { tree!.update(<Root />); });
        await flush();
        expect(router.replace).not.toHaveBeenCalledWith('/invite/INV-LATER');
        expect(segments).toEqual(['(tabs)', 'dashboard']);
      },
    );

    // Hold ownership-fetch completion until the real notification OS request
    // has begun. Otherwise startup could win the race before the old queue was
    // occupied and a test would falsely pass.
    async function beginNotificationRequest(deniedLocation?: 'foreground' | 'background') {
      global.fetch = jest.fn(async (url: any) => {
        const payload = url === `${base}/api/auth/me` ? auth.user
          : url === `${base}/api/members` ? members
            : url === `${base}/api/me/preferences` ? { location_sharing_enabled: sharing } : undefined;
        if (payload === undefined) throw new Error(`Unexpected offline URL: ${url}`);
        return { ok: true, status: 200, json: async () => payload } as Response;
      });
      realPermissionScreen = true;
      segments = ['(auth)', 'permissions'];
      data.delete('@kinnship/permissions_handled_v1');
      data.delete('@kinnship/background_location_disclosure_shown_v1');
      grants.foreground = 'undetermined';
      grants.background = 'undetermined';
      const native = require('react-native');
      native.Alert.alert.mockImplementation((_title: string, _body: string, buttons: any[]) => {
        buttons.find(button => button.text === 'Continue')?.onPress();
      });
      location.requestForegroundPermissionsAsync.mockImplementation(async () => {
        grants.foreground = deniedLocation === 'foreground' ? 'denied' : 'granted';
        return { status: grants.foreground };
      });
      location.requestBackgroundPermissionsAsync.mockImplementation(async () => {
        grants.background = deniedLocation === 'background' ? 'denied' : 'granted';
        return { status: grants.background };
      });
      notifications.getPermissionsAsync.mockResolvedValue({ status: 'undetermined' });
      let resolveRequest!: (value: any) => void;
      let rejectRequest!: (error: Error) => void;
      notifications.requestPermissionsAsync.mockImplementation(() => new Promise((resolve, reject) => {
        resolveRequest = resolve; rejectRequest = reject;
      }));
      let releaseOwner!: (value: any) => void;
      const ownerPromise = new Promise(resolve => { releaseOwner = resolve; });
      memberStoreApi.fetchAll.mockImplementation(() => ownerPromise);
      await mount();
      await act(async () => { jest.advanceTimersByTime(900); });
      await flush();
      if (deniedLocation) await clickContinue();
      expect(location.requestForegroundPermissionsAsync).toHaveBeenCalledTimes(1);
      expect(location.requestBackgroundPermissionsAsync).toHaveBeenCalledTimes(deniedLocation === 'foreground' ? 0 : 1);
      expect(notifications.requestPermissionsAsync).toHaveBeenCalledTimes(1);
      expect(data.get('@kinnship/background_location_disclosure_shown_v1')).toBe('true');
      expect(sdk.start).not.toHaveBeenCalled();
      return {
        resolveRequest, rejectRequest,
        releaseOwner: async () => {
          await act(async () => { releaseOwner(members); });
          await flush();
        },
      };
    }
    async function clickContinue() {
      const button = tree!.root.findAllByType('TouchableOpacity').find((node: any) =>
        node.findAllByType('Text').some((text: any) => text.children.join('').includes('Continue')));
      expect(button).toBeDefined();
      await act(async () => { button!.props.onPress(); });
      await flush();
      await chooseSharing();
    }
    async function chooseSharing() {
      const choices = tree!.root.findAllByType('TouchableOpacity');
      const label = grants.foreground === 'granted' ? 'Share my location' : 'Keep location sharing off';
      const choice = choices.find((node: any) =>
        node.findAllByType('Text').some((text: any) => text.children.join('') === label));
      if (!choice) return;
      // Permission completion alone is no longer consent. The real screen
      // must receive an explicit choice before its original completion checks.
      expect(data.get('@kinnship/permissions_handled_v1')).not.toBe('true');
      await act(async () => { await choice.props.onPress(); });
      await flush();
    }
    it.each(['granted', 'denied', 'reject', 'never'])(
      'starts and repairs while a real notification request is pending, then %s', async outcome => {
        const request = await beginNotificationRequest();
        await request.releaseOwner();
        expect(sdk.start).toHaveBeenCalledTimes(1);
        expect(enabled).toBe(true);
        expect(await require('../permissionCoordinator').foregroundLocationForAutomaticCaller())
          .toMatchObject({ status: 'granted' });
        enabled = false; // Independently disabled native tracker, not revocation.
        await act(async () => {
          expect(await require('../locationEngine').recoverFromIndependentWake('workmanager'))
            .toBe('restarted');
        });
        expect(enabled).toBe(true);
        await act(async () => { await require('../locationEngine').restart(); });
        expect(enabled).toBe(true);
        const starts = sdk.start.mock.calls.length;
        await act(async () => {
          if (outcome === 'reject') request.rejectRequest(new Error('native request failed'));
          else if (outcome !== 'never') request.resolveRequest({ status: outcome });
        });
        await flush();
        expect(sdk.start).toHaveBeenCalledTimes(starts);
        expect(enabled).toBe(true);
        if (outcome !== 'granted') await clickContinue();
        else await chooseSharing();
        expect(data.get('@kinnship/permissions_handled_v1')).toBe('true');
        expect(router.replace).toHaveBeenCalledWith('/(tabs)/dashboard');
        expect((global.fetch as jest.Mock).mock.calls.every(([url]) => url.startsWith(base))).toBe(true);
      },
    );
    it.each(['foreground', 'background', 'signout', 'consent', 'ownership'])(
      'a pending and late-granted notification request cannot bypass %s withdrawal', async boundary => {
        const request = await beginNotificationRequest();
        await request.releaseOwner();
        expect(enabled).toBe(true);
        if (boundary === 'foreground' || boundary === 'background') {
          grants[boundary] = 'denied'; await resume();
        } else if (boundary === 'signout') {
          await act(async () => { await require('../locationEngine').stop('signout'); });
          auth = { user: null, loading: false }; token = null;
          await act(async () => { tree!.update(<Root />); });
        } else if (boundary === 'consent') {
          await act(async () => {
            await jest.requireActual('../backgroundLocation').setLocationSharingEnabled(false);
          });
        } else {
          members = [{ id: 'member', user_id: 'another-owner' }];
          await act(async () => { for (const callback of memberListeners) callback(); });
          await act(async () => { jest.advanceTimersByTime(90_000); });
        }
        await flush();
        expect(enabled).toBe(false);
        const starts = sdk.start.mock.calls.length;
        await act(async () => { request.resolveRequest({ status: 'granted' }); });
        await flush();
        await resume();
        expect(enabled).toBe(false);
        expect(sdk.start).toHaveBeenCalledTimes(starts);
        if (boundary === 'foreground' || boundary === 'background' || boundary === 'signout') {
          expect(data.get('@kinnship/permissions_handled_v1')).toBeUndefined();
          expect(router.replace).not.toHaveBeenCalledWith('/(tabs)/dashboard');
        }
      },
    );
    it.each(['granted', 'denied', 'reject'])(
      'ignores a late %s callback after Continue without notifications unmounts the screen', async outcome => {
        const request = await beginNotificationRequest();
        await request.releaseOwner();
        await clickContinue();
        expect(segments).toEqual(['(tabs)', 'dashboard']);
        const routes = router.replace.mock.calls.length;
        const starts = sdk.start.mock.calls.length;
        const decision = data.get('@kinnship/permission_decision_v2');
        await act(async () => {
          if (outcome === 'reject') request.rejectRequest(new Error('late native failure'));
          else request.resolveRequest({ status: outcome });
        });
        await flush();
        expect(router.replace).toHaveBeenCalledTimes(routes);
        expect(sdk.start).toHaveBeenCalledTimes(starts);
        expect(data.get('@kinnship/permission_decision_v2')).toBe(decision);
      },
    );
    it.each(['foreground', 'background'] as const)(
      'a real notification request cannot authorize missing %s location access', async permission => {
        const request = await beginNotificationRequest(permission);
        await request.releaseOwner();
        expect(sdk.start).not.toHaveBeenCalled();
        expect(enabled).toBe(false);
        await act(async () => { request.resolveRequest({ status: 'granted' }); });
        await flush();
        expect(sdk.start).not.toHaveBeenCalled();
        expect(enabled).toBe(false);
      },
    );
    it('control: restoring the old dialog dependency strands this exact real-screen startup', async () => {
      const engine = require('../locationEngine');
      const originalStart = engine.start;
      const spy = jest.spyOn(engine, 'start').mockImplementation((cfg: any) =>
        require('../permissionCoordinator').serializePermissionOperation(() => originalStart(cfg)));
      try {
        const request = await beginNotificationRequest();
        await request.releaseOwner();
        expect(engine.start).toHaveBeenCalled();
        expect(sdk.start).not.toHaveBeenCalled();
        expect(enabled).toBe(false);
      } finally { spy.mockRestore(); }
    });
  });
});
