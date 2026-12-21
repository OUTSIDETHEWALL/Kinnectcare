import React from 'react';
import fs from 'fs';
import path from 'path';
import renderer, { act } from 'react-test-renderer';

jest.mock('react-native', () => ({
  Platform: { OS: 'android', select: (obj: any) => obj.android ?? obj.default },
  View: 'View',
  Text: 'Text',
  TextInput: 'TextInput',
  ScrollView: 'ScrollView',
  Switch: 'Switch',
  ActivityIndicator: 'ActivityIndicator',
  Alert: { alert: jest.fn() },
  TouchableOpacity: 'TouchableOpacity',
  Modal: ({ visible, children }: any) => (visible ? children : null),
  StyleSheet: { create: (s: any) => s },
}));

import CalendarPicker, {
  buildCalendarMonthGrid,
  formatIsoDateLocal,
  getDaysInMonth,
  parseIsoDateLocal,
  stepMonth,
} from '../CalendarPicker';
import { AppointmentForm } from '../AppointmentForm';
import { RefillReminderFields, createInitialRefillState } from '../RefillReminderFields';
import { MarkRefilledModal } from '../MarkRefilledModal';

jest.mock('../Icon', () => ({
  Icon: ({ name }: { name: string }) => {
    const RN = require('react-native');
    return <RN.Text>{name}</RN.Text>;
  },
}));

jest.mock('../api', () => ({
  markMedicationRefilled: jest.fn(async (_id: string, nextDate: string) => ({
    id: 'rem-1',
    title: 'Lisinopril 10mg',
    next_refill_date: nextDate,
  })),
}));

describe('CalendarPicker date math — month, year, and leap-year boundaries', () => {
  it('handles leap years and non-leap years accurately', () => {
    expect(getDaysInMonth(2024, 1)).toBe(29); // leap year
    expect(getDaysInMonth(2028, 1)).toBe(29); // leap year
    expect(getDaysInMonth(2000, 1)).toBe(29); // divisible by 400
    expect(getDaysInMonth(2026, 1)).toBe(28); // common year
    expect(getDaysInMonth(2100, 1)).toBe(28); // century non-leap year

    expect(parseIsoDateLocal('2028-02-29')).not.toBeNull();
    expect(parseIsoDateLocal('2026-02-29')).toBeNull(); // rollover rejected
    expect(parseIsoDateLocal('2026-04-31')).toBeNull(); // rollover rejected
    expect(formatIsoDateLocal(parseIsoDateLocal('2028-02-29')!)).toBe('2028-02-29');
  });

  it('steps cleanly across month and year boundaries', () => {
    expect(stepMonth(2026, 11, 1)).toEqual({ year: 2027, monthIndex: 0 });
    expect(stepMonth(2026, 0, -1)).toEqual({ year: 2025, monthIndex: 11 });
    expect(stepMonth(2026, 5, 12)).toEqual({ year: 2027, monthIndex: 5 });
    expect(stepMonth(2026, 5, -12)).toEqual({ year: 2025, monthIndex: 5 });
  });

  it('builds a valid 7-column grid for leap-year February 2028', () => {
    const grid = buildCalendarMonthGrid(2028, 1);
    expect(grid.length % 7).toBe(0);
    const days = grid.filter(c => c.day !== null);
    expect(days).toHaveLength(29);
    expect(days[0].iso).toBe('2028-02-01');
    expect(days[28].iso).toBe('2028-02-29');
  });
});

describe('CalendarPicker interaction — Cancel, Confirm, navigation & restrictions', () => {
  it('discards draft selection on Cancel and commits selected date on Confirm', () => {
    const onConfirm = jest.fn();
    const onCancel = jest.fn();
    let tree!: ReturnType<typeof renderer.create>;

    act(() => {
      tree = renderer.create(
        <CalendarPicker
          visible
          value="2027-01-15"
          title="Select Appointment Date"
          minimumDate="2027-01-10"
          onConfirm={onConfirm}
          onCancel={onCancel}
        />,
      );
    });

    // Past date before minimumDate is disabled
    const pastBtn = tree.root.findByProps({ testID: 'kinnship-calendar-day-2027-01-09' });
    expect(pastBtn.props.disabled).toBe(true);

    // Select Jan 20, then tap Cancel -> onConfirm NOT called
    const jan20 = tree.root.findByProps({ testID: 'kinnship-calendar-day-2027-01-20' });
    act(() => {
      jan20.props.onPress();
    });
    const cancelBtn = tree.root.findByProps({ testID: 'kinnship-calendar-cancel' });
    act(() => {
      cancelBtn.props.onPress();
    });
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();

    // Navigate forward 1 month (Jan 2027 -> Feb 2027) and forward 1 year (-> Feb 2028 leap year!)
    act(() => {
      tree.root.findByProps({ testID: 'kinnship-calendar-next-month' }).props.onPress();
    });
    expect(
      tree.root.findByProps({ testID: 'kinnship-calendar-month-year' }).props.children.join(''),
    ).toBe('February 2027');

    act(() => {
      tree.root.findByProps({ testID: 'kinnship-calendar-next-year' }).props.onPress();
    });
    expect(
      tree.root.findByProps({ testID: 'kinnship-calendar-month-year' }).props.children.join(''),
    ).toBe('February 2028');

    // Select leap day Feb 29, 2028 and Confirm
    act(() => {
      tree.root.findByProps({ testID: 'kinnship-calendar-day-2028-02-29' }).props.onPress();
    });
    act(() => {
      tree.root.findByProps({ testID: 'kinnship-calendar-confirm' }).props.onPress();
    });
    expect(onConfirm).toHaveBeenCalledWith('2028-02-29');
  });
});

