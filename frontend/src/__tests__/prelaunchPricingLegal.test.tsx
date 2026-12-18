import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import {
  COMPANY_NAME,
  COMPANY_LEGAL_IDENTITY,
  LEGAL_EFFECTIVE_DATE,
  PRIVACY_POLICY,
  TERMS_OF_SERVICE,
} from '../legal';

const mockGetBillingStatus = jest.fn();
const mockPush = jest.fn();
let mockTierOptions: Array<{ id: string; tier: 'silver' | 'gold'; period: 'month' | 'year'; price: string }> = [];

jest.mock('../api', () => ({
  getBillingStatus: () => mockGetBillingStatus(),
  createCheckoutSession: jest.fn(),
  api: {
    get: async () => ({ data: await mockGetBillingStatus() }),
    post: jest.fn(),
  },
}));
jest.mock('../useGoogleBilling', () => ({
  useGoogleBilling: () => ({
    enabled: false,
    error: null,
    plans: {},
    purchase: jest.fn(),
    restore: jest.fn(),
  }),
}));
jest.mock('../useTierBilling', () => ({
  useTierBilling: () => ({
    options: mockTierOptions,
    loadingPrices: false,
    busy: false,
    error: null,
    purchase: jest.fn(),
    restore: jest.fn(),
  }),
}));
jest.mock('expo-web-browser', () => ({ openAuthSessionAsync: jest.fn() }));
jest.mock('react-native', () => ({
  Platform: { OS: 'ios' },
  View: 'View',
  Text: 'Text',
  Image: 'Image',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'Spinner',
  StyleSheet: { create: (x: any) => x },
  Linking: { openURL: jest.fn(), canOpenURL: jest.fn() },
  Alert: { alert: jest.fn() },
}));
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, canGoBack: () => true, back: jest.fn(), replace: jest.fn() }),
  useLocalSearchParams: () => ({}),
  Stack: { Screen: () => null },
}));
jest.mock('react-native-safe-area-context', () => ({ SafeAreaView: 'SafeAreaView' }));
jest.mock('@expo/vector-icons/Ionicons', () => 'Icon');
jest.mock('../Icon', () => ({ Icon: 'Icon' }));
jest.mock('../../assets/images/kinnship-logo-dark.png', () => 1);

import UpgradeScreen from '../../app/upgrade';
import ManageSubscription from '../../app/manage-subscription';

let tree: ReturnType<typeof TestRenderer.create> | null = null;

beforeEach(() => {
  jest.clearAllMocks();
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  tree = null;
});

afterEach(async () => {
  if (tree) {
    await act(async () => {
      tree!.unmount();
    });
    tree = null;
  }
});

