// @vitest-environment node
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { init } from 'echarts/core';
import { describe, expect, it } from 'vitest';

import { resolveHeadline } from './headline';
import { drawPlot } from './option';
import { type ChartTheme, getPalette } from './palette';
import { reduceMarks } from './reduce';
import { toSvg } from './render';
import { SAMPLE_PLOTS, SAMPLE_SOURCE, sampleChart } from './samples';
import { valueScale } from './scale';
import { shareDifference, shareInterval } from './stats';
import { describeSource, toCsv, toTable, writeValue } from './table';
import { defineChart, type Headline, type Mark, type Plot } from './types';

const AXIS = { label: 'Value', kind: 'number' } as const;

function plotOf(values: Array<number | null>, kind: Plot['kind'] = 'line'): Plot {
  return {
    kind,
    x: { label: 'Place', kind: 'number' },
    y: AXIS,
    series: [{ id: 's', name: 'S', marks: values.map((y, x) => ({ x, y })) }],
  };
}

describe('a chart that lacks its headline rule or its rows', () => {
  it('does not pass the type check', () => {
    const { headline: _headline, ...withoutHeadline } = sampleChart;
    const { behind: _behind, ...withoutRows } = sampleChart;
    // @ts-expect-error A chart needs a headline rule (VIS-1).
    defineChart<Plot>(withoutHeadline);
    // @ts-expect-error A chart needs a way to its rows (VIS-2).
    defineChart<Plot>(withoutRows);
    // @ts-expect-error A headline has to say whether someone must act, also when nobody must.
    const silent: Headline = { finding: 'Something', tone: 'info' };
    expect(silent.finding).toBe('Something');
  });
});

describe('the headline', () => {
  const headline = (values: Array<number | null>, own: Partial<Headline> = {}) =>
    resolveHeadline(
      {
        ...sampleChart,
        headline: () => ({ finding: 'A is better', action: 'Use A.', tone: 'good', ...own }),
      },
      plotOf(values),
      plotOf(values),
      SAMPLE_SOURCE,
    );

  it('says that there is nothing, and never asks the rule', () => {
    expect(headline([]).finding).toBe('There is no data to show yet.');
    expect(headline([null, Number.NaN]).finding).toBe('There is no data to show yet.');
    expect(headline([]).action).toBeNull();
  });

  it('says that there is one value, or that all are equal', () => {
    expect(headline([3]).finding).toBe('A is better. There is only one value so far.');
    expect(headline([3, 3, null, 3]).finding).toBe('A is better. All values are the same.');
    expect(headline([3, 4]).finding).toBe('A is better');
  });

  it('does not claim a difference that the sample cannot support', () => {
    const small = shareDifference({ passed: 19, total: 20 }, { passed: 17, total: 20 });
    const large = shareDifference({ passed: 1900, total: 2000 }, { passed: 1700, total: 2000 });
    expect(headline([1, 2], { difference: small ?? undefined })).toEqual({
      finding: 'No clear difference, from 5,000 rows.',
      action: null,
      tone: 'quiet',
    });
    expect(headline([1, 2], { difference: large ?? undefined }).finding).toBe('A is better');
  });
});

describe('the statistics', () => {
  it('match published values', () => {
    // Newcombe (1998), "Two-sided confidence intervals for the single proportion", table I, method 3.
    const interval = shareInterval(81, 263);
    expect(interval?.low).toBeCloseTo(0.2553, 4);
    expect(interval?.high).toBeCloseTo(0.3662, 4);
    expect(shareInterval(0, 20)?.low).toBe(0);
    expect(shareInterval(0, 20)?.high).toBeCloseTo(0.1611, 4);
    // Newcombe (1998), "Interval estimation for the difference", table II, method 10, 56/70 - 48/80.
    const difference = shareDifference({ passed: 56, total: 70 }, { passed: 48, total: 80 });
    expect(difference?.low).toBeCloseTo(0.0524, 4);
    expect(difference?.high).toBeCloseTo(0.3339, 4);
  });

  it('say nothing about nothing', () => {
    expect(shareInterval(0, 0)).toBeNull();
    expect(shareDifference({ passed: 0, total: 0 }, { passed: 1, total: 2 })).toBeNull();
  });
});

