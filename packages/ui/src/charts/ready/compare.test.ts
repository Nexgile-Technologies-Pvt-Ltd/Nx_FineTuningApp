// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import BUILDS from '../../../../../fixtures/compare/precisions.json';
import TAUGHT from '../../../../../fixtures/compare/student-and-teacher.json';
import { placeMarks } from '../geometry';
import { chartHeight, toSvg } from '../render';
import type { ChartSpec } from '../types';
import {
  mostLost,
  type PrecisionBuild,
  type PrecisionData,
  precisionMemoryChart,
  precisionScoresChart,
  precisionSpeedChart,
} from './precisions';
import {
  type AgreementData,
  type AgreementSlice,
  copiedIn,
  type TeacherSteps,
  teacherAgreementChart,
  teacherStepsChart,
} from './teacher';

const say = <Data>(chart: ChartSpec<Data>, data: Data) => chart.headline(data);

const builds = BUILDS.value.builds.map((build) => ({
  ...(build as Omit<PrecisionBuild, 'memory' | 'speed'>),
  memory: { bytes: Number(build.memory_bytes), isMeasured: true },
  speed: {
    tokensPerSecond: build.speed.tokens_per_second,
    device: build.speed.device,
    measuredAt: build.speed.measured_at,
  },
})) as PrecisionBuild[];
const [full, eight, four] = builds as [PrecisionBuild, PrecisionBuild, PrecisionBuild];
const data: PrecisionData = { builds, testSet: 'Sample cases, version 2', madeUp: true };
const only = (...shown: PrecisionBuild[]): PrecisionData => ({ ...data, builds: shown });
const untested = (build: PrecisionBuild, state: PrecisionBuild['state'] = 'not_tested') => ({
  ...build,
  state,
  score: null,
  difference: null,
  change: null,
  slices: [],
});

