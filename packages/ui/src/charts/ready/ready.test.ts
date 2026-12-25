// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import LENGTHS from '../../../../../fixtures/charts/row-lengths.json';
import RELEASE from '../../../../../fixtures/charts/release.json';
import STEPS from '../../../../../fixtures/charts/row-steps.json';
import type { ChartSpec } from '../types';
import { type CaseChanges, type CaseComparison, caseChangesChart } from './case-changes';
import { type RowLengths, rowLengthsChart } from './row-lengths';
import { type RowStep, type RowSteps, rowStepsChart } from './row-steps';
import { type GateVerdict, type SliceScores, sliceScoresChart } from './slice-scores';
import { type TradeOff, type TradeOffs, tradeOffsChart, whyLeftOut } from './trade-offs';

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

const { run } = RELEASE.report;
const gate = RELEASE.gate.gate as GateVerdict;
const TESTED = {
  subject: run.subject.label,
  testSet: 'Claims questions, version 3',
  at: null,
  madeUp: true,
};

describe('the score of each category', () => {
  const behind = vi.fn(() => null);
  const chart = sliceScoresChart(behind);
  const data: SliceScores = { ...TESTED, slices: run.slices, verdict: gate };
  const marks = (of: SliceScores) => chart.plot(of).series[0]?.marks ?? [];

  it('says what the gate says, word for word', () => {
    expect(say(chart, data)).toEqual({
      finding: gate.summary,
      action: gate.next_step,
      tone: 'bad',
    });
    const passed = {
      ...gate,
      status: 'passed',
      summary: 'This version passed all 9 rules.',
    } as const;
    expect(say(chart, { ...data, verdict: passed })).toEqual({
      finding: 'This version passed all 9 rules.',
      action: null,
      tone: 'good',
    });
  });

  it('shows the weakest first, each with the answer of its own rule', () => {
    expect(marks(data).map((mark) => [mark.x, mark.label, mark.tone])).toEqual([
      ['Appeals', '72.5%, below', 'bad'],
      ['Hail', '66.7%, not enough cases', 'warn'],
      ['Fire', '94.4%, not enough cases', 'warn'],
      ['Theft', '92%, passes', 'good'],
      ['Glass', '100%, passes (line 85%)', 'good'],
      ['Water damage', '98.3%, passes', 'good'],
      ['Small talk', '70%, does not decide', 'muted'],
    ]);
    expect(chart.plot(data).references).toEqual([{ axis: 'y', at: 0.8, label: 'Gate line, 80%' }]);
  });

  it('never shows three cases as a pass, and calls a range across the line undecided', () => {
    // All three pass, and that is still not enough.
    const verdict = {
      ...gate,
      rules: [
        {
          rule: 'slice_floor',
          status: 'not_enough_cases' as const,
          detail: '3 of 3 cases passed.',
          slice: 'Hail',
          value: 0.368,
          limit: 0.8,
        },
      ],
    };
    const score = { cases: 3, passed: 3, rate: 1, interval: { low: 0.292, high: 1 } };
    const [mark] = marks({ ...data, verdict, slices: [{ name: 'Hail', score }] });
    expect(mark).toMatchObject({ y: 1, tone: 'warn', label: '100%, not enough cases' });
    expect(mark?.note).toMatch(/^undecided/);

    for (const { low, high, x, note } of marks(data)) {
      const line = x === 'Glass' ? 0.85 : 0.8;
      if ((low ?? 0) < line && line < (high ?? 1)) expect(note).not.toMatch(/^passes/);
    }
  });

  it('starts each range where the gate counts, so that a pass never crosses the line', () => {
    // The two-sided range of this category starts below the line, although the gate passed it.
    const theft = run.slices.find((slice) => slice.name === 'Theft');
    expect(theft?.score.interval.low).toBeLessThan(0.82);
    const mark = marks(data).find((it) => it.x === 'Theft');
    expect(mark?.low).toBe(gate.rules?.find((rule) => rule.slice === 'Theft')?.value);
  });

  it('keeps 200 categories readable: the worst ones, with search', () => {
    const slices = Array.from({ length: 200 }, (_, at) => ({
      name: `Category ${at}`,
      score: { cases: 100, passed: at / 2, rate: at / 200, interval: { low: 0, high: 1 } },
    }));
    const many = { ...data, slices, verdict: { ...gate, rules: [] }, most: 15 };
    expect(marks(many)).toHaveLength(15);
    expect(marks(many)[0]?.x).toBe('Category 0');
    expect(chart.source(many).sampleNote).toContain('15 of 200 categories, the weakest first');
    expect(marks({ ...many, find: ' category 199' }).map((mark) => mark.x)).toEqual([
      'Category 199',
    ]);
    expect(say(chart, { ...many, find: '199' }).finding).toBe(gate.summary);
  });

  it('opens the category under the mark', () => {
    const [series] = chart.plot(data).series;
    const mark = series?.marks[1];
    if (!series || !mark) throw new Error('A mark is missing.');
    chart.behind({ series, mark, index: 1 }, data);
    expect(behind).toHaveBeenCalledWith(
      expect.objectContaining({ slice: expect.objectContaining({ name: 'Hail' }) }),
    );
  });
});