describe('Pre-launch pricing cleanup', () => {
  test('UpgradeScreen never falls back to obsolete $11.99 or $43.89 pricing when paid_plans is absent', async () => {
    mockGetBillingStatus.mockResolvedValue({
      plan: 'free',
      member_count: 1,
      member_limit: 2,
      paid_plans: [],
    });

    await act(async () => {
      tree = TestRenderer.create(<UpgradeScreen />);
    });

    const rendered = JSON.stringify(tree!.toJSON());
    expect(rendered).not.toContain('11.99');
    expect(rendered).not.toContain('43.89');
    expect(rendered).not.toContain('Unlimited family members');
    expect(rendered).not.toContain('Upgrade to Family Plan');
    expect(tree!.root.findAllByProps({ testID: 'upgrade-prices-unavailable' })).toHaveLength(1);
  });

  test('UpgradeScreen preserves legacy Stripe paid subscriber display when active', async () => {
    mockGetBillingStatus.mockResolvedValue({
      plan: 'family_plan',
      plan_label: 'Legacy Family Plan',
      status: 'active',
      billing_provider: 'stripe',
      member_count: 4,
      member_limit: null,
      paid_plan: { interval: 'month', label: 'Monthly', amount_cents: 999, currency: 'usd', product_name: 'Kinnship Family Plan' },
      current_period_end: '2027-01-01T00:00:00.000Z',
    });

    await act(async () => {
      tree = TestRenderer.create(<UpgradeScreen />);
    });

    const rendered = JSON.stringify(tree!.toJSON());
    expect(rendered).toContain('Legacy Family Plan');
    expect(rendered).toContain('$9.99');
    expect(rendered).not.toContain('11.99');
  });

  test('ManageSubscription uses neutral Review Plans CTA instead of Upgrade to Family Plan', async () => {
    mockGetBillingStatus.mockResolvedValue({
      plan: 'free',
      billing_provider: null,
      is_billing_owner: false,
      member_count: 1,
      member_limit: 2,
      silver_gold: {
        available: true,
        tier: 'grandfathered',
        member_count: 1,
        member_limit: 2,
        over_capacity: false,
        requires_review: false,
        is_sponsor: false,
        can_purchase: true,
        offering_id: 'silver_gold_v1',
        products: [],
        financial_state: 'grandfathered',
        billing_access: { stage: 'grandfathered', full_access: true, new_sos: true },
      },
    });

    await act(async () => {
      tree = TestRenderer.create(<ManageSubscription />);
    });

    const cta = tree!.root.findByProps({ testID: 'subscription-upgrade-cta' });
    expect(cta.findByType('Text' as any).props.children).toBe('Review Plans');
    const rendered = JSON.stringify(tree!.toJSON());
    expect(rendered).not.toContain('Upgrade to Family Plan');
    expect(rendered).not.toContain('11.99');
  });

  test.each([
    ['silver', 'month', '$4.99', 'Monthly', 'month'],
    ['silver', 'year', '$49.99', 'Annual', 'year'],
    ['gold', 'month', '$9.99', 'Monthly', 'month'],
    ['gold', 'year', '$99.99', 'Annual', 'year'],
  ] as const)(
    'ManageSubscription displays authoritative Google Play %s %s price (%s) and never legacy $11.99 or separate Stripe option',
    async (tier, interval, expectedPrice, expectedIntervalLabel, expectedUnit) => {
      mockTierOptions = [
        { id: 'silver_month', tier: 'silver', period: 'month', price: '$4.99' },
        { id: 'silver_year', tier: 'silver', period: 'year', price: '$49.99' },
        { id: 'gold_month', tier: 'gold', period: 'month', price: '$9.99' },
        { id: 'gold_year', tier: 'gold', period: 'year', price: '$99.99' },
      ];
      mockGetBillingStatus.mockResolvedValue({
        plan: 'family_plan',
        plan_label: tier === 'gold' ? 'Gold' : 'Silver',
        status: 'active',
        interval,
        billing_provider: 'google_play',
        billing_providers: ['stripe', 'google_play'],
        is_billing_owner: true,
        member_count: 2,
        member_limit: tier === 'gold' ? 9 : 3,
        paid_plan: { amount_cents: 1199, currency: 'usd', interval },
        current_period_end: '2027-01-01T00:00:00.000Z',
        silver_gold: {
          available: true,
          tier,
          member_count: 2,
          member_limit: tier === 'gold' ? 9 : 3,
          over_capacity: false,
          requires_review: false,
          is_sponsor: true,
          can_purchase: false,
          offering_id: 'silver_gold_v1',
          products: [],
          financial_state: 'verified_paid',
          billing_access: { stage: 'paid', full_access: true, new_sos: true },
        },
      });

      await act(async () => {
        tree = TestRenderer.create(<ManageSubscription />);
      });

      const rendered = JSON.stringify(tree!.toJSON());
      expect(rendered).toContain(`${expectedIntervalLabel}`);
      expect(rendered).toContain(`${expectedPrice}/${expectedUnit}`);
      expect(rendered).not.toContain('11.99');
      expect(rendered).not.toContain('Also manage your separate Stripe subscription');
      mockTierOptions = [];
    },
  );

  test('ManageSubscription omits price cleanly rather than showing $11.99 while Google Play catalog is empty', async () => {
    mockTierOptions = [];
    mockGetBillingStatus.mockResolvedValue({
      plan: 'family_plan',
      plan_label: 'Gold',
      status: 'active',
      interval: 'month',
      billing_provider: 'google_play',
      billing_providers: ['google_play'],
      is_billing_owner: true,
      member_count: 2,
      member_limit: 9,
      paid_plan: { amount_cents: 1199, currency: 'usd', interval: 'month' },
      current_period_end: '2027-01-01T00:00:00.000Z',
      silver_gold: {
        available: true,
        tier: 'gold',
        member_count: 2,
        member_limit: 9,
        over_capacity: false,
        requires_review: false,
        is_sponsor: true,
        can_purchase: false,
        offering_id: 'silver_gold_v1',
        products: [],
        financial_state: 'verified_paid',
        billing_access: { stage: 'paid', full_access: true, new_sos: true },
      },
    });

    await act(async () => {
      tree = TestRenderer.create(<ManageSubscription />);
    });

    const rendered = JSON.stringify(tree!.toJSON());
    expect(rendered).toContain('Gold Plan');
    expect(rendered).toContain('Monthly');
    expect(rendered).not.toContain('11.99');
    expect(rendered).not.toContain('Also manage your separate Stripe subscription');
  });
});