describe('the scores of the precisions', () => {
  const behind = vi.fn(() => null);
  const chart = precisionScoresChart(behind);

  it('names the category that lost most, and what to do', () => {
    expect(say(chart, data)).toEqual({
      finding:
        '“Dental claims” loses most: 66.7% of the cases pass in 4 bits, instead of 90% in 16 bits',
      action: 'Read these cases before v5 answers them for anybody.',
      tone: 'bad',
    });
  });

  it('names the largest loss as possible chance when none is clear', () => {
    const said = say(chart, only(full, eight));
    expect(said.finding).toBe(
      'No category clearly loses in a smaller build: “Dental claims” in 8 bits loses most, 88.3% instead of 90%, but that can be chance',
    );
    expect(said.tone).toBe('good');
  });

  it('puts a clear loss before a larger one that can be chance', () => {
    const slices = four.slices.map((slice) =>
      slice.name === 'Travel claims'
        ? { ...slice, change: -0.4, difference: 'no_clear_difference' as const }
        : slice,
    );
    expect(mostLost([full, { ...four, slices }])?.slice.name).toBe('Dental claims');
  });

  it('never names a category with too few cases', () => {
    const slices = four.slices.filter((slice) => slice.name === 'Glass claims');
    expect(slices[0]?.change).toBeLessThan(-0.1);
    expect(mostLost([full, { ...four, slices }])).toBeNull();
    const glass = chart.plot(data).series[2]?.marks.find((mark) => mark.x === 'Glass claims');
    expect(glass?.note).toBe('too few cases to judge');
  });

  it('says it when all cases together are worse, and no category explains it', () => {
    const slices = four.slices.map((slice) => ({
      ...slice,
      difference: 'no_clear_difference' as const,
    }));
    const said = say(chart, only(full, { ...four, slices }));
    expect(said.finding).toMatch(/^In 4 bits fewer cases pass, 83\.1% instead of 90\.8%\./);
    expect(said.finding).toMatch(/“Dental claims” in 4 bits loses most/);
    expect(said.tone).toBe('warn');
  });

  it('keeps an empty place for a build without a test, and asks for one', () => {
    const plot = chart.plot(only(full, untested(eight), four));
    expect(plot.series[1]?.marks).toHaveLength(5);
    expect(plot.series[1]?.marks.every((mark) => mark.y === null)).toBe(true);
    expect(plot.series[1]?.marks[0]?.label).toBe('not tested');
    const svg = toSvg({
      question: chart.question,
      headline: say(chart, data),
      source: chart.source(data),
      plot,
      created: new Date('2026-12-25T10:00:00Z'),
      theme: 'light',
    });
    // Once in each category, in the lane of its build.
    expect(svg.match(/>not tested</g)).toHaveLength(5);
    expect(say(chart, only(full, untested(eight), four)).action).toMatch(/Test v4 too\.$/);
    expect(say(chart, only(full, untested(eight), untested(four))).action).toBe(
      'Test v4 and v5 before anyone uses them.',
    );
  });

  it('does not compare builds that answered other cases', () => {
    const plot = chart.plot(only(full, untested(four, 'other_test')));
    expect(plot.series[1]?.marks[0]).toMatchObject({ y: null, label: 'tested with other cases' });
    expect(say(chart, only(full, untested(four, 'other_test'))).finding).toMatch(
      /^No smaller build has answered the same cases/,
    );
  });

  it('cannot say what was lost when the original was not tested', () => {
    expect(say(chart, only(untested(full), eight, four)).finding).toBe(
      'Nobody can say what the smaller builds lose, because v3 was not tested',
    );
  });

  it('opens the cases of one build and one category', () => {
    const plot = chart.plot(data);
    const series = plot.series[2];
    const mark = series?.marks[1];
    if (!series || !mark) throw new Error('nothing to open');
    chart.behind({ series, mark, index: 1 }, data);
    expect(behind).toHaveBeenLastCalledWith({ build: four, slice: 'Dental claims' });
    chart.behind({ series, mark, index: 0 }, data);
    expect(behind).toHaveBeenLastCalledWith({ build: four, slice: null });
  });

  it('gives each build its own lane below a category', () => {
    const plot = chart.plot(data);
    const names = plot.series[0]?.marks.map((mark) => String(mark.x)) ?? [];
    expect(chartHeight(plot)).toBeGreaterThanOrEqual(names.length * 3 * 27);
    const placed = placeMarks(
      {
        plot,
        names,
        band: 91,
        scale: { kind: 'linear', min: 0, max: 1, step: 0.25, cutAt: null, note: null },
        drawn: plot.series.map((series, seriesIndex) =>
          series.marks.map((mark, index) => ({ mark, series, seriesIndex, index })),
        ),
      } as never,
      (place, y) => ({ x: y * 100, y: place * 91 }),
    );
    const first = placed.filter((item) => item.drawn.mark.x === names[0]);
    expect(first.map((item) => item.point.y)).toEqual([-27, 0, 27]);
    for (const item of first) expect(item.ends?.low.y).toBe(item.point.y);
  });
});

