/**
 * Android only. "enabled" is a saved setting, not proof that tracking runs: a
 * refused service start leaves it true with nothing delivering fixes. These are
 * the limits and helpers for restarting such a tracker.
 */
import AsyncStorage from '@react-native-async-storage/async-storage';

export const REPAIR_OVERDUE_MS = 45 * 60_000;
const REPAIR_GAP_MS = 15 * 60_000;
const REPAIRS_PER_DAY = 4;
const REPAIR_KEY = 'kc_android_tracking_repair_v1';

/** An unknown capture time is not evidence of failure. */
export function locationOverdue(capturedAt: number | undefined, now = Date.now()): boolean {
  return !!capturedAt && capturedAt > 0 && now - capturedAt >= REPAIR_OVERDUE_MS;
}

async function readRepairs(): Promise<number[]> {
  try {
    const value = JSON.parse(await AsyncStorage.getItem(REPAIR_KEY) ?? '[]');
    return Array.isArray(value) ? value.filter(at => typeof at === 'number') : [];
  } catch { return []; }
}

/** Reserved before restarting, so a lost callback cannot cause a restart loop. */
export async function claimTrackingRepair(now = Date.now()): Promise<boolean> {
  const recent = (await readRepairs()).filter(at => at <= now && now - at < 24 * 60 * 60_000);
  if (recent.length >= REPAIRS_PER_DAY || recent.some(at => now - at < REPAIR_GAP_MS)) return false;
  await AsyncStorage.setItem(REPAIR_KEY, JSON.stringify([...recent, now]));
  return true;
}

export async function lastTrackingRepairAt(): Promise<number> {
  return Math.max(0, ...await readRepairs());
}

/**
 * The library rejects every later start while an earlier one is unfinished.
 * Clear it with one stop and one retry; never loop.
 */
export async function startClearingStuckStart<T>(
  sdk: { start: () => Promise<T>; stop: () => Promise<unknown> },
  stillAllowed: () => Promise<boolean>,
): Promise<T> {
  try {
    return await sdk.start();
  } catch (error) {
    const message = String((error as { message?: unknown })?.message ?? error);
    if (!/previous start action/i.test(message) || !await stillAllowed()) throw error;
    await sdk.stop();
    if (!await stillAllowed()) throw error;
    return sdk.start();
  }
}
