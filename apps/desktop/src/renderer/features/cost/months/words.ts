/** Words of the screens for finance. */
import type { Schemas } from '@nexgile/api-client';
import { ACTIVITIES, type Activity, money } from '../text';

export type MonthRow = Schemas['CostMonth'];
export type MonthDetails = Schemas['CostMonthDetails'];
export type Summary = Schemas['CostMonthSummary'];
export type Charge = Schemas['CostCharge'];
export type LineCount = Schemas['CostLineCount'];
export type RunCount = Schemas['CostRunCount'];
export type Code = Schemas['CostCode'];
export type Rule = Schemas['CostCountingRule'];

export const RUN_KINDS: Record<RunCount['kind'], string> = {
  first_model: 'First model',
  retrain: 'Retrain',
  experiment: 'Experiment',
};

export const CODE_KINDS: Record<Code['kind'], string> = {
  business_unit: 'Business units',
  cost_centre: 'Cost centres',
  activity: 'Kinds of work',
};

export const NOT_ASSIGNED = 'Not assigned';

/** What a code stands for, as the screens call it. */
export function codeLabel(code: Code): string {
  if (code.kind === 'activity') return ACTIVITIES[code.value as Activity] ?? code.value;
  return code.value || NOT_ASSIGNED;
}

/** The sum of a month. "Free" is not the same as "no price". */
export function monthSum(summary: Summary): string {
  if (summary.amounts.length > 0) return summary.amounts.map(money).join(' + ');
  if (summary.entries + summary.corrections === 0) return 'No costs';
  return summary.open_entries > 0 ? 'No price yet' : 'Free';
}

export function chargeSum(charge: Charge): string {
  if (charge.exact_amount === null) return 'No price yet';
  return charge.amount ? money(charge.amount) : 'Free';
}

export const inFile = (name: string | null): string => name ?? NOT_ASSIGNED;

/** "2026-11" as "Nov 2026". */
export function shortMonth(month: string, locale?: string): string {
  return new Date(`${month}-01T00:00:00Z`).toLocaleDateString(locale, {
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

export interface Only {
  business_unit?: string;
  cost_centre?: string;
}

/** The rows of the file for one business unit or cost centre. An empty text is "not assigned". */
export const isWanted = (charge: Charge, only: Only): boolean =>
  (only.business_unit === undefined || (charge.business_unit ?? '') === only.business_unit) &&
  (only.cost_centre === undefined || (charge.cost_centre ?? '') === only.cost_centre);

/** A file of a month that is still open says so in its name. */
export function fileName(what: string, month: string, closed: boolean, only: Only = {}): string {
  const parts = Object.values(only).map((value) => value || 'not assigned');
  const name = [what, month, ...parts, ...(closed ? [] : ['not closed'])].join(' ');
  // without the signs that a file system does not allow in a name
  return `${name.replace(/[\\/:*?"<>|]/g, ' ').trim()}.csv`;
}
