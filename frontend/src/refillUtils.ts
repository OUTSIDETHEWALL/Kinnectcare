import type { Reminder } from './api';

export const REFILL_ADVANCE_OPTIONS = [3, 5, 7, 14] as const;
export type RefillAdvanceDays = (typeof REFILL_ADVANCE_OPTIONS)[number];
export const DEFAULT_REFILL_REMINDER_DAYS: RefillAdvanceDays = 7;

export type RefillStatusState = 'overdue' | 'due_today' | 'upcoming' | 'scheduled';

export type RefillStatus = {
  state: RefillStatusState;
  daysUntil: number;
  label: string;
  dateLabel: string;
};

function pad2(n: number): string {
  return n < 10 ? `0${n}` : `${n}`;
}

export function formatIsoDateLocal(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

export function parseIsoDateLocal(iso?: string | null): Date | null {
  if (!iso || typeof iso !== 'string') return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  const d = new Date(year, month - 1, day);
  if (
    Number.isNaN(d.getTime()) ||
    d.getFullYear() !== year ||
    d.getMonth() !== month - 1 ||
    d.getDate() !== day
  ) {
    return null;
  }
  return d;
}

export function defaultNextRefillDate(fromDate: Date = new Date(), offsetDays = 30): string {
  const d = new Date(fromDate.getFullYear(), fromDate.getMonth(), fromDate.getDate());
  d.setDate(d.getDate() + offsetDays);
  return formatIsoDateLocal(d);
}

const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function formatRefillDateDisplay(iso: string): string {
  const parsed = parseIsoDateLocal(iso);
  if (!parsed) return iso;
  return `${MONTH_SHORT[parsed.getMonth()]} ${parsed.getDate()}, ${parsed.getFullYear()}`;
}

export function formatRefillDateShort(iso: string): string {
  const parsed = parseIsoDateLocal(iso);
  if (!parsed) return iso;
  return `${MONTH_SHORT[parsed.getMonth()]} ${parsed.getDate()}`;
}

export type RefillFormState = {
  refillEnabled: boolean;
  nextRefillDate: string; // YYYY-MM-DD
  refillReminderDays: RefillAdvanceDays;
  notifyCaregiversOnRefill: boolean;
};

export function createInitialRefillState(existing?: {
  refill_enabled?: boolean | null;
  next_refill_date?: string | null;
  refill_reminder_days?: number | null;
  notify_caregivers_on_refill?: boolean | null;
}): RefillFormState {
  const enabled = existing?.refill_enabled === true;
  const days =
    existing?.refill_reminder_days &&
    REFILL_ADVANCE_OPTIONS.includes(existing.refill_reminder_days as RefillAdvanceDays)
      ? (existing.refill_reminder_days as RefillAdvanceDays)
      : DEFAULT_REFILL_REMINDER_DAYS;
  return {
    refillEnabled: enabled,
    nextRefillDate:
      existing?.next_refill_date && parseIsoDateLocal(existing.next_refill_date)
        ? existing.next_refill_date
        : defaultNextRefillDate(),
    refillReminderDays: days,
    // When already enabled, preserve stored value; when not yet enabled,
    // enabling the toggle sets caregiver notifications ON by default.
    notifyCaregiversOnRefill: enabled ? existing?.notify_caregivers_on_refill !== false : true,
  };
}

export function getRefillStatus(
  reminder: Pick<Reminder, 'category' | 'refill_enabled' | 'next_refill_date' | 'refill_reminder_days'>,
  todayIso?: string,
): RefillStatus | null {
  if (reminder.category !== 'medication') return null;
  if (reminder.refill_enabled !== true) return null;
  const target = parseIsoDateLocal(reminder.next_refill_date);
  if (!target || !reminder.next_refill_date) return null;

  const today = parseIsoDateLocal(todayIso) ?? (() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  })();

  const msPerDay = 86_400_000;
  const daysUntil = Math.round(
    (Date.UTC(target.getFullYear(), target.getMonth(), target.getDate()) -
      Date.UTC(today.getFullYear(), today.getMonth(), today.getDate())) /
      msPerDay,
  );
  const advanceDays =
    typeof reminder.refill_reminder_days === 'number' &&
    REFILL_ADVANCE_OPTIONS.includes(reminder.refill_reminder_days as RefillAdvanceDays)
      ? reminder.refill_reminder_days
      : DEFAULT_REFILL_REMINDER_DAYS;

  const dateLabel = formatRefillDateShort(reminder.next_refill_date);

  if (daysUntil < 0) {
    const overdue = Math.abs(daysUntil);
    const word = overdue === 1 ? 'day' : 'days';
    return {
      state: 'overdue',
      daysUntil,
      label: `Refill overdue by ${overdue} ${word}`,
      dateLabel,
    };
  }
  if (daysUntil === 0) {
    return {
      state: 'due_today',
      daysUntil: 0,
      label: 'Refill due today',
      dateLabel,
    };
  }
  if (daysUntil <= advanceDays) {
    const word = daysUntil === 1 ? 'day' : 'days';
    return {
      state: 'upcoming',
      daysUntil,
      label: `Refill due in ${daysUntil} ${word}`,
      dateLabel,
    };
  }
  return {
    state: 'scheduled',
    daysUntil,
    label: `Next refill: ${dateLabel}`,
    dateLabel,
  };
}
