import React, { useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Platform,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { Icon } from './Icon';
import { Colors } from './theme';
import { TimePicker12 } from './TimePicker12';
import type { AppointmentCreatePayload } from './api';

let DateTimePicker: any = null;
let DateTimePickerAndroid: any = null;
if (Platform.OS !== 'web') {
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const mod = require('@react-native-community/datetimepicker');
    DateTimePicker = mod.default || mod;
    DateTimePickerAndroid = mod.DateTimePickerAndroid;
  } catch {
    DateTimePicker = null;
    DateTimePickerAndroid = null;
  }
}

export const ADVANCE_OPTIONS: Array<{ minutes: number; label: string }> = [
  { minutes: 15, label: '15 min' },
  { minutes: 30, label: '30 min' },
  { minutes: 60, label: '1 hour' },
  { minutes: 120, label: '2 hours' },
  { minutes: 240, label: '4 hours' },
  { minutes: 1440, label: '24 hours' },
];

export const DEFAULT_ADVANCE_MINUTES = [1440, 60];
export const DEFAULT_ESCALATION_DELAY_MINUTES = 15;

export function formatIsoDateLocal(d: Date): string {
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}`;
}

export function parseIsoDateToLocalDate(iso: string): Date {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
  if (!m) {
    const tomorrow = new Date();
    tomorrow.setDate(tomorrow.getDate() + 1);
    return tomorrow;
  }
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0);
}

export function formatReadableDate(iso: string): string {
  const d = parseIsoDateToLocalDate(iso);
  return d.toLocaleDateString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });
}

export function format12HourTime(hhmm: string): string {
  const m = /^(\d{2}):(\d{2})$/.exec(hhmm || '');
  if (!m) return hhmm || '';
  const h24 = Number(m[1]);
  const min = m[2];
  const suffix = h24 >= 12 ? 'PM' : 'AM';
  const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
  return `${h12}:${min} ${suffix}`;
}

export function defaultTomorrowIso(): string {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  return formatIsoDateLocal(d);
}

export function deviceTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

export type AppointmentFormInitial = {
  title?: string;
  local_date?: string;
  local_time?: string;
  timezone?: string;
  provider_name?: string;
  location_address?: string;
  notes?: string;
  advance_minutes?: number[];
  notify_caregivers?: boolean;
  escalate_if_unacked?: boolean;
  escalation_delay_minutes?: number;
};

type Props = {
  initial?: AppointmentFormInitial;
  submitLabel: string;
  submitting: boolean;
  onSubmit: (payload: AppointmentCreatePayload) => Promise<void> | void;
};

export function AppointmentForm({ initial, submitLabel, submitting, onSubmit }: Props) {
  const [title, setTitle] = useState(initial?.title ?? '');
  const [localDate, setLocalDate] = useState(initial?.local_date || defaultTomorrowIso());
  const [localTime, setLocalTime] = useState(initial?.local_time || '10:00');
  const [providerName, setProviderName] = useState(initial?.provider_name ?? '');
  const [locationAddress, setLocationAddress] = useState(initial?.location_address ?? '');
  const [notes, setNotes] = useState(initial?.notes ?? '');
  const [advanceMinutes, setAdvanceMinutes] = useState<number[]>(
    initial?.advance_minutes !== undefined ? initial.advance_minutes : DEFAULT_ADVANCE_MINUTES,
  );
  const [notifyCaregivers, setNotifyCaregivers] = useState(
    initial?.notify_caregivers !== undefined ? initial.notify_caregivers : true,
  );
  const [escalateIfUnacked, setEscalateIfUnacked] = useState(
    initial?.escalate_if_unacked !== undefined ? initial.escalate_if_unacked : false,
  );
  const [showIosDatePicker, setShowIosDatePicker] = useState(false);

  const escalationDelay = initial?.escalation_delay_minutes ?? DEFAULT_ESCALATION_DELAY_MINUTES;

  const designatedEscalationReminder = useMemo(() => {
    if (advanceMinutes.length === 0) return null;
    return Math.min(...advanceMinutes);
  }, [advanceMinutes]);

  const escalationCompatible =
    notifyCaregivers &&
    designatedEscalationReminder !== null &&
    designatedEscalationReminder > escalationDelay;

  const toggleAdvance = (mins: number) => {
    setAdvanceMinutes(prev => {
      const next = prev.includes(mins)
        ? prev.filter(x => x !== mins)
        : [...prev, mins].sort((a, b) => b - a);
      const minNext = next.length > 0 ? Math.min(...next) : null;
      if (escalateIfUnacked && (minNext === null || minNext <= escalationDelay)) {
        setEscalateIfUnacked(false);
      }
      return next;
    });
  };

  const openDatePicker = () => {
    const currentDate = parseIsoDateToLocalDate(localDate);
    if (Platform.OS === 'android' && DateTimePickerAndroid) {
      DateTimePickerAndroid.open({
        value: currentDate,
        mode: 'date',
        minimumDate: new Date(),
        onChange: (_ev: any, selected?: Date) => {
          if (selected) setLocalDate(formatIsoDateLocal(selected));
        },
      });
      return;
    }
    if (Platform.OS === 'ios' && DateTimePicker) {
      setShowIosDatePicker(prev => !prev);
    }
  };

  const handlePressSubmit = async () => {
    const trimmedTitle = title.trim();
    if (!trimmedTitle) {
      Alert.alert('Missing title', 'Please enter an appointment title.');
      return;
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(localDate.trim())) {
      Alert.alert('Invalid date', 'Please select a valid appointment date (YYYY-MM-DD).');
      return;
    }
    if (!/^\d{2}:\d{2}$/.test(localTime.trim())) {
      Alert.alert('Invalid time', 'Please select a valid appointment time.');
      return;
    }
    if (escalateIfUnacked && !escalationCompatible) {
      Alert.alert(
        'Escalation needs an earlier reminder',
        `To notify caregivers if a reminder is not confirmed after ${escalationDelay} minutes, select a reminder at least 30 minutes before the appointment and keep caregiver notifications on.`,
      );
      return;
    }

    await onSubmit({
      title: trimmedTitle,
      local_date: localDate.trim(),
      local_time: localTime.trim(),
      timezone: initial?.timezone || deviceTimezone(),
      provider_name: providerName.trim() || null,
      location_address: locationAddress.trim() || null,
      notes: notes.trim() || null,
      advance_minutes: advanceMinutes,
      notify_caregivers: notifyCaregivers,
      escalate_if_unacked: notifyCaregivers ? escalateIfUnacked : false,
      escalation_delay_minutes: escalationDelay,
    });
  };

  return (
    <ScrollView
      contentContainerStyle={styles.scroll}
      keyboardShouldPersistTaps="handled"
    >
      <Text style={styles.label}>Appointment title *</Text>
      <TextInput
        testID="appt-title-input"
        style={styles.input}
        value={title}
        onChangeText={setTitle}
        placeholder="e.g. Cardiology Follow-Up"
        placeholderTextColor={Colors.textTertiary}
        maxLength={160}
      />

      <Text style={styles.label}>Date *</Text>
      {Platform.OS === 'web' ? (
        <TextInput
          testID="appt-date-input"
          style={styles.input}
          value={localDate}
          onChangeText={setLocalDate}
          placeholder="YYYY-MM-DD"
          placeholderTextColor={Colors.textTertiary}
        />
      ) : (
        <TouchableOpacity
          testID="appt-date-btn"
          style={styles.pickerBtn}
          onPress={openDatePicker}
          activeOpacity={0.85}
          accessibilityRole="button"
          accessibilityLabel={`Appointment date ${formatReadableDate(localDate)}`}
        >
          <Icon name="calendar-outline" size={20} color={Colors.primary} />
          <Text style={styles.pickerBtnText}>{formatReadableDate(localDate)}</Text>
          <Icon name="chevron-forward" size={18} color={Colors.textTertiary} />
        </TouchableOpacity>
      )}
      {Platform.OS === 'ios' && showIosDatePicker && DateTimePicker && (
        <DateTimePicker
          value={parseIsoDateToLocalDate(localDate)}
          mode="date"
          display="spinner"
          minimumDate={new Date()}
          onChange={(_ev: any, selected?: Date) => {
            if (selected) setLocalDate(formatIsoDateLocal(selected));
          }}
        />
      )}

      <Text style={styles.label}>Time *</Text>
      <View style={styles.timePickerWrap}>
        <TimePicker12 value={localTime} onChange={setLocalTime} />
      </View>

      <Text style={styles.label}>Doctor or provider (optional)</Text>
      <TextInput
        testID="appt-provider-input"
        style={styles.input}
        value={providerName}
        onChangeText={setProviderName}
        placeholder="e.g. Dr. Patel"
        placeholderTextColor={Colors.textTertiary}
        maxLength={120}
      />

      <Text style={styles.label}>Location or address (optional)</Text>
      <TextInput
        testID="appt-address-input"
        style={styles.input}
        value={locationAddress}
        onChangeText={setLocationAddress}
        placeholder="e.g. 123 Medical Center Dr, Phoenix, AZ"
        placeholderTextColor={Colors.textTertiary}
        maxLength={240}
      />

      <Text style={styles.label}>Notes (optional)</Text>
      <TextInput
        testID="appt-notes-input"
        style={[styles.input, styles.notesInput]}
        value={notes}
        onChangeText={setNotes}
        placeholder="e.g. Bring medication list and insurance card"
        placeholderTextColor={Colors.textTertiary}
        multiline
        textAlignVertical="top"
        maxLength={1000}
      />

      <Text style={styles.label}>Advance reminders</Text>
      <Text style={styles.subhelp}>
        Select one or more reminders. Any reminder time that has already passed is automatically skipped.
      </Text>
      <View style={styles.chipRow}>
        {ADVANCE_OPTIONS.map(opt => {
          const selected = advanceMinutes.includes(opt.minutes);
          return (
            <TouchableOpacity
              key={opt.minutes}
              testID={`appt-adv-${opt.minutes}`}
              style={[styles.chip, selected && styles.chipSelected]}
              onPress={() => toggleAdvance(opt.minutes)}
              activeOpacity={0.8}
              accessibilityRole="checkbox"
              accessibilityState={{ checked: selected }}
            >
              <Text style={[styles.chipText, selected && styles.chipTextSelected]}>
                {opt.label}
              </Text>
            </TouchableOpacity>
          );
        })}
      </View>

      <View style={styles.toggleCard}>
        <View style={styles.toggleRow}>
          <View style={styles.toggleCopy}>
            <Text style={styles.toggleTitle}>Notify family caregivers</Text>
            <Text style={styles.toggleSub}>
              Sends privacy-safe appointment reminders to authorized caregivers who have notifications enabled.
            </Text>
          </View>
          <Switch
            testID="appt-notify-caregivers-switch"
            value={notifyCaregivers}
            onValueChange={val => {
              setNotifyCaregivers(val);
              if (!val) setEscalateIfUnacked(false);
            }}
            trackColor={{ false: Colors.border, true: Colors.secondary }}
            thumbColor={Colors.surface}
          />
        </View>

        <View style={styles.divider} />

        <View style={styles.toggleRow}>
          <View style={styles.toggleCopy}>
            <Text style={styles.toggleTitle}>Follow up if reminder isn&apos;t confirmed</Text>
            <Text style={styles.toggleSub}>
              {escalationCompatible
                ? `Optional: alerts caregivers once if the closest reminder isn't confirmed within ${escalationDelay} minutes. Never marks the appointment missed.`
                : `Requires caregiver notifications ON and a reminder at least 30 minutes before the appointment.`}
            </Text>
          </View>
          <Switch
            testID="appt-escalate-switch"
            value={escalateIfUnacked && escalationCompatible}
            disabled={!escalationCompatible}
            onValueChange={setEscalateIfUnacked}
            trackColor={{ false: Colors.border, true: Colors.secondary }}
            thumbColor={Colors.surface}
          />
        </View>
      </View>

      <TouchableOpacity
        testID="appt-submit-btn"
        style={[styles.cta, submitting && styles.ctaDisabled]}
        onPress={handlePressSubmit}
        activeOpacity={0.85}
        disabled={submitting}
        accessibilityRole="button"
      >
        {submitting ? (
          <ActivityIndicator color={Colors.surface} />
        ) : (
          <Text style={styles.ctaText}>{submitLabel}</Text>
        )}
      </TouchableOpacity>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { padding: 20, paddingBottom: 48 },
  label: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.textPrimary,
    marginTop: 16,
    marginBottom: 6,
  },
  subhelp: {
    fontSize: 13,
    color: Colors.textSecondary,
    lineHeight: 18,
    marginBottom: 10,
  },
  input: {
    backgroundColor: Colors.surface,
    borderWidth: 1,
    borderColor: Colors.border,
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 14,
    fontSize: 16,
    color: Colors.textPrimary,
    minHeight: 50,
  },
  notesInput: {
    minHeight: 92,
    paddingTop: 12,
  },
  pickerBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: Colors.surface,
    borderWidth: 1,
    borderColor: Colors.border,
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 14,
    minHeight: 52,
  },
  pickerBtnText: {
    flex: 1,
    marginLeft: 10,
    fontSize: 16,
    fontWeight: '600',
    color: Colors.textPrimary,
  },
  timePickerWrap: {
    marginTop: 2,
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  chip: {
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 999,
    borderWidth: 1,
    borderColor: Colors.border,
    backgroundColor: Colors.surface,
    minHeight: 44,
    justifyContent: 'center',
  },
  chipSelected: {
    backgroundColor: Colors.primary,
    borderColor: Colors.primary,
  },
  chipText: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  chipTextSelected: {
    color: Colors.surface,
  },
  toggleCard: {
    marginTop: 20,
    backgroundColor: Colors.surface,
    borderWidth: 1,
    borderColor: Colors.border,
    borderRadius: 16,
    padding: 16,
  },
  toggleRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  toggleCopy: { flex: 1 },
  toggleTitle: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  toggleSub: {
    marginTop: 3,
    fontSize: 13,
    color: Colors.textSecondary,
    lineHeight: 18,
  },
  divider: {
    height: 1,
    backgroundColor: Colors.border,
    marginVertical: 14,
  },
  cta: {
    marginTop: 24,
    backgroundColor: Colors.primary,
    borderRadius: 16,
    paddingVertical: 16,
    minHeight: 54,
    alignItems: 'center',
    justifyContent: 'center',
  },
  ctaDisabled: { opacity: 0.6 },
  ctaText: {
    color: Colors.surface,
    fontSize: 17,
    fontWeight: '800',
  },
});
