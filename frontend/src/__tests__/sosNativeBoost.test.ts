/** Actual boost module; all native/network operations are offline mocks. */
describe('SOS boost with the current native engine', () => {
  let engine: any;
  let location: any;
  let storage: any;
  let service: typeof import('../backgroundLocation');

  beforeEach(() => {
    jest.resetModules();
    jest.useFakeTimers();
    engine = {
      isAvailable: jest.fn(() => true),
      requestFreshLocation: jest.fn().mockResolvedValue(undefined),
    };
    location = {
      hasStartedLocationUpdatesAsync: jest.fn().mockResolvedValue(false),
      stopLocationUpdatesAsync: jest.fn(),
      startLocationUpdatesAsync: jest.fn(),
      getForegroundPermissionsAsync: jest.fn().mockResolvedValue({ status: 'granted' }),
      getBackgroundPermissionsAsync: jest.fn().mockResolvedValue({ status: 'granted' }),
      Accuracy: { High: 4, BestForNavigation: 6 },
    };
    storage = {
      getItem: jest.fn().mockResolvedValue('synthetic-member'),
      setItem: jest.fn().mockResolvedValue(undefined),
      removeItem: jest.fn().mockResolvedValue(undefined),
    };
    jest.doMock('../locationEngine', () => engine);
    jest.doMock('expo-location', () => location);
    jest.doMock('expo-task-manager', () => ({ defineTask: jest.fn() }));
    jest.doMock('expo-battery', () => ({}));
    jest.doMock('@react-native-async-storage/async-storage', () => storage);
    jest.doMock('react-native', () => ({ Platform: { OS: 'android' } }));
    jest.doMock('../api', () => ({ api: { put: jest.fn() } }));
    jest.doMock('../store/memberStore', () => ({}));
    jest.doMock('../backgroundLocationDisclosure', () => ({}));
    jest.doMock('../locationUploadSuccess', () => ({}));
    service = require('../backgroundLocation');
  });

  afterEach(() => {
    jest.clearAllTimers();
    jest.useRealTimers();
  });

  it('requests the existing guarded native acquisition without starting legacy tracking', async () => {
    await service.beginSosBoost();
    expect(engine.requestFreshLocation).toHaveBeenCalledWith('sos', 'explicit');
    expect(location.startLocationUpdatesAsync).not.toHaveBeenCalled();
    expect(storage.setItem).not.toHaveBeenCalled();
    expect(jest.getTimerCount()).toBe(0);
  });

  it('does not require a legacy member-storage key on the native path', async () => {
    storage.getItem.mockResolvedValue(null);
    await service.beginSosBoost();
    expect(engine.requestFreshLocation).toHaveBeenCalledTimes(1);
    expect(location.startLocationUpdatesAsync).not.toHaveBeenCalled();
  });

  it('preserves engine exclusivity at the legacy public entry point', async () => {
    expect(await service.startBackgroundLocation('synthetic-member')).toBe(false);
    expect(location.startLocationUpdatesAsync).not.toHaveBeenCalled();
  });

  it('reports native acquisition failure without falling back to competing tracking', async () => {
    engine.requestFreshLocation.mockRejectedValue(new Error('synthetic GPS failure'));
    await expect(service.beginSosBoost()).rejects.toThrow('synthetic GPS failure');
    expect(location.startLocationUpdatesAsync).not.toHaveBeenCalled();
    expect(jest.getTimerCount()).toBe(0);
  });

  it('preserves the legacy fallback when the native engine is unavailable', async () => {
    engine.isAvailable.mockReturnValue(false);
    storage.getItem.mockImplementation(async (key: string) =>
      key === service.SOS_ACTIVE_KEY ? '1' : 'synthetic-member');
    await service.beginSosBoost();
    expect(engine.requestFreshLocation).not.toHaveBeenCalled();
    expect(location.startLocationUpdatesAsync).toHaveBeenCalledTimes(1);
    expect(location.startLocationUpdatesAsync.mock.calls[0][1]).toMatchObject({
      timeInterval: 10_000, distanceInterval: 5,
    });
  });
});
