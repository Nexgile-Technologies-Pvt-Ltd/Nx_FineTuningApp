/**
 * Just enough statistics to keep a headline honest. The release decision comes
 * from the `evaluation` module, and its result wins wherever it exists.
 */

/** The two-sided 95% point of the normal distribution. */
const Z95 = 1.959964;

export interface Interval {
  low: number;
  high: number;
}

/**
 * The Wilson score interval of a share. It also holds for small samples and for
 * 0% and 100%. Wilson (1927), and
 * https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval
 */
export function shareInterval(passed: number, total: number, z = Z95): Interval | null {
  if (total <= 0) return null;
  const p = passed / total;
  const z2 = z * z;
  const middle = (p + z2 / (2 * total)) / (1 + z2 / total);
  const half = (z / (1 + z2 / total)) * Math.sqrt((p * (1 - p)) / total + z2 / (4 * total * total));
  return { low: Math.max(0, middle - half), high: Math.min(1, middle + half) };
}

/**
 * The interval of the difference `a - b` of two shares from separate samples:
 * method 10 of Newcombe (1998), https://doi.org/10.1002/(SICI)1097-0258(19980430)17:8<873::AID-SIM779>3.0.CO;2-I
 * For the same cases answered by two models, use the paired result of `evaluation`.
 */
export function shareDifference(
  a: { passed: number; total: number },
  b: { passed: number; total: number },
): Interval | null {
  const ia = shareInterval(a.passed, a.total);
  const ib = shareInterval(b.passed, b.total);
  if (!ia || !ib) return null;
  const pa = a.passed / a.total;
  const pb = b.passed / b.total;
  const d = pa - pb;
  return {
    low: d - Math.hypot(pa - ia.low, ib.high - pb),
    high: d + Math.hypot(ia.high - pa, pb - ib.low),
  };
}
