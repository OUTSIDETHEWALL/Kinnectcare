(global as any).IS_REACT_ACT_ENVIRONMENT = true;
import React from 'react';
import { act, create } from 'react-test-renderer';

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockAppListeners = new Set<(state: string) => void>();
const mockPush = jest.fn();
let mockRole = { isOwner: false, isResolved: true };
const mockMember = { id: 'm1', user_id: 'senior', name: 'Synthetic', status: 'healthy' };
jest.mock('react-native', () => {
  const React = require('react');
  const wrap = (name: string) => ({ children, ...props }: any) => React.createElement(name, props, children);
  return {
    View: wrap('View'), Text: wrap('Text'), ScrollView: wrap('ScrollView'),
    TouchableOpacity: wrap('TouchableOpacity'), RefreshControl: wrap('RefreshControl'),
    Image: wrap('Image'), ActivityIndicator: wrap('ActivityIndicator'),
    StyleSheet: { create: (s: any) => s }, Alert: { alert: jest.fn() },
    Linking: { openURL: jest.fn() }, Platform: { OS: 'android' },
    AppState: { addEventListener: (_: string, cb: any) => {
      mockAppListeners.add(cb); return { remove: () => mockAppListeners.delete(cb) };
    } },
  };
});
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush }), useLocalSearchParams: () => ({ id: 'm1' }),
  useFocusEffect: (cb: any) => require('react').useEffect(cb, [cb]),
}));
jest.mock('react-native-safe-area-context', () => ({
  SafeAreaView: ({ children }: any) => require('react').createElement('SafeAreaView', {}, children),
  useSafeAreaInsets: () => ({ bottom: 0 }),
}));
jest.mock('expo-notifications', () => ({
  addNotificationReceivedListener: () => ({ remove: jest.fn() }),
}));
jest.mock('../api', () => ({
  api: { get: (...args: any[]) => mockGet(...args), post: (...args: any[]) => mockPost(...args) },
  listCheckinsForMember: async () => [], listCheckinRequestsForMember: async () => [],
}));
jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: { id: 'senior' } }) }));
jest.mock('../useFamilyGroupRole', () => ({ useFamilyGroupRole: () => mockRole }));
jest.mock('../store/memberStore', () => ({
  useMember: () => mockMember, fetchOne: async () => mockMember,
}));
jest.mock('../screenRenderLog', () => ({ logScreenRender: async () => {} }));
jest.mock('../MemberMap', () => ({ __esModule: true, default: () => null }));
jest.mock('../TimePicker12', () => ({ TimePicker12: () => null }));
jest.mock('../Icon', () => ({ Icon: () => null }));
jest.mock('../locationRefreshState', () => ({
  requestRefresh: jest.fn(), clearIfNewer: jest.fn(), STALE_THRESHOLD_MS: 60_000,
}));
jest.mock('../locationRefresh', () => ({ formatLastSeenAge: () => '' }));
jest.mock('../timeFormat', () => ({
  formatTime12: (x: string) => x, formatRelativeLocal: () => '', formatShortDate: () => '',
  getDeviceTimezone: () => 'UTC', formatTimeAgo: () => '', formatTimezone: () => '',
  formatPhone: () => '', selectPresenceTimestamp: () => null,
}));

import Member from '../../app/member/[id]';
import { Alert } from 'react-native';

const occurrence = {
  member_id: 'm1', slot_time: '14:00', local_date: '2026-11-30', occurrence_id: 'exact-dose',
};
const reminder = (status = 'pending') => ({
  id: 'r1', member_id: 'm1', category: 'medication', title: 'Synthetic dose',
  times: [{ time: '14:00' }], status, action_occurrence: occurrence,
});
const find = (tree: any, id: string) => tree.root.findAll((n: any) =>
  n.type === 'TouchableOpacity' && n.props.testID === id)[0];
const screenText = () => tree.root.findAll((n: any) => n.type === 'Text')
  .map((n: any) => n.children.filter((c: any) => typeof c === 'string').join('')).join(' ');
function deferred() {
  let resolve!: (value: any) => void;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
}
let tree: ReturnType<typeof create>;
beforeEach(() => {
  jest.useFakeTimers(); jest.clearAllMocks(); mockAppListeners.clear();
  mockRole = { isOwner: false, isResolved: true };
  mockGet.mockImplementation(async path => ({
    data: path.startsWith('/reminders') ? [reminder()] : null,
  }));
  mockPost.mockResolvedValue({ data: { ok: true } });
});
afterEach(async () => {
  await act(async () => { tree?.unmount(); });
  jest.clearAllTimers(); jest.useRealTimers();
});
async function mount() { await act(async () => { tree = create(<Member />); }); }

test('real self-member UI freezes exact occurrence and suppresses repeated taps', async () => {
  await mount();
  expect(find(tree, 'mark-missed-r1')).toBeTruthy();
  expect(find(tree, 'edit-reminder-r1')).toBeUndefined();
  const pending = deferred(); mockPost.mockReturnValue(pending.promise);
  const button = find(tree, 'mark-missed-r1');
  let work: any;
  await act(async () => { work = button.props.onPress(); button.props.onPress(); });
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockPost).toHaveBeenCalledWith('/reminders/r1/mark', { status: 'missed', ...occurrence });
  expect(find(tree, 'mark-taken-r1').props.disabled).toBe(true);
  await act(async () => { pending.resolve({ data: { ok: true } }); await work; });
  expect(find(tree, 'mark-taken-r1').props.disabled).toBe(false);
});

test('delayed pre-action response cannot restore older reminder status', async () => {
  await mount();
  const stale = deferred();
  mockGet.mockImplementationOnce(() => stale.promise);
  await act(async () => { for (const listener of mockAppListeners) listener('active'); });
  mockGet.mockImplementation(async path => ({
    data: path.startsWith('/reminders') ? [reminder('missed')] : null,
  }));
  await act(async () => { await find(tree, 'mark-missed-r1').props.onPress(); });
  await act(async () => { stale.resolve({ data: [reminder('taken')] }); });
  expect(screenText()).toContain('Missed — family alerted');
});

test('offline mark never claims success and reconnect refreshes authoritative state', async () => {
  await mount();
  mockPost.mockRejectedValue(new Error('offline'));
  await act(async () => { await find(tree, 'mark-missed-r1').props.onPress(); });
  expect(Alert.alert).toHaveBeenCalledWith('Could not update reminder', expect.any(String));
  expect(screenText()).not.toContain('Missed — family alerted');
  mockGet.mockImplementation(async path => ({
    data: path.startsWith('/reminders') ? [reminder('missed')] : null,
  }));
  await act(async () => { for (const listener of mockAppListeners) listener('active'); });
  expect(screenText()).toContain('Missed — family alerted');
});

test('unknown occurrence fails closed without a status-only medication write', async () => {
  mockGet.mockImplementation(async path => ({
    data: path.startsWith('/reminders') ? [{ ...reminder(), action_occurrence: null }] : null,
  }));
  await mount();
  await act(async () => { await find(tree, 'mark-missed-r1').props.onPress(); });
  expect(mockPost).not.toHaveBeenCalled();
  expect(Alert.alert).toHaveBeenCalledWith('Refresh medication', expect.any(String));
});
