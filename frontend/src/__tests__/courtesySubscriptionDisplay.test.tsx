import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { courtesyAccessDisplay, unpaidPlanDisplay, type TierBillingStatus } from '../tierBilling';

const mockStatus = jest.fn();
const mockPush = jest.fn();
const mockGoogle = {
  enabled: true,
  error: null as string | null,
  plans: {},
  purchase: jest.fn(),
  restore: jest.fn(),
};

jest.mock('../api', () => ({
  api: {
    get: async () => ({ data: await mockStatus() }),
    post: jest.fn(),
  },
}));
jest.mock('../useGoogleBilling', () => ({ useGoogleBilling: () => mockGoogle }));
jest.mock('../useTierBilling', () => ({
  useTierBilling: () => ({
    options: [],
    loadingPrices: false,
    busy: false,
    error: null,
    purchase: jest.fn(),
    restore: jest.fn(),
  }),
}));
jest.mock('react-native', () => ({
  Platform: { OS: 'android' },
  NativeModules: { RNPurchases: { setupPurchases: jest.fn() } },
  View: 'View',
  Text: 'Text',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'Spinner',
  StyleSheet: { create: (x: any) => x },
  Linking: { openURL: jest.fn(), canOpenURL: jest.fn() },
  Alert: { alert: jest.fn() },
}));
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, canGoBack: () => true, back: jest.fn(), replace: jest.fn() }),
  Stack: { Screen: () => null },
}));
jest.mock('react-native-safe-area-context', () => ({ SafeAreaView: 'SafeAreaView' }));
jest.mock('@expo/vector-icons/Ionicons', () => 'Icon');

import ManageSubscription from '../../app/manage-subscription';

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

let tree: ReturnType<typeof TestRenderer.create> | null = null;

beforeEach(() => {
  jest.clearAllMocks();
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED = 'true';
  process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED = 'true';
  tree = null;
});

afterEach(async () => {
  if (tree) {
    await act(async () => {
      tree!.unmount();
    });
    tree = null;
  }
  delete process.env.EXPO_PUBLIC_GOOGLE_BILLING_ENABLED;
  delete process.env.EXPO_PUBLIC_GOOGLE_PURCHASES_ENABLED;
});

async function mountManage() {
  await act(async () => {
    tree = TestRenderer.create(<ManageSubscription />);
  });
}

describe('courtesyAccessDisplay helper (Me + Manage Subscription)', () => {
  test('detects expired Gold and Silver subscriptions in courtesy period', () => {
    const goldCourtesy = courtesyAccessDisplay({
      application_access_only: true,
      application_access_stage: 'courtesy',
      plan_label: 'Gold',
      silver_gold: {
        ...baseTiers,
        tier: 'courtesy_gold',
        financial_state: 'courtesy',
        can_purchase: true,
        billing_access: {
          stage: 'courtesy',
          full_access: true,
          new_sos: true,
          courtesy_until: '2026-12-15T00:03:49.405000+00:00',
        },
      },
    });
    expect(goldCourtesy).toEqual({
      isCourtesy: true,
      tierName: 'Gold',
      meTitle: 'Gold',
      meBadge: 'Courtesy',
      manageTitle: 'Gold — Courtesy Access',
      courtesyUntil: '2026-12-15T00:03:49.405000+00:00',
    });

    const silverCourtesy = courtesyAccessDisplay({
      application_access_only: true,
      application_access_stage: 'courtesy',
      plan_label: 'Silver',
      silver_gold: {
        ...baseTiers,
        tier: 'courtesy_silver',
        member_limit: 3,
        financial_state: 'courtesy',
        can_purchase: true,
        billing_access: {
          stage: 'courtesy',
          full_access: true,
          new_sos: true,
          courtesy_until: '2026-12-15T00:03:49.405000+00:00',
        },
      },
    });
    expect(silverCourtesy).toMatchObject({
      meTitle: 'Silver',
      meBadge: 'Courtesy',
      manageTitle: 'Silver — Courtesy Access',
    });
  });

  test('returns null for active, canceled-but-unexpired, grandfathered, sos_only, and restricted states', () => {
    expect(
      courtesyAccessDisplay({
        plan_label: 'Gold',
        silver_gold: { ...baseTiers, financial_state: 'verified_paid' },
      }),
    ).toBeNull();

    expect(
      courtesyAccessDisplay({
        plan_label: 'Gold',
        silver_gold: { ...baseTiers, financial_state: 'verified_paid', cancel_at_period_end: true },
      }),
    ).toBeNull();

    expect(
      courtesyAccessDisplay({
        silver_gold: {
          ...baseTiers,
          tier: 'grandfathered',
          member_limit: 2,
          financial_state: 'grandfathered',
          billing_access: { stage: 'grandfathered', full_access: true, new_sos: true },
        },
      }),
    ).toBeNull();

    expect(
      courtesyAccessDisplay({
        application_access_only: false,
        silver_gold: {
          ...baseTiers,
          financial_state: 'sos_only',
          billing_access: { stage: 'sos_only', full_access: false, new_sos: true },
        },
      }),
    ).toBeNull();

    expect(
      courtesyAccessDisplay({
        silver_gold: {
          ...baseTiers,
          financial_state: 'restricted',
          billing_access: { stage: 'restricted', full_access: false, new_sos: false },
        },
      }),
    ).toBeNull();
  });
});

