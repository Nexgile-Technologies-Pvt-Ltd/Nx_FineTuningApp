import type { ReactNode } from 'react';

import type { Tone } from '../components/StatusLabel';

/**
 * A chart is described by what it says, not by how it is drawn. The picture,
 * the table, the CSV file and the spoken text all come from the same `Plot`, so
 * they cannot show different numbers.
 */

export interface Axis {
  /** What is measured, with the unit: "Validation loss", "Tokens per row". */
  label: string;
  /** `category` keeps the order of the marks. `time` takes milliseconds, as `Date.now()`. */
  kind: 'number' | 'time' | 'category';
  /** How a number is written on the axis, on the marks and in the table. */
  format?: (value: number) => string;
  /** The range that must be visible, for example [0, 1] for a share. */
  domain?: readonly [number, number];
  /** Left out, the kit picks a log axis, or cuts the axis, when one value dwarfs the others. */
  scale?: 'linear' | 'log';
  /**
   * Only for `time`: each mark is a whole day in UTC, and its place is the start of that day. It is
   * drawn in the middle of its day, and written without a time.
   */
  days?: boolean;
}

/** The meaning of a mark. It changes the shape or the label too, never only the colour. */
export type MarkTone = 'normal' | 'muted' | 'good' | 'warn' | 'bad';

export interface Mark {
  /** Needed only when marks change places while the chart is open. Its own in its series. */
  id?: string;
  /** A name on a category axis, a number or milliseconds on the others. */
  x: number | string;
  /** Null when the value is missing. A gap is drawn, never a zero. */
  y: number | null;
  /** The ends of the interval around `y`. */
  low?: number | null;
  high?: number | null;
  /** The name of the thing, for a scatter chart. */
  name?: string;
  /** Printed beside the mark in place of its value. Keep it short. A bar without a value says
   * this in place of "no data", for example "never". */
  label?: string;
  tone?: MarkTone;
  /** A few words that belong to the mark: "not enough cases", "best checkpoint". */
  note?: string;
  /** How many items are behind this mark. */
  count?: number;
  /** On a line: it cannot be compared with the mark before, so nothing joins the two. */
  apart?: boolean;
}

export interface Series {
  id: string;
  name: string;
  marks: readonly Mark[];
  /** For everything that is only there for comparison. */
  muted?: boolean;
  /** Fixes the colour, from 0 to 7. Left out, it is the place in the list. */
  colour?: number;
  /** The meaning of the whole series. A mark can have its own. */
  tone?: MarkTone;
}

/** A line across the chart: a limit, a gate, a cut-off or a moment. */
export interface Reference {
  /** `y` for a value, `x` for a place on the first axis. */
  axis: 'x' | 'y';
  /** On an axis of names: a name, or a number between two of them, such as 3.5. */
  at: number | string;
  /** "Floor 90%". It ends in the number. */
  label: string;
}

export interface Plot {
  /**
   * `line`: change over steps or time. `bar`: amounts. `interval`: a value with
   * its uncertainty. `scatter`: two measures of each thing.
   */
  kind: 'line' | 'bar' | 'interval' | 'scatter';
  x: Axis;
  y: Axis;
  series: readonly Series[];
  references?: readonly Reference[];
  /** For `bar`: the series are parts of one whole. */
  stacked?: boolean;
  /** For `bar` and `interval`: names on the side. Use it for long names. */
  horizontal?: boolean;
  /** What the `count` of a mark counts, for one and for many: ["answer", "answers"]. */
  counted?: readonly [one: string, many: string];
  /** For `line`: writes the counts above it too, as far as there is room. */
  showCounts?: boolean;
}

export interface ChartSource {
  /** Where the numbers come from: "Training pairs of Claims triage". */
  name: string;
  /** Null when the numbers do not come from a dataset, such as live traffic. */
  datasetVersion: string | null;
  /** ISO times. Null when time plays no part. */
  timeRange: { from: string; to: string } | null;
  /** How many items the chart rests on. */
  sampleSize: number;
  /** What they are, for one and for many: ["row", "rows"]. */
  unit: readonly [one: string, many: string];
  /** Set it for fixtures and fakes. The chart and every export then say so. */
  madeUp?: boolean;
  /** What a reader must know besides: "A sample of 50,000 of 5,000,000 rows". One line each. */
  sampleNote?: string | readonly string[];
}

export interface Headline {
  /** The finding in one sentence, with its number: "150 of 5,000 rows are too long". */
  finding: string;
  /** What someone has to do, starting with a verb. Null when nobody has to act. */
  action: string | null;
  tone: Tone;
  /**
   * Fill this in when the finding says that one thing is better, higher or
   * cheaper than another. It is the interval of that difference. When it
   * contains zero, the kit writes "No clear difference" in place of the finding.
   */
  difference?: { low: number; high: number };
}

/** A mark the user has opened. */
export interface OpenedMark {
  series: Series;
  mark: Mark;
  /** The place of the mark in `series.marks`. */
  index: number;
}

/**
 * A chart. The headline rule and the way to the rows are part of the type, so a
 * chart without them does not compile.
 */
export interface ChartSpec<Data> {
  /** Stable, in kebab-case. Used in file names and in the evidence pack. */
  id: string;
  /** The question that the chart answers: "Will long rows be cut off?" */
  question: string;
  /** Turns the data into the finding, and says whether someone has to act. */
  headline: (data: Data) => Headline;
  source: (data: Data) => ChartSource;
  plot: (data: Data) => Plot;
  /** The rows behind one mark, normally a `DataTable`. */
  behind: (opened: OpenedMark, data: Data) => ReactNode;
}

export function defineChart<Data>(spec: ChartSpec<Data>): ChartSpec<Data> {
  return spec;
}
