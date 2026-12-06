import { billingCoverageAllows } from '../billingCoverage';

const at = Date.parse('2026-12-05T12:00:00Z');
test('legacy notifications retain their existing behavior', () => {
  expect(billingCoverageAllows({}, at, 600_000)).toBe(true);
});
test('billing deadlines never suppress an emergency notification', () => {
  for (const type of ['sos', 'alert_resolved', 'request_location_refresh']) {
    expect(billingCoverageAllows({ type, billing_coverage_until: 'invalid' }, at, 600_000)).toBe(true);
  }
});
test('expired and invalid boundaries cannot resurface or snooze', () => {
  for (const boundary of [null, 'bad', '2026-12-05T12:00:00Z', '2026-12-05T11:59:59Z']) {
    expect(billingCoverageAllows({ billing_coverage_until: boundary }, at)).toBe(false);
  }
});
test('a snooze may not cross the full-access cutoff', () => {
  const data = { billing_coverage_until: '2026-12-05T12:10:00Z' };
  expect(billingCoverageAllows(data, at)).toBe(true);
  expect(billingCoverageAllows(data, at, 600_000)).toBe(false);
  expect(billingCoverageAllows(data, at, 599_000)).toBe(true);
});
