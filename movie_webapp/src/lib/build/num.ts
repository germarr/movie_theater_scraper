/**
 * Python-compatible rounding and median.
 *
 * These exist for one reason: the ported builder is diffed against the Python
 * builder's JSON, and the two languages disagree about rounding.
 *
 *   Python  round(3.125, 2) -> 3.12   (round-half-to-EVEN)
 *   JS      (3.125).toFixed(2) -> "3.13"  (round-half-away-from-zero)
 *
 * Percentages here are `100 * count / base`, so exact binary midpoints turn up
 * whenever the base is a power of two -- 1/32 is exactly 3.125. Naive rounding
 * would disagree with Python on those rows and only those rows, which is the
 * worst kind of bug to chase: rare, data-dependent, and invisible in review.
 */

/** Exact rational form of a double: x === num / den, no error. */
function decompose(x: number): { num: bigint; den: bigint } {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, x);
  const bits = view.getBigUint64(0);

  const negative = (bits >> 63n) & 1n;
  const exponent = Number((bits >> 52n) & 0x7ffn);
  const fraction = bits & 0xf_ffff_ffff_ffffn;

  // Subnormals have no implicit leading 1 and a fixed exponent.
  let num = exponent === 0 ? fraction : fraction | (1n << 52n);
  const e2 = exponent === 0 ? -1074 : exponent - 1075;
  if (negative) num = -num;

  let den = 1n;
  if (e2 >= 0) num <<= BigInt(e2);
  else den = 1n << BigInt(-e2);

  return { num, den };
}

/**
 * `round(x, digits)` with Python's semantics: exact, and half-to-even.
 *
 * Works on the double's true rational value rather than on a scaled float, so
 * no error is introduced before the rounding decision is made.
 */
export function pyRound(x: number, digits = 0): number {
  if (!Number.isFinite(x)) return x;

  const { num, den } = decompose(x);
  const scale = 10n ** BigInt(digits);

  let scaled = num * scale;
  const negative = scaled < 0n;
  if (negative) scaled = -scaled;

  let quotient = scaled / den;
  const remainder = scaled % den;
  const doubled = remainder * 2n;
  // Round up when past the midpoint, or exactly on it with an odd quotient.
  if (doubled > den || (doubled === den && (quotient & 1n) === 1n)) quotient += 1n;
  if (negative) quotient = -quotient;

  return Number(quotient) / Number(scale);
}

/**
 * `statistics.median`: middle value for odd counts, mean of the two middle
 * values for even counts. Throws on empty, as Python does -- callers guard.
 */
export function median(values: readonly number[]): number {
  const n = values.length;
  if (n === 0) throw new Error('median() of empty sequence');
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(n / 2);
  return n % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}
