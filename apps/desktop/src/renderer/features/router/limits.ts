/** The limits of a move (RTR-13): types, words, and the rows of the form. */
import type { Schemas } from '@nexgile/api-client';
import {
  formatDateTime,
  formatDuration,
  formatNumber,
  NO_VALUE,
  parseNumber,
  plural,
  type Tone,
} from '@nexgile/ui';
import { money } from './prices';

export type Limit = Schemas['RolloutLimitView'];
export type LimitValues = Schemas['RolloutLimitValues'];
export type LimitProposal = Schemas['RolloutProposal'];
type Kind = LimitValues['kind'];
type LimitAction = LimitValues['action'];

const MAX_REQUESTS = 1000;
const MAX_MINUTES = 1440;

export const KINDS: Record<Kind, string> = {
  quality: 'Quality',
  errors: 'Errors',
  time: 'Time',
  cost: 'Cost',
};

export const ACTIONS: Record<LimitAction, string> = {
  hold: 'Hold the step',
  step_back: 'Go back one step',
  to_start: 'Go back to the start',
};

/** 1,850 milliseconds become "1.85 s", and longer times "2 min 5 s". */
export function seconds(ms: number): string {
  return ms < 60_000
    ? `${formatNumber(ms / 1000, { maximumSignificantDigits: 3 })}\u00a0s`
    : formatDuration(ms / 1000);
}

const share = (value: number) => `${formatNumber(value, { maximumFractionDigits: 1 })}%`;

export function limitWords(limit: LimitValues): string {
  if (limit.kind === 'time') return `95% of the answers within ${seconds(limit.milliseconds ?? 0)}`;
  if (limit.kind === 'cost') return `At most ${money(limit.cost)} for each request`;
  return limit.kind === 'quality'
    ? `At least ${share(limit.percent ?? 0)} good answers`
    : `At most ${share(limit.percent ?? 0)} errors`;
}

export function measuredWords(limit: Limit): string {
  if (limit.measured_requests === 0) return NO_VALUE;
  if (limit.kind === 'time') {
    return limit.measured_milliseconds === null ? NO_VALUE : seconds(limit.measured_milliseconds);
  }
  if (limit.kind === 'cost') return money(limit.measured_cost);
  return limit.measured_percent === null ? NO_VALUE : share(limit.measured_percent);
}

export function limitState(limit: Limit): { tone: Tone; words: string } {
  if (limit.state === 'kept') return { tone: 'good', words: 'Kept' };
  if (limit.state === 'not_measured') return { tone: 'warn', words: 'Cannot be measured' };
  if (limit.state === 'over') {
    const since = limit.over_since ? ` since ${formatDateTime(limit.over_since)}` : '';
    const passed = limit.kind === 'quality' ? 'Below the limit' : 'Over the limit';
    return { tone: 'bad', words: passed + since };
  }
  const { measured_requests: measured, min_requests: least } = limit;
  return {
    tone: 'quiet',
    words: `Too few: ${formatNumber(measured)} of ${formatNumber(least)}`,
  };
}

/** For example "After 10 minutes: hold the step". */
export function actionWords({ minutes, action }: LimitValues): string {
  const after = minutes === 0 ? 'At once' : `After ${plural(minutes, 'minute', 'minutes')}`;
  return `${after}: ${ACTIONS[action].toLowerCase()}`;
}

// The form. A person writes seconds and whole amounts of money.

export interface LimitRow {
  kind: Kind;
  isOn: boolean;
  value: string;
  currency: string;
  action: LimitAction;
  requests: string;
  minutes: string;
  sample: string;
  budget: string;
}

const short = (value: number) => (value > 0 ? String(Number(value.toPrecision(3))) : '');

export function whyNoLimit(kind: Kind, proposal: LimitProposal): string | null {
  if (kind === 'cost') return proposal.cost_problem;
  if (kind !== 'quality' || proposal.scoring_problem === null) return null;
  return [proposal.scoring_problem, proposal.scoring_next_step].filter(Boolean).join(' ');
}

/** Everything that costs nothing to measure is chosen, and a person can take it away. */
export function rowsOf(proposal: LimitProposal): LimitRow[] {
  return proposal.limits.map((limit) => {
    const value = {
      quality: limit.percent ?? 0,
      errors: limit.percent ?? 0,
      time: (limit.milliseconds ?? 0) / 1000,
      cost: Number(limit.cost?.amount_micros ?? 0) / 1_000_000,
    }[limit.kind];
    const costsNothing = limit.kind === 'cost' && proposal.cost_currency === null;
    return {
      kind: limit.kind,
      isOn:
        limit.kind !== 'quality' &&
        value > 0 &&
        !costsNothing &&
        whyNoLimit(limit.kind, proposal) === null,
      value: short(value),
      currency: limit.cost?.currency ?? proposal.cost_currency ?? 'USD',
      action: limit.action,
      requests: String(limit.min_requests),
      minutes: String(limit.minutes),
      sample: String(limit.sample_percent ?? 20),
      budget: '',
    };
  });
}

function isWhole(text: string, least: number, most: number): boolean {
  const value = parseNumber(text);
  return value !== null && Number.isInteger(value) && value >= least && value <= most;
}

/** What is wrong with the first limit that has a mistake. */
export function wrongLimits(rows: readonly LimitRow[]): string | null {
  for (const row of rows.filter((one) => one.isOn)) {
    const value = parseNumber(row.value);
    const name = KINDS[row.kind];
    const isShare = row.kind === 'quality' || row.kind === 'errors';
    // No error at all is a limit. No good answer at all is none.
    if (value === null || value < 0 || (value === 0 && row.kind !== 'errors')) {
      return `${name}: enter a number above 0.`;
    }
    if (isShare && value > 100) return `${name}: enter a share of 100% at most.`;
    if (!isWhole(row.requests, 1, MAX_REQUESTS)) {
      return `${name}: enter a whole number of requests, from 1 to ${MAX_REQUESTS}.`;
    }
    if (!isWhole(row.minutes, 0, MAX_MINUTES)) {
      return `${name}: enter whole minutes, from 0 to ${MAX_MINUTES}.`;
    }
    if (row.kind !== 'quality') continue;
    if (!isWhole(row.sample, 1, 100)) return `${name}: score a share from 1% to 100%.`;
    if (!((parseNumber(row.budget) ?? 0) > 0)) {
      return `${name}: enter what the scores may cost at most.`;
    }
  }
  return null;
}

export function limitsOf(rows: readonly LimitRow[]): LimitValues[] {
  const amount = (text: string, currency: string) => ({
    amount_micros: String(Math.round((parseNumber(text) ?? 0) * 1_000_000)),
    currency,
  });
  return rows
    .filter((row) => row.isOn)
    .map((row) => {
      const value = parseNumber(row.value) ?? 0;
      const isQuality = row.kind === 'quality';
      return {
        kind: row.kind,
        percent: isQuality || row.kind === 'errors' ? value : null,
        milliseconds: row.kind === 'time' ? value * 1000 : null,
        cost: row.kind === 'cost' ? amount(row.value, row.currency) : null,
        action: row.action,
        min_requests: Number(parseNumber(row.requests)),
        minutes: Number(parseNumber(row.minutes)),
        sample_percent: isQuality ? Number(parseNumber(row.sample)) : null,
        budget: isQuality ? amount(row.budget, row.currency) : null,
      };
    });
}
