const REPEAT_AFTER_MS = 14 * 24 * 60 * 60_000;

/**
 * Ask once while the app is not battery-exempt. Ask again only after tracking
 * actually needed repair, and no more than every 14 days. `stored` is the
 * previous prompt time; older builds saved "1".
 */
export function shouldPromptForBattery(
  exempt: boolean | null, stored: string | null, lastRepairAt: number, now = Date.now(),
): boolean {
  if (exempt === true) return false;
  if (!stored) return true;
  const promptedAt = Number(stored) || 0;
  return exempt === false && lastRepairAt > promptedAt && now - promptedAt >= REPEAT_AFTER_MS;
}

export const BATTERY_STEPS =
  'Android battery settings can stop location sharing.\n\nTap "Open Settings", then Battery, and choose "Unrestricted". On Samsung, also remove Kinnship from "Sleeping apps".';
