import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { Text } from 'react-native';
import SilverGoldPlans, { TierPlanOption } from '../SilverGoldPlans';

let mockWindowDimensions = { width: 402, height: 874, scale: 1, fontScale: 1 };
jest.mock('react-native', () => ({
  View: 'View', Text: 'Text', ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity', ActivityIndicator: 'ActivityIndicator',
  useWindowDimensions: () => mockWindowDimensions,
  StyleSheet: { create: (value: unknown) => value },
}));
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const options: TierPlanOption[] = [
  { id: 'silver-month-sdk', tier: 'silver', period: 'month', price: 'CA$8.49', amount: 8.49, currencyCode: 'CAD' },
  { id: 'silver-year-sdk', tier: 'silver', period: 'year', price: 'CA$79.99', amount: 79.99, currencyCode: 'CAD', trialDisclosure: 'A trial may be available.' },
  { id: 'gold-month-sdk', tier: 'gold', period: 'month', price: '€12,49', amount: 12.49, currencyCode: 'EUR' },
  { id: 'gold-year-sdk', tier: 'gold', period: 'year', price: '€119,00', amount: 119, currencyCode: 'EUR' },
];

function props(overrides: Partial<React.ComponentProps<typeof SilverGoldPlans>> = {}) {
  return {
    options,
    memberCount: 3,
    memberLimit: 3,
    tier: 'silver',
    overCapacity: false,
    canPurchase: true,
    busy: false,
    error: null,
    onPurchase: jest.fn(),
    onRestore: jest.fn(),
    onManage: jest.fn(),
    ...overrides,
  };
}

function mount(value: ReturnType<typeof props>) {
  let tree: ReturnType<typeof TestRenderer.create>;
  act(() => { tree = TestRenderer.create(<SilverGoldPlans {...value} />); });
  return tree!;
}

function press(tree: ReturnType<typeof TestRenderer.create>, testID: string) {
  const element = tree.root.findByProps({ testID });
  act(() => element.props.onPress());
}

function flatStyle(style: any): Record<string, any> {
  return Object.assign({}, ...(Array.isArray(style) ? style.flat(Infinity) : [style]).filter(Boolean));
}