describe('the value axis', () => {
  it('makes sense for nothing, one value and equal values', () => {
    expect(valueScale([], AXIS, 'line')).toMatchObject({ min: 0, max: 1 });
    const one = valueScale([42], AXIS, 'line');
    expect(one.min).toBeLessThan(42);
    expect(one.max).toBeGreaterThan(42);
    expect(valueScale([0, 0], AXIS, 'bar')).toMatchObject({ min: 0, max: 1 });
    expect(valueScale([7, 7], AXIS, 'bar').min).toBe(0);
  });

  it('starts bars at zero', () => {
    expect(valueScale([980, 990, 1000], AXIS, 'bar').min).toBe(0);
    expect(valueScale([980, 990, 1000], AXIS, 'line').min).toBeGreaterThan(900);
  });

  it('uses a labelled log axis or a labelled cut for one huge value', () => {
    const log = valueScale([3, 5, 4, 5000, 6], AXIS, 'bar');
    expect(log).toMatchObject({ kind: 'log', min: 1, max: 10_000 });
    expect(log.note).toContain('Log axis');
    const cut = valueScale([3, -2, 4, -5000, 6], AXIS, 'bar');
    expect(cut.kind).toBe('cut');
    expect(cut.min).toBeGreaterThanOrEqual(-10);
    expect(cut.note).toContain('cut');
    // A line cannot pass through zero on a log axis.
    expect(valueScale([0, 3, 5, 4, 5000], AXIS, 'line').kind).toBe('cut');
  });

  it('never cuts the axis for a limit that is far away', () => {
    const scale = valueScale([0.001, 0.002, 0.003], AXIS, 'line', [0.25]);
    expect(scale).toMatchObject({ kind: 'linear', cutAt: null });
    expect(scale.max).toBeGreaterThanOrEqual(0.25);
    // Without values there is nothing to compare with the limit.
    expect(valueScale([], AXIS, 'line', [0.25])).toMatchObject({ min: 0, max: 1 });
  });

  it('keeps a wished range, and grows when a value lies outside', () => {
    expect(valueScale([0.4], { ...AXIS, domain: [0, 1] }, 'interval')).toMatchObject({
      min: 0,
      max: 1,
    });
    expect(valueScale([1.3], { ...AXIS, domain: [0, 1] }, 'interval').max).toBeGreaterThan(1.29);
  });

  it('names the log axis in the picture', () => {
    const { notes, option } = drawPlot(plotOf([3, 5, 4, 5000], 'bar'), getPalette('light'), {
      width: 500,
    });
    expect(notes.join()).toContain('Log axis');
    expect((option as { yAxis: { name: string } }).yAxis.name).toBe('Value (log axis)');
  });
});

describe('missing values', () => {
  it('leave a gap, also when they are infinite or not a number', () => {
    const { option } = drawPlot(
      plotOf([1, null, Number.NaN, Number.POSITIVE_INFINITY, 2]),
      getPalette('light'),
      { width: 500 },
    );
    const lines = (option as { series: Array<Record<string, unknown>> }).series.filter(
      (one) => one['type'] === 'line',
    );
    expect(lines).toHaveLength(1);
    expect(lines[0]?.['connectNulls']).toBe(false);
    const data = (lines[0]?.['data'] ?? []) as Array<[number, number | null]>;
    expect(data.map(([, y]) => y)).toEqual([1, null, null, null, 2]);
  });
});

