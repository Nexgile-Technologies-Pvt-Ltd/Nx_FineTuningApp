/**
 * What the launch form holds, and the choices it sends. The engine turns those choices into the
 * run file, for the screen and for every other program, so that both get the same file (TRN-8).
 */
import { type FormErrors, parseNumber } from '@nexgile/ui';
import type { Choices, Options, Recommendation, Run, RunSettings, Settings } from './data';

export const MOST_CANDIDATES = 5;
/** Tool-using agents: the engine takes 1 to 32 tool turns, and proposes 6 (`ToolsRef.max_turns`). */
export const MOST_TURNS = 32;
const TURNS = '6';

export type Bits = '16' | '8' | '4';
export type SchedulerName = Settings['scheduler'] & string;
/** What the first part learns from: answers, plain text, or graders (reinforcement tuning). */
export type FirstMethod = 'sft' | 'continued_pretraining' | 'grpo';
/** How it learns from good and bad answers. */
export type PairsMethod = 'dpo' | 'kto' | 'orpo';
/** What is trained: an adapter, or every weight (`none`). */
export type Tuning = 'lora' | 'dora' | 'none';

const FIRST_METHODS: ReadonlySet<string> = new Set<FirstMethod>([
  'sft',
  'continued_pretraining',
  'grpo',
]);
const PAIRS_METHODS: ReadonlySet<string> = new Set<PairsMethod>(['dpo', 'kto', 'orpo']);

export interface LaunchValues {
  name: string;
  models: readonly string[];
  dataset: string;
  preferences: string;
  method: FirstMethod;
  /** Reinforcement tuning: `stages[].grader` of the run file as text. See `graderValue`. */
  grader: string;
  /** Tool-using agents: `stages[].tools` without its turns, as text, or empty. See `toolsValue`. */
  tools: string;
  max_turns: string;
  pairs_method: PairsMethod;
  tuning: Tuning;
  bits: Bits;
  target: string;
  epochs: string;
  learning_rate: string;
  scheduler: SchedulerName;
  batch_size: string;
  gradient_accumulation: string;
  max_length: string;
  warmup: string;
  rank: string;
  alpha: string;
  dropout: string;
  early_stopping: boolean;
  patience: string;
  min_change: string;
  /** Empty means ten times in each part. */
  every_steps: string;
  seed: string;
  dpo_epochs: string;
  dpo_learning_rate: string;
  dpo_beta: string;
}

/** What is different for one candidate. */
export interface OwnChoices {
  bits?: Bits;
  /** Why it starts although the estimate says that it does not fit. */
  reason?: string;
}

/** Moves the point without leaving 0.07000000000000001 in the run file. */
const times = (value: number, factor: number) => Number((value * factor).toPrecision(12));

/** Settings that the engine has a recommendation for, and their fields in the run file. */
export const FIELD = {
  bits: 'precision.weights_bits',
  epochs: 'stages[0].settings.epochs',
  learning_rate: 'stages[0].settings.learning_rate',
  scheduler: 'stages[0].settings.scheduler',
  warmup: 'stages[0].settings.warmup_ratio',
  batch_size: 'stages[0].settings.batch_size',
  gradient_accumulation: 'stages[0].settings.gradient_accumulation',
  max_length: 'stages[0].settings.max_length',
  rank: 'adapter.rank',
  alpha: 'adapter.alpha',
  dropout: 'adapter.dropout',
  dpo_epochs: 'stages[1].settings.epochs',
  dpo_learning_rate: 'stages[1].settings.learning_rate',
  dpo_beta: 'stages[1].settings.beta',
  patience: 'validation.patience',
  seed: 'seed',
} as const satisfies Partial<Record<keyof LaunchValues, string>>;

export type SettingName = keyof typeof FIELD;

/** With an adapter to begin with, or with ORPO or KTO, preferences can be the only part. */
const ONLY_PREFERENCES: Partial<Record<SettingName, string>> = {
  bits: FIELD.bits,
  batch_size: FIELD.batch_size,
  gradient_accumulation: FIELD.gradient_accumulation,
  max_length: FIELD.max_length,
  rank: FIELD.rank,
  alpha: FIELD.alpha,
  dropout: FIELD.dropout,
  dpo_epochs: FIELD.epochs,
  dpo_learning_rate: FIELD.learning_rate,
  dpo_beta: 'stages[0].settings.beta',
  patience: FIELD.patience,
  seed: FIELD.seed,
};

