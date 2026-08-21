/**
 * How old is a billboard date, and is that too old?
 *
 * Split out of scripts/check-staleness.ts so the arithmetic can be tested
 * against a fixed clock. The failing path is the entire point of a staleness
 * alert, and it is the one path a live run cannot exercise -- on a healthy day
 * the check always passes, so a bug that prevents it ever firing would look
 * exactly like success.
 */

/** Tolerance that spans one missed daily run without crying wolf, but catches two. */
export const DEFAULT_MAX_AGE_HOURS = 36;

/**
 * Hours elapsed since the end of `day`.
 *
 * Measured from end-of-day, not start: a billboard dated today is 0h old all
 * day rather than 23h old by the evening. Never negative -- a future-dated
 * billboard is not "-12h stale", it is simply current.
 */
export function billboardAgeHours(day: string, nowMs: number): number {
  const endOfDay = Date.parse(`${day}T00:00:00Z`) + 86_400_000;
  return Math.max(0, (nowMs - endOfDay) / 3_600_000);
}

export function isStale(day: string, nowMs: number, maxAgeHours: number): boolean {
  return billboardAgeHours(day, nowMs) > maxAgeHours;
}
