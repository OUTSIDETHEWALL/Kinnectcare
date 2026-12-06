import { billingFailure, billingCatalog } from '../billingDiagnostics';
import { logPipelineEvent } from '../refreshPipelineLog';
jest.mock('../refreshPipelineLog', () => ({ logPipelineEvent: jest.fn() }));
const log = logPipelineEvent as jest.Mock;

beforeEach(() => log.mockReset());

test('retains only a bounded code and fixed error category, never provider payloads', () => {
  billingFailure('offerings', {
    code: '23', message: 'Configuration error with token=secret and user@example.invalid',
    userInfo: { purchaseToken: 'purchase-secret', underlyingErrorMessage: 'private' },
  });
  expect(log).toHaveBeenCalledWith({ stage: 'billing', billing: {
    operation: 'offerings', outcome: 'configuration', code: 23,
  } });
  expect(JSON.stringify(log.mock.calls)).not.toMatch(/secret|user@|private|token=/);
});

test('records backend HTTP status without URL, headers or body', () => {
  billingFailure('identity', { response: { status: 503, data: 'private' }, config: { headers: 'secret' } });
  expect(log).toHaveBeenCalledWith({ stage: 'billing', billing: {
    operation: 'identity', outcome: 'unclassified', code: 503,
  } });
});

test('native SDK message is classified but never copied', () => {
  billingFailure('sdk', 'BILLING_UNAVAILABLE email=private@example.invalid purchaseToken=secret');
  expect(log.mock.calls[0][0].billing).toEqual({ operation: 'sdk', outcome: 'billing_unavailable' });
  billingFailure('sdk', 'arbitrary secret data');
  expect(log.mock.calls[1][0].billing.outcome).toBe('unclassified');
  billingFailure('sdk', 'None of the products registered for private@example.invalid could be fetched from Google Play.');
  expect(log.mock.calls[2][0].billing.outcome).toBe('empty_store_products');
});

test('catalog evidence contains counts, not identities or product payloads', () => {
  billingCatalog(false, 0);
  expect(log.mock.calls[0][0].billing).toEqual({
    operation: 'offerings', outcome: 'named_offering_missing', packages: 0,
  });
});

test('diagnostic storage failure cannot break billing', () => {
  log.mockImplementation(() => { throw new Error('storage'); });
  expect(() => billingFailure('sdk', { code: 1 })).not.toThrow();
  expect(() => billingCatalog(true, 4)).not.toThrow();
});
