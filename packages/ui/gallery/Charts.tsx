import { useMemo, useState } from 'react';

import {
  Button,
  type Column,
  DataTable,
  formatNumber,
  formatShare,
  SampleDataNotice,
} from '../src';
import {
  Chart,
  ChartServicesProvider,
  type ChartSource,
  defineChart,
  type Mark,
  shareDifference,
  shareInterval,
} from '../src/charts';
import { type SampleRow, sampleRow } from './data';

const SOURCE: ChartSource = {
  name: 'Made-up numbers for the gallery',
  datasetVersion: 'Sample: Claims triage, version 3',
  timeRange: { from: '2026-12-01T08:00:00Z', to: '2026-12-01T10:30:00Z' },
  sampleSize: 5000,
  unit: ['row', 'rows'],
  madeUp: true,
};

const ROW_COLUMNS: Array<Column<SampleRow>> = [
  { id: 'question', header: 'Question', cell: (row) => row.question, minWidth: 14, grow: 3 },
  { id: 'category', header: 'Category', cell: (row) => row.category },
  { id: 'tokens', header: 'Tokens', cell: (row) => formatNumber(row.tokens), align: 'end' },
];

/** Every chart has to say which rows are behind a mark. */
function rowsBehind(first: number, count: number) {
  return (
    <DataTable
      label="Rows behind the mark"
      columns={ROW_COLUMNS}
      rows={Array.from({ length: Math.min(count, 500) }, (_, index) => sampleRow(first + index))}
      rowId={(row) => row.id}
    />
  );
}

// 1. A line: change over steps.
interface Loss {
  steps: Array<{ step: number; training: number | null; validation: number | null }>;
}
const LOSS: Loss = {
  steps: [
    [0, 1.9, 1.92],
    [100, 1.32, 1.38],
    [200, 1.05, 1.14],
    [300, 0.9, 1.02],
    [400, 0.8, 0.95],
    [500, 0.72, 0.91],
    [600, 0.65, 0.89],
    [700, 0.59, 0.88],
    [800, 0.54, 0.9],
    [900, 0.5, 0.93],
    [1000, 0.46, 0.97],
  ].map(([step, training, validation]) => ({
    step: step as number,
    training: training as number,
    validation: validation as number,
  })),
};

const lossChart = defineChart<Loss>({
  id: 'sample-loss',
  question: 'When should training stop?',
  headline: () => ({
    finding: 'At step 700, before validation loss rose',
    action: 'Use the checkpoint of step 700.',
    tone: 'warn',
  }),
  source: () => ({ ...SOURCE, sampleSize: 11, unit: ['measured step', 'measured steps'] }),
  plot: (data) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Loss', kind: 'number' },
    series: [
      {
        id: 'validation',
        name: 'Validation',
        marks: data.steps.map((s) => ({
          x: s.step,
          y: s.validation,
          ...(s.step === 700 ? { tone: 'good' as const, note: 'lowest' } : {}),
        })),
      },
      {
        id: 'training',
        name: 'Training',
        muted: true,
        marks: data.steps.map((s) => ({ x: s.step, y: s.training })),
      },
    ],
    references: [{ axis: 'x', at: 700, label: 'Best checkpoint, step 700' }],
  }),
  behind: ({ mark }) => rowsBehind(Number(mark.x), 40),
});

// 2. Bars: how many rows have which length.
const LENGTHS: Array<[string, number]> = [
  ['up to 256', 620],
  ['up to 512', 1480],
  ['up to 1K', 1910],
  ['up to 2K', 840],
  ['up to 4K', 130],
  ['up to 8K', 20],
];
const lengthChart = defineChart<Array<[string, number]>>({
  id: 'sample-lengths',
  question: 'Will long rows be cut off?',
  headline: () => ({
    finding: '150 of 5,000 rows are longer than 2,048 tokens',
    action: 'Raise the limit, or shorten these rows.',
    tone: 'warn',
  }),
  source: () => SOURCE,
  plot: (data) => ({
    kind: 'bar',
    x: { label: 'Tokens per row', kind: 'category' },
    y: { label: 'Rows', kind: 'number' },
    series: [
      {
        id: 'rows',
        name: 'Rows',
        marks: data.map(([x, y], index) => ({
          x,
          y,
          ...(index < 4 ? { tone: 'muted' as const } : { note: 'will be cut' }),
        })),
      },
    ],
    references: [{ axis: 'x', at: 3.5, label: 'Cut-off 2,048' }],
  }),
  behind: ({ index, mark }) => rowsBehind(index * 1000, mark.y ?? 0),
});

