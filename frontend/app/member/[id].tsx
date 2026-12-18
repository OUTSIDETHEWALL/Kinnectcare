import { useCallback, useEffect, useState, useRef } from 'react';
import {
  View, Text, StyleSheet, ScrollView, TouchableOpacity, Image,
  ActivityIndicator, Alert, Linking, Platform, RefreshControl,
  AppState,
} from 'react-native';
import { useRouter, useLocalSearchParams, useFocusEffect } from 'expo-router';
import { Icon } from '../../src/Icon';
import { SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';
import * as Notifications from 'expo-notifications';
import { logScreenRender } from '../../src/screenRenderLog';
import { Colors, StatusColor } from '../../src/theme';
import { api, Member, Reminder } from '../../src/api';
import { useAuth } from '../../src/AuthContext';
import { useFamilyGroupRole } from '../../src/useFamilyGroupRole';
import MemberMap from '../../src/MemberMap';
// TrackingStatusPill removed — Build XX family screen simplification.
import { formatTime12, formatRelativeLocal, formatShortDate, getDeviceTimezone, formatTimeAgo, formatTimezone, formatPhone, selectPresenceTimestamp } from '../../src/timeFormat';
import { TimePicker12 } from '../../src/TimePicker12';
import {
  requestRefresh as requestMemberRefresh,
  clearIfNewer as clearRefreshIfNewer,
  STALE_THRESHOLD_MS,
} from '../../src/locationRefreshState';
import { formatLastSeenAge } from '../../src/locationRefresh';
import * as memberStore from '../../src/store/memberStore';
import {
  sendCheckinRequest, listCheckinsForMember, listCheckinRequestsForMember,
  CheckIn as CheckInRecord, CheckinRequest,
  Appointment, listMemberAppointments,
} from '../../src/api';
import { format12HourTime, formatReadableDate } from '../../src/AppointmentForm';
import { getRefillStatus } from '../../src/refillUtils';
import { MarkRefilledModal } from '../../src/MarkRefilledModal';

const INTERVAL_OPTIONS = [2, 4, 6, 8, 12] as const;
type CheckinMode = 'fixed' | 'interval' | 'disabled';

export default function MemberDetail() {
  const router = useRouter();
  const { id } = useLocalSearchParams<{ id: string }>();
  const { user } = useAuth();
  const familyRole = useFamilyGroupRole();
  const insets = useSafeAreaInsets();
  // Build 47 — Member detail no longer owns a local `member` state
  // object.  It reads from the canonical store via useMember(id) so
  // coordinates + last_seen + location_name + accuracy can never
  // diverge from what the Dashboard renders.
  const member = memberStore.useMember(id) ?? null;
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [history, setHistory] = useState<any | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [showCheckinSettings, setShowCheckinSettings] = useState(false);
  const [checkinTimeline, setCheckinTimeline] = useState<Array<{ kind: 'checkin'; item: CheckInRecord } | { kind: 'request'; item: CheckinRequest }>>([]);
  const [sendingRequest, setSendingRequest] = useState(false);
  const [refillModalReminder, setRefillModalReminder] = useState<Reminder | null>(null);
  const [upcomingAppointments, setUpcomingAppointments] = useState<Appointment[]>([]);
  const [canViewAppointments, setCanViewAppointments] = useState(false);
  const loadVersion = useRef(0);
  const focused = useRef(false);
  const ownerKey = `${user?.id}:${id}`;
  const currentOwner = useRef(ownerKey);
  currentOwner.current = ownerKey;
  const marking = useRef(new Set<string>());
  const [pendingMarks, setPendingMarks] = useState<string[]>([]);
  // 20-second forceTick keeps the "X min ago" relative timestamps accurate.
  const [, forceTick] = useState(0);
  // Build 47 — the old "subscribeMember + setMember merge" useEffect
  // has been DELETED.  `useMember(id)` is itself a live subscription
  // to the canonical store, so any fresh upload arriving from
  // memberStore.requestRefresh()/fetchAll()/fetchOne() rebinds this
  // component automatically — and it sees the exact same record as
  // the Dashboard at the exact same moment (atomic upsert).
  useEffect(() => {
    const t = setInterval(() => forceTick((n) => n + 1), 20_000);
    return () => clearInterval(t);
  }, []);



  const load = async () => {
    const version = ++loadVersion.current;
    const current = () => focused.current && currentOwner.current === ownerKey && version === loadVersion.current;
    try {
      // Build 47 — `/members/{id}` fetch routes through the canonical
      // store.  The store atomically upserts the returned record so
      // both this screen AND the Dashboard repaint with the same
      // {coords, last_seen, location_name, accuracy} tuple in lockstep.
      const [m, r, h] = await Promise.all([
        memberStore.fetchOne(id as string),
        api.get(`/reminders/member/${id}`),
        api.get(`/history/member/${id}?days=7`).catch(() => ({ data: null })),
      ]);
      if (!current()) return;
      // v1.2.8 instrumentation: log what the API returned BEFORE
      // any downstream consumer sees it.  This is now a proof-of-
      // canonical-record marker rather than a proof-of-setState marker.
      try {
        const md: any = m || {};
        await logScreenRender({
          src: 'member-fetch',
          memberId: md.id,
          lat: md.latitude,
          lon: md.longitude,
          lastSeen: md.last_seen ?? null,
          locationName: md.location_name ?? null,
        });
      } catch (_e) {}
      if (!current()) return;
      setReminders(r.data);
      setHistory(h.data);
      setLoadError(false);

      // Build XX — load checkin history timeline (checkins + requests interleaved).
      try {
        const [cis, reqs] = await Promise.all([
          listCheckinsForMember(id as string),
          listCheckinRequestsForMember(id as string),
        ]);
        const combined: Array<{ kind: 'checkin'; item: CheckInRecord } | { kind: 'request'; item: CheckinRequest }> = [
          ...cis.map(c => ({ kind: 'checkin' as const, item: c })),
          ...reqs.map(r => ({ kind: 'request' as const, item: r })),
        ];
        combined.sort((a, b) => new Date(b.item.created_at).getTime() - new Date(a.item.created_at).getTime());
        if (current()) setCheckinTimeline(combined.slice(0, 4));
      } catch (_e) {
        // Non-fatal — history section stays empty.
      }

      // Load upcoming appointments (non-fatal; unauthorized viewers receive 403 and hide section).
      try {
        if (typeof listMemberAppointments === 'function') {
          const apptData = await listMemberAppointments(id as string);
          if (current()) {
            setUpcomingAppointments(apptData.upcoming || []);
            setCanViewAppointments(true);
          }
        }
      } catch (_e) {
        if (current()) {
          setUpcomingAppointments([]);
          setCanViewAppointments(false);
        }
      }

      // v1.3.2 — pull-on-stale (60 s freshness threshold).  If this
      // member's last_seen is older than 60 s, ask the backend to
      // silently ping their device for a fresh GPS upload.  The
      // refresh marker drives the "Refreshing location…" indicator
      // on this screen via the locationRefreshState subscription
      // hook below.
      try {
        if (!current()) return;
        const md: any = m || {};
        if (md.id) {
          const seenMs = md.last_seen ? new Date(md.last_seen).getTime() : 0;
          if (seenMs) clearRefreshIfNewer(md.id, seenMs);
          const skipSelf = user?.id && md?.user_id === user.id;
          if (!skipSelf && (!seenMs || (Date.now() - seenMs) >= STALE_THRESHOLD_MS)) {
            requestMemberRefresh(md.id, seenMs || null);
          }
        }
      } catch (_e) {}
    } catch (_e) {
      if (current()) setLoadError(true);
    }
  };

  useFocusEffect(useCallback(() => {
    focused.current = true;
    // Silent re-fetch on subsequent focuses so the UI (including the Check In button)
    // doesn't unmount/flash. Only the very first load shows the full-screen spinner.
    load().finally(() => setLoading(false));

    // v1.2.7 — same freshness pattern as the Dashboard tab.  Until
    // this OTA the Member detail screen only reloaded on focus.  If
    // A caregiver opened a member's detail and stayed there for an hour
    // while she drove, MemberMap would render her cold-start
    // coordinates the whole time — no polling, no AppState refetch.
    // Three triggers, all gated to this screen being focused so we
    // never refetch in the background:
    //   1. 60 s poll while visible
    //   2. AppState 'active' transition
    //   3. Any notification arrival (member check-in, SOS, etc.)
    const pollId = setInterval(() => { load().catch(() => {}); }, 60_000);
    const appStateSub = AppState.addEventListener('change', (next) => {
      if (next === 'active') load().catch(() => {});
    });
    const notifSub = Notifications.addNotificationReceivedListener(() => {
      load().catch(() => {});
    });
    return () => {
      focused.current = false;
      ++loadVersion.current;
      clearInterval(pollId);
      appStateSub.remove();
      notifSub.remove();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, user?.id]));

  const onRefresh = async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  };

  const markReminder = async (rid: string, status: 'taken' | 'missed') => {
    if (!familyRole.isResolved || member?.user_id !== user?.id) return;
    if (marking.current.has(rid)) return;
    const reminder = reminders.find(r => r.id === rid);
    if (!reminder) return;
    const occurrence = reminder.action_occurrence;
    if (reminder.category === 'medication' && !occurrence) {
      Alert.alert('Refresh medication', 'Refresh this screen before recording a scheduled dose.');
      return;
    }
    marking.current.add(rid);
    setPendingMarks([...marking.current]);
    ++loadVersion.current; // A pre-action response cannot overwrite this action.
    try {
      await api.post(`/reminders/${rid}/mark`, { status, ...(occurrence || {}) });
      if (focused.current && currentOwner.current === ownerKey) await load();
    } catch (_e) {
      if (focused.current && currentOwner.current === ownerKey) {
        Alert.alert('Could not update reminder', 'The dose was not confirmed. Refresh and check its status before trying again.');
        await load();
      }
    } finally {
      marking.current.delete(rid);
      if (focused.current && currentOwner.current === ownerKey) setPendingMarks([...marking.current]);
    }
  };

  const deleteReminder = (rid: string, title: string) => {
    if (!familyRole.isOwner) return;
    Alert.alert('Remove?', `Remove "${title}"?`, [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Remove', style: 'destructive', onPress: async () => {
          try {
            await api.delete(`/reminders/${rid}`);
            load();
          } catch (_e) {
            Alert.alert('Could not remove', 'Please check your connection and try again.');
            load(); // Restore the list to its server state
          }
        } },
    ]);
  };

  const checkIn = () => {
    // Navigate immediately — the check-in screen owns the GPS + API call
    // and shows Loading → Success → Error (mirrors the SOS architecture).
    // Success is only shown after the server returns 200.
    // Build XX: only called from the self-check-in button (member.user_id === user?.id).
    router.push({ pathname: '/check-in', params: { memberId: id, name: member?.name } });
  };

  const sendAreYouOk = async () => {
    if (!id || sendingRequest) return;
    setSendingRequest(true);
    try {
      await sendCheckinRequest(id as string);
      Alert.alert('Request sent', `${member?.name} will receive an "Are you OK?" notification.`);
    } catch (e: any) {
      Alert.alert('Failed', e?.response?.data?.detail || 'Could not send request. Try again.');
    } finally {
      setSendingRequest(false);
    }
  };

  const [checkinDraftTime, setCheckinDraftTime] = useState<string>('08:00');

  const saveFixedCheckin = async (hhmm: string) => {
    if (!familyRole.isResolved || (!familyRole.isOwner && member?.user_id !== user?.id)) return;
    try {
      const r = await api.put(`/members/${id}/checkin-settings`, {
        daily_checkin_time: hhmm,
        checkin_interval_hours: null,
      });
      // Build 47 — write through the canonical store so Dashboard
      // re-renders too.  Backend returns the full member object.
      if (r?.data?.id) memberStore.upsertOne(r.data);
      setShowCheckinSettings(false);
    } catch (_e) {
      Alert.alert('Failed', 'Could not update check-in time.');
    }
  };
  const saveIntervalCheckin = async (hours: number) => {
    if (!familyRole.isResolved || (!familyRole.isOwner && member?.user_id !== user?.id)) return;
    try {
      const r = await api.put(`/members/${id}/checkin-settings`, {
        daily_checkin_time: null,
        checkin_interval_hours: hours,
      });
      if (r?.data?.id) memberStore.upsertOne(r.data);
      setShowCheckinSettings(false);
    } catch (_e) {
      Alert.alert('Failed', 'Could not update check-in interval.');
    }
  };
  const disableCheckin = async () => {
    if (!familyRole.isResolved || (!familyRole.isOwner && member?.user_id !== user?.id)) return;
    try {
      const r = await api.put(`/members/${id}/checkin-settings`, {
        daily_checkin_time: null,
        checkin_interval_hours: null,
      });
      if (r?.data?.id) memberStore.upsertOne(r.data);
      setShowCheckinSettings(false);
    } catch (_e) {
      Alert.alert('Failed', 'Could not disable check-ins.');
    }
  };

  if (loading && !member) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <ActivityIndicator color={Colors.primary} size="large" />
        </View>
      </SafeAreaView>
    );
  }

  // Edge case: not loading, no error, but member hasn't arrived in the
  // store yet (e.g. very first render tick before useFocusEffect fires).
  if (!member && !loadError) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center' }}>
          <ActivityIndicator color={Colors.primary} size="large" />
        </View>
      </SafeAreaView>
    );
  }

  if (!member && loadError) {
    return (
      <SafeAreaView style={styles.safe}>
        <View style={styles.header}>
          <TouchableOpacity testID="member-back" onPress={() => router.back()} style={styles.iconBtn} hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}>
            <Icon name="arrow-back" size={28} color={Colors.textPrimary} />
          </TouchableOpacity>
          <Text style={styles.headerTitle}>Member</Text>
          <View style={{ width: 52 }} />
        </View>
        <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 32 }}>
          <Icon name="cloud-offline-outline" size={48} color={Colors.error} />
          <Text style={{ fontSize: 18, fontWeight: '700', color: Colors.textPrimary, marginTop: 16, textAlign: 'center' }}>
            Couldn&apos;t load member details.
          </Text>
          <Text style={{ fontSize: 14, color: Colors.textSecondary, marginTop: 8, textAlign: 'center' }}>
            Please check your connection and try again.
          </Text>
          <TouchableOpacity
            testID="member-retry"
            onPress={() => { setLoadError(false); load(); }}
            activeOpacity={0.85}
            style={{ marginTop: 24, paddingHorizontal: 32, paddingVertical: 14, backgroundColor: Colors.primary, borderRadius: 999 }}
          >
            <Text style={{ color: Colors.surface, fontWeight: '700', fontSize: 15 }}>Retry</Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  // TypeScript narrowing: all null/error paths have returned above
  if (!member) return null;

  // Member profile roles (for example "senior") are not permissions. The
  // family endpoint is authoritative; while it loads, mutation controls fail
  // closed rather than trusting a cached AuthContext user.
  const isOwner = familyRole.isOwner;
  const isOwnMemberRecord = member.user_id === user?.id;
  const canManageReminders = isOwner;
  const canManageCheckin = familyRole.isResolved && (isOwner || isOwnMemberRecord);
  const initials = member.name.split(' ').map(s => s[0]).slice(0, 2).join('').toUpperCase();
  const hasCoords = member.latitude != null && member.longitude != null;
  const coordsLabel = hasCoords
    ? `${member.latitude!.toFixed(4)}°, ${member.longitude!.toFixed(4)}°`
    : 'Not available yet';
  const dot = member.status === 'healthy' ? '🟢' : member.status === 'warning' ? '🟡' : '🔴';
  const presenceTimestamp = selectPresenceTimestamp(member);

  const meds = reminders.filter(r => r.category === 'medication');
  const routines = reminders.filter(r => r.category === 'routine');
  const medsTaken = meds.filter(r => r.status === 'taken').length;
  const routinesDone = routines.filter(r => r.status === 'taken').length;

  const openDirections = () => {
    const label = encodeURIComponent(member.location_name || member.name);
    let url: string;
    if (hasCoords) {
      const latlon = `${member.latitude},${member.longitude}`;
      url = Platform.select({
        ios: `maps:0,0?q=${label}@${latlon}`,
        android: `geo:0,0?q=${latlon}(${label})`,
        default: `https://www.google.com/maps/search/?api=1&query=${latlon}`,
      })!;
    } else {
      url = `https://www.google.com/maps/search/?api=1&query=${label}`;
    }
    Linking.openURL(url).catch(() => Alert.alert('Unable to open maps'));
  };

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <View style={styles.header}>
        <TouchableOpacity testID="member-back" onPress={() => router.back()} style={styles.iconBtn} hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}>
          <Icon name="arrow-back" size={28} color={Colors.textPrimary} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>{member.name}</Text>
        <TouchableOpacity testID="member-call" onPress={() => Linking.openURL(`tel:${member.phone}`)} style={styles.iconBtn}>
          <Text style={{ fontSize: 18 }}>📞</Text>
        </TouchableOpacity>
      </View>

      <ScrollView
        contentContainerStyle={{ paddingBottom: insets.bottom + 96 }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={Colors.primary} />}
      >
        <View style={styles.profile}>
          <View style={styles.avatarWrap}>
            {member.avatar_url ? (
              <Image source={{ uri: member.avatar_url }} style={styles.avatar} />
            ) : (
              <View style={[styles.avatar, styles.avatarFallback]}>
                <Text style={styles.avatarText}>{initials}</Text>
              </View>
            )}
            <View style={[styles.statusDot, { backgroundColor: StatusColor(member.status) }]} />
          </View>
          <Text style={styles.name}>{member.name}</Text>
          <Text style={styles.meta}>{[
            member.age && member.age > 0 ? `${member.age}` : null,
            member.gender || null,
            member.role === 'senior' ? '👴 Senior' : '👨‍👩‍👧 Family',
          ].filter(Boolean).join(' · ')}</Text>
          {!!member.phone && <Text style={styles.phoneText}>📞 {formatPhone(member.phone)}</Text>}
        </View>

        {/* Location Card */}
        <View style={styles.section}>
          <View style={styles.sectionHeader}>
            <Text style={styles.sectionTitle}>Location</Text>
          </View>
          <View style={styles.locationCard}>
            {((member as any).location_sharing_enabled === false) ? (
              // Build #56 — Location Sharing Disabled banner replaces
              // the entire pin/map surface.  Caregivers see an
              // unambiguous privacy statement, not stale coords.
              <View testID="member-sharing-disabled" style={styles.sharingOffBanner}>
                <Text style={styles.sharingOffEmoji}>🔒</Text>
                <Text style={styles.sharingOffTitle}>Location Sharing Off</Text>
                <Text style={styles.sharingOffBody}>
                  This family member has chosen not to share their location.
                </Text>
              </View>
            ) : (
              <>
                {/* Build XX — factual freshness, no tracking badge. */}
                <View style={styles.locRow}>
                  <View style={styles.locPinBubble}><Text style={styles.locPinEmoji}>📍</Text></View>
                  <View style={{ flex: 1, marginLeft: 14 }}>
                    <Text style={styles.locLastKnown}>Last known location</Text>
                    <Text style={styles.locName}>{member.location_name || 'Unknown location'}</Text>
                    {presenceTimestamp ? (
                      <>
                      <Text style={styles.locFreshness}>
                        Device contact {formatLastSeenAge(presenceTimestamp)}
                      </Text>
                      <Text style={styles.locFreshness}>
                        {member.coordinate_captured_at
                          ? `Last location captured ${formatLastSeenAge(member.coordinate_captured_at)}`
                          : 'Capture time unavailable'}
                      </Text>
                      </>
                    ) : null}
                  </View>
                </View>
                {/* Battery detail — percentage + status + freshness timestamp.
                    The family card shows status-only; this screen shows everything.
                    Hidden when battery_updated_at is absent or older than 15 min. */}
                {(() => {
                  const bLevel = (member as any).battery_level as number | null | undefined;
                  if (bLevel == null) return null;
                  const updatedAt = (member as any).battery_updated_at as string | null | undefined;
                  const ageMs = updatedAt ? Date.now() - new Date(updatedAt).getTime() : null;
                  const STALE_MS = 15 * 60 * 1000;
                  if (ageMs === null || ageMs > STALE_MS) return null;
                  const ageStr = formatTimeAgo(updatedAt);
                  const isCharging = (member as any).is_charging as boolean | null | undefined;
                  const pct = `${Math.round(bLevel * 100)}%`;
                  const isLow = !isCharging && bLevel <= 0.20;
                  const statusLabel = isCharging ? '🔌 Charging' : isLow ? '🔴 Battery Low' : '🟢 Battery OK';
                  const statusValueStyle = isLow ? styles.batteryRowValueLow : styles.batteryRowValueOk;
                  return (
                    <>
                      <View style={styles.locDivider} />
                      <View style={styles.batteryRow}>
                        <Text style={styles.batteryRowLabel}>Battery</Text>
                        <View style={{ alignItems: 'flex-end' }}>
                          <Text style={[styles.batteryRowValue, statusValueStyle]}>{pct}</Text>
                          <Text style={[styles.batteryAgeText, { fontWeight: '600' }]}>{statusLabel}</Text>
                          <Text style={styles.batteryAgeText}>Updated {ageStr}</Text>
                        </View>
                      </View>
                    </>
                  );
                })()}
                <View style={{ marginTop: 12 }}>
                  <MemberMap
                    latitude={member.latitude}
                    longitude={member.longitude}
                    memberName={member.name}
                    locationName={member.location_name || undefined}
                    memberId={member.id}
                    locationPipeline={(member as any).location_pipeline ?? null}
                    height={220}
                  />
                </View>
                <TouchableOpacity testID="member-get-directions" onPress={openDirections} activeOpacity={0.85} style={styles.directionsBtn}>
                  <Text style={styles.directionsEmoji}>🗺</Text>
                  <Text style={styles.directionsText}>Get Directions</Text>
                </TouchableOpacity>
              </>
            )}
          </View>
        </View>

        {/* Check-in History Timeline */}
        {checkinTimeline.length > 0 && (
          <View style={styles.section}>
            <View style={styles.sectionHeader}>
              <Text style={styles.sectionTitle}>Check-in History</Text>
            </View>
            {checkinTimeline.map((entry, i) => {
              const ts = new Date(entry.item.created_at);
              const timeStr = ts.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
              const dateStr = ts.toLocaleDateString([], { month: 'short', day: 'numeric' });
              if (entry.kind === 'checkin') {
                const ci = entry.item as CheckInRecord;
                return (
                  <View key={ci.id} style={[styles.timelineRow, i > 0 && styles.timelineRowBorder]}>
                    <Text style={styles.timelineEmoji}>✅</Text>
                    <View style={{ flex: 1 }}>
                      <Text style={styles.timelineTitle}>
                        {ci.confirmed_by || ci.member_name} confirmed they are OK
                      </Text>
                      {ci.location_name ? (
                        <Text style={styles.timelineDetail}>📍 {ci.location_name}</Text>
                      ) : null}
                      <Text style={styles.timelineTime}>{dateStr} · {timeStr}</Text>
                    </View>
                  </View>
                );
              } else {
                const req = entry.item as CheckinRequest;
                return (
                  <View key={req.id} style={[styles.timelineRow, i > 0 && styles.timelineRowBorder]}>
                    <Text style={styles.timelineEmoji}>❓</Text>
                    <View style={{ flex: 1 }}>
                      <Text style={styles.timelineTitle}>
                        {req.requester_name} requested a check-in
                      </Text>
                      <Text style={styles.timelineTime}>{dateStr} · {timeStr}</Text>
                    </View>
                  </View>
                );
              }
            })}
          </View>
        )}

        {/* Check-in Settings */}
        <View style={styles.section}>
          <View style={styles.sectionHeader}>
            <Text style={styles.sectionTitle}>Daily Check-in</Text>
            {canManageCheckin ? (
              <TouchableOpacity testID="checkin-settings-toggle" onPress={() => setShowCheckinSettings(v => !v)}>
                <Text style={styles.linkText}>{showCheckinSettings ? 'Done' : 'Edit'}</Text>
              </TouchableOpacity>
            ) : null}
          </View>
          <View style={styles.settingCard}>
            <Text style={styles.settingLabel}>Expected check-in · {formatTimezone(getDeviceTimezone())}</Text>
            <Text style={styles.settingValue} testID="checkin-display">
              {member.checkin_interval_hours
                ? `🔁 Every ${member.checkin_interval_hours} hours`
                : member.daily_checkin_time
                  ? `🕐 ${formatTime12(member.daily_checkin_time)} (daily)`
                  : 'Tap Edit to set a check-in time'}
            </Text>
            {showCheckinSettings && (
              <View style={{ marginTop: 14 }}>
                <Text style={styles.checkinModeLabel}>Custom daily time</Text>
                <View style={styles.timeRow}>
                  <View style={{ flex: 1, minWidth: 180 }}>
                    <TimePicker12
                      testIDPrefix="checkin-time-picker"
                      value={member.daily_checkin_time || checkinDraftTime}
                      onChange={setCheckinDraftTime}
                    />
                  </View>
                  <TouchableOpacity
                    testID="checkin-save-fixed"
                    onPress={() => saveFixedCheckin(checkinDraftTime || member.daily_checkin_time || '08:00')}
                    activeOpacity={0.85}
                    style={styles.savePill}
                  >
                    <Text style={styles.savePillText}>Save time</Text>
                  </TouchableOpacity>
                </View>

                <Text style={[styles.checkinModeLabel, { marginTop: 18 }]}>Or recurring every…</Text>
                <View style={styles.intervalRow}>
                  {INTERVAL_OPTIONS.map(h => {
                    const active = member.checkin_interval_hours === h;
                    return (
                      <TouchableOpacity
                        key={h}
                        testID={`checkin-interval-${h}`}
                        onPress={() => saveIntervalCheckin(h)}
                        activeOpacity={0.85}
                        style={[styles.intervalPill, active && styles.intervalPillActive]}
                      >
                        <Text style={[styles.intervalPillText, active && styles.intervalPillTextActive]}>
                          {h}h
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>

                <TouchableOpacity
                  testID="checkin-time-clear"
                  onPress={disableCheckin}
                  activeOpacity={0.85}
                  style={styles.disablePill}
                >
                  <Text style={styles.disablePillText}>Disable check-ins</Text>
                </TouchableOpacity>
              </View>
            )}
          </View>
        </View>

        {/* Medications */}
        <View style={styles.section}>
          <View style={styles.sectionHeader}>
            <Text style={styles.sectionTitle}>💊 Medications ({medsTaken}/{meds.length})</Text>
            {canManageReminders ? <TouchableOpacity
              testID="add-medication-btn"
              onPress={() => router.push(`/add-medication/${id}`)}
              style={styles.addBtnSmall}
            >
              <Text style={styles.addBtnSmallText}>➕ Add</Text>
            </TouchableOpacity> : null}
          </View>
          {meds.length === 0 ? (
            <Text style={styles.emptyText}>No medications yet.{canManageReminders ? ' Tap Add to create one.' : ''}</Text>
          ) : meds.map(r => (
            <ReminderRow
              key={r.id}
              reminder={r}
              busy={pendingMarks.includes(r.id)}
              canMark={isOwnMemberRecord}
              canManage={canManageReminders}
              canRefill={canManageCheckin}
              onMark={markReminder}
              onDelete={deleteReminder}
              onEdit={(rid) => router.push(`/edit-medication/${rid}`)}
              onMarkRefilled={(rem) => setRefillModalReminder(rem)}
            />
          ))}

          {history && history.totals && history.totals.logged > 0 && (
            <ComplianceChart history={history} />
          )}
        </View>

        {/* Daily Routine */}
        <View style={styles.section}>
          <View style={styles.sectionHeader}>
            <Text style={styles.sectionTitle}>🌿 Daily Routine ({routinesDone}/{routines.length})</Text>
            {canManageReminders ? <TouchableOpacity
              testID="add-routine-btn"
              onPress={() => router.push(`/add-routine/${id}`)}
              style={styles.addBtnSmall}
            >
              <Text style={styles.addBtnSmallText}>➕ Add</Text>
            </TouchableOpacity> : null}
          </View>
          {routines.length === 0 ? (
            <Text style={styles.emptyText}>No routine items yet.{canManageReminders ? ' Tap Add to create one.' : ''}</Text>
          ) : routines.map(r => (
            <ReminderRow key={r.id} reminder={r} canMark={isOwnMemberRecord} canManage={canManageReminders} onMark={markReminder} onDelete={deleteReminder} onEdit={(rid) => router.push(`/edit-medication/${rid}`)} />
          ))}
        </View>

        {/* Appointments */}
        {(canViewAppointments || isOwnMemberRecord || canManageReminders) && (
          <View style={styles.section} testID="member-appointments-section">
            <View style={styles.sectionHeader}>
              <Text style={styles.sectionTitle}>📅 Appointments ({upcomingAppointments.length})</Text>
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                <TouchableOpacity
                  testID="member-appointments-view-all"
                  onPress={() =>
                    router.push({
                      pathname: '/appointments/[memberId]',
                      params: { memberId: String(id), memberName: member.name },
                    } as any)
                  }
                  style={styles.addBtnSmall}
                >
                  <Text style={styles.addBtnSmallText}>View All</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  testID="member-appointments-add"
                  onPress={() =>
                    router.push({
                      pathname: '/add-appointment/[memberId]',
                      params: { memberId: String(id) },
                    } as any)
                  }
                  style={styles.addBtnSmall}
                >
                  <Text style={styles.addBtnSmallText}>➕ Add</Text>
                </TouchableOpacity>
              </View>
            </View>
            {upcomingAppointments.length === 0 ? (
              <Text style={styles.emptyText}>No upcoming appointments. Tap Add to schedule one.</Text>
            ) : (
              upcomingAppointments.slice(0, 2).map(appt => (
                <TouchableOpacity
                  key={appt.id}
                  testID={`member-appt-row-${appt.id}`}
                  onPress={() =>
                    router.push({
                      pathname: '/appointments/[memberId]',
                      params: {
                        memberId: String(id),
                        memberName: member.name,
                        highlightAppointmentId: appt.id,
                      },
                    } as any)
                  }
                  activeOpacity={0.85}
                  style={{
                    backgroundColor: Colors.background,
                    borderRadius: 12,
                    padding: 12,
                    marginBottom: 8,
                    borderWidth: 1,
                    borderColor: Colors.border,
                  }}
                >
                  <Text style={{ fontSize: 13, fontWeight: '800', color: Colors.primary }}>
                    {formatReadableDate(appt.local_date)} · {format12HourTime(appt.local_time)}
                  </Text>
                  <Text style={{ fontSize: 15, fontWeight: '700', color: Colors.textPrimary, marginTop: 2 }}>
                    {appt.title}
                  </Text>
                  {appt.provider_name ? (
                    <Text style={{ fontSize: 13, color: Colors.textSecondary, marginTop: 2 }}>
                      {appt.provider_name}
                    </Text>
                  ) : null}
                </TouchableOpacity>
              ))
            )}
          </View>
        )}

      </ScrollView>

      {/* Build XX — self-only check-in.  Show "Check In" only on the member's own device;
          everyone else sees "Are You OK?" which sends a request instead of a direct check-in. */}
       {familyRole.isResolved && member.user_id === user?.id ? (
        <TouchableOpacity testID="member-checkin" onPress={checkIn} activeOpacity={0.85} style={[styles.checkinBtn, { bottom: insets.bottom + 16 }]}>
          <Text style={styles.checkinEmoji}>✅</Text>
          <Text style={styles.checkinText}>Check In</Text>
        </TouchableOpacity>
       ) : familyRole.isResolved ? (
        <TouchableOpacity
          testID="member-are-you-ok"
          onPress={sendAreYouOk}
          activeOpacity={0.85}
          disabled={sendingRequest}
          style={[styles.checkinBtn, styles.areYouOkBtn, { bottom: insets.bottom + 16 }]}
        >
          <Text style={styles.checkinEmoji}>{sendingRequest ? '⏳' : '❓'}</Text>
          <Text style={styles.checkinText}>{sendingRequest ? 'Sending…' : `Are You OK?`}</Text>
        </TouchableOpacity>
       ) : null}

      <MarkRefilledModal
        reminder={refillModalReminder}
        onClose={() => setRefillModalReminder(null)}
        onRefilled={() => {
          load().catch(() => {});
        }}
      />
    </SafeAreaView>
  );
}

function ReminderRow({ reminder, canMark, canManage, canRefill = false, busy = false, onMark, onDelete, onEdit, onMarkRefilled }: {
  reminder: Reminder;
  canMark: boolean;
  canManage: boolean;
  canRefill?: boolean;
  busy?: boolean;
  onMark: (id: string, s: 'taken' | 'missed') => void;
  onDelete: (id: string, title: string) => void;
  onEdit: (id: string) => void;
  onMarkRefilled?: (rem: Reminder) => void;
}) {
  const isTaken = reminder.status === 'taken';
  const isMissed = reminder.status === 'missed';
  const timeStr = (reminder.times && reminder.times.length > 0
    ? reminder.times.map(t => t.label ? `${t.label} ${formatTime12(t.time)}` : formatTime12(t.time))
    : [formatTime12(reminder.time)]).filter(Boolean).join(' · ');
  const refillStatus = reminder.category === 'medication' ? getRefillStatus(reminder) : null;

  return (
    <View testID={`reminder-${reminder.id}`} style={styles.reminderCard}>
      <View style={{ flex: 1 }}>
        <View style={styles.reminderTitleRow}>
          <Text style={styles.reminderEmoji}>{reminder.category === 'medication' ? '💊' : '🌿'}</Text>
          <Text style={styles.reminderTitle}>{reminder.title}</Text>
        </View>
        {reminder.dosage ? <Text style={styles.reminderSub}>{reminder.dosage}</Text> : null}
        <Text style={styles.reminderTime}>🕐 {timeStr}</Text>
        {isMissed && <Text style={styles.missedTag}>⚠ Missed — family alerted</Text>}
        {refillStatus ? (
          <View style={styles.refillRow}>
            <Text
              testID={`refill-status-${reminder.id}`}
              style={[
                styles.refillBadge,
                refillStatus.state === 'overdue'
                  ? styles.refillBadgeOverdue
                  : refillStatus.state === 'due_today' || refillStatus.state === 'upcoming'
                    ? styles.refillBadgeUpcoming
                    : styles.refillBadgeScheduled,
              ]}
            >
              {refillStatus.state === 'overdue' ? '⚠ ' : '📅 '}
              {refillStatus.label}
            </Text>
            {canRefill && onMarkRefilled ? (
              <TouchableOpacity
                testID={`mark-refilled-${reminder.id}`}
                onPress={() => onMarkRefilled(reminder)}
                activeOpacity={0.8}
                style={styles.refillActionBtn}
              >
                <Text style={styles.refillActionText}>Mark as Refilled</Text>
              </TouchableOpacity>
            ) : null}
          </View>
        ) : null}
      </View>
      <View style={styles.reminderActions}>
        {canMark ? <TouchableOpacity
          testID={`mark-taken-${reminder.id}`}
          disabled={busy}
          onPress={() => onMark(reminder.id, 'taken')}
          style={[styles.markBtn, isTaken && styles.markBtnTakenActive]}
        >
          <Text style={[styles.markBtnText, isTaken && { color: Colors.surface }]}>✅</Text>
        </TouchableOpacity> : null}
        {canMark ? <TouchableOpacity
          testID={`mark-missed-${reminder.id}`}
          disabled={busy}
          onPress={() => onMark(reminder.id, 'missed')}
          style={[styles.markBtn, isMissed && styles.markBtnMissedActive]}
        >
          <Text style={[styles.markBtnText, isMissed && { color: Colors.surface }]}>✕</Text>
        </TouchableOpacity> : null}
        {canManage ? <TouchableOpacity
          testID={`edit-reminder-${reminder.id}`}
          onPress={() => onEdit(reminder.id)}
          style={styles.editBtnSmall}
        >
          <Text style={{ fontSize: 14, color: Colors.primary }}>✏️</Text>
        </TouchableOpacity> : null}
        {canManage ? <TouchableOpacity
          testID={`delete-reminder-${reminder.id}`}
          onPress={() => onDelete(reminder.id, reminder.title)}
          style={styles.deleteBtnSmall}
        >
          <Text style={{ fontSize: 14, color: Colors.textTertiary }}>🗑</Text>
        </TouchableOpacity> : null}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: Colors.background },
  header: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 16, paddingVertical: 8 },
  iconBtn: { width: 52, height: 52, borderRadius: 26, alignItems: 'center', justifyContent: 'center', backgroundColor: Colors.surface, borderWidth: 1, borderColor: Colors.border },
  headerTitle: { fontSize: 17, fontWeight: '700', color: Colors.textPrimary },
  profile: { alignItems: 'center', paddingHorizontal: 24, paddingTop: 8, paddingBottom: 16 },
  avatarWrap: { position: 'relative' },
  avatar: { width: 110, height: 110, borderRadius: 55 },
  avatarFallback: { backgroundColor: Colors.tertiary, alignItems: 'center', justifyContent: 'center' },
  avatarText: { fontSize: 32, color: Colors.primary, fontWeight: '800' },
  statusDot: { position: 'absolute', right: 6, bottom: 6, width: 22, height: 22, borderRadius: 11, borderWidth: 3, borderColor: Colors.background },
  name: { fontSize: 26, fontWeight: '800', color: Colors.textPrimary, marginTop: 12 },
  meta: { fontSize: 14, color: Colors.textSecondary, marginTop: 4 },
  phoneText: { fontSize: 14, color: Colors.textTertiary, marginTop: 4 },
  section: { marginHorizontal: 24, marginTop: 18 },
  sectionHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 },
  sectionTitle: { fontSize: 17, fontWeight: '700', color: Colors.textPrimary },
  linkText: { color: Colors.primary, fontWeight: '700', fontSize: 14 },
  addBtnSmall: { backgroundColor: Colors.tertiary, paddingHorizontal: 12, paddingVertical: 6, borderRadius: 999 },
  addBtnSmallText: { color: Colors.primary, fontWeight: '700', fontSize: 13 },
  // Location card
  locationCard: { backgroundColor: Colors.surface, borderRadius: 18, padding: 16, borderWidth: 1, borderColor: Colors.border },
  locRow: { flexDirection: 'row', alignItems: 'center' },
  locPinBubble: { width: 48, height: 48, borderRadius: 24, backgroundColor: Colors.tertiary, alignItems: 'center', justifyContent: 'center' },
  locPinEmoji: { fontSize: 22 },
  // Build XX — freshness-first location card.
  locLastKnown: { fontSize: 11, fontWeight: '600', color: Colors.textTertiary, marginBottom: 2 },
  locName: { fontSize: 16, fontWeight: '700', color: Colors.textPrimary },
  locAge: { fontSize: 11, color: Colors.textTertiary, marginTop: 2 },  // kept for reference
  locFreshness: { fontSize: 14, fontWeight: '700', color: Colors.primary, marginTop: 4 },
  // Battery health indicator row inside the location card.
  batteryRow: { flexDirection: 'row', alignItems: 'flex-start', justifyContent: 'space-between', paddingVertical: 4 },
  batteryRowLabel: { fontSize: 14, color: Colors.textSecondary, fontWeight: '600', paddingTop: 2 },
  batteryRowValue: { fontSize: 14, fontWeight: '700', color: Colors.textPrimary },
  batteryRowValueOk:  { color: Colors.success },
  batteryRowValueLow: { color: Colors.error },
  batteryAgeText: { fontSize: 11, color: Colors.textTertiary, marginTop: 2 },
  // Check-in timeline
  timelineRow: { flexDirection: 'row', alignItems: 'flex-start', gap: 12, paddingVertical: 12, backgroundColor: Colors.surface, borderRadius: 14, paddingHorizontal: 14, marginBottom: 8, borderWidth: 1, borderColor: Colors.border },
  timelineRowBorder: {},
  timelineEmoji: { fontSize: 22, marginTop: 1 },
  timelineTitle: { fontSize: 14, fontWeight: '700', color: Colors.textPrimary },
  timelineDetail: { fontSize: 13, color: Colors.textSecondary, marginTop: 2 },
  timelineTime: { fontSize: 12, color: Colors.textTertiary, marginTop: 3 },
  // "Are You OK?" button variant
  areYouOkBtn: { backgroundColor: Colors.secondary },
  locSub: { fontSize: 12, color: Colors.textTertiary, marginTop: 4 },
  locStatusPill: { marginTop: 6 },
  locFreshRow: { flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 4 },
  locFreshRefreshing: { fontSize: 12, color: Colors.primary, fontWeight: '700' },
  locDivider: { height: 1, backgroundColor: Colors.border, marginVertical: 12 },
  locMetaRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', paddingVertical: 4 },
  locMetaLabel: { fontSize: 12, fontWeight: '700', color: Colors.textTertiary, textTransform: 'uppercase', letterSpacing: 0.5 },
  locMetaValue: { fontSize: 13, color: Colors.textPrimary, fontWeight: '600' },
  directionsBtn: { marginTop: 12, height: 48, borderRadius: 14, backgroundColor: Colors.primary, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 8 },
  directionsEmoji: { fontSize: 16 },
  directionsText: { color: Colors.surface, fontSize: 15, fontWeight: '700' },
  // Build #56 — Location Sharing Off state, shown in place of the pin
  // + map when the member has intentionally disabled sharing.
  sharingOffBanner: {
    alignItems: 'center',
    paddingVertical: 26,
    paddingHorizontal: 20,
    gap: 6,
  },
  sharingOffEmoji: { fontSize: 40, marginBottom: 6 },
  sharingOffTitle: { fontSize: 17, fontWeight: '800', color: Colors.textPrimary, textAlign: 'center' },
  sharingOffBody: { fontSize: 13.5, color: Colors.textSecondary, textAlign: 'center', lineHeight: 19, marginTop: 4, paddingHorizontal: 12 },
  // Settings card
  settingCard: { backgroundColor: Colors.surface, borderRadius: 16, padding: 14, borderWidth: 1, borderColor: Colors.border },
  settingLabel: { fontSize: 12, fontWeight: '700', color: Colors.textTertiary, textTransform: 'uppercase', letterSpacing: 0.5 },
  settingValue: { fontSize: 16, color: Colors.textPrimary, fontWeight: '700', marginTop: 4 },
  timeRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 12, marginTop: 8 },
  timePill: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 999, backgroundColor: Colors.background, borderWidth: 1, borderColor: Colors.border },
  timePillActive: { backgroundColor: Colors.primary, borderColor: Colors.primary },
  timePillText: { fontWeight: '700', color: Colors.textSecondary, fontSize: 13 },
  timePillTextActive: { color: Colors.surface },
  checkinModeLabel: { fontSize: 12, fontWeight: '700', color: Colors.textTertiary, textTransform: 'uppercase', letterSpacing: 0.5, marginBottom: 8 },
  savePill: { paddingHorizontal: 14, paddingVertical: 10, borderRadius: 12, backgroundColor: Colors.primary },
  savePillText: { color: Colors.surface, fontWeight: '700', fontSize: 13 },
  intervalRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  intervalPill: { paddingHorizontal: 16, paddingVertical: 10, borderRadius: 999, backgroundColor: Colors.background, borderWidth: 1, borderColor: Colors.border, minWidth: 56, alignItems: 'center' },
  intervalPillActive: { backgroundColor: Colors.secondary, borderColor: Colors.secondary },
  intervalPillText: { fontWeight: '800', color: Colors.textSecondary, fontSize: 14 },
  intervalPillTextActive: { color: Colors.surface },
  disablePill: { marginTop: 16, paddingVertical: 12, borderRadius: 12, backgroundColor: Colors.errorBg, alignItems: 'center' },
  disablePillText: { color: Colors.error, fontWeight: '700', fontSize: 13 },
  // Reminder row
  reminderCard: { flexDirection: 'row', backgroundColor: Colors.surface, padding: 12, borderRadius: 14, marginTop: 8, borderWidth: 1, borderColor: Colors.border, alignItems: 'center' },
  reminderTitleRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  reminderEmoji: { fontSize: 16 },
  reminderTitle: { fontSize: 15, fontWeight: '700', color: Colors.textPrimary },
  reminderSub: { fontSize: 13, color: Colors.textSecondary, marginTop: 2, marginLeft: 24 },
  reminderTime: { fontSize: 12, color: Colors.textTertiary, marginTop: 2, marginLeft: 24 },
  missedTag: { fontSize: 12, color: Colors.warning, fontWeight: '700', marginTop: 4, marginLeft: 24 },
  refillRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 8, marginTop: 6, marginLeft: 24 },
  refillBadge: { fontSize: 12, fontWeight: '700', paddingHorizontal: 8, paddingVertical: 3, borderRadius: 8, overflow: 'hidden' },
  refillBadgeOverdue: { backgroundColor: Colors.errorBg, color: Colors.error },
  refillBadgeUpcoming: { backgroundColor: Colors.warningBg, color: Colors.warning },
  refillBadgeScheduled: { backgroundColor: Colors.background, color: Colors.textSecondary },
  refillActionBtn: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 8, backgroundColor: Colors.tertiary, borderWidth: 1, borderColor: Colors.primary },
  refillActionText: { fontSize: 11, fontWeight: '700', color: Colors.primary },
  reminderActions: { flexDirection: 'row', alignItems: 'center', gap: 4 },
  markBtn: { width: 36, height: 36, borderRadius: 12, backgroundColor: Colors.background, borderWidth: 1, borderColor: Colors.border, alignItems: 'center', justifyContent: 'center' },
  markBtnTakenActive: { backgroundColor: Colors.success, borderColor: Colors.success },
  markBtnMissedActive: { backgroundColor: Colors.error, borderColor: Colors.error },
  markBtnText: { fontSize: 14, color: Colors.textSecondary, fontWeight: '700' },
  editBtnSmall: { width: 28, height: 36, alignItems: 'center', justifyContent: 'center' },
  deleteBtnSmall: { width: 28, height: 36, alignItems: 'center', justifyContent: 'center' },
  emptyText: { color: Colors.textTertiary, fontSize: 13, fontStyle: 'italic', paddingVertical: 8 },
  checkinBtn: {
    position: 'absolute', left: 24, right: 24,
    height: 60, backgroundColor: Colors.primary, borderRadius: 18,
    flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 10,
    boxShadow: '0px 8px 14px rgba(27,94,53,0.3)', elevation: 8,
  },
  checkinEmoji: { fontSize: 22 },
  checkinText: { color: Colors.surface, fontSize: 17, fontWeight: '700' },

  // Compliance chart
  chartCard: { backgroundColor: Colors.surface, borderRadius: 16, padding: 14, marginTop: 14, borderWidth: 1, borderColor: Colors.border },
  chartHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 12 },
  chartTitle: { fontSize: 14, fontWeight: '700', color: Colors.textPrimary },
  chartSub: { fontSize: 12, color: Colors.textTertiary, marginTop: 2 },
  complianceBig: { fontSize: 28, fontWeight: '800', color: Colors.primary },
  complianceLabel: { fontSize: 10, color: Colors.textTertiary, textTransform: 'uppercase', letterSpacing: 0.5, textAlign: 'right' },
  barsRow: { flexDirection: 'row', alignItems: 'flex-end', height: 110, gap: 6, marginBottom: 6 },
  barCol: { flex: 1, alignItems: 'center', justifyContent: 'flex-end' },
  bar: { width: '100%', borderRadius: 6, minHeight: 4 },
  barLabel: { fontSize: 10, color: Colors.textTertiary, marginTop: 4 },
  barCount: { fontSize: 10, color: Colors.textSecondary, fontWeight: '700' },
  legendRow: { flexDirection: 'row', gap: 14, justifyContent: 'center', marginTop: 6 },
  legendItem: { flexDirection: 'row', alignItems: 'center', gap: 4 },
  legendDot: { width: 10, height: 10, borderRadius: 5 },
  legendText: { fontSize: 11, color: Colors.textSecondary, fontWeight: '600' },
});

