import { useEffect, useState, useCallback, useRef } from 'react';
import {
  View, Text, StyleSheet, ScrollView, TouchableOpacity, Image,
  RefreshControl, ActivityIndicator, Animated, Pressable, Platform,
  AppState, Alert, Modal,
} from 'react-native';
import { useRouter, useFocusEffect } from 'expo-router';
import { Icon } from '../../src/Icon';
import { SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';
import * as Location from 'expo-location';
import { foregroundLocationForAutomaticCaller } from '../../src/permissionCoordinator';
import * as Notifications from 'expo-notifications';
import { Colors, StatusColor } from '../../src/theme';
import { api, Member, MemberSummary, MissedMedicationDetail, DashboardSummary, getBillingStatus, BillingStatus, FamilyInvite, listFamilyInvites, revokeFamilyInvite, Alert as ApiAlert, UpcomingAppointmentSummary, getUpcomingAppointmentsSummary } from '../../src/api';
import { format12HourTime, formatReadableDate } from '../../src/AppointmentForm';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  requestRefresh as requestMemberRefresh,
  clearIfNewer as clearRefreshIfNewer,
  subscribeRefreshing,
  STALE_THRESHOLD_MS,
} from '../../src/locationRefreshState';
import { formatRelativeLocal, formatTimeAgo, selectPresenceTimestamp } from '../../src/timeFormat';
import {
  getDashboardModalCardStyle,
  shouldScrollDashboardModalList,
} from '../../src/dashboardModalLayout';
import { logScreenRender } from '../../src/screenRenderLog';
import type { DashboardLoadTrigger } from '../../src/dashboardLoadLog';
import { logCardRender } from '../../src/cardRenderLog';
import { useAuth } from '../../src/AuthContext';
import { getMembersResponse } from '../../src/membersResponse';
import { operationOrigin } from '../../src/requestOrigin';
import * as memberStore from '../../src/store/memberStore';
import { logPipelineEvent } from '../../src/refreshPipelineLog';
import { useActiveEmergency } from '../../src/activeEmergency';
import { buildNeedsAttentionIssues, NeedsAttentionIssue } from '../../src/needsAttention';
import { getFamilyCardStatus } from '../../src/familyCardStatus';
import { useGpsFreshnessClock } from '../../src/useGpsFreshnessClock';
import { confirmPendingInviteCancellation } from '../../src/pendingInviteCancellation';
import { stampMembersResponse } from '../../src/pipelineSnapshot';
import { recordLocationUploadSuccess } from '../../src/locationUploadSuccess';
import { refreshForegroundLocation } from '../../src/foregroundLocationPublication';
import { markStartupMilestone } from '../../src/startupDiagnostics';
import { recordNativeStartupCheckpoint } from '../../src/nativeStartupRecorder';
import { createDashboardLoadTrace } from '../../src/dashboardLoadTrace';
// TrackingStatusPill removed — Build XX family screen simplification.
import Svg, { Circle } from 'react-native-svg';
import * as Haptics from 'expo-haptics';

const AnimatedCircle = Animated.createAnimatedComponent(Circle);
// Issue 3 — ring enlarged so it stays visible even with a thumb on the button.
// Button stays 114 dp; ring grows ~27 % so ~28 dp of ring extends beyond the thumb on each side.

// ── Embedded map preview ──────────────────────────────────────────────────────
// Uses the Google Static Maps API (a plain image URL) rather than a WebView so
// multiple cards in a ScrollView don't each spin up a JS runtime.  One HTTP
// request per unique lat/lon pair; React Native's Image caches by URL so the
// same tile is not re-fetched on every render.  Size 600×280 at scale=2 renders
// at 300×140 logical pixels — within the sprint's 120–160 px target.
const _STATIC_MAPS_KEY = (process.env.EXPO_PUBLIC_GOOGLE_MAPS_API_KEY || '').trim();
function buildStaticMapUrl(lat: number, lon: number): string {
  const marker = encodeURIComponent(`color:0x1B5E35|${lat},${lon}`);
  return (
    `https://maps.googleapis.com/maps/api/staticmap` +
    `?center=${lat},${lon}&zoom=15&size=600x280&scale=2` +
    `&markers=${marker}` +
    `&key=${_STATIC_MAPS_KEY}`
  );
}

function formatScheduledMedicationTime(value: string): string {
  const match = /^(\d{1,2}):(\d{2})$/.exec(value);
  if (!match) return value;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) return value;
  const suffix = hour >= 12 ? 'PM' : 'AM';
  const displayHour = hour % 12 || 12;
  return `${displayHour}:${String(minute).padStart(2, '0')} ${suffix}`;
}

const SOS_FAB_SIZE = 92;
const SOS_RING_SIZE = 118; // Keep the 8 dp ring clear of the circle even at its 1.07x hold scale.
const SOS_RING_RADIUS = SOS_RING_SIZE / 2 - 4;
const SOS_CIRCUMFERENCE = 2 * Math.PI * SOS_RING_RADIUS;

