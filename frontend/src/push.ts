import { useEffect, useRef, useState } from 'react';
import * as Notifications from 'expo-notifications';
import { notificationPermission } from './permissionCoordinator';
import * as TaskManager from 'expo-task-manager';
import * as Device from 'expo-device';
import Constants from 'expo-constants';
import { AppState, Platform } from 'react-native';
import { api, migrateTokenForBackgroundActions } from './api';
import {
  handleMedicationAction,
  replayPendingMedicationAcknowledgments,
} from './medicationAcknowledgment';
import { handleSilentLocationRecoveryPush } from './locationRecoveryPush';
import { billingCoverageAllows } from './billingCoverage';

// Hardcoded fallback in case Constants.expoConfig is unavailable (this happens
// in some standalone build configurations). Keep in sync with app.json →
// extra.eas.projectId. Without a projectId, getExpoPushTokenAsync() throws on
// FCM/APNs builds and push tokens never register.
const HARDCODED_EAS_PROJECT_ID = '11cb65a8-eab0-4745-9b4a-7b8964805381';
const WELFARE_CHECK_TASK = 'KINNSHIP_WELFARE_CHECK_RESPONSE';

export async function handleWelfareCheckAction(response: any): Promise<boolean> {
  const actionId = response?.actionIdentifier;
  if (actionId !== 'IM_OK') return false;

  const notification = response?.notification;
  const data: any = notification?.request?.content?.data || {};
  const notificationId: string | undefined = notification?.request?.identifier;
  const requestId: string | undefined = data.request_id;
  const memberId: string | undefined = data.member_id;

  if (requestId && memberId) {
    await api.post(`/members/${memberId}/welfare-check-response`, {
      request_id: requestId,
    });
  }
  if (notificationId) {
    await Notifications.dismissNotificationAsync(notificationId).catch(() => {});
  }
  return true;
}

// Expo invokes registered notification tasks for action-button responses while
// the app is backgrounded or terminated. The foreground listener below uses
// the same idempotent backend endpoint, so either delivery path is safe.
if (Platform.OS !== 'web') {
  migrateTokenForBackgroundActions().catch((error) => {
    console.warn('[push] Could not upgrade notification-action token access', error);
  });
  if (!TaskManager.isTaskDefined(WELFARE_CHECK_TASK)) {
    TaskManager.defineTask(WELFARE_CHECK_TASK, async ({ data, error }: any) => {
      if (error) return;
      if (await handleSilentLocationRecoveryPush(data)) return;
      // Expo has delivered both a direct NotificationResponse and a wrapped
      // { response } shape across SDK/OEM combinations.  Keep welfare and
      // medication actions in this one registered task, while sharing only
      // medication persistence with the live listener.
      const response = data?.actionIdentifier ? data : data?.response;
      if (response?.actionIdentifier === 'IM_OK') {
        await handleWelfareCheckAction(response);
      } else {
        await handleMedicationAction(data);
      }
    });
  }
  Notifications.registerTaskAsync(WELFARE_CHECK_TASK).catch(() => {});
}

export type PushStatus =
  | { state: 'unknown' }
  | { state: 'unsupported'; reason: string }
  | { state: 'permission_denied' }
  | { state: 'no_project_id' }
  | { state: 'token_error'; error: string }
  | { state: 'api_error'; error: string }
  | { state: 'registered'; token: string };

let lastStatus: PushStatus = { state: 'unknown' };
const listeners = new Set<(s: PushStatus) => void>();
function setStatus(s: PushStatus) {
  lastStatus = s;
  listeners.forEach((cb) => cb(s));
}
export function getPushStatus(): PushStatus {
  return lastStatus;
}
export function subscribePushStatus(cb: (s: PushStatus) => void): () => void {
  listeners.add(cb);
  cb(lastStatus);
  return () => listeners.delete(cb);
}

// ---------- Push-token freshness tracking ----------
//
// v1.2.1 fix: member SOS deliveries were silently failing after
// extended idle periods (multi-day phone-on-charger overnight runs).
// Root cause: Expo/FCM occasionally rotates the device push token,
// AND the JS process can stay alive across days without any
// useEffect re-running — so `registerForPushNotifications()` (which
// is wired to user.id changes only) never re-fires. The backend
// keeps a stale token, and our push.send to that token gets dropped
// silently at the Expo relay.
//
// Mitigation: on every app-foreground transition (while signed in),
// we silently re-register. Throttled to once every 30 minutes so a
// user who background-foregrounds the app rapidly doesn't hammer
// Expo + our /auth/push-token endpoint. A successful re-register
// always replaces the server-side token via wipe-and-set logic
// (already in place — see "Fixed Push Token accumulation"), so even
// a no-op rotation is a net positive: it refreshes the server's
// view of the token's last-seen timestamp.
const PUSH_TOKEN_REFRESH_INTERVAL_MS = 30 * 60 * 1000; // 30 min
let lastPushTokenSyncAt = 0;

export function getLastPushTokenSyncAt(): number {
  return lastPushTokenSyncAt;
}

/**
 * Conservative refresh wrapper. Self-throttled to once per 30 min.
 *
 * Flow (v1.2.1+):
 *   1. Throttle: bail if last attempt was < 30 min ago.
 *   2. Permission check (no prompt — silent).
 *   3. Fetch current device push token from Expo.
 *   4. COMPARE against the in-memory cached token.
 *      - Same → record a no-op diagnostic entry (rotated=false,
 *        wrote=false) and bail. NO backend write.
 *      - Different (or no cache) → POST to /auth/push-token,
 *        update lastStatus, record diagnostic entry with
 *        rotated=true, wrote=true.
 *
 * This means a healthy device whose Expo token is stable across
 * days will generate ZERO backend writes from foreground refreshes
 * after the initial registration. We still update the throttle
 * timestamp on every attempt so the next attempt waits another
 * 30 min — burst-foregrounding does not hammer Expo's token
 * service either.
 *
 * Errors are swallowed and recorded so a flaky Expo lookup never
 * breaks the foreground transition.
 */
