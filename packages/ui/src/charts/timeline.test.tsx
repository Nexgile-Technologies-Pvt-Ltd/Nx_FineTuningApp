import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { DAY, placeMarks } from './geometry';
import { dayTicks, drawPlot, type Frame, sideSpace } from './option';
import { getPalette } from './palette';
import { timelineToSvg } from './render';
import { Timeline } from './Timeline';
import {
  clipPlot,
  defineTimeline,
  fitSpan,
  groupMoments,
  type Moment,
  moved,
  sameSpan,
  SHORTEST,
  type Span,
  type TimelinePanel,
  timelineTable,
  zoomed,
} from './timeline-parts';
import type { Plot } from './types';

const START = Date.UTC(2026, 9, 1);
const at = (day: number, hour = 0) => START + day * DAY + hour * 3_600_000;
const WHOLE: Span = { from: at(0), to: at(60) };
const DAYS = { label: 'Day', kind: 'time', days: true } as const;

const quality: Plot = {
  kind: 'line',
  x: DAYS,
  y: { label: 'Passed', kind: 'number', format: (share) => `${Math.round(share * 100)}%` },
  counted: ['answer', 'answers'],
  showCounts: true,
  series: [
    {
      id: 'v1',
      name: 'v1',
      marks: Array.from({ length: 60 }, (_, day) => ({
        id: `q${day}`,
        x: at(day),
        y: day === 20 ? null : 0.8,
        low: 0.7,
        high: 0.9,
        count: 70,
        ...(day === 40 ? { apart: true } : {}),
      })),
    },
  ],
};
const savings: Plot = {
  kind: 'bar',
  x: DAYS,
  y: { label: 'Net savings', kind: 'number', format: (value) => `$${value.toFixed(2)} a day` },
  series: [
    {
      id: 's',
      name: 'Net savings',
      marks: Array.from({ length: 60 }, (_, day) => ({ id: `s${day}`, x: at(day), y: 1 + day })),
    },
  ],
};
const PANELS: TimelinePanel[] = [
  { id: 'quality', title: 'Quality', about: 'Good answers.', plot: quality },
  {
    id: 'savings',
    title: 'Savings',
    about: 'For each day.',
    plot: savings,
    begins: { at: at(5), why: 'Older numbers were removed.' },
  },
  {
    id: 'drift',
    title: 'Drift',
    about: 'The largest change.',
    plot: { ...quality, series: [] },
    nothing: 'No check has run yet.',
  },
];
const MOMENTS: Moment[] = [
  { id: 'policy', at: at(36, 10.05), kind: 'policy', title: 'Policy 2 replaced 1' },
  { id: 'version', at: at(36, 10), kind: 'version', title: 'v2 replaced v1', short: 'v2' },
  { id: 'price', at: at(50), kind: 'version', title: 'v3 replaced v2', short: 'v3' },
];

const chart = defineTimeline<null>({
  id: 'test',
  question: 'What changed?',
  headline: () => ({ finding: 'It fell after v2', action: null, tone: 'bad' }),
  source: (_, span) => ({
    name: 'Made-up numbers',
    datasetVersion: null,
    timeRange: null,
    sampleSize: Math.round((span.to - span.from) / DAY),
    unit: ['day', 'days'],
    madeUp: true,
  }),
  range: () => WHOLE,
  panels: () => PANELS,
  kinds: [
    { id: 'version', label: 'Versions', icon: 'archive' },
    { id: 'policy', label: 'Policies', icon: 'check' },
  ],
  moments: () => MOMENTS,
  behind: (panel, { mark }) => `${panel.id} ${mark.id}`,
  happened: (moment, _, close) => (
    <button type="button" onClick={close}>
      About {moment.id}
    </button>
  ),
});

