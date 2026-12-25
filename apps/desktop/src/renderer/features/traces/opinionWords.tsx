/** The words for what people and models think of an answer. */
import { formatNumber, JobStatusLabel, KeyValueList, plural, StatusLabel } from '@nexgile/ui';
import type { Added, Decision, Opinion, Outcome, Rewrite, Sender } from './answers';

export const OPINIONS: Record<Opinion, string> = {
  good: 'Good',
  bad: 'Bad',
  mixed: 'Not agreed',
};

export function OpinionLabel({ opinion }: { opinion: Opinion }) {
  const tone = opinion === 'good' ? 'good' : opinion === 'bad' ? 'bad' : 'warn';
  return <StatusLabel tone={tone}>{OPINIONS[opinion]}</StatusLabel>;
}

const DECISIONS: Record<Decision, string> = {
  waiting: 'Waits for you',
  accepted: 'Accepted',
  rejected: 'Rejected',
};

export function DecisionLabel({ state }: { state: Decision }) {
  const tone = state === 'accepted' ? 'good' : state === 'rejected' ? 'quiet' : 'info';
  return <StatusLabel tone={tone}>{DECISIONS[state]}</StatusLabel>;
}

const RUNS = {
  running: 'running',
  done: 'succeeded',
  failed: 'failed',
  cancelled: 'cancelled',
} as const;

export function RunLabel({ state }: { state: Rewrite['state'] }) {
  return <JobStatusLabel state={RUNS[state]} />;
}

type Outcomes = Partial<Record<Outcome, number>>;

/** Scores of people go from 0 to 1, and nobody thinks in decimals. */
export const scoreInWords = (score: number) => `${formatNumber(Math.round(score * 100))} of 100`;

export function whyUnusual(sender: Sender): string {
  const scores = plural(sender.scores, 'score', 'scores');
  if (sender.unusual === 'too_many') return `Gave feedback on very many answers. ${scores} so far.`;
  return sender.is_key
    ? `Nearly all scores that came with this key are the same. ${scores} so far.`
    : `All scores of this person are the same. ${scores} so far.`;
}

/** What became of the answers that a teacher wrote. */
export function writtenInWords(outcomes: Outcomes): string {
  const written = outcomes.written ?? 0;
  if (written === 0) return 'There is no new answer.';
  const parts = [
    outcomes.worse && `The judge found ${formatNumber(outcomes.worse)} worse than the first ones.`,
    outcomes.not_judged && `The judge did not compare ${formatNumber(outcomes.not_judged)}.`,
  ];
  return [`${plural(written, 'new answer', 'new answers')}.`, ...parts].filter(Boolean).join(' ');
}

const NOT_WRITTEN: Record<Exclude<Outcome, 'written' | 'worse' | 'not_judged'>, string> = {
  same: 'The teacher wrote the first answer again',
  already: 'This teacher has written one before',
  for_testing: 'The conversation is for testing, or kept out',
  no_text: 'It has a picture or a file, or a tool was called',
  too_long: 'Too long for the teacher',
  stays_here: 'Its texts may not leave your own systems',
  no_answer: 'The teacher gave no whole answer',
  gone: 'Deleted in the meantime',
};

/** Why other requests got no new answer, with how many. */
export function NotWrittenList({ outcomes }: { outcomes: Outcomes }) {
  const items = (Object.keys(NOT_WRITTEN) as Array<keyof typeof NOT_WRITTEN>)
    .filter((it) => outcomes[it])
    .map((it) => ({ label: NOT_WRITTEN[it], value: formatNumber(outcomes[it]) }));
  return items.length > 0 ? <KeyValueList items={items} /> : null;
}

const LEFT_OUT = {
  for_testing: 'for testing or kept out',
  no_row: 'with a picture, a file or nothing to compare with',
  model_not_allowed: 'from a model whose answers may not be used for training',
} as const;

export function addedInWords(added: Added): string {
  const left = (Object.keys(LEFT_OUT) as Array<keyof typeof LEFT_OUT>).flatMap((it) =>
    added.left_out[it] ? [`${formatNumber(added.left_out[it])} ${LEFT_OUT[it]}`] : [],
  );
  const said = `${plural(added.rows, 'answer is', 'answers are')} now in “${added.dataset_name}”.`;
  return left.length > 0 ? `${said} Left out: ${left.join(', ')}.` : said;
}
