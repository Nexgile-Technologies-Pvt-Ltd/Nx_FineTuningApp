/** Does the student come closer to its teacher while it learns? Live, from the scores (VIS-12). */
import { formatNumber, formatShare, KeyValueList } from '@nexgile/ui';
import {
  type ChartSpec,
  defineChart,
  type Headline,
  type Mark,
  SAME_FIRST_CHOICE,
} from '@nexgile/ui/charts';
import type { Run, Scoring } from './data';

export interface FollowsData {
  run: Run;
  scoring: Scoring;
}

type Point = Scoring['steps'][number];
type Known = Point & { same: number };

/** So little is not called a change (proposed). */
const NOTABLE = 0.01;

const known = (points: readonly Point[]) =>
  points.filter((it): it is Known => it.same !== null).toSorted((a, b) => a.step - b.step);

export function followsHeadline({ scoring }: FollowsData): Headline {
  const checks = known(scoring.checks);
  // The checks ask the same questions each time. The steps ask others, so they go up and down.
  const points = checks.length > 1 ? checks : known(scoring.steps);
  const [first, last] = [points[0], points.at(-1)];
  if (!first || !last) return { finding: 'There are no scores yet', action: null, tone: 'quiet' };
  const now = `${formatShare(last.same)} at step ${formatNumber(last.step)}`;
  if (points.length === 1)
    return {
      finding: `Student and teacher choose the same next word for ${now}`,
      action: null,
      tone: 'info',
    };
  const change = last.same - first.same;
  if (change >= NOTABLE)
    return {
      finding: `The student comes closer to its teacher: the same next word for ${formatShare(first.same)} at step ${formatNumber(first.step)}, and for ${now}`,
      action: null,
      tone: 'good',
    };
  const ended = scoring.training_state !== 'running' && scoring.training_state !== 'queued';
  return {
    finding: `The student ${change <= -NOTABLE ? 'moves away from' : 'does not come closer to'} its teacher: the same next word for ${formatShare(first.same)} at step ${formatNumber(first.step)}, and for ${now}`,
    action: ended
      ? 'Try another learning rate, or let the teacher write the answers.'
      : 'Wait for the next checks. If it stays so, cancel, and try another learning rate.',
    tone: 'warn',
  };
}

export const followsChart: ChartSpec<FollowsData> = defineChart<FollowsData>({
  id: 'student-follows-teacher',
  question: 'Does the student come closer to its teacher while it learns?',
  headline: followsHeadline,
  source: ({ run, scoring }) => ({
    name: `Training of “${run.name}”`,
    datasetVersion: null,
    timeRange: null,
    sampleSize: scoring.step,
    unit: ['step', 'steps'],
    madeUp: scoring.sample,
    sampleNote: [
      SAME_FIRST_CHOICE.meaning,
      'The words are those that the student wrote at this step. Agreement is not quality, so only the test says whether the student got better',
    ],
  }),
  plot: ({ scoring }) => ({
    kind: 'line',
    x: { label: 'Training step', kind: 'number', format: (step) => formatNumber(step) },
    y: {
      label: SAME_FIRST_CHOICE.name,
      kind: 'number',
      domain: [0, 1],
      format: (value) => formatShare(value),
    },
    series: [
      {
        id: 'steps',
        name: 'On the prompts of each step',
        muted: true,
        marks: scoring.steps.map((it): Mark => ({ x: it.step, y: it.same })),
      },
      ...(scoring.checks.length > 0
        ? [
            {
              id: 'checks',
              name: 'On prompts that it does not learn from',
              colour: 0,
              marks: scoring.checks.map(
                (it): Mark => ({
                  x: it.step,
                  y: it.same,
                  ...(it.step === scoring.result_step
                    ? { tone: 'good', note: 'this student was kept' }
                    : {}),
                }),
              ),
            },
          ]
        : []),
    ],
  }),
  behind: ({ series, index }, { scoring }) => {
    const point = (series.id === 'checks' ? scoring.checks : scoring.steps)[index];
    if (!point) return null;
    return (
      <KeyValueList
        items={[
          { label: 'Training step', value: formatNumber(point.step) },
          {
            label: SAME_FIRST_CHOICE.name,
            value: point.same === null ? 'no data' : formatShare(point.same),
          },
          {
            label: 'Answers that ended in a loop',
            value: point.repeats === null ? 'no data' : formatShare(point.repeats),
          },
        ]}
      />
    );
  },
});
