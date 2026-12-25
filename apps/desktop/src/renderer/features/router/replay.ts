/** What a replay found, in words. Each number says if it is known or estimated (RTR-11). */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural } from '@nexgile/ui';
import { percent } from './hard';
import { money } from './prices';
import { milliseconds } from './words';

export type Replay = Schemas['PolicyReplay'];
export type ReplayTask = Schemas['ReplayTaskView'];
export type Side = Schemas['ReplaySideView'];

/** One line of a cell: a number, and where it comes from. */
export interface Line {
  value: string;
  from: string;
}

function add(...amounts: Side['known_cost'][]): Side['known_cost'] {
  const sums = new Map<string, number>();
  for (const { amount_micros, currency } of amounts.flat()) {
    sums.set(currency, (sums.get(currency) ?? 0) + Number(amount_micros));
  }
  return [...sums].map(([currency, micros]) => ({ amount_micros: String(micros), currency }));
}

const inWords = (amounts: Side['known_cost']) => amounts.map(money).join(' + ');

const requests = (count: number) => plural(count, 'request', 'requests');

export function costLine(side: Side, answered: number): Line {
  const { known_cost: known, estimated_cost: estimated, without_cost: without } = side;
  if (answered === 0) return { value: 'Nothing', from: 'no request gets a model' };
  if (without === answered) return { value: 'Not known', from: 'the price is missing' };
  const all = add(known, estimated);
  const from =
    estimated.length === 0
      ? 'known'
      : known.length === 0
        ? 'estimated'
        : `${inWords(known)} known, ${inWords(estimated)} estimated`;
  return {
    value: all.length === 0 ? 'Nothing' : inWords(all),
    from: without > 0 ? `${from}, and ${requests(without)} without a price` : from,
  };
}

/** For example “−94%”. Null when the two amounts cannot be compared. */
export function costChange({ before: then, draft, refused }: ReplayTask): string | null {
  const before = add(then.known_cost, then.estimated_cost);
  const after = add(draft.known_cost, draft.estimated_cost);
  if (then.without_cost > 0 || draft.without_cost > 0 || refused > 0) return null;
  const [first] = before;
  if (first === undefined || before.length > 1 || after.length > 1) return null;
  if (after[0] !== undefined && after[0].currency !== first.currency) return null;
  return difference((Number(after[0]?.amount_micros ?? 0) / Number(first.amount_micros) - 1) * 100);
}

function difference(value: number): string {
  const rounded = Math.round(value);
  if (rounded === 0) return 'no change';
  return `${rounded > 0 ? '+' : '−'}${formatNumber(Math.abs(rounded))}%`;
}

export function timeLine(side: Side, answered: number): Line {
  if (side.p50_ms === null || side.p95_ms === null) {
    return { value: 'Not known', from: 'the model has answered too few requests' };
  }
  const { estimated_times: estimated, without_time: without } = side;
  const measured = answered - estimated - without;
  const from =
    estimated === 0
      ? 'known'
      : measured === 0
        ? 'estimated from other requests'
        : `${requests(measured)} known, ${formatNumber(estimated)} estimated`;
  return {
    value: `${milliseconds(side.p50_ms)}, ${milliseconds(side.p95_ms)}`,
    from: without > 0 ? `${from}, ${formatNumber(without)} not known` : from,
  };
}

export function qualityLine(side: Side, answered: number): Line {
  if (side.test_rate === null) {
    return { value: 'Not known', from: 'no test result for this task' };
  }
  return {
    value: percent(side.test_rate),
    from: side.without_tests > 0 ? `for ${requests(answered - side.without_tests)}` : '',
  };
}

/** What was left out, and why. */
export function leftOut(found: Replay): string[] {
  const notes = [];
  if (found.every > 1) {
    notes.push(
      `${requests(found.requests)} were answered in this time. Every ${ordinal(found.every)} one was replayed, evenly spread.`,
    );
  }
  if (found.without_answer > 0) {
    notes.push(
      `${requests(found.without_answer)} got no answer then, or nobody counted the tokens. They are left out.`,
    );
  }
  if (found.without_agent > 0) {
    notes.push(`${requests(found.without_agent)} came from an agent that is not there any more.`);
  }
  if (found.unknown_names > 0) {
    notes.push(
      `${requests(found.unknown_names)} named a task that the policy did not know then. The log does not keep such a word, so the draft cannot know it either.`,
    );
  }
  return notes;
}

function ordinal(count: number): string {
  const ends: Record<string, string> = { one: 'st', two: 'nd', few: 'rd', other: 'th' };
  return `${count}${ends[new Intl.PluralRules('en', { type: 'ordinal' }).select(count)]}`;
}