/** The fields of the run file that a recommendation is about. */
export function fieldsOf(advice: Recommendation): Partial<Record<SettingName, string>> {
  const isAlone = advice.settings.some((it) => it.field === ONLY_PREFERENCES.dpo_beta);
  return isAlone ? ONLY_PREFERENCES : FIELD;
}

/** The recommended values as they stand in the form. Those of a part that is left out are missing. */
export function suggestedValues(advice: Recommendation): Partial<Record<SettingName, string>> {
  const values = new Map(advice.settings.map((it) => [it.field, it.value]));
  const found: Partial<Record<SettingName, string>> = {};
  for (const [name, field] of Object.entries(fieldsOf(advice)) as [SettingName, string][]) {
    const value = values.get(field);
    if (value === undefined) continue;
    const isShare = name === 'warmup' || name === 'dropout';
    found[name] = String(isShare && typeof value === 'number' ? times(value, 100) : value);
  }
  return found;
}

/** What changes when the recommendation does: the settings that nobody has touched. */
export function follow(
  values: LaunchValues,
  before: Partial<Record<SettingName, string>>,
  after: Partial<Record<SettingName, string>>,
): { name: SettingName; from: string; to: string }[] {
  return (Object.entries(after) as [SettingName, string][])
    .map(([name, to]) => ({ name, from: String(values[name]), to }))
    .filter(({ name, from, to }) => from !== to && (from === '' || from === before[name]));
}

const EMPTY = Object.fromEntries(Object.keys(FIELD).map((name) => [name, '']));

/** The method that the recommendation has chosen for a part, among those it offers. */
const chosenIn = (advice: Recommendation, place: 'first' | 'pairs' | 'tuning') =>
  advice.offers.find((it) => it.place === place && it.chosen)?.value;

/** Only the pairs, without a part before them in this run. */
export const onlyPairs = (values: Pick<LaunchValues, 'dataset'>, begin: Options['begin']) =>
  begin !== null || values.dataset === '';

export function startValues(options: Options, today: string): LaunchValues {
  const first = (kind: 'chat' | 'preference') =>
    options.datasets.find((it) => it.blocked_reason === null && it.kinds.includes(kind))
      ?.version_id ?? '';
  const { begin, recommendation } = options;
  const chats = begin ? '' : first('chat');
  // Without conversations or text, the pairs can be enough.
  const alone = begin !== null || chats === '';
  return {
    name: `${options.line_name}${begin ? ', preferences' : ''}, ${today}`,
    models: options.suggested,
    dataset: chats,
    preferences: alone ? first('preference') : '',
    method: (chosenIn(recommendation, 'first') ?? 'sft') as FirstMethod,
    grader: '',
    tools: '',
    max_turns: TURNS,
    pairs_method: (chosenIn(recommendation, 'pairs') ??
      (begin || !alone ? 'dpo' : 'orpo')) as PairsMethod,
    tuning: (begin?.adapter.type ?? chosenIn(recommendation, 'tuning') ?? 'lora') as Tuning,
    target: options.targets[0]?.id ?? 'local',
    early_stopping: options.recommendation.validation.early_stopping,
    min_change: String(options.recommendation.validation.min_change),
    every_steps: String(options.recommendation.validation.every_steps ?? ''),
    // Those of the second part come when preferences are chosen.
    ...EMPTY,
    ...suggestedValues(options.recommendation),
  } as LaunchValues;
}

/** The form with the choices of an earlier run, to start another one like it. */
export function valuesLike(
  values: LaunchValues,
  run: Pick<Run, 'model_id'>,
  { parts, adapter, precision, validation, seed }: RunSettings,
): LaunchValues {
  const answers = parts.find((it) => FIRST_METHODS.has(it.method));
  const pairs = parts.find((it) => PAIRS_METHODS.has(it.method));
  // Without answers it went on from another adapter, and this form does not begin with one.
  if (!answers) return values;
  const { settings } = answers;
  const share = (value: number | undefined) => String(times(value ?? 0, 100));
  return {
    ...values,
    models: [run.model_id],
    dataset: answers.dataset_version_id,
    method: answers.method as FirstMethod,
    tuning: adapter.type as Tuning,
    bits: String(precision.weights_bits) as Bits,
    epochs: String(settings.epochs),
    learning_rate: String(settings.learning_rate),
    scheduler: settings.scheduler as SchedulerName,
    warmup: share(settings.warmup_ratio),
    batch_size: String(settings.batch_size),
    gradient_accumulation: String(settings.gradient_accumulation),
    max_length: String(settings.max_length),
    rank: String(adapter.rank),
    alpha: String(adapter.alpha),
    dropout: share(adapter.dropout),
    early_stopping: validation.early_stopping ?? values.early_stopping,
    patience: String(validation.patience),
    min_change: String(validation.min_change),
    every_steps: String(validation.every_steps ?? ''),
    seed: String(seed),
    ...(pairs && {
      preferences: pairs.dataset_version_id,
      pairs_method: pairs.method as PairsMethod,
      dpo_epochs: String(pairs.settings.epochs),
      dpo_learning_rate: String(pairs.settings.learning_rate),
      dpo_beta: String(pairs.settings.beta),
    }),
  };
}

