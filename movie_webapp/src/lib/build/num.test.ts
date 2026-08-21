/**
 * `pyRound` must agree with CPython's `round()` on every value, because the
 * ported builder's JSON is diffed against the Python builder's during cutover
 * and percentages appear in the thousands per snapshot.
 *
 * The fixture is generated ground truth, not hand-written expectations. Rebuild
 * it from the repo root with:
 *   PYTHONPATH=. uv run python scripts/gen_dashboard_fixtures.py
 * It is weighted towards exact binary midpoints -- 100*c/2^k -- since those are
 * the only inputs where half-to-even and half-away-from-zero actually differ.
 */
import { describe, expect, it } from 'vitest';
import cases from './__fixtures__/py-round-cases.json' with { type: 'json' };
import { median, pyRound } from './num.ts';

interface Case {
  x: number;
  n: number;
  r: number;
}

describe('pyRound', () => {
  it('matches CPython round() on every fixture case', () => {
    const mismatches = (cases as Case[])
      .filter((c) => !Object.is(pyRound(c.x, c.n), c.r))
      .slice(0, 10)
      .map((c) => `round(${c.x}, ${c.n}) => ${pyRound(c.x, c.n)}, python says ${c.r}`);
    expect(mismatches).toEqual([]);
  });

  it('covers cases where naive JS rounding would disagree', () => {
    // Guards the fixture itself: if this drops to zero the fixture has lost
    // its midpoints and the test above stops proving anything.
    const naive = (x: number, n: number) => Number(x.toFixed(n));
    const divergent = (cases as Case[]).filter((c) => !Object.is(naive(c.x, c.n), c.r));
    expect(divergent.length).toBeGreaterThan(5);
  });

  it('rounds halves to even, not away from zero', () => {
    expect(pyRound(3.125, 2)).toBe(3.12);
    expect(pyRound(3.375, 2)).toBe(3.38);
    expect(pyRound(0.5)).toBe(0);
    expect(pyRound(1.5)).toBe(2);
    expect(pyRound(2.5)).toBe(2);
    expect(pyRound(-2.5)).toBe(-2);
    expect(pyRound(-3.125, 2)).toBe(-3.12);
  });

  it('leaves non-finite values alone', () => {
    expect(pyRound(Number.NaN, 2)).toBeNaN();
    expect(pyRound(Infinity, 2)).toBe(Infinity);
  });
});

describe('median', () => {
  it('returns the middle value for odd counts', () => {
    expect(median([3, 1, 2])).toBe(2);
    expect(median([5])).toBe(5);
  });

  it('averages the two middle values for even counts', () => {
    expect(median([1, 2, 3, 4])).toBe(2.5);
    expect(median([2, 1])).toBe(1.5);
  });

  it('does not mutate its input', () => {
    const xs = [3, 1, 2];
    median(xs);
    expect(xs).toEqual([3, 1, 2]);
  });

  it('throws on an empty sequence, as Python does', () => {
    expect(() => median([])).toThrow(/empty/);
  });
});
