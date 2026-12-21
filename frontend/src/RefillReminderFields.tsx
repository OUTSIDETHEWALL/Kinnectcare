import { useState } from 'react';
import {
  View, Text, StyleSheet, TouchableOpacity,
} from 'react-native';
import { Colors } from './theme';
import CalendarPicker from './CalendarPicker';
import {
  REFILL_ADVANCE_OPTIONS,
  DEFAULT_REFILL_REMINDER_DAYS,
  RefillAdvanceDays,
  RefillFormState,
  createInitialRefillState,
  defaultNextRefillDate,
  parseIsoDateLocal,
  formatRefillDateDisplay,
} from './refillUtils';

export { createInitialRefillState };
export type { RefillFormState };

type Props = {
  value: RefillFormState;
  onChange: (next: RefillFormState) => void;
  testIDPrefix?: string;
};

export function RefillReminderFields({ value, onChange, testIDPrefix = 'refill' }: Props) {
  const [calendarOpen, setCalendarOpen] = useState(false);

  const toggleEnabled = (nextEnabled: boolean) => {
    if (nextEnabled && !value.refillEnabled) {
      // Enabling refill reminders defaults caregiver notifications to ON
      // and advance notice to 7 days, clearly shown before saving.
      onChange({
        refillEnabled: true,
        nextRefillDate: parseIsoDateLocal(value.nextRefillDate)
          ? value.nextRefillDate
          : defaultNextRefillDate(),
        refillReminderDays: value.refillReminderDays || DEFAULT_REFILL_REMINDER_DAYS,
        notifyCaregiversOnRefill: true,
      });
    } else {
      onChange({ ...value, refillEnabled: nextEnabled });
    }
  };

  const openDatePicker = () => {
    setCalendarOpen(true);
  };

  return (
    <View style={styles.card} testID={`${testIDPrefix}-section`}>
      <View style={styles.toggleRow}>
        <View style={{ flex: 1, paddingRight: 12 }}>
          <Text style={styles.cardTitle}>Refill Reminder (optional)</Text>
          <Text style={styles.cardSub}>
            Get a 9:00 AM reminder before this prescription needs a refill.
          </Text>
        </View>
        <TouchableOpacity
          testID={`${testIDPrefix}-enabled-switch`}
          accessibilityRole="switch"
          accessibilityState={{ checked: value.refillEnabled }}
          onPress={() => toggleEnabled(!value.refillEnabled)}
          activeOpacity={0.85}
          style={[styles.toggleTrack, value.refillEnabled && styles.toggleTrackActive]}
        >
          <View style={[styles.toggleThumb, value.refillEnabled && styles.toggleThumbActive]} />
        </TouchableOpacity>
      </View>

      {value.refillEnabled ? (
        <View style={styles.details}>
          <Text style={styles.fieldLabel}>Next refill date</Text>
          <TouchableOpacity
            testID={`${testIDPrefix}-date-btn`}
            onPress={openDatePicker}
            activeOpacity={0.85}
            style={styles.dateButton}
          >
            <Text style={styles.dateButtonText}>
              📅 {formatRefillDateDisplay(value.nextRefillDate)}
            </Text>
            <Text style={styles.dateButtonAction}>Change</Text>
          </TouchableOpacity>

          <Text style={styles.fieldLabel}>Remind in advance</Text>
          <View style={styles.pillRow}>
            {REFILL_ADVANCE_OPTIONS.map((days) => {
              const active = value.refillReminderDays === days;
              return (
                <TouchableOpacity
                  key={days}
                  testID={`${testIDPrefix}-advance-${days}`}
                  onPress={() => onChange({ ...value, refillReminderDays: days })}
                  activeOpacity={0.85}
                  style={[styles.pill, active && styles.pillActive]}
                >
                  <Text style={[styles.pillText, active && styles.pillTextActive]}>
                    {days} days
                  </Text>
                </TouchableOpacity>
              );
            })}
          </View>

          <View style={styles.caregiverBox}>
            <View style={styles.toggleRow}>
              <View style={{ flex: 1, paddingRight: 12 }}>
                <Text style={styles.caregiverTitle}>Notify authorized caregivers</Text>
                <Text style={styles.caregiverSub}>
                  Enabled by default. Authorized caregivers in your family will also receive this refill reminder at 9:00 AM (respecting quiet hours). You can turn this off before saving.
                </Text>
              </View>
              <TouchableOpacity
                testID={`${testIDPrefix}-caregivers-switch`}
                accessibilityRole="switch"
                accessibilityState={{ checked: value.notifyCaregiversOnRefill }}
                onPress={() => onChange({ ...value, notifyCaregiversOnRefill: !value.notifyCaregiversOnRefill })}
                activeOpacity={0.85}
                style={[styles.toggleTrack, value.notifyCaregiversOnRefill && styles.toggleTrackActive]}
              >
                <View style={[styles.toggleThumb, value.notifyCaregiversOnRefill && styles.toggleThumbActive]} />
              </TouchableOpacity>
            </View>
          </View>
        </View>
      ) : null}

      <CalendarPicker
        visible={calendarOpen}
        value={value.nextRefillDate}
        title="Next Refill Date"
        testIDPrefix={`${testIDPrefix}-calendar`}
        onCancel={() => setCalendarOpen(false)}
        onConfirm={(iso) => {
          onChange({ ...value, nextRefillDate: iso });
          setCalendarOpen(false);
        }}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    marginTop: 22,
    backgroundColor: Colors.surface,
    borderRadius: 16,
    padding: 16,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  toggleRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  toggleTrack: {
    width: 50,
    height: 30,
    borderRadius: 15,
    backgroundColor: Colors.border,
    padding: 3,
    justifyContent: 'center',
  },
  toggleTrackActive: {
    backgroundColor: Colors.primary,
  },
  toggleThumb: {
    width: 24,
    height: 24,
    borderRadius: 12,
    backgroundColor: Colors.surface,
    alignSelf: 'flex-start',
  },
  toggleThumbActive: {
    alignSelf: 'flex-end',
  },
  cardTitle: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  cardSub: {
    fontSize: 13,
    color: Colors.textSecondary,
    marginTop: 2,
  },
  details: {
    marginTop: 14,
    paddingTop: 14,
    borderTopWidth: 1,
    borderTopColor: Colors.border,
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '700',
    color: Colors.textSecondary,
    textTransform: 'uppercase',
    letterSpacing: 0.6,
    marginBottom: 8,
    marginTop: 10,
  },
  dateButton: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: Colors.background,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 14,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  dateButtonText: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  dateButtonAction: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.primary,
  },
  pillRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  pill: {
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 999,
    backgroundColor: Colors.background,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  pillActive: {
    backgroundColor: Colors.primary,
    borderColor: Colors.primary,
  },
  pillText: {
    fontSize: 13,
    fontWeight: '700',
    color: Colors.textSecondary,
  },
  pillTextActive: {
    color: Colors.surface,
  },
  caregiverBox: {
    marginTop: 16,
    padding: 12,
    borderRadius: 12,
    backgroundColor: Colors.background,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  caregiverTitle: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  caregiverSub: {
    fontSize: 12,
    color: Colors.textSecondary,
    marginTop: 3,
    lineHeight: 17,
  },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'flex-end',
  },
  modalCard: {
    backgroundColor: Colors.surface,
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    padding: 20,
  },
  modalHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
  },
  modalTitle: {
    fontSize: 16,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  modalCancel: {
    fontSize: 15,
    fontWeight: '600',
    color: Colors.textSecondary,
  },
  modalDone: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.primary,
  },
  webInput: {
    marginTop: 12,
    backgroundColor: Colors.background,
    borderRadius: 12,
    padding: 14,
    fontSize: 16,
    color: Colors.textPrimary,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  webActions: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    gap: 12,
    marginTop: 16,
  },
  webCancelBtn: {
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  webSaveBtn: {
    paddingHorizontal: 18,
    paddingVertical: 10,
    borderRadius: 12,
    backgroundColor: Colors.primary,
  },
  webSaveText: {
    color: Colors.surface,
    fontWeight: '700',
    fontSize: 14,
  },
});
