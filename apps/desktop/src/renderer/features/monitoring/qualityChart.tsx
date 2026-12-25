/** How many live answers are as good as those of the reference, day by day (MON-3). */
import { formatShare, KeyValueList, plural } from '@nexgile/ui';
import { defineChart } from '@nexgile/ui/charts';
import { daysWords, type Point, PointLabel, type Start } from './traffic';

export interface QualityData {
  lineName: string;
  /** Of one version, the oldest first. */
  points: readonly Point[];
  start: Start | null;
  madeUp: boolean;
}

const lastDay = (point: Point) => Date.parse(point.until);

export const qualityChart = defineChart<QualityData>({
  id: 'live-quality',
  question: 'Are the answers to real users still as good as at the start?',
  headline: ({ points }) => {
    const last = points.at(-1);
    if (last?.rate == null) {
      return { finding: 'There is no scored answer yet', action: null, tone: 'info' };
    }
    if (last.state === 'not_run') {
      return {
        finding: 'The newest answers were not scored, so nobody knows how good they are',
        action: 'Repair what stopped the scoring.',
        tone: 'bad',
      };
    }
    const now = `${formatShare(last.rate)} of ${plural(last.size, 'answer', 'answers')} are as good as those of the reference`;
    if (last.start_rate == null) return { finding: now, action: null, tone: 'info' };
    const worse = last.state === 'changed';
    return {
      finding: `${now}, and it was ${formatShare(last.start_rate)} at the start`,
      action: worse
        ? 'Look at the questions of these days, or go back to the version before.'
        : null,
      tone: worse ? 'bad' : 'info',
    };
  },
  source: ({ lineName, points, madeUp }) => {
    const [first, last] = [points[0], points.at(-1)];
    return {
      name: `Live answers of ${lineName}, ${last?.version_name ?? ''}`,
      datasetVersion: null,
      timeRange: first && last ? { from: first.since, to: last.until } : null,
      sampleSize: last?.size ?? 0,
      unit: ['answer', 'answers'],
      madeUp,
      sampleNote: 'Each point holds all scored answers of the 7, 14 or 28 days before it.',
    };
  },
  plot: ({ points, start }) => ({
    kind: 'interval',
    x: { label: 'Up to this day', kind: 'time' },
    y: { label: 'Share of answers as good as the reference', kind: 'number', format: formatShare },
    series: [
      {
        id: 'quality',
        name: 'As good as the reference',
        marks: points.map((point) => ({
          id: point.until,
          x: lastDay(point),
          y: point.state === 'not_run' ? null : (point.rate ?? null),
          low: point.low ?? null,
          high: point.high ?? null,
          count: point.size,
          tone: point.state === 'changed' ? ('bad' as const) : ('normal' as const),
          ...(point.state === 'changed' ? { note: 'clearly worse' } : {}),
          ...(point.state === 'not_run' ? { note: 'not scored' } : {}),
          ...(point.state === 'not_enough_data' ? { note: 'not enough data' } : {}),
        })),
      },
    ],
    references:
      start?.rate == null
        ? []
        : [{ axis: 'y', at: start.rate, label: `Start ${formatShare(start.rate)}` }],
  }),
  behind: ({ index }, { points }) => {
    const point = points[index];
    return (
      point && (
        <KeyValueList
          items={[
            { label: 'Days', value: daysWords(point.since, point.until) },
            { label: 'Outcome', value: <PointLabel point={point} /> },
            { label: 'What it says', value: point.reason },
          ]}
        />
      )
    );
  },
});
