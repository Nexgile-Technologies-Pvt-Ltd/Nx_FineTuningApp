import { plural } from '../lib/format';
import { value } from './reduce';
import type { ChartSource, ChartSpec, Headline, Plot } from './types';

/**
 * The headline that is shown. The chart's own rule writes it, and the kit keeps
 * it honest: about nothing, one value or equal values it says so, and a
 * difference that the sample cannot support becomes "No clear difference".
 */
export function resolveHeadline<Data>(
  spec: ChartSpec<Data>,
  data: Data,
  plot: Plot,
  source: ChartSource,
): Headline {
  const values = plot.series.flatMap((series) => {
    const found: number[] = [];
    for (const mark of series.marks) {
      const y = value(mark);
      if (y !== null) found.push(y);
      // Two different values are enough to know.
      if (found.length > 1 && found.at(-1) !== found[0]) break;
    }
    return found;
  });
  if (values.length === 0) {
    return { finding: 'There is no data to show yet.', action: null, tone: 'quiet' };
  }

  const own = spec.headline(data);
  if (own.difference && own.difference.low <= 0 && own.difference.high >= 0) {
    return {
      finding: `No clear difference, from ${count(source)}.`,
      action: null,
      tone: 'quiet',
    };
  }
  const extra =
    values.length === 1
      ? 'There is only one value so far.'
      : values.every((y) => y === values[0])
        ? 'All values are the same.'
        : null;
  if (!extra) return own;
  return { ...own, finding: `${sentence(own.finding)} ${extra}` };
}

export function count(source: ChartSource): string {
  return plural(source.sampleSize, source.unit[0], source.unit[1]);
}

export function sentence(text: string): string {
  return /[.!?…]$/.test(text) ? text : `${text}.`;
}

export const NOBODY_ACTS = 'Nobody needs to act.';