type NumberName = {
  [Name in keyof LaunchValues]: LaunchValues[Name] extends string ? Name : never;
}[keyof LaunchValues];

/** The lowest and the highest number that makes sense, and whether it must be a whole one. */
const NUMBERS: Partial<Record<NumberName, [min: number, max: number, whole: boolean]>> = {
  batch_size: [1, 4096, true],
  gradient_accumulation: [1, 4096, true],
  max_length: [8, 1_048_576, true],
  patience: [1, 1000, true],
  min_change: [0, 100, false],
  seed: [0, 4_294_967_295, true],
};

const FIRST_NUMBERS: typeof NUMBERS = {
  epochs: [0.01, 1000, false],
  learning_rate: [1e-9, 1, false],
  warmup: [0, 99, false],
};

const ADAPTER_NUMBERS: typeof NUMBERS = {
  rank: [1, 1024, true],
  alpha: [1, 4096, true],
  dropout: [0, 99, false],
};

const DPO_NUMBERS: typeof NUMBERS = {
  dpo_epochs: [0.01, 1000, false],
  dpo_learning_rate: [1e-9, 1, false],
  dpo_beta: [0.001, 10, false],
};

/** Also takes 2e-4, as people write a learning rate. */
export function toNumber(value: string): number | null {
  const plain = value.trim();
  return /^\d+(\.\d+)?e-?\d+$/i.test(plain) ? Number(plain) : parseNumber(plain);
}

export function problemsOf(
  values: LaunchValues,
  options: Pick<Options, 'models' | 'targets' | 'begin'>,
): FormErrors<LaunchValues> {
  const errors: FormErrors<LaunchValues> = {};
  const target = options.targets.find((it) => it.id === values.target);
  if (!values.name.trim()) errors.name = 'Enter a name.';
  if (values.models.length === 0) errors.models = 'Choose at least one model.';
  if (values.models.length > MOST_CANDIDATES)
    errors.models = `Choose at most ${MOST_CANDIDATES} models.`;
  if (target?.uses_mlx) {
    const unknown = options.models.find((it) => it.mlx_reason && values.models.includes(it.id));
    if (unknown) errors.models = `${unknown.name}: ${unknown.mlx_reason}`;
  }
  if (values.preferences && target?.limits.some((it) => it.choice === 'dpo'))
    errors.preferences = options.begin
      ? `Train on a GPU server instead of ${target.name}.`
      : `Choose “Leave it out”, or train on a GPU server instead of ${target.name}.`;
  if (options.begin) {
    if (!values.preferences) errors.preferences = 'Choose a dataset version with preference pairs.';
  } else if (!values.dataset && !values.preferences) errors.dataset = 'Choose a dataset version.';
  else if (values.dataset && values.method === 'grpo' && !values.grader)
    errors.grader = 'Choose graders that passed their test with this dataset version.';
  else if (!values.dataset && values.pairs_method === 'dpo')
    errors.pairs_method =
      'DPO goes on from a first part. Choose a dataset version for it, or choose ORPO or KTO.';
  if (!options.begin && values.dataset && values.method === 'grpo' && values.tools) {
    const turns = toNumber(values.max_turns);
    if (turns === null || turns < 1 || turns > MOST_TURNS || !Number.isInteger(turns))
      errors.max_turns = `Enter a whole number from 1 to ${MOST_TURNS}.`;
  }
  if (values.tuning === 'none' && !options.begin) {
    if (values.bits !== '16') errors.bits = 'Full tuning trains every weight, and needs 16 bits.';
    if (values.preferences && values.pairs_method !== 'orpo')
      errors.pairs_method =
        'DPO and KTO compare the model with a frozen copy of itself, so they need an adapter. Choose ORPO, or train an adapter.';
  }
  const pairsOnly = onlyPairs(values, options.begin);
  const numbers = {
    ...NUMBERS,
    ...(!pairsOnly && FIRST_NUMBERS),
    ...(!options.begin && values.tuning !== 'none' && ADAPTER_NUMBERS),
    ...(values.preferences && DPO_NUMBERS),
  };
  for (const [name, [min, max, whole]] of Object.entries(numbers)) {
    const key = name as NumberName;
    const value = toNumber(values[key]);
    if (value === null || value < min || value > max || (whole && !Number.isInteger(value)))
      errors[key] = `Enter a ${whole ? 'whole ' : ''}number from ${min} to ${max}.`;
  }
  const batch = toNumber(values.batch_size);
  if (pairsOnly && values.pairs_method === 'kto' && batch !== null && batch < 2)
    errors.batch_size = 'KTO compares the answers of one batch, so it needs at least 2 rows in it.';
  const steps = toNumber(values.every_steps);
  if (values.every_steps.trim() && (steps === null || steps < 1 || !Number.isInteger(steps)))
    errors.every_steps = 'Enter a whole number of at least 1, or leave it empty.';
  return errors;
}