// 3. Parts of a whole against a limit.
const PARTS = [
  ['Weights, 4-bit', 5, 5.1],
  ['Activations', 7, 6.4],
  ['Cache', 1, 1.3],
  ['Optimiser', 0.4, 0.4],
  ['Adapters', 0.2, 0.2],
  ['Gradients', 0.2, 0.2],
] as const;
const memoryChart = defineChart<typeof PARTS>({
  id: 'sample-memory',
  question: 'Will it fit the GPU?',
  headline: () => ({ finding: 'Yes: 13.8 of 24 GB', action: null, tone: 'good' }),
  source: () => ({ ...SOURCE, sampleSize: 1, unit: ['run', 'runs'] }),
  plot: (data) => ({
    kind: 'bar',
    horizontal: true,
    stacked: true,
    x: { label: 'Kind of value', kind: 'category' },
    y: { label: 'GPU memory in GB', kind: 'number', format: (v) => formatNumber(v) },
    series: data.map(([name, estimate, measured]) => ({
      id: name,
      name,
      marks: [
        { x: 'Estimate', y: estimate },
        { x: 'Measured', y: measured },
      ],
    })),
    references: [{ axis: 'y', at: 24, label: 'Card limit 24 GB' }],
  }),
  behind: () => rowsBehind(0, 6),
});

// 4. Values with their uncertainty against a gate.
const SLICES = [
  { name: 'Triage', passed: 392, total: 400 },
  { name: 'Fraud flags', passed: 193, total: 200 },
  { name: 'Refusals', passed: 296, total: 300 },
  { name: 'Spanish claims', passed: 91, total: 100 },
  { name: 'Letters', passed: 3, total: 3 },
];
const sliceChart = defineChart<typeof SLICES>({
  id: 'sample-slices',
  question: 'Does every slice pass?',
  headline: (data) => {
    const spanish = shareInterval(data[3]?.passed ?? 0, data[3]?.total ?? 0);
    return {
      finding: `No: Spanish claims could be as low as ${formatShare(spanish?.low)}`,
      action: 'Add Spanish examples, then train again.',
      tone: 'bad',
    };
  },
  source: () => ({ ...SOURCE, sampleSize: 1003, unit: ['case', 'cases'] }),
  plot: (data) => ({
    kind: 'interval',
    horizontal: true,
    x: { label: 'Slice', kind: 'category' },
    y: { label: 'Share of cases that pass', kind: 'number', format: (v) => formatShare(v) },
    series: [
      {
        id: 'score',
        name: 'Score',
        marks: data.map(({ name, passed, total }): Mark => {
          const interval = shareInterval(passed, total);
          const few = total < 30;
          const passes = (interval?.low ?? 0) >= 0.9;
          return {
            x: name,
            y: passed / total,
            low: interval?.low ?? null,
            high: interval?.high ?? null,
            count: total,
            tone: few ? 'muted' : passes ? 'good' : 'warn',
            note: few ? 'not enough cases' : passes ? 'passes' : 'undecided',
          };
        }),
      },
    ],
    references: [{ axis: 'y', at: 0.9, label: 'Floor 90%' }],
  }),
  behind: ({ mark }) => rowsBehind(0, mark.count ?? 0),
});

// 5. Two measures of each thing.
const MODELS: Array<{ name: string; cost: number; score: number; group: string; best: boolean }> = [
  { name: 'Candidate A', cost: 0.4, score: 0.93, group: 'Candidates', best: true },
  { name: 'Candidate B', cost: 0.9, score: 0.94, group: 'Candidates', best: false },
  { name: 'Candidate C', cost: 0.5, score: 0.88, group: 'Candidates', best: false },
  { name: 'Hosted small', cost: 0.2, score: 0.82, group: 'References', best: true },
  { name: 'Hosted large', cost: 4.2, score: 0.96, group: 'References', best: true },
];
const tradeChart = defineChart<typeof MODELS>({
  id: 'sample-trade-off',
  question: 'Which model gives the most for its price?',
  headline: () => ({
    finding: 'Candidate A reaches 93% for $0.40 per 1M tokens',
    action: null,
    tone: 'good',
  }),
  source: () => ({ ...SOURCE, sampleSize: 1000, unit: ['case', 'cases'] }),
  plot: (data) => ({
    kind: 'scatter',
    x: { label: 'Cost per 1M tokens in USD', kind: 'number' },
    y: { label: 'Share of cases that pass', kind: 'number', format: (v) => formatShare(v) },
    series: ['Candidates', 'References'].map((group) => ({
      id: group,
      name: group,
      muted: group === 'References',
      marks: data
        .filter((model) => model.group === group)
        .map((model) => ({
          x: model.cost,
          y: model.score,
          name: model.name,
          note: model.best ? 'best trade-off' : 'another model is better and cheaper',
        })),
    })),
  }),
  behind: ({ index }) => rowsBehind(index * 10, 20),
});

