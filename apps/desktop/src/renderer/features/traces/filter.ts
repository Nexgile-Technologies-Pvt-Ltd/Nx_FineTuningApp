/** Which traces somebody wants to see. It is part of the address, so that "back" finds it again. */
import { OPINIONS } from './opinionWords';
import type { Choices, Filter } from './requests';
import { formatDay, ORIGINS, SIDES, STATES } from './words';

const LISTS = {
  states: Object.keys(STATES),
  origins: Object.keys(ORIGINS),
  sides: Object.keys(SIDES),
  opinions: Object.keys(OPINIONS),
} as const;
const WORDS = [
  'agent_id',
  'model',
  'version_id',
  'line_id',
  'task',
  'since',
  'until',
] as const satisfies ReadonlyArray<keyof Filter>;

export function filterOf(query: URLSearchParams): Filter {
  const filter: Record<string, unknown> = {};
  for (const key of WORDS) if (query.get(key)) filter[key] = query.get(key);
  for (const [key, known] of Object.entries(LISTS)) {
    const chosen = query.getAll(key).filter((value) => known.includes(value));
    if (chosen.length > 0) filter[key] = chosen;
  }
  return filter as Filter;
}

/** Puts a filter into the address. Everything else in the address stays. */
export function withFilter(query: URLSearchParams, filter: Filter): URLSearchParams {
  const next = new URLSearchParams(query);
  for (const key of WORDS) {
    const value = filter[key];
    if (value) next.set(key, value);
    else next.delete(key);
  }
  for (const key of Object.keys(LISTS) as Array<keyof typeof LISTS>) {
    next.delete(key);
    for (const value of filter[key] ?? []) next.append(key, value);
  }
  return next;
}

export const isEmpty = (filter: Filter) => withFilter(new URLSearchParams(), filter).size === 0;

/** The start of a day on this computer, as the engine wants it. */
export function startOf(day: string, daysLater = 0): string | null {
  const [year, month, date] = day.split('-').map(Number);
  if (!year || !month || !date) return null;
  return new Date(year, month - 1, date + daysLater).toISOString();
}

/** The day on this computer, as a date field wants it. */
export function dayOf(instant: string | null | undefined, msBefore = 0): string {
  if (!instant) return '';
  const at = new Date(new Date(instant).getTime() - msBefore);
  const two = (value: number) => String(value).padStart(2, '0');
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
}

/** What a filter lets in, for a list of samples. */
export function inWords(
  filter: Filter,
  names: { agents: Record<string, string>; choices: Choices | null },
): string {
  const { agents, choices } = names;
  const nameIn = (list: { id: string; name: string }[] | undefined, id: string) =>
    list?.find((it) => it.id === id)?.name ?? id;
  const said = [
    filter.agent_id && (agents[filter.agent_id] ?? filter.agent_id),
    filter.states?.map((it) => STATES[it]).join(' or '),
    filter.origins?.map((it) => ORIGINS[it]).join(' or '),
    filter.opinions?.length &&
      `rated ${filter.opinions.map((it) => OPINIONS[it].toLowerCase()).join(' or ')}`,
    filter.model && `model ${filter.model}`,
    filter.version_id && `version ${nameIn(choices?.versions, filter.version_id)}`,
    filter.line_id && `line ${nameIn(choices?.lines, filter.line_id)}`,
    filter.task && `task ${filter.task}`,
    filter.since && `from ${formatDay(filter.since)}`,
    filter.until && `to ${formatDay(new Date(Date.parse(filter.until) - 1).toISOString())}`,
  ].filter(Boolean);
  return said.join(', ') || 'All traces';
}
