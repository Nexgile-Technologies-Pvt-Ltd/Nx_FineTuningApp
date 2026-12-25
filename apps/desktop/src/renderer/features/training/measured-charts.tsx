/** Three questions during a run: does it fit, is it fast enough, and is it on budget? (VIS-3, VIS-8) */
import {
  type Column,
  DataTable,
  formatDuration,
  formatMemory,
  formatMoney,
  formatNumber,
  KeyValueList,
} from '@nexgile/ui';
import { type ChartSource, defineChart, type Mark, type Reference } from '@nexgile/ui/charts';
import { big, type Event, type Run, type StageValues } from './data';
import { type MemoryEvent, type Pause, type Planned, peakMemory, workedSteps } from './measures';
import { StepRows } from './StepRows';

export interface Measures {
  run: Run;
  events: readonly Event[];
  stages: readonly StageValues[];
  pauses: readonly Pause[];
  planned: Planned;
}

const gpuName = (index: number) => `GPU ${index + 1}`;

function source({ run, events }: Measures, name: string, unit: ChartSource['unit']): ChartSource {
  const [first] = events;
  const last = events.at(-1);
  return {
    name: `${name} of ${run.model_name}, written by the worker`,
    datasetVersion: run.dataset_names.join(', then '),
    timeRange: first && last ? { from: first.at, to: last.at } : null,
    sampleSize: workedSteps(events).length,
    unit,
    madeUp: run.sample,
  };
}

/** "Paused for 2 h 5 min". On an axis of working time a pause has no width, so a line marks it. */
export const pauseLine = (pause: Pause, at: number): Reference => ({
  axis: 'x',
  at,
  label: `${pause.wanted ? 'Paused' : 'Stopped'} for ${formatDuration(pause.seconds)}`,
});

const TIME = {
  label: 'Working time, without pauses',
  kind: 'number',
  // From the start on, also when the first step took long.
  domain: [0, 1],
  format: (seconds: number) => formatDuration(seconds),
} as const;

// --- Memory --------------------------------------------------------------------------------------

type Part = 'weights' | 'adapters' | 'gradients' | 'optimiser' | 'activations' | 'cache' | 'other';

const PARTS: ReadonlyArray<{ id: Part; name: string; measured: (event: MemoryEvent) => number }> = [
  { id: 'weights', name: 'Weights', measured: (it) => it.weights_bytes },
  { id: 'adapters', name: 'Adapters', measured: (it) => it.adapter_bytes },
  { id: 'gradients', name: 'Gradients', measured: (it) => it.gradients_bytes },
  { id: 'optimiser', name: 'Optimiser', measured: (it) => it.optimizer_bytes },
  { id: 'activations', name: 'Activations', measured: (it) => it.activations_bytes },
  { id: 'cache', name: 'Cache', measured: (it) => it.cache_bytes },
  { id: 'other', name: 'Other, such as the driver', measured: (it) => it.other_bytes ?? 0 },
];

/** From this share of the card on, a slightly longer row can end the run (proposed). */
const NEARLY_FULL = 0.95;

const ESTIMATED = 'Estimated before the start';

/** The axis counts in GB of 1,024 MB, so that its lines stand at round values. */
const GB = 1024 ** 3;

/** The parts of the estimate that a worker does not measure apart count as "other". */
function estimatedPart(planned: Planned, id: Part): number {
  const known = new Set<string>(PARTS.filter((part) => part.id !== 'other').map((part) => part.id));
  return planned.memory
    .filter((part) => (id === 'other' ? !known.has(part.name) : part.name === id))
    .reduce((sum, part) => sum + (big(part.bytes) ?? 0), 0);
}

export const hasMemory = ({ events, planned }: Measures) =>
  planned.memoryBytes !== null || events.some((event) => event.type === 'memory');