describe('the window', () => {
  it('never leaves the whole, and always shows whole days', () => {
    const wanted: Span[] = [
      { from: at(-30), to: at(-20) },
      { from: at(55), to: at(80) },
      { from: at(-10), to: at(90) },
      { from: at(3, 7), to: at(17, 5) },
      { from: at(3), to: at(3) },
    ];
    for (const one of wanted) {
      const span = fitSpan(one, WHOLE);
      expect(span.from).toBeGreaterThanOrEqual(WHOLE.from);
      expect(span.to).toBeLessThanOrEqual(WHOLE.to);
      expect((span.from - WHOLE.from) % DAY).toBe(0);
      expect((span.to - span.from) % DAY).toBe(0);
      expect(span.to - span.from).toBeGreaterThanOrEqual(SHORTEST);
    }
  });

  it('stops at the closest and at the whole', () => {
    let span = WHOLE;
    for (let step = 0; step < 12; step += 1) span = zoomed(span, 0.5, WHOLE);
    expect(span.to - span.from).toBe(SHORTEST);
    for (let step = 0; step < 12; step += 1) span = zoomed(span, 2, WHOLE);
    expect(sameSpan(span, WHOLE)).toBe(true);
  });

  it('moves by half of itself and stops at the edge', () => {
    const span = { from: at(20), to: at(30) };
    expect(moved(span, 1, WHOLE)).toEqual({ from: at(25), to: at(35) });
    expect(moved({ from: at(48), to: at(58) }, 1, WHOLE)).toEqual({ from: at(50), to: at(60) });
  });

  it('works when there are fewer days than the closest window has', () => {
    const short = { from: at(0), to: at(2) };
    expect(fitSpan(zoomed(short, 0.5, short), short)).toEqual(short);
  });
});

describe('the panels', () => {
  /** Where a panel draws its marks, as the browser would place them. */
  function places(plot: Plot, frame: Frame, width: number): Map<number, number> {
    const { layout } = drawPlot(plot, getPalette('light'), { width, frame });
    const inner = width - frame.left - frame.right;
    const toPixel = (x: number, y: number) => ({
      x: frame.left + ((x - frame.from) / (frame.to - frame.from)) * inner,
      y,
    });
    return new Map(
      placeMarks(layout, toPixel).map((one) => [Number(one.drawn.mark.x), one.point.x]),
    );
  }

  it('has the same moment at the same place in all panels, at every zoom level', () => {
    const left = Math.max(sideSpace(quality), sideSpace(savings));
    let span = WHOLE;
    let compared = 0;
    for (let step = 0; step < 6; step += 1) {
      const frame = { ...span, left, right: 14 };
      const above = places(quality, { ...frame, times: false }, 900);
      const below = places(savings, { ...frame, times: true }, 900);
      for (const [day, x] of above) {
        expect(below.get(day)).toBeCloseTo(x, 6);
        compared += 1;
      }
      const grids = [quality, savings].map(
        (plot) =>
          drawPlot(plot, getPalette('light'), { width: 900, frame: { ...frame, times: false } })
            .option['grid'] as Record<string, unknown>,
      );
      expect(grids[0]).toMatchObject({ left, right: 14, outerBoundsMode: 'none' });
      expect(grids[1]).toMatchObject({ left, right: 14, outerBoundsMode: 'none' });
      span = zoomed(span, 0.5, WHOLE);
    }
    expect(compared).toBeGreaterThan(100);
  });

  it('keeps the scale of the values when somebody zooms in', () => {
    const frame = { left: 50, right: 14, times: false };
    const axis = (span: Span) =>
      drawPlot(savings, getPalette('light'), { width: 900, frame: { ...frame, ...span } }).option[
        'yAxis'
      ] as { min: number; max: number };
    const [all, part] = [axis(WHOLE), axis({ from: at(0), to: at(4) })];
    expect([part.min, part.max]).toEqual([all.min, all.max]);
  });

  it('leaves a gap where a day has no value, and where it cannot be compared', () => {
    const { option } = drawPlot(quality, getPalette('light'), { width: 900 });
    const line = (option['series'] as Array<{ type: string; data: Array<[number, number | null]> }>)
      .filter((one) => one.type === 'line')
      .flatMap((one) => one.data);
    expect(line.filter(([, y]) => y === null).map(([x]) => Math.floor((x - START) / DAY))).toEqual([
      20, 40,
    ]);
    expect(line).toHaveLength(61);
  });
});

