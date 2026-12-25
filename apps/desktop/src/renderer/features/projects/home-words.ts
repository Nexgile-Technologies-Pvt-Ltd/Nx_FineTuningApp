/** What the home screen calls its figures. The numbers themselves come from the engine. */
import type { Schemas } from '@nexgile/api-client';
import { formatDate, formatMoney, formatNumber, formatShare, NO_VALUE, plural } from '@nexgile/ui';

export type HomeValue = Schemas['HomeValue'];
export type HomeRow = Schemas['HomeRow'];
export type HomeSums = Schemas['HomeSums'];
export type HomeStep = Schemas['HomeStep'];
export type HomeSettings = Schemas['HomeSettings'];
export type PeriodKind = Schemas['PeriodKind'];
export type Money = Schemas['Money'];

export const PERIODS: ReadonlyArray<{ value: PeriodKind; label: string }> = [
  { value: 'week', label: 'Week' },
  { value: 'month', label: 'Month' },
  { value: 'quarter', label: 'Quarter' },
];

export const KINDS: Record<HomeRow['kind'], string> = {
  tuned: 'Tuned model',
  open: 'Open model',
  frontier: 'Frontier model',
  gpu: 'GPU',
  none: 'No model',
};

/** The days and the weeks of the report are those of the user. The file and the picture name the zone. */
export const timeZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone;

export const micros = (amount: Money | null | undefined): number =>
  amount ? Number(amount.amount_micros) : 0;

export const money = (amount: Money | null | undefined): string =>
  amount ? formatMoney(micros(amount), amount.currency) : NO_VALUE;

/** How many digits the amounts around this one need, so that they still add up when read. */
export const digitsFor = (largest: number): number =>
  largest === 0 ? 2 : Math.min(6, Math.max(2, 2 - Math.floor(Math.log10(Math.abs(largest) / 1e6))));

/** An amount beside others: all with the same number of digits. A tiny one is never shown as 0. */
export function moneyIn(digits: number, amount: Money | null | undefined): string {
  if (!amount) return NO_VALUE;
  const value = micros(amount);
  if (value !== 0 && Math.abs(value) / 1e6 < 0.5 / 10 ** digits) return money(amount);
  return formatNumber(value / 1e6, {
    style: 'currency',
    currency: amount.currency,
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** For a sentence that already says in which direction it goes. */
export const withoutSign = (amount: Money): string =>
  formatMoney(Math.abs(micros(amount)), amount.currency);

export const tokensOf = (sums: HomeSums): number =>
  Number(sums.input_tokens) + Number(sums.output_tokens);

export const hoursOf = (sums: HomeSums): number => Number(sums.gpu_seconds) / 3600;

export const isEmpty = (sums: Pick<HomeSums, 'requests' | 'gpu_seconds'>): boolean =>
  sums.requests === 0 && Number(sums.gpu_seconds) === 0;

/** Currencies stay apart. No cost, no price and no data are three different things. */
export function paidWords(
  sums: Pick<HomeSums, 'requests' | 'gpu_seconds' | 'paid' | 'requests_without_price'>,
  show: (amount: Money) => string = money,
): string {
  if (isEmpty(sums)) return NO_VALUE;
  if (sums.paid.length > 0) return sums.paid.map((amount) => show(amount)).join(' + ');
  return sums.requests_without_price > 0 ? 'No price yet' : 'None recorded';
}

export function periodWords(period: HomeValue['period']): string {
  const day = (text: string) => new Date(`${text}T00:00:00Z`);
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).formatRange(
    day(period.first_day),
    day(period.last_day),
  );
}

/** A price with all its digits: 0.125 for 1M tokens must not turn into 0.13. */
export function rate(amount: Money | null): string {
  if (!amount) return NO_VALUE;
  return formatNumber(micros(amount) / 1_000_000, {
    style: 'currency',
    currency: amount.currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
}

/** Each rate with the day on which somebody read it. */
export const rateWords = ({ rates = [], currency }: HomeSettings): string[] =>
  rates.map(
    (one) => `1 ${one.currency} = ${one.rate} ${currency}, read on ${formatDate(one.read_on)}`,
  );

const HIDES_A_COST = ['no_gpu_hours', 'gpu_without_price', 'gpu_other_currency'];

/** The costs that nobody recorded or priced. Without them the saving looks higher than it is. */
export const hiddenCosts = ({ notes }: HomeValue): string[] =>
  notes.filter((note) => HIDES_A_COST.includes(note.code)).map((note) => note.text);

/** A saving is only as good as what it covers: most of the requests, and every known cost. */
export const isPartial = (value: HomeValue): boolean =>
  value.total.compared * 2 < value.total.requests || hiddenCosts(value).length > 0;

/** The finding of the period in one sentence: the saving, or a loss. Null if there is neither. */
export function findingOf(value: HomeValue): {
  finding: string;
  tone: 'good' | 'warn' | 'info';
} | null {
  const { saving, would_cost: would, compared, requests } = value.total;
  const baseline = value.settings.baseline;
  if (!saving || !would || !baseline) return null;
  const amount = micros(saving);
  const span = value.period.is_running
    ? `so far this ${value.period.kind}`
    : `in this ${value.period.kind}`;
  const part =
    compared < requests
      ? ` on ${formatNumber(compared)} of ${plural(requests, 'request', 'requests')}`
      : '';
  if (amount === 0) {
    return {
      finding: `The cost ${span}${part} is the same as with “${baseline.model}”`,
      tone: 'info',
    };
  }
  if (amount < 0) {
    return {
      finding: `Lost ${withoutSign(saving)} ${span}${part}: “${baseline.model}” would have been cheaper`,
      tone: 'warn',
    };
  }
  const share = formatShare(amount / micros(would));
  return {
    finding: `Saved ${money(saving)} ${span}${part}, ${share} less than with “${baseline.model}”`,
    tone: isPartial(value) ? 'info' : 'good',
  };
}
