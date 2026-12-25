// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import LENGTHS from '../../../../../fixtures/charts/row-lengths.json';
import STEPS from '../../../../../fixtures/charts/row-steps.json';
import type { ChartSpec } from '../types';
import { type RowLengths, rowLengthsChart } from './row-lengths';
import { type RowStep, type RowSteps, rowStepsChart } from './row-steps';

const lengths: RowLengths = {
  ...LENGTHS,
  dataset: 'Sample dataset, version 3',
  model: 'Sample 7B',
  contextLength: 32_768,
  madeUp: true,
};
const steps: RowSteps = {
  line: 'Sample line',
  dataset: null,
  madeUp: true,
  steps: STEPS.steps as RowStep[],
};

const say = <Data>(chart: ChartSpec<Data>, data: Data) => chart.headline(data);

describe('the length of rows', () => {
  const behind = vi.fn(() => null);
  const chart = rowLengthsChart(behind);
  const only = (rows: RowLengths['rows'], more: Partial<RowLengths> = {}): RowLengths => ({
    ...lengths,
    rows,
    ...more,
  });

  it('counts a cut answer apart from a row without any answer', () => {
    expect(say(chart, lengths)).toEqual({
      finding:
        '150 of 5,000 rows are longer than 2,048 tokens: 125 lose the end of the answer, and 25 lose all of it',
      action: 'Raise the limit to 9,120 tokens to keep every row, or shorten the long ones.',
      tone: 'bad',
    });
    const none = only({ whole: 4975, answer_cut: 25, no_answer: 0 });
    expect(say(chart, none).finding).toMatch(/: 25 lose the end of the answer$/);
    expect(say(chart, none).tone).toBe('warn');
  });

  it('draws every row once, with the cut-off between two bars', () => {
    const plot = chart.plot(lengths);
    const all = plot.series.flatMap((series) => series.marks.map((mark) => mark.y ?? 0));
    expect(all.reduce((sum, y) => sum + y, 0)).toBe(5000);
    expect(plot.references).toEqual([{ axis: 'x', at: 15.5, label: 'Cut-off 2,048' }]);
    const names = plot.series[0]?.marks.map((mark) => mark.x) ?? [];
    expect([names[0], names[15], names.at(-1)]).toEqual(['up to 128', 'up to 2,048', 'over 2,688']);
    expect(new Set(names).size).toBe(names.length);
  });

  it('opens the rows of one bar with one fate', () => {
    const plot = chart.plot(lengths);
    const series = plot.series[2];
    const mark = series?.marks[16];
    if (!series || !mark) throw new Error('A mark is missing.');
    chart.behind({ series, mark, index: 16 }, lengths);
    expect(behind).toHaveBeenLastCalledWith({
      fate: 'no_answer',
      limit: 2048,
      atLeast: 2049,
      atMost: 2176,
    });
  });

  it('says that nothing is cut, or that training would be pointless', () => {
    const fine = only({ whole: 10, answer_cut: 0, no_answer: 0 }, { longest: 900 });
    expect(say(chart, fine)).toEqual({
      finding: 'No row is cut: the longest has 900 tokens, and the limit is 2,048',
      action: null,
      tone: 'good',
    });
    expect(chart.plot(fine).series.map((series) => series.id)).toEqual(['whole']);
    const over = say(chart, only({ whole: 0, answer_cut: 6, no_answer: 4 }));
    expect(over.finding).toBe(
      'Training would be pointless: every row is longer than the limit of 2,048 tokens',
    );
    const lost = say(chart, only({ whole: 0, answer_cut: 0, no_answer: 10 }));
    expect(lost.finding).toContain(
      'in every row the question and its document text fill the limit',
    );
    expect([over.tone, lost.tone]).toEqual(['bad', 'bad']);
  });

  it('does not advise a limit that the model cannot take', () => {
    expect(say(chart, { ...lengths, contextLength: 8192 }).action).toBe(
      'Shorten the longest rows. Sample 7B takes at most 8,192 tokens.',
    );
  });

  it('says that a large dataset was sampled, and scales the numbers', () => {
    const large = { ...lengths, step: 50, rows_total: 250_000 };
    expect(say(chart, large).finding).toMatch(/^About 7,500 of 250,000 rows are longer/);
    expect(chart.source(large)).toMatchObject({
      sampleSize: 5000,
      sampleNote: 'An even sample: 5,000 of 250,000 rows',
    });
  });
});

