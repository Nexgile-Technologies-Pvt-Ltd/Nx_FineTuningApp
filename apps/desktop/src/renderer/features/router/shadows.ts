/** A model that answers in shadow, in words (RTR-12). */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural, type Tone } from '@nexgile/ui';
import { errorWords } from './log';
import { money } from './prices';

export type Shadow = Schemas['ShadowView'];
export type ShadowChoices = Schemas['ShadowChoices'];
export type ShadowEstimate = Schemas['ShadowEstimateView'];

type Scores = Shadow['scores'];

export function stateOf(shadow: Shadow): { tone: Tone; words: string } {
  if (!shadow.is_active) return { tone: 'quiet', words: 'Ended' };
  if (shadow.problem !== null) return { tone: 'warn', words: 'No answers now' };
  return { tone: 'good', words: 'Running' };
}

const VERDICTS: Record<Scores['verdict'], { tone: Tone; words: string }> = {
  too_few: { tone: 'quiet', words: 'Too few pairs to say it' },
  better: { tone: 'good', words: 'The shadow is better' },
  worse: { tone: 'bad', words: 'The shadow is worse' },
  not_sure: { tone: 'info', words: 'The difference can be chance' },
};

export const verdictOf = (scores: Scores) => VERDICTS[scores.verdict];

const points = (value: number) =>
  `${value < 0 ? '−' : '+'}${formatNumber(Math.abs(value), { maximumFractionDigits: 1 })}`;

/** For example “between −18.4 and −1.2 points”. Null with too few pairs. */
export function differenceWords(scores: Scores): string | null {
  if (scores.difference_low === null || scores.difference_high === null) return null;
  return `With 95% certainty, the shadow differs by ${points(scores.difference_low)} to ${points(scores.difference_high)} points.`;
}

const SKIPPED: Record<string, string> = {
  'router.shadow_runs_a_tool':
    'The service itself would have run a tool, such as a web search. Only the real request may.',
  'router.shadow_too_busy': 'Too much was going on, and real requests come first.',
  'router.shadow_stopped': 'The shadow or the gateway was stopped before its turn.',
  'router.not_passed': 'The model had not passed the tests of this task.',
  'router.budget_unknown': 'There was no budget for it.',
  'router.region_not_allowed': 'A hard limit does not allow this region.',
  'router.kind_not_allowed': 'A hard limit does not allow this kind of model.',
};

export const skippedWords = (code: string) => SKIPPED[code] ?? errorWords(code);

/** What it costs beside the real answers to the same requests. */
export function costWords({ requests, real, shadow }: Shadow['costs'][number]): string {
  return `${money(shadow)} in shadow and ${money(real)} for the real answers, for the same ${plural(requests, 'request', 'requests')}`;
}

/** The one sentence that a person has to see before the start. */
export function addsWords(found: ShadowEstimate, percent: string): string {
  if (found.is_free) {
    return 'No answer of this model costs money for itself. It uses this computer or GPUs that you pay by the hour.';
  }
  if (found.currency === null) return 'The price of this model is not known.';
  if (found.requests === 0) {
    return 'Nobody asked for this task in the last days, so nobody can say what the shadow adds.';
  }
  if (found.cost_per_day === null)
    return 'No answer of this task has a known length, so nobody can say what the shadow adds.';
  const adds =
    found.adds_percent === null
      ? ''
      : `, ${formatNumber(found.adds_percent, { maximumFractionDigits: found.adds_percent < 10 ? 1 : 0 })}% more than the task costs now`;
  return `With ${percent}% of the requests, the shadow adds about ${money(found.cost_per_day)} a day${adds}.`;
}

/** It costs at least as much as the real answers. */
export const doubles = (found: ShadowEstimate) => (found.adds_percent ?? 0) >= 95;
