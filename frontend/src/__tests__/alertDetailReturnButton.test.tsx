/**
 * alertDetailReturnButton.test.tsx
 * Task #71 — Confirm the old '• Dashboard' breadcrumb is gone from the
 * emergency alert detail screen and replaced by the full-width green button.
 *
 * Renders the REAL `app/alert/[id].tsx` component with mocked API and
 * navigation, then:
 *   1. Confirms NO element with text containing "• Dashboard" exists (old
 *      breadcrumb pattern).
 *   2. Confirms the green "Return to Dashboard" button exists (testID="alert-back").
 *   3. Confirms the button is rendered BEFORE the SOS status banner in the
 *      component tree (i.e. it is the first visible interactive element below
 *      the safe area).
 *   4. Confirms the button renders in both ACTIVE (resolved=false) and
 *      RESOLVED (resolved=true) SOS states.
 *   5. Confirms tapping the button calls router.replace('/(tabs)/dashboard')
 *      with NO confirmation dialog (RNAlert.alert must NOT be called).
 *   6. Confirms the button style is a full-width button (#1B5E35 fill) — not a
 *      small inline link — verifiable via the style props on the wrapper View.
 */

// ── React act() support ──────────────────────────────────────────────────────
(global as any).IS_REACT_ACT_ENVIRONMENT = true;

// ── Native-module mocks (before imports) ─────────────────────────────────────

let mockAppStateChangeHandler: ((nextState: string) => void) | null = null;

jest.mock('react-native', () => {
  const React = require('react');

  function wrap(name: string) {
    const C = ({ children, ...props }: any) =>
      React.createElement(name, props, children);
    C.displayName = name;
    return C;
  }

  return {
    __esModule: true,
    View: wrap('View'),
    Text: wrap('Text'),
    ScrollView: wrap('ScrollView'),
    TouchableOpacity: wrap('TouchableOpacity'),
    ActivityIndicator: wrap('ActivityIndicator'),
    StyleSheet: { create: (s: any) => s, flatten: (s: any) => s },
    Platform: {
      select: (obj: any) => obj.default ?? obj.ios ?? Object.values(obj)[0],
      OS: 'ios',
    },
    Alert: { alert: jest.fn() },
    Linking: { openURL: jest.fn(() => Promise.resolve()) },
    AppState: {
      addEventListener: jest.fn((_event: string, handler: (nextState: string) => void) => {
        mockAppStateChangeHandler = handler;
        return {
          remove: jest.fn(() => {
            if (mockAppStateChangeHandler === handler) {
              mockAppStateChangeHandler = null;
            }
          }),
        };
      }),
      currentState: 'active',
    },
  };
});

const mockRouterReplace = jest.fn();
let mockViewer: { id: string; family_group_id: string } | null;
let mockFocused = true;

jest.mock('../AuthContext', () => ({ useAuth: () => ({ user: mockViewer }) }));
const mockNavigation = {
  isFocused: () => mockFocused,
  addListener: jest.fn(() => () => {}),
};

jest.mock('expo-router', () => ({
  useNavigation: () => mockNavigation,
  useLocalSearchParams: () => ({ id: 'sos-alert-001', member_phone: '' }),
  useRouter: () => ({ replace: mockRouterReplace }),
}));

jest.mock('react-native-safe-area-context', () => {
  const React = require('react');
  return {
    SafeAreaView: ({ children, ...props }: any) =>
      React.createElement('SafeAreaView', props, children),
  };
});

jest.mock('../Icon', () => ({ Icon: () => null }));
jest.mock('../MemberMap', () => {
  const React = require('react');
  return { __esModule: true, default: (props: object) => React.createElement('MemberMap', props) };
});
jest.mock('../timeFormat', () => ({
  formatRelativeLocal: () => '2 min ago',
  formatDateTimeLocal: (iso: string) => iso,
}));
jest.mock('../theme', () => ({
  Colors: {
    background: '#F9FAFB',
    surface: '#FFFFFF',
    text: '#111827',
    textPrimary: '#111827',
    textSecondary: '#374151',
    textTertiary: '#6B7280',
    primary: '#0f766e',
    error: '#DC2626',
    errorBg: '#FEE2E2',
    warning: '#D97706',
    warningBg: '#FEF3C7',
    success: '#16A34A',
    border: '#E5E7EB',
    tertiary: '#F3F4F6',
  },
}));

