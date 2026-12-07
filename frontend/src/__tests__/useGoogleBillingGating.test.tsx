import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { useGoogleBilling } from '../useGoogleBilling';

let mockAppStateHandler: ((state: string) => void) | null = null;
const mockRemoveListener = jest.fn();

jest.mock('react-native', () => ({
  AppState: {
    addEventListener: jest.fn((_event: string, cb: (state: string) => void) => {
      mockAppStateHandler = cb;
      return { remove: mockRemoveListener };
    }),
  },
}));

jest.mock('../AuthContext', () => ({
  useAuth: () => ({ user: { id: 'synthetic-owner' } }),
}));

jest.mock('../googlePurchases', () => ({
  googlePurchasesEnabled: () => true,
  loadGooglePlans: jest.fn(),
  reconcileGooglePurchases: jest.fn(),
  purchaseGooglePlan: jest.fn(),
  restoreGooglePurchases: jest.fn(),
}));

const { loadGooglePlans, reconcileGooglePurchases } = jest.requireMock('../googlePurchases');
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

function Probe({ active, onReconciled }: { active: boolean; onReconciled: () => void }) {
  useGoogleBilling(onReconciled, active);
  return null;
}

beforeEach(() => {
  mockAppStateHandler = null;
  mockRemoveListener.mockReset();
  loadGooglePlans.mockReset().mockResolvedValue({ month: { identifier: 'monthly' } });
  reconcileGooglePurchases.mockReset().mockResolvedValue({ plan: 'free' });
});

test('does not run legacy Google plan load or reconcile when Silver/Gold billing is active', async () => {
  const onReconciled = jest.fn();
  let tree!: ReturnType<typeof TestRenderer.create>;
  await act(async () => {
    tree = TestRenderer.create(<Probe active={false} onReconciled={onReconciled} />);
  });
  expect(loadGooglePlans).not.toHaveBeenCalled();
  expect(reconcileGooglePurchases).not.toHaveBeenCalled();
  expect(onReconciled).not.toHaveBeenCalled();
  expect(mockAppStateHandler).toBeNull();
  act(() => tree.unmount());
});

test('preserves legacy Google plan load, reconcile, and foreground refresh when active', async () => {
  const onReconciled = jest.fn();
  let tree!: ReturnType<typeof TestRenderer.create>;
  await act(async () => {
    tree = TestRenderer.create(<Probe active={true} onReconciled={onReconciled} />);
  });
  expect(loadGooglePlans).toHaveBeenCalledTimes(1);
  expect(reconcileGooglePurchases).toHaveBeenCalledTimes(1);
  expect(onReconciled).toHaveBeenCalledTimes(1);
  expect(mockAppStateHandler).not.toBeNull();

  await act(async () => { mockAppStateHandler?.('active'); });
  expect(loadGooglePlans).toHaveBeenCalledTimes(2);
  expect(reconcileGooglePurchases).toHaveBeenCalledTimes(2);
  expect(onReconciled).toHaveBeenCalledTimes(2);
  act(() => tree.unmount());
  expect(mockRemoveListener).toHaveBeenCalledTimes(1);
});
