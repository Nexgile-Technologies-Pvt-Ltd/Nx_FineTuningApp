import type { Axis, Plot } from './types';

export interface ValueScale {
  kind: 'linear' | 'log' | 'cut';
  min: number;
  max: number;
  /** The distance between two ticks. Not used on a log axis. */
  step: number;
  /** For `cut`: larger sizes, on both sides of zero, are drawn up to here and carry their real number. */
  cutAt: number | null;
  /** Said on the axis and below the chart. Null on a normal axis. */
  note: string | null;
}

/** One value this many times the middle one makes a normal axis unreadable (proposed). */
export const DWARFS = 100;

function niceStep(rough: number): number {
  const power = 10 ** Math.floor(Math.log10(rough));
  const part = rough / power;
  return (part <= 1 ? 1 : part <= 2 ? 2 : part <= 2.5 ? 2.5 : part <= 5 ? 5 : 10) * power;
}

/** Removes the noise of floating point, such as 0.30000000000000004. */
function tidy(value: number): number {
  return Number(value.toPrecision(12));
}

/**
 * The range of a value axis. It is chosen here and not by the chart library, so
 * that nothing, one value and equal values also give an axis that makes sense.
 * `lines` are the places of the lines across the chart. They must be seen, but only the values
 * decide whether the axis is cut: a limit that is far away must also look far away.
 */
export function valueScale(
  values: readonly number[],
  axis: Axis,
  kind: Plot['kind'],
  lines: readonly number[] = [],
): ValueScale {
  let low = Number.POSITIVE_INFINITY;
  let high = Number.NEGATIVE_INFINITY;
  for (const value of values.length > 0 ? [...values, ...lines] : []) {
    if (value < low) low = value;
    if (value > high) high = value;
  }
  const any = low <= high;
  if (!any) [low, high] = axis.domain ?? [0, 1];

  const outlier = any && axis.scale === undefined && !axis.domain ? findOutlier(values) : null;
  // A bar of zero has no length on any axis. A line cannot pass through zero on a log axis.
  const canLog = kind === 'bar' ? low >= 0 && high > 0 : low > 0;
  if ((axis.scale === 'log' || outlier !== null) && canLog) return logScale(values, high);

  let cutAt: number | null = null;
  if (outlier !== null) {
    cutAt = outlier;
    high = Math.min(high, outlier);
    low = Math.max(low, -outlier);
  }
  if (axis.domain) {
    low = Math.min(low, axis.domain[0]);
    high = Math.max(high, axis.domain[1]);
  }
  if (kind === 'bar') {
    low = Math.min(low, 0);
    high = Math.max(high, 0);
  }
  if (low === high) {
    // Equal values: put them in the middle, with room on both sides.
    const room = low === 0 ? 1 : Math.abs(low) * 0.2;
    if (kind === 'bar') high = low === 0 ? 1 : high;
    else {
      low -= room;
      high += room;
    }
  }
  const step = niceStep((high - low) / 4);
  const fixedLow = axis.domain && low === axis.domain[0];
  const fixedHigh = axis.domain && high === axis.domain[1];
  return {
    kind: cutAt === null ? 'linear' : 'cut',
    min: fixedLow ? low : tidy(Math.floor(low / step + 1e-9) * step),
    max: fixedHigh ? high : tidy(Math.ceil(high / step - 1e-9) * step),
    step: tidy(step),
    cutAt,
    note:
      cutAt === null ? null : 'The axis is cut. Longer marks end at the cut and show their number.',
  };
}

function logScale(values: readonly number[], high: number): ValueScale {
  let smallest = high;
  for (const value of values) if (value > 0 && value < smallest) smallest = value;
  let min = 10 ** Math.floor(Math.log10(smallest));
  const max = 10 ** Math.ceil(Math.log10(high) - 1e-9);
  // The smallest bar must still be seen.
  if (min === smallest || min === max) min /= 10;
  return {
    kind: 'log',
    min: tidy(min),
    max: tidy(max),
    step: 1,
    cutAt: null,
    note: 'Log axis: each step up is ten times the last.',
  };
}

/** Where to cut, or null when no value dwarfs the others. */
function findOutlier(values: readonly number[]): number | null {
  if (values.length < 3) return null;
  const sizes = Float64Array.from(values, Math.abs).sort();
  const middle = sizes[Math.floor(sizes.length / 2)] as number;
  const largest = sizes[sizes.length - 1] as number;
  if (middle === 0 || largest / middle < DWARFS) return null;
  for (let i = sizes.length - 1; i > 0; i -= 1) {
    const below = sizes[i - 1] as number;
    if (below > 0 && (sizes[i] as number) / below >= 5) return below * 1.25;
  }
  return middle * DWARFS;
}
