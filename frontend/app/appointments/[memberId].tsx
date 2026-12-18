import React, { useCallback, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Linking,
  Platform,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Stack, useFocusEffect, useLocalSearchParams, useRouter } from 'expo-router';
import { Icon } from '../../src/Icon';
import { Colors } from '../../src/theme';
import {
  acknowledgeAppointmentReminder,
  Appointment,
  AppointmentReminderItem,
  cancelAppointment,
  completeAppointment,
  deleteAppointment,
  listMemberAppointments,
} from '../../src/api';
import { format12HourTime, formatReadableDate } from '../../src/AppointmentForm';

function advanceShortLabel(minutes: number): string {
  if (minutes >= 1440) return '24h before';
  if (minutes >= 60) return `${minutes / 60}h before`;
  return `${minutes}m before`;
}

function reminderStatusLabel(rem: AppointmentReminderItem): { text: string; tone: 'success' | 'warning' | 'neutral' } {
  if (rem.acknowledged_at || rem.status === 'acknowledged') {
    return { text: 'Confirmed', tone: 'success' };
  }
  if (rem.status === 'sent') {
    return { text: 'Not yet confirmed', tone: 'warning' };
  }
  if (rem.status === 'suppressed') {
    return { text: 'Skipped', tone: 'neutral' };
  }
  return { text: 'Scheduled', tone: 'neutral' };
}

function openDirections(address: string) {
  const encoded = encodeURIComponent(address);
  const url = Platform.select({
    android: `geo:0,0?q=${encoded}`,
    default: `https://www.google.com/maps/search/?api=1&query=${encoded}`,
  })!;
  Linking.openURL(url).catch(() => {
    Linking.openURL(`https://www.google.com/maps/search/?api=1&query=${encoded}`).catch(() => {
      Alert.alert('Unable to open maps', 'Could not launch Google Maps for this address.');
    });
  });
}

