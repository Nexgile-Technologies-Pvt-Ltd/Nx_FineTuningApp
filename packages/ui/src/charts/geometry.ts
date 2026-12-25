import type { ValueScale } from './scale';
import type { DrawnMark } from './reduce';
import { value } from './reduce';
import type { Plot } from './types';

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Where a mark is, in pixels. The picture, the focus ring and the pointer use the same places. */
export interface Placed {
  drawn: DrawnMark;
  /** The bar itself. Null for a dot or a point on a line. */
  bar: Box | null;
  /** The end of a bar, or the middle of a dot. */
  point: { x: number; y: number };
  /** The ends of an interval. */
  ends: { low: { x: number; y: number }; high: { x: number; y: number } } | null;
}

/** Turns values into pixels. The first number is the place on the first axis. */
export type ToPixel = (x: number, y: number) => { x: number; y: number };

export const MAX_BAR = 24;
export const DAY = 86_400_000;
const GAP = 2;
/** Room for a dot with its range and two lines of words, where several series share a name. */
export const LANE = 27;

export interface Layout {
  plot: Plot;
  scale: ValueScale;
  /** The names on a category axis, in order. */
  names: readonly string[];
  drawn: readonly (readonly DrawnMark[])[];
  /** Pixels between two names or steps on the first axis. */
  band: number;
}

/**
 * The place on the first axis: the position of a name, or the number itself. A
 * number on an axis of names is a position between them, such as 3.5.
 */
export function placeOf(layout: Pick<Layout, 'plot' | 'names'>, x: number | string): number {
  if (layout.plot.x.kind !== 'category') {
    return Number(x) + (layout.plot.x.days ? DAY / 2 : 0);
  }
  const place = layout.names.indexOf(String(x));
  return place < 0 && typeof x === 'number' ? x : place;
}

export function clampValue(scale: ValueScale, y: number): number {
  if (scale.kind === 'log' && y <= 0) return scale.min;
  const cut = scale.cutAt ?? Number.POSITIVE_INFINITY;
  return Math.min(scale.max, cut, Math.max(scale.min, -cut, y));
}

/**
 * How far a series stands from the middle of its name. On an axis of names, the ranges of several
 * series would cover each other.
 */
export function laneOf({ plot, band }: Layout, seriesIndex: number): number {
  if (plot.kind !== 'interval' || plot.x.kind !== 'category') return 0;
  const lane = Math.min(LANE, (band * 0.9) / plot.series.length);
  return (seriesIndex - (plot.series.length - 1) / 2) * lane;
}

export function placeMarks(layout: Layout, toPixel: ToPixel): Placed[] {
  const { plot, scale, drawn, band } = layout;
  const placed: Placed[] = [];
  const bars = plot.kind === 'bar';
  const side = plot.stacked ? 1 : plot.series.length;
  const thick = Math.max(1, Math.min(MAX_BAR, (band * 0.72 - GAP * (side - 1)) / side));
  const zero = scale.kind === 'log' ? scale.min : Math.min(scale.max, Math.max(scale.min, 0));
  const totals = new Map<string, number>();

  drawn.forEach((marks, seriesIndex) => {
    for (const item of marks) {
      const y = value(item.mark);
      if (y === null) continue;
      const place = placeOf(layout, item.mark.x);
      if (!bars) {
        const beside = laneOf(layout, seriesIndex);
        const at = (y: number) => {
          const point = toPixel(place, clampValue(scale, y));
          return plot.horizontal
            ? { x: point.x, y: point.y + beside }
            : { x: point.x + beside, y: point.y };
        };
        const point = at(y);
        const { low, high } = item.mark;
        const ends =
          low !== null && low !== undefined && high !== null && high !== undefined
            ? { low: at(low), high: at(high) }
            : null;
        placed.push({ drawn: item, bar: null, point, ends });
        continue;
      }
      let from = zero;
      let onAnother = false;
      let to = clampValue(scale, y);
      if (plot.stacked) {
        const key = `${place}:${y < 0 ? '-' : '+'}`;
        const before = totals.get(key) ?? 0;
        totals.set(key, before + y);
        from = clampValue(scale, before);
        onAnother = before !== 0;
        to = clampValue(scale, before + y);
      }
      const a = toPixel(place, from);
      const b = toPixel(place, to);
      const shift = plot.stacked ? 0 : (seriesIndex - (side - 1) / 2) * (thick + GAP);
      const box: Box = plot.horizontal
        ? {
            x: Math.min(a.x, b.x),
            y: a.y + shift - thick / 2,
            width: Math.abs(b.x - a.x),
            height: thick,
          }
        : {
            x: a.x + shift - thick / 2,
            y: Math.min(a.y, b.y),
            width: thick,
            height: Math.abs(b.y - a.y),
          };
      if (onAnother) {
        // A gap in the colour of the surface keeps two parts apart.
        if (plot.horizontal && box.width > GAP * 2) {
          box.x += GAP;
          box.width -= GAP;
        } else if (!plot.horizontal && box.height > GAP * 2) {
          box.height -= GAP;
        }
      }
      const point = plot.horizontal
        ? { x: b.x, y: box.y + thick / 2 }
        : { x: box.x + thick / 2, y: b.y };
      placed.push({ drawn: item, bar: box, point, ends: null });
    }
  });
  return placed;
}

/** The mark that the pointer means. The target is always larger than the mark. */
export function markAt(
  layout: Layout,
  placed: readonly Placed[],
  pointer: { x: number; y: number },
): Placed | null {
  const { plot, band } = layout;
  let best: Placed | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const item of placed) {
    let along: number;
    let across: number;
    if (item.bar) {
      const { x, y, width, height } = item.bar;
      const dx = Math.max(x - pointer.x, 0, pointer.x - (x + width));
      const dy = Math.max(y - pointer.y, 0, pointer.y - (y + height));
      [along, across] = plot.horizontal ? [dy, dx] : [dx, dy];
      if (along > Math.max(band / 2, 12)) continue;
    } else {
      const dx = Math.abs(item.point.x - pointer.x);
      const dy = Math.abs(item.point.y - pointer.y);
      if (plot.kind === 'scatter') {
        const distance = Math.hypot(dx, dy);
        if (distance > 32) continue;
        [along, across] = [distance, 0];
      } else {
        [along, across] = plot.horizontal ? [dy, dx] : [dx, dy];
        if (plot.kind === 'interval' && along > Math.max(band / 2, 12)) continue;
      }
    }
    // First the closest place on the axis, and there the closest series.
    const distance = along * 1000 + across;
    if (distance < bestDistance) {
      best = item;
      bestDistance = distance;
    }
  }
  return best;
}
