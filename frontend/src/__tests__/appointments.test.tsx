import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { Linking } from 'react-native';

const mockPush = jest.fn();
const mockBack = jest.fn();
const mockListMemberAppointments = jest.fn();
const mockCreateAppointment = jest.fn();
const mockAcknowledgeReminder = jest.fn();
const mockCompleteAppointment = jest.fn();
const mockCancelAppointment = jest.fn();
const mockDeleteAppointment = jest.fn();

jest.mock('expo-router', () => ({
  Stack: { Screen: () => null },
  useRouter: () => ({
    push: mockPush,
    back: mockBack,
    replace: jest.fn(),
    canGoBack: () => true,
  }),
  useLocalSearchParams: () => ({ memberId: 'mem-senior', memberName: 'Mom' }),
  useFocusEffect: (cb: () => void) => {
    const ReactLib = require('react');
    ReactLib.useEffect(() => {
      cb();
    }, [cb]);
  },
}));

jest.mock('react-native-safe-area-context', () => ({
  SafeAreaView: ({ children }: any) => children,
}));

jest.mock('../Icon', () => ({ Icon: () => null }));

jest.mock('../TimePicker12', () => ({
  TimePicker12: ({ value }: any) => {
    const ReactLib = require('react');
    const { Text } = require('react-native');
    return ReactLib.createElement(Text, { testID: 'mock-time-picker' }, value);
  },
}));

jest.mock('../api', () => ({
  listMemberAppointments: (...args: any[]) => mockListMemberAppointments(...args),
  createAppointment: (...args: any[]) => mockCreateAppointment(...args),
  acknowledgeAppointmentReminder: (...args: any[]) => mockAcknowledgeReminder(...args),
  completeAppointment: (...args: any[]) => mockCompleteAppointment(...args),
  cancelAppointment: (...args: any[]) => mockCancelAppointment(...args),
  deleteAppointment: (...args: any[]) => mockDeleteAppointment(...args),
}));

jest.mock('react-native', () => ({
  Platform: { OS: 'android', select: (obj: any) => obj.android ?? obj.default },
  View: 'View',
  Text: 'Text',
  TextInput: 'TextInput',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'ActivityIndicator',
  RefreshControl: 'RefreshControl',
  Switch: 'Switch',
  KeyboardAvoidingView: 'KeyboardAvoidingView',
  StyleSheet: { create: (s: any) => s },
  Linking: { openURL: jest.fn().mockResolvedValue(undefined) },
  Alert: { alert: jest.fn() },
}));

import AppointmentsScreen from '../../app/appointments/[memberId]';
import { AppointmentForm } from '../AppointmentForm';

function collectText(root: any): string {
  return root
    .findAllByType('Text')
    .map((n: any) => {
      const c = n.props.children;
      return Array.isArray(c) ? c.join('') : String(c ?? '');
    })
    .join(' | ');
}

