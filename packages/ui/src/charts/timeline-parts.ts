import type { ReactNode } from 'react';

import type { IconName } from '../components/Icon';
import { formatDate } from '../lib/format';
import { DAY } from './geometry';
import type { ChartTable, TableColumn, TableValue } from './table';
import { axisFormat } from './table';
import type { ChartSource, Headline, OpenedMark, Plot, Series } from './types';

/**
 * Several measures of one thing on one time axis, each in a panel of its own, with a mark for
 * everything that changed meanwhile. So a drop can be traced to what happened before it.
 */

/** From one moment to another, in milliseconds. */
export interface Span {
  from: number;
  to: number;
}

export interface TimelinePanel {
  id: string;
  title: string;
  /** What the numbers are, in one sentence. */
  about: string;
  /** Its first axis is of the kind `time`. */
  plot: Plot;
  /** Why there is nothing to draw, with the way to change that. */
  nothing?: ReactNode;
  /** Where the numbers begin, when that is after the start: "Older numbers were removed". */
  begins?: { at: number; why: string } | null;
}

/** Something that happened, such as another version. */
export interface Moment {
  id: string;
  at: number;
  /** The `id` of its kind. */
  kind: string;
  /** "v3 replaced v2" */
  title: string;
  /** One word that stands beside its mark when there is room: "v3". */
  short?: string | undefined;
}

export interface MomentKind {
  id: string;
  /** "Versions" */
  label: string;
  icon: IconName;
}

/** What the timeline shows is chosen by its rules, as with `ChartSpec`. */
export interface TimelineSpec<Data> {
  id: string;
  question: string;
  /** The rule itself says when there is no clear difference, because it knows the periods. */
  headline: (data: Data) => Omit<Headline, 'difference'>;
  /** `span` is the part that is shown, for the sample size. */
  source: (data: Data, span: Span) => ChartSource;
  /** Everything that there is. The user can look at a part of it. */
  range: (data: Data) => Span;
  panels: (data: Data) => readonly TimelinePanel[];
  kinds: readonly MomentKind[];
  moments: (data: Data) => readonly Moment[];
  /** The rows behind a mark in a panel. */
  behind: (panel: TimelinePanel, opened: OpenedMark, data: Data) => ReactNode;
  /**
   * What stands behind the mark of a change: who, when, why, and the way to it. `close` closes the
   * panel, for an action that shows its result somewhere else.
   */
  happened: (moment: Moment, data: Data, close: () => void) => ReactNode;
}

export function defineTimeline<Data>(spec: TimelineSpec<Data>): TimelineSpec<Data> {
  return spec;
}

// --- The window ----------------------------------------------------------------------------------

/** The day of a moment in UTC, as the axis counts days: "Nov 6, 2026". */
export const dayName = (at: number): string => formatDate(new Date(at).toISOString().slice(0, 10));

const inDays = (length: number) => Math.round(length / DAY) * DAY;

/** Closer than this, a chart of days says nothing more. */
export const SHORTEST = 4 * DAY;

/** Whole days. It keeps the length, as far as that fits, and never leaves the whole. */
export function fitSpan(wanted: Span, whole: Span): Span {
  const all = whole.to - whole.from;
  const length = Math.min(all, Math.max(SHORTEST, inDays(wanted.to - wanted.from)));
  const middle = (wanted.from + wanted.to) / 2;
  const from = whole.from + inDays(middle - length / 2 - whole.from);
  const fitting = Math.min(whole.to - length, Math.max(whole.from, from));
  return { from: fitting, to: fitting + length };
}

/** `factor` 0.5 shows half as much. */
export function zoomed(span: Span, factor: number, whole: Span): Span {
  const middle = (span.from + span.to) / 2;
  const half = ((span.to - span.from) * factor) / 2;
  return fitSpan({ from: middle - half, to: middle + half }, whole);
}