describe('memory and speed', () => {
  it('compares the memory with the original, and says what was only calculated', () => {
    const chart = precisionMemoryChart(() => null);
    expect(say(chart, data).finding).toBe(
      'v5 in 4 bits needs the least memory: 4.8 GB, 68.3% less than the original',
    );
    const guessed = only(full, { ...four, memory: { bytes: 5_200_000_000, isMeasured: false } });
    expect(chart.plot(guessed).series[0]?.marks[1]?.label).toBe('4.8 GB, calculated');
    expect(chart.source(guessed).sampleNote).toMatch(/not from a GPU/);
    expect(chart.plot(only({ ...four, memory: null })).series[0]?.marks[0]).toMatchObject({
      y: null,
      label: 'not known',
    });
  });

  it('names the fastest build and its device', () => {
    const said = say(
      precisionSpeedChart(() => null),
      data,
    );
    expect(said.finding).toBe(
      'v5 in 4 bits was the fastest on Sample GPU, 24 GB: 71 tokens per second',
    );
  });

  it('does not rank speeds from different devices', () => {
    const chart = precisionSpeedChart(() => null);
    const speed = { tokensPerSecond: 12, device: 'Sample CPU', measuredAt: '2026-12-20T09:00:00Z' };
    const mixed = only(full, eight, { ...four, speed });
    const said = say(chart, mixed);
    expect(said.finding).toBe(
      'These speeds cannot be ranked, because they were measured on 2 different devices',
    );
    expect(said.finding).not.toMatch(/fastest/);
    const marks = chart.plot(mixed).series[0]?.marks ?? [];
    expect(marks.map((mark) => mark.tone)).toEqual(['muted', 'muted', 'muted']);
    expect(marks[2]?.label).toBe('12 on Sample CPU');
  });

  it('says when a speed was not measured', () => {
    const chart = precisionSpeedChart(() => null);
    const plot = chart.plot(only(full, { ...four, speed: null }));
    expect(plot.series[0]?.marks[1]).toMatchObject({ y: null, label: 'not measured' });
    expect(say(chart, only(full, { ...four, speed: null })).finding).not.toMatch(/fastest/);
  });
});

const agreement: AgreementData = {
  student: 'v3',
  teacher: 'Sample Teacher 70B',
  testSet: 'Sample cases, version 2',
  overall: TAUGHT.value.overall,
  slices: TAUGHT.value.slices,
  madeUp: true,
};

describe('a student and its teacher, by category', () => {
  const behind = vi.fn(() => null);
  const chart = teacherAgreementChart(behind);
  const without = (name: string): AgreementData => ({
    ...agreement,
    slices: agreement.slices.filter((slice) => slice.name !== name),
  });

  it('calls agreement a problem where the teacher is often wrong', () => {
    const said = say(chart, agreement);
    expect(said.finding).toBe(
      'For “Dental claims” it is a problem that the student agrees with the teacher: the teacher is wrong in 24 of 60 cases, and the student makes 22 of these mistakes too.',
    );
    expect(said.tone).toBe('bad');
    const wrong = chart.plot(agreement).series.find((series) => series.id === 'both_wrong');
    expect(wrong?.marks.find((mark) => mark.x === 'Dental claims')?.note).toMatch(
      /copies mistakes/,
    );
  });

  it('says how often both get the same result, and where least', () => {
    const said = say(chart, without('Dental claims'));
    expect(said.finding).toBe(
      'The student gets the same result as the teacher in 88.2% of the cases, and least often for “Travel claims” (85%)',
    );
    expect(said.tone).not.toBe('good');
  });

  it('does not blame a student that avoids the mistakes of the teacher', () => {
    const better: AgreementSlice = {
      name: 'Better',
      cases: 60,
      both_right: 36,
      both_wrong: 4,
      only_student: 20,
      only_teacher: 0,
      enough_cases: true,
    };
    expect(copiedIn({ slices: [better] })).toEqual([]);
    expect(copiedIn({ slices: [{ ...better, both_wrong: 20, only_student: 4 }] })).toHaveLength(1);
    const few = { ...better, both_wrong: 20, only_student: 4, enough_cases: false };
    expect(copiedIn({ slices: [few] })).toEqual([]);
  });

  it('explains the measure in one sentence', () => {
    const notes = chart.source(agreement).sampleNote as string[];
    expect(notes[0]).toMatch(/^“Same result” is the share of test cases .*\.$/);
    expect(notes[0]?.match(/\./g)).toHaveLength(1);
  });

  it('shows apart where only the student is right, and every bar is whole', () => {
    const { series } = chart.plot(agreement);
    expect(series.map((one) => one.name)).toEqual([
      'Both right',
      'Both wrong',
      'Only the teacher right',
      'Only the student right',
    ]);
    const names = series[0]?.marks.map((mark) => mark.x) ?? [];
    names.forEach((_, at) => {
      const whole = series.reduce((sum, one) => sum + (one.marks[at]?.y ?? 0), 0);
      expect(whole).toBeCloseTo(1, 10);
    });
    const student = series[3];
    const mark = student?.marks[0];
    if (!student || !mark) throw new Error('nothing to open');
    expect(mark.count).toBe(9);
    chart.behind({ series: student, mark, index: 0 }, agreement);
    expect(behind).toHaveBeenLastCalledWith({ part: 'only_student', slice: null });
  });
});

