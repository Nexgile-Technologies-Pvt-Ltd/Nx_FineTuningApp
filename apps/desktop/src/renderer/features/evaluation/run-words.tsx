/** The words for runs, scores and comparisons, so that each screen says the same. */
import type { Schemas } from '@nexgile/api-client';
import { formatShare, plural, StatusLabel, type Tone } from '@nexgile/ui';

export type Run = Schemas['EvaluationRun'];
export type RunInfo = Schemas['RunInfo'];
export type RunReport = Schemas['RunReport'];
export type Score = Schemas['Score'];
export type Interval = Schemas['Interval'];
export type Comparison = Schemas['PairedComparison'];
export type Reference = Schemas['ReferenceResult'];
export type SliceResult = Schemas['SliceResult'];

const UNFINISHED: ReadonlySet<Run['state']> = new Set(['queued', 'running', 'paused']);

export const isUnfinished = (run: Run) => UNFINISHED.has(run.state);
/** A paused run does nothing, so there is nothing to follow. */
export const isWorking = (run: Run) => run.state === 'queued' || run.state === 'running';

export const SUBJECT_WORDS: Record<Schemas['SubjectKind'], string> = {
  version: 'Version of this model line',
  stock_model: 'Model from the catalogue, not tuned',
  hosted_model: 'Model at an outside provider',
  prompt: 'Model with its own instructions',
  retrieval: 'Model that gets passages from your documents',
};

/** "46 of 50 passed". */
export const passedWords = (score: Score) => `${score.passed} of ${score.cases} passed`;

/** "between 80.8% and 97.8%", or the reason why there is none. */
export function rangeWords(interval: Interval | null): string {
  if (!interval) return 'No range, because there are no cases';
  return `Between ${formatShare(interval.low)} and ${formatShare(interval.high)}, with ${formatShare(interval.confidence)} confidence`;
}

const DIFFERENCE: Record<Comparison['difference'], { tone: Tone; words: string }> = {
  better: { tone: 'good', words: 'Better' },
  worse: { tone: 'bad', words: 'Worse' },
  no_clear_difference: { tone: 'quiet', words: 'No clear difference' },
  not_enough_cases: { tone: 'warn', words: 'Not enough cases' },
  not_comparable: { tone: 'warn', words: 'Cannot be compared' },
};

export function DifferenceLabel({ comparison }: { comparison: Comparison | null | undefined }) {
  if (!comparison) return <StatusLabel tone="quiet">Not available</StatusLabel>;
  const { tone, words } = DIFFERENCE[comparison.difference];
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

/** "3 fixed, 1 broken", the two numbers that decide a comparison. */
export const changesWords = (comparison: Comparison) =>
  `${comparison.fixed} fixed, ${comparison.broken} broken`;

export const casesWords = (count: number) => plural(count, 'case', 'cases');