export async function refreshPushTokenIfStale(reason: string): Promise<void> {
  try {
    if (Platform.OS === 'web' || !Device.isDevice) return;

    const now = Date.now();
    // Throttle attempts (regardless of outcome) to once per 30 min.
    if (lastPushTokenSyncAt > 0 && now - lastPushTokenSyncAt < PUSH_TOKEN_REFRESH_INTERVAL_MS) {
      return;
    }

    // Permission must already be granted — never prompt from a
    // foreground transition. If revoked, the existing
    // `registerForPushNotifications` path on next user.id change
    // (or the Settings retry button) will surface the state.
    const { status } = await Notifications.getPermissionsAsync();
    if (status !== 'granted') return;

    const projectId =
      process.env.EXPO_PUBLIC_EAS_PROJECT_ID ||
      Constants?.expoConfig?.extra?.eas?.projectId ||
      (Constants as any)?.easConfig?.projectId ||
      HARDCODED_EAS_PROJECT_ID;
    if (!projectId || projectId === 'REPLACE_WITH_EAS_PROJECT_ID') return;

    let currentToken: string;
    try {
      const r = await Notifications.getExpoPushTokenAsync({ projectId });
      currentToken = r.data;
    } catch (_e) {
      // Network or Expo-side failure — leave existing state alone,
      // try again next foreground.
      lastPushTokenSyncAt = now; // honour throttle so we don't retry-loop
      return;
    }
    if (!currentToken) return;

    const cachedToken = lastStatus.state === 'registered' ? lastStatus.token : null;
    const rotated = !!cachedToken && cachedToken !== currentToken;
    const isFirst = !cachedToken;

    let wrote = false;
    if (rotated || isFirst) {
      // Token genuinely changed (or we never had one cached) — write.
      try {
        await api.post('/auth/push-token', { token: currentToken, platform: Platform.OS });
        setStatus({ state: 'registered', token: currentToken });
        wrote = true;
      } catch (_e) {
        // Backend write failed — keep old cached state. Next attempt
        // will retry after the throttle window.
        lastPushTokenSyncAt = now;
        return;
      }
    }
    // No-op or success: in either case the throttle clock resets.
    lastPushTokenSyncAt = now;

    // Diagnostic log — capture every attempt (including no-ops) so
    // we can confirm the refresh is firing on the member's device even
    // when nothing rotated.
    try {
      // eslint-disable-next-line @typescript-eslint/no-var-requires
      const AsyncStorage = require('@react-native-async-storage/async-storage').default;
      const raw = await AsyncStorage.getItem('kc_push_refresh_log');
      const arr: any[] = raw ? JSON.parse(raw) : [];
      arr.push({
        t: now,
        reason,
        rotated,
        wrote,
        // Token suffix only — never log the full token.
        tokenSuffix: currentToken.slice(-6),
      });
      while (arr.length > 30) arr.shift();
      await AsyncStorage.setItem('kc_push_refresh_log', JSON.stringify(arr));
    } catch (_e) {}
  } catch (_e) {
    // Never let a refresh failure crash the foreground transition.
  }
}

// In-foreground notification display behavior. shouldShowBanner=true ensures
// the heads-up appears even when the app is open in the foreground.
Notifications.setNotificationHandler({
  handleNotification: async (n) => {
    // v1.3.3 — log EVERY notification observation so Diagnostics can
    // pinpoint which payload / channel produced an audible alert.
    // Best-effort, never blocks the handler.
    try {
      const content: any = n?.request?.content || {};
      const data: any = content?.data || {};
      const trigger: any = (n?.request as any)?.trigger || {};
      // Lazy require keeps this file's import graph stable.
      // eslint-disable-next-line @typescript-eslint/no-require-imports, @typescript-eslint/no-var-requires
      const { logNotification } = require('./notificationLog');
      logNotification({
        at: Date.now(),
        source: 'foreground-handler',
        channelId:
          data?.channelId ??
          (trigger?.remoteMessage?.notification?.channelId) ??
          (content?.android?.channelId) ??
          null,
        sound: content?.sound ?? null,
        priority:
          (content?.priority as any) ??
          (data?._priority as any) ??
          null,
        title: content?.title ?? null,
        body: content?.body ?? null,
        vibrate: Array.isArray(content?.vibrationPattern)
          ? content.vibrationPattern.some((v: number) => v > 0)
          : null,
        type: data?.type ?? null,
        requestId: data?._requestId ?? null,
        raw: {
          data,
          contentSound: content?.sound,
        },
      });
    } catch (_e) { /* swallow */ }

    // v1.3.0 — silent pull-on-stale.  When a family member opens this
    // device's owner's screen and their data is stale, the backend
    // sends a data-only push with type=request_location_refresh.
    // The point of the architecture is that this is INVISIBLE — no
    // sound, no banner, no tray entry, no badge bump.  The receiving
    // listener in subscribeNotifications() handles the work.
    try {
      const data: any = n?.request?.content?.data || {};
      if (data?.type === 'request_location_refresh') {
        return {
          shouldShowBanner: false,
          shouldShowList: false,
          shouldPlaySound: false,
          shouldSetBadge: false,
          priority: Notifications.AndroidNotificationPriority.MIN,
        };
      }
    } catch (_e) {}

    // Build #56 — Blank notification defense (client-side belt).
    //
    // If a push somehow arrives with NO visible content (title and body
    // both empty/whitespace) but ISN'T flagged as a known silent type
    // (e.g. a legacy 'request_location_refresh' variant that dropped
    // its type field, or a bad third-party pass-through), suppress it
    // instead of letting the OS fall back to the app-initial "K"
    // ghost.  Server-side we already reject this in expo_push.py; the
    // client-side gate is defense in depth.
    try {
      const content: any = n?.request?.content || {};
      const t = String(content?.title ?? '').trim();
      const b = String(content?.body ?? '').trim();
      if (t.length < 1 && b.length < 1) {
        return {
          shouldShowBanner: false,
          shouldShowList: false,
          shouldPlaySound: false,
          shouldSetBadge: false,
          priority: Notifications.AndroidNotificationPriority.MIN,
        };
      }
    } catch (_e) {}
    return {
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
      shouldSetBadge: true,
      priority: Notifications.AndroidNotificationPriority.MAX,
    };
  },
});

