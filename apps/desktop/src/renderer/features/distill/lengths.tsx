/** Do the answers become longer and longer? They are shown against the rows of the experts. */
import { formatNumber, plural } from '@nexgile/ui';
import { type ChartSpec, defineChart, type Headline } from '@nexgile/ui/charts';
import { AnswersTable } from './AnswersTable';
import type { AnswersView, Run } from './data';

export interface LengthData {
  run: Run;
  lengths: NonNullable<AnswersView['lengths']>;
  experts: AnswersView['experts'];
}

const MANY = 1.5;

export function lengthsHeadline({ lengths, experts }: LengthData): Headline {
  const first = lengths.parts[0]?.typical ?? 0;
  const last = lengths.parts.at(-1)?.typical ?? 0;
  const most = experts?.most_characters ?? null;
  const against =
    experts && experts.typical_characters > 0
      ? `. A typical row of the experts has ${formatNumber(experts.typical_characters)}`
      : '';
  const now = `A typical answer has ${formatNumber(lengths.typical)} characters${against}`;
  if (last > first * MANY)
    return {
      finding: `The answers become longer: from ${formatNumber(first)} characters at the start to ${formatNumber(last)} at the end${against}`,
      action:
        most === null
          ? 'Add rows of experts, or choose a shorter longest answer, to set a limit.'
          : `Look at some of them. Those above ${formatNumber(most)} characters are left out.`,
      tone: 'warn',
    };
  if (experts && experts.long_characters > 0 && lengths.typical > experts.long_characters)
    return {
      finding: `${now}, and 90% of them have less than ${formatNumber(experts.long_characters)}`,
      action: 'Look at some answers. Ask for shorter ones in the prompts if they say too much.',
      tone: 'warn',
    };
  return { finding: now, action: null, tone: 'info' };
}

export function lengthsChart(runId: string): ChartSpec<LengthData> {
  const name = ({ first, last }: LengthData['lengths']['parts'][number]) =>
    first === last ? formatNumber(first) : `${formatNumber(first)}–${formatNumber(last)}`;
  return defineChart<LengthData>({
    id: 'teacher-answer-lengths',
    question: 'Do the answers become longer and longer?',
    headline: lengthsHeadline,
    source: ({ run, lengths }) => ({
      name: `Answers of ${run.teacher_name}`,
      datasetVersion: null,
      timeRange: null,
      sampleSize: lengths.answers,
      unit: ['answer', 'answers'],
      madeUp: run.sample,
    }),
    plot: ({ lengths, experts }) => ({
      kind: 'line',
      x: { label: 'Prompts, by number', kind: 'category' },
      y: { label: 'Typical length in characters', kind: 'number' },
      series: [
        {
          id: 'answers',
          name: 'Half of the answers are shorter',
          marks: lengths.parts.map((part) => ({ x: name(part), y: part.typical })),
        },
      ],
      references: experts
        ? [
            {
              axis: 'y' as const,
              at: experts.typical_characters,
              label: `Typical expert row ${formatNumber(experts.typical_characters)}`,
            },
            ...(experts.most_characters === null
              ? []
              : [
                  {
                    axis: 'y' as const,
                    at: experts.most_characters,
                    label: `Limit ${formatNumber(experts.most_characters)}`,
                  },
                ]),
          ]
        : [],
    }),
    behind: ({ index }, { lengths }) => {
      const part = lengths.parts[index];
      if (!part) return null;
      return (
        <div className="nx-stack">
          <p>
            All answers to {plural(part.last - part.first + 1, 'prompt', 'prompts')} of this part.
          </p>
          <AnswersTable runId={runId} filter={{ first: part.first, last: part.last }} />
        </div>
      );
    },
  });
}
