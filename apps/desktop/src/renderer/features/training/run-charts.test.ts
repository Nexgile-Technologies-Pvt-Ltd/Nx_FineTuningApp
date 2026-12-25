/** The charts of a run, on two recorded runs of a tiny model and on a made-up one with a GPU. */
import type { ChartSpec } from '@nexgile/ui/charts';
import { describe, expect, it } from 'vitest';
import BROKEN from '../../../../../../fixtures/charts/run-broken.json';
import GPU from '../../../../../../fixtures/charts/run-gpu.json';
import PAUSED from '../../../../../../fixtures/charts/run-paused.json';
import { gradientChart, learningRateChart, lossChart } from './charts';
import { type Event, lastOf, type Run, type StepEvent, stagesOf } from './data';
import {
  gpuUseChart,
  hasGpuUse,
  hasMemory,
  hasSpend,
  type Measures,
  memoryChart,
  speedChart,
  spendChart,
} from './measured-charts';
import { type MemoryEvent, pausesOf, plannedFor } from './measures';

const GB = 1024 ** 3;
const gpu = GPU.events as unknown as Event[];
const paused = PAUSED.events as unknown as Event[];
const broken = BROKEN.events as unknown as Event[];

const RUN = {
  id: 'r1',
  name: 'Sample run',
  model_name: 'Sample 7B',
  dataset_names: ['Sample claims, version 3'],
  state: 'succeeded',
  ended_at: '2026-12-25T10:52:00Z',
  sample: true,
} as unknown as Run;

const part = (name: string, bytes: number) => ({
  name,
  label: name,
  bytes: String(bytes),
  formula: 'made up',
});

const PLAN = {
  estimate: {
    memory: [
      part('weights', 9 * GB),
      part('adapters', GB / 4),
      part('gradients', GB / 4),
      part('optimiser', GB / 2),
      part('activations', 7 * GB),
      part('reference', GB / 2),
      part('overhead', GB / 2),
    ],
    memory_bytes: String(18 * GB),
    memory_limit_bytes: String(23 * GB),
    low_seconds: 300,
    high_seconds: 400,
    cost_low_micros: '200000',
    cost_high_micros: '250000',
    currency: 'EUR',
  },
  price_per_hour_micros: '2160000',
  price_currency: 'EUR',
};

const measures = (events: readonly Event[], run: Partial<Run> & object = {}): Measures => {
  const whole = { ...RUN, ...run };
  return {
    run: whole,
    events,
    stages: stagesOf(events),
    pauses: pausesOf(events),
    planned: plannedFor(whole),
  };
};

const say = <Data>(chart: ChartSpec<Data>, data: Data) => chart.headline(data);
const total = <Data>(chart: ChartSpec<Data>, data: Data, x: string) =>
  chart
    .plot(data)
    .series.flatMap((series) => series.marks)
    .filter((mark) => mark.x === x)
    .reduce((sum, mark) => sum + (mark.y ?? 0), 0);

const stage = (events: readonly Event[]) => {
  const [values] = stagesOf(events);
  if (!values) throw new Error('The run has no steps.');
  return { run: RUN, datasetVersion: 'Sample', values, pauses: pausesOf(events) };
};