// ---------- Notification Categories (action buttons) ----------
//
// Categories must be registered BEFORE the first push that references one
// arrives. We register on app startup via ensureNotificationCategories().
//
// v6.4 accessibility tuning: button labels are intentionally short,
// emoji-led, and UPPERCASE so the Android system renders them at the
// largest possible action-button typography weight.
async function ensureNotificationCategories() {
  try {
    await Notifications.setNotificationCategoryAsync('MEDICATION_DUE', [
      {
        identifier: 'TOOK_IT',
        buttonTitle: '✅  TOOK IT',
        options: {
          // The headless task normally handles this silently.  Foregrounding
          // is the reliable fallback on Android versions/OEMs that do not
          // launch the task, and is preferable to losing an acknowledgment.
          opensAppToForeground: true,
        },
      },
      {
        identifier: 'SNOOZE_10',
        buttonTitle: '⏰  SNOOZE',
        options: {
          opensAppToForeground: false,
        },
      },
    ]);
    await Notifications.setNotificationCategoryAsync('ROUTINE_DUE', [
      {
        identifier: 'DONE',
        buttonTitle: '✅  DONE',
        options: {
          opensAppToForeground: true,
        },
      },
    ]);
    // "Are You OK?" action buttons.
    //
    // IM_OK — silent (opensAppToForeground: false).  Calls /respond
    // directly in the notification response handler, dismisses the
    // notification, and notifies Charles — no unlock, no screen
    // transition, no spinner.  GPS is skipped because expo-location
    // getCurrentPositionAsync is not safe in a background handler;
    // the endpoint accepts lat/lon as optional and gracefully omits
    // the location line from the caregiver confirmation.
    //
    // NEED_HELP — opens the app so the member reaches the SOS flow.
    await Notifications.setNotificationCategoryAsync('ARE_YOU_OK', [
      {
        identifier: 'IM_OK',
        buttonTitle: "✓ I'm OK",
        options: { opensAppToForeground: false },
      },
      {
        identifier: 'NEED_HELP',
        buttonTitle: '🚨  NEED HELP',
        options: { opensAppToForeground: true },
      },
    ]);
  } catch (e) {
    // eslint-disable-next-line no-console
    console.warn('Failed to register notification categories:', e);
  }
}

// ---------- Android Notification Channels ----------
//
// v6.4: stronger vibration patterns + verbose body text so the OS
// auto-expands the notification (Android uses BigTextStyle when the body
// is longer than the collapsed line). Channel importance MAX guarantees
// the heads-up appears and the system keeps it in the tray.
export async function ensureNotificationChannel() {
  if (Platform.OS !== 'android') return;
  try {
    await Notifications.setNotificationChannelAsync('default', {
      name: 'Kinnship alerts',
      importance: Notifications.AndroidImportance.MAX,
      vibrationPattern: [0, 350, 250, 350],
      lightColor: '#1B5E35',
      sound: 'default',
      enableVibrate: true,
      showBadge: true,
    });
    // Medications — heads-up, persistent, with action buttons.
    // Channel ID is 'meds_v2' (not 'meds') to force Android to register a
    // fresh channel with the MAX importance + default sound settings below.
    // Android caches channel settings at first-creation time and ignores
    // later code-side changes; bumping the ID is the standard escape hatch.
    // Best-effort: delete the legacy 'meds' channel so users don't see a
    // dead entry in the system app-notification settings.
    try { await Notifications.deleteNotificationChannelAsync('meds'); } catch (_e) {}
    await Notifications.setNotificationChannelAsync('meds_v2', {
      name: 'Medication reminders',
      description: 'Time-to-take, family alerts, and refill reminders',
      importance: Notifications.AndroidImportance.MAX,
      vibrationPattern: [0, 500, 250, 500, 250, 500],
      lightColor: '#1B5E35',
      sound: 'default',
      enableVibrate: true,
      enableLights: true,
      showBadge: true,
    });
    await Notifications.setNotificationChannelAsync('routines', {
      name: 'Daily routines',
      description: 'Walks, hydration, meals, and other routine nudges',
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 300, 150, 300],
      lightColor: '#1B5E35',
      sound: 'default',
      enableVibrate: true,
      showBadge: true,
    });
    await Notifications.setNotificationChannelAsync('appointments', {
      name: 'Appointment reminders',
      description: 'Upcoming doctor and family appointment reminders',
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 350, 150, 350],
      lightColor: '#1B5E35',
      sound: 'default',
      enableVibrate: true,
      enableLights: true,
      showBadge: true,
    });
    await Notifications.setNotificationChannelAsync('sos', {
      name: 'SOS emergencies',
      description: 'Critical safety alerts — never silenced',
      importance: Notifications.AndroidImportance.MAX,
      vibrationPattern: [0, 800, 300, 800, 300, 800],
      lightColor: '#DC2626',
      sound: 'default',
      enableVibrate: true,
      enableLights: true,
      showBadge: true,
      bypassDnd: true,
    });
    // ============================================================
    //  v1.3.2 — Dedicated SILENT channel for background sync pings.
    // ============================================================
    //
    // The pull-on-stale architecture (v1.3.0) sends a data-only push
    // to wake the receiver's device for a fresh GPS upload.  These
    // pushes route to `channelId: "silent"` in the FCM payload, and
    // historical user reports flagged that on Samsung One UI 6+ the
    // device fell back to the `default` channel (because the named
    // channel didn't exist) — which DOES play a sound and DOES
    // surface a heads-up.  Defeats the whole point of the silent
    // refresh.
    //
    // The cure is to create a real channel with IMPORTANCE_MIN so
    // Android suppresses the heads-up, the sound, AND the lockscreen
    // banner.  We additionally pass `sound: null`, `enableVibrate:
    // false`, and `showBadge: false` so even users who have manually
    // bumped the channel importance later only ever see a quiet tray
    // entry — never a sound or a buzz.
    //
    // Channel ID is `silent_v2` (not `silent`) to force Android to
    // re-create the channel with the IMPORTANCE_MIN setting if the
    // user previously had a `silent` channel cached at a higher
    // importance.  Backend payload must match — see expo_push.py.
    // Build XX — "Are You OK?" channel: high importance, distinct sound.
    await Notifications.setNotificationChannelAsync('are_you_ok', {
      name: 'Wellness check-ins',
      description: '"Are you OK?" requests from family caregivers',
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 400, 200, 400],
      lightColor: '#1B5E35',
      sound: 'default',
      enableVibrate: true,
      showBadge: true,
    });
    try { await Notifications.deleteNotificationChannelAsync('silent'); } catch (_e) {}
    await Notifications.setNotificationChannelAsync('silent_v2', {
      name: 'Background sync',
      description: 'Silent location refresh requests — no sound or banner',
      importance: Notifications.AndroidImportance.MIN,
      vibrationPattern: [0],
      sound: null as any,
      enableVibrate: false,
      enableLights: false,
      showBadge: false,
      lockscreenVisibility: Notifications.AndroidNotificationVisibility.SECRET,
    });
  } catch (e) {
    // eslint-disable-next-line no-console
    console.warn('Failed to set Android notification channels:', e);
  }
}