describe('a student and its teacher, by step', () => {
  const chart = teacherStepsChart(() => null);
  const steps = (values: number[], kept = values.length - 1): TeacherSteps => ({
    name: 'Sample distillation',
    steps: values.map((likelihood, at) => ({
      step: (at + 1) * 10,
      likelihood,
      is_result: at === kept,
    })),
    tokenSteps: [],
    heldBackRows: 40,
    hasExpertRows: false,
    madeUp: true,
  });

  it.each([
    [
      steps([0.3, 0.5, 0.4], 1),
      /closest to its teacher at step 20 \(50%\), and then moved away again\. The student of this step was kept/,
      null,
    ],
    [
      steps([0.3, 0.5, 0.4], 2),
      /closest to its teacher at step 20/,
      /step 30 was kept\. Compare it with step 20/,
    ],
    [steps([0.3, 0.4, 0.5]), /from 30% to 50%, and it was still coming closer/, /more steps/],
    [steps([0.3, 0.5, 0.505]), /from 30% to 50\.5%$/, null],
    [steps([0.3, 0.3, 0.301]), /has not come closer/, /higher learning rate/],
    [steps([0.3]), /30% likely$/, null],
  ])('says how it went (%#)', (data, finding, action) => {
    const said = say(chart, data);
    expect(said.finding).toMatch(finding);
    if (action) expect(said.action).toMatch(action);
    else expect(said.action).toBeNull();
  });

  it('explains its measure, and says when people wrote some of the answers', () => {
    const notes = chart.source({ ...steps([0.3]), hasExpertRows: true }).sampleNote as string[];
    expect(notes[0]).toMatch(/^“Likelihood of the teacher’s answers” says how likely/);
    expect(notes.at(-1)).toMatch(/may come from people/);
  });

  it('adds the first choice only when the teacher gives token scores', () => {
    expect(chart.plot(steps([0.3, 0.4])).series).toHaveLength(1);
    const data = { ...steps([0.3, 0.4]), tokenSteps: [{ step: 10, same: 0.7, is_result: true }] };
    expect(chart.plot(data).series.map((one) => one.name)).toContain('Same first choice');
    expect((chart.source(data).sampleNote as string[])[1]).toMatch(/^“Same first choice” is/);
  });

  it('works for a teacher that scored each word and wrote no answers', () => {
    const same = [0.4, 0.6].map((share, at) => ({
      step: (at + 1) * 10,
      same: share,
      is_result: at === 1,
    }));
    const data = { ...steps([]), tokenSteps: same };
    expect(say(chart, data).finding).toMatch(/closer to its teacher, from 40% to 60%/);
    expect(say(chart, { ...data, tokenSteps: same.slice(1) }).finding).toMatch(
      /would write the same next token 60% of the time$/,
    );
    const { series } = chart.plot(data);
    expect(series.map((one) => one.name)).toEqual(['Same first choice']);
    expect(series[0]?.marks.map((mark) => mark.note)).toEqual([undefined, 'this student was kept']);
    const { sampleNote, unit } = chart.source(data);
    expect((sampleNote as string[])[0]).toMatch(/^“Same first choice” is/);
    expect(unit).toEqual(['held-back question', 'held-back questions']);
  });
});
