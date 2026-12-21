import { useEffect, useState } from 'react';
import {
  View, Text, StyleSheet, TouchableOpacity, Modal, Alert, ActivityIndicator,
} from 'react-native';
import { Colors } from './theme';
import { Reminder, markMedicationRefilled } from './api';
import CalendarPicker from './CalendarPicker';
import {
  defaultNextRefillDate,
  formatIsoDateLocal,
  parseIsoDateLocal,
  formatRefillDateDisplay,
} from './refillUtils';

type Props = {
  reminder: Reminder | null;
  onClose: () => void;
  onRefilled: (updated: Reminder) => void;
};

export function MarkRefilledModal({ reminder, onClose, onRefilled }: Props) {
  const [nextDate, setNextDate] = useState<string>(() => defaultNextRefillDate());
  const [saving, setSaving] = useState(false);
  const [calendarOpen, setCalendarOpen] = useState(false);

  useEffect(() => {
    if (reminder) {
      setNextDate(defaultNextRefillDate());
      setCalendarOpen(false);
      setSaving(false);
    }
  }, [reminder?.id]);

  if (!reminder) return null;

  const openPicker = () => {
    setCalendarOpen(true);
  };

  const confirm = async () => {
    const parsed = parseIsoDateLocal(nextDate);
    if (!parsed) {
      Alert.alert('Invalid date', 'Please select or enter a valid next refill date (YYYY-MM-DD).');
      return;
    }
    setSaving(true);
    try {
      const updated = await markMedicationRefilled(reminder.id, formatIsoDateLocal(parsed));
      onRefilled(updated);
      onClose();
    } catch (e: any) {
      Alert.alert('Could not save refill', e?.response?.data?.detail || 'Please try again.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal visible={!!reminder} transparent animationType="fade" onRequestClose={onClose}>
      <View style={styles.backdrop}>
        <View style={styles.card} testID="mark-refilled-modal">
          <Text style={styles.title}>💊 Mark as Refilled</Text>
          <Text style={styles.subtitle}>
            {reminder.title}
            {reminder.next_refill_date
              ? ` · Previous due date: ${formatRefillDateDisplay(reminder.next_refill_date)}`
              : ''}
          </Text>

          <Text style={styles.label}>Select next refill date</Text>
          <TouchableOpacity
            testID="mark-refilled-date-btn"
            onPress={openPicker}
            activeOpacity={0.85}
            style={styles.dateBtn}
            accessibilityRole="button"
            accessibilityLabel={`Next refill date ${formatRefillDateDisplay(nextDate)}`}
          >
            <Text style={styles.dateBtnText}>📅 {formatRefillDateDisplay(nextDate)}</Text>
            <Text style={styles.dateBtnChange}>Change</Text>
          </TouchableOpacity>

          <CalendarPicker
            visible={calendarOpen}
            value={nextDate}
            title="Next Refill Date"
            testIDPrefix="mark-refilled-calendar"
            onCancel={() => setCalendarOpen(false)}
            onConfirm={(iso) => {
              setNextDate(iso);
              setCalendarOpen(false);
            }}
          />

          <View style={styles.actions}>
            <TouchableOpacity
              testID="mark-refilled-cancel"
              onPress={onClose}
              disabled={saving}
              style={styles.cancelBtn}
            >
              <Text style={styles.cancelText}>Cancel</Text>
            </TouchableOpacity>
            <TouchableOpacity
              testID="mark-refilled-confirm"
              onPress={confirm}
              disabled={saving}
              style={styles.confirmBtn}
            >
              {saving ? (
                <ActivityIndicator color={Colors.surface} size="small" />
              ) : (
                <Text style={styles.confirmText}>Confirm Refill</Text>
              )}
            </TouchableOpacity>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'center',
    padding: 24,
  },
  card: {
    backgroundColor: Colors.surface,
    borderRadius: 20,
    padding: 20,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  title: {
    fontSize: 18,
    fontWeight: '800',
    color: Colors.textPrimary,
  },
  subtitle: {
    fontSize: 13,
    color: Colors.textSecondary,
    marginTop: 4,
  },
  label: {
    fontSize: 12,
    fontWeight: '700',
    color: Colors.textSecondary,
    textTransform: 'uppercase',
    letterSpacing: 0.6,
    marginTop: 18,
    marginBottom: 8,
  },
  dateBtn: {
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
  dateBtnText: {
    fontSize: 15,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  dateBtnChange: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.primary,
  },
  input: {
    backgroundColor: Colors.background,
    borderRadius: 12,
    padding: 14,
    fontSize: 16,
    color: Colors.textPrimary,
    borderWidth: 1,
    borderColor: Colors.border,
  },
  actions: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    gap: 10,
    marginTop: 22,
  },
  cancelBtn: {
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderRadius: 12,
  },
  cancelText: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.textSecondary,
  },
  confirmBtn: {
    paddingHorizontal: 18,
    paddingVertical: 12,
    borderRadius: 12,
    backgroundColor: Colors.primary,
    minWidth: 130,
    alignItems: 'center',
  },
  confirmText: {
    fontSize: 14,
    fontWeight: '700',
    color: Colors.surface,
  },
});
