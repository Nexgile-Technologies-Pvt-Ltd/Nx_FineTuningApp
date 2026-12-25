import { CustomChart, LineChart } from 'echarts/charts';
import { GraphicComponent, GridComponent } from 'echarts/components';
import { type EChartsType, graphic, init, use } from 'echarts/core';
import { CanvasRenderer, SVGRenderer } from 'echarts/renderers';

import { formatDateTime } from '../lib/format';
import { LANE } from './geometry';
import { NOBODY_ACTS, sentence } from './headline';
import {
  drawPlot,
  FONT,
  scalePath,
  seriesColour,
  seriesDash,
  sideSpace,
  textWidth,
  wrap,
} from './option';
import { type ChartTheme, getPalette, type Palette, SHAPE_PATHS, SHAPES } from './palette';
import { describeSource } from './table';
import { dayName, type Moment, seenMoments, type Span, type TimelinePanel } from './timeline-parts';
import type { ChartSource, Headline, Plot } from './types';

// Only the parts that the kit uses, so that the app stays small.
use([LineChart, CustomChart, GridComponent, GraphicComponent, CanvasRenderer, SVGRenderer]);

// The legend of a picture is a `graphic` component, which takes no free path, only named shapes.
for (const shape of SHAPES) {
  graphic.registerShape(`nx-${shape}`, graphic.extendPath(scalePath(SHAPE_PATHS[shape], 6), {}));
}

export function startCanvas(element: HTMLElement): EChartsType {
  return init(element, null, { renderer: 'canvas' });
}

/** The height that fits the content, so that names on the side never overlap. */
export function chartHeight(plot: Plot): number {
  if (!plot.horizontal) return 280;
  const names = new Set(
    plot.series.flatMap((series) => series.marks.map((mark) => String(mark.x))),
  );
  const lanes = plot.stacked ? 1 : plot.series.length;
  const each = lanes === 1 ? 34 : lanes * (plot.kind === 'interval' ? LANE : 24) + 10;
  return Math.max(1, Math.min(60, names.size)) * each + 64;
}

export interface PictureInput {
  question: string;
  headline: Headline;
  source: ChartSource;
  plot: Plot;
  created: Date;
  theme: ChartTheme;
}

const WIDTH = 960;
const EDGE = 28;
/** The height of a panel of a timeline. */
export const PANEL = 110;

type Element = Record<string, unknown>;

interface Page {
  elements: Element[];
  /** Where the next thing goes. */
  y: number;
}

function write(page: Page, text: string, size: number, fill: string, weight = 400): void {
  for (const line of wrap(text, WIDTH - 2 * EDGE, size)) {
    page.elements.push({
      type: 'text',
      left: EDGE,
      top: page.y,
      silent: true,
      style: { text: line, fill, font: `${weight} ${size}px ${FONT}` },
    });
    page.y += size * 1.45;
  }
}

type About = Pick<PictureInput, 'question' | 'headline' | 'source' | 'created'>;

function openPage({ question, headline, source }: About, palette: Palette): Page {
  const page: Page = { elements: [], y: EDGE };
  write(page, question, 14, palette.text2);
  page.y += 2;
  write(page, headline.finding, 20, palette.text, 600);
  const act = headline.action ? `To do: ${sentence(headline.action)}` : NOBODY_ACTS;
  write(page, act, 14, palette.text);
  if (source.madeUp) {
    write(page, 'Sample data. These numbers are made up.', 14, palette.text, 600);
  }
  page.y += 10;
  return page;
}

/** Returns the height of the picture. */
function closePage(page: Page, { source, created }: About, palette: Palette): number {
  // That the data is made up already stands above the chart.
  for (const line of describeSource({ ...source, madeUp: false })) {
    write(page, line, 12, palette.text2);
  }
  write(page, `Created ${created.toISOString()} with Nx FineTuningApp`, 12, palette.text2);
  return Math.ceil(page.y + EDGE - 8);
}

interface Picture {
  option: Element;
  height: number;
}

/**
 * The whole chart as one picture, with everything that someone needs who opens
 * the file without the app: the question, the finding, the source, the time
 * range, the sample size and the date.
 */
