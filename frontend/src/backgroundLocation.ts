/**
 * Kinnship background location service (Fix #1 + #4 of v1.2 beta).
 *
 * Spec:
 *  - Continuous foreground service while a user is logged in.
 *  - Normal interval: 5 minutes / 100 meters (battery-friendly).
 *  - SOS-active interval: 10 seconds / 5 meters (per Fix #4).
 *  - Foreground notification text: "🛡️ Kinnship is protecting your family".
 *  - Stops on logout / when background-location permission is revoked.
 *
 * Implementation:
 *  TaskManager + expo-location's startLocationUpdatesAsync.  The task
 *  runs in a separate JS context owned by the OS — survives the app
 *  being killed.  Each tick reads our SOS-active flag from AsyncStorage
 *  and decides whether to fire a high-frequency update on top of the
 *  default cadence.
 *
 * Why a separate AsyncStorage flag instead of broadcasting through
 * Zustand:  the TaskManager JS context CANNOT access in-memory React
 * state.  AsyncStorage is the only reliable channel between the
 * foreground app and the OS-owned task.  Trade-off: ~5ms read overhead
 * per tick, completely fine.
 */
import * as Location from 'expo-location';
import * as TaskManager from 'expo-task-manager';
import * as Battery from 'expo-battery';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { Platform } from 'react-native';
import { api } from './api';
import * as memberStore from './store/memberStore';
import { ensureBackgroundLocationDisclosure } from './backgroundLocationDisclosure';
import { recordLocationUploadSuccess } from './locationUploadSuccess';
import * as locationEngine from './locationEngine';

export const BG_LOCATION_TASK = 'kinnship/background-location-v1';
export const SOS_ACTIVE_KEY = '@kinnship/sos_active_v1';
export const BG_LOCATION_MEMBER_ID_KEY = '@kinnship/bg_location_member_id_v1';

// Build #55 — Location Sharing (privacy) opt-out.  When present, the
// OS-owned task refuses to upload; this is the on-device gate so
// no coordinate ever leaves the phone.  Kept in AsyncStorage
// (the ONLY channel the detached task can read) and mirrored from
// the server preference each time the user toggles it.
export const LOCATION_SHARING_DISABLED_KEY = '@kinnship/location_sharing_off_v1';

export async function setLocationSharingEnabled(enabled: boolean): Promise<void> {
  if (Platform.OS === 'android') {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const engine = require('./locationEngine') as typeof import('./locationEngine');
    if (!enabled) {
      await Promise.all([
        engine.stop('consent', 'settings_sharing_off'),
        AsyncStorage.setItem(LOCATION_SHARING_DISABLED_KEY, '1'),
      ]);
    } else {
      await AsyncStorage.removeItem(LOCATION_SHARING_DISABLED_KEY);
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const { rearmTrackingConsent } = require('./androidTrackingRecovery') as typeof import('./androidTrackingRecovery');
      await rearmTrackingConsent();
    }
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { notifyTrackingPolicyChanged } = require('./androidTrackingRecovery') as typeof import('./androidTrackingRecovery');
    notifyTrackingPolicyChanged();
    return;
  }
  try {
    if (enabled) await AsyncStorage.removeItem(LOCATION_SHARING_DISABLED_KEY);
    else await AsyncStorage.setItem(LOCATION_SHARING_DISABLED_KEY, '1');
  } catch (_e) {}
}

export async function isLocationSharingEnabled(): Promise<boolean> {
  try {
    const v = await AsyncStorage.getItem(LOCATION_SHARING_DISABLED_KEY);
    return v !== '1';
  } catch (_e) {
    return true;
  }
}

