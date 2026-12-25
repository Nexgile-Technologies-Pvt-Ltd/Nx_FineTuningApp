import type { EChartsCoreOption } from 'echarts/core';

import { formatNumber } from '../lib/format';

import {
  clampValue,
  DAY,
  laneOf,
  placeMarks,
  placeOf,
  type Layout,
  type Placed,
  type ToPixel,
} from './geometry';
import { DASHES, SHAPE_PATHS, SHAPES, TONE_SHAPES, type Palette, type Shape } from './palette';
import { type DrawnMark, reduceMarks, value } from './reduce';
import { type ValueScale, valueScale } from './scale';
import { axisFormat } from './table';
import type { Mark, Plot, Reference, Series } from './types';

// Single quotes: ECharts writes the name into a double-quoted attribute of the SVG file as it is.
export const FONT = "system-ui, -apple-system, 'Segoe UI', 'Noto Sans', sans-serif";
const FONT_SIZE = 12;
const COUNT_SIZE = 11;
/** With so many pixels for each day, every day gets its dot. */
const DOTS_FROM = 14;

/**
 * For panels that stand below each other on one time axis. All of them get the same edges and the
 * same stretch of time, so a moment is at the same place in each. Nothing widens it.
 */
export interface Frame {
  /** In milliseconds. */
  from: number;
  to: number;
  /** Pixels beside the drawing. `sideSpace` says what the numbers of a panel need. */
  left: number;
  right: number;
  /** Writes the times below. The last panel does it for all. */
  times: boolean;
}

export interface Drawing {
  option: EChartsCoreOption;
  layout: Layout;
  /** Said below the chart: what the picture leaves out, and how the axis differs. */
  notes: string[];
}

/** A rough width, on the safe side. Real measuring needs a canvas, and the SVG export has none. */
export function textWidth(text: string, size = FONT_SIZE): number {
  let width = 0;
  for (const char of text) width += /[\u0020-\u024f]/.test(char) ? 0.56 : 1;
  return width * size;
}

export function shorten(text: string, most: number, size = FONT_SIZE): string {
  if (textWidth(text, size) <= most) return text;
  const chars = [...text];
  while (chars.length > 1 && textWidth(`${chars.join('')}…`, size) > most) chars.pop();
  return `${chars.join('').trimEnd()}…`;
}

/** Breaks at spaces. What does not fit into the last line is cut with an ellipsis. */
export function fold(text: string, most: number, lines: number): string {
  const all = wrap(text, most, FONT_SIZE);
  const kept = all.slice(0, lines - 1);
  const rest = all.slice(lines - 1).join(' ');
  return [...kept, ...(rest ? [rest] : [])].map((line) => shorten(line, most)).join('\n');
}

export function wrap(text: string, width: number, size: number): string[] {
  const lines: string[] = [];
  let line = '';
  for (const word of text.split(/\s+/)) {
    const longer = line ? `${line} ${word}` : word;
    if (textWidth(longer, size) > width && line) {
      lines.push(line);
      line = word;
    } else line = longer;
  }
  if (line) lines.push(line);
  return lines;
}

export function seriesColour(series: Series, index: number, palette: Palette): string {
  if (series.muted || series.tone === 'muted') return palette.muted;
  if (series.tone && series.tone !== 'normal') return palette.tones[series.tone];
  return palette.series[(series.colour ?? index) % palette.series.length] as string;
}

export function markColour(mark: Mark, series: Series, index: number, palette: Palette): string {
  if (mark.tone === 'muted') return palette.muted;
  if (mark.tone && mark.tone !== 'normal') return palette.tones[mark.tone];
  return seriesColour(series, index, palette);
}

export function markShape(mark: Mark, series: Series, index: number): Shape {
  const tone = mark.tone ?? series.tone;
  if (tone && tone !== 'normal' && tone !== 'muted') return TONE_SHAPES[tone];
  return SHAPES[(series.colour ?? index) % SHAPES.length] as Shape;
}

export function seriesDash(series: Series, index: number): 'solid' | number[] {
  const dash = DASHES[(series.colour ?? index) % DASHES.length];
  return dash === undefined || dash === 'solid' ? 'solid' : [...dash];
}