describe('the names of the days', () => {
  const words = (span: Span, width: number) => {
    const ticks = dayTicks(span, width);
    return ticks.at.map(ticks.words);
  };

  it('are never closer than their words need', () => {
    for (const days of [4, 7, 23, 45, 60, 90, 180, 366, 800]) {
      for (const width of [220, 500, 900, 1600]) {
        const span = { from: at(0), to: at(days) };
        const ticks = dayTicks(span, width).at;
        const pixels = ticks.map((one) => ((one - span.from) / (span.to - span.from)) * width);
        for (let index = 1; index < pixels.length; index += 1) {
          expect((pixels[index] ?? 0) - (pixels[index - 1] ?? 0)).toBeGreaterThan(48);
        }
        expect(ticks.length, `${days} days on ${width} pixels`).toBeGreaterThan(0);
      }
    }
  });

  it('are days, Mondays or months', () => {
    expect(words({ from: at(0), to: at(4) }, 900)).toEqual(['Oct 1', 'Oct 2', 'Oct 3', 'Oct 4']);
    // 5 October 2026 is a Monday.
    expect(words({ from: at(0), to: at(28) }, 500)).toEqual([
      'Oct 5',
      'Oct 12',
      'Oct 19',
      'Oct 26',
    ]);
    expect(words({ from: at(0), to: at(180) }, 600)).toEqual([
      'Oct 2026',
      'Nov 2026',
      'Dec 2026',
      'Jan 2027',
      'Feb 2027',
      'Mar 2027',
    ]);
  });
});

describe('the marks of the changes', () => {
  const toX = (span: Span) => (moment: number) =>
    ((moment - span.from) / (span.to - span.from)) * 900;

  it('keeps both of two changes within minutes, under one mark and in their order', () => {
    const groups = groupMoments(MOMENTS, WHOLE, toX(WHOLE), 30);
    expect(groups.map((one) => one.moments.map((moment) => moment.id))).toEqual([
      ['version', 'policy'],
      ['price'],
    ]);
  });

  it('separates them when there is room, and leaves out what cannot be seen', () => {
    const near: Moment[] = [
      { id: 'a', at: at(10), kind: 'x', title: 'a' },
      { id: 'b', at: at(11), kind: 'x', title: 'b' },
    ];
    expect(groupMoments(near, WHOLE, toX(WHOLE), 30)).toHaveLength(1);
    const close = { from: at(8), to: at(14) };
    expect(groupMoments([...near, ...MOMENTS], close, toX(close), 30)).toHaveLength(2);
  });
});

describe('tables and files', () => {
  it('has a row for each mark and change of the window', () => {
    const span = { from: at(35), to: at(39) };
    expect(clipPlot(quality, span).series[0]?.marks.map((mark) => mark.id)).toEqual([
      'q35',
      'q36',
      'q37',
      'q38',
    ]);
    const { rows } = timelineTable(PANELS, MOMENTS, chart.kinds, span);
    expect(rows.map((row) => row[0])).toEqual([
      ...Array(4).fill('Quality'),
      ...Array(4).fill('Savings'),
      'Changes',
      'Changes',
    ]);
    expect(rows.at(-1)).toContain('Policy 2 replaced 1');
    expect(rows[0]).toContain(70);
  });

  it('writes a valid picture with every panel, change and period', () => {
    const name = `<b>"Müller" & 'Sons'</b> ]]>`;
    const svg = timelineToSvg({
      question: chart.question,
      headline: chart.headline(null),
      source: chart.source(null, WHOLE),
      created: new Date('2026-12-25T09:00:00Z'),
      theme: 'light',
      panels: PANELS,
      moments: [...MOMENTS, { id: 'x', at: at(12), kind: 'policy', title: name }],
      span: WHOLE,
      periods: [{ name: 'A', from: at(20), to: at(36) }],
    });
    const picture = new DOMParser().parseFromString(svg, 'image/svg+xml');
    expect(picture.querySelector('parsererror')).toBeNull();
    expect(picture.querySelector('b, script, image, foreignObject')).toBeNull();
    const text = picture.documentElement.textContent ?? '';
    for (const words of ['Quality', 'Savings', 'Drift', 'It fell after v2', name]) {
      expect(text).toContain(words);
    }
    for (const moment of MOMENTS) expect(text).toContain(moment.title);
    expect(text.toLowerCase()).toContain('made up');
  });
});