function ComplianceChart({ history }: { history: any }) {
  const series: { date: string; taken: number; missed: number; total: number }[] = history.series || [];
  const maxTotal = Math.max(1, ...series.map(d => d.total || 0));
  const compliance = history.compliance_percent ?? 0;
  const tz = history.timezone || 'UTC';
  const dayLabel = (iso: string) => {
    try {
      const d = new Date(iso + 'T00:00:00');
      return d.toLocaleDateString(undefined, { weekday: 'short' }).slice(0, 3);
    } catch { return iso.slice(5); }
  };
  return (
    <View testID="compliance-chart" style={styles.chartCard}>
      <View style={styles.chartHeader}>
        <View>
          <Text style={styles.chartTitle}>📊 Weekly compliance</Text>
          <Text style={styles.chartSub}>
            {history.totals.taken}/{history.totals.logged} taken · {tz}
          </Text>
        </View>
        <View>
          <Text style={styles.complianceBig}>{compliance}%</Text>
          <Text style={styles.complianceLabel}>last 7 days</Text>
        </View>
      </View>
      <View style={styles.barsRow}>
        {series.map(d => {
          const takenH = (d.taken / maxTotal) * 80;
          const missedH = (d.missed / maxTotal) * 80;
          return (
            <View key={d.date} style={styles.barCol}>
              {d.missed > 0 && (
                <View style={[styles.bar, { height: Math.max(4, missedH), backgroundColor: Colors.warning, marginBottom: d.taken > 0 ? 2 : 0 }]} />
              )}
              {d.taken > 0 && (
                <View style={[styles.bar, { height: Math.max(4, takenH), backgroundColor: Colors.primary }]} />
              )}
              {d.total === 0 && (
                <View style={[styles.bar, { height: 4, backgroundColor: Colors.border }]} />
              )}
              <Text style={styles.barCount}>{d.total > 0 ? `${d.taken}/${d.total}` : '–'}</Text>
              <Text style={styles.barLabel}>{dayLabel(d.date)}</Text>
            </View>
          );
        })}
      </View>
      <View style={styles.legendRow}>
        <View style={styles.legendItem}>
          <View style={[styles.legendDot, { backgroundColor: Colors.primary }]} />
          <Text style={styles.legendText}>Taken</Text>
        </View>
        <View style={styles.legendItem}>
          <View style={[styles.legendDot, { backgroundColor: Colors.warning }]} />
          <Text style={styles.legendText}>Missed</Text>
        </View>
      </View>
    </View>
  );
}
