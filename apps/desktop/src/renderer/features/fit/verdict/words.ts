/** The words of the fit check: the questions, the answers, and where each next step leads. */
import type { Schemas } from '@nexgile/api-client';

export type Verdict = Schemas['FitVerdictView'];
export type Finding = Schemas['FitRuleFinding'];
export type Answers = Schemas['FitTaskAnswers'];
export type Limits = Schemas['FitLimits'];
type Name = Verdict['verdict'];

/** The names from the table "The seven verdicts" in docs/requirements.md. */
export const VERDICTS: Record<Name, string> = {
  improve_prompt: 'Improve the prompt',
  use_retrieval: 'Use retrieval',
  use_smaller_model: 'Use a smaller stock model',
  no_payback: 'No payback',
  not_yet: 'Not yet',
  distil: 'Distil',
  fine_tune: 'Fine-tune',
};

const DO_NOT_KNOW = { value: 'unknown', label: 'I do not know' } as const;
const YES_NO = [{ value: 'no', label: 'No' }, { value: 'yes', label: 'Yes' }, DO_NOT_KNOW] as const;

export interface Question {
  name: keyof Answers;
  label: string;
  hint: string;
  options: ReadonlyArray<{ value: string; label: string }>;
}

export const QUESTIONS: ReadonlyArray<Question> = [
  {
    name: 'narrowness',
    label: 'How many kinds of work is this?',
    hint: 'One kind: “Sort a claim into one of six groups.”',
    options: [
      { value: 'one', label: 'One kind of work' },
      { value: 'few', label: 'A few similar kinds' },
      { value: 'many', label: 'Many different kinds' },
      DO_NOT_KNOW,
    ],
  },
  {
    name: 'form',
    label: 'What does an answer look like?',
    hint: 'Look at some right answers side by side.',
    options: [
      { value: 'fixed', label: 'A label, a number, or the same fields each time' },
      { value: 'similar', label: 'Text with the same parts in the same order' },
      { value: 'free', label: 'Free text' },
      DO_NOT_KNOW,
    ],
  },
  {
    name: 'facts',
    label: 'How often do the facts change that the answers rest on?',
    hint: 'For example prices, stock or rules of a product.',
    options: [
      { value: 'stable', label: 'Hardly ever' },
      { value: 'slow', label: 'A few times a year' },
      { value: 'fast', label: 'Every month or more often' },
      DO_NOT_KNOW,
    ],
  },
  {
    name: 'rules',
    label: 'Do people agree on what a right answer is?',
    hint: 'Two people who know the work would give the same answer.',
    options: [
      { value: 'settled', label: 'Yes, the rules are settled' },
      { value: 'changing', label: 'No, the rules still change' },
      DO_NOT_KNOW,
    ],
  },
  {
    name: 'citation',
    label: 'Does each answer have to name its source?',
    hint: 'For example the page of a contract.',
    options: YES_NO,
  },
  {
    name: 'per_person',
    label: 'Does the right answer depend on who is asking?',
    hint: 'For example when some people may not see a document.',
    options: YES_NO,
  },
];

export type Part = 'answer' | 'options' | 'cost' | 'facts' | 'watch';

/** Where a next step leads: a part of this screen, or a screen of another module. */
export type Place = { label: string } & ({ part: Part } | { path: string; route?: string });

export function placeOf(action: string, lineId: string): Place | null {
  switch (action) {
    case 'open_questions':
      return { label: 'Answer the questions', part: 'answer' };
    case 'open_prompts':
      return { label: 'Open the prompts', part: 'options' };
    case 'open_options':
      return { label: 'Open the cheaper options', part: 'options' };
    case 'open_estimate':
      return { label: 'Open cost and payback', part: 'cost' };
    case 'open_line':
      return {
        label: 'Open the model line',
        path: `/projects/lines/${lineId}`,
        route: '/projects/lines/:id',
      };
    case 'open_sources':
      return { label: 'Open the sources', path: '/sources' };
    case 'open_router':
      return { label: 'Open the router', path: '/router' };
    case 'open_tests':
      return { label: 'Open the test sets', path: '/evaluation' };
    case 'open_datasets':
      return { label: 'Open the datasets', path: '/datasets' };
    case 'open_distill':
      return { label: 'Open distillation', path: '/distill' };
    case 'open_training':
      return { label: 'Open the training runs', path: '/training' };
    default:
      return null;
  }
}
