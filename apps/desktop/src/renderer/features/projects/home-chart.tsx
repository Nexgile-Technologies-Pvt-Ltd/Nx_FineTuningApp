/** What was paid and what the baseline would have cost, added up from day to day. */
import { formatDate, formatNumber, formatShare, plural } from '@nexgile/ui';
import { type ChartSpec, defineChart, type Mark } from '@nexgile/ui/charts';
import type { ReactNode } from 'react';
import {
  digitsFor,
  findingOf,
  hiddenCosts,
  isPartial,
  type HomeValue,
  micros,
  moneyIn,
  paidWords,
  rate,
  rateWords,
  tokensOf,
} from './home-words';

/** Everything that the picture needs to stand alone: the figures, the baseline and its price. */
export function pictureNote(value: HomeValue): string {
  const { total, prices, settings } = value;
  const share =
    value.routed_requests > 0
      ? `On tuned models: ${formatShare(value.tuned_requests / value.routed_requests)} of the requests`
      : null;
  const price = prices
    .filter((one) => one.price_id !== null)
    .map(
      (one) =>
        `${rate(one.input)} in and ${rate(one.output)} out for 1M tokens from ${formatDate(one.starts_on)}`,
    )
    .join(', then ');
  return [
    `Tokens: ${formatNumber(tokensOf(total))}`,
    `Cost: ${paidWords(total)}`,
    share,
    `Baseline: ${settings.baseline?.model ?? 'none'}, ${price}`,
    ...rateWords(settings),
    value.includes_tests ? 'Tests are included' : null,
    ...hiddenCosts(value).map((text) => text.replace(/\.$/, '')),
  ]
    .filter(Boolean)
    .join('. ');
}

function added(value: HomeValue, pick: 'did_cost' | 'would_cost', now: number): Mark[] {
  let sum = 0;
  return value.steps.map(({ first_day, last_day, start, sums }) => {
    sum += micros(sums[pick]);
    return {
      id: first_day,
      x: formatDate(last_day),
      // A day that is still ahead has no cost, and not the cost of the day before.
      y: Date.parse(start) > now ? null : sum,
      count: sums.requests,
    };
  });
}

export function savingsChart(
  behind: (step: string) => ReactNode,
  now: () => number = Date.now,
): ChartSpec<HomeValue> {
  return defineChart<HomeValue>({
    id: 'savings',
    question: 'Is it worth the money?',
    headline: (value) => {
      const found = findingOf(value);
      if (!found) return { finding: 'Nothing can be compared yet', action: null, tone: 'info' };
      if (found.tone === 'warn') {
        return { ...found, action: 'Open the savings, and look at the rows with a loss' };
      }
      return {
        ...found,
        action: isPartial(value) ? 'Check what these figures leave out' : null,
      };
    },
    source: (value) => ({
      name: 'The decision log of the router, the ledger and the price book',
      datasetVersion: null,
      timeRange: { from: value.period.start, to: value.period.end },
      sampleSize: value.total.compared,
      unit: ['compared request', 'compared requests'],
      madeUp: value.is_sample_data,
      sampleNote: pictureNote(value),
    }),
    plot: (value) => {
      const { saving, did_cost, would_cost } = value.total;
      const currency = saving?.currency ?? 'USD';
      const digits = digitsFor(Math.max(micros(did_cost), micros(would_cost)));
      return {
        kind: 'line',
        x: {
          label: value.period.kind === 'quarter' ? 'End of the week' : 'Day',
          kind: 'category',
        },
        y: {
          label: 'Cost since the start of the period',
          kind: 'number',
          format: (amount) => moneyIn(digits, { currency, amount_micros: String(amount) }),
        },
        series: [
          { id: 'paid', name: 'Paid', marks: added(value, 'did_cost', now()) },
          {
            id: 'baseline',
            name: `With ${value.settings.baseline?.model ?? 'the baseline'}`,
            muted: true,
            marks: added(value, 'would_cost', now()),
          },
        ],
      };
    },
    behind: ({ mark }) => (mark.id ? behind(mark.id) : null),
  });
}

export const requestsWords = (count: number): string => plural(count, 'request', 'requests');