export default function Dashboard() {
  const router = useRouter();
  const { user, logout } = useAuth();
  const loadOwner = useRef(user?.id);
  const loadRevision = useRef(0);
  loadOwner.current = user?.id;
  useEffect(() => {
    loadOwner.current = user?.id;
    return () => {
      loadOwner.current = undefined;
      loadRevision.current += 1;
    };
  }, [user?.id]);
  // Bottom inset is used by the modals; the in-flow tab bar handles it for SOS.
  const insets = useSafeAreaInsets();
  // Build 47 — Dashboard no longer owns a local copy of the members
  // array.  Every consumer reads from `memberStore` so coordinates,
  // last_seen, location_name, and accuracy can never drift apart
  // between this screen and the Member detail screen.  The previous
  // setMembers() + subscribeMember() merge dance has been deleted in
  // favour of the canonical store.
  const members = memberStore.useAllMembers();
  const [summary, setSummary] = useState<MemberSummary[]>([]);
  const [missedMedicationDetails, setMissedMedicationDetails] = useState<MissedMedicationDetail[]>([]);
  const [showMissedMedications, setShowMissedMedications] = useState(false);
  const [showNeedsAttention, setShowNeedsAttention] = useState(false);
  const [billing, setBilling] = useState<BillingStatus | null>(null);
  // Build #59 — pending invitations surfaced on the dashboard so a
  // caregiver can see who they've invited but who hasn't accepted
  // yet ("🟡 Invitation Pending").  Fetched alongside /members and
  // refreshed on the same cadence.
  const [pendingInvites, setPendingInvites] = useState<FamilyInvite[]>([]);
  // Unresolved alerts — fetched alongside /members and /summary on every
  // load() so Needs Attention and Missed Meds reflect the same state as the
  // Alerts tab.  Medication alert records persist across day rollovers; the
  // /summary medication_missed count resets to 0 at midnight, which caused
  // the dashboard to disagree with the Alerts tab on active escalations.
  //
  // Persistence: the last-known set of unresolved alerts is written to
  // AsyncStorage on every successful /alerts fetch.  On mount (including after
  // a force-kill restart) the cached snapshot is restored immediately so Needs
  // Attention shows the correct non-zero count before the first network round-
  // trip completes, and if /alerts fails we preserve the cached state rather
  // than silently resetting to 0.
  const [activeAlerts, setActiveAlerts] = useState<ApiAlert[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [summaryStatus, setSummaryStatus] = useState<'pending' | 'ready' | 'failed'>('pending');
  const [alertsStatus, setAlertsStatus] = useState<'pending' | 'ready' | 'failed'>('pending');
  const acceptedAlertsRevision = useRef(0);
  const usableMilestone = useRef(false);
  useEffect(() => {
    markStartupMilestone('dashboard_coordinator_mounted');
    recordNativeStartupCheckpoint('dashboard_coordinator_mounted');
  }, []);
  useEffect(() => {
    if (!loading && !usableMilestone.current && !loadError) {
      usableMilestone.current = true;
      markStartupMilestone('first_usable_family_render', { memberCount: members.length });
      recordNativeStartupCheckpoint('first_usable_family_render', { authenticated: true });
    }
  }, [loading, loadError, members.length]);
  const [refreshing, setRefreshing] = useState(false);
  // Build 50 hotfix — banner surfaces stale-but-unresolved emergencies
  // (>5 min old) instead of auto-yanking the user to the incident screen.
  const activeEmergency = useActiveEmergency();
  // Welcome banner — shown once after a user completes onboarding for the
  // first time.  Auto-dismisses after 3 s.  Keyed by userId so it fires
  // once per account, not once per install (handles re-installs cleanly).
  const [showWelcomeBanner, setShowWelcomeBanner] = useState(false);
  type WelfareCheckState = {
    request_id: string;
    status: 'pending' | 'responded' | 'need_help';
    created_at?: string;
    responded_at?: string;
  };
  const [welfareChecks, setWelfareChecks] = useState<Record<string, WelfareCheckState>>({});
  const [upcomingAppointments, setUpcomingAppointments] = useState<Record<string, UpcomingAppointmentSummary>>({});
  const [sendingWelfareCheck, setSendingWelfareCheck] = useState<Record<string, boolean>>({});
  const refreshWelfareChecks = useCallback(async () => {
    const targets = members.filter((m) => m.user_id && m.user_id !== user?.id);
    if (!targets.length) return;
    const rows = await Promise.all(targets.map(async (m) => {
      try {
        const response = await api.get(`/checkin-requests/member/${m.id}`);
        const latest = Array.isArray(response.data) ? response.data[0] : null;
        return latest ? [m.id, latest] as const : null;
      } catch (_e) {
        return null;
      }
    }));
    setWelfareChecks((previous) => {
      const next = { ...previous };
      for (const row of rows) {
        if (row) next[row[0]] = row[1];
      }
      return next;
    });
  }, [members, user?.id]);
  useEffect(() => {
    if (!user?.id) return;
    const key = `@kinnship/welcomed_v1_${user.id}`;
    (async () => {
      try {
        const already = await AsyncStorage.getItem(key);
        if (already) return;
        await AsyncStorage.setItem(key, '1');
        setShowWelcomeBanner(true);
        setTimeout(() => setShowWelcomeBanner(false), 3000);
      } catch (_e) {}
    })();
  }, [user?.id]);

  // Restore cached alerts from AsyncStorage on mount so Needs Attention shows
  // the correct non-zero count immediately after a force-kill restart, before
  // the first /alerts network round-trip completes.
  useEffect(() => {
    if (!user?.id) return;
    let cancelled = false;
    const acceptedAtRead = acceptedAlertsRevision.current;
    (async () => {
      try {
        const key = `@kinnship/active_alerts_v1_${user.id}`;
        const cached = await AsyncStorage.getItem(key);
        if (cached && !cancelled && acceptedAtRead === acceptedAlertsRevision.current) {
          const parsed = JSON.parse(cached) as ApiAlert[];
          // Only restore alerts that are still unresolved. Acknowledging a
          // notification does not resolve its underlying battery condition.
          // A battery_recovered push resolves the low_battery alert
          // on the backend before the cache is refreshed; if the caregiver
          // force-kills and restarts the app we must not flash a stale "Needs
          // Attention: 1" from the old snapshot.  Filtering by !resolved here
          // (in addition to !acknowledged) ensures a pre-recovery cache entry
          // cannot re-surface after a restart — the server is the source of
          // truth and the next /alerts fetch will write a clean snapshot.
          setActiveAlerts(parsed.filter((a: ApiAlert) => !a.resolved));
        }
      } catch (_e) {}
    })();
    return () => { cancelled = true; };
  }, [user?.id]);

  // SOS hold-to-activate. 2.5 s hold → 3-2-1 countdown overlay → fires.
  // Cancel button on the overlay aborts before any alert is sent.
  const [sosHolding, setSosHolding] = useState(false);
  const [sosCounting, setSosCounting] = useState(false);
  const [sosCountdown, setSosCountdown] = useState(3);
  const sosScale = useRef(new Animated.Value(1)).current;
  const sosHoldProgress = useRef(new Animated.Value(0)).current;
  const sosHoldAnim = useRef<Animated.CompositeAnimation | null>(null);
  const sosCountdownRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const sosDashOffset = sosHoldProgress.interpolate({
    inputRange: [0, 1],
    outputRange: [SOS_CIRCUMFERENCE, 0],
  });
  // Ref mutex — state updates batch async, so a second touch event inside
  // the same event loop tick could still read sosHolding as false. The ref
  // is checked synchronously and is bulletproof against double-tap races.
  const sosDialingRef = useRef(false);

  // Build 47 — the dashboard's old "subscribe to fresh-member broadcasts
  // and merge into local state" useEffect has been DELETED.  Member
  // updates now arrive through `useAllMembers()` from the canonical
  // store, which atomically replaces records and notifies every
  // consumer (this dashboard, the member detail screen, Leonidas,
  // SOS, etc.) simultaneously.  No more setMembers((prev) => ...)
  // merge races.

  const load = async (trigger: DashboardLoadTrigger = 'unknown') => {
    const owner = user?.id;
    // An obsolete focus callback must not invalidate the replacement owner's
    // current request merely by trying to allocate a new load revision.
    if (!owner || loadOwner.current !== owner) return;
    const revision = ++loadRevision.current;
    const isCurrentLoad = () => !!owner && loadOwner.current === owner && loadRevision.current === revision;
    if (!isCurrentLoad()) return;
    // Pipeline instrumentation — record what triggered this refresh
    // so Diagnostics can show the full event sequence.
    try { logPipelineEvent({ stage: 'dashboard-load', trigger }); } catch (_e) {}
    // ============================================================
    //  v1.2.0 (43) — Dashboard Refresh Log (pure additive)
    // ============================================================
    //  Open a new entry on every load() invocation regardless of
    //  trigger.  All timestamps + raw response + cascade are written
    //  here; this is the canonical source of truth for "what did the
    //  /members API return to Charles" during a stale-render incident.
    setLoadError(false);
    const trace = createDashboardLoadTrace(trigger, isCurrentLoad);
    try {
      // Capture this caller's members request/join time before dispatching
      // optional safety requests. Existing API instrumentation captures the
      // original request start when joining an already pending response.
      trace.sent();
      let mRes: any = null;
      try {
        // Join the same in-flight raw /members response as canonical
        // foreground sync instead of starting a competing request. Unlike
        // fetchAll's cached fallback, this preserves response status, Date
        // header, raw payload and rejection for the diagnostic trace. The
        // trace's sent time is this caller's join/request time; API startup
        // instrumentation retains the actual network dispatch duration.
        //
        // This is NOT a state-ownership bypass: the line directly
        // below feeds `m.data` into the canonical store via
        // `memberStore.upsertMany()`, so every consumer of
        // `useAllMembers()` / `useMember(id)` sees the same record
        // this dashboard renders.  The dashboard is one of several
        // writers into the canonical store, not an owner of
        // independent state.
        // Billing is optional presentation, not authority for family data.
        // Its retries must never hold the first usable Family screen.
        void getBillingStatus(operationOrigin('dashboard', null)).then(value => {
          if (isCurrentLoad()) setBilling(value);
        }).catch(() => {});
        // Non-blocking 48-hour upcoming appointment indicator (server-authorized).
        if (typeof getUpcomingAppointmentsSummary === 'function') {
          void getUpcomingAppointmentsSummary().then(value => {
            if (isCurrentLoad() && value?.by_member) setUpcomingAppointments(value.by_member);
          }).catch(() => {});
        }
        // Safety data still starts immediately, but neither request may hide
        // the entire Family screen behind its latency/retries. Unknown is not
        // a zero/healthy result. Each callback belongs to this account AND
        // this load, so an older response cannot replace a newer refresh.
        setSummaryStatus('pending');
        setAlertsStatus('pending');
        markStartupMilestone('dashboard_requests_dispatched');
        void api.get<DashboardSummary>('/summary', { requestOrigin: operationOrigin('dashboard') }).then(s => {
          if (!isCurrentLoad()) return;
          if (!Array.isArray(s.data?.members) || !Array.isArray(s.data?.missed_medication_details)) {
            throw new Error('Invalid family safety summary');
          }
          setSummary(s.data.members);
          setMissedMedicationDetails(s.data.missed_medication_details);
          setSummaryStatus('ready');
          markStartupMilestone('dashboard_summary_received');
        }).catch(() => {
          if (!isCurrentLoad()) return;
          setSummaryStatus('failed');
          markStartupMilestone('dashboard_summary_failed');
        });
        void api.get('/alerts', { requestOrigin: operationOrigin('dashboard') }).then(ar => {
          if (!isCurrentLoad()) return;
          if (!Array.isArray(ar.data)) throw new Error('Invalid family alerts');
          const freshAlerts = (ar.data as ApiAlert[]).filter(a => !a.resolved);
          acceptedAlertsRevision.current += 1;
          setActiveAlerts(freshAlerts);
          setAlertsStatus('ready');
          markStartupMilestone('dashboard_alerts_received');
          // Preserve unresolved incidents across recreation; never write an
          // empty snapshot on request failure or from a superseded load.
          void AsyncStorage.setItem(
            `@kinnship/active_alerts_v1_${owner}`, JSON.stringify(freshAlerts),
          ).catch(() => {});
        }).catch(() => {
          if (!isCurrentLoad()) return;
          setAlertsStatus('failed');
          markStartupMilestone('dashboard_alerts_failed');
        });
        const m = await getMembersResponse();
        if (!isCurrentLoad()) return;
        markStartupMilestone('dashboard_members_received');
        mRes = m;
        // Build #59 — fire the invites fetch in parallel too so the
        // "Invitation Pending" section stays in sync with members on
        // every dashboard load.  Kept out of the Promise.all above so
        // an invites-endpoint hiccup can never block the primary
        // /members render path.
        //
        // Build #61 — client-side belt over the backend suspenders in
        // list_invites().  If for ANY reason a "pending" invite comes
        // back for a recipient whose account is already in the family
        // (stale row from a pre-hotfix build, race between /join and
        // list_invites, dashboard reading its own cached response,
        // etc.), silently hide the ghost pending card so the caregiver
        // never sees a "Pending" pill for someone they can literally
        // see in their family right now on the same screen.
        listFamilyInvites()
          .then((r) => {
            const memberEmails = new Set(
              (m?.data || []).map((mm: Member) =>
                (mm.user_id ? String(mm.name || '').toLowerCase() : ''),
              ),
            );
            // Better source: look up email via /members won't have it —
            // dashboard members[] doesn't carry an email column.  We rely
            // on invite.invitee_email + the backend's server-side heal.
            // If the backend has correctly transitioned the row to
            // "accepted", the .filter below already excludes it.  This
            // Set-based hide is a NAME-based safety net for the rare
            // pre-hotfix rows that still say "pending" AND the caregiver
            // has a member with the same display name.
            void memberEmails;
            setPendingInvites(
              (r?.invites || []).filter((iv) => {
                if (iv.status !== 'pending') return false;
                // Name-collision safety net: hide any pending invite
                // whose invitee_name matches an existing member.  This
                // is best-effort because members[] doesn't expose
                // email — the primary heal is server-side.
                const invName = (iv.invitee_name || '').trim().toLowerCase();
                if (!invName) return true;
                const nameClash = (m?.data || []).some(
                  (mm: Member) => (mm.name || '').trim().toLowerCase() === invName,
                );
                return !nameClash;
              }),
            );
          })
          .catch(() => { /* non-fatal */ });
        // Capture full raw response + status + Date header BEFORE any
        // mutation.  This is the immutable record of "what the API
        // returned to this device at this exact moment in time".
        trace.received({
            status: m?.status ?? null,
            raw_members: Array.isArray(m?.data) ? m.data : null,
            server_date_header:
              (m?.headers?.date as string | undefined) ||
              (m?.headers?.Date as string | undefined) ||
              null,
        });
        // v1.2.8 instrumentation (kept for backwards compat with
        // existing tests that read the screenRenderLog).
        void (async () => { try {
          const list: any[] = Array.isArray(m.data) ? m.data : [];
          await logScreenRender({
            src: 'dashboard-fetch',
            memberCount: list.length,
          });
          for (const mb of list) {
            if (!isCurrentLoad()) return;
            await logScreenRender({
              src: 'dashboard-fetch',
              memberId: mb?.id,
              lat: mb?.latitude,
              lon: mb?.longitude,
              lastSeen: mb?.last_seen ?? null,
              locationName: mb?.location_name ?? null,
            });
          }
        } catch (_e) {} })();
        // Build 47 — atomic write to the canonical store.  Every
        // subscriber (this dashboard via useAllMembers, the member
        // detail screen, Leonidas via getMyLastSeenMs, etc.) sees the
        // exact same record at the same moment.  Never partial:
        // upsertMany replaces each member's full object reference.
        const receivedMembers = stampMembersResponse(
          Array.isArray(m.data) ? m.data : [],
          Date.now(),
        );
        if (!isCurrentLoad()) return;
        memberStore.upsertMany(receivedMembers);
        setLoadError(false);
        trace.committed();
      } catch (e: any) {
        trace.failed(String(e?.response?.status ? `HTTP ${e.response.status}` : e?.message || e));
        throw e;
      }

      // v1.3.2 — pull-on-stale: 60 s freshness threshold (was 2 min).
      // For any family member whose last_seen is older than 60 s, ask
      // the backend to send a silent push to that member's device
      // requesting a fresh GPS upload.  The locationRefreshState
      // helper marks the member as "refreshing" so MemberCard can
      // show a spinner indicator, and the next /members poll clears
      // the spinner once a newer last_seen arrives.
      try {
        const list: any[] = Array.isArray(mRes?.data) ? mRes.data : [];
        const now = Date.now();
        for (const mb of list) {
          if (!mb?.id) continue;
          const seenMs = mb?.last_seen ? new Date(mb.last_seen).getTime() : 0;
          // Clear any in-flight refresh marker that has a newer last_seen.
          if (seenMs) clearRefreshIfNewer(mb.id, seenMs);
          // Skip my OWN member row — I never need to pull-on-stale
          // for myself; this device uploads its own GPS directly.
          if (user?.id && mb?.user_id === user.id) continue;
          if (!seenMs || (now - seenMs) >= STALE_THRESHOLD_MS) {
            requestMemberRefresh(mb.id, seenMs || null);
            // Record exactly which members triggered the silent-push
            // cascade.  This is what links the member's per-minute "K"
            // notifications back to Charles's pull-on-stale logic.
            trace.stale(mb.id);
          }
        }
      } catch (_e) {}
    } catch (_e) {
      // Top-level catch — already recorded as error on the entry.
      if (isCurrentLoad()) setLoadError(true);
    } finally {
      if (isCurrentLoad()) {
        setLoading(false);
        markStartupMilestone('dashboard_initial_load_completed');
      }
    }
  };

  useFocusEffect(useCallback(() => {
    // Stale-while-revalidate: only show the spinner on the VERY FIRST load
    // (when members is empty). Subsequent tab focuses revalidate silently in
    // the background to avoid the jarring spinner-flash that v6 testers
    // reported as a perceived perf regression.
    setLoading((prev) => members.length === 0 ? true : prev);
    markStartupMilestone('dashboard_initial_load_started');
    void load('focus');
    // Reset SOS dialing mutex on every focus return so the FAB is never
    // permanently locked after the user returns from an SOS flow.
    sosDialingRef.current = false;

    // ============================================================
    //  v1.2.2 — Dashboard freshness improvements
    // ============================================================
    //
    //  Until v1.2.1, the only triggers that refetched /members and
    //  /summary were (a) tab focus, (b) pull-to-refresh, and (c) the
    //  load() inside quickCheckIn.  Symptom: Charles could sit on
    //  Dashboard for hours with a member's location going stale in
    //  React state while the backend was being updated normally —
    //  he'd only see fresh data after switching tabs or pull-down.
    //
    //  Three new triggers, all gated to this tab being focused so we
    //  never refetch in the background or on screens that don't
    //  care:
    //
    //   1. Visible-tab polling — every 60 s while focused.  Cheap;
    //      /members and /summary are both small JSON payloads with
    //      no DB indexes that would hot-spot.
    //
    //   2. AppState 'active' — refetch the instant the user brings
    //      the app back to foreground (most common path for "I just
    //      opened the app and a member's dot is wrong").
    //
    //   3. Notification arrival — refetch whenever ANY push lands
    //      while focused (member checked in, fall, missed check-in,
    //      battery_recovered, etc.).  This covers the foreground path
    //      for battery recovery: when a member's phone is plugged in,
    //      check_low_battery() resolves the low_battery alert and sends
    //      a battery_recovered push; this listener fires load() so
    //      Needs Attention drops to 0 immediately without waiting for
    //      the 60 s poll.  AppState 'active' (handler #2 above) covers
    //      the background path — if the push arrives while the app is
    //      backgrounded, load() fires the instant the caregiver opens
    //      the app.  Uses Notifications.addNotificationReceivedListener
    //      directly so it stacks with the global routing listener in
    //      _layout.tsx without clobbering it.
    //
    //  All three handlers are torn down in the cleanup so leaving
    //  Dashboard (tab switch, navigate to /settings, etc.) stops the
    //  polling and unsubscribes the listeners — no background work.
    const pollId = setInterval(() => {
      load('interval-60s').catch(() => {});
    }, 60_000);
    refreshWelfareChecks().catch(() => {});
    const welfarePollId = setInterval(() => {
      refreshWelfareChecks().catch(() => {});
    }, 10_000);

    const appStateSub = AppState.addEventListener('change', (next) => {
      if (next === 'active') load('appstate-active').catch(() => {});
    });

    const notifSub = Notifications.addNotificationReceivedListener(() => {
      load('notif-received').catch(() => {});
      refreshWelfareChecks().catch(() => {});
    });

    // v1.2.9 — active-mode location watcher.
    //
    // While this tab is focused (the user is actively looking at the
    // family map), subscribe to high-accuracy position updates and
    // upload directly on every >50 m / >15 s of movement.  This is
    // the "near-realtime tracking while in the app" mode — the
    // background task can still throttle, but as long as the member has
    // the app open while moving, her dot keeps pace with her.
    //
    // Auto-tears down on tab blur, so battery cost only applies
    // during active engagement.  Falls back silently if permission
    // is denied or the platform is web.
    let focused = true;
    let acquiring = false;
    const refreshPosition = async () => {
      if (acquiring || !focused) return;
      acquiring = true;
      try { await refreshForegroundLocation('dashboard-focus', () => focused); }
      catch { /* fail closed; the native engine remains the primary tracker */ }
      finally { acquiring = false; }
    };
    void refreshPosition();
    const positionPoll = setInterval(() => void refreshPosition(), 15_000);

    return () => {
      clearInterval(pollId);
      clearInterval(welfarePollId);
      appStateSub.remove();
      notifSub.remove();
      focused = false;
      clearInterval(positionPoll);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [members.length, user?.id]));

  useEffect(() => {
    (async () => {
      try {
        const { status } = await foregroundLocationForAutomaticCaller();
        if (status !== 'granted' || members.length === 0 || !user?.id) return;

        // ============================================================
        //  CRITICAL: send the GPS to MY OWN member record, not members[0]
        // ============================================================
        //
        // Earlier code did: api.put(`/members/${members[0].id}/location`)
        //
        // That blindly wrote THIS device's coordinates onto whichever
        // member happened to be first in the family-group list.  Two
        // problems:
        //
        //   1. Caregivers (who don't have a member record of their own)
        //      were overwriting the senior's coordinates.
        //   2. With multiple seniors in one group (e.g. two family members),
        //      whoever opened the app would overwrite the other's
        //      location — symptom reported: "the member's location
        //      shows another member's stale coords; the member has moved
        //      her dot never updates."
        //
        // Correct match: members[].user_id === current user.id.  This
        // requires the backend's member↔user linkage (commit bef9f37)
        // to be populated.  If no match is found (e.g. caregiver, or
        // pre-linkage account), we DO NOT send — silently no-op rather
        // than corrupt someone else's record.
        const me = members.find((m) => m.user_id === user.id);
        if (!me) {
          // Caregiver, unlinked senior, or stale token.  Logging only
          // in __DEV__ to keep production console clean.
          if (__DEV__) {
            console.log(
              '[dashboard] skipping location update — no member row ' +
              'with user_id matching current user.id'
            );
          }
          return;
        }

        // Publication is owned by the focus-scoped guarded refresh above.
        // No second, unfenced mount acquisition may race native GPS.
      } catch (_e) {}
    })();
  }, [members.length, user?.id]);

  const onRefresh = async () => {
    setRefreshing(true);
    await load('pull-to-refresh');
    setRefreshing(false);
  };

  // startCountdown — begins the 3-2-1 overlay after the hold completes.
  // Each tick fires a light haptic. At zero: heavy haptic, then navigate
  // to /sos-sending which owns GPS + POST /sos + 911 dialer launch.
  //
  // The 911 dialer is launched by sos-sending AFTER the backend confirms
  // the SOS — caregivers are notified before the user enters the phone app.
  // If the backend call fails, the error screen offers Retry and does NOT
  // open the dialer, preventing a silent failure where the user assumes
  // their family was notified when they were not.
  const startCountdown = useCallback(() => {
    setSosCounting(true);
    setSosCountdown(3);
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
    let count = 3;
    sosCountdownRef.current = setInterval(() => {
      count -= 1;
      if (count > 0) {
        setSosCountdown(count);
        Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
      } else {
        clearInterval(sosCountdownRef.current!);
        sosCountdownRef.current = null;
        // Close overlay synchronously in this tick — v6.6 ordering.
        setSosCounting(false);
        Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Heavy);
        sosDialingRef.current = true; // prevent re-trigger during navigation
        router.push('/sos-sending');
      }
    }, 1000);
  }, [router]);

  const cancelCountdown = useCallback(() => {
    if (sosCountdownRef.current) {
      clearInterval(sosCountdownRef.current);
      sosCountdownRef.current = null;
    }
    setSosCounting(false);
    setSosCountdown(3);
    sosDialingRef.current = false; // release mutex — no alert was sent
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    Animated.spring(sosScale, { toValue: 1, useNativeDriver: true, friction: 6 }).start();
  }, [sosScale]);

  const onSosHoldStart = useCallback(() => {
    if (sosDialingRef.current) return;
    setSosHolding(true);
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light); // finger-down feedback
    // Enlarge 7 % on hold-start so the user gets physical confirmation the gesture registered.
    Animated.spring(sosScale, { toValue: 1.07, useNativeDriver: true, friction: 8, tension: 120 }).start();
    sosHoldProgress.setValue(0);
    sosHoldAnim.current = Animated.timing(sosHoldProgress, {
      toValue: 1,
      duration: 2500,
      useNativeDriver: false, // SVG strokeDashoffset is not supported by the native driver
    });
    sosHoldAnim.current.start(({ finished }) => {
      if (!finished) return; // released early — onSosHoldEnd handles cleanup
      setSosHolding(false);
      sosHoldProgress.setValue(0);
      Animated.spring(sosScale, { toValue: 1, useNativeDriver: true, friction: 6 }).start();
      // Stronger haptic on hold-complete — physical confirmation that SOS activated.
      Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
      startCountdown();
    });
  }, [sosHoldProgress, sosScale, startCountdown]);

  const onSosHoldEnd = useCallback(() => {
    if (!sosHoldAnim.current) return; // already completed naturally — no-op
    sosHoldAnim.current.stop();
    sosHoldAnim.current = null;
    setSosHolding(false);
    sosHoldProgress.setValue(0);
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light); // cancellation feedback
    Animated.spring(sosScale, { toValue: 1, useNativeDriver: true, friction: 6 }).start();
  }, [sosScale, sosHoldProgress]);

  const quickCheckIn = (m: Member) => {
    // Navigate immediately — the check-in screen owns the GPS + API call
    // and shows Loading → Success → Error (mirrors the SOS architecture).
    // Success is only shown after the server returns 200.
    router.push({ pathname: '/check-in', params: { memberId: m.id, name: m.name } });
  };

  const sendWelfareCheck = async (m: Member) => {
    if (sendingWelfareCheck[m.id]) return;
    setSendingWelfareCheck((previous) => ({ ...previous, [m.id]: true }));
    try {
      const response = await api.post(`/members/${m.id}/welfare-check`);
      setWelfareChecks((previous) => ({
        ...previous,
        [m.id]: {
          request_id: response.data.request_id,
          status: 'pending',
          created_at: response.data.created_at || new Date().toISOString(),
        },
      }));
    } catch (_e) {
      Alert.alert('Couldn’t send check-in', 'Please check your connection and try again.');
    } finally {
      setSendingWelfareCheck((previous) => ({ ...previous, [m.id]: false }));
    }
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <ActivityIndicator color={Colors.primary} size="large" />
        </View>
      </SafeAreaView>
    );
  }

  const seniors = members.filter(m => m.role === 'senior');
  const family = members.filter(m => m.role === 'family');
  const sumOf = (id: string) => summary.find(s => s.member_id === id);

  const totalMedMissed = missedMedicationDetails.length;
  const needsAttentionIssues = buildNeedsAttentionIssues({
    members,
    summary,
    missedMedicationDetails,
    activeAlerts,
    activeEmergency,
  });
  const needsAttentionCount = needsAttentionIssues.length;
  const safetyReady = summaryStatus === 'ready' && alertsStatus === 'ready';
  const safetyFailed = summaryStatus === 'failed' || alertsStatus === 'failed';

  return (
    <SafeAreaView style={styles.safe} edges={['top', 'left', 'right']}>
      <ScrollView
        style={styles.familyScroll}
        contentContainerStyle={styles.familyScrollContent}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={Colors.primary} />}
      >
        <View style={styles.header}>
          <View>
            <Text style={styles.hello}>Hello,</Text>
            <Text style={styles.name}>{user?.full_name?.split(' ')[0] || 'there'} 👋</Text>
          </View>
          <View style={styles.headerActions}>
            <TouchableOpacity testID="dashboard-settings" onPress={() => router.push('/(tabs)/me')} style={styles.iconBtn}>
              <Icon name="settings" size={20} color={Colors.textSecondary} />
            </TouchableOpacity>
            <TouchableOpacity testID="dashboard-logout" onPress={logout} style={styles.iconBtn}>
              <Icon name="log-out-outline" size={20} color={Colors.textSecondary} />
            </TouchableOpacity>
          </View>
        </View>

        {/* Welcome banner — shown once after onboarding completes.
            Auto-dismisses after 3 s.  Not full-screen, just a small
            celebratory moment that creates closure before the user
            explores their family dashboard. */}
        {showWelcomeBanner && (
          <View style={styles.welcomeBanner} testID="dashboard-welcome-banner">
            <Text style={styles.welcomeBannerText}>✅ You&apos;re all set. Welcome to Kinnship!</Text>
          </View>
        )}

        {/* Build 50 hotfix — Active-Emergency banner.  Shown when an
            unresolved SOS is detected in the family group.  The banner
            is passive (never yanks the user), always visible until the
            alert is resolved or auto-dismissed by a 404. */}
        {activeEmergency ? (
          <TouchableOpacity
            testID="dashboard-active-emergency-banner"
            style={styles.emergencyBanner}
            onPress={() => router.push(`/alert/${activeEmergency.id}`)}
            activeOpacity={0.85}
          >
            <Text style={styles.emergencyBannerEmoji}>🆘</Text>
            <View style={{ flex: 1 }}>
              <Text style={styles.emergencyBannerTitle}>
                Unresolved emergency — {activeEmergency.member_name}
              </Text>
              <Text style={styles.emergencyBannerBody}>
                Tap to open the incident screen and resolve.
              </Text>
            </View>
            <Icon name="chevron-forward" size={22} color={Colors.surface} />
          </TouchableOpacity>
        ) : null}

        <View style={styles.summaryCard}>
          <View style={styles.summaryItem}>
            <Text style={styles.summaryNum}>{members.length}</Text>
            <Text style={styles.summaryLbl}>Members</Text>
          </View>
          <View style={styles.summaryDivider} />
          <TouchableOpacity
            testID="dashboard-needs-attention"
            style={[styles.summaryItem, needsAttentionCount > 0 && styles.summaryItemAlert]}
            disabled={needsAttentionCount === 0}
            onPress={() => setShowNeedsAttention(true)}
            activeOpacity={0.75}
            accessibilityRole={needsAttentionCount > 0 ? 'button' : undefined}
            accessibilityLabel={safetyReady ? `${needsAttentionCount} issues need attention` : 'Safety status not fully verified'}
          >
            <Text style={[styles.summaryNum, needsAttentionCount > 0 && styles.summaryMissedText]}>
              {safetyReady ? needsAttentionCount : needsAttentionCount > 0 ? `${needsAttentionCount}+` : '—'}
            </Text>
            <Text style={[styles.summaryLbl, needsAttentionCount > 0 && styles.summaryMissedText]}>
              Needs Attention
            </Text>
          </TouchableOpacity>
          <View style={styles.summaryDivider} />
          <TouchableOpacity
            testID="dashboard-missed-meds"
            style={[styles.summaryItem, totalMedMissed > 0 && styles.summaryItemAlert]}
            disabled={totalMedMissed === 0}
            onPress={() => setShowMissedMedications(true)}
            activeOpacity={0.75}
            accessibilityRole={totalMedMissed > 0 ? 'button' : undefined}
            accessibilityLabel={summaryStatus === 'ready' ? `${totalMedMissed} missed medications` : 'Missed medications not yet verified'}
          >
            <Text style={[styles.summaryNum, totalMedMissed > 0 && styles.summaryMissedText]}>
              {summaryStatus === 'ready' ? totalMedMissed : totalMedMissed > 0 ? `${totalMedMissed}+` : '—'}
            </Text>
            <Text style={[styles.summaryLbl, totalMedMissed > 0 && styles.summaryMissedText]}>Missed meds</Text>
          </TouchableOpacity>
        </View>

        {!safetyReady && (
          <Text testID="dashboard-safety-pending" style={styles.loadErrorMsg} accessibilityRole="alert">
            {safetyFailed ? 'Some safety checks are unavailable.' : 'Checking safety status…'}
            {' '}Any existing alerts and medication details are last known, not a fresh all-clear.
          </Text>
        )}

        <View style={styles.sectionHeader}>
          <Text style={styles.sectionTitle}>Your Family</Text>
          <View style={styles.familyActions}>
            <TouchableOpacity
              testID="manage-family-btn"
              onPress={() => router.push('/family-group')}
              style={styles.addBtn}
              accessibilityRole="button"
              accessibilityLabel="Manage family"
            >
              <Icon name="people" size={16} color={Colors.primary} />
              <Text style={styles.addBtnText}>Manage</Text>
            </TouchableOpacity>
            <TouchableOpacity
              testID="add-member-btn"
              onPress={() => router.push('/add-member')}
              style={styles.addBtn}
              accessibilityRole="button"
              accessibilityLabel="Add family member"
            >
              <Icon name="add" size={16} color={Colors.primary} />
              <Text style={styles.addBtnText}>Add</Text>
            </TouchableOpacity>
          </View>
        </View>

        {seniors.length > 0 && <Text style={styles.subSection}>👴 Seniors</Text>}
        {seniors.map(m => (
          <MemberCard key={m.id} member={m} sum={sumOf(m.id)} isSenior
            issues={needsAttentionIssues.filter(issue => issue.memberId === m.id)}
            onPress={() => router.push(`/member/${m.id}`)}
            onCheckIn={m.user_id === user?.id ? () => quickCheckIn(m) : undefined}
            onWelfareCheck={m.user_id && m.user_id !== user?.id ? () => sendWelfareCheck(m) : undefined}
            welfareCheck={welfareChecks[m.id]}
            welfareCheckSending={!!sendingWelfareCheck[m.id]}
            nextAppointment={upcomingAppointments[m.id]}
            onOpenAppointments={upcomingAppointments[m.id] ? () => router.push({
              pathname: '/appointments/[memberId]',
              params: {
                memberId: m.id,
                memberName: m.name,
                highlightAppointmentId: upcomingAppointments[m.id].id,
              },
            } as any) : undefined}
          />
        ))}

        {family.length > 0 && <Text style={styles.subSection}>👨‍👩‍👧 Family</Text>}
        {family.map(m => (
          <MemberCard key={m.id} member={m} sum={sumOf(m.id)}
            issues={needsAttentionIssues.filter(issue => issue.memberId === m.id)}
            onPress={() => router.push(`/member/${m.id}`)}
            onCheckIn={m.user_id === user?.id ? () => quickCheckIn(m) : undefined}
            onWelfareCheck={m.user_id && m.user_id !== user?.id ? () => sendWelfareCheck(m) : undefined}
            welfareCheck={welfareChecks[m.id]}
            welfareCheckSending={!!sendingWelfareCheck[m.id]}
            nextAppointment={upcomingAppointments[m.id]}
            onOpenAppointments={upcomingAppointments[m.id] ? () => router.push({
              pathname: '/appointments/[memberId]',
              params: {
                memberId: m.id,
                memberName: m.name,
                highlightAppointmentId: upcomingAppointments[m.id].id,
              },
            } as any) : undefined}
          />
        ))}

        {loadError && members.length === 0 && (
          <View style={styles.loadErrorCard} testID="dashboard-load-error">
            <Icon name="cloud-offline-outline" size={40} color={Colors.error} />
            <Text style={styles.loadErrorTitle}>Couldn&apos;t load your family.</Text>
            <Text style={styles.loadErrorMsg}>Please check your connection and try again.</Text>
            <TouchableOpacity
              testID="dashboard-retry"
              onPress={() => load('pull-to-refresh')}
              activeOpacity={0.8}
              style={styles.loadRetryBtn}
            >
              <Text style={styles.loadRetryText}>Retry</Text>
            </TouchableOpacity>
          </View>
        )}
        {!loadError && members.length === 0 && (
          <View style={styles.empty}>
            <Text style={{ fontSize: 36 }}>👨‍👩‍👧</Text>
            <Text style={styles.emptyText}>No family members yet. Tap &quot;Add&quot; to get started.</Text>
          </View>
        )}

        {/* Build #59 — Pending Invitations section.  Renders any
            invites the caregiver has sent but the invitee hasn't
            accepted yet.  Each row shows the invitee's name, email,
            and expiry, plus a "Cancel" affordance to revoke a
            mis-sent invite.  Refreshes automatically on every
            dashboard load and pull-to-refresh. */}
        {pendingInvites.length > 0 && (
          <View style={styles.pendingSection} testID="pending-invites-section">
            <Text style={styles.subSection}>🟡 Invitation Pending</Text>
            {pendingInvites.map((iv) => (
              <PendingInviteCard
                key={iv.id}
                invite={iv}
                onCancel={async () => {
                  try {
                    await revokeFamilyInvite(iv.id);
                    setPendingInvites((prev) => prev.filter((x) => x.id !== iv.id));
                  } catch (_e) { /* non-fatal, keep card */ }
                }}
              />
            ))}
          </View>
        )}

        {billing && billing.plan === 'free' && members.length > 0 && (
          <TouchableOpacity
            testID="dashboard-upgrade-banner"
            activeOpacity={0.85}
            onPress={() => router.push('/upgrade')}
            style={styles.upgradeBanner}
          >
            <View style={styles.upgradeIconWrap}>
              <Text style={styles.upgradeIcon}>⭐</Text>
            </View>
            <View style={styles.upgradeTextBlock}>
              <Text style={styles.upgradeTitle} numberOfLines={2}>Explore Silver and Gold</Text>
              <Text style={styles.upgradeSub} numberOfLines={2}>
                Silver: 3 people. Gold: 9 people. Owner included. See store pricing and availability.
              </Text>
              {typeof billing.members_remaining === 'number' && billing.member_limit !== null ? (
                <Text style={styles.upgradeUsage} numberOfLines={1}>
                  {billing.members_remaining > 0
                    ? `${billing.members_remaining} of ${billing.member_limit} slots left`
                    : `All ${billing.member_limit} free slots used`}
                </Text>
              ) : null}
            </View>
            <View testID="dashboard-upgrade-cta" style={styles.upgradeCta}>
              <Text style={styles.upgradeCtaText}>Upgrade</Text>
            </View>
          </TouchableOpacity>
        )}
      </ScrollView>

      <Modal
        visible={showNeedsAttention && needsAttentionCount > 0}
        transparent
        animationType="fade"
        onRequestClose={() => setShowNeedsAttention(false)}
      >
        <View style={styles.missedModalBackdrop}>
          <View
            style={[
              styles.missedModalCard,
              getDashboardModalCardStyle(insets.bottom),
            ]}
            testID="needs-attention-modal"
            accessibilityViewIsModal
          >
            <View style={styles.missedModalHeader}>
              <Text style={styles.missedModalTitle}>Needs Attention</Text>
              <TouchableOpacity
                testID="needs-attention-close"
                onPress={() => setShowNeedsAttention(false)}
                accessibilityRole="button"
                accessibilityLabel="Close needs attention"
                style={styles.missedModalClose}
              >
                <Icon name="close" size={22} color={Colors.textPrimary} />
              </TouchableOpacity>
            </View>
            <ScrollView
              style={styles.missedModalList}
              testID="needs-attention-list"
              scrollEnabled={shouldScrollDashboardModalList(needsAttentionIssues.length)}
              nestedScrollEnabled
              showsVerticalScrollIndicator={shouldScrollDashboardModalList(needsAttentionIssues.length)}
            >
              {needsAttentionIssues.map((issue, index) => (
                <View
                  key={issue.id}
                  testID={`needs-attention-issue-${index}`}
                  style={[
                    styles.missedMedicationRow,
                    index > 0 && styles.missedMedicationRowBorder,
                  ]}
                >
                  <Text style={styles.missedMemberName}>{issue.memberName}</Text>
                  <Text style={[
                    styles.needsAttentionIssueTitle,
                    issue.severity === 'critical' && styles.needsAttentionIssueCritical,
                  ]}>
                    {issue.title}
                  </Text>
                  <Text style={styles.missedMedicationFallback}>{issue.detail}</Text>
                  <Text style={styles.needsAttentionAction}>{issue.action}</Text>
                </View>
              ))}
            </ScrollView>
            <TouchableOpacity
              testID="needs-attention-done"
              onPress={() => setShowNeedsAttention(false)}
              style={styles.missedModalDone}
              accessibilityRole="button"
            >
              <Text style={styles.missedModalDoneText}>Done</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>

      <Modal
        visible={showMissedMedications && totalMedMissed > 0}
        transparent
        animationType="fade"
        onRequestClose={() => setShowMissedMedications(false)}
      >
        <View style={styles.missedModalBackdrop}>
          <View
            style={[
              styles.missedModalCard,
              getDashboardModalCardStyle(insets.bottom),
            ]}
            testID="missed-medications-modal"
            accessibilityViewIsModal
          >
            <View style={styles.missedModalHeader}>
              <Text style={styles.missedModalTitle}>Missed Medications</Text>
              <TouchableOpacity
                testID="missed-medications-close"
                onPress={() => setShowMissedMedications(false)}
                accessibilityRole="button"
                accessibilityLabel="Close missed medications"
                style={styles.missedModalClose}
              >
                <Icon name="close" size={22} color={Colors.textPrimary} />
              </TouchableOpacity>
            </View>
            <ScrollView
              style={styles.missedModalList}
              scrollEnabled={shouldScrollDashboardModalList(missedMedicationDetails.length)}
              nestedScrollEnabled
              showsVerticalScrollIndicator={shouldScrollDashboardModalList(missedMedicationDetails.length)}
            >
              {missedMedicationDetails.map((detail, index) => {
                const medicationLine = detail.medication_name
                  ? `${detail.medication_name}${detail.dosage ? ` — ${detail.dosage}` : ''}`
                  : null;
                return (
                  <View
                    key={detail.alert_id || `${detail.member_id}-${index}`}
                    style={[
                      styles.missedMedicationRow,
                      index > 0 && styles.missedMedicationRowBorder,
                    ]}
                    testID={`missed-medication-${index}`}
                  >
                    <Text style={styles.missedMemberName}>{detail.member_name}</Text>
                    {medicationLine ? (
                      <Text style={styles.missedMedicationName}>{medicationLine}</Text>
                    ) : (
                      <Text style={styles.missedMedicationFallback}>
                        {detail.description || 'Medication details unavailable.'}
                      </Text>
                    )}
                    {detail.scheduled_time ? (
                      <Text style={styles.missedMedicationMeta}>
                        Scheduled: {formatScheduledMedicationTime(detail.scheduled_time)}
                      </Text>
                    ) : null}
                    {detail.missed_at ? (
                      <Text style={styles.missedMedicationMeta}>
                        Missed: {formatRelativeLocal(detail.missed_at)}
                      </Text>
                    ) : detail.missed_local_date ? (
                      <Text style={styles.missedMedicationMeta}>
                        Missed: {detail.missed_local_date}
                      </Text>
                    ) : null}
                  </View>
                );
              })}
            </ScrollView>
            <TouchableOpacity
              testID="missed-medications-done"
              onPress={() => setShowMissedMedications(false)}
              style={styles.missedModalDone}
              accessibilityRole="button"
            >
              <Text style={styles.missedModalDoneText}>Done</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>

      {/* 3-2-1 countdown overlay — absolute-positioned (NOT a RN Modal)
          so there is no competing Android window when the dialer fires.
          setSosCounting(false) + launchSOS() run in the same setInterval
          tick, preserving the v6.6 "close overlay → setTimeout(0) dialer"
          ordering that solved the 10/20 Android focus-race. */}
      {sosCounting && (
        <View style={styles.sosCountdownOverlay} testID="sos-countdown-overlay">
          <View style={styles.sosCountdownCard}>
            <Text style={styles.sosCountdownEmoji}>🆘</Text>
            <Text style={styles.sosCountdownHeading}>Emergency Alert</Text>
            <Text style={styles.sosCountdownSub}>Sending in...</Text>
            <Text style={styles.sosCountdownNumber}>{sosCountdown}</Text>
            <TouchableOpacity
              testID="sos-countdown-cancel"
              onPress={cancelCountdown}
              activeOpacity={0.85}
              style={styles.sosCountdownCancel}
            >
              <Text style={styles.sosCountdownCancelText}>Cancel</Text>
            </TouchableOpacity>
          </View>
        </View>
      )}

      {/* SOS FAB — press and hold 2.5 s to trigger the countdown.
          Issue 2: hidden while an SOS is already active (the red emergency banner
          communicates the state; the FAB is redundant and adds visual clutter).
          Reappears automatically once the emergency resolves. */}
      {!activeEmergency && <View style={styles.sosFabContainer} testID="family-sos-dock" pointerEvents="box-none">
        <Text style={styles.sosFabLabel}>
          {sosHolding ? 'Release to cancel' : 'Press & hold'}
        </Text>
        <View style={{ width: SOS_RING_SIZE, height: SOS_RING_SIZE, alignItems: 'center', justifyContent: 'center' }}>
          <Svg width={SOS_RING_SIZE} height={SOS_RING_SIZE} style={StyleSheet.absoluteFill}>
            {/* Track ring — faint background arc, only visible while holding */}
            {sosHolding && (
              <Circle
                cx={SOS_RING_SIZE / 2} cy={SOS_RING_SIZE / 2}
                r={SOS_RING_RADIUS}
                stroke="rgba(255,152,0,0.35)"
                strokeWidth={8} fill="none"
              />
            )}
            {/* Progress arc — fills clockwise from 12 o'clock */}
            {sosHolding && (
              <AnimatedCircle
                cx={SOS_RING_SIZE / 2} cy={SOS_RING_SIZE / 2}
                r={SOS_RING_RADIUS}
                stroke="#FF9800" strokeWidth={8} fill="none"
                strokeDasharray={`${SOS_CIRCUMFERENCE}`}
                strokeDashoffset={sosDashOffset as any}
                strokeLinecap="round"
                rotation="-90"
                origin={`${SOS_RING_SIZE / 2}, ${SOS_RING_SIZE / 2}`}
              />
            )}
          </Svg>
          <Pressable
            testID="sos-button"
            accessibilityRole="button"
            accessibilityLabel="SOS"
            accessibilityHint="Press and hold for SOS"
            onPressIn={onSosHoldStart}
            onPressOut={onSosHoldEnd}
            android_disableSound
          >
            <Animated.View style={[styles.sosFab, { transform: [{ scale: sosScale }] }]}>
              <Text style={styles.sosFabIcon} maxFontSizeMultiplier={2}>SOS</Text>
            </Animated.View>
          </Pressable>
        </View>
      </View>}
    </SafeAreaView>
  );
}