// ---------- Public: OS-side setup that runs BEFORE auth ----------
//
// Channels, categories, and stale-queue cleanup must exist on the
// device BEFORE any push notification can arrive — otherwise FCM
// payloads carrying `channelId: "meds_v2"` (or any other modern
// channel) silently route to the low-importance fallback channel
// and the user either sees nothing or hears nothing.
//
// The legacy `registerForPushNotifications()` only ran AFTER the
// user authenticated (it needs an auth token to POST the push
// token to /auth/push-token).  That left a window — first launch
// before login, app killed for a long time then woken by a push —
// where the channels didn't exist.  Result: SOS still worked
// because the `'sos'` channel has been on every install since v1,
// but medication / check-in / fall-detected pushes were silently
// dropped.  This was the #1 pre-launch safety bug.
//
// Call this function from RootNav's outermost mount effect, before
// the auth gate runs.  It's idempotent (channel + category
// creation are upsert-style) so calling it multiple times is safe.
export async function setupNotificationsForOS(): Promise<void> {
  try {
    if (Platform.OS === 'web' || !Device.isDevice) return;
    // Phantom-queue cleanup (v6.11.5 — see notes in
    // registerForPushNotifications below for full context).
    try {
      await Notifications.cancelAllScheduledNotificationsAsync();
    } catch (_e) {}
    await ensureNotificationChannel();
    await ensureNotificationCategories();
  } catch (_e) {
    // Never crash the app on startup setup errors.
  }
}


export async function registerForPushNotifications(interactive = false): Promise<string | null> {
  try {
    if (Platform.OS === 'web') {
      setStatus({ state: 'unsupported', reason: 'web preview' });
      return null;
    }
    if (!Device.isDevice) {
      setStatus({ state: 'unsupported', reason: 'simulator/emulator' });
      return null;
    }

    // OS-side setup is now also called pre-auth from RootNav, but call
    // it again here for callers that invoke registerForPushNotifications
    // directly (e.g. Settings → "Retry push registration").  Idempotent.
    await setupNotificationsForOS();

    const { status: finalStatus } = await notificationPermission(interactive);
    if (finalStatus !== 'granted') {
      setStatus({ state: 'permission_denied' });
      return null;
    }

    const projectId =
      process.env.EXPO_PUBLIC_EAS_PROJECT_ID ||
      Constants?.expoConfig?.extra?.eas?.projectId ||
      (Constants as any)?.easConfig?.projectId ||
      HARDCODED_EAS_PROJECT_ID;

    if (!projectId || projectId === 'REPLACE_WITH_EAS_PROJECT_ID') {
      setStatus({ state: 'no_project_id' });
      return null;
    }

    let token: string;
    try {
      const r = await Notifications.getExpoPushTokenAsync({ projectId });
      token = r.data;
    } catch (e: any) {
      setStatus({ state: 'token_error', error: e?.message || String(e) });
      return null;
    }

    if (!token) {
      setStatus({ state: 'token_error', error: 'empty token returned' });
      return null;
    }

    try {
      await api.post('/auth/push-token', { token, platform: Platform.OS });
      setStatus({ state: 'registered', token });
      lastPushTokenSyncAt = Date.now();
      await replayPendingMedicationAcknowledgments();
      return token;
    } catch (e: any) {
      setStatus({ state: 'api_error', error: e?.message || String(e) });
      return null;
    }
  } catch (e: any) {
    setStatus({ state: 'token_error', error: e?.message || String(e) });
    return null;
  }
}

// ---------- Notification persistence + de-duplication ----------
//
// Bug 1 (v6.5): notifications were stacking — every fire created a NEW
// row in the tray instead of replacing the prior one for the same
// reminder. Local re-presentation is only used for SOS/missed-checkin.
// Medication and routine pushes are already presented by Android, so they
// must not be dismissed and presented a second time by this module.
//
// Identifier scheme:
//   medication self-due  → 'med_<reminder_id>_due_<occurrence>'
//   medication family    → 'med_<reminder_id>_family_<occurrence>'
//   medication refill    → 'med_<reminder_id>_refill_<occurrence>'
//   routine due          → 'rt_<reminder_id>_due_<occurrence>'
//   sos                  → 'sos_<alert_id>'    (per-alert is OK; SOSs are rare)
//   missed_checkin       → 'miss_<member_id>'  (per-member; auto-dedupes)
//
// An occurrence is preferably identified by the backend occurrence_id. Older
// payloads use slot_time + local_date (or their scheduled/occurrence aliases).
// Keeping the date and slot in the ID is important: two doses on one day and
// doses on adjacent days must not replace one another.
function nonEmptyNotificationPart(value: any): string | undefined {
  if (typeof value === 'string' && value.trim()) return value.trim();
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return undefined;
}

export function notificationOccurrenceKey(data: any): string | null {
  const occurrenceId = nonEmptyNotificationPart(data?.occurrence_id);
  if (occurrenceId) return `occ_${encodeURIComponent(occurrenceId)}`;

  const slotTime = nonEmptyNotificationPart(data?.slot_time)
    || nonEmptyNotificationPart(data?.scheduled_time);
  const localDate = nonEmptyNotificationPart(data?.local_date)
    || nonEmptyNotificationPart(data?.occurrence_date);
  if (!slotTime || !localDate) return null;
  return `date_${encodeURIComponent(localDate)}_slot_${encodeURIComponent(slotTime)}`;
}

export function stableNotificationId(data: any): string | null {
  const t = data?.type;
  const sub = data?.subtype;
  const stage = data?.stage;
  const rid = nonEmptyNotificationPart(data?.reminder_id);
  const aid = nonEmptyNotificationPart(data?.alert_id);
  const mid = nonEmptyNotificationPart(data?.member_id);
  if (t === 'medication' && rid) {
    const stageId = stage === 'refill' || sub === 'refill'
      ? 'refill'
      : stage === 'family_alert' || sub === 'family_alert'
        ? 'family'
        : 'due';
    const occurrence = notificationOccurrenceKey(data);
    if (!occurrence) return null;
    return `med_${encodeURIComponent(rid)}_${stageId}_${occurrence}`;
  }
  if (t === 'routine' && rid) {
    const occurrence = notificationOccurrenceKey(data);
    if (!occurrence) return null;
    return `rt_${encodeURIComponent(rid)}_due_${occurrence}`;
  }
  if (t === 'sos' && aid) return `sos_${encodeURIComponent(aid)}`;
  if (t === 'missed_checkin' && mid) return `miss_${encodeURIComponent(mid)}`;
  return null;
}

/**
 * Android automatically presents remote medication/routine notifications.
 * Only these two notification types need this local sticky fallback.
 */
export function shouldRePresentLocally(data: any): boolean {
  return data?.type === 'sos' || data?.type === 'missed_checkin';
}

/**
 * Return the identifier used for a ten-minute medication snooze.
 *
 * This deliberately derives from the occurrence ID rather than the
 * notification request ID. Replayed action responses therefore address the
 * same scheduled notification and replace it instead of adding another row.
 */
