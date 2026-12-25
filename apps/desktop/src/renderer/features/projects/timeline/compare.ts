/**
 * Two periods of a model line side by side. The points of the quality hold 7, 14 or 28 days each and
 * overlap, so only points that do not share a day are added up, and only those inside a period.
 */
import type { Schemas } from '@nexgile/api-client';
import { type Interval, shareDifference, type Span } from '@nexgile/ui/charts';

export type Timeline = Schemas['Timeline'];
export type LineChange = Timeline['changes'][number];

export const DAY = 86_400_000;
/** The longest period before and after a change that is compared by itself (proposed). */
export const MOST_DAYS = 28;

export const time = (iso: string): number => Date.parse(iso);
export const startOfDay = (at: number): number => Math.floor(at / DAY) * DAY;

export interface Scored {
  passed: number;
  total: number;
  /** Days of different groups were judged in different ways. */
  groups: ReadonlySet<number>;
}

/** The scored answers of a period. Null when no point lies in it as a whole. */
export function scoredIn({ quality }: Timeline, period: Span): Scored | null {
  const free = new Map<string, number>();
  const groups = new Set<number>();
  let [passed, total] = [0, 0];
  const newestFirst = [...quality.days].sort((a, b) => time(b.until) - time(a.until));
  for (const day of newestFirst) {
    const [since, until] = [time(day.since), time(day.until)];
    if (day.rate === null || since < period.from) continue;
    if (until > Math.min(period.to, free.get(day.version_id) ?? period.to)) continue;
    free.set(day.version_id, since);
    groups.add(day.group);
    passed += day.good;
    total += day.size;
  }
  return total > 0 ? { passed, total, groups } : null;
}

/** The share of the project's requests that this line answered. */
export function shareIn({ traffic }: Timeline, period: Span): { line: number; all: number } {
  let [line, all] = [0, 0];
  for (const day of traffic.days) {
    if (time(day.start) < period.from || time(day.end) > period.to) continue;
    all += day.requests;
    line += day.versions.reduce((sum, one) => sum + one.requests, 0);
  }
  return { line, all };
}

export interface Saved {
  /** In millionths of the currency, for one day. */
  perDay: number;
  days: number;
  currency: string;
}

/** Only whole days with something to compare count, so a quiet day does not pull it down. */
export function savedIn({ savings }: Timeline, period: Span): Saved | null {
  let [sum, days, currency] = [0, 0, ''];
  for (const { start, end, saving } of savings.days) {
    if (!saving || time(start) < period.from || time(end) > period.to) continue;
    sum += Number(saving.amount_micros);
    days += 1;
    currency = saving.currency;
  }
  return days > 0 ? { perDay: sum / days, days, currency } : null;
}

/** The largest clear change of the questions on any day of the period. */
export function driftIn({ drift }: Timeline, period: Span): number | null {
  const found = drift.days.flatMap(({ until, change }) =>
    change !== null && time(until) > period.from && time(until) <= period.to ? [change] : [],
  );
  return found.length > 0 ? Math.max(...found) : null;
}

export type Verdict = 'lower' | 'higher' | 'unclear' | 'other_judge' | 'missing';

export interface QualityComparison {
  a: Scored | null;
  b: Scored | null;
  verdict: Verdict;
  /** Of B minus A. Null when they cannot be compared. */
  difference: Interval | null;
}

export function compareQuality(data: Timeline, a: Span, b: Span): QualityComparison {
  const [before, after] = [scoredIn(data, a), scoredIn(data, b)];
  if (!before || !after) return { a: before, b: after, verdict: 'missing', difference: null };
  if (new Set([...before.groups, ...after.groups]).size > 1) {
    return { a: before, b: after, verdict: 'other_judge', difference: null };
  }
  const difference = shareDifference(after, before);
  const verdict = !difference
    ? 'missing'
    : difference.high < 0
      ? 'lower'
      : difference.low > 0
        ? 'higher'
        : 'unclear';
  return { a: before, b: after, verdict, difference };
}

export interface Periods {
  a: Span;
  b: Span;
}

/**
 * The same number of whole days before and after a change. The day of the change belongs to neither.
 * They end where another version came or where the results are judged in another way.
 */
export function aroundChange(data: Timeline, change: LineChange): Periods | null {
  const at = time(change.at);
  const [day, isMidnight] = [startOfDay(at), at % DAY === 0];
  const [end, begin] = [day, isMidnight ? day : day + DAY];
  const borders = data.changes
    .filter((one) => one.id !== change.id && (one.kind === 'version' || one.kind === 'measure'))
    .map((one) => time(one.at));
  const earliest = Math.max(
    time(data.since),
    ...borders.filter((one) => one <= at).map(startOfDay),
    data.quality.begins ? time(data.quality.begins.at) : 0,
  );
  const latest = Math.min(
    time(data.whole_days_until),
    ...borders.filter((one) => one > at).map(startOfDay),
  );
  const days = Math.min(MOST_DAYS, (end - earliest) / DAY, (latest - begin) / DAY);
  if (days < 1) return null;
  const length = Math.floor(days) * DAY;
  return { a: { from: end - length, to: end }, b: { from: begin, to: begin + length } };
}

/** Nothing was measured and nothing changed, as with a line that is not live yet. */
export function isEmpty({ quality, drift, traffic, savings, changes }: Timeline): boolean {
  const panels = [quality, drift, traffic, savings];
  return changes.length === 0 && panels.every((panel) => panel.days.length === 0);
}

/** What else changed in two periods or between them, so that nobody blames the wrong thing. */
export function alsoChanged(data: Timeline, periods: Periods, not?: LineChange): LineChange[] {
  const [from, to] = [
    Math.min(periods.a.from, periods.b.from),
    Math.max(periods.a.to, periods.b.to),
  ];
  return data.changes.filter(
    (one) => one.id !== not?.id && time(one.at) >= from && time(one.at) < to,
  );
}

export interface Found {
  change: LineChange;
  periods: Periods;
  quality: QualityComparison;
}

/** The change that the headline is about: the newest version with a clear drop, or the newest one. */
export function mostImportant(data: Timeline): Found | null {
  const found = data.changes
    .filter((one) => one.kind === 'version')
    .toReversed()
    .flatMap((change): Found[] => {
      const periods = aroundChange(data, change);
      return periods
        ? [{ change, periods, quality: compareQuality(data, periods.a, periods.b) }]
        : [];
    });
  return found.find((one) => one.quality.verdict === 'lower') ?? found[0] ?? null;
}
