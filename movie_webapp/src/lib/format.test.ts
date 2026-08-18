import { describe, expect, it } from 'vitest';
import { thousands, dateLabelEs } from './format.ts';

describe('thousands', () => {
  it('groups with a thin space to match the Jinja filter', () => {
    expect(thousands(1234567)).toBe('1 234 567');
    expect(thousands(15399)).toBe('15 399');
    expect(thousands(0)).toBe('0');
    expect(thousands(999)).toBe('999');
    expect(thousands(1000)).toBe('1 000');
  });
});

describe('dateLabelEs', () => {
  it('formats in Spanish, matching build.date_label_es', () => {
    expect(dateLabelEs('2026-08-07')).toBe('viernes 7 de agosto de 2026');
    expect(dateLabelEs('2026-01-01')).toBe('jueves 1 de enero de 2026');
    expect(dateLabelEs('2026-08-18')).toBe('martes 18 de agosto de 2026');
  });
  it('does not drift into the previous day for UTC-6', () => {
    // A UTC parse of '2026-08-07' at midnight UTC would render as
    // 'jueves 6 de agosto' in a UTC-6 locale.
    expect(dateLabelEs('2026-08-07')).not.toContain('jueves 6');
  });
});