// Build #59 — Pending Invitation card.  Renders next to real
// members but is visually distinct (amber accent, "Pending" pill)
// so caregivers can tell at a glance who hasn't accepted yet.
function PendingInviteCard({
  invite, onCancel,
}: {
  invite: FamilyInvite;
  onCancel: () => Promise<void> | void;
}) {
  const initials = (invite.invitee_name || '?')
    .split(' ').map((s) => s[0]).slice(0, 2).join('').toUpperCase();
  const expLabel = invite.expires_at
    ? new Date(invite.expires_at).toLocaleDateString(undefined, {
        month: 'short', day: 'numeric',
      })
    : null;
  return (
    <View
      testID={`pending-invite-${invite.id}`}
      style={styles.pendingCard}
    >
      <View style={styles.pendingAvatarWrap}>
        <View style={styles.pendingAvatar}>
          <Text style={styles.pendingAvatarText}>{initials}</Text>
        </View>
        <Text style={styles.pendingDot}>🟡</Text>
      </View>
      <View style={{ flex: 1, marginLeft: 14 }}>
        <Text style={styles.pendingName}>
          {invite.invitee_name}
          {invite.relationship ? (
            <Text style={styles.pendingRelation}>  ·  {invite.relationship}</Text>
          ) : null}
        </Text>
        <Text style={styles.pendingMeta} numberOfLines={1}>
          {invite.invitee_email}
        </Text>
        <View style={styles.pendingStatusRow}>
          <View style={styles.pendingBadge}>
            <Text style={styles.pendingBadgeText}>Invitation Pending</Text>
          </View>
          {expLabel ? (
            <Text style={styles.pendingExp}>Expires {expLabel}</Text>
          ) : null}
        </View>
      </View>
      <TouchableOpacity
        testID={`pending-invite-cancel-${invite.id}`}
        onPress={() => confirmPendingInviteCancellation(invite, onCancel)}
        style={styles.pendingCancelBtn}
        activeOpacity={0.7}
      >
        <Icon name="close" size={20} color={Colors.textSecondary} />
      </TouchableOpacity>
    </View>
  );
}