export function snoozeNotificationId(data: any, originalNotificationId?: string): string {
  const stableId = stableNotificationId(data);
  if (stableId) return `${stableId}_snooze10`;

  // A legacy payload may omit reminder metadata. The request ID is still
  // stable across replayed responses and is safer than scheduling without an
  // identifier (which always creates a new notification).
  const fallback = nonEmptyNotificationPart(originalNotificationId)
    || nonEmptyNotificationPart(data?.reminder_id)
    || 'unknown';
  return `snooze_${encodeURIComponent(fallback)}_10`;
}

export async function rePresentSticky(n: Notifications.Notification) {
  if (Platform.OS !== 'android') return;
  const content = n.request.content;
  const data: any = content.data || {};
  const t = data.type;
  if (!t || !shouldRePresentLocally(data) || !billingCoverageAllows(data)) return;
  // Medication and routine pushes intentionally return above. Android has
  // already presented those remote notifications; dismissing and scheduling
  // another one here would create a second presentation path.

  // ============================================================
  //  CRITICAL: ONLY re-present SOS/missed-checkin in FOREGROUND.
  // ============================================================
  //
  // `addNotificationReceivedListener` fires when a notification is
  // received while the app's JS context is alive — that includes both
  // FOREGROUND and BACKGROUND states on Android.
  //
  // When the app is BACKGROUNDED (user pressed Home, screen off, etc.),
  // Android throttles the JS thread.  Any `dismissNotificationAsync()` +
  // `scheduleNotificationAsync()` calls we make in this throttled state
  // get QUEUED in the JS event loop — they do not execute until the OS
  // wakes JS back up (which only happens when the user re-opens the app).
  //
  // Result for the local sticky fallback: the OS-displayed notification gets
  // immediately removed by the dismiss call (which IS synchronous to the OS
  // via the native bridge), BUT the replacement schedule is held until JS
  // resumes. The user sees NOTHING in the tray, even though the push arrived.
  //
  // Remote medication/routine notifications do not use this path at all.
  // Their OS presentation is already the sole presentation path.
  //
  // Fix: skip rePresentSticky unless the app is truly foreground-active.
  // In background, we trust the OS-displayed notification (delivered
  // automatically by FCM via the channel's MAX importance) and DO NOT
  // dismiss it.  The user sees the heads-up immediately, as expected.
  //
  // Defense-in-depth: also bail on notifications older than 30s — those
  // are queued replays surfaced by the OS during cold-start, not live
  // pushes that need foreground sticky treatment.
  try {
    if (AppState.currentState !== 'active') return;
    const receivedAtMs = (n as any)?.date ? Number((n as any).date) : Date.now();
    if (Number.isFinite(receivedAtMs) && Date.now() - receivedAtMs > 30000) return;
  } catch (_e) {
    // If AppState/date introspection fails, default to NOT touching the
    // OS-displayed notification — same conservative path as background.
    return;
  }

  const channelId =
    data.channelId ||
    (t === 'sos' ? 'sos' : t === 'routine' ? 'routines' : t === 'missed_checkin' ? 'default' : 'meds_v2');
  const cat = data.categoryIdentifier;
  const stableId = stableNotificationId(data);

  // Use a longer body so Android auto-expands the notification
  // (BigTextStyle), making the "✅ TOOK IT" action buttons immediately
  // visible without the user having to swipe down.
  const body = content.body || '';
  const expanded = body.length >= 60
    ? body
    : (body + '\n\nTap to open Kinnship and acknowledge.');

  try {
    // Dismiss the auto-displayed push first so we don't have a duplicate.
    try {
      await Notifications.dismissNotificationAsync(n.request.identifier);
    } catch (_e) {}
    // Also dismiss any prior sticky notification with the same stable id —
    // this guarantees ONE row per reminder+stage at all times.
    if (stableId) {
      try {
        await Notifications.dismissNotificationAsync(stableId);
      } catch (_e) {}
    }
    await Notifications.scheduleNotificationAsync({
      identifier: stableId || undefined,  // <-- KEY: stable id makes new fires REPLACE
      content: {
        title: content.title || '',
        body: expanded,
        data,
        sound: 'default',
        categoryIdentifier: cat,
        sticky: true,        // can't be swiped away on Android
        autoDismiss: false,  // doesn't auto-dismiss on tap
        priority: Notifications.AndroidNotificationPriority.MAX,
        color: t === 'sos' ? '#DC2626' : t === 'missed_checkin' ? '#A85800' : '#1B5E35',
      } as any,
      trigger: { channelId } as any,
    });
  } catch (e) {
    // eslint-disable-next-line no-console
    console.warn('Failed to re-present sticky:', e);
  }
}

// Build XX — Auto-dismiss stale "Are You OK?" confirmation notifications.
//
// `are_you_ok_response` and `checkin` push notifications (the ✅ banner
// a caregiver sees when the member confirms they're OK) are NOT in the rePresentSticky
// allowlist, so they accumulate in the OS notification tray until manually
// dismissed.  After a few days of check-ins, the tray fills with
// confirmation entries that have long since served their purpose.
//
// Two call sites:
//   1. On each app foreground: dismisses notifications older than `maxAgeMs`
//      (default 8 h) — keeps the tray clean without removing a very-recent one
//      the caregiver hasn't read yet.
//   2. When a NEW confirmation arrives (inside the recv listener): passes
//      maxAgeMs=0 to dismiss ALL existing ones of that type immediately, so
//      only the newest confirmation is ever visible (no stacking).
//
// Date normalisation: iOS delivers `notification.date` in SECONDS since epoch
// (~1.7 × 10⁹); Android delivers it in MILLISECONDS (~1.7 × 10¹²).
// We distinguish the two with a magnitude check and convert to ms before
// comparing with Date.now().
async function dismissPresentedByType(
  types: string[],
  maxAgeMs = 8 * 60 * 60 * 1000,
): Promise<void> {
  try {
    const presented = await Notifications.getPresentedNotificationsAsync();
    const now = Date.now();
    for (const n of presented) {
      const data: any = n.request.content.data || {};
      if (!types.includes(data.type)) continue;
      const rawDate = (n as any).date;
      // iOS  → seconds  (rawDate ≈ 1.7e9)  → multiply by 1 000
      // Android → ms   (rawDate ≈ 1.7e12) → use as-is
      const deliveredMs = typeof rawDate === 'number' && rawDate > 0
        ? (rawDate < 1e11 ? rawDate * 1000 : rawDate)
        : 0;
      const ageMs = deliveredMs > 0 ? now - deliveredMs : Number.POSITIVE_INFINITY;
      if (maxAgeMs === 0 || ageMs >= maxAgeMs) {
        Notifications.dismissNotificationAsync(n.request.identifier).catch(() => {});
      }
    }
  } catch (_e) {
    // getPresentedNotificationsAsync can fail on some Android OEMs — treat
    // as a no-op so the rest of the app is never affected by a tray sweep.
  }
}

