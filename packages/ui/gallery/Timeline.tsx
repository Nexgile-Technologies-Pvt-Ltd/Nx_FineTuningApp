import SAMPLE from '../../../fixtures/timeline/line.json';
import { useMemo } from 'react';

import { formatShare, KeyValueList } from '../src';
import { defineTimeline, type Mark, Timeline } from '../src/charts';

const { timeline: LINE } = SAMPLE;
const DAY = 86_400_000;
const DAYS = { label: 'Day (UTC)', kind: 'time', days: true } as const;

/** A short one. The app has all four panels, on the page of a model line. */
const lineTimeline = defineTimeline<typeof LINE>({
  id: 'timeline',
  question: 'What happened before the quality fell?',
  headline: () => ({
    finding: 'The quality fell after v3 replaced v2',
    action: 'Open this change, and decide whether to go back.',
    tone: 'bad',
  }),
  source: (line, span) => ({
    name: 'Made-up numbers of fixtures/timeline',
    datasetVersion: null,
    timeRange: null,
    sampleSize: Math.round((span.to - span.from) / DAY),
    unit: ['day', 'days'],
    madeUp: line.is_sample_data,
  }),
  range: ({ since, until }) => ({ from: Date.parse(since), to: Date.parse(until) }),
  panels: ({ quality, savings, versions }) => [
    {
      id: 'quality',
      title: 'Quality',
      about: 'Live answers as good as those of the reference. The small numbers: scored answers.',
      begins: { at: Date.parse(quality.begins.at), why: quality.begins.reason },
      plot: {
        kind: 'line',
        x: DAYS,
        y: { label: 'As good as the reference', kind: 'number', format: formatShare },
        counted: ['scored answer', 'scored answers'],
        showCounts: true,
        series: versions
          .map(({ id, name }) => ({
            id,
            name,
            marks: quality.days
              .filter((day) => day.version_id === id)
              .map(
                (day, index, all): Mark => ({
                  id: `${id} ${day.until}`,
                  x: Date.parse(day.until) - DAY,
                  y: day.rate,
                  low: day.low,
                  high: day.high,
                  count: day.size,
                  apart: index > 0 && all[index - 1]?.group !== day.group,
                }),
              ),
          }))
          .filter(({ marks }) => marks.length > 0),
      },
    },
    {
      id: 'savings',
      title: 'Net savings',
      about: 'For each day.',
      plot: {
        kind: 'bar',
        x: DAYS,
        y: { label: 'Net savings', kind: 'number', format: (value) => `$${value.toFixed(3)}` },
        series: [
          {
            id: 'savings',
            name: 'Net savings',
            muted: true,
            marks: savings.days.map((day) => ({
              id: day.start,
              x: Date.parse(day.start),
              y: day.saving ? Number(day.saving.amount_micros) / 1e6 : null,
            })),
          },
        ],
      },
    },
  ],
  kinds: [
    { id: 'version', label: 'Versions', icon: 'archive' },
    { id: 'move', label: 'Moves of traffic', icon: 'arrowRight' },
    { id: 'policy', label: 'Policies', icon: 'check' },
    { id: 'price', label: 'Prices', icon: 'table' },
    { id: 'documents', label: 'Documents', icon: 'document' },
    { id: 'measure', label: 'What we compare with', icon: 'search' },
  ],
  moments: ({ changes }) =>
    changes.map(({ id, at, kind, title }) => ({ id, at: Date.parse(at), kind, title })),
  behind: (panel, { mark }) => (
    <KeyValueList items={[{ label: panel.title, value: String(mark.y) }]} />
  ),
  happened: ({ id }, { changes }) => {
    const change = changes.find((one) => one.id === id);
    return <KeyValueList items={[{ label: 'By', value: change?.by ?? 'nobody named' }]} />;
  },
});

export function TimelineExample() {
  const periods = useMemo(
    () => [
      { name: 'A', from: Date.UTC(2026, 9, 20), to: Date.UTC(2026, 10, 6) },
      { name: 'B', from: Date.UTC(2026, 10, 7), to: Date.UTC(2026, 10, 24) },
    ],
    [],
  );
  return <Timeline chart={lineTimeline} data={LINE} periods={periods} />;
}