export const memoryChart = defineChart<Measures>({
  id: 'gpu-memory',
  question: 'Does the run fit into the memory of the GPU?',
  headline: ({ events, planned }) => {
    const peaks = peakMemory(events);
    const fullest = peaks.reduce<MemoryEvent | null>(
      (most, peak) => (!most || peak.total_bytes > most.total_bytes ? peak : most),
      null,
    );
    const used = fullest?.total_bytes ?? planned.memoryBytes ?? 0;
    const limit = fullest ? (fullest.limit_bytes ?? null) : planned.memoryLimitBytes;
    const share = limit === null ? null : used / limit;
    const amount = `${formatMemory(used)}${limit === null ? '' : ` of ${formatMemory(limit)}`}`;
    const next = {
      action:
        share !== null && share >= NEARLY_FULL
          ? 'Lower the batch size or the length limit before the next run.'
          : null,
      tone:
        share === null
          ? ('info' as const)
          : share >= NEARLY_FULL
            ? ('warn' as const)
            : ('good' as const),
    };
    if (!fullest && workedSteps(events).length > 0) {
      return {
        finding: `Estimated: about ${amount}. This computer does not report the measured memory`,
        action: null,
        tone: 'info',
      };
    }
    if (!fullest) return { finding: `The run will need about ${amount}`, ...next };
    const difference = planned.memoryBytes === null ? null : used - planned.memoryBytes;
    const compared =
      difference === null
        ? ''
        : `, ${formatMemory(Math.abs(difference))} ${difference > 0 ? 'more' : 'less'} than estimated`;
    if (peaks.length === 1) return { finding: `The run needs ${amount}${compared}`, ...next };
    const all = peaks.reduce((sum, peak) => sum + peak.total_bytes, 0);
    return {
      finding: `${gpuName(fullest.device)} is the fullest with ${amount}${compared}. All ${peaks.length} GPUs hold ${formatMemory(all)}`,
      ...next,
    };
  },
  source: (data) => ({
    ...source(data, 'GPU memory', ['measurement', 'measurements']),
    sampleSize: data.events.filter((event) => event.type === 'memory').length,
    sampleNote:
      'The estimate was made before the start. The measured bars show the fullest moment.',
  }),
  plot: ({ events, planned }) => {
    const peaks = peakMemory(events);
    const card = peaks.find((peak) => peak.limit_bytes != null)?.limit_bytes ?? null;
    // Before the start only the memory that was free then is known.
    const at = card ?? planned.memoryLimitBytes;
    return {
      kind: 'bar',
      stacked: true,
      horizontal: true,
      x: { label: 'Bar', kind: 'category' },
      y: { label: 'Memory', kind: 'number', format: (value) => formatMemory(value * GB) },
      series: PARTS.map(({ id, name, measured }) => ({
        id,
        name,
        ...(id === 'other' ? { muted: true } : {}),
        marks: [
          ...(planned.memoryBytes === null
            ? []
            : [{ x: ESTIMATED, y: estimatedPart(planned, id) / GB }]),
          ...peaks.map((peak) => ({
            x: `Measured, ${gpuName(peak.device)}`,
            y: measured(peak) / GB,
          })),
        ],
      })),
      ...(at !== null && {
        references: [
          {
            axis: 'y',
            at: at / GB,
            label: `${card === null ? 'Free on the card' : 'Limit of the card'}, ${formatMemory(at)}`,
          },
        ],
      }),
    };
  },
  behind: ({ series, mark }, { events, planned }) =>
    mark.x === ESTIMATED ? (
      <KeyValueList
        items={planned.memory.map((part) => ({
          label: part.label,
          value: `${formatMemory(big(part.bytes))}: ${part.formula}`,
        }))}
      />
    ) : (
      <MemoryRows
        rows={events.filter(
          (event): event is MemoryEvent =>
            event.type === 'memory' && mark.x === `Measured, ${gpuName(event.device)}`,
        )}
        part={PARTS.find((part) => part.id === series.id)}
      />
    ),
});

function MemoryRows(props: {
  rows: readonly MemoryEvent[];
  part: (typeof PARTS)[number] | undefined;
}) {
  const { rows, part } = props;
  const columns: ReadonlyArray<Column<MemoryEvent>> = [
    { id: 'step', header: 'Step', cell: (it) => formatNumber(it.step), align: 'end' },
    ...(part
      ? [
          {
            id: 'part',
            header: part.name,
            cell: (it: MemoryEvent) => formatMemory(part.measured(it)),
            align: 'end' as const,
          },
        ]
      : []),
    { id: 'all', header: 'In all', cell: (it) => formatMemory(it.total_bytes), align: 'end' },
  ];
  return (
    <DataTable
      label="Each measurement"
      columns={columns}
      rows={rows}
      rowId={(it) => String(it.seq)}
      layout="fit"
    />
  );
}

// --- Use and speed -------------------------------------------------------------------------------

/** Below this the GPU mostly waits (proposed). */
const HARDLY_BUSY = 50;

const average = (values: readonly number[]) =>
  values.length === 0 ? null : values.reduce((sum, value) => sum + value, 0) / values.length;

