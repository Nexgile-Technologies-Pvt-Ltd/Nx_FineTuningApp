/** Quality against cost or time, for every candidate and reference (VIS-11). */
import type { ReactNode } from 'react';
import { formatDuration, formatMoney, formatShare, plural } from '../../lib/format';
import { type ChartSpec, defineChart, type Mark } from '../types';

export interface TradeOff {
  id: string;
  name: string;
  /** A model that is only there for comparison, such as the live version. */
  isReference: boolean;
  cases: number;
  rate: number | null;
  low: number | null;
  high: number | null;
  /** For 1,000 cases, in micros. Null when nobody measured it, which is not free. */
  costMicros: number | null;
  currency: string | null;
  /** 95 of 100 answers take at most so long. */
  latencyMs: number | null;
}

export type Against = 'cost' | 'latency';

export interface TradeOffs {
  against: Against;
  /** All were tested with this version, or they could not be compared. */
  testSet: string;
  at: { from: string; to: string } | null;
  madeUp: boolean;
  options: readonly TradeOff[];
}

interface Placed {
  option: TradeOff;
  x: number;
  rate: number;
}

/** The currency of most options. Two currencies cannot stand on one axis. */
export function commonCurrency(options: readonly TradeOff[]): string | null {
  const known = options.flatMap((it) =>
    it.costMicros !== null && it.currency !== null ? [it.currency] : [],
  );
  const count = (currency: string) => known.filter((it) => it === currency).length;
  return known.reduce<string | null>(
    (best, it) => (best === null || count(it) > count(best) ? it : best),
    null,
  );
}

/** Why an option is not in the chart, or null. */
export function whyLeftOut(option: TradeOff, data: Pick<TradeOffs, 'against' | 'options'>) {
  if (option.rate === null) return 'it has no score';
  if (data.against === 'latency') {
    return option.latencyMs === null ? 'its time was not measured' : null;
  }
  if (option.costMicros === null) return 'its cost was not measured';
  const currency = commonCurrency(data.options);
  return option.currency === currency ? null : `its cost is in ${option.currency}`;
}

function placed(data: TradeOffs): Placed[] {
  return data.options.flatMap((option) => {
    const x = data.against === 'cost' ? option.costMicros : option.latencyMs;
    if (whyLeftOut(option, data) !== null || x === null || option.rate === null) return [];
    return [{ option, x: x / (data.against === 'cost' ? 1_000_000 : 1000), rate: option.rate }];
  });
}

/**
 * Whether the test tells any two of them apart: one range has to end below the start of
 * another one. Otherwise the order could be chance, and no option is called the best.
 */
export function tellsApart(options: readonly Pick<TradeOff, 'low' | 'high'>[]): boolean {
  const known = options.filter((it) => it.low !== null && it.high !== null);
  const highestLow = Math.max(...known.map((it) => it.low ?? 0));
  const lowestHigh = Math.min(...known.map((it) => it.high ?? 1));
  return known.length > 1 && highestLow > lowestHigh;
}

/** Those that no other option beats: no other one is at least as good for at most the same. */
export function bestTradeOffs(data: TradeOffs): Set<string> {
  const all = placed(data);
  if (!tellsApart(all.map((it) => it.option))) return new Set();
  return new Set(
    all
      .filter(
        (one) =>
          !all.some(
            (other) =>
              other.x <= one.x &&
              other.rate >= one.rate &&
              (other.x < one.x || other.rate > one.rate),
          ),
      )
      .map((it) => it.option.id),
  );
}

const WORDS: Record<
  Against,
  {
    id: string;
    question: string;
    axis: string;
    least: string;
    at: (amount: string) => string;
    unit: string;
  }
> = {
  cost: {
    id: 'quality-cost',
    question: 'What does better quality cost?',
    axis: 'Cost of 1,000 cases',
    least: 'cheapest',
    at: (amount) => `at ${amount}`,
    unit: ' for 1,000 cases',
  },
  latency: {
    id: 'quality-latency',
    question: 'How long does better quality take?',
    axis: 'Time in which 95 of 100 answers arrive',
    least: 'fastest',
    at: (amount) => `in ${amount}`,
    unit: '',
  },
};

