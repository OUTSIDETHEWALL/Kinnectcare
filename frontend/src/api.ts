import axios, { getAdapter, type InternalAxiosRequestConfig } from 'axios';
import * as SecureStore from 'expo-secure-store';
import { AppState, Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { markStartupMilestone } from './startupDiagnostics';
import { startStartupApiTiming, type StartupApiTiming } from './startupApiTiming';
import { operationOrigin, requestOriginAvailable, withRequestOrigin, type RequestOrigin } from './requestOrigin';
import { beginOwnershipSessionChange } from './initialOwnershipReads';

declare module 'axios' {
  interface AxiosRequestConfig { requestOrigin?: RequestOrigin }
}

const measuredRequests = new WeakMap<object, { at: number; endpoint: string }>();
const startupStages = new WeakMap<object, StartupApiTiming>();
const startupEndpoints = new Set(['/auth/me', '/members', '/summary', '/alerts', '/me/preferences']);
// Axios 1.16's runtime resolver takes config (as dispatchRequest does), although
// its public declaration omits that argument. Preserve config-specific fetch/env.
const resolveAdapter = getAdapter as (
  adapters: Parameters<typeof getAdapter>[0], config: InternalAxiosRequestConfig,
) => ReturnType<typeof getAdapter>;

const BASE = process.env.EXPO_PUBLIC_BACKEND_URL;
const TOKEN_KEY = 'kc_token';

async function getToken(): Promise<string | null> {
  if (Platform.OS === 'web') return AsyncStorage.getItem(TOKEN_KEY);
  return SecureStore.getItemAsync(TOKEN_KEY);
}

/**
 * Public accessor for the current JWT.  Added in Phase 2 of the
 * Transistor location-engine migration: the engine wrapper needs to
 * read the token at start-up to seed the SDK's native HTTP transport,
 * and the RootNav layout effect is the canonical caller.  Kept as an
 * async wrapper around the internal getToken() so the on-disk path
 * stays a single source of truth.
 */
export async function getCurrentToken(): Promise<string | null> {
  return getToken();
}

// ============================================================
//  Token-change subscriber registry (v1.4 / Phase 2)
// ============================================================
//
// The Transistor background-location engine ships JWTs in the SDK's
// native HTTP transport via the `authorization` config.  Whenever
// THIS app refreshes the JWT — either explicitly (verifyOtp) or
// silently (rolling X-Refresh-Token header on any authenticated
// response) — every saveToken() call must propagate the new value
// to the engine via setAuthToken().
//
// A pub/sub here is the cleanest plumbing because:
//   * api.ts is the chokepoint for token mutations (saveToken,
//     clearToken).
//   * The engine wrapper (locationEngine.ts) can't depend on api.ts
//     without creating a circular import; the layout is the wiring
//     layer.
//   * Multiple subscribers may want token events in the future
//     (push token re-registration, websocket reconnects, etc.).
type TokenListener = (token: string | null) => void;
const tokenListeners = new Set<TokenListener>();

export function subscribeToTokenChanges(listener: TokenListener): () => void {
  tokenListeners.add(listener);
  return () => {
    tokenListeners.delete(listener);
  };
}

function notifyTokenChange(token: string | null): void {
  // Snapshot to a list so listeners that unsubscribe themselves
  // during the notification don't break the iteration.
  const snap = Array.from(tokenListeners);
  for (const l of snap) {
    try {
      l(token);
    } catch (_e) {
      // Subscribers must never crash the auth flow.
    }
  }
}

export async function saveToken(token: string) {
  const finishSessionChange = beginOwnershipSessionChange();
  try {
    if (Platform.OS === 'web') await AsyncStorage.setItem(TOKEN_KEY, token);
    else {
      await SecureStore.setItemAsync(TOKEN_KEY, token, {
        // The iOS notification-service action handler must be able to read the
        // token while the phone is locked. This remains device-local and only
        // becomes available after the first unlock following a reboot.
        keychainAccessible: SecureStore.AFTER_FIRST_UNLOCK,
      });
    }
  } finally {
    finishSessionChange();
  }
  notifyTokenChange(token);
}

export async function migrateTokenForBackgroundActions(): Promise<void> {
  if (Platform.OS === 'web') return;
  const token = await SecureStore.getItemAsync(TOKEN_KEY);
  if (!token) return;
  // Re-writing the existing value upgrades pre-feature installations whose
  // token was stored with SecureStore's old WHEN_UNLOCKED default.
  await SecureStore.setItemAsync(TOKEN_KEY, token, {
    keychainAccessible: SecureStore.AFTER_FIRST_UNLOCK,
  });
}
export async function clearToken() {
  const finishSessionChange = beginOwnershipSessionChange();
  try {
    const clearStoredToken = async () => {
      try {
        if (Platform.OS === 'web') await AsyncStorage.removeItem(TOKEN_KEY);
        else await SecureStore.deleteItemAsync(TOKEN_KEY);
      } finally {
        notifyTokenChange(null);
      }
    };
    if (Platform.OS === 'android') {
      // Invalidate/interrupt before waiting on either secure or ordinary storage.
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const engine = require('./locationEngine') as typeof import('./locationEngine');
      await Promise.all([engine.stop('signout', 'clear_session_token'), clearStoredToken()]);
    } else {
      await clearStoredToken();
    }
  } finally {
    finishSessionChange();
  }
}

export const api = axios.create({
  baseURL: `${BASE}/api`,
  // 45s — generous on purpose. The OTP backend now returns in ~250ms
  // (SMTP is fire-and-forget in BackgroundTasks), but we leave a wide
  // margin to absorb mobile carrier latency spikes that previously
  // surfaced as the "Could not send code" alert.
  timeout: 45000,
});

/**
 * Mark authenticated foreground API activity as device presence.  This is
 * deliberately synchronous and side-effect free: the request interceptor must
 * never create a second request (or recurse through axios) merely to report
 * presence.
 */
export function addForegroundPresenceHeader<T extends { headers?: any }>(
  config: T,
  token: string | null,
  appState: string | null = AppState?.currentState ?? null,
): T {
  if (!token || appState !== 'active') return config;
  config.headers = config.headers ?? {};
  config.headers['X-Kinnship-Presence-Source'] =
    config.headers['X-Kinnship-Presence-Source'] ?? 'foreground-api';
  return config;
}

api.interceptors.request.use(async (config) => {
  const stages = startStartupApiTiming(String(config.url));
  if (stages) startupStages.set(config, stages);
  if (startupEndpoints.has(String(config.url))) {
    measuredRequests.set(config, { at: Date.now(), endpoint: String(config.url) });
    markStartupMilestone('api_request_started', { endpoint: String(config.url) });
  }
  let token: string | null;
  stages?.tokenStarted();
  try {
    token = await getToken();
    stages?.tokenReady();
  } catch (error) {
    stages?.finish('token_failed');
    throw error;
  }
  if (stages || requestOriginAvailable()) {
    // Evidence extension is absent in Build 70: no header is added there.
    // Correlation is observational; no retry, dispatch, cache or timeout changes.
    if (stages?.traceId) config.headers.set('X-Kinnship-Startup-Trace', stages.traceId);
    // Timestamp Axios adapter invocation/settlement without changing the
    // adapter, its config, or the response/error it produces. This interval
    // still includes native queuing, transport, server and JS callback delivery.
    const originalAdapter = config.adapter ?? api.defaults.adapter;
    const diagnostic = config.requestOrigin ?? operationOrigin(
      String(config.url) === '/auth/me' ? 'foreground-auth'
        : String(config.url).includes('/battery') ? 'foreground-battery'
          : String(config.url).startsWith('/billing') ? 'billing'
            : String(config.url).includes('medication') ? 'medication'
              : String(config.url).includes('check') ? 'check-in' : 'foreground-api',
    );
    config.adapter = adapterConfig => {
      stages?.adapterStarted();
      let result: ReturnType<ReturnType<typeof getAdapter>>;
      try {
        // Resolve at Axios's original dispatch boundary, after its transforms.
        const adapter = resolveAdapter(originalAdapter, adapterConfig);
        result = withRequestOrigin(diagnostic, () => adapter(adapterConfig));
      } catch (error) { stages?.adapterSettled(); throw error; }
      if (!stages) return result;
      return result.then(
        value => { stages?.adapterSettled(); return value; },
        error => { stages?.adapterSettled(); throw error; },
      );
    };
  }
  if (token) {
    config.headers = config.headers ?? {};
    config.headers.Authorization = `Bearer ${token}`;
    addForegroundPresenceHeader(config, token);
  } else if (config.headers) {
    // Explicit telemetry callers always have their own JWT gate.  Remove a
    // caller-supplied presence marker here too if that gate has not yielded a
    // token, so unauthenticated requests never report device presence.
    delete config.headers['X-Kinnship-Presence-Source'];
  }
  return config;
});

// ----- ROBUST AUTH-ENDPOINT RETRY (v6.11.4) -----
//
// Why this exists, in plain English:
//   For a week we kept hitting intermittent "Could not send code"
//   alerts. The root causes turned out to be:
//     1. The backend ran with uvicorn `--reload` enabled, so every
//        code edit triggered a 2-5s restart window where requests
//        got connection-refused. (Fixed in supervisor config now.)
//     2. SMTP was awaited inside the request handler, so Gmail
//        latency spikes blew past axios's 20s timeout. (Fixed by
//        moving SMTP to FastAPI BackgroundTasks.)
//     3. Carrier-side TCP blips that nobody can fix from a server.
//
//   This retry helper neutralizes case #3 (and provides belt-and-
//   suspenders coverage for any future #1/#2-style regressions).
//
// Policy:
//   • Only retries the explicitly listed auth endpoints (OTP send /
//     verify). NEVER retries on a 4xx — the user typed the wrong
//     code, no point hammering the server.
//   • Retries on: 0/no-response, 5xx, ECONNABORTED (timeout), or
//     network errors. Up to 3 attempts total with 600ms / 1500ms
//     backoff.
//   • Returns the eventual success response, OR the LAST error
//     unchanged (so existing error-handling code is unaffected).
const RETRY_PATHS = [
  '/auth/request-otp',
  '/auth/resend-otp',
  '/auth/verify-otp',
];

const RETRY_BACKOFFS_MS = [600, 1500]; // 2 retries → 3 total attempts

function _shouldRetry(error: any): boolean {
  if (!error) return false;
  const status = error?.response?.status;
  // 404 special-case: on the explicitly-allowlisted auth paths we KNOW
  // the endpoint exists on the backend (we've shipped a build that
  // depends on it). A 404 there is almost always the Kubernetes
  // ingress responding while the upstream backend pod is briefly
  // unreachable (during a restart, container swap, or proxy refresh).
  // Treat it like a transient outage — retry. Worst case: we retry
  // against a still-down backend and still surface the error after
  // the backoff window.
  //
  // We DO still skip retry on 4xx for /verify-otp (wrong code is a
  // genuine 400, the user shouldn't keep hammering). Only 5xx /
  // network / timeout / 404 trigger retries elsewhere.
  if (status === 404) return true;
  if (status && status >= 400 && status < 500) return false; // other 4xx = don't retry
  // No response (network failure), timeout, or 5xx → retry
  return true;
}

api.interceptors.response.use(
  async (res) => {
    const stages = startupStages.get(res.config);
    stages?.responseEntered();
    try {
      // Rolling-refresh hook — see comment block on the backend
      // /auth/me endpoint for the full backstory.
      const headerTok =
        res.headers?.['x-refresh-token'] ||
        (res.headers as any)?.['X-Refresh-Token'];
      const bodyTok =
        (res.data && typeof res.data === 'object' && (res.data as any).refreshed_token) ||
        null;
      const fresh = headerTok || bodyTok;
      if (fresh && typeof fresh === 'string' && fresh.length > 20) {
        stages?.persistenceStarted();
        try {
          await saveToken(fresh);
          stages?.persistenceEnded(false);
        } catch (error) {
          stages?.persistenceEnded(true);
          throw error;
        }
      }
    } catch (_e) {}
    stages?.finish('completed', res.status);
    const timing = measuredRequests.get(res.config);
    if (timing) markStartupMilestone('api_request_completed',
      { endpoint: timing.endpoint, durationMs: Date.now() - timing.at, status: res.status });
    return res;
  },
  async (error) => {
    if (error.config) startupStages.get(error.config)?.finish('failed', error.response?.status ?? null);
    const timing = error.config && measuredRequests.get(error.config);
    if (timing) markStartupMilestone('api_request_failed',
      { endpoint: timing.endpoint, durationMs: Date.now() - timing.at, status: error.response?.status ?? 0 });
    const cfg = error?.config;
    if (!cfg) return Promise.reject(error);
    const url = String(cfg.url || '');
    const onRetryPath = RETRY_PATHS.some((p) => url.includes(p));
    if (!onRetryPath) return Promise.reject(error);

    cfg.__retryCount = cfg.__retryCount || 0;
    if (cfg.__retryCount >= RETRY_BACKOFFS_MS.length) {
      return Promise.reject(error);
    }
    if (!_shouldRetry(error)) {
      return Promise.reject(error);
    }

    const delay = RETRY_BACKOFFS_MS[cfg.__retryCount];
    cfg.__retryCount += 1;
    await new Promise((r) => setTimeout(r, delay));
    return api.request(cfg);
  },
);

export type User = {
  id: string;
  email: string;
  full_name: string;
  timezone?: string;
  family_group_id?: string | null;
  family_group_role?: 'owner' | 'member' | null;
};

export type Member = {
  location_consent_generation?: number;
  id: string;
  user_id?: string | null;
  name: string;
  age: number;
  phone: string;
  gender: string;
  role: 'family' | 'senior';
  status: 'healthy' | 'warning' | 'critical';
  last_seen: string;
  /** Capture time atomically associated with the displayed coordinates. */
  coordinate_captured_at?: string | null;
  /** Latest authenticated activity reported by this member's device. */
  device_presence_at?: string | null;
  location_name?: string;
  latitude?: number;
  longitude?: number;
  avatar_url?: string;
  daily_checkin_time?: string | null;
  checkin_interval_hours?: number | null;
  checkin_interval_started_at?: string | null;
  emergency_contact_phone?: string | null;
  emergency_contact_name?: string | null;
  // Build #56/57 — Privacy: mirrored from the user's location_sharing
  // preference so family clients render a "🔒 Location sharing off"
  // state directly from the /members payload.  Defaults true on legacy
  // docs that never had the field (server-side).
  location_sharing_enabled?: boolean;
  /** Confirmed phone Location Services state from device provider telemetry. */
  location_services_enabled?: boolean | null;
  // Build 64 — SDK movement state from the Transistor upload payload.
  // True when the SDK was in MOVING mode at last upload time.
  // Drives movement-aware freshness thresholds in TrackingStatusPill.
  // Null for member rows created before this field was introduced.
  is_moving?: boolean | null;
  // Build XX — Battery telemetry from the monitored device.
  // 0.0–1.0 (expo-battery getBatteryLevelAsync), null = not yet reported.
  battery_level?: number | null;
  // True when the device is plugged in or the battery is full.
  is_charging?: boolean | null;
  // UTC ISO-8601 timestamp of the most recent successful battery reading.
  // Null for member docs written before battery sync was introduced.
  battery_updated_at?: string | null;
  /** Diagnostic-only trace for the latest accepted map-coordinate write. */
  location_pipeline?: import('./pipelineSnapshot').LocationPipelineTrace | null;
};

export type Alert = {
  id: string;
  member_id: string;
  member_name: string;
  type: 'missed_checkin' | 'low_battery' | 'low_battery_warning' | 'medication' | 'medication_refill' | 'routine' | 'sos';
  battery_stage?: 'low' | 'critical' | null;
  severity: 'critical' | 'warning' | 'info';
  title: string;
  message: string;
  latitude?: number;
  longitude?: number;
  emergency_location?: {
    incident_id: string;
    family_group_id: string;
    member_id: string;
    user_id: string;
    consent_generation: number;
    latitude: number;
    longitude: number;
    captured_at: string;
  } | null;
  has_saved_emergency_location?: boolean;
  acknowledged: boolean;
  // Build 28 — Phone number of the alert's member, included so the alerts
  // list can render a direct "Call" button without a second member fetch.
  member_phone?: string | null;
  // Build 50 — Explicit resolve fields for SOS incident-screen workflow.
  resolved?: boolean;
  resolved_at?: string | null;
  resolved_by_user_id?: string | null;
  resolved_by_name?: string | null;
  created_at: string;
};

export type TimeSlot = { time: string; label?: string | null };

export type Reminder = {
  id: string;
  member_id: string;
  member_name: string;
  category: 'medication' | 'routine';
  title: string;
  dosage?: string | null;
  times: TimeSlot[];
  time: string;
  status: 'pending' | 'taken' | 'missed';
  taken: boolean;
  last_marked_at?: string | null;
  last_marked_date?: string | null;
  action_occurrence?: {
    member_id: string; slot_time: string; local_date: string; occurrence_id: string;
  } | null;
  // Refill tracking (medication only)
  days_supply?: number | null;
  refill_reminder_days?: number | null;
  last_refill_at?: string | null;
  run_out_at?: string | null;
  // Date-based refill reminders (medication only, opt-in)
  refill_enabled?: boolean;
  next_refill_date?: string | null;
  notify_caregivers_on_refill?: boolean;
  refill_cycle_id?: number;
  last_refilled_at?: string | null;
};

export async function markMedicationRefilled(
  reminderId: string,
  nextRefillDate: string,
): Promise<Reminder> {
  const r = await api.post(`/reminders/${encodeURIComponent(reminderId)}/refill`, {
    next_refill_date: nextRefillDate,
  });
  return r.data;
}

export type CheckIn = {
  id: string;
  owner_id: string;
  family_group_id?: string | null;
  member_id: string;
  member_name: string;
  location_name?: string | null;
  latitude?: number | null;
  longitude?: number | null;
  confirmed_by?: string | null;
  source?: string | null;
  created_at: string;
};

export type CheckinRequest = {
  id: string;
  family_group_id: string;
  requester_id: string;
  requester_name: string;
  member_id: string;
  member_name: string;
  status: 'pending' | 'responded' | 'need_help';
  created_at: string;
  responded_at?: string | null;
};

export async function sendCheckinRequest(memberId: string): Promise<{ ok: boolean; request_id: string }> {
  const r = await api.post(`/checkin-requests/${memberId}`);
  return r.data;
}

export async function respondToCheckinRequest(
  requestId: string,
  payload: { member_id: string; latitude?: number; longitude?: number; location_name?: string }
): Promise<CheckIn> {
  const r = await api.post(`/checkin-requests/${requestId}/respond`, payload);
  return r.data;
}

export async function listCheckinRequestsForMember(memberId: string): Promise<CheckinRequest[]> {
  const r = await api.get(`/checkin-requests/member/${memberId}`);
  return r.data;
}

export async function listCheckinsForMember(memberId: string): Promise<CheckIn[]> {
  const r = await api.get(`/checkins/member/${memberId}`);
  return r.data;
}

export type MemberSummary = {
  member_id: string;
  name: string;
  role: 'family' | 'senior';
  status: 'healthy' | 'warning' | 'critical';
  medication_total: number;
  medication_taken: number;
  medication_missed: number;
  routine_total: number;
  routine_done: number;
  checked_in_today: boolean;
  last_checkin_time?: string | null;
  daily_checkin_time?: string | null;
  emergency_contact_phone?: string | null;
  weekly_compliance_percent?: number | null;
  weekly_logged?: number;
};

export type MissedMedicationDetail = {
  alert_id: string;
  member_id: string;
  member_name: string;
  reminder_id?: string | null;
  medication_name?: string | null;
  dosage?: string | null;
  scheduled_time?: string | null;
  missed_at?: string | null;
  missed_local_date?: string | null;
  description?: string | null;
};

export type DashboardSummary = {
  members: MemberSummary[];
  timezone: string;
  missed_medications: number;
  missed_medication_details: MissedMedicationDetail[];
};

export type PaidPlan = {
  interval: 'month' | 'year';
  label: string;
  amount_cents: number;
  currency: string;
  product_name: string;
  is_recommended: boolean;
  savings_cents: number;
};

export type BillingStatus = {
  silver_gold?: import('./tierBilling').TierBillingStatus;
  google_billing?: {
    purchases_enabled: boolean;
    reconciliation_enabled?: boolean;
    emergency_access_disabled?: boolean;
  };
  billing_provider?: 'stripe' | 'google_play' | null;
  billing_providers?: ('stripe' | 'google_play')[];
  is_billing_owner?: boolean;
  application_access_only?: boolean;
  application_access_stage?: string | null;
  plan: 'free' | 'family_plan';
  plan_label?: string | null;
  status?: string | null;
  interval?: 'month' | 'year' | null;
  member_limit: number | null; // null when unlimited (paid)
  member_count: number;
  members_remaining: number | null;
  current_period_end?: string | null;
  cancel_at_period_end?: boolean;
  stripe_customer_id?: string | null;
  manage_url?: string | null;
  paid_plan: {
    amount_cents: number;
    currency: string;
    interval: string;
    product_name: string;
  } | null;
  paid_plans: PaidPlan[];
  annual_savings_cents: number;
};

export async function getBillingStatus(requestOrigin?: RequestOrigin): Promise<BillingStatus> {
  const r = await api.get('/billing/status', requestOrigin ? { requestOrigin } : undefined);
  return r.data;
}

export async function cancelSubscription(): Promise<{
  cancelled: boolean;
  immediate?: boolean;
  current_period_end?: string | null;
  billing_status: BillingStatus;
}> {
  const r = await api.post('/billing/cancel');
  return r.data;
}

export async function resumeSubscription(): Promise<{
  resumed: boolean;
  billing_status: BillingStatus;
}> {
  const r = await api.post('/billing/resume');
  return r.data;
}

export async function createCheckoutSession(
  returnUrl?: string,
  interval: 'month' | 'year' = 'month',
): Promise<{
  checkout_url: string;
  session_id: string;
  interval: 'month' | 'year';
  publishable_key: string | null;
}> {
  const successUrl = returnUrl ? `${returnUrl}?status=success` : undefined;
  const cancelUrl = returnUrl ? `${returnUrl}?status=cancel` : undefined;
  const r = await api.post('/billing/checkout-session', {
    success_url: successUrl,
    cancel_url: cancelUrl,
    interval,
  });
  return r.data;
}

export type PaywallError = {
  paywall: true;
  code: string;
  message: string;
  current?: number;
  limit?: number;
};

export function isPaywall(err: any): PaywallError | null {
  const data = err?.response?.data?.detail;
  if (data && typeof data === 'object' && data.paywall === true) {
    return data as PaywallError;
  }
  return null;
}

// ========== Family Group ==========
export type FamilyGroup = {
  id: string;
  name: string;
  owner_user_id: string;
  invite_code: string;
  created_at?: string;
};

export type FamilyGroupMember = {
  user_id: string;
  full_name: string;
  email: string;
  role: 'owner' | 'member';
  joined_at?: string;
};

export type FamilyGroupResponse = {
  group: FamilyGroup;
  members: FamilyGroupMember[];
  my_role: 'owner' | 'member';
  member_count: number;
};

export async function getFamilyGroup(): Promise<FamilyGroupResponse> {
  const r = await api.get('/family-group');
  return r.data;
}

export async function renameFamilyGroup(name: string): Promise<{ ok: boolean; group: FamilyGroup }> {
  const r = await api.put('/family-group', { name });
  return r.data;
}

export async function regenerateInviteCode(): Promise<{ ok: boolean; invite_code: string; group: FamilyGroup }> {
  const r = await api.post('/family-group/regenerate-code');
  return r.data;
}

export async function joinFamilyGroup(invite_code: string): Promise<{ ok: boolean; group: FamilyGroup; already_member?: boolean }> {
  const r = await api.post('/family-group/join', { invite_code });
  return r.data;
}

export async function leaveFamilyGroup(): Promise<{ ok: boolean; new_group: FamilyGroup }> {
  const r = await api.post('/family-group/leave');
  return r.data;
}

export async function removeFamilyMember(user_id: string): Promise<{ ok: boolean; removed_user_id: string }> {
  const r = await api.post('/family-group/remove-member', { user_id });
  return r.data;
}

// ---------- Email invitations (per-recipient INV-XXXXXX tokens) ----------

export type FamilyInvite = {
  id: string;
  token: string;
  invitee_name: string;
  invitee_email: string;
  inviter_name: string;
  relationship?: string | null;
  role?: 'senior' | 'family' | null;
  status: 'pending' | 'accepted' | 'expired' | 'revoked';
  created_at?: string;
  expires_at?: string;
  accepted_at?: string | null;
  accepted_by_user_id?: string | null;
};

export async function sendFamilyInvite(payload: {
  name: string;
  email: string;
  relationship?: string;
  role?: 'senior' | 'family';
}): Promise<{ ok: boolean; delivered: boolean; invite: FamilyInvite }> {
  const r = await api.post('/family-group/invite', payload);
  return r.data;
}

export async function listFamilyInvites(): Promise<{ invites: FamilyInvite[]; count: number }> {
  const r = await api.get('/family-group/invites');
  return r.data;
}

export async function revokeFamilyInvite(id: string): Promise<{ ok: boolean; status: string }> {
  const r = await api.delete(`/family-group/invites/${id}`);
  return r.data;
}

export async function resendFamilyInvite(id: string) {
  const r = await api.post(`/family-group/invites/${encodeURIComponent(id)}/resend`);
  return r.data;
}

// ============================================================
// Appointment Reminders MVP
// ============================================================

export type AppointmentReminderItem = {
  id: string;
  appointment_id: string;
  revision: number;
  advance_minutes: number;
  fire_at_utc: string | null;
  status: 'pending' | 'sent' | 'acknowledged' | 'suppressed';
  sent_at?: string | null;
  acknowledged_at?: string | null;
  acknowledged_by_user_id?: string | null;
  is_escalation_target: boolean;
  escalation_at_utc?: string | null;
  escalated_at?: string | null;
};

export type Appointment = {
  id: string;
  family_group_id: string;
  member_id: string;
  created_by_user_id?: string | null;
  title: string;
  starts_at_utc: string;
  timezone: string;
  local_date: string; // YYYY-MM-DD
  local_time: string; // HH:MM (24-hour)
  provider_name?: string | null;
  location_address?: string | null;
  notes?: string | null;
  advance_minutes: number[];
  notify_caregivers: boolean;
  escalate_if_unacked: boolean;
  escalation_delay_minutes: number;
  status: 'scheduled' | 'completed' | 'canceled';
  revision: number;
  completed_at?: string | null;
  canceled_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  reminders: AppointmentReminderItem[];
};

export type UpcomingAppointmentSummary = {
  id: string;
  member_id: string;
  title: string;
  starts_at_utc: string;
  local_date: string;
  local_time: string;
  timezone: string;
  provider_name?: string | null;
};

export type AppointmentCreatePayload = {
  title: string;
  local_date: string;
  local_time: string;
  timezone?: string;
  provider_name?: string | null;
  location_address?: string | null;
  notes?: string | null;
  advance_minutes?: number[];
  notify_caregivers?: boolean;
  escalate_if_unacked?: boolean;
  escalation_delay_minutes?: number;
};

export async function listMemberAppointments(memberId: string): Promise<{
  upcoming: Appointment[];
  history: Appointment[];
  server_time: string;
}> {
  const r = await api.get(`/members/${encodeURIComponent(memberId)}/appointments`);
  return r.data;
}

export async function getUpcomingAppointmentsSummary(): Promise<{
  by_member: Record<string, UpcomingAppointmentSummary>;
  server_time: string;
}> {
  const r = await api.get('/appointments/upcoming-summary');
  return r.data;
}

export async function getAppointment(appointmentId: string): Promise<Appointment> {
  const r = await api.get(`/appointments/${encodeURIComponent(appointmentId)}`);
  return r.data;
}

export async function createAppointment(
  memberId: string,
  payload: AppointmentCreatePayload,
): Promise<Appointment> {
  const r = await api.post(`/members/${encodeURIComponent(memberId)}/appointments`, payload);
  return r.data;
}

export async function updateAppointment(
  appointmentId: string,
  payload: Partial<AppointmentCreatePayload>,
): Promise<Appointment> {
  const r = await api.patch(`/appointments/${encodeURIComponent(appointmentId)}`, payload);
  return r.data;
}

export async function acknowledgeAppointmentReminder(
  appointmentId: string,
  reminderId?: string,
): Promise<Appointment> {
  const r = await api.post(
    `/appointments/${encodeURIComponent(appointmentId)}/acknowledge`,
    reminderId ? { reminder_id: reminderId } : {},
  );
  return r.data;
}

export async function completeAppointment(appointmentId: string): Promise<Appointment> {
  const r = await api.post(`/appointments/${encodeURIComponent(appointmentId)}/complete`);
  return r.data;
}

export async function cancelAppointment(appointmentId: string): Promise<Appointment> {
  const r = await api.post(`/appointments/${encodeURIComponent(appointmentId)}/cancel`);
  return r.data;
}

export async function deleteAppointment(appointmentId: string): Promise<{ deleted: boolean; id: string }> {
  const r = await api.delete(`/appointments/${encodeURIComponent(appointmentId)}`);
  return r.data;
}
