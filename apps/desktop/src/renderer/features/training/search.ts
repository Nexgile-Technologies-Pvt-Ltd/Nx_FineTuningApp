/** What the search form holds, and the choices it sends. */
import type { FormErrors } from '@nexgile/ui';
import { toNumber } from './choices';
import type { Options, SearchChoices, SearchSetting } from './data';
import { fieldName, isShare, settingValue } from './words';

/** What the user changed for one setting. What is missing comes from the engine. */
export interface OwnRange {
  on?: boolean;
  low?: string;
  high?: string;
}

export interface SearchValues {
  name: string;
  model: string;
  dataset: string;
  target: string;
  ranges: Readonly<Record<string, OwnRange>>;
  hours: string;
  /** Empty means that only the time is limited. */
  money: string;
  trials: string;
}

export const MOST_TRIALS = 200;

export function startSearch(options: Options, today: string): SearchValues {
  const usable = (id: string | undefined) =>
    options.models.some((it) => it.id === id && it.blocked_reason === null);
  return {
    name: `${options.line_name}, search, ${today}`.slice(0, 100),
    model: options.suggested.find(usable) ?? '',
    dataset:
      options.datasets.find(
        (it) => it.blocked_reason === null && it.kinds.includes('chat') && it.validation_rows > 0,
      )?.version_id ?? '',
    target: options.targets[0]?.id ?? 'local',
    ranges: {},
    hours: '8',
    money: '',
    trials: '10',
  };
}

export interface RangeInForm {
  field: string;
  on: boolean;
  low: string;
  high: string;
  /** "0.00001 to 0.001". */
  safe: string;
  unit: string | null;
}

/** Shares stand in per cent in the form. This does not leave 7.000000000000001 there. */
const scaled = (value: number, factor: number) => Number((value * factor).toPrecision(12));

/** The settings with the ranges of the engine, and over them what the user changed. */
export function rangesOf(offered: readonly SearchSetting[], own: SearchValues['ranges']) {
  return offered.map((it): RangeInForm => {
    const factor = isShare(it.field) ? 100 : 1;
    const text = (value: number) => String(scaled(value, factor));
    const mine = own[it.field];
    return {
      field: it.field,
      on: mine?.on ?? it.chosen,
      low: mine?.low ?? text(it.low),
      high: mine?.high ?? text(it.high),
      safe: `${settingValue(it.field, it.safe_low)} to ${settingValue(it.field, it.safe_high)}`,
      unit: factor === 100 ? '%' : null,
    };
  });
}

/** Why this range cannot be searched. The engine checks the safe range. */
export function rangeProblem(range: RangeInForm): string | null {
  if (!range.on) return null;
  const [low, high] = [toNumber(range.low), toNumber(range.high)];
  if (low === null || high === null) return 'Enter two numbers.';
  return low < high ? null : 'The first number has to be lower than the second one.';
}

export function searchProblems(
  values: SearchValues,
  ranges: readonly RangeInForm[],
): FormErrors<SearchValues> {
  const errors: FormErrors<SearchValues> = {};
  if (!values.name.trim()) errors.name = 'Enter a name.';
  if (!values.model) errors.model = 'Choose a model.';
  if (!values.dataset) errors.dataset = 'Choose a dataset version.';
  const wrong = ranges.find((it) => rangeProblem(it) !== null);
  if (wrong) errors.ranges = `${fieldName(wrong.field)}: ${rangeProblem(wrong)}`;
  else if (!ranges.some((it) => it.on)) errors.ranges = 'Choose at least one setting to search.';
  const hours = toNumber(values.hours);
  if (hours === null || hours <= 0 || hours > 10_000)
    errors.hours = 'Enter a number above 0, and at most 10,000.';
  const money = toNumber(values.money);
  if (values.money.trim() && (money === null || money <= 0))
    errors.money = 'Enter an amount above 0, or leave it empty.';
  const trials = toNumber(values.trials);
  if (trials === null || !Number.isInteger(trials) || trials < 2 || trials > MOST_TRIALS)
    errors.trials = `Enter a whole number from 2 to ${MOST_TRIALS}.`;
  return errors;
}

/** The choices that go to the engine. Call it only when `searchProblems` finds nothing. */
export function toSearch(
  values: SearchValues,
  ranges: readonly RangeInForm[],
  place: { projectId: string; lineId: string },
): SearchChoices {
  const number = (text: string) => toNumber(text) ?? 0;
  // What is missing here comes from the recommendation of the engine for this data. The type
  // asks for it all the same, because it has the defaults of the engine in it.
  return {
    launch: {
      project_id: place.projectId,
      line_id: place.lineId,
      name: values.name.trim(),
      candidates: [{ model_id: values.model }],
      stages: [{ method: 'sft', dataset_version_id: values.dataset }],
      target_id: values.target,
    },
    ranges: ranges
      .filter((it) => it.on)
      .map((it) => {
        const factor = it.unit === '%' ? 0.01 : 1;
        return {
          field: it.field,
          low: scaled(number(it.low), factor),
          high: scaled(number(it.high), factor),
        };
      }),
    hours: number(values.hours),
    most_trials: number(values.trials),
    ...(values.money.trim() && {
      most_micros: String(Math.round(number(values.money) * 1_000_000)),
    }),
  } as SearchChoices;
}