/**
 * Exported for use in _layout.tsx.
 *
 * Called on each foreground resume to sweep `are_you_ok_response` and
 * `checkin` confirmation notifications older than `maxAgeMs` (default 8 h)
 * out of the OS notification tray.  The 8-hour default gives the caregiver
 * a full overnight window to see the confirmation while keeping the tray
 * clean by the following morning.
 */
export async function dismissStaleAreYouOkNotifs(
  maxAgeMs = 8 * 60 * 60 * 1000,
): Promise<void> {
  return dismissPresentedByType(['are_you_ok_response', 'checkin'], maxAgeMs);
}

// ---------- Pending deep-link queue (race-condition-free) ----------
//
// Why this exists:
//   When the user taps a notification while the app is KILLED,
//   Android cold-launches the app via the push intent. During that
//   cold-start window:
//     1) React Native takes ~600-1500ms to bootstrap.
//     2) RootNav (_layout.tsx) mounts and runs its auth + PIN gate,
//        which fires `router.replace('/pin-login')` or '/dashboard'.
//     3) useNotificationListeners mounts SLIGHTLY LATER and would
//        fire `router.push('/(modals)/acknowledge')`.
//
//   Two race outcomes were both broken:
//     a) listener mounts AFTER the OS already delivered the response
//        → the deep-link callback never fires → user lands on the
//        dashboard, never sees the acknowledge screen.
//     b) listener fires BEFORE RootNav's gate-redirect completes →
//        gate-redirect overwrites the deep-link → flicker back to
//        dashboard/PIN/home screen (Android user reported "returns
//        to phone home screen").
//
// The fix:
//   • Notification response → enqueue data in a module-level slot
//     (do NOT call router synchronously).
//   • Also synchronously check Notifications.getLastNotificationResponseAsync()
//     in useNotificationListeners' mount so cold-start responses
//     received BEFORE the JS listener was attached are recovered.
//   • RootNav, after its auth + PIN gate has fully cleared, calls
//     setAppReadyForDeepLink(true) which flushes any queued data
//     through the same onAlert callback.
//
// This guarantees notification taps ALWAYS land on the acknowledge /
// alerts screen, never flicker back, and never lose the deep-link to
// a cold-start race.

type PendingNotificationResponse = { requestId: string; payload: any };
let pendingDeepLinkData: PendingNotificationResponse[] = [];
let liveOnAlert: ((data: any) => void | Promise<void>) | null = null;
let appReadyForDeepLink = false;
let flushInFlight = false;

// Set of notification request IDs we have ALREADY enqueued as
// deep-links during this app launch. Used to prevent the same
// notification from getting re-deep-linked on every listener remount.
//
// Why this exists: `Notifications.getLastNotificationResponseAsync()`
// on Android keeps returning the SAME response object across
// repeated calls (the OS treats it as "the last notification
// response that launched/resumed the app"). Our useNotificationListeners
// hook re-runs its effect every time its `onAlert` dependency
// changes (which happens on every RootNav render, because the
// inline arrow function is fresh each time). So on every RootNav
// render we were re-enqueueing the same notification → router
// bounced back to /(modals)/acknowledge after the user already
// dismissed it. The medication-follow-up "acknowledge loop" bug.
const consumedNotificationIds = new Set<string>();
const CONSUMED_NOTIFICATION_STORAGE_KEY = '@kinnship/notification_response_consumed_v1';
const PENDING_NOTIFICATION_STORAGE_KEY = '@kinnship/notification_response_pending_v1';
const MAX_DURABLE_CONSUMED_NOTIFICATION_IDS = 100;
let durableConsumedNotificationIds: Set<string> | null = null;