describe('on the screen', () => {
  beforeAll(() => {
    globalThis.ResizeObserver ??= class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
    globalThis.matchMedia ??= () =>
      ({ matches: false, addEventListener() {}, removeEventListener() {} }) as never;
    HTMLDialogElement.prototype.showModal = function showModal() {
      this.open = true;
    };
    HTMLDialogElement.prototype.close = function close() {
      this.open = false;
      this.dispatchEvent(new Event('close'));
    };
  });
  beforeEach(() => {
    // jsdom has no layout and no canvas. The marks of the changes have a width, the plots have none.
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockImplementation(function width(
      this: Element,
    ) {
      return this.classList.contains('nx-timeline') ? 900 : 0;
    });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });
  const changes = () =>
    within(screen.getByRole('list', { name: 'Changes in this time' })).getAllByRole('button');

  it('opens every change behind a mark, and closes when the change asks for it', () => {
    render(<Timeline chart={chart} data={null} />);
    expect(changes().map((one) => one.getAttribute('aria-label'))).toEqual([
      '2 changes, Nov 6, 2026: v2 replaced v1. Policy 2 replaced 1',
      'Nov 20, 2026: v3 replaced v2',
    ]);
    fireEvent.click(changes()[0] as HTMLElement);
    const panel = screen.getByRole('dialog', { name: '2 changes' });
    expect(within(panel).getByText('v2 replaced v1')).toBeTruthy();
    fireEvent.click(within(panel).getByText('About policy'));
    expect(screen.queryByRole('dialog', { name: '2 changes' })).toBeNull();
  });

  it('zooms with the keyboard, and says what is shown', () => {
    const onSpan = vi.fn();
    render(<Timeline chart={chart} data={null} onSpan={onSpan} />);
    expect(screen.getByText('Oct 1, 2026 to Nov 29, 2026, 60 days')).toBeTruthy();
    expect(screen.getByText('Sample size: 60 days')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
    expect(onSpan).toHaveBeenLastCalledWith({ from: at(15), to: at(45) });
    expect(screen.getByText('Oct 16, 2026 to Nov 14, 2026, 30 days')).toBeTruthy();
    expect(changes()).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Later' }));
    expect(onSpan).toHaveBeenLastCalledWith({ from: at(30), to: at(60) });
    fireEvent.click(screen.getByRole('button', { name: 'Later' }));
    expect(onSpan).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }));
    expect(onSpan).toHaveBeenLastCalledWith(WHOLE);
  });

  it('hides a kind of change', () => {
    render(<Timeline chart={chart} data={null} />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Versions (2)' }));
    expect(changes().map((one) => one.getAttribute('aria-label'))).toEqual([
      'Nov 6, 2026: Policy 2 replaced 1',
    ]);
  });

  it('says why a panel is empty, and where the numbers of another one begin', () => {
    render(<Timeline chart={chart} data={null} />);
    expect(screen.getByText('No check has run yet.')).toBeTruthy();
    expect(screen.getByText('From Oct 6, 2026. Older numbers were removed.')).toBeTruthy();
  });

  it('can be read as tables', () => {
    render(<Timeline chart={chart} data={null} />);
    fireEvent.click(screen.getByRole('button', { name: 'Show as table' }));
    expect(screen.getByRole('grid', { name: 'Changes in this time' })).toBeTruthy();
    expect(screen.getByRole('grid', { name: 'Quality as a table' })).toBeTruthy();
    expect(screen.getByText('No check has run yet.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'v3 replaced v2' }));
    expect(screen.getByRole('dialog', { name: 'What changed' })).toBeTruthy();
  });
});
