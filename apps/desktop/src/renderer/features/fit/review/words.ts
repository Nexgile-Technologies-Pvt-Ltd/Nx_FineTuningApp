/** Words of the screens that say whether an answer of the fit check was right. */
import type { Schemas } from '@nexgile/api-client';
import { formatCompact, formatMoney, formatNumber, plural, type Tone } from '@nexgile/ui';

export type Report = Schemas['FitReviewReport'];
export type Review = Schemas['FitReview'];
export type Details = Schemas['FitReviewDetails'];
export type Counts = Schemas['FitReviewCounts'];
type Test = Schemas['FitReviewTest'];

export const OUTCOMES: Record<Schemas['FitReviewOutcome'], { label: string; tone: Tone }> = {
  right: { label: 'Right', tone: 'good' },
  wrong: { label: 'Wrong', tone: 'bad' },
  cannot_be_judged: { label: 'Cannot be judged', tone: 'quiet' },
};
export const WAITING: { label: string; tone: Tone } = { label: 'Not checked yet', tone: 'info' };

export const GROUPS: Record<Counts['group'], { label: string; about: string }> = {
  kept: { label: 'Not overruled', about: 'Nobody decided against the answer.' },
  overruled: { label: 'Overruled', about: 'A named person let a run start in spite of a “no”.' },
  stopped_early: {
    label: 'Stopped early',
    about: 'The model line was archived, or its tuned model was taken back.',
  },
};

/** A percentage never stands without the number of cases that it is made of. */
export function shareOf({ right, wrong, percent }: Counts, least: number): string {
  const judged = right + wrong;
  if (percent !== null) return `${percent}% of ${plural(judged, 'case', 'cases')}`;
  return `No percentage: ${judged} of the ${least} cases that it needs`;
}

export const NOT_MEASURED = 'Not measured';

/** The three things that are compared, each with where it comes from. */
export function compared({ expected, measured }: Details) {
  const tokens = (value: string | null) =>
    value === null ? null : `${formatCompact(Number(value))} tokens a month`;
  const money = (amount: Schemas['Money'] | null) =>
    amount && `${formatMoney(Number(amount.amount_micros), amount.currency)} a month`;
  const saving = money(measured.saving);
  const tests = [measured.tuned, measured.option].filter((it): it is Test => it !== null);
  return [
    {
      id: 'quality',
      name: 'Quality',
      expected: [expected.quality],
      measured: tests.length > 0 ? tests.map(resultOf) : [NOT_MEASURED],
    },
    {
      id: 'volume',
      name: 'Volume',
      expected: [
        tokens(expected.volume) ?? 'Not known',
        expected.break_even !== null
          ? `Tuning pays back from ${tokens(expected.break_even)}.`
          : expected.has_break_even
            ? 'No volume would have paid back.'
            : '',
      ],
      measured: [tokens(measured.volume) ?? NOT_MEASURED, measured.volume_note],
    },
    {
      id: 'saving',
      name: 'Net saving',
      expected: [money(expected.saving) ?? 'Not known', expected.saving_note],
      measured: [
        saving === null ? NOT_MEASURED : `${BOUNDS[measured.bound]}${saving}`,
        measured.saving_note,
        measured.saving_months.length > 0 ? `Months: ${measured.saving_months.join(', ')}.` : '',
      ],
    },
  ];
}

const BOUNDS: Record<Schemas['FitReviewBound'], string> = {
  exact: '',
  at_most: 'At most ',
  at_least: 'At least ',
  unsure: 'About ',
};

function resultOf({ label, passed, cases, passes }: Test): string {
  const score = `${label}: ${formatNumber(passed)} of ${formatNumber(cases)} cases right`;
  if (passes === null) return `${score}. That is too little to say whether it passes.`;
  return `${score}. It ${passes ? 'passes' : 'fails'} the test.`;
}