// Cadence settings — see the doc-block above for the rationale.
// v1.2.9 — tighter cadence + accuracy.High instead of Balanced
//
// Beta testing showed the OS-owned background task was waking too
// rarely on stationary devices and (when it did wake) sometimes
// returning a cached fix.  Trade-offs intentionally accepted:
//   - Battery drain goes up (still well within Android's foreground-
//     service quota — the persistent notification keeps us alive).
//   - Network usage goes up modestly (a PUT every 2 min when moving,
//     ~same as before when stationary thanks to the 50 m floor).
const NORMAL_TIME_INTERVAL_MS = 60 * 1000;   // v1.3.2: tightened 2 min → 60 s after field testing
const NORMAL_DISTANCE_M = 50;
const SOS_TIME_INTERVAL_MS = 10 * 1000;          // 10 sec
const SOS_DISTANCE_M = 5;

// In-flight POST tracker — drop duplicates if the previous tick is still
// uploading.  Stale GPS isn't worth queuing up requests forever.
//
// v1.2.4 fix: replaced the boolean `uploadInFlight` flag with a
// timestamp-based stale check.  The boolean variant could permanently
// pin to `true` if api.put() ever hung (slow Atlas, mid-upload TCP
// reset, runaway timeout) — the finally block wouldn't fire and every
// subsequent tick would short-circuit forever.  Now: if the previous
// upload started >30 s ago we assume it died and proceed anyway.  The
// worst case is two concurrent uploads from the OS-task context,
// which is fine — the backend write is idempotent (latest-wins).
const UPLOAD_LOCK_TIMEOUT_MS = 30 * 1000;
let uploadStartedAt = 0;

// ---------- Background-task diagnostics ----------
//
// Until v1.2.4, every failure mode in this file was silently swallowed:
// task errors, missing member-ids, in-flight zombie locks, HTTP 401s
// from rotated JWTs, network failures.  We had ZERO ability to tell
// from the member's phone whether the OS task was running at the expected
// cadence, whether it was running and failing, or whether it was being
// suppressed entirely by Android Doze / iOS deferred-update gating.
//
// This rolling buffer (50 entries, oldest rolls off) is populated by
// every tick with one entry describing what happened.  The Diagnostics
// screen renders it alongside the foreground-refresh and push-refresh
// logs so support can triangulate.
//
// PRIVACY: coords are coarse-rounded to 0.01° (~1.1 km) before being
// written here, same convention as locationRefresh.ts.  The actual PUT
// upload of course uses full precision — that's the whole point.
const BG_TASK_LOG_KEY = 'kc_bg_task_log';
type BgTaskLogPhase =
  | 'tick'
  | 'task-error'
  | 'no-locs'
  | 'no-member-id'
  | 'lock-held'
  | 'upload-ok'
  | 'upload-fail'
  | 'sharing-off'
  | 'battery-sampled'  // CP1 — battery read immediately after getBatteryLevelAsync()
  | 'battery-error';  // CP1-err — getBatteryLevelAsync() threw; error field has String(e)

type BgTaskLogEntry = {
  t: number;
  phase: BgTaskLogPhase;
  // Phase-specific extra data.  Kept loosely typed because each phase
  // surfaces different fields and we don't want to bloat the union.
  err?: string;
  status?: number;
  latApprox?: number;
  lonApprox?: number;
  ageS?: number; // seconds since the GPS fix was recorded (helps detect deferred batching)
  count?: number; // locations array length when the OS batches
  // v1.2.5 fields — surface the writer identity AND any divergence
  // between the BG key (which this task uses) and the FG key (which
  // refreshLocationIfStale uses).  If they disagree, the bg task is
  // writing to a different member row than the foreground refresh,
  // which would perfectly explain the "background uploads succeed
  // but displayed location stays stale until app foreground" report.
  userId?: string | null;
  memberId?: string | null;       // member_id this BG tick actually targeted
  fgMemberId?: string | null;     // snapshot of foreground key for divergence detection
  divergent?: boolean;            // true iff fgMemberId is set AND != memberId
  // v1.2.6: PUT response coords for write-vs-read verification.
  respLat?: number;
  respLon?: number;
  writeMismatch?: boolean;
  // Battery pipeline instrumentation (CP1 + CP2).
  batteryLevel?: number | null;      // raw value from getBatteryLevelAsync()
  isCharging?: boolean | null;       // derived from getBatteryStateAsync()
  payloadIncludesBattery?: boolean;  // true iff battery_level was sent in the PUT body
};

