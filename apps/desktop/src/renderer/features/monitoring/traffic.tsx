/** The words for the live traffic: what people ask, and how good the answers are (MON-3). */
import type { Schemas } from '@nexgile/api-client';
import { formatDate, StatusLabel, type Tone } from '@nexgile/ui';

export type Traffic = Schemas['LiveTrafficView'];
export type Point = Schemas['TrafficPoint'];
export type Start = Schemas['TrafficStart'];
export type Move = Schemas['InputMove'];
export type InputKind = Schemas['InputKind'];
export type TrafficKind = Schemas['TrafficKind'];

const STATE: Record<Point['state'], { words: string; tone: Tone }> = {
  starting: { words: 'The start is measured', tone: 'info' },
  no_clear_change: { words: 'No clear change', tone: 'good' },
  changed: { words: 'Changed', tone: 'warn' },
  better: { words: 'Clearly better', tone: 'good' },
  expected: { words: 'Changed, as expected', tone: 'info' },
  not_enough_data: { words: 'Not enough data', tone: 'warn' },
  not_run: { words: 'Not scored', tone: 'bad' },
};
const WORSE = { words: 'Got worse', tone: 'bad' as const };

export function pointWords(point: Point): { words: string; tone: Tone } {
  // Other questions are no fault of the model, worse answers are.
  return point.kind === 'quality' && point.state === 'changed' ? WORSE : STATE[point.state];
}

export function PointLabel({ point }: { point: Point }) {
  const { words, tone } = pointWords(point);
  return <StatusLabel tone={tone}>{words}</StatusLabel>;
}

export const INPUT_KINDS: Record<InputKind, string> = {
  task: 'Tasks',
  agent: 'Agents',
  length: 'Lengths of the requests',
  words: 'Words of the questions',
};

export const ONE_OF: Record<InputKind, string> = {
  task: 'Task',
  agent: 'Agent',
  length: 'Length',
  words: 'Word',
};

const DAY = 24 * 60 * 60 * 1000;

/** The engine counts whole days in UTC, and `until` is the first moment that is not counted. */
export function daysWords(since: string, until: string): string {
  const first = formatDate(since.slice(0, 10));
  const last = formatDate(new Date(Date.parse(until) - DAY).toISOString().slice(0, 10));
  return first === last ? first : `${first} to ${last}`;
}

export const daysIn = (point: Point) =>
  Math.round((Date.parse(point.until) - Date.parse(point.since)) / DAY);
