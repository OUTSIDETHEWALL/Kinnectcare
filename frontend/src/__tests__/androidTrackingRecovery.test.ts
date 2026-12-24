/* eslint-disable @typescript-eslint/no-require-imports */
describe('owned Android cold tracking recovery', () => {
  let store: Map<string, string>;
  let sdk: any;
  let recovery: typeof import('../androidTrackingRecovery');
  let token: string | null;
  let permissions: { foreground: string; background: string; notifications: string };
  let user: any;
  let members: any[];
  let sharing: boolean;
  let enabled: boolean;
  const originalFetch = global.fetch;
  const originalBase = process.env.EXPO_PUBLIC_BACKEND_URL;
  const config = {
    ownerUserId: 'owner-a', memberId: 'member-a', backendBaseUrl: 'https://example.test',
  };
  beforeEach(async () => {
    jest.resetModules();
    jest.doMock('expo', () => ({ requireOptionalNativeModule: () => ({
      ...require('../__mocks__/trackingNative').trackingNative,
      headlessTaskCurrent: (execution: string) => execution === 'native-active',
      headlessTaskEnd: jest.fn(),
    }) }));
    store = new Map();
    token = 'current-app-session';
    permissions = { foreground: 'granted', background: 'granted', notifications: 'denied' };
    user = { id: 'owner-a' };
    members = [{ id: 'member-a', user_id: 'owner-a' }];
    sharing = true;
    enabled = false;
    process.env.EXPO_PUBLIC_BACKEND_URL = config.backendBaseUrl;
    jest.doMock('@react-native-async-storage/async-storage', () => ({
      getItem: jest.fn(async key => store.get(key) ?? null),
      setItem: jest.fn(async (key, value) => { store.set(key, value); }),
      removeItem: jest.fn(async key => { store.delete(key); }),
    }));
    jest.doMock('../permissionCoordinator', () => ({
      readPermissionSnapshot: jest.fn(async () => ({ ...permissions })),
      serializePermissionOperation: (operation: () => Promise<unknown>) => operation(),
    }));
    jest.doMock('../api', () => ({
      getCurrentToken: jest.fn(async () => token),
      api: { get: jest.fn(async path => ({ data: path === '/auth/me' ? user
        : path === '/members' ? members : { location_sharing_enabled: sharing } })),
        patch: jest.fn(async () => ({ status: 200 })),
      },
    }));
    jest.doMock('../backgroundLocationDisclosure', () => ({
      BACKGROUND_LOCATION_DISCLOSURE_TEXT: 'Kinnship background location disclosure',
    }));
    global.fetch = jest.fn(async (url, options) => ({
      ok: true,
      json: async () => String(url).endsWith('/auth/me') ? user
        : String(url).endsWith('/members') ? members
          : options?.method === 'PUT' ? (() => {
              const p = JSON.parse(options.body);
              return { latitude: p.latitude, longitude: p.longitude, coordinate_captured_at: p.timestamp,
                location_write_accepted: true, location_write_rejection_reason: null };
            })() : { location_sharing_enabled: sharing },
    })) as any;
    sdk = {
      getState: jest.fn(async () => ({
        enabled, url: 'https://example.test/api/members/member-a/location',
        authorization: { accessToken: token },
        stopOnTerminate: false, startOnBoot: true, enableHeadless: true,
      })),
      setConfig: jest.fn(async () => {}),
      start: jest.fn(async () => { enabled = true; return { enabled }; }),
      stop: jest.fn(async () => { enabled = false; }),
      registerHeadlessTask: jest.fn(),
      getCurrentPosition: jest.fn(async () => ({
        timestamp: new Date().toISOString(), coords: { latitude: 35, longitude: -114, accuracy: 10 },
      })),
      ready: jest.fn(async () => ({ enabled })),
    };
    for (const name of ['onLocation', 'onMotionChange', 'onProviderChange', 'onHttp', 'onHeartbeat', 'onActivityChange', 'onEnabledChange']) {
      sdk[name] = jest.fn(() => ({ remove: jest.fn() }));
    }
    jest.doMock('react-native', () => ({
      Platform: { OS: 'android' }, AppState: {
        currentState: 'background', addEventListener: jest.fn(() => ({ remove: jest.fn() })),
      },
    }));
    jest.doMock('react-native-background-geolocation', () => ({ default: sdk }));
    recovery = require('../androidTrackingRecovery');
    await recovery.authorizeTrackingIntent(config, recovery.trackingIntentEpoch(), () => true);
  });
  afterEach(() => {
    global.fetch = originalFetch;
    if (originalBase === undefined) delete process.env.EXPO_PUBLIC_BACKEND_URL;
    else process.env.EXPO_PUBLIC_BACKEND_URL = originalBase;
  });
  const run = (current = () => true) =>
    recovery.recoverUnexpectedlyDisabledTracking(sdk, current);

  it('shares only initial reads through 30 recovery consumers and keeps second checks independent', async () => {
    enabled = true;
    const independentTransport = global.fetch;
    const waiting: { url: string; resolve: (response: any) => void }[] = [];
    global.fetch = jest.fn((url: string) => new Promise(resolve => {
      waiting.push({ url: String(url), resolve });
    })) as any;
    const settle = () => {
      waiting.splice(0).forEach(({ url, resolve }) => resolve({
        ok: true, status: 200,
        json: async () => url.endsWith('/auth/me') ? user
          : url.endsWith('/members') ? members : { location_sharing_enabled: true },
      }));
    };
    const flush = async () => { for (let i = 0; i < 300; i++) await Promise.resolve(); };
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    const current = Array.from({ length: 30 }, () => true);
    const pending = current.map((_, i) => engine.recoverFromIndependentWake('sdk-terminate', () => current[i]));
    await flush();
    expect(global.fetch).toHaveBeenCalledTimes(3); // One pending initial triplet.
    settle(); await flush();
    expect(global.fetch).toHaveBeenCalledTimes(93); // Three initial + 90 independent second reads.
    current[0] = false;
    settle();
    // Later FIFO validation is untouched. Let it use the normal transport;
    // its existing verified-owner behavior is outside this pending-read change.
    (global.fetch as jest.Mock).mockImplementation(independentTransport);
    const results = await Promise.all(pending);
    expect(results[0]).toBe('obsolete_owner');
    expect(results.slice(1).every(value => value === 'already_enabled')).toBe(true);
    expect(global.fetch).toHaveBeenCalledTimes(96); // Plus three existing FIFO reads.
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it.each(['live', 'headless'])('uses actual SDK state, not activity classification, in the %s path', async path => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    const native = require('../__mocks__/trackingNative').trackingNative;
    const movement = jest.spyOn(native, 'trackingMovement');
    if (path === 'live') {
      expect(await engine.start({ ...config, jwt: token! })).toBe('background-ready');
    }
    const emit = async (name: string, params: any) => {
      if (path === 'headless') {
        await sdk.registerHeadlessTask.mock.calls[0][0]({ name, params, kcTaskLifetime: 'native-active' });
      } else {
        const listener = name === 'motionchange' ? sdk.onMotionChange : sdk.onActivityChange;
        await listener.mock.calls[0][0](params);
      }
    };
    // Exclude existing GPS/server publication: exercise the event contract only.
    sdk.getCurrentPosition.mockRejectedValue(new Error('test: no acquired position'));
    await emit('motionchange', { isMoving: true });
    expect(movement).toHaveBeenLastCalledWith('owner-a:member-a', expect.any(Number), true);
    const calls = movement.mock.calls.length;
    for (const activity of ['still', 'walking', 'unknown', 'in_vehicle']) {
      await emit('activitychange', { activity, confidence: 100 });
    }
    // Neither a synthetic field on activitychange nor missing/invalid SDK state
    // may manufacture a state transition, even at high activity confidence.
    await emit('activitychange', { activity: 'still', confidence: 100, isMoving: false });
    await emit('motionchange', {});
    await emit('motionchange', { isMoving: 'false' });
    expect(movement).toHaveBeenCalledTimes(calls);
    await emit('motionchange', { isMoving: false });
    expect(movement).toHaveBeenLastCalledWith('owner-a:member-a', expect.any(Number), false);
    expect(movement).toHaveBeenCalledTimes(calls + 1);
    if (path === 'headless') {
      await sdk.registerHeadlessTask.mock.calls[0][0]({
        name: 'motionchange', params: { isMoving: true }, kcTaskLifetime: 'obsolete',
      });
      expect(movement).toHaveBeenCalledTimes(calls + 1);
    }
    await recovery.revokeTrackingIntent('consent');
    await emit('motionchange', { isMoving: true });
    expect(movement).toHaveBeenCalledTimes(calls + 1);
    movement.mockRestore();
  });

  function seedLegacy() {
    store.delete(recovery.TRACKING_INTENT_KEY);
    store.set('kc_my_user_id_v1', 'owner-a');
    store.set('kc_my_member_id_v1', 'member-a');
    store.set('@kinnship/bg_location_member_id_v1', 'member-a');
    store.set('@kinnship/background_location_disclosure_shown_v1', 'true');
  }

  it.each(['boot', 'terminate'])('restarts from the real %s headless handler without mounting UI', async name => {
    require('../locationEngine');
    const handler = sdk.registerHeadlessTask.mock.calls[0][0];
    await handler({ name, kcTaskLifetime: 'native-active' });
    expect(sdk.start).toHaveBeenCalledTimes(1);
    await handler({ name, kcTaskLifetime: 'native-active' });
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.getCurrentPosition).not.toHaveBeenCalled();
  });

  it('serialized sign-out stops a late independent start and prevents another wake', async () => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    let finish!: (value: { enabled: boolean }) => void;
    sdk.start.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const pending = engine.recoverFromIndependentWake('workmanager');
    for (let i = 0; i < 2000 && !sdk.start.mock.calls.length; i++) await Promise.resolve();
    expect(sdk.start).toHaveBeenCalled();
    const stopped = engine.stop();
    enabled = true;
    finish({ enabled: true });
    expect(await pending).toBe('failed');
    await stopped;
    expect(enabled).toBe(false);
    expect(await engine.recoverFromIndependentWake('boot')).toBe('tracking_revoked');
  });

  it.each([[false, false], [true, false], [false, true], [true, true]])(
    'actual independent battery wake recovers safely (permission denial=%s, legacy=%s)', async (denied, legacy) => {
    if (legacy) seedLegacy();
    let handler!: (id: string) => Promise<void>;
    const finish = jest.fn();
    jest.doMock('react-native-background-fetch', () => ({ default: {
      NETWORK_TYPE_ANY: 0, registerHeadlessTask: jest.fn(), finish,
      configure: jest.fn(async (_options, callback) => { handler = callback; return 2; }),
    } }));
    jest.doMock('expo-battery', () => ({
      BatteryState: { CHARGING: 2, FULL: 5 },
      getBatteryLevelAsync: jest.fn(async () => 0.8),
      getBatteryStateAsync: jest.fn(async () => 2),
    }));
    if (denied) permissions.background = 'denied';
    const battery = require('../batteryTask') as typeof import('../batteryTask');
    await battery.configureBatteryTask();
    await handler('independent-wake');
    expect(sdk.start).toHaveBeenCalledTimes(denied ? 0 : 1);
    expect(sdk.getCurrentPosition).toHaveBeenCalledTimes(denied ? 0 : 1);
    expect(finish).toHaveBeenCalledTimes(1);
    const log = JSON.parse(store.get('@kinnship/battery_task_log_v1') || '[]');
    expect(log.some((entry: any) => entry.event === 'background_battery_ok')).toBe(true);
    expect(log.some((entry: any) => entry.event === 'background_location_persisted')).toBe(!denied);
  });

  it.each([
    ['rejects', false], ['never resolves', false], ['rejects', true], ['never resolves', true],
  ])('enforces durable revocation before permission query %s (legacy flag=%s)', async (behavior, legacy) => {
    enabled = true;
    if (legacy) {
      store.delete(recovery.TRACKING_INTENT_KEY);
      store.set('@kinnship/location_sharing_off_v1', '1');
    } else await recovery.revokeTrackingIntent('consent');
    token = null; // Optional battery authorization is not needed.
    const permissionsApi = require('../permissionCoordinator');
    permissionsApi.readPermissionSnapshot.mockImplementation(() => behavior === 'rejects'
      ? Promise.reject(new Error('permission bridge unavailable'))
      : new Promise(() => {}));
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    for (const wake of ['workmanager', 'boot', 'silent-refresh-push']) {
      expect(await engine.recoverFromIndependentWake(wake)).toBe('tracking_revoked');
      expect(enabled).toBe(false);
    }
    expect(permissionsApi.readPermissionSnapshot).not.toHaveBeenCalled();
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it('migrates an authorized disabled legacy phone without UI and retains intent across process recreation', async () => {
    seedLegacy();
    store.delete('@kinnship/bg_location_member_id_v1'); // Normal Transistor-exclusive installation.
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    expect(await engine.recoverFromIndependentWake('workmanager')).toBe('restarted');
    const intent = JSON.parse(store.get(recovery.TRACKING_INTENT_KEY)!);
    expect(intent).toMatchObject(config);
    expect(enabled).toBe(true);
    expect(sdk.start).toHaveBeenCalledTimes(1);
    jest.resetModules();
    recovery = require('../androidTrackingRecovery');
    expect(await require('../locationEngine').recoverFromIndependentWake('boot')).toBe('already_enabled');
    expect(sdk.start).toHaveBeenCalledTimes(1);
  });

  it.each([
    'missing user', 'conflicting member', 'missing disclosure', 'local opt-out',
    'native background policy', 'substituted backend', 'wrong owner', 'missing session',
    'server opt-out', 'permission revoked', 'durable revocation', 'malformed intent',
  ])('does not migrate ambiguous/revoked legacy state: %s', async reason => {
    seedLegacy();
    if (reason === 'missing user') store.delete('kc_my_user_id_v1');
    if (reason === 'conflicting member') store.set('@kinnship/bg_location_member_id_v1', 'member-b');
    if (reason === 'missing disclosure') store.delete('@kinnship/background_location_disclosure_shown_v1');
    if (reason === 'local opt-out') store.set('@kinnship/location_sharing_off_v1', '1');
    if (reason === 'native background policy') sdk.getState.mockResolvedValue({
      enabled, url: 'https://example.test/api/members/member-a/location', stopOnTerminate: true,
    });
    if (reason === 'substituted backend') process.env.EXPO_PUBLIC_BACKEND_URL = 'https://other.test';
    if (reason === 'wrong owner') user = { id: 'owner-b' };
    if (reason === 'missing session') token = null;
    if (reason === 'server opt-out') sharing = false;
    if (reason === 'permission revoked') permissions.background = 'denied';
    if (reason === 'durable revocation') await recovery.revokeTrackingIntent('consent');
    if (reason === 'malformed intent') store.set(recovery.TRACKING_INTENT_KEY, '{invalid');
    expect(await recovery.migrateLegacyTrackingIntent(sdk, () => true)).toBe(false);
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.setConfig).not.toHaveBeenCalled();
  });

  it.each(['revocation', 'token replacement', 'member replacement'])(
    'legacy migration rejects authorization changed during server lookup: %s', async change => {
      seedLegacy();
      const original = global.fetch;
      global.fetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const result = await original(input, init);
        if (String(input).endsWith('/auth/me')) {
          if (change === 'revocation') await recovery.revokeTrackingIntent('consent');
          if (change === 'token replacement') token = 'different-session';
          if (change === 'member replacement') store.set('kc_my_member_id_v1', 'member-b');
        }
        return result;
      }) as any;
      expect(await recovery.migrateLegacyTrackingIntent(sdk, () => true)).toBe(false);
      expect(sdk.start).not.toHaveBeenCalled();
    },
  );

  function coldNotificationTask() {
    let handler!: (event: { data: unknown; error?: unknown }) => Promise<void>;
    jest.doMock('expo-task-manager', () => ({
      isTaskDefined: () => false,
      defineTask: jest.fn((_name, callback) => { handler = callback; }),
    }));
    jest.doMock('expo-notifications', () => ({
      setNotificationHandler: jest.fn(), registerTaskAsync: jest.fn(async () => {}),
      dismissNotificationAsync: jest.fn(async () => {}),
    }));
    jest.doMock('expo-device', () => ({ isDevice: true }));
    jest.doMock('expo-constants', () => ({ expoConfig: {} }));
    require('../api').migrateTokenForBackgroundActions = jest.fn(async () => {});
    jest.doMock('expo-battery', () => ({
      BatteryState: { CHARGING: 2, FULL: 5 },
      getBatteryLevelAsync: jest.fn(async () => 0.8),
      getBatteryStateAsync: jest.fn(async () => 2),
    }));
    require('../push');
    return handler;
  }

  const silentPayload = (id = 'recovery-request') => ({
    notification: null,
    data: { dataString: JSON.stringify({
      type: 'request_location_refresh', _requestId: id, member_id: 'untrusted-payload-member',
    }) },
  });

  it('real cold notification task migrates/restarts a disabled legacy SDK and persists GPS without UI', async () => {
    seedLegacy();
    await coldNotificationTask()({ data: silentPayload() });
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.getCurrentPosition).toHaveBeenCalledWith(expect.objectContaining({
      persist: false, extras: expect.objectContaining({ source: 'silent-refresh-push' }),
    }));
    expect(sdk.setConfig).toHaveBeenCalledWith(expect.objectContaining({
      url: 'https://example.test/api/members/member-a/location',
    }));
    expect(sdk.onLocation).toHaveBeenCalledTimes(1);
    expect(global.fetch).toHaveBeenCalledWith(
      'https://example.test/api/members/member-a/battery',
      expect.objectContaining({ method: 'PATCH', headers: expect.objectContaining({
        Authorization: 'Bearer current-app-session',
      }) }),
    );
  });

  it.each(['revoked', 'no session', 'wrong owner', 'permission', 'consent', 'ambiguous legacy'])(
    'cold silent push cannot bypass %s', async reason => {
      if (reason === 'revoked') await recovery.revokeTrackingIntent('consent');
      if (reason === 'no session') token = null;
      if (reason === 'wrong owner') members[0].user_id = 'owner-b';
      if (reason === 'permission') permissions.background = 'denied';
      if (reason === 'consent') sharing = false;
      if (reason === 'ambiguous legacy') store.delete(recovery.TRACKING_INTENT_KEY);
      await coldNotificationTask()({ data: silentPayload() });
      expect(sdk.start).not.toHaveBeenCalled();
      expect(sdk.getCurrentPosition).not.toHaveBeenCalled();
    },
  );

  it('cold and foreground duplicate deliveries share one native start/GPS acquisition, including a module reload', async () => {
    const task = coldNotificationTask();
    const push = require('../locationRecoveryPush');
    await Promise.all([
      task({ data: silentPayload() }),
      push.handleSilentLocationRecoveryPush({
        request: { content: { data: { type: 'request_location_refresh', _requestId: 'recovery-request' } } },
      }),
    ]);
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.getCurrentPosition).toHaveBeenCalledTimes(1);
    jest.resetModules();
    await coldNotificationTask()({ data: silentPayload() });
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.getCurrentPosition).toHaveBeenCalledTimes(1);
    expect(sdk.onLocation).toHaveBeenCalledTimes(2);
  });

  it('duplicate silent push still enforces later durable revocation', async () => {
    const task = coldNotificationTask();
    await task({ data: silentPayload() });
    await recovery.revokeTrackingIntent('consent');
    await task({ data: silentPayload() });
    expect(enabled).toBe(false);
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.getCurrentPosition).toHaveBeenCalledTimes(1);
  });

  it('a lost/late cold push GPS callback cannot prevent shutdown or resurrect tracking', async () => {
    let finish!: (value: unknown) => void;
    sdk.getCurrentPosition.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const pending = coldNotificationTask()({ data: silentPayload() });
    await untilCalled(sdk.getCurrentPosition);
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    await engine.stop('consent');
    expect(enabled).toBe(false);
    enabled = true;
    finish({ timestamp: new Date().toISOString() });
    await expect(pending).rejects.toThrow(/authorization_obsolete|operation_obsolete/);
    // A non-persisting one-shot completion is discarded, not another SDK stop.
    // The genuine revocation already issued shutdown above.
    expect(sdk.stop).toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });

  it('recovers from an independent authenticated wake with no heartbeat', async () => {
    expect(await run()).toBe('restarted');
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.setConfig).toHaveBeenCalledWith(expect.objectContaining({
      url: 'https://example.test/api/members/member-a/location',
      authorization: { strategy: 'JWT', accessToken: token },
    }));
    expect(global.fetch).toHaveBeenCalledWith('https://example.test/api/me/preferences',
      expect.objectContaining({ headers: { Authorization: `Bearer ${token}` } }));
  });
  it('retains intent after module/process recreation and boot', async () => {
    jest.resetModules();
    recovery = require('../androidTrackingRecovery');
    expect(await run()).toBe('restarted');
  });
  it('is idempotent: repeated successful wakes do not start or register again', async () => {
    await run();
    expect(await run()).toBe('already_enabled');
    expect(sdk.start).toHaveBeenCalledTimes(1);
  });
  it.each(['foreground', 'background'])('does not restart with %s permission denied', async key => {
    permissions[key as 'foreground' | 'background'] = 'denied';
    expect(await run()).toBe('permission_denied');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });
  it('notification denial alone does not deny valid location recovery', async () => {
    expect(await run()).toBe('restarted');
  });
  it('does not use an SDK-cached token after app sign-out', async () => {
    token = null;
    expect(await run()).toBe('no_session');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
  });
  it.each(['wrong session', 'wrong member', 'removed member'])('rejects %s ownership', async reason => {
    if (reason === 'wrong session') user = { id: 'owner-b' };
    if (reason === 'wrong member') members[0].user_id = 'owner-b';
    if (reason === 'removed member') members = [];
    expect(await run()).toBe('invalid_owner');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });
  it('revoked intent cannot be recovered even if the native config remains', async () => {
    await recovery.revokeTrackingIntent();
    expect(await run()).toBe('tracking_revoked');
    expect(sdk.start).not.toHaveBeenCalled();
  });
  it('does not authorize a cancelled foreground owner', async () => {
    await recovery.revokeTrackingIntent();
    await recovery.authorizeTrackingIntent(config, recovery.trackingIntentEpoch(), () => false);
    expect(await run()).toBe('tracking_revoked');
  });
  it('does not authorize a start whose intent epoch predates sign-out', async () => {
    const epoch = recovery.trackingIntentEpoch();
    await recovery.revokeTrackingIntent();
    await recovery.authorizeTrackingIntent(config, epoch, () => true);
    expect(await run()).toBe('tracking_revoked');
  });
  it('honors a wake timeout/cancellation before starting', async () => {
    let current = true;
    sdk.setConfig.mockImplementation(async () => { current = false; });
    expect(await run(() => current)).toBe('obsolete_owner');
    expect(sdk.start).not.toHaveBeenCalled();
  });
  it('stops a late native start when sign-out occurs while it is pending', async () => {
    sdk.start.mockImplementation(async () => {
      await recovery.revokeTrackingIntent();
      token = null;
      enabled = true;
      return { enabled };
    });
    expect(await run()).toBe('late_start_stopped');
    expect(sdk.stop).toHaveBeenCalledTimes(1);
    expect(enabled).toBe(false);
  });
  it('stops a late start after permission revocation', async () => {
    sdk.start.mockImplementation(async () => {
      permissions.background = 'denied';
      return { enabled: true };
    });
    expect(await run()).toBe('late_start_stopped');
    expect(sdk.stop).toHaveBeenCalledTimes(1);
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });
  it('does not restart if permission changes during native configuration', async () => {
    sdk.setConfig.mockImplementation(async () => { permissions.background = 'denied'; });
    expect(await run()).toBe('permission_denied');
    expect(sdk.start).not.toHaveBeenCalled();
  });
  it('does not restart a new/obsolete token after ownership lookup', async () => {
    sdk.setConfig.mockImplementation(async () => { token = 'replacement-session'; });
    expect(await run()).toBe('obsolete_owner');
    expect(sdk.start).not.toHaveBeenCalled();
  });
  it.each(['local', 'server'])('honors %s location-sharing opt-out', async source => {
    if (source === 'local') store.set('@kinnship/location_sharing_off_v1', '1');
    else sharing = false;
    expect(await run()).toBe(source === 'local' ? 'tracking_revoked' : 'sharing_disabled');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.stop).toHaveBeenCalled();
  });
  const fiftyMinutesAgo = () => {
    members[0] = { ...members[0], coordinate_captured_at: new Date(Date.now() - 50 * 60_000).toISOString() } as any;
  };
  const repairWhen = (allowed: boolean) => recovery.recoverUnexpectedlyDisabledTracking(
    sdk, () => true, undefined, undefined, undefined, async () => allowed);

  it('restarts an "enabled" tracker with no accepted fix, once, when Android allows it', async () => {
    enabled = true;
    fiftyMinutesAgo();
    expect(await repairWhen(false)).toBe('already_enabled');
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(await repairWhen(true)).toBe('restarted');
    expect(await repairWhen(true)).toBe('already_enabled');
    expect(sdk.stop).toHaveBeenCalledTimes(1);
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(sdk.stop.mock.invocationCallOrder[0]).toBeLessThan(sdk.start.mock.invocationCallOrder[0]);
  });

  it('leaves an "enabled" tracker alone while its fix is recent', async () => {
    enabled = true;
    members[0] = { ...members[0], coordinate_captured_at: new Date(Date.now() - 10 * 60_000).toISOString() } as any;
    expect(await repairWhen(true)).toBe('already_enabled');
    expect(sdk.stop).not.toHaveBeenCalled();
  });

  it('caps repeated failed starts without a retry loop', async () => {
    sdk.start.mockResolvedValue({ enabled: false });
    expect(await run()).toBe('start_not_enabled');
    expect(await run()).toBe('cooldown');
    expect(sdk.start).toHaveBeenCalledTimes(1);
    expect(global.fetch).toHaveBeenCalledTimes(6);
  });

  it('a cold wake in the failed-start cooldown still validates and authorizes battery', async () => {
    sdk.start.mockResolvedValue({ enabled: false });
    expect(await run()).toBe('start_not_enabled');
    jest.resetModules();
    recovery = require('../androidTrackingRecovery');
    const receipt = jest.fn();
    expect(await recovery.recoverUnexpectedlyDisabledTracking(sdk, () => true, receipt)).toBe('cooldown');
    expect(receipt).toHaveBeenCalledTimes(1);
    expect(await receipt.mock.calls[0][0].isCurrent()).toBe(true);
    expect(sdk.start).toHaveBeenCalledTimes(1);
  });
  it('fails closed when the server cannot verify ownership', async () => {
    enabled = true;
    (global.fetch as jest.Mock).mockResolvedValue({ ok: false, status: 401 });
    await expect(run()).rejects.toThrow('session_rejected');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.stop).toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });
  it('does not send session credentials to a substituted backend', async () => {
    process.env.EXPO_PUBLIC_BACKEND_URL = 'https://other.test';
    expect(await run()).toBe('invalid_backend');
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it.each(['member removed', 'server opt-out'])('stops an already-enabled engine after %s', async reason => {
    enabled = true;
    if (reason === 'member removed') members = [];
    else sharing = false;
    expect(await run()).toBe(reason === 'member removed' ? 'invalid_owner' : 'sharing_disabled');
    expect(sdk.stop).toHaveBeenCalled();
    expect(enabled).toBe(false);
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it('does not issue a battery authorization receipt to a signed-out or wrong owner', async () => {
    const proof = jest.fn();
    token = null;
    expect(await recovery.recoverUnexpectedlyDisabledTracking(sdk, () => true, proof)).toBe('no_session');
    expect(proof).not.toHaveBeenCalled();
    token = 'wrong-session';
    user = { id: 'owner-b' };
    expect(await recovery.recoverUnexpectedlyDisabledTracking(sdk, () => true, proof)).toBe('invalid_owner');
    expect(proof).not.toHaveBeenCalled();
  });

  it('a verified battery receipt becomes invalid synchronously on sign-out', async () => {
    let proof!: import('../androidTrackingRecovery').AuthorizedBatteryTransport;
    await recovery.recoverUnexpectedlyDisabledTracking(sdk, () => true, value => { proof = value; });
    expect(await proof.isCurrent()).toBe(true);
    const revoked = recovery.revokeTrackingIntent();
    expect(await proof.isCurrent()).toBe(false);
    await revoked;
  });

  it('foreground startup cannot override a server sharing opt-out', async () => {
    sharing = false;
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    expect(await engine.start({ ...config, jwt: token! })).toBe('failed');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.stop).toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });

  it.each([false, true])('local opt-out stops native tracking even if storage fails (%s)', async fails => {
    const stop = jest.fn(async () => { await recovery.revokeTrackingIntent(); });
    jest.doMock('../locationEngine', () => ({ stop }));
    jest.doMock('expo-location', () => ({}));
    jest.doMock('expo-task-manager', () => ({ isTaskDefined: () => true, defineTask: jest.fn() }));
    jest.doMock('expo-battery', () => ({}));
    const changed = jest.fn();
    recovery.subscribeToTrackingPolicy(changed);
    const storage = require('@react-native-async-storage/async-storage');
    if (fails) storage.setItem.mockRejectedValueOnce(new Error('storage unavailable'));
    const location = require('../backgroundLocation') as typeof import('../backgroundLocation');
    if (fails) await expect(location.setLocationSharingEnabled(false)).rejects.toThrow('storage unavailable');
    else await location.setLocationSharingEnabled(false);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(await recovery.trackingIsRevoked()).toBe(true);
    expect(changed).toHaveBeenCalledTimes(fails ? 0 : 1);
  });

  it('a future cooldown timestamp cannot permanently suppress recovery after clock correction', async () => {
    store.set('kc_android_tracking_recovery_attempt_v1', String(Date.now() + 86_400_000));
    expect(await run()).toBe('restarted');
  });

  it('actual token clearing stops native tracking with no React root mounted', async () => {
    enabled = true;
    jest.dontMock('../api');
    jest.dontMock('../locationEngine');
    jest.doMock('expo-secure-store', () => ({
      getItemAsync: jest.fn(async () => token),
      deleteItemAsync: jest.fn(async () => { token = null; }),
      setItemAsync: jest.fn(),
    }));
    const api = require('../api') as typeof import('../api');
    await api.clearToken();
    expect(token).toBeNull();
    expect(await recovery.trackingIsRevoked()).toBe(true);
    expect(sdk.stop).toHaveBeenCalled();
    expect(enabled).toBe(false);
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it('rechecks revocation after a delayed secure-session read returns stale data', async () => {
    const api = require('../api');
    api.getCurrentToken.mockImplementationOnce(async () => token);
    api.getCurrentToken.mockImplementationOnce(async () => {
      const stale = token;
      await recovery.revokeTrackingIntent();
      return stale;
    });
    expect(await run()).toBe('obsolete_owner');
    expect(sdk.start).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
  });

  async function untilCalled(mock: jest.Mock) {
    for (let i = 0; i < 600 && !mock.mock.calls.length; i++) await Promise.resolve();
    expect(mock).toHaveBeenCalled();
  }

  it.each([
    ['foreground ready', 'ready'], ['foreground start', 'start'],
    ['recovery configuration', 'setConfig'], ['recovery start', 'start'],
  ])('%s cannot block shutdown or resurrect after late completion', async (path, method) => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    let finish!: (state: { enabled: boolean }) => void;
    sdk[method].mockImplementationOnce(() => {
      enabled = true; // Native effect occurred, but its bridge callback is lost.
      return new Promise(resolve => { finish = resolve; });
    });
    const pending = path.startsWith('foreground')
      ? engine.start({ ...config, jwt: token!, isOwnerCurrent: () => true })
      : engine.recoverFromIndependentWake('workmanager');
    await untilCalled(sdk[method]);
    await engine.stop('signout'); // MUST finish while the old callback is absent.
    expect(enabled).toBe(false);
    expect(await recovery.trackingIsRevoked()).toBe(true);
    const starts = sdk.start.mock.calls.length;
    expect(await engine.recoverFromIndependentWake('boot')).toBe('tracking_revoked');
    expect(await engine.recoverFromIndependentWake('terminate')).toBe('tracking_revoked');
    expect(sdk.start).toHaveBeenCalledTimes(starts);
    enabled = true; // Simulate an obsolete native effect at callback completion.
    finish({ enabled: true });
    await pending;
    expect(enabled).toBe(false);
    expect(sdk.registerHeadlessTask).toHaveBeenCalledTimes(1);
  });

  it.each(['signout', 'consent', 'foreground permission', 'background permission', 'removed member', 'different owner', 'remote consent'])(
    'interrupts a never-returning recovery on %s', async reason => {
      const engine = require('../locationEngine') as typeof import('../locationEngine');
      let finish!: (state: { enabled: boolean }) => void;
      sdk.start.mockImplementationOnce(() => {
        enabled = true;
        return new Promise(resolve => { finish = resolve; });
      });
      const pending = engine.recoverFromIndependentWake('workmanager');
      await untilCalled(sdk.start);
      if (reason === 'signout') {
        jest.dontMock('../api');
        jest.doMock('expo-secure-store', () => ({
          getItemAsync: jest.fn(async () => token),
          deleteItemAsync: jest.fn(async () => { token = null; }),
        }));
        await require('../api').clearToken();
      } else if (reason === 'consent') {
        jest.doMock('expo-location', () => ({}));
        jest.doMock('expo-task-manager', () => ({ isTaskDefined: () => true, defineTask: jest.fn() }));
        jest.doMock('expo-battery', () => ({}));
        await require('../backgroundLocation').setLocationSharingEnabled(false);
      } else {
        if (reason === 'foreground permission') permissions.foreground = 'denied';
        if (reason === 'background permission') permissions.background = 'denied';
        if (reason === 'removed member') members = [];
        if (reason === 'different owner') user = { id: 'owner-b' };
        if (reason === 'remote consent') sharing = false;
        await engine.recoverFromIndependentWake('heartbeat');
      }
      expect(enabled).toBe(false); // Old SDK promise is STILL unresolved.
      expect(await recovery.trackingIsRevoked()).toBe(true);
      for (const wake of ['boot', 'terminate', 'workmanager', 'heartbeat']) {
        await engine.recoverFromIndependentWake(wake);
      }
      expect(sdk.start).toHaveBeenCalledTimes(1);
      enabled = true;
      finish({ enabled: true });
      await pending;
      expect(enabled).toBe(false);
    },
  );

  it('preserves explicit revocation across module/process recreation with enabled SDK', async () => {
    await recovery.revokeTrackingIntent('consent');
    enabled = true;
    jest.resetModules();
    recovery = require('../androidTrackingRecovery');
    expect(await run()).toBe('tracking_revoked');
    expect(enabled).toBe(false);
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it.each([false, true])('legacy absence is not revocation (native enabled=%s)', async legacyEnabled => {
    store.delete(recovery.TRACKING_INTENT_KEY);
    enabled = legacyEnabled;
    expect(await run()).toBe('no_current_intent');
    expect(await recovery.trackingIsRevoked()).toBe(false);
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(sdk.start).not.toHaveBeenCalled();
    expect(enabled).toBe(legacyEnabled);
  });

  it('does not stop valid tracking on a transient ownership lookup failure', async () => {
    enabled = true;
    (global.fetch as jest.Mock).mockRejectedValue(new Error('offline'));
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    expect(await engine.recoverFromIndependentWake('workmanager')).toBe('ownership_unavailable');
    expect(enabled).toBe(true);
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(await recovery.trackingIsRevoked()).toBe(false);
  });

  it('foreground lookup failure preserves existing native tracking instead of inferring removal', async () => {
    enabled = true;
    const api = require('../api');
    api.api.get.mockRejectedValue(new Error('offline'));
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    expect(await engine.start({ ...config, jwt: token! })).toBe('failed');
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(sdk.start).not.toHaveBeenCalled();
    expect(enabled).toBe(true);
  });

  it('a stale foreground member cannot rearm a confirmed ownership removal', async () => {
    await recovery.revokeTrackingIntent();
    members = [];
    enabled = true;
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    expect(await engine.start({ ...config, jwt: token! })).toBe('failed');
    expect(enabled).toBe(false);
    expect(await recovery.trackingIsRevoked()).toBe(true);
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it('UI teardown during native startup retains a valid session/member owner', async () => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    let mounted = true;
    let finish!: (state: { enabled: boolean }) => void;
    sdk.start.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const pending = engine.start({
      ...config, jwt: token!, isCurrent: () => mounted, isOwnerCurrent: () => true,
    });
    await untilCalled(sdk.start);
    mounted = false;
    enabled = true;
    finish({ enabled: true });
    expect(await pending).toBe('background-ready');
    expect(enabled).toBe(true);
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(sdk.onLocation).toHaveBeenCalledTimes(1);
  });

  it('coalesces simultaneous shutdown commands without a wake/retry loop', async () => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    let finish!: () => void;
    sdk.stop.mockImplementationOnce(() => {
      enabled = false;
      return new Promise<void>(resolve => { finish = resolve; });
    });
    const stops = [engine.stop(), engine.stop(), engine.stop()];
    expect(sdk.stop).toHaveBeenCalledTimes(1);
    finish();
    await Promise.all(stops);
    expect(await recovery.trackingIsRevoked()).toBe(true);
  });

  it('late native completion reissues stop even if the first stop callback is still pending', async () => {
    const engine = require('../locationEngine') as typeof import('../locationEngine');
    let finishStart!: (state: { enabled: boolean }) => void;
    let finishStop!: () => void;
    sdk.start.mockImplementationOnce(() => {
      enabled = true;
      return new Promise(resolve => { finishStart = resolve; });
    });
    const pending = engine.recoverFromIndependentWake('workmanager');
    await untilCalled(sdk.start);
    sdk.stop.mockImplementationOnce(() => {
      enabled = false;
      return new Promise<void>(resolve => { finishStop = resolve; });
    });
    const stopped = engine.stop();
    expect(enabled).toBe(false);
    enabled = true;
    finishStart({ enabled: true });
    await pending;
    expect(enabled).toBe(false);
    expect(sdk.stop.mock.calls.length).toBeGreaterThan(1);
    finishStop();
    await stopped;
  });

  it.each(['{broken', '{}', '{"version":99}'])('does not mistake corrupt present policy %s for legacy absence', async raw => {
    store.set(recovery.TRACKING_INTENT_KEY, raw);
    enabled = true;
    // Corrupt storage is UNKNOWN, not permission to start or evidence to stop.
    try { await run(); } catch { /* corrupt battery binding is not usable */ }
    expect(enabled).toBe(true);
    expect(sdk.stop).not.toHaveBeenCalled();
    expect(sdk.start).not.toHaveBeenCalled();
  });

  it('authorizes only device contact even when GPS permissions are denied', async () => {
    permissions.foreground = 'denied';
    permissions.background = 'denied';
    const proof = await recovery.authorizeDeviceContactTransport(() => true);
    expect(proof?.memberId).toBe('member-a');
    expect(await proof?.isCurrent()).toBe(true);
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.setConfig).not.toHaveBeenCalled();
    token = null;
    expect(await proof?.isCurrent()).toBe(false);
    expect(await recovery.authorizeDeviceContactTransport(() => true)).toBeNull();
  });
  it('does not use a cached owner or issue GPS when contact ownership is unavailable', async () => {
    members = [{ id: 'other', user_id: 'other-user' }];
    expect(await recovery.authorizeDeviceContactTransport(() => true)).toBeNull();
    expect(sdk.start).not.toHaveBeenCalled();
    expect(sdk.getCurrentPosition).not.toHaveBeenCalled();
  });
  it('does not automatically rearm consent; explicit opt-in can reauthorize', async () => {
    await recovery.revokeTrackingIntent('consent');
    await recovery.recoverUnexpectedlyDisabledTracking(sdk, () => true);
    await recovery.authorizeTrackingIntent(config, recovery.trackingIntentEpoch(), () => true);
    expect(await recovery.trackingIsRevoked()).toBe(true);
    await recovery.rearmTrackingConsent();
    await recovery.authorizeTrackingIntent(config, recovery.trackingIntentEpoch(), () => true);
    expect(await recovery.trackingIsRevoked()).toBe(false);
    expect(await run()).toBe('restarted');
  });
});
