/**
 * One made-up chart of each kind, for the tests of the kit. The gallery has the
 * same kinds with a screen around them.
 */
import { defineChart, type Plot } from './types';

export const SAMPLE_SOURCE = {
  name: 'Made-up numbers',
  datasetVersion: 'Sample version 3',
  timeRange: { from: '2026-12-01T08:00:00Z', to: '2026-12-01T10:30:00Z' },
  sampleSize: 5000,
  unit: ['row', 'rows'],
  madeUp: true,
} as const;

const percent = (value: number) => `${Math.round(value * 1000) / 10}%`;

export const SAMPLE_PLOTS: Record<string, Plot> = {
  line: {
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Loss', kind: 'number' },
    series: [
      {
        id: 'validation',
        name: 'Validation',
        marks: [
          { x: 0, y: 1.9 },
          { x: 100, y: 1.2 },
          { x: 200, y: null },
          { x: 300, y: 0.88, tone: 'good', note: 'best' },
          { x: 400, y: 0.95 },
        ],
      },
      {
        id: 'training',
        name: 'Training',
        muted: true,
        marks: [
          { x: 0, y: 1.85 },
          { x: 100, y: 1.1 },
          { x: 200, y: 0.9 },
          { x: 300, y: 0.7 },
          { x: 400, y: 0.55 },
        ],
      },
    ],
    references: [{ axis: 'x', at: 300, label: 'Best checkpoint 300' }],
  },
  bar: {
    kind: 'bar',
    x: { label: 'Tokens per row', kind: 'category' },
    y: { label: 'Rows', kind: 'number' },
    series: [
      {
        id: 'rows',
        name: 'Rows',
        marks: [
          { x: 'up to 1K', y: 4010, tone: 'muted' },
          { x: 'up to 2K', y: 840, tone: 'muted' },
          { x: 'up to 4K', y: 150, note: 'will be cut' },
        ],
      },
    ],
    references: [{ axis: 'x', at: 1.5, label: 'Cut-off 2,048' }],
  },
  stacked: {
    kind: 'bar',
    horizontal: true,
    stacked: true,
    x: { label: 'Kind of value', kind: 'category' },
    y: { label: 'Memory in GB', kind: 'number' },
    series: [
      {
        id: 'weights',
        name: 'Weights',
        marks: [
          { x: 'Estimate', y: 5 },
          { x: 'Measured', y: 5.1 },
        ],
      },
      {
        id: 'cache',
        name: 'Cache',
        marks: [
          { x: 'Estimate', y: 8 },
          { x: 'Measured', y: 7.5 },
        ],
      },
    ],
    references: [{ axis: 'y', at: 24, label: 'Card limit 24 GB' }],
  },
  interval: {
    kind: 'interval',
    horizontal: true,
    x: { label: 'Slice', kind: 'category' },
    y: { label: 'Score', kind: 'number', format: percent },
    series: [
      {
        id: 'score',
        name: 'Score',
        marks: [
          {
            x: 'Triage',
            y: 0.98,
            low: 0.961,
            high: 0.99,
            count: 400,
            tone: 'good',
            note: 'passes',
          },
          {
            x: 'Spanish',
            y: 0.91,
            low: 0.838,
            high: 0.952,
            count: 100,
            tone: 'warn',
            note: 'undecided',
          },
          {
            x: 'Letters',
            y: 1,
            low: 0.438,
            high: 1,
            count: 3,
            tone: 'muted',
            note: 'not enough cases',
          },
        ],
      },
    ],
    references: [{ axis: 'y', at: 0.9, label: 'Floor 90%' }],
  },
  scatter: {
    kind: 'scatter',
    x: { label: 'Cost', kind: 'number' },
    y: { label: 'Score', kind: 'number', format: percent },
    series: [
      {
        id: 'candidates',
        name: 'Candidates',
        marks: [
          { x: 0.4, y: 0.93, name: 'A' },
          { x: 0.9, y: 0.94, name: 'B' },
        ],
      },
      {
        id: 'references',
        name: 'References',
        muted: true,
        marks: [{ x: 4.2, y: 0.96, name: 'Large' }],
      },
    ],
  },
};

export const sampleChart = defineChart<Plot>({
  id: 'sample',
  question: 'What does the sample show?',
  headline: () => ({ finding: 'The sample shows a finding', action: 'Look at it.', tone: 'info' }),
  source: () => SAMPLE_SOURCE,
  plot: (plot) => plot,
  behind: () => null,
});
