import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { useTierBilling } from '../useTierBilling';

let mockUserId = 'synthetic-owner';
jest.mock('../AuthContext', () => ({
  useAuth: () => ({ user: { id: mockUserId } }),
}));
jest.mock('../googlePurchases', () => ({
  googlePurchasesEnabled: () => true,
  loadGoogleTierPlans: jest.fn(),
}));
const { loadGoogleTierPlans } = jest.requireMock('../googlePurchases');
(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
const status = { available: true, offering_id: 'synthetic', can_purchase: true } as any;
let observed: ReturnType<typeof useTierBilling>;
function Probe() {
  observed = useTierBilling(status);
  return null;
}
function deferred() {
  let resolve!: (value: any) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
beforeEach(() => { mockUserId = 'synthetic-owner'; loadGoogleTierPlans.mockReset(); });

test('keeps a neutral loading state until prices arrive', async () => {
  const request = deferred();
  loadGoogleTierPlans.mockReturnValue(request.promise);
  let tree!: ReturnType<typeof TestRenderer.create>;
  act(() => { tree = TestRenderer.create(<Probe />); });
  expect(observed.loadingPrices).toBe(true);
  expect(observed.options).toEqual([]);
  await act(async () => { request.resolve([{ id: 'synthetic-silver' }]); });
  expect(observed.loadingPrices).toBe(false);
  expect(observed.options).toEqual([{ id: 'synthetic-silver' }]);
  act(() => tree.unmount());
});

test('shows a real failure rather than leaving the loading indicator running', async () => {
  const request = deferred();
  loadGoogleTierPlans.mockReturnValue(request.promise);
  let tree!: ReturnType<typeof TestRenderer.create>;
  act(() => { tree = TestRenderer.create(<Probe />); });
  await act(async () => { request.reject(new Error('Synthetic store failure')); });
  expect(observed.loadingPrices).toBe(false);
  expect(observed.error).toBe('Synthetic store failure');
  act(() => tree.unmount());
});

test('an old account response cannot clear the new account loading state', async () => {
  const old = deferred(), current = deferred();
  loadGoogleTierPlans.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
  let tree!: ReturnType<typeof TestRenderer.create>;
  act(() => { tree = TestRenderer.create(<Probe />); });
  act(() => { mockUserId = 'synthetic-replacement'; tree.update(<Probe />); });
  await act(async () => { old.resolve([{ id: 'stale-plan' }]); });
  expect(observed.loadingPrices).toBe(true);
  expect(observed.options).toEqual([]);
  await act(async () => { current.resolve([{ id: 'fresh-plan' }]); });
  expect(observed.loadingPrices).toBe(false);
  expect(observed.options[0].id).toBe('fresh-plan');
  act(() => tree.unmount());
});

test('never flashes loadingPrices=false on the render frame status becomes available', async () => {
  const request = deferred();
  loadGoogleTierPlans.mockReturnValue(request.promise);
  let currentStatus: any = undefined;
  const seen: boolean[] = [];
  function TransitionProbe() {
    observed = useTierBilling(currentStatus);
    if (currentStatus?.available) seen.push(observed.loadingPrices);
    return null;
  }
  let tree!: ReturnType<typeof TestRenderer.create>;
  act(() => { tree = TestRenderer.create(<TransitionProbe />); });
  expect(observed.loadingPrices).toBe(false);
  currentStatus = status;
  act(() => { tree.update(<TransitionProbe />); });
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every(v => v === true)).toBe(true);
  await act(async () => { request.resolve([{ id: 'synthetic-silver' }]); });
  expect(observed.loadingPrices).toBe(false);
  act(() => tree.unmount());
});