export function ChartKinds() {
  return (
    <ChartServicesProvider services={{ attach: async () => undefined }}>
      <SampleDataNotice />
      <div className="g-charts">
        <Chart chart={lossChart} data={LOSS} />
        <Chart chart={lengthChart} data={LENGTHS} />
        <Chart chart={memoryChart} data={PARTS} />
        <Chart chart={sliceChart} data={SLICES} />
        <Chart chart={tradeChart} data={MODELS} />
      </div>
    </ChartServicesProvider>
  );
}

// The corner cases. One chart, with data that is hard to draw.
interface Corner {
  id: string;
  title: string;
  kind: 'line' | 'bar';
  values: Array<number | null>;
}

const cornerChart = (corner: Corner) =>
  defineChart<Corner>({
    id: corner.id,
    question: corner.title,
    headline: (data) => {
      const known = data.values.filter((v): v is number => v !== null);
      return {
        finding: `The highest value is ${formatNumber(known.reduce((a, b) => Math.max(a, b)))}`,
        action: null,
        tone: 'info',
      };
    },
    source: (data) => ({ ...SOURCE, sampleSize: data.values.length, unit: ['value', 'values'] }),
    plot: (data) => ({
      kind: data.kind,
      x: { label: 'Day', kind: data.kind === 'bar' ? 'category' : 'number' },
      y: { label: 'Requests', kind: 'number' },
      series: [
        {
          id: 'requests',
          name: 'Requests',
          marks: data.values.map((y, index) => ({
            x: data.kind === 'bar' ? `Day ${index + 1}` : index + 1,
            y,
          })),
        },
      ],
    }),
    behind: ({ index }) => rowsBehind(index, 5),
  });

const CORNERS: Corner[] = [
  { id: 'corner-none', title: 'No rows', kind: 'line', values: [] },
  { id: 'corner-one', title: 'One row', kind: 'line', values: [42] },
  { id: 'corner-same', title: 'Equal values', kind: 'line', values: [7, 7, 7, 7, 7] },
  {
    id: 'corner-gap',
    title: 'Missing values',
    kind: 'line',
    values: [3, 5, 4, null, null, 6, 7, null, 5, null, 8, 9],
  },
  { id: 'corner-bar-gap', title: 'Missing bars', kind: 'bar', values: [3, null, 0, 4] },
  { id: 'corner-huge', title: 'One huge bar', kind: 'bar', values: [3, 5, 4, 5000, 6] },
  { id: 'corner-cut', title: 'One huge loss', kind: 'bar', values: [3, -2, 4, -5000, 6] },
];

const compareChart = defineChart<{ a: [number, number]; b: [number, number] }>({
  id: 'corner-difference',
  question: 'Is candidate A better than candidate B?',
  headline: ({ a, b }) => {
    const difference = shareDifference(
      { passed: a[0], total: a[1] },
      { passed: b[0], total: b[1] },
    );
    return {
      finding: 'Candidate A is better',
      action: 'Release candidate A.',
      tone: 'good',
      ...(difference ? { difference } : {}),
    };
  },
  source: () => ({ ...SOURCE, sampleSize: 40, unit: ['case', 'cases'] }),
  plot: ({ a, b }) => ({
    kind: 'bar',
    x: { label: 'Candidate', kind: 'category' },
    y: { label: 'Share of cases that pass', kind: 'number', format: (v) => formatShare(v) },
    series: [
      {
        id: 'score',
        name: 'Score',
        marks: [
          { x: 'A', y: a[0] / a[1] },
          { x: 'B', y: b[0] / b[1] },
        ],
      },
    ],
  }),
  behind: () => rowsBehind(0, 40),
});

const MILLION = 1_000_000;

function MillionPoints() {
  const data = useMemo<Corner>(
    () => ({
      id: 'corner-million',
      title: 'One million points',
      kind: 'line',
      values: Array.from({ length: MILLION }, (_, i) =>
        i === 654_321 ? 60 : 20 + 10 * Math.sin(i / 60_000) + ((i * 7919) % 101) / 25,
      ),
    }),
    [],
  );
  const chart = useMemo(() => cornerChart(data), [data]);
  return <Chart chart={chart} data={data} />;
}

export function ChartCorners() {
  const [million, setMillion] = useState(false);
  const charts = useMemo(
    () => CORNERS.map((corner) => ({ corner, chart: cornerChart(corner) })),
    [],
  );
  return (
    <>
      <div className="g-charts">
        {charts.map(({ corner, chart }) => (
          <Chart key={corner.id} chart={chart} data={corner} />
        ))}
        <Chart chart={compareChart} data={{ a: [19, 20], b: [17, 20] }} />
      </div>
      {million ? (
        <MillionPoints />
      ) : (
        <div>
          <Button onClick={() => setMillion(true)}>Draw one million points</Button>
        </div>
      )}
    </>
  );
}