function pictureOption(input: PictureInput): Picture {
  const { plot } = input;
  const palette = getPalette(input.theme);
  const drawing = drawPlot(plot, palette, { width: WIDTH - 2 * EDGE });
  const page = openPage(input, palette);
  if (plot.series.length > 1) page.y = legend(plot, palette, page.y, page.elements);
  const top = page.y + 6;
  const body = chartHeight(plot) + 40;
  page.y = top + body + 14;
  for (const note of drawing.notes) write(page, note, 12, palette.text2);
  const height = closePage(page, input, palette);
  const { grid, ...rest } = drawing.option as { grid: { top: number; right: number } };
  return {
    height,
    option: {
      ...rest,
      backgroundColor: palette.surface,
      grid: {
        ...grid,
        left: EDGE,
        right: grid.right + EDGE,
        top: top + grid.top,
        bottom: height - top - body,
      },
      graphic: { elements: page.elements },
    },
  };
}

export interface TimelineInput extends About {
  panels: readonly TimelinePanel[];
  moments: readonly Moment[];
  span: Span;
  periods: readonly (Span & { name: string })[];
  theme: ChartTheme;
}

/** All panels below each other on one time axis, and the changes as a numbered list below them. */
function timelineOption(input: TimelineInput): Picture {
  const { span } = input;
  const palette = getPalette(input.theme);
  const page = openPage(input, palette);
  const drawn = input.panels.filter((panel) => !panel.nothing);
  const left = Math.max(40, ...drawn.map((panel) => sideSpace(panel.plot))) + EDGE;
  const right = EDGE + 12;
  const toX = (at: number) =>
    left + ((at - span.from) / (span.to - span.from)) * (WIDTH - left - right);
  // First the names of the periods, then the numbers of the changes, and the panels below.
  const names = page.y;
  const lane = names + (input.periods.length > 0 ? 18 : 0);
  const first = page.elements.length;
  page.y = lane + 30;
  const [grid, xAxis, yAxis, series]: [Element[], Element[], Element[], Element[]] = [
    [],
    [],
    [],
    [],
  ];
  drawn.forEach((panel, index) => {
    const times = index === drawn.length - 1;
    write(page, `${panel.title}. ${panel.about}`, 13, palette.text, 600);
    if (panel.begins && panel.begins.at > span.from) {
      write(page, `From ${dayName(panel.begins.at)}. ${panel.begins.why}`, 12, palette.text2);
    }
    if (panel.plot.series.length > 1) {
      page.y = legend(panel.plot, palette, page.y, page.elements);
    }
    const frame = { ...span, left, right, times };
    const { option } = drawPlot(panel.plot, palette, { width: WIDTH, frame });
    const own = option as { grid: { top: number; bottom: number }; series: Element[] } & Element;
    grid.push({ ...own.grid, top: page.y + own.grid.top, bottom: undefined, height: PANEL });
    xAxis.push({ ...(own['xAxis'] as Element), gridIndex: index });
    yAxis.push({ ...(own['yAxis'] as Element), gridIndex: index });
    series.push(...own.series.map((one) => ({ ...one, xAxisIndex: index, yAxisIndex: index })));
    page.y += own.grid.top + PANEL + own.grid.bottom + 10;
  });
  const bottom = page.y - (drawn.length > 0 ? 32 : 0);
  // No line runs through the words above a panel.
  for (const element of page.elements.slice(first)) {
    if (element['type'] !== 'text') continue;
    element['z'] = 8;
    element['style'] = { ...(element['style'] as Element), backgroundColor: palette.surface };
  }
  for (const { title, nothing } of input.panels) {
    if (nothing) write(page, `${title}: there are no numbers to show.`, 13, palette.text2);
  }
  for (const { name, from, to } of input.periods) {
    const [x1, x2] = [toX(Math.max(from, span.from)), toX(Math.min(to, span.to))];
    if (x2 <= x1) continue;
    page.elements.push({
      type: 'rect',
      silent: true,
      z: 0,
      shape: { x: x1, y: lane, width: x2 - x1, height: bottom - lane },
      style: { fill: palette.muted, opacity: 0.16 },
    });
    page.elements.push(small(`Period ${name}`, x1 + 3, names, palette.text));
  }
  const seen = seenMoments(input.moments, span);
  seen.forEach(({ at }, index) => {
    const x = toX(at);
    page.elements.push({
      type: 'line',
      silent: true,
      z: 1,
      shape: { x1: x, y1: lane, x2: x, y2: bottom },
      style: { stroke: palette.text2, lineWidth: 1, lineDash: [4, 3] },
    });
    // Two in a row at most, so that the numbers of neighbours stay apart.
    page.elements.push(small(String(index + 1), x + 3, lane + (index % 2) * 13, palette.text));
  });
  seen.forEach(({ at, title }, index) => {
    write(page, `${index + 1}. ${formatDateTime(at)}: ${title}`, 12, palette.text);
  });
  page.y += 6;
  const height = closePage(page, input, palette);
  return {
    height,
    option: {
      animation: false,
      backgroundColor: palette.surface,
      textStyle: { fontFamily: FONT, color: palette.text },
      useUTC: drawn.some((panel) => panel.plot.x.days),
      grid,
      xAxis,
      yAxis,
      series,
      graphic: { elements: page.elements },
    },
  };
}

