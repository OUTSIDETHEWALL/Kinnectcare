/**
 * Kinnship Location Engine (v1.2.0+).
 *
 * Architectural envelope wrapping `react-native-background-geolocation`
 * (Transistor SDK).  Every Kinnship screen / service that needs
 * background location reliability calls into THIS module, not the
 * library directly.
 *
 * v1.2.0 scope:
 *   • `start()` — ready + start the SDK with our recommended config.
 *   • `stop()` — clean shutdown.
 *   • `getState()` — sync read of current engine state for diagnostics.
 *   • `setAuthToken()` — updates the JWT used by the SDK's native HTTP
 *     transport when posting locations to our backend.
 *   • Per-user backend URL injection so we POST to
 *     `PUT /api/members/{member_id}/location` on Railway.
 *
 * v1.2.1 — Diagnostic instrumentation (build 41).
 *
 *   1. Named try/catch on every SDK call.
 *   2. Explicit requestPermission() before start().
 *   3. Persistent ring buffer (30 entries, AsyncStorage).
 *   4. SDK event subscriptions feeding the ring buffer.
 *
 * v1.2.2 — Headless heartbeat (build 42).
 *
 * Build 41 confirmed the engine starts cleanly (`started_ok`,
 * permission ALWAYS) but produced ZERO `sdk_onLocation` /
 * `sdk_onHeartbeat` / `sdk_onHttp` events once the device backgrounded
 * and went stationary.  Root cause: when Android moves Kinnship to the
 * background, the React Native JS runtime is frozen — the native
 * Transistor service stays alive, but the JS callbacks (lib.onLocation,
 * lib.onHeartbeat, ...) can't fire to request a fresh GPS fix or log
 * events.  Without a JS handler to call getCurrentPosition() on each
 * heartbeat, the SDK's motion-detection design suppresses GPS while
 * stationary → no fixes → no uploads → stale location.
 *
 * Build 42 adds the OFFICIAL Transistor fix:
 *
 *   1. Module-load `BackgroundGeolocation.registerHeadlessTask(...)`:
 *      A NATIVE-CONTEXT JS task that Android instantiates on a fresh
 *      tiny JS engine when the SDK fires a heartbeat (or location /
 *      motionchange / http) event AND the main app's JS runtime is
 *      frozen/dead.  Inside the headless task we call
 *      `getCurrentPosition({ samples: 1, persist: true })` — forces a
 *      single GPS sample and queues it through the SDK's native HTTP
 *      transport using the URL+headers+JWT we already configured.
 *
 *   2. Same handler via `lib.onHeartbeat(...)` for the JS-alive case
 *      (app foregrounded).  Idempotent — both layers do the same
 *      `getCurrentPosition` call.
 *
 *   3. Explicit `notification.id: 1` on the foreground-service config
 *      to prevent any chance of multiple notification slots if
 *      setConfig() ever runs concurrently with engine start.
 *
 * Net effect: every 60 seconds while stationary, regardless of JS
 * runtime state, the device wakes briefly, gets a fix, uploads it,
 * and goes back to sleep.  Family dashboard stays fresh; battery
 * cost is roughly identical to the previous foreground polling
 * because the SDK gates GPS acquisition tightly (single sample, no
 * keep-alive).
 */
import { Platform, AppState } from 'react-native';
import { headlessTaskLifetime } from './headlessTaskLifetime';
import { recordEvidence } from './evidenceTrace';
import { operationOrigin, originEvent, originPhase, withRequestOrigin } from './requestOrigin';
import { deepStage } from './deepAsyncTrace';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { nextSeq } from './diagSeq';
import { backgroundHttp } from './backgroundHttp';
import { DIAG_BUFFER_SIZES, pruneBuffer } from './diagBufferConfig';
import { readPermissionSnapshot } from './permissionCoordinator';
import {
  authorizeTrackingIntent, revokeTrackingIntent, trackingIntentEpoch,
  recoverUnexpectedlyDisabledTracking,
  trackingIsRevoked, trackingPolicyStamp, authorizeRevokedBatteryTransport, verifyWakeOwnership,
  migrateLegacyTrackingIntent, evaluateWakeAuthorization,
  revokeTrackingIntentIfCurrent,
  BACKGROUND_PERMISSION_RATIONALE,
  getVerifiedConsentGeneration,
} from './androidTrackingRecovery';
import { startClearingStuckStart } from './trackingRepair';
import type { AuthorizedBatteryTransport, RevocationReason } from './androidTrackingRecovery';
import { fenceNativeSdk, interruptNativeTracking } from './androidNativeShutdown';
import { recordTrackingEvidence, observeTrackingMovement,
  completeNativeTrackingShutdown, recordTrackingRecoveryFailure, readTrackingAuthority,
  describeOperationalRecovery, observeNativeEnabledState, withTrackingConfiguration, armNativeMotionRecovery,
  withConfirmedTrackingShutdown, maintainNativeMotionRecovery } from './trackingReliability';
import type { TrackingAuthority, GPSAcquisitionPurpose } from './trackingReliability';
import { acquireAndUploadAndroidPosition, GUARDED_POSITION_MARKER } from './androidLocationAcquisition';
import { appendEngineEvidence, readEngineEvidence, clearEngineEvidence } from './engineEvidenceJournal';
import { verifiedDelivery } from './verifiedDelivery';
import { markStartupMilestone } from './startupDiagnostics';

async function observeNativeCapture(location: any, headless = false): Promise<void> {
  const captureId = location?.uuid;
  const capturedAt = Date.parse(location?.timestamp);
  const authority = readTrackingAuthority();
  if (!authority || authority.revoked || typeof captureId !== 'string'
    || !Number.isFinite(capturedAt) || Math.abs(Date.now() - capturedAt) > 5000) return;
  const history = await readEngineEvidence();
  const boundary = [...history].reverse().find(e => e.at <= capturedAt
    && (e.event === 'app_backgrounded' || e.event === 'app_foregrounded'));
  const current = readTrackingAuthority();
  if (current?.revoked || current?.owner !== authority.owner || current?.generation !== authority.generation) return;
  await logEvent('native_capture_observed', { captureId, capturedAt,
    owner: authority.owner, generation: authority.generation,
    consentGeneration: location?.extras?.consent_generation ?? 0,
    origin: (headless || AppState.currentState === 'background')
      && boundary?.event === 'app_backgrounded' ? 'background' : 'foreground' });
}
import {
  LOCATION_UPLOAD_SUCCESS_KEY,
  getLocationUploadSuccessTs,
  recordLocationUploadSuccess,
} from './locationUploadSuccess';

// Lazy require so this module is safe to import on web (where the
// native module is absent).
let BGGeo: any = null;
function bgGeo(): any | null {
  if (Platform.OS === 'web') return null;
  if (BGGeo) return BGGeo;
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports, @typescript-eslint/no-var-requires
    BGGeo = require('react-native-background-geolocation').default;
  } catch (e: any) {
    BGGeo = null;
    // Log this — if the native module fails to load on Android, we
    // need to know immediately.  The error is rarely fatal but it's
    // ALWAYS the root cause when "the engine doesn't work".
    void logEvent('require_failed', { error: String(e?.message || e) });
  }
  return BGGeo;
}

// ============================================================
//  Pipeline Timestamp Tracking (Task #21 — root cause investigation)
// ============================================================
//
// One AsyncStorage key per pipeline stage.  Written fire-and-forget at each
// callback site so Charles can read the most-recent timestamp for every stage
// from Diagnostics without scanning the full ring buffer.
//
// The goal is to answer: "Which stage went silent while earlier stages were
// still active?"  If motion callbacks are fresh but HTTP uploads are 2 hours
// old, the fault is between motion detection and the upload — not in the
// foreground service or the GPS.
//
// Keys are intentionally short (written on every callback tick).
const PTS_PREFIX = 'kc_pts_';
const PTS_KEYS = {
  motion:             `${PTS_PREFIX}motion`,    // onMotionChange
  activity:           `${PTS_PREFIX}activity`,  // onActivityChange
  location:           `${PTS_PREFIX}loc`,       // onLocation (success path)
  heartbeat_js:       `${PTS_PREFIX}hb_js`,     // onHeartbeat (JS runtime alive)
  headless_invoked:   `${PTS_PREFIX}hl_inv`,    // HeadlessTask — any event
  headless_heartbeat: `${PTS_PREFIX}hl_hb`,     // HeadlessTask — heartbeat ok
  headless_battery:   `${PTS_PREFIX}hl_bat`,    // HeadlessTask — battery PATCH sent
  http_attempt:       `${PTS_PREFIX}http_att`,  // onHttp — any call
  http_success:       LOCATION_UPLOAD_SUCCESS_KEY, // any server-accepted location upload
  listeners_attached: `${PTS_PREFIX}attached`,  // attachSdkListeners completed
} as const;

type PtsKey = keyof typeof PTS_KEYS;

// These counters are intentionally separate from the pipeline timestamps.
// Timestamps answer "when did this stage last fire?"; counters answer "how
// many uploads have succeeded or failed over the lifetime of this install?"
// They must not be part of the engine ring buffer because Clear engine log
// is expected to leave this history intact.
const HTTP_OK_COUNT_KEY = 'kc_pts_http_ok_count';
const HTTP_FAIL_COUNT_KEY = 'kc_pts_http_fail';

export type PersistentHttpUploadStats = {
  attempted: number;
  ok: number;
  fail: number;
};

let httpCounterWriteQueue: Promise<void> = Promise.resolve();

/**
 * Increment one persistent HTTP upload counter.
 *
 * AsyncStorage has no atomic increment operation. Serializing writes within
 * this JS runtime prevents two foreground callbacks from dropping a count.
 * Headless invocations have their own runtime, but the SDK delivers those
 * events one at a time in practice.
 */
function incrementHttpCounter(key: string): Promise<void> {
  httpCounterWriteQueue = httpCounterWriteQueue
    .then(async () => {
      try {
        const raw = await AsyncStorage.getItem(key);
        const current = raw ? Number(raw) : 0;
        const next = Number.isFinite(current) && current >= 0 ? current + 1 : 1;
        await AsyncStorage.setItem(key, String(next));
      } catch {
        // Diagnostics must never interfere with location uploads.
      }
    })
    .catch(() => {
      // Keep the queue usable after an unexpected promise failure.
    });
  return httpCounterWriteQueue;
}

/** Read the durable upload counts. Safe to call from the Diagnostics screen. */
export async function getPersistentHttpUploadStats(): Promise<PersistentHttpUploadStats> {
  const [okRaw, failRaw] = await Promise.all([
    AsyncStorage.getItem(HTTP_OK_COUNT_KEY).catch(() => null),
    AsyncStorage.getItem(HTTP_FAIL_COUNT_KEY).catch(() => null),
  ]);
  const ok = Number(okRaw);
  const fail = Number(failRaw);
  const safeOk = Number.isFinite(ok) && ok >= 0 ? ok : 0;
  const safeFail = Number.isFinite(fail) && fail >= 0 ? fail : 0;
  return { attempted: safeOk + safeFail, ok: safeOk, fail: safeFail };
}

/** Write current epoch ms for one pipeline stage.  Fire-and-forget — never throws. */
function recordPipelineTs(stage: PtsKey): void {
  AsyncStorage.setItem(PTS_KEYS[stage], String(Date.now())).catch(() => {});
}

/** Per-stage timestamps keyed by stage name.  null = this stage has never fired. */
export type PipelineTimestamps = { [K in PtsKey]: number | null };

/** Read just the last-successful HTTP upload timestamp from its dedicated
 *  persistent key.  Faster than reading all pipeline timestamps when only
 *  the upload health row needs a fallback.
 *
 *  Returns the epoch-ms of the last confirmed 200/201 upload, or null if
 *  no successful upload has been recorded on this device yet.
 *
 *  This key is written by BOTH the foreground onHttp handler and the
 *  headless HTTP event handler, so it stays current regardless of whether
 *  the main JS runtime was alive at upload time.
 */
export async function getLastHttpSuccessTs(): Promise<number | null> {
  return getLocationUploadSuccessTs();
}

/** Read all pipeline timestamps from AsyncStorage.  Safe to call from anywhere. */
export async function getPipelineTimestamps(): Promise<PipelineTimestamps> {
  const pairs = await Promise.all(
    (Object.entries(PTS_KEYS) as [PtsKey, string][]).map(async ([stage, key]) => {
      if (stage === 'http_success') {
        return [stage, await getLocationUploadSuccessTs()] as [PtsKey, number | null];
      }
      try {
        const raw = await AsyncStorage.getItem(key);
        return [stage, raw ? Number(raw) : null] as [PtsKey, number | null];
      } catch {
        return [stage, null] as [PtsKey, number | null];
      }
    }),
  );
  return Object.fromEntries(pairs) as PipelineTimestamps;
}

/** True if SDK JS listeners have been attached in this runtime instance.
 *  False means the listenersAttached guard was never cleared — if the native
 *  SDK bridge reset without a full JS process restart, callbacks won't fire
 *  and this stays true while the SDK is deaf. */
export function isListenersAttached(): boolean {
  return listenersAttached;
}

// ============================================================
//  Headless task registration (v1.2.2 / build 42)
// ============================================================
//
// MUST be invoked at module-load time, BEFORE any user interaction.
// Android instantiates a fresh native-context JS engine to run this
// task when the SDK fires an event (heartbeat / location / etc.) AND
// the main app's JS runtime is frozen or dead (post-background or
// post-kill).  Without this, JS callbacks via lib.onHeartbeat(...)
// cannot fire while backgrounded and the SDK's stationary-mode
// behavior (no GPS while still) leads to stale locations.
//
// The headless task must be MINIMAL:
//   • Transistor SDK calls + AsyncStorage (via logEvent) + fetch for
//     the explicit battery PATCH (see below) are allowed.  Native
//     module bridges that require a foreground activity context
//     (expo-battery, react-native-permissions, etc.) must NOT be used.
//   • Short-running — call only what is necessary; the headless engine
//     is not subject to a hard Android timeout but should return
//     promptly to avoid blocking the SDK's event queue.
//   • Stateless — the headless JS context doesn't share memory with
//     the main app.  Use SDK config (already persisted natively) to
//     pass URL / JWT / headers.
//
// The official documented contract: on every heartbeat we call
// `getCurrentPosition({ samples: 1, persist: true })`.  This:
//   1. Forces a single fresh GPS sample even though the SDK is in
//      stationary mode.
//   2. Persists the sample to the SDK's SQLite queue with
//      `persist: true`.
//   3. The SDK's native HTTP transport (autoSync: true, url, method,
//      headers, authorization — all set by the main-app start() call
//      and persisted natively) PUTs it to our backend.
//   4. SDK releases GPS and the device returns to sleep.
let headlessRegistered = false;

