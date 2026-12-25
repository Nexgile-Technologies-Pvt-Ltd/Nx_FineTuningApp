import LENGTHS from '../../../fixtures/charts/row-lengths.json';
import RELEASE from '../../../fixtures/charts/release.json';
import STEPS from '../../../fixtures/charts/row-steps.json';
import { type ReactNode, useMemo, useState } from 'react';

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
  shareDifference,
  type RowLengths,
  type RowStep,
  type RowSteps,
  rowLengthsChart,
  rowStepsChart,
  type CaseChanges,
  type CaseComparison,
  caseChangesChart,
  type GateVerdict,
  type SliceScores,
  sliceScoresChart,
  type TradeOffs,
  tradeOffsChart,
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

/** Does what the link of the router does: it changes the address, and the page stays. */
function LinkInTheApp({ children }: { children: ReactNode }) {
  return (
    // biome-ignore lint/a11y/useValidAnchor: it stands for a link of the router, which is one with a handler
    <a
      href="#cases"
      onClick={(event) => {
        event.preventDefault();
        window.history.replaceState(null, '', '#cases');
      }}
    >
      {children}
    </a>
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

// 2. Bars: how many rows have which length, and where they were lost.
const ROW_LENGTHS: RowLengths = {
  ...LENGTHS,
  dataset: 'Sample claims, version 3',
  model: 'Sample 7B',
  contextLength: 32_768,
  madeUp: true,
};
const lengthChart = rowLengthsChart((wanted) => rowsBehind(wanted.atLeast ?? 0, 40));
const ROW_STEPS: RowSteps = {
  line: 'Sample claims',
  dataset: null,
  madeUp: true,
  steps: STEPS.steps as RowStep[],
};
const stepsChart = rowStepsChart((step, loss) => rowsBehind(0, loss?.count ?? step.left));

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

// 4. The release decision: each category against the gate, what changed, and what it costs.
const { run } = RELEASE.report;
const TESTED = {
  subject: run.subject.label,
  testSet: `${RELEASE.report.test_set_name}, version ${run.test_set_version}`,
  at: { from: run.started_at, to: run.finished_at },
  madeUp: true,
};
const SLICES: SliceScores = {
  ...TESTED,
  slices: run.slices,
  verdict: RELEASE.gate.gate as GateVerdict,
};
const slicesChart = sliceScoresChart(({ slice }) => rowsBehind(0, slice.score.cases));
const CASES: CaseChanges = {
  ...TESTED,
  live: run.against_live.label,
  all: run.against_live.comparison as CaseComparison,
  slices: run.slices.map((slice) => ({
    name: slice.name,
    comparison: slice.against_live as CaseComparison,
  })),
};
const changesChart = caseChangesChart((_change, slice, count) => (
  <>
    {rowsBehind(0, Math.max(1, count))}
    <LinkInTheApp>All cases of {slice}</LinkInTheApp>
  </>
));
const MODELS: TradeOffs = {
  against: 'cost',
  testSet: TESTED.testSet,
  at: TESTED.at,
  madeUp: true,
  options: RELEASE.runs.map(({ run: { id, subject, score, performance } }) => ({
    id,
    name: subject.label,
    isReference: subject.kind !== 'version',
    cases: score.cases,
    rate: score.rate,
    low: score.interval.low,
    high: score.interval.high,
    costMicros: performance.cost_per_1000_cases_micros,
    currency: performance.currency,
    latencyMs: performance.latency_p95_ms,
  })),
};
const costChart = tradeOffsChart('cost', () => rowsBehind(0, 20));

export function ChartKinds() {
  return (
    <ChartServicesProvider services={{ attach: async () => undefined }}>
      <SampleDataNotice />
      <div className="g-charts">
        <Chart chart={lossChart} data={LOSS} />
        <Chart chart={lengthChart} data={ROW_LENGTHS} />
        <Chart chart={stepsChart} data={ROW_STEPS} />
        <Chart chart={memoryChart} data={PARTS} />
        <Chart chart={slicesChart} data={SLICES} />
        <Chart chart={changesChart} data={CASES} />
        <Chart chart={costChart} data={MODELS} />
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