function small(text: string, left: number, top: number, fill: string): Element {
  return {
    type: 'text',
    silent: true,
    left,
    top,
    z: 9,
    style: { text, fill, font: `11px ${FONT}` },
  };
}

function legend(plot: Plot, palette: Palette, y: number, elements: Element[]): number {
  let x = EDGE;
  let top = y;
  plot.series.forEach((series, index) => {
    const width = textWidth(series.name, 13) + 46;
    if (x + width > WIDTH - EDGE && x > EDGE) {
      x = EDGE;
      top += 22;
    }
    const colour = seriesColour(series, index, palette);
    const shared = { silent: true, left: x, top: top + 4 };
    if (plot.kind === 'line') {
      const dash = seriesDash(series, index);
      elements.push({
        type: 'line',
        ...shared,
        top: top + 8,
        shape: { x1: 0, y1: 0, x2: 24, y2: 0 },
        style: { stroke: colour, lineWidth: 2.5, lineDash: dash === 'solid' ? null : dash },
      });
    } else if (plot.kind === 'bar') {
      elements.push({
        type: 'rect',
        ...shared,
        shape: { width: 12, height: 12, r: 2 },
        style: { fill: colour },
      });
    } else {
      const shape = SHAPES[(series.colour ?? index) % SHAPES.length] ?? 'circle';
      elements.push({ type: `nx-${shape}`, ...shared, style: { fill: colour } });
    }
    elements.push({
      type: 'text',
      silent: true,
      left: x + (plot.kind === 'line' ? 32 : 18),
      top: top + 2,
      style: { text: series.name, fill: palette.text, font: `400 13px ${FONT}` },
    });
    x += width;
  });
  return top + 24;
}

export function toSvg(input: PictureInput): string {
  return svgOf(pictureOption(input));
}

export function timelineToSvg(input: TimelineInput): string {
  return svgOf(timelineOption(input));
}

function svgOf({ option, height }: Picture): string {
  const chart = init(null, null, { renderer: 'svg', ssr: true, width: WIDTH, height });
  try {
    chart.setOption(option);
    // ECharts adds hover styles and its own attributes for a page that it runs in. A file needs
    // neither, and their numbers differ from run to run. Quotes inside a text are escaped, so
    // these patterns only match tags.
    return chart
      .renderToSVGString()
      .replace(/<style[^>]*>[\s\S]*?<\/style>/g, '')
      .replace(/ (?:class|ecmeta_\w+)="[^"]*"/g, '')
      .replace(/((?:id="|url\(#))zr\d+-/g, '$1');
  } finally {
    chart.dispose();
  }
}

export function toPng(input: PictureInput): Promise<Blob> {
  return pngOf(pictureOption(input));
}

export function timelineToPng(input: TimelineInput): Promise<Blob> {
  return pngOf(timelineOption(input));
}

/** Twice the size, so that it stays sharp in a document. */
async function pngOf({ option, height }: Picture): Promise<Blob> {
  const canvas = document.createElement('canvas');
  const chart = init(canvas, null, {
    renderer: 'canvas',
    width: WIDTH,
    height,
    devicePixelRatio: 2,
  });
  try {
    chart.setOption(option);
    chart.getZr().flush();
    const blob = await new Promise<Blob | null>((resolve) => {
      chart.renderToCanvas({ pixelRatio: 2 }).toBlob(resolve, 'image/png');
    });
    if (!blob) throw new Error('The picture could not be made.');
    return blob;
  } finally {
    chart.dispose();
  }
}