/**
 * Send a presence-only battery refresh from an SDK heartbeat snapshot.
 *
 * HeartbeatEvent.location is the SDK's last-known location and includes the
 * native battery snapshot without engaging location services. Keeping this
 * PATCH outside getCurrentPosition means presence freshness is not coupled to
 * GPS availability, timeout, or permission state.
 */
async function patchHeadlessHeartbeatPresence(
  lib: any, event: any, transport?: AuthorizedBatteryTransport,
  executionCurrent: () => boolean = () => true,
): Promise<boolean> {
  const heartbeatLocation = event?.params?.location ?? event?.location;
  const battLevel: number | undefined = heartbeatLocation?.battery?.level;
  const battChargingRaw = heartbeatLocation?.battery?.is_charging;
  const battCharging: boolean | null =
    battChargingRaw != null ? Boolean(battChargingRaw) : null;

  if (
    typeof battLevel !== 'number' ||
    !isFinite(battLevel) ||
    battLevel < 0 ||
    battCharging === null
  ) {
    await logEvent('headless_battery_patch_skipped', {
      reason: 'heartbeat_missing_battery_values',
      battLevel: battLevel ?? null,
      battCharging,
    });
    return false;
  }

  try {
    const sdkState = await lib.getState();
    const locationUrl: string = Platform.OS === 'android'
      ? transport ? `${transport.baseUrl}/api/members/${transport.memberId}/location` : ''
      : sdkState?.url ?? '';
    const jwt: string = Platform.OS === 'android' ? transport?.token ?? ''
      : sdkState?.authorization?.accessToken ?? '';
    const memberMatch = locationUrl.match(/\/members\/([^/]+)\/location/);
    const memberId = memberMatch?.[1] ?? '';
    const baseUrl = locationUrl.split('/api/members/')[0] ?? '';
    if (!memberId || !jwt || !baseUrl || !executionCurrent()
      || (transport && !await transport.isCurrent()) || !executionCurrent()) {
      await logEvent('headless_battery_patch_skipped', {
        reason: 'missing_member_id_or_jwt',
        hasMemberId: !!memberId,
        hasJwt: !!jwt,
        hasBaseUrl: !!baseUrl,
      });
      return false;
    }

    const response = await Promise.race([
      withRequestOrigin(operationOrigin('sdk-headless-battery', event?.kcEvidenceWakeId), () => {
        if (!executionCurrent()) throw new Error('headless_task_obsolete');
        return backgroundHttp(`${baseUrl}/api/members/${memberId}/battery`, {
        timeoutMs: 6000,
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${jwt}`,
          'X-Kinnship-Presence-Source': 'battery-task',
        },
        body: JSON.stringify({
          battery_level: battLevel,
          is_charging: battCharging,
          battery_updated_at: new Date().toISOString(),
        }),
        });
      }),
      new Promise<never>((_, reject) =>
        setTimeout(() => reject(new Error('headless-battery-patch-timeout')), 6000),
      ),
    ]);
    if (response.status < 200 || response.status >= 300) {
      throw new Error(`headless-battery-http-${response.status}`);
    }

    recordPipelineTs('headless_battery');
    await logEvent('headless_battery_patch_ok', {
      battLevel,
      battCharging,
      trigger: 'heartbeat-snapshot',
      httpStatus: response.status,
    });
    return true;
  } catch (error: any) {
    await logEvent('headless_battery_patch_error', {
      error: String(error?.message || error),
      trigger: 'heartbeat-snapshot',
    });
    return false;
  }
}

function registerHeadlessTaskOnce(): void {
  if (Platform.OS === 'web') return;
  if (headlessRegistered) return;
  const lib = bgGeo();
  if (!lib) return;

  const HeadlessTask = async (event: any) => {
    const lifetime = Platform.OS === 'android' ? headlessTaskLifetime(event) : null;
    const executionCurrent = () => lifetime?.isCurrent() ?? true;
    try {
      const name = event?.name;
      if (['heartbeat', 'boot', 'terminate', 'motionchange', 'activitychange'].includes(name)) {
        recordEvidence('gps', 'js_wake_received', event?.kcEvidenceWakeId ?? null, { source: name });
      }
      if (name === 'location' && !event?.params?.sample
        && !event?.params?.extras?.[GUARDED_POSITION_MARKER]) {
        await observeNativeCapture(event.params, true);
      }
      if (Platform.OS === 'android' && name === 'enabledchange') {
        const enabled = typeof event.params === 'boolean' ? event.params : event?.params?.enabled;
        if (typeof enabled === 'boolean') observeNativeEnabledState(enabled);
      }
      if (Platform.OS === 'android' && (event?.params?.sample === true
        || event?.params?.extras?.[GUARDED_POSITION_MARKER])) return;
      let authorizedTransport: AuthorizedBatteryTransport | undefined;
      // ── Headless diagnostic entry ─────────────────────────────────
      // This is our only window into the SDK running while the main JS
      // runtime is frozen (post-kill, post-boot, background heartbeat).
      // AsyncStorage IS available in this context — backgroundLocation.ts
      // uses it on every tick.  Each headless invocation starts a fresh
      // JS context, so logBuffer/logBufferLoaded always begin at their
      // defaults; loadLogBuffer() reads from AsyncStorage to pick up the
      // persisted ring buffer before appending.
      //
      // Task #21: record headless invocation timestamp so Diagnostics can
      // show whether the headless task is still firing while JS callbacks
      // have gone silent — this distinguishes "headless alive, JS dead"
      // from "entire background pipeline stopped".
      recordPipelineTs('headless_invoked');
      const entryDiagnostic = event?.kcEvidenceWakeId ? {
        operation: event.kcEvidenceWakeId, wake: event.kcEvidenceWakeId, origin: 'headless-entry',
      } : undefined;
      deepStage(entryDiagnostic, 'headless_log_entered');
      await logEvent('headless_task_invoked', { eventName: name ?? 'unknown' });
      deepStage(entryDiagnostic, 'headless_log_completed');

      if (Platform.OS === 'android' && (name === 'motionchange' || name === 'activitychange')) {
        await logEvent(name === 'motionchange' ? 'sdk_onMotionChange' : 'sdk_onActivityChange', {
          ...(name === 'motionchange' ? { isMoving: event?.params?.isMoving }
            : { activity: event?.params?.activity, confidence: event?.params?.confidence }),
          origin: 'headless',
        });
        if (!executionCurrent()) return;
        // Activity classification is not the SDK's moving/stationary state.
        // In particular, "still" can precede the SDK's stop-timeout transition.
        if (name === 'motionchange' && typeof event?.params?.isMoving === 'boolean') {
          observeTrackingMovement(event.params.isMoving);
        }
      }
      if (Platform.OS === 'android' && ['terminate', 'boot', 'heartbeat', 'motionchange', 'activitychange'].includes(name)) {
        if (!executionCurrent()) {
          await logEvent('headless_task_discarded', { reason: 'native_execution_not_current', eventName: name });
          return;
        }
        const recovery = await recoverWithOperationalReport(
          `sdk-${name}`, executionCurrent, transport => { if (executionCurrent()) authorizedTransport = transport; },
          event?.kcEvidenceWakeId ?? null,
        );
        // A denied/revoked owner must not obtain and upload GPS through the
        // old heartbeat/motion handler merely because a native event arrived.
        if (!executionCurrent() || recovery.authorization !== 'AUTHORIZED'
          || (await lib.getState()).enabled !== true || !executionCurrent()) return;
      }

      if (name === 'heartbeat') {
        // Presence-first: the heartbeat already carries a last-known location
        // with a native battery snapshot. PATCH it before any GPS work so a
        // slow or failed getCurrentPosition cannot suppress device presence.
        const presencePatched = await patchHeadlessHeartbeatPresence(lib, event, authorizedTransport, executionCurrent);

        // Android samples without native persistence, then revalidates and
        // explicitly uploads. iOS retains its existing native transport.
        try {
          if (Platform.OS === 'android' && (!authorizedTransport || !await authorizedTransport.isCurrent())) return;
          const pos = await acquireGuardedPosition(lib, {
            samples: 1,
            acquisitionPurpose: 'watchdog',
            persist: true,
            timeout: 30,
            extras: { source: 'headless-heartbeat',
              ...(event?.kcEvidenceWakeId ? { kc_evidence_wake_id: event.kcEvidenceWakeId } : {}) },
          }, authorizedTransport, executionCurrent);
          recordPipelineTs('headless_heartbeat');
          await logEvent('headless_heartbeat_ok');
          // Compatibility fallback for older SDK heartbeat payloads that omit
          // HeartbeatEvent.location. Newer payloads already patched presence
          // before this GPS request; older payloads retain the previous
          // position-result battery behavior.
          if (!presencePatched) {
            await patchHeadlessHeartbeatPresence(lib, {
              params: { location: pos },
            }, authorizedTransport, executionCurrent);
          }
        } catch (e: any) {
          await logEvent('headless_heartbeat_error', {
            error: String(e?.message || e),
          });
        }

        // Leonidas v1.1 — headless recovery path.
        //
        // If a heartbeat arrived it means the Transistor native service
        // is alive.  However, the engine may be in a disabled state if
        // a previous Leonidas patrol called stop() but could not complete
        // the restart (v1.0 limitation).  Check and recover here while
        // we still have an active headless execution window.
        //
        // In the headless JS context cachedConfig is always null (fresh
        // JS process — no memory shared with the main app).  We call
        // lib.start() with no arguments: the Transistor SDK persists its
        // native config (URL, JWT, headers) across stop/start cycles in
        // its own SQLite store, so a no-arg start() is valid and safe.
        //
        // This does NOT override or conflict with the main app's start()
        // path — if the app subsequently foregrounds and calls start()
        // with a fresh JWT, setConfig() applies the new token on top.
        try {
          const st = await lib.getState();
          if (Platform.OS !== 'android' && st?.enabled === false) {
            await logEvent('headless_engine_disabled_restart_attempted');
            await lib.start();
            await logEvent('headless_engine_disabled_restart_ok');
          }
        } catch (e: any) {
          await logEvent('headless_engine_disabled_restart_error', {
            error: String(e?.message || e),
          });
        }
      }

      if (name === 'http') {
        // ── Headless HTTP upload confirmation ─────────────────────────
        //
        // The Transistor SDK delivers http events to the headless task
        // whenever its native HTTP transport completes a location upload
        // (success or failure) while the main JS runtime is frozen.
        // This is the PRIMARY upload evidence path for users who keep
        // Kinnship entirely in the background.
        //
        // lib.onHttp() inside attachSdkListeners() only fires when the
        // main JS runtime is alive (foreground or just-backgrounded).
        // For background-only users, that listener never fires so the
        // ring buffer stays empty and the Health Check always shows
        // "waiting for first upload" — a false alarm.
        //
        // Writing sdk_onHttp here means the same ring buffer key that
        // computeOverallHealth() and computeHealthItems() already search
        // will now be populated from the headless path as well.
        //
        // The Transistor HeadlessEvent contract (HeadlessEvent.d.ts):
        //   event.name   — event type string (e.g. 'http')
        //   event.params — event-specific payload (HttpEvent: { success, status, responseText })
        //
        // HttpEvent does not carry a `url` field in the SDK's declared interface,
        // so `path` is left empty; success/status/responseText are the key signals.
        const params = event?.params ?? {};
        const success: boolean = !!params?.success;
        const status: number | null = typeof params?.status === 'number' ? params.status : null;
        // Capture a truncated response body for data-integrity confirmation
        // (same 400-char limit used by the foreground onHttp handler).
        let bodyHead: string | null = null;
        try {
          const rt: string | undefined = params?.responseText;
          // Android HTTP events lack the dispatch generation. Treat them as
          // contact only, never as coordinate-publication or recovery proof.
          if (Platform.OS !== 'android' && typeof rt === 'string' && rt.length > 0) {
            bodyHead = rt.length > 400 ? rt.slice(0, 400) + '…' : rt;
          }
        } catch (_e) { /* best-effort */ }

        await logEvent('sdk_onHttp', { success, status, path: '', bodyHead });

        // Explicit named ok/error events alongside sdk_onHttp so the
        // Diagnostics upload-ratio card can count headless successes and
        // failures without decoding the success boolean inside sdk_onHttp.
        // Mirrors the foreground handler's http_upload_success / http_upload_failure.
        if (success) {
          await incrementHttpCounter(HTTP_OK_COUNT_KEY);
        } else {
          await incrementHttpCounter(HTTP_FAIL_COUNT_KEY);
        }
        if (success) {
          await logEvent('headless_http_ok', { status });
        } else {
          await logEvent('headless_http_error', { status, bodyHead });
        }

        // Record every HTTP attempt (success or failure) so Charles can
        // distinguish "upload never tried" from "upload tried and failed"
        // in Diagnostics when the device is backgrounded.  Without this,
        // repeated upload failures leave http_attempt null for background-
        // only users, which is indistinguishable from "SDK never reached
        // the HTTP stage at all."  Mirrors the foreground onHttp handler.
        recordPipelineTs('http_attempt');

        // Persist the last-successful-upload timestamp in its own
        // dedicated AsyncStorage key so it survives ring-buffer eviction.
        // If the 50-entry buffer fills with failure entries, computeHealthItems()
        // can still find evidence that uploads are working by reading this key
        // directly (via getLastHttpSuccessTs / getPipelineTimestamps).
        if (success) {
          await recordLocationUploadSuccess();
          const receipt = verifiedDelivery(params?.responseText, 'background', readTrackingAuthority());
          if (receipt) await logEvent('verified_coordinate_publication', receipt);
        }

        // Upsert into memberStore when the upload succeeded and we have
        // a parseable response body — keeps the local store consistent
        // with the backend without waiting for the next /members poll.
        // AsyncStorage is available in the headless context; memberStore
        // uses it internally, so this is safe to call here.
        if (success && bodyHead !== null) {
          try {
            const fullRt: string | undefined = params?.responseText;
            if (typeof fullRt === 'string' && fullRt.length > 0 && fullRt.length < 16_000) {
              const obj = JSON.parse(fullRt);
              if (obj && typeof obj === 'object' && obj.id) {
                // eslint-disable-next-line @typescript-eslint/no-require-imports
                const ms = require('./store/memberStore');
                ms.upsertOne(obj);
              }
            }
          } catch (_e) { /* parse/upsert failure — next /members poll will catch up */ }
        }
      }

      // Stale-location recovery — headless motion/activity handler.
      //
      // The Transistor SDK normally handles GPS → native HTTP upload by itself
      // when it transitions from stationary → moving.  However, on devices
      // where Android battery optimisation throttles or kills the foreground
      // service, that native autoSync chain can silently stall.  The symptom
      // is exactly what the caregiver observed: a member starts driving but no
      // upload arrives until they manually open the app (which triggers locationRefresh).
      //
      // Forcing getCurrentPosition here gives us a JS-triggered upload in the
      // same headless execution window as the motionchange event.  This is
      // belt-and-suspenders alongside the native transport — if native is fine,
      // the two uploads are idempotent (server keeps the newer last_seen).
      // If native is stalled, this upload becomes the recovery.
      //
      // SDK 5.x HeadlessEvent carries event data in `params`.  Keep the
      // historical `event` and top-level reads as compatibility fallbacks.
      //
      // Some Android devices deliver an activitychange (for example,
      // in_vehicle) without the SDK subsequently promoting that evidence to
      // motionchange.  That was the observed gap: Activity Recognition was
      // alive, so permission was present, but the location pipeline never woke.
      // Treat a moving activitychange as an equivalent wake signal.
      if (name === 'motionchange' || name === 'activitychange') {
        const activity = String(
          event?.params?.activity ?? event?.event?.activity ?? event?.activity ?? '',
        ).toLowerCase();
        const activityImpliesMoving =
          activity !== '' &&
          activity !== 'still' &&
          activity !== 'unknown';
        const isMoving: boolean = !!(
          event?.params?.isMoving ??
          event?.event?.isMoving ??
          event?.isMoving ??
          activityImpliesMoving
        );
        if (isMoving) {
          // Cooldown gate: Android Activity Recognition can re-evaluate
          // confidence and deliver multiple motionchange(isMoving:true)
          // events within the same minute.  Without this guard a long
          // drive could trigger dozens of getCurrentPosition calls.
          // 60-second window matches the heartbeat interval — at worst
          // we duplicate the heartbeat's upload once per minute, which
          // is idempotent on the backend (server keeps newer last_seen).
          const nowMs = Date.now();
          const msSinceLast = nowMs - _lastMotionRecoveryTs;
          if (msSinceLast < MOTION_RECOVERY_COOLDOWN_MS) {
            await logEvent('headless_motionchange_recovery_throttled', {
              secondsAgo: Math.floor(msSinceLast / 1000),
            });
          } else {
            _lastMotionRecoveryTs = nowMs;
            // ── Pipeline instrumentation (Charles addendum) ──────────────
            // Log every step so a single real-world drive tells us exactly
            // where the chain succeeds or fails, without guessing.
            await logEvent('motion_recovery_start', {
              source: 'headless',
              trigger: name,
              activity: activity || null,
              secondsSinceLast: Math.floor(msSinceLast / 1000),
            });
            try {
              await logEvent('getCurrentPosition_start', { source: 'headless' });
              if (Platform.OS === 'android' && (!authorizedTransport || !await authorizedTransport.isCurrent())) return;
              const loc = await acquireGuardedPosition(lib, {
                samples: 1, persist: true, timeout: 30,
                acquisitionPurpose: 'recovery',
                extras: { source: 'headless-motionchange' },
              }, authorizedTransport, executionCurrent);
              // Android returned only after a fenced HTTP acceptance; iOS
              // retains native autoSync. Round diagnostic coordinates.
              await logEvent('gps_fix_received', {
                source: 'headless',
                lat: round01(loc?.coords?.latitude),
                lng: round01(loc?.coords?.longitude),
                accuracy: typeof loc?.coords?.accuracy === 'number'
                  ? Math.round(loc.coords.accuracy) : null,
              });
              // Preserve the historical instrumentation event name, but do not
              // claim Android's one-shot result entered the native queue.
              await logEvent('upload_queued', {
                source: 'headless', persist: Platform.OS !== 'android',
                uploadConfirmation: Platform.OS === 'android' ? 'http-accepted' : 'awaiting-native-http',
              });
              recordPipelineTs('headless_heartbeat');
              // Keep the existing drive-test success marker: Diagnostics uses
               // this event to prove a headless wake reached an accepted GPS
              // sample, whether the wake began as heartbeat, motionchange, or
              // the activitychange fallback above.
              await logEvent('headless_heartbeat_ok', { trigger: name });
              await logEvent('headless_motionchange_getCurrentPosition_ok');
            } catch (e: any) {
              await logEvent('headless_motionchange_getCurrentPosition_error', {
                error: String(e?.message || e),
              });
            }
          }
        } else {
          await logEvent('headless_motionchange_stationary');
        }
      }

      // Other event types (location) are observability only — the SDK
      // already handled them natively.
    } catch (_e) {
      // Any uncaught throw in a headless task could destabilize the
      // SDK's native service; defensive top-level catch.
    } finally {
      lifetime?.cancel();
    }
  };

  try {
    lib.registerHeadlessTask(HeadlessTask);
    headlessRegistered = true;
    void logEvent('registerHeadlessTask_ok');
  } catch (e: any) {
    void logEvent('registerHeadlessTask_error', {
      error: String(e?.message || e),
    });
  }
}

// Fire the registration as a side-effect of the first import of this
// module.  React Native module loading order guarantees this runs
// before any login flow because _layout.tsx imports locationEngine at
// the top of its module graph.
//
// IMPORTANT: invoked at the BOTTOM of the file, AFTER all module-level
// `let`/`const` declarations (LOG_KEY, logBuffer, etc.).  If called
// inline here, `bgGeo()` could hit a require failure and try to call
// `logEvent()` which references TDZ'd const/let bindings — TypeError.
// The bottom-of-file invocation is at line ~end of this module.

// ============================================================
//  Diagnostic ring buffer (v1.2.1 / build 41)
// ============================================================
//
// Persisted to AsyncStorage so it survives app kill/restart cycles
// and can be retrieved from the Diagnostics screen even if the
// underlying SDK crashed.  30 entries is enough to capture the
// last ~30 minutes of activity at default heartbeat cadence,
// well past the "engine never started" diagnosis horizon we need.
//
// PRIVACY: coordinates rounded to 0.01° (~1.1 km) before logging,
// same convention used by the legacy `backgroundLocation.ts` log
// buffer.  JWTs are NEVER logged — only their presence as boolean.
const LOG_KEY = '@kinnship/location_engine_log_v1';
const LOG_MAX = DIAG_BUFFER_SIZES.engineLog;

export type EngineLogEvent = {
  /** Global monotonic seq from diagSeq — strict ordering across all diagnostic streams. */
  seq: number;
  /** Source tag — always 'engine' for entries created by this module. */
  src: 'engine';
  at: number;                  // epoch ms
  event: string;               // event name (see below)
  detail?: Record<string, any>;
};

// In-memory mirror so reads from the Diagnostics screen don't wait on
// AsyncStorage.  AsyncStorage is the source of truth on cold start.
let logBuffer: EngineLogEvent[] = [];
let logBufferLoaded = false;

async function loadLogBuffer(): Promise<void> {
  if (logBufferLoaded) return;
  try {
    const raw = await AsyncStorage.getItem(LOG_KEY);
    if (raw) logBuffer = JSON.parse(raw);
  } catch (_e) {
    logBuffer = [];
  }
  logBufferLoaded = true;
}

async function persistLogBuffer(): Promise<void> {
  try {
    await AsyncStorage.setItem(LOG_KEY, JSON.stringify(logBuffer));
  } catch (_e) {
    // Persistence is best-effort; in-memory mirror is still valid.
  }
}

/**
 * Append a single diagnostic event to the ring buffer.  Exported so
 * that the layout (app launched / foregrounded / backgrounded) can
 * push its own lifecycle events alongside the SDK ones.
 */
export async function logEvent(
  event: string,
  detail?: Record<string, any>,
): Promise<void> {
  await loadLogBuffer();
  const record: EngineLogEvent = {
    seq: nextSeq(),
    src: 'engine',
    at: Date.now(),
    event,
    detail,
  };
  logBuffer.push(record);
  logBuffer = pruneBuffer(logBuffer, (e) => e.at, LOG_MAX);
  await appendEngineEvidence(record);
  // Compatibility cache only. Canonical reads merge immutable journal records;
  // another runtime overwriting this short array cannot erase the journal.
  await persistLogBuffer();
}

/**
 * Read the full diagnostic log for the Diagnostics screen.
 * Oldest-first.  Safe to call on web (returns []).
 */
export async function getEngineLog(): Promise<EngineLogEvent[]> {
  await loadLogBuffer();
  logBuffer = pruneBuffer(logBuffer, (e) => e.at, LOG_MAX);
  const journal = await readEngineEvidence();
  const seen = new Set<string>();
  return [...logBuffer, ...journal].sort((a, b) => a.at - b.at).filter(e => {
    const id = `${e.at}:${e.seq}:${e.event}:${JSON.stringify(e.detail ?? null)}`;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

/** Clear the log buffer.  Surfaced as a button on Diagnostics. */
export async function clearEngineLog(): Promise<void> {
  await clearEngineEvidence();
  logBuffer = [];
  await persistLogBuffer();
}

export type LocationEngineConfig = {
  consentGeneration?: number;
  /** Authenticated owner, persisted only for authorized Android recovery. */
  ownerUserId?: string;
  /** Caller's backend base URL (e.g. https://kinnship.up.railway.app). */
  backendBaseUrl: string;
  /** Member ID whose location this device uploads. */
  memberId: string;
  /** Current JWT — used by the SDK's native HTTP transport. */
  jwt: string;
  /** A disposed session/onboarding operation must not start a native service. */
  isCurrent?: () => boolean;
  /** Session/member ownership, independent of a single bootstrap effect. */
  isOwnerCurrent?: () => boolean;
};

export type LocationEngineState = {
  enabled: boolean;
  trackingMode: 'unknown' | 'location-and-geofences' | 'geofences-only';
  authorization?: 'background' | 'foreground-only' | 'denied' | 'unknown';
  isMoving: boolean | null;
  lastSampleAt: number | null;
  odometerMeters: number | null;
};

export type LocationStartupOutcome = 'background-ready' | 'foreground-only' | 'denied' | 'failed';

let cachedConfig: LocationEngineConfig | null = null;
let isReady = false;
let listenersAttached = false;
let engineGeneration = 0;
let engineOperationRevision = 0;
let pendingAndroidShutdown: Promise<void> | null = null;
let engineQueue: Promise<unknown> = Promise.resolve();

function serializeEngineOperation<T>(operation: () => Promise<T>): Promise<T> {
  const result = engineQueue.then(operation);
  engineQueue = result.catch(() => {});
  return result;
}

function interruptEngineStop(force = false): Promise<void> {
  const lib = bgGeo();
  if (!lib) return Promise.resolve();
  const stopping = interruptNativeTracking(lib, force);
  void logEvent('stop_invoked').catch(() => {});
  void stopping.then(
    () => logEvent('stop_ok'),
    error => logEvent('stop_error', { error: String(error) }),
  ).catch(() => {});
  return stopping;
}

async function acquireGuardedPosition(
  lib: any, options: any, transport?: AuthorizedBatteryTransport,
  executionCurrent: () => boolean = () => true,
): Promise<any> {
  if (Platform.OS !== 'android') {
    const { acquisitionPurpose: _purpose, ...sdkOptions } = options;
    return lib.getCurrentPosition(sdkOptions);
  }
  if (!executionCurrent()) throw new Error('gps_authorization_obsolete');
  const generation = engineGeneration;
  let proof = transport;
  if (!proof) {
    const result = await recoverWithOperationalReport(
      'js-position', () => generation === engineGeneration && executionCurrent(),
      receipt => { if (executionCurrent()) proof = receipt; },
    );
    if (result.authorization !== 'AUTHORIZED') throw new Error('gps_not_authorized');
  }
  if (!proof) throw new Error('gps_not_authorized');
  return acquireAuthorizedAndroidPosition(lib, proof, options, () => generation === engineGeneration && executionCurrent());
}

/** All Android one-shot native requests share the quarantined lifecycle FIFO. */
export function acquireAuthorizedAndroidPosition(
  lib: any, proof: AuthorizedBatteryTransport, options: any,
  executionCurrent: () => boolean = () => true,
): Promise<any> {
  const generation = engineGeneration;
  const operationRevision = engineOperationRevision;
  return serializeEngineOperation(() => acquireAndUploadAndroidPosition(
    lib, proof, options, () => generation === engineGeneration
      && operationRevision === engineOperationRevision && executionCurrent(),
    (reason, expected) => stop(reason, 'acquisition_confirmed_withdrawal', expected),
  ));
}

async function ownedNativeSdk(
  lib: any, isCurrent: () => boolean, expectedEpoch: number, expectedToken: string | null,
): Promise<any> {
  const policy = await trackingPolicyStamp();
  const authority = readTrackingAuthority();
  const baselinePermissions = await readPermissionSnapshot({ includeNotifications: false });
  const synchronouslyCurrent = () => isCurrent() && trackingIntentEpoch() === expectedEpoch;
  return fenceNativeSdk(lib, async () => {
    if (!isCurrent() || trackingIntentEpoch() !== expectedEpoch) return false;
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { getCurrentToken } = require('./api') as typeof import('./api');
    const stamp = await trackingPolicyStamp();
    const token = await getCurrentToken();
    const permissions = await readPermissionSnapshot({ includeNotifications: false });
    if (!synchronouslyCurrent() || stamp !== policy || token !== expectedToken) return false;
    if ((baselinePermissions.foreground === 'granted' && permissions.foreground === 'denied')
      || (baselinePermissions.background === 'granted' && permissions.background === 'denied')) {
      if (authority) await stop('permission', 'native_fence_os_withdrawal', authority);
      return false;
    }
    return isCurrent() && trackingIntentEpoch() === expectedEpoch
      && stamp === policy && token === expectedToken
      && !(baselinePermissions.foreground === 'granted' && permissions.foreground !== 'granted')
      && !(baselinePermissions.background === 'granted' && permissions.background !== 'granted');
  }, synchronouslyCurrent, async () => await trackingIsRevoked(), withTrackingConfiguration);
}

// ============================================================
//  Device info injection (Task #21 — engine snapshot enrichment)
// ============================================================
//
// _layout.tsx calls setDeviceInfo() once at startup so the stale
// snapshot event can include device model, binary build number, and
// OTA group ID without importing Constants/Updates here (which would
// risk native-module loading order issues in the headless context).
//
// The snapshot push also uses this config to reach the backend.
export type DeviceInfo = {
  model: string | null;          // e.g. "Pixel 8 Pro" or "SM-G998U"
  buildNumber: string | null;    // nativeBuildVersion
  otaUpdateId: string | null;    // expo-updates updateId
  otaChannel: string | null;     // expo-updates channel
};
let _deviceInfo: DeviceInfo = {
  model: null,
  buildNumber: null,
  otaUpdateId: null,
  otaChannel: null,
};

/** Called once from _layout.tsx at startup — provides device metadata
 *  for the automatic stale snapshot (Task #21 Deliverable 1). */
export function setDeviceInfo(info: DeviceInfo): void {
  _deviceInfo = info;
}

// Activity-change dedup — repeated activity classifications are not SDK
// moving/stationary transitions. Only log when the activity type changes so the
// 50-entry ring buffer stays useful across a full trip rather than being
// consumed in the first few minutes.
let _lastActivityType: string | null = null;
// Cooldown gate shared by the headless motionchange handler and the
// JS-alive onMotionChange listener.  Both live in the same JS module
// scope so a single variable covers both paths within a process lifetime.
// Resets to 0 on cold start — the first motionchange after engine init
// always fires, which is the desired behaviour.
let _lastMotionRecoveryTs = 0;
const MOTION_RECOVERY_COOLDOWN_MS = 60_000; // 60 s — matches heartbeat interval

// ============================================================
//  Battery synchronisation — three paths
// ============================================================
//
// Battery state reaches the backend through three independent paths:
//
//   a) JS-alive heartbeat (every 60 s, stationary case):
//      pushBatteryUpdate('heartbeat') → PATCH /battery.
//      Uses expo-battery.  Requires the main JS runtime to be alive.
//
//   b) JS-alive state-change / level-change listeners:
//      pushBatteryUpdate('charging-state'|'level-change') → PATCH /battery.
//      Fires on plug/unplug events and ~1% level changes.  JS-alive only.
//
//   c) Headless heartbeat (runs even when the main JS runtime is killed):
//      HeadlessTask fires getCurrentPosition() → on success, explicit
//      PATCH /battery using battery data from the position result.
//      Also, the SDK's native location upload always includes
//      battery.level / battery.is_charging in its JSON payload; the
//      backend extracts these via LocationUpdate._normalize_payload().
//
// Path (c) is the critical reliability path for long stationary periods:
// Android aggressively kills the main JS runtime on Samsung and other
// battery-optimised devices after 15–60 minutes of background inactivity.
// Without path (c), battery_updated_at stops advancing and the caregiver's
// battery row disappears after the dashboard's staleness threshold.
//
// expo-battery MUST NOT be called from the headless task — it requires a
// foreground activity context that the headless engine does not have.
let batteryListenersAttached = false;
// Module-level subscription refs — MUST be held to prevent GC.
// React Native's event emitter removes a listener the moment its
// Subscription object is garbage-collected.  Storing them here keeps
// them alive for the lifetime of the JS runtime.
let _battStateSubscription: any = null;
let _battLevelSubscription: any = null;

async function readBatteryState(): Promise<{ level: number | null; isCharging: boolean | null }> {
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const Battery = require('expo-battery');
    const level = await Battery.getBatteryLevelAsync();
    const state = await Battery.getBatteryStateAsync();
    const isCharging: boolean =
      state === Battery.BatteryState.CHARGING ||
      state === Battery.BatteryState.FULL;
    return {
      level:      typeof level === 'number' && isFinite(level) && level >= 0 ? level : null,
      isCharging,
    };
  } catch (e: any) {
    void logEvent('battery_read_error', { error: String(e?.message || e) });
    return { level: null, isCharging: null };
  }
}

export async function pushBatteryUpdate(
  source: string = 'unknown', transport?: AuthorizedBatteryTransport,
): Promise<void> {
  const config = transport
    ? { memberId: transport.memberId, backendBaseUrl: transport.baseUrl, jwt: transport.token }
    : cachedConfig;
  // Step 1 — guard: cachedConfig must be set (i.e. start() was called).
  if (!config || (transport && !await transport.isCurrent())) {
    void logEvent('battery_push_skipped', { reason: 'no_cached_config', source });
    return;
  }
  void logEvent('battery_push_start', { source, memberId: config.memberId });

  // Step 2 — read battery state from expo-battery.
  const { level, isCharging } = await readBatteryState();
  void logEvent('battery_read_result', { level, isCharging, source });

  if (level === null && isCharging === null) {
    void logEvent('battery_push_skipped', { reason: 'no_data_from_expo_battery', source });
    return;
  }
  if (transport ? !await transport.isCurrent()
    : cachedConfig !== config || (cachedConfig?.isCurrent && !cachedConfig.isCurrent())) return;

  // Step 3 — send PATCH to backend.
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { api } = require('./api');
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const ms = require('./store/memberStore');
    const ts = new Date().toISOString();
    const body: Record<string, unknown> = { battery_updated_at: ts };
    if (level !== null)      body.battery_level = level;
    if (isCharging !== null) body.is_charging   = isCharging;

    const url = `/members/${config.memberId}/battery`;
    void logEvent('battery_patch_sent', { url, level, isCharging, ts });

    // The shared API interceptor can substitute a newer account's token during
    // an await. Cold telemetry must keep the exact verified owner/token binding.
    let resp;
    if (transport) {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 6000);
      try {
        const response = await withRequestOrigin(operationOrigin('background-battery'), () => backgroundHttp(`${transport.baseUrl}/api${url}`, {
          timeoutMs: 6000,
          method: 'PATCH', signal: controller.signal,
          headers: {
            'Content-Type': 'application/json',
            'X-Kinnship-Presence-Source': 'battery-event',
            Authorization: `Bearer ${transport.token}`,
          },
          body: JSON.stringify(body),
        }));
        if (!response.ok) throw new Error(`battery-http-${response.status}`);
        resp = { status: response.status, data: await response.json() };
      } finally { clearTimeout(timeout); }
    } else {
      resp = await api.patch(url, body, {
        headers: { 'X-Kinnship-Presence-Source': 'battery-event' },
      });
    }
    const httpStatus: number = resp?.status ?? 0;
    const hasId = !!(resp?.data?.id);

    void logEvent('battery_patch_response', {
      httpStatus,
      hasId,
      batteryLevel: resp?.data?.battery_level ?? null,
      isCharging:   resp?.data?.is_charging ?? null,
      batteryUpdatedAt: resp?.data?.battery_updated_at ?? null,
    });

    // Step 4 — push the fresh member doc into the store so the UI
    // updates without waiting for the next /members poll.
    if (hasId) {
      ms.upsertOne(resp.data);
      void logEvent('battery_store_updated', { memberId: resp.data.id });
    }
  } catch (e: any) {
    void logEvent('battery_patch_error', {
      source,
      error:  String(e?.message || e),
      status: e?.response?.status ?? null,
      data:   JSON.stringify(e?.response?.data ?? null).slice(0, 200),
    });
  }
}

// ============================================================
//  Device snapshot push (Task #21 Deliverable 2)
// ============================================================
//
// Called from the stale-detection path on every JS heartbeat where
// the last HTTP upload is >5 min old.  Sends a lightweight payload
// to the backend so a caregiver's Diagnostics screen can show both phones'
// pipeline state side-by-side without needing to physically touch the
// member's phone.
//
// Uses the same cachedConfig / require('./api') pattern as
// pushBatteryUpdate() — safe in JS-alive (foreground/just-backgrounded)
// context only.  NOT called from the headless task.

/**
 * Test helper — push the current device snapshot to the backend immediately,
 * regardless of upload health.  Intended for use from the Diagnostics screen
 * so Charles can confirm the full round-trip (device → backend →
 * family-snapshot endpoint) without waiting for a real stale event.
 *
 * Returns `{ ok: true }` on success, or `{ ok: false, error: string }` on
 * failure (including "not configured yet" when the engine has never been
 * started).
 */
export async function triggerDeviceSnapshotNow(): Promise<{ ok: true } | { ok: false; error: string }> {
  if (!cachedConfig) {
    return { ok: false, error: 'Engine not configured — start the location engine first' };
  }
  try {
    const pts = await getPipelineTimestamps();
    const now = Date.now();
    const lib = bgGeo();
    let sdkSt: any = null;
    if (lib) {
      try { sdkSt = await lib.getState(); } catch (_e) { /* best-effort */ }
    }
    await pushDeviceSnapshotToBackend(pts, now, sdkSt);
    return { ok: true };
  } catch (e: any) {
    return { ok: false, error: String(e?.message || e) };
  }
}

async function pushDeviceSnapshotToBackend(
  pts: PipelineTimestamps,
  now: number,
  sdkSt: any,
  presenceSource: 'device-snapshot' | 'sdk-heartbeat' = 'device-snapshot',
): Promise<void> {
  if (!cachedConfig) return;
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const { api } = require('./api');
  const body = {
    at:                  new Date(now).toISOString(),
    // Device identity
    device_model:        _deviceInfo.model,
    ota_update_id:       _deviceInfo.otaUpdateId,
    ota_channel:         _deviceInfo.otaChannel,
    // App state
    app_state:           AppState.currentState,
    listeners_attached:  listenersAttached,
    // SDK state
    sdk_enabled:         sdkSt?.enabled      ?? null,
    sdk_is_moving:       sdkSt?.isMoving     ?? null,
    // The native enum is numeric; the deployed backend contract is string.
    sdk_tracking_mode:   sdkSt?.trackingMode == null ? null : String(sdkSt.trackingMode),
    // Per-stage pipeline ages (ms since last callback; null = never fired)
    activity_age_ms:     pts.activity           !== null ? now - pts.activity           : null,
    motion_age_ms:       pts.motion             !== null ? now - pts.motion             : null,
    location_age_ms:     pts.location           !== null ? now - pts.location           : null,
    hb_js_age_ms:        pts.heartbeat_js       !== null ? now - pts.heartbeat_js       : null,
    hl_inv_age_ms:       pts.headless_invoked   !== null ? now - pts.headless_invoked   : null,
    hl_hb_age_ms:        pts.headless_heartbeat !== null ? now - pts.headless_heartbeat : null,
    http_att_age_ms:     pts.http_attempt       !== null ? now - pts.http_attempt       : null,
    http_ok_age_ms:      pts.http_success       !== null ? now - pts.http_success       : null,
  };
  // Throws on network/auth/server error — callers decide whether to swallow
  // (heartbeat path: best-effort fire-and-forget) or propagate
  // (triggerDeviceSnapshotNow: diagnostic path that must report real failures).
  await api.put(`/members/${cachedConfig.memberId}/device-snapshot`, body, {
    headers: { 'X-Kinnship-Presence-Source': presenceSource },
  });
}

function attachBatteryListeners(): void {
  if (batteryListenersAttached || Platform.OS === 'web') return;
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const Battery = require('expo-battery');
    // Store subscriptions at module scope — prevents GC from silently
    // removing the listeners between heartbeat ticks.
    _battStateSubscription = Battery.addBatteryStateListener(() => {
      void pushBatteryUpdate('state_change');
    });
    _battLevelSubscription = Battery.addBatteryLevelListener(() => {
      void pushBatteryUpdate('level_change');
    });
    batteryListenersAttached = true;
    void logEvent('battery_listeners_attached');
  } catch (e: any) {
    void logEvent('battery_listeners_failed', { error: String(e?.message || e) });
  }
}

/**
 * One-time SDK event subscription.  These callbacks feed the
 * diagnostic ring buffer — they are READ-ONLY observers, they do not
 * affect engine behavior.  Idempotent (guarded by listenersAttached).
 */
function attachSdkListeners(lib: any): void {
  if (listenersAttached) return;
  try {
    lib.onLocation(
      (loc: any) => {
        if (Platform.OS === 'android' && (loc?.sample === true
          || loc?.extras?.[GUARDED_POSITION_MARKER])) return;
        void observeNativeCapture(loc);
        recordPipelineTs('location');
        void logEvent('sdk_onLocation', {
          // Round to 0.01 deg for privacy in logs.  Real PUT uses full
          // precision via the SDK's native HTTP transport.
          lat: round01(loc?.coords?.latitude),
          lng: round01(loc?.coords?.longitude),
          acc: loc?.coords?.accuracy,
          speed: loc?.coords?.speed,
          isMoving: !!loc?.is_moving,
          event: loc?.event,
        });
      },
      (err: any) => {
        void logEvent('sdk_onLocation_error', {
          code: err?.code ?? err?.status ?? -1,
          message: String(err?.message || err),
        });
      },
    );
    lib.onMotionChange(async (evt: any) => {
      recordPipelineTs('motion');
      void logEvent('sdk_onMotionChange', { isMoving: evt?.isMoving });
      if (Platform.OS === 'android' && typeof evt?.isMoving === 'boolean') {
        observeTrackingMovement(evt.isMoving);
      }
      // Sprint 1 stale-location fix — JS-alive path.
      // Mirror of the headless motionchange handler: when JS is alive and
      // the SDK transitions to moving, force an immediate GPS sample so
      // the upload doesn't wait for the next 60-second heartbeat tick.
      // native autoSync will also fire; the two uploads are idempotent.
      if (evt?.isMoving) {
        // Same 60-second cooldown gate as the headless handler.
        // _lastMotionRecoveryTs is module-level and shared between both
        // paths — a headless event that already fired 10 s ago will also
        // suppress a redundant JS-alive call here.
        const nowMs = Date.now();
        const msSinceLast = nowMs - _lastMotionRecoveryTs;
        if (msSinceLast < MOTION_RECOVERY_COOLDOWN_MS) {
          void logEvent('motionchange_recovery_throttled', {
            secondsAgo: Math.floor(msSinceLast / 1000),
          });
        } else {
          _lastMotionRecoveryTs = nowMs;
          // ── Pipeline instrumentation (Charles addendum) ──────────────
          void logEvent('motion_recovery_start', {
            source: 'js',
            secondsSinceLast: Math.floor(msSinceLast / 1000),
          });
          try {
            void logEvent('getCurrentPosition_start', { source: 'js' });
            const loc = await acquireGuardedPosition(lib, {
              samples: 1, persist: true, timeout: 30,
              acquisitionPurpose: 'recovery',
              extras: { source: 'js-motionchange' },
            });
            void logEvent('gps_fix_received', {
              source: 'js',
              lat: round01(loc?.coords?.latitude),
              lng: round01(loc?.coords?.longitude),
              accuracy: typeof loc?.coords?.accuracy === 'number'
                ? Math.round(loc.coords.accuracy) : null,
            });
            void logEvent('upload_queued', { source: 'js', persist: true });
            void logEvent('motionchange_getCurrentPosition_ok');
          } catch (e: any) {
            void logEvent('motionchange_getCurrentPosition_error', {
              error: String(e?.message || e),
            });
          }
        }
      }
    });
    lib.onProviderChange((evt: any) => {
      // status: 0=disabled, 1=allow-while-using, 3=always.
      void logEvent('sdk_onProviderChange', {
        enabled: !!evt?.enabled,
        gps: !!evt?.gps,
        network: !!evt?.network,
        status: evt?.status,
      });
    });
    // Power-save awareness — fires when Android battery-saver mode
    // activates or deactivates.  Battery-saver suppresses background
    // work and GPS wake-locks even for foreground services, so knowing
    // when it is active is a key diagnostic for stale-location reports.
    // The SDK wrapper is optional (guard avoids crash on SDK versions
    // that don't yet expose this binding).
    if (typeof lib.onPowerSaveChange === 'function') {
      lib.onPowerSaveChange((isPowerSaveMode: boolean) => {
        void logEvent('sdk_onPowerSaveChange', { isPowerSaveMode });
      });
    }
    lib.onHttp((evt: any) => {
      // success: boolean, status: HTTP code, url: string, responseText: string.
      //
      // v1.2.0 (43) — also capture responseText so we have proof of
      // what the BACKEND told us was stored.  The PUT response body
      // is the updated FamilyMember doc as the server saw it,
      // including the `last_seen` value the server actually wrote.
      // Truncate to 400 chars to keep the ring buffer reasonable in
      // size; the leading 400 chars of `{"id":...,"latitude":...,
      // "longitude":...,"last_seen":"..."}` is plenty to confirm
      // identity and freshness.
      recordPipelineTs('http_attempt');
      if (evt?.success === true) {
        void incrementHttpCounter(HTTP_OK_COUNT_KEY);
        void recordLocationUploadSuccess();
        const receipt = verifiedDelivery(evt.responseText,
          AppState.currentState === 'background' ? 'background' : 'foreground', readTrackingAuthority());
        if (receipt) void logEvent('verified_coordinate_publication', receipt);
      } else {
        void incrementHttpCounter(HTTP_FAIL_COUNT_KEY);
      }
      let bodyHead: string | null = null;
      let parsed: any = null;
      try {
        const rt = evt?.responseText;
        // No dispatch-generation correlation exists on native HTTP events.
        // Android coordinates are read through a current-owner request instead.
        if (Platform.OS !== 'android' && typeof rt === 'string' && rt.length > 0) {
          bodyHead = rt.length > 400 ? rt.slice(0, 400) + '…' : rt;
          // Build 48 — data-integrity fix.
          //
          // The Transistor native HTTP transport pushes location
          // uploads from a JS-less native context.  Pre-Build 48
          // the JS side received the success event but threw the
          // response body away — so the senior's local memberStore
          // could drift many minutes behind the backend even
          // though her engine was uploading successfully every
          // minute.  That divergence is what made Leonidas (which
          // read the engine log) disagree with the Member screen
          // (which read the memberStore).
          //
          // Parse the FULL response (not just the truncated head)
          // and upsert into the canonical store.  Best-effort —
          // any parse failure simply skips the upsert and the
          // next /members poll picks up the change instead.
          if (evt?.success === true && rt.length < 16_000) {
            try {
              const obj = JSON.parse(rt);
              if (obj && typeof obj === 'object' && obj.id) {
                parsed = obj;
              }
            } catch (_e) { /* malformed body — ignore */ }
          }
        }
      } catch (_e) {}
      void logEvent('sdk_onHttp', {
        success: !!evt?.success,
        status: evt?.status,
        // Strip query strings; preserve path so we can confirm we're
        // hitting /api/members/{id}/location and not a misconfigured URL.
        path: (evt?.url || '').split('?')[0],
        bodyHead,
      });
      // Explicit named events alongside sdk_onHttp (Charles addendum):
      // "Upload succeeds" and "Upload fails" as unambiguous ring buffer
      // entries so a single drive's log answers the question without
      // decoding the success boolean inside sdk_onHttp.
      if (evt?.success) {
        void logEvent('http_upload_success', {
          status: evt?.status,
          path: (evt?.url || '').split('?')[0],
        });
      } else {
        void logEvent('http_upload_failure', {
          status: evt?.status,
          path: (evt?.url || '').split('?')[0],
        });
      }
      // Fire upsert AFTER the diagnostic log so the log entry stays
      // a faithful record of what the backend returned even if the
      // upsert throws for some reason.  Use a require()'d ref to the
      // store to avoid a top-of-file circular import.
      if (parsed) {
        try {
          // eslint-disable-next-line @typescript-eslint/no-require-imports
          const ms = require('./store/memberStore');
          ms.upsertOne(parsed);
        } catch (_e) { /* swallow — diagnostics already wrote the bodyHead */ }
      }
    });
    lib.onEnabledChange((enabled: boolean) => {
      if (Platform.OS === 'android') observeNativeEnabledState(enabled);
      // Fires whenever the SDK transitions enabled ↔ disabled.
      // Critical for blank-notification investigation: if this fires
      // with enabled=true BEFORE our ready_invoked entry, the native
      // foreground service started autonomously (boot/startOnBoot)
      // without any JS config having been applied yet.
      const authority = readTrackingAuthority();
      void logEvent('sdk_onEnabledChange', { enabled, owner: authority?.owner,
        generation: authority?.generation,
        consentGeneration: getVerifiedConsentGeneration?.(authority?.owner ?? '') ?? null });
    });
    lib.onHeartbeat(async () => {
      recordPipelineTs('heartbeat_js');
      void logEvent('sdk_onHeartbeat');
      // JS-alive companion to the headless task above.  When the app
      // is foregrounded (or just-backgrounded and JS still attached),
      // force a single fresh GPS sample so the family dashboard
      // stays current without waiting for the headless engine.
      try {
        await acquireGuardedPosition(lib, {
          samples: 1,
          acquisitionPurpose: 'watchdog',
          persist: true,
          timeout: 30,
          extras: { source: 'js-heartbeat' },
        });
        void logEvent('heartbeat_getCurrentPosition_ok');
      } catch (e: any) {
        void logEvent('heartbeat_getCurrentPosition_error', {
          error: String(e?.message || e),
        });
      }
      // Battery companion — read and PATCH on every heartbeat tick so
      // the caregiver dashboard stays current even when stationary.
      // This is JS-alive only; the headless task never calls expo-battery.
      void pushBatteryUpdate('heartbeat');

      // ── Task #21: Automatic stale snapshot (Deliverable 1) ───────────────
      // If the JS heartbeat is firing but the last confirmed HTTP upload
      // is >5 min old, log a full engine snapshot so we have a structured
      // record of what the engine believed during the gap — no manual
      // trigger needed.  Threshold is deliberately shorter than the 15-min
      // health-check warning so we catch the stale condition early.
      //
      // Additionally, push a compact version of the pipeline timestamps to
      // the backend so Charles's Diagnostics screen can show both devices'
      // state side-by-side (Deliverable 2).  The push is fire-and-forget —
      // it must never block or throw in the onHeartbeat path.
      void (async () => {
        try {
          const pts = await getPipelineTimestamps();
          const now = Date.now();
          const httpOkAge = pts.http_success !== null ? now - pts.http_success : null;
          const sdkSt = await lib.getState().catch(() => null);

          // Always push pipeline timestamps to the backend on every JS heartbeat
          // so Charles's Device Comparison table in Diagnostics shows fresh
          // pipeline ages for both devices during healthy operation — not only
          // after a stale-upload event.  The PUT endpoint writes a single field
          // in the member doc; at <1 KB per call and ~60 s cadence, the added
          // load is negligible.
          //
          // Best-effort: swallow network/server errors here so a transient
          // backend hiccup never disturbs the heartbeat pipeline.
          try {
            await pushDeviceSnapshotToBackend(pts, now, sdkSt, 'sdk-heartbeat');
          } catch (_e) {
            void logEvent('device_snapshot_push_error', { error: String((_e as any)?.message || _e) });
          }

          // Only log the verbose stale snapshot when uploads are actually stale
          // (>5 min since last confirmed HTTP success).  This keeps the ring
          // buffer free of noise during healthy operation.
          if (httpOkAge === null || httpOkAge > 5 * 60 * 1000) {
            // Deliverable 1 — structured snapshot with all required fields.
            // AppState.currentState reads synchronously from the React Native
            // AppState module (safe to call from any async context).
            await logEvent('engine_snapshot_stale', {
              trigger:            'js_heartbeat',
              // Device identity (injected by _layout.tsx at startup)
              device_model:       _deviceInfo.model,
              build_number:       _deviceInfo.buildNumber,
              ota_update_id:      _deviceInfo.otaUpdateId,
              ota_channel:        _deviceInfo.otaChannel,
              // App lifecycle
              app_state:          AppState.currentState,
              // Per-stage pipeline ages
              http_ok_age_ms:     httpOkAge,
              http_att_age_ms:    pts.http_attempt       !== null ? now - pts.http_attempt       : null,
              motion_age_ms:      pts.motion             !== null ? now - pts.motion             : null,
              activity_age_ms:    pts.activity           !== null ? now - pts.activity           : null,
              location_age_ms:    pts.location           !== null ? now - pts.location           : null,
              hb_js_age_ms:       pts.heartbeat_js       !== null ? now - pts.heartbeat_js       : null,
              hl_inv_age_ms:      pts.headless_invoked   !== null ? now - pts.headless_invoked   : null,
              hl_hb_age_ms:       pts.headless_heartbeat !== null ? now - pts.headless_heartbeat : null,
              // SDK state
              sdk_enabled:        sdkSt?.enabled      ?? null,
              sdk_isMoving:       sdkSt?.isMoving     ?? null,
              sdk_trackingMode:   sdkSt?.trackingMode ?? null,
              listeners_attached: listenersAttached,
            });
          }
        } catch (_e) { /* never abort onHeartbeat for a diagnostic snapshot */ }
      })();
    });

    // ---- Activity Recognition (Build 64 — Motion Timeline audit) ----
    //
    // onActivityChange fires whenever Android Activity Recognition
    // detects a change in the device's physical activity:
    //   still | walking | on_foot | running | in_vehicle | on_bicycle
    //
    // This is the first link in the stationary→moving transition chain:
    //   Activity Recognition detects IN_VEHICLE
    //   → SDK evaluates its native motion-detection policy
    //   → SDK fires onMotionChange(isMoving=true)
    //   → GPS active, distanceFilter applies, uploads begin
    //
    // Without this listener we had NO visibility into whether Android
    // Activity Recognition was firing at all on the member's device.
    // Deduplicated (see _lastActivity* vars above) to avoid flooding
    // the ring buffer — only transitions are logged.
    if (typeof lib.onActivityChange === 'function') {
      lib.onActivityChange((evt: any) => {
        const activity: string = String(evt?.activity ?? 'unknown');
        const confidence: number = typeof evt?.confidence === 'number' ? evt.confidence : 0;
        if (activity !== _lastActivityType) {
          _lastActivityType = activity;
          recordPipelineTs('activity');
          void logEvent('sdk_onActivityChange', { activity, confidence });
        }
      });
    }

    listenersAttached = true;
    recordPipelineTs('listeners_attached');
    void logEvent('sdk_listeners_attached');
  } catch (e: any) {
    void logEvent('sdk_listeners_failed', {
      error: String(e?.message || e),
    });
  }
}

function round01(n: any): number | null {
  if (typeof n !== 'number' || !isFinite(n)) return null;
  return Math.round(n * 100) / 100;
}

export function buildSdkConfig(lib: any, cfg: LocationEngineConfig): Record<string, any> {
  const uploadUrl =
    `${cfg.backendBaseUrl.replace(/\/$/, '')}/api/members/${cfg.memberId}/location`;

  return {
    // Tracking
    desiredAccuracy: lib.DESIRED_ACCURACY_HIGH,
    distanceFilter: 10,
    stopTimeout: 5,
    // Field-test build — reduced from 30 000 ms to 10 000 ms (the same value
    // as fastestLocationUpdateInterval) so Android's fused-location provider
    // delivers GPS fixes as quickly as the hardware allows when MOVING.
    // Previously the 30 s hint caused Android to batch fixes, producing
    // 3–5 min latency even though the member's device was uploading correctly.
    locationUpdateInterval: 10000,
    fastestLocationUpdateInterval: 10000,

    // Activity Recognition / motion detection is managed natively by SDK 5.x.
    // activityRecognitionInterval and minimumActivityRecognitionConfidence
    // remain in its type surface only as deprecated, unused compatibility
    // fields.  Do not rely on them to change Android wake behaviour.

    // Heartbeat — fires onHeartbeat every N seconds while STILL.  Used
    // here purely as a "the SDK is alive" signal in the diagnostic log.
    // 60s keeps log noise reasonable.
    heartbeatInterval: 60,

    // Lifecycle
    stopOnTerminate: false,
    startOnBoot: true,
    enableHeadless: true,

    // Foreground service (Android — required by Android 14+)
    foregroundService: true,
    locationAuthorizationRequest: 'Always',
    backgroundPermissionRationale: { ...BACKGROUND_PERMISSION_RATIONALE },
    notification: {
      // Explicit fixed id ensures Android updates the existing
      // foreground-service notification in place rather than creating
      // a new slot if setConfig() ever rebinds the notification config
      // mid-session (e.g. on a token rotation).
      id: 1,
      title: 'Kinnship is sharing your location',
      // The SDK body PendingIntent launches the app; it does not pause GPS.
      // Sharing changes remain explicit, consent-fenced actions inside the app.
      text: 'Your family can see where you are. Open Kinnship to manage sharing.',
      // drawable/notification_icon is compiled into the APK by the
      // expo-notifications plugin from kinnship-notification-icon-shield.png
      // (192×192, pure white on transparent — satisfies Android 5.0+
      // monochrome-only requirement for status bar small icons).
      //
      // DO NOT use mipmap/ic_launcher here.  ic_launcher is a full-colour
      // adaptive icon.  Android OEMs that strictly enforce the monochrome
      // rule (Samsung One UI, Xiaomi MIUI, etc.) replace any coloured small
      // icon with a white square placeholder — which is exactly the symptom
      // reported on the member's device.  The caregiver's device is on a more permissive
      // firmware that renders coloured icons anyway, masking the bug.
      smallIcon: 'drawable/notification_icon',
      channelName: 'Location sharing',
      priority: lib.NOTIFICATION_PRIORITY_LOW,
      sticky: true,
    },

    // Native HTTP transport
    url: uploadUrl,
    method: 'PUT',
    autoSync: true,
    batchSync: false,
    // A current fix must not wait behind minutes of historical replay.
    // Requires backend history retention independent of coordinate promotion.
    ...(Platform.OS === 'android' ? { locationsOrderDirection: 'DESC' } : {}),
    maxBatchSize: 50,
    httpRootProperty: '.',
    // No locationTemplate — the SDK's native payload is accepted directly.
    // The backend normalises both flat and nested shapes so old clients
    // and new clients can coexist during the OTA rollout window.
    headers: {
      'Content-Type': 'application/json',
      'X-Kinnship-Presence-Source': 'location-upload',
    },
    // SDK extras are persisted with EACH fix, not merged at HTTP replay time.
    extras: { consent_generation: Math.max(cfg.consentGeneration ?? 0,
      getVerifiedConsentGeneration?.(`${cfg.ownerUserId}:${cfg.memberId}`) ?? 0) },
    authorization: {
      strategy: 'JWT',
      accessToken: cfg.jwt,
    },

    maxRecordsToPersist: 10000,
    maxDaysToPersist: 7,

    debug: false,
    logLevel: lib.LOG_LEVEL_INFO,
  };
}

/**
 * Start (or re-configure) the background location engine.
 *
 * v1.2.1 (build 41): Now performs the full lifecycle
 *   listeners → ready → requestPermission → start
 *
 * Each step logs success or failure to the diagnostic ring buffer
 * so the Diagnostics screen can show exactly where the engine failed.
 */
export function start(cfg: LocationEngineConfig): Promise<LocationStartupOutcome> {
  if (Platform.OS !== 'android') return startConfiguredEngine(cfg, engineGeneration);
  engineOperationRevision += 1;
  const generation = engineGeneration;
  // Android startup only inspects grants. Optional permission UI must not own
  // the native lifecycle FIFO, even when its callback never returns.
  return serializeEngineOperation(async () => {
    if (pendingAndroidShutdown) await pendingAndroidShutdown;
    return startConfiguredEngine(cfg, generation);
  });
}

async function startConfiguredEngine(cfg: LocationEngineConfig, generation: number): Promise<LocationStartupOutcome> {
  let intentEpoch = trackingIntentEpoch();
  let startAuthority = readTrackingAuthority();
  let nativePhaseStarted = false;
  const ownsStart = () => Platform.OS !== 'android' || (
    generation === engineGeneration
    && ((nativePhaseStarted && !!cfg.isOwnerCurrent) || !cfg.isCurrent || cfg.isCurrent())
    && (!cfg.isOwnerCurrent || cfg.isOwnerCurrent())
  );
  if (!ownsStart()) return 'failed';
  await logEvent('start_invoked', {
    hasJwt: !!cfg.jwt,
    memberId: cfg.memberId,
    backendBaseUrlSet: !!cfg.backendBaseUrl,
    platform: Platform.OS,
  });

  const nativeLib = bgGeo();
  if (!nativeLib) {
    await logEvent('start_skipped', { reason: 'native_module_unavailable' });
    return 'failed';
  }
  if (Platform.OS === 'android' && !readTrackingAuthority()) {
    await logEvent('startup_outcome', { outcome: 'failed', reason: 'tracking_native_extension_required' });
    return 'failed';
  }
  if (Platform.OS === 'android' && await trackingIsRevoked(true)) {
    if (startAuthority) await stop('consent', 'startup_sticky_consent', startAuthority);
    return 'failed';
  }
  let lib = nativeLib;
  // This runs inside the native lifecycle queue: no replacement start can
  // configure the SDK until this obsolete operation has stopped its service.
  const stopIfObsolete = async (): Promise<boolean> => {
    const latest = readTrackingAuthority();
    if (ownsStart() && (Platform.OS !== 'android' || (latest?.owner === startAuthority?.owner
      && latest?.generation === startAuthority?.generation))) return false;
    await logEvent('startup_outcome', { outcome: 'failed', reason: 'ownership_lost' });
    return true;
  };

  // Android requests belong to permission onboarding, not automatic startup.
  // Settings reconciliation is read-only and cannot open another dialog.
  let outcome: LocationStartupOutcome = 'background-ready';
  if (Platform.OS === 'android') {
    try {
      if (!cfg.ownerUserId) {
        await logEvent('startup_outcome', { outcome: 'failed', reason: 'ownership_unavailable' });
        return 'failed';
      }
      // A local flag can be stale after restored storage or a failed write.
      // Foreground startup already requires an authenticated member fetch;
      // additionally honor the owner's authoritative sharing preference.
      if (cfg.ownerUserId) {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { api, getCurrentToken } = require('./api') as typeof import('./api');
        if (await getCurrentToken() !== cfg.jwt) return 'failed';
        const [preference, owner, members] = await Promise.all([
          api.get('/me/preferences'), api.get('/auth/me'), api.get('/members'),
        ]);
        if (await stopIfObsolete()) return 'failed';
        if (await getCurrentToken() !== cfg.jwt) {
          return 'failed';
        }
        if (!owner.data?.id || !Array.isArray(members.data)) throw new Error('invalid_ownership_response');
        if (owner.data.id !== cfg.ownerUserId || !members.data.some(
          (member: any) => member.id === cfg.memberId && member.user_id === owner.data.id,
        )) {
          const prior = readTrackingAuthority();
          const stamp = await trackingPolicyStamp();
          const parsed = stamp ? JSON.parse(stamp) : null;
          const legacy = parsed?.binding ?? parsed;
          const [priorUser, priorMember] = prior?.owner
            ? prior.owner.split(':') : [legacy?.ownerUserId, legacy?.memberId];
          const stillOwned = owner.data.id === priorUser && members.data.some(
            (member: any) => member.id === priorMember && member.user_id === priorUser,
          );
          // A bad requested target is not loss of a still-valid existing binding.
          if ((prior?.revoked && prior.generation > 0)
            || (priorUser && priorMember && !stillOwned)) {
            if (startAuthority) await stop('stopped', 'startup_verified_owner_loss', startAuthority);
          }
          await logEvent('startup_outcome', { outcome: 'failed', reason: 'ownership_lost' });
          return 'failed';
        }
        const prior = readTrackingAuthority();
        const wanted = `${cfg.ownerUserId}:${cfg.memberId}`;
        if (prior?.owner && prior.owner !== wanted) {
          if (!startAuthority || !await revokeTrackingIntentIfCurrent(startAuthority, 'stopped', async () => {
            recordTrackingEvidence('stop_requested', { caller: 'startup_confirmed_binding_replacement',
              authorization: 'REVOKED', reason: 'owner_replacement' });
            await interruptEngineStop();
            if (nativeLib.destroyLocations) await nativeLib.destroyLocations();
          })) return 'failed';
          intentEpoch = trackingIntentEpoch();
          startAuthority = readTrackingAuthority();
          if (await stopIfObsolete()) return 'failed';
        }
        if (preference.data?.location_sharing_enabled === false) {
          if (startAuthority) await stop('consent', 'startup_verified_sharing_off', startAuthority);
          await logEvent('startup_outcome', { outcome: 'failed', reason: 'sharing_disabled' });
          return 'failed';
        }
        if (preference.data?.location_sharing_enabled !== true) throw new Error('invalid_sharing_preference');
      }
      if (await AsyncStorage.getItem('@kinnship/location_sharing_off_v1') === '1') {
        if (startAuthority) await stop('consent', 'startup_local_sharing_off', startAuthority);
        await logEvent('startup_outcome', { outcome: 'failed', reason: 'sharing_disabled' });
        return 'failed';
      }
      const permissions = await readPermissionSnapshot({ includeNotifications: false });
      if (permissions.foreground !== 'granted') {
        if (permissions.foreground === 'denied' && startAuthority) {
          await stop('permission', 'startup_os_permission', startAuthority);
        }
        await logEvent('startup_outcome', { outcome: 'denied' });
        return 'denied';
      }
      if (permissions.background !== 'granted') {
        if (permissions.background === 'denied' && cachedConfig) {
          if (startAuthority) await stop('permission', 'startup_confirmed_background_withdrawal', startAuthority);
        }
        await logEvent('startup_outcome', { outcome: 'foreground-only', reason: 'background_unverified' });
        // Preserve an existing tracker on UNKNOWN. Never start new background
        // tracking without affirmative permission; onboarding may retry later.
        return 'foreground-only';
      }
    } catch (e: any) {
      // No native mutation yet: network failure does not prove member removal.
      if (e?.response?.status === 401 && String(e?.config?.url).endsWith('/auth/me') && startAuthority) {
        await stop('signout', 'startup_session', startAuthority);
      }
      await logEvent('startup_outcome', { outcome: 'failed', error: String(e?.message || e) });
      return 'failed';
    }
  }
  if (await stopIfObsolete()) return 'failed';
  nativePhaseStarted = true;

  // ----- Attach SDK event listeners (idempotent) -----
  // Long-lived diagnostic listeners are not owned by this UI reconciliation.
  attachSdkListeners(nativeLib);

  const config = buildSdkConfig(lib, cfg);
  if (Platform.OS === 'android') {
    // Do not let ready/start retry background permission behind the UI.
    config.locationAuthorizationRequest = outcome === 'background-ready' ? 'Always' : 'WhenInUse';
    config.disableLocationAuthorizationAlert = true;
  }
  if (Platform.OS !== 'android') cachedConfig = cfg;

  // ----- Attach expo-battery listeners (idempotent) -----
  // Must be called after cachedConfig is set so pushBatteryUpdate() can
  // resolve the member ID and backend URL.  Also sends an initial reading
  // immediately so the caregiver sees up-to-date battery on first launch.
  if (Platform.OS !== 'android') {
    attachBatteryListeners();
    void pushBatteryUpdate('startup');
  }

  // ----- Snapshot pre-ready SDK state ─────────────────────────────
  // The key diagnostic for the blank-notification hypothesis: if
  // enabled=true here, the native foreground service was already
  // running (startOnBoot auto-restart) before our JS called ready().
  // That is the window where a blank notification could have been
  // shown using only the persisted config from the SDK's SQLite DB.
  try {
    const preState = await lib.getState();
    await logEvent('pre_ready_state', {
      enabled: !!preState?.enabled,
      trackingMode: preState?.trackingMode,
      isMoving: preState?.isMoving ?? null,
      schedulerEnabled: !!preState?.schedulerEnabled,
    });
  } catch (_e) {
    // getState() before ready() may throw on some SDK versions — log
    // the failure but do not abort the start sequence.
    await logEvent('pre_ready_state_error');
  }

  // ----- ready() / setConfig() ─────────────────────────────────────
  try {
    if (await stopIfObsolete()) return 'failed';
    markStartupMilestone('location_authorization_configuration_started');
    if (Platform.OS === 'android') {
      const prior = readTrackingAuthority();
      if (prior?.revoked && prior.shutdownPending) {
        // Cold-process cleanup cannot certify an interrupted native mutation.
        await withConfirmedTrackingShutdown(async () => {
          await interruptEngineStop();
          if (nativeLib.destroyLocations) await nativeLib.destroyLocations();
        }, startAuthority ?? undefined);
        if (await stopIfObsolete()) return 'failed';
        intentEpoch = trackingIntentEpoch();
      }
      // Server owner/consent and OS permission are affirmative before binding.
      // Authorize before native mutation so every runtime uses the same gate.
      await authorizeTrackingIntent(cfg, intentEpoch, ownsStart);
      startAuthority = readTrackingAuthority();
      if (!startAuthority || startAuthority.revoked || startAuthority.generation !== intentEpoch
        || startAuthority.owner !== `${cfg.ownerUserId}:${cfg.memberId}`) return 'failed';
      lib = await ownedNativeSdk(nativeLib, ownsStart, intentEpoch, cfg.jwt);
    }
    if (isReady) {
      await logEvent('setConfig_invoked');
      await lib.setConfig(config);
      await logEvent('setConfig_ok');
    } else {
      await logEvent('ready_invoked');
      const state = await lib.ready(config);
      isReady = true;
      await logEvent('ready_ok', {
        enabled: !!state?.enabled,
        trackingMode: state?.trackingMode,
        didLaunchInBackground: !!state?.didLaunchInBackground,
      });
      // Build 64 — Config snapshot.
      //
      // Log the SDK's ACTUAL resolved config immediately after ready().
      // The SDK merges the JS config with any values already persisted
      // in its native SQLite database.  If two family members ever show
      // different values here, the persisted database is the explanation.
      // Their logs can then be compared side-by-side to
      // identify which field differs and why.
      try {
        await logEvent('sdk_config_snapshot', {
          distanceFilter:                    state?.distanceFilter,
          stationaryRadius:                  state?.stationaryRadius,
          stopTimeout:                       state?.stopTimeout,
          heartbeatInterval:                 state?.heartbeatInterval,
          activityRecognitionInterval:       state?.activityRecognitionInterval,
          minimumActivityRecognitionConfidence: state?.minimumActivityRecognitionConfidence,
          locationUpdateInterval:            state?.locationUpdateInterval,
          fastestLocationUpdateInterval:     state?.fastestLocationUpdateInterval,
          motionTriggerDelay:                state?.motionTriggerDelay ?? null,
          disableStopDetection:              state?.disableStopDetection ?? false,
          elasticityMultiplier:              state?.elasticityMultiplier ?? null,
          preventSuspend:                    state?.preventSuspend ?? false,
          pausesLocationUpdatesAutomatically: state?.pausesLocationUpdatesAutomatically ?? null,
          autoSync:                          state?.autoSync,
          batchSync:                         state?.batchSync,
          maxBatchSize:                      state?.maxBatchSize,
        });
      } catch (_e) {
        // Best-effort — never abort engine startup for a diagnostic log.
      }
    }
    if (await stopIfObsolete()) return 'failed';
    markStartupMilestone('location_authorization_configuration_completed');
  } catch (e: any) {
    markStartupMilestone('location_authorization_configuration_failed');
    await logEvent('ready_or_setConfig_error', {
      error: String(e?.message || e),
    });
    await logEvent('startup_outcome', { outcome: 'failed', reason: 'native_config_failed' });
    // Don't continue to start() — without a successful ready/setConfig
    // the engine state is undefined.
    return 'failed';
  }

  // ----- requestPermission() (CRITICAL on Android 10+) -----
  //
  // Per Transistor docs, lib.start() does NOT auto-request
  // ACCESS_BACKGROUND_LOCATION on Android — it requests only
  // foreground.  Without this explicit call the SDK silently
  // degrades to foreground-only tracking, which is exactly what
  // the Phase 3 field test exhibited (location refreshes while
  // app open, goes stale when backgrounded).
  //
  // Return codes:
  //   AUTHORIZATION_STATUS_ALWAYS (3) — background granted
  //   AUTHORIZATION_STATUS_WHEN_IN_USE (2) — foreground only
  //   AUTHORIZATION_STATUS_DENIED (1) — denied
  //   AUTHORIZATION_STATUS_NOT_DETERMINED (0) — never asked
  if (Platform.OS !== 'android') try {
    const status = await lib.requestPermission();
    await logEvent('requestPermission_ok', {
      status,
      // Add human-readable label for the Diagnostics panel.
      label:
        status === 3 ? 'ALWAYS'
        : status === 2 ? 'WHEN_IN_USE (foreground only)'
        : status === 1 ? 'DENIED'
        : status === 0 ? 'NOT_DETERMINED'
        : `unknown(${status})`,
    });
  } catch (e: any) {
    await logEvent('requestPermission_error', {
      error: String(e?.message || e),
    });
    // Preserve pre-PR iOS behavior: start still gets a chance after a
    // denied/erroring request (including authorization changed in Settings).
  }

  // ----- start() — the actual tracking subscription -----
  try {
    if (await stopIfObsolete()) return 'failed';
    const state = Platform.OS === 'android'
      ? await startClearingStuckStart(lib, async () => !await stopIfObsolete())
      : await lib.start();
    if (await stopIfObsolete()) return 'failed';
    if (Platform.OS === 'android' && state?.enabled === true && startAuthority
      && startAuthority.owner === `${cfg.ownerUserId}:${cfg.memberId}`) armNativeMotionRecovery(startAuthority);
    await logEvent('started_ok', {
      enabled: !!state?.enabled,
      trackingMode: state?.trackingMode,
      isMoving: state?.isMoving,
    });
    if (!state?.enabled) {
      await logEvent('startup_outcome', { outcome: 'failed', reason: 'sdk_not_enabled' });
      return 'failed';
    }
    if (Platform.OS === 'android') {
      const permissions = await readPermissionSnapshot({ includeNotifications: false });
      outcome = permissions.foreground !== 'granted' ? 'denied'
        : permissions.background === 'granted' ? 'background-ready' : 'foreground-only';
      if (permissions.foreground === 'denied' && startAuthority) {
        await stop('permission', 'startup_os_permission', startAuthority);
      }
      if (await stopIfObsolete()) return 'failed';
    }
    await logEvent('startup_outcome', { outcome });
    if (await stopIfObsolete()) return 'failed';
    if (Platform.OS === 'android' && outcome !== 'denied') {
      if (outcome !== 'background-ready') {
        // Undetermined background permission cannot revoke an established
        // tracker. A successfully read denial is affirmative withdrawal.
        const permission = await readPermissionSnapshot({ includeNotifications: false });
        if (permission.background === 'denied' && startAuthority) {
          await stop('permission', 'startup_background_permission', startAuthority);
        }
      }
      if (await stopIfObsolete()) return 'failed';
      // Recovery owns the session, not the cancellable reconciliation effect.
      cachedConfig = { ...cfg, isCurrent: cfg.isOwnerCurrent ?? cfg.isCurrent };
      attachBatteryListeners();
      void pushBatteryUpdate('startup');
    }
    return outcome;
  } catch (e: any) {
    await logEvent('start_error', {
      error: String(e?.message || e),
    });
    await logEvent('startup_outcome', { outcome: 'failed', reason: 'native_start_failed' });
    return 'failed';
  }
}

/** Stop the engine.  Logs the outcome. */
export function stop(
  reason: RevocationReason = 'stopped', caller = 'explicit_revocation', expected?: TrackingAuthority,
): Promise<void> {
  if (Platform.OS !== 'android') return stopConfiguredEngine();
  if (expected) {
    const shutdown = revokeTrackingIntentIfCurrent(expected, reason, async () => {
      // Only successful native CAS may invalidate this runtime or touch the SDK.
      engineGeneration += 1;
      cachedConfig = null;
      recordTrackingEvidence('stop_requested', { caller, reason,
        generation: expected.generation, authorization: 'REVOKED' });
      void logEvent('tracking_authority_boundary', { caller, reason, authorization: 'REVOKED' }).catch(() => {});
      await interruptEngineStop();
      const lib = bgGeo();
      if (typeof lib?.destroyLocations === 'function') await lib.destroyLocations();
    }).then(() => {});
    pendingAndroidShutdown = shutdown;
    void shutdown.then(
      () => { if (pendingAndroidShutdown === shutdown) pendingAndroidShutdown = null; },
      () => { /* preserve failed cleanup barrier */ },
    );
    return shutdown;
  }
  // Invalidate synchronously, even when a native start is still awaiting its
  // callback or a permission disclosure is keeping the permission queue busy.
  engineGeneration += 1;
  cachedConfig = null;
  let revocation: Promise<void>;
  try { revocation = revokeTrackingIntent(reason); }
  catch (error) { revocation = Promise.reject(error); }
  recordTrackingEvidence('stop_requested', { caller, reason, generation: engineGeneration, authorization: 'REVOKED' });
  void logEvent('tracking_authority_boundary', { caller, reason, authorization: 'REVOKED' }).catch(() => {});
  // Deliberately do NOT enter either FIFO. Pending native startup remains
  // quarantined, but shutdown takes effect now and its late completion is fenced.
  const revokedGeneration = trackingIntentEpoch();
  const shutdown = withConfirmedTrackingShutdown(async () => {
    const stopping = interruptEngineStop();
    await Promise.all([revocation, stopping]);
    // Shared SDK offline records must never be replayed under a new URL/owner.
    const lib = bgGeo();
    if (typeof lib?.destroyLocations === 'function') await lib.destroyLocations();
    completeNativeTrackingShutdown(revokedGeneration);
  });
  pendingAndroidShutdown = shutdown;
  void shutdown.then(
    () => { if (pendingAndroidShutdown === shutdown) pendingAndroidShutdown = null; },
    () => { /* keep failed shutdown as a barrier; do not rebind uncertain native state */ },
  );
  return shutdown;
}

/** WorkManager and native boot/termination share the foreground lifecycle lock. */
export function recoverFromIndependentWake(
  trigger: string,
  isCurrent: () => boolean = () => true,
  onAuthorizedBattery?: (transport: AuthorizedBatteryTransport) => void,
  evidenceWakeId: string | null = null,
): Promise<string> {
  if (Platform.OS !== 'android') return Promise.resolve('not_android');
  const generation = engineGeneration;
  const expected = readTrackingAuthority();
  const diagnostic = operationOrigin(
    trigger.startsWith('sdk-') ? 'sdk-headless' : trigger === 'workmanager' ? 'workmanager'
      : trigger.includes('patrol') ? 'patrol' : trigger === 'js-position' ? 'foreground-position' : 'independent-other',
    evidenceWakeId, expected?.generation,
  );
  diagnostic.ownershipPriority = ['sdk-motionchange', 'sdk-activitychange'].includes(trigger) ? 'motion' : 'other';
  const recovery = (async () => {
    const verdict = await evaluateWakeAuthorization(() => generation === engineGeneration && isCurrent(),
      originPhase(diagnostic, 'initial-ownership'), generation);
    recordEvidence('gps', 'authorization_result', evidenceWakeId, {
      accepted: verdict.state === 'AUTHORIZED', reason: verdict.source, source: trigger, generation,
    });
    deepStage(diagnostic, 'authorization_result_published', { reason: verdict.source });
    recordTrackingEvidence('wake_authorization', { source: trigger, authorization: verdict.state, reason: verdict.source });
    if (generation !== engineGeneration || !isCurrent()) return 'obsolete_owner';
    if (verdict.state === 'UNKNOWN') return verdict.source;
    const revoked = await trackingIsRevoked();
    if (generation !== engineGeneration || !isCurrent()) return 'obsolete_owner';
    const latest = readTrackingAuthority();
    if (!expected || latest?.owner !== expected.owner || latest?.generation !== expected.generation) return 'obsolete_owner';
    if (revoked) {
      // Known withdrawal must reach native shutdown BEFORE permissions, network,
      // battery work, or either FIFO. Invalidate any pending native completion.
      if (!expected.revoked) await stop('consent', 'wake_legacy_consent_withdrawal', expected);
      else {
        await withConfirmedTrackingShutdown(async () => {
          engineGeneration += 1;
          cachedConfig = null;
          await interruptEngineStop();
          const lib = bgGeo();
          if (typeof lib?.destroyLocations === 'function') await lib.destroyLocations();
          completeNativeTrackingShutdown(expected.generation);
        }, expected);
      }
      const shutdownGeneration = engineGeneration;
      const transport = await authorizeRevokedBatteryTransport(
        () => shutdownGeneration === engineGeneration && isCurrent(),
        diagnostic,
      );
      if (transport) onAuthorizedBattery?.(transport);
      return 'tracking_revoked';
    }
    deepStage(diagnostic, 'recovery_permissions_entered');
    const permissions = await readPermissionSnapshot({ includeNotifications: false });
    deepStage(diagnostic, 'recovery_permissions_completed');
    if (generation !== engineGeneration || !isCurrent()) return 'obsolete_owner';
    if (permissions.foreground !== 'granted' || permissions.background !== 'granted') {
      // A wake must enforce withdrawal even if another wake owns a stalled FIFO.
      if (permissions.foreground !== 'denied' && permissions.background !== 'denied') return 'permission_unverified';
      if (expected) await stop('permission', trigger, expected);
      const shutdownGeneration = engineGeneration;
      const transport = await authorizeRevokedBatteryTransport(
        () => shutdownGeneration === engineGeneration && isCurrent(),
        diagnostic,
      );
      if (transport) onAuthorizedBattery?.(transport);
      return 'permission_denied';
    }
    deepStage(diagnostic, 'recovery_second_ownership_entered');
    const ownership = await verifyWakeOwnership(() => generation === engineGeneration && isCurrent(),
      originPhase(diagnostic, 'second-ownership'));
    deepStage(diagnostic, 'recovery_second_ownership_completed');
    if (generation !== engineGeneration || !isCurrent()) return 'obsolete_owner';
    if (ownership !== 'allowed') {
      if (['session_rejected', 'invalid_owner', 'sharing_disabled'].includes(ownership)) {
        if (expected) await stop(ownership === 'sharing_disabled' ? 'consent'
          : ownership === 'session_rejected' ? 'signout' : 'stopped', trigger, expected);
      }
      return ownership;
    }
    deepStage(diagnostic, 'recovery_fifo_entered');
    return serializeEngineOperation(async () => {
    deepStage(diagnostic, 'recovery_admitted');
    const lib = bgGeo();
    if (!lib) return 'native_unavailable';
    try {
      // Adopt legacy intent before capturing the native operation fence's policy
      // stamp. The migration itself is read-only with respect to the SDK.
      await migrateLegacyTrackingIntent(lib, () => generation === engineGeneration && isCurrent(), diagnostic);
      if (generation !== engineGeneration || !isCurrent()) return 'obsolete_owner';
      const epoch = trackingIntentEpoch();
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const { getCurrentToken } = require('./api') as typeof import('./api');
      const token = await getCurrentToken();
      const owned = await ownedNativeSdk(lib, () => generation === engineGeneration && isCurrent(), epoch, token);
      const result = await recoverUnexpectedlyDisabledTracking(
        owned, () => generation === engineGeneration && isCurrent(), onAuthorizedBattery,
        async () => {
          if (!isReady) {
            attachSdkListeners(lib);
            await owned.ready({ reset: false });
            if (generation !== engineGeneration || !isCurrent()) return;
            isReady = true;
            await logEvent('ready_ok', { source: 'independent-runtime', callbacksRegistered: true });
          }
        },
        diagnostic,
        // Open app, high-priority recovery push, or a battery-exempt app.
        async () => {
          if (AppState.currentState === 'active' || trigger === 'silent-refresh-push') return true;
          try { return await lib.deviceSettings.isIgnoringBatteryOptimizations() === true; }
          catch { return false; }
        },
      );
      await logEvent('independent_tracking_recovery', { trigger, result });
      recordEvidence('gps', 'authorization_result', evidenceWakeId, {
        source: trigger, generation,
        accepted: ['already_enabled', 'restarted', 'cooldown'].includes(result),
        reason: ['already_enabled', 'restarted', 'cooldown'].includes(result) ? 'allowed' : result,
      });
      return result;
    } catch (error: unknown) {
      try { recordTrackingRecoveryFailure(error, trigger); } catch { /* missing native extension is already an explicit failure */ }
      await logEvent('independent_tracking_recovery', {
        trigger, result: 'failed', error: String(error instanceof Error ? error.message : error),
      });
      return 'failed';
    }
    });
  })();
  void recovery.then(() => {
    deepStage(diagnostic, 'recovery_returned');
    originEvent(diagnostic, 'js_settled');
  }, () => {
    deepStage(diagnostic, 'recovery_rejected');
    originEvent(diagnostic, 'js_settled');
  });
  return recovery;
}

/** Cold push acquisition uses a receipt-bound upload, never foreground caches. */
export async function recoverWithOperationalReport(
  trigger: string, isCurrent: () => boolean = () => true,
  onAuthorizedBattery?: (transport: AuthorizedBatteryTransport) => void,
  evidenceWakeId: string | null = null,
) {
  const result = await recoverFromIndependentWake(trigger, isCurrent, onAuthorizedBattery, evidenceWakeId);
  const report = describeOperationalRecovery(result, readTrackingAuthority());
  // Registration maintenance does not start the SDK/FGS from a heartbeat.
  // It is native-budgeted and permission/owner-fenced, even when enabled=true.
  if (report.authorization === 'AUTHORIZED' && isCurrent()) maintainNativeMotionRecovery();
  recordTrackingEvidence('recovery_verdict', {
    source: trigger, authorization: report.authorization, outcome: report.state,
    nextEligibleAt: report.nextEligibleAt, capturedAt: report.capturedAt,
  });
  return report;
}

export async function recoverAndRefreshFromIndependentWake(
  trigger: string, shouldAcquire: () => Promise<boolean> = async () => true,
): Promise<string> {
  let transport: AuthorizedBatteryTransport | null = null;
  const report = await recoverWithOperationalReport(trigger, () => true, value => { transport = value; });
  const result = report.configurationResult;
  const proof = transport as AuthorizedBatteryTransport | null;
  // Preserve the existing refresh-push battery behavior, including for a
  // verified owner with GPS consent withdrawn. Battery never gates shutdown/GPS.
  const battery = proof ? pushBatteryUpdate('refresh-push', proof) : Promise.resolve();
  if (!proof || report.authorization !== 'AUTHORIZED') {
    await battery;
    return result;
  }
  const generation = engineGeneration;
  const epoch = trackingIntentEpoch();
  const operationRevision = engineOperationRevision;
  const location = serializeEngineOperation(async () => {
    if (generation !== engineGeneration || epoch !== trackingIntentEpoch() || !await proof.isCurrent()) {
      return 'obsolete_owner';
    }
    if (!await shouldAcquire()) return 'duplicate_refresh';
    const lib = bgGeo();
    if (!lib) return 'native_unavailable';
    await acquireAndUploadAndroidPosition(lib, proof, {
      samples: 1, timeout: 20,
      acquisitionPurpose: 'explicit',
      extras: { source: trigger },
    }, () => generation === engineGeneration && operationRevision === engineOperationRevision,
    (reason, expected) => stop(reason, 'independent_acquisition_withdrawal', expected));
    if (generation !== engineGeneration || epoch !== trackingIntentEpoch() || !await proof.isCurrent()) {
      return 'obsolete_owner';
    }
    await logEvent('independent_location_persisted', { trigger, uploadConfirmation: 'http-accepted', nativePersisted: false });
    return 'location_persisted';
  });
  const [outcome] = await Promise.all([location, battery]);
  return outcome;
}

async function stopConfiguredEngine(): Promise<void> {
  await logEvent('stop_invoked');
  const lib = bgGeo();
  if (!lib) {
    await logEvent('stop_skipped', { reason: 'native_module_unavailable' });
    return;
  }
  try {
    await lib.stop();
    await logEvent('stop_ok');
  } catch (e: any) {
    await logEvent('stop_error', { error: String(e?.message || e) });
  }
}

/**
 * Restart the engine using the most recently cached JS config.
 *
 * Android performs serialized, non-destructive service reconciliation.
 * A start request is configuration evidence, not proof of GPS recovery.
 * The pre-existing iOS stop/start behavior remains below.
 *
 * Not suitable from the HeadlessTask context — cachedConfig is always
 * null there (fresh JS context per invocation).  The HeadlessTask uses
 * lib.start() with no arguments instead, relying on the SDK's persisted
 * native config.
 *
 * Logs restart_skipped (no cached config), restart_completed (success),
 * or propagates the error from stop()/start() with its own log entries.
 */
export async function restart(): Promise<void> {
  if (Platform.OS === 'android') {
    const generation = engineGeneration;
    return serializeEngineOperation(async () => {
      await logEvent('restart_invoked');
      const cfg = cachedConfig;
      if (!cfg || generation !== engineGeneration || (cfg.isCurrent && !cfg.isCurrent())) {
        await logEvent('restart_failed', { outcome: 'failed', reason: 'no_current_owner' });
        throw new Error('Location restart has no current session/member owner');
      }
      const outcome = await startConfiguredEngine(cfg, generation);
      if (outcome !== 'background-ready') {
        await logEvent('restart_failed', { outcome });
        throw new Error(`Location restart is not background-ready: ${outcome}`);
      }
      await logEvent('service_reactivation_requested', { outcome, operationalHealth: 'unverified' });
    });
  }
  await logEvent('restart_invoked');
  if (!cachedConfig) {
    await logEvent('restart_skipped', { reason: 'no_cached_config' });
    return;
  }
  // Capture before the async gap — stop() is async and cachedConfig
  // could theoretically be cleared by a concurrent sign-out, though
  // that is extremely unlikely.  Snapshot avoids the race.
  const cfg = cachedConfig;
  await stop();
  await start(cfg);
  await logEvent('restart_completed');
}

/**
 * Update the JWT used by the native HTTP transport.  Logged.
 */
/**
 * Decode the `exp` claim from a JWT for diagnostic purposes. Returns
 * null if the token isn't a well-formed JWT. Pure JS — no crypto,
 * no verification (we're inspecting, not authenticating).
 */
function _jwtExpMs(jwt: string): number | null {
  try {
    const parts = jwt.split('.');
    if (parts.length !== 3) return null;
    // Base64URL → base64 → decode
    const payload = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    // atob is available in RN Hermes; fallback for older envs.
    // eslint-disable-next-line no-undef
    const decoded = typeof atob === 'function' ? atob(payload) : Buffer.from(payload, 'base64').toString('utf8');
    const claims = JSON.parse(decoded);
    return typeof claims?.exp === 'number' ? claims.exp * 1000 : null;
  } catch (_e) {
    return null;
  }
}

export function setAuthToken(jwt: string): Promise<void> {
  const generation = engineGeneration;
  return Platform.OS === 'android'
    ? serializeEngineOperation(() => setAuthTokenConfigured(jwt, generation))
    : setAuthTokenConfigured(jwt, generation);
}

async function setAuthTokenConfigured(jwt: string, generation: number): Promise<void> {
  const expected = readTrackingAuthority();
  const nativeLib = bgGeo();
  if (Platform.OS === 'android' && (generation !== engineGeneration
    || (cachedConfig?.isCurrent && !cachedConfig.isCurrent()))) {
    await logEvent('setAuthToken_skipped', { reason: 'ownership_lost' });
    return;
  }
  if (!nativeLib || !cachedConfig) {
    await logEvent('setAuthToken_skipped', {
      hasLib: !!nativeLib,
      hasCachedConfig: !!cachedConfig,
    });
    return;
  }
  if (Platform.OS === 'android') {
    // A new token is not proof that it still belongs to this tracking owner.
    const verdict = await evaluateWakeAuthorization(() => generation === engineGeneration
      && !!cachedConfig && (!cachedConfig.isCurrent || cachedConfig.isCurrent()),
    originPhase(operationOrigin('engine-startup'), 'token-ownership'));
    if (verdict.state !== 'AUTHORIZED') {
      if (verdict.state === 'REVOKED' && expected) {
        await stop(verdict.reason ?? 'stopped', 'token_refresh_confirmed_revocation', expected);
      }
      await logEvent('setAuthToken_skipped', { reason: verdict.source, authorization: verdict.state });
      return;
    }
  }
  const lib = Platform.OS === 'android' ? await ownedNativeSdk(
    nativeLib, () => generation === engineGeneration
      && !!cachedConfig && (!cachedConfig.isCurrent || cachedConfig.isCurrent()),
    trackingIntentEpoch(), jwt,
  ) : nativeLib;
  cachedConfig.jwt = jwt;
  // Build 53 — record the JWT's exp claim so post-mortem investigation
  // can prove whether the SDK is holding a fresh vs expired token when
  // an upload fails. Also gives us a lower-bound on "when will this
  // silently start 401ing" if the JS never refreshes it.
  const expMs = _jwtExpMs(jwt);
  const minutesUntilExpiry = expMs ? Math.round((expMs - Date.now()) / 60000) : null;
  try {
    await lib.setConfig({
      authorization: {
        strategy: 'JWT',
        accessToken: jwt,
      },
    });
    if (Platform.OS === 'android' && (generation !== engineGeneration
      || (cachedConfig?.isCurrent && !cachedConfig.isCurrent()))) {
      await logEvent('setAuthToken_skipped', { reason: 'ownership_lost' });
      return;
    }
    await logEvent('setAuthToken_ok', {
      jwt_exp_ms: expMs,
      minutes_until_expiry: minutesUntilExpiry,
      already_expired: expMs ? expMs < Date.now() : null,
    });
  } catch (e: any) {
    await logEvent('setAuthToken_error', {
      error: String(e?.message || e),
      jwt_exp_ms: expMs,
      minutes_until_expiry: minutesUntilExpiry,
    });
  }
}

/** Sync read of current engine state for diagnostics. */
export async function getState(): Promise<LocationEngineState> {
  const lib = bgGeo();
  if (!lib) {
    return {
      enabled: false,
      trackingMode: 'unknown',
      isMoving: null,
      lastSampleAt: null,
      odometerMeters: null,
    };
  }
  try {
    const state = await lib.getState();
    return {
      enabled: !!state?.enabled,
      trackingMode: state?.trackingMode === 1 ? 'location-and-geofences'
        : state?.trackingMode === 0 ? 'geofences-only' : 'unknown',
      authorization: Platform.OS === 'android'
        ? await readPermissionSnapshot({ includeNotifications: false }).then(p => p.foreground !== 'granted' ? 'denied' as const
          : p.background === 'granted' ? 'background' as const : 'foreground-only' as const)
        : undefined,
      isMoving: state?.isMoving ?? null,
      lastSampleAt: null,
      odometerMeters: state?.odometer ?? null,
    };
  } catch (e: any) {
    await logEvent('getState_error', { error: String(e?.message || e) });
    return {
      enabled: false,
      trackingMode: 'unknown',
      isMoving: null,
      lastSampleAt: null,
      odometerMeters: null,
    };
  }
}

/** Available — true if the native module is loaded (i.e. not web). */
export function isAvailable(): boolean {
  return bgGeo() !== null;
}

/**
 * Explicit refresh uses native intent admission, never the ordinary stationary
 * hour. Automatic patrol callers must pass 'recovery'. Android success means a
 * fresh persist:false fix was receipt-confirmed by the existing HTTP endpoint.
 */
export async function requestFreshLocation(source = 'explicit-refresh',
  acquisitionPurpose: GPSAcquisitionPurpose = 'explicit'): Promise<void> {
  const lib = bgGeo();
  if (!lib) {
    await logEvent('requestFreshLocation_skipped', { reason: 'native_module_unavailable' });
    return;
  }
  await logEvent('requestFreshLocation_invoked');
  try {
    await acquireGuardedPosition(lib, {
      samples: 1,
      acquisitionPurpose,
      persist: true,
      timeout: 30,
      extras: { source },
    });
    await logEvent('requestFreshLocation_ok');
  } catch (e: any) {
    await logEvent('requestFreshLocation_error', { error: String(e?.message || e) });
    throw e;
  }
}

/**
 * Aggregate diagnostics payload for the Diagnostics screen.
 * Combines the in-memory engine state with the persisted ring buffer.
 */
export async function getEngineDiagnostics(): Promise<{
  available: boolean;
  state: LocationEngineState;
  log: EngineLogEvent[];
}> {
  const state = await getState();
  if (isAvailable()) {
    const authority = readTrackingAuthority();
    await logEvent('sdk_state_observed', { enabled: state.enabled,
      generation: authority?.generation, owner: authority?.owner,
      consentGeneration: getVerifiedConsentGeneration?.(authority?.owner ?? '') ?? 0 });
  }
  return {
    available: isAvailable(),
    state,
    log: await getEngineLog(),
  };
}

// ============================================================
//  Battery Optimization helpers — Android only.
//
//  Wrappers around BackgroundGeolocation.deviceSettings so
//  diagnostics.tsx does not need to import the SDK directly.
//
//  SDK contract (from installed DeviceSettings.d.ts):
//    isIgnoringBatteryOptimizations() → Promise<boolean>
//    showIgnoreBatteryOptimizations() → Promise<DeviceSettingsRequest>
//    showPowerManager()               → Promise<DeviceSettingsRequest>
//    show(request)                    → Promise<boolean>
//
//  showIgnoreBatteryOptimizations() and showPowerManager() do NOT
//  open Settings automatically — they return a DeviceSettingsRequest
//  with metadata (manufacturer, model, seen, lastSeenAt).  Call
//  deviceSettings.show(request) after obtaining user consent to open
//  the actual screen.
//
//  showPowerManager() throws on stock-Android / Pixel devices that
//  have no OEM power-manager screen.  This is documented behaviour;
//  always wrap in try/catch and treat the throw as "not available".
//
//  The SDK docs note: "In most cases the plugin will perform normally
//  with battery optimizations. Direct users to ignore optimizations
//  only as a last resort for background issues."
// ============================================================

export type DeviceSettingsRequest = {
  manufacturer: string;
  model: string;
  version: string;
  seen: boolean;
  lastSeenAt: Date;
  action: string;
};

/**
 * Returns true if Android is currently ignoring battery optimizations
 * for this app (i.e. the app is in the "Unrestricted" battery bucket).
 * Returns null on iOS / web or if the SDK is unavailable.
 */
export async function checkBatteryOptimization(): Promise<boolean | null> {
  if (Platform.OS !== 'android') return null;
  const lib = bgGeo();
  if (!lib) {
    void logEvent('battery_opt_check_failed', {
      fn: 'checkBatteryOptimization',
      reason: 'SDK_NOT_READY',
    });
    return null;
  }
  try {
    return await lib.deviceSettings.isIgnoringBatteryOptimizations();
  } catch (e: any) {
    void logEvent('battery_opt_check_failed', {
      fn: 'checkBatteryOptimization',
      reason: 'METHOD_THROW',
      error: String(e?.message || e),
    });
    return null;
  }
}

/**
 * Returns a DeviceSettingsRequest for the Android "Ignore Battery
 * Optimizations" settings screen.  Does NOT open the screen — call
 * showDeviceSettingsScreen(request) after user consent.
 * Returns null if the SDK or screen is unavailable.
 */
export async function requestShowIgnoreBatteryOptimizations(): Promise<DeviceSettingsRequest | null> {
  if (Platform.OS !== 'android') return null;
  const lib = bgGeo();
  if (!lib) {
    void logEvent('battery_opt_check_failed', {
      fn: 'requestShowIgnoreBatteryOptimizations',
      reason: 'SDK_NOT_READY',
    });
    return null;
  }
  try {
    return (await lib.deviceSettings.showIgnoreBatteryOptimizations()) as DeviceSettingsRequest;
  } catch (e: any) {
    void logEvent('battery_opt_check_failed', {
      fn: 'requestShowIgnoreBatteryOptimizations',
      reason: 'METHOD_THROW',
      error: String(e?.message || e),
    });
    return null;
  }
}

/**
 * Returns a DeviceSettingsRequest for the OEM vendor power manager
 * (Samsung "Device Care", Huawei "App Launch", etc.).
 * Returns null on stock Android / Pixel devices — the SDK throws when
 * no OEM screen exists, which is expected and not an error.
 */
export async function requestShowPowerManager(): Promise<DeviceSettingsRequest | null> {
  if (Platform.OS !== 'android') return null;
  const lib = bgGeo();
  if (!lib) {
    void logEvent('battery_opt_check_failed', {
      fn: 'requestShowPowerManager',
      reason: 'SDK_NOT_READY',
    });
    return null;
  }
  try {
    return (await lib.deviceSettings.showPowerManager()) as DeviceSettingsRequest;
  } catch (e: any) {
    // Throwing here is expected on stock-Android / Pixel devices that have no
    // OEM power-manager screen.  Log it so we can distinguish "not available on
    // this device" (normal) from an unexpected SDK error (worth investigating).
    void logEvent('battery_opt_power_manager_not_available', {
      fn: 'requestShowPowerManager',
      reason: 'METHOD_THROW',
      error: String(e?.message || e),
    });
    return null;
  }
}

/**
 * Opens the settings screen described by a DeviceSettingsRequest.
 * Only call this after the user has confirmed an explanation dialog.
 */
export async function showDeviceSettingsScreen(request: DeviceSettingsRequest): Promise<boolean> {
  if (Platform.OS !== 'android') return false;
  const lib = bgGeo();
  if (!lib) return false;
  try {
    return await lib.deviceSettings.show(request);
  } catch (_e) {
    return false;
  }
}

// ============================================================
//  Module bootstrap (v1.2.2 / build 42)
// ============================================================
//
// Registers the native headless task with the Transistor SDK on the
// first import of this module — typically done by _layout.tsx at app
// startup, well before any auth flow runs.
//
// Placed at the VERY END of the file (rather than co-located with the
// `registerHeadlessTaskOnce` declaration up top) so that all
// module-level `let` / `const` bindings used by the diagnostic
// logger (LOG_KEY, LOG_MAX, logBuffer, logBufferLoaded, etc.) are
// already initialised before bootstrap runs.  If `bgGeo()` happens to
// fail on first require and `logEvent('require_failed', ...)` is
// invoked, that path now reads fully-initialised bindings instead of
// hitting a temporal-dead-zone TypeError.
registerHeadlessTaskOnce();