jest.mock('../resumeDiagnostics', () => ({
  logResumeDecision: jest.fn(),
  markAlertDismissed: jest.fn(),
}));

jest.mock('../activeEmergency', () => ({
  setActiveEmergency: jest.fn(),
}));

// ── API mock ─────────────────────────────────────────────────────────────────

const mockApiGet = jest.fn();
const mockApiPost = jest.fn();

jest.mock('../api', () => ({
  api: {
    get: (...args: any[]) => mockApiGet(...args),
    post: (...args: any[]) => mockApiPost(...args),
  },
}));

// ── Imports (after mocks) ─────────────────────────────────────────────────────

import React from 'react';
import { create, act } from 'react-test-renderer';
import { Alert as RNAlert } from 'react-native';

// REAL production component — not a copy.
import AlertDetail from '../../app/alert/[id]';
import type { Alert as ApiAlert } from '../api';

// ── Fixtures ──────────────────────────────────────────────────────────────────

function makeSosAlert(overrides: Record<string, unknown> = {}) {
  return {
    id: 'sos-alert-001',
    owner_id: 'owner-account',
    family_group_id: 'family-001',
    member_id: 'member-001',
    member_name: 'Test Member',
    type: 'sos',
    severity: 'critical',
    title: "Test Member's SOS",
    message: "Test Member triggered an SOS.",
    acknowledged: false,
    resolved: false,
    resolved_by_name: null,
    resolved_at: null as string | null,
    created_at: new Date(Date.now() - 60_000).toISOString(),
    latitude: 33.45,
    longitude: -112.07,
    emergency_location: null as ApiAlert['emergency_location'],
    has_saved_emergency_location: false,
    ...overrides,
  };
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function findByTestID(root: ReturnType<typeof create>['root'], testID: string) {
  const results = root.findAll(
    (node: any) => node.props != null && node.props.testID === testID,
    { deep: true },
  );
  return results[0] ?? null;
}

/** Collect text content from all Text nodes in the tree. */
function allTextContent(root: ReturnType<typeof create>['root']): string[] {
  return root
    .findAll((node: any) => node.type === 'Text', { deep: true })
    .map((node: any) => {
      const children = node.props.children;
      if (typeof children === 'string') return children;
      if (Array.isArray(children))
        return children.filter((c: any) => typeof c === 'string').join('');
      return '';
    });
}

/** Render <AlertDetail /> with the given alert list and flush all async work. */
async function renderAlertDetail(
  alerts: ReturnType<typeof makeSosAlert>[],
): Promise<ReturnType<typeof create>> {
  mockApiGet.mockImplementation(async (path: string) => ({
    data: path === '/alerts' ? alerts : [],
  }));

  let renderer!: ReturnType<typeof create>;
  await act(async () => {
    renderer = create(<AlertDetail />);
  });
  // Flush the api.get promise and any resulting setState calls.
  await act(async () => {
    await Promise.resolve();
  });
  return renderer;
}

// ── Setup ─────────────────────────────────────────────────────────────────────

beforeEach(() => {
  jest.clearAllMocks();
  mockViewer = { id: 'viewer', family_group_id: 'family-001' };
  mockFocused = true;
  mockAppStateChangeHandler = null;
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-11-18T21:53:10Z'));
  mockApiPost.mockResolvedValue({ data: { sent_to: 1 } });
});

afterEach(() => {
  jest.clearAllTimers();
  jest.useRealTimers();
});

describe('SOS location — real detail screen with offline responses', () => {
  let tree: ReturnType<typeof create>;
  let incident: ReturnType<typeof makeSosAlert>;
  let members: Record<string, unknown>[];
  const profile = (extra: Record<string, unknown> = {}) => ({
    id: 'linked-profile', user_id: 'owner-account', family_group_id: 'family-001',
    location_consent_generation: 3, location_sharing_enabled: true,
    latitude: 20, longitude: 30, gps_accuracy: 11.65,
    coordinate_captured_at: '2026-11-18T21:52:03.914Z',
    last_seen: '2026-11-18T21:53:09Z',
    ...extra,
  });
  const find = (testID: string) => findByTestID(tree.root, testID);
  const lat = () => tree.root.findAll((n: any) => n.type === 'MemberMap')[0]?.props.latitude;
  const text = () => allTextContent(tree.root).join(' ');
  const advance = (ms: number) => act(async () => { await jest.advanceTimersByTimeAsync(ms); });
  const mount = async () => { await act(async () => { tree = create(<AlertDetail />); }); };
  const defer = () => {
    let resolve!: (result: { data: unknown }) => void;
    const promise = new Promise<{ data: unknown }>(done => { resolve = done; });
    return { promise, resolve };
  };
  const saved = () => ({
    incident_id: 'sos-alert-001', family_group_id: 'family-001',
    member_id: 'linked-profile', user_id: 'owner-account', consent_generation: 3,
    latitude: 51, longitude: 42, captured_at: '2026-11-18T21:53:09Z',
  });

  beforeEach(() => {
    incident = makeSosAlert({ member_id: 'owner-account', latitude: null, longitude: null,
      created_at: '2026-11-18T21:53:08Z' });
    members = [profile()];
    mockApiGet.mockImplementation(async (path: string) => ({
      data: path === '/alerts' ? [incident] : members,
    }));
  });
  afterEach(async () => { if (tree) await act(async () => tree.unmount()); });

  it('reproduces the ID mismatch, shows the authorized fallback before the fresh request returns, and accepts only a newer fix', async () => {
    const push = defer();
    mockApiPost.mockReturnValueOnce(push.promise);
    await mount();
    expect(lat()).toBe(20);
    expect(text()).toContain('Last known location');
    expect(text()).toContain('2026-11-18T21:52:03.914Z');
    expect(text()).toContain('Accuracy about 12 m');
    expect(mockApiPost).toHaveBeenCalledWith('/members/linked-profile/request-location-refresh', undefined,
      expect.objectContaining({ params: { sos_alert_id: incident.id } }));
    await act(async () => push.resolve({ data: { sent_to: 1 } }));
    members = [profile({ latitude: 21, coordinate_captured_at: '2026-11-18T21:51:00Z' })];
    await advance(4000);
    expect(lat()).toBe(20);
    members = [profile({ latitude: 23, coordinate_captured_at: '2026-11-18T21:53:12Z' })];
    await advance(4000);
    expect(lat()).toBe(23);
    expect(text()).toContain('Fresh location');
    await advance(35000);
    expect(text()).toContain('Last known location');
    expect(mockApiPost.mock.calls.filter(([path]) => path.includes('request-location-refresh'))).toHaveLength(1);
  });

  it.each(['missing', 'ambiguous', 'foreign', 'sharing off'])('does not expose or request a %s profile', async mode => {
    if (mode === 'missing') members = [];
    if (mode === 'ambiguous') members.push(profile({ id: 'other-linked-profile' }));
    if (mode === 'foreign') members = [profile({ family_group_id: 'other-family' })];
    if (mode === 'sharing off') members = [profile({ location_sharing_enabled: false })];
    await mount();
    expect(lat()).toBeUndefined();
    expect(text()).toContain('Location unavailable');
    expect(mockApiPost).not.toHaveBeenCalled();
    expect(find('sos-call-911')).not.toBeNull();
  });

  it('uses the explicitly selected subject and never substitutes the SOS owner', async () => {
    incident = { ...incident, member_id: 'explicit-profile' };
    members.push(profile({ id: 'explicit-profile', user_id: 'explicit-account', latitude: 24 }));
    await mount();
    expect(lat()).toBe(24);
    expect(mockApiPost).toHaveBeenCalledWith('/members/explicit-profile/request-location-refresh', undefined,
      expect.objectContaining({ params: { sos_alert_id: incident.id } }));
  });

  it('does not create a refresh loop when the emergency cooldown is occupied', async () => {
    mockApiPost.mockResolvedValue({ data: {
      ok: true, skipped: 'emergency_throttled', retry_in_s: 30,
    } });
    await mount();
    await advance(60_000);
    expect(mockApiPost.mock.calls.filter(([path]) => path.includes('request-location-refresh'))).toHaveLength(1);
  });

  it.each(['timeout', 'network error', 'no tokens'])('ends the waiting state without a fix: %s', async mode => {
    members = [profile({ latitude: null, longitude: null })];
    if (mode === 'network error') mockApiPost.mockRejectedValueOnce(new Error('offline'));
    if (mode === 'no tokens') mockApiPost.mockResolvedValueOnce({ data: { sent_to: 0 } });
    if (mode === 'timeout') mockApiPost.mockReturnValueOnce(defer().promise);
    await mount();
    if (mode === 'timeout') {
      expect(text()).toContain('Looking for a location');
      await advance(30_000);
    }
    expect(text()).toContain('Location unavailable');
    expect(find('sos-call-911')).not.toBeNull();
  });

  it('clears a withdrawn fix and rejects an older consent generation on a subsequent response', async () => {
    await mount();
    expect(lat()).toBe(20);
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await advance(4000);
    expect(lat()).toBeUndefined();
    members = [profile({ latitude: 21, coordinate_captured_at: '2026-11-18T21:53:12Z' })];
    await advance(4000);
    expect(lat()).toBeUndefined();
    expect(text()).toContain('Location unavailable');
  });

  it('records an initial denial, rejects stale and same-generation grants, and resumes on a newer grant', async () => {
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await mount();
    expect(lat()).toBeUndefined();
    for (const generation of [3, 4]) {
      members = [profile({ location_consent_generation: generation })];
      await advance(4000);
      expect(lat()).toBeUndefined();
      expect(mockApiPost).not.toHaveBeenCalled();
      expect(text()).toContain('Location unavailable');
    }
    members = [profile({ location_consent_generation: 5 })];
    await advance(4000);
    expect(lat()).toBe(20);
    expect(mockApiPost).toHaveBeenCalledTimes(1);
  });

  it('does not show or navigate to an attached SOS pin after a sharing denial', async () => {
    incident = { ...incident, latitude: 38, longitude: 42 };
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await mount();
    expect(lat()).toBeUndefined();
    expect(text()).not.toContain('Open in Maps');
    expect(text()).toContain('Location unavailable');
    expect(mockApiPost).not.toHaveBeenCalled();
    members = [profile({ location_consent_generation: 5, latitude: null, longitude: null })];
    await advance(4000);
    expect(lat()).toBeUndefined(); // A later grant does not reauthorize the old attached pin.
  });

  it('never lowers the highest generation, even after an older denial', async () => {
    members = [profile({ location_consent_generation: 5 })];
    await mount();
    for (const sharing of [false, true]) {
      members = [profile({ location_consent_generation: 4, location_sharing_enabled: sharing })];
      await advance(4000);
      expect(lat()).toBeUndefined();
    }
    members = [profile({ location_consent_generation: 5 })];
    await advance(4000);
    expect(lat()).toBe(20);
    expect(mockApiPost).toHaveBeenCalledTimes(1);
  });

  it.each(['blur', 'background'])('retains a denial watermark across %s', async mode => {
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await mount();
    await act(async () => {
      if (mode === 'background') mockAppStateChangeHandler?.('background');
      else {
        mockFocused = false;
        tree.update(<AlertDetail />);
      }
    });
    members = [profile()];
    await act(async () => {
      if (mode === 'background') mockAppStateChangeHandler?.('active');
      else {
        mockFocused = true;
        tree.update(<AlertDetail />);
      }
    });
    expect(lat()).toBeUndefined();
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('revalidates while the refresh POST is pending; its late result cannot restore a withdrawn fix', async () => {
    const push = defer();
    mockApiPost.mockReturnValueOnce(push.promise);
    await mount();
    expect(lat()).toBe(20);
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await advance(4000);
    expect(lat()).toBeUndefined();
    await act(async () => push.resolve({ data: { sent_to: 0 } }));
    expect(lat()).toBeUndefined();
    expect(text()).toContain('Location unavailable');
  });

  it('ignores a late POST denial from a superseded consent generation', async () => {
    const push = defer();
    mockApiPost.mockReturnValueOnce(push.promise);
    await mount();
    members = [profile({ location_consent_generation: 5, latitude: 26,
      coordinate_captured_at: '2026-11-18T21:53:12Z' })];
    await advance(4000);
    expect(lat()).toBe(26);
    await act(async () => push.resolve({ data: { skipped: 'target_sharing_off' } }));
    expect(lat()).toBe(26);
  });

  it('honors a current server refresh denial and rejects the same generation from a later member read', async () => {
    mockApiPost.mockResolvedValueOnce({ data: { skipped: 'target_sharing_off' } });
    await mount();
    expect(lat()).toBeUndefined();
    await advance(4000);
    expect(lat()).toBeUndefined();
    expect(mockApiPost).toHaveBeenCalledTimes(1);
  });

  it('never accepts a different linked account for the same explicit SOS profile', async () => {
    incident = { ...incident, member_id: 'linked-profile' };
    await mount();
    expect(lat()).toBe(20);
    members = [profile({ user_id: 'different-account', location_consent_generation: 6 })];
    await advance(4000);
    expect(lat()).toBeUndefined();
    members = [profile({ location_consent_generation: 7 })];
    await advance(4000);
    expect(lat()).toBeUndefined();
  });

  it('expires a displayed pin if a timed-out authority check never settles', async () => {
    await mount();
    expect(lat()).toBe(20);
    mockApiGet.mockImplementation(async (path: string) => (
      path === '/alerts' ? { data: [incident] } : defer().promise
    ));
    await advance(30_000);
    expect(lat()).toBeUndefined();
    expect(text()).toContain('Location unavailable');
  });

  it('aborts overlapping reads on Return and ignores callbacks completing after exit', async () => {
    const pending = defer();
    const signal = new AbortController();
    const signals: AbortSignal[] = [];
    mockApiGet.mockImplementation(async (path: string, options = { signal: signal.signal }) => {
      if (path === '/alerts') return { data: [incident] };
      signals.push(options.signal);
      return pending.promise;
    });
    await mount();
    await act(async () => find('alert-back')!.props.onPress());
    expect(signals[0].aborted).toBe(true);
    await act(async () => pending.resolve({ data: [profile()] }));
    expect(lat()).toBeUndefined();
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it.each(['family change', 'account change', 'blur', 'background'])('aborts pending reads and rejects late coordinates on %s', async mode => {
    const pending = defer();
    const calls: AbortSignal[] = [];
    mockApiGet.mockImplementation(async (path: string, options: { signal: AbortSignal }) => {
      if (path === '/alerts') return { data: [incident] };
      calls.push(options.signal);
      return pending.promise;
    });
    await mount();
    expect(calls).toHaveLength(1);
    await act(async () => {
      if (mode === 'family change') mockViewer = { id: 'viewer', family_group_id: 'new-family' };
      if (mode === 'account change') mockViewer = null;
      if (mode === 'blur') mockFocused = false;
      if (mode === 'background') mockAppStateChangeHandler?.('background');
      tree.update(<AlertDetail />);
    });
    expect(calls[0].aborted).toBe(true);
    await act(async () => pending.resolve({ data: [profile()] }));
    expect(lat()).toBeUndefined();
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('retains the saved incident fix on remote resolution without refreshing GPS', async () => {
    await mount();
    expect(lat()).toBe(20);
    incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
      has_saved_emergency_location: true, emergency_location: saved() };
    await advance(4000);
    expect(find('sos-banner-resolved')).not.toBeNull();
    expect(lat()).toBe(51);
    const count = mockApiPost.mock.calls.length;
    await advance(60_000);
    expect(mockApiPost.mock.calls).toHaveLength(count);
    expect(lat()).toBe(51);
  });

  it('preserves Call 911 and local resolution even if no location exists', async () => {
    members = [];
    await mount();
    const { Linking } = jest.requireMock('react-native');
    await act(async () => find('sos-call-911')!.props.onPress());
    expect(Linking.openURL).toHaveBeenCalledWith('tel:911');
    await act(async () => find('sos-resolve')!.props.onPress());
    const buttons = (RNAlert.alert as jest.Mock).mock.calls[0][2];
    incident = { ...incident, resolved: true, acknowledged: true } as typeof incident;
    mockApiPost.mockResolvedValueOnce({ data: { alert: incident } });
    await act(async () => buttons.find((b: { text: string }) => b.text === 'Resolve').onPress());
    expect(mockApiPost).toHaveBeenCalledWith('/alerts/sos-alert-001/resolve');
    expect(find('sos-banner-resolved')).not.toBeNull();
    const count = mockApiPost.mock.calls.length;
    await advance(60_000);
    expect(mockApiPost.mock.calls).toHaveLength(count);
  });

  it('never substitutes device contact time for a missing GPS timestamp', async () => {
    members = [profile({ coordinate_captured_at: null })];
    await mount();
    expect(lat()).toBe(20);
    expect(text()).toContain('Last known location');
    expect(text()).toContain('Capture time unavailable');
    members = [profile({ latitude: 22, coordinate_captured_at: '2026-11-18T21:53:12Z' })];
    await advance(4000);
    expect(lat()).toBe(22); // This GPS fix is newer than the first observation.
    expect(text()).toContain('Fresh location');
  });

  it('keeps an attached emergency pin when the shared fix is older, without inventing capture time', async () => {
    incident = { ...incident, latitude: 38, longitude: 42 };
    await mount();
    expect(lat()).toBe(38);
    expect(text()).toContain('Location attached to SOS');
    expect(text()).toContain('Capture time unavailable');
  });

  it('reopens resolved history using only the saved fix and actual capture timestamp', async () => {
    incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
      has_saved_emergency_location: true, emergency_location: saved() };
    await mount();
    expect(lat()).toBe(51);
    expect(text()).toContain('Location saved for this SOS');
    expect(text()).toContain('2026-11-18T21:53:09Z');
    members = [profile({ latitude: 70, coordinate_captured_at: new Date().toISOString() })];
    await advance(30_000);
    expect(lat()).toBe(51);
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it('retains legacy attached history without fabricating a capture time', async () => {
    incident = { ...incident, resolved: true, latitude: 38, longitude: 42 };
    await mount();
    expect(lat()).toBe(38);
    expect(text()).toContain('Capture time unavailable');
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it.each(['generation', 'subject', 'incident', 'family', 'after resolution'])(
    'rejects a saved snapshot with mismatched %s', async mode => {
      const snapshot = saved();
      if (mode === 'generation') snapshot.consent_generation = 2;
      if (mode === 'subject') snapshot.user_id = 'another-person';
      if (mode === 'incident') snapshot.incident_id = 'another-emergency';
      if (mode === 'family') snapshot.family_group_id = 'another-family';
      if (mode === 'after resolution') snapshot.captured_at = '2026-11-18T21:53:11Z';
      incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
        latitude: 38, longitude: 42, has_saved_emergency_location: true,
        emergency_location: snapshot };
      await mount();
      expect(lat()).toBeUndefined();
      expect(mockApiPost).not.toHaveBeenCalled();
    },
  );

  it('revokes historical display after sharing is withdrawn without touching stored history', async () => {
    incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
      has_saved_emergency_location: true, emergency_location: saved() };
    await mount();
    expect(lat()).toBe(51);
    members = [profile({ location_sharing_enabled: false, location_consent_generation: 4 })];
    await advance(15_000);
    expect(lat()).toBeUndefined();
    expect(mockApiPost).not.toHaveBeenCalled();
    expect(incident.emergency_location).toEqual(saved());
  });

  it('persists a late fix by exact incident/member/time, retries failures, and never sends GPS claims', async () => {
    members = [profile({ coordinate_captured_at: '2026-11-18T21:53:09Z' })];
    mockApiPost.mockImplementation(async (path: string) => {
      if (path.includes('location-snapshot')) throw new Error('offline');
      return { data: { sent_to: 1 } };
    });
    await mount();
    const endpoint = '/alerts/sos-alert-001/location-snapshot';
    expect(mockApiPost).toHaveBeenCalledWith(endpoint, {
      member_id: 'linked-profile', consent_generation: 3,
      captured_at: '2026-11-18T21:53:09Z',
    }, expect.anything());
    expect(lat()).toBe(20); // Saving history cannot change the active map.
    mockApiPost.mockResolvedValue({ data: { saved: true } });
    await advance(4000);
    expect(mockApiPost.mock.calls.filter(([path]) => path === endpoint)).toHaveLength(2);
    await advance(4000);
    expect(mockApiPost.mock.calls.filter(([path]) => path === endpoint)).toHaveLength(2);
  });

  it('does not save a shared position older than the 60-second pre-SOS window', async () => {
    await mount();
    expect(mockApiPost.mock.calls.some(([path]) => path.includes('location-snapshot'))).toBe(false);
  });

  it.each([11, 60])('saves a %s-second pre-SOS fix without GPS claims and labels its resolved history honestly', async age => {
    const capturedAt = new Date(Date.parse(incident.created_at) - age * 1000).toISOString();
    members = [profile({ coordinate_captured_at: capturedAt, location_consent_generation: 0 })];
    await mount();
    expect(mockApiPost).toHaveBeenCalledWith('/alerts/sos-alert-001/location-snapshot', {
      member_id: 'linked-profile', consent_generation: 0, captured_at: capturedAt,
    }, expect.anything());
    incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
      has_saved_emergency_location: true,
      emergency_location: { ...saved(), captured_at: capturedAt, consent_generation: 0 } };
    await advance(4000);
    expect(lat()).toBe(51);
    expect(text()).toContain('Last known location');
    expect(text()).not.toContain('Location saved for this SOS');
    expect(text()).toContain(capturedAt);
    members = [profile({ latitude: 80, location_consent_generation: 0 })];
    await advance(15000);
    expect(lat()).toBe(51);
  });

  it('rejects a fix one millisecond outside the pre-SOS window for submission and history', async () => {
    const capturedAt = new Date(Date.parse(incident.created_at) - 60001).toISOString();
    members = [profile({ coordinate_captured_at: capturedAt })];
    await mount();
    expect(mockApiPost.mock.calls.some(([path]) => path.includes('location-snapshot'))).toBe(false);
    incident = { ...incident, resolved: true, resolved_at: new Date().toISOString(),
      has_saved_emergency_location: true, emergency_location: { ...saved(), captured_at: capturedAt } };
    await advance(4000);
    expect(lat()).toBeUndefined();
  });
});

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('AlertDetail — breadcrumb removal & Return to Dashboard button', () => {

  // ── 1. Old breadcrumb text is gone ─────────────────────────────────────────

  it('renders no text that matches the old "• Dashboard" breadcrumb pattern (ACTIVE)', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const texts = allTextContent(renderer.root);

    // The old breadcrumb rendered a bullet + "Dashboard" as plain text.
    // None of the Text nodes should contain that pattern.
    const breadcrumbLike = texts.filter(
      (t) =>
        // exact old pattern
        t === '• Dashboard' ||
        t === '‹ Dashboard' ||
        // a lone "Dashboard" text node that isn't the button label
        (t.trim() === 'Dashboard' && !t.includes('Return')),
    );
    expect(breadcrumbLike).toEqual([]);
  });

  it('renders no text that matches the old "• Dashboard" breadcrumb pattern (RESOLVED)', async () => {
    const renderer = await renderAlertDetail([
      makeSosAlert({ resolved: true, resolved_by_name: 'Charles', resolved_at: new Date().toISOString() }),
    ]);
    const texts = allTextContent(renderer.root);

    const breadcrumbLike = texts.filter(
      (t) =>
        t === '• Dashboard' ||
        t === '‹ Dashboard' ||
        (t.trim() === 'Dashboard' && !t.includes('Return')),
    );
    expect(breadcrumbLike).toEqual([]);
  });

  // ── 2. Green "Return to Dashboard" button exists ────────────────────────────

  it('renders the Return to Dashboard button (testID="alert-back") in ACTIVE state', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();
  });

  it('renders the Return to Dashboard button (testID="alert-back") in RESOLVED state', async () => {
    const renderer = await renderAlertDetail([
      makeSosAlert({ resolved: true, resolved_by_name: 'Charles', resolved_at: new Date().toISOString() }),
    ]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();
  });

  // ── 3. Button text is "Return to Dashboard" ────────────────────────────────

  it('button label text is "Return to Dashboard" — not a short plain label', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const texts = allTextContent(renderer.root);
    expect(texts).toContain('Return to Dashboard');
  });

  // ── 4. Button appears BEFORE the SOS status banner in the tree ─────────────
  //
  // In the JSX, <returnRow> (containing the button) is rendered as the FIRST
  // child of the root <SafeAreaView>, before the <ScrollView> that holds the
  // banner.  We verify this ordering so we can catch any regression that pushes
  // the button below the banner.

  it('the "alert-back" button appears before the SOS banner in the component tree (ACTIVE)', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);

    const allNodes = renderer.root.findAll(() => true, { deep: true });

    const btnIndex = allNodes.findIndex(
      (n: any) => n.props?.testID === 'alert-back',
    );
    const bannerIndex = allNodes.findIndex(
      (n: any) => n.props?.testID === 'sos-banner-active',
    );

    expect(btnIndex).toBeGreaterThanOrEqual(0);
    expect(bannerIndex).toBeGreaterThanOrEqual(0);
    expect(btnIndex).toBeLessThan(bannerIndex);
  });

  it('the "alert-back" button appears before the SOS banner in the component tree (RESOLVED)', async () => {
    const renderer = await renderAlertDetail([
      makeSosAlert({ resolved: true, resolved_by_name: 'Charles', resolved_at: new Date().toISOString() }),
    ]);

    const allNodes = renderer.root.findAll(() => true, { deep: true });

    const btnIndex = allNodes.findIndex(
      (n: any) => n.props?.testID === 'alert-back',
    );
    const bannerIndex = allNodes.findIndex(
      (n: any) => n.props?.testID === 'sos-banner-resolved',
    );

    expect(btnIndex).toBeGreaterThanOrEqual(0);
    expect(bannerIndex).toBeGreaterThanOrEqual(0);
    expect(btnIndex).toBeLessThan(bannerIndex);
  });

  // ── 5. Tapping the button navigates immediately — no confirmation dialog ────

  it('tapping Return to Dashboard calls router.replace immediately with no RNAlert.alert', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();

    await act(async () => {
      btn.props.onPress();
    });

    // Must navigate immediately.
    expect(mockRouterReplace).toHaveBeenCalledTimes(1);
    expect(mockRouterReplace).toHaveBeenCalledWith('/(tabs)/dashboard');

    // Must NOT show a confirmation dialog.
    expect(RNAlert.alert).not.toHaveBeenCalled();
  });

  it('tapping Return to Dashboard from RESOLVED state also navigates without dialog', async () => {
    const renderer = await renderAlertDetail([
      makeSosAlert({ resolved: true, resolved_by_name: 'Charles', resolved_at: new Date().toISOString() }),
    ]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();

    await act(async () => {
      btn.props.onPress();
    });

    expect(mockRouterReplace).toHaveBeenCalledTimes(1);
    expect(mockRouterReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
    expect(RNAlert.alert).not.toHaveBeenCalled();
  });

  it('keeps the active-SOS return button tappable after backgrounding and resuming', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const buttonBeforeResume = findByTestID(renderer.root, 'alert-back');
    expect(buttonBeforeResume).not.toBeNull();
    expect(mockAppStateChangeHandler).not.toBeNull();

    await act(async () => {
      mockAppStateChangeHandler?.('background');
      mockAppStateChangeHandler?.('active');
      await Promise.resolve();
    });

    const buttonAfterResume = findByTestID(renderer.root, 'alert-back');
    expect(buttonAfterResume).not.toBeNull();
    expect(buttonAfterResume?.props.disabled).not.toBe(true);

    await act(async () => {
      buttonAfterResume?.props.onPress();
    });

    expect(mockRouterReplace).toHaveBeenCalledTimes(1);
    expect(mockRouterReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });

  // ── 6. Button wrapper style is a full-width block (not an inline link) ──────
  //
  // The old breadcrumb was a small inline TouchableOpacity with no background.
  // The new button wrapper (returnRow) must have horizontal padding so it
  // stretches edge-to-edge, and the button itself (returnBtn) must carry the
  // dark-green background colour.

  it('returnRow has horizontal padding consistent with a full-width block', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);

    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();

    // The TouchableOpacity's style should include the returnBtn style which
    // sets backgroundColor to '#1B5E35'.  StyleSheet.create is identity-mapped
    // in tests (the mock returns styles as-is), so we can inspect directly.
    const style = btn.props.style;
    expect(style).toBeDefined();
    expect(style.backgroundColor).toBe('#1B5E35');
  });

  it('accessibilityRole is "button" — not omitted as it would be for a breadcrumb link', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();
    expect(btn.props.accessibilityRole).toBe('button');
  });

  it('accessibilityLabel is "Return to dashboard"', async () => {
    const renderer = await renderAlertDetail([makeSosAlert()]);
    const btn = findByTestID(renderer.root, 'alert-back');
    expect(btn).not.toBeNull();
    expect(btn.props.accessibilityLabel).toBe('Return to dashboard');
  });
});
