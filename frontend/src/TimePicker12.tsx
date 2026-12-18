import { useEffect, useMemo, useState } from 'react';
import {
  View, Text, StyleSheet, TouchableOpacity, TextInput, Platform, Modal,
  ScrollView,
} from 'react-native';
import { Colors } from './theme';
import { parseHHMM, to12Hour, to24Hour, formatTime12 } from './timeFormat';

let DateTimePicker: any = null;
if (Platform.OS === 'ios') {
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const mod = require('@react-native-community/datetimepicker');
    DateTimePicker = mod.default || mod;
  } catch (_e) {
    DateTimePicker = null;
  }
}

/**
 * 12-hour time picker (shared across Medications, Daily Check-Ins, Daily
 * Routines, Appointments, and Quiet Hours).
 *
 *   • iOS           — taps a styled field-button → modal with the native
 *                     spinner-wheel + Cancel/Done.
 *   • Android / Web — taps the field-button → full-width accessible modal
 *                     with Hour (1–12), Minute (00–59), and high-contrast
 *                     Kinnship-green AM / PM buttons + Cancel/Done.
 *                     (The native Android TimePickerDialog clock cannot be
 *                     styled via JS in an OTA and makes selected AM/PM hard
 *                     to distinguish for senior users.)
 *
 * The component ALWAYS emits a canonical "HH:MM" 24-hour string via onChange
 * only when the user taps Done (Cancel discards edits).
 */
type Props = {
  value?: string | null; // "HH:MM" 24h, optional
  onChange: (hhmm: string) => void;
  testIDPrefix?: string;
  defaultHour?: number; // 1-12
  defaultMinute?: number;
  defaultAmPm?: 'AM' | 'PM';
};

function pad2(n: number): string {
  return n < 10 ? `0${n}` : `${n}`;
}

function hhmmToDate(hhmm?: string | null, fallback?: { h: number; m: number }): Date {
  const d = new Date();
  d.setSeconds(0, 0);
  const parsed = parseHHMM(hhmm || '');
  if (parsed) {
    d.setHours(parsed.hour24, parsed.minute, 0, 0);
  } else if (fallback) {
    d.setHours(fallback.h, fallback.m, 0, 0);
  }
  return d;
}