function MemberCard({ member, sum, isSenior, issues, onPress, onCheckIn, onWelfareCheck, welfareCheck, welfareCheckSending, nextAppointment, onOpenAppointments }: {
  member: Member; sum?: MemberSummary; isSenior?: boolean;
  issues: NeedsAttentionIssue[];
  onPress: () => void; onCheckIn?: () => void; onWelfareCheck?: () => void;
  welfareCheck?: { status: string; responded_at?: string; created_at?: string };
  welfareCheckSending?: boolean;
  nextAppointment?: UpcomingAppointmentSummary;
  onOpenAppointments?: () => void;
}) {
  const initials = member.name.split(' ').map(s => s[0]).slice(0, 2).join('').toUpperCase();
  // Build #58 — Location Sharing overrides the health dot.  When a
  // member has explicitly turned sharing OFF, the top-right glyph
  // and the small dot behind the avatar both flip to a neutral lock
  // (🔒 / grey) so the card can never read as "🟢 Tracking Healthy"
  // for a member whose location isn't being shared at all.  Health
  // status still lives underneath — we just don't paint it in a
  // colour that could be misread as "location tracking is fine".
  const sharingOff = (member as any).location_sharing_enabled === false;

  // v1.3.2 — live refresh indicator + relative "last updated" timestamp.
  // The "X min ago" age label is derived from member.last_seen at render time.
  // Re-renders are driven by the memberStore (useSyncExternalStore) whenever
  // new data arrives — no external ticker needed.  The old 20-second forceTick
  // interval has been removed: it caused every card to redraw on a fixed clock
  // even when nothing changed, producing visible flicker and wasting CPU/battery.
  const [refreshing, setRefreshing] = useState(false);
  useEffect(() => subscribeRefreshing(member.id, setRefreshing), [member.id]);
  const seenMs = member.coordinate_captured_at ? new Date(member.coordinate_captured_at).getTime() : 0;
  const ageLabel = seenMs ? formatTimeAgo(seenMs) : '';
  const freshnessNow = useGpsFreshnessClock(member.coordinate_captured_at, member.location_sharing_enabled !== false);
  const cardStatus = getFamilyCardStatus(member, issues, freshnessNow);
  const deviceStatus = cardStatus.device;
  const dot = { private: '🔒', unknown: '⚪', neutral: '⚪', healthy: '🟢', warning: '🟡', danger: '🔴' }[cardStatus.indicator];
  const dotColor = cardStatus.indicator === 'private' || cardStatus.indicator === 'unknown' || cardStatus.indicator === 'neutral'
    ? '#9CA3AF' : StatusColor(cardStatus.indicator === 'danger' ? 'critical' : cardStatus.indicator);

  // v1.2.0 (44) — log every render with the exact prop value the card
  // received and the ageLabel it rendered.  Fire-and-forget; the helper
  // never blocks render.  This pairs with the broadcast log in the
  // diagnostics timeline so we can see whether the card painted the
  // value that was just broadcast, or a stale earlier value.
  try {
    logCardRender({
      member_id: member.id,
      last_seen: member.last_seen ?? null,
      age_label: ageLabel,
      refreshing,
    });
  } catch (_e) {}

  return (
    <View
      testID={`member-card-${member.id}`}
      style={[styles.memberCard, cardStatus.hasActiveProblem && styles.memberCardAttention]}
    >
      <TouchableOpacity onPress={onPress} activeOpacity={0.85} style={styles.memberMain}>
        <View style={styles.avatarWrap}>
          {member.avatar_url ? (
            <Image source={{ uri: member.avatar_url }} style={styles.avatar} />
          ) : (
            <View style={[styles.avatar, styles.avatarFallback]}>
              <Text style={styles.avatarText}>{initials}</Text>
            </View>
          )}
          <View style={[
            styles.statusDot,
            {
              // Build #58 — health dot on the avatar corner also
              // respects Location Sharing.  Grey ring when sharing
              // is off (matches the top-right 🔒 glyph and the
              // dedicated privacy row below).
              backgroundColor: dotColor,
            },
          ]} />
        </View>
        <View style={{ flex: 1, marginLeft: 14 }}>
          <View style={styles.nameRow}>
            <Text style={styles.memberName}>{member.name}{member.age && member.age > 0 ? `, ${member.age}` : ''}</Text>
            <Text style={styles.statusEmoji}>{dot}</Text>
          </View>
          {/* Build XX — Location Sharing OFF: keep the privacy lock row.
              When sharing is enabled: show factual location freshness —
              no tracking badge, no color-coded health signal. */}
          {(member as any).location_sharing_enabled === false ? (
            <Text style={styles.memberMetaPrivacy} testID={`member-privacy-off-${member.id}`}>
              🔒 Location Sharing Off
            </Text>
          ) : (
            <>
              <Text
                testID={`member-device-status-${member.id}`}
                style={[
                  styles.deviceStatus,
                  deviceStatus.kind === 'healthy' && styles.deviceStatusHealthy,
                  deviceStatus.kind === 'delayed' && styles.deviceStatusDelayed,
                  deviceStatus.kind === 'not-responding' && styles.deviceStatusNotResponding,
                ]}
              >
                {deviceStatus.label}
              </Text>
              {deviceStatus.kind !== 'healthy' && cardStatus.contactLabel ? (
                 <Text style={styles.memberMetaFreshness}>{cardStatus.contactLabel}</Text>
              ) : null}
              {cardStatus.gpsWarning ? (
                <Text testID={`member-gps-stale-${member.id}`}
                  style={styles.memberGpsOutdated}>
                  {cardStatus.gpsWarning}
                </Text>
              ) : null}
            </>
          )}
          {/* Battery status — always shows the latest reading. Normal current
              readings stay concise; stale readings retain their age so the
              caregiver can understand why the value is marked last known. */}
          {(() => {
            const battery = cardStatus.battery;
            if (!battery) return null;
            const statusStyle =
              battery.tone === 'charging'
                ? styles.batteryLineCharging
                : battery.tone === 'low'
                  ? styles.batteryLineLow
                  : styles.batteryLineOk;

            return (
              <>
                <Text style={[styles.batteryLine, statusStyle]}>{battery.statusText}</Text>
                {battery.statusText.toLowerCase().includes('last known') ? (
                  <Text style={[styles.batteryLine, styles.batteryLineAge]}>{battery.ageLabel}</Text>
                ) : null}
              </>
            );
          })()}
          {(member as any).location_sharing_enabled !== false ? (
            <>
              <Text style={[styles.memberMeta, cardStatus.locationTone === 'neutral' && styles.memberGpsNeutral]}>
                📍 {cardStatus.locationLabel === 'Last known location' ? 'Last known location: ' : ''}
                {member.location_name || 'Unknown'}
              </Text>
              {cardStatus.locationAgeLabel ? (
                <Text style={[styles.memberMetaAge, cardStatus.locationTone === 'neutral' && styles.memberGpsNeutral]}>
                  {cardStatus.locationAgeLabel}
                </Text>
              ) : null}
            </>
          ) : null}
          {/* Build #59 — hide the medication chip row entirely when
              there's no medication schedule at all.  Previously the
              row rendered "0/0 taken" for seniors with no meds set
              up, which read as broken data.  Rule: only surface the
              chips when the senior actually has at least one
              scheduled medication for today. */}
          {isSenior && sum && sum.medication_total > 0 && (
            <View style={styles.medRow}>
              <View style={styles.medChip}>
                <Text style={styles.medChipEmoji}>💊</Text>
                <Text style={styles.medChipText}>
                  {sum.medication_taken}/{sum.medication_total} taken
                </Text>
              </View>
              {sum.medication_missed > 0 && (
                <View style={[styles.medChip, { backgroundColor: Colors.warningBg }]}>
                  <Text style={[styles.medChipText, { color: Colors.warning }]}>
                    {sum.medication_missed} missed
                  </Text>
                </View>
              )}
              {sum.weekly_compliance_percent != null && (
                <View testID={`compliance-chip-${member.id}`} style={[
                  styles.medChip,
                  { backgroundColor: sum.weekly_compliance_percent >= 80 ? Colors.successBg : Colors.warningBg }
                ]}>
                  <Text style={styles.medChipEmoji}>📊</Text>
                  <Text style={[styles.medChipText, {
                    color: sum.weekly_compliance_percent >= 80 ? Colors.success : Colors.warning,
                  }]}>
                    {sum.weekly_compliance_percent}% this week
                  </Text>
                </View>
              )}
              {sum.checked_in_today && (
                <View style={[styles.medChip, { backgroundColor: Colors.successBg }]}>
                  <Text style={[styles.medChipText, { color: Colors.success }]}>✅ Checked in</Text>
                </View>
              )}
            </View>
          )}
          {nextAppointment && onOpenAppointments ? (
            <TouchableOpacity
              testID={`member-next-appt-${member.id}`}
              onPress={onOpenAppointments}
              activeOpacity={0.8}
              style={{
                marginTop: 8,
                flexDirection: 'row',
                alignItems: 'center',
                gap: 6,
                backgroundColor: Colors.tertiary,
                borderRadius: 10,
                paddingHorizontal: 10,
                paddingVertical: 6,
                alignSelf: 'flex-start',
              }}
              accessibilityRole="button"
              accessibilityLabel={`Upcoming appointment ${nextAppointment.title}`}
            >
              <Text style={{ fontSize: 12.5, fontWeight: '800', color: Colors.primary }} numberOfLines={1}>
                📅 {formatReadableDate(nextAppointment.local_date)} · {format12HourTime(nextAppointment.local_time)} · {nextAppointment.title}
              </Text>
            </TouchableOpacity>
          ) : null}
        </View>
      </TouchableOpacity>

      {/* Embedded map preview — only when location sharing is on.
          Tapping navigates to the member detail screen (same as the
          card's main press target) which hosts the full interactive map.
          No new GPS polling: lat/lon come from the member object already
          fetched for this render.  No new geocoding: location_name is
          already resolved and shown in the text row above. */}
      {(member as any).location_sharing_enabled !== false && (
        <TouchableOpacity
          testID={`member-map-preview-${member.id}`}
          onPress={onPress}
          activeOpacity={0.92}
          style={styles.mapPreviewWrap}
        >
          {member.latitude != null && member.longitude != null ? (
            <Image
              source={{ uri: buildStaticMapUrl(member.latitude, member.longitude) }}
              style={styles.mapPreviewImg}
              resizeMode="cover"
            />
          ) : (
            <View style={styles.mapPlaceholder}>
              <Text style={styles.mapPlaceholderText}>📍 Location unavailable</Text>
            </View>
          )}
        </TouchableOpacity>
      )}

      {onCheckIn && (
        <TouchableOpacity
          testID={`member-checkin-${member.id}`}
          onPress={onCheckIn}
          activeOpacity={0.85}
          style={styles.checkinPill}
        >
          <Text style={styles.checkinPillText}>✅ Check in</Text>
        </TouchableOpacity>
      )}
      {onWelfareCheck && (
        <View style={styles.welfareCheckWrap}>
          <TouchableOpacity
            testID={`member-welfare-check-${member.id}`}
            onPress={onWelfareCheck}
            disabled={welfareCheckSending}
            activeOpacity={0.85}
            style={[styles.welfareCheckButton, welfareCheckSending && styles.welfareCheckButtonDisabled]}
          >
            {welfareCheckSending ? (
              <ActivityIndicator color={Colors.primary} size="small" />
            ) : (
              <Text style={styles.welfareCheckButtonText}>Are you OK?</Text>
            )}
          </TouchableOpacity>
          {welfareCheck?.status === 'responded' && welfareCheck.responded_at ? (
            <Text testID={`member-welfare-confirmed-${member.id}`} style={styles.welfareConfirmed}>
              ✓ {member.name} confirmed OK · {formatTimeAgo(new Date(welfareCheck.responded_at).getTime())}
            </Text>
          ) : welfareCheck?.status === 'pending' ? (
            <Text testID={`member-welfare-pending-${member.id}`} style={styles.welfarePending}>
              Waiting for {member.name} to reply
            </Text>
          ) : null}
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  header: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', paddingHorizontal: 24, paddingTop: 12, paddingBottom: 16 },
  hello: { fontSize: 16, color: Colors.textTertiary },
  name: { fontSize: 28, fontWeight: '800', color: Colors.textPrimary, marginTop: 2 },
  iconBtn: { width: 44, height: 44, borderRadius: 22, backgroundColor: Colors.surface, alignItems: 'center', justifyContent: 'center', borderWidth: 1, borderColor: Colors.border },
  headerActions: { flexDirection: 'row', gap: 10 },
  emergencyBanner: {
    marginHorizontal: 24,
    marginTop: 4,
    marginBottom: 14,
    paddingVertical: 14,
    paddingHorizontal: 16,
    borderRadius: 14,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    backgroundColor: Colors.error,
    boxShadow: '0px 6px 14px rgba(220,38,38,0.30)',
    elevation: 4,
  },
  emergencyBannerEmoji: { fontSize: 26 },
  emergencyBannerTitle: {
    color: Colors.surface,
    fontSize: 15,
    fontWeight: '800',
    letterSpacing: 0.3,
  },
  emergencyBannerBody: {
    color: Colors.surface,
    fontSize: 12.5,
    opacity: 0.92,
    marginTop: 2,
  },
  summaryCard: {
    marginHorizontal: 24, padding: 18, backgroundColor: Colors.surface, borderRadius: 20,
    flexDirection: 'row', alignItems: 'flex-start',
    boxShadow: '0px 4px 12px rgba(27,94,53,0.06)', elevation: 2,
  },
  summaryItem: { flex: 1, alignItems: 'center', justifyContent: 'flex-start' },
  summaryItemAlert: {
    backgroundColor: Colors.errorBg || '#FEE2E2',
    borderRadius: 12,
    marginVertical: -8,
    paddingVertical: 8,
  },
  summaryNum: { fontSize: 24, fontWeight: '800', color: Colors.primary },
  summaryLbl: { fontSize: 11, color: Colors.textTertiary, marginTop: 2, textTransform: 'uppercase', letterSpacing: 0.5, textAlign: 'center' },
  summaryMissedText: { color: Colors.error },
  summaryDivider: { width: 1, height: 36, backgroundColor: Colors.border },
  missedModalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'flex-end',
  },
  missedModalCard: {
    backgroundColor: Colors.surface,
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    paddingHorizontal: 20,
    paddingTop: 18,
    paddingBottom: 28,
    maxHeight: '78%',
    flexShrink: 1,
  },
  missedModalHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 8,
  },
  missedModalTitle: { fontSize: 20, fontWeight: '800', color: Colors.textPrimary },
  missedModalClose: {
    width: 40,
    height: 40,
    borderRadius: 20,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: Colors.background,
  },
  missedModalList: { flexGrow: 0, flexShrink: 1 },
  missedMedicationRow: { paddingVertical: 14 },
  missedMedicationRowBorder: { borderTopWidth: 1, borderTopColor: Colors.border },
  missedMemberName: { fontSize: 16, fontWeight: '800', color: Colors.textPrimary },
  missedMedicationName: { fontSize: 15, fontWeight: '700', color: Colors.error, marginTop: 4 },
  missedMedicationFallback: { fontSize: 14, color: Colors.textSecondary, marginTop: 4, lineHeight: 20 },
  needsAttentionIssueTitle: { fontSize: 15, fontWeight: '700', color: Colors.warning, marginTop: 4 },
  needsAttentionIssueCritical: { color: Colors.error },
  needsAttentionAction: { fontSize: 13, color: Colors.textPrimary, marginTop: 6, lineHeight: 19 },
  missedMedicationMeta: { fontSize: 13, color: Colors.textSecondary, marginTop: 4 },
  missedModalDone: {
    minHeight: 48,
    borderRadius: 12,
    backgroundColor: Colors.primary,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 10,
  },
  missedModalDoneText: { color: Colors.surface, fontSize: 15, fontWeight: '800' },
  sectionHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginHorizontal: 24, marginTop: 28, marginBottom: 8 },
  sectionTitle: { fontSize: 20, fontWeight: '700', color: Colors.textPrimary },
  familyActions: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  addBtn: { flexDirection: 'row', alignItems: 'center', backgroundColor: Colors.tertiary, paddingHorizontal: 12, paddingVertical: 8, borderRadius: 999, gap: 4 },
  addBtnText: { color: Colors.primary, fontWeight: '700' },
  subSection: { fontSize: 13, fontWeight: '700', color: Colors.textTertiary, marginHorizontal: 24, marginTop: 14, marginBottom: 6, textTransform: 'uppercase', letterSpacing: 0.6 },
  memberCard: {
    marginHorizontal: 24, marginTop: 10, padding: 14, backgroundColor: Colors.surface, borderRadius: 18,
    boxShadow: '0px 3px 10px rgba(27,94,53,0.06)', elevation: 2,
  },
  memberCardAttention: { borderWidth: 2, borderColor: Colors.warning },
  memberMain: { flexDirection: 'row', alignItems: 'center' },
  avatarWrap: { position: 'relative' },
  avatar: { width: 56, height: 56, borderRadius: 28 },
  avatarFallback: { backgroundColor: Colors.tertiary, alignItems: 'center', justifyContent: 'center' },
  avatarText: { color: Colors.primary, fontWeight: '700' },
  statusDot: { position: 'absolute', right: -2, bottom: -2, width: 14, height: 14, borderRadius: 7, borderWidth: 2, borderColor: Colors.surface },
  nameRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  memberName: { fontSize: 16, fontWeight: '700', color: Colors.textPrimary },
  statusEmoji: { fontSize: 12 },
  memberMeta: { fontSize: 13, color: Colors.textTertiary, marginTop: 1 },
  memberMetaAge: { fontSize: 11, color: Colors.textTertiary, marginTop: 1, opacity: 0.75 },
  memberGpsNeutral: { color: '#6B7280' },
  memberGpsOutdated: { fontSize: 12, color: '#9A6700', fontWeight: '400', marginTop: 2 },
  // Build XX — freshness-first family card labels.
  memberMetaFreshness: { fontSize: 12, color: Colors.textSecondary, fontWeight: '600', marginTop: 2 },
  deviceStatus: { fontSize: 14, fontWeight: '800', marginTop: 3 },
  deviceStatusHealthy: { color: Colors.success },
  deviceStatusDelayed: { color: Colors.warning },
  deviceStatusNotResponding: { color: Colors.error },
  // Build #57 — Location Sharing Off row: neutral grey lock + honest
  // copy, replaces the "📍 Location Name" line entirely so caregivers
  // can't misread a private member as tracking-healthy.
  memberMetaPrivacy: {
    fontSize: 13,
    fontWeight: '700',
    color: '#374151',
    marginTop: 2,
  },
  freshnessLabel: { fontSize: 11, color: Colors.textTertiary, marginTop: 2 },
  cardStatusPill: { marginTop: 6 },
  freshnessRow: { flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 4 },
  freshnessRefreshing: { fontSize: 11, color: Colors.primary, fontWeight: '700' },
  _refreshAllBtn_unused: {
    flexDirection: 'row', alignItems: 'center',
    backgroundColor: Colors.tertiary,
    paddingHorizontal: 12, paddingVertical: 8, borderRadius: 999, gap: 4,
  },
  _refreshAllText_unused: { color: Colors.primary, fontWeight: '700', fontSize: 13 },
  batteryLine:         { fontSize: 14, fontWeight: '700', marginTop: 5 },
  batteryLineCharging: { color: Colors.success },
  batteryLineLow:      { color: Colors.error },
  batteryLineOk:       { color: Colors.textTertiary },
  batteryLineAge:      { fontSize: 11, fontWeight: '400', color: Colors.textTertiary, marginTop: 1 },
  medRow: { flexDirection: 'row', gap: 6, marginTop: 8, flexWrap: 'wrap' },
  medChip: { flexDirection: 'row', alignItems: 'center', gap: 4, backgroundColor: Colors.tertiary, paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999 },
  medChipEmoji: { fontSize: 12 },
  medChipText: { fontSize: 12, fontWeight: '700', color: Colors.primary },
  checkinPill: {
    marginTop: 12, height: 42, borderRadius: 12, backgroundColor: Colors.primary,
    alignItems: 'center', justifyContent: 'center',
  },
  checkinPillText: { color: Colors.surface, fontWeight: '700', fontSize: 14 },
  welfareCheckWrap: { marginTop: 10, gap: 8 },
  welfareCheckButton: {
    minHeight: 44, borderRadius: 12, borderWidth: 1, borderColor: Colors.primary,
    alignItems: 'center', justifyContent: 'center', backgroundColor: Colors.surface,
  },
  welfareCheckButtonDisabled: { opacity: 0.6 },
  welfareCheckButtonText: { color: Colors.primary, fontWeight: '800', fontSize: 15 },
  welfareConfirmed: { color: Colors.primary, fontWeight: '700', fontSize: 13 },
  welfarePending: { color: Colors.textSecondary, fontWeight: '600', fontSize: 13 },
  mapPreviewWrap: {
    marginTop: 12, borderRadius: 12, overflow: 'hidden', height: 140,
  },
  mapPreviewImg: { width: '100%', height: 140 },
  mapPlaceholder: {
    height: 140, borderRadius: 12,
    backgroundColor: Colors.tertiary,
    alignItems: 'center', justifyContent: 'center',
  },
  mapPlaceholderText: { color: Colors.textTertiary, fontSize: 13, fontWeight: '600' },
  empty: { alignItems: 'center', padding: 24, marginHorizontal: 24, marginTop: 8 },
  emptyText: { color: Colors.textTertiary, marginTop: 8, textAlign: 'center' },
  familyScroll: { flex: 1, minHeight: 0 },
  familyScrollContent: { paddingBottom: 16 },
  // Reserve real space outside the scroll viewport. The non-absolute tab bar
  // already includes the system navigation inset, so don't add it again here.
  sosFabContainer: {
    flexDirection: 'row', justifyContent: 'flex-end', alignItems: 'center',
    flexShrink: 0, paddingHorizontal: 12, paddingBottom: 4, gap: 8,
  },
  sosFab: {
    width: SOS_FAB_SIZE, height: SOS_FAB_SIZE, borderRadius: SOS_FAB_SIZE / 2,
    backgroundColor: Colors.sos,
    alignItems: 'center', justifyContent: 'center', gap: 1,
    boxShadow: '0px 8px 20px rgba(220,38,38,0.45)' as any,
    ...Platform.select({ android: { elevation: 10 } }),
  },
  sosFabIcon: { fontSize: 20, fontWeight: '900', color: '#FFFFFF' },
  sosFabLabel: {
    flexShrink: 1, textAlign: 'right', fontSize: 14, fontWeight: '700',
    color: Colors.textPrimary,
  },
  // 3-2-1 countdown overlay
  sosCountdownOverlay: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: 'rgba(0,0,0,0.72)',
    alignItems: 'center',
    justifyContent: 'center',
    zIndex: 100,
  },
  sosCountdownCard: {
    width: 280,
    backgroundColor: Colors.surface,
    borderRadius: 24,
    paddingVertical: 32,
    paddingHorizontal: 28,
    alignItems: 'center',
    boxShadow: '0px 16px 40px rgba(0,0,0,0.4)' as any,
    ...Platform.select({ android: { elevation: 20 } }),
  },
  sosCountdownEmoji: { fontSize: 44, marginBottom: 8 },
  sosCountdownHeading: { fontSize: 22, fontWeight: '900', color: Colors.textPrimary, textAlign: 'center' },
  sosCountdownSub: { fontSize: 14, color: Colors.textSecondary, marginTop: 6, marginBottom: 16, textAlign: 'center' },
  sosCountdownNumber: { fontSize: 80, fontWeight: '900', color: Colors.sos, lineHeight: 88 },
  sosCountdownCancel: {
    marginTop: 24, alignSelf: 'stretch', height: 52,
    borderRadius: 14, borderWidth: 2, borderColor: Colors.border,
    alignItems: 'center', justifyContent: 'center',
  },
  sosCountdownCancelText: { fontSize: 16, fontWeight: '800', color: Colors.textPrimary },
  upgradeBanner: {
    flexDirection: 'row', alignItems: 'center',
    marginHorizontal: 20, marginTop: 24, padding: 14,
    backgroundColor: Colors.surface, borderRadius: 16,
    borderWidth: 1, borderColor: Colors.tertiary,
    boxShadow: '0px 6px 16px rgba(27,94,53,0.10)' as any,
  },
  upgradeIconWrap: {
    width: 40, height: 40, borderRadius: 20,
    backgroundColor: Colors.tertiary,
    alignItems: 'center', justifyContent: 'center',
  },
  upgradeIcon: { fontSize: 20 },
  upgradeTextBlock: { flex: 1, marginLeft: 12, marginRight: 8, minWidth: 0 },
  upgradeTitle: { fontSize: 14, fontWeight: '800', color: Colors.textPrimary, lineHeight: 18 },
  upgradeSub: { fontSize: 12, color: Colors.textSecondary, marginTop: 2 },
  upgradePrice: { fontWeight: '800', color: Colors.primary },
  upgradeUsage: { fontSize: 10.5, color: Colors.textTertiary, marginTop: 3, fontWeight: '600' },
  upgradeCta: {
    paddingHorizontal: 14, paddingVertical: 9,
    backgroundColor: Colors.primary, borderRadius: 10,
    alignItems: 'center', justifyContent: 'center',
  },
  upgradeCtaText: { color: Colors.surface, fontSize: 13, fontWeight: '800' },
  upgradeCtaArrow: { color: Colors.surface, fontSize: 16, fontWeight: '700' },


  // Build #59 — Pending Invitations styling.  Amber accents so the
  // section reads as "waiting on someone" without being alarming.
  pendingSection: { marginTop: 6, paddingHorizontal: 20 },
  welcomeBanner: {
    marginHorizontal: 24,
    marginTop: 12,
    paddingVertical: 12,
    paddingHorizontal: 16,
    backgroundColor: Colors.primary,
    borderRadius: 14,
  },
  welcomeBannerText: {
    color: Colors.surface,
    fontSize: 14,
    fontWeight: '700',
    textAlign: 'center',
  },
  pinCard: {
    marginHorizontal: 24, marginTop: 14, padding: 16,
    backgroundColor: Colors.surface, borderRadius: 18,
    borderWidth: 1, borderColor: Colors.border,
    boxShadow: '0px 2px 8px rgba(27,94,53,0.07)',
  },
  pinCardRow: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  pinCardEmoji: { fontSize: 28 },
  pinCardTitle: { fontSize: 15, fontWeight: '700', color: Colors.textPrimary },
  pinCardBody: { fontSize: 13, color: Colors.textSecondary, marginTop: 2, lineHeight: 18 },
  pinCardBtn: {
    marginTop: 14, height: 46, borderRadius: 14, backgroundColor: Colors.primary,
    alignItems: 'center', justifyContent: 'center',
  },
  pinCardBtnText: { color: Colors.surface, fontSize: 15, fontWeight: '700' },
  pendingCard: {
    flexDirection: 'row', alignItems: 'center',
    backgroundColor: '#FFFCF0',
    borderRadius: 16, padding: 14,
    marginBottom: 10,
    borderWidth: 1, borderColor: '#F4E7B0',
  },
  pendingAvatarWrap: { position: 'relative', width: 54, height: 54 },
  pendingAvatar: {
    width: 54, height: 54, borderRadius: 27,
    backgroundColor: '#FBE9A6',
    alignItems: 'center', justifyContent: 'center',
    borderWidth: 2, borderColor: '#F4E7B0',
  },
  pendingAvatarText: { fontSize: 18, fontWeight: '800', color: '#8B6D0F' },
  pendingDot: { position: 'absolute', bottom: -2, right: -2, fontSize: 16 },
  pendingName: { fontSize: 16, fontWeight: '700', color: Colors.textPrimary },
  pendingRelation: { fontSize: 13, color: Colors.textSecondary, fontWeight: '600' },
  pendingMeta: { fontSize: 13, color: Colors.textSecondary, marginTop: 2 },
  pendingStatusRow: {
    flexDirection: 'row', alignItems: 'center',
    marginTop: 6, gap: 10,
  },
  pendingBadge: {
    paddingHorizontal: 10, paddingVertical: 4,
    borderRadius: 999, backgroundColor: '#F5D66B',
  },
  pendingBadgeText: { fontSize: 11, fontWeight: '800', color: '#5C4712', letterSpacing: 0.3 },
  pendingExp: { fontSize: 11, color: Colors.textTertiary, fontWeight: '600' },
  pendingCancelBtn: {
    width: 36, height: 36, borderRadius: 18,
    alignItems: 'center', justifyContent: 'center',
    marginLeft: 6,
  },
  loadErrorCard: {
    alignItems: 'center', marginHorizontal: 24, marginTop: 24, marginBottom: 8,
    backgroundColor: Colors.errorBg || '#FEE2E2', borderRadius: 20,
    padding: 28, borderWidth: 1, borderColor: Colors.error,
  },
  loadErrorTitle: { fontSize: 17, fontWeight: '700', color: Colors.error, marginTop: 12, textAlign: 'center' },
  loadErrorMsg: { fontSize: 14, color: Colors.textSecondary, marginTop: 6, textAlign: 'center' },
  loadRetryBtn: {
    marginTop: 16, paddingHorizontal: 28, paddingVertical: 11,
    backgroundColor: Colors.error, borderRadius: 999,
  },
  loadRetryText: { color: Colors.surface, fontWeight: '700', fontSize: 15 },
});
