/**
 * Reinforcement tuning on the run screen (TRN-13): do more answers pass the graders, do answers to
 * other questions pass too, how long are the answers, and what did the model write?
 */
import { unwrap } from '@nexgile/api-client';
import {
  Card,
  type Column,
  DataTable,
  EmptyState,
  formatNumber,
  formatShare,
  Load,
  plural,
  useRequest,
} from '@nexgile/ui';
import { type ChartSource, defineChart } from '@nexgile/ui/charts';
import { engine } from '../../app/engine';
import { Conversation, SimulatedNotice } from './agents';
import type { StageOfRun } from './charts';
import type { GraderCheckEvent, RewardEvent, RewardSample, StageValues } from './data';

/** A step in which more answers than this were cut needs a longer limit (proposed). */
const MANY_CUT = 0.2;

const share = (value: number | null | undefined) =>
  value == null ? 'no grade' : formatShare(value);

const tokens = (value: number) => formatNumber(Math.round(value));

function source({ run, datasetVersion, values }: StageOfRun, name: string): ChartSource {
  const { rewards } = values;
  const [first] = rewards;
  const last = rewards.at(-1);
  return {
    name: `${name} of ${run.model_name}, written by the worker from the grades of the app`,
    datasetVersion,
    timeRange: first && last ? { from: first.at, to: last.at } : null,
    sampleSize: rewards.length,
    unit: ['step', 'steps'],
    madeUp: run.sample,
  };
}

/** The check with the best test score. The worker keeps its checkpoint as the result. */
export function bestCheck(values: StageValues): GraderCheckEvent | null {
  return values.graderChecks.reduce<GraderCheckEvent | null>(
    (best, check) =>
      check.test_score != null && (best?.test_score == null || check.test_score > best.test_score)
        ? check
        : best,
    null,
  );
}