describe('a million points', () => {
  const marks: Mark[] = Array.from({ length: 1_000_000 }, (_, x) => ({
    x,
    y: x === 654_321 ? 999 : x > 300_000 && x < 310_000 ? null : Math.sin(x / 1000),
  }));
  const plot: Plot = { ...plotOf([]), series: [{ id: 's', name: 'S', marks }] };

  it('are drawn as a summary that says so and keeps every spike and gap', () => {
    const started = performance.now();
    const { drawn, note } = reduceMarks(plot);
    const took = performance.now() - started;
    const shown = drawn[0]?.map((item) => item.mark) ?? [];
    expect(shown.length).toBeLessThanOrEqual(2000);
    expect(shown.some((mark) => mark.y === 999)).toBe(true);
    expect(shown.some((mark) => mark.y === null)).toBe(true);
    expect(shown.at(0)?.x).toBe(0);
    expect(shown.at(-1)?.x).toBe(999_999);
    expect(note).toMatch(/shows [\d,]+ of 1,000,000 marks: the lowest and the highest/);
    expect(took).toBeLessThan(2000);
  });

  it('are sampled in a scatter chart, with every marked point', () => {
    const special = marks.map((mark, x) =>
      x === 123_457 ? { ...mark, tone: 'bad' as const } : mark,
    );
    const { drawn, note } = reduceMarks({
      ...plot,
      kind: 'scatter',
      series: [{ id: 's', name: 'S', marks: special }],
    });
    expect(drawn[0]?.some((item) => item.index === 123_457)).toBe(true);
    expect(note).toContain('an even sample');
  });
});

