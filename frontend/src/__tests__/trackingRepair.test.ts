import { shouldPromptForBattery } from '../batteryGuidance';

const mockStore = new Map<string, string>();
jest.mock('@react-native-async-storage/async-storage', () => ({
  getItem: jest.fn(async (key: string) => mockStore.get(key) ?? null),
  setItem: jest.fn(async (key: string, value: string) => { mockStore.set(key, value); }),
}));
const repair = require('../trackingRepair') as typeof import('../trackingRepair');

const MINUTE = 60_000;
const NOW = 1_800_000_000_000;
beforeEach(() => mockStore.clear());

it('treats only a known, 45-minute-old capture as overdue', () => {
  expect(repair.locationOverdue(NOW - 45 * MINUTE, NOW)).toBe(true);
  expect(repair.locationOverdue(NOW - 44 * MINUTE, NOW)).toBe(false);
  expect(repair.locationOverdue(0, NOW)).toBe(false);
  expect(repair.locationOverdue(undefined, NOW)).toBe(false);
});

it('limits restarts to one per 15 minutes and four per day', async () => {
  expect(await repair.claimTrackingRepair(NOW)).toBe(true);
  expect(await repair.claimTrackingRepair(NOW + 14 * MINUTE)).toBe(false);
  for (const minute of [15, 30, 45]) expect(await repair.claimTrackingRepair(NOW + minute * MINUTE)).toBe(true);
  expect(await repair.claimTrackingRepair(NOW + 600 * MINUTE)).toBe(false);
  expect(await repair.claimTrackingRepair(NOW + 25 * 60 * MINUTE)).toBe(true);
});

it('clears an unfinished earlier start once', async () => {
  const stop = jest.fn(async () => {});
  const start = jest.fn()
    .mockRejectedValueOnce('Waiting for previous start action to complete')
    .mockResolvedValueOnce({ enabled: true });
  await expect(repair.startClearingStuckStart({ start, stop }, async () => true)).resolves.toEqual({ enabled: true });
  expect(stop).toHaveBeenCalledTimes(1);
  start.mockReset().mockRejectedValue(new Error('Waiting for previous start action to complete'));
  stop.mockClear();
  await expect(repair.startClearingStuckStart({ start, stop }, async () => true)).rejects.toThrow('previous start');
  expect([start.mock.calls.length, stop.mock.calls.length]).toEqual([2, 1]);
});

it.each([
  ['another failure', new Error('startForegroundService() not allowed'), true],
  ['authority lost', new Error('Waiting for previous start action to complete'), false],
])('does not stop or retry after %s', async (_name, error, allowed) => {
  const stop = jest.fn(async () => {});
  const start = jest.fn().mockRejectedValue(error);
  await expect(repair.startClearingStuckStart({ start, stop }, async () => allowed)).rejects.toBe(error);
  expect(stop).not.toHaveBeenCalled();
});

it('asks about battery once, then only after a repair 14 days later', () => {
  const day = 24 * 60 * MINUTE;
  expect(shouldPromptForBattery(true, null, NOW, NOW)).toBe(false);
  expect(shouldPromptForBattery(false, null, 0, NOW)).toBe(true);
  expect(shouldPromptForBattery(false, '1', 0, NOW)).toBe(false);
  expect(shouldPromptForBattery(false, '1', NOW, NOW)).toBe(true);
  expect(shouldPromptForBattery(false, String(NOW - 13 * day), NOW, NOW)).toBe(false);
  expect(shouldPromptForBattery(null, '1', NOW, NOW)).toBe(false);
});