async function loadDurableConsumedNotificationIds(): Promise<Set<string>> {
  if (durableConsumedNotificationIds) return durableConsumedNotificationIds;
  const ids = new Set<string>();
  try {
    const AsyncStorage = require('@react-native-async-storage/async-storage').default;
    const raw = await AsyncStorage.getItem(CONSUMED_NOTIFICATION_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    if (Array.isArray(parsed)) {
      for (const id of parsed.slice(-MAX_DURABLE_CONSUMED_NOTIFICATION_IDS)) {
        if (typeof id === 'string' && id) ids.add(id);
      }
    }
  } catch (_e) {}
  durableConsumedNotificationIds = ids;
  return ids;
}

async function persistConsumedNotificationId(id: string): Promise<void> {
  const ids = await loadDurableConsumedNotificationIds();
  ids.add(id);
  const bounded = Array.from(ids).slice(-MAX_DURABLE_CONSUMED_NOTIFICATION_IDS);
  const AsyncStorage = require('@react-native-async-storage/async-storage').default;
  await AsyncStorage.setItem(
    CONSUMED_NOTIFICATION_STORAGE_KEY,
    JSON.stringify(bounded),
  );
}

/**
 * The pending record is the crash-safe handoff between the OS response and
 * RootNav. It is written before the payload enters the in-memory queue.
 */
async function readPendingNotificationResponses(): Promise<PendingNotificationResponse[]> {
  const AsyncStorage = require('@react-native-async-storage/async-storage').default;
  const raw = await AsyncStorage.getItem(PENDING_NOTIFICATION_STORAGE_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    const rows = Array.isArray(parsed) ? parsed : [parsed];
    return rows
      .filter((row) => row?.requestId && row?.payload);
  } catch (_e) {}
  return [];
}

async function persistPendingNotificationResponses(
  records: PendingNotificationResponse[],
): Promise<void> {
  const AsyncStorage = require('@react-native-async-storage/async-storage').default;
  if (!records.length) {
    await AsyncStorage.removeItem(PENDING_NOTIFICATION_STORAGE_KEY);
    return;
  }
  await AsyncStorage.setItem(PENDING_NOTIFICATION_STORAGE_KEY, JSON.stringify(records));
}

async function removePendingNotificationResponse(requestId: string): Promise<void> {
  const existing = await readPendingNotificationResponses();
  const remaining = existing.filter((row) => row.requestId !== requestId);
  if (remaining.length !== existing.length) {
    await persistPendingNotificationResponses(remaining);
  }
}

async function clearLastNotificationResponse(): Promise<void> {
  const clearLast = (Notifications as any).clearLastNotificationResponseAsync;
  if (typeof clearLast === 'function') await clearLast();
}

/**
 * Persist a body tap before enqueueing it. Storage failure deliberately
 * prevents the in-memory queue from seeing the event, so the native response
 * remains available for a later retry.
 */
async function stageNotificationResponse(
  requestId: string | undefined,
  payload: any,
): Promise<boolean> {
  if (!requestId) return false;
  if (consumedNotificationIds.has(requestId)) return false;
  const durable = await loadDurableConsumedNotificationIds();
  if (durable.has(requestId)) {
    await removePendingNotificationResponse(requestId);
    consumedNotificationIds.add(requestId);
    await clearLastNotificationResponse();
    return false;
  }
  const record = { requestId, payload };
  const durablePending = await readPendingNotificationResponses();
  if (durablePending.some((row) => row.requestId === requestId)) return false;
  await persistPendingNotificationResponses([
    ...durablePending,
    record,
  ]);
  pendingDeepLinkData = [
    ...pendingDeepLinkData.filter((row) => row.requestId !== requestId),
    record,
  ];
  tryFlush();
  return true;
}

function markNotificationConsumed(id?: string | null): void {
  if (id) consumedNotificationIds.add(id);
}
// Used only by module-level tests to emulate a terminated/restarted JS
// process. Production callers must rely on the durable marker instead.
export function __resetNotificationResponseStateForTests(): void {
  consumedNotificationIds.clear();
  durableConsumedNotificationIds = null;
  pendingDeepLinkData = [];
  appReadyForDeepLink = false;
  flushInFlight = false;
}

function tryFlush() {
  if (!appReadyForDeepLink || flushInFlight) return;
  const record = pendingDeepLinkData[0];
  if (!record || !liveOnAlert) return;
  flushInFlight = true;
  let finalized = false;
  // Dispatch on next microtask so any in-flight router.replace from
  // RootNav has committed before our deep-link push runs.
  setTimeout(async () => {
    try {
      // A remount or a launch gate may close after this task was scheduled.
      // Never consume a response merely because the previous screen was ready.
      if (!appReadyForDeepLink || !liveOnAlert) return;
      await liveOnAlert?.(record.payload);
      await persistConsumedNotificationId(record.requestId);
      consumedNotificationIds.add(record.requestId);
      await removePendingNotificationResponse(record.requestId);
      await clearLastNotificationResponse();
      pendingDeepLinkData = pendingDeepLinkData.filter(
        (row) => row.requestId !== record.requestId,
      );
      finalized = true;
    } catch (_e) {
      // Keep the durable pending record and retry when RootNav/listener is
      // ready again. A thrown callback must never consume the OS response.
    } finally {
      flushInFlight = false;
      if (finalized) tryFlush();
    }
  }, 0);
}

export function setAppReadyForDeepLink(ready: boolean): void {
  appReadyForDeepLink = ready;
  if (ready) tryFlush();
}

export async function enqueueDeepLink(data: any, requestId?: string): Promise<void> {
  if (!data || !requestId) return;
  await stageNotificationResponse(requestId, data);
}

// ---------- Notification response handler ----------
//
// Fires when the user interacts with a notification:
//   • Taps the body            → actionIdentifier === Notifications.DEFAULT_ACTION_IDENTIFIER
//   • Taps "I Took It" / "Done" → actionIdentifier matches the category action id
//
// `onAlert` is called for body-taps; action-button taps are handled here so
// we can mark the medication as taken silently without opening the app.
export function useNotificationListeners(onAlert?: (data: any) => void) {
  const [last, setLast] = useState<Notifications.Notification | null>(null);
  // RootNav supplies an inline callback. Keep that callback current without
  // tearing down the native listeners on every navigation/state render.
  const onAlertRef = useRef(onAlert);
  onAlertRef.current = onAlert;

  useEffect(() => {
    // A previous RootNav may have been ready in this same JS process.
    // Only the newly mounted RootNav can release its pending responses.
    setAppReadyForDeepLink(false);
    // Register the live alert callback so the pending-deep-link queue
    // can fire it whenever RootNav signals app-ready.
    liveOnAlert = (data) => onAlertRef.current?.(data);
    // Recover the durable handoff before consulting Expo's last response.
    // A crash after storage but before routing must replay the pending payload.
    (async () => {
      try {
        await replayPendingMedicationAcknowledgments();
        const durablePending = await readPendingNotificationResponses();
        const consumed = await loadDurableConsumedNotificationIds();
        const replayablePending = durablePending.filter(
          (record) => !consumed.has(record.requestId),
        );
        for (const record of durablePending) {
          if (consumed.has(record.requestId)) {
            await removePendingNotificationResponse(record.requestId);
          }
        }
        pendingDeepLinkData = replayablePending;

        const cold = await Notifications.getLastNotificationResponseAsync();
        if (cold && cold.actionIdentifier === Notifications.DEFAULT_ACTION_IDENTIFIER) {
          const reqId = cold.notification?.request?.identifier;
          const data: any = cold.notification?.request?.content?.data || {};
          if (data && data.type) {
            await enqueueDeepLink({ ...data, notification_id: reqId }, reqId);
          }
        }
        // Stage the last Expo response before allowing the first queued
        // record to finalize and clear Expo's last-response slot.
        tryFlush();
      } catch (_e) {}
    })();

    const recv = Notifications.addNotificationReceivedListener((n) => {
      // v1.3.3 — additionally log to the notification ring buffer
      // so even pushes that don't traverse setNotificationHandler
      // (background data pushes on some Android OEMs) leave a trace.
      try {
        const content: any = n?.request?.content || {};
        const data: any = content?.data || {};
        // eslint-disable-next-line @typescript-eslint/no-require-imports, @typescript-eslint/no-var-requires
        const { logNotification } = require('./notificationLog');
        logNotification({
          at: Date.now(),
          source: 'received-listener',
          channelId: data?.channelId ?? (content?.android?.channelId) ?? null,
          sound: content?.sound ?? null,
          priority: (content?.priority as any) ?? null,
          title: content?.title ?? null,
          body: content?.body ?? null,
          vibrate: Array.isArray(content?.vibrationPattern)
            ? content.vibrationPattern.some((v: number) => v > 0)
            : null,
          type: data?.type ?? null,
          requestId: data?._requestId ?? null,
          raw: { data, contentSound: content?.sound },
        });
      } catch (_e) {}

      // v1.3.0 — silent pull-on-stale handler.  When a family member
      // opens this device's owner's screen and their data is stale,
      // the backend sends a silent data push with type=
      // request_location_refresh.  Bypass the normal foreground
      // throttle (caller of the endpoint is already gated by the
      // server-side 30 s throttle) and trigger a fresh GPS upload
      // straight away.  Push notifications wake the device even
      // under Doze / Samsung One UI App-Standby, which is the whole
      // point of this architectural bypass.
      //
      // Build 49 — ghost-notification kill.  Android's system tray
      // renders the inbound push BEFORE this JS handler runs, even
      // at IMPORTANCE_MIN — Samsung/Xiaomi/etc. surface a minimal
      // entry that falls back to the app-name initial ("K") because
      // the silent push intentionally has empty title/body.  Calling
      // `dismissNotificationAsync()` here removes that tray entry
      // within ~100 ms of arrival, so the user only ever sees a
      // brief blip (often imperceptible) instead of a sticky K.
      //
      // Build #58 — added STAGE=push_received / STAGE=gps_triggered
      // log lines so we can correlate every leg of the pipeline in
      // Diagnostics.  Complements the backend STAGE=push_sent line.
      try {
        const data: any = n?.request?.content?.data || {};
        const channelId: string | null =
          data?.channelId ??
          ((n?.request?.content as any)?.android?.channelId) ??
          null;
        const isSilentRefresh = data?.type === 'request_location_refresh';
        const isSilentChannel = channelId === 'silent_v2' || channelId === 'silent';
        if (isSilentRefresh || isSilentChannel) {
          const reqId = data?._requestId || 'unknown';
          // eslint-disable-next-line no-console
          console.log(`[refresh-pipeline] STAGE=push_received request_id=${reqId} channel=${channelId} title=${JSON.stringify(n?.request?.content?.title ?? '')} body=${JSON.stringify(n?.request?.content?.body ?? '')}`);
          // Trigger the refresh BEFORE dismissing — never block work
          // on the cosmetic cleanup.
          if (isSilentRefresh) {
            if (Platform.OS === 'android') {
              void handleSilentLocationRecoveryPush(n).catch((error: unknown) => {
                console.warn('[refresh-pipeline] guarded recovery failed', String(error));
              });
            } else {
              // Preserve the existing iOS foreground refresh and battery path.
              // eslint-disable-next-line @typescript-eslint/no-require-imports
              const { refreshLocationIfStale } = require('./locationRefresh');
              (global as any).__kc_force_loc_refresh = true;
              console.log(`[refresh-pipeline] STAGE=gps_triggered request_id=${reqId}`);
              refreshLocationIfStale('pull-request').catch((e: any) => {
                console.log(`[refresh-pipeline] STAGE=gps_error request_id=${reqId} error=${e?.message || e}`);
              });
              // eslint-disable-next-line @typescript-eslint/no-require-imports
              const { pushBatteryUpdate } = require('./locationEngine');
              void (pushBatteryUpdate as (src: string) => Promise<void>)('refresh-push');
            }
          }
          // Dismiss the just-arrived tray entry.  Fire-and-forget;
          // any failure here is purely cosmetic.
          try {
            const nId = n?.request?.identifier;
            if (nId) {
              Notifications.dismissNotificationAsync(nId).catch(() => {});
            }
          } catch (_e) {}
          return; // do not surface as a sticky/last notification
        }
      } catch (_e) {}
      // Build XX — when a new are_you_ok_response or checkin confirmation
      // arrives, immediately dismiss ALL existing ones of the same type so
      // only the newest is ever visible in the tray.  maxAgeMs=0 means
      // "dismiss regardless of age" — the just-arrived notification will
      // be shown by the OS AFTER this handler runs, so we're clearing
      // the prior entries, not the new one.
      try {
        const arrivedType: string | undefined = (n?.request?.content?.data as any)?.type;
        if (arrivedType === 'are_you_ok_response' || arrivedType === 'checkin') {
          dismissPresentedByType([arrivedType], 0).catch(() => {});
        }
      } catch (_e) {}
      setLast(n);
      // Re-present critical notifications as sticky to keep them in tray.
      rePresentSticky(n);
    });
    const resp = Notifications.addNotificationResponseReceivedListener(async (r) => {
      const data: any = r.notification.request.content.data || {};
      const actionId = r.actionIdentifier;
      const reqId = r.notification.request.identifier;

      // "Are You OK?" action button taps.
      //
      // IM_OK — silent path (opensAppToForeground: false).  The member never
      // sees a screen — we call /respond directly here, dismiss the
      // notification, and let Charles's device receive the confirmation
      // push.  GPS is intentionally skipped: expo-location is unsafe in
      // a background handler; the endpoint accepts lat/lon as optional.
      if (actionId === 'IM_OK') {
        markNotificationConsumed(reqId);
        await handleWelfareCheckAction(r).catch(() => {});
        return;
      }
      // NEED_HELP — opens the app (opensAppToForeground: true) so the member
      // can reach the SOS flow which requires foreground GPS + UI consent.
      if (actionId === 'NEED_HELP') {
        await enqueueDeepLink({
          ...data,
          type: 'are_you_ok_request',
          _action: 'need_help',
        }, reqId);
        return;
      }

      // Action button taps — silent mark-taken / snooze.
      if (actionId === 'TOOK_IT' || actionId === 'DONE') {
        // Do not consume an action until the shared handler confirms backend
        // persistence.  A failed request remains durably pending for retry.
        const succeeded = await handleMedicationAction(r);
        if (succeeded) markNotificationConsumed(reqId);
        return;
      }
      if (actionId === 'SNOOZE_10') {
        markNotificationConsumed(reqId);
        if (!billingCoverageAllows(data, Date.now(), 600_000)) return;
        const snoozeId = snoozeNotificationId(data, reqId);
        try {
          await Notifications.scheduleNotificationAsync({
            identifier: snoozeId,
            content: {
              title: r.notification.request.content.title || '💊 Medication reminder',
              body: r.notification.request.content.body || 'Tap "TOOK IT" to confirm.',
              data,
              categoryIdentifier: 'MEDICATION_DUE',
              sound: 'default',
              sticky: true,
              autoDismiss: false,
            } as any,
            trigger: { seconds: 600, channelId: 'meds_v2' } as any,
          });
        } catch (_e) {}
        try {
          await Notifications.dismissNotificationAsync(r.notification.request.identifier);
        } catch (_e) {}
        return;
      }

      // Default tap on body — route through the queue so RootNav's
      // auth + PIN gate has a chance to clear before we deep-link.
      // If the app is already ready, the queue fires immediately —
      // no perceptible delay. If the gate is still being evaluated
      // (cold start, PIN unlock pending), the deep-link is held
      // until ready, eliminating the flicker-back-to-home bug.
      //
      await enqueueDeepLink({ ...data, notification_id: reqId }, reqId);
    });
    return () => {
      setAppReadyForDeepLink(false);
      recv.remove();
      resp.remove();
      liveOnAlert = null;
    };
  }, []);
  return last;
}