/** Reads a CSV file as a spreadsheet does. */
function readCsv(text: string): { about: string[]; rows: string[][] } {
  const lines = text.replace('\ufeff', '').trimEnd().split('\r\n');
  const cells = (line: string) =>
    [...line.matchAll(/("(?:[^"]|"")*"|[^,]*)(?:,|$)/g)]
      .map((match) => match[1] ?? '')
      .slice(0, line.split(/,(?=(?:[^"]*"[^"]*")*[^"]*$)/).length)
      .map((cell) => (cell.startsWith('"') ? cell.slice(1, -1).replaceAll('""', '"') : cell));
  const all = lines.map((line) => cells(line));
  const about = all.filter((row) => row[0]?.startsWith('#')).map((row) => row[0] as string);
  return { about, rows: all.filter((row) => !row[0]?.startsWith('#')) };
}

const CREATED = new Date('2026-12-25T09:00:00Z');

function csvOf(plot: Plot): Promise<string> {
  return toCsv({
    question: sampleChart.question,
    headline: sampleChart.headline(plot),
    source: SAMPLE_SOURCE,
    table: toTable(plot),
    created: CREATED,
  }).text();
}

function svgOf(plot: Plot, theme: ChartTheme = 'light'): string {
  return toSvg({
    question: sampleChart.question,
    headline: sampleChart.headline(plot),
    source: SAMPLE_SOURCE,
    plot,
    created: CREATED,
    theme,
  });
}

describe('the table, the CSV file and the picture', () => {
  it.each(Object.entries(SAMPLE_PLOTS))('show the same numbers: %s', async (_, plot) => {
    const table = toTable(plot);
    const { rows } = readCsv(await csvOf(plot));
    expect(rows[0]).toEqual(table.columns.map((column) => column.header));
    expect(rows).toHaveLength(table.rows.length + 1);
    table.rows.forEach((row, r) => {
      row.forEach((value, c) => {
        const cell = rows[r + 1]?.[c];
        if (value === null) expect(cell).toBe('');
        else if (typeof value === 'number') expect(Number(cell)).toBe(value);
        else expect(cell).toBe(value);
      });
    });
    // Every value in the plot is in the table, and nothing else is.
    const inPlot = plot.series.flatMap((one) => one.marks.map((mark) => mark.y)).sort();
    const valueColumns = table.columns.flatMap((column, index) =>
      column.id === 'y' || plot.series.some((one) => one.id === column.id) ? [index] : [],
    );
    const inTable = table.rows.flatMap((row) => valueColumns.map((index) => row[index] ?? null));
    expect(inTable.sort()).toEqual(inPlot);
  });

  it('print the same words for a number', () => {
    const plot = SAMPLE_PLOTS['bar'] as Plot;
    const svg = svgOf(plot);
    const { columns, rows } = toTable(plot);
    for (const row of rows) {
      const column = columns[1];
      if (!column) throw new Error('The table has no value column.');
      expect(svg).toContain(`>${writeValue(row[1] ?? null, column)}<`);
    }
  });

  it('say what is missing and what is not a number', () => {
    const { columns, rows } = toTable(plotOf([1, null, Number.NaN, Number.POSITIVE_INFINITY]));
    const column = columns[1];
    if (!column) throw new Error('The table has no value column.');
    expect(rows.map((row) => writeValue(row[1] ?? null, column))).toEqual([
      '1',
      'no data',
      'not a number',
      'infinite',
    ]);
  });
});

it('a bar without a value says "no data", or the words of its mark', () => {
  const plot: Plot = {
    kind: 'bar',
    horizontal: true,
    x: { kind: 'category', label: 'Model' },
    y: { kind: 'number', label: 'Requests a day' },
    series: [
      {
        id: 'a',
        name: 'Break-even',
        marks: [
          { x: 'Small', y: 400 },
          { x: 'Large', y: null, label: 'never' },
          { x: 'Other', y: null },
        ],
      },
    ],
  };
  const svg = svgOf(plot);
  expect(svg).toContain('>never<');
  expect(svg.match(/>no data</g)).toHaveLength(1);
});

describe('an export that is opened without the app', () => {
  const needed = [
    'What does the sample show?',
    'The sample shows a finding',
    'Source: Made-up numbers',
    'Dataset version: Sample version 3',
    'Sample size: 5,000 rows',
    'Sample data. These numbers are made up.',
    '2026-12-25T09:00:00.000Z',
  ];

  it('says in the CSV file what it is', async () => {
    const { about } = readCsv(await csvOf(SAMPLE_PLOTS['line'] as Plot));
    for (const words of needed) expect(about.join('\n')).toContain(words);
    expect(about.join('\n')).toContain('Time range: ');
  });

  it('says in the picture what it is', () => {
    const svg = svgOf(SAMPLE_PLOTS['line'] as Plot);
    for (const words of needed) expect(svg).toContain(words);
  });

  it('names the time zone of the time range', () => {
    expect(describeSource(SAMPLE_SOURCE, 'Asia/Kolkata').join('\n')).toContain('(Asia/Kolkata)');
  });

  it('cannot run a formula in a spreadsheet', async () => {
    const plot: Plot = {
      ...plotOf([]),
      x: { label: 'Name', kind: 'category' },
      series: [{ id: 's', name: 'S', marks: [{ x: '=HYPERLINK("http://x","y")', y: -1 }] }],
    };
    const { rows } = readCsv(await csvOf(plot));
    expect(rows[1]).toEqual([`'=HYPERLINK("http://x","y")`, '-1']);
  });
});

describe('the pictures', () => {
  // SVG is text and is drawn without a screen, so the same picture comes out on every system.
  for (const theme of ['light', 'dark'] as const) {
    it.each(Object.entries(SAMPLE_PLOTS))(`have not changed: %s, ${theme}`, async (name, plot) => {
      // The time range is written in the zone of the computer.
      const svg = svgOf(plot, theme).replace(/Time range: [^<]*/, 'Time range: ...');
      await expect(svg.replaceAll('><', '>\n<')).toMatchFileSnapshot(
        `__pictures__/${name}-${theme}.svg`,
      );
    });
  }
});

describe('the colours', () => {
  const css = readFileSync(join(import.meta.dirname, '../styles/tokens.css'), 'utf8');
  const token = (theme: ChartTheme, name: string) => {
    const start =
      theme === 'light' ? css.indexOf(':root {') : css.indexOf(":root[data-theme='dark']");
    return new RegExp(`--nx-${name}: (#[0-9a-f]{6})`).exec(css.slice(start))?.[1];
  };

  it.each(['light', 'dark'] as const)('are those of the %s theme', (theme) => {
    const palette = getPalette(theme);
    expect(palette.surface).toBe(token(theme, 'surface'));
    expect(palette.text).toBe(token(theme, 'text'));
    expect(palette.text2).toBe(token(theme, 'text-2'));
    expect(palette.grid).toBe(token(theme, 'line'));
    expect(palette.tones.good).toBe(token(theme, 'good'));
    expect(palette.tones.warn).toBe(token(theme, 'warn'));
    expect(palette.tones.bad).toBe(token(theme, 'bad'));
  });

  const channels = (hex: string) =>
    [1, 3, 5].map((at) => {
      const c = Number.parseInt(hex.slice(at, at + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
  const times = (matrix: number[][], v: number[]) =>
    matrix.map((row) => row.reduce((sum, factor, i) => sum + factor * (v[i] ?? 0), 0));
  /** OKLab, https://bottosson.github.io/posts/oklab/ */
  const lab = (rgb: number[]) =>
    times(
      [
        [0.2104542553, 0.793617785, -0.0040720468],
        [1.9779984951, -2.428592205, 0.4505937099],
        [0.0259040371, 0.7827717662, -0.808675766],
      ],
      times(
        [
          [0.4122214708, 0.5363325363, 0.0514459929],
          [0.2119034982, 0.6806995451, 0.1073969566],
          [0.0883024619, 0.2817188376, 0.6299787005],
        ],
        rgb.map((c) => Math.min(1, Math.max(0, c))),
      ).map(Math.cbrt),
    );
  /** Machado, Oliveira and Fernandes (2009), full strength, https://doi.org/10.1109/TVCG.2009.113 */
  const SEEN_AS: Record<string, number[][]> = {
    'all colours': [
      [1, 0, 0],
      [0, 1, 0],
      [0, 0, 1],
    ],
    protanopia: [
      [0.152286, 1.052583, -0.204868],
      [0.114503, 0.786281, 0.099216],
      [-0.003882, -0.048116, 1.051998],
    ],
    deuteranopia: [
      [0.367322, 0.860646, -0.227968],
      [0.280085, 0.672501, 0.047413],
      [-0.01182, 0.04294, 0.968881],
    ],
  };
  const apart = (a: string, b: string, eye: number[][]) => {
    const [p, q] = [a, b].map((hex) => lab(times(eye, channels(hex)))) as [number[], number[]];
    return 100 * Math.hypot(...p.map((c, i) => c - (q[i] ?? 0)));
  };

  for (const theme of ['light', 'dark'] as const) {
    for (const [name, eye] of Object.entries(SEEN_AS)) {
      it(`of neighbours stay apart in the ${theme} theme with ${name}`, () => {
        const { series } = getPalette(theme);
        for (let i = 1; i < series.length; i += 1) {
          const distance = apart(series[i - 1] as string, series[i] as string, eye);
          expect(distance).toBeGreaterThanOrEqual(name === 'all colours' ? 15 : 8);
        }
      });
    }

    it(`of texts and marks stand out from the surface in the ${theme} theme`, () => {
      const palette = getPalette(theme);
      const light = (hex: string) => times([[0.2126, 0.7152, 0.0722]], channels(hex))[0] as number;
      const contrast = (a: string, b: string) => {
        const [high, low] = [light(a), light(b)].sort((x, y) => y - x) as [number, number];
        return (high + 0.05) / (low + 0.05);
      };
      for (const text of [palette.text, palette.text2]) {
        expect(contrast(text, palette.surface)).toBeGreaterThanOrEqual(4.5);
      }
      for (const mark of [...palette.series, palette.muted, ...Object.values(palette.tones)]) {
        expect(contrast(mark, palette.surface)).toBeGreaterThanOrEqual(3);
      }
    });
  }
});

describe('a chart whose data grows while it is open', () => {
  it('draws nothing that is no longer there', () => {
    // A few marks have dots. When there are many, only the line is left.
    const few = plotOf([1, 3, 2, 4]);
    const many = plotOf(Array.from({ length: 60 }, (_, at) => at % 7));
    const size = { width: 600, height: 300 };
    const optionOf = (plot: Plot) => drawPlot(plot, getPalette('light'), size).option;
    const open = init(null, null, { renderer: 'svg', ssr: true, ...size });
    const elements = (plot: Plot) => {
      open.setOption(optionOf(plot), { notMerge: true });
      return open.renderToSVGString().match(/<path/g)?.length;
    };
    const withDots = elements(few);
    const alone = elements(many);
    open.clear();
    expect(elements(many)).toBe(alone);
    open.clear();
    expect(elements(few)).toBe(withDots);
    open.dispose();
  });
});