/** Half a window earlier or later. */
export function moved(span: Span, direction: 1 | -1, whole: Span): Span {
  const by = (direction * (span.to - span.from)) / 2;
  return fitSpan({ from: span.from + by, to: span.to + by }, whole);
}

export function sameSpan(a: Span, b: Span): boolean {
  return Math.abs(a.from - b.from) < 1000 && Math.abs(a.to - b.to) < 1000;
}

const isIn = (at: number, span: Span) => at >= span.from && at <= span.to;

// --- The marks of the changes --------------------------------------------------------------------

/** The changes of the window, the first one first. */
export function seenMoments(moments: readonly Moment[], span: Span): Moment[] {
  return moments.filter(({ at }) => isIn(at, span)).sort((a, b) => a.at - b.at);
}

export interface MomentGroup {
  /** The place of its button, in pixels. */
  x: number;
  moments: readonly Moment[];
}

/**
 * The changes that can be seen, with those that would cover each other under one button. Each of
 * them can still be opened, and has its own line.
 */
export function groupMoments(
  moments: readonly Moment[],
  span: Span,
  toX: (at: number) => number,
  room: number,
): MomentGroup[] {
  const groups: MomentGroup[] = [];
  for (const moment of seenMoments(moments, span)) {
    const last = groups.at(-1);
    if (last && toX(moment.at) - last.x < room) {
      const together = [...last.moments, moment];
      groups[groups.length - 1] = {
        x: together.reduce((sum, one) => sum + toX(one.at), 0) / together.length,
        moments: together,
      };
    } else groups.push({ x: toX(moment.at), moments: [moment] });
  }
  return groups;
}

// --- What is seen, for the tables and the files --------------------------------------------------

/** The plot with only the marks of the window. */
export function clipPlot(plot: Plot, span: Span): Plot {
  const middle = plot.x.days ? DAY / 2 : 0;
  const clip = (series: Series): Series => ({
    ...series,
    marks: series.marks.filter((mark) => isIn(Number(mark.x) + middle, span)),
  });
  return { ...plot, series: plot.series.map(clip) };
}

const plain = (value: number) => String(value);
const COLUMNS: readonly TableColumn[] = [
  { id: 'panel', header: 'Panel', kind: 'text', format: plain },
  { id: 'at', header: 'When', kind: 'time', format: plain },
  { id: 'what', header: 'What', kind: 'text', format: plain },
  { id: 'value', header: 'Value', kind: 'number', format: plain },
  { id: 'shown', header: 'Value as shown', kind: 'text', format: plain },
  { id: 'low', header: 'Lowest likely', kind: 'number', format: plain },
  { id: 'high', header: 'Highest likely', kind: 'number', format: plain },
  { id: 'count', header: 'Number behind it', kind: 'number', format: plain },
  { id: 'note', header: 'Note', kind: 'text', format: plain },
];

/** Everything in one table, one row for each mark, so that a spreadsheet can filter it. */
export function timelineTable(
  panels: readonly TimelinePanel[],
  moments: readonly Moment[],
  kinds: readonly MomentKind[],
  span: Span,
): ChartTable {
  const rows: TableValue[][] = [];
  for (const { title, plot } of panels) {
    const format = axisFormat(plot.y);
    for (const series of clipPlot(plot, span).series) {
      const what = plot.series.length > 1 ? `${plot.y.label}: ${series.name}` : plot.y.label;
      for (const mark of series.marks) {
        rows.push([
          title,
          mark.x,
          what,
          mark.y,
          mark.y === null ? '' : format(mark.y),
          mark.low ?? null,
          mark.high ?? null,
          mark.count ?? null,
          mark.note ?? '',
        ]);
      }
    }
  }
  const names = new Map(kinds.map((kind) => [kind.id, kind.label]));
  for (const { at, kind, title } of seenMoments(moments, span)) {
    rows.push(['Changes', at, names.get(kind) ?? kind, null, title, null, null, null, '']);
  }
  return { columns: [...COLUMNS], rows };
}
