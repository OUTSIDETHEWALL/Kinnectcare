import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import type { BillingStatus } from '../api';
import type { TierBillingStatus } from '../tierBilling';

type AppStateStatus = 'active' | 'background' | 'inactive';

const mockGetBillingStatus = jest.fn<Promise<BillingStatus>, []>();
const mockPush = jest.fn();
const mockFocusCallbacks = new Set<() => void | (() => void)>();
const mockActiveFocusCleanups: Array<() => void> = [];
let mockAppStateCurrent: AppStateStatus = 'active';
const mockAppStateListeners = new Set<(state: AppStateStatus) => void>();

function triggerFocus() {
  mockActiveFocusCleanups.splice(0).forEach((fn) => fn());
  mockFocusCallbacks.forEach((cb) => {
    const cleanup = cb();
    if (typeof cleanup === 'function') {
      mockActiveFocusCleanups.push(cleanup);
    }
  });
}

function triggerBlur() {
  mockActiveFocusCleanups.splice(0).forEach((fn) => fn());
}

function emitAppState(next: AppStateStatus) {
  mockAppStateCurrent = next;
  Array.from(mockAppStateListeners).forEach((listener) => listener(next));
}

jest.mock('react-native', () => ({
  Platform: { OS: 'android', select: (obj: any) => obj.android ?? obj.default },
  View: 'View',
  Text: 'Text',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  Pressable: 'Pressable',
  Modal: 'Modal',
  KeyboardAvoidingView: 'KeyboardAvoidingView',
  useWindowDimensions: () => ({ width: 390, height: 844 }),
  TextInput: 'TextInput',
  ActivityIndicator: 'ActivityIndicator',
  Switch: 'Switch',
  Alert: { alert: jest.fn() },
  StyleSheet: { create: (x: any) => x, hairlineWidth: 1 },
  AppState: {
    get currentState() {
      return mockAppStateCurrent;
    },
    addEventListener: jest.fn((_event: string, listener: (state: AppStateStatus) => void) => {
      mockAppStateListeners.add(listener);
      return {
        remove: () => {
          mockAppStateListeners.delete(listener);
        },
      };
    }),
  },
}));

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, replace: jest.fn(), back: jest.fn() }),
  useFocusEffect: (cb: () => void | (() => void)) => {
    const ReactLib = require('react');
    ReactLib.useEffect(() => {
      mockFocusCallbacks.add(cb);
      const cleanup = cb();
      if (typeof cleanup === 'function') {
        mockActiveFocusCleanups.push(cleanup);
      }
      return () => {
        mockFocusCallbacks.delete(cb);
        if (typeof cleanup === 'function') {
          cleanup();
        }
      };
    }, [cb]);
  },
}));

