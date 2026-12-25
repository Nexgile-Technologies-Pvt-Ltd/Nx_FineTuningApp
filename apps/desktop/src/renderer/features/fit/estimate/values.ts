/** The fields of an estimate as text, and back. */
import type { Schemas } from '@nexgile/api-client';
import type { FormErrors } from '@nexgile/ui';

export type Inputs = Schemas['FitEstimateInputs-Output'];
export type InputsToSend = Schemas['FitEstimateInputs-Input'];
export type Estimate = Schemas['FitEstimate'];
export type Result = Schemas['FitEstimateResult'];
type Money = Schemas['Money'];

export interface Values {
  volume: string;
  volumeLow: string;
  volumeHigh: string;
  replaces: string;
  inputShare: string;
  cachedShare: string;
  typicalInput: string;
  gpu: string;
  ownRate: string;
  gpus: string;
  speed: string;
  speedNote: string;
  peak: string;
  hours: string;
  otherMonthly: string;
  trainingFrom: 'typed' | 'calculated';
  runs: string;
  low: string;
  high: string;
  note: string;
  model: string;
  averageTokens: string;
  epochs: string;
  bits: '16' | '8' | '4';
  otherOnce: string;
  months: string;
}

/** The choice "a GPU that we own" in the list of GPUs. */
export const OWN = 'own';

/** One text for two fields. No name in the price book holds a line break. */
export const pair = (first: string, second: string): string => `${first}\n${second}`;
const split = (value: string): [string, string] | null => {
  const [first, second] = value.split('\n');
  return first && second ? [first, second] : null;
};

const NUMBER = /^\d+(?:\.\d+)?$/;
const tidy = (text: string): string => text.trim().replaceAll(',', '');

/** Moves the decimal point of a number in text, without any rounding. */
export function shift(text: string, places: number): string {
  const [whole = '', part = ''] = tidy(text).split('.');
  const digits = places >= 0 ? whole + part.padEnd(places, '0') : whole.padStart(1 - places, '0');
  const at = places >= 0 ? whole.length + places : digits.length + places;
  const rest = (places >= 0 ? digits.slice(at) : digits.slice(at) + part).replace(/0+$/, '');
  const front = digits.slice(0, at).replace(/^0+(?=\d)/, '') || '0';
  return rest ? `${front}.${rest}` : front;
}

const amount = (money: Money | null | undefined): string =>
  money ? shift(money.amount_micros, -6) : '';
const text = (value: string | number | null | undefined): string =>
  value === null || value === undefined ? '' : String(value);
/** "0.8000" as "80". */
const percent = (share: string | undefined): string => (share ? shift(share, 2) : '');

export function toValues(inputs: Inputs): Values {
  const { serving, training } = inputs;
  return {
    volume: inputs.volume ? shift(inputs.volume, -6) : '',
    volumeLow: inputs.volume_low ? shift(inputs.volume_low, -6) : '',
    volumeHigh: inputs.volume_high ? shift(inputs.volume_high, -6) : '',
    replaces: inputs.replaces ? pair(inputs.replaces.model, inputs.replaces.path) : '',
    inputShare: percent(inputs.input_share),
    cachedShare: percent(inputs.cached_share_of_input),
    typicalInput: text(inputs.typical_input_tokens),
    gpu: serving.own_hourly
      ? OWN
      : serving.gpu && serving.path
        ? pair(serving.gpu, serving.path)
        : '',
    ownRate: amount(serving.own_hourly),
    gpus: text(serving.at_least),
    speed: text(serving.tokens_per_second),
    speedNote: serving.speed_note,
    peak: text(serving.peak_factor),
    hours: text(serving.hours_per_month),
    otherMonthly: amount(serving.other_per_month),
    trainingFrom: training.model_id && !training.low ? 'calculated' : 'typed',
    runs: text(training.runs),
    low: amount(training.low),
    high: amount(training.high),
    note: training.note,
    model: training.model_id ?? '',
    averageTokens: text(training.average_tokens),
    epochs: text(training.epochs),
    bits: text(training.weight_bits) as Values['bits'],
    otherOnce: amount(inputs.other_one_time),
    months: text(inputs.months),
  };
}