async function appendBgLog(entry: BgTaskLogEntry): Promise<void> {
  try {
    const raw = await AsyncStorage.getItem(BG_TASK_LOG_KEY);
    const arr: BgTaskLogEntry[] = raw ? JSON.parse(raw) : [];
    arr.push(entry);
    while (arr.length > 50) arr.shift();
    await AsyncStorage.setItem(BG_TASK_LOG_KEY, JSON.stringify(arr));
  } catch (_e) {
    // We're in the OS-detached context with no UI; nothing to do.
  }
}

export async function readBgTaskLog(): Promise<BgTaskLogEntry[]> {
  try {
    const raw = await AsyncStorage.getItem(BG_TASK_LOG_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch (_e) {
    return [];
  }
}

export async function clearBgTaskLog(): Promise<void> {
  try { await AsyncStorage.removeItem(BG_TASK_LOG_KEY); } catch (_e) {}
}

function roundCoord(x: number): number {
  return Math.round(x * 100) / 100;
}

export type { BgTaskLogEntry, BgTaskLogPhase };

// Type the task payload so the body is well-typed.
type BgTaskPayload = {
  data?: {
    locations?: Location.LocationObject[];
  };
  error?: TaskManager.TaskManagerError | null;
};

async function readMemberId(): Promise<string | null> {
  try {
    return await AsyncStorage.getItem(BG_LOCATION_MEMBER_ID_KEY);
  } catch (_e) {
    return null;
  }
}

export async function setSosActive(active: boolean): Promise<void> {
  try {
    if (active) await AsyncStorage.setItem(SOS_ACTIVE_KEY, '1');
    else await AsyncStorage.removeItem(SOS_ACTIVE_KEY);
  } catch (_e) {}
}

export async function isSosActive(): Promise<boolean> {
  try {
    const v = await AsyncStorage.getItem(SOS_ACTIVE_KEY);
    return v === '1';
  } catch (_e) {
    return false;
  }
}

// ---------- The task itself ----------
//
// IMPORTANT: TaskManager.defineTask must be called at module top-level
// (not inside any React component) so the JS context registers the
// handler BEFORE the OS hands a wake-up event to the bundle.
TaskManager.defineTask(BG_LOCATION_TASK, async (payload: BgTaskPayload) => {
  const now = Date.now();
  if (payload.error) {
    // OS-level task error (permission revoked, GPS off, system kill).
    // Until v1.2.4 we only emitted console.warn — which is invisible
    // from the detached task context.  Persist it so Diagnostics can
    // surface the failure mode.
    // eslint-disable-next-line no-console
    console.warn('[bgLocation] task error:', payload.error);
    await appendBgLog({
      t: now,
      phase: 'task-error',
      err: `${payload.error?.code || ''}:${payload.error?.message || 'unknown'}`.slice(0, 80),
    });
    return;
  }
  const locs = payload?.data?.locations;
  if (!locs || locs.length === 0) {
    await appendBgLog({ t: now, phase: 'no-locs' });
    return;
  }

  const memberId = await readMemberId();
  // Build #55 — respect the Location Sharing (privacy) opt-out.  When
  // disabled we short-circuit BEFORE the network call so no coord
  // ever leaves the device.  We still log the phase for Diagnostics
  // parity, so a support tech can see "engine ticked, sharing off".
  try {
    const sharingOff =
      (await AsyncStorage.getItem(LOCATION_SHARING_DISABLED_KEY)) === '1';
    if (sharingOff) {
      await appendBgLog({ t: now, phase: 'sharing-off', count: locs.length, memberId });
      return;
    }
  } catch (_e) {}
  // v1.2.5 diagnostics: snapshot both the foreground key and the
  // cached user_id so each bg entry carries the writer identity AND
  // surfaces any divergence with the foreground member-id cache.
  // The mirror keys are kept in lock-step with locationRefresh.ts
  // (kc_my_user_id_v1 / kc_my_member_id_v1).
  const [fgMemberId, userId] = await Promise.all([
    AsyncStorage.getItem('kc_my_member_id_v1'),
    AsyncStorage.getItem('kc_my_user_id_v1'),
  ]);
  const divergent = !!fgMemberId && !!memberId && fgMemberId !== memberId;

  if (!memberId) {
    await appendBgLog({
      t: now,
      phase: 'no-member-id',
      count: locs.length,
      userId,
      memberId: null,
      fgMemberId,
      divergent: false,
    });
    return;
  }

  // Pick the freshest fix and skip the rest — the OS sometimes
  // batches multiple historical points into a single callback.
  const fresh = locs[locs.length - 1];
  if (!fresh?.coords) {
    await appendBgLog({
      t: now,
      phase: 'no-locs',
      count: locs.length,
      userId,
      memberId,
      fgMemberId,
      divergent,
    });
    return;
  }

  // Stale-lock check (replaces the v1.2.3 boolean uploadInFlight).
  if (uploadStartedAt && now - uploadStartedAt < UPLOAD_LOCK_TIMEOUT_MS) {
    await appendBgLog({
      t: now,
      phase: 'lock-held',
      ageS: Math.round((now - uploadStartedAt) / 1000),
      userId,
      memberId,
      fgMemberId,
      divergent,
    });
    return;
  }
  uploadStartedAt = now;

  // Diagnostic for the tick that actually attempts an upload: capture
  // the GPS-fix age so we can spot OS deferred-update batching.
  const gpsAgeS = fresh.timestamp ? Math.round((now - fresh.timestamp) / 1000) : undefined;

  // Battery telemetry — sampled fresh on every background heartbeat.
  // Best-effort: never blocks the upload if expo-battery is unavailable.
  let bgBatteryLevel: number | null = null;
  let bgIsCharging: boolean | null = null;
  try {
    bgBatteryLevel = await Battery.getBatteryLevelAsync();
    const bgBatteryState = await Battery.getBatteryStateAsync();
    bgIsCharging =
      bgBatteryState === Battery.BatteryState.CHARGING ||
      bgBatteryState === Battery.BatteryState.FULL;
  } catch (batteryErr) {
    // CP1-err — surface the exception so we can see exactly what the OS
    // threw.  Common causes: background runtime restriction (iOS), missing
    // permission, or the module not being compiled into this build.
    await appendBgLog({
      t: now,
      phase: 'battery-error',
      memberId,
      err: String(batteryErr),
    });
  }

  // CP1 — log immediately after sampling so we know what the OS gave us
  // before the PUT is built.  Possible outcomes:
  //   normal float (0.0–1.0): API worked, value will be sent
  //   -1: API reports "unsupported" on this platform/runtime
  //   null: API threw (see battery-error entry above) or returned null
  await appendBgLog({
    t: now,
    phase: 'battery-sampled',
    memberId,
    batteryLevel: bgBatteryLevel,
    isCharging: bgIsCharging,
    payloadIncludesBattery: bgBatteryLevel !== null && bgBatteryLevel !== -1,
  });

  try {
    const bgPayload: Record<string, unknown> = {
      latitude: fresh.coords.latitude,
      longitude: fresh.coords.longitude,
      // Provider time, never callback/HTTP time. This retired native queue has
      // no acquisition-lifetime proof; it cannot adopt a renewed consent.
      ...(Number.isFinite(fresh.timestamp) && fresh.timestamp > 0
        ? { timestamp: new Date(fresh.timestamp).toISOString() } : {}),
      consent_generation: 0,
    };
    if (bgBatteryLevel !== null) bgPayload.battery_level = bgBatteryLevel;
    if (bgIsCharging !== null) bgPayload.is_charging = bgIsCharging;
    const resp = await api.put(`/members/${memberId}/location`, bgPayload);
    await recordLocationUploadSuccess();
    // v1.2.6: capture the backend's post-write view of the row to
    // detect partial / wrong-doc writes from the OS-task context.
    const rd: any = resp?.data || {};
    let respLat: number | undefined;
    let respLon: number | undefined;
    let writeMismatch = false;
    if (typeof rd.latitude === 'number') respLat = rd.latitude;
    if (typeof rd.longitude === 'number') respLon = rd.longitude;
    if (typeof respLat === 'number' && typeof respLon === 'number') {
      writeMismatch =
        Math.abs(respLat - fresh.coords.latitude) > 5e-5 ||
        Math.abs(respLon - fresh.coords.longitude) > 5e-5;
    }
    // Build 48 — close data-integrity gap: upsert the post-write
    // Member doc into the canonical store so the senior's local
    // memberStore stays in lockstep with the backend without
    // requiring her to foreground the app.
    if (rd && rd.id) {
      try { memberStore.upsertOne(rd); } catch (_e) {}
    }
    await appendBgLog({
      t: now,
      phase: 'upload-ok',
      latApprox: roundCoord(fresh.coords.latitude),
      lonApprox: roundCoord(fresh.coords.longitude),
      ageS: gpsAgeS,
      count: locs.length,
      userId,
      memberId,
      fgMemberId,
      divergent,
      respLat: typeof respLat === 'number' ? roundCoord(respLat) : undefined,
      respLon: typeof respLon === 'number' ? roundCoord(respLon) : undefined,
      writeMismatch,
      // CP2 — confirm what was actually in the PUT payload.
      batteryLevel: bgBatteryLevel,
      isCharging: bgIsCharging,
      payloadIncludesBattery: bgBatteryLevel !== null,
    });
  } catch (e: any) {
    // Silent in terms of UI — but persist the failure so we can
    // diagnose JWT-rotation 401s, network drops, 5xx, etc.
    const status = e?.response?.status;
    await appendBgLog({
      t: now,
      phase: 'upload-fail',
      status: status || undefined,
      err: status ? `http_${status}` : `network_${(e?.message || 'unknown').slice(0, 40)}`,
      ageS: gpsAgeS,
      count: locs.length,
      userId,
      memberId,
      fgMemberId,
      divergent,
    });
  } finally {
    uploadStartedAt = 0;
  }
});

/**
 * Start the foreground service.  Idempotent — calling repeatedly is
 * safe; OS keeps a single instance.  Returns `true` on success,
 * `false` if the user denied any required permission.
 *
 * Caller is responsible for showing a contextual permission rationale
 * BEFORE invoking this (see handle_permissions_contract).
 */
export async function startBackgroundLocation(memberId: string, interactive = true): Promise<boolean> {
  if (Platform.OS === 'web') return false;
  // The legacy task is a fallback only. Guard at the lowest public entry
  // point so bootstrap, settings, and SOS cadence changes cannot bypass
  // engine exclusivity on a Transistor-capable binary.
  if (locationEngine.isAvailable()) {
    await stopBackgroundLocation();
    return false;
  }
  // Persist the member-id keyed used by the OS-task to know whose
  // record to update.  Read fresh on every tick to handle account
  // switches without restarting the service.
  await AsyncStorage.setItem(BG_LOCATION_MEMBER_ID_KEY, memberId);

  const fg = await Location.getForegroundPermissionsAsync();
  if (Platform.OS === 'android' && !interactive && fg.status !== 'granted') return false;
  if (fg.status !== 'granted') {
    const req = await Location.requestForegroundPermissionsAsync();
    if (req.status !== 'granted') return false;
  }
  const bg = await Location.getBackgroundPermissionsAsync();
  if (bg.status !== 'granted') {
    if (Platform.OS === 'android' && !interactive) return false;
    // Google Play prominent disclosure: this must appear immediately before
    // Android's background-location prompt, including when this function is
    // reached from the root bootstrap or an SOS cadence restart.
    await ensureBackgroundLocationDisclosure();
    const req = await Location.requestBackgroundPermissionsAsync();
    if (req.status !== 'granted') return false;
  }

  // If a sister task is already running, just refresh its options to
  // pick up any cadence change.
  const sosNow = await isSosActive();
  const opts = sosNow
    ? { timeIntervalMs: SOS_TIME_INTERVAL_MS, distanceM: SOS_DISTANCE_M }
    : { timeIntervalMs: NORMAL_TIME_INTERVAL_MS, distanceM: NORMAL_DISTANCE_M };

  const already = await Location.hasStartedLocationUpdatesAsync(BG_LOCATION_TASK);
  if (already) {
    // Soft-restart with new options so cadence updates propagate.
    try {
      await Location.stopLocationUpdatesAsync(BG_LOCATION_TASK);
    } catch (_e) {}
  }

  await Location.startLocationUpdatesAsync(BG_LOCATION_TASK, {
    // v1.2.9: was Accuracy.Balanced for non-SOS — which the OS could
    // satisfy with a cached/network fix several minutes old.  Switch
    // to Accuracy.High so passive tracking forces a fresh GPS fix
    // just like SOS does (which testers reported as "always
    // accurate" — the difference is exactly the accuracy preset).
    accuracy: sosNow ? Location.Accuracy.BestForNavigation : Location.Accuracy.High,
    timeInterval: opts.timeIntervalMs,
    distanceInterval: opts.distanceM,
    deferredUpdatesInterval: opts.timeIntervalMs,
    showsBackgroundLocationIndicator: true,  // iOS blue bar
    pausesUpdatesAutomatically: false,
    foregroundService: Platform.OS === 'android'
      ? {
          notificationTitle: 'Kinnship',
          notificationBody: '🛡️ Kinnship is protecting your family',
          notificationColor: '#1B5E35',
          // killServiceOnDestroy intentionally NOT set — the default
          // (true) is what we want; if the app is force-stopped from
          // recents, the service goes with it, which is expected
          // Android behavior and matches Life360.
        }
      : undefined,
  });
  return true;
}

/** Stop the foreground service. Idempotent; returns true once stopped. */
export async function stopBackgroundLocation(): Promise<boolean> {
  try {
    const running = await Location.hasStartedLocationUpdatesAsync(BG_LOCATION_TASK);
    if (running) await Location.stopLocationUpdatesAsync(BG_LOCATION_TASK);
    const stillRunning = await Location.hasStartedLocationUpdatesAsync(BG_LOCATION_TASK);
    if (stillRunning) return false;
  } catch (_e) {
    return false;
  }
  try {
    await AsyncStorage.removeItem(BG_LOCATION_MEMBER_ID_KEY);
    await AsyncStorage.removeItem(SOS_ACTIVE_KEY);
  } catch (_e) {}
  return true;
}

/**
 * Bump the task to high-frequency SOS cadence.  Call when this device's
 * user triggers SOS.  Caller is responsible for calling endSosBoost()
 * when SOS is resolved.
 *
 * Auto-revert: also start a 30-min watchdog that ends the boost even
 * if the resolve event never fires — guards against zombie SOS.
 */
let sosWatchdog: ReturnType<typeof setTimeout> | null = null;
export async function beginSosBoost(): Promise<void> {
  if (locationEngine.isAvailable()) {
    // SOS was already accepted; acquisition cannot gate its fanout. Reuse
    // guarded native acquisition/upload, never competing legacy tracking.
    await locationEngine.requestFreshLocation('sos', 'explicit');
    return;
  }
  await setSosActive(true);
  const memberId = await readMemberId();
  if (memberId) {
    // Restart updates with the SOS cadence.
    await startBackgroundLocation(memberId);
  }
  if (sosWatchdog) clearTimeout(sosWatchdog);
  sosWatchdog = setTimeout(() => {
    void endSosBoost();
  }, 30 * 60 * 1000);
}

export async function endSosBoost(): Promise<void> {
  await setSosActive(false);
  if (sosWatchdog) {
    clearTimeout(sosWatchdog);
    sosWatchdog = null;
  }
  const memberId = await readMemberId();
  if (memberId) {
    await startBackgroundLocation(memberId);
  }
}
