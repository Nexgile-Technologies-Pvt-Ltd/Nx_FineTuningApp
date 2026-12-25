import { CustomChart, LineChart } from 'echarts/charts';
import { GraphicComponent, GridComponent } from 'echarts/components';
import { type EChartsType, graphic, init, use } from 'echarts/core';
import { CanvasRenderer, SVGRenderer } from 'echarts/renderers';

import { NOBODY_ACTS, sentence } from './headline';
import { drawPlot, FONT, scalePath, seriesColour, seriesDash, textWidth } from './option';
import { type ChartTheme, getPalette, type Palette, SHAPE_PATHS, SHAPES } from './palette';
import { describeSource } from './table';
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
  const lanes = plot.kind === 'bar' && !plot.stacked ? plot.series.length : 1;
  const each = Math.max(34, lanes * 24 + 10);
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

function wrap(text: string, width: number, size: number): string[] {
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

type Element = Record<string, unknown>;

/**
 * The whole chart as one picture, with everything that someone needs who opens
 * the file without the app: the question, the finding, the source, the time
 * range, the sample size and the date.
 */
function pictureOption(input: PictureInput): { option: Element; height: number } {
  const { question, headline, source, plot, created, theme } = input;
  const palette = getPalette(theme);
  const inner = WIDTH - 2 * EDGE;
  const drawing = drawPlot(plot, palette, { width: inner });
  const elements: Element[] = [];
  let y = EDGE;
  const write = (text: string, size: number, fill: string, weight = 400) => {
    for (const line of wrap(text, inner, size)) {
      elements.push({
        type: 'text',
        left: EDGE,
        top: y,
        silent: true,
        style: { text: line, fill, font: `${weight} ${size}px ${FONT}` },
      });
      y += size * 1.45;
    }
  };
  write(question, 14, palette.text2);
  y += 2;
  write(headline.finding, 20, palette.text, 600);
  write(headline.action ? `To do: ${sentence(headline.action)}` : NOBODY_ACTS, 14, palette.text);
  if (source.madeUp) write('Sample data. These numbers are made up.', 14, palette.text, 600);
  y += 10;
  if (plot.series.length > 1) y = legend(plot, palette, y, elements);

  const top = y + 6;
  const body = chartHeight(plot) + 40;
  y = top + body + 14;
  for (const note of drawing.notes) write(note, 12, palette.text2);
  // That the data is made up already stands above the chart.
  for (const line of describeSource({ ...source, madeUp: false })) write(line, 12, palette.text2);
  write(`Created ${created.toISOString()} with Nx FineTuningApp`, 12, palette.text2);
  const height = Math.ceil(y + EDGE - 8);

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
      graphic: { elements },
    },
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
  const { option, height } = pictureOption(input);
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

/** Twice the size, so that it stays sharp in a document. */
export async function toPng(input: PictureInput): Promise<Blob> {
  const { option, height } = pictureOption(input);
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