const quoted = (names: readonly string[]) => {
  const all = names.map((name) => `“${name}”`);
  const last = all.pop();
  return all.length > 0 ? `${all.join(', ')} and ${last}` : (last ?? '');
};

export function tradeOffsChart(
  against: Against,
  behind: (option: TradeOff) => ReactNode,
): ChartSpec<TradeOffs> {
  const words = WORDS[against];
  const amount = (data: TradeOffs) => (value: number) =>
    against === 'latency'
      ? value < 1
        ? `${Math.round(value * 1000)} ms`
        : formatDuration(value)
      : formatMoney(value * 1_000_000, commonCurrency(data.options) ?? 'USD');
  return defineChart<TradeOffs>({
    id: words.id,
    question: words.question,
    headline: (data) => {
      const all = placed(data);
      if (all.length < 2) {
        return {
          finding: 'There is only one model to look at, so there is nothing to compare',
          action: 'Test another model with the same test set.',
          tone: 'quiet',
        };
      }
      const best = all.filter((it) => bestTradeOffs(data).has(it.option.id));
      if (best.length === 0) {
        const isSame = new Set(all.map((it) => it.rate)).size === 1;
        return {
          finding: isSame
            ? `All ${all.length} models score the same, ${formatShare(all[0]?.rate)}`
            : `This test does not tell the ${all.length} models apart, because all their ranges overlap`,
          action: 'Add cases before you choose by quality.',
          tone: 'info',
        };
      }
      const say = (value: number) => words.at(amount(data)(value));
      const [least, ...others] = best.toSorted((a, b) => a.x - b.x);
      const most = others.at(-1);
      if (!least) return { finding: words.question, action: null, tone: 'info' };
      if (!most) {
        return {
          finding: `“${least.option.name}” is the best and the ${words.least}: ${formatShare(least.rate)} ${say(least.x)}${words.unit}`,
          action: null,
          tone: 'info',
        };
      }
      return {
        finding: `The best trade-offs are ${quoted(best.toSorted((a, b) => a.x - b.x).map((it) => it.option.name))}, from ${formatShare(least.rate)} ${say(least.x)} to ${formatShare(most.rate)} ${say(most.x)}${words.unit}`,
        action: null,
        tone: 'info',
      };
    },
    source: (data) => {
      const all = placed(data);
      return {
        name: 'The newest finished test of each model',
        datasetVersion: data.testSet,
        timeRange: data.at,
        sampleSize: all.length,
        unit: ['model', 'models'],
        madeUp: data.madeUp,
        sampleNote: `${plural(Math.max(0, ...all.map((it) => it.option.cases)), 'case', 'cases')} for each model. The lines show the 95% range of each score`,
      };
    },
    plot: (data) => {
      const best = bestTradeOffs(data);
      const all = placed(data);
      const mark = ({ option, x, rate }: Placed): Mark => ({
        id: option.id,
        x,
        y: rate,
        low: option.low,
        high: option.high,
        name: option.name,
        count: option.cases,
        ...(best.has(option.id) ? { tone: 'good', note: 'best trade-off' } : {}),
      });
      const isRest = (it: Placed) => !best.has(it.option.id);
      return {
        kind: 'scatter',
        x: { label: words.axis, kind: 'number', domain: [0, 0], format: amount(data) },
        y: {
          label: 'Share of cases that pass',
          kind: 'number',
          format: (share) => formatShare(share),
        },
        series: [
          {
            id: 'best',
            name: 'Best trade-off',
            tone: 'good' as const,
            marks: all.filter((it) => !isRest(it)).map(mark),
          },
          {
            id: 'candidates',
            name: 'Other models',
            marks: all.filter((it) => isRest(it) && !it.option.isReference).map(mark),
          },
          {
            id: 'references',
            name: 'References',
            muted: true,
            marks: all.filter((it) => isRest(it) && it.option.isReference).map(mark),
          },
        ].filter((series) => series.marks.length > 0),
      };
    },
    behind: ({ mark }, data) => {
      const option = data.options.find((it) => it.id === mark.id);
      return option ? behind(option) : null;
    },
  });
}
