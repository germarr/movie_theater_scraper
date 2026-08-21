import { describe, expect, it } from 'vitest';
import { DEFAULT_MAX_AGE_HOURS, billboardAgeHours, isStale } from './staleness.ts';

// A fixed clock, so "today" never drifts under the test.
const NOW = Date.parse('2026-08-21T18:00:00Z');

describe('billboardAgeHours', () => {
  it('treats the current day as zero hours old all day', () => {
    expect(billboardAgeHours('2026-08-21', NOW)).toBe(0);
    expect(billboardAgeHours('2026-08-21', Date.parse('2026-08-21T23:59:00Z'))).toBe(0);
  });

  it('never reports a negative age for a future-dated billboard', () => {
    expect(billboardAgeHours('2026-09-01', NOW)).toBe(0);
  });

  it('counts from the end of the day, not the start', () => {
    // 2026-08-20 ends at 2026-08-21T00:00Z, so at 18:00Z it is 18h old.
    expect(billboardAgeHours('2026-08-20', NOW)).toBe(18);
    expect(billboardAgeHours('2026-08-19', NOW)).toBe(42);
  });
});

describe('isStale', () => {
  it('tolerates one missed daily run', () => {
    // Yesterday's billboard at the usual check time: a single skipped day.
    expect(isStale('2026-08-20', NOW, DEFAULT_MAX_AGE_HOURS)).toBe(false);
  });

  it('fires on two missed runs', () => {
    expect(isStale('2026-08-19', NOW, DEFAULT_MAX_AGE_HOURS)).toBe(true);
  });

  it('is exclusive at the boundary', () => {
    const day = '2026-08-20';
    const exactly36h = Date.parse('2026-08-21T00:00:00Z') + 36 * 3_600_000;
    expect(isStale(day, exactly36h, 36)).toBe(false);
    expect(isStale(day, exactly36h + 60_000, 36)).toBe(true);
  });

  it('honours a tightened tolerance', () => {
    // What the ad-hoc "--max-age 1" run could not demonstrate live, because a
    // healthy same-day billboard is 0h old and passes any positive limit.
    expect(isStale('2026-08-20', NOW, 1)).toBe(true);
    expect(isStale('2026-08-21', NOW, 1)).toBe(false);
  });
});