export default function AppointmentsScreen() {
  const router = useRouter();
  const { memberId, memberName, highlightAppointmentId } = useLocalSearchParams<{
    memberId: string;
    memberName?: string;
    highlightAppointmentId?: string;
  }>();

  const [tab, setTab] = useState<'upcoming' | 'history'>('upcoming');
  const [upcoming, setUpcoming] = useState<Appointment[]>([]);
  const [history, setHistory] = useState<Appointment[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!memberId) return;
    setError(null);
    try {
      const data = await listMemberAppointments(String(memberId));
      setUpcoming(data.upcoming || []);
      setHistory(data.history || []);
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || 'Could not load appointments.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [memberId]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  const handleAcknowledge = async (apptId: string, reminderId: string) => {
    setBusyId(apptId);
    try {
      await acknowledgeAppointmentReminder(apptId, reminderId);
      await load();
    } catch (e: any) {
      Alert.alert('Could not confirm reminder', e?.response?.data?.detail || 'Please try again.');
    } finally {
      setBusyId(null);
    }
  };

  const handleComplete = (appt: Appointment) => {
    Alert.alert(
      'Mark appointment completed?',
      `Mark "${appt.title}" as completed? Any remaining reminders will be stopped.`,
      [
        { text: 'Not yet', style: 'cancel' },
        {
          text: 'Mark Completed',
          onPress: async () => {
            setBusyId(appt.id);
            try {
              await completeAppointment(appt.id);
              await load();
            } catch (e: any) {
              Alert.alert('Failed', e?.response?.data?.detail || 'Could not mark completed.');
            } finally {
              setBusyId(null);
            }
          },
        },
      ],
    );
  };

  const handleCancel = (appt: Appointment) => {
    Alert.alert(
      'Cancel appointment?',
      `Cancel "${appt.title}"? All scheduled reminders for this appointment will be stopped.`,
      [
        { text: 'Keep Appointment', style: 'cancel' },
        {
          text: 'Cancel Appointment',
          style: 'destructive',
          onPress: async () => {
            setBusyId(appt.id);
            try {
              await cancelAppointment(appt.id);
              await load();
            } catch (e: any) {
              Alert.alert('Failed', e?.response?.data?.detail || 'Could not cancel appointment.');
            } finally {
              setBusyId(null);
            }
          },
        },
      ],
    );
  };

  const handleDelete = (appt: Appointment) => {
    Alert.alert(
      'Delete appointment?',
      `Permanently remove "${appt.title}" from this member's appointments?`,
      [
        { text: 'Keep', style: 'cancel' },
        {
          text: 'Delete',
          style: 'destructive',
          onPress: async () => {
            setBusyId(appt.id);
            try {
              await deleteAppointment(appt.id);
              await load();
            } catch (e: any) {
              Alert.alert('Failed', e?.response?.data?.detail || 'Could not delete appointment.');
            } finally {
              setBusyId(null);
            }
          },
        },
      ],
    );
  };

  const handleScheduleFollowUp = (appt: Appointment) => {
    router.push({
      pathname: '/add-appointment/[memberId]',
      params: {
        memberId: String(memberId),
        followUpTitle: appt.title,
        followUpProvider: appt.provider_name || '',
        followUpAddress: appt.location_address || '',
        followUpNotes: appt.notes || '',
        followUpAdvance: JSON.stringify(appt.advance_minutes || [1440, 60]),
        followUpNotify: appt.notify_caregivers ? '1' : '0',
        followUpEscalate: appt.escalate_if_unacked ? '1' : '0',
      },
    } as any);
  };

  const items = tab === 'upcoming' ? upcoming : history;

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <Stack.Screen options={{ headerShown: false }} />
      <View style={styles.header}>
        <TouchableOpacity
          testID="appointments-back"
          onPress={() => (router.canGoBack() ? router.back() : router.replace('/(tabs)/dashboard'))}
          style={styles.backBtn}
          hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}
          accessibilityRole="button"
          accessibilityLabel="Go back"
        >
          <Icon name="arrow-back" size={26} color={Colors.textPrimary} />
        </TouchableOpacity>
        <View style={styles.headerTitleWrap}>
          <Text style={styles.headerTitle} numberOfLines={1}>
            Appointments
          </Text>
          {memberName ? (
            <Text style={styles.headerSub} numberOfLines={1}>
              {memberName}
            </Text>
          ) : null}
        </View>
        <View style={{ width: 48 }} />
      </View>

      <View style={styles.topControls}>
        <TouchableOpacity
          testID="appointments-add-btn"
          style={styles.addBtn}
          onPress={() =>
            router.push({
              pathname: '/add-appointment/[memberId]',
              params: { memberId: String(memberId) },
            } as any)
          }
          activeOpacity={0.85}
          accessibilityRole="button"
        >
          <Icon name="add-circle-outline" size={22} color={Colors.surface} />
          <Text style={styles.addBtnText}>Add Appointment</Text>
        </TouchableOpacity>

        <View style={styles.segmentRow}>
          <TouchableOpacity
            testID="appointments-tab-upcoming"
            style={[styles.segmentBtn, tab === 'upcoming' && styles.segmentBtnActive]}
            onPress={() => setTab('upcoming')}
            accessibilityRole="tab"
            accessibilityState={{ selected: tab === 'upcoming' }}
          >
            <Text style={[styles.segmentText, tab === 'upcoming' && styles.segmentTextActive]}>
              Upcoming ({upcoming.length})
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            testID="appointments-tab-history"
            style={[styles.segmentBtn, tab === 'history' && styles.segmentBtnActive]}
            onPress={() => setTab('history')}
            accessibilityRole="tab"
            accessibilityState={{ selected: tab === 'history' }}
          >
            <Text style={[styles.segmentText, tab === 'history' && styles.segmentTextActive]}>
              History ({history.length})
            </Text>
          </TouchableOpacity>
        </View>
      </View>

      {loading ? (
        <View style={styles.center}>
          <ActivityIndicator size="large" color={Colors.primary} />
        </View>
      ) : (
        <ScrollView
          contentContainerStyle={styles.scroll}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                void load();
              }}
              tintColor={Colors.primary}
            />
          }
        >
          {error && (
            <View testID="appointments-error" style={styles.errorCard}>
              <Icon name="cloud-offline-outline" size={20} color={Colors.error} />
              <Text style={styles.errorText}>{error}</Text>
              <TouchableOpacity style={styles.retryBtn} onPress={load}>
                <Text style={styles.retryBtnText}>Retry</Text>
              </TouchableOpacity>
            </View>
          )}

          {!error && items.length === 0 ? (
            <View testID="appointments-empty" style={styles.emptyCard}>
              <Icon name="calendar-outline" size={40} color={Colors.primary} />
              <Text style={styles.emptyTitle}>
                {tab === 'upcoming' ? 'No upcoming appointments' : 'No appointment history yet'}
              </Text>
              <Text style={styles.emptySub}>
                {tab === 'upcoming'
                  ? 'Tap "Add Appointment" above to schedule a doctor visit or family appointment with automatic reminders.'
                  : 'Completed, canceled, and past appointments will appear here.'}
              </Text>
            </View>
          ) : (
            items.map(appt => {
              const isHighlighted = highlightAppointmentId === appt.id;
              const isBusy = busyId === appt.id;
              return (
                <View
                  key={appt.id}
                  testID={`appointment-card-${appt.id}`}
                  style={[styles.card, isHighlighted && styles.cardHighlighted]}
                >
                  <View style={styles.cardTopRow}>
                    <View style={styles.datePill}>
                      <Icon name="calendar" size={14} color={Colors.primary} />
                      <Text style={styles.datePillText}>
                        {formatReadableDate(appt.local_date)} · {format12HourTime(appt.local_time)}
                      </Text>
                    </View>
                    {appt.status !== 'scheduled' && (
                      <View
                        style={[
                          styles.statusBadge,
                          appt.status === 'completed' ? styles.badgeSuccess : styles.badgeCanceled,
                        ]}
                      >
                        <Text
                          style={[
                            styles.statusBadgeText,
                            appt.status === 'completed'
                              ? styles.badgeSuccessText
                              : styles.badgeCanceledText,
                          ]}
                        >
                          {appt.status === 'completed' ? 'Completed' : 'Canceled'}
                        </Text>
                      </View>
                    )}
                  </View>

                  <Text style={styles.apptTitle}>{appt.title}</Text>

                  {appt.provider_name ? (
                    <View style={styles.metaRow}>
                      <Icon name="medkit-outline" size={16} color={Colors.textSecondary} />
                      <Text style={styles.metaText}>{appt.provider_name}</Text>
                    </View>
                  ) : null}

                  {appt.location_address ? (
                    <View style={styles.addressRow}>
                      <Icon name="location-outline" size={16} color={Colors.textSecondary} />
                      <Text style={[styles.metaText, { flex: 1 }]}>{appt.location_address}</Text>
                      <TouchableOpacity
                        testID={`appt-directions-${appt.id}`}
                        style={styles.directionsBtn}
                        onPress={() => openDirections(appt.location_address!)}
                        accessibilityRole="button"
                      >
                        <Icon name="navigate-outline" size={15} color={Colors.primary} />
                        <Text style={styles.directionsBtnText}>Directions</Text>
                      </TouchableOpacity>
                    </View>
                  ) : null}

                  {appt.notes ? <Text style={styles.notesText}>{appt.notes}</Text> : null}

                  {/* Individual reminder status & acknowledgment */}
                  {appt.reminders.length > 0 && (
                    <View style={styles.remindersBox}>
                      <Text style={styles.remindersLabel}>Reminders</Text>
                      {appt.reminders.map(rem => {
                        const st = reminderStatusLabel(rem);
                        const canAck =
                          appt.status === 'scheduled' &&
                          !rem.acknowledged_at &&
                          (rem.status === 'sent' || rem.status === 'pending');
                        return (
                          <View key={rem.id} style={styles.reminderRow}>
                            <View style={styles.reminderInfo}>
                              <Text style={styles.reminderTimeText}>
                                {advanceShortLabel(rem.advance_minutes)}
                              </Text>
                              <Text
                                style={[
                                  styles.reminderStatusText,
                                  st.tone === 'success' && { color: Colors.success },
                                  st.tone === 'warning' && { color: Colors.warning },
                                ]}
                              >
                                {st.text}
                              </Text>
                            </View>
                            {canAck && (
                              <TouchableOpacity
                                testID={`appt-ack-${rem.id}`}
                                style={styles.ackBtn}
                                disabled={isBusy}
                                onPress={() => handleAcknowledge(appt.id, rem.id)}
                                accessibilityRole="button"
                              >
                                <Text style={styles.ackBtnText}>Confirm</Text>
                              </TouchableOpacity>
                            )}
                          </View>
                        );
                      })}
                    </View>
                  )}

                  {/* Card action bar */}
                  <View style={styles.actionsRow}>
                    {appt.status === 'scheduled' && (
                      <>
                        <TouchableOpacity
                          testID={`appt-complete-${appt.id}`}
                          style={styles.actionPrimary}
                          disabled={isBusy}
                          onPress={() => handleComplete(appt)}
                        >
                          <Text style={styles.actionPrimaryText}>Mark Completed</Text>
                        </TouchableOpacity>
                        <TouchableOpacity
                          testID={`appt-edit-${appt.id}`}
                          style={styles.actionSecondary}
                          disabled={isBusy}
                          onPress={() =>
                            router.push({
                              pathname: '/edit-appointment/[id]',
                              params: { id: appt.id },
                            } as any)
                          }
                        >
                          <Text style={styles.actionSecondaryText}>Edit</Text>
                        </TouchableOpacity>
                        <TouchableOpacity
                          testID={`appt-cancel-${appt.id}`}
                          style={styles.actionDanger}
                          disabled={isBusy}
                          onPress={() => handleCancel(appt)}
                        >
                          <Text style={styles.actionDangerText}>Cancel</Text>
                        </TouchableOpacity>
                      </>
                    )}
                    {appt.status !== 'scheduled' && (
                      <>
                        <TouchableOpacity
                          testID={`appt-followup-${appt.id}`}
                          style={styles.actionPrimary}
                          disabled={isBusy}
                          onPress={() => handleScheduleFollowUp(appt)}
                        >
                          <Text style={styles.actionPrimaryText}>Schedule Follow-Up</Text>
                        </TouchableOpacity>
                        <TouchableOpacity
                          testID={`appt-delete-${appt.id}`}
                          style={styles.actionDanger}
                          disabled={isBusy}
                          onPress={() => handleDelete(appt)}
                        >
                          <Text style={styles.actionDangerText}>Delete</Text>
                        </TouchableOpacity>
                      </>
                    )}
                  </View>
                </View>
              );
            })
          )}
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: Colors.background },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  backBtn: {
    width: 48,
    height: 48,
    alignItems: 'center',
    justifyContent: 'center',
  },
  headerTitleWrap: { flex: 1, alignItems: 'center' },
  headerTitle: { fontSize: 19, fontWeight: '800', color: Colors.textPrimary },
  headerSub: { fontSize: 13, color: Colors.textSecondary, fontWeight: '600', marginTop: 1 },
  topControls: { paddingHorizontal: 20, paddingBottom: 12, gap: 12 },
  addBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
    backgroundColor: Colors.primary,
    borderRadius: 16,
    paddingVertical: 14,
    minHeight: 52,
  },
  addBtnText: { color: Colors.surface, fontSize: 16, fontWeight: '800' },
  segmentRow: {
    flexDirection: 'row',
    backgroundColor: Colors.surface,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: Colors.border,
    padding: 4,
  },
  segmentBtn: {
    flex: 1,
    paddingVertical: 10,
    minHeight: 44,
    borderRadius: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  segmentBtnActive: { backgroundColor: Colors.tertiary },
  segmentText: { fontSize: 14, fontWeight: '700', color: Colors.textSecondary },
  segmentTextActive: { color: Colors.primary },
  scroll: { paddingHorizontal: 20, paddingBottom: 48, gap: 14 },
  errorCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    backgroundColor: Colors.errorBg,
    borderWidth: 1,
    borderColor: Colors.error,
    borderRadius: 14,
    padding: 14,
  },
  errorText: { flex: 1, fontSize: 13, color: Colors.error, fontWeight: '600' },
  retryBtn: {
    backgroundColor: Colors.error,
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 999,
  },
  retryBtnText: { color: Colors.surface, fontSize: 13, fontWeight: '800' },
  emptyCard: {
    backgroundColor: Colors.surface,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: Colors.border,
    padding: 28,
    alignItems: 'center',
    marginTop: 8,
  },
  emptyTitle: {
    marginTop: 12,
    fontSize: 18,
    fontWeight: '800',
    color: Colors.textPrimary,
    textAlign: 'center',
  },
  emptySub: {
    marginTop: 6,
    fontSize: 14,
    color: Colors.textSecondary,
    textAlign: 'center',
    lineHeight: 20,
  },
  card: {
    backgroundColor: Colors.surface,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: Colors.border,
    padding: 16,
  },
  cardHighlighted: {
    borderColor: Colors.primary,
    borderWidth: 2,
  },
  cardTopRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    flexWrap: 'wrap',
  },
  datePill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: Colors.tertiary,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 999,
  },
  datePillText: { fontSize: 13, fontWeight: '800', color: Colors.primary },
  statusBadge: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 999,
  },
  badgeSuccess: { backgroundColor: Colors.successBg },
  badgeCanceled: { backgroundColor: Colors.errorBg },
  statusBadgeText: { fontSize: 12, fontWeight: '800' },
  badgeSuccessText: { color: Colors.success },
  badgeCanceledText: { color: Colors.error },
  apptTitle: {
    marginTop: 10,
    fontSize: 18,
    fontWeight: '800',
    color: Colors.textPrimary,
  },
  metaRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginTop: 8,
  },
  addressRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginTop: 8,
  },
  metaText: { fontSize: 14, color: Colors.textSecondary, fontWeight: '600' },
  directionsBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    backgroundColor: Colors.tertiary,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 999,
    minHeight: 36,
  },
  directionsBtnText: { fontSize: 13, fontWeight: '800', color: Colors.primary },
  notesText: {
    marginTop: 10,
    fontSize: 14,
    color: Colors.textSecondary,
    lineHeight: 20,
    backgroundColor: Colors.background,
    borderRadius: 10,
    padding: 10,
  },
  remindersBox: {
    marginTop: 12,
    borderTopWidth: 1,
    borderTopColor: Colors.border,
    paddingTop: 10,
    gap: 8,
  },
  remindersLabel: {
    fontSize: 12,
    fontWeight: '800',
    color: Colors.textTertiary,
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  reminderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  reminderInfo: { flexDirection: 'row', alignItems: 'center', gap: 8, flex: 1 },
  reminderTimeText: { fontSize: 14, fontWeight: '700', color: Colors.textPrimary },
  reminderStatusText: { fontSize: 13, fontWeight: '600', color: Colors.textSecondary },
  ackBtn: {
    backgroundColor: Colors.tertiary,
    borderWidth: 1,
    borderColor: Colors.primary,
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    minHeight: 36,
    justifyContent: 'center',
  },
  ackBtnText: { fontSize: 13, fontWeight: '800', color: Colors.primary },
  actionsRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
    marginTop: 14,
    paddingTop: 12,
    borderTopWidth: 1,
    borderTopColor: Colors.border,
  },
  actionPrimary: {
    backgroundColor: Colors.primary,
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 12,
    minHeight: 44,
    justifyContent: 'center',
  },
  actionPrimaryText: { color: Colors.surface, fontSize: 14, fontWeight: '800' },
  actionSecondary: {
    backgroundColor: Colors.surface,
    borderWidth: 1,
    borderColor: Colors.border,
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 12,
    minHeight: 44,
    justifyContent: 'center',
  },
  actionSecondaryText: { color: Colors.textPrimary, fontSize: 14, fontWeight: '700' },
  actionDanger: {
    backgroundColor: Colors.errorBg,
    borderWidth: 1,
    borderColor: Colors.error,
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 12,
    minHeight: 44,
    justifyContent: 'center',
  },
  actionDangerText: { color: Colors.error, fontSize: 14, fontWeight: '700' },
});
