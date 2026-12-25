/**
 * What the start form holds, and the choices that it sends. The engine turns those choices into
 * the run file, for the screen and for every other program, so that both get the same file.
 */
import { type FormErrors, parseNumber } from '@nexgile/ui';
import type { Choices, ModelOption, Options, PromptSet, RepairOffer } from './data';

export type Bits = '16' | '8' | '4';
export type Method = NonNullable<Choices['method']>;
export type Divergence = NonNullable<NonNullable<Choices['on_policy']>['divergence']>;

export interface Values {
  name: string;
  /** The student learns from texts of the teacher, or from its scores for the student's own. */
  method: Method;
  /** It takes every prompt whose category has no teacher of its own. */
  teacher: string;
  /** The teacher of a category, by its name. Empty means `teacher`. */
  category_teachers: Readonly<Record<string, string>>;
  student: string;
  prompts: string;
  budget: string;
  currency: string;
  /** Empty means all prompts of the set. */
  sample: string;
  answers: string;
  longest_answer: string;
  /** Empty means what fits the number of answers, or the method. */
  temperature: string;
  /** Only for scores: how the two models are compared. */
  divergence: Divergence;
  teacher_bits: Bits;
  keep_reasoning: boolean;
  show_passages: boolean;
  minimum_gap: string;
  /** The dataset version with rows of experts. Empty means none. */
  experts: string;
  every_expert_row: boolean;
  expert_weight: string;
  /** The model that compares the answers with their passages. Empty means none. */
  judge: string;
  /** Empty means no limit. */
  longer_than_experts: string;
  /** What the student is compared with: `SUGGESTED`, `NO_ORDINARY`, or a dataset version. */
  ordinary: string;
  /** At the end, what the student forgot besides its task. */
  general_skills: boolean;
  target: string;
  bits: Bits;
  rank: string;
  epochs: string;
  learning_rate: string;
  max_length: string;
  seed: string;
}

/** The app looks for a dataset with answers of people. */
export const SUGGESTED = 'suggested';
/** No ordinary fine-tune beside the student. */
export const NO_ORDINARY = 'none';

/** Answers to questions that the plan asked. They count for this start only. */
export interface Answers {
  acceptPart?: boolean;
  overrideReason?: string;
}

const text = (value: number) => String(value);

export function startValues(options: Options): Values {
  const { defaults } = options;
  const teacher = options.teachers.find((it) => it.id === options.default_teacher_id);
  const size = Number(teacher?.parameters ?? Number.POSITIVE_INFINITY);
  const free = options.students.filter(
    (it) => it.blocked_reason === null && it.parameters !== null && Number(it.parameters) < size,
  );
  return {
    name: 'Distillation',
    method: 'written_answers',
    teacher: teacher && teacher.blocked_reason === null ? teacher.id : '',
    category_teachers: {},
    student: (free.find((it) => it.files_here) ?? free[0])?.id ?? '',
    prompts: options.prompt_sets[0]?.id ?? '',
    budget: '',
    currency: 'USD',
    sample: '',
    answers: text(defaults.answers_per_prompt),
    longest_answer: text(defaults.longest_answer),
    temperature: '',
    divergence: defaults.on_policy.divergence ?? 'reverse_kl',
    teacher_bits: text(defaults.on_policy.teacher_bits ?? 16) as Bits,
    keep_reasoning: false,
    show_passages: true,
    minimum_gap: text(defaults.minimum_gap),
    experts: '',
    every_expert_row: false,
    expert_weight: '1',
    judge: '',
    longer_than_experts: text(defaults.longer_than_experts),
    ordinary: SUGGESTED,
    general_skills: true,
    target: options.targets[0]?.id ?? 'local',
    bits: text(defaults.precision.weights_bits ?? 16) as Bits,
    rank: text(defaults.adapter.rank ?? 16),
    epochs: text(defaults.settings.epochs ?? 1),
    learning_rate: text(defaults.settings.learning_rate ?? 0.0002),
    max_length: text(defaults.settings.max_length ?? 2048),
    seed: text(defaults.seed),
  };
}

/** What the form for a repair begins with. The model from before any tuning teaches general
 * prompts, and the student sees the rows of its task again. */