/** Whether something can be checked at all. Without that, no run stops early. */
export function hasChecks(values: LaunchValues, options: Pick<Options, 'datasets'>): boolean {
  const chosen = options.datasets.filter((it) =>
    [values.dataset, values.preferences].includes(it.version_id),
  );
  return chosen.length === 0 || chosen.some((it) => it.validation_rows > 0);
}

/** The choices that go to the engine. Call it only when `problemsOf` finds nothing. */
export function toChoices(
  values: LaunchValues,
  own: Readonly<Record<string, OwnChoices>>,
  advice: Recommendation,
  place: { projectId: string; lineId: string },
  begin: Options['begin'] = null,
): Choices {
  const number = (name: NumberName) => toNumber(values[name]) ?? 0;
  const share = (name: NumberName) => times(number(name), 0.01);
  const both = {
    batch_size: number('batch_size'),
    gradient_accumulation: number('gradient_accumulation'),
    max_length: number('max_length'),
  };
  const pairsOnly = onlyPairs(values, begin);
  const answers = () => ({
    method: values.method,
    dataset_version_id: values.dataset,
    ...(values.method === 'grpo' && values.grader && { grader: JSON.parse(values.grader) }),
    ...(values.method === 'grpo' &&
      values.tools && {
        tools: { ...JSON.parse(values.tools), max_turns: number('max_turns') },
      }),
    settings: {
      ...(advice.stages[0] as Settings),
      ...both,
      epochs: number('epochs'),
      learning_rate: number('learning_rate'),
      warmup_ratio: share('warmup'),
      scheduler: values.scheduler,
    },
  });
  const pairs = () => {
    const index = pairsOnly ? 0 : 1;
    // KTO after a first part keeps its own batch: it needs at least 4 rows in one.
    const ownBatch = values.pairs_method === 'kto' && index > 0;
    return {
      method: values.pairs_method,
      dataset_version_id: values.preferences,
      settings: {
        ...((advice.stages[index] ?? advice.stages[0]) as Settings),
        ...(ownBatch ? { max_length: both.max_length } : both),
        epochs: number('dpo_epochs'),
        learning_rate: number('dpo_learning_rate'),
        beta: number('dpo_beta'),
      },
    };
  };
  const precision = (bits: Bits) => ({
    ...advice.precision,
    weights_bits: Number(bits) as 16 | 8 | 4,
  });
  return {
    project_id: place.projectId,
    line_id: place.lineId,
    name: values.name.trim(),
    candidates: values.models.map((id) => {
      const { bits, reason } = own[id] ?? {};
      return {
        model_id: id,
        ...(bits && bits !== values.bits && { precision: precision(bits) }),
        ...(reason && { override_reason: reason }),
      };
    }),
    stages: pairsOnly ? [pairs()] : [answers(), ...(values.preferences ? [pairs()] : [])],
    ...(begin && { start_from: { run_id: begin.run_id, adapter_digest: begin.adapter_digest } }),
    adapter: begin
      ? begin.adapter
      : values.tuning === 'none'
        ? { ...advice.adapter, type: 'none' }
        : {
            ...advice.adapter,
            type: values.tuning,
            rank: number('rank'),
            alpha: number('alpha'),
            dropout: share('dropout'),
          },
    precision: precision(values.bits),
    validation: {
      ...advice.validation,
      early_stopping: values.early_stopping,
      patience: number('patience'),
      min_change: number('min_change'),
      every_steps: toNumber(values.every_steps),
    },
    checkpoints: advice.checkpoints,
    seed: number('seed'),
    target_id: values.target,
  };
}