describe('Pre-launch in-app legal disclosures', () => {
  const privacyText = PRIVACY_POLICY.map(s => `${s.heading} ${s.body}`).join('\n');
  const termsText = TERMS_OF_SERVICE.map(s => `${s.heading} ${s.body}`).join('\n');

  test('identifies KinnectCare LLC (Arizona LLC, DBA Kinnship) and removes Delaware/Kinnship LLC mismatch', () => {
    expect(COMPANY_NAME).toBe('KinnectCare LLC');
    expect(COMPANY_LEGAL_IDENTITY).toContain('KinnectCare LLC');
    expect(COMPANY_LEGAL_IDENTITY).toContain('Arizona');
    expect(COMPANY_LEGAL_IDENTITY).toContain('doing business as Kinnship');
    expect(privacyText).not.toContain('Kinnship LLC');
    expect(termsText).not.toContain('Kinnship LLC');
    expect(termsText).toContain('State of Arizona');
    expect(termsText).not.toContain('State of Delaware');
  });

  test('Privacy Policy discloses Google Play Billing, RevenueCat, legacy Stripe, biometrics, and preserves SOS retention', () => {
    expect(LEGAL_EFFECTIVE_DATE).toBe('December 8, 2026');
    expect(privacyText).toContain('Google Play Billing');
    expect(privacyText).toContain('RevenueCat');
    expect(privacyText).toContain('Stripe solely for existing legacy');
    expect(privacyText).toContain('Biometric Authentication');
    expect(privacyText).toContain('Biometric data is never collected, stored, transmitted, or processed');
    expect(privacyText).toContain('Bullhead City, Arizona');
    expect(privacyText).toContain('30 days after they are resolved');
    expect(privacyText).toContain('Active, unresolved SOS records are not subject to this 30-day expiration');
    expect(privacyText).not.toContain('11.99');
  });

  test('Terms of Service discloses accurate Silver/Gold pricing, 14-day trial, and preserves grandfathered terms', () => {
    expect(termsText).toContain('$4.99/month');
    expect(termsText).toContain('$49.99/year');
    expect(termsText).toContain('up to 3 people');
    expect(termsText).toContain('$9.99/month');
    expect(termsText).toContain('$99.99/year');
    expect(termsText).toContain('up to 9 people');
    expect(termsText).toContain('14-day introductory free trial');
    expect(termsText).toContain('grandfathered');
    expect(termsText).toContain('legacy Stripe');
    expect(termsText).not.toContain('11.99');
  });
});