export function repairValues(options: Options, offer: RepairOffer): Values {
  return {
    ...startValues(options),
    name: `Repair of ${offer.first_name}`.slice(0, 100),
    teacher: offer.teacher_id,
    student: offer.teacher_id,
    prompts: options.prompt_sets.find((it) => it.source === 'general')?.id ?? '',
    experts: offer.expert_version_id ?? '',
    every_expert_row: true,
    longer_than_experts: '',
    ordinary: NO_ORDINARY,
    epochs: text(offer.epochs),
  };
}

/** The lowest and the highest number that makes sense, and whether it must be a whole one. */
const NUMBERS = {
  answers: [1, 8, true],
  longest_answer: [16, 32_768, true],
  minimum_gap: [0, 100, false],
  expert_weight: [1, 20, true],
  rank: [1, 1024, true],
  epochs: [0.01, 1000, false],
  learning_rate: [1e-9, 1, false],
  max_length: [8, 1_048_576, true],
  seed: [0, 4_294_967_295, true],
} as const satisfies Partial<Record<keyof Values, readonly [number, number, boolean]>>;

/** Choices about the answers of the teacher. With scores it writes none. */
const ABOUT_WRITTEN_ANSWERS: ReadonlySet<keyof Values> = new Set(['answers', 'expert_weight']);

/** A hosted service writes texts, and gives no scores for the text of another model. */
export const canScore = (model: ModelOption) => model.kind !== 'hosted';

/** Each training has four stages at most, and with scores every teacher needs its own. */
export const MOST_THAT_SCORE = 4;

/** One line for each teacher that has categories of its own in this set of prompts. */
export function teacherLines(
  values: Pick<Values, 'teacher' | 'category_teachers'>,
  set: PromptSet | undefined,
): NonNullable<Choices['teachers']> {
  const lines = new Map<string, string[]>();
  for (const { name } of set?.categories ?? []) {
    const id = values.category_teachers[name];
    if (id && id !== values.teacher) lines.set(id, [...(lines.get(id) ?? []), name]);
  }
  return [...lines].map(([teacher_id, categories]) => ({ teacher_id, categories }));
}

/** Also takes 2e-4, as people write a learning rate. */
export function toNumber(value: string): number | null {
  const plain = value.trim();
  return /^\d+(\.\d+)?e-?\d+$/i.test(plain) ? Number(plain) : parseNumber(plain);
}

/** "25", "25.5" and "25,50" become "25.50". Null when it is no amount above 0. */
export function toAmount(value: string): string | null {
  const amount = parseNumber(value);
  if (amount === null || amount <= 0 || amount >= 1e9) return null;
  return amount.toFixed(2) === '0.00' ? null : amount.toFixed(2);
}

export function problemsOf(values: Values, sets: readonly PromptSet[]): FormErrors<Values> {
  const problems: FormErrors<Values> = {};
  if (!values.name.trim()) problems.name = 'Enter a name.';
  const scores = values.method === 'on_policy';
  if (!values.teacher)
    problems.teacher = `Choose the model that ${scores ? 'scores' : 'writes'} the answers.`;
  if (!values.student) problems.student = 'Choose the model that learns.';
  const set = sets.find((it) => it.id === values.prompts);
  if (!set) problems.prompts = 'Add prompts, or choose a set that is here.';
  if (scores && teacherLines(values, set).length >= MOST_THAT_SCORE)
    problems.category_teachers = `At most ${MOST_THAT_SCORE} teachers can score in one distillation.`;
  if (toAmount(values.budget) === null)
    problems.budget = 'Enter the most that this may cost, such as 25.00.';
  if (!/^[A-Z]{3}$/.test(values.currency.trim()))
    problems.currency = 'Enter three capital letters, such as USD.';
  if (values.sample.trim()) {
    const sample = toNumber(values.sample);
    const most = set?.count ?? Number.POSITIVE_INFINITY;
    if (sample === null || !Number.isInteger(sample) || sample < 1 || sample > most)
      problems.sample = set
        ? `Enter a whole number from 1 to ${set.count}, or leave it empty for all.`
        : 'Enter a whole number, or leave it empty for all.';
  }
  for (const [name, [low, high, whole]] of Object.entries(NUMBERS)) {
    const key = name as keyof typeof NUMBERS;
    if (scores && ABOUT_WRITTEN_ANSWERS.has(key)) continue;
    const value = toNumber(values[key]);
    if (value === null || value < low || value > high || (whole && !Number.isInteger(value)))
      problems[key] = `Enter a ${whole ? 'whole ' : ''}number from ${low} to ${high}.`;
  }
  if (values.temperature.trim()) {
    const temperature = toNumber(values.temperature);
    if (temperature === null || temperature < 0 || temperature > 2)
      problems.temperature = 'Enter a number from 0 to 2, or leave it empty.';
    else if (scores && temperature === 0)
      problems.temperature = 'Enter a number above 0, so that the student tries different answers.';
    else if (!scores && temperature === 0 && toNumber(values.answers) !== 1)
      problems.temperature = 'Several answers need more than 0, or all of them would be the same.';
  }
  if (!scores && values.longer_than_experts.trim()) {
    const times = toNumber(values.longer_than_experts);
    if (times === null || times < 1 || times > 100)
      problems.longer_than_experts = 'Enter a number from 1 to 100, or leave it empty.';
  }
  if (scores && !problems.longest_answer && !problems.max_length) {
    if (Number(toNumber(values.longest_answer)) >= Number(toNumber(values.max_length)))
      problems.longest_answer = 'Enter less than the longest row, so that the question has room.';
  }
  return problems;
}