describe('loss', () => {
  it('marks the checkpoint that the worker chose for the registry', () => {
    for (const events of [paused, gpu]) {
      const data = stage(events);
      const chosen = lastOf(events, 'end')?.best_step;
      expect(chosen).toBeGreaterThan(0);
      const marks = lossChart.plot(data).series[0]?.marks.filter((mark) => mark.tone === 'good');
      expect(marks).toEqual([expect.objectContaining({ x: chosen, note: 'best checkpoint' })]);
      expect(lossChart.plot(data).references?.[0]?.label).toBe(`Best checkpoint, step ${chosen}`);
      expect(say(lossChart, data).finding).toContain(`step ${chosen}`);
    }
  });

  it('says that the run went wrong when the loss is not a number', () => {
    const data = stage(broken);
    expect(say(lossChart, data)).toEqual({
      finding: 'The run went wrong: the loss stopped being a number at step 24',
      action: 'Lower the learning rate, then start again.',
      tone: 'bad',
    });
    const [training] = lossChart.plot(data).series;
    const marks = training?.marks.filter((mark) => mark.y === null);
    expect(marks).toEqual([{ x: 24, y: null, tone: 'bad', note: 'not a number' }]);
    for (const chart of [lossChart, gradientChart]) {
      expect(chart.plot(data).references).toEqual([
        { axis: 'x', at: 24, label: 'Not a number, step 24' },
      ]);
    }
    expect(say(gradientChart, data).finding).toBe('The gradients stopped being numbers at step 24');
  });

  it('says that over-fitting cannot be seen without validation rows', () => {
    const data = stage(broken.filter((event) => event.type !== 'step' || event.loss !== null));
    expect(say(lossChart, data).finding).toMatch(
      /^The training loss is [\d.]+\. Over-fitting cannot be seen, because there are no validation rows$/,
    );
  });

  it('marks a pause at its step', () => {
    const data = stage(paused);
    expect(data.pauses).toHaveLength(1);
    expect(data.pauses[0]).toMatchObject({ stage: 0, step: 56, wanted: true });
    for (const chart of [lossChart, gradientChart, learningRateChart]) {
      expect(chart.plot(data).references).toContainEqual({
        axis: 'x',
        at: 56,
        label: 'Paused for 21 s',
      });
    }
  });

  it('finds a jump of the gradients', () => {
    const data = stage(gpu);
    expect(say(gradientChart, data).tone).toBe('good');
    // They fall while the model learns, and that is no jump.
    expect(say(gradientChart, stage(paused)).tone).toBe('good');
    const steps = data.values.steps.map((step) =>
      step.step === 12 ? { ...step, grad_norm: 60 } : step,
    );
    expect(say(gradientChart, { ...data, values: { ...data.values, steps } })).toMatchObject({
      finding: expect.stringMatching(/^The gradients jumped at step 12, to \d+ times/),
      tone: 'warn',
    });
  });
});

describe('memory', () => {
  const data = measures(gpu, PLAN);

  it('adds up to the total, for the estimate and for the measured values', () => {
    expect(total(memoryChart, data, 'Estimated before the start')).toBe(18);
    expect(total(memoryChart, data, 'Measured, GPU 1')).toBe(17);
    expect(memoryChart.plot(data).references).toEqual([
      { axis: 'y', at: 24, label: 'Limit of the card, 24 GB' },
    ]);
    expect(say(memoryChart, data)).toEqual({
      finding: 'The run needs 17 GB of 24 GB, 1 GB less than estimated',
      action: null,
      tone: 'good',
    });
  });

  it('shows the estimate alone before the start', () => {
    const before = measures([], PLAN);
    expect(hasMemory(before)).toBe(true);
    expect(say(memoryChart, before).finding).toBe('The run will need about 18 GB of 23 GB');
    expect(memoryChart.plot(before).references?.[0]?.label).toBe('Free on the card, 23 GB');
    expect(say(memoryChart, measures(paused, PLAN)).finding).toBe(
      'Estimated: about 18 GB of 23 GB. This computer does not report the measured memory',
    );
  });

  it('shows each GPU, and all together in words', () => {
    const [first] = gpu.filter((event): event is MemoryEvent => event.type === 'memory');
    if (!first) throw new Error('There is no measurement.');
    const second = {
      ...first,
      seq: 1000,
      device: 1,
      activations_bytes: first.activations_bytes + 6 * GB,
      total_bytes: first.total_bytes + 6 * GB,
    };
    const two = measures([...gpu, second], PLAN);
    expect(total(memoryChart, two, 'Measured, GPU 2')).toBe(23);
    expect(say(memoryChart, two)).toMatchObject({
      finding:
        'GPU 2 is the fullest with 23 GB of 24 GB, 5 GB more than estimated. All 2 GPUs hold 40 GB',
      tone: 'warn',
    });
  });

  it('is not available on a computer that does not report it', () => {
    expect(hasMemory(measures(paused))).toBe(false);
    expect(hasGpuUse(measures(paused))).toBe(false);
  });
});