jest.mock('react-native-safe-area-context', () => ({
  SafeAreaView: 'SafeAreaView',
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));
jest.mock('expo-constants', () => ({
  __esModule: true,
  default: { expoConfig: { version: '1.3.1', android: { versionCode: 85 } } },
}));
jest.mock('expo-updates', () => ({
  updateId: '01a25342-dda0-7481-9b57-eb268800dcbc',
  runtimeVersion: '1.3.1-diagnostic85',
  channel: 'production',
  isEmbeddedLaunch: false,
  checkForUpdateAsync: jest.fn(),
  fetchUpdateAsync: jest.fn(),
  reloadAsync: jest.fn(),
}));
jest.mock('expo-clipboard', () => ({ setStringAsync: jest.fn() }));
jest.mock('@react-native-async-storage/async-storage', () => ({
  __esModule: true,
  default: {
    getItem: jest.fn().mockResolvedValue(null),
    setItem: jest.fn().mockResolvedValue(undefined),
    removeItem: jest.fn().mockResolvedValue(undefined),
  },
}));

jest.mock('../Icon', () => ({ Icon: 'Icon' }));
jest.mock('../AuthContext', () => ({
  useAuth: () => ({
    user: {
      id: 'user-1',
      name: 'Charles',
      email: 'charles@example.com',
      role: 'caregiver',
      timezone: 'America/Phoenix',
    },
    logout: jest.fn(),
    refreshUser: jest.fn(),
  }),
}));
jest.mock('../api', () => ({
  api: { get: jest.fn().mockResolvedValue({ data: {} }), patch: jest.fn(), delete: jest.fn() },
  getBillingStatus: () => mockGetBillingStatus(),
}));
jest.mock('../push', () => ({
  getPushStatus: () => ({ registered: true, token: 'tok', permission: 'granted', lastError: null }),
  subscribePushStatus: () => () => {},
  registerForPushNotifications: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('../pinAuth', () => ({ hasPinForUser: jest.fn().mockResolvedValue(false) }));
jest.mock('../appLock', () => ({
  enableAppLock: jest.fn().mockResolvedValue(undefined),
  disableAppLock: jest.fn().mockResolvedValue(undefined),
  isAppLockEnabled: jest.fn().mockResolvedValue(false),
}));
jest.mock('../biometrics', () => ({
  getBiometricCapability: jest.fn().mockResolvedValue({ supported: false, enrolled: false, typeLabel: '', availableTypes: [] }),
  isBiometricEnabledForUser: jest.fn().mockResolvedValue(false),
  enableBiometricForUser: jest.fn().mockResolvedValue(undefined),
  disableBiometricForUser: jest.fn().mockResolvedValue(undefined),
  promptBiometric: jest.fn().mockResolvedValue(true),
  labelForBiometricType: () => '',
}));
jest.mock('../preferences', () => ({
  getPreferences: jest.fn().mockResolvedValue({ location_sharing_enabled: true }),
  updatePreferences: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('../backgroundLocation', () => ({
  setLocationSharingEnabled: jest.fn().mockResolvedValue(undefined),
  isLocationSharingEnabled: jest.fn().mockResolvedValue(true),
  stopBackgroundLocation: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('../locationEngineExclusivity', () => ({
  startLegacyLocationFallback: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('../store/memberStore', () => ({ fetchAll: jest.fn().mockResolvedValue(undefined) }));
jest.mock('../locationEngine', () => ({
  getEngineLog: jest.fn().mockResolvedValue([]),
  getLastHttpSuccessTs: jest.fn().mockResolvedValue(null),
}));
jest.mock('../healthCheck', () => ({
  computeHealthItems: () => [],
  worstHealthStatus: () => 'ok',
}));
jest.mock('../meHealthPresentation', () => ({
  meHealthItems: () => [],
}));
jest.mock('../diagnosticsStorageAudit', () => ({
  auditDiagnosticsStorage: jest.fn().mockResolvedValue(null),
  clearDiagnosticsStorageKey: jest.fn().mockResolvedValue(undefined),
  DIAGNOSTICS_STORAGE_KEYS: [],
  DIAGNOSTICS_STORAGE_SCHEMA_VERSION: 1,
  readDiagnosticsStorageEvidence: jest.fn().mockResolvedValue(null),
  readLatestDiagnosticsStorageAudit: jest.fn().mockResolvedValue(null),
}));

import MeScreen from '../../app/(tabs)/me';

const baseTiers: TierBillingStatus = {
  available: true,
  tier: 'gold',
  member_count: 1,
  member_limit: 9,
  over_capacity: false,
  requires_review: false,
  is_sponsor: true,
  can_purchase: false,
  offering_id: 'silver_gold_v1',
  products: [],
  financial_state: 'verified_paid',
  paid_through: '2027-01-07T00:00:00.000Z',
  current_period_end: '2027-01-07T00:00:00.000Z',
  cancel_at_period_end: false,
  interval: 'month',
  application_grace_enabled: true,
  safety_restrictions_enabled: true,
};

const activeGoldStatus: BillingStatus = {
  plan: 'family_plan',
  plan_label: 'Gold',
  status: 'active',
  interval: 'month',
  member_count: 1,
  member_limit: 9,
  members_remaining: 8,
  current_period_end: '2027-01-07T00:00:00.000Z',
  cancel_at_period_end: false,
  paid_plan: null,
  paid_plans: [],
  annual_savings_cents: 0,
  silver_gold: { ...baseTiers },
};

const courtesyUntil = '2026-12-15T02:07:32.607000+00:00';
const courtesyGoldStatus: BillingStatus = {
  ...activeGoldStatus,
  application_access_only: true,
  application_access_stage: 'courtesy',
  current_period_end: null,
  silver_gold: {
    ...baseTiers,
    tier: 'courtesy_gold',
    financial_state: 'courtesy',
    can_purchase: true,
    billing_access: {
      stage: 'courtesy',
      full_access: true,
      new_sos: true,
      courtesy_until: courtesyUntil,
      sos_until: '2026-12-22T02:07:32.607000+00:00',
    },
  },
};

const sosOnlyStatus: BillingStatus = {
  plan: 'free',
  status: 'inactive',
  interval: null,
  member_count: 1,
  member_limit: 0,
  members_remaining: 0,
  current_period_end: null,
  cancel_at_period_end: false,
  paid_plan: null,
  paid_plans: [],
  annual_savings_cents: 0,
  application_access_only: false,
  silver_gold: {
    ...baseTiers,
    tier: 'none',
    member_limit: 0,
    financial_state: 'sos_only',
    can_purchase: true,
    billing_access: {
      stage: 'sos_only',
      full_access: false,
      new_sos: true,
      sos_until: '2026-12-22T02:07:32.607000+00:00',
    },
  },
};

const expiredRestrictedStatus: BillingStatus = {
  plan: 'free',
  status: 'inactive',
  interval: null,
  member_count: 1,
  member_limit: 0,
  members_remaining: 0,
  current_period_end: null,
  cancel_at_period_end: false,
  paid_plan: null,
  paid_plans: [],
  annual_savings_cents: 0,
  application_access_only: false,
  silver_gold: {
    ...baseTiers,
    tier: 'none',
    member_limit: 0,
    financial_state: 'restricted',
    can_purchase: true,
    billing_access: {
      stage: 'restricted',
      full_access: false,
      new_sos: false,
    },
  },
};

let tree: ReturnType<typeof TestRenderer.create> | null = null;

beforeEach(() => {
  jest.clearAllMocks();
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  mockFocusCallbacks.clear();
  mockActiveFocusCleanups.splice(0);
  mockAppStateListeners.clear();
  mockAppStateCurrent = 'active';
  tree = null;
});

afterEach(async () => {
  await act(async () => {
    triggerBlur();
    if (tree) {
      tree.unmount();
      tree = null;
    }
  });
});

async function mountMe() {
  await act(async () => {
    tree = TestRenderer.create(<MeScreen />);
  });
}

describe('MeScreen automatic billing status refresh', () => {
  test('refreshes on Me tab focus and transitions cleanly across active, courtesy, SOS-only, and expired states', async () => {
    mockGetBillingStatus
      .mockResolvedValueOnce(activeGoldStatus)
      .mockResolvedValueOnce(courtesyGoldStatus)
      .mockResolvedValueOnce(sosOnlyStatus)
      .mockResolvedValueOnce(expiredRestrictedStatus);

    await mountMe();

    // 1. Initial active paid state (single call on initial focus — no mount duplicate)
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);
    expect(tree!.root.findByProps({ testID: 'me-plan-name' }).props.children).toBe('Gold');
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('✓ Active');
    expect(tree!.root.findByProps({ testID: 'me-plan-limit' }).props.children).toBe('1 of 9 members used');

    // 2. Return to Me tab -> transitions to full courtesy access with expiration date & navigation CTAs
    await act(async () => {
      triggerFocus();
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(2);
    expect(tree!.root.findByProps({ testID: 'me-plan-name' }).props.children).toBe('Gold');
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('Courtesy');
    expect(tree!.root.findByProps({ testID: 'me-plan-limit' }).props.children).toBe('1 of 9 members used');
    const courtesyText = tree!.root.findByProps({ testID: 'me-courtesy-ends' }).props.children;
    expect(Array.isArray(courtesyText) ? courtesyText.join('') : courtesyText).toContain(
      new Date(courtesyUntil).toLocaleString(),
    );
    act(() => tree!.root.findByProps({ testID: 'me-review-plans' }).props.onPress());
    expect(mockPush).toHaveBeenCalledWith('/upgrade');
    act(() => tree!.root.findByProps({ testID: 'me-manage-plan-courtesy' }).props.onPress());
    expect(mockPush).toHaveBeenCalledWith('/manage-subscription');

    // 3. Return to Me tab -> transitions to SOS-only protection
    await act(async () => {
      triggerFocus();
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(3);
    expect(tree!.root.findByProps({ testID: 'me-plan-name' }).props.children).toBe('Safety-only access');
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('Safety-only');
    expect(tree!.root.findAllByProps({ testID: 'me-courtesy-ends' })).toHaveLength(0);
    expect(tree!.root.findAllByProps({ testID: 'me-view-plans' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'me-manage-plan-free' })).toHaveLength(1);

    // 4. Return to Me tab -> transitions to fully expired / restricted state
    await act(async () => {
      triggerFocus();
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(4);
    expect(tree!.root.findByProps({ testID: 'me-plan-name' }).props.children).toBe('No active subscription');
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('Restricted');
    expect(tree!.root.findAllByProps({ testID: 'me-view-plans' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'me-manage-plan-free' })).toHaveLength(1);
  });

  test('refreshes when Kinnship returns from background to foreground while Me is focused, without unnecessary calls', async () => {
    mockGetBillingStatus
      .mockResolvedValueOnce(activeGoldStatus)
      .mockResolvedValueOnce(courtesyGoldStatus);

    await mountMe();
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('✓ Active');

    // Repeated 'active' event while already active must NOT trigger a duplicate request
    await act(async () => {
      emitAppState('active');
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);

    // Backgrounding must NOT trigger a request
    await act(async () => {
      emitAppState('background');
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);

    // Returning from background to foreground refreshes billing and updates UI
    await act(async () => {
      emitAppState('active');
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(2);
    expect(tree!.root.findByProps({ testID: 'me-plan-name' }).props.children).toBe('Gold');
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('Courtesy');

    // When Me tab is blurred (user on another tab), foreground transitions do NOT fetch for Me
    await act(async () => {
      triggerBlur();
      emitAppState('background');
      emitAppState('active');
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(2);
  });

  test('prevents duplicate overlapping billing requests and ignores stale responses after unmount', async () => {
    let resolveFirst!: (value: BillingStatus) => void;
    let resolveSecond!: (value: BillingStatus) => void;
    mockGetBillingStatus
      .mockImplementationOnce(
        () =>
          new Promise<BillingStatus>((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<BillingStatus>((resolve) => {
            resolveSecond = resolve;
          }),
      );

    await mountMe();
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);

    // Overlapping foreground return & focus while first request is still in flight must NOT fire duplicates
    await act(async () => {
      emitAppState('background');
      emitAppState('active');
      triggerFocus();
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(1);

    // Resolve first request -> UI updates to active Gold
    await act(async () => {
      resolveFirst(activeGoldStatus);
    });
    expect(tree!.root.findByProps({ testID: 'me-plan-badge' }).props.children).toBe('✓ Active');

    // Start second request on foreground return, then unmount before it resolves
    await act(async () => {
      emitAppState('background');
      emitAppState('active');
    });
    expect(mockGetBillingStatus).toHaveBeenCalledTimes(2);

    await act(async () => {
      tree!.unmount();
      tree = null;
    });

    // Late resolution after unmount must not throw or attempt state updates
    await act(async () => {
      resolveSecond(courtesyGoldStatus);
    });
  });
});