function dateToHHMM(d: Date): string {
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

export function TimePicker12({
  value,
  onChange,
  testIDPrefix = 'time-picker',
  defaultHour = 8,
  defaultMinute = 0,
  defaultAmPm = 'AM',
}: Props) {
  const fallback24 = useMemo(() => {
    let h = defaultHour % 12;
    if (defaultAmPm === 'PM') h += 12;
    return { h, m: defaultMinute };
  }, [defaultHour, defaultMinute, defaultAmPm]);

  const initialHHMM = useMemo(() => {
    const parsed = parseHHMM(value || '');
    if (parsed) return `${pad2(parsed.hour24)}:${pad2(parsed.minute)}`;
    return `${pad2(fallback24.h)}:${pad2(fallback24.m)}`;
  }, [value, fallback24]);

  const [modalOpen, setModalOpen] = useState(false);
  const [iosDraft, setIosDraft] = useState<Date>(() => hhmmToDate(value, fallback24));
  const [customDraftHHMM, setCustomDraftHHMM] = useState<string>(initialHHMM);

  useEffect(() => {
    setIosDraft(hhmmToDate(value, fallback24));
    setCustomDraftHHMM(initialHHMM);
  }, [value, fallback24, initialHHMM]);

  const displayLabel = formatTime12(initialHHMM);

  const openPicker = () => {
    setIosDraft(hhmmToDate(value, fallback24));
    setCustomDraftHHMM(initialHHMM);
    setModalOpen(true);
  };

  const useNativeIosSpinner = Platform.OS === 'ios' && !!DateTimePicker;

  const confirmModal = () => {
    if (useNativeIosSpinner) {
      onChange(dateToHHMM(iosDraft));
    } else {
      onChange(customDraftHHMM);
    }
    setModalOpen(false);
  };

  const cancelModal = () => {
    setIosDraft(hhmmToDate(value, fallback24));
    setCustomDraftHHMM(initialHHMM);
    setModalOpen(false);
  };

  return (
    <View>
      <TouchableOpacity
        testID={testIDPrefix}
        onPress={openPicker}
        activeOpacity={0.85}
        style={styles.fieldButton}
        accessibilityRole="button"
        accessibilityLabel={`Selected time ${displayLabel}. Tap to change time.`}
      >
        <Text
          style={styles.fieldButtonText}
          numberOfLines={1}
          adjustsFontSizeToFit
          minimumFontScale={0.7}
        >
          {displayLabel}
        </Text>
        <Text style={styles.fieldButtonHint}>▾</Text>
      </TouchableOpacity>

      <Modal
        transparent
        visible={modalOpen}
        animationType="fade"
        onRequestClose={cancelModal}
      >
        <View style={styles.backdrop}>
          <View style={styles.sheet}>
            <View style={styles.toolbar}>
              <TouchableOpacity
                testID={`${testIDPrefix}-cancel`}
                onPress={cancelModal}
                hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
                accessibilityRole="button"
                accessibilityLabel="Cancel time selection"
              >
                <Text style={styles.toolbarBtn}>Cancel</Text>
              </TouchableOpacity>
              <Text style={styles.title}>Choose time</Text>
              <TouchableOpacity
                testID={`${testIDPrefix}-done`}
                onPress={confirmModal}
                hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
                accessibilityRole="button"
                accessibilityLabel="Confirm selected time"
              >
                <Text style={[styles.toolbarBtn, styles.toolbarBtnDone]}>Done</Text>
              </TouchableOpacity>
            </View>

            {useNativeIosSpinner ? (
              <DateTimePicker
                testID={`${testIDPrefix}-wheel`}
                value={iosDraft}
                mode="time"
                display="spinner"
                is24Hour={false}
                onChange={(_e: any, selected?: Date) => {
                  if (selected) setIosDraft(selected);
                }}
                themeVariant="light"
                style={styles.iosWheel}
              />
            ) : (
              <WheelPickerCustom
                testIDPrefix={testIDPrefix}
                value={customDraftHHMM}
                onDraftChange={setCustomDraftHHMM}
                defaultHour={defaultHour}
                defaultMinute={defaultMinute}
                defaultAmPm={defaultAmPm}
              />
            )}
          </View>
        </View>
      </Modal>
    </View>
  );
}

type WheelProps = {
  value?: string | null;
  onDraftChange: (hhmm: string) => void;
  testIDPrefix?: string;
  defaultHour?: number;
  defaultMinute?: number;
  defaultAmPm?: 'AM' | 'PM';
};

function WheelPickerCustom({
  value, onDraftChange, testIDPrefix = 'time-picker',
  defaultHour = 8, defaultMinute = 0, defaultAmPm = 'AM',
}: WheelProps) {
  const initial = (() => {
    const parsed = parseHHMM(value || '');
    if (parsed) {
      const { hour12, ampm } = to12Hour(parsed.hour24);
      return { hour12, minute: parsed.minute, ampm };
    }
    return { hour12: defaultHour, minute: defaultMinute, ampm: defaultAmPm };
  })();

  const [hour12, setHour12] = useState<number>(initial.hour12);
  const [minute, setMinute] = useState<number>(initial.minute);
  const [ampm, setAmpm] = useState<'AM' | 'PM'>(initial.ampm);
  const [hourStr, setHourStr] = useState<string>(`${initial.hour12}`);
  const [minStr, setMinStr] = useState<string>(pad2(initial.minute));

  const updateDraft = (nextHour: number, nextMinute: number, nextAmPm: 'AM' | 'PM') => {
    onDraftChange(to24Hour(nextHour, nextMinute, nextAmPm));
  };

  const handlePresetHour = (h: number) => {
    setHour12(h);
    setHourStr(`${h}`);
    updateDraft(h, minute, ampm);
  };

  const handlePresetMinute = (m: number) => {
    setMinute(m);
    setMinStr(pad2(m));
    updateDraft(hour12, m, ampm);
  };

  const handleAmPm = (ap: 'AM' | 'PM') => {
    setAmpm(ap);
    updateDraft(hour12, minute, ap);
  };

  return (
    <View style={styles.wheelWrap} testID={`${testIDPrefix}-wheel-fallback`}>
      <View style={styles.previewBanner}>
        <Text style={styles.previewBannerLabel}>Selected time</Text>
        <Text testID={`${testIDPrefix}-preview`} style={styles.previewBannerValue}>
          {hour12}:{pad2(minute)} {ampm}
        </Text>
      </View>

      <View style={styles.wheelHeader}>
        <Text style={styles.wheelHeaderCol}>Hour</Text>
        <Text style={styles.wheelHeaderCol}>Minute</Text>
        <Text style={styles.wheelHeaderCol}>AM / PM</Text>
      </View>

      <View style={styles.wheelRow}>
        {/* HOUR COLUMN */}
        <View style={styles.wheelCol}>
          <TextInput
            testID={`${testIDPrefix}-hour`}
            value={hourStr}
            onChangeText={(t) => {
              const cleaned = t.replace(/[^\d]/g, '').slice(0, 2);
              setHourStr(cleaned);
              const n = parseInt(cleaned, 10);
              if (Number.isFinite(n) && n >= 1 && n <= 12) {
                setHour12(n);
                updateDraft(n, minute, ampm);
              }
            }}
            keyboardType="number-pad"
            maxLength={2}
            placeholder="H"
            placeholderTextColor={Colors.textTertiary}
            style={styles.wheelInput}
            textAlign="center"
            accessibilityLabel="Hour"
          />
          <ScrollView style={styles.wheelList} showsVerticalScrollIndicator={false}>
            {Array.from({ length: 12 }, (_, i) => i + 1).map((h) => {
              const active = h === hour12;
              return (
                <TouchableOpacity
                  key={h}
                  testID={`${testIDPrefix}-hour-${h}`}
                  onPress={() => handlePresetHour(h)}
                  activeOpacity={0.75}
                  style={[styles.wheelItem, active && styles.wheelItemActive]}
                  accessibilityRole="button"
                  accessibilityLabel={`Hour ${h}`}
                  accessibilityState={{ selected: active }}
                >
                  <Text style={[styles.wheelItemText, active && styles.wheelItemTextActive]}>{h}</Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>
        </View>

        {/* MINUTE COLUMN */}
        <View style={styles.wheelCol}>
          <TextInput
            testID={`${testIDPrefix}-minute`}
            value={minStr}
            onChangeText={(t) => {
              const cleaned = t.replace(/[^\d]/g, '').slice(0, 2);
              setMinStr(cleaned);
              const n = parseInt(cleaned, 10);
              if (Number.isFinite(n) && n >= 0 && n <= 59) {
                setMinute(n);
                updateDraft(hour12, n, ampm);
              }
            }}
            keyboardType="number-pad"
            maxLength={2}
            placeholder="MM"
            placeholderTextColor={Colors.textTertiary}
            style={styles.wheelInput}
            textAlign="center"
            accessibilityLabel="Minute"
          />
          <ScrollView style={styles.wheelList} showsVerticalScrollIndicator={false}>
            {[0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55].map((m) => {
              const active = m === minute;
              return (
                <TouchableOpacity
                  key={m}
                  testID={`${testIDPrefix}-minute-${m}`}
                  onPress={() => handlePresetMinute(m)}
                  activeOpacity={0.75}
                  style={[styles.wheelItem, active && styles.wheelItemActive]}
                  accessibilityRole="button"
                  accessibilityLabel={`Minute ${pad2(m)}`}
                  accessibilityState={{ selected: active }}
                >
                  <Text style={[styles.wheelItemText, active && styles.wheelItemTextActive]}>{pad2(m)}</Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>
        </View>

        {/* AM / PM COLUMN — High-contrast primary green selected state */}
        <View style={styles.ampmCol} accessibilityRole="radiogroup" accessibilityLabel="AM or PM">
          <TouchableOpacity
            testID={`${testIDPrefix}-am`}
            onPress={() => handleAmPm('AM')}
            activeOpacity={0.85}
            style={[styles.ampmLargeBtn, ampm === 'AM' && styles.ampmLargeBtnActive]}
            accessibilityRole="radio"
            accessibilityLabel="AM"
            accessibilityState={{ selected: ampm === 'AM', checked: ampm === 'AM' }}
          >
            <Text style={[styles.ampmLargeText, ampm === 'AM' && styles.ampmLargeTextActive]}>
              AM
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            testID={`${testIDPrefix}-pm`}
            onPress={() => handleAmPm('PM')}
            activeOpacity={0.85}
            style={[styles.ampmLargeBtn, ampm === 'PM' && styles.ampmLargeBtnActive]}
            accessibilityRole="radio"
            accessibilityLabel="PM"
            accessibilityState={{ selected: ampm === 'PM', checked: ampm === 'PM' }}
          >
            <Text style={[styles.ampmLargeText, ampm === 'PM' && styles.ampmLargeTextActive]}>
              PM
            </Text>
          </TouchableOpacity>
        </View>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  fieldButton: {
    alignSelf: 'stretch',
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: Colors.background,
    borderRadius: 12,
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderWidth: 1,
    borderColor: Colors.border,
    minHeight: 56,
    gap: 12,
  },
  fieldButtonText: {
    fontSize: 22,
    fontWeight: '800',
    color: Colors.textPrimary,
    flex: 1,
    flexShrink: 1,
  },
  fieldButtonHint: {
    fontSize: 18,
    fontWeight: '800',
    color: Colors.textTertiary,
  },
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'center',
    alignItems: 'center',
    padding: 16,
  },
  sheet: {
    width: '100%',
    maxWidth: 380,
    backgroundColor: Colors.surface,
    borderRadius: 18,
    overflow: 'hidden',
    boxShadow: '0px 12px 28px rgba(0,0,0,0.25)' as any,
  },
  toolbar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 18,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: Colors.border,
  },
  title: { fontSize: 17, fontWeight: '800', color: Colors.textPrimary },
  toolbarBtn: { fontSize: 16, fontWeight: '700', color: Colors.textSecondary, minWidth: 64 },
  toolbarBtnDone: { color: Colors.primary, fontWeight: '800', textAlign: 'right' },
  iosWheel: { alignSelf: 'stretch', backgroundColor: Colors.surface },

  wheelWrap: { padding: 16 },
  previewBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: Colors.tertiary,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 10,
    marginBottom: 14,
  },
  previewBannerLabel: {
    fontSize: 13,
    fontWeight: '700',
    color: Colors.textSecondary,
  },
  previewBannerValue: {
    fontSize: 22,
    fontWeight: '900',
    color: Colors.primary,
  },
  wheelHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 8,
  },
  wheelHeaderCol: {
    flex: 1,
    textAlign: 'center',
    fontSize: 12,
    fontWeight: '800',
    color: Colors.textTertiary,
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  wheelRow: { flexDirection: 'row', alignItems: 'flex-start', gap: 10 },
  wheelCol: { flex: 1, alignItems: 'stretch' },
  ampmCol: { flex: 1, alignItems: 'stretch', gap: 12 },
  wheelInput: {
    backgroundColor: Colors.background,
    borderWidth: 1,
    borderColor: Colors.border,
    borderRadius: 12,
    fontSize: 24,
    fontWeight: '800',
    color: Colors.textPrimary,
    paddingVertical: 10,
    paddingHorizontal: 6,
    marginBottom: 8,
    minHeight: 52,
  },
  wheelList: {
    maxHeight: 176,
    borderWidth: 1,
    borderColor: Colors.border,
    borderRadius: 12,
    backgroundColor: Colors.background,
  },
  wheelItem: {
    minHeight: 44,
    paddingVertical: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  wheelItemActive: { backgroundColor: Colors.primary },
  wheelItemText: { fontSize: 17, fontWeight: '700', color: Colors.textPrimary },
  wheelItemTextActive: { color: Colors.surface, fontWeight: '800' },
  ampmLargeBtn: {
    minHeight: 68,
    paddingVertical: 16,
    borderRadius: 14,
    borderWidth: 2,
    borderColor: Colors.border,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: Colors.background,
  },
  ampmLargeBtnActive: {
    backgroundColor: Colors.primary,
    borderColor: Colors.primary,
  },
  ampmLargeText: {
    fontSize: 20,
    fontWeight: '700',
    color: Colors.textPrimary,
    letterSpacing: 0.5,
  },
  ampmLargeTextActive: {
    color: Colors.surface,
    fontWeight: '900',
  },
});