function contrast(first: string, second: string) {
  const luminance = (hex: string) => {
    const values = hex.replace('#', '').match(/.{2}/g)!.map(value => {
      const channel = parseInt(value, 16) / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    });
    return values[0] * 0.2126 + values[1] * 0.7152 + values[2] * 0.0722;
  };
  const a = luminance(first), b = luminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

test.each(['month', 'year'])('Gold colors follow the selected %s option and leave the other neutral', period => {
  const tree = mount(props());
  press(tree, 'select-gold');
  press(tree, `select-period-${period}`);
  const card = flatStyle(tree.root.findByProps({ testID: 'select-gold' }).props.style);
  const selected = tree.root.findByProps({ testID: `select-period-${period}` });
  const selectedStyle = flatStyle(selected.props.style);
  expect(selectedStyle.backgroundColor).toBe(card.backgroundColor);
  expect(contrast(selectedStyle.borderColor, selectedStyle.backgroundColor)).toBeGreaterThanOrEqual(3);
  expect(selectedStyle.borderColor).not.toBe('#1B5E35');
  expect(selectedStyle.borderColor).toBe(
    flatStyle(tree.root.findByProps({ testID: 'purchase-plan' }).props.style).borderColor,
  );
  const other = tree.root.findByProps({ testID: `select-period-${period === 'month' ? 'year' : 'month'}` });
  expect(flatStyle(other.props.style).backgroundColor).not.toBe(selectedStyle.backgroundColor);
  expect(flatStyle(other.props.style).borderColor).not.toBe(selectedStyle.borderColor);
  for (const text of other.findAllByType(Text)) {
    expect(flatStyle(text.props.style).color).not.toBe('#1B5E35');
  }
  const titleColor = flatStyle(selected.findAllByType(Text)[0].props.style).color;
  expect(contrast(titleColor, selectedStyle.backgroundColor)).toBeGreaterThanOrEqual(4.5);
  act(() => tree.unmount());
});

test('switching back to Silver restores the existing green billing and button colors', () => {
  const tree = mount(props());
  const initialPeriod = flatStyle(tree.root.findByProps({ testID: 'select-period-month' }).props.style);
  const initialButton = flatStyle(tree.root.findByProps({ testID: 'purchase-plan' }).props.style);
  press(tree, 'select-gold');
  expect(flatStyle(tree.root.findByProps({ testID: 'purchase-plan' }).props.style).backgroundColor)
    .not.toBe(initialButton.backgroundColor);
  press(tree, 'select-silver');
  expect(flatStyle(tree.root.findByProps({ testID: 'select-period-month' }).props.style)).toEqual(initialPeriod);
  expect(flatStyle(tree.root.findByProps({ testID: 'purchase-plan' }).props.style)).toEqual(initialButton);
  act(() => tree.unmount());
});

test.each([
  { name: 'enabled', canPurchase: true, busy: false },
  { name: 'disabled', canPurchase: false, busy: false },
  { name: 'busy', canPurchase: true, busy: true },
])('Gold purchase text keeps accessible contrast when $name', ({ canPurchase, busy }) => {
  const tree = mount(props({ canPurchase, busy }));
  press(tree, 'select-gold');
  const button = tree.root.findByProps({ testID: 'purchase-plan' });
  const background = flatStyle(button.props.style).backgroundColor;
  const textColor = flatStyle(button.findAllByType(Text)[0].props.style).color;
  expect(contrast(textColor, background)).toBeGreaterThanOrEqual(4.5);
  if (canPurchase && !busy) {
    expect(textColor).not.toBe('#FFFFFF');
    expect(button.findAllByType(Text)[0].props.children).toBe('Continue with Gold');
    expect(contrast(flatStyle(button.props.style).borderColor, background)).toBeGreaterThanOrEqual(3);
  }
  if (busy) expect(button.findByType('ActivityIndicator').props.color).toBe(textColor);
  act(() => tree.unmount());
});

test('pending store prices show loading rather than unavailable and cannot start a purchase', () => {
  const value = props({ options: [], loadingPrices: true });
  const tree = mount(value);
  expect(tree.root.findByProps({ testID: 'plan-prices-loading' })).toBeTruthy();
  expect(tree.root.findAllByProps({ testID: 'price-unavailable' })).toHaveLength(0);
  expect(JSON.stringify(tree.toJSON())).not.toContain('Not available');
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(true);
  press(tree, 'purchase-plan');
  expect(value.onPurchase).not.toHaveBeenCalled();
  act(() => tree.update(<SilverGoldPlans {...value} options={options} loadingPrices={false} />));
  expect(tree.root.findAllByProps({ testID: 'plan-prices-loading' })).toHaveLength(0);
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(false);
  act(() => tree.unmount());
});

test('a price reload cannot purchase a previously displayed option', () => {
  const value = props({ loadingPrices: true });
  const tree = mount(value);
  press(tree, 'purchase-plan');
  expect(value.onPurchase).not.toHaveBeenCalled();
  act(() => tree.unmount());
});

test.each(['courtesy', 'sos_only', 'restricted', 'verification_pending'])(
  'shows truthful %s coverage and preserves recovery instructions', stage => {
    const tree = mount(props({ billingAccess: {
      stage, courtesy_until: '2026-12-12T00:00:00Z', sos_until: '2026-12-19T00:00:00Z',
    } }));
    const notice = tree.root.findByProps({ testID: 'billing-access-stage' });
    const text = notice.findAllByType(Text).map(
      (node: { props: { children: React.ReactNode } }) => node.props.children,
    ).join(' ');
    expect(text).toContain('Your account, family and saved records are preserved.');
    expect(text).toContain('already-active SOS is never interrupted');
    tree.unmount();
  },
);

test('an existing annual subscriber initially sees annual terms and cannot buy the exact current plan again', () => {
  const onPurchase = jest.fn();
  const currentOptions = options.map(p => p.id === 'silver-year-sdk'
    ? { ...p, unavailableReason: 'Current plan' } : p);
  const tree = mount(props({ currentPeriod: 'year', options: currentOptions, onPurchase }));
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(true);
  press(tree, 'purchase-plan');
  expect(onPurchase).not.toHaveBeenCalled();
});

test('trial and pending-change statuses remain truthful while management is available', () => {
  const tree = mount(props({
    trialing: true, pendingChange: true, canPurchase: false, paidThrough: 'December 11, 2030',
  }));
  const text = tree.root.findAllByType(Text).map((node: any) => node.props.children).flat().join(' ');
  expect(text).toContain('Your trial ends on December 11, 2030');
  expect(text).not.toContain('Your plan is paid through');
  expect(tree.root.findByProps({ testID: 'pending-plan-change' })).toBeTruthy();
  expect(tree.root.findByProps({ testID: 'manage-plan' }).props.disabled).toBe(false);
});

test('shows plan limits including the account holder and shared included features', () => {
  const tree = mount(props());
  const text = tree.root.findAllByType(Text).map((node: any) => node.props.children).flat().join(' ').replace(/\s+/g, ' ');

  expect(text).toContain('3 people total');
  expect(text).toContain('including the account holder');
  expect(text).toContain('9 people total');
  expect(text).toContain('Daily check-ins and SOS');
  expect(text).toContain('Medication and routine reminders');
  expect(text).toContain('Weekly compliance charts');
});

test('uses only the selected localized SDK price and sends the supplied option id', () => {
  const onPurchase = jest.fn();
  const tree = mount(props({ onPurchase }));

  expect(tree.root.findByProps({ testID: 'selected-price' }).findAllByType(Text)[0].props.children).toBe('CA$8.49');
  press(tree, 'select-period-year');
  expect(tree.root.findByProps({ testID: 'selected-price' }).findAllByType(Text)[0].props.children).toBe('CA$79.99');
  expect(tree.root.findAllByProps({ children: 'A trial may be available.' })).toHaveLength(1);
  press(tree, 'purchase-plan');
  expect(onPurchase).toHaveBeenCalledWith('silver-year-sdk');
});

test('shows both localized store prices in the tier cards and metadata-based annual savings', () => {
  const tree = mount(props());
  const text = tree.root.findAllByType(Text).map((node: any) => node.props.children).flat().join(' ');

  expect(text).toContain('CA$8.49');
  expect(text).toContain('CA$79.99');
  expect(text).toContain('€12,49');
  expect(text).toContain('€119,00');
  expect(tree.root.findByProps({ testID: 'savings-silver' })).toBeTruthy();
  expect(tree.root.findByProps({ testID: 'savings-gold' })).toBeTruthy();
  expect(text.replace(/\s+/g, '')).toContain('Save21.5%annually');
});

test('renders the approved US annual savings from compatible SDK metadata', () => {
  const usOptions: TierPlanOption[] = [
    { id: 's-month', tier: 'silver', period: 'month', price: '$4.99', amount: 4.99, currencyCode: 'USD' },
    { id: 's-year', tier: 'silver', period: 'year', price: '$49.99', amount: 49.99, currencyCode: 'USD' },
    { id: 'g-month', tier: 'gold', period: 'month', price: '$9.99', amount: 9.99, currencyCode: 'USD' },
    { id: 'g-year', tier: 'gold', period: 'year', price: '$99.99', amount: 99.99, currencyCode: 'USD' },
  ];
  const tree = mount(props({ options: usOptions }));
  const text = tree.root.findAllByType(Text).map((node: any) => node.props.children).flat().join('').replace(/\s+/g, '');

  expect(text).toContain('Save16.5%annually');
  expect(text).toContain('Save16.6%annually');
  expect(text).toContain('Saveupto16.5%');
});

test('suppresses savings without compatible numeric store metadata and stacks plans on narrow screens', () => {
  const tree = mount(props({
    options: [
      { id: 'month', tier: 'silver', period: 'month', price: '$4.99' },
      { id: 'year', tier: 'silver', period: 'year', price: '$49.99', amount: 49.99, currencyCode: 'USD' },
    ],
  }));
  const choices = tree.root.findAllByProps({ testID: 'select-silver' })[0];
  expect(tree.root.findAllByProps({ testID: 'savings-silver' })).toHaveLength(0);
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(false);

  mockWindowDimensions = { width: 360, height: 800, scale: 1, fontScale: 1 };
  act(() => tree.update(<SilverGoldPlans {...props()} />));
  expect(tree.root.findByProps({ testID: 'tier-choices' }).props.style).toContainEqual(
    expect.objectContaining({ flexDirection: 'column' }),
  );
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(false);
  mockWindowDimensions = { width: 402, height: 874, scale: 1, fontScale: 1 };
});

test('switches tier and period to the matching supplied product', () => {
  const onPurchase = jest.fn();
  const tree = mount(props({ onPurchase }));
  press(tree, 'select-gold');
  press(tree, 'select-period-year');
  expect(tree.root.findByProps({ testID: 'selected-price' }).findAllByType(Text)[0].props.children).toBe('€119,00');
  press(tree, 'purchase-plan');
  expect(onPurchase).toHaveBeenCalledWith('gold-year-sdk');
});

test('does not purchase when unavailable or busy, and presents recoverable error state', () => {
  const onPurchase = jest.fn();
  const tree = mount(props({
    canPurchase: false,
    error: 'Store connection could not be reached.',
    onPurchase,
  }));

  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(true);
  press(tree, 'purchase-plan');
  expect(onPurchase).not.toHaveBeenCalled();
  expect(tree.root.findByProps({ testID: 'plan-error' })).toBeTruthy();

  act(() => tree.update(<SilverGoldPlans {...props({ busy: true, onPurchase })} />));
  expect(tree.root.findByProps({ testID: 'purchase-plan' }).props.disabled).toBe(true);
  press(tree, 'purchase-plan');
  expect(onPurchase).not.toHaveBeenCalled();
});

test('shows unavailable pricing, over-capacity guidance, paid-through cancellation state, restore and manage actions', () => {
  const onRestore = jest.fn();
  const onManage = jest.fn();
  const tree = mount(props({
    options: [],
    tier: 'gold',
    memberCount: 10,
    memberLimit: 9,
    overCapacity: true,
    paidThrough: 'July 18, 2026',
    cancelAtPeriodEnd: true,
    onRestore,
    onManage,
  }));
  const text = tree.root.findAllByType(Text).map((node: any) => node.props.children).flat().join(' ');

  expect(text).toContain('Your plan is set to end on July 18, 2026.');
  expect(text).toContain('It will not renew after that date.');
  expect(tree.root.findByProps({ testID: 'over-capacity' })).toBeTruthy();
  expect(tree.root.findByProps({ testID: 'price-unavailable' })).toBeTruthy();
  press(tree, 'restore-purchases');
  press(tree, 'manage-plan');
  expect(onRestore).toHaveBeenCalledTimes(1);
  expect(onManage).toHaveBeenCalledTimes(1);
});
