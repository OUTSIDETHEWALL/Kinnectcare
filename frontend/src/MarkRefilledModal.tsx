import { useEffect, useState } from 'react';
import {
  View, Text, StyleSheet, TouchableOpacity, Modal, Platform, TextInput, Alert, ActivityIndicator,
} from 'react-native';
import { Colors } from './theme';
import { Reminder, markMedicationRefilled } from './api';
import {
  defaultNextRefillDate,
  formatIsoDateLocal,
  parseIsoDateLocal,
  formatRefillDateDisplay,
} from './refillUtils';

let DateTimePicker: any = null;
let DateTimePickerAndroid: any = null;
if (Platform.OS !== 'web') {
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const mod = require('@react-native-community/datetimepicker');
    DateTimePicker = mod.default || mod;
    DateTimePickerAndroid = mod.DateTimePickerAndroid;
  } catch (_e) {
    DateTimePicker = null;
  }
}

type Props = {
  reminder: Reminder | null;
  onClose: () => void;
  onRefilled: (updated: Reminder) => void;
};

export function MarkRefilledModal({ reminder, onClose, onRefilled }: Props) {
  const [nextDate, setNextDate] = useState<string>(() => defaultNextRefillDate());
  const [saving, setSaving] = useState(false);
  const [showIosPicker, setShowIosPicker] = useState(false);

  useEffect(() => {
    if (reminder) {
      setNextDate(defaultNextRefillDate());
      setShowIosPicker(false);
      setSaving(false);
    }
  }, [reminder?.id]);

  if (!reminder) return null;

  const openPicker = () => {
    const current = parseIsoDateLocal(nextDate) ?? new Date();
    if (Platform.OS === 'android' && DateTimePickerAndroid) {
      DateTimePickerAndroid.open({
        value: current,
        mode: 'date',
        onChange: (event: any, selected?: Date) => {
          if (event?.type === 'set' && selected) {
            setNextDate(formatIsoDateLocal(selected));
          }
        },
      });
      return;
    }
    if (Platform.OS === 'ios' && DateTimePicker) {
      setShowIosPicker(true);
    }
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
          {Platform.OS === 'web' ? (
            <TextInput
              testID="mark-refilled-date-input"
              style={styles.input}
              value={nextDate}
              onChangeText={setNextDate}
              placeholder="YYYY-MM-DD"
              placeholderTextColor={Colors.textTertiary}
            />
          ) : (
            <TouchableOpacity
              testID="mark-refilled-date-btn"
              onPress={openPicker}
              activeOpacity={0.85}
              style={styles.dateBtn}
            >
              <Text style={styles.dateBtnText}>📅 {formatRefillDateDisplay(nextDate)}</Text>
              <Text style={styles.dateBtnChange}>Change</Text>
            </TouchableOpacity>
          )}

          {Platform.OS === 'ios' && showIosPicker && DateTimePicker ? (
            <DateTimePicker
              value={parseIsoDateLocal(nextDate) ?? new Date()}
              mode="date"
              display="spinner"
              onChange={(_e: any, selected?: Date) => {
                if (selected) setNextDate(formatIsoDateLocal(selected));
              }}
            />
          ) : null}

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
