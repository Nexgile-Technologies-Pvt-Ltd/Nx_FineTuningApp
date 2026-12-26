/** The words for models, prompts, steps and money. */
import {
  formatCompact,
  formatDuration,
  formatMoney,
  formatNumber,
  NO_VALUE,
  plural,
  StatusLabel,
} from '@nexgile/ui';
import type { ReactNode } from 'react';
import { big, type Cost, type ModelOption, type PromptSet, type Run, type Why } from './data';

interface Step {
  id: Run['step'];
  title: string;
  about: string;
}

export const STEPS: readonly Step[] = [
  {
    id: 'test',
    title: 'Test both models',
    about: 'The teacher and the untuned student answer the test set. Is there a gap to close?',
  },
  { id: 'answers', title: 'Ask the teacher', about: 'The teacher answers the prompts.' },
  {
    id: 'dataset',
    title: 'Check the answers',
    about: 'Bad answers are left out, and the rest becomes a dataset version.',
  },
  { id: 'training', title: 'Train the student', about: 'The student learns from the answers.' },
  {
    id: 'report',
    title: 'Compare',
    about: 'The student is tested and compared with the teacher and with its untuned self.',
  },
];

/** With scores the teacher writes nothing, so nobody asks it for answers. */
const STEPS_WITH_SCORES: readonly Step[] = STEPS.flatMap((step) => {
  if (step.id === 'answers') return [];
  if (step.id === 'dataset')
    return {
      ...step,
      title: 'Prepare the questions',
      about: 'Questions of the test set are left out, and the rest becomes a dataset version.',
    };
  if (step.id === 'training')
    return { ...step, about: 'The student writes answers, and the teacher scores each word.' };
  return step;
});

/** Both models did the test of the task already, in the distillation that is repaired. */
const forRepair = (steps: readonly Step[]): readonly Step[] =>
  steps.flatMap((step) => {
    if (step.id === 'test') return [];
    if (step.id === 'report')
      return {
        ...step,
        about: 'The student is tested on its task and in general skills, as before the repair.',
      };
    return step;
  });

export function stepsOf(run: Pick<Run, 'method' | 'repairs_run_id'>): readonly Step[] {
  const steps = run.method === 'on_policy' ? STEPS_WITH_SCORES : STEPS;
  return run.repairs_run_id === null ? steps : forRepair(steps);
}

/** In the order in which the engine looks for them. */
export const WHY: Readonly<Record<Why, { name: string; about: string }>> = {
  expert_answered: {
    name: 'An expert answered',
    about: 'An expert row has the same prompt, so the teacher was not asked.',
  },
  teacher_locked: {
    name: 'Teacher locked',
    about: 'The licence of the teacher of this category does not allow it, so it was not asked.',
  },
  not_asked: { name: 'Not asked', about: 'Somebody went on before the teacher had answered them.' },
  passage_gone: {
    name: 'Passage changed',
    about: 'The passage of the document is not the one that the prompt was made from.',
  },
  no_answer: {
    name: 'No answer',
    about: 'The service failed each time, the prompt is too long, or the answer was empty.',
  },
  refused: { name: 'Refused', about: 'The teacher says that it cannot answer.' },
  cut: { name: 'Cut off', about: 'It did not end before the longest answer that you allow.' },
  reasoning_left: {
    name: 'Reasoning mixed in',
    about: 'Reasoning steps could not be told apart from the answer.',
  },
  loops: { name: 'Loop', about: 'The same words again and again.' },
  too_long: { name: 'Too long', about: 'Much longer than what the experts write.' },
  repeated: { name: 'Repeated', about: 'Another answer to the same prompt says the same.' },
  in_test_data: { name: 'In the test set', about: 'The test set asks the same.' },
  not_supported: {
    name: 'Not supported',
    about: 'The passages that it cites do not say this.',
  },
};

const LEFT_OUT: Record<PromptSet['left_out'][number]['reason'], string> = {
  repeated: 'repeated',
  in_test_data: 'in the test data',
  test_row: 'kept for testing',
  uses_tools: 'with tools',
  not_readable: 'not readable',
};

/** "3 left out: 2 repeated, 1 in the test data." */
export function leftOutWords(set: PromptSet): string {
  const total = set.left_out.reduce((sum, one) => sum + one.count, 0);
  if (total === 0) return 'Nothing was left out.';
  const parts = set.left_out.map((one) => `${formatNumber(one.count)} ${LEFT_OUT[one.reason]}`);
  return `${formatNumber(total)} left out: ${parts.join(', ')}.`;
}

/** Licence, size and context of a model, in one line. */
export function aboutModel(model: ModelOption): string {
  return [
    ...(model.kind === 'tuned' ? ['made in this project'] : []),
    model.licence ?? 'licence not known',
    model.parameters === null
      ? 'size not published'
      : `${formatCompact(big(model.parameters))} parameters`,
    model.context_tokens === null
      ? 'context not known'
      : `takes ${formatNumber(model.context_tokens)} tokens`,
  ].join(', ');
}

/** What is left to do before the model can work on this computer. */
export const toLoad = (model: ModelOption): string | false =>
  !model.files_here && model.place !== 'connection' && 'Has to be downloaded first';

/** Whether the model runs on this computer, or who answers in its place. */
export function whereItRuns(model: ModelOption): ReactNode {
  if (model.place === 'connection')
    return (
      <StatusLabel tone={model.stays_here ? 'good' : 'info'}>
        {model.stays_here ? 'Answers inside your network' : 'Answers outside this computer'}
      </StatusLabel>
    );
  switch (model.runs_here) {
    case 'yes':
      return <StatusLabel tone="good">Runs here</StatusLabel>;
    case 'perhaps':
      return <StatusLabel tone="warn">May run here, close to the limit</StatusLabel>;
    case 'no':
      return <StatusLabel tone="quiet">Does not run here</StatusLabel>;
    default:
      return <StatusLabel tone="quiet">Not known if it runs here</StatusLabel>;
  }
}

export function costRange(cost: Cost): string {
  if (cost.low_micros === null || cost.high_micros === null || cost.currency === null)
    return NO_VALUE;
  const money = (micros: string) => formatMoney(Number(micros), cost.currency ?? '');
  if (cost.high_micros === '0') return 'nothing';
  return cost.low_micros === cost.high_micros
    ? money(cost.high_micros)
    : `${money(cost.low_micros)} to ${money(cost.high_micros)}`;
}

/** "30 min to 1 h". */
export function timeRange(low: number | null, high: number | null): string {
  if (low === null || high === null) return NO_VALUE;
  return low === high ? formatDuration(high) : `${formatDuration(low)} to ${formatDuration(high)}`;
}

/** The part of one teacher: "“Travel” and “Home”, and everything else". */
export function partInWords(it: { categories: readonly string[]; for_the_rest: boolean }): string {
  const names = it.categories.map((name) => `“${name}”`);
  const last = names.pop();
  if (last === undefined) return 'everything else';
  const all = names.length > 0 ? `${names.join(', ')} and ${last}` : last;
  return it.for_the_rest ? `${all}, and everything else` : all;
}

/** With a capital letter, for a cell of a table. */
export const asTitle = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** A gap between two scores: "35 points". */
export const points = (value: number) => plural(value, 'point', 'points');

export const promptsInWords = (count: number) => plural(count, 'prompt', 'prompts');