/** The numbers of the GPUs that say how busy they are. */
function reportingGpus(events: readonly Event[]): number[] {
  const found = new Set<number>();
  for (const step of workedSteps(events)) {
    for (const gpu of step.gpus ?? []) if (gpu.use_percent != null) found.add(gpu.index);
  }
  return [...found].sort((a, b) => a - b);
}

export const hasGpuUse = ({ events }: Measures) => reportingGpus(events).length > 0;

export const gpuUseChart = defineChart<Measures>({
  id: 'gpu-use',
  question: 'Is the GPU busy, or does it wait?',
  headline: ({ events }) => {
    const gpus = reportingGpus(events);
    const use = average(
      workedSteps(events).flatMap((step) =>
        (step.gpus ?? []).flatMap((gpu) => (gpu.use_percent == null ? [] : [gpu.use_percent])),
      ),
    );
    const isIdle = use !== null && use < HARDLY_BUSY;
    return {
      finding: `${gpus.length > 1 ? `The ${gpus.length} GPUs are` : 'The GPU is'} busy ${formatNumber(use, { maximumFractionDigits: 0 })}% of the time`,
      action: isIdle ? 'Try a larger batch size, so that the GPU has more to do.' : null,
      tone: isIdle ? 'warn' : 'good',
    };
  },
  source: (data) => source(data, 'GPU use', ['step', 'steps']),
  plot: ({ events, pauses }) => {
    const steps = workedSteps(events);
    const gpus = reportingGpus(events);
    const marksOf = (index: number) =>
      steps.map((step) => ({
        x: step.elapsed_s,
        y: step.gpus?.find((gpu) => gpu.index === index)?.use_percent ?? null,
      }));
    return {
      kind: 'line',
      x: TIME,
      y: {
        label: 'GPU use',
        kind: 'number',
        domain: [0, 100],
        format: (use) => `${formatNumber(use)}%`,
      },
      series: [
        ...gpus.map((index) => ({
          id: `gpu-${index}`,
          name: gpuName(index),
          marks: marksOf(index),
        })),
        ...(gpus.length > 1
          ? [
              {
                id: 'all',
                name: 'All GPUs, on average',
                muted: true,
                marks: steps.map((step) => ({
                  x: step.elapsed_s,
                  y: average((step.gpus ?? []).flatMap((gpu) => gpu.use_percent ?? [])),
                })),
              },
            ]
          : []),
      ],
      references: pauses.map((pause) => pauseLine(pause, pause.after)),
    };
  },
  behind: (opened, data) => <Around {...opened} data={data} />,
});

/** How long the work takes in all, when the worker can say it already. */
function workingSeconds({ run, events }: Measures): { seconds: number; isKnown: boolean } | null {
  const last = events.at(-1);
  if (!last) return null;
  if (run.ended_at !== null) return { seconds: last.elapsed_s, isKnown: true };
  const step = workedSteps(events).at(-1);
  if (step?.time_left_s == null) return null;
  return { seconds: step.elapsed_s + step.time_left_s, isKnown: false };
}

/** The speed at which the run would take exactly the longest time of the estimate. */
function neededSpeed(data: Measures): number | null {
  const { run, events, planned } = data;
  const last = workedSteps(events).at(-1);
  // With several parts nobody knows the tokens of the later ones yet.
  if (!last || !planned.highSeconds || run.dataset_names.length > 1) return null;
  return (last.tokens * last.total_steps) / last.step / planned.highSeconds;
}

