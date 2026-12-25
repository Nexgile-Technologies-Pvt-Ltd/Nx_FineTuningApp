/** Words and numbers of the token use. */
import type { Schemas } from '@nexgile/api-client';
import { formatMoney, formatNumber, plural } from '@nexgile/ui';

export type UsageFile = Schemas['UsageFileView'];
export type Mapping = Schemas['UsageMapping-Input'];
export type Role = Schemas['UsageRole'];
export type Preview = Schemas['UsagePreview'];
export type UsageImport = Schemas['UsageImportView'];
export type Report = Schemas['UsageReport'];
export type Ranking = Schemas['UsageRanking'];
export type Item = Schemas['UsageItem'];
export type Group = Schemas['UsageGroup'];
export type Row = Schemas['UsageRowView'];

export const GROUPS: ReadonlyArray<{ value: Group; label: string }> = [
  { value: 'task', label: 'Task' },
  { value: 'agent', label: 'Agent' },
  { value: 'model', label: 'Model' },
];

const UNNAMED: Record<Group, string> = {
  task: 'No task name',
  agent: 'No agent name',
  model: 'No model name',
};

export const nameOf = (group: Group, name: string | null): string => name ?? UNNAMED[group];

export const ROLES: ReadonlyArray<{ role: Role; label: string; hint?: string }> = [
  { role: 'day', label: 'Date or time' },
  { role: 'task', label: 'Task', hint: 'What the AI does, such as “claims triage”' },
  { role: 'agent', label: 'Agent or app' },
  { role: 'model', label: 'Model' },
  { role: 'requests', label: 'Number of requests' },
  { role: 'input_tokens', label: 'Input tokens' },
  { role: 'output_tokens', label: 'Output tokens' },
  { role: 'cached_input_tokens', label: 'Cached input tokens' },
  { role: 'cache_write_tokens', label: 'Tokens written to the cache' },
  { role: 'spend', label: 'Spend' },
  { role: 'currency', label: 'Currency' },
];

export const STATES: Record<
  UsageImport['state'],
  { label: string; tone: 'good' | 'warn' | 'bad' | 'info' | 'quiet' }
> = {
  running: { label: 'Being read', tone: 'info' },
  done: { label: 'Counts', tone: 'good' },
  already_imported: { label: 'Already there', tone: 'quiet' },
  failed: { label: 'Failed', tone: 'bad' },
  cancelled: { label: 'Stopped', tone: 'quiet' },
  replaced: { label: 'Replaced', tone: 'quiet' },
  removed: { label: 'Removed', tone: 'quiet' },
};

export const whole = (value: string | number | null | undefined): string =>
  value === null || value === undefined ? 'no data' : formatNumber(Number(value));

export function money(amount: Schemas['Money'] | null | undefined): string {
  return amount ? formatMoney(Number(amount.amount_micros), amount.currency) : 'no data';
}

/** All currencies of an item. They are never added up. */
export function spendOf(item: Pick<Item, 'spend'>): string {
  return item.spend.length === 0 ? 'no data' : item.spend.map((it) => money(it.amount)).join(' + ');
}

/** True when a part of the spend does not come from the customer's own file. */
export const isCalculated = (item: Pick<Item, 'spend'>): boolean =>
  item.spend.some(
    (it) => Number(it.calculated.amount_micros) > 0 || Number(it.estimated.amount_micros) > 0,
  );

/** The first sentence of the screen: where most of the money goes. */
export function headline(ranking: Ranking): string | null {
  const known = ranking.items.filter((item) => item.share_percent !== null);
  const [first, second] = known.toSorted((a, b) => (b.share_percent ?? 0) - (a.share_percent ?? 0));
  if (!first || first.share_percent === null || first.share_percent <= 0) return null;
  const name = nameOf(ranking.group_by, first.name);
  const quoted = first.name === null ? name : `“${name}”`;
  const amount = ranking.total.lines_without_spend > 0 ? 'the known spend' : 'the spend';
  const of = ranking.currencies.length > 1 ? `${amount} in ${ranking.currency}` : amount;
  const share = `${formatNumber(first.share_percent)}%`;
  if (!second) return `${quoted} is all of ${of}.`;
  if (first.share_percent >= 50) return `${quoted} alone is ${share} of ${of}.`;
  return `${quoted} costs the most: ${share} of ${of}.`;
}

export const lines = (count: number): string => plural(count, 'line', 'lines');

/** A day such as "2026-12-25". It has no time and no time zone, so it never shifts. */
export function formatDay(day: string | null): string {
  if (day === null) return 'no data';
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).format(
    new Date(`${day}T00:00:00Z`),
  );
}

export function zones(): string[] {
  const all = Intl.supportedValuesOf('timeZone');
  return ['UTC', ...all.filter((zone) => zone !== 'UTC')];
}

export const ownZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
