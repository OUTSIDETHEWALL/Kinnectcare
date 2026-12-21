import React, { useEffect, useMemo, useState } from 'react';
import {
  Modal,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { Colors } from './theme';

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] as const;
const MONTH_NAMES = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
] as const;

export interface CalendarCell {
  key: string;
  day: number | null;
  iso: string | null;
}

export interface CalendarPickerProps {
  visible: boolean;
  value: string;
  onConfirm: (isoDate: string) => void;
  onCancel: () => void;
  title?: string;
  minimumDate?: string | Date;
  maximumDate?: string | Date;
  testIDPrefix?: string;
}

/**
 * Format a local Date into canonical YYYY-MM-DD without UTC drift.
 */
export function formatIsoDateLocal(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

/**
 * Parse a YYYY-MM-DD string into a local Date (midday to avoid DST edge cases).
 * Rejects rollover dates such as 2026-02-29 or 2026-04-31.
 */
export function parseIsoDateLocal(iso?: string | null): Date | null {
  if (!iso || typeof iso !== 'string') return null;
  const trimmed = iso.trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(trimmed);
  if (!match) return null;
  const y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  if (!Number.isInteger(y) || m < 1 || m > 12 || d < 1 || d > 31) return null;
  const dt = new Date(y, m - 1, d, 12, 0, 0, 0);
  if (dt.getFullYear() !== y || dt.getMonth() !== m - 1 || dt.getDate() !== d) {
    return null;
  }
  return dt;
}

/**
 * Exact number of days in a given Gregorian year & 0-based month (handles leap years).
 */
export function getDaysInMonth(year: number, monthIndex: number): number {
  return new Date(year, monthIndex + 1, 0).getDate();
}

/**
 * Step a (year, monthIndex) pair forward or backward by deltaMonths across month/year boundaries.
 */
export function stepMonth(
  year: number,
  monthIndex: number,
  deltaMonths: number,
): { year: number; monthIndex: number } {
  const total = year * 12 + monthIndex + deltaMonths;
  const nextYear = Math.floor(total / 12);
  const nextMonth = ((total % 12) + 12) % 12;
  return { year: nextYear, monthIndex: nextMonth };
}

/**
 * Build a 7-column calendar grid (multiple of 7 cells) for a given year and 0-based month.
 */
export function buildCalendarMonthGrid(year: number, monthIndex: number): CalendarCell[] {
  const firstDow = new Date(year, monthIndex, 1).getDay(); // 0=Sun..6=Sat
  const daysInMonth = getDaysInMonth(year, monthIndex);
  const cells: CalendarCell[] = [];

  for (let i = 0; i < firstDow; i++) {
    cells.push({ key: `pad-start-${i}`, day: null, iso: null });
  }
  for (let day = 1; day <= daysInMonth; day++) {
    const mm = String(monthIndex + 1).padStart(2, '0');
    const dd = String(day).padStart(2, '0');
    const iso = `${year}-${mm}-${dd}`;
    cells.push({ key: iso, day, iso });
  }
  while (cells.length % 7 !== 0) {
    cells.push({ key: `pad-end-${cells.length}`, day: null, iso: null });
  }
  return cells;
}

function normalizeBoundIso(bound?: string | Date): string | null {
  if (!bound) return null;
  if (bound instanceof Date) {
    return Number.isNaN(bound.getTime()) ? null : formatIsoDateLocal(bound);
  }
  const parsed = parseIsoDateLocal(bound);
  return parsed ? formatIsoDateLocal(parsed) : null;
}

function formatHeaderPreview(iso: string): string {
  const dt = parseIsoDateLocal(iso);
  if (!dt) return iso;
  try {
    return dt.toLocaleDateString(undefined, {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    });
  } catch {
    return iso;
  }
}

/**
 * CalendarPicker — shared, senior-friendly Kinnship branded calendar modal.
 * Consistent across Android, iOS, and Web using only theme.ts design tokens.
 */
export default function CalendarPicker({
  visible,
  value,
  onConfirm,
  onCancel,
  title = 'Select Date',
  minimumDate,
  maximumDate,
  testIDPrefix = 'kinnship-calendar',
}: CalendarPickerProps) {
  const todayIso = useMemo(() => formatIsoDateLocal(new Date()), [visible]);
  const minIso = useMemo(() => normalizeBoundIso(minimumDate), [minimumDate]);
  const maxIso = useMemo(() => normalizeBoundIso(maximumDate), [maximumDate]);

  const initialIso = useMemo(() => {
    const parsed = parseIsoDateLocal(value);
    return parsed ? formatIsoDateLocal(parsed) : todayIso;
  }, [value, todayIso]);

  const [draftIso, setDraftIso] = useState<string>(initialIso);
  const [viewYear, setViewYear] = useState<number>(() => {
    const dt = parseIsoDateLocal(initialIso) ?? new Date();
    return dt.getFullYear();
  });
  const [viewMonth, setViewMonth] = useState<number>(() => {
    const dt = parseIsoDateLocal(initialIso) ?? new Date();
    return dt.getMonth();
  });

  // Reset draft selection and visible month whenever the modal opens or value changes.
  useEffect(() => {
    if (!visible) return;
    const dt = parseIsoDateLocal(initialIso) ?? new Date();
    setDraftIso(initialIso);
    setViewYear(dt.getFullYear());
    setViewMonth(dt.getMonth());
  }, [visible, initialIso]);

  const cells = useMemo(
    () => buildCalendarMonthGrid(viewYear, viewMonth),
    [viewYear, viewMonth],
  );

  const rows = useMemo(() => {
    const result: CalendarCell[][] = [];
    for (let i = 0; i < cells.length; i += 7) {
      result.push(cells.slice(i, i + 7));
    }
    return result;
  }, [cells]);

  const isDateDisabled = (iso: string): boolean => {
    if (minIso && iso < minIso) return true;
    if (maxIso && iso > maxIso) return true;
    return false;
  };

  const canGoPrevMonth = useMemo(() => {
    if (!minIso) return true;
    const prev = stepMonth(viewYear, viewMonth, -1);
    const lastDayPrev = getDaysInMonth(prev.year, prev.monthIndex);
    const prevEndIso = `${prev.year}-${String(prev.monthIndex + 1).padStart(2, '0')}-${String(lastDayPrev).padStart(2, '0')}`;
    return prevEndIso >= minIso;
  }, [minIso, viewYear, viewMonth]);

  const canGoPrevYear = useMemo(() => {
    if (!minIso) return true;
    const prevEndIso = `${viewYear - 1}-12-31`;
    return prevEndIso >= minIso;
  }, [minIso, viewYear]);

  const canGoNextMonth = useMemo(() => {
    if (!maxIso) return true;
    const next = stepMonth(viewYear, viewMonth, 1);
    const nextStartIso = `${next.year}-${String(next.monthIndex + 1).padStart(2, '0')}-01`;
    return nextStartIso <= maxIso;
  }, [maxIso, viewYear, viewMonth]);

  const canGoNextYear = useMemo(() => {
    if (!maxIso) return true;
    const nextStartIso = `${viewYear + 1}-01-01`;
    return nextStartIso <= maxIso;
  }, [maxIso, viewYear]);

  const moveMonths = (delta: number) => {
    const next = stepMonth(viewYear, viewMonth, delta);
    setViewYear(next.year);
    setViewMonth(next.monthIndex);
  };

  const handleConfirm = () => {
    onConfirm(draftIso);
  };

  if (!visible) return null;

  return (
    <Modal
      visible={visible}
      transparent
      animationType="fade"
      onRequestClose={onCancel}
    >
      <View style={styles.backdrop}>
        <View style={styles.card} testID={`${testIDPrefix}-modal`}>
          {/* Forest Green Kinnship Header */}
          <View style={styles.header}>
            <Text style={styles.headerTitle}>{title}</Text>
            <Text
              style={styles.headerSelectedDate}
              testID={`${testIDPrefix}-preview`}
              numberOfLines={1}
              adjustsFontSizeToFit
            >
              {formatHeaderPreview(draftIso)}
            </Text>
          </View>

          {/* Month & Year Navigation Bar */}
          <View style={styles.navBar}>
            <View style={styles.navGroup}>
              <TouchableOpacity
                testID={`${testIDPrefix}-prev-year`}
                onPress={() => moveMonths(-12)}
                disabled={!canGoPrevYear}
                activeOpacity={0.75}
                style={[styles.navBtn, !canGoPrevYear && styles.navBtnDisabled]}
                accessibilityRole="button"
                accessibilityLabel="Previous year"
                accessibilityState={{ disabled: !canGoPrevYear }}
              >
                <Text style={[styles.navBtnText, !canGoPrevYear && styles.navBtnTextDisabled]}>
                  «
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                testID={`${testIDPrefix}-prev-month`}
                onPress={() => moveMonths(-1)}
                disabled={!canGoPrevMonth}
                activeOpacity={0.75}
                style={[styles.navBtn, !canGoPrevMonth && styles.navBtnDisabled]}
                accessibilityRole="button"
                accessibilityLabel="Previous month"
                accessibilityState={{ disabled: !canGoPrevMonth }}
              >
                <Text style={[styles.navBtnText, !canGoPrevMonth && styles.navBtnTextDisabled]}>
                  ‹
                </Text>
              </TouchableOpacity>
            </View>

            <Text
              style={styles.monthYearLabel}
              testID={`${testIDPrefix}-month-year`}
              numberOfLines={1}
              adjustsFontSizeToFit
            >
              {MONTH_NAMES[viewMonth]} {viewYear}
            </Text>

            <View style={styles.navGroup}>
              <TouchableOpacity
                testID={`${testIDPrefix}-next-month`}
                onPress={() => moveMonths(1)}
                disabled={!canGoNextMonth}
                activeOpacity={0.75}
                style={[styles.navBtn, !canGoNextMonth && styles.navBtnDisabled]}
                accessibilityRole="button"
                accessibilityLabel="Next month"
                accessibilityState={{ disabled: !canGoNextMonth }}
              >
                <Text style={[styles.navBtnText, !canGoNextMonth && styles.navBtnTextDisabled]}>
                  ›
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                testID={`${testIDPrefix}-next-year`}
                onPress={() => moveMonths(12)}
                disabled={!canGoNextYear}
                activeOpacity={0.75}
                style={[styles.navBtn, !canGoNextYear && styles.navBtnDisabled]}
                accessibilityRole="button"
                accessibilityLabel="Next year"
                accessibilityState={{ disabled: !canGoNextYear }}
              >
                <Text style={[styles.navBtnText, !canGoNextYear && styles.navBtnTextDisabled]}>
                  »
                </Text>
              </TouchableOpacity>
            </View>
          </View>

          {/* Weekday Headers */}
          <View style={styles.weekdayRow}>
            {WEEKDAYS.map(day => (
              <View key={day} style={styles.weekdayCell}>
                <Text style={styles.weekdayText}>{day}</Text>
              </View>
            ))}
          </View>

          {/* Calendar Day Grid */}
          <View style={styles.grid}>
            {rows.map((row, rowIdx) => (
              <View key={`row-${rowIdx}`} style={styles.weekRow}>
                {row.map(cell => {
                  if (!cell.iso || cell.day === null) {
                    return <View key={cell.key} style={styles.dayCellWrap} />;
                  }
                  const selected = cell.iso === draftIso;
                  const isToday = cell.iso === todayIso;
                  const disabled = isDateDisabled(cell.iso);

                  return (
                    <View key={cell.key} style={styles.dayCellWrap}>
                      <TouchableOpacity
                        testID={`${testIDPrefix}-day-${cell.iso}`}
                        onPress={() => setDraftIso(cell.iso!)}
                        disabled={disabled}
                        activeOpacity={0.8}
                        style={[
                          styles.dayBtn,
                          isToday && !selected && styles.dayBtnToday,
                          selected && styles.dayBtnSelected,
                          disabled && styles.dayBtnDisabled,
                        ]}
                        accessibilityRole="button"
                        accessibilityLabel={`${MONTH_NAMES[viewMonth]} ${cell.day}, ${viewYear}${isToday ? ', today' : ''}${selected ? ', selected' : ''}`}
                        accessibilityState={{ selected, disabled }}
                      >
                        <Text
                          style={[
                            styles.dayText,
                            isToday && !selected && styles.dayTextToday,
                            selected && styles.dayTextSelected,
                            disabled && styles.dayTextDisabled,
                          ]}
                        >
                          {cell.day}
                        </Text>
                      </TouchableOpacity>
                    </View>
                  );
                })}
              </View>
            ))}
          </View>

          {/* Large Cancel & Confirm Buttons */}
          <View style={styles.footer}>
            <TouchableOpacity
              testID={`${testIDPrefix}-cancel`}
              onPress={onCancel}
              activeOpacity={0.85}
              style={styles.cancelBtn}
              accessibilityRole="button"
              accessibilityLabel="Cancel date selection"
            >
              <Text style={styles.cancelText}>Cancel</Text>
            </TouchableOpacity>
            <TouchableOpacity
              testID={`${testIDPrefix}-confirm`}
              onPress={handleConfirm}
              activeOpacity={0.85}
              style={styles.confirmBtn}
              accessibilityRole="button"
              accessibilityLabel="Confirm selected date"
            >
              <Text style={styles.confirmText}>Confirm</Text>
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
    backgroundColor: 'rgba(17, 61, 34, 0.55)',
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 14,
    paddingVertical: 20,
  },
  card: {
    width: '100%',
    maxWidth: 380,
    backgroundColor: Colors.surface,
    borderRadius: 20,
    borderWidth: 2,
    borderColor: Colors.primary,
    overflow: 'hidden',
  },
  header: {
    backgroundColor: Colors.primary,
    paddingHorizontal: 18,
    paddingTop: 16,
    paddingBottom: 14,
  },
  headerTitle: {
    fontSize: 13,
    fontWeight: '700',
    color: Colors.tertiary,
    textTransform: 'uppercase',
    letterSpacing: 0.6,
  },
  headerSelectedDate: {
    fontSize: 22,
    fontWeight: '800',
    color: Colors.surface,
    marginTop: 4,
  },
  navBar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: Colors.background,
    borderBottomWidth: 1,
    borderBottomColor: Colors.border,
    paddingHorizontal: 8,
    paddingVertical: 10,
    gap: 4,
  },
  navGroup: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  navBtn: {
    width: 38,
    height: 38,
    borderRadius: 10,
    backgroundColor: Colors.surface,
    borderWidth: 1,
    borderColor: Colors.border,
    alignItems: 'center',
    justifyContent: 'center',
  },
  navBtnDisabled: {
    opacity: 0.35,
  },
  navBtnText: {
    fontSize: 20,
    fontWeight: '800',
    color: Colors.primary,
    lineHeight: 22,
  },
  navBtnTextDisabled: {
    color: Colors.textTertiary,
  },
  monthYearLabel: {
    flex: 1,
    textAlign: 'center',
    fontSize: 17,
    fontWeight: '800',
    color: Colors.textPrimary,
    paddingHorizontal: 4,
  },
  weekdayRow: {
    flexDirection: 'row',
    paddingHorizontal: 8,
    paddingTop: 10,
    paddingBottom: 4,
    backgroundColor: Colors.surface,
  },
  weekdayCell: {
    flex: 1,
    alignItems: 'center',
  },
  weekdayText: {
    fontSize: 13,
    fontWeight: '700',
    color: Colors.textSecondary,
  },
  grid: {
    paddingHorizontal: 8,
    paddingBottom: 10,
    backgroundColor: Colors.surface,
  },
  weekRow: {
    flexDirection: 'row',
    marginVertical: 2,
  },
  dayCellWrap: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingVertical: 2,
  },
  dayBtn: {
    width: 40,
    height: 40,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  dayBtnToday: {
    backgroundColor: Colors.tertiary,
    borderWidth: 1.5,
    borderColor: Colors.secondary,
  },
  dayBtnSelected: {
    backgroundColor: Colors.primary,
    borderWidth: 0,
  },
  dayBtnDisabled: {
    opacity: 0.32,
  },
  dayText: {
    fontSize: 17,
    fontWeight: '700',
    color: Colors.textPrimary,
  },
  dayTextToday: {
    color: Colors.primary,
    fontWeight: '800',
  },
  dayTextSelected: {
    color: Colors.surface,
    fontWeight: '800',
  },
  dayTextDisabled: {
    color: Colors.textTertiary,
    fontWeight: '500',
  },
  footer: {
    flexDirection: 'row',
    gap: 10,
    paddingHorizontal: 14,
    paddingVertical: 14,
    backgroundColor: Colors.background,
    borderTopWidth: 1,
    borderTopColor: Colors.border,
  },
  cancelBtn: {
    flex: 1,
    minHeight: 52,
    borderRadius: 14,
    borderWidth: 1.5,
    borderColor: Colors.border,
    backgroundColor: Colors.surface,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 12,
  },
  cancelText: {
    fontSize: 16,
    fontWeight: '700',
    color: Colors.textSecondary,
  },
  confirmBtn: {
    flex: 1.25,
    minHeight: 52,
    borderRadius: 14,
    backgroundColor: Colors.primary,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 12,
  },
  confirmText: {
    fontSize: 16,
    fontWeight: '800',
    color: Colors.surface,
  },
});