export const speedChart = defineChart<Measures>({
  id: 'training-speed',
  question: 'Is the run as fast as expected?',
  headline: (data) => {
    const speeds = workedSteps(data.events).flatMap((step) => step.tokens_per_second ?? []);
    const now = average(speeds.slice(-10));
    const speed = `${formatNumber(now, { maximumFractionDigits: 0 })} tokens per second`;
    const all = workingSeconds(data);
    const { lowSeconds, highSeconds } = data.planned;
    if (all?.isKnown && data.run.state !== 'succeeded') {
      return {
        finding: `The run stopped after ${formatDuration(all.seconds)} of work`,
        action: null,
        tone: 'info',
      };
    }
    if (!all) return { finding: `The run reads ${speed}`, action: null, tone: 'info' };
    const takes = all.isKnown
      ? `The run took ${formatDuration(all.seconds)} of work`
      : `At ${speed} the run takes about ${formatDuration(all.seconds)} of work`;
    if (highSeconds === null) return { finding: takes, action: null, tone: 'info' };
    if (all.seconds > highSeconds) {
      return {
        finding: `${takes}, ${formatDuration(all.seconds - highSeconds)} longer than the estimate`,
        action: all.isKnown ? null : 'Check that nothing else uses the GPU, or plan more time.',
        tone: 'warn',
      };
    }
    const isShorter = lowSeconds !== null && all.seconds < lowSeconds;
    return {
      finding: `${takes}, ${isShorter ? 'less than' : 'within'} the estimate`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Tokens per second', ['step', 'steps']),
  plot: (data) => {
    const needed = neededSpeed(data);
    return {
      kind: 'line',
      x: TIME,
      y: {
        label: 'Tokens per second',
        kind: 'number',
        format: (speed) => formatNumber(speed, { maximumFractionDigits: 0 }),
      },
      series: [
        {
          id: 'speed',
          name: 'Tokens per second',
          marks: workedSteps(data.events).map((step) => ({
            x: step.elapsed_s,
            y: step.tokens_per_second ?? null,
          })),
        },
      ],
      references: [
        ...data.pauses.map((pause) => pauseLine(pause, pause.after)),
        ...(needed === null
          ? []
          : [
              {
                axis: 'y' as const,
                at: needed,
                label: `Slowest speed of the estimate, ${formatNumber(needed, { maximumFractionDigits: 0 })}`,
              },
            ]),
      ],
    };
  },
  behind: (opened, data) => <Around {...opened} data={data} />,
});

// --- Money ---------------------------------------------------------------------------------------

export const hasSpend = ({ planned }: Measures) =>
  planned.pricePerHour !== null && planned.pricePerHour > 0 && planned.currency !== null;

const spent = (planned: Planned, seconds: number) => ((planned.pricePerHour ?? 0) * seconds) / 3600;

export const spendChart = defineChart<Measures>({
  id: 'training-spend',
  question: 'Does the run stay on budget?',
  headline: (data) => {
    const { planned, events } = data;
    const money = (amount: number) => formatMoney(amount * 1_000_000, planned.currency ?? 'USD');
    const now = spent(planned, events.at(-1)?.elapsed_s ?? 0);
    const all = workingSeconds(data);
    const end = all === null ? null : spent(planned, all.seconds);
    const base = all?.isKnown
      ? `The run cost ${money(now)}`
      : `The run has cost ${money(now)} so far${end === null ? '' : `, and about ${money(end)} at its end`}`;
    if (planned.highCost === null) return { finding: base, action: null, tone: 'info' };
    const over = (end ?? now) - planned.highCost;
    if (over > 0) {
      return {
        finding: `${base}. That is ${money(over)} more than the highest estimate of ${money(planned.highCost)}`,
        action: all?.isKnown ? null : 'Pause the run if this is too much. A pause costs nothing.',
        tone: 'warn',
      };
    }
    return {
      finding: `${base}. The highest estimate was ${money(planned.highCost)}`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => ({
    ...source(data, 'Spend', ['step', 'steps']),
    sampleNote: `Working time × ${formatMoney((data.planned.pricePerHour ?? 0) * 1_000_000, data.planned.currency ?? 'USD')} an hour, the price that the cost ledger uses`,
  }),
  plot: ({ events, pauses, planned }) => {
    const marks: Mark[] = workedSteps(events).map((step) => ({
      x: step.elapsed_s,
      y: spent(planned, step.elapsed_s),
    }));
    const currency = planned.currency ?? 'USD';
    return {
      kind: 'line',
      x: TIME,
      y: {
        label: `Spent, in ${currency}`,
        kind: 'number',
        format: (amount) => formatMoney(amount * 1_000_000, currency),
      },
      series: [{ id: 'spent', name: 'Spent', marks: [{ x: 0, y: 0 }, ...marks] }],
      references: [
        ...pauses.map((pause) => pauseLine(pause, pause.after)),
        ...(planned.highCost === null
          ? []
          : [
              {
                axis: 'y' as const,
                at: planned.highCost,
                label: `Highest estimate, ${formatMoney(planned.highCost * 1_000_000, currency)}`,
              },
            ]),
      ],
    };
  },
  behind: (opened, data) => <Around {...opened} data={data} />,
});

/** The steps around a moment. */
function Around({ mark, data }: { mark: Mark; data: Measures }) {
  const at = workedSteps(data.events).findLast((step) => step.elapsed_s <= Number(mark.x));
  const values = data.stages.find((one) => one.stage === (at?.stage ?? 0));
  if (!values) return <p>No step had ended yet.</p>;
  return <StepRows values={values} step={at?.step ?? 1} />;
}
