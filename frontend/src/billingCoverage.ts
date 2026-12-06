/** Legacy notifications have no boundary. Tier messages carry server UTC. */
export function billingCoverageAllows(
  data: Record<string, unknown>, at = Date.now(), delayMs = 0,
): boolean {
  if (['sos', 'alert_resolved', 'request_location_refresh'].includes(String(data.type))) return true;
  const boundary = data.billing_coverage_until;
  if (boundary === undefined) return true;
  if (typeof boundary !== 'string') return false;
  const until = Date.parse(boundary);
  return Number.isFinite(until) && at + delayMs < until;
}
