/**
 * The charts over the steps of a run (VIS-7): does it still learn, does it tell good answers from
 * bad ones, and is it steady? Memory, speed and spend are in `measured-charts.tsx`.
 */
import { formatNumber, formatShare } from '@nexgile/ui';
import { type ChartSource, defineChart, type Reference } from '@nexgile/ui/charts';
import type { Run, StageValues } from './data';
import { pauseLine } from './measured-charts';
import type { Pause } from './measures';
import { StepRows } from './StepRows';

export interface StageOfRun {
  run: Run;
  datasetVersion: string;
  values: StageValues;
  /** Where the run stood still. */
  pauses?: readonly Pause[];
}

const pauseLines = ({ values, pauses = [] }: StageOfRun) =>
  pauses.filter((it) => it.stage === values.stage).map((it) => pauseLine(it, it.step));

/** A value that is not a number has no place on the axis, so a line marks its step. */
function brokenLine(values: StageValues, name: 'loss' | 'grad_norm'): Reference[] {
  const broken = values.steps.find(
    (step) => step.not_finite?.includes(name) || (name === 'loss' && step.loss === null),
  );
  if (!broken) return [];
  return [{ axis: 'x', at: broken.step, label: `Not a number, step ${formatNumber(broken.step)}` }];
}

const four = (value: number) => formatNumber(value, { maximumFractionDigits: 4 });

/** A check counts as a rise only when it is more than this above the lowest one (proposed). */
const CLEAR_RISE = 0.02;

function source({ run, datasetVersion, values }: StageOfRun, name: string): ChartSource {
  const { steps } = values;
  const [first] = steps;
  const last = steps.at(-1);
  return {
    name: `${name} of ${run.model_name}, written by the worker`,
    datasetVersion,
    timeRange: first && last ? { from: first.at, to: last.at } : null,
    sampleSize: steps.length,
    unit: ['step', 'steps'],
    madeUp: run.sample,
  };
}

