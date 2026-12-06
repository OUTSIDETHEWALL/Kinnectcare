// Deliberately lossy: never store messages, userInfo, identities, tokens or URLs.
// Included in the existing Full Diagnostics export through refreshPipelineLog.
import { logPipelineEvent } from './refreshPipelineLog';

type Operation = 'identity' | 'offerings' | 'sdk';
function category(error: unknown): string {
  const e = error as { message?: unknown };
  const text = typeof error === 'string' ? error : typeof e?.message === 'string' ? e.message : '';
  if (/none of the products|could not find.*productdetails|empty.*product.*list/i.test(text)) return 'empty_store_products';
  if (/billing[_ ]unavailable/i.test(text)) return 'billing_unavailable';
  if (/service[_ ]unavailable|service[_ ]disconnected/i.test(text)) return 'store_service_unavailable';
  if (/item[_ ]unavailable|product.*not.*available/i.test(text)) return 'product_unavailable';
  if (/network|offline/i.test(text)) return 'network';
  if (/configuration|configured/i.test(text)) return 'configuration';
  return 'unclassified';
}

export function billingFailure(operation: Operation, error: unknown): void {
  try {
    const e = error as { code?: unknown; response?: { status?: unknown } };
    const value = operation === 'identity' ? e?.response?.status : e?.code;
    const code = typeof value === 'number' ? value
      : typeof value === 'string' && /^\d{1,3}$/.test(value) ? Number(value) : undefined;
    logPipelineEvent({ stage: 'billing', billing: {
      operation, outcome: category(error),
      ...(Number.isInteger(code) && code! >= 0 && code! <= 599 ? { code } : {}),
    } });
  } catch { /* diagnostics must never change billing behavior */ }
}

export function billingCatalog(present: boolean, packages: number): void {
  try {
    logPipelineEvent({ stage: 'billing', billing: {
      operation: 'offerings', outcome: present ? 'named_offering_present' : 'named_offering_missing',
      packages: Math.max(0, Math.min(100, packages)),
    } });
  } catch { /* best effort */ }
}