/** Black or white, whichever can be read on the colour. */
function inkOn(colour: string): string {
  const part = (at: number) => {
    const c = Number.parseInt(colour.slice(at, at + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  const light = 0.2126 * part(1) + 0.7152 * part(3) + 0.0722 * part(5);
  return light > 0.19 ? '#0b0b0b' : '#ffffff';
}

/**
 * Turns values into pixels with the chart library's own function. On an axis of
 * names the library knows whole positions only, so 3.5 is put in the middle of
 * 3 and 4 here.
 */
export function pixels(
  plot: Pick<Plot, 'horizontal' | 'x'>,
  coord: (point: [number, number]) => [number, number],
): ToPixel {
  const whole = (x: number, y: number) => {
    const [px, py] = coord(plot.horizontal ? [y, x] : [x, y]);
    return { x: px, y: py };
  };
  return (x, y) => {
    if (plot.x.kind !== 'category' || Number.isInteger(x)) return whole(x, y);
    const a = whole(Math.floor(x), y);
    const b = whole(Math.ceil(x), y);
    const part = x - Math.floor(x);
    return { x: a.x + (b.x - a.x) * part, y: a.y + (b.y - a.y) * part };
  };
}

interface RenderApi {
  coord: (point: [number, number]) => [number, number];
}

interface RenderParams {
  coordSys: { x: number; y: number; width: number; height: number };
}

type Element = Record<string, unknown>;

/** Everything on the value axis has to be seen, so the lines across the chart count too. */
function scaleOf(plot: Plot, drawn: readonly (readonly DrawnMark[])[]): [ValueScale, boolean] {
  const values: number[] = [];
  const stackTotals = new Map<string, number>();
  for (const marks of drawn) {
    for (const { mark } of marks) {
      const y = value(mark);
      if (y === null) continue;
      if (plot.stacked) {
        const key = `${mark.x}:${y < 0}`;
        stackTotals.set(key, (stackTotals.get(key) ?? 0) + y);
        continue;
      }
      values.push(y);
      if (typeof mark.low === 'number' && Number.isFinite(mark.low)) values.push(mark.low);
      if (typeof mark.high === 'number' && Number.isFinite(mark.high)) values.push(mark.high);
    }
  }
  values.push(...stackTotals.values());
  const across = (plot.references ?? []).flatMap((it) => (it.axis === 'y' ? [Number(it.at)] : []));
  return [valueScale(values, plot.y, plot.kind, across), values.length > 0];
}

/** The pixels that the numbers of the value axis need on the left. */
export function sideSpace(plot: Plot): number {
  const [scale] = scaleOf(plot, reduceMarks(plot).drawn);
  const format = axisFormat(plot.y);
  let widest = 0;
  for (let at = scale.min; at <= scale.max + scale.step / 2; at += scale.step) {
    widest = Math.max(widest, textWidth(format(at)));
  }
  return Math.ceil(widest) + 12;
}

/** Turns a plot into an option for Apache ECharts. It has no state and needs no page. */
export function drawPlot(
  plot: Plot,
  palette: Palette,
  size: { width: number; frame?: Frame | undefined },
): Drawing {
  const { frame } = size;
  const horizontal = Boolean(plot.horizontal);
  const reduced = reduceMarks(plot);
  const names: string[] = [];
  if (plot.x.kind === 'category') {
    const seen = new Set<string>();
    for (const marks of reduced.drawn) {
      for (const { mark } of marks) {
        const name = String(mark.x);
        if (!seen.has(name)) {
          seen.add(name);
          names.push(name);
        }
      }
    }
  }

  const references = plot.references ?? [];
  // The scale comes from all marks, so it stays the same however far somebody zooms in.
  const [scale, hasValues] = scaleOf(plot, reduced.drawn);
  const formatY = axisFormat(plot.y);
  const formatX = axisFormat(plot.x);
  const drawn = frame
    ? reduced.drawn.map((marks) =>
        marks.filter(({ mark }) => {
          const at = placeOf({ plot, names }, mark.x);
          return at >= frame.from && at <= frame.to;
        }),
      )
    : reduced.drawn;

  const layout: Layout = { plot, scale, names, drawn, band: 0 };

  const axisText = { color: palette.text2, fontSize: FONT_SIZE, fontFamily: FONT };
  const nameSpace = Math.max(80, Math.min(240, size.width * 0.34));
  /** On a narrow window the words beside a bar take two lines. */
  const wordSpace = horizontal ? Math.min(180, size.width * 0.27) : Number.POSITIVE_INFINITY;
  const wordsOf = (mark: Mark) => fold(markText(mark, plot, formatY), wordSpace, 2);
  // The names of panels stand in their legends, so that all panels keep the same edges.
  const ends = !frame && endLabels(plot);
  const longestName = ends ? Math.max(...plot.series.map((one) => textWidth(one.name))) : 0;
  const right = ends
    ? Math.min(size.width * 0.3, longestName + 16)
    : horizontal
      ? rightSpace(plot, wordsOf)
      : 16;
  const counts = plot.showCounts && plot.kind === 'line' ? COUNT_SIZE + 6 : 0;
  const step = horizontal ? widerStep(scale, formatY, size.width - nameSpace - right) : scale.step;
  const valueAxis = {
    type: scale.kind === 'log' ? 'log' : 'value',
    min: scale.min,
    max: scale.max,
    ...(scale.kind === 'log' ? {} : { interval: step }),
    // A panel has its name above it.
    name: frame ? undefined : scale.kind === 'log' ? `${plot.y.label} (log axis)` : plot.y.label,
    nameLocation: 'middle',
    nameGap: horizontal ? 10 : 14,
    nameTextStyle: axisText,
    axisLine: { show: false },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: palette.grid, width: 1, type: 'solid' } },
    axisLabel: { ...axisText, hideOverlap: true, formatter: (v: number) => formatY(v) },
  };
  const line = { show: true, lineStyle: { color: palette.axis, width: 1 } };
  const days = frame && plot.x.days ? dayTicks(frame, size.width - frame.left - frame.right) : null;
  const firstAxis =
    plot.x.kind === 'category'
      ? {
          type: 'category',
          data: names,
          inverse: horizontal,
          name: horizontal ? undefined : plot.x.label,
          nameLocation: 'middle',
          nameGap: 10,
          nameTextStyle: axisText,
          axisLine: line,
          axisTick: { show: false },
          axisLabel: {
            ...axisText,
            color: horizontal ? palette.text : palette.text2,
            ...(horizontal || names.length <= 12 ? { interval: 0 } : { hideOverlap: true }),
            // A few names below the chart may wrap. Many of them are thinned out.
            ...(!horizontal && names.length <= 12
              ? { width: Math.max(30, size.width / names.length - 14), overflow: 'break' }
              : {}),
            formatter: (name: string) =>
              horizontal ? fold(name, nameSpace, 2) : shorten(name, 140),
          },
        }
      : {
          type: plot.x.kind === 'time' ? 'time' : 'value',
          ...(frame
            ? { min: frame.from, max: frame.to }
            : firstRange(
                plot,
                drawn.flat().map((item) => placeOf({ plot, names }, item.mark.x)),
              )),
          name: frame ? undefined : plot.x.label,
          nameLocation: 'middle',
          nameGap: 10,
          nameTextStyle: axisText,
          axisLine: line,
          // The lines follow these values too.
          axisTick: { show: false, ...(days ? { customValues: days.at } : {}) },
          splitLine: { show: Boolean(frame), lineStyle: { color: palette.grid, width: 1 } },
          axisLabel: {
            ...axisText,
            show: !frame || frame.times,
            hideOverlap: true,
            ...(plot.x.kind === 'number' ? { formatter: (v: number) => formatX(v) } : {}),
            ...(days ? { customValues: days.at, formatter: days.words } : {}),
          },
        };

  const toPixel = (api: RenderApi) => pixels(plot, (point) => api.coord(point));

  /** One series that draws everything that is not a line. Its places come from `placeMarks`. */
  const custom = (z: number, draw: (params: RenderParams, api: RenderApi) => Element[]) => ({
    type: 'custom',
    silent: true,
    clip: false,
    z,
    animation: false,
    coordinateSystem: 'cartesian2d',
    data: [[0, 0]],
    renderItem: (params: RenderParams, api: RenderApi) => ({
      type: 'group',
      // Without this a running chart keeps what it drew before: dots that are no longer there.
      $mergeChildren: false,
      children: draw(params, api),
    }),
  });

  const measureBand = (params: RenderParams) => {
    layout.band = bandWidth(layout, params.coordSys, frame);
  };

  const rows = labelRows(references.filter(({ axis }) => axis === (horizontal ? 'y' : 'x')));
  const series: unknown[] = [
    custom(4, (params, api) =>
      references
        .filter((reference) => hasValues || reference.axis === 'x')
        .flatMap((reference) =>
          referenceLine(reference, layout, params, palette, toPixel(api), rows.get(reference) ?? 0),
        ),
    ),
  ];

  if (plot.kind === 'line') {
    plot.series.forEach((one, index) => {
      const marks = reduced.drawn[index] ?? [];
      const colour = seriesColour(one, index, palette);
      if (one.marks.some((mark) => typeof mark.low === 'number')) {
        series.push(
          custom(2, (params, api) => bands(marks, layout, toPixel(api), colour, params.coordSys)),
        );
      }
      series.push({
        type: 'line',
        silent: true,
        animation: false,
        connectNulls: false,
        showSymbol: false,
        z: one.muted ? 5 : 6,
        data: marks.flatMap(({ mark }) => {
          const y = value(mark);
          const x = plot.x.kind === 'category' ? String(mark.x) : placeOf({ plot, names }, mark.x);
          const point = [
            x,
            y === null || (scale.kind === 'log' && y <= 0) ? null : clampValue(scale, y),
          ];
          return mark.apart ? [[x, null], point] : [point];
        }),
        lineStyle: {
          color: colour,
          width: 2,
          type: seriesDash(one, index),
          cap: 'round',
          join: 'round',
        },
      });
    });
    series.push(
      custom(7, (params, api) => {
        measureBand(params);
        const placed = placeMarks(layout, toPixel(api));
        return [
          ...placed
            .filter((item) => needsDot(item) || (plot.x.days && layout.band >= DOTS_FROM))
            .flatMap((item) => dot(item, palette, params.coordSys)),
          ...(ends ? lineNames(plot, placed, params, palette) : []),
          ...(counts > 0 ? countsAbove(placed, params, palette) : []),
        ];
      }),
    );
  } else if (plot.kind === 'bar') {
    const draw = (words: boolean) => (params: RenderParams, api: RenderApi) => {
      measureBand(params);
      const placed = placeMarks(layout, toPixel(api));
      return bars(placed, layout, params, palette, formatY, wordsOf).filter(
        (element) => (element['type'] === 'text') === words,
      );
    };
    // A reference line crosses the bars, but not the words beside them.
    series.push(custom(3, draw(false)), custom(5, draw(true)));
  } else {
    series.push(
      custom(3, (params, api) => {
        measureBand(params);
        const placed = placeMarks(layout, toPixel(api));
        if (plot.kind === 'interval') return intervals(placed, layout, params, palette, wordsOf);
        return [
          ...placed.flatMap((item) => range(item, palette)),
          ...placed.flatMap((item) => dot(item, palette, params.coordSys, 'none')),
          ...namesBeside(placed, palette, params.coordSys),
        ];
      }),
    );
  }

  const above = rows.size > 0 ? 12 + 14 * (Math.max(...rows.values()) + 1) : 14;
  const grid = frame
    ? {
        left: frame.left,
        right: frame.right,
        top: 10 + counts,
        bottom: frame.times ? 22 : 6,
        outerBoundsMode: 'none',
      }
    : {
        left: 4,
        right,
        top: above + counts,
        bottom: 4,
        outerBoundsMode: 'same',
        outerBoundsContain: 'all',
      };

  return {
    layout,
    notes: [...(reduced.note ? [reduced.note] : []), ...(scale.note ? [scale.note] : [])],
    option: {
      animation: false,
      backgroundColor: 'transparent',
      textStyle: { fontFamily: FONT, color: palette.text },
      useUTC: Boolean(plot.x.days),
      grid,
      xAxis: horizontal ? valueAxis : firstAxis,
      yAxis: horizontal ? firstAxis : valueAxis,
      series,
    },
  };
}

/** The range of a number or time axis. One place, or the same place twice, sits in the middle. */
function firstRange(plot: Plot, places: number[]): Element {
  for (const reference of plot.references ?? []) {
    if (reference.axis === 'x') places.push(Number(reference.at));
  }
  if (plot.x.domain) places.push(...plot.x.domain);
  let min = Number.POSITIVE_INFINITY;
  let max = Number.NEGATIVE_INFINITY;
  for (const place of places) {
    if (place < min) min = place;
    if (place > max) max = place;
  }
  if (min > max) return { min: 0, max: 1 };
  if (min === max) {
    const room = plot.x.kind === 'time' ? 1_800_000 : 1;
    return { min: min - room, max: max + room };
  }
  if (plot.kind === 'line' || plot.x.kind === 'time') return { min, max };
  const nice = valueScale([min, max], { ...plot.x, scale: 'linear' }, 'scatter');
  return { min: nice.min, max: nice.max };
}

function bandWidth(layout: Layout, area: RenderParams['coordSys'], frame?: Frame): number {
  const length = layout.plot.horizontal ? area.height : area.width;
  if (layout.plot.x.kind === 'category') return length / Math.max(1, layout.names.length);
  if (frame && layout.plot.x.days) return (length * DAY) / (frame.to - frame.from);
  const places = new Set(layout.drawn.flat().map((item) => Number(item.mark.x)));
  return length / Math.max(1, places.size);
}

/** What fits below a day: "Nov 24". Below a month: "Nov 2026". */
const TICK = 64;

/**
 * The days that are named below panels: every day, every second one, Mondays or the first of a
 * month. They stand in the middle of the day, as its mark does, and stay when somebody moves on.
 */
export function dayTicks({ from, to }: Pick<Frame, 'from' | 'to'>, width: number) {
  const most = Math.max(1, Math.floor(width / TICK));
  const perPixel = (to - from) / width;
  // Half a name has to fit between the last tick and the edge.
  const fits = (at: number) => at >= from && at <= to - 12 * perPixel;
  const step = [1, 2, 7, 14].find((days) => (to - from) / DAY / days <= most);
  const at: number[] = [];
  if (step) {
    // Day 4 since 1970 was a Monday.
    const start = step < 7 ? 0 : 4;
    const first = Math.floor((Math.floor(from / DAY) - start) / step) * step + start;
    for (let day = first; day * DAY <= to; day += step) at.push((day + 0.5) * DAY);
  } else {
    const begin = new Date(from);
    const months = (to - from) / DAY / 30.4;
    const every = [1, 2, 3, 6, 12].find((count) => months / count <= most) ?? 12;
    const first = Math.floor(begin.getUTCMonth() / every) * every;
    for (let month = first; ; month += every) {
      const day = Date.UTC(begin.getUTCFullYear(), month, 1);
      if (day > to) break;
      at.push(day + DAY / 2);
    }
  }
  const format = new Intl.DateTimeFormat(undefined, {
    month: 'short',
    ...(step ? { day: 'numeric' } : { year: 'numeric' }),
    timeZone: 'UTC',
  });
  return { at: at.filter(fits), words: (time: number) => format.format(time) };
}

/** Up to four lines are named at their ends. More would only cover each other. */
function endLabels(plot: Plot): boolean {
  return plot.kind === 'line' && plot.series.length > 1 && plot.series.length <= 4;
}

/** Every second number is left out until the others fit, so that their distances stay even. */
function widerStep(scale: ValueScale, format: (value: number) => string, room: number): number {
  let step = scale.step;
  for (;;) {
    const count = Math.round((scale.max - scale.min) / step);
    const widest = Math.max(textWidth(format(scale.max)), textWidth(format(scale.min + step)));
    if (count < 2 || count % 2 === 1 || (widest + 12) * count <= room) return step;
    step *= 2;
  }
}

function rightSpace(plot: Plot, wordsOf: (mark: Mark) => string): number {
  let longest = 0;
  for (const series of plot.series) {
    for (const mark of series.marks) {
      for (const line of wordsOf(mark).split('\n')) longest = Math.max(longest, textWidth(line));
    }
  }
  return longest + 14;
}

export function markText(mark: Mark, plot: Plot, format: (value: number) => string): string {
  if (plot.stacked) return '';
  if (plot.kind === 'interval') return mark.label ?? mark.note ?? '';
  const y = value(mark);
  return mark.label ?? (y === null ? 'no data' : format(y));
}

function text(content: string, x: number, y: number, style: Element, z2 = 10): Element {
  return {
    type: 'text',
    z2,
    style: { text: content, x, y, fontSize: FONT_SIZE, fontFamily: FONT, ...style },
  };
}

/** Any place on the first axis will do, as long as the axis has it. */
function firstPlace(layout: Layout): number {
  if (layout.plot.x.kind === 'category') return 0;
  for (const marks of layout.drawn) if (marks[0]) return Number(marks[0].mark.x);
  return 0;
}

/** How sure the values of a line are: a light band behind it, with a gap where a value is missing. */
function bands(
  marks: readonly DrawnMark[],
  layout: Layout,
  toPixel: ToPixel,
  colour: string,
  area: RenderParams['coordSys'],
): Element[] {
  const runs: Array<Array<{ low: [number, number]; high: [number, number] }>> = [[]];
  for (const { mark } of marks) {
    const { low, high } = mark;
    if (mark.apart) runs.push([]);
    if (value(mark) === null || typeof low !== 'number' || typeof high !== 'number') {
      runs.push([]);
      continue;
    }
    const place = placeOf(layout, mark.x);
    const [a, b] = [low, high].map((y) => toPixel(place, clampValue(layout.scale, y)));
    if (a && b) runs.at(-1)?.push({ low: [a.x, a.y], high: [b.x, b.y] });
  }
  return runs
    .filter((run) => run.length > 1)
    .map((run) => ({
      type: 'polygon',
      z2: 0,
      shape: { points: [...run.map((it) => it.high), ...run.map((it) => it.low).toReversed()] },
      style: { fill: colour, opacity: 0.18 },
      // A neighbour outside the window belongs to the shape, but must not be seen.
      clipPath: { type: 'rect', shape: { ...area } },
    }));
}

/** How many items are behind each mark, in one row above the drawing. Some are left out when they
 * would touch. The pointer, the keyboard and the table have all of them. */
function countsAbove(placed: readonly Placed[], params: RenderParams, palette: Palette): Element[] {
  let free = Number.NEGATIVE_INFINITY;
  return placed
    .toSorted((a, b) => a.point.x - b.point.x)
    .flatMap(({ drawn: { mark }, point }) => {
      if (mark.count === undefined) return [];
      const words = formatNumber(mark.count);
      const half = textWidth(words, COUNT_SIZE) / 2;
      if (point.x - half < free) return [];
      free = point.x + half + 8;
      return [
        text(words, point.x, params.coordSys.y - 5, {
          fill: palette.text2,
          fontSize: COUNT_SIZE,
          align: 'center',
          verticalAlign: 'bottom',
        }),
      ];
    });
}

/** Up to three rows above the chart, so that the names of neighbours do not cover each other. */
function labelRows(upright: readonly Reference[]): Map<Reference, number> {
  const inOrder = upright.toSorted((a, b) => Number(a.at) - Number(b.at));
  return new Map(inOrder.map((reference, at) => [reference, at % 3]));
}

function referenceLine(
  reference: Reference,
  layout: Layout,
  params: RenderParams,
  palette: Palette,
  toPixel: ToPixel,
  row: number,
): Element[] {
  const { x, y, width, height } = params.coordSys;
  const { plot, scale, names } = layout;
  const onValue = reference.axis === 'y';
  const at = onValue
    ? toPixel(firstPlace(layout), clampValue(scale, Number(reference.at)))
    : toPixel(placeOf({ plot, names }, reference.at), scale.min);
  const upright = onValue === Boolean(plot.horizontal);
  const shape = upright
    ? { x1: at.x, y1: y - 6 - 14 * row, x2: at.x, y2: y + height }
    : { x1: x, y1: at.y, x2: x + width, y2: at.y };
  const lineElement = {
    type: 'line',
    z2: 1,
    shape,
    style: { stroke: palette.text2, lineWidth: 1.5, lineDash: [6, 4] },
  };
  const wide = textWidth(reference.label);
  const label = upright
    ? text(
        reference.label,
        Math.min(Math.max(at.x, x + wide / 2), x + width - wide / 2),
        y - 8 - 14 * row,
        {
          fill: palette.text,
          align: 'center',
          verticalAlign: 'bottom',
        },
      )
    : text(reference.label, x + 4, at.y - 4, {
        fill: palette.text,
        align: 'left',
        verticalAlign: 'bottom',
        stroke: palette.surface,
        lineWidth: 3,
      });
  return [lineElement, label];
}

/** A point between two gaps would be invisible, and a point with a meaning needs its shape. */
function needsDot(item: Placed): boolean {
  const { mark, index, series } = item.drawn;
  if (mark.tone && mark.tone !== 'normal') return true;
  if (mark.label || mark.note) return true;
  if (series.marks.length <= 12) return true;
  const before = series.marks[index - 1];
  const after = series.marks[index + 1];
  return (!before || value(before) === null) && (!after || value(after) === null);
}

/** A dot with its shape. On a line the words go above it, and beside it elsewhere. */
function dot(
  item: Placed,
  palette: Palette,
  area: RenderParams['coordSys'],
  words: 'note' | 'none' = 'note',
): Element[] {
  const { mark, series, seriesIndex } = item.drawn;
  const { x, y } = item.point;
  const radius = words === 'note' && !mark.tone && !mark.label && !mark.note ? 3.5 : 5;
  const elements: Element[] = [
    {
      type: 'path',
      z2: mark.tone && mark.tone !== 'normal' ? 6 : 5,
      x,
      y,
      shape: { pathData: scalePath(SHAPE_PATHS[markShape(mark, series, seriesIndex)], radius) },
      style: {
        fill: markColour(mark, series, seriesIndex, palette),
        stroke: palette.surface,
        lineWidth: 2,
        // The ring in the colour of the surface must not eat into the shape.
        strokeFirst: true,
      },
    },
  ];
  const label = words === 'none' ? undefined : (mark.label ?? mark.note);
  if (!label) return elements;
  const wide = textWidth(label);
  const middle = Math.min(Math.max(x, area.x + wide / 2), area.x + area.width - wide / 2);
  elements.push(
    text(label, middle, y - radius - 5, {
      ...outlined(palette),
      align: 'center',
      verticalAlign: 'bottom',
    }),
  );
  return elements;
}

const outlined = (palette: Palette) => ({
  fill: palette.text,
  stroke: palette.surface,
  lineWidth: 3,
});

interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

const touches = (a: Box, b: Box) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

/**
 * The names beside the dots of a scatter chart: right, left, above or below, wherever there is
 * room. A name without any room is left out. The pointer, the keyboard and the table still say it.
 */
function namesBeside(
  placed: readonly Placed[],
  palette: Palette,
  area: RenderParams['coordSys'],
): Element[] {
  const height = FONT_SIZE + 2;
  const taken: Box[] = placed.map(({ point }) => ({
    x: point.x - 6,
    y: point.y - 6,
    width: 12,
    height: 12,
  }));
  return placed.flatMap(({ drawn: { mark }, point: { x, y } }) => {
    const label = mark.label ?? mark.name;
    if (!label) return [];
    const width = textWidth(label);
    const middle = y - height / 2;
    const centred = Math.min(Math.max(x - width / 2, area.x), area.x + area.width - width);
    const box = [
      { x: x + 10, y: middle },
      { x: x - 10 - width, y: middle },
      { x: centred, y: y - 9 - height },
      { x: centred, y: y + 9 },
    ]
      .map((corner): Box => ({ ...corner, width, height }))
      .find(
        (one) =>
          one.x >= area.x &&
          one.x + width <= area.x + area.width &&
          one.y >= area.y &&
          one.y + height <= area.y + area.height &&
          !taken.some((other) => touches(one, other)),
      );
    if (!box) return [];
    taken.push(box);
    return [
      text(label, box.x, box.y + height / 2, {
        ...outlined(palette),
        align: 'left',
        verticalAlign: 'middle',
      }),
    ];
  });
}

/** How sure the value of a dot is: a thin line behind it. */
function range({ ends, drawn }: Placed, palette: Palette): Element[] {
  if (!ends) return [];
  return [
    {
      type: 'line',
      z2: 2,
      shape: { x1: ends.low.x, y1: ends.low.y, x2: ends.high.x, y2: ends.high.y },
      style: {
        stroke: markColour(drawn.mark, drawn.series, drawn.seriesIndex, palette),
        lineWidth: 1.5,
        opacity: 0.6,
      },
    },
  ];
}

export function scalePath(path: string, factor: number): string {
  // Flags of an arc are 0 or 1 and must not be scaled, so arcs are handled apart.
  return path.replace(/([MLHVA])([^MLHVAZ]*)/g, (_, command: string, numbers: string) => {
    const parts = numbers
      .trim()
      .split(/[\s,]+|(?<=\d)(?=-)/)
      .map(Number);
    const scaled =
      command === 'A'
        ? parts.map((n, i) => (i % 7 >= 2 && i % 7 <= 4 ? n : n * factor))
        : parts.map((n) => n * factor);
    return `${command}${scaled.join(' ')}`;
  });
}

function lineNames(
  plot: Plot,
  placed: readonly Placed[],
  params: RenderParams,
  palette: Palette,
): Element[] {
  const lasts = plot.series.flatMap((_, index) => {
    const last = placed.filter((item) => item.drawn.seriesIndex === index).at(-1);
    return last ? [last] : [];
  });
  const sorted = [...lasts].sort((a, b) => a.point.y - b.point.y);
  // Names that would cover each other are left to the legend.
  for (let i = 1; i < sorted.length; i += 1) {
    const gap = (sorted[i] as Placed).point.y - (sorted[i - 1] as Placed).point.y;
    if (gap < FONT_SIZE + 2) return [];
  }
  const { x, width } = params.coordSys;
  return lasts.map((item) =>
    text(item.drawn.series.name, Math.min(item.point.x, x + width) + 10, item.point.y, {
      fill: palette.text,
      align: 'left',
      verticalAlign: 'middle',
      stroke: palette.surface,
      lineWidth: 3,
    }),
  );
}

function bars(
  placed: readonly Placed[],
  layout: Layout,
  params: RenderParams,
  palette: Palette,
  format: (value: number) => string,
  wordsOf: (mark: Mark) => string,
): Element[] {
  const { plot, scale } = layout;
  const elements: Element[] = [];
  const horizontal = Boolean(plot.horizontal);
  const roomPerLabel = horizontal ? Number.POSITIVE_INFINITY : layout.band / plot.series.length;
  // Keeps a label readable where a reference line passes behind it.
  const halo = { stroke: palette.surface, lineWidth: 4 };
  for (const item of placed) {
    const { bar, point } = item;
    if (!bar) continue;
    const { mark, series, seriesIndex } = item.drawn;
    const y = value(mark) as number;
    const colour = markColour(mark, series, seriesIndex, palette);
    const round = Math.min(4, bar.width / 2, bar.height / 2);
    const negative = y < 0;
    const radius = plot.stacked
      ? Math.min(2, round)
      : horizontal
        ? negative
          ? [round, 0, 0, round]
          : [0, round, round, 0]
        : negative
          ? [0, 0, round, round]
          : [round, round, 0, 0];
    elements.push({
      type: 'rect',
      z2: 2,
      shape: { ...bar, r: radius },
      style: { fill: colour },
    });
    const isCut = scale.cutAt !== null && Math.abs(y) > scale.cutAt;
    if (isCut) elements.push(...cutSign(bar, horizontal, negative, palette));

    if (plot.stacked) {
      const words = mark.label ?? format(y);
      if (horizontal && textWidth(words) + 12 <= bar.width && bar.height >= 14) {
        elements.push(
          text(words, bar.x + 6, bar.y + bar.height / 2, {
            fill: inkOn(colour),
            align: 'left',
            verticalAlign: 'middle',
          }),
        );
      }
      continue;
    }
    const words = `${wordsOf(mark)}${isCut ? ' (cut)' : ''}`;
    if (textWidth(words) > roomPerLabel + 8) continue;
    elements.push(
      horizontal
        ? text(words, point.x + (negative ? -6 : 6), point.y, {
            fill: palette.text,
            ...halo,
            align: negative ? 'right' : 'left',
            verticalAlign: 'middle',
          })
        : text(words, point.x, point.y + (negative ? 4 : -4), {
            fill: palette.text,
            ...halo,
            align: 'center',
            verticalAlign: negative ? 'top' : 'bottom',
          }),
    );
  }
  // A missing bar and a bar of zero look the same, so the missing one says so.
  if (!plot.stacked) {
    for (const { words, from, to } of missingBars(layout, horizontal)) {
      const { x, y: top, height } = params.coordSys;
      const middle = (layout.band * (from + to + 1)) / 2;
      if (textWidth(words) > roomPerLabel + 8 + (to - from) * layout.band) continue;
      elements.push(
        horizontal
          ? text(words, x + 6, top + middle, {
              fill: palette.text2,
              ...halo,
              align: 'left',
              verticalAlign: 'middle',
            })
          : text(words, x + middle, top + height - 4, {
              fill: palette.text2,
              ...halo,
              align: 'center',
              verticalAlign: 'bottom',
            }),
      );
    }
  }
  return elements;
}

interface Missing {
  /** The label of the mark, or "no data". */
  words: string;
  /** The first and the last place in `layout.names`. */
  from: number;
  to: number;
}

/**
 * The names without any value. Upright bars stand close together, so neighbours with the same
 * words share them. In rows, each one has room for its own.
 */
function missingBars(layout: Layout, horizontal: boolean): Missing[] {
  const found = new Map<string, string>(layout.names.map((name) => [name, 'no data']));
  const marks = layout.drawn.flat().map(({ mark }) => mark);
  for (const mark of marks) if (mark.label) found.set(String(mark.x), mark.label);
  for (const mark of marks) if (value(mark) !== null) found.delete(String(mark.x));
  const missing: Missing[] = [];
  layout.names.forEach((name, at) => {
    const words = found.get(name);
    const last = missing.at(-1);
    if (words === undefined) return;
    if (!horizontal && last?.words === words && last.to === at - 1) last.to = at;
    else missing.push({ words, from: at, to: at });
  });
  return missing;
}

/** Two slashes across a bar that is longer than the axis. */
function cutSign(
  bar: Placed['bar'] & object,
  horizontal: boolean,
  negative: boolean,
  palette: Palette,
): Element[] {
  return [10, 16].map((back) => {
    const x = negative ? bar.x + back : bar.x + bar.width - back;
    const y = negative ? bar.y + bar.height - back : bar.y + back;
    return {
      type: 'line',
      z2: 3,
      shape: horizontal
        ? { x1: x - 3, y1: bar.y + bar.height + 2, x2: x + 3, y2: bar.y - 2 }
        : { x1: bar.x - 2, y1: y + 3, x2: bar.x + bar.width + 2, y2: y - 3 },
      style: { stroke: palette.surface, lineWidth: 2.5 },
    };
  });
}

function intervals(
  placed: readonly Placed[],
  layout: Layout,
  params: RenderParams,
  palette: Palette,
  wordsOf: (mark: Mark) => string,
): Element[] {
  const elements: Element[] = [];
  const horizontal = Boolean(layout.plot.horizontal);
  const area = params.coordSys;
  for (const item of placed) {
    const { mark, series, seriesIndex } = item.drawn;
    const colour = markColour(mark, series, seriesIndex, palette);
    if (item.ends) {
      const { low, high } = item.ends;
      const stroke = { stroke: colour, lineWidth: 2, lineCap: 'round' };
      const bar = (x1: number, y1: number, x2: number, y2: number) => ({
        type: 'line',
        z2: 2,
        shape: { x1, y1, x2, y2 },
        style: stroke,
      });
      elements.push(bar(low.x, low.y, high.x, high.y));
      for (const end of [low, high]) {
        elements.push(
          horizontal
            ? bar(end.x, end.y - 4, end.x, end.y + 4)
            : bar(end.x - 4, end.y, end.x + 4, end.y),
        );
      }
    }
    elements.push(...dot(item, palette, area, 'none'));
    const words = wordsOf(mark);
    if (words && horizontal) {
      elements.push(
        text(words, area.x + area.width + 10, item.point.y, {
          fill: palette.text,
          align: 'left',
          verticalAlign: 'middle',
        }),
      );
    }
  }
  // A place without a value says why, where its words would stand.
  for (const { mark, seriesIndex } of horizontal ? layout.drawn.flat() : []) {
    const at = layout.names.indexOf(String(mark.x));
    if (value(mark) !== null || !mark.label || at < 0) continue;
    const middle = area.y + layout.band * (at + 0.5) + laneOf(layout, seriesIndex);
    elements.push(
      text(mark.label, area.x + area.width + 10, middle, {
        fill: palette.text2,
        align: 'left',
        verticalAlign: 'middle',
      }),
    );
  }
  return elements;
}