describe('the way from documents to rows', () => {
  const behind = vi.fn(() => null);
  const chart = rowStepsChart(behind);

  it('names the unit of each step, and adds up', () => {
    const marks = chart.plot(steps).series[0]?.marks ?? [];
    expect(marks.filter((mark) => !mark.tone).map((mark) => mark.label)).toEqual([
      '114 of 120 documents',
      '92 of 114 documents',
      '1,200 of 1,310 passages',
      '2,310 of 3,200 rows',
    ]);
    const total = marks.reduce((sum, mark) => sum + (mark.y ?? 0), 0);
    expect(total).toBeCloseTo(steps.steps.length, 10);
    expect(new Set(marks.map((mark) => mark.x)).size).toBe(marks.length);
  });

  it('names the largest loss, and asks for a look when it is large', () => {
    expect(say(chart, steps)).toEqual({
      finding:
        '2,310 of 3,200 rows stay after “Check and review rows” (72.2%). The largest loss is 640 rows at “Check and review rows”: The passage does not support the answer',
      action: 'Look at these 640 rows first.',
      tone: 'warn',
    });
    const marks = chart.plot(steps).series[0]?.marks.filter((mark) => mark.tone === 'warn');
    expect(marks?.map((mark) => mark.note)).toEqual(['640 rows lost, the largest loss']);
  });

  it('keeps the same reason in two steps apart', () => {
    const [first] = steps.steps;
    if (!first) throw new Error('A step is missing.');
    const plot = chart.plot({ ...steps, steps: [first, { ...first, title: 'Read again' }] });
    const names = plot.series[0]?.marks.map((mark) => mark.x) ?? [];
    expect(names).toContain('Lost: File is too large');
    expect(names).toContain('Lost: File is too large (Read again)');
  });

  it('says where everything was lost', () => {
    const [first] = steps.steps;
    if (!first) throw new Error('A step is missing.');
    const all = { id: 'copy', reason: 'Copy of another document', count: 120 };
    const empty = { ...first, left: 0, losses: [all] };
    expect(say(chart, { ...steps, steps: [empty] })).toEqual({
      finding: 'Nothing is left after “Read documents”: all 120 documents were lost',
      action: 'Open the 120 documents lost to “Copy of another document”.',
      tone: 'bad',
    });
  });

  it('does not call something lost that only waits', () => {
    const [first] = steps.steps;
    if (!first) throw new Error('A step is missing.');
    const waiting = { id: 'later', reason: 'Not looked at yet', count: 120, is_waiting: true };
    const data = { ...steps, steps: [{ ...first, left: 0, losses: [waiting] }] };
    expect(say(chart, data)).toEqual({
      finding: 'Nothing has come out of “Read documents” yet',
      action: null,
      tone: 'quiet',
    });
    expect(chart.plot(data).series[0]?.marks[1]).toMatchObject({
      x: 'Not looked at yet',
      label: '120',
      note: '120 documents still wait',
      tone: 'muted',
    });
  });

  it('opens the items behind a loss', () => {
    const [series] = chart.plot(steps).series;
    const mark = series?.marks[1];
    if (!series || !mark) throw new Error('A mark is missing.');
    chart.behind({ series, mark, index: 1 }, steps);
    expect(behind).toHaveBeenLastCalledWith(steps.steps[0], steps.steps[0]?.losses[0]);
  });
});