export const lossChart = defineChart<StageOfRun>({
  id: 'training-loss',
  question: 'Does the model still learn, or does it start to learn the rows by heart?',
  headline: ({ values }) => {
    const { steps, checks, best } = values;
    const broken = steps.find((step) => step.loss === null);
    if (broken)
      return {
        finding: `The run went wrong: the loss stopped being a number at step ${formatNumber(broken.step)}`,
        action: 'Lower the learning rate, then start again.',
        tone: 'bad',
      };
    const last = steps.at(-1);
    if (checks.length === 0) {
      const finding = `The training loss is ${last?.loss == null ? 'not known' : four(last.loss)}`;
      if (values.rows?.validation_rows === 0)
        return {
          finding: `${finding}. Over-fitting cannot be seen, because there are no validation rows`,
          action: 'Add validation rows to the dataset before the next run.',
          tone: 'warn',
        };
      return {
        finding: `${finding}, and nothing was checked with other rows yet`,
        action: null,
        tone: 'info',
      };
    }
    const latest = checks.at(-1);
    if (best?.loss == null || latest?.loss == null)
      return {
        finding: 'The validation loss is not a number',
        action: 'Lower the learning rate, then start again.',
        tone: 'bad',
      };
    if (values.end?.code === 'stopped_early')
      return {
        finding: `The run stopped early, because the validation loss did not get lower any more. The result is step ${formatNumber(best.step)}, with ${four(best.loss)}`,
        action: null,
        tone: 'good',
      };
    if (latest.step !== best.step && latest.loss > best.loss * (1 + CLEAR_RISE))
      return {
        finding: `The validation loss was lowest at step ${formatNumber(best.step)} (${four(best.loss)}), and is ${formatShare(latest.loss / best.loss - 1)} higher now`,
        action: `Use the checkpoint of step ${formatNumber(best.step)}. The app keeps it.`,
        tone: 'warn',
      };
    return {
      finding: `The validation loss is at its lowest, ${four(best.loss)} at step ${formatNumber(best.step)}`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Loss'),
  plot: ({ values, ...rest }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Loss', kind: 'number', format: four },
    series: [
      ...(values.checks.length === 0
        ? []
        : [
            {
              id: 'validation',
              name: 'Validation',
              marks: values.checks.map((check) => ({
                x: check.step,
                y: check.loss,
                ...(check.step === values.best?.step
                  ? { tone: 'good' as const, note: 'best checkpoint' }
                  : {}),
              })),
            },
          ]),
      {
        id: 'training',
        name: 'Training',
        muted: true,
        marks: values.steps.map((step) => ({
          x: step.step,
          y: step.loss,
          ...(step.loss === null ? { tone: 'bad' as const, note: 'not a number' } : {}),
        })),
      },
    ],
    references: [
      ...(values.best
        ? [
            {
              axis: 'x' as const,
              at: values.best.step,
              label: `Best checkpoint, step ${values.best.step}`,
            },
          ]
        : []),
      ...brokenLine(values, 'loss'),
      ...pauseLines({ values, ...rest }),
    ],
  }),
  behind: ({ mark }, { values }) => <StepRows values={values} step={Number(mark.x)} />,
});

export const marginChart = defineChart<StageOfRun>({
  id: 'preference-margin',
  question: 'Does the model tell the better answer from the worse one?',
  headline: ({ values }) => {
    const known = values.steps.filter((step) => step.margin != null);
    const last = known.at(-1);
    const first = known[0];
    if (last?.margin == null || first?.margin == null)
      return { finding: 'There is no margin yet', action: null, tone: 'info' };
    const bothFall =
      last.reward_chosen != null &&
      last.reward_rejected != null &&
      last.reward_chosen < 0 &&
      last.reward_rejected < 0;
    if (last.margin <= 0)
      return {
        finding: `The margin is ${four(last.margin)}, so the worse answers still count as the better ones`,
        action: 'Look at the pairs in the dataset, then train longer.',
        tone: 'warn',
      };
    if (bothFall)
      return {
        finding: `The margin is ${four(last.margin)}, but the better answers become less likely too`,
        action: 'Raise beta or lower the learning rate, and test the answers.',
        tone: 'warn',
      };
    return {
      finding: `The better answers are ahead by ${four(last.margin)}`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Preference margin'),
  plot: ({ values, ...rest }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Reward', kind: 'number', format: four },
    series: [
      {
        id: 'margin',
        name: 'Margin',
        marks: values.steps.map((step) => ({ x: step.step, y: step.margin ?? null })),
      },
      {
        id: 'chosen',
        name: 'Better answers',
        muted: true,
        marks: values.steps.map((step) => ({ x: step.step, y: step.reward_chosen ?? null })),
      },
      {
        id: 'rejected',
        name: 'Worse answers',
        muted: true,
        marks: values.steps.map((step) => ({ x: step.step, y: step.reward_rejected ?? null })),
      },
    ],
    references: [
      { axis: 'y', at: 0, label: 'No difference, 0' },
      ...pauseLines({ values, ...rest }),
    ],
  }),
  behind: ({ mark }, { values }) => <StepRows values={values} step={Number(mark.x)} />,
});

/** A gradient this many times above the steps just before it is a jump (proposed). */
const JUMP = 10;
/** So many steps before it are compared. A gradient falls while a model learns. */
const BEFORE = 20;

function middle(values: readonly number[]): number {
  const sorted = values.toSorted((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)] ?? 0;
}

export const gradientChart = defineChart<StageOfRun>({
  id: 'gradient-norm',
  question: 'Is the training steady?',
  headline: ({ values }) => {
    const known = values.steps.flatMap((step) =>
      step.grad_norm == null ? [] : [{ step: step.step, norm: step.grad_norm }],
    );
    const broken = values.steps.find((step) => step.not_finite?.includes('grad_norm'));
    if (broken)
      return {
        finding: `The gradients stopped being numbers at step ${formatNumber(broken.step)}`,
        action: 'Lower the learning rate, then start again.',
        tone: 'bad',
      };
    const jump = known.reduce(
      (most, { step, norm }, at) => {
        const before = middle(known.slice(Math.max(0, at - BEFORE), at).map((it) => it.norm));
        const times = before > 0 ? norm / before : 0;
        return times > most.times ? { step, times } : most;
      },
      { step: 0, times: 0 },
    );
    if (jump.times > JUMP)
      return {
        finding: `The gradients jumped at step ${formatNumber(jump.step)}, to ${formatNumber(jump.times, { maximumFractionDigits: 0 })} times the size before it`,
        action: 'If the loss rose there too, lower the learning rate.',
        tone: 'warn',
      };
    return {
      finding: `The gradients are steady, with a usual size of ${four(middle(known.map((it) => it.norm)))}`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Gradient norm'),
  plot: ({ values, ...rest }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Gradient norm', kind: 'number', format: four },
    series: [
      {
        id: 'gradient',
        name: 'Gradient norm',
        marks: values.steps.map((step) => ({ x: step.step, y: step.grad_norm ?? null })),
      },
    ],
    references: [...brokenLine(values, 'grad_norm'), ...pauseLines({ values, ...rest })],
  }),
  behind: ({ mark }, { values }) => <StepRows values={values} step={Number(mark.x)} />,
});

const rate = (value: number) => formatNumber(value, { maximumSignificantDigits: 3 });

export const learningRateChart = defineChart<StageOfRun>({
  id: 'learning-rate',
  question: 'How large are the changes of each step?',
  headline: ({ values }) => {
    const rates = values.steps.map((step) => step.learning_rate);
    const highest = Math.max(...rates);
    const now = rates.at(-1) ?? 0;
    return {
      finding:
        now < highest
          ? `The learning rate has fallen from ${rate(highest)} to ${rate(now)}`
          : `The learning rate is ${rate(now)}`,
      action: null,
      tone: 'info',
    };
  },
  source: (data) => source(data, 'Learning rate'),
  plot: ({ values, ...rest }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Learning rate', kind: 'number', format: rate },
    series: [
      {
        id: 'rate',
        name: 'Learning rate',
        marks: values.steps.map((step) => ({ x: step.step, y: step.learning_rate })),
      },
    ],
    references: pauseLines({ values, ...rest }),
  }),
  behind: ({ mark }, { values }) => <StepRows values={values} step={Number(mark.x)} />,
});