describe('fixed and broken cases', () => {
  const behind = vi.fn(() => null);
  const chart = caseChangesChart(behind);
  const all = run.against_live.comparison as CaseComparison;
  const data: CaseChanges = {
    ...TESTED,
    live: run.against_live.label,
    all,
    slices: run.slices.map((slice) => ({
      name: slice.name,
      comparison: slice.against_live as CaseComparison,
    })),
  };

  it('counts every case once', () => {
    const count = (id: string) =>
      chart
        .plot(data)
        .series.find((series) => series.id === id)
        ?.marks.reduce((sum, mark) => sum + (mark.y ?? 0), 0);
    expect([count('broken'), count('fixed'), count('unchanged')]).toEqual([
      all.broken,
      all.fixed,
      all.both_passed + all.both_failed,
    ]);
    expect(chart.source(data).sampleSize).toBe(207);
  });

  it('repeats the sentence of the comparison and points at the broken cases', () => {
    expect(say(chart, data)).toEqual({
      finding: all.detail,
      action: 'Look at the 8 broken cases.',
      tone: 'info',
    });
    const none = { ...data, all: { ...all, broken: 0, difference: 'better' as const } };
    expect(say(chart, none)).toMatchObject({ action: null, tone: 'good' });
  });

  it('starts with the category that lost most, and opens its cases', () => {
    const [broken] = chart.plot(data).series;
    const mark = broken?.marks[0];
    if (!broken || !mark) throw new Error('A mark is missing.');
    expect(mark).toMatchObject({ x: 'Appeals', y: 6 });
    chart.behind({ series: broken, mark, index: 0 }, data);
    expect(behind).toHaveBeenCalledWith('broken', 'Appeals', 6);
  });
});

describe('quality against cost and time', () => {
  const chart = tradeOffsChart('cost', () => null);
  const option = (
    name: string,
    rate: number,
    cost: number | null,
    more: Partial<TradeOff> = {},
  ) => ({
    id: name,
    name,
    isReference: false,
    cases: 200,
    rate,
    low: rate - 0.04,
    high: rate + 0.04,
    costMicros: cost === null ? null : cost * 1_000_000,
    currency: 'EUR',
    latencyMs: 400,
    ...more,
  });
  const of = (...options: TradeOff[]): TradeOffs => ({
    against: 'cost',
    testSet: 'Claims questions, version 3',
    at: null,
    madeUp: true,
    options,
  });
  const best = (data: TradeOffs) =>
    chart
      .plot(data)
      .series.filter((series) => series.id === 'best')
      .flatMap((series) => series.marks.map((mark) => mark.name));

  it('marks those that no other model beats', () => {
    const data = of(
      option('Small', 0.7, 0.1),
      option('Middle', 0.9, 0.4),
      option('Dear', 0.88, 2),
      option('Large', 0.96, 6, { isReference: true }),
    );
    expect(best(data)).toEqual(['Small', 'Middle', 'Large']);
    expect(say(chart, data).finding).toBe(
      'The best trade-offs are “Small”, “Middle” and “Large”, from 70% at €0.10 to 96% at €6.00 for 1,000 cases',
    );
    expect(chart.plot(data).series.map((series) => series.id)).toEqual(['best', 'candidates']);
  });

  it('names one model when it is the best and the cheapest', () => {
    const data = of(option('Small', 0.9, 0.1), option('Large', 0.7, 6));
    expect(best(data)).toEqual(['Small']);
    expect(say(chart, data).finding).toBe(
      '“Small” is the best and the cheapest: 90% at €0.10 for 1,000 cases',
    );
  });

  it('suggests no winner when all score the same, or nearly the same', () => {
    const same = of(option('A', 0.9, 0.1), option('B', 0.9, 6), option('C', 0.9, 2));
    expect(best(same)).toEqual([]);
    expect(say(chart, same).finding).toBe('All 3 models score the same, 90%');
    const close = of(option('A', 0.9, 0.1), option('B', 0.93, 6));
    expect(best(close)).toEqual([]);
    expect(say(chart, close)).toMatchObject({
      finding: 'This test does not tell the 2 models apart, because all their ranges overlap',
      action: 'Add cases before you choose by quality.',
    });
  });

  it('leaves out what was not measured, and says why', () => {
    const local = option('Local', 0.8, null, { currency: null });
    const dollars = option('Other', 0.8, 1, { currency: 'USD' });
    const data = of(option('A', 0.9, 0.1), option('B', 0.7, 6), local, dollars);
    expect(data.options.map((it) => whyLeftOut(it, data))).toEqual([
      null,
      null,
      'its cost was not measured',
      'its cost is in USD',
    ]);
    expect(chart.plot(data).series.flatMap((series) => series.marks)).toHaveLength(2);
    expect(whyLeftOut(local, { ...data, against: 'latency' })).toBeNull();
  });

  it('has nothing to compare with one model', () => {
    expect(say(chart, of(option('A', 0.9, 0.1))).action).toBe(
      'Test another model with the same test set.',
    );
  });
});
