/** Words, amounts and periods of the cost screens. */
import type { Schemas } from '@nexgile/api-client';
import { formatMoney, NO_VALUE } from '@nexgile/ui';

export type Total = Schemas['CostTotal'];
export type Entry = Schemas['CostEntryView'];
export type BudgetRow = Schemas['BudgetView'];
export type GroupBy = Schemas['GroupBy'];
export type Activity = Schemas['Activity'];
export type Scope = Schemas['BudgetScope'];

export function money(amount: Schemas['Money'] | null | undefined): string {
  return amount ? formatMoney(Number(amount.amount_micros), amount.currency) : NO_VALUE;
}

/** The sum of a total. Currencies stay apart, and "free" is not the same as "no price". */
export function sum(total: Total): string {
  if (total.amounts.length > 0) return total.amounts.map(money).join(' + ');
  if (total.open_entries === total.entries && total.entries > 0) return 'No price yet';
  return total.entries > 0 ? 'Free' : 'No costs';
}

/** The title above a sum: "$5.00 in all", but only "Free" or "No price yet". */
export const inAll = (total: { amounts: Schemas['Money'][] }, text: string): string =>
  total.amounts.length > 0 ? `${text} in all` : text;

export const GROUPS: ReadonlyArray<{ value: GroupBy; label: string }> = [
  { value: 'project', label: 'Project' },
  { value: 'line', label: 'Model line' },
  { value: 'job', label: 'Job' },
  { value: 'agent', label: 'Agent' },
  { value: 'business_unit', label: 'Business unit' },
  { value: 'cost_centre', label: 'Cost centre' },
  { value: 'activity', label: 'Kind of work' },
  { value: 'model', label: 'Model or GPU' },
];

export const ACTIVITIES: Record<Activity, string> = {
  training: 'Training',
  generation: 'Making examples',
  evaluation: 'Evaluation',
  serving: 'Answering requests',
};

export const SCOPES: Record<Scope, string> = {
  project: 'Project',
  line: 'Model line',
  job: 'Job',
  agent: 'Agent',
};

/** A name for a row. The engine names projects and lines, and the kinds of work are named here. */
export const rowLabel = (group: GroupBy, row: Total): string =>
  group === 'activity' && row.key ? (ACTIVITIES[row.key as Activity] ?? row.label) : row.label;

/** The filter that shows the costs behind one row. */
export function filterFor(group: GroupBy, key: string | null): Record<string, string> | null {
  switch (group) {
    case 'project':
    case 'line':
    case 'job':
    case 'agent':
      return { [`${group}_id`]: key ?? '' };
    case 'business_unit':
    case 'cost_centre':
    case 'activity':
      return { [group]: key ?? '' };
    default:
      return null;
  }
}

export type Period = 'this_month' | 'last_month' | 'this_year' | 'all';

export const PERIODS: ReadonlyArray<{ value: Period; label: string }> = [
  { value: 'this_month', label: 'This month' },
  { value: 'last_month', label: 'Last month' },
  { value: 'this_year', label: 'This year' },
  { value: 'all', label: 'All time' },
];

/** Months start at 00:00 UTC, as in the budgets. The end is not included. */
export function periodRange(period: Period, now = new Date()): { start?: string; end?: string } {
  const year = now.getUTCFullYear();
  const month = now.getUTCMonth();
  const at = (y: number, m: number) => new Date(Date.UTC(y, m, 1)).toISOString();
  switch (period) {
    case 'this_month':
      return { start: at(year, month), end: at(year, month + 1) };
    case 'last_month':
      return { start: at(year, month - 1), end: at(year, month) };
    case 'this_year':
      return { start: at(year, 0), end: at(year + 1, 0) };
    case 'all':
      return {};
  }
}
