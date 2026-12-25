/**
 * What the launch form holds, and the choices it sends. The engine turns those choices into the
 * run file, for the screen and for every other program, so that both get the same file (TRN-8).
 */
import { type FormErrors, parseNumber } from '@nexgile/ui';
import type { Choices, Options, Recommendation, Settings } from './data';

export const MOST_CANDIDATES = 5;

export type Bits = '16' | '8' | '4';
export type SchedulerName = Settings['scheduler'] & string;

export interface LaunchValues {
  name: string;
  models: readonly string[];
  dataset: string;
  preferences: string;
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

/** The recommended values as they stand in the form. Those of a part that is left out are missing. */
export function suggestedValues(advice: Recommendation): Partial<Record<SettingName, string>> {
  const values = new Map(advice.settings.map((it) => [it.field, it.value]));
  const found: Partial<Record<SettingName, string>> = {};
  for (const [name, field] of Object.entries(FIELD) as [SettingName, string][]) {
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

export function startValues(options: Options, today: string): LaunchValues {
  const free = options.datasets.filter(
    (it) => it.blocked_reason === null && it.kinds.includes('chat'),
  );
  return {
    name: `${options.line_name}, ${today}`,
    models: options.suggested,
    dataset: free[0]?.version_id ?? '',
    preferences: '',
    target: options.targets[0]?.id ?? 'local',
    early_stopping: options.recommendation.validation.early_stopping,
    // Those of the second part come when preferences are chosen.
    ...EMPTY,
    ...suggestedValues(options.recommendation),
  } as LaunchValues;
}

type NumberName = {
  [Name in keyof LaunchValues]: LaunchValues[Name] extends string ? Name : never;
}[keyof LaunchValues];

/** The lowest and the highest number that makes sense, and whether it must be a whole one. */
const NUMBERS: Partial<Record<NumberName, [min: number, max: number, whole: boolean]>> = {
  epochs: [0.01, 1000, false],
  learning_rate: [1e-9, 1, false],
  batch_size: [1, 4096, true],
  gradient_accumulation: [1, 4096, true],
  max_length: [8, 1_048_576, true],
  warmup: [0, 99, false],
  rank: [1, 1024, true],
  alpha: [1, 4096, true],
  dropout: [0, 99, false],
  patience: [1, 1000, true],
  seed: [0, 4_294_967_295, true],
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
  options: Pick<Options, 'models' | 'targets'>,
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
    errors.preferences = `Choose “Leave it out”, or train on a GPU server instead of ${target.name}.`;
  if (!values.dataset) errors.dataset = 'Choose a dataset version.';
  const numbers = values.preferences ? { ...NUMBERS, ...DPO_NUMBERS } : NUMBERS;
  for (const [name, [min, max, whole]] of Object.entries(numbers)) {
    const key = name as NumberName;
    const value = toNumber(values[key]);
    if (value === null || value < min || value > max || (whole && !Number.isInteger(value)))
      errors[key] = `Enter a ${whole ? 'whole ' : ''}number from ${min} to ${max}.`;
  }
  return errors;
}

/** The choices that go to the engine. Call it only when `problemsOf` finds nothing. */
export function toChoices(
  values: LaunchValues,
  own: Readonly<Record<string, OwnChoices>>,
  advice: Recommendation,
  place: { projectId: string; lineId: string },
): Choices {
  const number = (name: NumberName) => toNumber(values[name]) ?? 0;
  const share = (name: NumberName) => times(number(name), 0.01);
  const sft: Settings = {
    ...(advice.stages[0] as Settings),
    epochs: number('epochs'),
    learning_rate: number('learning_rate'),
    batch_size: number('batch_size'),
    gradient_accumulation: number('gradient_accumulation'),
    max_length: number('max_length'),
    warmup_ratio: share('warmup'),
    scheduler: values.scheduler,
  };
  const dpo: Settings = {
    ...(advice.stages[1] as Settings),
    epochs: number('dpo_epochs'),
    learning_rate: number('dpo_learning_rate'),
    beta: number('dpo_beta'),
    batch_size: sft.batch_size,
    gradient_accumulation: sft.gradient_accumulation,
    max_length: sft.max_length,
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
    stages: [
      { method: 'sft', dataset_version_id: values.dataset, settings: sft },
      ...(values.preferences
        ? [{ method: 'dpo' as const, dataset_version_id: values.preferences, settings: dpo }]
        : []),
    ],
    adapter: {
      ...advice.adapter,
      rank: number('rank'),
      alpha: number('alpha'),
      dropout: share('dropout'),
    },
    precision: precision(values.bits),
    validation: {
      ...advice.validation,
      early_stopping: values.early_stopping,
      patience: number('patience'),
    },
    checkpoints: advice.checkpoints,
    seed: number('seed'),
    target_id: values.target,
  };
}