export const rewardChart = defineChart<StageOfRun>({
  id: 'reinforcement-reward',
  question: 'Do more answers pass the graders, and do answers to other questions pass too?',
  headline: ({ values }) => {
    const last = values.rewards.at(-1);
    const check = values.graderChecks.at(-1);
    const best = bestCheck(values);
    if (!last) return { finding: 'No answer has been graded yet', action: null, tone: 'info' };
    if (check && check.falls > 0)
      return {
        finding: `The reward rose while the test score fell, ${plural(check.falls, 'check', 'checks')} in a row. The model may be learning a trick of the graders`,
        action: best
          ? `Look at the answers below. The checkpoint of step ${formatNumber(best.step)} has the best test score.`
          : 'Look at the answers below, and make the graders stricter.',
        tone: 'bad',
      };
    if (!check) {
      const finding = `${share(last.reward)} of the answers of step ${formatNumber(last.step)} passed the graders`;
      if (values.rows?.validation_rows === 0)
        return {
          finding: `${finding}. A trick of the graders cannot be seen, because there are no validation questions`,
          action: 'Add validation rows to the dataset before the next run.',
          tone: 'warn',
        };
      return {
        finding: `${finding}, and no other question was asked yet`,
        action: null,
        tone: 'info',
      };
    }
    return {
      finding: `${share(check.test_score)} of the validation questions got an answer that passed at step ${formatNumber(check.step)}${
        best && best.step !== check.step
          ? `. The best was ${share(best.test_score)} at step ${formatNumber(best.step)}`
          : ''
      }`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Rewards and test score'),
  plot: ({ values }) => {
    const best = bestCheck(values);
    return {
      kind: 'line',
      x: { label: 'Step', kind: 'number' },
      y: { label: 'Share that passed', kind: 'number', format: formatShare },
      series: [
        {
          id: 'test',
          name: 'Validation questions, test score',
          marks: values.graderChecks.map((check) => ({
            x: check.step,
            y: check.test_score,
            ...(check.step === best?.step
              ? { tone: 'good' as const, note: 'best checkpoint' }
              : {}),
            ...(check.falls > 0
              ? { tone: 'bad' as const, note: 'the reward rose, this fell' }
              : {}),
          })),
        },
        {
          id: 'reward',
          name: 'Training answers, reward',
          muted: true,
          marks: values.rewards.map((event) => ({ x: event.step, y: event.reward })),
        },
      ],
      references: best
        ? [{ axis: 'x', at: best.step, label: `Best checkpoint, step ${best.step}` }]
        : [],
    };
  },
  behind: ({ mark }, { values }) => <RewardRows values={values} step={Number(mark.x)} />,
});

export const lengthChart = defineChart<StageOfRun>({
  id: 'reinforcement-length',
  question: 'Do the answers grow longer, or are they cut?',
  headline: ({ values }) => {
    const last = values.rewards.at(-1);
    if (!last) return { finding: 'No answer has been written yet', action: null, tone: 'info' };
    const step = formatNumber(last.step);
    if (last.cut > MANY_CUT)
      return {
        finding: `${share(last.cut)} of the answers of step ${step} reached the longest answer and were cut. They get no reward`,
        action: 'Allow longer answers, or ask for short ones in the questions.',
        tone: 'warn',
      };
    if (last.repeats > 0)
      return {
        finding: `${share(last.repeats)} of the answers of step ${step} repeat themselves. They get no reward`,
        action: 'Look at the answers below. A grader that pays for length teaches this.',
        tone: 'warn',
      };
    return {
      finding: `The answers of step ${step} are ${tokens(last.answer_tokens)} tokens long on average, the longest ${tokens(last.longest_answer)}`,
      action: null,
      tone: 'good',
    };
  },
  source: (data) => source(data, 'Length of the answers'),
  plot: ({ values }) => ({
    kind: 'line',
    x: { label: 'Step', kind: 'number' },
    y: { label: 'Tokens', kind: 'number', format: tokens },
    series: [
      {
        id: 'average',
        name: 'Average answer',
        marks: values.rewards.map((event) => ({
          x: event.step,
          y: event.answer_tokens,
          ...(event.cut > MANY_CUT
            ? { tone: 'warn' as const, note: `${share(event.cut)} cut` }
            : {}),
        })),
      },
      {
        id: 'longest',
        name: 'Longest answer',
        muted: true,
        marks: values.rewards.map((event) => ({ x: event.step, y: event.longest_answer })),
      },
    ],
    references: [],
  }),
  behind: ({ mark }, { values }) => <RewardRows values={values} step={Number(mark.x)} />,
});

const AROUND = 10;

const rewardColumns: ReadonlyArray<Column<RewardEvent>> = [
  { id: 'step', header: 'Step', cell: (it) => formatNumber(it.step), align: 'end', minWidth: 4 },
  { id: 'reward', header: 'Passed', cell: (it) => share(it.reward), align: 'end' },
  { id: 'length', header: 'Average tokens', cell: (it) => tokens(it.answer_tokens), align: 'end' },
  { id: 'cut', header: 'Cut', cell: (it) => share(it.cut), align: 'end' },
  { id: 'repeats', header: 'Repeat themselves', cell: (it) => share(it.repeats), align: 'end' },
  { id: 'undecided', header: 'Undecided', cell: (it) => share(it.undecided), align: 'end' },
];

function RewardRows({ values, step }: { values: StageValues; step: number }) {
  return (
    <DataTable
      label={`Answers of the steps around ${step}`}
      columns={rewardColumns}
      rows={values.rewards.filter((it) => Math.abs(it.step - step) <= AROUND)}
      rowId={(it) => String(it.step)}
      layout="fit"
    />
  );
}

/** Never colour alone: the word says it. */
export function verdict(sample: RewardSample): string {
  if (sample.unfinished) return 'Still calling tools after the last turn, no reward';
  if (sample.cut) return 'Cut, no reward';
  if (sample.repeats) return 'Repeats itself, no reward';
  if (sample.passed === null) return 'Undecided, no reward';
  return sample.passed ? 'Passed' : 'Failed';
}

const sampleColumns: ReadonlyArray<Column<RewardSample>> = [
  {
    id: 'step',
    header: 'Step',
    cell: (it) => formatNumber(it.step),
    align: 'end',
    minWidth: 4,
  },
  { id: 'question', header: 'Question', cell: (it) => it.question, minWidth: 12, grow: 2 },
  { id: 'answer', header: 'Answer of the model', cell: (it) => it.answer, minWidth: 16, grow: 3 },
  {
    id: 'reference',
    header: 'Answer of the row',
    cell: (it) => it.reference,
    minWidth: 12,
    grow: 2,
  },
  { id: 'verdict', header: 'Graders', cell: verdict, minWidth: 8 },
  {
    id: 'reason',
    header: 'Why',
    cell: (it) => it.reason || 'no reason given',
    minWidth: 10,
    grow: 2,
  },
  { id: 'tokens', header: 'Tokens', cell: (it) => formatNumber(it.tokens), align: 'end' },
];

/** Two answers of each step, newest first: one that passed and one that did not. */
export function SampleAnswers({ runId, refreshKey }: { runId: string; refreshKey: number }) {
  const samples = useRequest(
    (signal) =>
      unwrap(
        engine.GET('/api/v1/training/runs/{run_id}/samples', {
          params: { path: { run_id: runId } },
          signal,
        }),
      ),
    [runId, refreshKey],
  );
  return (
    <Card title="Answers of the model">
      <Load
        state={samples}
        loadingLabel="Loading the answers"
        isEmpty={(found) => found.length === 0}
        whenEmpty={
          <EmptyState title="No answer yet">
            Two answers of each step appear here with what the graders said: one that passed and one
            that did not.
          </EmptyState>
        }
      >
        {(found) =>
          // Older runs and runs without tools have no conversations.
          found.some((it) => it.conversation?.length) ? (
            <div className="nx-stack">
              <SimulatedNotice />
              {found.toReversed().map((it, at) => (
                // Two answers of one step can be the same, so the place names them too.
                <Conversation
                  key={`${it.stage}-${it.step}-${at}`}
                  sample={it}
                  verdict={verdict(it)}
                />
              ))}
            </div>
          ) : (
            <DataTable
              label="Answers of the model, newest first"
              columns={sampleColumns}
              rows={found.toReversed()}
              rowId={(it) => `${it.stage}-${it.step}-${it.answer.slice(0, 40)}-${it.passed}`}
            />
          )
        }
      </Load>
    </Card>
  );
}