/** Only for values without problems. */
export function toChoices(
  values: Values,
  answers: Answers,
  options: Options,
  place: { projectId: string; lineId: string; set: PromptSet | undefined; repairs?: string },
): Choices {
  const { defaults } = options;
  const number = (value: string) => toNumber(value) ?? 0;
  const scores = values.method === 'on_policy';
  // What the form has from the other method does not count, and is not sent.
  const experts = scores ? '' : values.experts;
  const teachers = place.repairs === undefined ? teacherLines(values, place.set) : [];
  return {
    project_id: place.projectId,
    line_id: place.lineId,
    name: values.name.trim(),
    teacher_id: values.teacher,
    teachers: teachers.length > 0 ? teachers : null,
    student_id: values.student,
    prompt_set_id: values.prompts,
    method: values.method,
    on_policy: scores
      ? {
          divergence: values.divergence,
          teacher_bits: Number(values.teacher_bits) as 16 | 8 | 4,
        }
      : null,
    budget: { amount: toAmount(values.budget) ?? '0', currency: values.currency.trim() },
    use_prompts: values.sample.trim() ? number(values.sample) : null,
    accept_part: answers.acceptPart ?? false,
    answers_per_prompt: scores ? 1 : number(values.answers),
    longest_answer: number(values.longest_answer),
    temperature: values.temperature.trim() ? number(values.temperature) : null,
    keep_reasoning: !scores && values.keep_reasoning,
    show_passages: !scores && values.show_passages,
    minimum_gap: number(values.minimum_gap),
    expert_version_id: experts || null,
    every_expert_row: experts !== '' && values.every_expert_row,
    expert_weight: experts ? number(values.expert_weight) : 1,
    judge_id: (!scores && values.judge) || null,
    longer_than_experts:
      !scores && values.longer_than_experts.trim() ? number(values.longer_than_experts) : null,
    compare_with_ordinary: values.ordinary !== NO_ORDINARY,
    ordinary_version_id: [SUGGESTED, NO_ORDINARY].includes(values.ordinary)
      ? null
      : values.ordinary,
    test_general_skills: values.general_skills,
    ...(place.repairs !== undefined && { repairs_run_id: place.repairs }),
    // The scale of the adapter stays the same when the rank changes.
    adapter: {
      ...defaults.adapter,
      rank: number(values.rank),
      alpha: Math.max(
        1,
        Math.round(
          (number(values.rank) * (defaults.adapter.alpha ?? 32)) / (defaults.adapter.rank ?? 16),
        ),
      ),
    },
    precision: { ...defaults.precision, weights_bits: Number(values.bits) as 16 | 8 | 4 },
    settings: {
      ...defaults.settings,
      epochs: number(values.epochs),
      learning_rate: number(values.learning_rate),
      max_length: number(values.max_length),
    },
    validation: defaults.validation,
    checkpoints: defaults.checkpoints,
    seed: number(values.seed),
    target_id: values.target,
    override_reason: answers.overrideReason ?? null,
  };
}
