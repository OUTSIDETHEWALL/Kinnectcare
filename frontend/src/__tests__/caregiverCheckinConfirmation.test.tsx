import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { Linking } from 'react-native';

const mockReplace = jest.fn();
const mockFetchOne = jest.fn();
const mockListCheckins = jest.fn();
let mockParams: any = { memberId: 'mem-1', checkinId: 'ci-1' };
let mockUser: any = { id: 'owner-1', family_group_id: 'fam-1' };

jest.mock('expo-router', () => ({
  useRouter: () => ({ replace: mockReplace }),
  useLocalSearchParams: () => mockParams,
}));

jest.mock('react-native-safe-area-context', () => ({
  SafeAreaView: ({ children }: any) => children,
}));

jest.mock('../Icon', () => ({ Icon: () => null }));
jest.mock('../MemberMap', () => ({
  __esModule: true,
  default: (props: any) => {
    const ReactLib = require('react');
    return ReactLib.createElement('View', { testID: 'mock-member-map', ...props });
  },
}));

jest.mock('../AuthContext', () => ({
  useAuth: () => ({ user: mockUser }),
}));

jest.mock('../store/memberStore', () => ({
  fetchOne: (...args: any[]) => mockFetchOne(...args),
}));

jest.mock('../api', () => ({
  listCheckinsForMember: (...args: any[]) => mockListCheckins(...args),
}));

jest.mock('react-native', () => ({
  Platform: { OS: 'android', select: (obj: any) => obj.android ?? obj.default },
  View: 'View',
  Text: 'Text',
  ScrollView: 'ScrollView',
  TouchableOpacity: 'TouchableOpacity',
  ActivityIndicator: 'ActivityIndicator',
  StyleSheet: { create: (s: any) => s },
  Linking: { openURL: jest.fn().mockResolvedValue(undefined) },
}));

import CaregiverCheckInConfirmationScreen from '../../app/checkin-confirmation/[memberId]';

function collectText(root: any): string {
  return root
    .findAllByType('Text')
    .map((n: any) => {
      const c = n.props.children;
      return Array.isArray(c) ? c.join('') : String(c ?? '');
    })
    .join(' | ');
}

describe('CaregiverCheckInConfirmationScreen', () => {
  let tree: any = null;

  beforeEach(() => {
    jest.clearAllMocks();
    mockParams = { memberId: 'mem-1', checkinId: 'ci-1' };
    mockUser = { id: 'owner-1', family_group_id: 'fam-1' };
  });

  afterEach(() => {
    if (tree) {
      act(() => {
        tree.unmount();
      });
      tree = null;
    }
  });

  test('renders authorized check-in confirmation with last known location map, freshness, directions, and Done button', async () => {
    mockFetchOne.mockResolvedValue({
      id: 'mem-1',
      family_group_id: 'fam-1',
      name: 'Mom',
      location_sharing_enabled: true,
      latitude: 33.4484,
      longitude: -112.074,
      location_name: '123 Sunnyside Ln, Phoenix, AZ',
      coordinate_captured_at: '2026-12-18T17:45:00Z',
      last_checkin: '2026-12-18T17:55:00Z',
    });
    mockListCheckins.mockResolvedValue([
      { id: 'ci-1', member_id: 'mem-1', created_at: '2026-12-18T17:55:00Z' },
    ]);

    await act(async () => {
      tree = TestRenderer.create(<CaregiverCheckInConfirmationScreen />);
    });

    const text = collectText(tree.root);
    expect(text).toContain('Mom has checked in!');
    expect(text).toContain('Mom completed their daily wellness check-in.');
    expect(text).toContain('Last known location');
    expect(text).toContain('Location updated');
    expect(text.toLowerCase()).not.toContain('emergency');
    expect(text.toLowerCase()).not.toContain('sos');

    expect(tree.root.findByProps({ testID: 'mock-member-map' })).toBeTruthy();

    await act(async () => {
      tree.root.findByProps({ testID: 'checkin-confirm-directions' }).props.onPress();
    });
    expect(Linking.openURL).toHaveBeenCalledWith(expect.stringContaining('33.4484,-112.074'));

    await act(async () => {
      tree.root.findByProps({ testID: 'checkin-confirm-done' }).props.onPress();
    });
    expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });

  test('omits map and directions cleanly when location sharing is disabled', async () => {
    mockFetchOne.mockResolvedValue({
      id: 'mem-1',
      family_group_id: 'fam-1',
      name: 'Mom',
      location_sharing_enabled: false,
      latitude: 33.4484,
      longitude: -112.074,
      location_name: 'Private Address',
      last_checkin: '2026-12-18T17:55:00Z',
    });
    mockListCheckins.mockResolvedValue([
      { id: 'ci-1', member_id: 'mem-1', created_at: '2026-12-18T17:55:00Z' },
    ]);

    await act(async () => {
      tree = TestRenderer.create(<CaregiverCheckInConfirmationScreen />);
    });

    const text = collectText(tree.root);
    expect(text).toContain('Mom has checked in!');
    expect(text).not.toContain('Private Address');
    expect(tree.root.findAllByProps({ testID: 'mock-member-map' })).toHaveLength(0);
    expect(tree.root.findAllByProps({ testID: 'checkin-confirm-directions' })).toHaveLength(0);
  });

  test('blocks cross-family / unauthorized member access without leaking details', async () => {
    mockFetchOne.mockResolvedValue({
      id: 'mem-other',
      family_group_id: 'fam-OTHER',
      name: 'Secret Person',
      location_sharing_enabled: true,
      latitude: 40.0,
      longitude: -74.0,
    });
    mockListCheckins.mockResolvedValue([]);

    await act(async () => {
      tree = TestRenderer.create(<CaregiverCheckInConfirmationScreen />);
    });

    const text = collectText(tree.root);
    expect(text).toContain('Check-in details unavailable');
    expect(text).not.toContain('Secret Person');
    expect(tree.root.findAllByProps({ testID: 'mock-member-map' })).toHaveLength(0);
  });
});
