/**
 * The two charts of a run: does it still learn, and does it tell good answers from bad ones?
 * The charts for memory, speed and spend come from #53.
 */
import { formatNumber, formatShare } from '@nexgile/ui';
import { type ChartSource, defineChart } from '@nexgile/ui/charts';
import type { Run, StageValues } from './data';
import { StepRows } from './StepRows';

export interface StageOfRun {
  run: Run;
  datasetVersion: string;
  values: StageValues;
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
        finding: `The loss stopped being a number at step ${formatNumber(broken.step)}`,
        action: 'Lower the learning rate, then start again.',
        tone: 'bad',
      };
    const last = steps.at(-1);
    if (checks.length === 0)
      return {
        finding: `The training loss is ${last?.loss == null ? 'not known' : four(last.loss)}, and nothing was checked with other rows yet`,
        action: values.rows?.validation_rows === 0 ? 'Add validation rows to the dataset.' : null,
        tone: values.rows?.validation_rows === 0 ? 'warn' : 'info',
      };
    const latest = checks.at(-1);
    if (best?.loss == null || latest?.loss == null)
      return {
        finding: 'The validation loss is not a number',
        action: 'Lower the learning rate, then start again.',
        tone: 'bad',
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
  plot: ({ values }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Loss', kind: 'number', format: four },
    series: [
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
    ...(values.best && {
      references: [
        {
          axis: 'x' as const,
          at: values.best.step,
          label: `Best checkpoint, step ${values.best.step}`,
        },
      ],
    }),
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
  plot: ({ values }) => ({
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
    references: [{ axis: 'y', at: 0, label: 'No difference, 0' }],
  }),
  behind: ({ mark }, { values }) => <StepRows values={values} step={Number(mark.x)} />,
});