const REQUIRED: ReadonlyArray<keyof Values> = [
  'inputShare',
  'gpus',
  'peak',
  'hours',
  'runs',
  'months',
];
const WHOLE: ReadonlyArray<keyof Values> = [
  'gpus',
  'runs',
  'months',
  'typicalInput',
  'averageTokens',
];
const NUMBERS: ReadonlyArray<keyof Values> = [
  ...new Set([
    ...REQUIRED,
    ...WHOLE,
    'volume',
    'volumeLow',
    'volumeHigh',
    'cachedShare',
    'ownRate',
    'speed',
    'otherMonthly',
    'low',
    'high',
    'epochs',
    'otherOnce',
  ] as const),
];

export function validate(values: Values): FormErrors<Values> {
  const errors: FormErrors<Values> = {};
  for (const name of NUMBERS) {
    const value = tidy(values[name]);
    if (!value) {
      if (REQUIRED.includes(name)) errors[name] = 'Enter a number.';
    } else if (!NUMBER.test(value)) errors[name] = 'Enter a number, for example 12 or 12.5.';
    else if (WHOLE.includes(name) && value.includes('.')) errors[name] = 'Enter a whole number.';
  }
  for (const name of ['inputShare', 'cachedShare'] as const)
    if (!errors[name] && Number(tidy(values[name])) > 100) errors[name] = 'Enter 0 to 100.';
  for (const name of ['gpus', 'peak', 'months'] as const)
    if (!errors[name] && Number(tidy(values[name])) < 1) errors[name] = 'Enter 1 or more.';
  const [low, expected, high] = [values.volumeLow, values.volume, values.volumeHigh].map(tidy);
  if (!expected && (low || high)) errors.volume = 'Enter the expected volume too.';
  if (expected && low && Number(low) > Number(expected))
    errors.volumeLow = 'Enter a number that is not above the expected volume.';
  if (expected && high && Number(high) < Number(expected))
    errors.volumeHigh = 'Enter a number that is not below the expected volume.';
  if (values.trainingFrom === 'typed' && !tidy(values.low) && tidy(values.high))
    errors.low = 'Enter the low cost too.';
  else if (Number(tidy(values.high) || Infinity) < Number(tidy(values.low)))
    errors.high = 'Enter a cost that is not below the low one.';
  return errors;
}

/** The fields as the engine wants them. Call it only when `validate` found nothing. */
export function toInputs(values: Values, before: Inputs, currency: string): InputsToSend {
  const money = (value: string): Money | null =>
    tidy(value) ? { amount_micros: whole(shift(value, 6)), currency } : null;
  const number = (value: string): string | null => tidy(value) || null;
  const volume = (value: string): string | null => (tidy(value) ? whole(shift(value, 6)) : null);
  const replaces = split(values.replaces);
  const gpu = split(values.gpu);
  const typed = values.trainingFrom === 'typed';
  return {
    volume: volume(values.volume),
    volume_low: volume(values.volumeLow),
    volume_high: volume(values.volumeHigh),
    // the note says where the number comes from, so it ends when the number changes
    volume_note: volume(values.volume) === before.volume ? before.volume_note : '',
    input_share: shift(values.inputShare, -2),
    cached_share_of_input: shift(values.cachedShare || '0', -2),
    typical_input_tokens: values.typicalInput ? Number(tidy(values.typicalInput)) : null,
    replaces: replaces ? { model: replaces[0], path: replaces[1] } : null,
    serving: {
      gpu: gpu?.[0] ?? null,
      path: gpu?.[1] ?? null,
      own_hourly: values.gpu === OWN ? money(values.ownRate) : null,
      at_least: Number(tidy(values.gpus)),
      hours_per_month: tidy(values.hours),
      other_per_month: money(values.otherMonthly),
      tokens_per_second: number(values.speed),
      speed_note: values.speedNote,
      peak_factor: tidy(values.peak),
    },
    training: {
      runs: Number(tidy(values.runs)),
      low: typed ? money(values.low) : null,
      high: typed ? money(values.high) : null,
      note: values.note,
      model_id: values.model || null,
      average_tokens: values.averageTokens ? Number(tidy(values.averageTokens)) : null,
      epochs: number(values.epochs) ?? '3',
      weight_bits: Number(values.bits) as 16 | 8 | 4,
      target_id: before.training.target_id,
    },
    other_one_time: money(values.otherOnce),
    months: Number(tidy(values.months)),
    dataset_version_id: before.dataset_version_id,
    task: before.task,
  };
}

/** Parts of a token or of a millionth are cut off. Nobody can enter them on purpose. */
const whole = (value: string): string => value.split('.')[0] ?? '0';