describe('Appointment Reminders UI', () => {
  let tree: any = null;

  beforeEach(() => {
    jest.clearAllMocks();
    tree = null;
  });

  afterEach(() => {
    if (tree) {
      act(() => {
        tree!.unmount();
      });
    }
  });

  test('renders empty state clearly when no upcoming appointments exist', async () => {
    mockListMemberAppointments.mockResolvedValue({
      upcoming: [],
      history: [],
      server_time: '2026-12-18T15:00:00Z',
    });

    await act(async () => {
      tree = TestRenderer.create(<AppointmentsScreen />);
    });

    const rendered = collectText(tree!.root);
    expect(rendered).toContain('No upcoming appointments');
    expect(rendered).toContain('Add Appointment');
  });

  test('renders upcoming appointment, Google Maps directions, individual reminder confirmation, and never labels unacked as missed', async () => {
    mockListMemberAppointments.mockResolvedValue({
      upcoming: [
        {
          id: 'appt-1',
          family_group_id: 'fam-1',
          member_id: 'mem-senior',
          title: 'Cardiology Follow-Up',
          starts_at_utc: '2026-12-20T21:30:00Z',
          timezone: 'America/Phoenix',
          local_date: '2026-12-20',
          local_time: '14:30',
          provider_name: 'Dr. Patel',
          location_address: '123 Medical Center Dr, Phoenix, AZ',
          notes: 'Bring medication list',
          advance_minutes: [1440, 60],
          notify_caregivers: true,
          escalate_if_unacked: false,
          escalation_delay_minutes: 15,
          status: 'scheduled',
          revision: 1,
          reminders: [
            {
              id: 'rem-24h',
              appointment_id: 'appt-1',
              revision: 1,
              advance_minutes: 1440,
              fire_at_utc: '2026-12-19T21:30:00Z',
              status: 'sent',
              acknowledged_at: null,
              is_escalation_target: false,
            },
            {
              id: 'rem-1h',
              appointment_id: 'appt-1',
              revision: 1,
              advance_minutes: 60,
              fire_at_utc: '2026-12-20T20:30:00Z',
              status: 'pending',
              acknowledged_at: null,
              is_escalation_target: false,
            },
          ],
        },
      ],
      history: [
        {
          id: 'appt-old',
          family_group_id: 'fam-1',
          member_id: 'mem-senior',
          title: 'Annual Physical',
          starts_at_utc: '2026-11-10T17:00:00Z',
          timezone: 'America/Phoenix',
          local_date: '2026-11-10',
          local_time: '10:00',
          provider_name: 'Dr. Chen',
          location_address: '500 Oak Ave',
          notes: null,
          advance_minutes: [1440, 60],
          notify_caregivers: true,
          escalate_if_unacked: false,
          escalation_delay_minutes: 15,
          status: 'completed',
          revision: 1,
          reminders: [],
        },
      ],
      server_time: '2026-12-18T15:00:00Z',
    });
    mockAcknowledgeReminder.mockResolvedValue({});

    await act(async () => {
      tree = TestRenderer.create(<AppointmentsScreen />);
    });

    const rendered = collectText(tree!.root);
    expect(rendered).toContain('Cardiology Follow-Up');
    expect(rendered).toContain('Dr. Patel');
    expect(rendered).toContain('Not yet confirmed');
    expect(rendered.toLowerCase()).not.toContain('missed appointment');

    // Directions launches Google Maps
    await act(async () => {
      tree!.root.findByProps({ testID: 'appt-directions-appt-1' }).props.onPress();
    });
    expect(Linking.openURL).toHaveBeenCalledWith(expect.stringContaining('123%20Medical%20Center%20Dr'));

    // Individual reminder confirmation calls acknowledge (not complete)
    await act(async () => {
      await tree!.root.findByProps({ testID: 'appt-ack-rem-24h' }).props.onPress();
    });
    expect(mockAcknowledgeReminder).toHaveBeenCalledWith('appt-1', 'rem-24h');
    expect(mockCompleteAppointment).not.toHaveBeenCalled();

    // Switch to History tab and tap Schedule Follow-Up
    await act(async () => {
      tree!.root.findByProps({ testID: 'appointments-tab-history' }).props.onPress();
    });
    await act(async () => {
      tree!.root.findByProps({ testID: 'appt-followup-appt-old' }).props.onPress();
    });
    expect(mockPush).toHaveBeenCalledWith(
      expect.objectContaining({
        pathname: '/add-appointment/[memberId]',
        params: expect.objectContaining({
          memberId: 'mem-senior',
          followUpTitle: 'Annual Physical',
          followUpProvider: 'Dr. Chen',
        }),
      }),
    );
  });

  test('AppointmentForm defaults to 24h + 1h reminders, caregiver notifications ON, escalation OFF', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    await act(async () => {
      tree = TestRenderer.create(
        <AppointmentForm submitLabel="Save Appointment" submitting={false} onSubmit={onSubmit} />,
      );
    });

    expect(tree!.root.findByProps({ testID: 'appt-adv-1440' }).props.accessibilityState.checked).toBe(true);
    expect(tree!.root.findByProps({ testID: 'appt-adv-60' }).props.accessibilityState.checked).toBe(true);
    expect(tree!.root.findByProps({ testID: 'appt-adv-15' }).props.accessibilityState.checked).toBe(false);
    expect(tree!.root.findByProps({ testID: 'appt-notify-caregivers-switch' }).props.value).toBe(true);
    expect(tree!.root.findByProps({ testID: 'appt-escalate-switch' }).props.value).toBe(false);

    await act(async () => {
      tree!.root.findByProps({ testID: 'appt-title-input' }).props.onChangeText('Dental Cleaning');
    });
    await act(async () => {
      await tree!.root.findByProps({ testID: 'appt-submit-btn' }).props.onPress();
    });
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'Dental Cleaning',
        advance_minutes: [1440, 60],
        notify_caregivers: true,
        escalate_if_unacked: false,
      }),
    );
  });
});
