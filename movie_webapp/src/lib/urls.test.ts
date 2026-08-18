import { describe, expect, it } from 'vitest';
import { landingFor, dayPathFor, isToday, isValidDate } from './urls.ts';

describe('landingFor', () => {
  it('routes cinepolis to /', () => {
    expect(landingFor('cinepolis')).toBe('/');
  });
  it('routes cinemex to /cinemex', () => {
    expect(landingFor('cinemex')).toBe('/cinemex');
  });
});

describe('dayPathFor', () => {
  it('builds a cinepolis historical URL', () => {
    expect(dayPathFor('cinepolis', '2026-05-01')).toBe('/day/2026-05-01');
  });
  it('builds a cinemex historical URL', () => {
    expect(dayPathFor('cinemex', '2026-05-01')).toBe('/cinemex/day/2026-05-01');
  });
});

describe('isToday', () => {
  it('is true when date equals todayIso', () => {
    expect(isToday('2026-08-18', '2026-08-18')).toBe(true);
  });
  it('is false otherwise', () => {
    expect(isToday('2026-08-17', '2026-08-18')).toBe(false);
    expect(isToday('2026-08-19', '2026-08-18')).toBe(false);
  });
});

describe('isValidDate', () => {
  it('accepts YYYY-MM-DD', () => {
    expect(isValidDate('2026-08-18')).toBe(true);
    expect(isValidDate('1999-01-01')).toBe(true);
  });
  it('rejects anything else', () => {
    expect(isValidDate('2026-8-18')).toBe(false);
    expect(isValidDate('08/18/2026')).toBe(false);
    expect(isValidDate('not-a-date')).toBe(false);
    expect(isValidDate('')).toBe(false);
    expect(isValidDate(null)).toBe(false);
    expect(isValidDate(undefined)).toBe(false);
  });
});
