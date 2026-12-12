import {
  DEFAULT_REFILL_REMINDER_DAYS,
  REFILL_ADVANCE_OPTIONS,
  createInitialRefillState,
  getRefillStatus,
  parseIsoDateLocal,
  formatRefillDateDisplay,
} from '../refillUtils';

describe('medication refill reminder utilities', () => {
  it('exposes approved advance notice options (3, 5, 7, 14) with 7-day default', () => {
    expect(REFILL_ADVANCE_OPTIONS).toEqual([3, 5, 7, 14]);
    expect(DEFAULT_REFILL_REMINDER_DAYS).toBe(7);
  });

  it('defaults refill reminders to disabled on new and legacy records', () => {
    const fresh = createInitialRefillState();
    expect(fresh.refillEnabled).toBe(false);
    expect(fresh.refillReminderDays).toBe(7);
    // Caregiver notifications default to enabled once activated
    expect(fresh.notifyCaregiversOnRefill).toBe(true);

    const legacy = createInitialRefillState({
      refill_reminder_days: 7,
      // refill_enabled missing (legacy record)
    });
    expect(legacy.refillEnabled).toBe(false);
  });

  it('preserves manually disabled caregiver notifications on already-enabled records', () => {
    const existing = createInitialRefillState({
      refill_enabled: true,
      next_refill_date: '2026-12-25',
      refill_reminder_days: 14,
      notify_caregivers_on_refill: false,
    });
    expect(existing.refillEnabled).toBe(true);
    expect(existing.nextRefillDate).toBe('2026-12-25');
    expect(existing.refillReminderDays).toBe(14);
    expect(existing.notifyCaregiversOnRefill).toBe(false);
  });

  it('returns null status for routines, disabled medications, and missing dates', () => {
    expect(
      getRefillStatus(
        {
          category: 'routine',
          refill_enabled: true,
          next_refill_date: '2026-12-20',
          refill_reminder_days: 7,
        },
        '2026-12-15',
      ),
    ).toBeNull();

    expect(
      getRefillStatus(
        {
          category: 'medication',
          refill_enabled: false,
          next_refill_date: '2026-12-20',
          refill_reminder_days: 7,
        },
        '2026-12-15',
      ),
    ).toBeNull();

    expect(
      getRefillStatus(
        {
          category: 'medication',
          refill_enabled: true,
          next_refill_date: null,
          refill_reminder_days: 7,
        },
        '2026-12-15',
      ),
    ).toBeNull();
  });

  it('computes scheduled, upcoming, due_today, and persistent overdue states', () => {
    const med = {
      category: 'medication' as const,
      refill_enabled: true,
      next_refill_date: '2026-12-20',
      refill_reminder_days: 7,
    };

    const scheduled = getRefillStatus(med, '2026-12-10');
    expect(scheduled?.state).toBe('scheduled');
    expect(scheduled?.label).toBe('Next refill: Dec 20');

    const upcoming = getRefillStatus(med, '2026-12-15');
    expect(upcoming?.state).toBe('upcoming');
    expect(upcoming?.daysUntil).toBe(5);
    expect(upcoming?.label).toBe('Refill due in 5 days');

    const dueToday = getRefillStatus(med, '2026-12-20');
    expect(dueToday?.state).toBe('due_today');
    expect(dueToday?.label).toBe('Refill due today');

    // Overdue stays visible indefinitely until refilled or disabled
    const overdue1 = getRefillStatus(med, '2026-12-21');
    expect(overdue1?.state).toBe('overdue');
    expect(overdue1?.label).toBe('Refill overdue by 1 day');

    const overdue30 = getRefillStatus(med, '2027-01-19');
    expect(overdue30?.state).toBe('overdue');
    expect(overdue30?.label).toBe('Refill overdue by 30 days');
  });

  it('validates calendar dates strictly and formats display dates', () => {
    expect(parseIsoDateLocal('2026-02-30')).toBeNull();
    expect(parseIsoDateLocal('not-a-date')).toBeNull();
    expect(parseIsoDateLocal('2026-12-25')).not.toBeNull();
    expect(formatRefillDateDisplay('2026-12-25')).toBe('Dec 25, 2026');
  });
});