describe('use, speed and spend', () => {
  it('shows the use of each GPU and of all together', () => {
    expect(say(gpuUseChart, measures(gpu)).finding).toMatch(/^The GPU is busy \d+% of the time$/);
    const two = gpu.map((event) =>
      event.type === 'step'
        ? {
            ...event,
            gpus: [
              { index: 0, use_percent: 90, memory_used_bytes: null },
              { index: 1, use_percent: 0, memory_used_bytes: null },
            ],
          }
        : event,
    );
    const { series } = gpuUseChart.plot(measures(two));
    expect(series.map((one) => one.name)).toEqual(['GPU 1', 'GPU 2', 'All GPUs, on average']);
    expect(series.map((one) => one.marks[0]?.y)).toEqual([90, 0, 45]);
    expect(say(gpuUseChart, measures(two))).toMatchObject({
      finding: 'The 2 GPUs are busy 45% of the time',
      tone: 'warn',
    });
  });

  it('compares the working time with the estimate', () => {
    expect(say(speedChart, measures(gpu, PLAN)).finding).toBe(
      'The run took 6 min 17 s of work, within the estimate',
    );
    const [needed] = speedChart.plot(measures(gpu, PLAN)).references ?? [];
    expect(needed).toMatchObject({ axis: 'y', at: 150_000 / 400 });
    const half = gpu.filter((event) => event.elapsed_s < 200);
    const late = measures(half, {
      ...PLAN,
      estimate: { ...PLAN.estimate, high_seconds: 310 },
      ended_at: null,
    } as Partial<Run>);
    expect(say(speedChart, late)).toMatchObject({
      finding: expect.stringMatching(
        /^At \d+ tokens per second the run takes about .+ of work, .+ longer than the estimate$/,
      ),
      tone: 'warn',
    });
  });

  it('compares nothing when the run stopped early', () => {
    const failed = measures(broken, { ...PLAN, state: 'failed' } as Partial<Run>);
    expect(say(speedChart, failed)).toMatchObject({
      finding: 'The run stopped after 4 s of work',
      tone: 'info',
    });
  });

  it('multiplies the working time with the price of the ledger, and a pause costs nothing', () => {
    const data = measures(gpu, PLAN);
    expect(hasSpend(data)).toBe(true);
    const marks = spendChart.plot(data).series[0]?.marks ?? [];
    const last = lastOf(gpu, 'step') as StepEvent;
    // 2.16 euros an hour are 0.0006 euros a second.
    expect(marks.at(-1)?.y).toBeCloseTo(last.elapsed_s * 0.0006, 10);
    expect(say(spendChart, data).finding).toBe(
      'The run cost €0.23. The highest estimate was €0.25',
    );

    const stood = measures(paused, PLAN);
    const wall = (Date.parse(paused.at(-1)?.at ?? '') - Date.parse(paused[0]?.at ?? '')) / 1000;
    const worked = paused.at(-1)?.elapsed_s ?? 0;
    expect(wall).toBeGreaterThan(worked);
    const cost = spendChart.plot(stood).series[0]?.marks.at(-1)?.y ?? 0;
    expect(cost).toBeLessThanOrEqual(worked * 0.0006);
    expect(spendChart.plot(stood).references?.[0]).toMatchObject({ label: 'Paused for 21 s' });
  });

  it('warns when the run costs more than the highest estimate', () => {
    const dear = measures(gpu, { ...PLAN, price_per_hour_micros: '4320000' } as Partial<Run>);
    expect(say(spendChart, dear)).toMatchObject({
      finding: 'The run cost €0.45. That is €0.20 more than the highest estimate of €0.25',
      tone: 'warn',
    });
  });

  it('has no spend without a price', () => {
    expect(hasSpend(measures(gpu))).toBe(false);
  });
});

it('keeps the time of a crash apart from a pause', () => {
  const crashed = paused.filter((event) => event.type !== 'end');
  expect(pausesOf(crashed)[0]).toMatchObject({ wanted: false, step: 56 });
});