describe('All 5 affected user flows use Kinnship CalendarPicker', () => {
  it('AppointmentForm (Add & Edit Appointment) opens branded calendar and commits date', () => {
    const onSubmit = jest.fn(async () => {});
    let tree!: ReturnType<typeof renderer.create>;

    act(() => {
      tree = renderer.create(
        <AppointmentForm
          initial={{
            title: 'Cardiology Follow-Up',
            local_date: '2027-03-10',
            local_time: '10:30',
          }}
          submitLabel="Save Appointment"
          submitting={false}
          onSubmit={onSubmit}
        />,
      );
    });

    act(() => {
      tree.root.findByProps({ testID: 'appt-date-btn' }).props.onPress();
    });
    expect(tree.root.findByProps({ testID: 'appt-calendar-modal' })).toBeTruthy();

    act(() => {
      tree.root.findByProps({ testID: 'appt-calendar-day-2027-03-18' }).props.onPress();
    });
    act(() => {
      tree.root.findByProps({ testID: 'appt-calendar-confirm' }).props.onPress();
    });
    expect(tree.root.findAllByProps({ testID: 'appt-calendar-modal' })).toHaveLength(0);
  });

  it('RefillReminderFields (Add & Edit Medication Refill) opens branded calendar and updates date', () => {
    const onChange = jest.fn();
    const initial = {
      ...createInitialRefillState(),
      refillEnabled: true,
      nextRefillDate: '2027-04-12',
    };
    let tree!: ReturnType<typeof renderer.create>;

    act(() => {
      tree = renderer.create(
        <RefillReminderFields value={initial} onChange={onChange} testIDPrefix="med-refill" />,
      );
    });

    act(() => {
      tree.root.findByProps({ testID: 'med-refill-date-btn' }).props.onPress();
    });
    expect(tree.root.findByProps({ testID: 'med-refill-calendar-modal' })).toBeTruthy();

    act(() => {
      tree.root.findByProps({ testID: 'med-refill-calendar-day-2027-04-22' }).props.onPress();
    });
    act(() => {
      tree.root.findByProps({ testID: 'med-refill-calendar-confirm' }).props.onPress();
    });
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ nextRefillDate: '2027-04-22' }),
    );
  });

  it('MarkRefilledModal opens branded calendar and preserves Cancel/Confirm semantics', () => {
    const onClose = jest.fn();
    const onRefilled = jest.fn();
    let tree!: ReturnType<typeof renderer.create>;

    act(() => {
      tree = renderer.create(
        <MarkRefilledModal
          reminder={{ id: 'rem-1', title: 'Lisinopril 10mg', next_refill_date: '2027-05-01' } as any}
          onClose={onClose}
          onRefilled={onRefilled}
        />,
      );
    });

    act(() => {
      tree.root.findByProps({ testID: 'mark-refilled-date-btn' }).props.onPress();
    });
    expect(tree.root.findByProps({ testID: 'mark-refilled-calendar-modal' })).toBeTruthy();

    act(() => {
      tree.root.findByProps({ testID: 'mark-refilled-calendar-cancel' }).props.onPress();
    });
    expect(tree.root.findAllByProps({ testID: 'mark-refilled-calendar-modal' })).toHaveLength(0);
  });
});

describe('Me screen cleanup & own-member appointment access preservation', () => {
  it('removes redundant My Appointments shortcut from Me screen while preserving member detail appointments', () => {
    const meSrc = fs.readFileSync(
      path.resolve(__dirname, '../../app/(tabs)/me.tsx'),
      'utf8',
    );
    const memberSrc = fs.readFileSync(
      path.resolve(__dirname, '../../app/member/[id].tsx'),
      'utf8',
    );
    const calendarSrc = fs.readFileSync(
      path.resolve(__dirname, '../CalendarPicker.tsx'),
      'utf8',
    );

    expect(meSrc).not.toContain('me-my-appointments');
    expect(meSrc).not.toContain('My Appointments');
    expect(memberSrc).toContain("pathname: '/appointments/[memberId]'");
    expect(memberSrc).toContain('member-appointments-view-all');
    // Zero hardcoded hex colors in CalendarPicker.tsx (theme tokens only)
    expect(calendarSrc).not.toMatch(/#[0-9A-Fa-f]{3,8}/);
  });
});
