/** Words and amounts of the screens about net savings. */
import type { Schemas } from '@nexgile/api-client';
import { plural } from '@nexgile/ui';

export type SavingsMonth = Schemas['CostSavingsMonth'];
export type Saving = Schemas['CostSaving'];
export type SavingDetails = Schemas['CostSavingDetails'];
export type SavingDay = Schemas['CostSavingDay'];
export type MadePart = Schemas['CostMadePart'];
export type FailedRequest = Schemas['CostFailedRequest'];
export type Sum = Schemas['CostSavingSum'];
export type Kind = Schemas['DeductionKind'];
type Amount = Schemas['Money'];

export const DEDUCTIONS: Record<Kind, string> = {
  training: 'Training',
  examples: 'Making training examples',
  evaluation: 'Evaluation',
  idle_gpus: 'GPUs that waited',
  failed_answers: 'Failed answers and repeats',
  lost_cache: 'Lost prompt cache',
};

export const NOT_AVAILABLE = 'Not available';

const CENT = 10_000;

/** Amounts that belong together have the same number of digits, so that a reader can add them up. */
export function digitsFor(amounts: ReadonlyArray<Amount | null | undefined>): 2 | 6 {
  return amounts.every((it) => !it || Number(it.amount_micros) % CENT === 0) ? 2 : 6;
}

export function exact(amount: Amount | null | undefined, digits: 2 | 6, locale?: string): string {
  if (!amount) return NOT_AVAILABLE;
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: amount.currency,
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Number(amount.amount_micros) / 1_000_000);
}

export const minus = (amount: Amount | null): Amount | null =>
  amount && { ...amount, amount_micros: String(-Number(amount.amount_micros)) };

export const isLoss = (amount: Amount | null): boolean =>
  amount !== null && Number(amount.amount_micros) < 0;

/** All amounts of one statement. */
export const amountsOf = (it: Pick<Saving, 'old_cost' | 'answers_cost' | 'net' | 'deductions'>) => [
  it.old_cost,
  it.answers_cost,
  it.net,
  ...it.deductions.map((one) => one.amount),
];

/** "Saved $12.00", "Lost $3.00", and "at most" when a cost is missing. */
export function result(saving: Pick<Saving, 'net' | 'is_at_most'>, digits: 2 | 6): string {
  const { net, is_at_most: isAtMost } = saving;
  if (!net) return 'No saving is reported';
  if (Number(net.amount_micros) === 0) return 'Saved nothing';
  const shown = exact(isLoss(net) ? minus(net) : net, digits);
  if (isLoss(net)) return isAtMost ? `Lost ${shown} or more` : `Lost ${shown}`;
  return isAtMost ? `Saved at most ${shown}` : `Saved ${shown}`;
}

export function headline(sum: Sum, label: string): string {
  const lines = plural(sum.lines, 'model line', 'model lines');
  return `${result(sum, digitsFor(amountsOf(sum)))} in ${label}, after all costs of ${lines}`;
}

/** What a click on a line of the statement opens. */
export type Part = 'answers' | Kind;

/** The month before the present one is the newest one that is over. */
export function usualMonth(months: ReadonlyArray<{ month: string }>, now = new Date()): string {
  const present = now.toISOString().slice(0, 7);
  const known = months.map((it) => it.month);
  return known.find((it) => it < present) ?? known[0] ?? present;
}

/** The days of a month, for the filter of the ledger. */
export function spanOf(month: string): { start: string; end: string } {
  const [year = 0, number = 1] = month.split('-').map(Number);
  const at = (offset: number) => new Date(Date.UTC(year, number - 1 + offset, 1)).toISOString();
  return { start: at(0), end: at(1) };
}
