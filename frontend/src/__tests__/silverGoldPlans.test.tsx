import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { Text } from 'react-native';
import SilverGoldPlans, { TierPlanOption } from '../SilverGoldPlans';

jest.mock('react-native', () => ({
  View: 'View', Text: 'Text', ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity', ActivityIndicator: 'ActivityIndicator',
  StyleSheet: { create: (value: unknown) => value },
}));
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const options: TierPlanOption[] = [
  { id: 'silver-month-sdk', tier: 'silver', period: 'month', price: 'CA$8.49' },
  { id: 'silver-year-sdk', tier: 'silver', period: 'year', price: 'CA$79.99', trialDisclosure: 'A trial may be available.' },
  { id: 'gold-month-sdk', tier: 'gold', period: 'month', price: '€12,49' },
  { id: 'gold-year-sdk', tier: 'gold', period: 'year', price: '€119,00' },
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
