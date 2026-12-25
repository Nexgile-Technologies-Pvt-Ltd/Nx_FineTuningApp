/** What the test of a confidence value found, in words (RTR-14). */
import type { Schemas } from '@nexgile/api-client';
import { formatNumber, plural, type Tone } from '@nexgile/ui';

export type HardCases = Schemas['HardCasesView'];
export type TaskShare = Schemas['HardCaseTask'];
export type Confidence = Schemas['ConfidenceView'];
export type ConfidenceTest = Schemas['ConfidenceTest'];
export type Numbers = Schemas['ConfidenceNumbers'];

export interface Checked {
  task: string;
  least: number | null;
  model: Schemas['ConfidenceModel'];
}

const SIGNS: Record<string, string> = {
  failed_check: 'something wrong with the answer',
  low_confidence: 'the model was unsure',
  unfamiliar: 'an unfamiliar question',
};

/** “3 times the model was unsure, 1 time an unfamiliar question”, the most frequent first. */
export function signsOf({ signals }: TaskShare): string[] {
  return Object.entries(signals)
    .filter(([, count]) => count > 0)
    .sort(([, one], [, other]) => other - one)
    .map(([sign, count]) => `${formatNumber(count)} × ${SIGNS[sign] ?? sign}`);
}

/** Why some requests with a sign did not get an answer from the stronger model. */
export function othersOf(share: TaskShare): string[] {
  return [
    share.not_allowed > 0 &&
      `${formatNumber(share.not_allowed)} stayed, because the stronger model was not allowed.`,
    share.failed > 0 &&
      `${formatNumber(share.failed)} stayed, because the stronger model gave no answer.`,
    share.waiting > 0 &&
      `${formatNumber(share.waiting)} had their answer already, so the next question goes there.`,
  ].filter((words) => words !== false);
}

export function percentOf(value: number): string {
  return `${formatNumber(value, { maximumFractionDigits: 1 })}%`;
}

export function resultOf(test: ConfidenceTest): { tone: Tone; words: string; why: string } {
  if (test.state === 'running') {
    return { tone: 'info', words: 'The test runs', why: 'It is in the list of jobs, too.' };
  }
  if (test.state === 'failed') {
    const why = [test.problem, test.next_step].filter(Boolean).join(' ');
    return { tone: 'bad', words: 'The test ended early', why };
  }
  if (test.says_confidence === false) {
    return {
      tone: 'warn',
      words: 'No such value',
      why: 'This model or its service does not say how sure it is. A rule never finds this sign then.',
    };
  }
  const { numbers } = test;
  if (!numbers || numbers.verdict === 'too_few') {
    const [right, wrong] = [numbers?.right ?? 0, numbers?.wrong ?? 0];
    return {
      tone: 'quiet',
      words: 'Too few answers to say it',
      why: `${plural(wrong, 'answer was', 'answers were')} wrong, and ${formatNumber(right)} right. It takes at least 10 of each.`,
    };
  }
  const how = `Of one wrong and one right answer, the model was less sure of the wrong one in ${percentOf(numbers.ranks_right_percent ?? 0)} of the cases. 50% is a coin toss.`;
  return numbers.verdict === 'useful'
    ? { tone: 'good', words: 'It shows mistakes', why: how }
    : {
        tone: 'warn',
        words: 'It means little',
        why: `${how} Take another sign for this model.`,
      };
}
