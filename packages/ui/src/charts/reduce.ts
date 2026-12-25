import { formatNumber } from '../lib/format';
import type { Mark, Plot, Series } from './types';

/** More marks than this do not fit on a screen (proposed). The table has all of them. */
export const MAX_POINTS = 2000;
export const MAX_COLUMNS = 400;
export const MAX_NAMES = 60;

export interface DrawnMark {
  series: Series;
  seriesIndex: number;
  mark: Mark;
  /** The place in `series.marks`. */
  index: number;
  key: string;
}

export interface Reduced {
  /** For each series, the marks that are drawn. */
  drawn: DrawnMark[][];
  /** What was left out, in one sentence. Null when everything is drawn. */
  note: string | null;
}

export function reduceMarks(plot: Plot): Reduced {
  const total = plot.series.reduce((sum, series) => sum + series.marks.length, 0);
  const wrap = (series: Series, seriesIndex: number, places: readonly number[]) =>
    places.map((index) => {
      const mark = series.marks[index] as Mark;
      return { series, seriesIndex, mark, index, key: `${series.id}:${mark.id ?? index}` };
    });
  const all = (series: Series) => series.marks.map((_, index) => index);

  let choose = all;
  let how = '';
  if (plot.kind === 'line') {
    const each = Math.floor(MAX_POINTS / Math.max(1, plot.series.length));
    if (plot.series.some((series) => series.marks.length > each)) {
      choose = (series) => extremes(series.marks, each);
      how = 'the lowest and the highest of each stretch';
    }
  } else if (plot.kind === 'scatter') {
    if (total > MAX_POINTS) {
      choose = (series) =>
        evenSample(series.marks, Math.ceil((MAX_POINTS * series.marks.length) / total));
      how = 'an even sample, with every marked point';
    }
  } else {
    const most = plot.horizontal ? MAX_NAMES : MAX_COLUMNS;
    if (plot.series.some((series) => series.marks.length > most)) {
      choose = (series) => all(series).slice(0, most);
      how = 'the first ones';
    }
  }
  const drawn = plot.series.map((series, index) => wrap(series, index, choose(series)));
  const count = drawn.reduce((sum, marks) => sum + marks.length, 0);
  return {
    drawn,
    note:
      count === total
        ? null
        : `The picture shows ${formatNumber(count)} of ${formatNumber(total)} marks: ${how}. The table has all of them.`,
  };
}

/**
 * Splits the marks into equal stretches and keeps the lowest and the highest of
 * each, so that no spike is lost. The first missing value of a stretch stays
 * too, so that a gap stays a gap.
 */
function extremes(marks: readonly Mark[], most: number): number[] {
  if (marks.length <= most) return marks.map((_, index) => index);
  const stretches = Math.max(1, Math.floor(most / 3));
  const size = marks.length / stretches;
  const kept: number[] = [];
  for (let stretch = 0; stretch < stretches; stretch += 1) {
    const from = Math.floor(stretch * size);
    const to = Math.floor((stretch + 1) * size);
    let low = -1;
    let high = -1;
    let gap = -1;
    for (let index = from; index < to; index += 1) {
      const y = value(marks[index] as Mark);
      if (y === null) {
        if (gap < 0) gap = index;
        continue;
      }
      if (low < 0 || y < (value(marks[low] as Mark) as number)) low = index;
      if (high < 0 || y > (value(marks[high] as Mark) as number)) high = index;
    }
    const here = [low, high, gap];
    if (stretch === 0) here.push(0);
    if (stretch === stretches - 1) here.push(marks.length - 1);
    kept.push(...[...new Set(here)].filter((index) => index >= 0).sort((a, b) => a - b));
  }
  return kept;
}

function evenSample(marks: readonly Mark[], most: number): number[] {
  const step = Math.max(1, marks.length / most);
  const kept = new Set<number>();
  for (let place = 0; place < marks.length; place += step) kept.add(Math.floor(place));
  marks.forEach((mark, index) => {
    if (mark.label || (mark.tone && mark.tone !== 'normal' && mark.tone !== 'muted')) {
      if (kept.size < most * 1.5) kept.add(index);
    }
  });
  return [...kept].sort((a, b) => a - b);
}

/** The value to draw. Infinite and "not a number" cannot be drawn, so they leave a gap. */
export function value(mark: Mark): number | null {
  return mark.y !== null && Number.isFinite(mark.y) ? mark.y : null;
}