describe('ManageSubscription screen across subscription states', () => {
  test('courtesy state shows Gold — Courtesy Access, expiration date, Manage in Google Play, Review Plans / Resubscribe, and hides Cancel Subscription', async () => {
    const courtesyUntil = '2026-12-15T00:03:49.405000+00:00';
    mockStatus.mockResolvedValue({
      plan: 'family_plan',
      plan_label: 'Gold',
      status: 'active',
      billing_provider: 'google_play',
      is_billing_owner: true,
      application_access_only: true,
      application_access_stage: 'courtesy',
      member_count: 1,
      member_limit: 9,
      cancel_at_period_end: false,
      silver_gold: {
        ...baseTiers,
        tier: 'courtesy_gold',
        member_count: 1,
        member_limit: 9,
        financial_state: 'courtesy',
        can_purchase: true,
        billing_access: {
          stage: 'courtesy',
          full_access: true,
          new_sos: true,
          courtesy_until: courtesyUntil,
        },
      },
    });

    await mountManage();

    expect(tree!.root.findByProps({ testID: 'current-plan-name' }).props.children).toBe(
      'Gold — Courtesy Access',
    );
    expect(tree!.root.findByProps({ testID: 'courtesy-end-date' }).props.children).toBe(
      new Date(courtesyUntil).toLocaleString(),
    );
    expect(JSON.stringify(tree!.toJSON())).toContain(' / 9');
    // Must NOT show Cancel Subscription for an already-expired subscription
    expect(tree!.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(0);
    // Must retain Manage in Google Play for billing history
    expect(tree!.root.findAllByProps({ testID: 'subscription-portal' })).toHaveLength(1);
    // Must show Review Plans / Resubscribe CTA and route to /upgrade
    const cta = tree!.root.findByProps({ testID: 'subscription-upgrade-cta' });
    expect(cta.findByType('Text' as any).props.children).toBe('Review Plans / Resubscribe');
    act(() => cta.props.onPress());
    expect(mockPush).toHaveBeenCalledWith('/upgrade');
  });

  test('active Gold subscription preserves Gold Plan, renewal date, Manage in Google Play, and Cancel Subscription', async () => {
    mockStatus.mockResolvedValue({
      plan: 'family_plan',
      plan_label: 'Gold',
      status: 'active',
      interval: 'month',
      billing_provider: 'google_play',
      is_billing_owner: true,
      member_count: 1,
      member_limit: 9,
      current_period_end: '2027-01-07T00:00:00.000Z',
      cancel_at_period_end: false,
      silver_gold: {
        ...baseTiers,
        tier: 'gold',
        financial_state: 'verified_paid',
        can_purchase: false,
      },
    });

    await mountManage();

    expect(tree!.root.findByProps({ testID: 'current-plan-name' }).props.children).toBe('Gold Plan');
    expect(tree!.root.findAllByProps({ testID: 'renewal-date' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'courtesy-end-date' })).toHaveLength(0);
    expect(tree!.root.findAllByProps({ testID: 'subscription-portal' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'subscription-upgrade-cta' })).toHaveLength(0);
  });

  test('canceled-but-unexpired paid subscription preserves Ends on notice and does not switch to courtesy', async () => {
    mockStatus.mockResolvedValue({
      plan: 'family_plan',
      plan_label: 'Gold',
      status: 'active',
      interval: 'month',
      billing_provider: 'google_play',
      is_billing_owner: true,
      member_count: 1,
      member_limit: 9,
      current_period_end: '2027-01-07T00:00:00.000Z',
      cancel_at_period_end: true,
      silver_gold: {
        ...baseTiers,
        tier: 'gold',
        financial_state: 'verified_paid',
        cancel_at_period_end: true,
        can_purchase: false,
      },
    });

    await mountManage();

    expect(tree!.root.findByProps({ testID: 'current-plan-name' }).props.children).toBe('Gold Plan');
    expect(tree!.root.findAllByProps({ testID: 'renewal-date' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'courtesy-end-date' })).toHaveLength(0);
    expect(JSON.stringify(tree!.toJSON())).toContain('will not auto-renew');
    expect(tree!.root.findAllByProps({ testID: 'subscription-portal' })).toHaveLength(1);
    expect(tree!.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(0);
    expect(tree!.root.findAllByProps({ testID: 'subscription-upgrade-cta' })).toHaveLength(0);
  });

  test('grandfathered family preserves Grandfathered Plan display and 2-member allowance', async () => {
    mockStatus.mockResolvedValue({
      plan: 'free',
      billing_provider: null,
      is_billing_owner: false,
      member_count: 2,
      member_limit: 2,
      silver_gold: {
        ...baseTiers,
        tier: 'grandfathered',
        member_count: 2,
        member_limit: 2,
        financial_state: 'grandfathered',
        can_purchase: true,
        billing_access: { stage: 'grandfathered', full_access: true, new_sos: true },
      },
    });

    await mountManage();

    expect(tree!.root.findByProps({ testID: 'current-plan-name' }).props.children).toBe(
      unpaidPlanDisplay({
        ...baseTiers,
        tier: 'grandfathered',
        billing_access: { stage: 'grandfathered', full_access: true, new_sos: true },
      }).title,
    );
    expect(JSON.stringify(tree!.toJSON())).toContain('Up to 2 family members');
    expect(tree!.root.findAllByProps({ testID: 'subscription-google-cancel' })).toHaveLength(0);
    expect(tree!.root.findAllByProps({ testID: 'courtesy-end-date' })).toHaveLength(0);
  });
});
